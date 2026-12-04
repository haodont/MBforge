"""Molecule search: FTS text, substructure and similarity."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from rdkit import Chem

from mbforge.db.sqlite.database import DatabaseManager
from mbforge.domain.molecule import Molecule


def search_text(
    library_root: str | Path, query: str, top_k: int, *, doc_id: str = ""
) -> list[dict[str, Any]]:
    """FTS5 text search over molecule names/notes (literal, not query syntax)."""
    # FTS5 parses punctuation such as ``=`` as query syntax. User-entered
    # molecule names and notes must instead be searched as literal text.
    literal_query = f'"{query.replace('"', '""')}"'
    db = DatabaseManager.get(str(library_root))
    scope = "AND m.source_doc = ? " if doc_id else ""
    params: list[Any] = [literal_query]
    if doc_id:
        params.append(doc_id)
    params.append(top_k)
    with db.connection() as conn:
        rows = conn.execute(
            "SELECT m.* FROM mol_search ms JOIN molecules m ON ms.rowid = m.rowid "
            f"WHERE mol_search MATCH ? {scope}LIMIT ?",
            tuple(params),
        ).fetchall()
    return [dict(row) for row in rows]


def search_substructure(
    library_root: str | Path, query_smiles: str, top_k: int, *, doc_id: str = ""
) -> list[dict[str, Any]]:
    """Substructure search against the library database (blocking)."""
    query_mol = Chem.MolFromSmiles(query_smiles)
    if query_mol is None:
        return []
    db = DatabaseManager.get(str(library_root))
    with db.connection() as conn:
        rows = conn.execute(
            "SELECT * FROM molecules "
            "WHERE fingerprint IS NOT NULL OR smiles IS NOT NULL"
        ).fetchall()
    results: list[dict[str, Any]] = []
    for row in rows:
        if doc_id and row["source_doc"] != doc_id:
            continue
        smiles = row["canonical_smiles"] or row["smiles"]
        if not smiles:
            continue
        mol = Chem.MolFromSmiles(smiles)
        if mol is None:
            continue
        if mol.HasSubstructMatch(query_mol):
            results.append(dict(row))
            if len(results) >= top_k:
                break
    return results


def search_similarity(
    library_root: str | Path,
    query_smiles: str,
    top_k: int,
    threshold: float,
    *,
    doc_id: str = "",
) -> list[dict[str, Any]]:
    """Similarity search against the library database (blocking)."""
    query_mol = Molecule(mol_id="", canonical_smiles=query_smiles)
    if query_mol.fingerprint is None:
        return []
    db = DatabaseManager.get(str(library_root))
    with db.connection() as conn:
        rows = conn.execute(
            "SELECT * FROM molecules WHERE fingerprint IS NOT NULL"
        ).fetchall()
    scored: list[tuple[float, dict[str, Any]]] = []
    for row in rows:
        if doc_id and row["source_doc"] != doc_id:
            continue
        candidate_mol = Molecule.from_row(row)
        if candidate_mol.fingerprint is None:
            continue
        similarity = query_mol.similarity(candidate_mol)
        if similarity >= threshold:
            item = dict(row)
            item["similarity"] = similarity
            scored.append((similarity, item))
    scored.sort(key=lambda pair: pair[0], reverse=True)
    return [item for _, item in scored[:top_k]]
