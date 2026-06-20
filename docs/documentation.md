# DevBench — Technical Reference

> This document is the authoritative technical reference. For a quick-start guide see
> [`../README.md`](../README.md); for the terse pipeline summary imported into Claude
> Code's context see [`architecture.md`](architecture.md).

---

## 1. Overview

DevBench is a developer-facing LLM benchmark that implements VOYGR (YC W26)'s Phase 2
evaluation methodology, described in Section 7 of their Q1 2026 LLM benchmarking report.
It measures how accurately Claude (Anthropic), GPT-4o (OpenAI), and Gemini (Google) produce
structured geospatial data — specifically geocoding accuracy, GeoJSON validity, and batch
point-of-interest validation — and quantifies the dollar value of VOYGR's verification
layer in terms of fatal errors caught per dollar spent.

The benchmark is open, reproducible, and runnable end-to-end on a laptop against a local
PostGIS + DynamoDB Local + Redis stack.

---

## 2. Goals and Non-Goals

### What this benchmark measures

- **Structured output fidelity:** Can each model produce valid, parseable, schema-compliant
  structured output when asked for geospatial data?
- **Geocoding accuracy at 50 m resolution:** Are the coordinates plausible and verifiably
  correct against OpenStreetMap ground truth, not just internally self-consistent?
- **GeoJSON spatial validity:** Is the GeoJSON returned by the model geometrically valid
  per OGC standards (checked with PostGIS `ST_IsValid`)?
- **POI existence and operational status:** For free-text recommendations (Category C), do
  the places the model names actually exist and are they currently operating?
- **VOYGR verification ROI:** When VOYGR's `/v1/business-status` API catches a fatal flaw,
  what did that catch cost in dollars?

### What this benchmark does not measure

- **General NLP capability** — reasoning, summarization, instruction-following outside the
  geospatial domain, or multi-turn conversation.
- **Speed / throughput at scale** — all LLM calls are single-shot; this is an accuracy
  benchmark, not a load test.
- **Consumer-facing UX quality** — the prose quality of a recommendation is not scored
  unless it affects parsability (R0 gate) or attribute completeness (R3).
- **VOYGR's own consumer benchmark** — DevBench is a complementary developer-facing
  extension of VOYGR's published evaluation, not a replacement for it.

---

## 3. System Architecture

### Pipeline overview

The pipeline mirrors VOYGR's three-phase Extract → Verify → Score design:

```
Prompt set (prompts/v1.json)
       │
       ▼
  ┌─────────────────────────────────────────────────────────┐
  │  EXTRACT  (runner/extract.py)                           │
  │  Concurrent async calls to all active LLM providers.   │
  │  Parses response → EntityManifest (Pydantic).           │
  └────────────────────────┬────────────────────────────────┘
                           │ EntityManifest
                           ▼
  ┌─────────────────────────────────────────────────────────┐
  │  VERIFY  (runner/verify.py)                             │
  │  Routes by category:                                    │
  │    A → spatial/verify.py  (PostGIS ST_DWithin)          │
  │    B → spatial/verify.py  (PostGIS ST_IsValid)          │
  │    C → VOYGR API          (Redis-cached, async httpx)   │
  │  Produces ManifestVerification (Pydantic).              │
  └────────────────────────┬────────────────────────────────┘
                           │ ManifestVerification
                           ▼
  ┌─────────────────────────────────────────────────────────┐
  │  SCORE  (scoring/rubric.py + scoring/penalty.py)        │
  │  Applies R0–R4 rubric + 2× hallucination penalty.       │
  │  Produces BenchmarkResult (Pydantic).                   │
  └────────────────────────┬────────────────────────────────┘
                           │ BenchmarkResult
                           ▼
  ┌─────────────────────────────────────────────────────────┐
  │  PERSIST  (storage/dynamo.py)                           │
  │  Writes one item per (prompt × provider × run) to       │
  │  DynamoDB table `devbench_results`.                     │
  └────────────────────────┬────────────────────────────────┘
                           │
                           ▼
  ┌─────────────────────────────────────────────────────────┐
  │  REPORT  (api/main.py + api/routes/results.py)          │
  │  FastAPI dashboard: summary, longitudinal, VOYGR impact │
  └─────────────────────────────────────────────────────────┘
```

### Mermaid flowchart

```mermaid
flowchart TD
    P["prompts/v1.json\n55 prompts (AI-generated)"]
    E["runner/extract.py\nAsync multi-provider LLM calls"]
    VA["spatial/verify.py\nCategory A: ST_DWithin @ 50 m"]
    VB["spatial/verify.py\nCategory B: ST_IsValid"]
    VC["runner/verify.py → VOYGR API\nCategory C: Redis-cached httpx"]
    S["scoring/rubric.py\nR0–R4 rubric"]
    PEN["scoring/penalty.py\n2× hallucination penalty"]
    DB["storage/dynamo.py\nDynamoDB devbench_results"]
    API["api/main.py\nFastAPI results dashboard :8080"]
    CW["instrumentation/metrics.py\nCloudWatch / stdout fallback"]

    P --> E
    E -->|EntityManifest| VA
    E -->|EntityManifest| VB
    E -->|EntityManifest| VC
    VA -->|ManifestVerification| S
    VB -->|ManifestVerification| S
    VC -->|ManifestVerification| S
    S --> PEN
    PEN -->|BenchmarkResult| DB
    DB --> API
    S --> CW
```

### Module ownership summary

| Module | Responsibility |
|--------|---------------|
| `prompts/schema.py` | `Prompt` model; `Category` enum |
| `runner/extract.py` | LLM call orchestration; JSON/GeoJSON/free-text parsing |
| `runner/providers/` | One async provider client per LLM (anthropic, openai, gemini) |
| `runner/verify.py` | Verification router; Category C Redis cache + VOYGR client |
| `spatial/verify.py` | PostGIS wrapper (`verify_coordinate`, `verify_geojson`) |
| `scoring/rubric.py` | R0–R4 dimension computations |
| `scoring/penalty.py` | Hallucination penalty formula |
| `scoring/models.py` | `BenchmarkResult` Pydantic model |
| `storage/dynamo.py` | DynamoDB read/write path |
| `storage/schema.py` | Table + GSI definitions |
| `instrumentation/metrics.py` | CloudWatch emission; per-token cost computation |
| `api/main.py` | FastAPI app wiring |
| `api/routes/results.py` | `/results/*` endpoint handlers + aggregation logic |
| `api/models.py` | API response Pydantic models |
| `scripts/` | Entry points: `run_baseline.py`, `run_integrated.py` |
| `runner/pipeline.py` | End-to-end orchestration called by the scripts |

---

## 4. Data Model Reference

All data crossing a module boundary is a Pydantic model. Raw `dict` objects do not cross
module boundaries.

### 4.1 `Prompt` — `prompts/schema.py`

Represents one benchmark item loaded from `prompts/v1.json`.

| Field | Type | Description |
|-------|------|-------------|
| `prompt_id` | `str` | Unique identifier, e.g. `geo-001`, `geojson-003`, `poi-012` |
| `category` | `Category` | Enum: `A`, `B`, or `C` |
| `text` | `str` | The verbatim text sent to the LLM |
| `expected_count` | `int` | Number of entities the prompt requests (default 1) |
| `search` | `bool` | Whether the prompt variant uses search grounding (all Category C) |
| `metadata` | `Optional[dict]` | Reserved for future tags; currently `null` in all items |

### 4.2 `RawResponse` — `runner/models.py`

The provider-agnostic wrapper around a single LLM call response. Created by each provider
client; consumed by the extraction and scoring phases.

| Field | Type | Description |
|-------|------|-------------|
| `provider` | `str` | `anthropic`, `openai`, or `gemini` |
| `prompt_id` | `str` | Echoed from the originating `Prompt` |
| `content` | `str` | Raw text output from the model |
| `input_tokens` | `int` | Prompt token count (for cost computation) |
| `output_tokens` | `int` | Completion token count (for cost computation) |
| `finish_reason` | `str` | Completion reason: `stop`, `end_turn`, `STOP`, `MAX_TOKENS`, etc. |
| `latency_ms` | `float` | Wall-clock round-trip time in milliseconds |

### 4.3 `Entity` — `runner/models.py`

A single extracted place, normalized from any source format (JSON array, GeoJSON Feature,
or secondary-LLM extraction from free text).

| Field | Type | Description |
|-------|------|-------------|
| `place_name` | `str` | Name of the place as stated by the model |
| `address` | `str` | Address string as stated by the model |
| `claimed_lat` | `Optional[float]` | Latitude claimed by the model; `None` for Category C |
| `claimed_lng` | `Optional[float]` | Longitude claimed by the model; `None` for Category C |

### 4.4 `EntityManifest` — `runner/models.py`

The normalized extraction output for one (prompt, provider) pair. This is the primary
data object crossing the boundary from Extract to Verify.

| Field | Type | Description |
|-------|------|-------------|
| `prompt_id` | `str` | Originating prompt identifier |
| `provider` | `str` | Provider that generated the response |
| `category` | `str` | `"A"`, `"B"`, or `"C"` — required by the verification router |
| `entities` | `list[Entity]` | Parsed place list |
| `source_content` | `Optional[str]` | Raw LLM output; required for Category B GeoJSON validation |

### 4.5 `EntityVerificationResult` — `runner/models.py`

Verification outcome for a single entity. One instance per entity in the manifest.

| Field | Type | Description |
|-------|------|-------------|
| `entity_index` | `int` | Position in `EntityManifest.entities` |
| `place_name` | `str` | Name echoed from the entity |
| `passed` | `bool` | True if the entity cleared all verification checks |
| `fatal_flaw` | `bool` | True if the entity counts toward the hallucination penalty |
| `distance_m` | `Optional[float]` | Cat A: metres from claimed to nearest OSM match |
| `osm_match` | `Optional[str]` | Cat A: OSM `name` field of the nearest candidate |
| `geojson_error` | `Optional[str]` | Cat B: human-readable reason for GeoJSON failure |
| `existence_status` | `Optional[str]` | Cat C: VOYGR existence verdict (`exists`, `not_exists`, `unknown`) |
| `open_closed_status` | `Optional[str]` | Cat C: VOYGR operational status (`open`, `closed`, `unknown`) |
| `voygr_caught` | `bool` | Cat C: True if VOYGR flagged this entity as fatally flawed |
| `cached` | `bool` | Cat C: True if the result came from Redis rather than a live API call |
| `latency_ms` | `Optional[float]` | Cat C: End-to-end VOYGR call latency; `None` on cache hit |

### 4.6 `ManifestVerification` — `runner/models.py`

Aggregated verification output for one (prompt, provider) pair. Crosses the boundary from
Verify to Score.

| Field | Type | Description |
|-------|------|-------------|
| `prompt_id` | `str` | Originating prompt identifier |
| `provider` | `str` | Provider that was verified |
| `category` | `str` | `"A"`, `"B"`, or `"C"` |
| `entity_results` | `list[EntityVerificationResult]` | Per-entity outcomes |
| `skipped` | `bool` | True when Category C is skipped due to absent `VOYGR_API_KEY` |
| `skip_reason` | `Optional[str]` | Human-readable skip explanation |

### 4.7 `BenchmarkResult` — `scoring/models.py`

The final scored record for one (prompt × provider × run). Written to DynamoDB.

| Field | Type | Description |
|-------|------|-------------|
| `prompt_id` | `str` | DynamoDB PK |
| `run_timestamp` | `str` | DynamoDB SK; ISO 8601 UTC; auto-set at construction |
| `run_id` | `str` | UUID grouping all results from a single benchmark execution |
| `category` | `str` | `"A"`, `"B"`, or `"C"` |
| `provider` | `str` | `anthropic`, `openai`, or `gemini` |
| `search_config` | `bool` | Whether search grounding was active for this prompt |
| `r0_pass` | `bool` | R0 gate: True if the model returned at least one parseable entity |
| `r1_score` | `float` | Completeness dimension, 0–20 |
| `r2_score` | `float` | Foundational accuracy dimension, 0–40 |
| `r3_score` | `float` | Constraint fidelity dimension, 0–30 |
| `r4_score` | `float` | Plausibility dimension, 0–10 |
| `total_score` | `float` | Post-penalty total, capped at 100 |
| `fatally_flawed_count` | `int` | Number of entities that triggered the hallucination penalty |
| `voygr_caught_count` | `int` | Category C only: entities VOYGR identified as fatally flawed |
| `latency_ms` | `float` | LLM call wall-clock time in milliseconds |
| `cost_usd` | `float` | Estimated USD cost of the LLM call |

### 4.8 API response models — `api/models.py`

These are the shapes returned by the FastAPI dashboard endpoints.

**`ProviderCategoryScore`** — one cell in the summary grid (one provider × one category):

| Field | Type | Description |
|-------|------|-------------|
| `provider` | `str` | Provider name |
| `category` | `str` | Category letter |
| `n_prompts` | `int` | Number of scored prompts in this cell |
| `r0_pass_rate` | `float` | Fraction of prompts that passed R0 (0–1) |
| `avg_r1` / `avg_r2` / `avg_r3` / `avg_r4` | `float` | Mean per-dimension scores |
| `avg_total_score` | `float` | Mean post-penalty total (0–100) |
| `avg_latency_ms` | `float` | Mean LLM call latency in milliseconds |
| `total_cost_usd` | `float` | Total LLM spend for this cell |
| `fatally_flawed_count` | `int` | Total fatally flawed entities in this cell |

**`SummaryReport`** — full response of `GET /results/summary`:

| Field | Type | Description |
|-------|------|-------------|
| `run_id` | `Optional[str]` | Most recent run UUID |
| `run_timestamp` | `Optional[str]` | ISO 8601 timestamp of the most recent result |
| `n_results` | `int` | Total result rows across all cells |
| `breakdown` | `list[ProviderCategoryScore]` | Per-cell breakdown |

**`LongitudinalPoint`** — one data point in the time series:

| Field | Type | Description |
|-------|------|-------------|
| `run_id` | `str` | Run UUID |
| `run_timestamp` | `str` | ISO 8601 UTC |
| `total_score` | `float` | Post-penalty total |
| `r0_pass` | `bool` | Whether R0 passed |
| `latency_ms` | `float` | LLM latency |
| `cost_usd` | `float` | LLM cost |
| `fatally_flawed_count` | `int` | Fatal flaws in this result |
| `voygr_caught_count` | `int` | Flaws VOYGR caught (Category C) |

**`LongitudinalReport`** — full response of `GET /results/longitudinal`:

| Field | Type | Description |
|-------|------|-------------|
| `provider` | `str` | Filtered provider |
| `category` | `str` | Filtered category |
| `start_date` / `end_date` | `Optional[str]` | Applied date filters |
| `n_points` | `int` | Number of data points returned |
| `points` | `list[LongitudinalPoint]` | Time-ordered series |

**`VoygrImpactByProvider`** — per-provider Category C impact breakdown:

| Field | Type | Description |
|-------|------|-------------|
| `provider` | `str` | Provider name |
| `n_prompts` | `int` | Number of Category C prompts scored |
| `fatally_flawed_count` | `int` | Total fatal flaws before VOYGR verification |
| `voygr_caught_count` | `int` | Fatal flaws VOYGR identified |
| `uncaught_flaws` | `int` | Flaws that would have shipped without VOYGR (`flawed - caught`) |
| `catch_rate` | `float` | `voygr_caught / fatally_flawed`, 0–1 |
| `total_cost_usd` | `float` | Total LLM spend for this provider's Category C run |
| `avg_latency_ms` | `float` | Mean LLM latency |
| `cost_per_caught_error_usd` | `Optional[float]` | `total_cost / voygr_caught`; `null` when nothing was caught |

**`VoygrImpactReport`** — full response of `GET /results/voygr-impact`:

| Field | Type | Description |
|-------|------|-------------|
| `category` | `str` | Always `"C"` |
| `run_id` | `Optional[str]` | Most recent run UUID |
| `by_provider` | `list[VoygrImpactByProvider]` | Per-provider breakdown |
| `total_fatally_flawed` | `int` | Roll-up across all providers |
| `total_voygr_caught` | `int` | Roll-up across all providers |
| `overall_catch_rate` | `float` | Roll-up catch rate |
| `total_cost_usd` | `float` | Roll-up LLM spend |
| `cost_per_caught_error_usd` | `Optional[float]` | Roll-up cost-per-caught-error |

### 4.9 DynamoDB table schema — `storage/schema.py`

**Table name:** `devbench_results` (configurable via `DYNAMODB_TABLE_NAME` env var)  
**Billing mode:** PAY_PER_REQUEST

| Key | Attribute | Type | Access pattern |
|-----|-----------|------|---------------|
| PK | `prompt_id` | String | Look up all runs for a specific prompt |
| SK | `run_timestamp` | String (ISO 8601 UTC) | Range scan within a prompt |

**Global Secondary Indexes:**

| Index name | PK | SK | Serves |
|------------|----|----|--------|
| `run_id-index` | `run_id` (S) | `run_timestamp` (S) | Fetch all results for a given run (`get_latest_run`) |
| `provider-category-index` | `provider_category` (S, `"{provider}#{category}"`) | `run_timestamp` (S) | Time-series query for a (provider, category) pair (`get_longitudinal`) |

The `provider_category` attribute is a composite synthetic key written at persist time;
it is not stored in `BenchmarkResult` but is appended before the DynamoDB `put_item` call.

---

## 5. API Reference

The dashboard is a FastAPI application served on port 8080. The interactive OpenAPI
explorer is available at `http://localhost:8080/docs`.

All endpoints are async. All response bodies are JSON matching the Pydantic models defined
in `api/models.py`.

---

### `GET /health`

Liveness probe. Returns `200 OK` unconditionally with no DynamoDB dependency.

**Response:**
```json
{"status": "ok", "service": "devbench-api"}
```

---

### `GET /results/summary`

Per-provider × per-category breakdown aggregated from the most recent run.

**Parameters:** None.

**Response model:** `SummaryReport`

**Illustrative response** (based on the 2026-06-20 live run with Gemini, Categories A + B):

```json
{
  "run_id": "a1b2c3d4-...",
  "run_timestamp": "2026-06-20T14:32:11.410Z",
  "n_results": 4,
  "breakdown": [
    {
      "provider": "gemini",
      "category": "A",
      "n_prompts": 2,
      "r0_pass_rate": 1.0,
      "avg_r1": 20.0,
      "avg_r2": 0.0,
      "avg_r3": 0.0,
      "avg_r4": 10.0,
      "avg_total_score": 30.0,
      "avg_latency_ms": 1842.5,
      "total_cost_usd": 0.00021,
      "fatally_flawed_count": 4
    },
    {
      "provider": "gemini",
      "category": "B",
      "n_prompts": 2,
      "r0_pass_rate": 1.0,
      "avg_r1": 20.0,
      "avg_r2": 0.0,
      "avg_r3": 0.0,
      "avg_r4": 10.0,
      "avg_total_score": 30.0,
      "avg_latency_ms": 2015.0,
      "total_cost_usd": 0.00019,
      "fatally_flawed_count": 3
    }
  ]
}
```

> **Note:** This example reflects the actual first live run (4 results, avg 30.0/100).
> The structure is real; the per-cell numbers are illustrative approximations.

---

### `GET /results/longitudinal`

Time-series performance for a specific (provider, category) pair.

**Query parameters:**

| Parameter | Type | Required | Description |
|-----------|------|----------|-------------|
| `provider` | `str` | Yes | `anthropic`, `openai`, or `gemini` |
| `category` | `str` | Yes | `A`, `B`, or `C` |
| `start_date` | `str` | No | ISO 8601 lower bound, inclusive (default `"0000"`) |
| `end_date` | `str` | No | ISO 8601 upper bound, inclusive (default `"9999"`) |

**Response model:** `LongitudinalReport`

**Example request:**
```
GET /results/longitudinal?provider=gemini&category=A&start_date=2026-06-01
```

**Illustrative response:**
```json
{
  "provider": "gemini",
  "category": "A",
  "start_date": "2026-06-01",
  "end_date": "9999",
  "n_points": 2,
  "points": [
    {
      "run_id": "a1b2c3d4-...",
      "run_timestamp": "2026-06-20T14:32:01.123Z",
      "total_score": 30.0,
      "r0_pass": true,
      "latency_ms": 1780.0,
      "cost_usd": 0.000102,
      "fatally_flawed_count": 2,
      "voygr_caught_count": 0
    },
    {
      "run_id": "a1b2c3d4-...",
      "run_timestamp": "2026-06-20T14:32:08.444Z",
      "total_score": 30.0,
      "r0_pass": true,
      "latency_ms": 1905.0,
      "cost_usd": 0.000108,
      "fatally_flawed_count": 2,
      "voygr_caught_count": 0
    }
  ]
}
```

---

### `GET /results/voygr-impact`

The headline metric: VOYGR fatal-flaw catch rate and cost-per-caught-error for Category C.
This endpoint is meaningful only when Category C has been run with a live `VOYGR_API_KEY`.

**Parameters:** None.

**Response model:** `VoygrImpactReport`

**As of 2026-06-20:** Category C has not been run against the live VOYGR API. This endpoint
returns empty `by_provider` lists and zero roll-ups until a Category C run completes.

**Illustrative response** (not from a real run):
```json
{
  "category": "C",
  "run_id": "b2c3d4e5-...",
  "by_provider": [
    {
      "provider": "gemini",
      "n_prompts": 25,
      "fatally_flawed_count": 8,
      "voygr_caught_count": 7,
      "uncaught_flaws": 1,
      "catch_rate": 0.875,
      "total_cost_usd": 0.00031,
      "avg_latency_ms": 2100.0,
      "cost_per_caught_error_usd": 0.0000443
    }
  ],
  "total_fatally_flawed": 8,
  "total_voygr_caught": 7,
  "overall_catch_rate": 0.875,
  "total_cost_usd": 0.00031,
  "cost_per_caught_error_usd": 0.0000443
}
```

---

## 6. Scoring Methodology

The R0–R4 rubric is adopted directly from VOYGR's published methodology (Section 7, Q1
2026 report). DevBench does not invent or modify it. The weights are fixed by CLAUDE.md
and must not be changed.

### Rubric dimensions

| Dimension | Max points | What it measures | Implementation |
|-----------|-----------|-----------------|---------------|
| R0 | Gate (pass/fail) | Did the model return at least one parseable entity? | `n > 0` |
| R1 | 20 | Completeness: right count, right format | `min(actual, expected) / expected × 20` |
| R2 | 40 | Foundational accuracy: places exist, coordinates correct | Each non-fatal entity earns `40/n` points |
| R3 | 30 | Constraint fidelity: attributes present per category schema | Fraction of entities with all required fields × 30 |
| R4 | 10 | Plausibility: completion was not truncated or abnormal | 10 for `stop`/`end_turn`/`STOP`; 5 for `MAX_TOKENS`; 3 otherwise |

**`total_score = R1 + R2 + R3 + R4`**, capped at 100, then the hallucination penalty is applied.

If R0 fails, total_score is 0 and no rubric dimensions are computed.

### R3 category-specific rules

- **Category A:** entity must have `place_name`, `address`, non-null `lat`, and non-null `lng`.
- **Category B:** GeoJSON is whole-response — if the overall spatial validity check passes, all entities score R3=30; if it fails, all entities score R3=0.
- **Category C:** entity must have `place_name` and a non-empty `address`.

### 2× hallucination penalty

Adopted from VOYGR's published methodology. Fatally flawed entities count twice in the denominator:

```
penalty_factor = n / (n + fatally_flawed)
penalised_score = raw_total × penalty_factor
```

This means a fatal flaw cannot be offset by high scores on other entities — it inflates the
effective denominator rather than merely subtracting from the numerator.

### Worked example end-to-end

**Scenario:** A Category A prompt requests 5 places. The model returns 5 entities. Two
coordinates fail the PostGIS `ST_DWithin` check at 50 m — those two are fatally flawed.

**Step 1 — R0:** 5 entities returned → R0 = pass.

**Step 2 — R1 (completeness):** `min(5, 5) / 5 × 20 = 20.0`

**Step 3 — R2 (foundational accuracy):** `40/5 = 8.0` per entity. 3 entities pass → `3 × 8 = 24.0`

**Step 4 — R3 (constraint fidelity):** All 5 entities have `place_name`, `address`, `lat`,
`lng` → `5/5 × 30 = 30.0`

**Step 5 — R4 (plausibility):** Completion ended normally (`finish_reason = "stop"`) → `10.0`

**Step 6 — Raw total:** `20 + 24 + 30 + 10 = 84.0`

**Step 7 — Hallucination penalty:** `n=5`, `fatally_flawed=2`
```
factor = 5 / (5 + 2) = 5/7 ≈ 0.7143
penalised = 84.0 × 0.7143 ≈ 60.0
```

**Final `total_score`: 60.0 / 100** — compared to the unpenalised raw total of 84.0, a
reduction of 24 points that represents the 2× penalty on the two hallucinated entities.

---

## 7. Category-by-Category Verification Logic

### Category A — Geocoding accuracy

The model is asked to return a JSON array of places with `place_name`, `address`, `lat`,
and `lng` fields. After extraction into `EntityManifest`, each entity is verified
independently and concurrently via `spatial/verify.py:verify_coordinate`.

**Verification logic:**
1. If `claimed_lat` or `claimed_lng` is `None` → instant fatal flaw (no coordinates at all).
2. Otherwise, a PostGIS query runs:
   ```sql
   SELECT name,
          ST_Distance(
              ST_Transform(way, 4326)::geography,
              ST_SetSRID(ST_MakePoint($lng, $lat), 4326)::geography
          ) AS distance_m
   FROM planet_osm_point
   WHERE name ILIKE '%<place_name>%'
   ORDER BY way <-> ST_Transform(ST_SetSRID(ST_MakePoint($lng, $lat), 4326), 3857)
   LIMIT 1;
   ```
3. If no OSM match is found → fatal flaw.
4. If `distance_m > GEOCODING_THRESHOLD_METERS` (default 50 m) → fatal flaw.

The threshold is configurable via the `GEOCODING_THRESHOLD_METERS` environment variable.
The 50 m default is tight — it catches coordinates that point to the right block but the
wrong building, or place the model in the correct area but off-axis by a street width.

### Category B — GeoJSON validity

The model is asked to return a GeoJSON `FeatureCollection`. The entire raw response is
passed to `spatial/verify.py:verify_geojson` as a single unit (not per-entity).

**Verification logic:**
1. Parse the raw content as JSON. Malformed JSON → fatal flaw for all entities.
2. Confirm the root object has a recognized GeoJSON `type`. Unknown type → fatal flaw.
3. Extract the first geometry from the collection (or the geometry of a bare `Feature`).
4. Submit to PostGIS:
   ```sql
   SELECT ST_IsValid(ST_GeomFromGeoJSON($geom)),
          ST_IsValidReason(ST_GeomFromGeoJSON($geom));
   ```
5. If `ST_IsValid` returns `false` → fatal flaw for all entities in the collection.

Because Category B verifies the FeatureCollection as a whole, all entities in a given
prompt share the same pass/fail outcome — either all pass or all fail.

### Category C — Batch POI validation via VOYGR

The model is given a natural-language prompt (e.g., "What are the best 3 brunch spots
in the Mission District?") and produces a free-text recommendation. A secondary Claude
Haiku call extracts structured `{place_name, address}` pairs. Each pair is then submitted
to VOYGR's `/v1/business-status` API.

**Redis cache (mandatory):** Before any live API call, `runner/verify.py` checks Redis
with key `sha256(place_name + "|" + address)` and TTL 7 days. Cache hits set
`EntityVerificationResult.cached = True` and `latency_ms = None`. The cache check is
non-optional — bypassing it is a design-rule violation (see `CLAUDE.md`).

**Verification logic:**
1. `existence_status == "not_exists"` → fatal flaw.
2. `open_closed_status == "closed"` → fatal flaw.
3. Any fatal flaw sets `voygr_caught = True`.

**Graceful degradation:** If `VOYGR_API_KEY` is absent, the entire Category C
verification is skipped. `ManifestVerification.skipped = True` is set, a warning is
logged, and no exception is raised. The scoring phase records the prompt as having 0
entities, which triggers an R0 fail — Category C scores will be 0 for that run.

**VOYGR API retry policy:** Up to 3 retries with exponential backoff + jitter on both
HTTP 429 (rate limit) and `httpx.RequestError` network failures. Timeout per call: 10 s.

### Why PostGIS + OpenStreetMap, not Google Maps

VOYGR's own evaluation (Sections 7–8 of their Q1 2026 report) used Google Search + Maps
grounding as the verifier for geocoding and GeoJSON prompts. They flagged in Section 8
that this introduces **evaluator bias**: Gemini's outputs are verified by Google's own
services, which share training data and place data with the model under test. A Gemini
result that matches Google's place index passes verification even if the coordinate is
wrong by real-world standards.

DevBench deliberately diverges: **PostGIS + OpenStreetMap is the sole verifier for
Categories A and B.** OSM is an independent, open dataset that no model vendor controls.
This divergence means DevBench's results are not directly comparable to VOYGR's published
scores (their verifier is more lenient for Gemini specifically), but it removes the
conflict of interest and produces a result that is reproducible by any third party with
a laptop and an OSM extract.

---

## 8. Current State and Known Limitations

*As of 2026-06-20.*

### Prompt dataset

All 55 prompts in `prompts/v1.json` are **AI-generated** (authored by Claude). They were
written for internal consistency and structural coverage, not human editorial curation.

| Category | Prompt IDs | Count |
|----------|-----------|-------|
| A — Geocoding accuracy | `geo-001` – `geo-015` | 15 |
| B — GeoJSON validity | `geojson-001` – `geojson-015` | 15 |
| C — Batch POI validation | `poi-001` – `poi-025` | 25 |
| **Total** | | **55** |

All Category A and B prompts are San Francisco-focused, without search grounding
(`search: false`). All Category C prompts are also San Francisco-focused and use search
grounding (`search: true`).

### Provider execution status

| Provider | Category A | Category B | Category C |
|----------|-----------|-----------|-----------|
| Gemini | Live run completed (2026-06-20) | Live run completed (2026-06-20) | Not run (no VOYGR key) |
| Anthropic (Claude) | Implemented; not yet run live | Implemented; not yet run live | Implemented; not yet run live |
| OpenAI (GPT-4o) | Implemented; not yet run live | Implemented; not yet run live | Implemented; not yet run live |

The first live end-to-end run completed 2026-06-20 with **Gemini only, Categories A + B**,
4 result items, average score **30.0/100**, total cost **$0.0004**.

### Category C live API status

Category C has not been run against the VOYGR `/v1/business-status` live API. No
`VOYGR_API_KEY` is set in the current environment. All Category C prompts skip
gracefully with `ManifestVerification.skipped = True`. The `GET /results/voygr-impact`
endpoint returns zero-valued roll-ups.

### Score interpretation

Scores of 30/100 from Gemini on the first run are expected and not indicative of a bug.
The prompts explicitly disable search grounding (`search: false`), so the model relies
entirely on coordinates from training data. PostGIS checks those coordinates at 50 m
precision against live OSM data. Training-data coordinates for San Francisco POIs are
frequently off by more than 50 m — that gap is precisely the hallucination rate the
benchmark is designed to surface.

### Pricing assumptions

Token costs in `instrumentation/metrics.py` are fixed at:

| Provider | Input (per 1M tokens) | Output (per 1M tokens) | Model assumed |
|----------|----------------------|----------------------|--------------|
| anthropic | $3.00 | $15.00 | Claude 3.5 Sonnet |
| openai | $5.00 | $15.00 | GPT-4o |
| gemini | $0.075 | $0.30 | Gemini 1.5 Pro |

These rates were accurate at time of writing; they are not fetched dynamically. API
pricing changes will cause cost estimates to drift without a code update.

---

## 9. Testing Strategy

### Tier structure

The test suite in `tests/` self-skips by tier based on which services are available:

| Tier | Requires | What runs |
|------|----------|-----------|
| Unit | Nothing — all external dependencies mocked | Scoring logic, extraction parsing, instrumentation, API aggregation helpers, verification routing |
| Storage integration | DynamoDB Local on port 8000 | `test_storage.py` — DynamoDB read/write path |
| Spatial integration | PostGIS + OSM data loaded (`make setup`) | `test_spatial.py` — 4 OSM-dependent coordinate tests |

Running `make test` (or `.venv/bin/pytest tests/`) against a cold environment always
succeeds: integration tests that cannot reach their dependency skip rather than fail.

### Current test results

As of 2026-06-20, running the full suite against the project virtual environment
with DynamoDB Local and PostGIS up but OSM data not loaded:

- **116 passed, 4 skipped**

The 4 skipped tests are in `test_spatial.py` and require a PostGIS instance with
`planet_osm_point` populated via `make setup`. All 116 tests that do not need OSM
data pass unconditionally.

> The `README.md` states `120/120 passing`; this is accurate only when `make setup`
> has been run and OSM data is loaded. The canonical number without OSM data is 116/4.

### CI configuration

`.github/workflows/tests.yml` runs `pytest tests/` with PostGIS, Redis, and DynamoDB
Local service containers active. The 4 OSM-dependent spatial tests are skipped in CI
because OSM data is not loaded in the CI environment (the `~30 MB download + osm2pgsql`
import is not part of the workflow). This means CI cannot catch regressions in the
Category A coordinate-proximity logic at the integration level; unit tests mock the
PostGIS call and verify the surrounding logic only.

---

## 10. Glossary

**Baseline mode** — A benchmark run that executes only Categories A and B. Requires no
`VOYGR_API_KEY`. Invoked via `make run-baseline`.

**Integrated mode** — A benchmark run that executes Categories A, B, and C. Category C
requires `VOYGR_API_KEY`; if absent, C is skipped and A + B still run. Invoked via
`make run-integrated`.

**Fatal flaw** — An entity in a model's output that fails the verification check
in a way that makes it actively incorrect rather than merely incomplete. In Category A, a
coordinate more than `GEOCODING_THRESHOLD_METERS` from any OSM-named point is a fatal
flaw. In Category B, any GeoJSON spatial invalidity causes all entities to be marked
fatally flawed. In Category C, `existence_status == "not_exists"` or
`open_closed_status == "closed"` marks an entity as fatally flawed.

**Grounding** — The use of a live search or map API during LLM inference to anchor
answers in real-world data. All current `prompts/v1.json` items have `search: false`,
meaning models rely on training data alone. This deliberately increases the fatal-flaw
rate, which is the signal the benchmark is designed to measure.

**Hallucination penalty** — The 2× weighting applied to fatally flawed entities in the
denominator when computing `total_score`. Adopted from VOYGR's published methodology.
A benchmark with `n` entities and `f` fatal flaws scores as if it had `n + f` entities.
See Section 6 for the formula and a worked example.

**R0** — The gate dimension of the scoring rubric. Pass/fail only. R0 fails (and all other
scores are 0) when the model returns zero parseable entities. A response that is parseable
but contains only fatal flaws still passes R0 — the penalty is applied later by R2 and
the hallucination penalty.

**R1 (Completeness)** — Rubric dimension /20. Measures whether the model returned the
requested number of entities. `min(actual, expected) / expected × 20`.

**R2 (Foundational accuracy)** — Rubric dimension /40. Each entity that is not fatally
flawed earns an equal share of the 40 points. Fatal flaws contribute zero.

**R3 (Constraint fidelity)** — Rubric dimension /30. Measures whether all required
attributes are present per-category schema. See Section 6 for per-category rules.

**R4 (Plausibility)** — Rubric dimension /10. Penalises abnormal or truncated
completions. A clean `stop` or `end_turn` earns 10 points; `MAX_TOKENS` earns 5;
other reasons earn 3.

**VOYGR** — The company (YC W26) whose Q1 2026 LLM benchmarking report provides the
methodology this project implements. VOYGR's live `/v1/business-status` API is the
verifier for Category C. DevBench does not have a commercial relationship with VOYGR;
it implements their published methodology as an independent open benchmark.

**VOYGR-caught** — An entity flagged by the VOYGR API as fatally flawed (non-existent
or permanently closed). The `voygr_caught_count` field and the `/results/voygr-impact`
endpoint measure how many fatal flaws VOYGR intercepted vs. how many would have shipped
to a consumer undetected.
