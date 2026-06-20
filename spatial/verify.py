import json
import os
from typing import Optional

import asyncpg
from pydantic import BaseModel, Field


class CoordinateVerification(BaseModel):
    passed: bool = Field(serialization_alias="pass")
    distance_m: float
    osm_match: str

    model_config = {"populate_by_name": True}


class GeoJSONVerification(BaseModel):
    passed: bool = Field(serialization_alias="pass")
    error: Optional[str] = None

    model_config = {"populate_by_name": True}


_GEOJSON_TYPES = {
    "Feature", "FeatureCollection",
    "Point", "LineString", "Polygon",
    "MultiPoint", "MultiLineString", "MultiPolygon",
    "GeometryCollection",
}


def _dsn() -> str:
    return (
        f"postgresql://{os.environ.get('POSTGRES_USER', 'devbench')}:"
        f"{os.environ.get('POSTGRES_PASSWORD', 'devbench')}@"
        f"{os.environ.get('POSTGRES_HOST', 'localhost')}:"
        f"{os.environ.get('POSTGRES_PORT', '5432')}/"
        f"{os.environ.get('POSTGRES_DB', 'devbench_spatial')}"
    )


async def verify_coordinate(
    lat: float,
    lng: float,
    place_name: str,
    threshold_m: float = 50.0,
) -> CoordinateVerification:
    """Check whether (lat, lng) falls within threshold_m of a named OSM point."""
    conn = await asyncpg.connect(_dsn())
    try:
        # osm2pgsql stores geometries in EPSG:3857; cast to geography for metric distance.
        row = await conn.fetchrow(
            """
            SELECT
                name,
                ST_Distance(
                    ST_Transform(way, 4326)::geography,
                    ST_SetSRID(ST_MakePoint($2, $1), 4326)::geography
                ) AS distance_m
            FROM planet_osm_point
            WHERE name ILIKE $3
            ORDER BY way <-> ST_Transform(ST_SetSRID(ST_MakePoint($2, $1), 4326), 3857)
            LIMIT 1
            """,
            lat,
            lng,
            f"%{place_name}%",
        )
        if row is None:
            return CoordinateVerification(passed=False, distance_m=-1.0, osm_match="")
        distance = float(row["distance_m"])
        return CoordinateVerification(
            passed=distance <= threshold_m,
            distance_m=round(distance, 2),
            osm_match=row["name"] or "",
        )
    finally:
        await conn.close()


async def verify_geojson(geojson_str: str) -> GeoJSONVerification:
    """Validate GeoJSON structure and spatial integrity via PostGIS ST_IsValid."""
    try:
        parsed = json.loads(geojson_str)
    except json.JSONDecodeError as exc:
        return GeoJSONVerification(passed=False, error=f"Invalid JSON: {exc}")

    if not isinstance(parsed, dict):
        return GeoJSONVerification(passed=False, error="GeoJSON root must be a JSON object")

    geojson_type = parsed.get("type")
    if geojson_type not in _GEOJSON_TYPES:
        return GeoJSONVerification(
            passed=False,
            error=f"Unknown or missing GeoJSON type: {geojson_type!r}",
        )

    geometry = _extract_geometry(parsed, geojson_type)
    if geometry is None:
        return GeoJSONVerification(passed=False, error="No geometry found to validate")
    if geometry == "empty_collection":
        return GeoJSONVerification(passed=True)

    conn = await asyncpg.connect(_dsn())
    try:
        row = await conn.fetchrow(
            """
            SELECT
                ST_IsValid(ST_GeomFromGeoJSON($1)) AS valid,
                ST_IsValidReason(ST_GeomFromGeoJSON($1)) AS reason
            """,
            json.dumps(geometry),
        )
        if not row["valid"]:
            return GeoJSONVerification(passed=False, error=row["reason"])
        return GeoJSONVerification(passed=True)
    except asyncpg.PostgresError as exc:
        return GeoJSONVerification(passed=False, error=str(exc))
    finally:
        await conn.close()


def _extract_geometry(parsed: dict, geojson_type: str) -> Optional[dict | str]:
    if geojson_type == "Feature":
        geom = parsed.get("geometry")
        return geom  # None propagates as "no geometry"
    if geojson_type == "FeatureCollection":
        features = parsed.get("features") or []
        if not features:
            return "empty_collection"
        return features[0].get("geometry")
    # Bare geometry type
    return parsed
