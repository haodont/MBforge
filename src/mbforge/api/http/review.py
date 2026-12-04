"""Unified review center endpoints.

Reads plus the one human decision write: the review center records a person's
confirm/reject click through :func:`decide_items`, the same use case the
``decide_review`` capability calls. The agent path still asks the person first.
All queue reads delegate to :mod:`mbforge.service.use_cases.review_queue`.
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace

from fastapi import APIRouter, Query

from mbforge.service.dto.review import (
    ReviewDecisionRequest,
    ReviewDecisionResponse,
    ReviewHistoryResponse,
    ReviewQueueItem,
    ReviewQueueResponse,
    ReviewStatsResponse,
)
from mbforge.service.use_cases.review_queue import (
    decide_items,
    entity_history,
    item_detail,
    queue_page,
    stats_summary,
)

router = APIRouter()


@router.get("/queue", response_model=ReviewQueueResponse)
async def review_queue(
    library_root: str | None = Query(default=None),
    kind: str | None = Query(default=None),
    item_status: str | None = Query(default=None, alias="status"),
    doc_id: str | None = Query(default=None),
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=50, ge=1, le=200),
) -> ReviewQueueResponse:
    return await asyncio.to_thread(
        queue_page,
        library_root,
        kind,
        item_status,
        doc_id,
        page,
        page_size,
    )


@router.get("/stats", response_model=ReviewStatsResponse)
async def review_stats(
    library_root: str | None = Query(default=None),
) -> ReviewStatsResponse:
    summary = await asyncio.to_thread(stats_summary, library_root)
    return ReviewStatsResponse(**summary)


@router.get("/items/{kind}/{item_id}", response_model=ReviewQueueItem)
async def review_item(
    kind: str, item_id: str, library_root: str | None = Query(default=None)
) -> ReviewQueueItem:
    item = await asyncio.to_thread(item_detail, library_root, kind, item_id)
    return ReviewQueueItem(**item)


@router.post("/decide", response_model=ReviewDecisionResponse)
async def review_decide(
    request: ReviewDecisionRequest,
    library_root: str | None = Query(default=None),
) -> ReviewDecisionResponse:
    """Record the person's confirm/reject on one queue item."""
    row = SimpleNamespace(kind=request.kind, id=request.item_id, choice=request.choice)
    return await asyncio.to_thread(
        decide_items, library_root, request.action, request.reason, [row]
    )


@router.get("/history", response_model=ReviewHistoryResponse)
async def review_history(
    entity_id: str = Query(...),
    library_root: str | None = Query(default=None),
) -> ReviewHistoryResponse:
    entity_type, items = await asyncio.to_thread(
        entity_history, library_root, entity_id
    )
    return ReviewHistoryResponse(
        entity_type=entity_type, entity_id=entity_id, history=items
    )
