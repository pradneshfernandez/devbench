# DevBench — Known Errors & Blockers
**Date:** 2026-06-19

> **2026-06-19 — ALL THREE RESOLVED.** Root cause of #1 was *not* a boto3/SigV4 config
> problem: DynamoDB Local **2.5.2** (Jetty 12.0.8) hangs on any SigV4-signed
> `Authorization` header. Since boto3/aioboto3 *always* sign, every call timed out, while
> unsigned curl worked. Fix: pin the image to **`amazon/dynamodb-local:1.21.0`** in
> `docker-compose.yml`. Two follow-on issues surfaced and were also fixed (stale 2.5.2
> volume + `/data` permissions). Unit F is now **10/10 passing**. Details inline below.

---

## 1. DynamoDB Local — boto3 `ReadTimeoutError` (BLOCKING Unit F tests) — ✅ RESOLVED

### Actual root cause (confirmed at the wire level)
Replaying raw HTTP to port 8000 showed the server answers an *unsigned* request in
~0.01s (`400 MissingAuthenticationToken`) but **hangs until timeout the moment a
well-formed SigV4 `Authorization` header is present** (`AWS4-HMAC-SHA256 Credential=…,
SignedHeaders=…, Signature=…`). boto3 always sends a signed request, so it always
stalled — curl/urllib only worked because they were unsigned. This is a defect in
DynamoDB Local **2.5.2 / Jetty 12.0.8**, not a client misconfiguration; no boto3 option
(timeouts, dummy creds, checksum env vars, aioboto3) can work around it.

### Fix applied
`docker-compose.yml`: `amazon/dynamodb-local:2.5.2` → **`amazon/dynamodb-local:1.21.0`**
(verified: boto3 `list_tables()` returns instantly against 1.21.0). A code comment on the
service warns against bumping back to 2.x.

### Why the original "things to try" did not apply
- Option 1 (`-inMemory`) / Option 3 (env creds) / Option 4 (aioboto3) all leave the
  broken 2.5.2 image in place, so the SigV4 hang remains.
- Option 2 (older image) was the correct lever — 1.21.0 specifically.

---

## 1. (original report, superseded) DynamoDB Local — boto3 `ReadTimeoutError`

### Symptom
`tests/test_storage.py` — all 10 tests skip because `_dynamo_available()` returns `False`.  
Direct boto3 call fails with:
```
ReadTimeoutError: Read timeout on endpoint URL: "http://localhost:8000/"
```

### What is confirmed working
- The container is running and port 8000 is mapped: `0.0.0.0:8000->8000/tcp`
- Raw `curl` from the host machine works:
  ```bash
  curl -s -X POST http://localhost:8000 \
    -H "Content-Type: application/x-amz-json-1.0" \
    -H "X-Amz-Target: DynamoDB_20120810.ListTables" -d '{}'
  # Returns: {"__type":"...MissingAuthenticationToken","Message":"..."}
  ```
- `curl` from inside the container also works.

### What fails
boto3 with dummy credentials (`aws_access_key_id="local"`) and `endpoint_url="http://localhost:8000"` times out on `list_tables()`, even with `connect_timeout=3, read_timeout=5`.

### Likely cause
DynamoDB Local version `2.5.2` with the `-sharedDb -dbPath /data` flags may have a protocol-level incompatibility with how boto3 sends SigV4-signed requests to a non-AWS endpoint. The curl raw request succeeds because it sends unsigned headers; boto3 sends a fully signed request which DynamoDB Local might be stalling on.

### Things already tried
- Added explicit `aws_access_key_id="local", aws_secret_access_key="local"` to bypass credential chain
- Added `botocore.config.Config(connect_timeout=3, read_timeout=5, retries={"max_attempts": 0})`
- Confirmed port is open and DynamoDB Local responds to raw HTTP

### Recommended fixes to try (in order)

**Option 1 — Switch to `-inMemory` flag:**
```yaml
# docker-compose.yml — change command:
command: ["-jar", "DynamoDBLocal.jar", "-inMemory", "-sharedDb"]
# remove the /data volume mount and dynamodb_data volume
```
Then `docker compose down -v && docker compose up -d`.

**Option 2 — Use an older DynamoDB Local image:**
```yaml
image: amazon/dynamodb-local:1.21.0
```
Version 1.x is more permissive with SigV4 validation.

**Option 3 — Add `AWS_DEFAULT_REGION` + dummy env credentials before running tests:**
```bash
AWS_ACCESS_KEY_ID=local AWS_SECRET_ACCESS_KEY=local \
  AWS_DEFAULT_REGION=us-east-1 \
  DYNAMODB_ENDPOINT_URL=http://localhost:8000 \
  pytest tests/test_storage.py -v
```

**Option 4 — Replace boto3 with `aioboto3` for the storage layer:**
Install `aioboto3` and rewrite `storage/dynamo.py` to use native async calls instead of `asyncio.to_thread`. There's a chance the async client handles the local endpoint differently.

---

## 2. DynamoDB Local healthcheck — container shows "unhealthy" — ✅ RESOLVED

### Fix applied
Healthcheck now hits the API root and accepts any HTTP response:
```yaml
test: ["CMD-SHELL", "curl -s -o /dev/null http://localhost:8000 || exit 1"]
```
Note: the suggested `curl -sf … -d '{}'` from the earlier draft does **not** work — the
unsigned request returns HTTP **400** (`MissingAuthenticationToken`), and `-f` makes curl
treat 400 as a failure, so the container would still report unhealthy. Dropping `-f` and
just confirming a response comes back is the correct liveness signal. Container now
reports `healthy`.

---

## 2. (original report, superseded) DynamoDB Local healthcheck — "unhealthy"

### Symptom
```
devbench-dynamodb-local-1   unhealthy   0.0.0.0:8000->8000/tcp
```

### Cause
The healthcheck in `docker-compose.yml` hits `http://localhost:8000/shell`, which is the web UI endpoint. DynamoDB Local 2.5.2 does not serve the `/shell` endpoint by default (it requires the `-sharedDb` flag AND the web shell to be explicitly enabled, or it may have been removed in 2.x).

### Fix
Change the healthcheck to test the actual API endpoint:
```yaml
healthcheck:
  test: ["CMD-SHELL", "curl -sf -X POST http://localhost:8000 -H 'X-Amz-Target: DynamoDB_20120810.ListTables' -H 'Content-Type: application/x-amz-json-1.0' -d '{}' || exit 1"]
  interval: 5s
  timeout: 5s
  retries: 10
```
Note: this will still return HTTP 200 even though the response body contains `MissingAuthenticationToken` — the exit code will be 0, which is sufficient for a health signal.

---

## 3. Unit F tests currently skip in CI (minor)

### Symptom
Without `DYNAMODB_ENDPOINT_URL` set in the environment, `_dynamo_available()` returns `False` immediately and all 10 tests skip (3s, no failures).

### This is expected behaviour — not a bug.
The skip guard exists to avoid blocking CI that doesn't have Docker. When running locally with `docker compose up -d` and the DynamoDB error above is resolved, all tests should run.

To verify the guard works correctly (no false failures):
```bash
pytest tests/test_storage.py -v  # should show 10 skipped, ~3s
```

---

## 4. Follow-on issues exposed by the 1.21.0 downgrade — ✅ RESOLVED

Switching the image surfaced two further blockers, both now fixed:

**4a. Stale SQLite file from 2.5.2.** The persisted `/data/shared-local-instance.db`
written by 2.5.2 is unreadable by 1.21.0's `sqlite4java` (`stopped abnormally,
reincarnating`). Fix: `docker compose rm -f dynamodb-local` + `docker volume rm
devbench_dynamodb_data` once, so 1.21.0 starts a fresh DB. (One-time migration step;
not needed on clean checkouts.)

**4b. `/data` volume permissions (SQLITE error 14, `unable to open database file`).**
1.21.0 runs as uid 1000 (`dynamodblocal`), but the named volume mounts `/data` as
`root:root` with no group/other write, so the process can't create the DB file. Fix:
added `user: root` to the `dynamodb-local` service in `docker-compose.yml`.

---

## 5. Unit G — Instrumentation (CloudWatch) — ✅ NO BLOCKERS

Unit G landed cleanly: 19 new tests passed on the first run and the full suite is
102/102. No runtime errors were hit, but three known pitfalls were designed around up
front and are recorded here so they don't resurface:

**5a. Layering / circular-import risk (pricing duplicated in two places).** Both
`scoring/rubric.py` and the new `instrumentation/metrics.py` need per-token pricing. The
trap is two copies drifting (and the scoring test `test_cost_usd_computed` asserts
anthropic = $18/M+M). Fix: made `instrumentation.metrics.compute_cost_usd` the single
source of truth and had `rubric._cost` delegate to it. The dependency is one-directional
(scoring → instrumentation), matching the build order, so no import cycle. Rates were
kept byte-identical so all 30 scoring tests still pass unchanged.

**5b. Telemetry must never break or block the pipeline.** A failed `put_metric_data`
(CloudWatch outage, throttling) or a missing event loop must not abort a benchmark run.
Fix: `CloudWatchEmitter.emit` wraps boto3 in `try/except` (logs "metrics dropped" and
returns), offloads the blocking call via `asyncio.to_thread`, and emission in
`verify.py` is scheduled with `fire_and_forget`. Verified by
`test_emit_never_raises_on_boto_error`.

**5c. "Task exception was never retrieved" from fire-and-forget.** Scheduling a coroutine
with `create_task` and dropping the handle leaks an unhandled-exception warning if it
raises. Fix: `fire_and_forget` attaches a done-callback that consumes the exception.
Verified by `test_swallows_background_exception`.

**Local-run note:** with no `AWS_ACCESS_KEY_ID` / `AWS_SECRET_ACCESS_KEY` in the
environment, the emitter logs metrics to stdout instead of calling CloudWatch — so
`make run-baseline` needs no AWS setup.

---

## 6. Unit H — FastAPI dashboard — ✅ NO BLOCKERS

Two version-specific gotchas surfaced while wiring the app/tests; both resolved, 7/7
tests pass.

**6a. `httpx.AsyncClient(app=...)` removed in httpx ≥ 0.28.** The old shortcut for
driving an ASGI app in-process is gone. Fix: use the explicit transport —
`httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test")`.
This is the pattern in `tests/test_api.py`.

**6b. Routers mount lazily — naive `app.routes` inspection misleads.** In the installed
FastAPI, `include_router` adds `_IncludedRouter` placeholders to `app.routes` (resolved
at request time) rather than flattening each `APIRoute` immediately. A quick
`[r.path for r in app.routes]` therefore *looks* like `/health` and `/results/*` are
missing. They are not — `health.router.routes` / `results.router.routes` list them, and
a `TestClient`/`AsyncClient` routes to them correctly. No code change; noting it so the
next person doesn't chase a phantom bug.

**6c. Summary endpoint needs a "latest run", but Unit F had no such helper.** Added
`storage.dynamo.scan_all()` + `get_latest_run()` (scan → pick max `run_timestamp` →
filter to that `run_id`). Built on the existing helpers, no new GSI. The table is small
(prompts × providers × runs) so a scan is fine for the dashboard.

---

## 7. Unit I — Containerization & run scripts — ✅ NO BLOCKERS

**7a. Scoring needs the raw provider response, which `run_extraction` discarded.**
`scoring.rubric.score()` requires the `RawResponse` (token usage → cost, `finish_reason`
→ R4 plausibility, latency), but Unit C's `run_extraction` returned only the
`EntityManifest`. Rather than change that signature (16 Unit C tests depend on it), added
`runner.extract.extract_with_raw()` returning `(manifest, raw)`; `run_extraction` now
delegates to it and drops the raw. `runner/pipeline.py` uses the detailed variant. Fully
backward compatible — all prior tests still pass.

**7b. In-container service routing.** Host scripts use `localhost`; the `devbench`
compose service can't. Fix: `env_file: .env` for secrets + an `environment:` block that
overrides `POSTGRES_HOST=postgres`, `DYNAMODB_ENDPOINT_URL=http://dynamodb-local:8000`,
`REDIS_URL=redis://redis:6379`. `DEVBENCH_ENSURE_TABLE=1` makes the app create the
results table on boot so the cold dashboard doesn't 500.

**7c. Dummy AWS creds vs. CloudWatch fallback.** Unit I asked for dummy AWS creds "for
local DynamoDB routing", but those same vars gate Unit G's CloudWatch-vs-stdout switch —
dummy creds would make every run attempt (and fail) real CloudWatch calls. Resolved by
*not* requiring them: `storage/dynamo.py` already injects `local`/`local` internally when
`DYNAMODB_ENDPOINT_URL` is set, so DynamoDB Local works with the AWS vars left blank, and
metrics stay on the clean stdout path. Documented this explicitly in `.env.example`.

---

## 8. Pipeline assumed all three provider keys — ✅ FIXED

**Symptom.** `make run-baseline` (Cat A + B) implicitly attempted all three providers, so
an operator with only a `GEMINI_API_KEY` could not run a real (non-mocked) smoke test:
the Anthropic and OpenAI calls would fail on missing credentials.

**Fix.** Added `runner.pipeline.resolve_providers()` — a provider whose key env var is
blank is now logged and skipped, exactly like Category C when `VOYGR_API_KEY` is absent.
Candidate set precedence: explicit arg → `PROVIDERS` env (comma-separated) → all three.
`run_benchmark(providers=None)` resolves through it; with every key present the result is
the unchanged `["anthropic", "openai", "gemini"]`, so no existing behaviour regressed.
Covered by `tests/test_pipeline.py` (11 tests, incl. the Gemini-only path). Suite:
**120/120**.

---

## 9. Spatial skip guard checked connectivity, not data — ✅ FIXED + CI added

**Symptom (latent).** `tests/test_spatial.py` gated every DB test on `_db_available()`,
which only checked that PostGIS was *reachable*. But the coordinate tests assert against
real OSM geometries (`planet_osm_point`). So any environment with PostGIS up but **no OSM
data loaded** — most importantly a CI service container — would make those tests *run and
fail*, not skip. The GeoJSON validity tests (`ST_IsValid`, no OSM data needed) were
needlessly gated the same way.

**Fix.** Split the guard into two tiers:
- `@requires_db` → PostGIS reachable **and** the `postgis` extension present (enough for
  `ST_IsValid`). Used by the GeoJSON validity tests.
- `@requires_osm` → the above **and** `planet_osm_point` populated. Used by the Cat A
  coordinate tests. Pure-parsing tests are ungated and always run.

Verified against a throwaway empty PostGIS DB (postgis extension, no OSM): **6 passed,
4 skipped** — the GeoJSON tests run for real, only the coordinate tests skip, nothing
fails. With OSM loaded locally, all 10 still pass.

**CI consolidation.** Added `.github/workflows/tests.yml` — a single `pytest tests/` step
with `postgres` + `redis` + `dynamodb-local` service containers, replacing the two
manually-documented test commands. CI loads no OSM extract, so it reports ~116 passed /
4 skipped; an optional `scripts/load_osm.sh` step would light up the remaining 4.

---

## 10. First live run -- three errors on `make run-baseline` -- FIXED 2026-06-20

### 10a. `PYTHONPATH` not set -- `ModuleNotFoundError: No module named 'runner'`

`pyproject.toml` sets `pythonpath = ["."]` for pytest only. Running scripts directly via
`make run-baseline` didn't include the repo root in `sys.path`.

**Fix:** Prepend `PYTHONPATH=.` to the Makefile `run-baseline` and `run-integrated` targets.

---

### 10b. Inline `.env.example` comments picked up as API key values

`.env.example` had inline comments on the same line as blank keys:

```
ANTHROPIC_API_KEY=        # Claude -- get one at console.anthropic.com
```

python-dotenv's inline-comment handling is version-dependent; on this system the comment
was included in the value: `ANTHROPIC_API_KEY="# Claude -- get one at console.anthropic.com"`.
That string is non-empty, so `resolve_providers` treated Anthropic as configured and ran it.
The em dash (`—`) in the comment then caused `'ascii' codec can't encode character
'—' in position 9` when httpx tried to encode it into an Authorization header.

The OpenAI key picked up the comment `# GPT-4o` as its value, which sent a literal comment
string to the API and received a 401.

**Fix:** Rewrote `.env.example` so every comment is on its own line above the variable.
No variable line contains any inline `#` text.

---

### 10c. Gemini wraps JSON in markdown code fences -- all scores 0.0

Gemini 2.5 Flash returned valid JSON wrapped in a code fence:

```
```json
[{"place_name": "...", ...}]
```
```

`json.loads(raw.content)` saw the leading ` ``` ` and raised `JSONDecodeError: Expecting
value: line 1 column 1`. The extractor returned an empty entity list, R0 failed, and every
prompt scored 0.0 (total cost $0.0004 still accrued because the API calls succeeded).

**Fix:** Added `_strip_code_fence()` to `runner/extract.py` using a single compiled regex
(`^```(?:\w+)?\s*\n?(.*?)\n?```\s*$`, DOTALL). Applied in `_parse_structured()` before
`json.loads`. Handles ` ```json `, ` ```geojson `, bare ` ``` `, and no fence (no-op).

---

## 11. Gemini SDK deprecated (`google.generativeai` → `google.genai`) — FIXED 2026-06-20

### Symptom
Every run printed a `FutureWarning` at import time:

```
All support for the `google.generativeai` package has ended. It will no longer be
receiving updates or bug fixes. Please switch to the `google.genai` package.
```

Additionally, the new SDK logs `AFC is enabled with max remote calls: 10` (Automatic
Function Calling noise) for every concurrent request.

### Fix
- `runner/providers/gemini.py` rewritten to use `google.genai` v2.9.0:
  - `import google.generativeai as genai` → `from google import genai; from google.genai import types`
  - `genai.configure(api_key=...)` + `genai.GenerativeModel(...)` → `genai.Client(api_key=...)`
  - `model.generate_content_async(...)` → `client.aio.models.generate_content(model=..., contents=..., config=...)`
  - Google Search grounding: `genai.types.Tool(google_search_retrieval=...)` → `types.Tool(google_search=types.GoogleSearch())`
- `requirements.txt`: `google-generativeai>=0.7.0` → `google-genai>=1.0.0`
- `scoring/rubric.py` `_r4`: added `"STOP"` to the clean-finish set (new SDK returns uppercase enum names; old SDK returned lowercase `"stop"`)
- `scripts/run_baseline.py` + `scripts/run_integrated.py`: `logging.getLogger("google_genai.models").setLevel(logging.WARNING)` silences the AFC noise

---

## Summary table

| Error | Severity | Status |
|-------|----------|--------|
| boto3 ReadTimeoutError on DynamoDB Local (2.5.2 SigV4 hang) | **High** — blocked Unit F tests | ✅ Fixed — pinned image to 1.21.0 |
| DynamoDB container healthcheck failing | Low — cosmetic | ✅ Fixed — `curl -s` on API root |
| Stale 2.5.2 SQLite volume unreadable by 1.21.0 | Medium — exposed by fix | ✅ Fixed — wiped volume once |
| `/data` permissions (uid 1000 vs root volume) | Medium — exposed by fix | ✅ Fixed — `user: root` |
| Unit F tests skip without Docker | Expected | By design |
| Unit G pricing duplicated across rubric + metrics | Low — drift risk | ✅ Prevented — single source in metrics.py |
| Unit G telemetry could block/break pipeline | Medium — design risk | ✅ Prevented — try/except + to_thread + fire_and_forget |
| Unit H `httpx.AsyncClient(app=)` removed in httpx ≥ 0.28 | Low — test wiring | ✅ Fixed — use `ASGITransport` |
| Unit H FastAPI lazy `_IncludedRouter` (phantom missing routes) | Low — cosmetic | ✅ N/A — not a bug; documented |
| Unit H summary needed a "latest run" helper | Low — missing helper | ✅ Added `scan_all` + `get_latest_run` |
| Unit I scoring needs raw response dropped by `run_extraction` | Medium — pipeline gap | ✅ Added `extract_with_raw` (non-breaking) |
| Unit I dummy AWS creds vs CloudWatch fallback | Low — config clash | ✅ Resolved — keep blank; DynamoDB injects local creds |
| Pipeline required all three provider keys (blocked Gemini-only runs) | Medium — blocked live smoke test | ✅ Fixed — `resolve_providers` skips keyless providers + `PROVIDERS` env |
| Spatial guard checked connectivity not OSM data (would fail in CI) | Medium — blocked CI | ✅ Fixed — two-tier `@requires_db`/`@requires_osm` + GitHub Actions workflow |
| `make run-baseline` -- `ModuleNotFoundError: No module named 'runner'` | High — blocked first run | ✅ Fixed — `PYTHONPATH=.` in Makefile |
| `.env.example` inline comments included in key values by python-dotenv | High — caused fake providers + ASCII error | ✅ Fixed — all comments moved to separate lines |
| Gemini wraps JSON in code fences -- `JSONDecodeError`, all scores 0.0 | High — zeroed all Gemini results | ✅ Fixed — `_strip_code_fence()` in `extract.py` before `json.loads` |
| `load_osm.sh` uses `curl` not on system PATH | High — blocked `make setup` | ✅ Fixed — falls back to `wget` if `curl` not found |
| `google.generativeai` deprecated; AFC log noise | Low — warning + noise | ✅ Fixed — migrated to `google.genai` v2.9.0; AFC logger silenced |
| `_r4` didn't recognise `"STOP"` (new SDK returns uppercase) | Medium — R4 scored 3.0 instead of 10.0 | ✅ Fixed — added `"STOP"` to clean-finish set in `scoring/rubric.py` |

**Unit F: 10/10 passing** as of 2026-06-19 (`DYNAMODB_ENDPOINT_URL=http://localhost:8000
AWS_DEFAULT_REGION=us-east-1 pytest tests/test_storage.py -v`).

**Unit G: 19/19 passing** as of 2026-06-19 (`pytest tests/test_instrumentation.py -v`).

**Unit H: 7/7 passing** as of 2026-06-19 (`pytest tests/test_api.py -v`).

**Unit I: containerization + run scripts** complete as of 2026-06-19 — `docker compose
config` validates, scripts import and load prompts (4 baseline / 6 integrated).

Full suite: **109/109**.
