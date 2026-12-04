"""Molecule-row cleanup and search-index maintenance.

Split out of :mod:`mbforge.db.sqlite.database`: these helpers operate on one
caller-owned connection, so they do not need the database manager.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Iterable

from mbforge.domain.molecule import Molecule
from mbforge.foundation.logger import get_logger

logger = get_logger("mbforge.db.sqlite.molecule_index")


def delete_molecule_records(conn: sqlite3.Connection, mol_ids: Iterable[str]) -> int:
    """Delete molecule rows and all rows owned by those molecule IDs."""
    ids = sorted({mol_id for mol_id in mol_ids if mol_id})
    if not ids:
        return 0
    # SQLite's default ``SQLITE_MAX_VARIABLE_NUMBER`` is 999; building
    # ``IN (?, ?, ...)`` placeholders with more ids would raise
    # ``OperationalError: too many SQL variables``. We chunk the
    # pre-check SELECT and the deletes so this routine works for
    # arbitrarily large selections.
    chunk_size = 500
    # The pre-check SELECT must be chunked for the same reason: with more
    # than 999 ids the placeholder list would exceed the variable limit.
    actual_ids: list[str] = []
    for start in range(0, len(ids), chunk_size):
        chunk = ids[start : start + chunk_size]
        chunk_placeholders = ",".join("?" for _ in chunk)
        rows = conn.execute(
            f"SELECT mol_id FROM molecules WHERE mol_id IN ({chunk_placeholders})",
            chunk,
        ).fetchall()
        actual_ids.extend(row[0] for row in rows)
    if not actual_ids:
        return 0

    def _chunked(table: str, where: str, params: list[str]) -> None:
        for start in range(0, len(params), chunk_size):
            chunk = params[start : start + chunk_size]
            chunk_placeholders = ",".join("?" for _ in chunk)
            conn.execute(
                f"DELETE FROM {table} WHERE {where} IN ({chunk_placeholders})",
                chunk,
            )

    _chunked("molecule_images", "mol_id", actual_ids)
    _chunked("molecule_detections", "mol_id", actual_ids)
    # Correction rows are an audit trail of a molecule, not of a document, so
    # they are keyed by ``mol_id`` only and would otherwise outlive the row
    # they describe once the molecule itself is gone.
    _chunked("molecule_corrections", "mol_id", actual_ids)
    _chunked("molecules", "mol_id", actual_ids)
    # This FTS table uses molecules as external content. Rebuilding after
    # the base rows are gone is reliable across SQLite/FTS5 versions,
    # whereas the incremental external-content delete syntax is not.
    conn.execute("INSERT INTO mol_search(mol_search) VALUES ('rebuild')")
    return len(actual_ids)


def delete_molecule_from_mol_search(conn: sqlite3.Connection, mol_id: str) -> None:
    """Remove a molecule's old entries from the external-content FTS5 index.

    Must be called **before** updating ``molecules`` for an existing row:
    FTS5 external-content DELETE uses the current content-table values to
    decide which terms to remove, so the old content must still be present
    when this runs. The operation is a no-op if the molecule has not been
    indexed yet.
    """
    row = conn.execute(
        "SELECT rowid FROM molecules WHERE mol_id = ?", (mol_id,)
    ).fetchone()
    if row is None:
        return
    # Query the FTS5 shadow table; ``SELECT ... FROM mol_search`` would
    # return rows for any rowid that exists in the external content table.
    existing = conn.execute(
        "SELECT 1 FROM mol_search_docsize WHERE rowid = ?", (row["rowid"],)
    ).fetchone()
    if existing is not None:
        conn.execute("DELETE FROM mol_search WHERE rowid = ?", (row["rowid"],))


def sync_molecule_to_mol_search(conn: sqlite3.Connection, mol_id: str) -> None:
    """Insert/refresh a single molecule row in the external-content FTS5 index.

    Must be called **after** ``molecules`` has been written with its latest
    ``name``, ``notes``, and ``smiles``. For UPDATEs callers must first run
    ``delete_molecule_from_mol_search`` while the old row content is still
    in place. The operation is idempotent.
    """
    row = conn.execute(
        "SELECT rowid, name, notes, smiles FROM molecules WHERE mol_id = ?",
        (mol_id,),
    ).fetchone()
    if row is None:
        return
    conn.execute(
        "INSERT INTO mol_search(rowid, name, notes, smiles) VALUES (?, ?, ?, ?)",
        (row["rowid"], row["name"], row["notes"], row["smiles"]),
    )


def sync_molecule_fingerprint(conn: sqlite3.Connection, mol_id: str) -> None:
    """Compute and store the Morgan fingerprint for a molecule.

    Uses the ``smiles`` column as the fingerprint source. If RDKit cannot
    parse the SMILES, ``fingerprint`` is left unchanged (or NULL) and a
    warning is logged. The operation is idempotent.
    """
    row = conn.execute(
        "SELECT smiles FROM molecules WHERE mol_id = ?", (mol_id,)
    ).fetchone()
    if row is None or not row["smiles"]:
        return
    mol = Molecule(mol_id="", canonical_smiles=row["smiles"])
    fp = mol.fingerprint
    if fp is None:
        logger.warning("Failed to compute fingerprint for %s", mol_id)
        return
    conn.execute(
        "UPDATE molecules SET fingerprint = ? WHERE mol_id = ?",
        (fp, mol_id),
    )


def delete_document_molecule_data(
    conn: sqlite3.Connection,
    doc_id: str,
) -> int:
    """Remove a document's evidence and orphaned molecule rows.

    The readings and their links go together: a reingest replaces the
    readings, and the publication that follows keeps the human and agent
    links whose reading came back (see ``kept_adjudications``). No second
    table parks them, so a cleared document never leaves a link behind.

    A molecule is orphaned when no detection and no live document still claim
    it. The candidate set is therefore every molecule this document owns *or*
    drew, because a structure's ``source_doc`` can point at a document that was
    already deleted: gating the candidate set on ``source_doc = doc_id`` left
    exactly those rows behind forever, since deleting this document's
    detections removed their last reference.
    """
    candidate_rows = conn.execute(
        """
        SELECT mol_id FROM molecules WHERE source_doc = ?
        UNION
        SELECT mol_id FROM molecule_detections WHERE doc_id = ? AND mol_id IS NOT NULL
        """,
        (doc_id, doc_id),
    ).fetchall()
    candidates = [row[0] for row in candidate_rows if row[0]]

    conn.execute("DELETE FROM source_evidence WHERE doc_id = ?", (doc_id,))
    conn.execute("DELETE FROM table_cell_ocr WHERE doc_id = ?", (doc_id,))
    conn.execute("DELETE FROM molecule_detections WHERE doc_id = ?", (doc_id,))
    # Printed readings are document-scoped and have no molecule FK, so they
    # are cleared here explicitly: a deleted document must not leave
    # citable readings behind.
    conn.execute("DELETE FROM measurement_attribution WHERE doc_id = ?", (doc_id,))
    conn.execute("DELETE FROM measurements WHERE doc_id = ?", (doc_id,))
    # Pipeline-generated review items are re-derived on every ingest;
    # leaving them behind would present stale queue entries for a
    # document whose molecule rows no longer exist.
    conn.execute("DELETE FROM review_items WHERE doc_id = ?", (doc_id,))

    if not candidates:
        return 0
    orphan_ids: list[str] = []
    for start in range(0, len(candidates), 500):
        chunk = candidates[start : start + 500]
        placeholders = ",".join("?" for _ in chunk)
        orphan_rows = conn.execute(
            f"""
            SELECT m.mol_id
            FROM molecules m
            WHERE m.mol_id IN ({placeholders})
              AND NOT EXISTS (
                SELECT 1 FROM molecule_detections d WHERE d.mol_id = m.mol_id
              )
              AND (
                m.source_doc IS NULL
                OR m.source_doc = ?
                OR NOT EXISTS (
                  SELECT 1 FROM documents doc WHERE doc.doc_id = m.source_doc
                )
              )
            """,
            [*chunk, doc_id],
        ).fetchall()
        orphan_ids.extend(row[0] for row in orphan_rows)
    return delete_molecule_records(conn, orphan_ids)
