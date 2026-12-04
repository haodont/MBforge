"""Mutating capabilities; every handler requires edit mode at the registry."""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, Field

from mbforge.contracts.review_proposal import ReviewProposal, ReviewProposalResult
from mbforge.foundation.errors import (
    ConflictError,
    NotFoundError,
    PathTraversalError,
    ValidationError,
)
from mbforge.service.capabilities.registry import (
    Capability,
    CapabilityContext,
    CapabilityResult,
    doc_id_field,
    register,
)
from mbforge.service.use_cases import review_proposals
from mbforge.service.use_cases.documents import importing
from mbforge.service.use_cases.documents.library import LibraryStore
from mbforge.service.use_cases.pipeline import ingest

_document_locks: dict[tuple[str, str], asyncio.Lock] = {}


class JobRef(BaseModel):
    """One document processing job queued for processing."""

    doc_id: str
    job_id: str


def _document_lock(library_root: str, doc_id: str) -> asyncio.Lock:
    key = (library_root, doc_id)
    lock = _document_locks.get(key)
    if lock is None:
        lock = asyncio.Lock()
        _document_locks[key] = lock
    return lock


class ImportPdfInput(BaseModel):
    path: str = Field(
        ...,
        min_length=1,
        max_length=4096,
        description=(
            "PDF path inside the active library; relative paths resolve against "
            "the library root."
        ),
    )
    title: str = Field("", max_length=512, description="Optional document title.")


class ImportPdfOutput(BaseModel):
    doc_id: str
    title: str
    file_name: str
    status: str
    job_id: str | None = None


class SubmitExtractionInput(BaseModel):
    doc_id: str = doc_id_field()


class SubmitExtractionOutput(BaseModel):
    doc_id: str
    job_id: str


class SubmitPatentAnalysisInput(BaseModel):
    doc_id: str = doc_id_field()


class SubmitPatentAnalysisOutput(BaseModel):
    jobs: list[JobRef] = Field(default_factory=list)
    enqueued: int
    skipped: int


class ReingestDocumentInput(BaseModel):
    doc_id: str = doc_id_field()


class ReingestDocumentOutput(BaseModel):
    doc_id: str
    job_id: str


class RunActionInput(BaseModel):
    action: Literal["cancel", "retry"] = Field(
        ...,
        description=(
            "`cancel` stops an active document job; `retry` creates a new job from "
            "the failed stage."
        ),
    )
    doc_id: str = doc_id_field()


class RunActionOutput(BaseModel):
    action: Literal["cancel", "retry"]
    doc_id: str
    updated: int


class ProposeReviewInput(BaseModel):
    items: list[ReviewProposal] = Field(
        ...,
        min_length=1,
        max_length=50,
        description="Proposals a human will confirm or reject; nothing is applied.",
    )


class ProposeReviewOutput(BaseModel):
    items: list[ReviewProposalResult] = Field(default_factory=list)


def _resolve_import_path(library_root: str, raw: str) -> Path:
    """Resolve a path only inside the active library (no arbitrary filesystem)."""
    if not raw.strip():
        raise ValidationError("path is required")
    root = Path(library_root).resolve()
    candidate = Path(raw).expanduser()
    if not candidate.is_absolute():
        candidate = root / candidate
    resolved = candidate.resolve()
    try:
        resolved.relative_to(root)
    except ValueError as exc:
        raise PathTraversalError(
            "path escapes the library root", detail=str(resolved)
        ) from exc
    if not resolved.is_file():
        raise NotFoundError("PDF not found", detail=str(resolved))
    return resolved


async def _active_job_id(library_root: str, doc_id: str) -> str | None:
    return await asyncio.to_thread(ingest.active_job_id, library_root, doc_id)


async def import_pdf(
    context: CapabilityContext, request: ImportPdfInput
) -> CapabilityResult:
    path = _resolve_import_path(context.library_root, request.path)
    imported = await importing.import_library_path(
        context.library_root, path, request.title
    )
    return CapabilityResult(
        data=ImportPdfOutput(
            doc_id=imported.doc_id,
            title=imported.title,
            file_name=imported.file_name,
            status=imported.status,
            job_id=imported.job_id,
        )
    )


async def submit_extraction(
    context: CapabilityContext, request: SubmitExtractionInput
) -> CapabilityResult:
    async with _document_lock(context.library_root, request.doc_id):
        store = LibraryStore.get(context.library_root)
        document = await asyncio.to_thread(store.load_document, request.doc_id)
        if document is None:
            raise NotFoundError("document not found", detail=request.doc_id)
        active = await _active_job_id(context.library_root, request.doc_id)
        if active is not None:
            raise ConflictError(
                "document already has an active job", detail=str(active)
            )
        enqueued = await ingest.enqueue(context.library_root, request.doc_id)
    return CapabilityResult(
        data=SubmitExtractionOutput(
            doc_id=request.doc_id,
            job_id=enqueued.job_id,
        )
    )


async def submit_patent_analysis(
    context: CapabilityContext, request: SubmitPatentAnalysisInput
) -> CapabilityResult:
    """Queue the Patent stage once Extract has produced source evidence."""
    from mbforge.service.use_cases.documents.source_evidence import list_evidence

    async with _document_lock(context.library_root, request.doc_id):
        store = LibraryStore.get(context.library_root)
        document = await asyncio.to_thread(store.load_document, request.doc_id)
        if document is None:
            raise NotFoundError("document not found", detail=request.doc_id)
        evidence = await asyncio.to_thread(
            list_evidence, context.library_root, request.doc_id
        )
        if not evidence:
            raise ValidationError(
                "document has no extracted source evidence; run submit_extraction first",
                detail=request.doc_id,
            )
        active = await _active_job_id(context.library_root, request.doc_id)
        if active is not None:
            raise ConflictError(
                "document already has an active job", detail=str(active)
            )
        result = await ingest.enqueue_patent_analysis(
            context.library_root, [request.doc_id]
        )
    return CapabilityResult(
        data=SubmitPatentAnalysisOutput(
            jobs=[
                JobRef(doc_id=item.doc_id, job_id=item.job_id) for item in result.jobs
            ],
            enqueued=result.updated,
            skipped=result.skipped,
        )
    )


async def reingest_document(
    context: CapabilityContext, request: ReingestDocumentInput
) -> CapabilityResult:
    async with _document_lock(context.library_root, request.doc_id):
        store = LibraryStore.get(context.library_root)
        document = await asyncio.to_thread(store.load_document, request.doc_id)
        if document is None:
            raise NotFoundError("document not found", detail=request.doc_id)
        source = await asyncio.to_thread(store.resolve_file, request.doc_id)
        if source is None:
            raise NotFoundError("document source file not found", detail=request.doc_id)
        active = await _active_job_id(context.library_root, request.doc_id)
        if active is not None:
            raise ConflictError(
                "document already has an active job", detail=str(active)
            )
        await asyncio.to_thread(store.clear_pipeline_data, request.doc_id)
        enqueued = await ingest.enqueue(context.library_root, request.doc_id)
    return CapabilityResult(
        data=ReingestDocumentOutput(
            doc_id=request.doc_id,
            job_id=enqueued.job_id,
        )
    )


async def run_control(
    context: CapabilityContext, request: RunActionInput
) -> CapabilityResult:
    """Cancel a live job or create its retry job from the failed stage."""
    batch = ingest.cancel_batch if request.action == "cancel" else ingest.retry_batch
    result = await batch(context.library_root, [request.doc_id])
    if result.updated == 0:
        raise NotFoundError("document pipeline not found", detail=request.doc_id)
    return CapabilityResult(
        data=RunActionOutput(
            action=request.action, doc_id=request.doc_id, updated=result.updated
        )
    )


async def propose_review(
    context: CapabilityContext, request: ProposeReviewInput
) -> CapabilityResult:
    """Record agent proposals; a human still confirms or rejects every one."""
    results = await asyncio.to_thread(
        review_proposals.propose_items, context.library_root, request.items
    )
    return CapabilityResult(data=ProposeReviewOutput(items=results))


register(
    Capability(
        name="import_pdf",
        description=(
            "Register a PDF already inside the active library directory and, "
            "unless ingest.auto_enqueue_on_import is disabled, queue the full "
            "Extract -> Markdown -> Patent job. Returns the document id and "
            "job_id (null when not queued or the enqueue failed)."
        ),
        input_model=ImportPdfInput,
        output_model=ImportPdfOutput,
        mutating=True,
        handler=import_pdf,
    )
)
register(
    Capability(
        name="submit_extraction",
        description=(
            "Submit a registered document to the full Extract -> Markdown -> "
            "Patent run. Observe progress with `runs` (action get); this call "
            "returns as soon as the job is queued."
        ),
        input_model=SubmitExtractionInput,
        output_model=SubmitExtractionOutput,
        mutating=True,
        handler=submit_extraction,
    )
)
register(
    Capability(
        name="submit_patent_analysis",
        description=(
            "Re-derive Patent facts for a document whose Extract evidence "
            "exists (for example after the evidence changed). Import already "
            "runs Patent. Observe the job with `runs`, then read "
            "get_patent_result."
        ),
        input_model=SubmitPatentAnalysisInput,
        output_model=SubmitPatentAnalysisOutput,
        mutating=True,
        handler=submit_patent_analysis,
    )
)
register(
    Capability(
        name="reingest_document",
        description=(
            "Clear pipeline outputs and submit the document again. The CLI "
            "notifies the session when the run ends."
        ),
        input_model=ReingestDocumentInput,
        output_model=ReingestDocumentOutput,
        mutating=True,
        handler=reingest_document,
    )
)
register(
    Capability(
        name="run_control",
        description=(
            "Act on one pipeline run: action=cancel stops an active job, "
            "action=retry creates a new job from the failed stage."
        ),
        input_model=RunActionInput,
        output_model=RunActionOutput,
        mutating=True,
        handler=run_control,
    )
)
register(
    Capability(
        name="propose_review",
        description=(
            "File review proposals for a human decision; never applies a value "
            "and refuses targets a human already decided."
        ),
        input_model=ProposeReviewInput,
        output_model=ProposeReviewOutput,
        mutating=True,
        handler=propose_review,
    )
)
