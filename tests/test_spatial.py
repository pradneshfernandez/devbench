"""
Integration tests for spatial/verify.py.

Two readiness tiers so the suite degrades gracefully:
  - GeoJSON validity tests (ST_IsValid) need only PostGIS + the postgis extension
    (`@requires_db`) — they run against an empty database, e.g. in CI.
  - Coordinate tests query planet_osm_point, so they need the OSM extract loaded
    (`@requires_osm`) — run `make setup` first, or they skip.
Pure-parsing tests need no database and always run.
"""
import asyncio
import json
import os

import asyncpg
import pytest
import pytest_asyncio

from spatial.verify import (
    CoordinateVerification,
    GeoJSONVerification,
    verify_coordinate,
    verify_geojson,
)

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _dsn() -> str:
    return (
        f"postgresql://{os.environ.get('POSTGRES_USER', 'devbench')}:"
        f"{os.environ.get('POSTGRES_PASSWORD', 'devbench')}@"
        f"{os.environ.get('POSTGRES_HOST', 'localhost')}:"
        f"{os.environ.get('POSTGRES_PORT', '5432')}/"
        f"{os.environ.get('POSTGRES_DB', 'devbench_spatial')}"
    )


def _probe(check) -> bool:
    """Connect to PostGIS and run an async readiness `check(conn) -> bool`.

    Returns False on any connection/query error so tests skip (not error) when the
    infrastructure isn't there.
    """
    async def _run() -> bool:
        try:
            conn = await asyncpg.connect(_dsn(), timeout=3)
        except Exception:
            return False
        try:
            return bool(await check(conn))
        except Exception:
            return False
        finally:
            await conn.close()
    return asyncio.run(_run())


async def _postgis_ready(conn) -> bool:
    """PostGIS reachable with the `postgis` extension — enough for ST_IsValid checks."""
    return bool(await conn.fetchval("SELECT 1 FROM pg_extension WHERE extname = 'postgis'"))


async def _osm_ready(conn) -> bool:
    """Above, plus OSM data actually loaded into planet_osm_point."""
    if not await _postgis_ready(conn):
        return False
    if await conn.fetchval("SELECT to_regclass('public.planet_osm_point')") is None:
        return False
    return bool(await conn.fetchval("SELECT count(*) FROM planet_osm_point") or 0)


# Two tiers, so CI (PostGIS up but no OSM extract loaded) runs the GeoJSON validity
# tests for real and skips only the OSM-dependent coordinate tests — instead of the old
# connectivity-only guard, which let coordinate tests *run and fail* against empty data.
requires_db = pytest.mark.skipif(
    not _probe(_postgis_ready),
    reason="PostGIS/postgis not available — run `make setup` (no OSM data required)",
)
requires_osm = pytest.mark.skipif(
    not _probe(_osm_ready),
    reason="OSM data not loaded in PostGIS — run `make setup` first",
)

# ---------------------------------------------------------------------------
# verify_coordinate
# ---------------------------------------------------------------------------

class TestVerifyCoordinate:
    @requires_osm
    @pytest.mark.asyncio
    async def test_known_good_coordinate(self):
        # Ferry Building, San Francisco — prominent OSM landmark
        result = await verify_coordinate(
            lat=37.7956,
            lng=-122.3935,
            place_name="Ferry Building",
            threshold_m=100,
        )
        assert isinstance(result, CoordinateVerification)
        assert result.passed is True
        assert result.distance_m >= 0
        assert result.osm_match != ""

    @requires_osm
    @pytest.mark.asyncio
    async def test_wrong_coordinates_fails(self):
        # Golden Gate Bridge name but coordinates pointing to the Mission district
        result = await verify_coordinate(
            lat=37.7599,
            lng=-122.4148,
            place_name="Golden Gate Bridge",
            threshold_m=50,
        )
        assert isinstance(result, CoordinateVerification)
        assert result.passed is False

    @requires_osm
    @pytest.mark.asyncio
    async def test_unknown_place_name(self):
        result = await verify_coordinate(
            lat=37.7749,
            lng=-122.4194,
            place_name="xyzzy_nonexistent_place_12345",
            threshold_m=50,
        )
        assert isinstance(result, CoordinateVerification)
        assert result.passed is False
        assert result.distance_m == -1.0
        assert result.osm_match == ""

    @requires_osm
    @pytest.mark.asyncio
    async def test_custom_threshold_respected(self):
        # Use a 1 mm threshold — virtually nothing should pass
        result = await verify_coordinate(
            lat=37.7956,
            lng=-122.3935,
            place_name="Ferry Building",
            threshold_m=0.001,
        )
        assert isinstance(result, CoordinateVerification)
        assert result.passed is False

# ---------------------------------------------------------------------------
# verify_geojson
# ---------------------------------------------------------------------------

class TestVerifyGeoJSON:
    @requires_db
    @pytest.mark.asyncio
    async def test_valid_feature_collection(self):
        fc = {
            "type": "FeatureCollection",
            "features": [
                {
                    "type": "Feature",
                    "geometry": {"type": "Point", "coordinates": [-122.3935, 37.7956]},
                    "properties": {},
                }
            ],
        }
        result = await verify_geojson(json.dumps(fc))
        assert isinstance(result, GeoJSONVerification)
        assert result.passed is True
        assert result.error is None

    @requires_db
    @pytest.mark.asyncio
    async def test_valid_polygon(self):
        polygon = {
            "type": "Feature",
            "geometry": {
                "type": "Polygon",
                "coordinates": [[
                    [-122.42, 37.78],
                    [-122.41, 37.78],
                    [-122.41, 37.77],
                    [-122.42, 37.77],
                    [-122.42, 37.78],
                ]],
            },
            "properties": {},
        }
        result = await verify_geojson(json.dumps(polygon))
        assert isinstance(result, GeoJSONVerification)
        assert result.passed is True

    @pytest.mark.asyncio
    async def test_invalid_json_string(self):
        result = await verify_geojson("{not valid json")
        assert isinstance(result, GeoJSONVerification)
        assert result.passed is False
        assert "Invalid JSON" in (result.error or "")

    @pytest.mark.asyncio
    async def test_missing_type_field(self):
        result = await verify_geojson(json.dumps({"coordinates": [0, 0]}))
        assert isinstance(result, GeoJSONVerification)
        assert result.passed is False
        assert result.error is not None

    @requires_db
    @pytest.mark.asyncio
    async def test_self_intersecting_polygon(self):
        # Figure-8 / bowtie polygon — ST_IsValid returns False
        bowtie = {
            "type": "Polygon",
            "coordinates": [[
                [0, 0],
                [1, 1],
                [1, 0],
                [0, 1],
                [0, 0],
            ]],
        }
        result = await verify_geojson(json.dumps(bowtie))
        assert isinstance(result, GeoJSONVerification)
        assert result.passed is False
        assert result.error is not None

    @pytest.mark.asyncio
    async def test_empty_feature_collection(self):
        fc = {"type": "FeatureCollection", "features": []}
        result = await verify_geojson(json.dumps(fc))
        assert isinstance(result, GeoJSONVerification)
        assert result.passed is True
