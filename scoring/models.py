from datetime import datetime, timezone
from typing import Optional

from pydantic import BaseModel, Field


class BenchmarkResult(BaseModel):
    # DynamoDB key fields (PK + SK per architecture.md)
    prompt_id: str
    run_timestamp: str = Field(
        default_factory=lambda: datetime.now(timezone.utc).isoformat()
    )

    # Identity
    run_id: str
    category: str        # "A" | "B" | "C"
    provider: str        # "anthropic" | "openai" | "gemini"
    search_config: bool = False

    # R0 gate — must be True for any non-zero scores
    r0_pass: bool

    # Rubric dimensions (raw, pre-penalty)
    r1_score: float = 0.0   # /20  completeness
    r2_score: float = 0.0   # /40  foundational accuracy
    r3_score: float = 0.0   # /30  constraint fidelity
    r4_score: float = 0.0   # /10  plausibility

    # Post-penalty total, capped at 100
    total_score: float = 0.0

    # Penalty accounting
    fatally_flawed_count: int = 0
    voygr_caught_count: int = 0   # Category C only; 0 for A and B

    # Performance
    latency_ms: float = 0.0
    cost_usd: float = 0.0
