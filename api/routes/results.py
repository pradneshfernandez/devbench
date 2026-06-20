"""
Results endpoints — translate stored BenchmarkResult rows into VOYGR-format reports.

All handlers are async and call the Unit F storage helpers (non-blocking; boto3 is
offloaded inside storage/dynamo.py). Aggregation is done in pure helper functions so it
can be unit-tested without a running DynamoDB.
"""
from __future__ import annotations

from typing import Optional

from fastapi import APIRouter, Query

from api.models import (
    LongitudinalPoint,
    LongitudinalReport,
    ProviderCategoryScore,
    SummaryReport,
    VoygrImpactByProvider,
    VoygrImpactReport,
)
from storage import dynamo

router = APIRouter(prefix="/results", tags=["results"])


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _avg(values: list[float]) -> float:
    return round(sum(values) / len(values), 4) if values else 0.0


def build_summary(rows: list[dict]) -> SummaryReport:
    """Aggregate result rows into a per-provider × per-category breakdown."""
    cells: dict[tuple[str, str], list[dict]] = {}
    for r in rows:
        key = (r.get("provider", "unknown"), r.get("category", "?"))
        cells.setdefault(key, []).append(r)

    breakdown: list[ProviderCategoryScore] = []
    for (provider, category), group in sorted(cells.items()):
        n = len(group)
        breakdown.append(
            ProviderCategoryScore(
                provider=provider,
                category=category,
                n_prompts=n,
                r0_pass_rate=round(sum(1 for g in group if g.get("r0_pass")) / n, 4),
                avg_r1=_avg([g.get("r1_score", 0.0) for g in group]),
                avg_r2=_avg([g.get("r2_score", 0.0) for g in group]),
                avg_r3=_avg([g.get("r3_score", 0.0) for g in group]),
                avg_r4=_avg([g.get("r4_score", 0.0) for g in group]),
                avg_total_score=_avg([g.get("total_score", 0.0) for g in group]),
                avg_latency_ms=_avg([g.get("latency_ms", 0.0) for g in group]),
                total_cost_usd=round(sum(g.get("cost_usd", 0.0) for g in group), 6),
                fatally_flawed_count=sum(int(g.get("fatally_flawed_count", 0)) for g in group),
            )
        )

    latest = max(rows, key=lambda r: r.get("run_timestamp", ""), default=None)
    return SummaryReport(
        run_id=latest.get("run_id") if latest else None,
        run_timestamp=latest.get("run_timestamp") if latest else None,
        n_results=len(rows),
        breakdown=breakdown,
    )


def build_voygr_impact(rows: list[dict]) -> VoygrImpactReport:
    """Compute the fatal-flaw catch rate and cost-per-caught-error for Category C."""
    cat_c = [r for r in rows if r.get("category") == "C"]

    by_provider_rows: dict[str, list[dict]] = {}
    for r in cat_c:
        by_provider_rows.setdefault(r.get("provider", "unknown"), []).append(r)

    by_provider: list[VoygrImpactByProvider] = []
    for provider, group in sorted(by_provider_rows.items()):
        flawed = sum(int(g.get("fatally_flawed_count", 0)) for g in group)
        caught = sum(int(g.get("voygr_caught_count", 0)) for g in group)
        cost = round(sum(g.get("cost_usd", 0.0) for g in group), 6)
        by_provider.append(
            VoygrImpactByProvider(
                provider=provider,
                n_prompts=len(group),
                fatally_flawed_count=flawed,
                voygr_caught_count=caught,
                uncaught_flaws=flawed - caught,
                catch_rate=round(caught / flawed, 4) if flawed else 0.0,
                total_cost_usd=cost,
                avg_latency_ms=_avg([g.get("latency_ms", 0.0) for g in group]),
                cost_per_caught_error_usd=round(cost / caught, 6) if caught else None,
            )
        )

    total_flawed = sum(p.fatally_flawed_count for p in by_provider)
    total_caught = sum(p.voygr_caught_count for p in by_provider)
    total_cost = round(sum(p.total_cost_usd for p in by_provider), 6)
    latest = max(cat_c, key=lambda r: r.get("run_timestamp", ""), default=None)

    return VoygrImpactReport(
        run_id=latest.get("run_id") if latest else None,
        by_provider=by_provider,
        total_fatally_flawed=total_flawed,
        total_voygr_caught=total_caught,
        overall_catch_rate=round(total_caught / total_flawed, 4) if total_flawed else 0.0,
        total_cost_usd=total_cost,
        cost_per_caught_error_usd=round(total_cost / total_caught, 6) if total_caught else None,
    )


def build_longitudinal(
    rows: list[dict], provider: str, category: str
) -> LongitudinalReport:
    points = [
        LongitudinalPoint(
            run_id=r.get("run_id", ""),
            run_timestamp=r.get("run_timestamp", ""),
            total_score=r.get("total_score", 0.0),
            r0_pass=bool(r.get("r0_pass", False)),
            latency_ms=r.get("latency_ms", 0.0),
            cost_usd=r.get("cost_usd", 0.0),
            fatally_flawed_count=int(r.get("fatally_flawed_count", 0)),
            voygr_caught_count=int(r.get("voygr_caught_count", 0)),
        )
        for r in sorted(rows, key=lambda r: r.get("run_timestamp", ""))
    ]
    return LongitudinalReport(
        provider=provider,
        category=category,
        n_points=len(points),
        points=points,
    )


# ---------------------------------------------------------------------------
# Endpoints
# ---------------------------------------------------------------------------

@router.get("/summary", response_model=SummaryReport)
async def results_summary() -> SummaryReport:
    """Per-provider, per-category breakdown of the most recent run."""
    rows = await dynamo.get_latest_run()
    return build_summary(rows)


@router.get("/longitudinal", response_model=LongitudinalReport)
async def results_longitudinal(
    provider: str = Query(..., description="anthropic | openai | gemini"),
    category: str = Query(..., description="A | B | C"),
    start_date: str = Query("0000", description="ISO 8601 lower bound (inclusive)"),
    end_date: str = Query("9999", description="ISO 8601 upper bound (inclusive)"),
) -> LongitudinalReport:
    """Time-series performance for a (provider, category) pair within a date range."""
    rows = await dynamo.get_longitudinal(provider, category, start_date, end_date)
    report = build_longitudinal(rows, provider, category)
    report.start_date = start_date
    report.end_date = end_date
    return report


@router.get("/voygr-impact", response_model=VoygrImpactReport)
async def results_voygr_impact() -> VoygrImpactReport:
    """Core value metric: VOYGR fatal-flaw catch rate and cost-per-caught-error (Cat C)."""
    rows = await dynamo.get_latest_run()
    return build_voygr_impact(rows)
