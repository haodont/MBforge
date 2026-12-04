"""Per-library durable job worker.

Each library root gets at most one worker (per process) that runs one
``jobs`` row per document generation:

- Claims ``pending`` jobs atomically with a single UPDATE (``RETURNING``).
- Executes the job's stage suffix sequentially in one worker thread, so a
  document has exactly one pipeline writer for its whole Extract → Markdown →
  Patent run.
- Heartbeats the job while it runs; a killed process leaves a stale
  ``processing`` job that startup reconciliation returns to ``pending``.
- A ``finalizing`` job is repeatedly retried on startup: report writing and
  staging promotion are idempotent, and only the conditional terminal update
  publishes the document status.

A per-root file lock (``{root}/queue.lock``) still enforces the single-owner
decision. The lock only guards draining; enqueue writes jobs directly.

Tests:
    tests/unit/infra/test_queue_worker.py
    tests/unit/pipeline/test_cancellation.py
    tests/unit/routers/test_pipeline.py
"""

from __future__ import annotations

import asyncio
import functools
import os
import socket
import time
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import TYPE_CHECKING, Any

from mbforge.foundation.ids import short_id
from mbforge.foundation.logger import get_logger

if TYPE_CHECKING:
    from mbforge.service.use_cases.pipeline.model_gate import ModelGateResult

logger = get_logger("mbforge.queue_worker")

_CLAIM_POLL_S = 2.0
_HEARTBEAT_STALE_S = 60.0
_LOCK_RETRY_S = 10.0
_GATE_POLL_S = 5.0

# Job ids currently executing inside THIS process, grouped by library root
# (event-loop thread only).
_active_job_ids: dict[str, set[str]] = {}
_workers: dict[str, asyncio.Task] = {}
_wake_events: dict[str, asyncio.Event] = {}


def _worker_id() -> str:
    return f"{socket.gethostname()}:{os.getpid()}:{short_id()}"


def is_job_active(job_id: str) -> bool:
    """Return True if *job_id* is executing inside this process right now."""
    return any(job_id in ids for ids in _active_job_ids.values())


def is_task_active(task_id: str) -> bool:
    """Backward-compatible alias for :func:`is_job_active`."""
    return is_job_active(task_id)


def _active_for(library_root: str) -> set[str]:
    return _active_job_ids.setdefault(library_root, set())


def has_worker(library_root: str | Path) -> bool:
    from mbforge.foundation.layout import canonicalize_library_root

    root = str(canonicalize_library_root(library_root))
    task = _workers.get(root)
    return task is not None and not task.done()


def ensure_queue_worker(library_root: str | Path) -> bool:
    """Start the queue worker for ``library_root`` if it is not running."""
    from mbforge.foundation.layout import canonicalize_library_root

    root = str(canonicalize_library_root(library_root))
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        logger.warning("ensure_queue_worker for %s requires a running event loop", root)
        return False
    event = _wake_events.get(root)
    if event is None:
        event = asyncio.Event()
        _wake_events[root] = event
    if has_worker(root):
        event.set()
        return True
    task = loop.create_task(_worker_loop(root))
    _workers[root] = task
    task.add_done_callback(functools.partial(_drop_worker, root=root))
    logger.info("Queue worker ensured for %s", root)
    return True


def _drop_worker(task: asyncio.Task, *, root: str) -> None:
    if _workers.get(root) is task:
        _workers.pop(root, None)
        _wake_events.pop(root, None)


def stop_queue_worker(library_root: str | Path) -> None:
    from mbforge.foundation.layout import canonicalize_library_root

    root = str(canonicalize_library_root(library_root))
    _wake_events.pop(root, None)
    task = _workers.pop(root, None)
    if task is not None and not task.done():
        task.cancel()


def stop_queue_workers() -> None:
    for task in list(_workers.values()):
        if not task.done():
            task.cancel()
    _workers.clear()
    _wake_events.clear()


async def _worker_loop(library_root: str) -> None:
    worker = _worker_id()
    logger.info("Queue worker started for %s [%s]", library_root, worker)

    from mbforge.server.process.filelock import read_lock_holder

    last_holder_pid: int | None = None
    first_follower_warn = True

    try:
        while True:
            try:
                with _library_lock(library_root) as held:
                    if not held:
                        holder = read_lock_holder(library_root)
                        current_pid = holder.pid if holder else None
                        if first_follower_warn or current_pid != last_holder_pid:
                            holder_info = (
                                f" (held by PID {current_pid})" if current_pid else ""
                            )
                            logger.warning(
                                "Queue worker for %s is a follower: another process owns "
                                "the library lock%s; jobs will be claimed by the leader",
                                library_root,
                                holder_info,
                            )
                            first_follower_warn = False
                            last_holder_pid = current_pid
                        else:
                            logger.debug(
                                "Queue worker for %s is a follower (PID %s still holds lock)",
                                library_root,
                                current_pid,
                            )
                        await asyncio.sleep(_LOCK_RETRY_S)
                        continue

                    _reclaim_all_processing_on_startup(library_root)
                    _finalize_completed_jobs(library_root)
                    first_follower_warn = True
                    last_holder_pid = None
                    await _drain_loop(library_root, worker)
            except asyncio.CancelledError:
                logger.info("Queue worker stopped for %s", library_root)
                raise
            except Exception as exc:
                logger.exception("Queue worker for %s faulted: %s", library_root, exc)
                await asyncio.sleep(_CLAIM_POLL_S)
    finally:
        logger.debug("Queue worker loop exited for %s", library_root)


def _evaluate_model_gate() -> ModelGateResult:
    from mbforge.service.use_cases.pipeline.model_gate import evaluate_model_gate

    return evaluate_model_gate()


async def _drain_loop(library_root: str, worker: str) -> None:
    active = _active_for(library_root)
    running: set[asyncio.Task] = set()
    gate: ModelGateResult | None = None
    gate_missing: tuple[str, ...] | None = None
    next_gate_check = 0.0
    try:
        while True:
            _reclaim_orphans(library_root)
            slots = _max_concurrency() - len(running)
            if slots > 0:
                now = time.monotonic()
                if gate is None or now >= next_gate_check:
                    gate = await asyncio.to_thread(_evaluate_model_gate)
                    next_gate_check = now + _GATE_POLL_S
                if gate.ready:
                    if gate_missing is not None:
                        logger.info(
                            "Required models ready; resuming the job queue for %s",
                            library_root,
                        )
                        gate_missing = None
                    claimed = _claim_jobs(library_root, worker, slots)
                    for row in claimed:
                        active.add(row["id"])
                        task = asyncio.create_task(
                            _execute_claimed(library_root, row, worker)
                        )
                        running.add(task)
                        task.add_done_callback(running.discard)
                else:
                    missing = gate.missing_ids()
                    if missing != gate_missing:
                        logger.warning(
                            "Job queue for %s paused: %s",
                            library_root,
                            gate.reason(),
                        )
                        gate_missing = missing
            if running:
                _heartbeat_jobs(library_root)
            await _wait_for_work(library_root, running)
    finally:
        if active:
            from mbforge.service.ports import get_pipeline_runtime

            runtime = get_pipeline_runtime()
            for job_id in tuple(active):
                runtime.cancel_task(job_id)
        if running:
            await asyncio.gather(*running, return_exceptions=True)
        _release_current_worker_jobs(library_root)
        active.clear()
        _active_job_ids.pop(library_root, None)


async def _wait_for_work(library_root: str, running: set[asyncio.Task]) -> None:
    event = _wake_events.get(library_root)
    if event is None:
        if running:
            await asyncio.wait(set(running), timeout=_CLAIM_POLL_S)
        else:
            await asyncio.sleep(_CLAIM_POLL_S)
        return
    waiter = asyncio.create_task(event.wait())
    try:
        await asyncio.wait(
            {*running, waiter},
            timeout=_CLAIM_POLL_S,
            return_when=asyncio.FIRST_COMPLETED,
        )
    finally:
        if not waiter.done():
            waiter.cancel()
        await asyncio.gather(waiter, return_exceptions=True)
        event.clear()
        await asyncio.sleep(0)


async def _execute_claimed(library_root: str, row: dict[str, Any], worker: str) -> None:
    """Run one claimed job in a worker thread."""
    job_id = str(row["id"])
    _active_for(library_root).add(job_id)
    try:
        await asyncio.to_thread(
            _run_job_sync,
            str(row["file_path"]),
            library_root,
            str(row["doc_id"]),
            job_id,
            str(row["start_stage"]),
        )
        logger.debug("Job %s finished", job_id)
    finally:
        from mbforge.service.ports import get_pipeline_runtime

        get_pipeline_runtime().release_task(job_id)
        active = _active_for(library_root)
        active.discard(job_id)
        if not active:
            _active_job_ids.pop(library_root, None)


def _run_job_sync(
    file_path: str,
    library_root: str,
    doc_id: str,
    job_id: str,
    start_stage: str,
) -> None:
    """Run a job's stage suffix, then finalize its durable output.

    All terminal writes are conditional on ``jobs.id`` through the DAO, so a
    cancelled job's still-running thread cannot overwrite a replacement job.
    """
    from mbforge.server.ingest import queue as queue_dao
    from mbforge.service.ports import TaskCancelledError, get_pipeline_runtime

    runtime = get_pipeline_runtime()
    stages = queue_dao.stage_suffix(start_stage)
    token: Any | None = None
    inference = None
    try:
        from mbforge.service.ports import get_runtime

        inference = getattr(get_runtime(), "inference", None)
        if inference is not None and hasattr(inference, "bind_job"):
            token = inference.bind_job(job_id)
    except Exception:  # noqa: BLE001 - job still runs without inference binding
        inference = None
    try:
        for index, stage in enumerate(stages):
            runtime.run_pipeline(
                file_path,
                library_root,
                doc_id=doc_id,
                stage=stage,
                task_id=job_id,
            )
            if index + 1 < len(stages):
                queue_dao.set_job_stage(library_root, job_id, stages[index + 1])
        if not queue_dao.mark_finalizing(library_root, job_id):
            return
        _write_final_report(library_root, doc_id)
        queue_dao.finish_job(library_root, job_id, "done")
    except TaskCancelledError as exc:
        logger.info("Pipeline cancelled for %s: %s", file_path, exc)
        queue_dao.finish_job(library_root, job_id, "cancelled", error=str(exc))
    except Exception as exc:
        logger.exception("Job %s failed for %s: %s", job_id, file_path, exc)
        current = queue_dao.get_job(library_root, job_id)
        if current is not None and current.get("status") == "finalizing":
            # Report/promotion is retried by ``_finalize_completed_jobs``;
            # keep the durable output step out of the pipeline-failure path.
            return
        queue_dao.finish_job(library_root, job_id, "failed", error=str(exc))
    finally:
        if token is not None and inference is not None:
            inference.release_job(token)


def _finalize_completed_jobs(library_root: str) -> None:
    """Retry jobs left in ``finalizing`` by a crash."""
    from mbforge.server.ingest import queue as queue_dao

    for job in queue_dao.finalizing_jobs(library_root):
        job_id = str(job["id"])
        doc_id = str(job["doc_id"])
        try:
            _write_final_report(library_root, doc_id)
            queue_dao.finish_job(library_root, job_id, "done")
        except Exception:
            logger.exception(
                "Failed to recover finalization for %s job %s; keeping finalizing",
                doc_id,
                job_id,
            )


def _write_final_report(library_root: str, doc_id: str) -> None:
    """Write the merged report, then promote staged evidence (idempotent)."""
    from mbforge.service.ports import get_pipeline_runtime

    runtime = get_pipeline_runtime()
    staging = runtime.staging_dir(library_root, doc_id)
    runtime.write_merged_report(staging, doc_id=doc_id, library_root=library_root)
    runtime.promote_staging(staging, library_root, doc_id)


def _max_concurrency() -> int:
    try:
        from mbforge.foundation.config import load_global_config

        return max(1, min(int(load_global_config().ingest.max_concurrency), 8))
    except Exception:  # noqa: BLE001
        return 1


def _claim_jobs(library_root: str, worker: str, limit: int) -> list[dict[str, Any]]:
    from mbforge.server.ingest import queue as queue_dao

    return queue_dao.claim_jobs(library_root, worker, limit)


def _claim_rows(library_root: str, worker: str, limit: int) -> list[dict[str, Any]]:
    """Backward-compatible alias used by older tests."""
    return _claim_jobs(library_root, worker, limit)


def _reclaim_all_processing_on_startup(
    library_root: str, worker: str | None = None
) -> None:
    del worker
    from mbforge.server.ingest import queue as queue_dao

    reclaimed = queue_dao.reset_processing_jobs(library_root)
    if reclaimed:
        logger.info(
            "Startup reclamation: reset %d processing jobs to pending for %s",
            reclaimed,
            library_root,
        )


def _release_current_worker_jobs(library_root: str) -> None:
    from mbforge.server.ingest import queue as queue_dao

    released = queue_dao.reset_processing_jobs(library_root)
    if released:
        logger.info(
            "Shutdown release: reset %d processing jobs to pending for %s",
            released,
            library_root,
        )


def _reclaim_orphans(library_root: str, excluded_ids: set[str] | None = None) -> int:
    from mbforge.server.ingest import queue as queue_dao

    del excluded_ids
    reclaimed = queue_dao.reclaim_orphans(library_root, int(_HEARTBEAT_STALE_S))
    if reclaimed:
        logger.warning("Reclaimed %d orphaned jobs for %s", reclaimed, library_root)
    return reclaimed


def _heartbeat_jobs(library_root: str) -> None:
    from mbforge.server.ingest import queue as queue_dao

    job_ids = list(_active_for(library_root))
    if job_ids:
        queue_dao.heartbeat_jobs(library_root, job_ids)


def _release_current_worker_rows(library_root: str, worker: str | None = None) -> None:
    """Backward-compatible alias for shutdown release."""
    del worker
    _release_current_worker_jobs(library_root)


def _heartbeat_rows(library_root: str, worker: str | None = None) -> None:
    """Backward-compatible alias for job heartbeats."""
    del worker
    _heartbeat_jobs(library_root)


@contextmanager
def _library_lock(library_root: str) -> Iterator[bool]:
    from mbforge.foundation.layout import LibraryLayout
    from mbforge.server.process.filelock import (
        LockMeta,
        queue_lock_path,
        try_lock_file,
        unlock_file,
    )

    layout = LibraryLayout(library_root)
    layout.ensure_library_root()
    lock_path = queue_lock_path(library_root)
    lock_file = try_lock_file(
        lock_path,
        LockMeta(
            pid=os.getpid(),
            host=socket.gethostname(),
            role="queue-leader",
            started_at=time.time(),
        ),
    )
    try:
        yield lock_file is not None
    finally:
        if lock_file is not None:
            unlock_file(lock_file)


def is_library_locked(library_root: str | Path) -> bool:
    from mbforge.server.process.filelock import (
        queue_lock_path,
        try_lock_existing,
        unlock_file,
    )

    lock_path = queue_lock_path(library_root)
    if not lock_path.is_file():
        return False
    handle = try_lock_existing(lock_path)
    if handle is None:
        return True
    unlock_file(handle)
    return False


__all__ = [
    "ensure_queue_worker",
    "has_worker",
    "is_job_active",
    "is_library_locked",
    "is_task_active",
    "stop_queue_worker",
    "stop_queue_workers",
]
