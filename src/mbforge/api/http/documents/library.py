"""Library API router — unified document library reads.

Prefix: /api/v1/library. Thin HTTP shell: validation and async wrapping only;
persistence and artifact reads live in
:mod:`mbforge.service.use_cases.documents.library`. The browser has two library
writes here: the confirmed per-document delete and the PDF import that the
workspace button posts (file bytes cannot travel through the JSON capability
body). Everything else that mutates the library is a capability or a CLI
operation.
"""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Annotated

from fastapi import APIRouter, File, Form, Query, UploadFile
from fastapi.responses import FileResponse, PlainTextResponse, Response

from mbforge.api.http._path_utils import (
    resolve_library_root,
    validate_doc_id,
)
from mbforge.api.http._pdf_upload import save_pdf_upload
from mbforge.domain.evidence_kind import category_of
from mbforge.foundation.errors import NotFoundError, ValidationError
from mbforge.service.dto.library import (
    EvidenceLocationResponse,
    LibraryDeleteDocumentsRequest,
    LibraryDeleteDocumentsResponse,
    LibraryDocumentsResponse,
    LibraryEvidenceItem,
    LibraryImportDocumentResponse,
    LibraryListDocumentsRequest,
    LibraryStatus,
)
from mbforge.service.use_cases.documents import importing, source_evidence
from mbforge.service.use_cases.documents import library as library_service
from mbforge.service.use_cases.pipeline import ingest

router = APIRouter()


def _resolve_library_root(body: dict | None = None) -> str:
    r"""Resolve library_root from body, config, or the default app directory.

    Priority: explicit body param > stored settings.json value > the default
    app data directory (`<source_root>/library`).
    The returned path is validated through ``resolve_library_root`` so callers
    never receive an empty or relative root.
    """
    explicit = (body or {}).get("library_root", "")
    return str(resolve_library_root(explicit or None))


@router.get("/status")
async def library_status() -> LibraryStatus:
    """Get library configuration status.

    Reports `configured: true` whenever the resolved library root either was
    explicitly configured OR can be auto-created from the default app data
    directory (`<source_root>/library`).
    """
    root = _resolve_library_root()

    def _status_sync() -> tuple[bool, int]:
        try:
            library_service.ensure_writable_root(root)
            store = library_service.LibraryStore.get(root)
            return True, store.doc_count()
        except (OSError, PermissionError):
            return False, 0

    configured, doc_count = await asyncio.to_thread(_status_sync)
    return LibraryStatus(configured=configured, root=root, doc_count=doc_count)


@router.post("/documents")
async def library_list_documents(
    body: LibraryListDocumentsRequest,
) -> LibraryDocumentsResponse:
    """List all documents."""
    root = _resolve_library_root(body.model_dump() if body.library_root else None)
    store = library_service.LibraryStore.get(root)
    docs = await asyncio.to_thread(store.list_documents)
    return LibraryDocumentsResponse(documents=[d.to_dict() for d in docs])


@router.post("/documents/import", response_model=LibraryImportDocumentResponse)
async def library_import_document(
    file: Annotated[UploadFile, File(description="PDF document")],
    library_root: str = Form(""),
    title: str = Form("", max_length=512),
) -> LibraryImportDocumentResponse:
    """Register an uploaded PDF and queue its Extract -> Markdown -> Patent run.

    This is the workspace Import button's transport: the browser holds file
    bytes, which the JSON capability body cannot carry. The agent's
    ``import_pdf`` capability imports a path already inside the library; both
    call :mod:`mbforge.service.use_cases.documents.importing`, so registration
    and the enqueue decision have one implementation. The SAR surface stays
    read-only (`GET /api/v1/sar/{doc_id}/csv`).

    The upload is streamed to ``.mbforge/uploads`` and validated as a PDF; the
    store then content-addresses it into ``storage/{doc_id}/`` (identical bytes
    deduplicate to the existing document). Enqueueing honors
    ``ingest.auto_enqueue_on_import``: with it disabled the document is still
    registered and ``job_id`` is null.
    """
    root = str(resolve_library_root(library_root or None))
    upload_path, filename = await save_pdf_upload(file, root)
    try:
        imported = await importing.import_uploaded_file(
            root,
            upload_path,
            filename,
            title.strip() or Path(filename).stem,
        )
        return LibraryImportDocumentResponse(
            doc_id=imported.doc_id,
            title=imported.title,
            file_name=imported.file_name,
            status=imported.status,
            job_id=imported.job_id,
        )
    finally:
        await file.close()
        await asyncio.to_thread(upload_path.unlink, missing_ok=True)


@router.get("/documents/{doc_id}/file")
@router.head("/documents/{doc_id}/file")
async def library_get_document_file(
    doc_id: str, library_root: str | None = None
) -> FileResponse:
    """Stream the original PDF bytes for a library document."""
    validate_doc_id(doc_id)
    root = _resolve_library_root(
        {"library_root": library_root} if library_root else None
    )
    pdf_path = await asyncio.to_thread(
        library_service.resolve_document_pdf, root, doc_id
    )
    return FileResponse(
        pdf_path,
        media_type="application/pdf",
        filename=Path(pdf_path).name,
    )


@router.get("/documents/{doc_id}/markdown")
async def library_get_markdown(
    doc_id: str, library_root: str | None = None
) -> PlainTextResponse:
    validate_doc_id(doc_id)
    root = _resolve_library_root(
        {"library_root": library_root} if library_root else None
    )
    text = await asyncio.to_thread(library_service.read_document_markdown, root, doc_id)
    return PlainTextResponse(text)


@router.get("/documents/{doc_id}/report")
async def library_get_report(doc_id: str, library_root: str | None = None) -> Response:
    """Return the pipeline report.json for a document."""
    validate_doc_id(doc_id)
    root = _resolve_library_root(
        {"library_root": library_root} if library_root else None
    )
    content = await asyncio.to_thread(
        library_service.read_document_report, root, doc_id
    )
    return Response(content=content, media_type="application/json")


@router.get("/documents/{doc_id}/patent-facts")
async def library_get_patent_facts(
    doc_id: str, library_root: str | None = None
) -> Response:
    """Return the Patent-stage facts for a document."""
    validate_doc_id(doc_id)
    root = _resolve_library_root(
        {"library_root": library_root} if library_root else None
    )
    content = await asyncio.to_thread(library_service.read_patent_facts, root, doc_id)
    return Response(content=content, media_type="application/json")


@router.get(
    "/documents/{doc_id}/evidence",
    response_model=list[LibraryEvidenceItem],
)
async def library_get_document_evidence(
    doc_id: str,
    page: int = Query(..., ge=1),
    library_root: str | None = None,
) -> list[LibraryEvidenceItem]:
    """Return the current document page's canonical SQL source evidence."""
    root = _resolve_library_root(
        {"library_root": library_root} if library_root else None
    )
    validate_doc_id(doc_id)
    annotated = await asyncio.to_thread(
        source_evidence.list_page_evidence_with_paragraphs,
        root,
        doc_id,
        page,
    )
    return [
        LibraryEvidenceItem(
            **entry.evidence.to_dict(),
            category=category_of(entry.evidence.kind),
            paragraph_id=entry.paragraph_id,
            paragraph_number=entry.paragraph_number,
            paragraph_start=entry.paragraph_start,
            paragraph_line=entry.paragraph_line,
            indent_level=entry.indent_level,
        )
        for entry in annotated
    ]


@router.get(
    "/documents/{doc_id}/evidence/{evidence_id}", response_model=LibraryEvidenceItem
)
async def library_resolve_document_evidence(
    doc_id: str, evidence_id: str, library_root: str | None = None
) -> LibraryEvidenceItem:
    root = str(resolve_library_root(library_root))
    validate_doc_id(doc_id)
    evidence = await asyncio.to_thread(source_evidence.resolve, root, evidence_id)
    if evidence is None or evidence.doc_id != doc_id:
        raise NotFoundError("Source evidence is unavailable in this document")
    return LibraryEvidenceItem(
        **evidence.to_dict(), category=category_of(evidence.kind)
    )


@router.post("/documents/delete", response_model=LibraryDeleteDocumentsResponse)
async def library_delete_documents(
    body: LibraryDeleteDocumentsRequest,
) -> LibraryDeleteDocumentsResponse:
    """Delete documents: stored PDF, artifacts, SQL rows and their jobs.

    A live job is cancelled first — deleting a document whose worker thread
    still owns it would let that thread write a half-deleted document back.
    The browser is the only caller; the confirmation happens there because the
    readings a document owns are dropped with it and cannot be recovered.
    """
    root = str(resolve_library_root(body.library_root))
    doc_ids = [doc_id for doc_id in dict.fromkeys(body.doc_ids) if doc_id]
    if not doc_ids:
        raise ValidationError("doc_ids must not be empty")
    for doc_id in doc_ids:
        validate_doc_id(doc_id)

    await ingest.cancel_batch(root, doc_ids)
    deleted = await asyncio.to_thread(
        library_service.LibraryStore.get(root).delete_documents, doc_ids
    )
    return LibraryDeleteDocumentsResponse(deleted=deleted, doc_ids=doc_ids)


@router.get("/evidence/{evidence_id}", response_model=EvidenceLocationResponse)
async def library_evidence_location(
    evidence_id: str, library_root: str | None = None
) -> EvidenceLocationResponse:
    """Resolve one evidence id to the document page region it points at.

    This is the target of the agent's short ``/e/<evidence_id>`` citation link.
    The link carries only the id, so the workbench asks here for the document,
    page and bbox instead of receiving them in the URL.
    """
    root = str(resolve_library_root(library_root))
    evidence = await asyncio.to_thread(source_evidence.resolve, root, evidence_id)
    if evidence is None:
        raise NotFoundError("Source evidence is unavailable")
    return EvidenceLocationResponse(
        evidence_id=evidence.evidence_id,
        doc_id=evidence.doc_id,
        page=evidence.page,
        bbox=evidence.bbox,
        kind=evidence.kind,
        category=category_of(evidence.kind),
    )


@router.get("/documents/{doc_id}/crop")
async def library_get_crop(
    doc_id: str, rel_path: str, library_root: str | None = None
) -> FileResponse:
    """Serve a single cropped molecule image.

    `rel_path` is the filename relative to `storage/{doc_id}/crops/`
    (e.g. ``WO2026035726A1_20pg_page_0003_mol_0002.png``).
    """
    root = _resolve_library_root(
        {"library_root": library_root} if library_root else None
    )
    target_path = await asyncio.to_thread(
        library_service.resolve_crop_path, root, doc_id, rel_path
    )
    return FileResponse(str(target_path), media_type="image/png")
