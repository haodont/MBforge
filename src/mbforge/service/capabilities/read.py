"""Read-only document and evidence capabilities exposed to agents.

Patent facts, molecule search, and page/structure visual actions live in the
sibling ``read_patent``, ``read_molecules`` and ``read_visual`` modules.
"""

from __future__ import annotations

import asyncio
from typing import Annotated, Any, Literal, get_args

from pydantic import BaseModel, Field, RootModel

from mbforge.contracts.measurement import ReviewStatus as MeasurementReviewStatus
from mbforge.domain.evidence_kind import CATEGORIES
from mbforge.domain.patent import (
    ROLE_COMPOUND,
    ROLE_EXAMPLE,
    ROLE_INTERMEDIATE,
    ROLE_PREPARATION,
    ROLE_REAGENT,
    STATUS_FAILED,
    STATUS_PENDING,
    STATUS_RESOLVED,
    STRUCTURE_MISSING,
    STRUCTURE_PENDING,
    STRUCTURE_RESOLVED,
)
from mbforge.domain.review import APPROVED, PENDING, REJECTED
from mbforge.foundation.errors import NotFoundError, ValidationError
from mbforge.foundation.layout import LibraryLayout
from mbforge.service.capabilities.registry import (
    DOC_ID_DESCRIPTION,
    Capability,
    CapabilityContext,
    CapabilityResult,
    doc_id_field,
    register,
)
from mbforge.service.dto.review import ReviewKind
from mbforge.service.pipeline.layout.labels import kind_vocab
from mbforge.service.pipeline.patent.sections import SECTION_KINDS
from mbforge.service.ports import get_repositories
from mbforge.service.use_cases.documents import source_evidence
from mbforge.service.use_cases.documents.library import LibraryStore
from mbforge.service.use_cases.pipeline import ingest


class DocumentMatch(BaseModel):
    doc_id: str
    title: str
    file_name: str
    page_count: int
    status: str


class ResolveDocumentInput(BaseModel):
    query: str = Field(
        "",
        max_length=512,
        description=(
            "Title, file name, or the 8-character doc_id. Leave empty to "
            "list every document in the library."
        ),
    )
    limit: int = Field(5, ge=1, le=100, description="Maximum matches to return.")


class ResolveDocumentOutput(BaseModel):
    matches: list[DocumentMatch]


class GetDocumentInput(BaseModel):
    doc_id: str = doc_id_field()


class GetDocumentOutput(BaseModel):
    doc_id: str
    title: str
    file_name: str = Field(
        ...,
        description=(
            "Stored PDF filename under storage/{doc_id}/; use this exact name, "
            "never assume source.pdf."
        ),
    )
    page_count: int
    status: str
    created_at: str
    has_markdown: bool
    has_patent_facts: bool


class GetDocumentMarkdownInput(BaseModel):
    doc_id: str = doc_id_field()
    offset: int = Field(0, ge=0, description="Character offset into document.md.")
    max_chars: int = Field(
        20000,
        ge=1000,
        le=200000,
        description="Maximum characters to return in this page.",
    )


class GetDocumentMarkdownOutput(BaseModel):
    doc_id: str
    content: str
    offset: int
    next_offset: int | None


class DocumentReadInput(BaseModel):
    """One document: its metadata, or a chunk of the assembled Markdown."""

    part: Literal["info", "markdown"] = Field(
        "info",
        description=(
            "`info` returns metadata and which artifacts exist; `markdown` "
            "returns a body chunk and ignores the paging fields on `info`."
        ),
    )
    doc_id: str = doc_id_field()
    offset: int = Field(0, ge=0, description="Character offset into document.md.")
    max_chars: int = Field(
        20000,
        ge=1000,
        le=200000,
        description="Maximum characters to return in this page.",
    )


class DocumentReadOutput(BaseModel):
    part: Literal["info", "markdown"]
    doc_id: str
    title: str | None = None
    file_name: str | None = None
    page_count: int | None = None
    status: str | None = None
    created_at: str | None = None
    has_markdown: bool | None = None
    has_patent_facts: bool | None = None
    content: str | None = None
    offset: int | None = None
    next_offset: int | None = None


class ListEvidenceInput(BaseModel):
    doc_id: str = doc_id_field()
    page: int | None = Field(
        None, ge=1, description="Restrict to one 1-based PDF page."
    )
    kind: str | None = Field(
        None,
        max_length=32,
        description=(
            "Producer label to filter; call get_vocabulary for the closed set. "
            "An unknown kind is rejected."
        ),
    )
    offset: int = Field(0, ge=0, description="Number of matching rows to skip.")
    limit: int = Field(50, ge=1, le=200, description="Maximum evidence rows to return.")


class EvidenceItem(BaseModel):
    evidence_id: str
    page: int
    kind: str
    raw_text: str
    bbox: list[float]


class ListEvidenceOutput(BaseModel):
    doc_id: str = Field(
        ...,
        description="Canonical document id these evidence rows belong to.",
    )
    items: list[EvidenceItem]


class GetRunInput(BaseModel):
    doc_id: str = doc_id_field()
    job_id: str | None = Field(
        None,
        description="Job id to read. Omit for the document's current job.",
    )


class RunNode(BaseModel):
    stage: str
    status: str
    updated_at: str | None = Field(
        None, description="Last queue-row update; compare it to detect a stalled stage."
    )
    error: str | None = Field(
        None, description="Failure message when this stage failed, truncated."
    )


class GetRunOutput(BaseModel):
    doc_id: str
    job_id: str
    status: str
    nodes: list[RunNode]


class ListRunsInput(BaseModel):
    status: Literal["active", "all"] = Field(
        "active",
        description=(
            "`active` returns documents whose current generation has not "
            "reached a terminal outcome; `all` also returns finished ones."
        ),
    )
    doc_id: str = Field(
        "",
        max_length=128,
        description=f"{DOC_ID_DESCRIPTION} Empty means every document.",
    )
    limit: int = Field(20, ge=1, le=50, description="Maximum documents to return.")


class RunSummary(BaseModel):
    doc_id: str
    job_id: str
    status: str
    created_at: str | int | None = None
    updated_at: str | int | None = None
    nodes: list[RunNode]


class ListRunsOutput(BaseModel):
    items: list[RunSummary]


class RunsGetAction(BaseModel):
    action: Literal["get"]
    doc_id: str = doc_id_field()
    job_id: str | None = Field(None, description="Job id; omit for the current job.")


class RunsListAction(BaseModel):
    action: Literal["list"]
    status: Literal["active", "all"] = Field(
        "active",
        description=(
            "`active` returns documents whose current generation has not "
            "reached a terminal outcome; `all` also returns finished ones."
        ),
    )
    doc_id: str = Field(
        "",
        max_length=128,
        description=f"{DOC_ID_DESCRIPTION} Empty means every document.",
    )
    limit: int = Field(20, ge=1, le=50, description="Maximum documents to return.")


RunsAction = Annotated[RunsGetAction | RunsListAction, Field(discriminator="action")]


class RunsInput(RootModel[RunsAction]):
    """One tool, two actions, each declaring its own parameters.

    `get` needs a ``doc_id`` (plus an optional generation) and `list` does not,
    so the discriminator makes a missing id a schema error instead of a runtime
    guess. The published schema keeps ``type: object`` at its root because
    agent tool parameters require an object root.
    """

    @classmethod
    def __get_pydantic_json_schema__(cls, schema: Any, handler: Any) -> Any:
        json_schema = handler(schema)
        json_schema["type"] = "object"
        return json_schema


class RunsOutput(BaseModel):
    action: Literal["get", "list"]
    doc_id: str | None = None
    job_id: str | None = None
    status: str | None = None
    nodes: list[RunNode] = Field(default_factory=list)
    items: list[RunSummary] = Field(default_factory=list)


class GetWorkerStatusInput(BaseModel):
    """No parameters: the worker status is per active library."""


class GetWorkerStatusOutput(BaseModel):
    status: str = Field(..., description="`online` when a worker task is registered.")
    locked: bool = Field(
        ..., description="True when another process holds the library queue lock."
    )
    active: int = Field(..., description="Queue rows currently processing.")
    backlog: int = Field(..., description="Queue rows waiting to be claimed.")
    total: int = Field(..., description="All queue rows in the library.")
    by_status: dict[str, int]
    model_gate: dict[str, Any] | None = Field(
        None,
        description=(
            "Why claiming is paused when required model weights are missing; "
            "null when the gate is ready or cannot be probed."
        ),
    )


#: Failure text is a preview; the full message stays in ``job_logs``.
_ERROR_PREVIEW_CHARS = 600


def _run_node(row: dict[str, Any]) -> RunNode:
    error = row.get("error")
    updated_at = row.get("updated_at")
    return RunNode(
        stage=str(row.get("stage") or ""),
        status=str(row.get("status") or ""),
        updated_at=str(updated_at) if updated_at else None,
        error=str(error)[:_ERROR_PREVIEW_CHARS] if error else None,
    )


class SearchEvidenceInput(BaseModel):
    """Literal keyword search over canonical source evidence across documents."""

    query: str = Field(..., min_length=1, max_length=400)
    doc_id: str = Field("", max_length=128, description=DOC_ID_DESCRIPTION)
    offset: int = Field(0, ge=0)
    limit: int = Field(20, ge=1, le=50)


class EvidenceMatch(BaseModel):
    evidence_id: str
    doc_id: str
    page: int
    kind: str
    title: str
    file_name: str
    snippet: str
    truncated: bool


class SearchEvidenceOutput(BaseModel):
    items: list[EvidenceMatch]


class GetVocabularyInput(BaseModel):
    """No parameters: the vocabularies are library-independent."""


class GetVocabularyOutput(BaseModel):
    """Every closed label set an agent may pass or receive.

    These are the vocabularies the pipeline mints; nothing here is a guess from
    observed rows. ``evidence_kinds`` maps each producer label to its category,
    and an unknown ``kind`` filter is rejected rather than answered with an
    empty page. The two review vocabularies differ by store on purpose.
    """

    evidence_kinds: dict[str, str]
    evidence_categories: list[str]
    section_kinds: list[str]
    entry_roles: list[str]
    structure_statuses: list[str]
    fact_statuses: list[str]
    molecule_review_statuses: list[str]
    measurement_review_statuses: list[str]
    review_kinds: list[str]


async def resolve_document(
    context: CapabilityContext, request: ResolveDocumentInput
) -> CapabilityResult:
    def _search() -> list[dict[str, Any]]:
        store = LibraryStore.get(context.library_root)
        if not request.query.strip():
            # No query is a listing request: every document, so an agent never
            # has to guess title prefixes to discover what the library holds.
            documents = store.list_documents()
        else:
            exact = store.load_document(request.query)
            documents = (
                [exact]
                if exact is not None
                else store.search_documents(request.query, limit=request.limit + 1)
            )
        return [document.to_dict() for document in documents]

    rows = await asyncio.to_thread(_search)
    truncated = len(rows) > request.limit
    return CapabilityResult(
        data=ResolveDocumentOutput(
            matches=[
                DocumentMatch(
                    **row,
                )
                for row in rows[: request.limit]
            ]
        ),
        truncated=truncated,
    )


async def get_document(
    context: CapabilityContext, request: GetDocumentInput
) -> CapabilityResult:
    store = LibraryStore.get(context.library_root)
    document = await asyncio.to_thread(store.load_document, request.doc_id)
    if document is None:
        raise NotFoundError("document not found", detail=request.doc_id)

    layout = LibraryLayout(context.library_root)
    payload = document.to_dict()
    payload["has_markdown"] = layout.document_md(request.doc_id).is_file()
    payload["has_patent_facts"] = (
        layout.storage_dir(request.doc_id) / "patent_facts.json"
    ).is_file()
    return CapabilityResult(data=GetDocumentOutput(**payload))


async def get_document_markdown(
    context: CapabilityContext, request: GetDocumentMarkdownInput
) -> CapabilityResult:
    path = LibraryLayout(context.library_root).document_md(request.doc_id)
    if not path.is_file():
        raise NotFoundError("document markdown not available", detail=request.doc_id)
    text = await asyncio.to_thread(path.read_text, encoding="utf-8")
    chunk = text[request.offset : request.offset + request.max_chars]
    next_offset = (
        request.offset + request.max_chars
        if request.offset + request.max_chars < len(text)
        else None
    )
    return CapabilityResult(
        data=GetDocumentMarkdownOutput(
            doc_id=request.doc_id,
            content=chunk,
            offset=request.offset,
            next_offset=next_offset,
        ),
        truncated=next_offset is not None,
        next_offset=next_offset,
    )


async def document_read(
    context: CapabilityContext, request: DocumentReadInput
) -> CapabilityResult:
    """Dispatch the two document reads through one agent-facing tool."""
    if request.part == "markdown":
        result = await get_document_markdown(
            context,
            GetDocumentMarkdownInput(
                doc_id=request.doc_id,
                offset=request.offset,
                max_chars=request.max_chars,
            ),
        )
        return CapabilityResult(
            data=DocumentReadOutput(part="markdown", **result.data.model_dump()),
            truncated=result.truncated,
            next_offset=result.next_offset,
        )
    result = await get_document(context, GetDocumentInput(doc_id=request.doc_id))
    return CapabilityResult(
        data=DocumentReadOutput(part="info", **result.data.model_dump())
    )


def _require_known_kind(kind: str) -> None:
    """Reject a ``kind`` no producer mints instead of answering with an empty page."""
    vocabulary = kind_vocab()
    if kind not in vocabulary:
        raise ValidationError(
            "unknown evidence kind",
            detail=kind,
            context={"valid_kinds": sorted(vocabulary)},
        )


async def list_evidence(
    context: CapabilityContext, request: ListEvidenceInput
) -> CapabilityResult:
    if request.kind is not None:
        _require_known_kind(request.kind)
    store = LibraryStore.get(context.library_root)
    document = await asyncio.to_thread(store.load_document, request.doc_id)
    if document is None:
        raise NotFoundError("document not found", detail=request.doc_id)
    records = await asyncio.to_thread(
        source_evidence.list_evidence,
        context.library_root,
        request.doc_id,
        request.page,
        request.kind,
        limit=request.limit + 1,
        offset=request.offset,
    )
    truncated = len(records) > request.limit
    page = records[: request.limit]
    next_offset = request.offset + request.limit if truncated else None
    return CapabilityResult(
        data=ListEvidenceOutput(
            doc_id=request.doc_id,
            items=[EvidenceItem(**record.to_dict()) for record in page],
        ),
        truncated=next_offset is not None,
        next_offset=next_offset,
    )


async def get_run(context: CapabilityContext, request: GetRunInput) -> CapabilityResult:
    job_id = request.job_id
    if job_id is None:
        job_id = await asyncio.to_thread(
            ingest.current_job_id, context.library_root, request.doc_id
        )
    rows = await ingest.list_doc_tasks(context.library_root, request.doc_id, job_id)
    if not rows:
        raise NotFoundError(
            "document pipeline not found",
            detail=f"{request.doc_id} job {job_id}",
        )

    status = await asyncio.to_thread(
        ingest.fetch_doc_status, context.library_root, request.doc_id, job_id
    )
    run = rows[0]
    status_map = {
        "success": "done",
        "running": "processing",
        "error": "failed",
        "pending": "pending",
    }
    error = str(run.get("error") or "")[:_ERROR_PREVIEW_CHARS] or None
    nodes = [
        RunNode(
            stage=stage,
            status=status_map.get(value, value),
            updated_at=str(run.get("updated_at") or ""),
            error=error if value == "error" else None,
        )
        for stage, value in (run.get("stage_statuses") or {}).items()
    ]
    return CapabilityResult(
        data=GetRunOutput(
            doc_id=request.doc_id,
            job_id=str(job_id),
            status=status or "unknown",
            nodes=nodes,
        )
    )


async def list_runs(
    context: CapabilityContext, request: ListRunsInput
) -> CapabilityResult:
    rows = await ingest.list_runs(
        context.library_root,
        doc_id=request.doc_id,
        active_only=request.status == "active",
        limit=request.limit,
    )
    return CapabilityResult(
        data=ListRunsOutput(
            items=[
                RunSummary(
                    doc_id=str(row["doc_id"]),
                    job_id=str(row["job_id"]),
                    status=str(row.get("status") or "unknown"),
                    created_at=row.get("created_at"),
                    updated_at=row.get("updated_at"),
                    nodes=[_run_node(node) for node in row.get("nodes") or []],
                )
                for row in rows
            ]
        )
    )


async def runs(context: CapabilityContext, request: RunsInput) -> CapabilityResult:
    """Dispatch a single-document read and the pipeline list through one tool."""
    action = request.root
    if isinstance(action, RunsGetAction):
        result = await get_run(
            context,
            GetRunInput(doc_id=action.doc_id, job_id=action.job_id),
        )
        return CapabilityResult(
            data=RunsOutput(action="get", **result.data.model_dump())
        )
    result = await list_runs(
        context,
        ListRunsInput(status=action.status, doc_id=action.doc_id, limit=action.limit),
    )
    return CapabilityResult(data=RunsOutput(action="list", **result.data.model_dump()))


async def get_worker_status(
    context: CapabilityContext, _request: GetWorkerStatusInput
) -> CapabilityResult:
    payload = await ingest.worker_health_payload(context.library_root)
    return CapabilityResult(
        data=GetWorkerStatusOutput(
            status=str(payload["status"]),
            locked=bool(payload["locked"]),
            active=int(payload["active"]),
            backlog=int(payload["backlog"]),
            total=int(payload["total"]),
            by_status={
                str(key): int(value)
                for key, value in (payload.get("by_status") or {}).items()
            },
            model_gate=payload.get("model_gate"),
        )
    )


async def search_evidence(
    context: CapabilityContext, request: SearchEvidenceInput
) -> CapabilityResult:
    """Search extracted SQL evidence without loading the whole library."""
    rows = await asyncio.to_thread(
        get_repositories(context.library_root).evidence.search,
        request.query,
        doc_id=request.doc_id,
        limit=request.limit + 1,
        offset=request.offset,
    )
    truncated = len(rows) > request.limit
    page = rows[: request.limit]
    return CapabilityResult(
        data=SearchEvidenceOutput(items=[EvidenceMatch(**row) for row in page]),
        truncated=truncated,
        next_offset=request.offset + request.limit if truncated else None,
    )


async def get_vocabulary(
    context: CapabilityContext, request: GetVocabularyInput
) -> CapabilityResult:
    """Report the closed label sets the pipeline mints."""
    return CapabilityResult(
        data=GetVocabularyOutput(
            evidence_kinds=dict(sorted(kind_vocab().items())),
            evidence_categories=sorted(CATEGORIES),
            section_kinds=list(SECTION_KINDS),
            entry_roles=[
                ROLE_EXAMPLE,
                ROLE_PREPARATION,
                ROLE_COMPOUND,
                ROLE_INTERMEDIATE,
                ROLE_REAGENT,
            ],
            structure_statuses=[
                STRUCTURE_MISSING,
                STRUCTURE_PENDING,
                STRUCTURE_RESOLVED,
            ],
            fact_statuses=[STATUS_PENDING, STATUS_RESOLVED, STATUS_FAILED],
            molecule_review_statuses=[PENDING, APPROVED, REJECTED],
            measurement_review_statuses=list(get_args(MeasurementReviewStatus)),
            review_kinds=list(get_args(ReviewKind)),
        )
    )


register(
    Capability(
        name="resolve_document",
        description=(
            "Find library documents by exact doc_id or by title/file-name "
            "substring, or list every document when query is empty. Start "
            "here: an empty query returns the whole library in one call "
            "instead of probing title prefixes. Each match carries its "
            "8-character doc_id, which every other capability also accepts, as "
            "do the exact title and file name."
        ),
        input_model=ResolveDocumentInput,
        output_model=ResolveDocumentOutput,
        mutating=False,
        handler=resolve_document,
    )
)


register(
    Capability(
        name="document_read",
        description=(
            "Read one document: part=info returns metadata and whether "
            "Markdown/Patent facts exist; part=markdown returns a chunk of the "
            "assembled Markdown (narrative text only; use query_activities for "
            "structured readings)."
        ),
        input_model=DocumentReadInput,
        output_model=DocumentReadOutput,
        mutating=False,
        handler=document_read,
    )
)


register(
    Capability(
        name="list_evidence",
        description="List canonical source evidence for one document page or kind. kind must be a label the producers mint — call get_vocabulary for that set; an unregistered kind is rejected instead of answered with an empty page. For kind=molecule the raw_text is a JSON envelope, not printed text.",
        input_model=ListEvidenceInput,
        output_model=ListEvidenceOutput,
        mutating=False,
        handler=list_evidence,
    )
)


register(
    Capability(
        name="get_vocabulary",
        description=(
            "Return every closed label set an agent may pass or receive: "
            "evidence kind → category, Patent section kinds, compound entry "
            "roles, structure/fact lifecycle values and the two review "
            "vocabularies. Call this before filtering by kind or reading a "
            "status instead of guessing; a wrong guess returns an empty page, "
            "not an error."
        ),
        input_model=GetVocabularyInput,
        output_model=GetVocabularyOutput,
        mutating=False,
        handler=get_vocabulary,
    )
)


register(
    Capability(
        name="search_evidence",
        description="Search extracted SQL source text across documents; returns bounded snippets with document, page, kind and pagination. An empty result does not prove absence. Use query_activities for structured activity values.",
        input_model=SearchEvidenceInput,
        output_model=SearchEvidenceOutput,
        mutating=False,
        handler=search_evidence,
    )
)


register(
    Capability(
        name="runs",
        description=(
            "Read document pipeline state. action=get returns one document's "
            "current (or requested) generation, its aggregated status and stage "
            "nodes (each with updated_at and, after a failure, the stage error); "
            "action=list returns documents newest first, defaulting to "
            "pending/processing/finalizing, so call it after resuming a session or "
            "when asked what is running."
        ),
        input_model=RunsInput,
        output_model=RunsOutput,
        mutating=False,
        handler=runs,
    )
)


register(
    Capability(
        name="get_worker_status",
        description=(
            "Return queue health: worker online/offline, library lock state, "
            "active/backlog counts, and the model gate. Call it when a run "
            "stays pending to report whether the worker is absent, another "
            "process owns the library, or required model weights are missing."
        ),
        input_model=GetWorkerStatusInput,
        output_model=GetWorkerStatusOutput,
        mutating=False,
        handler=get_worker_status,
    )
)
