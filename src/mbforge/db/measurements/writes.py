"""Measurement writes: insert, replace and delete one document's rows."""

from __future__ import annotations

import json
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from mbforge.contracts.measurement import MeasurementAttribution, MeasurementRecord
from mbforge.db.sqlite.database import DatabaseManager

from .common import _JSON_COLUMNS, _MEASUREMENT_COLUMNS


def insert_measurements_in_transaction(
    conn: Any, records: Sequence[MeasurementRecord]
) -> int:
    """Insert *records* on *conn*; the caller owns the transaction.

    ``measurement_id`` is deterministic (doc + page + metric + raw value + row
    label), so ``INSERT OR REPLACE`` makes a re-run idempotent, not additive.
    """
    columns = ", ".join(_MEASUREMENT_COLUMNS)
    placeholders = ", ".join("?" for _ in _MEASUREMENT_COLUMNS)
    written = 0
    for record in records:
        payload = record.model_dump()
        values: list[Any] = []
        for column in _MEASUREMENT_COLUMNS:
            value = payload.get(column)
            if column in _JSON_COLUMNS:
                value = json.dumps(value, ensure_ascii=False)
            values.append(value)
        conn.execute(
            f"INSERT OR REPLACE INTO measurements ({columns}) VALUES ({placeholders})",
            values,
        )
        written += 1
    return written


def insert_attributions_in_transaction(
    conn: Any, attributions: Sequence[MeasurementAttribution]
) -> int:
    """Insert *attributions* on *conn*; the caller owns the transaction."""
    written = 0
    for attribution in attributions:
        payload = attribution.model_dump()
        conn.execute(
            """
            INSERT OR REPLACE INTO measurement_attribution
                (attribution_id, measurement_id, mol_id, doc_id, method,
                 confidence, evidence_id, review_status)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                payload["attribution_id"],
                payload["measurement_id"],
                payload["mol_id"],
                payload["doc_id"],
                payload["method"],
                payload["confidence"],
                payload["evidence_id"],
                payload["review_status"],
            ),
        )
        written += 1
    return written


def kept_adjudications(
    conn: Any, doc_id: str, measured_ids: set[str]
) -> list[MeasurementAttribution]:
    """The human and agent links a re-run must not throw away.

    A re-extraction replaces a document's readings. The readings' ids are
    stable, but deleting the rows takes their attributions with them, so an
    adjudication someone made by hand — or the agent made from the page —
    vanished on the next re-run (measured on CN119504738A, whose two
    agent-decided links disappeared when Extract was replayed). A rule link is
    recomputed every run; a human or agent link is not.

    This runs in the same transaction as the delete and re-insert, so the links
    never leave ``measurement_attribution`` and no second table has to park
    them. The caller passes the ids the new run minted: a link whose reading
    did not come back is dropped, because it would reference nothing.
    """
    rows = conn.execute(
        "SELECT attribution_id, measurement_id, mol_id, doc_id, method, "
        "confidence, evidence_id, review_status FROM measurement_attribution "
        "WHERE doc_id = ? AND method IN ('human', 'agent')",
        (doc_id,),
    ).fetchall()
    kept: dict[str, MeasurementAttribution] = {}
    for row in rows:
        if row["measurement_id"] not in measured_ids:
            # The reading itself is gone: the link would reference nothing.
            continue
        kept.setdefault(row["attribution_id"], MeasurementAttribution(**dict(row)))
    return list(kept.values())


def replace_document_measurements(
    library_root: str | Path,
    doc_id: str,
    records: Sequence[MeasurementRecord],
    attributions: Sequence[MeasurementAttribution] = (),
) -> int:
    """Replace one document's readings and attributions in one transaction.

    Human and agent adjudications survive the replace whenever their reading
    still exists: only the rule links are recomputed.
    """
    db = DatabaseManager.get(str(library_root))
    db.initialize()
    with db.connection() as conn:
        kept = kept_adjudications(
            conn, doc_id, {record.measurement_id for record in records}
        )
        delete_document_measurements(conn, doc_id)
        write = insert_measurements_in_transaction(conn, records)
        insert_attributions_in_transaction(conn, [*kept, *attributions])
    return write


def delete_document_measurements(conn: Any, doc_id: str) -> None:
    """Delete one document's readings and attributions on *conn*."""
    conn.execute("DELETE FROM measurement_attribution WHERE doc_id = ?", (doc_id,))
    conn.execute("DELETE FROM measurements WHERE doc_id = ?", (doc_id,))
