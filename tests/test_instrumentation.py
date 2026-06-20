"""
Unit tests for the instrumentation layer (Unit G).

No live AWS needed: the CloudWatch path is exercised by monkeypatching boto3, and the
stdout-fallback path by clearing AWS credentials from the environment.
"""
import logging

import pytest

from instrumentation import metrics
from instrumentation.metrics import (
    CloudWatchEmitter,
    MetricDatum,
    compute_cost_usd,
    emit_error_rate,
    emit_latency_p50_p95,
    emit_throughput,
    fire_and_forget,
    _percentile,
)


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------

@pytest.fixture(autouse=True)
def _clear_aws_env(monkeypatch):
    """Default to the stdout-fallback path; tests opt into AWS explicitly."""
    monkeypatch.delenv("AWS_ACCESS_KEY_ID", raising=False)
    monkeypatch.delenv("AWS_SECRET_ACCESS_KEY", raising=False)


# ---------------------------------------------------------------------------
# Cost calculation
# ---------------------------------------------------------------------------

class TestCost:
    def test_anthropic_one_million_each(self):
        # $3/M input + $15/M output
        assert compute_cost_usd("anthropic", 1_000_000, 1_000_000) == pytest.approx(18.0)

    def test_openai_one_million_each(self):
        assert compute_cost_usd("openai", 1_000_000, 1_000_000) == pytest.approx(20.0)

    def test_gemini_one_million_each(self):
        assert compute_cost_usd("gemini", 1_000_000, 1_000_000) == pytest.approx(0.375)

    def test_zero_tokens_is_zero(self):
        assert compute_cost_usd("anthropic", 0, 0) == 0.0

    def test_unknown_provider_is_zero(self):
        assert compute_cost_usd("mystery-llm", 1_000_000, 1_000_000) == 0.0

    def test_matches_rubric_delegation(self):
        # rubric._cost must produce identical numbers (single source of truth)
        from runner.models import RawResponse
        from scoring.rubric import _cost

        raw = RawResponse(
            provider="openai", prompt_id="p", content="",
            input_tokens=500_000, output_tokens=250_000,
        )
        assert _cost("openai", raw) == compute_cost_usd("openai", 500_000, 250_000)


# ---------------------------------------------------------------------------
# Percentiles
# ---------------------------------------------------------------------------

class TestPercentile:
    def test_empty(self):
        assert _percentile([], 50) == 0.0

    def test_single(self):
        assert _percentile([42.0], 95) == 42.0

    def test_median_odd(self):
        assert _percentile([10, 20, 30], 50) == 20.0

    def test_p95_interpolated(self):
        # 1..100 → p95 sits between 95 and 96
        data = [float(x) for x in range(1, 101)]
        assert _percentile(data, 95) == pytest.approx(95.05, abs=0.01)

    def test_p50_even(self):
        assert _percentile([10, 20, 30, 40], 50) == pytest.approx(25.0)


# ---------------------------------------------------------------------------
# stdout fallback path
# ---------------------------------------------------------------------------

class TestStdoutFallback:
    async def test_emit_logs_when_no_creds(self, caplog):
        emitter = CloudWatchEmitter(namespace="DevBenchTest")
        with caplog.at_level(logging.INFO, logger="instrumentation.metrics"):
            await emitter.emit(MetricDatum(name="benchmark.throughput", value=7, unit="Count"))
        assert any("benchmark.throughput" in r.message and "7" in r.message
                   for r in caplog.records)

    async def test_emit_does_not_call_boto3_without_creds(self, monkeypatch):
        called = {"put": False}

        def _boom(*a, **k):
            called["put"] = True
            raise AssertionError("boto3 must not be touched in fallback mode")

        monkeypatch.setattr(metrics.boto3, "client", _boom)
        await CloudWatchEmitter().emit(MetricDatum(name="x", value=1))
        assert called["put"] is False

    async def test_convenience_emitters_run(self, caplog):
        with caplog.at_level(logging.INFO, logger="instrumentation.metrics"):
            await emit_throughput(5)
            await emit_error_rate("gemini")
            await emit_latency_p50_p95([100.0, 200.0, 300.0])
        joined = " ".join(r.message for r in caplog.records)
        assert "benchmark.throughput" in joined
        assert "benchmark.error_rate" in joined
        assert "benchmark.latency.p50" in joined
        assert "benchmark.latency.p95" in joined

    async def test_empty_latency_list_emits_nothing(self, caplog):
        with caplog.at_level(logging.INFO, logger="instrumentation.metrics"):
            await emit_latency_p50_p95([])
        assert not any("latency" in r.message for r in caplog.records)


# ---------------------------------------------------------------------------
# CloudWatch path (boto3 mocked)
# ---------------------------------------------------------------------------

class _FakeCloudWatch:
    def __init__(self):
        self.calls = []

    def put_metric_data(self, **kwargs):
        self.calls.append(kwargs)


class TestCloudWatchPath:
    async def test_emit_calls_put_metric_data(self, monkeypatch):
        monkeypatch.setenv("AWS_ACCESS_KEY_ID", "AKIA_TEST")
        monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "secret")
        fake = _FakeCloudWatch()
        monkeypatch.setattr(metrics.boto3, "client", lambda *a, **k: fake)

        await CloudWatchEmitter(namespace="NS").emit(
            MetricDatum(name="benchmark.error_rate", value=1, unit="Count",
                        dimensions={"Provider": "openai"})
        )

        assert len(fake.calls) == 1
        call = fake.calls[0]
        assert call["Namespace"] == "NS"
        datum = call["MetricData"][0]
        assert datum["MetricName"] == "benchmark.error_rate"
        assert datum["Dimensions"] == [{"Name": "Provider", "Value": "openai"}]

    async def test_emit_never_raises_on_boto_error(self, monkeypatch, caplog):
        monkeypatch.setenv("AWS_ACCESS_KEY_ID", "AKIA_TEST")
        monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "secret")

        def _explode(*a, **k):
            raise RuntimeError("CloudWatch down")

        monkeypatch.setattr(metrics.boto3, "client", _explode)
        with caplog.at_level(logging.WARNING, logger="instrumentation.metrics"):
            await CloudWatchEmitter().emit(MetricDatum(name="x", value=1))  # must not raise
        assert any("metrics dropped" in r.message for r in caplog.records)


# ---------------------------------------------------------------------------
# fire_and_forget
# ---------------------------------------------------------------------------

class TestFireAndForget:
    async def test_schedules_on_running_loop(self):
        seen = []

        async def _job():
            seen.append("ran")

        task = fire_and_forget(_job())
        assert task is not None
        await task
        assert seen == ["ran"]

    async def test_swallows_background_exception(self):
        import asyncio

        async def _bad():
            raise ValueError("nope")

        task = fire_and_forget(_bad())
        assert task is not None
        # Let the loop run the task + its done-callback. The callback consumes the
        # exception, so no "Task exception was never retrieved" warning escapes.
        await asyncio.sleep(0)
        await asyncio.sleep(0)
        assert task.done()
        assert isinstance(task.exception(), ValueError)
