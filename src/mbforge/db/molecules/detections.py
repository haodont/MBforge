"""Molecule detection queries: cache matches, pages and counts."""

from __future__ import annotations

from collections.abc import Sequence
from pathlib import Path
from typing import Any

from mbforge.db.sqlite.database import DatabaseManager


def detection_cache_matches(
    library_root: str | Path,
    doc_id: str,
    page: int,
    query_box: tuple[float, float, float, float],
) -> list[dict[str, Any]]:
    """Interactive detection-cache rows (``molecule_detections``).

    ``page`` is the public 1-based page; the stored column is 0-based, so the
    boundary converts once.  Returns match dicts shaped for the caller.
    """
    qx0, qy0, qx1, qy1 = query_box
    db = DatabaseManager.get(str(library_root))
    with db.connection() as conn:
        rows = conn.execute(
            """
            SELECT mol_id, page, bbox_x0, bbox_y0, bbox_x1, bbox_y1,
                   crop_relpath, conf_moldet,
                   vlm_verified_esmiles
            FROM molecule_detections
            WHERE doc_id = ? AND page = ?
              AND bbox_x0 <= ? AND bbox_x1 >= ?
              AND bbox_y0 <= ? AND bbox_y1 >= ?
            """,
            [doc_id, page - 1, qx0, qx1, qy0, qy1],
        ).fetchall()
    matches: list[dict[str, Any]] = []
    for row in rows:
        matches.append(
            {
                "mol_id": row["mol_id"],
                "canonical_smiles": row["mol_id"]
                or (row["vlm_verified_esmiles"] or ""),
                "doc_id": doc_id,
                "name": "",
                "confidence": row["conf_moldet"],
                "page": page,
                "bbox": {
                    "x0": row["bbox_x0"],
                    "y0": row["bbox_y0"],
                    "x1": row["bbox_x1"],
                    "y1": row["bbox_y1"],
                },
                "crop_relpath": row["crop_relpath"],
            }
        )
    return matches


def detections_for_molecules(
    library_root: str | Path, mol_ids: Sequence[str]
) -> list[dict[str, Any]]:
    """Return every ``molecule_detections`` row for the given molecule ids."""
    if not mol_ids:
        return []
    placeholders = ",".join("?" * len(mol_ids))
    db = DatabaseManager.get(str(library_root))
    rows = db.execute(
        f"SELECT * FROM molecule_detections WHERE mol_id IN ({placeholders})",
        list(mol_ids),
    )
    return [dict(row) for row in rows]


def document_detection_count(library_root: str | Path, doc_id: str) -> int:
    """Return how many structure detections this document produced.

    Used to tell "the source never drew this compound" apart from "a structure
    was detected but could not be bound": without the count the two gaps look
    identical, and only one of them is worth fixing.
    """
    if not doc_id:
        return 0
    db = DatabaseManager.get(str(library_root))
    rows = db.execute(
        "SELECT COUNT(*) AS c FROM molecule_detections WHERE doc_id = ?",
        (doc_id,),
    )
    return int(rows[0]["c"]) if rows else 0


def detection_pages(library_root: str | Path, doc_id: str) -> list[int]:
    """Pages on which this document's structures were detected, ascending."""
    if not doc_id:
        return []
    db = DatabaseManager.get(str(library_root))
    rows = db.execute(
        "SELECT DISTINCT md.page AS page FROM molecule_detections md "
        "WHERE md.doc_id = ? ORDER BY md.page",
        (doc_id,),
    )
    return [int(row["page"]) for row in rows] if rows else []
