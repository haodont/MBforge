"""Pydantic models for the pipeline ingestion endpoints.

Schemas for enqueuing and synchronously processing PDFs, querying the
ingest queue, and controlling task lifecycle actions.
"""

from __future__ import annotations

from pydantic import BaseModel, Field


class PipelineQueueRequest(BaseModel):
    """Request body for fetching the ingest queue."""

    library_root: str | None = Field(
        default=None,
        description="Library root path. Falls back to global config when omitted.",
    )


class PipelineQueueResponse(BaseModel):
    """Response body for fetching the ingest queue."""

    success: bool = True
    tasks: list[dict] = Field(default_factory=list)


class PipelineTaskActionResponse(BaseModel):
    """Generic response for task actions (cancel, retry, delete, etc.)."""

    success: bool = True
    cleaned: int | None = None
    updated: int = 0
    skipped: int = 0
    logs: list[dict] | None = None
    error: str | None = None
