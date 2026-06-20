"""
Unit tests for the scoring engine — rubric.py and penalty.py.
No live services needed: all inputs are constructed in-memory.
"""
import pytest

from prompts.schema import Category, Prompt
from runner.models import (
    Entity,
    EntityManifest,
    EntityVerificationResult,
    ManifestVerification,
    RawResponse,
)
from scoring.models import BenchmarkResult
from scoring.penalty import apply_hallucination_penalty
from scoring.rubric import _r1, _r2, _r3, _r4, score


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _prompt(category: Category = Category.A, expected: int = 5, search: bool = False) -> Prompt:
    return Prompt(
        prompt_id="test-p",
        category=category,
        text="(test)",
        expected_count=expected,
        search=search,
    )


def _raw(finish_reason: str = "stop", input_t: int = 100, output_t: int = 200) -> RawResponse:
    return RawResponse(
        provider="anthropic",
        prompt_id="test-p",
        content="",
        finish_reason=finish_reason,
        input_tokens=input_t,
        output_tokens=output_t,
        latency_ms=1000.0,
    )


def _entity(name: str = "Place", addr: str = "123 Main", lat=37.7, lng=-122.4) -> Entity:
    return Entity(place_name=name, address=addr, claimed_lat=lat, claimed_lng=lng)


def _er(
    idx: int = 0,
    name: str = "Place",
    passed: bool = True,
    fatal: bool = False,
    voygr_caught: bool = False,
) -> EntityVerificationResult:
    return EntityVerificationResult(
        entity_index=idx,
        place_name=name,
        passed=passed,
        fatal_flaw=fatal,
        voygr_caught=voygr_caught,
    )


def _manifest(
    entities: list[Entity],
    category: str = "A",
    source: str = "",
) -> EntityManifest:
    return EntityManifest(
        prompt_id="test-p",
        provider="anthropic",
        category=category,
        entities=entities,
        source_content=source,
    )


def _verification(
    results: list[EntityVerificationResult],
    category: str = "A",
    skipped: bool = False,
) -> ManifestVerification:
    return ManifestVerification(
        prompt_id="test-p",
        provider="anthropic",
        category=category,
        entity_results=results,
        skipped=skipped,
    )


# ---------------------------------------------------------------------------
# apply_hallucination_penalty
# ---------------------------------------------------------------------------

class TestHallucinationPenalty:
    def test_no_fatal_flaws_unchanged(self):
        assert apply_hallucination_penalty(80.0, n=5, fatally_flawed=0) == 80.0

    def test_zero_entities_returns_zero(self):
        assert apply_hallucination_penalty(50.0, n=0, fatally_flawed=0) == 0.0

    def test_voygr_example(self):
        # Architecture doc example: 5 places, 1 fatal flaw → factor = 5/6
        raw = 100.0  # max possible
        result = apply_hallucination_penalty(raw, n=5, fatally_flawed=1)
        assert result == pytest.approx(100 * 5 / 6, rel=1e-4)

    def test_all_fatal_flaws(self):
        # All 3 entities fatal → factor = 3/6 = 0.5
        result = apply_hallucination_penalty(60.0, n=3, fatally_flawed=3)
        assert result == pytest.approx(60.0 * 0.5)

    def test_penalty_applied_after_not_before(self):
        # 5 entities, 1 fatal flaw: raw R2 = 4*(40/5) = 32, not 4*(40/6)
        raw_r2 = _r2(5, [_er(i, fatal=(i == 4)) for i in range(5)])
        assert raw_r2 == pytest.approx(32.0)  # 4 entities × 8 pts each


# ---------------------------------------------------------------------------
# R0 gate
# ---------------------------------------------------------------------------

class TestR0Gate:
    def test_r0_fails_on_zero_entities(self):
        result = score(
            manifest=_manifest([]),
            verification=_verification([]),
            raw_response=_raw(),
            prompt=_prompt(),
        )
        assert result.r0_pass is False
        assert result.total_score == 0.0
        assert result.r1_score == 0.0
        assert result.r2_score == 0.0
        assert result.r3_score == 0.0
        assert result.r4_score == 0.0

    def test_r0_passes_with_one_entity(self):
        entities = [_entity()]
        ers = [_er(0, passed=True)]
        result = score(
            manifest=_manifest(entities),
            verification=_verification(ers),
            raw_response=_raw(),
            prompt=_prompt(expected=1),
        )
        assert result.r0_pass is True
        assert result.total_score > 0


# ---------------------------------------------------------------------------
# R1 — completeness
# ---------------------------------------------------------------------------

class TestR1:
    def test_exact_count(self):
        assert _r1(5, 5) == pytest.approx(20.0)

    def test_partial_count(self):
        assert _r1(3, 5) == pytest.approx(12.0)

    def test_over_count_capped(self):
        assert _r1(8, 5) == pytest.approx(20.0)

    def test_zero_actual(self):
        assert _r1(0, 5) == pytest.approx(0.0)


# ---------------------------------------------------------------------------
# R2 — foundational accuracy
# ---------------------------------------------------------------------------

class TestR2:
    def test_all_pass(self):
        n = 5
        results = [_er(i) for i in range(n)]
        assert _r2(n, results) == pytest.approx(40.0)

    def test_one_fatal_flaw_zeros_entity(self):
        # 5 entities, 1 fatal → R2 = 4 × (40/5) = 32, NOT 40 × (4/5) = 32
        # (both happen to equal 32 but the mechanism matters)
        results = [_er(i, fatal=(i == 0)) for i in range(5)]
        assert _r2(5, results) == pytest.approx(32.0)

    def test_all_fatal_flaws(self):
        results = [_er(i, fatal=True) for i in range(4)]
        assert _r2(4, results) == pytest.approx(0.0)

    def test_zero_entities(self):
        assert _r2(0, []) == pytest.approx(0.0)

    def test_single_fatal_flaw_zeros_exactly_that_entity(self):
        # With n=1, one fatal flaw → R2 = 0 (the single entity's contribution is zeroed)
        results = [_er(0, fatal=True)]
        assert _r2(1, results) == pytest.approx(0.0)


# ---------------------------------------------------------------------------
# R3 — constraint fidelity
# ---------------------------------------------------------------------------

class TestR3:
    def test_cat_a_all_complete(self):
        entities = [_entity() for _ in range(3)]
        results = [_er(i) for i in range(3)]
        r3 = _r3(Category.A, _manifest(entities, "A"), results)
        assert r3 == pytest.approx(30.0)

    def test_cat_a_missing_coords(self):
        entities = [
            Entity(place_name="P1", address="Addr", claimed_lat=None, claimed_lng=None),
            _entity("P2"),
        ]
        results = [_er(0, fatal=True), _er(1)]
        r3 = _r3(Category.A, _manifest(entities, "A"), results)
        assert r3 == pytest.approx(15.0)  # 1/2 complete

    def test_cat_b_all_pass(self):
        entities = [_entity()]
        results = [_er(0, passed=True)]
        r3 = _r3(Category.B, _manifest(entities, "B"), results)
        assert r3 == pytest.approx(30.0)

    def test_cat_b_geojson_fails(self):
        entities = [_entity()]
        results = [_er(0, passed=False, fatal=True)]
        r3 = _r3(Category.B, _manifest(entities, "B"), results)
        assert r3 == pytest.approx(0.0)

    def test_cat_c_missing_address(self):
        entities = [
            Entity(place_name="Good Place", address="123 Main"),
            Entity(place_name="No Address", address=""),
        ]
        results = [_er(0), _er(1)]
        r3 = _r3(Category.C, _manifest(entities, "C"), results)
        assert r3 == pytest.approx(15.0)  # 1/2 complete


# ---------------------------------------------------------------------------
# R4 — plausibility
# ---------------------------------------------------------------------------

class TestR4:
    def test_normal_finish(self):
        assert _r4("stop") == 10.0
        assert _r4("end_turn") == 10.0

    def test_truncated_finish(self):
        assert _r4("MAX_TOKENS") == 5.0

    def test_other_finish(self):
        assert _r4("RECITATION") == 3.0
        assert _r4("SAFETY") == 3.0


# ---------------------------------------------------------------------------
# Full score() — integration
# ---------------------------------------------------------------------------

class TestScoreIntegration:
    def test_perfect_score_no_penalty(self):
        n = 5
        entities = [_entity(f"P{i}") for i in range(n)]
        ers = [_er(i) for i in range(n)]
        result = score(
            manifest=_manifest(entities),
            verification=_verification(ers),
            raw_response=_raw("stop"),
            prompt=_prompt(expected=n),
        )
        assert result.r0_pass is True
        assert result.r1_score == pytest.approx(20.0)
        assert result.r2_score == pytest.approx(40.0)
        assert result.r3_score == pytest.approx(30.0)
        assert result.r4_score == pytest.approx(10.0)
        assert result.total_score == pytest.approx(100.0)
        assert result.fatally_flawed_count == 0

    def test_penalty_applied_after_raw_scores(self):
        # 5 entities, 1 fatal flaw
        n = 5
        entities = [_entity(f"P{i}") for i in range(n)]
        ers = [_er(i, fatal=(i == 4), passed=(i != 4)) for i in range(n)]
        result = score(
            manifest=_manifest(entities),
            verification=_verification(ers),
            raw_response=_raw("stop"),
            prompt=_prompt(expected=n),
        )
        # Raw: R1=20, R2=32, R3=30 (all 5 have coords+addr — R3 checks attributes, not validity),
        # R4=10 → raw_total=92. Penalty factor: 5/6 → total ≈ 76.67
        assert result.fatally_flawed_count == 1
        assert result.total_score == pytest.approx(92.0 * 5 / 6, abs=0.1)

    def test_voygr_caught_count_only_for_cat_c(self):
        entities = [_entity()]
        ers_a = [_er(0, fatal=True, voygr_caught=True)]
        result_a = score(
            manifest=_manifest(entities, "A"),
            verification=_verification(ers_a, "A"),
            raw_response=_raw(),
            prompt=_prompt(Category.A, expected=1),
        )
        assert result_a.voygr_caught_count == 0

        ers_c = [_er(0, fatal=True, voygr_caught=True)]
        result_c = score(
            manifest=_manifest(entities, "C"),
            verification=_verification(ers_c, "C"),
            raw_response=_raw(),
            prompt=_prompt(Category.C, expected=1),
        )
        assert result_c.voygr_caught_count == 1

    def test_truncated_response_reduces_r4(self):
        entities = [_entity()]
        ers = [_er(0)]
        result = score(
            manifest=_manifest(entities),
            verification=_verification(ers),
            raw_response=_raw("MAX_TOKENS"),
            prompt=_prompt(expected=1),
        )
        assert result.r4_score == pytest.approx(5.0)
        assert result.total_score < 100.0

    def test_cost_usd_computed(self):
        entities = [_entity()]
        ers = [_er(0)]
        result = score(
            manifest=_manifest(entities),
            verification=_verification(ers),
            raw_response=_raw(input_t=1_000_000, output_t=1_000_000),
            prompt=_prompt(expected=1),
        )
        # anthropic: $3/M input + $15/M output = $18 total
        assert result.cost_usd == pytest.approx(18.0, rel=1e-4)

    def test_total_score_capped_at_100(self):
        # Edge case: floating point could push above 100
        entities = [_entity()]
        ers = [_er(0)]
        result = score(
            manifest=_manifest(entities),
            verification=_verification(ers),
            raw_response=_raw("stop"),
            prompt=_prompt(expected=1),
        )
        assert result.total_score <= 100.0
