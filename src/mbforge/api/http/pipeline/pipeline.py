"""Document processing pipeline read endpoints.

The workbench watches the queue; enqueueing and run control are capabilities
(``import_pdf``, ``submit_extraction``, ``reingest_document``, ``run_control``).
Queue semantics live in :mod:`mbforge.service.use_cases.pipeline.ingest`; these
endpoints only validate requests and shape HTTP responses.
"""

from __future__ import annotations

import asyncio

from fastapi import APIRouter, Query, Request
from pydantic import BaseModel, Field
from sse_starlette.sse import EventSourceResponse

from mbforge.api.http._path_utils import resolve_library_root
from mbforge.foundation.logger import get_logger
from mbforge.service.dto.pipeline import (
    PipelineQueueRequest,
    PipelineQueueResponse,
    PipelineTaskActionResponse,
)
from mbforge.service.use_cases.pipeline import ingest

logger = get_logger("mbforge.service.pipeline_router")

router = APIRouter()


class PipelineLogsRequest(BaseModel):
    """Request body for fetching recent ingest logs of a document."""

    library_root: str | None = Field(
        default=None,
        description="Library root path. Falls back to global config when omitted.",
    )
    doc_id: str = Field(default="", description="Document identifier.")
    limit: int = Field(
        default=200, ge=1, le=1000, description="Max log rows to return."
    )


@router.post("/queue")
async def pipeline_queue(body: PipelineQueueRequest) -> PipelineQueueResponse:
    root = resolve_library_root(body.library_root)
    try:
        tasks = await ingest.list_tasks(str(root))
        return PipelineQueueResponse(tasks=tasks)
    except Exception as e:  # noqa: BLE001 - queue snapshot is best-effort; degrade to an empty response
        logger.warning("Failed to fetch queue: %s", e)
        return PipelineQueueResponse()


@router.get("/worker/status")
async def worker_status(
    library_root: str = Query("", description="Library root path"),
) -> dict:
    """Return the library queue worker's real status (see services facade)."""
    return await ingest.worker_status_payload(library_root or None)


@router.get("/events/{doc_id}")
async def pipeline_events(
    doc_id: str,
    request: Request,
    library_root: str = Query(..., description="Library root path"),
    job_id: str | None = Query(
        None, description="Job id; defaults to the document's current job."
    ),
) -> EventSourceResponse:
    """Server-sent events stream for one document generation."""
    root = resolve_library_root(library_root)
    if job_id is None:
        job_id = await asyncio.to_thread(ingest.current_job_id, str(root), doc_id)
    return EventSourceResponse(
        ingest.stream_doc_events(
            str(root), doc_id, job_id, is_disconnected=request.is_disconnected
        )
    )


@router.post("/queue/logs")
async def pipeline_logs(body: PipelineLogsRequest) -> PipelineTaskActionResponse:
    """Return recent ingest log rows for a document.

    The queue page calls this when the log panel is expanded for a task. The
    pipeline runner writes one row per emitted event into ``job_logs``; the
    matching rows are returned in chronological order.
    """
    root = resolve_library_root(body.library_root)
    if not body.doc_id:
        return PipelineTaskActionResponse(logs=[])

    try:
        logs = await ingest.fetch_doc_logs(str(root), body.doc_id, body.limit)
        return PipelineTaskActionResponse(logs=logs)
    except Exception as exc:  # noqa: BLE001 - a log read must not fail the queue page
        logger.warning("Failed to fetch ingest logs for %s: %s", body.doc_id, exc)
        return PipelineTaskActionResponse(logs=[])
