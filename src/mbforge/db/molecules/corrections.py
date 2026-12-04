"""Molecule correction audit: list, recorrection query, batch apply."""

from __future__ import annotations

from collections.abc import Sequence
from pathlib import Path
from typing import Any

from mbforge.db.sqlite.database import DatabaseManager


def list_corrections(library_root: str | Path, mol_id: str) -> list[dict[str, Any]]:
    """Return append-only manual corrections for a molecule."""
    db = DatabaseManager.get(str(library_root))
    with db.connection() as conn:
        rows = conn.execute(
            """
            SELECT correction_id, mol_id, field, old_value, new_value,
                   source, created_at
            FROM molecule_corrections
            WHERE mol_id = ?
            ORDER BY correction_id ASC
            """,
            (mol_id,),
        ).fetchall()
    return [dict(row) for row in rows]


def molecules_for_recorrection(
    library_root: str | Path, doc_id: str | None = None
) -> list[dict[str, Any]]:
    """Return the ``molecules`` rows to recorrect (all, or one document's)."""
    db = DatabaseManager.get(str(library_root))
    db.initialize()
    if doc_id:
        query = (
            "SELECT DISTINCT m.* FROM molecules m "
            "JOIN molecule_detections md ON m.mol_id = md.mol_id "
            "WHERE md.doc_id = ?"
        )
        params: tuple[Any, ...] = (doc_id,)
    else:
        query = "SELECT * FROM molecules"
        params = ()
    rows = db.execute(query, params)
    return [dict(row) for row in rows]


def apply_corrections(
    library_root: str | Path, updates: Sequence[dict[str, Any]]
) -> None:
    """Apply recorrection updates and correction audit rows in one transaction.

    Each update carries ``mol_id`` / ``properties`` / ``review_status`` and a
    list of ``corrections`` (each with field/old_value/new_value/source/
    created_at).
    """
    db = DatabaseManager.get(str(library_root))
    with db.connection() as conn:
        for item in updates:
            conn.execute(
                "UPDATE molecules "
                "SET properties = ?, review_status = ?, reviewed_at = NULL "
                "WHERE mol_id = ?",
                (item["properties"], item["review_status"], item["mol_id"]),
            )
            for corr in item["corrections"]:
                conn.execute(
                    "INSERT INTO molecule_corrections "
                    "(mol_id, field, old_value, new_value, source, created_at) "
                    "VALUES (?, ?, ?, ?, ?, ?)",
                    (
                        item["mol_id"],
                        corr["field"],
                        corr["old_value"],
                        corr["new_value"],
                        corr["source"],
                        corr["created_at"],
                    ),
                )


# Projection of a molecule_detections row into the flat molecule-evidence
# contract. ``kind``/``source_type`` are derived from crop presence (preserving
# the retired ``evidence`` table's semantics); ``page`` is converted to the
# 1-based PageNumber the API/UI use.
