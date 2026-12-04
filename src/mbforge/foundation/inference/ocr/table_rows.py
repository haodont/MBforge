"""Rebuild printed table rows from OCR line geometry.

A cell detector can merge two printed rows when a row is much taller than one
text line; the OCR lines themselves still carry the printed baseline. This
module groups those lines by vertical overlap, assigns each line to the nearest
column centre, and returns the printed rows in top-down order. The caller owns
the column centres (text and structure-box centres) and the table bounds.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence

#: Two lines share a printed row when their vertical extents overlap by more than
#: half the shorter one. A value set slightly lower than its label still belongs
#: to it; the next row down overlaps by far less.
ROW_OVERLAP_FRACTION = 0.5

Line = tuple[float, float, float, float, str]


def column_centres(
    model_boxes: Sequence[Sequence[float]], rows: Sequence[int]
) -> list[float]:
    """Mean x-centre of the model's cell boxes, one per column index."""
    per_row: dict[int, list[int]] = {}
    for cell_index, row in enumerate(rows):
        if row >= 0:
            per_row.setdefault(row, []).append(cell_index)
    if not per_row:
        return []
    widest = max(len(cells) for cells in per_row.values())
    centres: list[float] = []
    for column in range(widest):
        boxes = [
            model_boxes[cells[column]]
            for cells in per_row.values()
            if len(cells) > column and cells[column] < len(model_boxes)
        ]
        if not boxes:
            return []
        centres.append(
            sum((float(box[0]) + float(box[2])) / 2 for box in boxes) / len(boxes)
        )
    return centres


def rebuild_rows(
    lines: Sequence[Line],
    centres: Sequence[float],
    *,
    y_start: float,
    y_end: float,
    overlap_fraction: float = ROW_OVERLAP_FRACTION,
) -> list[tuple[float, float, list[str]]]:
    """Printed rows in ``[y_start, y_end]`` as ``(y0, y1, cells)``, top-down.

    Every line is placed in the column whose centre is nearest, so a value printed
    slightly off its column's centre still lands with its row. A borderless table
    may need a lower overlap fraction than a ruled table because its wrapped cell
    text often overlaps the next column's line by less than half a line height.
    """
    if not centres:
        return []
    candidates = [line for line in lines if y_start <= line[1] <= y_end]
    rows: list[dict] = []
    for line in sorted(candidates, key=lambda item: (item[1], item[0])):
        x0, y0, x1, y1, text = line
        placed = False
        for row in rows:
            # The test is against the line that opened the row, never against the
            # row's accumulated extent: a growing band would swallow the next row,
            # and the row after it, until ten printed rows became one (a table of
            # tightly spaced rows does exactly that).
            anchor_y0, anchor_y1 = row["anchor"]
            overlap = min(anchor_y1, y1) - max(anchor_y0, y0)
            shorter = min(anchor_y1 - anchor_y0, y1 - y0)
            if shorter > 0 and overlap > shorter * overlap_fraction:
                row["lines"].append(line)
                row["y0"] = min(row["y0"], y0)
                row["y1"] = max(row["y1"], y1)
                placed = True
                break
        if not placed:
            rows.append({"y0": y0, "y1": y1, "anchor": (y0, y1), "lines": [line]})
    rows.sort(key=lambda row: row["y0"])

    table: list[tuple[float, float, list[str]]] = []
    for row in rows:
        cells: list[list[str]] = [[] for _ in centres]
        for x0, _y0, x1, _y1, text in sorted(row["lines"], key=lambda i: i[0]):
            centre = (x0 + x1) / 2
            nearest = min(
                range(len(centres)), key=lambda index: abs(centres[index] - centre)
            )
            cells[nearest].append(text)
        table.append(
            (
                row["y0"],
                row["y1"],
                [" ".join(part).strip() for part in cells],
            )
        )
    return table


def place_molecule_tokens(
    table: Sequence[tuple[float, float, list[str]]],
    centres: Sequence[float],
    molecules: Sequence[Mapping[str, object]],
) -> list[list[str]]:
    """Write each ``[MOL:n]`` token into the rebuilt cell that holds its drawing.

    The molecule pass masks drawings before cell text is read, so a drawing leaves
    no text of its own; its token has to be placed by the same geometry the rows
    were built from, or the row loses the structure it printed.
    """
    grid = [list(cells) for _y0, _y1, cells in table]
    for molecule in molecules:
        box = molecule.get("bbox")
        token = str(molecule.get("token") or "")
        if not box or not token or len(centres) == 0:
            continue
        x0, y0, x1, y1 = (float(value) for value in box)  # type: ignore[union-attr]
        centre = (x0 + x1) / 2
        column = min(
            range(len(centres)), key=lambda index: abs(centres[index] - centre)
        )
        middle = (y0 + y1) / 2
        for index, (row_y0, row_y1, _cells) in enumerate(table):
            if row_y0 <= middle <= row_y1:
                grid[index][column] = f"{token} {grid[index][column]}".strip()
                break
    return grid


def render_html(header: Sequence[Sequence[str]], rows: Sequence[Sequence[str]]) -> str:
    """One HTML table; ``header`` rows come first, then ``rows``."""
    parts: list[str] = ["<html><body><table>"]
    for cells in [*header, *rows]:
        parts.append("<tr>")
        for cell in cells:
            parts.append("<td>")
            parts.append(str(cell))
            parts.append("</td>")
        parts.append("</tr>")
    parts.append("</table></body></html>")
    return "".join(parts)


__all__ = [
    "column_centres",
    "place_molecule_tokens",
    "rebuild_rows",
    "render_html",
]
