---
paths:
  - "scoring/**/*.py"
---

# Scoring rules

The rubric in scoring/rubric.py implements VOYGR's published methodology exactly.

- R0 is a gate (bool), not a score. If R0 fails, return total_score = 0 immediately.
- R2 is the most important dimension (40 pts). A single fatal flaw zeros the entity's
  entire R2 contribution — not just reduces it.
- Fatal flaw definition: fabricated place, permanently closed venue, wrong location
  (different neighbourhood or city), or wrong category (entirely different business type).
- Apply penalty.py AFTER computing raw scores, not before.
- voygr_caught_count (Category C only): count of fatal flaws where VOYGR API returned
  not_exists or closed. Only set this field for category = "batch_poi".
- total_score field = R1 + R2 + R3 + R4, capped at 100.
