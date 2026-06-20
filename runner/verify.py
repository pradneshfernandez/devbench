"""
Verification routing layer.
Routes each EntityManifest to the correct verifier by category:
  A → spatial.verify.verify_coordinate  (PostGIS ST_DWithin)
  B → spatial.verify.verify_geojson     (PostGIS ST_IsValid)
  C → VOYGR /v1/business-status API     (Redis-cached, graceful degradation)
"""
import asyncio
import hashlib
import json
import logging
import os
import random
import time
from typing import Optional

import httpx
import redis.asyncio as aioredis

from instrumentation.metrics import emit_latency_p50_p95, fire_and_forget
from prompts.schema import Category
from runner.models import (
    EntityManifest,
    EntityVerificationResult,
    ManifestVerification,
)
from spatial.verify import verify_coordinate, verify_geojson

logger = logging.getLogger(__name__)

_GEOCODING_THRESHOLD = float(os.environ.get("GEOCODING_THRESHOLD_METERS", "50"))
_VOYGR_BASE_URL = os.environ.get("VOYGR_API_BASE_URL", "https://api.voygr.io")
_VOYGR_TTL = 7 * 24 * 60 * 60  # 7 days in seconds
_FATAL_EXISTENCE = {"not_exists"}
_FATAL_STATUS = {"closed"}


# ---------------------------------------------------------------------------
# Public entry point
# ---------------------------------------------------------------------------

async def verify_manifest(manifest: EntityManifest) -> ManifestVerification:
    category = Category(manifest.category)

    if category == Category.A:
        results = await _verify_geocoding(manifest)
        return ManifestVerification(
            prompt_id=manifest.prompt_id,
            provider=manifest.provider,
            category=manifest.category,
            entity_results=results,
        )

    if category == Category.B:
        results = await _verify_geojson_manifest(manifest)
        return ManifestVerification(
            prompt_id=manifest.prompt_id,
            provider=manifest.provider,
            category=manifest.category,
            entity_results=results,
        )

    # Category C
    api_key = os.environ.get("VOYGR_API_KEY", "")
    if not api_key:
        logger.warning(
            "VOYGR_API_KEY is absent — skipping Category C verification for prompt=%s",
            manifest.prompt_id,
        )
        return ManifestVerification(
            prompt_id=manifest.prompt_id,
            provider=manifest.provider,
            category=manifest.category,
            entity_results=[],
            skipped=True,
            skip_reason="VOYGR_API_KEY not set",
        )

    results = await _verify_batch_poi(manifest, api_key)
    return ManifestVerification(
        prompt_id=manifest.prompt_id,
        provider=manifest.provider,
        category=manifest.category,
        entity_results=results,
    )


# ---------------------------------------------------------------------------
# Category A — geocoding
# ---------------------------------------------------------------------------

async def _verify_geocoding(manifest: EntityManifest) -> list[EntityVerificationResult]:
    tasks = [
        _verify_single_coordinate(i, entity)
        for i, entity in enumerate(manifest.entities)
    ]
    return await asyncio.gather(*tasks)


async def _verify_single_coordinate(idx: int, entity) -> EntityVerificationResult:
    if entity.claimed_lat is None or entity.claimed_lng is None:
        return EntityVerificationResult(
            entity_index=idx,
            place_name=entity.place_name,
            passed=False,
            fatal_flaw=True,
            osm_match="",
            distance_m=None,
        )

    result = await verify_coordinate(
        lat=entity.claimed_lat,
        lng=entity.claimed_lng,
        place_name=entity.place_name,
        threshold_m=_GEOCODING_THRESHOLD,
    )
    return EntityVerificationResult(
        entity_index=idx,
        place_name=entity.place_name,
        passed=result.passed,
        fatal_flaw=not result.passed,
        distance_m=result.distance_m,
        osm_match=result.osm_match,
    )


# ---------------------------------------------------------------------------
# Category B — GeoJSON
# ---------------------------------------------------------------------------

async def _verify_geojson_manifest(manifest: EntityManifest) -> list[EntityVerificationResult]:
    geojson_str = manifest.source_content or ""
    spatial_result = await verify_geojson(geojson_str)

    # One result per entity, all sharing the same pass/fail from the overall GeoJSON check
    return [
        EntityVerificationResult(
            entity_index=i,
            place_name=entity.place_name,
            passed=spatial_result.passed,
            fatal_flaw=not spatial_result.passed,
            geojson_error=spatial_result.error,
        )
        for i, entity in enumerate(manifest.entities)
    ] or [
        # If there are no entities but we still want to record the result
        EntityVerificationResult(
            entity_index=0,
            place_name="",
            passed=spatial_result.passed,
            fatal_flaw=not spatial_result.passed,
            geojson_error=spatial_result.error,
        )
    ]


# ---------------------------------------------------------------------------
# Category C — VOYGR API with Redis cache
# ---------------------------------------------------------------------------

async def _verify_batch_poi(
    manifest: EntityManifest,
    api_key: str,
) -> list[EntityVerificationResult]:
    redis_client = _make_redis_client()
    tasks = [
        _verify_single_poi(i, entity, api_key, redis_client)
        for i, entity in enumerate(manifest.entities)
    ]
    results = await asyncio.gather(*tasks)

    # Non-blocking telemetry: emit p50/p95 over the live (non-cached) VOYGR calls.
    live_latencies = [r.latency_ms for r in results if r.latency_ms is not None]
    if live_latencies:
        fire_and_forget(emit_latency_p50_p95(live_latencies))

    return results


def _make_redis_client() -> aioredis.Redis:
    url = os.environ.get("REDIS_URL", "redis://localhost:6379")
    return aioredis.from_url(url, decode_responses=True)


def _cache_key(place_name: str, address: str) -> str:
    # CLAUDE.md: sha256(name + "|" + address)
    raw = f"{place_name}|{address}".encode()
    return hashlib.sha256(raw).hexdigest()


async def _verify_single_poi(
    idx: int,
    entity,
    api_key: str,
    redis_client: aioredis.Redis,
) -> EntityVerificationResult:
    key = _cache_key(entity.place_name, entity.address)

    # Check cache first
    try:
        cached_json = await redis_client.get(key)
    except Exception as exc:
        logger.warning("Redis get failed for key=%s: %s — proceeding without cache", key, exc)
        cached_json = None

    if cached_json is not None:
        data = json.loads(cached_json)
        return _build_poi_result(idx, entity, data, cached=True)

    # Cache miss — call VOYGR API, timing the end-to-end round trip.
    start = time.perf_counter()
    data = await _call_voygr(entity.place_name, entity.address, api_key)
    latency_ms = (time.perf_counter() - start) * 1000.0

    # Store in cache
    try:
        await redis_client.setex(key, _VOYGR_TTL, json.dumps(data))
    except Exception as exc:
        logger.warning("Redis setex failed for key=%s: %s", key, exc)

    return _build_poi_result(idx, entity, data, cached=False, latency_ms=latency_ms)


def _build_poi_result(
    idx: int,
    entity,
    data: dict,
    cached: bool,
    latency_ms: Optional[float] = None,
) -> EntityVerificationResult:
    existence = data.get("existence_status", "unknown")
    status = data.get("open_closed_status", "unknown")
    fatal = existence in _FATAL_EXISTENCE or status in _FATAL_STATUS
    return EntityVerificationResult(
        entity_index=idx,
        place_name=entity.place_name,
        passed=not fatal,
        fatal_flaw=fatal,
        existence_status=existence,
        open_closed_status=status,
        voygr_caught=fatal,
        cached=cached,
        latency_ms=latency_ms,
    )


async def _call_voygr(
    place_name: str,
    address: str,
    api_key: str,
    max_retries: int = 3,
) -> dict:
    url = f"{_VOYGR_BASE_URL}/v1/business-status"
    payload = {"name": place_name, "address": address}
    headers = {"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"}

    async with httpx.AsyncClient(timeout=10.0) as client:
        for attempt in range(max_retries + 1):
            try:
                response = await client.post(url, json=payload, headers=headers)
                if response.status_code == 429:
                    if attempt == max_retries:
                        raise httpx.HTTPStatusError(
                            "VOYGR rate limit exceeded after retries",
                            request=response.request,
                            response=response,
                        )
                    delay = (2 ** attempt) + random.uniform(0, 1)
                    logger.warning("VOYGR 429 — retrying in %.1fs (attempt %d)", delay, attempt + 1)
                    await asyncio.sleep(delay)
                    continue
                response.raise_for_status()
                return response.json()
            except httpx.HTTPStatusError:
                raise
            except httpx.RequestError as exc:
                if attempt == max_retries:
                    raise
                delay = (2 ** attempt) + random.uniform(0, 1)
                logger.warning("VOYGR request error: %s — retrying in %.1fs", exc, delay)
                await asyncio.sleep(delay)

    return {"existence_status": "unknown", "open_closed_status": "unknown"}
