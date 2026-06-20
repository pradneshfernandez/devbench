from typing import Optional

from pydantic import BaseModel


class RawResponse(BaseModel):
    provider: str
    prompt_id: str
    content: str
    input_tokens: int = 0
    output_tokens: int = 0
    finish_reason: str = "stop"
    latency_ms: float = 0.0


class Entity(BaseModel):
    place_name: str
    address: str
    claimed_lat: Optional[float] = None
    claimed_lng: Optional[float] = None


class EntityManifest(BaseModel):
    prompt_id: str
    provider: str
    category: str  # "A" | "B" | "C" — needed by verify router
    entities: list[Entity]
    source_content: Optional[str] = None  # raw LLM output; required for Cat B GeoJSON validation


class EntityVerificationResult(BaseModel):
    entity_index: int
    place_name: str
    passed: bool
    fatal_flaw: bool = False
    # Cat A
    distance_m: Optional[float] = None
    osm_match: Optional[str] = None
    # Cat B
    geojson_error: Optional[str] = None
    # Cat C
    existence_status: Optional[str] = None
    open_closed_status: Optional[str] = None
    voygr_caught: bool = False
    cached: bool = False
    latency_ms: Optional[float] = None  # end-to-end VOYGR call latency (Cat C); None on cache hit


class ManifestVerification(BaseModel):
    prompt_id: str
    provider: str
    category: str
    entity_results: list[EntityVerificationResult]
    skipped: bool = False
    skip_reason: Optional[str] = None
