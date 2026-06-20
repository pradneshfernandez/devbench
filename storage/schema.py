"""
DynamoDB single-table schema for devbench_results.

Table:  PK=prompt_id (S)  SK=run_timestamp (S, ISO 8601 UTC)
GSI1:   PK=run_id (S)     SK=run_timestamp  → get_by_run
GSI2:   PK=provider_category (S, "{provider}#{category}")
        SK=run_timestamp                      → get_longitudinal
"""
import os

TABLE_NAME = os.environ.get("DYNAMODB_TABLE_NAME", "devbench_results")

# Full CreateTable kwargs — reused by both setup scripts and tests.
TABLE_DEFINITION = {
    "TableName": TABLE_NAME,
    "KeySchema": [
        {"AttributeName": "prompt_id",      "KeyType": "HASH"},
        {"AttributeName": "run_timestamp",  "KeyType": "RANGE"},
    ],
    "AttributeDefinitions": [
        {"AttributeName": "prompt_id",          "AttributeType": "S"},
        {"AttributeName": "run_timestamp",       "AttributeType": "S"},
        {"AttributeName": "run_id",              "AttributeType": "S"},
        {"AttributeName": "provider_category",   "AttributeType": "S"},
    ],
    "GlobalSecondaryIndexes": [
        {
            "IndexName": "run_id-index",
            "KeySchema": [
                {"AttributeName": "run_id",         "KeyType": "HASH"},
                {"AttributeName": "run_timestamp",  "KeyType": "RANGE"},
            ],
            "Projection": {"ProjectionType": "ALL"},
        },
        {
            "IndexName": "provider-category-index",
            "KeySchema": [
                {"AttributeName": "provider_category", "KeyType": "HASH"},
                {"AttributeName": "run_timestamp",     "KeyType": "RANGE"},
            ],
            "Projection": {"ProjectionType": "ALL"},
        },
    ],
    "BillingMode": "PAY_PER_REQUEST",
}

# Columns stored in every item — matches BenchmarkResult + GSI composite key
ITEM_ATTRIBUTES = (
    "prompt_id", "run_timestamp", "run_id",
    "category", "provider", "search_config",
    "r0_pass",
    "r1_score", "r2_score", "r3_score", "r4_score", "total_score",
    "fatally_flawed_count", "voygr_caught_count",
    "latency_ms", "cost_usd",
    "provider_category",   # GSI composite key: "{provider}#{category}"
)
