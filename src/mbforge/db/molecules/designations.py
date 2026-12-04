"""Printed designations carried by a document's structures."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from mbforge.db.sqlite.database import DatabaseManager


def designated_structures(
    library_root: str | Path, doc_id: str
) -> list[dict[str, Any]]:
    """Return this document's concrete structures with their designation (if any).

    ``name`` is the number printed beside the drawing; an empty one means the
    crop-label OCR missed it, which is ordinary on a dense page. Those rows are
    returned too: missing labels do not discard recognised structures, but mass
    agreement alone cannot establish their designation.

    Callers must exclude Markush scaffolds before joining designations: a scheme
    label such as ``I-A`` does not identify a concrete finished compound.
    """
    if not doc_id:
        return []
    db = DatabaseManager.get(str(library_root))
    rows = db.execute(
        "SELECT name, canonical_smiles FROM molecules "
        "WHERE source_doc = ? AND TRIM(COALESCE(canonical_smiles, '')) != ''",
        (doc_id,),
    )
    return [
        {
            "name": str(row["name"] or "").strip(),
            "canonical_smiles": row["canonical_smiles"],
        }
        for row in rows
    ]


def document_label_numbers(library_root: str | Path, doc_id: str) -> set[str]:
    """Return the compound designations the document's detected structures carry.

    The full printed designation is returned (``77``, ``77-A``), not its numeric
    prefix: ``77-A`` is a different compound from ``77``, so treating them as the
    same number would claim the document drew a structure it never drew.
    """
    if not doc_id:
        return set()
    db = DatabaseManager.get(str(library_root))
    rows = db.execute(
        "SELECT m.name, m.labels FROM molecules m "
        "JOIN molecule_detections md ON md.mol_id = m.mol_id "
        "WHERE md.doc_id = ? GROUP BY m.mol_id",
        (doc_id,),
    )
    numbers: set[str] = set()
    for row in rows:
        name = row["name"] if isinstance(row["name"], str) else ""
        if name.strip():
            numbers.add(name.strip())
        raw_labels = row["labels"]
        if isinstance(raw_labels, str) and raw_labels.strip():
            try:
                labels = json.loads(raw_labels)
            except json.JSONDecodeError:
                labels = []
            for label in labels if isinstance(labels, list) else []:
                if isinstance(label, str) and label.strip():
                    numbers.add(label.strip())
    return numbers
