"""Ingest use-case facade — the single entry point for job operations.

All paths that need to submit a document for pipeline processing go through
:func:`enqueue`. The caller provides a ``doc_id`` and a ``library_root``; the
facade loads the document's registry row to resolve the source file path,
creates a ``jobs`` row (via the infra job DAO), and wakes the per-library
worker.

A live job (``pending``/``processing``/``finalizing``) is never replaced
destructively: ``force=False`` returns it unchanged, ``force=True`` cancels it
before creating the next job. Retrying a failed/cancelled job creates a new
job whose ``start_stage`` resumes at the failed stage, leaving prior artifacts
intact.

Use-case orchestration lives here; SQL primitives live in
:mod:`mbforge.server.ingest.queue` and the worker loop in
:mod:`mbforge.server.ingest.worker`.
"""

from __future__ import annotations

import asyncio
import json
import threading
import time
from collections.abc import AsyncIterator, Awaitable, Callable, Sequence
from dataclasses import dataclass, field
from typing import Any

from mbforge.foundation.errors import NotFoundError, ValidationError
from mbforge.foundation.logger import get_logger
from mbforge.foundation.queue_contract import (
    INGEST_TERMINAL_STATUSES,
    PIPELINE_STAGES,
    stage_suffix,
)
from mbforge.service.ports import get_runtime

logger = get_logger("mbforge.service.use_cases.ingest")
_enqueue_lock = threading.Lock()

#: Default stage suffix for import/re-ingest: the whole boundary.
IMPORT_STAGES: tuple[str, ...] = ("extract", "markdown", "patent")

#: Stage suffix for re-deriving Patent facts alone.
PATENT_STAGES: tuple[str, ...] = ("patent",)


def _queue() -> Any:
    return get_runtime().ingest_queue


def _worker() -> Any:
    return get_runtime().ingest_worker


__all__ = [
    "IMPORT_STAGES",
    "INGEST_TERMINAL_STATUSES",
    "PATENT_STAGES",
    "BatchActionResult",
    "EnqueuedJob",
    "active_job",
    "active_job_id",
    "auto_enqueue_on_import",
    "cancel_batch",
    "current_job",
    "current_job_id",
    "enqueue",
    "enqueue_patent_analysis",
    "fetch_doc_logs",
    "fetch_doc_status",
    "fetch_logs_since",
    "list_doc_tasks",
    "list_runs",
    "list_tasks",
    "queue_snapshot",
    "retry_batch",
    "stream_doc_events",
    "worker_status_payload",
]


@dataclass(frozen=True)
class EnqueuedJob:
    """One document processing job queued or already live."""

    doc_id: str
    job_id: str


@dataclass(frozen=True)
class BatchActionResult:
    """Outcome of a batch job mutation (cancel/retry/delete/cleanup)."""

    updated: int = 0
    skipped: int = 0
    error: str | None = None
    jobs: list[EnqueuedJob] = field(default_factory=list)


async def enqueue(
    library_root: str,
    doc_id: str,
    *,
    stages: Sequence[str] | None = None,
    force: bool = False,
) -> EnqueuedJob:
    """Enqueue a registered document for pipeline processing.

    *stages* must be a contiguous suffix of ``extract -> markdown -> patent``;
    it defaults to :data:`IMPORT_STAGES`. A Patent-only run uses
    :func:`enqueue_patent_analysis`.

    Raises:
        ValidationError: for empty ids, an unknown/non-contiguous stage
            selection.
        NotFoundError: when the document or its source file is missing.
    """
    if not doc_id:
        raise ValidationError("doc_id is required")
    if not library_root:
        raise ValidationError("library_root is required")

    selected = tuple(stages) if stages is not None else IMPORT_STAGES
    if not selected:
        raise ValidationError("stages must not be empty")
    try:
        suffix = stage_suffix(selected[0])
    except ValueError as exc:
        raise ValidationError(str(exc)) from exc
    if suffix != selected:
        raise ValidationError(
            "stages must be a contiguous suffix of extract, markdown, patent"
        )

    from mbforge.service.use_cases.documents.library import LibraryStore

    store = LibraryStore.get(library_root)
    doc = await asyncio.to_thread(store.load_document, doc_id)
    if doc is None:
        raise NotFoundError("Document not found", detail=f"doc_id={doc_id}")

    file_path = await asyncio.to_thread(store.resolve_file, doc_id)
    if not file_path:
        raise NotFoundError(
            "Document source file not found",
            detail=f"doc_id={doc_id}",
        )

    def _register() -> EnqueuedJob:
        with _enqueue_lock:
            active = _queue().active_job(library_root, doc_id)
            if active is not None:
                if not force:
                    return EnqueuedJob(doc_id=doc_id, job_id=str(active["id"]))
                _queue().cancel_doc(library_root, doc_id)
            _clear_staging(library_root, doc_id)
            job_id = _queue().create_job(
                library_root,
                file_path=file_path,
                doc_id=doc_id,
                start_stage=selected[0],
            )
            return EnqueuedJob(doc_id=doc_id, job_id=job_id)

    enqueued = await asyncio.to_thread(_register)
    ensure_worker(library_root)
    logger.info(
        "Enqueued doc %s job %s (stages=%s)",
        doc_id,
        enqueued.job_id,
        selected,
    )
    return enqueued


def _clear_staging(library_root: str, doc_id: str) -> None:
    """Discard a previous generation's staging directory."""
    from mbforge.service.pipeline.artifacts.staging import (
        cleanup_staging,
        staging_dir,
    )

    cleanup_staging(staging_dir(library_root, doc_id), library_root, doc_id)


def _auto_enqueue_enabled() -> bool:
    from mbforge.foundation import config as app_config

    try:
        return bool(app_config.load_global_config().ingest.auto_enqueue_on_import)
    except Exception as exc:  # noqa: BLE001 — unreadable settings must not block import
        logger.warning("Could not read auto_enqueue_on_import: %s", exc)
        return True


async def auto_enqueue_on_import(library_root: str, doc_id: str) -> EnqueuedJob | None:
    """Queue a freshly imported document, honoring the import setting."""
    if not _auto_enqueue_enabled():
        return None
    try:
        return await enqueue(library_root, doc_id)
    except Exception as exc:  # noqa: BLE001 — bytes are stored; import still succeeded
        logger.warning("Auto-enqueue failed for %s: %s", doc_id, exc)
        return None


async def enqueue_patent_analysis(
    library_root: str, doc_ids: Sequence[str]
) -> BatchActionResult:
    """Queue a Patent-only job for each eligible document."""
    if not library_root:
        raise ValidationError("library_root is required")
    ids = [doc_id for doc_id in dict.fromkeys(doc_ids) if doc_id]
    if not ids:
        raise ValidationError("doc_ids is required")

    from mbforge.service.use_cases.documents.library import LibraryStore
    from mbforge.service.use_cases.documents.source_evidence import list_evidence

    store = LibraryStore.get(library_root)
    enqueued = 0
    skipped = 0
    jobs: list[EnqueuedJob] = []
    for doc_id in ids:
        doc = await asyncio.to_thread(store.load_document, doc_id)
        if doc is None:
            skipped += 1
            continue
        evidence = await asyncio.to_thread(list_evidence, library_root, doc_id)
        if not evidence:
            logger.info("Patent analysis skipped: no source evidence for %s", doc_id)
            skipped += 1
            continue
        if await asyncio.to_thread(_queue().active_job, library_root, doc_id):
            logger.info("Patent analysis deferred: job in flight for %s", doc_id)
            skipped += 1
            continue
        jobs.append(await enqueue(library_root, doc_id, stages=PATENT_STAGES))
        enqueued += 1
    return BatchActionResult(updated=enqueued, skipped=skipped, jobs=jobs)


def ensure_worker(library_root: str) -> None:
    _worker().ensure_queue_worker(library_root)


async def list_tasks(library_root: str) -> list[dict]:
    """Return the current job row for every document, newest first."""
    return await asyncio.to_thread(_queue().list_tasks, library_root)


async def list_doc_tasks(
    library_root: str, doc_id: str, job_id: str | None = None
) -> list[dict]:
    """Return one document job (current by default)."""
    return await asyncio.to_thread(
        _queue().list_doc_tasks, library_root, doc_id, job_id
    )


async def list_runs(
    library_root: str,
    *,
    doc_id: str = "",
    active_only: bool = True,
    limit: int = 20,
) -> list[dict]:
    return await asyncio.to_thread(
        _queue().list_runs,
        library_root,
        doc_id=doc_id or None,
        active_only=active_only,
        limit=limit,
    )


def queue_snapshot(library_root: str) -> dict:
    return _queue().queue_snapshot(library_root)


def current_job_id(library_root: str, doc_id: str) -> str | None:
    return _queue().current_job_id(library_root, doc_id)


def active_job_id(library_root: str, doc_id: str) -> str | None:
    return _queue().active_job_id(library_root, doc_id)


def active_job(library_root: str, doc_id: str) -> dict[str, Any] | None:
    return _queue().active_job(library_root, doc_id)


def current_job(library_root: str, doc_id: str) -> dict[str, Any] | None:
    return _queue().current_job(library_root, doc_id)


def fetch_doc_status(
    library_root: str, doc_id: str, job_id: str | None = None
) -> str | None:
    return _queue().fetch_doc_status(library_root, doc_id, job_id)


def fetch_logs_since(library_root: str, job_id: str, last_seen_id: int) -> list:
    return _queue().fetch_logs_since(library_root, job_id, last_seen_id)


async def fetch_doc_logs(library_root: str, doc_id: str, limit: int) -> list[dict]:
    return await asyncio.to_thread(_queue().fetch_doc_logs, library_root, doc_id, limit)


async def cancel_batch(library_root: str, doc_ids: list[str]) -> BatchActionResult:
    """Cancel the active job of each document and stop its running thread."""
    from mbforge.service.pipeline.runner import cancel_task, release_task

    job_ids: list[str] = []
    for doc_id in doc_ids:
        job = _queue().active_job(library_root, doc_id)
        if job is None:
            continue
        if _queue().cancel_doc(library_root, doc_id):
            job_ids.append(str(job["id"]))
    inference = getattr(get_runtime(), "inference", None)
    for job_id in job_ids:
        if inference is not None and hasattr(inference, "cancel_job"):
            inference.cancel_job(job_id)
        cancel_task(job_id)
        if not _worker().is_task_active(job_id):
            release_task(job_id)
    return BatchActionResult(
        updated=len(job_ids),
        skipped=max(0, len(doc_ids) - len(job_ids)),
    )


async def retry_batch(
    library_root: str,
    doc_ids: list[str],
    resume_from_stage: str | None = None,
) -> BatchActionResult:
    """Create a new job for each failed/cancelled document.

    *resume_from_stage* reopens that stage even when the previous job already
    succeeded; otherwise a retry starts at the stage where the job stopped.
    """
    from mbforge.service.pipeline.runner import release_task

    if resume_from_stage is not None and resume_from_stage not in PIPELINE_STAGES:
        return BatchActionResult(
            updated=0,
            skipped=len(doc_ids),
            error=(
                f"Invalid resume_from_stage='{resume_from_stage}'. "
                f"Must be one of {PIPELINE_STAGES}"
            ),
        )

    def _retry() -> list[EnqueuedJob]:
        created: list[EnqueuedJob] = []
        with _enqueue_lock:
            for doc_id in doc_ids:
                if _queue().active_job(library_root, doc_id) is not None:
                    continue
                previous = _queue().current_job(library_root, doc_id)
                if previous is None:
                    continue
                if _worker().is_task_active(str(previous.get("id") or "")):
                    continue
                status = str(previous.get("status") or "")
                if resume_from_stage is None and status not in (
                    "failed",
                    "cancelled",
                ):
                    continue
                start = resume_from_stage or str(
                    previous.get("stage") or PIPELINE_STAGES[0]
                )
                if start not in PIPELINE_STAGES:
                    start = PIPELINE_STAGES[0]
                job_id = _queue().create_job(
                    library_root,
                    file_path=str(previous.get("file_path") or ""),
                    doc_id=doc_id,
                    start_stage=start,
                )
                created.append(EnqueuedJob(doc_id=doc_id, job_id=job_id))
        return created

    jobs = await asyncio.to_thread(_retry) if doc_ids else []
    if jobs:
        for job in jobs:
            release_task(job.job_id)
        ensure_worker(library_root)
    return BatchActionResult(
        updated=len(jobs), skipped=max(0, len(doc_ids) - len(jobs)), jobs=jobs
    )


def _model_gate_payload() -> dict[str, Any] | None:
    from mbforge.service.use_cases.pipeline.model_gate import evaluate_model_gate

    try:
        return evaluate_model_gate().to_dict()
    except Exception as exc:  # noqa: BLE001 — status endpoint stays up
        logger.warning("Model gate probe failed for worker status: %s", exc)
        return None


async def worker_status_payload(raw_library_root: str | None) -> dict[str, Any]:
    """Return the library worker's real status payload."""
    from mbforge.foundation.layout import LibraryLayout, resolve_library_root

    ts = int(time.time())
    model_gate = _model_gate_payload()
    offline: dict[str, Any] = {
        "status": "offline",
        "ts": ts,
        "active": 0,
        "backlog": 0,
        "total": 0,
        "locked": False,
        "by_status": {},
        "model_gate": model_gate,
    }
    try:
        root_str = str(resolve_library_root(raw_library_root or None))
    except Exception:  # noqa: BLE001 - offline status when the library root is unresolvable
        return offline

    if not LibraryLayout(root_str).database_path.is_file():
        offline["status"] = "online" if _worker().has_worker(root_str) else "offline"
        offline["library_root"] = root_str
        return offline

    snapshot = await asyncio.to_thread(queue_snapshot, root_str)
    by_status = snapshot["by_status"]

    return {
        "status": "online" if _worker().has_worker(root_str) else "offline",
        "ts": ts,
        "library_root": root_str,
        "locked": _worker().is_library_locked(root_str),
        "active": by_status.get("processing", 0),
        "backlog": by_status.get("pending", 0),
        "total": snapshot["total"],
        "by_status": by_status,
        "model_gate": model_gate,
    }


async def worker_health_payload(raw_library_root: str | None) -> dict[str, Any]:
    """Return the agent-facing worker/queue health."""
    from mbforge.foundation.layout import LibraryLayout, resolve_library_root

    root_str = str(resolve_library_root(raw_library_root or None))
    payload: dict[str, Any] = {
        "status": "online" if _worker().has_worker(root_str) else "offline",
        "locked": _worker().is_library_locked(root_str),
        "active": 0,
        "backlog": 0,
        "total": 0,
        "by_status": {},
        "model_gate": await asyncio.to_thread(_model_gate_payload),
        "library_root": root_str,
    }
    if not LibraryLayout(root_str).database_path.is_file():
        return payload
    snapshot = await asyncio.to_thread(queue_snapshot, root_str)
    payload["total"] = snapshot["total"]
    payload["by_status"] = snapshot["by_status"]
    payload["active"] = snapshot["by_status"].get("processing", 0)
    payload["backlog"] = snapshot["by_status"].get("pending", 0)
    return payload


async def stream_doc_events(
    library_root: str,
    doc_id: str,
    job_id: str | None,
    *,
    is_disconnected: Callable[[], Awaitable[bool]],
) -> AsyncIterator[dict[str, str]]:
    """Yield SSE frames for one job's logs until it is terminal and quiet."""
    root_str = library_root
    if job_id is None:
        job_id = await asyncio.to_thread(current_job_id, root_str, doc_id)
    if job_id is None:
        return
    last_seen_id = 0
    empty_iterations = 0
    while True:
        if await is_disconnected():
            break

        try:
            rows = await asyncio.to_thread(
                fetch_logs_since, root_str, job_id, last_seen_id
            )
        except Exception as exc:  # noqa: BLE001 - log read failure degrades to empty rows
            logger.warning(
                "Failed to read job logs for %s job %s: %s",
                doc_id,
                job_id,
                exc,
            )
            rows = []

        if rows:
            empty_iterations = 0
            for row in rows:
                last_seen_id = row["id"]
                payload = {
                    "stage": row["stage"],
                    "event": row["level"],
                    "message": row["message"],
                    "ts_ms": row["ts_ms"],
                }
                if row["data"]:
                    try:
                        payload["data"] = json.loads(row["data"])
                    except Exception:  # noqa: BLE001 - malformed log payload falls back
                        payload["data"] = row["data"]
                yield {"event": row["level"], "data": json.dumps(payload)}
        else:
            status = await asyncio.to_thread(fetch_doc_status, root_str, doc_id, job_id)
            if status in INGEST_TERMINAL_STATUSES:
                break
            empty_iterations += 1
            if not _worker().is_job_active(job_id) and empty_iterations > 5:
                break
            await asyncio.sleep(1)
