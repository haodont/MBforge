"""A caption naming several designations is a declared limitation, not a backlog item.

Marks: ``mbforge.db.measurements.captions.group_caption_designations`` and
``mbforge.service.use_cases.documents.activity_queries._unattributed_reason``.
"""

from __future__ import annotations

from pathlib import Path

from mbforge.db.measurements.captions import group_caption_designations
from mbforge.db.source_evidence import persist_source_evidence
from mbforge.db.sqlite.database import DatabaseManager
from mbforge.domain.evidence import SourceEvidence
from mbforge.service.use_cases.documents.activity_queries import _unattributed_reason


def _evidence(doc_id: str, text: str, page: int) -> SourceEvidence:
    return SourceEvidence(
        evidence_id=f"ev-{page}-{abs(hash(text)) % 99999}",
        doc_id=doc_id,
        page=page,
        kind="figno",
        raw_text=text,
        bbox=(10.0, 20.0, 30.0, 40.0),
    )


def test_a_caption_that_names_a_stereoisomer_family_is_its_own_reason(
    tmp_path: Path,
) -> None:
    """CN120943813A prints ``1-P2 or 1-P1 or 1-P3 or 1-P4`` under four drawings.

    The document drew all four stereoisomers, but one caption names the set, so no
    structure is printed *for* one designation. Reporting that as ``label_not_read``
    would hide a declared limitation behind recoverable extraction work.
    """
    DatabaseManager.get(str(tmp_path)).initialize()
    persist_source_evidence(
        str(tmp_path),
        [
            _evidence("doc-1", "1-P2 or 1-P1 or 1-P3 or 1-P4", 50),
            _evidence("doc-1", "I-233-A、I-233-B、I-233-C、I-233-D中的一个或两个", 162),
            _evidence("doc-1", "I-2", 195),
        ],
    )

    grouped = group_caption_designations(str(tmp_path), "doc-1")

    assert {"1-P1", "1-P2", "1-P3", "1-P4"} <= grouped
    assert {"I-233-A", "I-233-B", "I-233-C", "I-233-D"} <= grouped
    # A designation printed on its own is not part of a group caption.
    assert "I-2" not in grouped

    assert (
        _unattributed_reason("1-P2", set(), {50: 3}, 40, grouped)
        == "designation_group_caption"
    )
    # A structure that carries the designation is still the stronger statement.
    assert (
        _unattributed_reason("1-P2", {"1-P2"}, {50: 3}, 40, grouped)
        == "structure_detected_unmatched"
    )
    assert _unattributed_reason("I-2", set(), {50: 3}, 40, grouped) == "label_not_read"


def test_prose_joining_two_words_is_not_a_group_caption(tmp_path: Path) -> None:
    """``for ZINC16991592`` and ``1 or 2 heteroatoms`` are not captions.

    Measured on US20240366606A1, whose only reading was reported as
    ``designation_group_caption`` because the prose ``analysis for
    ZINC16991592`` matched the caption pattern on the ``or`` inside ``for``.
    That hid a recoverable reason behind a declared limitation, and the same
    pattern fires on counts (``the ring has 1 or 2 heteroatoms``).
    """
    DatabaseManager.get(str(tmp_path)).initialize()
    persist_source_evidence(
        str(tmp_path),
        [
            _evidence(
                "doc-2",
                "Structure activity relationship analysis for ZINC16991592 and "
                "modelling of C9 in the active site",
                62,
            ),
            _evidence("doc-2", "(37) the R cyclic group has 1 or 2 heteroatoms", 10),
        ],
    )

    grouped = group_caption_designations(str(tmp_path), "doc-2")

    assert grouped == set()


def test_reading_on_a_page_without_unlabelled_structure_is_not_label_not_read() -> None:
    """A number-only potency table is not "the label was not read".

    US20250289792A1 p71 prints three potency tables and no compound drawing of
    its own; the structures that own those numbers are drawn on earlier pages.
    A document-wide unlabelled count is >0 (198 structures), so every uncovered
    reading claimed ``label_not_read`` — a recoverable-sounding reason for a page
    that has nothing to read. The count is per page: recoverable only where the
    page that prints the reading really does carry an unlabelled structure.
    """
    page_labels = {70: 0, 71: 4}

    # The reading's own page carries unlabelled structures: still recoverable.
    assert (
        _unattributed_reason("145", set(), page_labels, 40, set(), 71)
        == "label_not_read"
    )
    # The reading's page carries none: the structure is elsewhere or not drawn.
    assert (
        _unattributed_reason("6", set(), page_labels, 40, set(), 70)
        == "structure_not_on_reading_page"
    )
    # Without a page the answer stays document-wide, so old callers keep meaning.
    assert _unattributed_reason("6", set(), page_labels, 40, set()) == "label_not_read"
