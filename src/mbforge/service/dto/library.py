"""Pydantic models for the unified library.

Schemas for importing documents and reporting library configuration status.
"""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel, Field


class LibraryStatus(BaseModel):
    """Library configuration status."""

    configured: bool
    root: str
    doc_count: int


# ---- Request models ----


class LibraryListDocumentsRequest(BaseModel):
    library_root: str | None = None


class LibraryDeleteDocumentsRequest(BaseModel):
    """Delete one or more documents: stored PDF, artifacts, rows and jobs.

    Deletion is not reversible and drops the readings it owned, so the browser
    asks for confirmation before sending this; the server only refuses an empty
    or oversized batch.
    """

    library_root: str | None = None
    doc_ids: list[str] = Field(
        default_factory=list,
        min_length=1,
        max_length=100,
        description="Document ids to delete; unknown ids are ignored.",
    )


# ---- Response models ----


class LibraryDocumentsResponse(BaseModel):
    documents: list[dict[str, Any]] = []


class LibraryDeleteDocumentsResponse(BaseModel):
    """How many documents were removed and which ids were asked for."""

    success: bool = True
    deleted: int
    doc_ids: list[str] = []


class LibraryImportDocumentResponse(BaseModel):
    """The document a PDF upload registered, plus the job it started.

    ``job_id`` is null when ``ingest.auto_enqueue_on_import`` is disabled or the
    enqueue failed; the bytes are still stored either way.
    """

    doc_id: str
    title: str
    file_name: str
    status: str
    job_id: str | None = None


class LibraryEvidenceItem(BaseModel):
    """One SQL-backed source-evidence row returned to the document viewer."""

    evidence_id: str
    doc_id: str
    page: int
    bbox: tuple[float, float, float, float]
    raw_text: str = ""
    kind: str
    #: Category of ``kind`` (``text`` / ``table`` / ``image`` / ``molecule``), so
    #: readers never have to match a producer label by name.
    category: str = ""
    #: Paragraph this row belongs to (``""`` when the row is not in one), the
    #: patent's own paragraph number (``"0001"``, ``None`` when unnumbered), and
    #: whether this row contributed the paragraph's first fragment. A paragraph
    #: split across a page break shares one ``paragraph_id``; its later rows
    #: carry ``paragraph_start=False``.
    paragraph_id: str = ""
    paragraph_number: str | None = None
    paragraph_start: bool = False
    #: Line index inside the paragraph, and that line's left-edge depth as the
    #: layout encoded it (``0`` = body margin, ``1``+ = an indented sub-item).
    paragraph_line: int = 0
    indent_level: int = 0


class EvidenceLocationResponse(BaseModel):
    """The page region one evidence id points at.

    The agent cites with a short ``/e/<evidence_id>`` link; the workbench posts
    the id to the resolver below and opens the document at this page and bbox,
    so a citation never has to carry a document id, a page or a bbox.
    """

    evidence_id: str
    doc_id: str
    page: int
    bbox: tuple[float, float, float, float]
    kind: str
    category: str = ""
