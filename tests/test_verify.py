"""
Unit tests for runner/verify.py.
All external I/O (PostGIS, Redis, VOYGR API) is mocked — no live services needed.
"""
import json
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from runner.models import (
    Entity,
    EntityManifest,
    EntityVerificationResult,
    ManifestVerification,
)
from runner.verify import _cache_key, verify_manifest
from spatial.verify import CoordinateVerification, GeoJSONVerification


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _manifest(
    category: str,
    entities: list[Entity],
    source_content: str = "",
    prompt_id: str = "test-001",
    provider: str = "anthropic",
) -> EntityManifest:
    return EntityManifest(
        prompt_id=prompt_id,
        provider=provider,
        category=category,
        entities=entities,
        source_content=source_content,
    )


def _entity(place_name: str, address: str = "", lat=None, lng=None) -> Entity:
    return Entity(place_name=place_name, address=address, claimed_lat=lat, claimed_lng=lng)


# ---------------------------------------------------------------------------
# Cache key
# ---------------------------------------------------------------------------

class TestCacheKey:
    def test_deterministic(self):
        assert _cache_key("Ferry Building", "1 Ferry Building, SF") == \
               _cache_key("Ferry Building", "1 Ferry Building, SF")

    def test_different_inputs_differ(self):
        assert _cache_key("Place A", "123 Main") != _cache_key("Place B", "123 Main")

    def test_separator_matters(self):
        # Ensures "ab|c" != "a|bc"
        assert _cache_key("ab", "c") != _cache_key("a", "bc")

    def test_is_hex_string(self):
        key = _cache_key("Test", "Addr")
        assert len(key) == 64
        int(key, 16)  # raises if not valid hex


# ---------------------------------------------------------------------------
# Category A — geocoding routing
# ---------------------------------------------------------------------------

class TestVerifyManifestCategoryA:
    @pytest.mark.asyncio
    async def test_passes_when_within_threshold(self):
        manifest = _manifest("A", [
            _entity("Ferry Building", lat=37.7956, lng=-122.3935),
        ])
        mock_result = CoordinateVerification(passed=True, distance_m=12.5, osm_match="Ferry Building")
        with patch("runner.verify.verify_coordinate", new=AsyncMock(return_value=mock_result)):
            result = await verify_manifest(manifest)

        assert isinstance(result, ManifestVerification)
        assert result.category == "A"
        assert result.skipped is False
        assert len(result.entity_results) == 1
        er = result.entity_results[0]
        assert er.passed is True
        assert er.fatal_flaw is False
        assert er.distance_m == pytest.approx(12.5)
        assert er.osm_match == "Ferry Building"

    @pytest.mark.asyncio
    async def test_fails_when_outside_threshold(self):
        manifest = _manifest("A", [
            _entity("Golden Gate Bridge", lat=37.76, lng=-122.41),
        ])
        mock_result = CoordinateVerification(passed=False, distance_m=5400.0, osm_match="Golden Gate Bridge")
        with patch("runner.verify.verify_coordinate", new=AsyncMock(return_value=mock_result)):
            result = await verify_manifest(manifest)

        er = result.entity_results[0]
        assert er.passed is False
        assert er.fatal_flaw is True

    @pytest.mark.asyncio
    async def test_missing_coords_is_fatal_flaw(self):
        manifest = _manifest("A", [
            _entity("Mystery Place"),  # no lat/lng
        ])
        # verify_coordinate should NOT be called — missing coords is caught early
        with patch("runner.verify.verify_coordinate", new=AsyncMock()) as mock_vc:
            result = await verify_manifest(manifest)
            mock_vc.assert_not_called()

        er = result.entity_results[0]
        assert er.passed is False
        assert er.fatal_flaw is True

    @pytest.mark.asyncio
    async def test_multiple_entities_concurrent(self):
        manifest = _manifest("A", [
            _entity("Place A", lat=37.7, lng=-122.4),
            _entity("Place B", lat=37.8, lng=-122.5),
        ])
        mock_result = CoordinateVerification(passed=True, distance_m=5.0, osm_match="Match")
        with patch("runner.verify.verify_coordinate", new=AsyncMock(return_value=mock_result)):
            result = await verify_manifest(manifest)

        assert len(result.entity_results) == 2
        assert result.entity_results[0].entity_index == 0
        assert result.entity_results[1].entity_index == 1


# ---------------------------------------------------------------------------
# Category B — GeoJSON routing
# ---------------------------------------------------------------------------

class TestVerifyManifestCategoryB:
    @pytest.mark.asyncio
    async def test_valid_geojson_passes(self):
        geojson = '{"type": "FeatureCollection", "features": []}'
        manifest = _manifest("B", [_entity("Park")], source_content=geojson)
        mock_result = GeoJSONVerification(passed=True)
        with patch("runner.verify.verify_geojson", new=AsyncMock(return_value=mock_result)):
            result = await verify_manifest(manifest)

        assert result.entity_results[0].passed is True
        assert result.entity_results[0].geojson_error is None

    @pytest.mark.asyncio
    async def test_invalid_geojson_fails_all_entities(self):
        manifest = _manifest("B", [
            _entity("Place X"),
            _entity("Place Y"),
        ], source_content="{bad json}")
        mock_result = GeoJSONVerification(passed=False, error="Self-intersection")
        with patch("runner.verify.verify_geojson", new=AsyncMock(return_value=mock_result)):
            result = await verify_manifest(manifest)

        assert all(not er.passed for er in result.entity_results)
        assert all(er.fatal_flaw for er in result.entity_results)
        assert all(er.geojson_error == "Self-intersection" for er in result.entity_results)

    @pytest.mark.asyncio
    async def test_source_content_passed_to_verifier(self):
        content = '{"type": "Point", "coordinates": [0, 0]}'
        manifest = _manifest("B", [_entity("Origin")], source_content=content)
        mock_result = GeoJSONVerification(passed=True)
        with patch("runner.verify.verify_geojson", new=AsyncMock(return_value=mock_result)) as mock_vg:
            await verify_manifest(manifest)
            mock_vg.assert_called_once_with(content)


# ---------------------------------------------------------------------------
# Category C — VOYGR API + Redis cache
# ---------------------------------------------------------------------------

def _make_redis_mock(cached_value=None):
    mock = AsyncMock()
    mock.get = AsyncMock(return_value=cached_value)
    mock.setex = AsyncMock()
    return mock


class TestVerifyManifestCategoryC:
    @pytest.mark.asyncio
    async def test_graceful_degradation_without_api_key(self):
        manifest = _manifest("C", [_entity("Some Restaurant", "123 Main St")])
        with patch.dict("os.environ", {"VOYGR_API_KEY": ""}):
            result = await verify_manifest(manifest)

        assert result.skipped is True
        assert "VOYGR_API_KEY" in (result.skip_reason or "")
        assert result.entity_results == []

    @pytest.mark.asyncio
    async def test_cache_hit_skips_api_call(self):
        entity = _entity("Blue Bottle Coffee", "66 Mint St, SF")
        manifest = _manifest("C", [entity])
        cached_data = json.dumps({
            "existence_status": "exists",
            "open_closed_status": "open",
        })
        redis_mock = _make_redis_mock(cached_value=cached_data)

        with (
            patch.dict("os.environ", {"VOYGR_API_KEY": "test-key"}),
            patch("runner.verify._make_redis_client", return_value=redis_mock),
            patch("runner.verify._call_voygr", new=AsyncMock()) as mock_api,
        ):
            result = await verify_manifest(manifest)
            mock_api.assert_not_called()

        er = result.entity_results[0]
        assert er.passed is True
        assert er.cached is True
        assert er.existence_status == "exists"
        assert er.open_closed_status == "open"

    @pytest.mark.asyncio
    async def test_cache_miss_calls_voygr_and_stores(self):
        entity = _entity("Closed Bar", "999 Nowhere St, SF")
        manifest = _manifest("C", [entity])
        redis_mock = _make_redis_mock(cached_value=None)
        voygr_response = {"existence_status": "exists", "open_closed_status": "closed"}

        with (
            patch.dict("os.environ", {"VOYGR_API_KEY": "test-key"}),
            patch("runner.verify._make_redis_client", return_value=redis_mock),
            patch("runner.verify._call_voygr", new=AsyncMock(return_value=voygr_response)),
        ):
            result = await verify_manifest(manifest)

        redis_mock.setex.assert_called_once()
        er = result.entity_results[0]
        assert er.passed is False
        assert er.fatal_flaw is True
        assert er.voygr_caught is True
        assert er.cached is False
        assert er.open_closed_status == "closed"

    @pytest.mark.asyncio
    async def test_not_exists_is_fatal_flaw(self):
        entity = _entity("Ghost Restaurant", "1 Fake St, SF")
        manifest = _manifest("C", [entity])
        redis_mock = _make_redis_mock(cached_value=None)
        voygr_response = {"existence_status": "not_exists", "open_closed_status": "unknown"}

        with (
            patch.dict("os.environ", {"VOYGR_API_KEY": "test-key"}),
            patch("runner.verify._make_redis_client", return_value=redis_mock),
            patch("runner.verify._call_voygr", new=AsyncMock(return_value=voygr_response)),
        ):
            result = await verify_manifest(manifest)

        er = result.entity_results[0]
        assert er.passed is False
        assert er.fatal_flaw is True
        assert er.voygr_caught is True

    @pytest.mark.asyncio
    async def test_redis_failure_falls_through_to_api(self):
        entity = _entity("Real Place", "42 Market St, SF")
        manifest = _manifest("C", [entity])
        redis_mock = AsyncMock()
        redis_mock.get = AsyncMock(side_effect=ConnectionError("Redis down"))
        redis_mock.setex = AsyncMock(side_effect=ConnectionError("Redis down"))
        voygr_response = {"existence_status": "exists", "open_closed_status": "open"}

        with (
            patch.dict("os.environ", {"VOYGR_API_KEY": "test-key"}),
            patch("runner.verify._make_redis_client", return_value=redis_mock),
            patch("runner.verify._call_voygr", new=AsyncMock(return_value=voygr_response)),
        ):
            result = await verify_manifest(manifest)

        er = result.entity_results[0]
        assert er.passed is True
        assert er.cached is False


# ---------------------------------------------------------------------------
# _call_voygr — rate limit retry
# ---------------------------------------------------------------------------

class TestCallVoygr:
    @pytest.mark.asyncio
    async def test_retries_on_429(self):
        from runner.verify import _call_voygr
        import httpx

        call_count = 0

        async def mock_post(*args, **kwargs):
            nonlocal call_count
            call_count += 1
            if call_count < 3:
                mock_resp = MagicMock()
                mock_resp.status_code = 429
                return mock_resp
            mock_resp = MagicMock()
            mock_resp.status_code = 200
            mock_resp.raise_for_status = MagicMock()
            mock_resp.json = MagicMock(return_value={"existence_status": "exists", "open_closed_status": "open"})
            return mock_resp

        mock_client = AsyncMock()
        mock_client.__aenter__ = AsyncMock(return_value=mock_client)
        mock_client.__aexit__ = AsyncMock(return_value=False)
        mock_client.post = mock_post

        with (
            patch("runner.verify.asyncio.sleep", new=AsyncMock()),
            patch("httpx.AsyncClient", return_value=mock_client),
        ):
            result = await _call_voygr("Test Place", "123 Main St", "test-key")

        assert call_count == 3
        assert result["existence_status"] == "exists"
