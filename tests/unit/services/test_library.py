"""Tests for the document library store.

Covers ``services.use_cases.documents.library.LibraryStore``: the add/get/delete
lifecycle (including the missing-source error and the no-leftover-snapshot
guarantee) and the literal-substring listing search.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from mbforge.db.sqlite.database import DatabaseManager
from mbforge.foundation.errors import MBForgeError
from mbforge.service.use_cases.documents.library import LibraryStore


def test_document_store_add_get_delete_round_trip(tmp_path: Path) -> None:
    """Adding copies metadata, a missing source raises, deleting removes the doc."""
    store = LibraryStore.get(tmp_path)
    src = tmp_path / "input.pdf"
    src.write_bytes(b"pdf content")
    doc = store.add_document(src, title="My Paper")
    assert doc.doc_id
    assert doc.title == "My Paper"
    retrieved = store.get_document(doc.doc_id)
    assert retrieved is not None
    assert retrieved.title == "My Paper"
    # The id is the first 8 hex characters of the content hash, and identical
    # bytes resolve to the same document instead of a second row.
    assert len(doc.doc_id) == 8
    duplicate = tmp_path / "same-bytes.pdf"
    duplicate.write_bytes(b"pdf content")
    again = store.add_document(duplicate, title="Duplicate")
    assert again.doc_id == doc.doc_id
    assert len(list((tmp_path / "storage").iterdir())) == 1

    with pytest.raises(MBForgeError):
        store.add_document(tmp_path / "missing.pdf")

    store.delete_documents([doc.doc_id])
    assert store.get_document(doc.doc_id) is None
    assert not (tmp_path / "storage" / doc.doc_id).exists()
    # Deletion leaves no snapshot behind: a batch delete must not pile up
    # one backup per document.
    backups = tmp_path / "backups"
    assert not backups.exists() or not list(backups.iterdir())


def test_delete_documents_clears_ingest_bookkeeping(tmp_path: Path) -> None:
    """A deleted document leaves no job or log rows."""
    store = LibraryStore.get(tmp_path)
    src = tmp_path / "input.pdf"
    src.write_bytes(b"pdf content")
    doc = store.add_document(src, title="Ingest cleanup")

    db = DatabaseManager.get(str(tmp_path))
    with db.connection() as kb:
        kb.execute(
            "INSERT INTO jobs "
            "(id, doc_id, file_path, start_stage, stage, status, created_at, updated_at) "
            "VALUES (?, ?, ?, 'extract', 'extract', 'cancelled', 1, 1)",
            ("job-1", doc.doc_id, "input.pdf"),
        )
        kb.execute(
            "INSERT INTO job_logs (job_id, doc_id, stage, message, ts_ms) "
            "VALUES (?, ?, ?, ?, 1)",
            ("job-1", doc.doc_id, "extract", "seeded"),
        )

    store.delete_documents([doc.doc_id])

    with db.connection() as kb:
        for table in ("jobs", "job_logs"):
            count = kb.execute(
                f"SELECT COUNT(*) FROM {table} WHERE doc_id = ?", (doc.doc_id,)
            ).fetchone()[0]
            assert count == 0
        assert (
            kb.execute(
                "SELECT COUNT(*) FROM documents WHERE doc_id = ?", (doc.doc_id,)
            ).fetchone()[0]
            == 0
        )


def test_delete_documents_clears_the_anchor_index(tmp_path: Path) -> None:
    """A deleted document leaves no anchor, geometry or relation-pair row.

    The anchor index is written per document and only ever refreshed by that
    document's own re-extract, so a delete that skipped it left rows whose
    ``doc_id`` no longer existed. The relation pair that resolves an anchor has
    to go with it: it cites an anchor id that would otherwise be dangling.
    """
    from mbforge.db.sqlite.database import DatabaseManager
    from mbforge.db.sqlite.repositories import create_repositories
    from mbforge.domain.relation import LabelAnchor, PageGeometry

    store = LibraryStore.get(tmp_path)
    src = tmp_path / "input.pdf"
    src.write_bytes(b"pdf content")
    doc = store.add_document(src, title="Anchor cleanup")
    other = "b" * 8

    repositories = create_repositories(tmp_path)
    anchor = LabelAnchor.create(
        doc_id=doc.doc_id,
        evidence_id="e" * 32,
        page=1,
        bbox=(1, 2, 3, 4),
        label_raw="实施例1",
        label_key="@example:1",
        key_space="example",
        anchor_kind="section_heading",
        source="text_layer",
    )
    repositories.anchors.persist(
        doc.doc_id,
        [anchor],
        [
            PageGeometry(
                doc_id=doc.doc_id, page=1, width_pt=612, height_pt=792, render_dpi=144
            )
        ],
    )
    # A second document keeps its own index: deletion is document-scoped.
    repositories.anchors.persist(
        other,
        [
            LabelAnchor.create(
                doc_id=other,
                evidence_id="f" * 32,
                page=1,
                bbox=(1, 2, 3, 4),
                label_raw="实施例2",
                label_key="@example:2",
                key_space="example",
                anchor_kind="section_heading",
                source="text_layer",
            )
        ],
    )

    db = DatabaseManager.get(str(tmp_path))
    with db.connection() as kb:
        # The second index belongs to a live document; only the deleted
        # document's index may go.
        kb.execute(
            "INSERT INTO documents (doc_id, file_name, created_at) "
            "VALUES (?, 'other.pdf', '2026-01-01')",
            (other,),
        )
        kb.execute(
            "INSERT INTO relation_pair "
            "(pair_id, doc_id, anchor_id, relation_type, recognition_status, "
            " verification_status, commit_status, source) "
            "VALUES ('pair-1', ?, ?, 'designated_as', 'parsed', "
            "        'uncorroborated', 'abstained', 'rule')",
            (doc.doc_id, anchor.anchor_id),
        )

    store.delete_documents([doc.doc_id])

    with db.connection() as kb:
        for table in ("label_anchor", "page_geometry", "relation_pair"):
            count = kb.execute(
                f"SELECT COUNT(*) FROM {table} WHERE doc_id = ?", (doc.doc_id,)
            ).fetchone()[0]
            assert count == 0, table
    coverage = repositories.anchors.coverage()
    assert coverage["anchors"] == 1
    assert coverage["documents"] == 1


def test_delete_documents_clears_molecules_whose_source_doc_is_gone(
    tmp_path: Path,
) -> None:
    """A molecule drawn in the deleted document is removed even when its
    ``source_doc`` names a document that was already deleted.

    The orphan test used to require ``source_doc = doc_id``, so a structure
    first seen in an older, already-deleted document survived forever: deleting
    this document removed its last detection, and no later delete could ever
    propose it again.
    """
    from mbforge.db.sqlite.database import DatabaseManager

    store = LibraryStore.get(tmp_path)
    src = tmp_path / "input.pdf"
    src.write_bytes(b"pdf content")
    doc = store.add_document(src, title="Molecule cleanup")

    db = DatabaseManager.get(str(tmp_path))
    with db.connection() as kb:
        kb.executemany(
            "INSERT INTO molecules (mol_id, smiles, source_doc) VALUES (?, ?, ?)",
            [
                # Owned by this document.
                ("mol-owned", "CCO", doc.doc_id),
                # Drawn here, but attributed to a document that is already gone.
                ("mol-stale-source", "CCC", "d" * 8),
                # Drawn here and still owned by a live document.
                ("mol-live-source", "CCCC", "e" * 8),
                # Owned by this document and drawn nowhere: an orphan either way.
                ("mol-owned-no-drawing", "CCCCC", doc.doc_id),
            ],
        )
        kb.execute(
            "INSERT INTO documents (doc_id, file_name, created_at) "
            "VALUES (?, 'other.pdf', '2026-01-01')",
            ("e" * 8,),
        )
        kb.executemany(
            "INSERT INTO molecule_detections (mol_id, doc_id, page) VALUES (?, ?, 1)",
            [
                ("mol-owned", doc.doc_id),
                ("mol-stale-source", doc.doc_id),
                ("mol-live-source", doc.doc_id),
                ("mol-live-source", "e" * 8),
            ],
        )
        kb.execute(
            "INSERT INTO molecule_corrections (mol_id, field, source) "
            "VALUES ('mol-owned', 'smiles', 'human')"
        )

    store.delete_documents([doc.doc_id])

    with db.connection() as kb:
        remaining = {
            row[0] for row in kb.execute("SELECT mol_id FROM molecules").fetchall()
        }
        # The live document still draws mol-live-source, so it survives.
        assert remaining == {"mol-live-source"}
        assert (
            kb.execute(
                "SELECT COUNT(*) FROM molecule_corrections WHERE mol_id = 'mol-owned'"
            ).fetchone()[0]
            == 0
        )


def test_delete_documents_reaps_residue_for_missing_documents(
    tmp_path: Path,
) -> None:
    """A delete also collects rows an earlier delete left behind.

    The registry is canonical: a row naming a ``doc_id`` that is not in
    ``documents`` is unreachable, yet it kept anchor/geometry/molecule counts
    alive after the user deleted every document. The sweep must cover every
    document-scoped table and leave live documents, manual molecules, global
    review items and audit rows untouched.
    """
    from mbforge.db.sqlite.repositories import create_repositories
    from mbforge.domain.relation import LabelAnchor, PageGeometry

    store = LibraryStore.get(tmp_path)
    src = tmp_path / "input.pdf"
    src.write_bytes(b"pdf content")
    doc = store.add_document(src, title="Current delete")
    keep = "e" * 8
    missing = "d" * 8
    repositories = create_repositories(tmp_path)

    anchor = LabelAnchor.create(
        doc_id=missing,
        evidence_id="a" * 32,
        page=1,
        bbox=(1, 2, 3, 4),
        label_raw="实施例1",
        label_key="@example:1",
        key_space="example",
        anchor_kind="section_heading",
        source="text_layer",
    )
    repositories.anchors.persist(
        missing,
        [anchor],
        [
            PageGeometry(
                doc_id=missing, page=1, width_pt=612, height_pt=792, render_dpi=144
            )
        ],
    )
    repositories.anchors.persist(
        keep,
        [
            LabelAnchor.create(
                doc_id=keep,
                evidence_id="b" * 32,
                page=1,
                bbox=(1, 2, 3, 4),
                label_raw="实施例2",
                label_key="@example:2",
                key_space="example",
                anchor_kind="section_heading",
                source="text_layer",
            )
        ],
        [
            PageGeometry(
                doc_id=keep, page=1, width_pt=612, height_pt=792, render_dpi=144
            )
        ],
    )

    db = DatabaseManager.get(str(tmp_path))
    with db.connection() as kb:
        kb.execute(
            "INSERT INTO documents (doc_id, file_name, created_at) "
            "VALUES (?, 'keep.pdf', '2026-01-01')",
            (keep,),
        )
        kb.executemany(
            "INSERT INTO jobs "
            "(id, doc_id, file_path, start_stage, stage, status, created_at, updated_at) "
            "VALUES (?, ?, 'x.pdf', 'extract', 'extract', 'cancelled', 1, 1)",
            [("job-missing", missing), ("job-keep", keep)],
        )
        kb.executemany(
            "INSERT INTO job_logs (job_id, doc_id, stage, message, ts_ms) "
            "VALUES (?, ?, 'extract', 'seeded', 1)",
            [("job-missing", missing), ("job-keep", keep)],
        )
        kb.executemany(
            "INSERT INTO source_evidence "
            "(evidence_id, doc_id, page, bbox_x0, bbox_y0, bbox_x1, bbox_y1, "
            " raw_text, kind) VALUES (?, ?, 1, 0, 0, 1, 1, '', 'text')",
            [("ev-missing", missing), ("ev-keep", keep)],
        )
        kb.executemany(
            "INSERT INTO table_cell_ocr "
            "(evidence_id, doc_id, page, row_idx, col_idx) VALUES (?, ?, 1, 0, 0)",
            [("ev-missing", missing), ("ev-keep", keep)],
        )
        kb.executemany(
            "INSERT INTO measurements (measurement_id, doc_id) VALUES (?, ?)",
            [("m-missing", missing), ("m-keep", keep)],
        )
        kb.executemany(
            "INSERT INTO measurement_attribution "
            "(attribution_id, measurement_id, mol_id, doc_id) VALUES (?, ?, ?, ?)",
            [
                ("mat-missing", "m-missing", "mol-keep", missing),
                ("mat-keep", "m-keep", "mol-keep", keep),
            ],
        )
        kb.executemany(
            "INSERT INTO review_items (item_id, kind, doc_id) VALUES (?, ?, ?)",
            [
                ("ri-missing", "molecule", missing),
                ("ri-keep", "molecule", keep),
                ("ri-global", "molecule", None),
            ],
        )
        kb.executemany(
            "INSERT INTO patent_analysis_state "
            "(doc_id, revision, evidence_signature, analysis_status, "
            " extraction_mode, payload, updated_at) "
            "VALUES (?, 1, 'sig', 'disabled', 'deterministic', '{}', '2026-01-01')",
            [(missing,), (keep,)],
        )
        kb.executemany(
            "INSERT INTO relation_pair "
            "(pair_id, doc_id, anchor_id, relation_type, recognition_status, "
            " verification_status, commit_status, source) "
            "VALUES (?, ?, ?, 'designated_as', 'parsed', 'uncorroborated', "
            "'abstained', 'rule')",
            [
                ("pair-missing", missing, "anchor-missing"),
                ("pair-keep", keep, "anchor-keep"),
            ],
        )
        kb.executemany(
            "INSERT INTO molecules (mol_id, smiles, source_doc) VALUES (?, ?, ?)",
            [
                # A legacy orphan: its document is gone and no detection claims it.
                ("mol-legacy", "CCC", missing),
                # Manual molecule: no source document, so the sweep must keep it.
                ("mol-manual", "CCO", None),
                # An empty source_doc is the same manual state in older rows.
                ("mol-manual-empty", "CCN", ""),
                # Live structure with a detection in a live document.
                ("mol-keep", "CCCC", keep),
            ],
        )
        kb.execute(
            "INSERT INTO molecule_detections (mol_id, doc_id, page) "
            "VALUES ('mol-keep', ?, 1)",
            (keep,),
        )
        kb.execute(
            "INSERT INTO molecule_images (image_id, mol_id) VALUES ('img-legacy', 'mol-legacy')"
        )
        kb.execute(
            "INSERT INTO molecule_corrections (mol_id, field, source) "
            "VALUES ('mol-legacy', 'smiles', 'human')"
        )

    store.delete_documents([doc.doc_id])

    with db.connection() as kb:
        for table in (
            "jobs",
            "job_logs",
            "source_evidence",
            "table_cell_ocr",
            "measurement_attribution",
            "measurements",
            "review_items",
            "patent_analysis_state",
            "relation_pair",
            "label_anchor",
            "page_geometry",
        ):
            count = kb.execute(
                f"SELECT COUNT(*) FROM {table} WHERE doc_id = ?", (missing,)
            ).fetchone()[0]
            assert count == 0, f"{table} kept residue for a missing document"
            count = kb.execute(
                f"SELECT COUNT(*) FROM {table} WHERE doc_id = ?", (keep,)
            ).fetchone()[0]
            assert count == 1, f"{table} lost a live document's row"

        assert {
            row[0] for row in kb.execute("SELECT mol_id FROM molecules").fetchall()
        } == {"mol-manual", "mol-manual-empty", "mol-keep"}
        assert (
            kb.execute(
                "SELECT COUNT(*) FROM molecule_images WHERE mol_id = 'mol-legacy'"
            ).fetchone()[0]
            == 0
        )
        assert (
            kb.execute(
                "SELECT COUNT(*) FROM molecule_corrections WHERE mol_id = 'mol-legacy'"
            ).fetchone()[0]
            == 0
        )
        # A global review item has no document to be scoped by and survives.
        assert (
            kb.execute(
                "SELECT COUNT(*) FROM review_items WHERE item_id = 'ri-global'"
            ).fetchone()[0]
            == 1
        )


def test_search_documents_matches_literal_substring(tmp_path: Path) -> None:
    """Search matches literal substrings in title and file_name.

    Search reads the same listing as the workspace, so a document has to have
    a processing outcome before it can be found.
    """
    store = LibraryStore.get(tmp_path)
    src_dir = tmp_path / "src"
    src_dir.mkdir()

    def upload(name: str, content: bytes, title: str) -> None:
        src = src_dir / name
        src.write_bytes(content)
        doc = store.add_uploaded_file_from_path(src, name, title)
        store.update_document_status(doc.doc_id, "ready")

    upload("a.pdf", b"a", "100% solution")
    upload("b.pdf", b"b", "100 percent solution")
    assert len(store.list_documents()) == 2

    matches = store.search_documents("100%")
    assert len(matches) == 1
    assert matches[0].title == "100% solution"

    matches = store.search_documents("Alpha")
    assert len(matches) == 0
    upload("c.pdf", b"c", "Alpha Paper")
    matches = store.search_documents("Alpha")
    assert len(matches) == 1
    assert matches[0].title == "Alpha Paper"

    matches = store.search_documents("100_")
    assert len(matches) == 0
