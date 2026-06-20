"""
DynamoDB read/write path for BenchmarkResult records.
All public functions are async; boto3 blocking calls are offloaded via asyncio.to_thread.
AWS-specific logic must not leak outside this module.
"""
import asyncio
import os
from decimal import Decimal, ROUND_HALF_UP
from typing import Any

import boto3
from boto3.dynamodb.conditions import Key

from scoring.models import BenchmarkResult

# ---------------------------------------------------------------------------
# Client factory
# ---------------------------------------------------------------------------

def _resource():
    kwargs: dict[str, Any] = {
        "region_name": os.environ.get("DYNAMODB_REGION", "us-east-1"),
    }
    endpoint = os.environ.get("DYNAMODB_ENDPOINT_URL")
    if endpoint:
        # DynamoDB Local requires credentials to be present (values don't matter)
        kwargs["endpoint_url"] = endpoint
        kwargs.setdefault("aws_access_key_id", "local")
        kwargs.setdefault("aws_secret_access_key", "local")
    return boto3.resource("dynamodb", **kwargs)


def _table_name() -> str:
    return os.environ.get("DYNAMODB_TABLE_NAME", "devbench_results")


# ---------------------------------------------------------------------------
# Serialisation helpers
# ---------------------------------------------------------------------------

_FLOAT_FIELDS = frozenset({
    "r1_score", "r2_score", "r3_score", "r4_score",
    "total_score", "latency_ms", "cost_usd",
})


def _to_item(result: BenchmarkResult) -> dict:
    """Convert BenchmarkResult to a DynamoDB-safe dict (no bare floats)."""
    data = result.model_dump()
    for field in _FLOAT_FIELDS:
        raw = data.get(field, 0.0)
        data[field] = Decimal(str(raw))
    # Composite key for provider-category GSI
    data["provider_category"] = f"{result.provider}#{result.category}"
    return data


def _from_item(item: dict) -> dict:
    """Convert Decimal values back to float for downstream consumers."""
    out = {}
    for k, v in item.items():
        out[k] = float(v) if isinstance(v, Decimal) else v
    return out


# ---------------------------------------------------------------------------
# Write
# ---------------------------------------------------------------------------

async def write_result(result: BenchmarkResult) -> None:
    """Persist a scored BenchmarkResult to DynamoDB."""
    item = _to_item(result)
    name = _table_name()

    def _put():
        table = _resource().Table(name)
        table.put_item(Item=item)

    await asyncio.to_thread(_put)


# ---------------------------------------------------------------------------
# Read — by run batch
# ---------------------------------------------------------------------------

async def get_by_run(run_id: str) -> list[dict]:
    """Return all results sharing a run_id (via GSI)."""
    name = _table_name()

    def _query():
        table = _resource().Table(name)
        resp = table.query(
            IndexName="run_id-index",
            KeyConditionExpression=Key("run_id").eq(run_id),
        )
        return [_from_item(i) for i in resp.get("Items", [])]

    return await asyncio.to_thread(_query)


# ---------------------------------------------------------------------------
# Read — longitudinal (time-series by provider + category)
# ---------------------------------------------------------------------------

async def get_longitudinal(
    provider: str,
    category: str,
    start_date: str,
    end_date: str,
) -> list[dict]:
    """Return results for a (provider, category) pair within a date range."""
    name = _table_name()
    pk_value = f"{provider}#{category}"

    def _query():
        table = _resource().Table(name)
        resp = table.query(
            IndexName="provider-category-index",
            KeyConditionExpression=(
                Key("provider_category").eq(pk_value)
                & Key("run_timestamp").between(start_date, end_date)
            ),
        )
        return [_from_item(i) for i in resp.get("Items", [])]

    return await asyncio.to_thread(_query)


# ---------------------------------------------------------------------------
# Read — full scan + latest run (used by the API summary endpoint)
# ---------------------------------------------------------------------------

async def scan_all() -> list[dict]:
    """Return every stored result. The benchmark table is small (prompts × providers ×
    runs), so a full scan is acceptable for the dashboard."""
    name = _table_name()

    def _scan():
        table = _resource().Table(name)
        items: list[dict] = []
        resp = table.scan()
        items.extend(resp.get("Items", []))
        while "LastEvaluatedKey" in resp:
            resp = table.scan(ExclusiveStartKey=resp["LastEvaluatedKey"])
            items.extend(resp.get("Items", []))
        return [_from_item(i) for i in items]

    return await asyncio.to_thread(_scan)


async def get_latest_run() -> list[dict]:
    """Return all results belonging to the most recent run (by run_timestamp).

    Built on top of Unit F's scan/get_by_run helpers — no new index required.
    """
    rows = await scan_all()
    if not rows:
        return []
    latest = max(rows, key=lambda r: r.get("run_timestamp", ""))
    run_id = latest.get("run_id")
    if not run_id:
        return [latest]
    return [r for r in rows if r.get("run_id") == run_id]


# ---------------------------------------------------------------------------
# Table management (used by setup scripts)
# ---------------------------------------------------------------------------

async def ensure_table() -> None:
    """Create the DynamoDB table if it does not already exist."""
    from storage.schema import TABLE_DEFINITION
    from botocore.exceptions import ClientError

    schema = {**TABLE_DEFINITION, "TableName": _table_name()}

    def _create():
        endpoint = os.environ.get("DYNAMODB_ENDPOINT_URL")
        client = boto3.client(
            "dynamodb",
            region_name=os.environ.get("DYNAMODB_REGION", "us-east-1"),
            endpoint_url=endpoint,
            **({"aws_access_key_id": "local", "aws_secret_access_key": "local"} if endpoint else {}),
        )
        try:
            client.create_table(**schema)
            client.get_waiter("table_exists").wait(TableName=_table_name())
        except ClientError as exc:
            if exc.response["Error"]["Code"] != "ResourceInUseException":
                raise

    await asyncio.to_thread(_create)
