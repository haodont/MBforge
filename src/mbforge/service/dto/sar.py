"""Response models for the read-only structure-activity CSV export."""

from __future__ import annotations

from pydantic import BaseModel


class SarCsvStatusResponse(BaseModel):
    """Progress for a document's CSV export."""

    success: bool = True
    doc_id: str
    job_id: str | None = None
    status: str


__all__ = ["SarCsvStatusResponse"]
