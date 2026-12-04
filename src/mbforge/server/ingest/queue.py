"""Document job DAO — one durable job per document processing generation.

The queue is job-scoped: a document has at most one live ``jobs`` row
(``pending``/``processing``/``finalizing``), enforced by a partial unique
index. A job runs the pipeline stages sequentially in one worker thread;
``jobs.stage`` is progress, not a queue node, so there is no stage DAG,
dependency table or per-stage attempt.

``jobs.id`` is the fencing token. Every terminal update is conditional on the
job id and its current status, so a cancelled/replaced worker thread cannot
write into a newer job for the same document. Retrying creates a new job with
``start_stage`` set to the stage to resume from; completed artifacts remain
usable.

This module owns job persistence only. Orchestration (file resolution,
worker wake-up, stage validation) lives in
:mod:`mbforge.service.use_cases.pipeline.ingest`; execution lives in
:mod:`mbforge.server.ingest.worker`.

Tests:
    tests/unit/infra/test_queue_worker.py
    tests/unit/pipeline/test_cancellation.py
"""

from __future__ import annotations

import time
from collections.abc import Sequence
from typing import Any

from mbforge.db.sqlite.database import DatabaseManager
from mbforge.foundation.ids import short_id
from mbforge.foundation.logger import get_logger
from mbforge.foundation.queue_contract import PIPELINE_STAGES, stage_suffix

logger = get_logger("mbforge.server.ingest")

#: Backward-compatible alias for the shared pipeline order.
STAGES = PIPELINE_STAGES
LIVE_STATUSES: tuple[str, ...] = ("pending", "processing", "finalizing")
TERMINAL_STATUSES: tuple[str, ...] = ("done", "failed", "cancelled")


def _now() -> int:
    return int(time.time())


def _job_dict(row: Any) -> dict[str, Any]:
    return dict(row)


def stage_statuses(row: dict[str, Any]) -> dict[str, str]:
    """Map a job row onto the queue page's per-stage status vocabulary."""
    stages = stage_suffix(str(row.get("start_stage") or STAGES[0]))
    current = str(row.get("stage") or stages[0])
    status = str(row.get("status") or "pending")
    result: dict[str, str] = {}
    if current not in stages:
        current = stages[0]
    current_index = stages.index(current)
    for index, stage in enumerate(stages):
        if status in ("done", "finalizing") or index < current_index:
            result[stage] = "success"
        elif index > current_index:
            result[stage] = "pending"
        elif status in ("failed", "cancelled"):
            result[stage] = "error"
        elif status == "processing":
            result[stage] = "running"
        else:
            result[stage] = "pending"
    return result


def create_job(
    library_root: str,
    *,
    file_path: str,
    doc_id: str,
    start_stage: str = STAGES[0],
) -> str:
    """Create the document's next pending job and make it current.

    Raises ``ValueError`` for an unknown stage, and ``RuntimeError`` when a
    live job already exists (the caller checks ``active_job`` under its
    enqueue lock, so this is a programming-error guard).
    """
    stages = stage_suffix(start_stage)
    job_id = short_id()
    now = _now()
    db = DatabaseManager.get(library_root)
    with db.connection() as conn:
        active = conn.execute(
            "SELECT id FROM jobs WHERE doc_id = ? AND status IN "
            "('pending', 'processing', 'finalizing') LIMIT 1",
            (doc_id,),
        ).fetchone()
        if active is not None:
            raise RuntimeError(
                f"document {doc_id!r} already has a live job {active['id']!r}"
            )
        conn.execute(
            "INSERT INTO jobs "
            "(id, doc_id, file_path, start_stage, stage, status, retry_count, "
            " created_at, updated_at) "
            "VALUES (?, ?, ?, ?, ?, 'pending', 0, ?, ?)",
            (job_id, doc_id, file_path, stages[0], stages[0], now, now),
        )
        conn.execute(
            "UPDATE documents SET status = 'pending', current_job_id = ? "
            "WHERE doc_id = ?",
            (job_id, doc_id),
        )
    return job_id


def active_job(library_root: str, doc_id: str) -> dict[str, Any] | None:
    """Return the document's live job, if any."""
    db = DatabaseManager.get(library_root)
    with db.connection() as conn:
        row = conn.execute(
            "SELECT * FROM jobs WHERE doc_id = ? AND status IN "
            "('pending', 'processing', 'finalizing') LIMIT 1",
            (doc_id,),
        ).fetchone()
    return _job_dict(row) if row is not None else None


def active_job_id(library_root: str, doc_id: str) -> str | None:
    job = active_job(library_root, doc_id)
    return str(job["id"]) if job is not None else None


def current_job(library_root: str, doc_id: str) -> dict[str, Any] | None:
    """Return the document's current (possibly terminal) job."""
    db = DatabaseManager.get(library_root)
    with db.connection() as conn:
        row = conn.execute(
            "SELECT j.* FROM documents d JOIN jobs j ON j.id = d.current_job_id "
            "WHERE d.doc_id = ?",
            (doc_id,),
        ).fetchone()
        if row is None:
            row = conn.execute(
                "SELECT * FROM jobs WHERE doc_id = ? ORDER BY created_at DESC LIMIT 1",
                (doc_id,),
            ).fetchone()
    return _job_dict(row) if row is not None else None


def current_job_id(library_root: str, doc_id: str) -> str | None:
    job = current_job(library_root, doc_id)
    return str(job["id"]) if job is not None else None


def get_job(library_root: str, job_id: str) -> dict[str, Any] | None:
    db = DatabaseManager.get(library_root)
    with db.connection() as conn:
        row = conn.execute("SELECT * FROM jobs WHERE id = ?", (job_id,)).fetchone()
    return _job_dict(row) if row is not None else None


def claim_jobs(library_root: str, worker: str, limit: int) -> list[dict[str, Any]]:
    """Atomically claim up to *limit* pending jobs for *worker*."""
    now = _now()
    db = DatabaseManager.get(library_root)
    with db.connection() as conn:
        rows = conn.execute(
            """
            UPDATE jobs
            SET status = 'processing',
                locked_at = ?,
                heartbeat_at = ?,
                updated_at = ?
            WHERE id IN (
                SELECT id FROM jobs WHERE status = 'pending'
                ORDER BY created_at ASC LIMIT ?
            )
            RETURNING id, doc_id, file_path, start_stage, stage, status
            """,
            (now, now, now, limit),
        ).fetchall()
    return [_job_dict(row) for row in rows]


def set_job_stage(library_root: str, job_id: str, stage: str) -> bool:
    """Record progress on a running job (conditional on ``processing``)."""
    db = DatabaseManager.get(library_root)
    with db.connection() as conn:
        cursor = conn.execute(
            "UPDATE jobs SET stage = ?, heartbeat_at = ?, updated_at = ? "
            "WHERE id = ? AND status = 'processing'",
            (stage, _now(), _now(), job_id),
        )
        return cursor.rowcount == 1


def mark_finalizing(library_root: str, job_id: str) -> bool:
    """Move a processing job to ``finalizing`` (idempotent)."""
    db = DatabaseManager.get(library_root)
    with db.connection() as conn:
        cursor = conn.execute(
            "UPDATE jobs SET status = 'finalizing', heartbeat_at = ?, updated_at = ? "
            "WHERE id = ? AND status IN ('pending', 'processing', 'finalizing')",
            (_now(), _now(), job_id),
        )
        return cursor.rowcount == 1


def finish_job(
    library_root: str,
    job_id: str,
    status: str,
    *,
    error: str | None = None,
) -> bool:
    """Publish a terminal job state and its document projection exactly once.

    Returns False when the job was already terminal (or superseded), which is
    how a cancelled/replaced worker recognises that it must not write.
    """
    if status not in TERMINAL_STATUSES:
        raise ValueError(f"not a terminal job status: {status!r}")
    now = _now()
    db = DatabaseManager.get(library_root)
    with db.connection() as conn:
        row = conn.execute(
            "SELECT doc_id, start_stage FROM jobs WHERE id = ?", (job_id,)
        ).fetchone()
        if row is None:
            return False
        doc_id = str(row["doc_id"])
        cursor = conn.execute(
            "UPDATE jobs SET status = ?, error = ?, heartbeat_at = ?, updated_at = ? "
            "WHERE id = ? AND status IN ('pending', 'processing', 'finalizing')",
            (status, error, now, now, job_id),
        )
        if cursor.rowcount != 1:
            return False
        if status == "done":
            document_status = (
                "ready"
                if "patent" in stage_suffix(str(row["start_stage"]))
                else "extracted"
            )
        elif status == "failed":
            document_status = "error"
        else:
            document_status = "pending"
        conn.execute(
            "UPDATE documents SET status = ? WHERE doc_id = ? AND current_job_id = ?",
            (document_status, doc_id, job_id),
        )
    return True


def cancel_job(library_root: str, job_id: str) -> bool:
    """Cancel a live job; the running thread's later finish is a no-op."""
    now = _now()
    db = DatabaseManager.get(library_root)
    with db.connection() as conn:
        row = conn.execute("SELECT doc_id FROM jobs WHERE id = ?", (job_id,)).fetchone()
        if row is None:
            return False
        cursor = conn.execute(
            "UPDATE jobs SET status = 'cancelled', updated_at = ?, heartbeat_at = ? "
            "WHERE id = ? AND status IN ('pending', 'processing', 'finalizing')",
            (now, now, job_id),
        )
        if cursor.rowcount != 1:
            return False
        conn.execute(
            "UPDATE documents SET status = 'pending' "
            "WHERE doc_id = ? AND current_job_id = ?",
            (str(row["doc_id"]), job_id),
        )
    return True


def cancel_doc(library_root: str, doc_id: str) -> int:
    """Cancel the document's live job; returns 0 or 1."""
    job = active_job(library_root, doc_id)
    if job is None:
        return 0
    return 1 if cancel_job(library_root, str(job["id"])) else 0


def reset_processing_jobs(library_root: str, worker: str | None = None) -> int:
    """Return processing jobs owned by another worker to ``pending``.

    ``worker`` is accepted for compatibility with the old claim owner column;
    jobs no longer persist a claim owner, so every processing job is reset.
    """
    del worker
    db = DatabaseManager.get(library_root)
    with db.connection() as conn:
        return conn.execute(
            "UPDATE jobs SET status = 'pending', locked_at = NULL, "
            "heartbeat_at = NULL, updated_at = ? WHERE status = 'processing'",
            (_now(),),
        ).rowcount


def reclaim_orphans(library_root: str, stale_seconds: int) -> int:
    """Return processing jobs with a stale heartbeat to ``pending``."""
    db = DatabaseManager.get(library_root)
    with db.connection() as conn:
        return conn.execute(
            "UPDATE jobs SET status = 'pending', locked_at = NULL, "
            "heartbeat_at = NULL, updated_at = ? "
            "WHERE status = 'processing' AND "
            "(heartbeat_at IS NULL OR heartbeat_at < ?)",
            (_now(), _now() - stale_seconds),
        ).rowcount


def heartbeat_jobs(library_root: str, job_ids: Sequence[str]) -> None:
    if not job_ids:
        return
    placeholders = ",".join("?" for _ in job_ids)
    db = DatabaseManager.get(library_root)
    with db.connection() as conn:
        conn.execute(
            f"UPDATE jobs SET heartbeat_at = ?, updated_at = ? "
            f"WHERE id IN ({placeholders}) "
            f"AND status IN ('processing', 'finalizing')",
            [_now(), _now(), *job_ids],
        )


def finalizing_jobs(library_root: str) -> list[dict[str, Any]]:
    db = DatabaseManager.get(library_root)
    with db.connection() as conn:
        rows = conn.execute(
            "SELECT * FROM jobs WHERE status = 'finalizing' ORDER BY created_at"
        ).fetchall()
    return [_job_dict(row) for row in rows]


def list_jobs(
    library_root: str,
    *,
    doc_id: str | None = None,
    active_only: bool = False,
    limit: int = 20,
) -> list[dict[str, Any]]:
    clauses = ["1 = 1"]
    params: list[Any] = []
    if doc_id:
        clauses.append("doc_id = ?")
        params.append(doc_id)
    if active_only:
        clauses.append("status IN ('pending', 'processing', 'finalizing')")
    db = DatabaseManager.get(library_root)
    with db.connection() as conn:
        rows = conn.execute(
            f"SELECT * FROM jobs WHERE {' AND '.join(clauses)} "
            "ORDER BY created_at DESC LIMIT ?",
            [*params, max(1, limit)],
        ).fetchall()
    return [_job_dict(row) for row in rows]


def list_tasks(library_root: str) -> list[dict[str, Any]]:
    """Return one task row per document's current job, newest first."""
    db = DatabaseManager.get(library_root)
    with db.connection() as conn:
        rows = conn.execute(
            "SELECT j.* FROM jobs j JOIN documents d ON d.current_job_id = j.id "
            "ORDER BY j.created_at DESC"
        ).fetchall()
    tasks: list[dict[str, Any]] = []
    for row in rows:
        record = _job_dict(row)
        statuses = stage_statuses(record)
        task_status = str(record["status"])
        if task_status == "finalizing":
            task_status = "processing"
        tasks.append(
            {
                "id": record["id"],
                "job_id": record["id"],
                "doc_id": record["doc_id"],
                "file_path": record["file_path"],
                "stage": record["stage"],
                "status": task_status,
                "error": record.get("error"),
                "retry_count": int(record.get("retry_count") or 0),
                "created_at": int(record.get("created_at") or 0),
                "updated_at": int(record.get("updated_at") or 0),
                "started_at": record.get("locked_at"),
                "file_size_bytes": None,
                "priority": 0,
                "stage_statuses": statuses,
            }
        )
    return tasks


def list_doc_tasks(
    library_root: str, doc_id: str, job_id: str | None = None
) -> list[dict[str, Any]]:
    """Return the requested (or current) job as a one-row task list."""
    job = get_job(library_root, job_id) if job_id else current_job(library_root, doc_id)
    if job is None or str(job["doc_id"]) != doc_id:
        return []
    job["stage_statuses"] = stage_statuses(job)
    return [job]


def list_runs(
    library_root: str,
    *,
    doc_id: str | None = None,
    active_only: bool = True,
    limit: int = 20,
) -> list[dict[str, Any]]:
    jobs = list_jobs(library_root, doc_id=doc_id, active_only=active_only, limit=limit)
    runs: list[dict[str, Any]] = []
    for job in jobs:
        statuses = stage_statuses(job)
        nodes = [
            {
                "stage": stage,
                "status": (
                    "processing"
                    if value == "running"
                    else "done"
                    if value == "success"
                    else "failed"
                    if value == "error"
                    else "pending"
                ),
                "updated_at": int(job.get("updated_at") or 0),
                "error": job.get("error") if value == "error" else None,
            }
            for stage, value in statuses.items()
        ]
        runs.append(
            {
                "doc_id": job["doc_id"],
                "job_id": job["id"],
                "status": job["status"],
                "stage": job["stage"],
                "created_at": job.get("created_at"),
                "updated_at": job.get("updated_at"),
                "nodes": nodes,
            }
        )
    return runs


def fetch_doc_status(
    library_root: str, doc_id: str, job_id: str | None = None
) -> str | None:
    job = get_job(library_root, job_id) if job_id else current_job(library_root, doc_id)
    if job is None or str(job["doc_id"]) != doc_id:
        return None
    return str(job["status"])


def queue_snapshot(library_root: str) -> dict[str, Any]:
    """Return total + per-status counts for current jobs."""
    db = DatabaseManager.get(library_root)
    with db.connection() as conn:
        total = conn.execute(
            "SELECT COUNT(*) FROM jobs j JOIN documents d ON d.current_job_id = j.id"
        ).fetchone()[0]
        by_status = {
            r["status"]: r["cnt"]
            for r in conn.execute(
                "SELECT j.status, COUNT(*) AS cnt FROM jobs j "
                "JOIN documents d ON d.current_job_id = j.id GROUP BY j.status"
            ).fetchall()
        }
    return {"total": total, "by_status": by_status}


def fetch_logs_since(library_root: str, job_id: str, last_seen_id: int) -> list[Any]:
    db = DatabaseManager.get(library_root)
    with db.connection() as conn:
        return conn.execute(
            "SELECT id, stage, level, message, data, ts_ms "
            "FROM job_logs WHERE job_id = ? AND id > ? ORDER BY id ASC",
            (job_id, last_seen_id),
        ).fetchall()


def fetch_doc_logs(library_root: str, doc_id: str, limit: int) -> list[dict[str, Any]]:
    db = DatabaseManager.get(library_root)
    with db.connection() as conn:
        rows = conn.execute(
            "SELECT job_id, doc_id, stage, level, message, ts_ms, data "
            "FROM job_logs WHERE doc_id = ? ORDER BY ts_ms ASC, id ASC LIMIT ?",
            (doc_id, limit),
        ).fetchall()
        return [dict(row) for row in rows]


__all__ = [
    "LIVE_STATUSES",
    "STAGES",
    "TERMINAL_STATUSES",
    "active_job",
    "active_job_id",
    "cancel_doc",
    "cancel_job",
    "claim_jobs",
    "create_job",
    "current_job",
    "current_job_id",
    "fetch_doc_logs",
    "fetch_doc_status",
    "fetch_logs_since",
    "finalizing_jobs",
    "finish_job",
    "get_job",
    "heartbeat_jobs",
    "list_doc_tasks",
    "list_jobs",
    "list_runs",
    "list_tasks",
    "mark_finalizing",
    "queue_snapshot",
    "reclaim_orphans",
    "reset_processing_jobs",
    "set_job_stage",
    "stage_statuses",
    "stage_suffix",
]
