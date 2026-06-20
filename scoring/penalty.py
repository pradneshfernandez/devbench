"""
VOYGR hallucination penalty (Section 7, Q1 2026 report).

Fatally flawed entities count 2× in the denominator — they appear once in the
normal count and once as an additional penalty term. This means a benchmark with
5 entities and 1 fatal flaw scores as if there were 6 entities total.

Example: 5 places, 1 fatal flaw → penalty_factor = 5/6 ≈ 0.833
  raw_total = 86  →  penalized = 86 × 5/6 ≈ 71.7

DO NOT soften or skip this penalty. The formula must match VOYGR's methodology exactly.
"""


def apply_hallucination_penalty(
    raw_score: float,
    n: int,
    fatally_flawed: int,
) -> float:
    """
    Return raw_score scaled by n / (n + fatally_flawed).

    No penalty when there are no fatal flaws (factor = 1.0).
    Returns 0.0 when n == 0.
    """
    if n == 0:
        return 0.0
    if fatally_flawed == 0:
        return round(raw_score, 4)
    factor = n / (n + fatally_flawed)
    return round(raw_score * factor, 4)
