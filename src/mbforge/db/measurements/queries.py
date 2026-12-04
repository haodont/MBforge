"""Measurement reads: rows, attribution state and dataset statistics."""

from __future__ import annotations

from collections.abc import Sequence
from pathlib import Path
from typing import Any

from mbforge.contracts.measurement import MeasurementDatasetStats, MeasurementQuery
from mbforge.db.sqlite.database import DatabaseManager

from .common import _row_to_measurement


def list_measurements(
    library_root: str | Path, query: MeasurementQuery
) -> list[dict[str, Any]]:
    """Read readings for a document, optionally filtered, in document order."""
    db = DatabaseManager.get(str(library_root))
    clauses: list[str] = []
    params: list[Any] = []
    if query.doc_id:
        clauses.append("doc_id = ?")
        params.append(query.doc_id)
    if query.target:
        clauses.append("target LIKE ?")
        params.append(f"%{query.target}%")
    if query.assay_description:
        clauses.append("COALESCE(assay_description, assay_type) LIKE ?")
        params.append(f"%{query.assay_description}%")
    if query.evidence_grade:
        clauses.append("evidence_grade = ?")
        params.append(query.evidence_grade)
    if query.review_status:
        clauses.append("review_status = ?")
        params.append(query.review_status)
    if query.metric:
        clauses.append("metric = ? COLLATE NOCASE")
        params.append(query.metric)
    if query.min_value is not None:
        clauses.append("canonical_value IS NOT NULL AND canonical_value >= ?")
        params.append(query.min_value)
    if query.max_value is not None:
        clauses.append("canonical_value IS NOT NULL AND canonical_value <= ?")
        params.append(query.max_value)
    where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
    sql = (
        f"SELECT * FROM measurements {where} "
        "ORDER BY page_num, table_idx, row_idx, col_idx, measurement_id "
        "LIMIT ? OFFSET ?"
    )
    params.extend((query.limit, query.offset))
    with db.connection() as conn:
        rows = conn.execute(sql, params).fetchall()
    return [_row_to_measurement(row) for row in rows]


def list_attributions_for(
    library_root: str | Path, measurement_ids: Sequence[str]
) -> dict[str, list[dict[str, Any]]]:
    """Return ``measurement_id -> attribution rows`` for the given readings."""
    ids = [item for item in measurement_ids if item]
    if not ids:
        return {}
    db = DatabaseManager.get(str(library_root))
    result: dict[str, list[dict[str, Any]]] = {}
    with db.connection() as conn:
        for start in range(0, len(ids), 500):
            chunk = ids[start : start + 500]
            placeholders = ",".join("?" for _ in chunk)
            rows = conn.execute(
                "SELECT * FROM measurement_attribution "
                f"WHERE measurement_id IN ({placeholders})",
                chunk,
            ).fetchall()
            for row in rows:
                result.setdefault(row["measurement_id"], []).append(dict(row))
    return result


def measurements_for_molecules(
    library_root: str | Path, mol_ids: Sequence[str]
) -> dict[str, list[dict[str, Any]]]:
    """Return ``mol_id -> attributed readings`` for a set of structures.

    The molecule-centric inverse of :func:`list_attributions_for`: each reading
    is joined to the structure links naming one of *mol_ids*, so a SAR series
    can be assembled without scanning every document reading. Rejected links are
    excluded; the link's own method/confidence/review_status ride along on each
    reading as ``attribution_*``. A reading linked to several requested molecules
    appears under each, and several links to one molecule yield duplicate
    ``measurement_id`` rows the caller resolves by precedence.
    """
    ids = [item for item in mol_ids if item]
    if not ids:
        return {}
    db = DatabaseManager.get(str(library_root))
    result: dict[str, list[dict[str, Any]]] = {}
    with db.connection() as conn:
        for start in range(0, len(ids), 500):
            chunk = ids[start : start + 500]
            placeholders = ",".join("?" for _ in chunk)
            rows = conn.execute(
                "SELECT m.*, a.mol_id AS attributed_mol_id, "
                "a.method AS attribution_method, "
                "a.confidence AS attribution_confidence, "
                "a.review_status AS attribution_review_status, "
                "a.evidence_id AS attribution_evidence_id "
                "FROM measurements m "
                "JOIN measurement_attribution a ON a.measurement_id = m.measurement_id "
                f"WHERE a.mol_id IN ({placeholders}) AND a.review_status != 'rejected' "
                "ORDER BY m.page_num, m.table_idx, m.row_idx, m.col_idx, m.measurement_id",
                chunk,
            ).fetchall()
            for row in rows:
                data = _row_to_measurement(row)
                mol_id = data.pop("attributed_mol_id")
                result.setdefault(mol_id, []).append(data)
    return result


def dataset_stats(
    library_root: str | Path, doc_id: str = ""
) -> MeasurementDatasetStats:
    """Count readings and attributions so the extraction backlog is measurable."""
    db = DatabaseManager.get(str(library_root))
    scope = "WHERE doc_id = ?" if doc_id else ""
    params: tuple[Any, ...] = (doc_id,) if doc_id else ()
    joined_scope = "WHERE m.doc_id = ?" if doc_id else ""
    with db.connection() as conn:
        counts = conn.execute(
            f"SELECT COUNT(*) AS total, "
            "COALESCE(SUM(CASE WHEN review_status = 'pending' THEN 1 ELSE 0 END), 0) "
            f"AS pending FROM measurements {scope}",
            params,
        ).fetchone()
        total = int(counts["total"])
        pending = int(counts["pending"])
        attributed = conn.execute(
            "SELECT COUNT(DISTINCT m.measurement_id) AS c FROM measurements m "
            "JOIN measurement_attribution a ON a.measurement_id = m.measurement_id "
            f"{joined_scope}",
            params,
        ).fetchone()["c"]
        by_target = {
            (row["target"] or ""): row["c"]
            for row in conn.execute(
                f"SELECT target, COUNT(*) AS c FROM measurements {scope} "
                "GROUP BY target",
                params,
            )
        }
        by_assay = {
            (row["assay"] or ""): row["c"]
            for row in conn.execute(
                "SELECT COALESCE(assay_description, assay_type) AS assay, "
                f"COUNT(*) AS c FROM measurements {scope} GROUP BY assay",
                params,
            )
        }
    return MeasurementDatasetStats(
        total=total,
        attributed=attributed,
        unattributed=total - attributed,
        pending_review=pending,
        by_target=by_target,
        by_assay=by_assay,
    )


def unattributed_readings(
    library_root: str | Path, doc_id: str = ""
) -> list[dict[str, Any]]:
    """Return every reading, with its designation number and attribution state.

    The DB layer stays free of the pipeline's classification rules; it reports
    the facts a classifier needs — the printed designation's number and whether
    any structure is attached — and lets the service decide why.
    """
    db = DatabaseManager.get(str(library_root))
    scope = "WHERE m.doc_id = ?" if doc_id else ""
    params: tuple[Any, ...] = (doc_id,) if doc_id else ()
    with db.connection() as conn:
        rows = conn.execute(
            "SELECT m.measurement_id, m.doc_id, m.entry_id, m.reference_key, "
            "EXISTS(SELECT 1 FROM measurement_attribution a "
            "       WHERE a.measurement_id = m.measurement_id) AS attributed_id "
            f"FROM measurements m {scope}",
            params,
        ).fetchall()
    return [dict(row) for row in rows]


def unlabeled_structure_count(
    library_root: str | Path, doc_id: str, page: int | None = None
) -> int:
    """Structures this document drew whose printed designation was not read.

    ``dataset_stats`` uses it to tell "the label was never read" (recoverable)
    apart from "the document drew no such structure" (a source fact).

    ``page`` narrows the count to the page that prints the reading. Without it
    the answer is document-wide, and a potency table that prints only numbers —
    every one of its structures drawn pages earlier — would report each uncovered
    reading as "the label was not read", which is not what happened and not
    recoverable work on that page.
    """
    if not doc_id:
        return 0
    db = DatabaseManager.get(str(library_root))
    if page is None:
        rows = db.execute(
            "SELECT COUNT(*) AS c FROM molecules "
            "WHERE source_doc = ? AND TRIM(COALESCE(name, '')) = ''",
            (doc_id,),
        )
        return int(rows[0]["c"]) if rows else 0
    rows = db.execute(
        "SELECT COUNT(*) AS c FROM molecules m "
        "JOIN molecule_detections md ON md.mol_id = m.mol_id "
        "WHERE md.doc_id = ? AND md.page = ? "
        "AND TRIM(COALESCE(m.name, '')) = ''",
        (doc_id, page),
    )
    return int(rows[0]["c"]) if rows else 0
