"""
Integration tests for storage/dynamo.py.
Requires the DynamoDB Local container on port 8000 (`docker compose up -d`).
Each test module gets an isolated table that is created on setup and deleted on teardown.
"""
import asyncio
import os
import uuid
from datetime import datetime, timezone, timedelta

import boto3
import pytest
from botocore.exceptions import ClientError

from scoring.models import BenchmarkResult
from storage.dynamo import ensure_table, get_by_run, get_longitudinal, write_result
from storage.schema import TABLE_DEFINITION

_ENDPOINT = "http://localhost:8000"
_REGION = "us-east-1"


# ---------------------------------------------------------------------------
# Availability guard
# ---------------------------------------------------------------------------

def _dynamo_client():
    from botocore.config import Config
    return boto3.client(
        "dynamodb",
        region_name=_REGION,
        endpoint_url=_ENDPOINT,
        aws_access_key_id="local",
        aws_secret_access_key="local",
        config=Config(connect_timeout=3, read_timeout=5, retries={"max_attempts": 0}),
    )


def _dynamo_available() -> bool:
    try:
        _dynamo_client().list_tables()
        return True
    except Exception:
        return False


requires_dynamo = pytest.mark.skipif(
    not _dynamo_available(),
    reason="DynamoDB Local not reachable — run `docker compose up -d` first",
)


# ---------------------------------------------------------------------------
# Module-scoped table fixture
# ---------------------------------------------------------------------------

_TEST_TABLE = f"devbench_results_test_{uuid.uuid4().hex[:8]}"


@pytest.fixture(scope="module", autouse=False)
def dynamo_table():
    """Create an isolated test table; delete it when the module finishes."""
    client = _dynamo_client()
    schema = {**TABLE_DEFINITION, "TableName": _TEST_TABLE}

    try:
        client.create_table(**schema)
        client.get_waiter("table_exists").wait(TableName=_TEST_TABLE)
    except ClientError as exc:
        if exc.response["Error"]["Code"] != "ResourceInUseException":
            raise

    # Redirect storage module to the test table
    prev_table = os.environ.get("DYNAMODB_TABLE_NAME")
    prev_endpoint = os.environ.get("DYNAMODB_ENDPOINT_URL")
    os.environ["DYNAMODB_TABLE_NAME"] = _TEST_TABLE
    os.environ["DYNAMODB_ENDPOINT_URL"] = _ENDPOINT

    yield _TEST_TABLE

    # Teardown
    try:
        client.delete_table(TableName=_TEST_TABLE)
    except Exception:
        pass

    # Restore env
    if prev_table is None:
        os.environ.pop("DYNAMODB_TABLE_NAME", None)
    else:
        os.environ["DYNAMODB_TABLE_NAME"] = prev_table
    if prev_endpoint is None:
        os.environ.pop("DYNAMODB_ENDPOINT_URL", None)
    else:
        os.environ["DYNAMODB_ENDPOINT_URL"] = prev_endpoint


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _ts(offset_seconds: int = 0) -> str:
    dt = datetime.now(timezone.utc) + timedelta(seconds=offset_seconds)
    return dt.isoformat()


def _result(
    prompt_id: str = "p-001",
    provider: str = "anthropic",
    category: str = "A",
    run_id: str | None = None,
    total_score: float = 75.0,
    ts: str | None = None,
) -> BenchmarkResult:
    return BenchmarkResult(
        prompt_id=prompt_id,
        run_timestamp=ts or _ts(),
        run_id=run_id or str(uuid.uuid4()),
        category=category,
        provider=provider,
        search_config=False,
        r0_pass=True,
        r1_score=20.0,
        r2_score=28.0,
        r3_score=18.0,
        r4_score=9.0,
        total_score=total_score,
        fatally_flawed_count=1,
        voygr_caught_count=0,
        latency_ms=1234.5,
        cost_usd=0.001234,
    )


# ---------------------------------------------------------------------------
# write_result
# ---------------------------------------------------------------------------

class TestWriteResult:
    @requires_dynamo
    @pytest.mark.asyncio
    async def test_write_succeeds(self, dynamo_table):
        result = _result()
        # Should not raise
        await write_result(result)

    @requires_dynamo
    @pytest.mark.asyncio
    async def test_write_item_is_retrievable(self, dynamo_table):
        run_id = str(uuid.uuid4())
        result = _result(prompt_id="p-write-test", run_id=run_id)
        await write_result(result)

        items = await get_by_run(run_id)
        assert len(items) == 1
        assert items[0]["prompt_id"] == "p-write-test"
        assert items[0]["run_id"] == run_id

    @requires_dynamo
    @pytest.mark.asyncio
    async def test_write_numeric_fields_round_trip(self, dynamo_table):
        run_id = str(uuid.uuid4())
        result = _result(run_id=run_id, total_score=83.33)
        await write_result(result)

        items = await get_by_run(run_id)
        assert len(items) == 1
        item = items[0]
        assert abs(float(item["total_score"]) - 83.33) < 0.001
        assert abs(float(item["latency_ms"]) - 1234.5) < 0.001
        assert abs(float(item["cost_usd"]) - 0.001234) < 0.000001

    @requires_dynamo
    @pytest.mark.asyncio
    async def test_voygr_caught_count_zero_for_category_a(self, dynamo_table):
        run_id = str(uuid.uuid4())
        result = _result(run_id=run_id, category="A")
        await write_result(result)

        items = await get_by_run(run_id)
        assert items[0]["voygr_caught_count"] == 0


# ---------------------------------------------------------------------------
# get_by_run
# ---------------------------------------------------------------------------

class TestGetByRun:
    @requires_dynamo
    @pytest.mark.asyncio
    async def test_returns_all_results_for_run(self, dynamo_table):
        run_id = str(uuid.uuid4())
        prompts = ["p-a", "p-b", "p-c"]
        for pid in prompts:
            await write_result(_result(prompt_id=pid, run_id=run_id))

        items = await get_by_run(run_id)
        assert len(items) == 3
        returned_ids = {i["prompt_id"] for i in items}
        assert returned_ids == set(prompts)

    @requires_dynamo
    @pytest.mark.asyncio
    async def test_different_runs_are_isolated(self, dynamo_table):
        run_a = str(uuid.uuid4())
        run_b = str(uuid.uuid4())
        await write_result(_result(prompt_id="shared-prompt", run_id=run_a))
        await write_result(_result(prompt_id="shared-prompt", run_id=run_b))

        items_a = await get_by_run(run_a)
        items_b = await get_by_run(run_b)
        assert len(items_a) == 1
        assert len(items_b) == 1
        assert items_a[0]["run_id"] == run_a
        assert items_b[0]["run_id"] == run_b

    @requires_dynamo
    @pytest.mark.asyncio
    async def test_unknown_run_id_returns_empty(self, dynamo_table):
        items = await get_by_run("nonexistent-run-id")
        assert items == []


# ---------------------------------------------------------------------------
# get_longitudinal
# ---------------------------------------------------------------------------

class TestGetLongitudinal:
    @requires_dynamo
    @pytest.mark.asyncio
    async def test_filters_by_provider_and_category(self, dynamo_table):
        run_id = str(uuid.uuid4())
        ts = _ts()
        # Write results for two different providers
        await write_result(_result(provider="anthropic", category="A", run_id=run_id, ts=ts))
        await write_result(_result(provider="openai", category="A", run_id=run_id, ts=ts))

        start = _ts(-60)
        end = _ts(60)
        items = await get_longitudinal("anthropic", "A", start, end)

        providers = {i["provider"] for i in items}
        assert "openai" not in providers
        assert any(i["provider"] == "anthropic" for i in items)

    @requires_dynamo
    @pytest.mark.asyncio
    async def test_date_range_excludes_out_of_range(self, dynamo_table):
        run_id = str(uuid.uuid4())
        old_ts = "2020-01-01T00:00:00+00:00"
        await write_result(_result(provider="gemini", category="B", run_id=run_id, ts=old_ts))

        # Query a recent window — the old record should not appear
        start = _ts(-120)
        end = _ts(120)
        items = await get_longitudinal("gemini", "B", start, end)
        run_ids = {i.get("run_id") for i in items}
        assert run_id not in run_ids

    @requires_dynamo
    @pytest.mark.asyncio
    async def test_sorted_by_timestamp(self, dynamo_table):
        run_id = str(uuid.uuid4())
        ts1 = _ts(-10)
        ts2 = _ts(-5)
        ts3 = _ts(0)
        for ts in (ts2, ts3, ts1):  # write out of order
            await write_result(_result(provider="anthropic", category="C", run_id=run_id, ts=ts))

        start = _ts(-60)
        end = _ts(60)
        items = await get_longitudinal("anthropic", "C", start, end)
        timestamps = [i["run_timestamp"] for i in items]
        assert timestamps == sorted(timestamps)
