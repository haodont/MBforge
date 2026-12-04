"""OpenCV table recognition backend.

A table with drawn rules is read from its grid: Canny + Hough recover the
horizontal and vertical rules, every cell crop is OCRed independently, and
molecule drawings are blanked before OCR. A borderless table has no rule grid,
so its rows are reconstructed from OCR line geometry
(``ocr.table_rows.rebuild_rows``) and its columns from text and molecule-box
centres; its cells are then re-read independently. Each cell keeps the OCR
confidence and says whether its text came from the cell read, the whole-crop
line OCR, a molecule token, or is empty. Wrapped OCR lines that continue one
printed row are folded together, and a crop with two side-by-side panels is
split before each panel is parsed.

Cell text and line detection go through :mod:`table_ocr`, whose readers are
installed by the inference composition root, so table OCR stays counted and
serialized. Structure drawings are never painted with ``[MOL:n]`` pixels; the
token is written into the owning cell's text.

Detection is best-effort: a missing OpenCV install, malformed crop or failed
OCR returns an empty table and never raises.
"""

from __future__ import annotations

import bisect
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from itertools import pairwise
from typing import Any

import numpy as np

from mbforge.foundation.inference import drawings, table_ocr
from mbforge.foundation.logger import get_logger

logger = get_logger(__name__)

#: A rule is only accepted when it spans this fraction of the table crop.
_MIN_HORIZONTAL_SPAN = 0.88
_MIN_VERTICAL_SPAN = 0.85
_MIN_HORIZONTAL_COVERAGE = 0.50
_MIN_VERTICAL_COVERAGE = 0.50
_RULE_TOLERANCE_FRACTION = 0.007
_RULE_INSET_PX = 2
#: Bound independent cell OCR on very large/merged tables.
_MAX_CELL_READS = 200
#: Below this score, a cell read is retained but marked uncertain.
CELL_CONFIDENCE_FLOOR = 0.6


@dataclass(frozen=True)
class TableCellRead:
    """One table cell's chosen text and the confidence behind it."""

    row: int
    column: int
    text: str
    confidence: float
    source: str


@dataclass(frozen=True)
class TableRecognition:
    """A table's HTML plus its cell-level OCR provenance."""

    html: str
    cells: tuple[TableCellRead, ...] = ()


@dataclass(frozen=True)
class TableGrid:
    """Drawn horizontal rules and full-height vertical rules, in crop pixels."""

    rows: tuple[float, ...]
    verticals: tuple[float, ...]

    @property
    def usable(self) -> bool:
        """Whether the rule grid is regular enough to start from.

        A single horizontal rule cannot make a table row. At least one vertical
        rule keeps borderless prose blocks out of this path; tables whose
        columns are only visible in text or drawings use the borderless reader.
        """
        return len(self.rows) >= 2 and len(self.verticals) >= 1


def _cluster(
    segments: Sequence[tuple[float, float, float]], tolerance: float
) -> list[tuple[float, float, float]]:
    """Group ``(start, end, position)`` segments into position/coverage/span."""
    ordered = sorted(segments, key=lambda item: item[2])
    groups: list[list[tuple[float, float, float]]] = []
    for segment in ordered:
        if not groups or segment[2] - groups[-1][-1][2] > tolerance:
            groups.append([segment])
        else:
            groups[-1].append(segment)

    result: list[tuple[float, float, float]] = []
    for group in groups:
        length = sum(max(0.0, end - start) for start, end, _ in group)
        position = sum(pos * max(0.0, end - start) for start, end, pos in group) / max(
            length, 1.0
        )
        intervals = sorted((start, end) for start, end, _ in group)
        covered = 0.0
        cursor: float | None = None
        for start, end in intervals:
            if cursor is None or start > cursor:
                covered += end - start
                cursor = end
            elif end > cursor:
                covered += end - cursor
                cursor = end
        result.append(
            (
                position,
                covered,
                max(end for _start, end, _ in group)
                - min(start for start, _end, _ in group),
            )
        )
    return result


def _merge_close(positions: list[float], minimum_gap: float) -> list[float]:
    merged: list[float] = []
    for position in positions:
        if merged and position - merged[-1] < minimum_gap:
            merged[-1] = (merged[-1] + position) / 2
        else:
            merged.append(position)
    return merged


def detect_rules(image: np.ndarray) -> tuple[list[float], list[float]]:
    """Full-width horizontal rules and full-height vertical rules, in px."""
    try:
        import cv2
    except ImportError:
        logger.info("OpenCV unavailable; table rule detection skipped")
        return [], []
    array = np.asarray(image)
    gray = cv2.cvtColor(array, cv2.COLOR_BGR2GRAY) if array.ndim == 3 else array
    height, width = gray.shape[:2]
    if height < 8 or width < 8:
        return [], []
    edges = cv2.Canny(gray, 50, 150, apertureSize=3)
    lines = cv2.HoughLinesP(
        edges,
        1,
        np.pi / 360,
        threshold=max(20, int(min(width, height) * 0.04)),
        minLineLength=max(20, int(min(width, height) * 0.06)),
        maxLineGap=max(2, int(min(width, height) * 0.01)),
    )
    horizontal: list[tuple[float, float, float]] = []
    vertical: list[tuple[float, float, float]] = []
    if lines is not None:
        for x1, y1, x2, y2 in lines.reshape(-1, 4):
            x1, y1, x2, y2 = map(float, (x1, y1, x2, y2))
            if abs(y2 - y1) <= 2 and abs(x2 - x1) >= width * 0.12:
                horizontal.append((min(x1, x2), max(x1, x2), (y1 + y2) / 2))
            elif abs(x2 - x1) <= 2 and abs(y2 - y1) >= height * 0.08:
                vertical.append((min(y1, y2), max(y1, y2), (x1 + x2) / 2))

    tolerance = max(3.0, min(width, height) * _RULE_TOLERANCE_FRACTION)
    rows = _merge_close(
        sorted(
            pos
            for pos, coverage, span in _cluster(horizontal, tolerance)
            if coverage >= width * _MIN_HORIZONTAL_COVERAGE
            and span >= width * _MIN_HORIZONTAL_SPAN
        ),
        max(4.0, height * 0.012),
    )
    verticals = _merge_close(
        sorted(
            pos
            for pos, coverage, span in _cluster(vertical, tolerance)
            if coverage >= height * _MIN_VERTICAL_COVERAGE
            and span >= height * _MIN_VERTICAL_SPAN
        ),
        max(4.0, width * 0.012),
    )
    return rows, verticals


def detect_grid(image: np.ndarray) -> TableGrid | None:
    """Return the printed rule grid, or ``None`` for a borderless table."""
    rows, verticals = detect_rules(image)
    if len(rows) < 2:
        return None
    return TableGrid(rows=tuple(rows), verticals=tuple(verticals))


def table_content_box(
    image: np.ndarray,
) -> tuple[float, float, float, float] | None:
    """Tight crop box for a ruled table, in top-left image pixels.

    Layout detectors often extend a table region into the prose below it. Once
    that prose is in the crop, the table's vertical rules no longer span enough
    of the crop for :func:`detect_rules` to keep them, so the reader falls back
    to borderless rows and appends the prose as a table row. The horizontal
    rules still bound the table, so trim to them and look for vertical rules in
    that band. ``None`` means no horizontal rule grid was found.
    """
    array = np.asarray(image)
    if array.ndim < 2:
        return None
    height, width = array.shape[:2]
    rows, verticals = detect_rules(array)
    if len(rows) < 2 or width < 2 or height < 2:
        return None

    top = max(0.0, rows[0] - _RULE_INSET_PX)
    bottom = min(float(height), rows[-1] + _RULE_INSET_PX)
    if bottom - top < 4:
        return None

    left, right = 0.0, float(width)
    if len(verticals) < 2:
        # Re-detect in the horizontal-rule band: the rules that failed the
        # full-crop span test should span almost all of this shorter crop.
        band = array[max(0, round(rows[0])) : min(height, round(rows[-1])),]
        if band.size:
            _band_rows, verticals = detect_rules(band)
    if len(verticals) >= 2:
        left = max(0.0, min(verticals) - _RULE_INSET_PX)
        right = min(float(width), max(verticals) + _RULE_INSET_PX)
    return left, top, right, bottom


def _column_centres(
    lines: Sequence[tuple[float, float, float, float, str]],
    molecule_boxes: Sequence[Sequence[float]],
    *,
    top: float,
    bottom: float,
    width: int,
) -> list[float]:
    """Text and structure-box centres, clustered into one centre per column."""
    values = [
        (x0 + x1) / 2
        for x0, y0, x1, y1, _text in lines
        if top <= (y0 + y1) / 2 <= bottom
    ]
    values.extend(
        (float(box[0]) + float(box[2])) / 2
        for box in molecule_boxes
        if len(box) == 4 and top <= (float(box[1]) + float(box[3])) / 2 <= bottom
    )
    if not values:
        return []
    values.sort()
    tolerance = max(16.0, width * 0.04)
    groups: list[list[float]] = [[values[0]]]
    for centre in values[1:]:
        if centre - groups[-1][-1] > tolerance:
            groups.append([centre])
        else:
            groups[-1].append(centre)
    return [sum(group) / len(group) for group in groups]


def _row_index(rows: Sequence[float], y: float) -> int:
    return max(0, min(len(rows) - 2, bisect.bisect_right(rows, y) - 1))


def _grid_html(grid: Sequence[Sequence[str]]) -> str:
    parts = ["<html><body><table>"]
    for row in grid:
        parts.append("<tr>")
        for cell in row:
            parts.append("<td>")
            parts.append(str(cell))
            parts.append("</td>")
        parts.append("</tr>")
    parts.append("</table></body></html>")
    return "".join(parts)


def _molecule_tokens(
    grid: list[list[str]],
    rows: Sequence[float],
    centres: Sequence[float],
    molecule_cells: Sequence[Any],
) -> None:
    """Write each drawing's token into the cell that contains it."""
    for item in molecule_cells:
        box = item.get("bbox")
        token = str(item.get("token") or "")
        if not box or len(box) != 4 or not token:
            continue
        x0, y0, x1, y1 = (float(value) for value in box)
        row = _row_index(rows, (y0 + y1) / 2)
        column = min(
            range(len(centres)), key=lambda index: abs(centres[index] - (x0 + x1) / 2)
        )
        grid[row][column] = f"{token} {grid[row][column]}".strip()


def _merge_header_rows(grid: list[list[str]]) -> list[list[str]]:
    """Merge a group header row into the column-label row beneath it.

    A borderless assay table often prints the group name once above a row of
    subcolumn labels (``MRGPRX2`` above ``FLIPR / IP1 HTRF / β-Arrestin``).
    Markdown has one header row, so the two printed rows become one combined
    header instead of leaving the first column empty.
    """
    if len(grid) < 2:
        return grid
    first, second = grid[0], grid[1]
    if first[0].strip() or not second[0].strip() or not any(first[1:]):
        return grid
    merged = [
        " ".join(part for part in (first[index], second[index]) if part.strip()).strip()
        for index in range(min(len(first), len(second)))
    ]
    return [merged, *grid[2:]]


def _merge_row_continuations(
    rows: list[tuple[float, float, list[str]]],
) -> list[tuple[float, float, list[str]]]:
    """Fold wrapped OCR lines that belong to one printed row.

    A borderless cell often wraps onto a second OCR line while a neighbouring
    cell prints its value beside the first line. The two line groups overlap
    vertically and one group's non-empty columns are already present in the
    other; appending the continuation keeps one printed row.
    """
    merged: list[tuple[float, float, list[str]]] = []
    for y0, y1, cells in rows:
        if not merged:
            merged.append((y0, y1, list(cells)))
            continue
        previous_y0, previous_y1, previous = merged[-1]
        shorter = min(previous_y1 - previous_y0, y1 - y0)
        overlap = min(previous_y1, y1) - max(previous_y0, y0)
        previous_filled = {index for index, cell in enumerate(previous) if cell}
        current_filled = {index for index, cell in enumerate(cells) if cell}
        disjoint = previous_filled.isdisjoint(current_filled)
        subset = current_filled <= previous_filled
        if shorter > 0 and overlap / shorter >= 0.25 and (disjoint or subset):
            for index, cell in enumerate(cells):
                if cell:
                    previous[index] = f"{previous[index]} {cell}".strip()
            merged[-1] = (previous_y0, max(previous_y1, y1), previous)
            continue
        merged.append((y0, y1, list(cells)))
    return merged


def _panel_split(image: np.ndarray) -> list[tuple[int, int]] | None:
    """Split a borderless crop into two side-by-side panels, if it has one."""
    rows, verticals = detect_rules(image)
    if rows or len(verticals) < 2:
        return None
    width = image.shape[1]
    centre = width / 2
    gaps = [
        (right - left, index) for index, (left, right) in enumerate(pairwise(verticals))
    ]
    if not gaps:
        return None
    gap, index = min(
        gaps,
        key=lambda item: abs(
            (verticals[item[1]] + verticals[item[1] + 1]) / 2 - centre
        ),
    )
    if gap < max(20.0, width * 0.02):
        return None
    split = round((verticals[index] + verticals[index + 1]) / 2)
    if split < width * 0.25 or split > width * 0.75:
        return None
    return [(0, split), (split, width)]


def _panel_tables(
    image: np.ndarray, molecule_cells: Sequence[Any], split: Sequence[tuple[int, int]]
) -> str:
    """Parse each side of a two-panel crop and concatenate the HTML tables."""
    parts: list[str] = []
    for x0, x1 in split:
        sub_image = image[:, x0:x1]
        sub_cells = [
            {
                **item,
                "bbox": [
                    item["bbox"][0] - x0,
                    item["bbox"][1],
                    item["bbox"][2] - x0,
                    item["bbox"][3],
                ],
            }
            for item in molecule_cells
            if item.get("bbox")
            and len(item.get("bbox") or []) == 4
            and x0 <= (item["bbox"][0] + item["bbox"][2]) / 2 <= x1
        ]
        html = predict_table(sub_image, molecule_cells=sub_cells, _allow_panels=False)
        if html:
            parts.append(
                html.removeprefix("<html><body>").removesuffix("</body></html>")
            )
    if not parts:
        return ""
    return "<html><body>" + "".join(parts) + "</body></html>"


def _borderless_table(
    image: np.ndarray,
    lines: Sequence[tuple[float, float, float, float, str]],
    molecule_cells: Sequence[Any],
    max_cell_reads: int,
) -> TableRecognition:
    """Rebuild a borderless table from OCR line rows and text/molecule columns."""
    from mbforge.foundation.inference.ocr.table_rows import rebuild_rows

    height, width = image.shape[:2]
    boxes = [
        item.get("bbox")
        for item in molecule_cells
        if item.get("bbox") and len(item.get("bbox") or []) == 4
    ]
    centres = _column_centres(lines, boxes, top=0.0, bottom=float(height), width=width)
    if not centres:
        return TableRecognition(html="")
    rows = rebuild_rows(
        lines,
        centres,
        y_start=0.0,
        y_end=float(height),
        overlap_fraction=0.3,
    )
    if not rows:
        return TableRecognition(html="")
    rows = _merge_row_continuations(rows)
    grid = [list(cells) for _y0, _y1, cells in rows]
    if not any(cell for row in grid for cell in row):
        return TableRecognition(html="")

    bounds = [0.0]
    bounds.extend((left + right) / 2 for left, right in pairwise(centres))
    bounds.append(float(width))
    positions = [
        (row_index, column)
        for row_index in range(len(rows))
        for column in range(len(centres))
    ]
    cell_boxes = [
        [
            bounds[column] + _RULE_INSET_PX,
            rows[row_index][0] + _RULE_INSET_PX,
            bounds[column + 1] - _RULE_INSET_PX,
            rows[row_index][1] - _RULE_INSET_PX,
        ]
        for row_index, column in positions
    ]
    reads = (
        table_ocr.read_cell_reads(image, cell_boxes[:max_cell_reads])
        if cell_boxes and max_cell_reads > 0
        else {}
    )
    cells = _merge_cell_reads(grid, positions, reads)
    for item in molecule_cells:
        box = item.get("bbox")
        token = str(item.get("token") or "")
        if not box or len(box) != 4 or not token:
            continue
        x0, y0, x1, y1 = (float(value) for value in box)
        middle = (y0 + y1) / 2
        row_index = min(
            range(len(rows)),
            key=lambda index: abs(middle - (rows[index][0] + rows[index][1]) / 2),
        )
        column = min(
            range(len(centres)),
            key=lambda index: abs(centres[index] - (x0 + x1) / 2),
        )
        grid[row_index][column] = f"{token} {grid[row_index][column]}".strip()
    updated: list[TableCellRead] = []
    for index, (row_index, column) in enumerate(positions):
        cell = cells[index]
        text = grid[row_index][column]
        if text == cell.text:
            updated.append(cell)
            continue
        updated.append(
            TableCellRead(
                row=row_index,
                column=column,
                text=text,
                confidence=1.0 if not cell.text else cell.confidence,
                source="molecule" if not cell.text else cell.source,
            )
        )
    return TableRecognition(
        html=_grid_html(_merge_header_rows(grid)), cells=tuple(updated)
    )


def _choose_cell_text(
    line_text: str, read: table_ocr.CellRead | None
) -> tuple[str, float, str]:
    """Choose the independent cell read, falling back to the line OCR text."""
    if read is not None and read.text:
        if line_text and read.confidence < CELL_CONFIDENCE_FLOOR:
            return line_text, 0.0, "line"
        return read.text, read.confidence, "cell"
    if line_text:
        return line_text, 0.0, "line"
    return "", 0.0, "empty"


def _merge_cell_reads(
    grid_cells: list[list[str]],
    positions: Sequence[tuple[int, int]],
    reads: Mapping[int, table_ocr.CellRead],
) -> list[TableCellRead]:
    """Write each chosen cell read into the grid and return its provenance."""
    cells: list[TableCellRead] = []
    for index, (row_index, column) in enumerate(positions):
        chosen, confidence, source = _choose_cell_text(
            grid_cells[row_index][column], reads.get(index)
        )
        grid_cells[row_index][column] = chosen
        cells.append(
            TableCellRead(
                row=row_index,
                column=column,
                text=chosen,
                confidence=confidence,
                source=source,
            )
        )
    return cells


def _ruled_table(
    array: np.ndarray,
    lines: Sequence[tuple[float, float, float, float, str]],
    boxes: Sequence[Sequence[float]],
    target: TableGrid,
    molecule_cells: Sequence[Any],
    max_cell_reads: int,
) -> TableRecognition:
    rows = list(target.rows)
    verticals = list(target.verticals)
    top, bottom = rows[0], rows[-1]
    centres = _column_centres(
        lines, boxes, top=top, bottom=bottom, width=array.shape[1]
    )
    if not centres:
        return TableRecognition(html="")
    grid_cells = [["" for _ in centres] for _ in range(len(rows) - 1)]
    line_cells: list[list[list[tuple[float, float, str]]]] = [
        [[] for _ in centres] for _ in range(len(rows) - 1)
    ]
    for x0, y0, x1, y1, text in lines:
        centre = (x0 + x1) / 2
        middle = (y0 + y1) / 2
        if not (top <= middle <= bottom):
            continue
        row_index = _row_index(rows, middle)
        column = min(
            range(len(centres)),
            key=lambda index: abs(centres[index] - centre),
        )
        line_cells[row_index][column].append((middle, x0, text))
    for row_index, columns in enumerate(line_cells):
        for column, values in enumerate(columns):
            grid_cells[row_index][column] = " ".join(
                text for _y, _x, text in sorted(values)
            ).strip()

    def x_range(centre: float) -> tuple[float, float]:
        left = max((x for x in verticals if x < centre), default=0.0)
        right = min(
            (x for x in verticals if x > centre),
            default=float(array.shape[1]),
        )
        return left, right

    def cell_box(row_index: int, centre: float) -> list[float]:
        left, right = x_range(float(centre))
        if right - left < 4:
            left, right = centre - 20, centre + 20
        return [
            max(0.0, left) + _RULE_INSET_PX,
            rows[row_index] + _RULE_INSET_PX,
            min(float(array.shape[1]), right) - _RULE_INSET_PX,
            rows[row_index + 1] - _RULE_INSET_PX,
        ]

    positions = [
        (row_index, column)
        for row_index in range(len(rows) - 1)
        for column in range(len(centres))
    ]
    cell_boxes = [cell_box(row, centres[column]) for row, column in positions]
    reads = (
        table_ocr.read_cell_reads(array, cell_boxes[:max_cell_reads])
        if cell_boxes and max_cell_reads > 0
        else {}
    )

    cells = _merge_cell_reads(grid_cells, positions, reads)

    _molecule_tokens(grid_cells, rows, centres, molecule_cells)
    updated: list[TableCellRead] = []
    for index, (row_index, column) in enumerate(positions):
        cell = cells[index]
        text = grid_cells[row_index][column]
        if text == cell.text:
            updated.append(cell)
            continue
        updated.append(
            TableCellRead(
                row=row_index,
                column=column,
                text=text,
                confidence=1.0 if not cell.text else cell.confidence,
                source="molecule" if not cell.text else cell.source,
            )
        )

    if not any(cell for row in grid_cells for cell in row):
        return TableRecognition(html="")
    return TableRecognition(html=_grid_html(grid_cells), cells=tuple(updated))


def recognize_table(
    image: np.ndarray,
    *,
    molecule_cells: Sequence[Any] = (),
    grid: TableGrid | None = None,
    max_cell_reads: int = _MAX_CELL_READS,
    _allow_panels: bool = True,
) -> TableRecognition:
    """Recognize one table crop and keep per-cell OCR provenance."""
    try:
        array = np.asarray(image)
        target = grid if grid is not None else detect_grid(array)
        boxes = [
            item.get("bbox")
            for item in molecule_cells
            if item.get("bbox") and len(item.get("bbox") or []) == 4
        ]
        masked = drawings.mask_drawings(array, boxes)
        lines = table_ocr.read_text_lines(masked) or []
        if target is None or not target.usable:
            split = _panel_split(array) if _allow_panels else None
            if split is not None:
                return TableRecognition(
                    html=_panel_tables(array, molecule_cells, split)
                )
            return _borderless_table(
                masked, lines, molecule_cells, max_cell_reads=max_cell_reads
            )
        return _ruled_table(
            masked, lines, boxes, target, molecule_cells, max_cell_reads
        )
    except Exception as exc:  # noqa: BLE001 - enrichment must never break a run
        logger.warning("OpenCV table recognition failed: %s", exc)
        return TableRecognition(html="")


def predict_table(
    image: np.ndarray,
    *,
    molecule_cells: Sequence[Any] = (),
    grid: TableGrid | None = None,
    max_cell_reads: int = _MAX_CELL_READS,
    _allow_panels: bool = True,
) -> str:
    """Recognize one table crop; return HTML or ``""``."""
    return recognize_table(
        image,
        molecule_cells=molecule_cells,
        grid=grid,
        max_cell_reads=max_cell_reads,
        _allow_panels=_allow_panels,
    ).html


__all__ = [
    "CELL_CONFIDENCE_FLOOR",
    "TableCellRead",
    "TableGrid",
    "TableRecognition",
    "detect_grid",
    "detect_rules",
    "predict_table",
    "recognize_table",
    "table_content_box",
]
