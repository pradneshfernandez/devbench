# DevBench

Developer-facing LLM benchmark implementing VOYGR's announced Phase 2 eval (Section 7,
Q1 2026 report). Tests how accurately Claude, OpenAI, and Gemini handle structured
geospatial output — geocoding accuracy, GeoJSON validity, and batch POI validation.

@docs/architecture.md

## Commands

```bash
make setup           # First run: load OSM data, create DynamoDB table, start services
make run-baseline    # Run categories A + B — no VOYGR API key required
make run-integrated  # Run all categories — requires VOYGR_API_KEY in .env
make serve           # Start FastAPI results dashboard on :8080
make test            # Run test suite
```

For local DynamoDB: set `DYNAMODB_ENDPOINT_URL=http://localhost:8000` in `.env`.
DynamoDB Local runs automatically via docker-compose.

## Layout

```
prompts/          Benchmark prompt dataset — v1.json is source of truth
spatial/          PostGIS verifier — ST_DWithin against OSM (categories A + B)
runner/           Phases 1 and 2: extraction and verification
  providers/      One file per LLM provider
scoring/          R0–R4 rubric and 2× hallucination penalty
storage/          DynamoDB write path and query helpers
instrumentation/  CloudWatch metrics and cost tracking
api/              FastAPI results dashboard
scripts/          Entry points: run_baseline.py, run_integrated.py
tests/            Unit tests; fixtures/sample_responses.json for offline testing
```

## Rules

<!-- Architecture decisions — do not reverse without updating docs/architecture.md -->

**NEVER** replace the PostGIS + OSM verifier with Google Maps. This is deliberate:
it removes the evaluator bias VOYGR documented in Section 8 of their report.

**NEVER** soften or skip the 2× hallucination penalty in `scoring/penalty.py`.
The formula must match VOYGR's published methodology exactly.

Category C (batch POI) **MUST** degrade gracefully when `VOYGR_API_KEY` is absent.
Log a warning and skip — do not raise an exception or abort the run.

All LLM calls are **async**. Use `asyncio` + `httpx` throughout. No blocking requests.

All data crossing a module boundary **must** be a Pydantic model. No raw dicts.

`runner/verify.py` **must** check Redis before calling the VOYGR API. Do not bypass
the cache. Key format: `sha256(name + "|" + address)`, TTL 7 days.

## Environment

Copy `.env.example` → `.env`. Required vars:

```
ANTHROPIC_API_KEY      OPENAI_API_KEY      GEMINI_API_KEY
VOYGR_API_KEY          (Category C only — blank disables it gracefully)
POSTGRES_HOST/PORT/DB/USER/PASSWORD
DYNAMODB_TABLE_NAME    DYNAMODB_REGION     DYNAMODB_ENDPOINT_URL
REDIS_URL
GEOCODING_THRESHOLD_METERS   (default 50)
```

Full list with descriptions in `.env.example`.
