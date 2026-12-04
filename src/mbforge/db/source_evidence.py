"""Persistence for the canonical document source-evidence index.

Overwrite policy
----------------
``evidence_id`` is derived from the geometric location
(``doc_id`` / ``page`` / rounded bbox — ``kind`` is deliberately excluded), so
re-detecting the same region reproduces the same id while the payload (compound
label, SMILES, confidence) may legitimately change.  A changed payload is
therefore allowed to overwrite the stored row, but only through an explicit
``DELETE`` by ``evidence_id`` followed by an ``INSERT`` of the new content in
the same transaction: the id is never re-pointed, so downstream references
stay valid, and no ``UPDATE`` can leave a half-refreshed row behind.

A batch may still not *drop* evidence ids that already exist for the
document.  Stale rows are reported instead of being silently rewritten, see
:func:`persist_source_evidence`.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Sequence
from contextlib import nullcontext
from pathlib import Path
from typing import TYPE_CHECKING, Any

from mbforge.db.sqlite.database import DatabaseManager
from mbforge.foundation.logger import get_logger

if TYPE_CHECKING:
    from mbforge.domain.evidence import SourceEvidence

logger = get_logger("mbforge.db.source_evidence")

# Column order of the immutability probe below; used for change reporting.
_PROBE_FIELDS = (
    "doc_id",
    "page",
    "bbox_x0",
    "bbox_y0",
    "bbox_x1",
    "bbox_y1",
    "raw_text",
    "kind",
    "reading_order",
)


def _changed_fields(
    stored: tuple[object, ...] | list[object], incoming: tuple[object, ...]
) -> list[str]:
    """Name the probe columns whose stored value differs from the incoming one."""
    return [
        name
        for name, old, new in zip(_PROBE_FIELDS, stored, incoming, strict=False)
        if old != new
    ]


def persist_source_evidence(
    library_root: str | Path,
    evidence: Sequence[SourceEvidence] | object,
    conn: sqlite3.Connection | None = None,
) -> int:
    """Insert the complete source-evidence batch in one transaction.

    Rows whose geometry-keyed ``evidence_id`` already exists are refreshed
    (deleted by ``evidence_id``, then inserted again) when their content
    changed, and left untouched when it did not.  Returns the number of
    persisted rows.
    """
    expected_doc_id = getattr(evidence, "doc_id", None)
    if not isinstance(evidence, Sequence):
        evidence = getattr(evidence, "evidence", ())
    items = list(evidence)
    db = DatabaseManager.get(str(library_root))
    db.initialize()
    connection = nullcontext(conn) if conn is not None else db.connection()
    count = 0
    refreshed = 0
    with connection as active_conn:
        if active_conn is None:
            raise RuntimeError("No database connection available")
        if expected_doc_id is None and items:
            expected_doc_id = items[0].doc_id
        if any(item.doc_id != expected_doc_id for item in items):
            raise ValueError("source evidence batch contains multiple doc_ids")
        batch_ids = {item.evidence_id for item in items}
        existing = {
            row[0]: tuple(row)[1:]
            for row in active_conn.execute(
                "SELECT evidence_id, doc_id, page, bbox_x0, bbox_y0, bbox_x1, "
                "bbox_y1, raw_text, kind, reading_order FROM source_evidence "
                "WHERE doc_id = ?",
                (expected_doc_id,),
            ).fetchall()
        }
        stale_ids = set(existing) - batch_ids
        if stale_ids:
            raise ValueError(
                "source evidence batch is immutable: it would drop "
                f"{len(stale_ids)} existing id(s), e.g. {sorted(stale_ids)[:3]}"
            )
        inserts: dict[str, tuple[Any, ...]] = {}
        deletes: list[tuple[str]] = []
        for item in items:
            if not item.doc_id:
                raise ValueError(f"source evidence has no doc_id: {item.evidence_id}")
            if expected_doc_id is not None and item.doc_id != expected_doc_id:
                raise ValueError(
                    f"source evidence has wrong doc_id: {item.evidence_id}"
                )
            x0, y0, x1, y1 = item.bbox
            values = (
                item.evidence_id,
                item.doc_id,
                item.page,
                x0,
                y0,
                x1,
                y1,
                item.raw_text,
                item.kind,
                item.reading_order,
            )
            stored = existing.get(item.evidence_id)
            if stored is not None:
                if stored == values[1:]:
                    count += 1
                    continue
                if item.evidence_id not in inserts:
                    deletes.append((item.evidence_id,))
                    logger.info(
                        "Refreshed source evidence %s (doc=%s page=%s kind=%s): %s",
                        item.evidence_id,
                        item.doc_id,
                        item.page,
                        item.kind,
                        ", ".join(_changed_fields(stored, values[1:])) or "unknown",
                    )
                    refreshed += 1
            inserts[item.evidence_id] = values
            existing[item.evidence_id] = values[1:]
            count += 1
        if deletes:
            active_conn.executemany(
                "DELETE FROM source_evidence WHERE evidence_id = ?", deletes
            )
        if inserts:
            active_conn.executemany(
                "INSERT INTO source_evidence "
                "(evidence_id, doc_id, page, bbox_x0, bbox_y0, bbox_x1, bbox_y1, "
                "raw_text, kind, reading_order) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                list(inserts.values()),
            )
    if refreshed:
        logger.warning(
            "Overwrote %d source evidence row(s) for %s (deleted and re-inserted "
            "under the same evidence_id)",
            refreshed,
            expected_doc_id,
        )
    return count


_COLUMNS = (
    "evidence_id, doc_id, page, bbox_x0, bbox_y0, bbox_x1, bbox_y1, raw_text, "
    "kind, reading_order"
)


def _row_to_evidence(row: sqlite3.Row) -> SourceEvidence:
    from mbforge.domain.evidence import SourceEvidence

    return SourceEvidence.from_dict(
        {
            "evidence_id": row["evidence_id"],
            "doc_id": row["doc_id"],
            "page": row["page"],
            "bbox": [
                row["bbox_x0"],
                row["bbox_y0"],
                row["bbox_x1"],
                row["bbox_y1"],
            ],
            "raw_text": row["raw_text"],
            "kind": row["kind"],
            "reading_order": row["reading_order"],
        }
    )


def get_source_evidence(
    library_root: str | Path, evidence_id: str
) -> SourceEvidence | None:
    """Return one canonical evidence row, or ``None`` when it is absent."""
    db = DatabaseManager.get(str(library_root))
    with db.connection() as conn:
        row = conn.execute(
            f"SELECT {_COLUMNS} FROM source_evidence WHERE evidence_id = ?",
            (evidence_id,),
        ).fetchone()
    return _row_to_evidence(row) if row is not None else None


def list_source_evidence(
    library_root: str | Path,
    doc_id: str,
    page: int | None = None,
    kind: str | None = None,
    limit: int | None = None,
    offset: int = 0,
) -> list[SourceEvidence]:
    """Load one document's canonical evidence rows, optionally filtered."""
    clauses = ["doc_id = ?"]
    params: list[object] = [doc_id]
    if page is not None:
        clauses.append("page = ?")
        params.append(page)
    if kind is not None:
        clauses.append("kind = ?")
        params.append(kind)
    query = (
        f"SELECT {_COLUMNS} FROM source_evidence WHERE {' AND '.join(clauses)} "
        "ORDER BY page, reading_order, bbox_y1 DESC, bbox_x0, bbox_y0, "
        "bbox_x1, evidence_id"
    )
    if limit is not None:
        query += " LIMIT ? OFFSET ?"
        params.extend([limit, offset])
    db = DatabaseManager.get(str(library_root))
    with db.connection() as conn:
        rows = conn.execute(query, params).fetchall()
    return [_row_to_evidence(row) for row in rows]


def search_source_evidence(
    library_root: str | Path,
    query: str,
    *,
    doc_id: str = "",
    limit: int = 20,
    offset: int = 0,
) -> list[dict[str, object]]:
    """Literal keyword search in SQL evidence; snippets are bounded at the database."""
    terms = query.lower().split()
    clauses = ["instr(lower(e.raw_text), ?) > 0" for _ in terms]
    params: list[object] = [*terms]
    if doc_id:
        clauses.append("e.doc_id = ?")
        params.append(doc_id)
    db = DatabaseManager.get(str(library_root))
    with db.connection() as conn:
        rows = conn.execute(
            "SELECT e.evidence_id, e.doc_id, e.page, e.kind, d.title, d.file_name, "
            "substr(e.raw_text, max(1, instr(lower(e.raw_text), ?) - 200), 2000) AS snippet, "
            "length(e.raw_text) > 2000 AS truncated FROM source_evidence e "
            "JOIN documents d ON d.doc_id = e.doc_id WHERE "
            + " AND ".join(clauses)
            + " ORDER BY e.doc_id, e.page, e.bbox_y1 DESC, e.evidence_id LIMIT ? OFFSET ?",
            [terms[0], *params, limit, offset],
        ).fetchall()
    return [dict(row) for row in rows]


def source_evidence_at(
    library_root: str | Path,
    doc_id: str,
    page: int,
    bbox: tuple[float, float, float, float],
) -> list[SourceEvidence]:
    """Return evidence rows whose bbox intersects *bbox* on *page*."""
    x0, y0, x1, y1 = bbox
    db = DatabaseManager.get(str(library_root))
    with db.connection() as conn:
        rows = conn.execute(
            f"SELECT {_COLUMNS} FROM source_evidence "
            "WHERE doc_id = ? AND page = ? "
            "AND bbox_x1 >= ? AND bbox_x0 <= ? "
            "AND bbox_y1 >= ? AND bbox_y0 <= ? "
            "ORDER BY bbox_y1 DESC, bbox_x0, bbox_y0, bbox_x1, evidence_id",
            (doc_id, page, x0, x1, y0, y1),
        ).fetchall()
    return [_row_to_evidence(row) for row in rows]


def molecule_metadata(
    library_root: str | Path, evidence_id: str, doc_id: str
) -> tuple[str, str] | None:
    """Return ``(kind, raw_text)`` for an evidence row, or ``None`` if absent."""
    db = DatabaseManager.get(str(library_root))
    db.initialize()
    with db.connection() as conn:
        row = conn.execute(
            "SELECT kind, raw_text FROM source_evidence "
            "WHERE evidence_id = ? AND doc_id = ?",
            (evidence_id, doc_id),
        ).fetchone()
    if row is None:
        return None
    return str(row["kind"]), str(row["raw_text"] or "")


def update_molecule_raw_text(
    library_root: str | Path, evidence_id: str, doc_id: str, raw_text: str
) -> int:
    """Update a molecule evidence row's payload; return the affected row count."""
    db = DatabaseManager.get(str(library_root))
    with db.connection() as conn:
        cursor = conn.execute(
            "UPDATE source_evidence SET raw_text = ? "
            "WHERE evidence_id = ? AND doc_id = ? AND kind = 'molecule'",
            (raw_text, evidence_id, doc_id),
        )
        return int(cursor.rowcount)


__all__ = [
    "get_source_evidence",
    "list_source_evidence",
    "molecule_metadata",
    "persist_source_evidence",
    "search_source_evidence",
    "source_evidence_at",
    "update_molecule_raw_text",
]
