"""Persist table-cell OCR provenance and queue low-confidence cells.

The table's readable Markdown stays on ``source_evidence``. This module writes
the per-cell ``table_cell_ocr`` rows beside it and files one review item for
each cell the independent OCR read below the confidence floor. Queue ids are
derived from the evidence location plus grid position, so a re-run upserts the
same item and a decided item keeps its status.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

from mbforge.domain.evidence import SourceEvidence
from mbforge.foundation.ids import stable_id
from mbforge.foundation.inference.table_opencv import CELL_CONFIDENCE_FLOOR
from mbforge.service.pipeline.extract.text import ExtractedDocument

TABLE_CELL_REVIEW_KIND = "table_cell_ocr"
_LOW_CONFIDENCE_REASON = "table_cell_low_confidence"
#: The same floor the table reader uses to fall back to line OCR.
_LOW_CONFIDENCE = CELL_CONFIDENCE_FLOOR


def table_cell_rows(extracted: ExtractedDocument, doc_id: str) -> list[dict[str, Any]]:
    """Flatten the extracted pages' table cells into persisted row records."""
    rows: list[dict[str, Any]] = []
    for page in extracted.pages:
        for region in page.regions:
            cells = region.get("table_cells")
            if not cells:
                continue
            bbox = tuple(float(value) for value in region.get("bbox") or ())
            if len(bbox) != 4:
                continue
            evidence_id = SourceEvidence.create(
                doc_id=doc_id,
                page=page.page_num,
                bbox=bbox,
                kind=str(region.get("kind") or "tab"),
            ).evidence_id
            for cell in cells:
                text = str(cell.get("text") or "")
                rows.append(
                    {
                        "evidence_id": evidence_id,
                        "page": page.page_num,
                        "row": int(cell.get("row") or 0),
                        "column": int(cell.get("column") or 0),
                        "text": text,
                        "confidence": float(cell.get("confidence") or 0.0),
                        "source": str(cell.get("source") or ""),
                        "bbox": bbox,
                    }
                )
    return rows


def queue_low_confidence_cells(
    review: Any,
    doc_id: str,
    rows: Sequence[dict[str, Any]],
) -> int:
    """File one review item for each independently read cell below the floor.

    A line-OCR fallback carries no recognizer score in this path, so it is not
    queued; only an actual cell read can be called low confidence.
    """
    queued = 0
    for row in rows:
        if row.get("source") != "cell":
            continue
        text = str(row.get("text") or "")
        confidence = row.get("confidence")
        if not text or confidence is None or float(confidence) >= _LOW_CONFIDENCE:
            continue
        evidence_id = str(row["evidence_id"])
        item_id = stable_id(
            "table-cell-ocr",
            doc_id,
            evidence_id,
            str(row["row"]),
            str(row["column"]),
        )
        review.insert_review_item(
            item_id=item_id,
            kind=TABLE_CELL_REVIEW_KIND,
            doc_id=doc_id,
            page=int(row["page"]),
            bbox=tuple(float(value) for value in row["bbox"]),
            name=text[:200],
            confidence=float(confidence),
            reasons=[_LOW_CONFIDENCE_REASON],
            context_text=text[:500],
            payload={
                "doc_id": doc_id,
                "evidence_id": evidence_id,
                "row": int(row["row"]),
                "column": int(row["column"]),
                "text": text,
                "confidence": float(confidence),
                "source": str(row.get("source") or ""),
            },
        )
        queued += 1
    return queued


def persist_table_cells(
    repositories: Any,
    extracted: ExtractedDocument,
    doc_id: str,
) -> tuple[int, int]:
    """Persist cell provenance and queue low-confidence cells.

    Returns ``(persisted_cells, queued_review_items)``.
    """
    rows = table_cell_rows(extracted, doc_id)
    count = repositories.evidence.persist_table_cells(doc_id, rows)
    queued = queue_low_confidence_cells(repositories.review, doc_id, rows)
    return count, queued


__all__ = [
    "TABLE_CELL_REVIEW_KIND",
    "persist_table_cells",
    "queue_low_confidence_cells",
    "table_cell_rows",
]
