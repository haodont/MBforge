"""Unit tests for the durable per-library job worker.

Covers atomic job claiming, the one-live-job invariant, stale-heartbeat
reclamation, job-id fencing, startup finalization retry, the single-owner
library lock, and the claim→execute lifecycle under the model gate.
"""

from __future__ import annotations

import asyncio
from pathlib import Path

from mbforge.db.sqlite.database import DatabaseManager
from mbforge.server.ingest import queue, worker
from mbforge.server.process.filelock import (
    LockMeta,
    queue_lock_path,
    try_lock_file,
    unlock_file,
)
from mbforge.server.resource_manager import REQUIRED_PIPELINE_MODEL_IDS
from mbforge.service.use_cases.pipeline.model_gate import (
    BlockingModel,
    ModelGateResult,
)


def _ready_gate() -> ModelGateResult:
    return ModelGateResult(ready=True, required=REQUIRED_PIPELINE_MODEL_IDS, missing=())


def _library(tmp_path: Path, name: str = "library") -> str:
    root = tmp_path / name
    root.mkdir(parents=True, exist_ok=True)
    return str(root)


def _seed(
    db: DatabaseManager,
    *,
    job_id: str,
    doc_id: str | None = None,
    status: str = "pending",
    stage: str = "extract",
    start_stage: str = "extract",
    heartbeat_at: int | None = None,
    current: bool = True,
) -> None:
    doc_id = doc_id or job_id
    with db.connection() as conn:
        conn.execute(
            "INSERT OR IGNORE INTO documents "
            "(doc_id, file_name, created_at, status, current_job_id) "
            "VALUES (?, ?, '2026-01-01', 'pending', ?)",
            (doc_id, f"{doc_id}.pdf", job_id if current else None),
        )
        conn.execute(
            "INSERT INTO jobs "
            "(id, doc_id, file_path, start_stage, stage, status, heartbeat_at, "
            " created_at, updated_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, 1, 1)",
            (job_id, doc_id, f"{doc_id}.pdf", start_stage, stage, status, heartbeat_at),
        )


def _job_row(db: DatabaseManager, job_id: str) -> dict:
    with db.connection() as conn:
        return dict(
            conn.execute("SELECT * FROM jobs WHERE id = ?", (job_id,)).fetchone()
        )


def test_claim_jobs_atomically_guards_against_double_run(tmp_path: Path) -> None:
    root = _library(tmp_path)
    db = DatabaseManager.get(root)
    db.initialize()
    _seed(db, job_id="j1")
    _seed(db, job_id="j2")
    _seed(db, job_id="j3")

    first = worker._claim_jobs(root, "worker-a", 2)
    assert {row["id"] for row in first} == {"j1", "j2"}
    assert [row["id"] for row in worker._claim_jobs(root, "worker-b", 8)] == ["j3"]
    assert worker._claim_jobs(root, "worker-a", 8) == []

    for claimed in first:
        row = _job_row(db, claimed["id"])
        assert row["status"] == "processing"
        assert row["heartbeat_at"] is not None


def test_reclaim_orphans_resets_stale_processing_jobs(tmp_path: Path) -> None:
    root = _library(tmp_path)
    db = DatabaseManager.get(root)
    db.initialize()
    _seed(db, job_id="stale", status="processing", heartbeat_at=1)
    _seed(db, job_id="fresh", status="processing", heartbeat_at=2_000_000_000)
    _seed(db, job_id="pending")

    reclaimed = worker._reclaim_orphans(root)
    assert reclaimed == 1
    assert _job_row(db, "stale")["status"] == "pending"
    assert _job_row(db, "fresh")["status"] == "processing"
    assert "stale" in {row["id"] for row in worker._claim_jobs(root, "worker-c", 8)}


def test_one_live_job_per_document_and_terminal_fencing(tmp_path: Path) -> None:
    root = _library(tmp_path)
    db = DatabaseManager.get(root)
    db.initialize()
    _seed(db, job_id="done-job", status="done", current=True)

    with db.connection() as conn:
        conn.execute(
            "INSERT OR IGNORE INTO documents (doc_id, file_name, created_at) "
            "VALUES ('doc-1', 'doc.pdf', '2026-01-01')"
        )
    live = queue.create_job(root, file_path="doc.pdf", doc_id="doc-1")
    assert queue.active_job_id(root, "doc-1") == live
    try:
        queue.create_job(root, file_path="doc.pdf", doc_id="doc-1")
    except RuntimeError:
        pass
    else:  # pragma: no cover - explicit contract failure
        raise AssertionError("a second live job must be rejected")

    assert queue.finish_job(root, live, "failed", error="boom") is True
    assert queue.finish_job(root, live, "done") is False
    replacement = queue.create_job(root, file_path="doc.pdf", doc_id="doc-1")
    assert replacement != live
    # A stale worker cannot finish the replacement or rewrite its document.
    assert queue.finish_job(root, live, "done") is False
    assert queue.current_job_id(root, "doc-1") == replacement


def test_startup_resets_processing_and_retries_finalizing(
    tmp_path: Path, monkeypatch
) -> None:
    root = _library(tmp_path)
    db = DatabaseManager.get(root)
    db.initialize()
    _seed(db, job_id="processing", status="processing")
    _seed(db, job_id="finalizing", doc_id="doc-2", status="finalizing")

    worker._reclaim_all_processing_on_startup(root)
    assert _job_row(db, "processing")["status"] == "pending"

    finalized: list[str] = []
    monkeypatch.setattr(
        worker, "_write_final_report", lambda *_a: finalized.append(_a[1])
    )
    worker._finalize_completed_jobs(root)
    assert finalized == ["doc-2"]
    assert _job_row(db, "finalizing")["status"] == "done"


def test_ensure_worker_registers_and_stops(tmp_path: Path, monkeypatch) -> None:
    root = _library(tmp_path)

    async def _noop_drain(library_root: str, worker_id: str) -> None:
        del library_root, worker_id
        await asyncio.sleep(30)

    async def _scenario() -> None:
        monkeypatch.setattr(worker, "_drain_loop", _noop_drain)
        assert worker.ensure_queue_worker(root) is True
        assert worker.has_worker(root) is True
        assert worker.ensure_queue_worker(root) is True
        worker.stop_queue_worker(root)
        await asyncio.sleep(0.05)
        assert not worker.has_worker(root)

    try:
        asyncio.run(_scenario())
    finally:
        worker.stop_queue_workers()


def test_worker_claims_and_executes_once_model_gate_opens(
    tmp_path: Path, monkeypatch
) -> None:
    root = _library(tmp_path)
    db = DatabaseManager.get(root)
    db.initialize()
    _seed(db, job_id="j1", doc_id="doc-1")

    executed: list[str] = []

    def _fake_run(*args: object) -> None:
        executed.append(str(args[3]))

    gate_state = {"ready": False}
    gate_calls = 0

    def _gate() -> ModelGateResult:
        nonlocal gate_calls
        gate_calls += 1
        if gate_state["ready"]:
            return _ready_gate()
        return ModelGateResult(
            ready=False,
            required=REQUIRED_PIPELINE_MODEL_IDS,
            missing=(
                BlockingModel(id="moldet", name="MolDetv2-FT", status="not_found"),
            ),
        )

    monkeypatch.setattr(worker, "_run_job_sync", _fake_run)
    monkeypatch.setattr(worker, "_evaluate_model_gate", _gate)
    monkeypatch.setattr(worker, "_CLAIM_POLL_S", 0.0)
    monkeypatch.setattr(worker, "_GATE_POLL_S", 0.0)

    async def _scenario() -> None:
        worker.ensure_queue_worker(root)
        await asyncio.sleep(0.2)
        assert gate_calls > 3
        assert executed == []
        assert _job_row(db, "j1")["status"] == "pending"

        gate_state["ready"] = True
        for _ in range(200):
            if executed:
                break
            await asyncio.sleep(0.02)

    try:
        asyncio.run(_scenario())
    finally:
        worker.stop_queue_workers()
    assert executed == ["j1"]


def test_active_job_tracking(tmp_path: Path, monkeypatch) -> None:
    root = _library(tmp_path)
    db = DatabaseManager.get(root)
    db.initialize()
    _seed(db, job_id="j1")
    monkeypatch.setattr(worker, "_run_job_sync", lambda *_a: None)

    async def _scenario() -> None:
        row = worker._claim_jobs(root, "w", 8)[0]
        worker._active_for(root).add(row["id"])
        assert worker.is_job_active(row["id"])
        await worker._execute_claimed(root, row, "w")
        assert not worker.is_job_active(row["id"])

    try:
        asyncio.run(_scenario())
    finally:
        worker._active_for(root).clear()
        worker.stop_queue_workers()


def test_library_lock_is_single_owner(tmp_path: Path) -> None:
    root = _library(tmp_path)
    lock_path = queue_lock_path(root)
    first = try_lock_file(
        lock_path, LockMeta(pid=1, host="test", role="test", started_at=0.0)
    )
    try:
        assert first is not None
        second = try_lock_file(
            lock_path, LockMeta(pid=2, host="test", role="test", started_at=0.0)
        )
        assert second is None
    finally:
        if first is not None:
            unlock_file(first)
    third = try_lock_file(
        lock_path, LockMeta(pid=3, host="test", role="test", started_at=0.0)
    )
    assert third is not None
    unlock_file(third)
