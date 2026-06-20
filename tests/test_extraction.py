"""
Unit tests for runner/extract.py — all network calls are mocked via fixtures.
No live API keys required.
"""
import json
from pathlib import Path
from unittest.mock import AsyncMock, patch

import pytest

from prompts.schema import Category, Prompt
from runner.extract import (
    _extract_from_freetext,
    _parse_geojson,
    _parse_geocoding,
    run_extraction,
)
from runner.models import Entity, EntityManifest, RawResponse

_FIXTURES = json.loads(
    (Path(__file__).parent / "fixtures" / "sample_responses.json").read_text()
)


def _raw(fixture_key: str) -> RawResponse:
    return RawResponse(**_FIXTURES[fixture_key])


def _prompt(prompt_id: str, category: Category, search: bool = False) -> Prompt:
    return Prompt(
        prompt_id=prompt_id,
        category=category,
        text="(test prompt text)",
        expected_count=3,
        search=search,
    )


# ---------------------------------------------------------------------------
# _parse_geocoding — Category A deterministic parsing
# ---------------------------------------------------------------------------

class TestParsGeocoding:
    def test_parses_array(self):
        raw = _raw("category_a_success")
        entities = _parse_geocoding(json.loads(raw.content))
        assert len(entities) == 3
        assert all(isinstance(e, Entity) for e in entities)
        assert entities[0].place_name == "Blue Bottle Coffee"
        assert entities[0].claimed_lat == pytest.approx(37.7816)
        assert entities[0].claimed_lng == pytest.approx(-122.4058)

    def test_parses_wrapped_dict(self):
        raw = _raw("category_a_wrapped_dict")
        entities = _parse_geocoding(json.loads(raw.content))
        assert len(entities) == 1
        assert entities[0].place_name == "Equator Coffees"

    def test_malformed_returns_empty(self):
        entities = _parse_geocoding("not a list or dict")
        assert entities == []

    def test_entity_with_missing_coords(self):
        data = [{"place_name": "Mystery Cafe", "address": "123 Main St"}]
        entities = _parse_geocoding(data)
        assert len(entities) == 1
        assert entities[0].claimed_lat is None
        assert entities[0].claimed_lng is None


# ---------------------------------------------------------------------------
# _parse_geojson — Category B deterministic parsing
# ---------------------------------------------------------------------------

class TestParseGeoJSON:
    def test_parses_feature_collection(self):
        raw = _raw("category_b_success")
        entities = _parse_geojson(json.loads(raw.content))
        assert len(entities) == 2
        assert entities[0].place_name == "Golden Gate Park"
        assert entities[0].claimed_lat == pytest.approx(37.7694)
        assert entities[0].claimed_lng == pytest.approx(-122.4530)

    def test_parses_single_feature(self):
        feature = {
            "type": "Feature",
            "geometry": {"type": "Point", "coordinates": [-122.40, 37.78]},
            "properties": {"name": "Test Place", "address": "1 Test St"},
        }
        entities = _parse_geojson(feature)
        assert len(entities) == 1
        assert entities[0].place_name == "Test Place"

    def test_empty_feature_collection(self):
        entities = _parse_geojson({"type": "FeatureCollection", "features": []})
        assert entities == []

    def test_non_point_geometry_has_no_coords(self):
        feature = {
            "type": "Feature",
            "geometry": {"type": "Polygon", "coordinates": [[[0, 0], [1, 1], [0, 1], [0, 0]]]},
            "properties": {"name": "Area", "address": ""},
        }
        entities = _parse_geojson(feature)
        assert len(entities) == 1
        assert entities[0].claimed_lat is None


# ---------------------------------------------------------------------------
# run_extraction — Category A end-to-end (mocked provider)
# ---------------------------------------------------------------------------

class TestRunExtractionCategoryA:
    @pytest.mark.asyncio
    async def test_success_path(self):
        mock_raw = _raw("category_a_success")
        with patch("runner.extract._call_provider", new=AsyncMock(return_value=mock_raw)):
            prompt = _prompt("geo-001", Category.A)
            result = await run_extraction(prompt, "anthropic")

        assert isinstance(result, EntityManifest)
        assert result.prompt_id == "geo-001"
        assert result.provider == "anthropic"
        assert len(result.entities) == 3
        assert result.entities[0].place_name == "Blue Bottle Coffee"

    @pytest.mark.asyncio
    async def test_malformed_json_returns_empty_manifest(self):
        mock_raw = _raw("malformed_json")
        with patch("runner.extract._call_provider", new=AsyncMock(return_value=mock_raw)):
            prompt = _prompt("geo-002", Category.A)
            result = await run_extraction(prompt, "openai")

        assert isinstance(result, EntityManifest)
        assert result.entities == []


# ---------------------------------------------------------------------------
# run_extraction — Category B end-to-end (mocked provider)
# ---------------------------------------------------------------------------

class TestRunExtractionCategoryB:
    @pytest.mark.asyncio
    async def test_geojson_success(self):
        mock_raw = _raw("category_b_success")
        with patch("runner.extract._call_provider", new=AsyncMock(return_value=mock_raw)):
            prompt = _prompt("geojson-001", Category.B)
            result = await run_extraction(prompt, "anthropic")

        assert isinstance(result, EntityManifest)
        assert len(result.entities) == 2
        assert result.entities[1].place_name == "Crissy Field"


# ---------------------------------------------------------------------------
# run_extraction — Category C end-to-end (mocked provider + secondary extraction)
# ---------------------------------------------------------------------------

class TestRunExtractionCategoryC:
    @pytest.mark.asyncio
    async def test_freetext_triggers_secondary_extraction(self):
        mock_raw = _raw("category_c_freetext")
        secondary_entities = [
            Entity(place_name="Foreign Cinema", address="2534 Mission St, San Francisco, CA 94110"),
            Entity(place_name="Trick Dog", address="3010 20th St, San Francisco, CA 94110"),
            Entity(place_name="Tartine Manufactory", address="595 Alabama St, San Francisco, CA 94110"),
        ]
        with (
            patch("runner.extract._call_provider", new=AsyncMock(return_value=mock_raw)),
            patch("runner.extract._extract_from_freetext", new=AsyncMock(return_value=secondary_entities)),
        ):
            prompt = _prompt("poi-001", Category.C, search=True)
            result = await run_extraction(prompt, "gemini")

        assert isinstance(result, EntityManifest)
        assert len(result.entities) == 3
        assert result.entities[0].place_name == "Foreign Cinema"
        assert result.entities[0].address == "2534 Mission St, San Francisco, CA 94110"
        assert result.entities[0].claimed_lat is None  # Cat C has no coordinates

    @pytest.mark.asyncio
    async def test_secondary_extraction_failure_returns_empty(self):
        mock_raw = _raw("category_c_freetext")
        with (
            patch("runner.extract._call_provider", new=AsyncMock(return_value=mock_raw)),
            patch("runner.extract._extract_from_freetext", new=AsyncMock(return_value=[])),
        ):
            prompt = _prompt("poi-001", Category.C)
            result = await run_extraction(prompt, "gemini")

        assert result.entities == []


# ---------------------------------------------------------------------------
# Gemini-specific edge cases (finish_reason passthrough)
# ---------------------------------------------------------------------------

class TestGeminiEdgeCases:
    def test_max_tokens_fixture_has_truncated_content(self):
        raw = _raw("gemini_max_tokens")
        assert raw.finish_reason == "MAX_TOKENS"
        assert raw.content != ""  # partial content present

    def test_recitation_fixture_has_empty_content(self):
        raw = _raw("gemini_recitation")
        assert raw.finish_reason == "RECITATION"
        assert raw.content == ""

    @pytest.mark.asyncio
    async def test_truncated_response_still_parses_valid_prefix(self):
        """MAX_TOKENS with a valid JSON prefix should parse what it can."""
        truncated_content = '[{"place_name": "SFMOMA", "address": "151 3rd St", "lat": 37.7857, "lng": -122.4011}]'
        mock_raw = RawResponse(
            provider="gemini",
            prompt_id="geo-002",
            content=truncated_content,
            finish_reason="MAX_TOKENS",
            latency_ms=8500.0,
        )
        with patch("runner.extract._call_provider", new=AsyncMock(return_value=mock_raw)):
            prompt = _prompt("geo-002", Category.A)
            result = await run_extraction(prompt, "gemini")

        assert len(result.entities) >= 1
        assert result.entities[0].place_name == "SFMOMA"
