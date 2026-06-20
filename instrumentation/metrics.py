"""
Operational telemetry for DevBench — cost computation and metric emission.

This is the single source of truth for per-token pricing (rubric.py delegates here)
and the only module that talks to CloudWatch. Every emitter is async and non-blocking:
boto3's blocking ``put_metric_data`` is offloaded with ``asyncio.to_thread``, and if AWS
credentials are absent the emitter falls back to logging to stdout so the benchmark stays
trivially runnable on a laptop.

All data crossing the module boundary is a Pydantic model (per CLAUDE.md).
"""
from __future__ import annotations

import asyncio
import logging
import math
import os
from typing import Optional

import boto3
from pydantic import BaseModel, Field

logger = logging.getLogger(__name__)

NAMESPACE = os.environ.get("CLOUDWATCH_NAMESPACE", "DevBench")

# ---------------------------------------------------------------------------
# Pricing — USD per 1,000,000 tokens.
# Provider key → model tier used for estimation:
#   anthropic → Claude 3.5 Sonnet   ($3 in / $15 out)
#   openai    → GPT-4o              ($5 in / $15 out)
#   gemini    → Gemini 1.5 Pro      ($0.075 in / $0.30 out)
# These rates are the single source of truth; scoring/rubric.py imports
# compute_cost_usd rather than maintaining its own table.
# ---------------------------------------------------------------------------
_PRICING_PER_1M: dict[str, dict[str, float]] = {
    "anthropic": {"input": 3.00, "output": 15.00},
    "openai": {"input": 5.00, "output": 15.00},
    "gemini": {"input": 0.075, "output": 0.30},
}


def compute_cost_usd(provider: str, prompt_tokens: int, completion_tokens: int) -> float:
    """Estimate the USD cost of a single LLM call from its token usage.

    Unknown providers cost 0.0 (telemetry must never raise on a typo).
    """
    rates = _PRICING_PER_1M.get(provider)
    if rates is None:
        logger.warning("compute_cost_usd: unknown provider %r — costing as $0", provider)
        return 0.0
    cost = (prompt_tokens * rates["input"] + completion_tokens * rates["output"]) / 1_000_000
    return round(cost, 6)


# ---------------------------------------------------------------------------
# Metric datum — the boundary model handed to the emitter
# ---------------------------------------------------------------------------

class MetricDatum(BaseModel):
    name: str
    value: float
    unit: str = "None"  # CloudWatch StandardUnit (e.g. "Count", "Milliseconds")
    dimensions: dict[str, str] = Field(default_factory=dict)

    def to_cloudwatch(self) -> dict:
        datum: dict = {
            "MetricName": self.name,
            "Value": self.value,
            "Unit": self.unit,
        }
        if self.dimensions:
            datum["Dimensions"] = [
                {"Name": k, "Value": v} for k, v in self.dimensions.items()
            ]
        return datum


# ---------------------------------------------------------------------------
# CloudWatch emitter with stdout fallback
# ---------------------------------------------------------------------------

class CloudWatchEmitter:
    """Emit metrics to CloudWatch, or log to stdout when AWS creds are absent.

    The fallback decision is made per ``emit`` call (re-reads the environment) so
    tests and long-running processes can toggle behaviour without reconstruction.
    """

    def __init__(self, namespace: str = NAMESPACE):
        self.namespace = namespace

    @staticmethod
    def _aws_available() -> bool:
        return bool(
            os.environ.get("AWS_ACCESS_KEY_ID")
            and os.environ.get("AWS_SECRET_ACCESS_KEY")
        )

    def _client(self):
        return boto3.client(
            "cloudwatch",
            region_name=os.environ.get("AWS_REGION")
            or os.environ.get("DYNAMODB_REGION", "us-east-1"),
        )

    async def emit(self, *data: MetricDatum) -> None:
        """Emit one or more metric data points. Never raises."""
        if not data:
            return

        if not self._aws_available():
            for d in data:
                dims = (
                    " " + " ".join(f"{k}={v}" for k, v in d.dimensions.items())
                    if d.dimensions
                    else ""
                )
                logger.info(
                    "[metric] %s/%s = %s %s%s",
                    self.namespace, d.name, d.value, d.unit, dims,
                )
            return

        payload = [d.to_cloudwatch() for d in data]

        def _put():
            self._client().put_metric_data(
                Namespace=self.namespace,
                MetricData=payload,
            )

        try:
            await asyncio.to_thread(_put)
        except Exception as exc:  # telemetry must never break the pipeline
            logger.warning("CloudWatch put_metric_data failed: %s — metrics dropped", exc)


# Module-level default emitter used by the convenience functions below.
_default_emitter = CloudWatchEmitter()


# ---------------------------------------------------------------------------
# Abstract emission functions (per Unit G spec)
# ---------------------------------------------------------------------------

async def emit_throughput(count: int, *, category: str = "C") -> None:
    """Entities validated (per emission window). CloudWatch aggregates the rate."""
    await _default_emitter.emit(
        MetricDatum(
            name="benchmark.throughput",
            value=float(count),
            unit="Count",
            dimensions={"Category": category},
        )
    )


async def emit_latency_p50_p95(latencies: list[float]) -> None:
    """Emit p50 and p95 latency (milliseconds) over a batch of per-call latencies."""
    if not latencies:
        return
    p50 = _percentile(latencies, 50)
    p95 = _percentile(latencies, 95)
    await _default_emitter.emit(
        MetricDatum(name="benchmark.latency.p50", value=p50, unit="Milliseconds"),
        MetricDatum(name="benchmark.latency.p95", value=p95, unit="Milliseconds"),
    )


async def emit_error_rate(provider: str) -> None:
    """Record a single error occurrence for a provider; CloudWatch derives the rate."""
    await _default_emitter.emit(
        MetricDatum(
            name="benchmark.error_rate",
            value=1.0,
            unit="Count",
            dimensions={"Provider": provider},
        )
    )


async def emit_cost(provider: str, cost_usd: float) -> None:
    """Emit the estimated USD cost of a call/run, dimensioned by provider."""
    await _default_emitter.emit(
        MetricDatum(
            name="benchmark.cost_usd",
            value=float(cost_usd),
            unit="None",
            dimensions={"Provider": provider},
        )
    )


# ---------------------------------------------------------------------------
# Percentile helper (linear interpolation, no numpy dependency)
# ---------------------------------------------------------------------------

def _percentile(values: list[float], pct: float) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    if len(ordered) == 1:
        return float(ordered[0])
    rank = (pct / 100.0) * (len(ordered) - 1)
    low = math.floor(rank)
    high = math.ceil(rank)
    if low == high:
        return float(ordered[int(rank)])
    frac = rank - low
    return float(ordered[low] + (ordered[high] - ordered[low]) * frac)


# ---------------------------------------------------------------------------
# Fire-and-forget helper — schedule emission without blocking the caller
# ---------------------------------------------------------------------------

def fire_and_forget(coro) -> Optional[asyncio.Task]:
    """Schedule a coroutine on the running loop and swallow its result/errors.

    Returns the Task when a loop is running, else runs the coroutine to completion
    synchronously (best-effort) so callers outside an event loop still emit.
    """
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        try:
            asyncio.run(coro)
        except Exception as exc:
            logger.warning("fire_and_forget emission failed: %s", exc)
        return None

    task = loop.create_task(coro)

    def _swallow(t: asyncio.Task) -> None:
        if t.cancelled():
            return
        exc = t.exception()
        if exc is not None:
            logger.warning("background metric emission failed: %s", exc)

    task.add_done_callback(_swallow)
    return task
