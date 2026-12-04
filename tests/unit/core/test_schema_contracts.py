"""Schema contracts for the review decision audit trail, the committed
patent-analysis state row, and the document metadata columns.

Covers ``DatabaseManager.initialize`` DDL (``mbforge.db.sqlite.database``):
the append-only decision audit trail, the ``patent_analysis_state`` row
shape + revision guard, and the guarded column add that lets an existing
library gain ``documents.language/has_text_layer/family_of`` without losing
its rows.
"""

from __future__ import annotations

import sqlite3

import pytest

from mbforge.db.sqlite.database import DatabaseManager


@pytest.fixture
def fresh_db(tmp_path):
    db = DatabaseManager.get(str(tmp_path))
    db.initialize()
    return db


def test_markush_decisions_records_audit_trail(fresh_db) -> None:
    """The decisions log must accept an append-only audit row for a review
    item."""
    with fresh_db.connection() as conn:
        conn.execute(
            "INSERT INTO markush_decisions "
            "(decision_id, entity_type, entity_id, action, new_state, reason) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            (
                "d1",
                "review_item",
                "item-audit",
                "confirm",
                "confirmed",
                "human review",
            ),
        )
        conn.commit()
        row = conn.execute(
            "SELECT action, new_state, reason FROM markush_decisions WHERE entity_id = ?",
            ("item-audit",),
        ).fetchone()
    assert row["action"] == "confirm"
    assert row["new_state"] == "confirmed"
    assert row["reason"] == "human review"


def test_patent_analysis_state_row_shape_and_revision_guard(fresh_db) -> None:
    """One row per document; revision starts at 1; the payload column is required."""
    with fresh_db.connection() as conn:
        columns = {
            row[1] for row in conn.execute("PRAGMA table_info(patent_analysis_state)")
        }
        assert columns == {
            "doc_id",
            "revision",
            "evidence_signature",
            "analysis_status",
            "extraction_mode",
            "payload",
            "updated_at",
            "created_at",
        }

        with pytest.raises(sqlite3.IntegrityError):
            conn.execute(
                "INSERT INTO patent_analysis_state "
                "(doc_id, revision, evidence_signature, analysis_status, "
                " extraction_mode, payload, updated_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?)",
                ("doc-1", 0, "sig", "succeeded", "hybrid", "{}", "2026-10-13"),
            )

        conn.execute(
            "INSERT INTO patent_analysis_state "
            "(doc_id, revision, evidence_signature, analysis_status, "
            " extraction_mode, payload, updated_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?)",
            ("doc-1", 1, "sig", "succeeded", "hybrid", "{}", "2026-10-13"),
        )
        conn.commit()
        row = conn.execute(
            "SELECT payload, revision FROM patent_analysis_state WHERE doc_id = ?",
            ("doc-1",),
        ).fetchone()
    assert row["payload"] == "{}"
    assert row["revision"] == 1


def test_initialize_adds_document_metadata_columns_to_an_existing_library(
    tmp_path,
) -> None:
    """A library created before the metadata fields keeps its rows and gains
    the columns; a metadata write touches only the descriptive facts."""
    from mbforge.db import document_records

    db = DatabaseManager.get(str(tmp_path))
    db.initialize()
    # Rewind to the pre-metadata shape: an existing library has the table but
    # not the three columns, and its rows must survive the column add.
    with db.connection() as conn:
        for column in ("language", "has_text_layer", "family_of"):
            conn.execute(f"ALTER TABLE documents DROP COLUMN {column}")
        conn.execute(
            "INSERT INTO documents (doc_id, file_name, title, created_at) "
            "VALUES ('doc-old', 'old.pdf', 'Old Title', '2026-01-01')"
        )
        conn.commit()

    # A restart is a fresh DatabaseManager: initialize() is idempotent per
    # instance, so the column add only runs on the first open of a process.
    DatabaseManager(str(tmp_path)).initialize()
    with db.connection() as conn:
        columns = {row[1] for row in conn.execute("PRAGMA table_info(documents)")}
        row = conn.execute(
            "SELECT title, language, has_text_layer, family_of FROM documents "
            "WHERE doc_id = 'doc-old'"
        ).fetchone()
    assert {"language", "has_text_layer", "family_of"} <= columns
    assert tuple(row) == ("Old Title", "", None, "")

    document_records.update_metadata(
        tmp_path,
        "doc-old",
        {
            "title": "CN119504738A",
            "language": "zh",
            "has_text_layer": False,
            "family_of": "WO2020223255A1",
            "status": "ready",
        },
    )
    stored = document_records.get(tmp_path, "doc-old")
    assert stored["title"] == "CN119504738A"
    assert stored["language"] == "zh"
    assert stored["has_text_layer"] == 0
    assert stored["family_of"] == "WO2020223255A1"
    # status is queue-owned: a metadata write must not move it.
    assert stored["status"] == "pending"
