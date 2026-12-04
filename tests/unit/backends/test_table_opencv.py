"""``table_opencv``: rule grid, structure columns and cell text.

The OpenCV path is the primary table reader for ruled document tables. These
tests protect its two production boundaries: a drawn grid becomes a cell grid,
and a structure-only table still gets its drawing column from ``[MOL:n]`` boxes
rather than from absent text.
"""

from __future__ import annotations

from types import SimpleNamespace

import numpy as np
import pytest

cv2 = pytest.importorskip("cv2")

from mbforge.foundation.inference import table_ocr, table_opencv  # noqa: E402


def _ruled_table(columns: int = 4, rows: int = 3, width: int = 420, height: int = 240):
    image = np.full((height, width, 3), 255, dtype=np.uint8)
    xs = [10 + i * ((width - 20) // columns) for i in range(columns + 1)]
    ys = [10 + i * ((height - 20) // rows) for i in range(rows + 1)]
    for x in xs:
        cv2.line(image, (x, ys[0]), (x, ys[-1]), (0, 0, 0), 1)
    for y in ys:
        cv2.line(image, (xs[0], y), (xs[-1], y), (0, 0, 0), 1)
    return image, xs, ys


def test_cell_ocr_receives_one_crop_per_cell(monkeypatch) -> None:
    """Detection runs on the cell crop, not on the whole table with cell boxes."""
    image = np.full((80, 120, 3), 255, dtype=np.uint8)
    seen: list[tuple[str, np.ndarray]] = []

    def _read(images):
        seen.extend(images)
        return {
            "table-cell-0": SimpleNamespace(text="A", confidence=0.9),
            "table-cell-1": SimpleNamespace(text="B", confidence=0.8),
        }

    monkeypatch.setattr(table_ocr, "_CELL_IMAGES_READER", _read)

    reads = table_ocr.read_cell_reads(
        image, [[10.0, 10.0, 30.0, 30.0], [40.0, 10.0, 60.0, 30.0]]
    )

    assert [key for key, _ in seen] == ["table-cell-0", "table-cell-1"]
    assert all(crop.shape[0] < image.shape[0] for _, crop in seen)
    assert reads[0].text == "A"
    assert reads[1].confidence == 0.8


def test_scored_cell_reader_preserves_each_cell_confidence(monkeypatch) -> None:
    """The bridge from page-text scores to a cell result keeps the score."""
    image = np.full((40, 80, 3), 255, dtype=np.uint8)
    monkeypatch.setattr(
        table_ocr,
        "_CELL_IMAGES_READER",
        lambda images: {
            "table-cell-0": SimpleNamespace(text="4.2", confidence=0.87),
            "table-cell-1": SimpleNamespace(text="", confidence=0.0),
        },
    )

    reads = table_ocr.read_cell_reads(image, [[0, 0, 20, 20], [30, 0, 50, 20]])

    assert reads[0].text == "4.2"
    assert reads[0].confidence == 0.87
    assert reads[1].text == ""
    assert reads[1].confidence == 0.0


def test_detect_grid_reads_a_ruled_table() -> None:
    image, xs, ys = _ruled_table()
    grid = table_opencv.detect_grid(image)

    assert grid is not None
    assert grid.usable is True
    assert len(grid.rows) == len(ys)
    assert len(grid.verticals) == len(xs)


def test_table_content_box_ignores_prose_below_the_rules() -> None:
    """A region extended into prose below a table is trimmed to its rule grid.

    The prose makes the vertical rules span too little of the crop for the
    normal grid test. Trimming to the horizontal rules exposes the grid again,
    so the reader does not append the prose as a final data row.
    """
    table, _xs, _ys = _ruled_table(columns=2, rows=3, width=420, height=220)
    image = np.full((360, 420, 3), 255, dtype=np.uint8)
    image[:220] = table

    box = table_opencv.table_content_box(image)

    assert box is not None
    left, top, right, bottom = box
    assert left >= 0 and right <= image.shape[1]
    assert top >= 0 and bottom <= 240
    trimmed = image[round(top) : round(bottom), round(left) : round(right)]
    grid = table_opencv.detect_grid(trimmed)
    assert grid is not None
    assert grid.usable is True


def test_predict_table_reads_cell_text(monkeypatch) -> None:
    image, xs, ys = _ruled_table(columns=2, rows=2)
    boxes = []
    texts = []
    for row, y0 in enumerate(ys[:-1]):
        for column, x0 in enumerate(xs[:-1]):
            boxes.append(
                (
                    x0 + 5,
                    y0 + 5,
                    xs[column + 1] - 5,
                    ys[row + 1] - 5,
                    f"r{row}c{column}",
                )
            )
    for index, box in enumerate(boxes):
        texts.append((*box[:4], f"r{index // 2}c{index % 2}"))
    monkeypatch.setattr(table_ocr, "read_text_lines", lambda image: texts)
    monkeypatch.setattr(table_ocr, "read_cell_reads", lambda image, boxes: {})

    html = table_opencv.predict_table(image)

    assert "<td>r0c0</td>" in html
    assert "<td>r0c1</td>" in html


def test_each_cell_is_read_independently_and_keeps_confidence(monkeypatch) -> None:
    """Independent cell reads win; a weak read falls back to the line text."""
    image, xs, ys = _ruled_table(columns=2, rows=2)
    lines = []
    for row, y0 in enumerate(ys[:-1]):
        for column, x0 in enumerate(xs[:-1]):
            lines.append(
                (
                    x0 + 5,
                    y0 + 5,
                    xs[column + 1] - 5,
                    ys[row + 1] - 5,
                    f"L{row}{column}",
                )
            )
    monkeypatch.setattr(table_ocr, "read_text_lines", lambda image: lines)
    monkeypatch.setattr(
        table_ocr,
        "read_cell_reads",
        lambda image, boxes: {
            0: table_ocr.CellRead("C00", 0.95),
            1: table_ocr.CellRead("C01", 0.20),
            2: table_ocr.CellRead("", 0.0),
            3: table_ocr.CellRead("C11", 0.80),
        },
    )

    result = table_opencv.recognize_table(image)
    cells = {(cell.row, cell.column): cell for cell in result.cells}

    assert cells[(0, 0)].text == "C00"
    assert cells[(0, 0)].source == "cell"
    assert cells[(0, 0)].confidence == 0.95
    assert cells[(0, 1)].text == "L01"
    assert cells[(0, 1)].source == "line"
    assert cells[(1, 0)].text == "L10"
    assert cells[(1, 1)].text == "C11"
    assert "<td>C00</td>" in result.html
    assert "<td>L01</td>" in result.html


def test_structure_only_table_gets_a_column_from_molecule_boxes(monkeypatch) -> None:
    image, xs, ys = _ruled_table(columns=1, rows=2)
    # OCR can only see the left label; the drawing has no text underneath.
    texts = [(xs[0] + 5, ys[0] + 5, xs[1] - 5, ys[1] - 5, "7")]
    monkeypatch.setattr(table_ocr, "read_text_lines", lambda image: texts)
    monkeypatch.setattr(table_ocr, "read_cell_reads", lambda image, boxes: {})
    molecule = {
        "token": "[MOL:0]",
        "bbox": [xs[1] + 10, ys[0] + 8, xs[1] + 70, ys[1] - 8],
    }

    html = table_opencv.predict_table(image, molecule_cells=[molecule])

    assert "<td>7</td>" in html
    assert "<td>[MOL:0]</td>" in html


def test_borderless_table_returns_no_grid(monkeypatch) -> None:
    image = np.full((100, 200, 3), 255, dtype=np.uint8)
    monkeypatch.setattr(table_ocr, "read_text_lines", lambda image: [])

    assert table_opencv.detect_grid(image) is None
    assert table_opencv.predict_table(image) == ""


def test_borderless_table_rebuilds_rows_from_ocr_lines(monkeypatch) -> None:
    """No rule grid: text rows come from OCR line geometry."""
    image = np.full((160, 420, 3), 255, dtype=np.uint8)
    texts = [
        (10, 10, 90, 30, "H1"),
        (110, 10, 190, 30, "H2"),
        (210, 10, 290, 30, "H3"),
        (10, 50, 90, 70, "a"),
        (110, 50, 190, 70, "1"),
        (210, 50, 290, 70, "2"),
    ]
    monkeypatch.setattr(table_ocr, "read_text_lines", lambda image: texts)
    monkeypatch.setattr(table_ocr, "read_cell_reads", lambda image, boxes: {})

    html = table_opencv.predict_table(image)

    assert "<td>H1</td><td>H2</td><td>H3</td>" in html
    assert "<td>a</td><td>1</td><td>2</td>" in html


def test_borderless_wrapped_row_is_merged(monkeypatch) -> None:
    """A wrapped left cell and its right-hand value stay one printed row."""
    image = np.full((100, 320, 3), 255, dtype=np.uint8)
    texts = [
        (10, 5, 90, 20, "H1"),
        (210, 5, 290, 20, "H2"),
        (10, 30, 90, 50, "A"),
        (210, 30, 290, 50, "1"),
        (10, 45, 90, 65, "B"),
    ]
    monkeypatch.setattr(table_ocr, "read_text_lines", lambda image: texts)
    monkeypatch.setattr(table_ocr, "read_cell_reads", lambda image, boxes: {})

    html = table_opencv.predict_table(image)

    assert "<td>A B</td><td>1</td>" in html


def test_borderless_two_panel_crop_is_split(monkeypatch) -> None:
    """Two side-by-side structure arrays are parsed independently."""
    image = np.full((300, 200, 3), 255, dtype=np.uint8)
    for x in (10, 90, 190):
        cv2.line(image, (x, 5), (x, 295), (0, 0, 0), 1)

    def lines(image):
        return (
            [(8, 20, 80, 40, "left")]
            if image.shape[1] < 100
            else [(8, 20, 80, 40, "right")]
        )

    monkeypatch.setattr(table_ocr, "read_text_lines", lines)
    monkeypatch.setattr(table_ocr, "read_cell_reads", lambda image, boxes: {})

    html = table_opencv.predict_table(image)

    assert "left" in html
    assert "right" in html
