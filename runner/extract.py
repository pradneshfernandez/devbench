"""
Extraction orchestrator — the only entry point for LLM provider calls.
No other module should import provider clients directly.
"""
import json
import logging
import os
import re
from typing import Optional

import anthropic

from prompts.schema import Category, Prompt
from runner.models import Entity, EntityManifest, RawResponse

logger = logging.getLogger(__name__)

_PROVIDERS = {
    "anthropic": None,
    "openai": None,
    "gemini": None,
}


def _get_provider(name: str):
    """Lazy-import provider modules so missing SDK installs only fail at call time."""
    if name == "anthropic":
        from runner.providers import anthropic as p
    elif name == "openai":
        from runner.providers import openai as p
    elif name == "gemini":
        from runner.providers import gemini as p
    else:
        raise ValueError(f"Unknown provider: {name!r}")
    return p


async def _call_provider(prompt: Prompt, provider: str) -> RawResponse:
    return await _get_provider(provider).call(prompt, prompt.search)


async def extract_with_raw(prompt: Prompt, provider: str) -> tuple[EntityManifest, RawResponse]:
    """Run the extract phase and return both the parsed manifest and the raw provider
    response. The raw response carries token usage, latency, and finish_reason, which the
    scoring phase needs (R4 plausibility + cost)."""
    raw = await _call_provider(prompt, provider)

    if prompt.category in (Category.A, Category.B):
        entities = _parse_structured(raw, prompt.category)
    else:
        entities = await _extract_from_freetext(raw.content, prompt.prompt_id)

    manifest = EntityManifest(
        prompt_id=prompt.prompt_id,
        provider=provider,
        category=prompt.category.value,
        entities=entities,
        source_content=raw.content,
    )
    return manifest, raw


async def run_extraction(prompt: Prompt, provider: str) -> EntityManifest:
    """Run the full extract phase: call provider, parse response into EntityManifest."""
    manifest, _ = await extract_with_raw(prompt, provider)
    return manifest


async def run_batch(prompts: list[Prompt], providers: list[str]) -> list[EntityManifest]:
    """Run extraction concurrently across all (prompt, provider) pairs."""
    import asyncio

    tasks = [
        run_extraction(prompt, provider)
        for prompt in prompts
        for provider in providers
    ]
    return await asyncio.gather(*tasks, return_exceptions=False)


# ---------------------------------------------------------------------------
# Parsing — Categories A & B (deterministic JSON)
# ---------------------------------------------------------------------------

_CODE_FENCE_RE = re.compile(r'^```(?:\w+)?\s*\n?(.*?)\n?```\s*$', re.DOTALL)


def _strip_code_fence(text: str) -> str:
    """Strip a markdown code fence (```json...``` or ```...```) from model output."""
    stripped = text.strip()
    m = _CODE_FENCE_RE.match(stripped)
    return m.group(1).strip() if m else stripped


def _parse_structured(raw: RawResponse, category: Category) -> list[Entity]:
    try:
        data = json.loads(_strip_code_fence(raw.content))
    except json.JSONDecodeError as exc:
        logger.error(
            "prompt=%s provider=%s JSON parse failed: %s | content=%r",
            raw.prompt_id, raw.provider, exc, raw.content[:200],
        )
        return []

    if category == Category.A:
        return _parse_geocoding(data)
    return _parse_geojson(data)


def _parse_geocoding(data) -> list[Entity]:
    """Normalize a geocoding JSON array into Entity list."""
    if isinstance(data, dict):
        # Some models wrap the array: {"places": [...]}
        for key in ("places", "results", "locations", "items"):
            if isinstance(data.get(key), list):
                data = data[key]
                break
        else:
            data = [data]

    entities = []
    for item in data if isinstance(data, list) else []:
        try:
            entities.append(Entity(
                place_name=str(item.get("place_name") or item.get("name") or ""),
                address=str(item.get("address") or ""),
                claimed_lat=_to_float(item.get("lat") or item.get("latitude")),
                claimed_lng=_to_float(item.get("lng") or item.get("longitude")),
            ))
        except Exception as exc:
            logger.warning("Skipping malformed entity: %s | item=%r", exc, item)
    return entities


def _parse_geojson(data) -> list[Entity]:
    """Normalize a GeoJSON response into Entity list."""
    features = []
    if data.get("type") == "FeatureCollection":
        features = data.get("features") or []
    elif data.get("type") == "Feature":
        features = [data]

    entities = []
    for feat in features:
        props = feat.get("properties") or {}
        geom = feat.get("geometry") or {}
        coords = geom.get("coordinates")
        lat, lng = None, None
        if geom.get("type") == "Point" and coords and len(coords) >= 2:
            lng, lat = coords[0], coords[1]
        entities.append(Entity(
            place_name=str(props.get("name") or props.get("place_name") or ""),
            address=str(props.get("address") or ""),
            claimed_lat=_to_float(lat),
            claimed_lng=_to_float(lng),
        ))
    return entities


# ---------------------------------------------------------------------------
# Parsing — Category C (secondary LLM extraction from free text)
# ---------------------------------------------------------------------------

_EXTRACTION_SYSTEM = (
    "You are a data extraction assistant. Extract business/place names and addresses "
    "from text. Return ONLY a JSON array. Each element: "
    '{\"place_name\": \"<name>\", \"address\": \"<address or empty string>\"}. '
    "No preamble, no explanation."
)


async def _extract_from_freetext(
    content: str,
    prompt_id: str,
    model: Optional[str] = None,
) -> list[Entity]:
    """Secondary LLM call to extract structured entities from Cat C free-text."""
    client = anthropic.AsyncAnthropic(api_key=os.environ.get("ANTHROPIC_API_KEY", ""))
    try:
        response = await client.messages.create(
            model=model or os.environ.get("ANTHROPIC_MODEL", "claude-haiku-4-5-20251001"),
            max_tokens=1024,
            system=_EXTRACTION_SYSTEM,
            messages=[{"role": "user", "content": content}],
        )
        raw_json = "".join(
            block.text for block in response.content if hasattr(block, "text")
        )
        items = json.loads(raw_json)
        return [
            Entity(
                place_name=str(item.get("place_name") or ""),
                address=str(item.get("address") or ""),
            )
            for item in (items if isinstance(items, list) else [])
        ]
    except Exception as exc:
        logger.error("prompt=%s secondary extraction failed: %s", prompt_id, exc)
        return []


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _to_float(value) -> Optional[float]:
    if value is None:
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None
