"""Persisted per-cell OCR provenance and its review queue.

Function under test: ``db.table_cell_ocr`` plus the Extract persistence bridge.
A table's Markdown remains on ``source_evidence``; the cell rows keep the
independent read and confidence behind it, and a low-confidence cell queues one
stable review item without reopening a decision a human already made.
"""

from __future__ import annotations

import pytest

from mbforge.db.table_cell_ocr import list_table_cells, persist_table_cells
from mbforge.service.pipeline.extract.text import ExtractedDocument, PageContent
from mbforge.service.pipeline.persist.table_cells import (
    TABLE_CELL_REVIEW_KIND,
    table_cell_rows,
)
from mbforge.service.pipeline.persist.table_cells import (
    persist_table_cells as persist_extracted_table_cells,
)
from mbforge.service.ports import get_repositories

_DOC = "table-cell-doc"


def _extracted() -> ExtractedDocument:
    return ExtractedDocument(
        raw_text="| Compound | pIC50 |",
        page_count=1,
        parser="layout",
        pages=[
            PageContent(
                page_num=1,
                text="| Compound | pIC50 |",
                regions=[
                    {
                        "region_id": "t0",
                        "kind": "tab",
                        "type": "table",
                        "bbox": [10.0, 10.0, 100.0, 60.0],
                        "table_cells": [
                            {
                                "row": 0,
                                "column": 0,
                                "text": "4.2",
                                "confidence": 0.42,
                                "source": "cell",
                            },
                            {
                                "row": 1,
                                "column": 1,
                                "text": "12.5",
                                "confidence": 0.97,
                                "source": "cell",
                            },
                            {
                                "row": 2,
                                "column": 1,
                                "text": "",
                                "confidence": 0.0,
                                "source": "empty",
                            },
                        ],
                    }
                ],
            )
        ],
    )


def test_table_cell_rows_are_replaced_and_low_confidence_cells_are_queued(
    tmp_path,
) -> None:
    rows = table_cell_rows(_extracted(), _DOC)
    assert len(rows) == 3
    evidence_id = rows[0]["evidence_id"]
    assert persist_table_cells(tmp_path, _DOC, rows) == 3

    stored = list_table_cells(tmp_path, _DOC)
    assert [cell["text"] for cell in stored] == ["4.2", "12.5", ""]
    assert stored[0]["confidence"] == 0.42
    assert stored[0]["evidence_id"] == evidence_id

    repositories = get_repositories(tmp_path)
    count, queued = persist_extracted_table_cells(repositories, _extracted(), _DOC)
    assert count == 3
    assert queued == 1

    items, total = repositories.review.list_queue(kind=TABLE_CELL_REVIEW_KIND)
    assert total == 1
    item = items[0]
    assert item["kind"] == TABLE_CELL_REVIEW_KIND
    assert item["confidence"] == pytest.approx(0.42)
    assert item["page"] == 1
    assert item["payload"]["evidence_id"] == evidence_id
    assert item["payload"]["row"] == 0
    assert item["payload"]["column"] == 0

    # Re-persisting the same extraction upserts the same item rather than
    # creating a second question for the same cell.
    _count, queued_again = persist_extracted_table_cells(
        repositories, _extracted(), _DOC
    )
    assert queued_again == 1
    items_again, total_again = repositories.review.list_queue(
        kind=TABLE_CELL_REVIEW_KIND
    )
    assert total_again == 1
    assert items_again[0]["id"] == item["id"]
