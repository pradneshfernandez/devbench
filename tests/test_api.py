"""
Unit H — FastAPI dashboard tests.

The storage layer (storage/dynamo.py) is mocked to return static BenchmarkResult rows,
so these run with no DynamoDB, no AWS, and no network. Async transport via
httpx.AsyncClient + ASGITransport targeting the real app.
"""
import httpx
import pytest

from api.main import app
from api.models import SummaryReport, VoygrImpactReport
from scoring.models import BenchmarkResult
from storage import dynamo


# ---------------------------------------------------------------------------
# Fixtures — static result rows (as storage would return them: plain dicts)
# ---------------------------------------------------------------------------

def _row(**kw) -> dict:
    base = dict(
        prompt_id="p", run_id="run-latest", run_timestamp="2026-06-19T10:00:00+00:00",
        category="A", provider="anthropic", search_config=False, r0_pass=True,
        r1_score=18.0, r2_score=36.0, r3_score=27.0, r4_score=10.0, total_score=85.0,
        fatally_flawed_count=0, voygr_caught_count=0, latency_ms=100.0, cost_usd=0.02,
    )
    base.update(kw)
    return BenchmarkResult(**base).model_dump()


LATEST_RUN = [
    # Category A
    _row(prompt_id="geo-001", provider="anthropic", category="A", total_score=85.0, cost_usd=0.02),
    _row(prompt_id="geo-001", provider="openai", category="A", total_score=70.0, cost_usd=0.03,
         r0_pass=True),
    # Category C — the VOYGR-impact data
    _row(prompt_id="poi-001", provider="anthropic", category="C", total_score=60.0,
         fatally_flawed_count=2, voygr_caught_count=2, cost_usd=0.04, latency_ms=120.0),
    _row(prompt_id="poi-001", provider="openai", category="C", total_score=50.0,
         fatally_flawed_count=3, voygr_caught_count=1, cost_usd=0.06, latency_ms=200.0),
]


@pytest.fixture(autouse=True)
def _mock_storage(monkeypatch):
    async def _get_latest_run():
        return list(LATEST_RUN)

    async def _get_longitudinal(provider, category, start, end):
        return [
            r for r in LATEST_RUN
            if r["provider"] == provider and r["category"] == category
        ]

    monkeypatch.setattr(dynamo, "get_latest_run", _get_latest_run)
    monkeypatch.setattr(dynamo, "get_longitudinal", _get_longitudinal)


@pytest.fixture
async def client():
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as c:
        yield c


# ---------------------------------------------------------------------------
# Health
# ---------------------------------------------------------------------------

async def test_health(client):
    resp = await client.get("/health")
    assert resp.status_code == 200
    assert resp.json()["status"] == "ok"


# ---------------------------------------------------------------------------
# Summary — schema adherence + VOYGR report format
# ---------------------------------------------------------------------------

async def test_summary_schema_and_format(client):
    resp = await client.get("/results/summary")
    assert resp.status_code == 200

    # Strict schema adherence — must validate against the Pydantic model.
    report = SummaryReport.model_validate(resp.json())

    assert report.run_id == "run-latest"
    assert report.n_results == 4
    # Per-provider × per-category breakdown: 2 providers × 2 categories = 4 cells
    assert len(report.breakdown) == 4

    cells = {(c.provider, c.category): c for c in report.breakdown}
    assert set(cells) == {
        ("anthropic", "A"), ("anthropic", "C"),
        ("openai", "A"), ("openai", "C"),
    }
    anthro_a = cells[("anthropic", "A")]
    assert anthro_a.n_prompts == 1
    assert anthro_a.avg_total_score == pytest.approx(85.0)
    assert anthro_a.r0_pass_rate == pytest.approx(1.0)


async def test_summary_aggregates_means(client):
    resp = await client.get("/results/summary")
    cells = {(c["provider"], c["category"]): c for c in resp.json()["breakdown"]}
    # anthropic Cat C: single row, cost 0.04, latency 120
    c_cell = cells[("anthropic", "C")]
    assert c_cell["total_cost_usd"] == pytest.approx(0.04)
    assert c_cell["avg_latency_ms"] == pytest.approx(120.0)
    assert c_cell["fatally_flawed_count"] == 2


# ---------------------------------------------------------------------------
# VOYGR impact — delta between unverified flaws and caught flaws
# ---------------------------------------------------------------------------

async def test_voygr_impact_delta_and_catch_rate(client):
    resp = await client.get("/results/voygr-impact")
    assert resp.status_code == 200
    report = VoygrImpactReport.model_validate(resp.json())

    by_provider = {p.provider: p for p in report.by_provider}
    # Only Category C providers appear
    assert set(by_provider) == {"anthropic", "openai"}

    anthro = by_provider["anthropic"]
    assert anthro.fatally_flawed_count == 2
    assert anthro.voygr_caught_count == 2
    assert anthro.uncaught_flaws == 0          # 2 - 2
    assert anthro.catch_rate == pytest.approx(1.0)
    assert anthro.cost_per_caught_error_usd == pytest.approx(0.02)  # 0.04 / 2

    openai = by_provider["openai"]
    assert openai.fatally_flawed_count == 3
    assert openai.voygr_caught_count == 1
    assert openai.uncaught_flaws == 2          # 3 - 1  ← the core delta
    assert openai.catch_rate == pytest.approx(1 / 3, rel=1e-3)
    assert openai.cost_per_caught_error_usd == pytest.approx(0.06)  # 0.06 / 1

    # Roll-ups
    assert report.total_fatally_flawed == 5
    assert report.total_voygr_caught == 3
    assert report.overall_catch_rate == pytest.approx(0.6)
    assert report.total_cost_usd == pytest.approx(0.10)
    assert report.cost_per_caught_error_usd == pytest.approx(0.10 / 3, rel=1e-4)


async def test_voygr_impact_excludes_non_cat_c(client):
    resp = await client.get("/results/voygr-impact")
    # Cat A rows have voygr_caught_count=0; they must not leak into the impact totals.
    assert resp.json()["total_voygr_caught"] == 3


# ---------------------------------------------------------------------------
# Longitudinal
# ---------------------------------------------------------------------------

async def test_longitudinal(client):
    resp = await client.get(
        "/results/longitudinal",
        params={"provider": "anthropic", "category": "C"},
    )
    assert resp.status_code == 200
    body = resp.json()
    assert body["provider"] == "anthropic"
    assert body["category"] == "C"
    assert body["n_points"] == 1
    assert body["points"][0]["voygr_caught_count"] == 2


async def test_longitudinal_requires_params(client):
    resp = await client.get("/results/longitudinal")
    assert resp.status_code == 422  # missing required provider/category
