"""Reap library rows whose document is no longer in the registry.

``documents`` is the canonical catalog: a row that names another ``doc_id``
belongs to that document. Document deletion clears its own rows, but an older
build, an interrupted delete, or a ``documents`` row removed outside the
supported path can leave rows whose ``doc_id`` is absent. Those rows are
unreachable through every read surface yet still inflate anchor, geometry and
molecule counts, so a delete collects them as residue.

The sweep is idempotent and only removes rows no live document claims. A
molecule is removed only when its ``source_doc`` is gone **and** no live
detection claims it; a manually created molecule (``source_doc IS NULL``) is
never rescoped here. Audit rows (``markush_decisions``) are deliberately kept:
they record decisions, not live document data.
"""

from __future__ import annotations

import sqlite3

from .molecule_index import delete_molecule_records

#: Every table whose rows are owned by exactly one ``documents`` row. Order is
#: child-first so a future foreign-key enforcement cannot block the sweep.
_DOC_SCOPED_TABLES = (
    "job_logs",
    "jobs",
    "source_evidence",
    "table_cell_ocr",
    "molecule_detections",
    "measurement_attribution",
    "measurements",
    "review_items",
    "patent_analysis_state",
    "relation_pair",
    "label_anchor",
    "page_geometry",
)


def reap_orphaned_document_data(conn: sqlite3.Connection) -> dict[str, int]:
    """Delete rows naming a document that is not in ``documents``.

    Returns the number of rows removed per table (plus ``molecules``), so a
    caller can log a meaningful summary and tests can assert the sweep covered
    a table. An empty result means the library was already consistent.
    """
    counts: dict[str, int] = {}
    for table in _DOC_SCOPED_TABLES:
        cursor = conn.execute(
            f"DELETE FROM {table} WHERE doc_id NOT IN (SELECT doc_id FROM documents)"
        )
        counts[table] = max(cursor.rowcount, 0)

    # A molecule whose source document is gone and that no detection anywhere
    # still claims has no owner left. ``source_doc IS NULL`` is excluded on
    # purpose: those rows are the human/molecule-library additions, not a
    # pipeline document's residue.
    rows = conn.execute(
        """
        SELECT m.mol_id
        FROM molecules m
        WHERE m.source_doc IS NOT NULL
          AND m.source_doc <> ''
          AND NOT EXISTS (
            SELECT 1 FROM documents d WHERE d.doc_id = m.source_doc
          )
          AND NOT EXISTS (
            SELECT 1 FROM molecule_detections md WHERE md.mol_id = m.mol_id
          )
        """
    ).fetchall()
    counts["molecules"] = delete_molecule_records(conn, [row[0] for row in rows])
    return counts


__all__ = ["reap_orphaned_document_data"]
