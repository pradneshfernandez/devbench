"""Liveness endpoint."""
from fastapi import APIRouter

router = APIRouter(tags=["health"])


@router.get("/health")
async def health() -> dict:
    """Return 200 OK so orchestrators can confirm the service is up."""
    return {"status": "ok", "service": "devbench-api"}
