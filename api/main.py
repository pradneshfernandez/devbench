"""
FastAPI application factory for the DevBench results dashboard.

`make serve` runs `uvicorn api.main:app`. The DynamoDB connection is created lazily,
per-request, inside storage/dynamo.py (boto3 resources are cheap and thread-offloaded),
so there is no long-lived connection to manage in the app lifecycle — the lifespan hook
just verifies the table exists on startup when an endpoint is configured.
"""
from __future__ import annotations

import logging
import os
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from api.routes import health, results

logger = logging.getLogger(__name__)


@asynccontextmanager
async def lifespan(app: FastAPI):
    # Best-effort: ensure the results table exists so first requests don't 500 on a
    # cold DynamoDB Local. Never fatal — the dashboard should still boot for /health.
    if os.environ.get("DEVBENCH_ENSURE_TABLE", "0") == "1":
        try:
            from storage.dynamo import ensure_table

            await ensure_table()
        except Exception as exc:
            logger.warning("ensure_table on startup failed (continuing): %s", exc)
    yield


def create_app() -> FastAPI:
    app = FastAPI(
        title="DevBench Results API",
        description="VOYGR Phase 2 geospatial LLM benchmark — results dashboard.",
        version="1.0.0",
        lifespan=lifespan,
    )

    # Permissive CORS so a future static dashboard / notebook can call the API.
    app.add_middleware(
        CORSMiddleware,
        allow_origins=["*"],
        allow_methods=["GET"],
        allow_headers=["*"],
    )

    app.include_router(health.router)
    app.include_router(results.router)

    @app.get("/", tags=["root"])
    async def root() -> dict:
        return {
            "service": "devbench-api",
            "endpoints": [
                "/health",
                "/results/summary",
                "/results/longitudinal?provider=&category=",
                "/results/voygr-impact",
                "/docs",
            ],
        }

    return app


app = create_app()
