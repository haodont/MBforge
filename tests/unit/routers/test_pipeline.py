"""Unit tests for the pipeline router and job-oriented ingest use cases."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from mbforge.db.sqlite.database import DatabaseManager


@pytest.fixture
def client(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    patch_config_root,
) -> TestClient:
    from mbforge.server.ingest import worker

    monkeypatch.setattr(worker, "ensure_queue_worker", lambda _root: True)
    lib = tmp_path / "library"
    lib.mkdir(parents=True, exist_ok=True)
    patch_config_root(lib)
    from mbforge.server.app import create_app

    app = create_app()
    c = TestClient(app)
    try:
        yield c
    finally:
        c.close()


def _parse_sse(body: bytes) -> list[dict]:
    events: list[dict] = []
    current: dict[str, str] = {}
    for line in body.decode("utf-8").splitlines():
        if line.startswith("event: "):
            current["event"] = line[len("event: ") :]
        elif line.startswith("data: "):
            current["data"] = line[len("data: ") :]
        elif line == "" and current:
            events.append(json.loads(current["data"]))
            current = {}
    if current:
        events.append(json.loads(current["data"]))
    return events


def _seed_job(
    db: DatabaseManager,
    *,
    job_id: str,
    doc_id: str,
    status: str = "pending",
    stage: str = "extract",
    start_stage: str = "extract",
    file_path: str | None = None,
) -> None:
    with db.connection() as conn:
        conn.execute(
            "INSERT OR IGNORE INTO documents "
            "(doc_id, file_name, title, page_count, status, created_at, current_job_id) "
            "VALUES (?, ?, ?, 1, 'pending', '2026-01-01 00:00:00', ?)",
            (doc_id, f"{doc_id}.pdf", doc_id, job_id),
        )
        conn.execute(
            "INSERT INTO jobs "
            "(id, doc_id, file_path, start_stage, stage, status, created_at, updated_at) "
            "VALUES (?, ?, ?, ?, ?, ?, 1, 1)",
            (job_id, doc_id, file_path or f"{doc_id}.pdf", start_stage, stage, status),
        )


def test_pipeline_events_stream_returns_job_log_rows(
    client: TestClient, tmp_path: Path
) -> None:
    root = tmp_path / "library"
    root.mkdir(parents=True, exist_ok=True)
    db = DatabaseManager.get(str(root))
    db.initialize()
    doc_id = "doc-1"
    _seed_job(db, job_id="job-1", doc_id=doc_id)
    with db.connection() as conn:
        conn.execute(
            "INSERT INTO job_logs "
            "(job_id, doc_id, stage, level, message, ts_ms, data) "
            "VALUES (?, ?, ?, ?, ?, ?, ?)",
            (
                "job-1",
                doc_id,
                "detect",
                "info",
                "Detected 2 molecules",
                1234567890000,
                json.dumps({"molecule_count": 2}),
            ),
        )

    response = client.get(
        f"/api/v1/pipeline/events/{doc_id}",
        params={"library_root": str(root), "job_id": "job-1"},
    )
    assert response.status_code == 200
    events = _parse_sse(response.content)
    assert len(events) >= 1
    payload = events[0]
    assert payload["stage"] == "detect"
    assert payload["event"] == "info"
    assert payload["message"] == "Detected 2 molecules"
    assert payload["ts_ms"] == 1234567890000
    assert payload["data"] == {"molecule_count": 2}


def test_pipeline_queue_logs_returns_rows_for_doc(
    client: TestClient, tmp_path: Path
) -> None:
    import time

    root = tmp_path / "library"
    root.mkdir(parents=True, exist_ok=True)
    db = DatabaseManager.get(str(root))
    db.initialize()
    doc_id = "527916f6-e0d0-4f99-8a45-d9d0fa14f37f"
    _seed_job(db, job_id="job-1", doc_id=doc_id, status="done")
    with db.connection() as conn:
        for i, (stage, level, message) in enumerate(
            (
                ("pipeline", "start", "Processing doc.pdf"),
                ("extract", "success", "Extracted 39 pages"),
                ("patent", "success", "Patent facts published"),
            )
        ):
            conn.execute(
                "INSERT INTO job_logs "
                "(job_id, doc_id, stage, level, message, ts_ms) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                ("job-1", doc_id, stage, level, message, int(time.time() * 1000) + i),
            )
        conn.execute(
            "INSERT INTO job_logs "
            "(job_id, doc_id, stage, level, message, ts_ms) "
            "VALUES ('other', 'other-doc', 'extract', 'success', 'x', ?)",
            (int(time.time() * 1000),),
        )

    resp = client.post(
        "/api/v1/pipeline/queue/logs",
        json={"library_root": str(root), "doc_id": doc_id, "limit": 50},
    )
    assert resp.status_code == 200
    logs = resp.json()["logs"]
    assert len(logs) == 3
    assert [row["stage"] for row in logs] == ["pipeline", "extract", "patent"]
    assert all(row["doc_id"] == doc_id for row in logs)

    empty = client.post(
        "/api/v1/pipeline/queue/logs",
        json={"library_root": str(root), "doc_id": "", "limit": 50},
    )
    assert empty.status_code == 200
    assert empty.json()["logs"] == []


def test_pipeline_worker_status_reports_job_snapshot_and_model_gate(
    client: TestClient, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from mbforge.service.use_cases.pipeline import model_gate as gate_module

    root = tmp_path / "library"
    root.mkdir(parents=True, exist_ok=True)
    db = DatabaseManager.get(str(root))
    db.initialize()
    for job_id, status in (
        ("pending-job", "pending"),
        ("processing-job", "processing"),
        ("done-job", "done"),
    ):
        _seed_job(db, job_id=job_id, doc_id=job_id, status=status)

    resp = client.get(
        "/api/v1/pipeline/worker/status", params={"library_root": str(root)}
    )
    assert resp.status_code == 200
    body = resp.json()
    assert body["total"] == 3
    assert body["backlog"] == 1
    assert body["active"] == 1

    monkeypatch.setattr(
        gate_module,
        "evaluate_model_gate",
        lambda: gate_module.ModelGateResult(
            ready=False,
            required=("moldet",),
            missing=(
                gate_module.BlockingModel(
                    id="moldet", name="MolDetv2-FT", status="not_found"
                ),
            ),
        ),
    )
    gated = client.get(
        "/api/v1/pipeline/worker/status", params={"library_root": str(root)}
    )
    assert gated.status_code == 200
    assert gated.json()["model_gate"]["ready"] is False

    def _boom() -> None:
        raise RuntimeError("probe exploded")

    monkeypatch.setattr(gate_module, "evaluate_model_gate", _boom)
    broken = client.get(
        "/api/v1/pipeline/worker/status", params={"library_root": str(root)}
    )
    assert broken.status_code == 200
    assert broken.json()["model_gate"] is None


def test_pipeline_queue_includes_job_stage_statuses(
    client: TestClient, tmp_path: Path
) -> None:
    root = tmp_path / "library"
    root.mkdir(parents=True, exist_ok=True)
    db = DatabaseManager.get(str(root))
    db.initialize()
    doc_id = "doc-with-job"
    _seed_job(
        db,
        job_id="job-1",
        doc_id=doc_id,
        status="processing",
        stage="markdown",
    )

    response = client.post("/api/v1/pipeline/queue", json={"library_root": str(root)})

    assert response.status_code == 200
    task = response.json()["tasks"][0]
    assert task["job_id"] == "job-1"
    assert task["stage_statuses"] == {
        "extract": "success",
        "markdown": "running",
        "patent": "pending",
    }


def test_pipeline_bulk_queue_actions_update_only_eligible_jobs(
    tmp_path: Path,
) -> None:
    from mbforge.service.use_cases.pipeline import ingest

    root = tmp_path / "library"
    root.mkdir(parents=True, exist_ok=True)
    db = DatabaseManager.get(str(root))
    db.initialize()
    for doc_id, status in (
        ("doc-pending", "pending"),
        ("doc-failed", "failed"),
        ("doc-done", "done"),
    ):
        _seed_job(db, job_id=f"{doc_id}-job", doc_id=doc_id, status=status)

    cancel = asyncio.run(ingest.cancel_batch(str(root), ["doc-pending", "doc-done"]))
    assert cancel.updated == 1
    assert cancel.skipped == 1

    retry = asyncio.run(ingest.retry_batch(str(root), ["doc-failed", "doc-done"]))
    assert retry.updated == 1
    assert retry.skipped == 1
    assert retry.jobs[0].job_id != "doc-failed-job"


def test_pipeline_enqueue_reuses_live_job_and_force_supersedes(
    tmp_path: Path,
) -> None:
    from mbforge.service.use_cases.documents.library import LibraryStore
    from mbforge.service.use_cases.pipeline import ingest

    root = tmp_path / "library"
    store = LibraryStore.get(str(root))
    src = tmp_path / "doc.pdf"
    src.write_bytes(b"%PDF-1.4 fake pdf")
    doc = store.add_document(src)

    def _enqueue(force: bool) -> ingest.EnqueuedJob:
        return asyncio.run(ingest.enqueue(str(root), doc.doc_id, force=force))

    first = _enqueue(False)
    assert _enqueue(False) == first

    forced = _enqueue(True)
    assert forced.job_id != first.job_id

    from mbforge.server.ingest import queue

    old = queue.get_job(str(root), first.job_id)
    assert old is not None and old["status"] == "cancelled"
    assert queue.current_job_id(str(root), doc.doc_id) == forced.job_id


def test_pipeline_queue_routes_offload_sqlite_to_thread(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, patch_config_root
) -> None:
    from mbforge.api.http.pipeline.pipeline import pipeline_queue
    from mbforge.service.dto.pipeline import PipelineQueueRequest

    calls: list[tuple[object, tuple, dict]] = []

    async def _fake_to_thread(func, *args, **kwargs):
        calls.append((func, args, kwargs))
        return []

    monkeypatch.setattr(asyncio, "to_thread", _fake_to_thread)
    root = str(tmp_path / "library")
    Path(root).mkdir(parents=True, exist_ok=True)
    patch_config_root(root)
    db = DatabaseManager.get(root)
    db.initialize()

    result = asyncio.run(pipeline_queue(PipelineQueueRequest(library_root=root)))
    assert result.success is True
    assert result.tasks == []
    assert len(calls) == 1
