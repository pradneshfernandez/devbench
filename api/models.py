"""
Pydantic response models for the DevBench results API.

These drive the auto-generated OpenAPI schema and mirror VOYGR's published report
format: per-provider / per-category score breakdowns, longitudinal score series, and
the VOYGR impact report (fatal-flaw catch rate, latency, cost-per-caught-error).
"""
from __future__ import annotations

from typing import Optional

from pydantic import BaseModel, Field


# ---------------------------------------------------------------------------
# Summary report — per provider × category
# ---------------------------------------------------------------------------

class ProviderCategoryScore(BaseModel):
    provider: str
    category: str

    n_prompts: int = Field(..., description="Number of scored prompts in this cell")
    r0_pass_rate: float = Field(..., description="Fraction of prompts that passed the R0 gate")

    # Mean rubric dimensions (raw, pre-penalty) across the cell
    avg_r1: float
    avg_r2: float
    avg_r3: float
    avg_r4: float
    avg_total_score: float = Field(..., description="Mean post-penalty total (out of 100)")

    avg_latency_ms: float
    total_cost_usd: float
    fatally_flawed_count: int


class SummaryReport(BaseModel):
    run_id: Optional[str] = None
    run_timestamp: Optional[str] = None
    n_results: int
    breakdown: list[ProviderCategoryScore]


# ---------------------------------------------------------------------------
# Longitudinal report — scores over time
# ---------------------------------------------------------------------------

class LongitudinalPoint(BaseModel):
    run_id: str
    run_timestamp: str
    total_score: float
    r0_pass: bool
    latency_ms: float
    cost_usd: float
    fatally_flawed_count: int
    voygr_caught_count: int


class LongitudinalReport(BaseModel):
    provider: str
    category: str
    start_date: Optional[str] = None
    end_date: Optional[str] = None
    n_points: int
    points: list[LongitudinalPoint]


# ---------------------------------------------------------------------------
# VOYGR impact report — Category C only
# ---------------------------------------------------------------------------

class VoygrImpactByProvider(BaseModel):
    provider: str
    n_prompts: int

    # "Before" verification: how many entities were actually fatally flawed.
    fatally_flawed_count: int
    # "After" verification: how many of those VOYGR flagged.
    voygr_caught_count: int
    # Delta — flaws that would have shipped undetected without VOYGR.
    uncaught_flaws: int

    catch_rate: float = Field(..., description="voygr_caught / fatally_flawed (0–1)")
    total_cost_usd: float
    avg_latency_ms: float
    cost_per_caught_error_usd: Optional[float] = Field(
        None, description="total_cost / voygr_caught; None when nothing was caught"
    )


class VoygrImpactReport(BaseModel):
    category: str = "C"
    run_id: Optional[str] = None
    by_provider: list[VoygrImpactByProvider]

    # Roll-ups across all providers — the headline numbers for the README.
    total_fatally_flawed: int
    total_voygr_caught: int
    overall_catch_rate: float
    total_cost_usd: float
    cost_per_caught_error_usd: Optional[float] = None
