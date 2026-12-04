"""Accepted reading -> structure attribution writes."""

from __future__ import annotations

from pathlib import Path

from mbforge.db.sqlite.database import DatabaseManager
from mbforge.foundation.ids import stable_id


def bind_attribution(
    library_root: str | Path,
    *,
    measurement_id: str,
    mol_id: str,
    doc_id: str,
    evidence_id: str = "",
    method: str = "human",
    confidence: float | None = None,
) -> str:
    """Record one accepted reading -> structure link and return its id.

    This is the accepted-decision path: a review item names the reading and the
    chosen structure, and the attribution row is written here with the method
    that produced it, so a human link is never indistinguishable from a rule
    link. ``method="agent"`` is the agent's own adjudication, written through
    the ``assign_attributions`` capability.
    """
    db = DatabaseManager.get(str(library_root))
    db.initialize()
    attribution_id = stable_id("attr", measurement_id, mol_id, method)
    with db.connection() as conn:
        conn.execute(
            "INSERT OR REPLACE INTO measurement_attribution "
            "(attribution_id, measurement_id, mol_id, doc_id, method, "
            " confidence, evidence_id, review_status) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, 'accepted')",
            (
                attribution_id,
                measurement_id,
                mol_id,
                doc_id,
                method,
                confidence,
                evidence_id or None,
            ),
        )
        conn.execute(
            "UPDATE measurements SET review_status = 'accepted' "
            "WHERE measurement_id = ?",
            (measurement_id,),
        )
    return attribution_id


#: A caption that names several designations at once. CN patents write a
#: stereoisomer family as ``1-P1 or 1-P2 or 1-P3 or 1-P4`` and a fractionated
#: example as ``I-233-A、I-233-B、I-233-C、I-233-D 中的一个或两个``; either way one
#: printed block names a set, and MBForge has no representation for a set.
#:
#: The Latin separator must stand as its own word: with a bare ``or`` the three
#: letters inside ``priority`` or ``for`` read as a separator, so ``for
#: ZINC16991592`` became the two-member caption ``f`` + ``ZINC16991592``.
