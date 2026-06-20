"""
VOYGR R0–R4 scoring rubric. Weights are fixed — do not change them.

R0 /bool  Execution gate — did the model return a usable response?
R1 /20    Completeness — right count, right format
R2 /40    Foundational accuracy — places exist, coordinates correct
R3 /30    Constraint fidelity — matches what was asked
R4 /10    Plausibility — would a developer trust this?

total_score = R1 + R2 + R3 + R4, capped at 100, THEN penalised.
"""
from __future__ import annotations

import uuid
from datetime import datetime, timezone
from typing import Optional

from instrumentation.metrics import compute_cost_usd
from prompts.schema import Category, Prompt
from runner.models import EntityManifest, EntityVerificationResult, ManifestVerification, RawResponse
from scoring.models import BenchmarkResult
from scoring.penalty import apply_hallucination_penalty


def score(
    manifest: EntityManifest,
    verification: ManifestVerification,
    raw_response: RawResponse,
    prompt: Prompt,
    run_id: Optional[str] = None,
) -> BenchmarkResult:
    """Compute BenchmarkResult from extraction + verification outputs."""
    run_id = run_id or str(uuid.uuid4())
    n = len(manifest.entities)
    results = verification.entity_results

    # ------------------------------------------------------------------
    # R0 — gate
    # ------------------------------------------------------------------
    r0_pass = n > 0

    if not r0_pass:
        return BenchmarkResult(
            prompt_id=manifest.prompt_id,
            run_id=run_id,
            category=manifest.category,
            provider=manifest.provider,
            search_config=prompt.search,
            r0_pass=False,
            latency_ms=raw_response.latency_ms,
            cost_usd=_cost(manifest.provider, raw_response),
        )

    category = Category(manifest.category)
    fatally_flawed = sum(1 for er in results if er.fatal_flaw)

    # ------------------------------------------------------------------
    # R1 — completeness (0–20)
    # ------------------------------------------------------------------
    r1 = _r1(n, prompt.expected_count)

    # ------------------------------------------------------------------
    # R2 — foundational accuracy (0–40)
    # Each fatal flaw zeros that entity's entire R2 contribution.
    # ------------------------------------------------------------------
    r2 = _r2(n, results)

    # ------------------------------------------------------------------
    # R3 — constraint fidelity (0–30)
    # Proxy: fraction of entities with all required attributes present.
    # ------------------------------------------------------------------
    r3 = _r3(category, manifest, results)

    # ------------------------------------------------------------------
    # R4 — plausibility (0–10)
    # ------------------------------------------------------------------
    r4 = _r4(raw_response.finish_reason)

    # ------------------------------------------------------------------
    # Penalty applied AFTER raw scores are summed
    # ------------------------------------------------------------------
    raw_total = r1 + r2 + r3 + r4
    penalised = apply_hallucination_penalty(raw_total, n, fatally_flawed)
    total_score = min(round(penalised, 2), 100.0)

    # ------------------------------------------------------------------
    # voygr_caught_count — Category C only
    # ------------------------------------------------------------------
    voygr_caught = (
        sum(1 for er in results if er.voygr_caught)
        if category == Category.C
        else 0
    )

    return BenchmarkResult(
        prompt_id=manifest.prompt_id,
        run_id=run_id,
        category=manifest.category,
        provider=manifest.provider,
        search_config=prompt.search,
        r0_pass=True,
        r1_score=round(r1, 4),
        r2_score=round(r2, 4),
        r3_score=round(r3, 4),
        r4_score=round(r4, 4),
        total_score=total_score,
        fatally_flawed_count=fatally_flawed,
        voygr_caught_count=voygr_caught,
        latency_ms=raw_response.latency_ms,
        cost_usd=_cost(manifest.provider, raw_response),
    )


# ---------------------------------------------------------------------------
# Dimension implementations
# ---------------------------------------------------------------------------

def _r1(actual: int, expected: int) -> float:
    """Completeness: fraction of requested entities returned, scaled to 20."""
    if expected <= 0:
        return 20.0
    return (min(actual, expected) / expected) * 20.0


def _r2(n: int, results: list[EntityVerificationResult]) -> float:
    """Foundational accuracy: each non-fatal entity earns 40/n points."""
    if n == 0:
        return 0.0
    per_entity = 40.0 / n
    return sum(per_entity for er in results if not er.fatal_flaw)


def _r3(
    category: Category,
    manifest: EntityManifest,
    results: list[EntityVerificationResult],
) -> float:
    """
    Constraint fidelity: fraction of entities with all required attributes.
    Cat A requires place_name + address + coordinates.
    Cat B requires the overall GeoJSON to be valid.
    Cat C requires place_name + non-empty address.
    """
    n = len(manifest.entities)
    if n == 0:
        return 0.0

    if category == Category.B:
        # GeoJSON is whole-response — pass/fail applies to all entities
        all_pass = all(not er.fatal_flaw for er in results)
        return 30.0 if all_pass else 0.0

    complete = 0
    for entity in manifest.entities:
        if category == Category.A:
            has_all = (
                bool(entity.place_name)
                and bool(entity.address)
                and entity.claimed_lat is not None
                and entity.claimed_lng is not None
            )
        else:  # Category C
            has_all = bool(entity.place_name) and bool(entity.address)
        if has_all:
            complete += 1

    return (complete / n) * 30.0


def _r4(finish_reason: str) -> float:
    """Plausibility: penalise truncated or abnormal completions."""
    if finish_reason in ("stop", "end_turn", "STOP"):
        return 10.0
    if finish_reason == "MAX_TOKENS":
        return 5.0
    return 3.0


# ---------------------------------------------------------------------------
# Cost helper
# ---------------------------------------------------------------------------

def _cost(provider: str, raw: RawResponse) -> float:
    # Pricing lives in instrumentation.metrics (single source of truth).
    return compute_cost_usd(provider, raw.input_tokens, raw.output_tokens)
