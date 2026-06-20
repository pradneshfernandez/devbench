# Architecture

DevBench mirrors VOYGR's Extract → Verify → Score pipeline. Do not restructure this.

## Pipeline

```
Prompt set → [EXTRACT] → [VERIFY] → [SCORE] → DynamoDB
```

**Extract** (`runner/extract.py`): sends each prompt to all three providers concurrently,
parses structured output into a normalized `EntityManifest` Pydantic model.

**Verify** (`runner/verify.py`): routes to the correct verifier by category.
- Category A (geocoding) → `spatial/verify.py` → `ST_DWithin` at 50 m threshold
- Category B (GeoJSON) → `spatial/verify.py` → schema validation + `ST_IsValid`
- Category C (batch POI) → VOYGR `/v1/business-status` API via Redis-cached client

**Score** (`scoring/rubric.py`): applies R0–R4 rubric, applies 2× hallucination penalty,
writes one `BenchmarkResult` record to DynamoDB per prompt × provider × search config.

## Categories

| Category | Verifier | API key needed |
|---|---|---|
| A — geocoding accuracy | PostGIS + OSM | No |
| B — GeoJSON validity | PostGIS + OSM | No |
| C — batch POI validation | VOYGR `/v1/business-status` | Yes |

## Scoring rubric (R0–R4)

VOYGR's published rubric. Weights are fixed — do not change them.

| Dimension | Points | What it measures |
|---|---|---|
| R0 | pass/fail gate | Did the model return a usable response? |
| R1 | /20 | Completeness — right count, right format |
| R2 | /40 | Foundational accuracy — places exist, coordinates correct |
| R3 | /30 | Constraint fidelity — matches what was asked |
| R4 | /10 | Plausibility — would a developer trust this? |

**Total = R1 + R2 + R3 + R4 (out of 100)**

Hallucination penalty: fatally flawed entities count **2× in the denominator**.
Example: 5 places, 1 fatal flaw → score is 4/6 (67%), not 4/5 (80%).
Implemented in `scoring/penalty.py`.

## DynamoDB schema

Table: `devbench_results`  
PK: `prompt_id` (String) · SK: `run_timestamp` (String, ISO 8601 UTC)

Key attributes: `run_id`, `category`, `provider`, `search_config`, `r0_pass`,
`r1_score`, `r2_score`, `r3_score`, `r4_score`, `total_score`,
`fatally_flawed_count`, `voygr_caught_count`, `latency_ms`, `cost_usd`

## Why PostGIS instead of Google Maps

VOYGR used Google Search + Maps grounding as their verifier, but flagged in Section 8
of their report that this creates evaluator bias (Gemini is graded by its own tool
stack). DevBench uses PostGIS + OSM: open, neutral, and reproducible. This is a
deliberate and defensible divergence — mention it if asked.

## Build order for empty stubs

1. `prompts/` — author prompt JSON (no code dependencies)
2. `spatial/` — PostGIS setup and verify functions
3. `runner/providers/` — three provider clients
4. `runner/extract.py` — async multi-provider runner
5. `runner/verify.py` — verification router
6. `scoring/` — rubric and penalty
7. `storage/` — DynamoDB write path
8. `instrumentation/` — CloudWatch metrics
9. `api/` — FastAPI dashboard
10. `docker-compose.yml` + `Makefile` — containerisation
