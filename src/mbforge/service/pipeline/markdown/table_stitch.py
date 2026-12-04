"""Logical stitching of consecutive page table fragments.

The SQL evidence rows stay page-local; this module only builds the Markdown
view. A table split by a page break is emitted once, on its first fragment's
page, with every fragment's evidence id retained on the rendered block.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass

from mbforge.domain.evidence import SourceEvidence
from mbforge.domain.evidence_kind import TABLE, category_of
from mbforge.service.pipeline.activity.logical_tables import (
    TableFragment,
    group_fragments,
)
from mbforge.service.pipeline.artifacts.evidence_models import PageFrame

_TABLE_SEPARATOR = re.compile(r"^\s*\|(?:\s*:?-+:?\s*\|)+\s*$")
_HEADER_WORDS = (
    "example",
    "compound",
    "structure",
    "analytical",
    "method",
    "number",
    "ic50",
    "ec50",
    "ki",
    "kd",
    "pka",
    "ip-1",
    "mrgprx",
    "分子",
    "化合物",
    "结构",
    "实施例",
)


@dataclass(frozen=True)
class StitchedTable:
    """One logical table rendered from two or more page fragments."""

    evidence_ids: tuple[str, ...]
    first_evidence_id: str
    markdown: str


def _lines(markdown: str) -> list[str]:
    return [line for line in str(markdown).splitlines() if line.strip()]


def _column_count(markdown: str) -> int | None:
    lines = _lines(markdown)
    if not lines or not lines[0].lstrip().startswith("|"):
        return None
    return max(0, lines[0].count("|") - 1)


def _cells(line: str) -> list[str]:
    return [cell.strip() for cell in line.strip().strip("|").split("|")]


def _title_row(cells: Sequence[str]) -> bool:
    filled = [cell for cell in cells if cell]
    if not filled:
        return False
    if len(set(filled)) == 1 and len(filled[0]) > 20:
        return True
    first = filled[0].lower()
    return first.startswith(("results for", "the following", "table "))


def _header_row(cells: Sequence[str]) -> bool:
    filled = [cell for cell in cells if cell]
    if len(filled) < 2 or _title_row(filled):
        return False
    if any(len(cell) > 60 for cell in filled):
        return False
    return any(word in cell.lower() for cell in filled for word in _HEADER_WORDS)


def _table_parts(markdown: str) -> tuple[list[list[str]], list[list[str]]]:
    """Split a fragment into detected header rows and data rows.

    A continuation often prints a title row above a repeated column header;
    both are skipped. When a fragment has no detectable header the caller keeps
    every row as data, which is what preserves a continuation's first data row.
    """
    rows = [
        _cells(line)
        for line in _lines(markdown)
        if not _TABLE_SEPARATOR.match(line) and line.lstrip().startswith("|")
    ]
    index = 0
    while index < len(rows) and _title_row(rows[index]):
        index += 1
    header: list[list[str]] = []
    while index < len(rows) and _header_row(rows[index]) and len(header) < 3:
        header.append(rows[index])
        index += 1
    return header, rows[index:]


def _combine_header(rows: Sequence[Sequence[str]]) -> list[str]:
    width = max((len(row) for row in rows), default=0)
    merged: list[str] = []
    for column in range(width):
        parts: list[str] = []
        for row in rows:
            value = row[column].strip() if column < len(row) else ""
            if value and value not in parts:
                parts.append(value)
        merged.append(" ".join(parts))
    return merged


def _format_row(cells: Sequence[str]) -> str:
    return "| " + " | ".join(cells) + " |"


def _has_header(markdown: str) -> bool:
    # Grouping only needs the page-local first-row signal; the stitched view
    # re-reads header rows itself so a title above a repeated header does not
    # change whether fragments join.
    lines = _lines(markdown)
    if not lines:
        return False
    cells = [cell.strip() for cell in lines[0].strip().strip("|").split("|")]
    filled = [cell for cell in cells if cell]
    if len(filled) < 2 or any(len(cell) > 60 for cell in filled):
        return False
    first = filled[0].lower()
    if first.startswith(("results for", "the following")):
        return False
    return any(word in cell.lower() for cell in filled for word in _HEADER_WORDS)


def _fragments(
    evidence: Sequence[SourceEvidence], page_frames: Sequence[PageFrame]
) -> list[tuple[TableFragment, str]]:
    frames = {frame.page: frame for frame in page_frames}
    by_page: dict[int, list[SourceEvidence]] = {}
    for item in evidence:
        if category_of(item.kind) == TABLE and item.raw_text.strip():
            by_page.setdefault(item.page, []).append(item)
    result: list[tuple[TableFragment, str, SourceEvidence]] = []
    for page, items in by_page.items():
        frame = frames.get(page)
        if frame is None:
            continue
        ordered = sorted(items, key=lambda item: (item.reading_order, item.bbox[1]))
        for table_index, item in enumerate(ordered):
            markdown = item.raw_text
            fragment = TableFragment(
                source=item.doc_id,
                page=page,
                table=table_index,
                bbox=tuple(float(value) for value in item.bbox),
                page_width=frame.width,
                page_height=frame.height,
                has_header=_has_header(markdown),
                column_count=_column_count(markdown),
            )
            result.append((fragment, markdown, item))
    return result


def _stitch(markdowns: Sequence[str]) -> str:
    header, body = _table_parts(markdowns[0])
    if not header:
        if not body:
            return markdowns[0]
        header, body = [body[0]], body[1:]
    header_cells = _combine_header(header)
    lines = [
        _format_row(header_cells),
        "| " + " | ".join("---" for _ in header_cells) + " |",
    ]
    lines.extend(_format_row(row) for row in body)
    for markdown in markdowns[1:]:
        _ignored_header, continuation = _table_parts(markdown)
        lines.extend(_format_row(row) for row in continuation)
    return "\n".join(lines)


def stitched_tables(
    evidence: Sequence[SourceEvidence],
    page_frames: Sequence[PageFrame] | None,
) -> list[StitchedTable]:
    """Return logical tables that span more than one page fragment."""
    if not page_frames:
        return []
    chunks = _fragments(evidence, page_frames)
    if len(chunks) < 2:
        return []
    markdown_by_fragment = {fragment: markdown for fragment, markdown, _item in chunks}
    evidence_by_fragment = {
        fragment: item.evidence_id for fragment, _markdown, item in chunks
    }
    groups = group_fragments(
        [fragment for fragment, _markdown, _item in chunks],
        top_margin=0.82,
    )
    result: list[StitchedTable] = []
    for group in groups:
        if len(group.fragments) < 2:
            continue
        pages = [fragment.page for fragment in group.fragments]
        if pages != sorted(set(pages)) or pages != list(
            range(pages[0], pages[0] + len(pages))
        ):
            continue
        markdowns = [markdown_by_fragment[fragment] for fragment in group.fragments]
        evidence_ids = tuple(
            evidence_by_fragment[fragment] for fragment in group.fragments
        )
        result.append(
            StitchedTable(
                evidence_ids=evidence_ids,
                first_evidence_id=evidence_ids[0],
                markdown=_stitch(markdowns),
            )
        )
    return result


__all__ = ["StitchedTable", "stitched_tables"]
