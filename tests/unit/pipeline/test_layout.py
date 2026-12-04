"""Focused tests for the layout primitives (merge / reading order / text join)."""

from __future__ import annotations

from mbforge.foundation.inference.ocr.page_text import join_lines
from mbforge.service.pipeline.layout.merge import merge
from mbforge.service.pipeline.layout.reading_order import sort_boxes

_PAGE_HEIGHT_PT = 100.0
_PX_PER_PT = 2.0


def _region(
    region_id: str,
    label: str,
    region_type: str,
    bbox_px: tuple[float, float, float, float],
    score: float = 0.9,
) -> dict:
    return {
        "region_id": region_id,
        "doc_id": "doc",
        "page": 1,
        "kind": label,
        "label": label,
        "type": region_type,
        "score": score,
        "source": "layout_hiro",
        "reading_order": 0,
        "bbox_px": [float(value) for value in bbox_px],
        "bbox_pdf": [0.0, 0.0, 0.0, 0.0],
    }


def _molecule(
    region_id: str,
    bbox_px: tuple[float, float, float, float],
    score: float = 0.9,
) -> dict:
    return {
        "region_id": region_id,
        "doc_id": "doc",
        "page": 1,
        "kind": "molecule",
        "label": "molecule",
        "type": "molecule",
        "score": score,
        "source": "molecule_det",
        "reading_order": 0,
        "bbox_px": [float(value) for value in bbox_px],
        "bbox_pdf": [0.0, 0.0, 0.0, 0.0],
    }


def test_merge_applies_the_detection_rules() -> None:
    """R1/R5 rule the text boxes; R3/R4 rule the figure/molecule boxes."""
    # R1: same-label duplicate boxes collapse to the stronger detection.
    regions, stats = merge(
        [
            _region("a", "text", "text", (0, 0, 100, 20), score=0.80),
            _region("b", "text", "text", (0, 0, 100, 20), score=0.95),
        ],
        page_height_pt=_PAGE_HEIGHT_PT,
        px_per_pt=_PX_PER_PT,
    )
    assert [region["score"] for region in regions] == [0.95]
    assert stats["r1_dup_removed"] == 1

    # R5: overlapping text boxes merge, so one line is read once, not twice.
    regions, stats = merge(
        [
            _region("a", "text", "text", (0, 0, 100, 20)),
            _region("b", "cap", "text", (90, 5, 200, 25)),
        ],
        page_height_pt=_PAGE_HEIGHT_PT,
        px_per_pt=_PX_PER_PT,
    )
    assert len(regions) == 1
    assert regions[0]["bbox_px"] == [0.0, 0.0, 200.0, 25.0]
    assert stats["r5_text_merged"] == 1

    # R3: a figure region covering one molecule becomes that molecule.
    regions, stats = merge(
        [_region("a", "chem", "image", (10, 10, 110, 110))],
        [_molecule("m", (10, 10, 110, 110))],
        page_height_pt=_PAGE_HEIGHT_PT,
        px_per_pt=_PX_PER_PT,
    )
    assert len(regions) == 1
    assert regions[0]["type"] == "molecule"
    assert regions[0]["kind"] == "molecule"
    assert stats["r3_yielded"] == 1

    # R4: a figure holding several molecules stays one region, not one molecule.
    regions, stats = merge(
        [_region("a", "chem", "image", (0, 0, 100, 100))],
        [_molecule("m0", (5, 5, 45, 45)), _molecule("m1", (55, 55, 95, 95))],
        page_height_pt=_PAGE_HEIGHT_PT,
        px_per_pt=_PX_PER_PT,
    )
    assert len(regions) == 1
    assert regions[0]["type"] == "image"
    assert [child["kind"] for child in regions[0]["children"]] == [
        "molecule",
        "molecule",
    ]
    assert stats["r4_containers"] == 1
    assert stats["r4_children"] == 2


def test_reading_order_reads_columns_before_raster_order() -> None:
    """A two-column page reads down the left column, then the right."""
    left_top = [0.05, 0.05, 0.30, 0.15]
    right_top = [0.45, 0.06, 0.70, 0.16]
    left_bottom = [0.05, 0.20, 0.30, 0.40]
    right_bottom = [0.45, 0.21, 0.70, 0.41]

    ordered = sort_boxes([left_top, right_top, left_bottom, right_bottom])

    assert ordered == [left_top, left_bottom, right_top, right_bottom]


def test_join_lines_does_not_glue_latin_words_across_lines() -> None:
    """A Latin line break becomes a space; a CJK one does not."""
    assert join_lines(["redness,", "swelling"]) == "redness, swelling"
    assert join_lines(["化合", "物"]) == "化合物"


def test_split_table_is_rejoined_and_reaches_its_last_printed_rows() -> None:
    """R6: one printed table cut into stacked regions is one table again.

    The detector closed a region between two printed rows and opened the next one
    below, so the rows in the gap belonged to no region and were never read
    (US20250289792A1 p71: 89-90 and 131-138 lost). A table in another column, or
    one separated by a whole block, must stay separate.
    """
    regions, stats = merge(
        [
            _region("t1", "table", "table", (0, 10, 100, 60)),
            _region("t2", "table", "table", (0, 70, 100, 120)),
            _region("p1", "text", "text", (0, 130, 100, 150)),
            _region("t3", "table", "table", (110, 200, 200, 240)),
        ],
        page_height_pt=_PAGE_HEIGHT_PT,
        px_per_pt=_PX_PER_PT,
    )

    tables = [region for region in regions if region["type"] == "table"]
    assert len(tables) == 2
    joined = min(tables, key=lambda region: float(region["bbox_px"][1]))
    # Joined across the gap, then reaching the text block that follows it.
    assert joined["bbox_px"] == [0.0, 10.0, 100.0, 130.0]
    assert stats["r6_tables_joined"] == 1
    assert stats["r6_tables_extended"] == 1


def test_page_strip_is_not_joined_into_the_table_below_it() -> None:
    """R6: a band the detector also calls a table is not part of the real table.

    A header strip sits directly above a table with no gap, so a gap-only test
    merges it and the table's top edge jumps to the page margin — the crop then
    holds the running head and the title, and the recognizer loses the first
    printed rows. Two halves of one table are of the same order of size.
    """
    regions, stats = merge(
        [
            _region("strip", "table", "table", (0, 0, 200, 40)),
            _region("body", "table", "table", (0, 40, 200, 400)),
        ],
        page_height_pt=_PAGE_HEIGHT_PT,
        px_per_pt=_PX_PER_PT,
    )

    tables = [region for region in regions if region["type"] == "table"]
    assert len(tables) == 2
    assert min(float(region["bbox_px"][1]) for region in tables) == 0.0
    assert max(float(region["bbox_px"][1]) for region in tables) == 40.0
    assert stats["r6_tables_joined"] == 0


def test_column_chain_survives_an_interleaved_table_from_the_next_column() -> None:
    """R6: a table in the next column must not break the chain in this one.

    A page prints tables side by side, so the table that ends just above another
    is not necessarily the one added last. Comparing only against the previous
    entry left the left column's two halves of one printed table separate
    (US20250289792A1 p71: 78-120 and 121-138).
    """
    regions, stats = merge(
        [
            _region("a", "table", "table", (0, 10, 100, 110)),
            _region("b", "table", "table", (110, 20, 200, 120)),
            _region("c", "table", "table", (0, 170, 100, 270)),
        ],
        page_height_pt=_PAGE_HEIGHT_PT,
        px_per_pt=_PX_PER_PT,
    )

    tables = [region for region in regions if region["type"] == "table"]
    assert len(tables) == 2
    left = min(tables, key=lambda region: float(region["bbox_px"][0]))
    assert left["bbox_px"][:2] == [0.0, 10.0]
    assert left["bbox_px"][3] == 270.0
    assert stats["r6_tables_joined"] == 1
