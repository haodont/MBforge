"""Hiro-Layout table recognition contract (``_fill_tables``).

``parse_page_image`` is the public boundary: table regions must carry
HTML/Markdown content when the table reader works, retain unsupported HTML for
review, stay empty on inference failure, and never break the page. Recognition
and structure masking are unconditional — there is no switch that turns either
off.
"""

from __future__ import annotations

from types import SimpleNamespace

import numpy as np

from mbforge.foundation.inference import table_opencv
from mbforge.service.pipeline.layout.parse import parse_page_image

_HTML_TABLE = (
    "<html><body><table><thead><tr><td>Compound</td><td>IC50 (nM)</td>"
    "</tr></thead><tbody><tr><td>1a</td><td>12.5</td></tr></tbody></table>"
    "</body></html>"
)


def _box(label: str, bbox_px: tuple[float, float, float, float]):
    return SimpleNamespace(label=label, cls_id=0, score=0.9, bbox_px=bbox_px)


class _FakeRuntime:
    def __init__(
        self,
        molecules: tuple[tuple[float, float, float, float], ...] = (),
    ):
        self.hiro_layout = SimpleNamespace(
            detect_regions=lambda image, detector=None, threshold=0.4: [
                _box("text", (0, 0, 100, 20)),
                _box("tab", (0, 30, 200, 80)),
            ]
        )
        self.moldet = SimpleNamespace(
            detect_molecules=lambda image: SimpleNamespace(
                bboxes=[SimpleNamespace(bbox=box, score=0.9) for box in molecules]
            )
        )
        self.ocr_page_text = SimpleNamespace(read_text_in_boxes=lambda image, boxes: {})


def _patch_table(
    monkeypatch,
    *,
    html: str = "",
    error: Exception | None = None,
    cells: tuple = (),
) -> list[dict]:
    calls: list[dict] = []

    def _recognize_table(crop, **kwargs):
        calls.append(kwargs)
        if error is not None:
            raise error
        return table_opencv.TableRecognition(html=html, cells=cells)

    monkeypatch.setattr(table_opencv, "recognize_table", _recognize_table)
    return calls


def _parse(runtime: _FakeRuntime, monkeypatch, **kwargs) -> SimpleNamespace:
    monkeypatch.setattr("mbforge.service.ports.get_runtime", lambda: runtime)
    image = np.zeros((120, 220, 3), dtype=np.uint8)
    return parse_page_image(image, doc_id="doc", page_num=1, **kwargs)


def _table_region(page) -> dict:
    return next(r for r in page.regions if r["type"] == "table")


def test_parse_page_image_reads_table_regions(monkeypatch) -> None:
    """A table region carries the recognized HTML, Markdown and cell scores."""
    cells = (
        table_opencv.TableCellRead(
            row=0, column=0, text="Compound", confidence=0.98, source="cell"
        ),
        table_opencv.TableCellRead(
            row=1, column=1, text="12.5", confidence=0.42, source="cell"
        ),
    )
    _patch_table(monkeypatch, html=_HTML_TABLE, cells=cells)
    page = _parse(_FakeRuntime(), monkeypatch)

    region = _table_region(page)
    assert region["html"] == _HTML_TABLE
    assert region["text"] == "| Compound | IC50 (nM) |\n| --- | --- |\n| 1a | 12.5 |"
    assert region["table_cells"][1]["confidence"] == 0.42
    assert page.stats["table_cells"] == 2
    assert page.stats["table_cells_low_confidence"] == 1
    assert page.stats["table_regions"] == 1
    assert page.stats["tables_filled"] == 1
    assert page.stats["tables_opencv"] == 1


def test_parse_page_image_keeps_table_empty_without_usable_html(monkeypatch) -> None:
    """A failing recognizer or empty output leaves the region empty, page intact."""
    for kwargs in ({"error": RuntimeError("boom")}, {"html": ""}):
        _patch_table(monkeypatch, **kwargs)
        page = _parse(_FakeRuntime(), monkeypatch)

        region = _table_region(page)
        assert "html" not in region
        assert not region.get("text")
        assert page.stats["tables_filled"] == 0


def test_table_drawings_are_masked_before_cell_recognition(monkeypatch) -> None:
    """A structure drawn inside a table cell never reaches cell OCR.

    The molecule box is handed to the recognizer in crop coordinates (the table
    is recognized as text, with a token at the structure's cell), and the
    token → molecule mapping is retained on the region for the evidence layer.
    Masking is not optional: any table that draws a structure is read this way.
    A table holding no drawing keeps its plain reading.
    """
    # normalized bbox → page px (77, 48, 121, 66), inside the table (0, 30, 200, 80)
    calls = _patch_table(monkeypatch, html=_HTML_TABLE)
    page = _parse(_FakeRuntime(molecules=((0.35, 0.4, 0.55, 0.55),)), monkeypatch)

    cells = calls[-1]["molecule_cells"]
    assert [cell["token"] for cell in cells] == ["[MOL:0]"]
    assert cells[0]["bbox"] == [77.0, 18.0, 121.0, 36.0]  # crop coords (x-0, y-30)
    region = _table_region(page)
    kept = region["molecule_cells"]
    assert len(kept) == 1
    assert kept[0]["token"] == "[MOL:0]"
    assert kept[0]["region_id"]
    assert kept[0]["bbox_pdf"]
    assert page.stats["tables_molecule_masked"] == 1
    assert page.stats["table_molecules_masked"] == 1

    calls = _patch_table(monkeypatch, html=_HTML_TABLE)
    page = _parse(_FakeRuntime(), monkeypatch)
    assert calls[-1]["molecule_cells"] == []
    assert "molecule_cells" not in _table_region(page)


def test_table_crop_is_re_rendered_from_pdf_at_ocr_dpi(monkeypatch) -> None:
    """The table reader gets high-resolution pixels without moving layout boxes.

    ``US20260027089A1`` prints 6-8 pt cells that are only a few pixels tall on
    the 144 DPI layout render. The PDF page re-renders just the table clip at
    300 DPI; token boxes stay in the layout image's pixel space and are mapped
    into the new crop so structure masking still lands in the right cell.
    """
    import pymupdf

    class _Pixmap:
        width = 400
        height = 180
        n = 3
        samples = np.zeros((180, 400, 3), dtype=np.uint8).tobytes()

    clips: list[object] = []

    class _PdfPage:
        rect = pymupdf.Rect(0.0, 0.0, 110.0, 60.0)

        def get_pixmap(self, **kwargs):
            clips.append(kwargs["clip"])
            return _Pixmap()

    crops: list[np.ndarray] = []
    calls: list[dict] = []

    def _recognize(crop, **kwargs):
        crops.append(np.asarray(crop))
        calls.append(kwargs)
        return table_opencv.TableRecognition(html=_HTML_TABLE)

    monkeypatch.setattr(table_opencv, "recognize_table", _recognize)
    page = _parse(
        _FakeRuntime(molecules=((0.35, 0.4, 0.55, 0.55),)),
        monkeypatch,
        pdf_page=_PdfPage(),
        table_ocr_dpi=300.0,
    )

    assert page.stats["tables_high_res"] == 1
    assert crops[-1].shape == (180, 400, 3)
    # The region bbox is bottom-left PDF points; the render clip is top-left.
    clip = clips[-1]
    assert (clip.x0, clip.y0, clip.x1, clip.y1) == (0.0, 15.0, 100.0, 60.0)
    assert calls[-1]["molecule_cells"][0]["bbox"] == [154.0, 36.0, 242.0, 72.0]


def test_table_region_bbox_is_trimmed_to_detected_rules(monkeypatch) -> None:
    """The evidence bbox follows the rule-trimmed crop, not the layout region."""
    seen: list[np.ndarray] = []

    def _recognize(crop, **_kwargs):
        seen.append(np.asarray(crop))
        return table_opencv.TableRecognition(html=_HTML_TABLE)

    monkeypatch.setattr(table_opencv, "recognize_table", _recognize)
    # Table region starts at (0, 30) on a 220x120 page and extends to its bottom;
    # the rule grid inside it only covers (10, 10)-(100, 60) of that crop.
    monkeypatch.setattr(
        table_opencv, "table_content_box", lambda _image: (10.0, 10.0, 100.0, 60.0)
    )

    page = _parse(_FakeRuntime(), monkeypatch)

    region = _table_region(page)
    assert seen[-1].shape == (50, 90, 3)
    assert region["bbox_px"] == [10.0, 40.0, 100.0, 90.0]
    assert region["bbox_pdf"] == [5.0, 15.0, 50.0, 40.0]


def test_parse_page_image_retains_conflicting_spans_for_review(monkeypatch) -> None:
    """A rejected grid must keep its raw evidence without fabricating columns."""
    html = (
        '<table><tr><td>B</td><td rowspan="2">A</td></tr>'
        '<tr><td colspan="2">C</td><td>D</td></tr></table>'
    )
    _patch_table(monkeypatch, html=html)
    page = _parse(_FakeRuntime(), monkeypatch)

    region = _table_region(page)
    assert region["html"] == html
    assert region["text"] == html
    assert page.stats["tables_filled"] == 0
    assert page.stats["tables_unconverted"] == 1
