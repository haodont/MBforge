"""Molecule evidence chain projected from ``molecule_detections``."""

from __future__ import annotations

from collections.abc import Sequence
from pathlib import Path
from typing import Any

from mbforge.db.sqlite.database import DatabaseManager

_EVIDENCE_COLUMNS = """
    md.id AS id,
    md.mol_id AS mol_id,
    md.evidence_id AS evidence_id,
    COALESCE(m.canonical_smiles, md.mol_id) AS canonical_smiles,
    md.doc_id AS doc_id,
    md.page + 1 AS page,
    md.bbox_x0 AS bbox_x0, md.bbox_y0 AS bbox_y0,
    md.bbox_x1 AS bbox_x1, md.bbox_y1 AS bbox_y1,
    md.crop_relpath AS crop_relpath,
    md.context_text AS context_text,
    NULL AS code_text,
    'detected' AS role,
    CASE WHEN COALESCE(md.crop_relpath, '') != '' THEN 'figure' ELSE 'text' END AS kind,
    md.conf_moldet AS confidence,
    CASE WHEN COALESCE(md.crop_relpath, '') != '' THEN 'image' ELSE 'text' END AS source_type,
    NULL AS created_at
"""


def molecule_evidence(
    library_root: str | Path,
    *,
    mol_ids: Sequence[str] = (),
    canonicals: Sequence[str] = (),
) -> list[dict[str, Any]]:
    """Return the evidence chain for the given ids and/or canonical SMILES.

    One join, three call shapes with the semantics the previous two helpers had:
    ``canonicals`` only matches either the molecule's canonical SMILES or the
    detection's ``mol_id``; ``mol_ids`` only matches the detection's ``mol_id``;
    both match their own column. The chain is derived from
    ``molecule_detections`` (the molecule-keyed location table): page is 1-based
    and ``evidence_id`` links back to ``source_evidence``.
    """
    mols = [mol_id for mol_id in mol_ids if mol_id]
    cans = [canonical for canonical in canonicals if canonical]
    clauses: list[str] = []
    params: list[Any] = []
    if mols:
        clauses.append(f"md.mol_id IN ({','.join('?' * len(mols))})")
        params.extend(mols)
    if cans:
        clauses.append(f"m.canonical_smiles IN ({','.join('?' * len(cans))})")
        params.extend(cans)
        if not mols:
            clauses.append(f"md.mol_id IN ({','.join('?' * len(cans))})")
            params.extend(cans)
    if not clauses:
        return []
    db = DatabaseManager.get(str(library_root))
    with db.connection() as conn:
        rows = conn.execute(
            f"SELECT {_EVIDENCE_COLUMNS} FROM molecule_detections md "
            "LEFT JOIN molecules m ON m.mol_id = md.mol_id "
            f"WHERE {' OR '.join(clauses)} "
            "ORDER BY kind, md.doc_id, md.page, md.id",
            params,
        ).fetchall()
    return [dict(row) for row in rows]
