"""Pydantic models for the PDF router.

Schemas for the document overlay endpoint (``POST /api/v1/pdf/document-overlay``),
which feeds the PDF viewer's OCR panel and molecule overlay from one request.
"""

from __future__ import annotations

from pydantic import AliasChoices, BaseModel, Field


class DetectionResult(BaseModel):
    """One molecule bbox the document overlay returns for a page."""

    evidence_id: str | None = None
    esmiles: str | None = ""
    # Layer-1 pure SMILES (RDKit-renderable); empty for legacy cache rows.
    smiles: str | None = ""
    name: str | None = ""
    source: str = "image"
    moldet_conf: float = 0.0
    bbox_pdf: list[float] = Field(default_factory=list)
    page_idx: int | None = 0
    context_text: str = ""
    mol_img_path: str | None = None
    status: str = "pending"
    properties: dict = Field(default_factory=dict)
    # Raw SQL-shaped fields kept for callers that expect the row layout.
    mol_id: str | None = None
    doc_id: str | None = None
    page: int | None = None
    bbox_x0: float | None = 0.0
    bbox_y0: float | None = 0.0
    bbox_x1: float | None = 0.0
    bbox_y1: float | None = 0.0
    crop_relpath: str | None = None
    conf_moldet: float | None = 0.0
    # Example section owning this structure by canonical reading order.
    section_id: str = ""


class _LibraryRootMixin(BaseModel):
    """Shared ``library_root`` field for PDF overlay requests."""

    library_root: str | None = Field(
        None,
        validation_alias=AliasChoices("library_root", "libraryRoot"),
        description="Library data directory; defaults to the configured root",
    )


class PdfDocumentOverlayRequest(_LibraryRootMixin):
    """Request body for ``POST /api/v1/pdf/document-overlay``.

    ``doc_id`` is required: both payloads are read from SQL by document.
    """

    path: str = Field(..., description="PDF path (echoed back in the response)")
    doc_id: str = Field(
        ...,
        validation_alias=AliasChoices("doc_id", "docId"),
        description="Document identifier",
    )


class OcrBlock(BaseModel):
    """Single OCR layout block."""

    evidence_id: str
    page: int = 0
    block_type: str = ""
    # Original producer label (for example ``bib`` or ``noise``).
    kind: str = ""
    bbox: tuple[float, float, float, float] = (0.0, 0.0, 0.0, 0.0)
    content: str | None = None
    index: int = 0
    angle: float = 0.0


class DocumentOverlayResponse(BaseModel):
    """Both page overlays of one document.

    ``blocks`` are the OCR layout blocks; ``pages`` are the molecule bboxes
    keyed by 1-based page (as JSON strings). ``source`` reports the molecule
    side: ``source_evidence`` when it contributed rows, else ``empty``.
    """

    success: bool = True
    path: str = ""
    from_cache: bool = False
    blocks: list[OcrBlock] = Field(default_factory=list)
    pages: dict[str, list[DetectionResult]] = Field(default_factory=dict)
    count: int = 0
    source: str = "empty"
