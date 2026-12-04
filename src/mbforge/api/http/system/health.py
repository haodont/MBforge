"""Liveness probe for the local model backends.

The CLI probes ``/api/v1/health`` (and the capability manifest's ``started_at``)
to decide whether an app process is still serving; model readiness itself is
reported by the queue's worker status.
"""

from __future__ import annotations

import asyncio

from fastapi import APIRouter

from mbforge.service.ports import get_runtime

router = APIRouter()


def _moldet_status() -> str:
    """moldet: status from ResourceManager (covers FT detector + download state)."""
    try:
        return get_runtime().resource_manager.check("moldet").status.value
    except Exception:  # noqa: BLE001 - health probe reports error status instead of raising
        return "error"


def _molparser_status() -> str:
    """molparser: backend.health() reports the recognizer readiness."""
    try:
        return get_runtime().molparser.health().get("status", "unknown")
    except Exception:  # noqa: BLE001 - health probe reports error status instead of raising
        return "error"


@router.get("/health")
async def health() -> dict:
    statuses = {
        "moldet": await asyncio.to_thread(_moldet_status),
        "molparser": await asyncio.to_thread(_molparser_status),
    }
    overall = "online" if all(s == "ready" for s in statuses.values()) else "partial"
    return {"status": overall, "models": statuses, "resources": {}}
