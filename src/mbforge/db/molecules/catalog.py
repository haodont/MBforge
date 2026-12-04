"""Molecule catalog: rows, CRUD, stats and identity lookups."""

from __future__ import annotations

import json
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from mbforge.db.sqlite.database import DatabaseManager
from mbforge.db.sqlite.molecule_index import (
    delete_molecule_from_mol_search,
    delete_molecule_records,
    sync_molecule_fingerprint,
    sync_molecule_to_mol_search,
)
from mbforge.db.sqlite.rows import row_to_dict
from mbforge.foundation.logger import get_logger

logger = get_logger("mbforge.db.molecules.catalog")

_MAX_MATCHING_IDS = 1000
_MAX_FILTER_OPTIONS = 1000


def list_page(library_root: str | Path, request: Any) -> dict[str, Any]:
    """Run the molecule list query (filters, counts, filter options).

    *request* is the ``MoleculeListRequest`` DTO.  Returns a plain dict with
    ``rows`` / ``total`` / ``matching_ids`` / ``truncated`` / ``source_types`` /
    ``source_docs`` so the service layer can assemble the response.
    """
    db = DatabaseManager.get(str(library_root))
    with db.connection() as conn:
        where_parts = ["1=1"]
        params: list[Any] = []
        if request.status:
            where_parts.append("status = ?")
            params.append(request.status)
        if request.source_type:
            where_parts.append("source_type = ?")
            params.append(request.source_type)
        if request.source_doc:
            where_parts.append(
                "(source_doc = ? OR EXISTS ("
                "SELECT 1 FROM molecule_detections md WHERE md.doc_id = ? AND "
                "md.mol_id = molecules.mol_id))"
            )
            params.extend([request.source_doc, request.source_doc])
        if request.activity_presence == "present":
            where_parts.append("activity IS NOT NULL")
        elif request.activity_presence == "missing":
            where_parts.append("activity IS NULL")
        if request.activity_min is not None:
            where_parts.append("activity IS NOT NULL AND activity >= ?")
            params.append(request.activity_min)
        if request.activity_max is not None:
            where_parts.append("activity IS NOT NULL AND activity <= ?")
            params.append(request.activity_max)
        if request.query.strip():
            query = f"%{request.query.strip()}%"
            where_parts.append(
                "(mol_id LIKE ? COLLATE NOCASE OR name LIKE ? COLLATE NOCASE "
                "OR notes LIKE ? COLLATE NOCASE OR source_doc LIKE ? COLLATE NOCASE "
                "OR smiles LIKE ? COLLATE NOCASE OR esmiles LIKE ? COLLATE NOCASE)"
            )
            params.extend([query] * 6)

        where = "WHERE " + " AND ".join(where_parts)
        sort_columns = {
            "name": "name",
            "activity": "activity",
            "status": "status",
            "created_at": "created_at",
        }
        sort_column = sort_columns.get(request.sort_field, "created_at")
        direction = "ASC" if request.sort_direction == "asc" else "DESC"
        nulls_last = "activity IS NULL ASC, " if sort_column == "activity" else ""
        order_by = f"{nulls_last}{sort_column} {direction}, mol_id ASC"

        total = conn.execute(
            f"SELECT COUNT(*) FROM molecules {where}", params
        ).fetchone()[0]

        # Cap matching_ids to keep list responses bounded; with 100k+ molecules
        # the full id list alone costs ~2MB and dominates the response.
        matching_id_rows = conn.execute(
            f"SELECT mol_id FROM molecules {where} ORDER BY {order_by} LIMIT ?",
            [*params, _MAX_MATCHING_IDS + 1],
        ).fetchall()
        matching_truncated = len(matching_id_rows) > _MAX_MATCHING_IDS
        matching_ids = [r[0] for r in matching_id_rows[:_MAX_MATCHING_IDS]]

        offset = (request.page - 1) * request.page_size
        rows = conn.execute(
            f"SELECT * FROM molecules {where} ORDER BY {order_by} LIMIT ? OFFSET ?",
            [*params, request.page_size, offset],
        ).fetchall()
        source_types = [
            row[0]
            for row in conn.execute(
                "SELECT DISTINCT source_type FROM molecules "
                "WHERE source_type IS NOT NULL AND source_type != '' "
                "ORDER BY source_type LIMIT ?",
                (_MAX_FILTER_OPTIONS,),
            ).fetchall()
        ]
        source_docs = [
            row[0]
            for row in conn.execute(
                "SELECT DISTINCT source_doc FROM molecules "
                "WHERE source_doc IS NOT NULL AND source_doc != '' "
                "ORDER BY source_doc LIMIT ?",
                (_MAX_FILTER_OPTIONS,),
            ).fetchall()
        ]
        source_docs.extend(
            row[0]
            for row in conn.execute(
                "SELECT DISTINCT doc_id FROM molecule_detections "
                "WHERE doc_id IS NOT NULL AND doc_id != '' "
                "ORDER BY doc_id LIMIT ?",
                (_MAX_FILTER_OPTIONS,),
            ).fetchall()
            if row[0] not in source_docs
        )
        source_docs.sort()
    return {
        "rows": [dict(row) for row in rows],
        "total": total,
        "matching_ids": matching_ids,
        "truncated": matching_truncated,
        "source_types": source_types,
        "source_docs": source_docs,
    }


def get_row(library_root: str | Path, mol_id: str) -> dict[str, Any] | None:
    """Return one ``molecules`` row by ``mol_id``, or ``None``."""
    db = DatabaseManager.get(str(library_root))
    with db.connection() as conn:
        row = conn.execute(
            "SELECT * FROM molecules WHERE mol_id = ?", (mol_id,)
        ).fetchone()
    return row_to_dict(row)


def find_row(library_root: str | Path, canonical_smiles: str) -> dict[str, Any] | None:
    """Return one ``molecules`` row by ``mol_id`` or ``canonical_smiles``."""
    db = DatabaseManager.get(str(library_root))
    with db.connection() as conn:
        row = conn.execute(
            "SELECT * FROM molecules WHERE mol_id = ? OR canonical_smiles = ?",
            (canonical_smiles, canonical_smiles),
        ).fetchone()
    return row_to_dict(row)


def create(
    library_root: str | Path,
    mol_id: str,
    smiles: str,
    esmiles: str | None,
    name: str | None,
    source_type: str | None,
) -> None:
    """Insert or replace a molecule and refresh its search index."""
    db = DatabaseManager.get(str(library_root))
    with db.connection() as conn:
        delete_molecule_from_mol_search(conn, mol_id)
        conn.execute(
            "INSERT OR REPLACE INTO molecules "
            "(mol_id, smiles, esmiles, name, source_type, status) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            (mol_id, smiles, esmiles, name, source_type, "active"),
        )
        sync_molecule_to_mol_search(conn, mol_id)
        sync_molecule_fingerprint(conn, mol_id)


def bulk_update_status(
    library_root: str | Path, mol_ids: Sequence[str], status: str
) -> int:
    """Set ``status`` for the given molecules; return the updated row count."""
    db = DatabaseManager.get(str(library_root))
    unique_ids = list(dict.fromkeys(mol_ids))
    placeholders = ",".join("?" for _ in unique_ids)
    with db.connection() as conn:
        cursor = conn.execute(
            f"UPDATE molecules SET status = ? WHERE mol_id IN ({placeholders})",
            [status, *unique_ids],
        )
        return int(cursor.rowcount)


def update(
    library_root: str | Path,
    mol_id: str,
    updates: dict[str, Any],
    *,
    correction_source: str = "molecule_update",
) -> None:
    """Apply column updates and record a SMILES correction when it changes.

    *updates* keys must be DB column names; list/dict values are stored as JSON
    text. Search-index and fingerprint tables are refreshed.

    A changed ``smiles`` also refreshes ``canonical_smiles``: it is the key the rest
    of the app finds this molecule by, so leaving it on the old structure kept the
    row answering with a SMILES nobody had just written.
    """
    db = DatabaseManager.get(str(library_root))
    new_smiles = updates.get("smiles")
    if isinstance(new_smiles, str) and new_smiles.strip():
        canonical = _canonical_smiles(new_smiles)
        if canonical:
            updates = {**updates, "canonical_smiles": canonical}
    params: list[Any] = []
    for val in updates.values():
        if isinstance(val, (list, dict)):
            val = json.dumps(val)
        params.append(val)
    params.append(mol_id)
    with db.connection() as conn:
        previous = conn.execute(
            "SELECT smiles FROM molecules WHERE mol_id = ?", (mol_id,)
        ).fetchone()
        if new_smiles is not None and previous and previous[0] != new_smiles:
            conn.execute(
                """
                INSERT INTO molecule_corrections
                    (mol_id, field, old_value, new_value, source)
                VALUES (?, 'smiles', ?, ?, ?)
                """,
                (mol_id, previous[0], new_smiles, correction_source),
            )
        delete_molecule_from_mol_search(conn, mol_id)
        conn.execute(
            f"UPDATE molecules SET {', '.join(f'{k} = ?' for k in updates)} "
            "WHERE mol_id = ?",
            params,
        )
        sync_molecule_to_mol_search(conn, mol_id)


def _canonical_smiles(smiles: str) -> str:
    """RDKit canonical form of ``smiles``, or "" when it does not parse.

    A structure that cannot be parsed is left exactly as the reviewer typed it:
    storing a guessed canonical form would silently break identity matching.
    """
    try:
        from rdkit import Chem

        molecule = Chem.MolFromSmiles(smiles)
        return Chem.MolToSmiles(molecule) if molecule is not None else ""
    except Exception as exc:  # noqa: BLE001 - RDKit absence must not break an edit
        logger.debug("canonical SMILES unavailable: %s", exc)
        return ""


def delete(library_root: str | Path, mol_ids: Sequence[str]) -> int:
    """Delete molecules and their owned rows; return the deleted row count."""
    db = DatabaseManager.get(str(library_root))
    with db.connection() as conn:
        return delete_molecule_records(conn, mol_ids)


def stats(library_root: str | Path) -> dict[str, Any]:
    """Return total plus per-status and per-source counts."""
    db = DatabaseManager.get(str(library_root))
    with db.connection() as conn:
        total = conn.execute("SELECT COUNT(*) FROM molecules").fetchone()[0]
        by_status = conn.execute(
            "SELECT status, COUNT(*) as cnt FROM molecules GROUP BY status"
        ).fetchall()
        by_source = conn.execute(
            "SELECT source_type, COUNT(*) as cnt FROM molecules GROUP BY source_type"
        ).fetchall()
    return {
        "total": total,
        "by_status": {r["status"]: r["cnt"] for r in by_status},
        "by_source": {r["source_type"]: r["cnt"] for r in by_source},
    }


def identity_fields(
    library_root: str | Path, mol_ids: Sequence[str]
) -> dict[str, dict[str, Any]]:
    """Return ``{mol_id: {canonical_smiles, name}}`` for the given ids."""
    ids = sorted({mol_id for mol_id in mol_ids if mol_id})
    if not ids:
        return {}
    placeholders = ",".join("?" for _ in ids)
    db = DatabaseManager.get(str(library_root))
    with db.connection() as conn:
        rows = conn.execute(
            f"SELECT mol_id, canonical_smiles, name FROM molecules "
            f"WHERE mol_id IN ({placeholders})",
            ids,
        ).fetchall()
    return {
        row["mol_id"]: {
            "canonical_smiles": row["canonical_smiles"],
            "name": row["name"],
        }
        for row in rows
    }
