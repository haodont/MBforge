from __future__ import annotations

import logging
from pathlib import Path

import pytest
from fastapi.testclient import TestClient


def test_library_status_reports_the_resolved_root(
    app_client: TestClient,
) -> None:
    """The library surface reports its configuration; setting a root is a CLI
    operation, so the router only reads it."""
    resp = app_client.get("/api/v1/library/status")
    assert resp.status_code == 200
    data = resp.json()
    assert data["configured"] is True
    assert "root" in data


def test_document_evidence_resolution_scopes_to_its_document(
    app_client: TestClient, tmp_library: Path
) -> None:
    """Single resolution 404s for a foreign/missing document or evidence id."""
    from mbforge.db.source_evidence import persist_source_evidence
    from mbforge.domain.evidence import SourceEvidence

    evidence = SourceEvidence.create(
        doc_id="doc-bound", page=2, bbox=(10, 20, 30, 40), raw_text="< 100 nM"
    )
    persist_source_evidence(tmp_library, [evidence])

    bound = app_client.get(
        f"/api/v1/library/documents/doc-bound/evidence/{evidence.evidence_id}"
    )
    assert bound.status_code == 200
    assert bound.json()["page"] == 2
    assert bound.json()["bbox"] == [10, 20, 30, 40]

    foreign = app_client.get(
        f"/api/v1/library/documents/doc-other/evidence/{evidence.evidence_id}"
    )
    assert foreign.status_code == 404


def test_missing_patent_facts_are_an_expected_not_found_not_a_stack_trace(
    app_client: TestClient, tmp_library: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """A document that has not run Patent analysis has no facts artifact.

    Patent analysis is scheduled on demand, so this read answers a plain 404
    the viewer renders as "not analyzed". The operator log must keep that
    expected client outcome as one record — no traceback that reads like a
    crash.
    """
    with caplog.at_level(logging.INFO, logger="mbforge.server.app"):
        response = app_client.get(
            "/api/v1/library/documents/doc-not-analysed/patent-facts"
        )

    assert response.status_code == 404
    assert response.json()["error_code"] == "not_found"
    record = next(
        item
        for item in caplog.records
        if "patent_facts.json not found" in item.getMessage()
    )
    assert not record.exc_info


def test_library_get_document_file(
    app_client: TestClient, tmp_library: Path, tmp_path: Path
) -> None:
    from mbforge.service.use_cases.documents.library import LibraryStore

    pdf_bytes = b"%PDF-1.4 fake pdf"
    src = tmp_path / "test.pdf"
    src.write_bytes(pdf_bytes)
    doc_id = LibraryStore.get(str(tmp_library)).add_document(src).doc_id

    resp = app_client.get(f"/api/v1/library/documents/{doc_id}/file")
    assert resp.status_code == 200
    assert resp.content == pdf_bytes

    resp = app_client.head(f"/api/v1/library/documents/{doc_id}/file")
    assert resp.status_code == 200
    assert resp.content == b""
    assert resp.headers["content-type"] == "application/pdf"
    assert resp.headers["content-length"] == str(len(pdf_bytes))


def test_library_get_document_evidence_reads_requested_sql_page(
    app_client: TestClient, tmp_library: Path
) -> None:
    from mbforge.db.source_evidence import persist_source_evidence
    from mbforge.domain.evidence import SourceEvidence

    rows = [
        SourceEvidence.create(
            doc_id="doc-evidence",
            page=1,
            bbox=(10, 20, 30, 40),
            raw_text="IC50 < 10 nM",
        ),
        SourceEvidence.create(
            doc_id="doc-evidence",
            page=2,
            bbox=(10, 20, 30, 40),
            raw_text="other page",
        ),
    ]
    persist_source_evidence(tmp_library, rows)

    resp = app_client.get(
        "/api/v1/library/documents/doc-evidence/evidence",
        params={"page": 1},
    )

    assert resp.status_code == 200
    assert [item["raw_text"] for item in resp.json()] == ["IC50 < 10 nM"]
    assert resp.json()[0]["evidence_id"] == rows[0].evidence_id


def test_library_get_document_evidence_annotates_patent_paragraphs(
    app_client: TestClient, tmp_library: Path
) -> None:
    """A page-2 row that continues a page-1 paragraph reports that paragraph."""
    from mbforge.db.source_evidence import persist_source_evidence
    from mbforge.domain.evidence import SourceEvidence

    rows = [
        SourceEvidence.create(
            doc_id="doc-paragraphs",
            page=1,
            bbox=(10, 700, 300, 720),
            raw_text="[0001] A paragraph that",
        ),
        SourceEvidence.create(
            doc_id="doc-paragraphs",
            page=2,
            bbox=(10, 800, 300, 810),
            raw_text="continues on the next page.",
        ),
        SourceEvidence.create(
            doc_id="doc-paragraphs",
            page=2,
            bbox=(10, 700, 300, 710),
            raw_text="[0002] Another paragraph.",
        ),
        *[
            SourceEvidence.create(
                doc_id="doc-paragraphs",
                page=2,
                bbox=(60, 600 - index * 10, 300, 610 - index * 10),
                raw_text=f"({label}) an indented sub-item",
            )
            for index, label in enumerate(("a", "b", "c"))
        ],
    ]
    persist_source_evidence(tmp_library, rows)

    resp = app_client.get(
        "/api/v1/library/documents/doc-paragraphs/evidence",
        params={"page": 2},
    )

    assert resp.status_code == 200
    continuation, second, first_item, _, last_item = resp.json()
    assert continuation["raw_text"] == "continues on the next page."
    assert continuation["paragraph_number"] == "0001"
    assert continuation["paragraph_start"] is False
    assert continuation["paragraph_id"] != second["paragraph_id"]
    assert second["paragraph_number"] == "0002"
    assert second["paragraph_start"] is True
    # The sub-items join the paragraph above them, on their own indented lines.
    assert first_item["paragraph_id"] == second["paragraph_id"]
    assert first_item["paragraph_line"] == 1
    assert first_item["indent_level"] == 1
    assert last_item["paragraph_line"] == 3
    assert last_item["indent_level"] == 1


def test_library_get_document_crop_normalizes_paths_and_404s_missing(
    app_client: TestClient, tmp_library: Path, sample_pdf: Path
) -> None:
    """Historical data stores absolute crop paths in image_path; the crop
    endpoint must normalize them to the filename and serve the image, and a
    missing crop is a 404."""
    from mbforge.service.use_cases.documents.library import LibraryStore

    doc_id = LibraryStore.get(str(tmp_library)).add_document(sample_pdf).doc_id

    crops = tmp_library / "storage" / doc_id / "crops"
    crops.mkdir(parents=True, exist_ok=True)
    (crops / "page_0001_mol_0001.png").write_bytes(b"fake png bytes")

    # Canonical relative path still works; an absolute path (as stored by older
    # pipelines) is normalized to its basename.
    for rel_path in ("page_0001_mol_0001.png", str(crops / "page_0001_mol_0001.png")):
        resp = app_client.get(
            f"/api/v1/library/documents/{doc_id}/crop",
            params={"rel_path": rel_path},
        )
        assert resp.status_code == 200, rel_path
        assert resp.content == b"fake png bytes"

    missing = app_client.get(
        f"/api/v1/library/documents/{doc_id}/crop",
        params={"rel_path": "no_such_crop.png"},
    )
    assert missing.status_code == 404


def test_delete_documents_removes_storage_rows_and_jobs(
    app_client: TestClient, tmp_library: Path
) -> None:
    """The workspace delete button's route: cancelling a live job first, then
    removing the stored PDF, the SQL rows and the ingest bookkeeping."""
    from mbforge.db.sqlite.database import DatabaseManager
    from mbforge.service.use_cases.documents.library import LibraryStore

    store = LibraryStore.get(tmp_library)
    src = tmp_library / "delete-me.pdf"
    src.write_bytes(b"pdf content")
    doc = store.add_document(src, title="Delete me")

    db = DatabaseManager.get(str(tmp_library))
    with db.connection() as kb:
        kb.execute(
            "INSERT INTO jobs "
            "(id, doc_id, file_path, start_stage, stage, status, created_at, updated_at) "
            "VALUES (?, ?, ?, 'extract', 'extract', 'processing', 1, 1)",
            ("job-del", doc.doc_id, "delete-me.pdf"),
        )

    resp = app_client.post(
        "/api/v1/library/documents/delete",
        json={"doc_ids": [doc.doc_id]},
    )
    assert resp.status_code == 200, resp.text
    assert resp.json()["deleted"] == 1

    assert store.get_document(doc.doc_id) is None
    assert not (tmp_library / "storage" / doc.doc_id).exists()
    with db.connection() as kb:
        assert (
            kb.execute(
                "SELECT COUNT(*) FROM jobs WHERE doc_id = ?", (doc.doc_id,)
            ).fetchone()[0]
            == 0
        )


def test_delete_documents_rejects_an_empty_batch(
    app_client: TestClient,
) -> None:
    """An empty selection is a client bug, not a request to clear the library."""
    resp = app_client.post(
        "/api/v1/library/documents/delete",
        json={"doc_ids": []},
    )
    assert resp.status_code == 422


def test_pdf_import_registers_the_upload_and_returns_its_job(
    app_client: TestClient,
    tmp_library: Path,
    sample_pdf: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The workspace Import button's transport: bytes in, one registered
    document and its enqueued job out.

    Enqueue is stubbed (router tests never start a worker); the real store path
    proves the content address, the stored bytes and the staging cleanup.
    """
    from mbforge.service.use_cases.pipeline import ingest
    from mbforge.service.use_cases.pipeline.ingest import EnqueuedJob

    calls: list[tuple[str, str]] = []

    async def fake_auto_enqueue(root: str, doc_id: str) -> EnqueuedJob:
        calls.append((root, doc_id))
        return EnqueuedJob(doc_id=doc_id, job_id="job-import")

    monkeypatch.setattr(ingest, "auto_enqueue_on_import", fake_auto_enqueue)

    pdf_bytes = sample_pdf.read_bytes()
    resp = app_client.post(
        "/api/v1/library/documents/import",
        files={"file": ("paper.pdf", pdf_bytes, "application/pdf")},
        data={"library_root": str(tmp_library)},
    )

    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["file_name"] == "paper.pdf"
    assert body["title"] == "paper"
    assert body["job_id"] == "job-import"
    assert calls == [(str(tmp_library), body["doc_id"])]

    stored = tmp_library / "storage" / body["doc_id"] / "paper.pdf"
    assert stored.read_bytes() == pdf_bytes
    assert not list((tmp_library / ".mbforge" / "uploads").glob("*.pdf"))


def test_pdf_import_rejects_a_non_pdf_without_storing_a_document(
    app_client: TestClient,
    tmp_library: Path,
) -> None:
    """A mistaken extension is a validation error, not a registered document."""
    resp = app_client.post(
        "/api/v1/library/documents/import",
        files={"file": ("notes.txt", b"hello", "text/plain")},
        data={"library_root": str(tmp_library)},
    )

    assert resp.status_code == 422
    assert resp.json()["error_code"] == "validation_error"
    assert not (tmp_library / "storage").exists()
    assert not list((tmp_library / ".mbforge" / "uploads").glob("*.pdf"))
