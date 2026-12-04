"""Persistence for per-table-cell OCR provenance.

``source_evidence.raw_text`` keeps the table's readable Markdown; this table
keeps the independent cell read behind it. A cell row is keyed by the owning
evidence location and its grid position, so a re-extract replaces the document's
cell rows instead of appending duplicate history.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Mapping, Sequence
from contextlib import nullcontext
from pathlib import Path
from typing import Any

from mbforge.db.sqlite.database import DatabaseManager


def _value(cell: Mapping[str, Any] | Any, name: str, default: Any = None) -> Any:
    if isinstance(cell, Mapping):
        return cell.get(name, default)
    return getattr(cell, name, default)


def persist_table_cells(
    library_root: str | Path,
    doc_id: str,
    cells: Sequence[Mapping[str, Any] | Any],
    conn: sqlite3.Connection | None = None,
) -> int:
    """Replace one document's table-cell rows in a single transaction."""
    db = DatabaseManager.get(str(library_root))
    db.initialize()
    connection = nullcontext(conn) if conn is not None else db.connection()
    rows: list[tuple[Any, ...]] = []
    for cell in cells:
        page = int(_value(cell, "page", 0))
        row = int(_value(cell, "row", -1))
        column = int(_value(cell, "column", -1))
        if page < 1 or row < 0 or column < 0:
            raise ValueError("table cell needs page >= 1 and non-negative row/column")
        rows.append(
            (
                str(_value(cell, "evidence_id", "")),
                doc_id,
                page,
                row,
                column,
                str(_value(cell, "text", "") or ""),
                (
                    float(_value(cell, "confidence"))
                    if _value(cell, "confidence") is not None
                    else None
                ),
                str(_value(cell, "source", "") or ""),
            )
        )
    with connection as active_conn:
        if active_conn is None:
            raise RuntimeError("No database connection available")
        active_conn.execute("DELETE FROM table_cell_ocr WHERE doc_id = ?", (doc_id,))
        if rows:
            active_conn.executemany(
                """
                INSERT INTO table_cell_ocr
                    (evidence_id, doc_id, page, row_idx, col_idx, text,
                     confidence, source)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                rows,
            )
    return len(rows)


def list_table_cells(
    library_root: str | Path,
    doc_id: str,
    *,
    evidence_id: str | None = None,
    page: int | None = None,
) -> list[dict[str, Any]]:
    """Return stored cell reads for one document, optionally scoped."""
    clauses = ["doc_id = ?"]
    params: list[Any] = [doc_id]
    if evidence_id:
        clauses.append("evidence_id = ?")
        params.append(evidence_id)
    if page is not None:
        clauses.append("page = ?")
        params.append(page)
    db = DatabaseManager.get(str(library_root))
    db.initialize()
    with db.connection() as conn:
        rows = conn.execute(
            "SELECT evidence_id, doc_id, page, row_idx, col_idx, text, "
            "confidence, source, created_at FROM table_cell_ocr WHERE "
            + " AND ".join(clauses)
            + " ORDER BY page, evidence_id, row_idx, col_idx",
            params,
        ).fetchall()
    return [
        {
            "evidence_id": row["evidence_id"],
            "doc_id": row["doc_id"],
            "page": row["page"],
            "row": row["row_idx"],
            "column": row["col_idx"],
            "text": row["text"],
            "confidence": row["confidence"],
            "source": row["source"],
            "created_at": row["created_at"],
        }
        for row in rows
    ]


__all__ = ["list_table_cells", "persist_table_cells"]
