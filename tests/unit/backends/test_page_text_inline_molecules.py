"""Function under test: ``page_text.read_text_in_boxes`` with inline molecule spans.

A patent paragraph prints substituents as drawings between its commas. The
geometry and the printed strings below are measured from two real documents in
the corpus, at the pipeline's 2 px/pt render:

* ``CN120329282A`` p27 ``[0061]`` — three sulfoximine drawings inside one
  paragraph; unmasked, their atom labels read as prose
  (``-S(=0)（=NH)-mv ww HN=S CH2CH3``).
* ``CN120943813A`` p46 ``[0184]`` — one drawing mid-sentence, on a row whose
  prose fragments start at slightly different heights, so a raster ``(top,
  left)`` sort reads the sentence out of order.

The stub detector finds a line wherever the page still has ink, so masking is
proved by what the recognizer is actually handed, not by a call record.
"""

from __future__ import annotations

from types import SimpleNamespace

import numpy as np
import pytest

from mbforge.foundation.inference.ocr import page_text
from mbforge.service.pipeline.layout.drawing_tokens import page_tokens

_Box = tuple[float, float, float, float]


def _quad(box: _Box) -> np.ndarray:
    x0, y0, x1, y1 = box
    return np.array([[x0, y0], [x1, y0], [x1, y1], [x0, y1]], dtype=float)


def _inked(size: tuple[int, int], boxes: list[_Box]) -> np.ndarray:
    """A white page with black ink in every box a line is printed in."""
    image = np.full((size[0], size[1], 3), 255, dtype=np.uint8)
    for x0, y0, x1, y1 in boxes:
        image[int(y0) : int(y1), int(x0) : int(x1)] = 0
    return image


class _InkEngine:
    """The RapidOCR surface used here, detecting a line wherever ink remains.

    A line needs most of its box to still carry ink: the measured OCR boxes
    overhang the detector's molecule box by a few pixels, and a real detector
    does not fire on the surviving edge of a blanked glyph.
    """

    def __init__(self, lines: list[tuple[_Box, str]]) -> None:
        self._lines = lines
        self.seen: np.ndarray | None = None

    def preprocess_img(self, arr):
        self.seen = arr.copy()
        return arr, object()

    def detect_and_crop(self, prepared, operations):
        active = [
            (box, text) for box, text in self._lines if self._has_line(prepared, box)
        ]
        self._active = active
        crops = [np.zeros((10, 10, 3), dtype=np.uint8) for _ in active]
        boxes = (
            np.stack([_quad(box) for box, _ in active])
            if active
            else np.zeros((0, 4, 2), dtype=float)
        )
        return crops, SimpleNamespace(boxes=boxes)

    @staticmethod
    def _has_line(arr: np.ndarray, box: _Box) -> bool:
        patch = arr[int(box[1]) : int(box[3]), int(box[0]) : int(box[2])]
        return patch.size > 0 and float((patch < 128).mean()) > 0.5

    def recognize_txt(self, crops):
        return SimpleNamespace(txts=[text for _, text in self._active])


@pytest.fixture(autouse=True)
def _identity_mapping(monkeypatch: pytest.MonkeyPatch) -> None:
    import rapidocr.utils.process_img as process_img

    monkeypatch.setattr(
        process_img, "map_boxes_to_original", lambda boxes, ops, h, w: boxes
    )


def _read(image, boxes, molecules, engine):
    spans = page_tokens(boxes, molecules)
    return page_text.read_text_in_boxes(
        image,
        boxes,
        molecule_spans=[
            {"region": s.region, "token": s.token, "bbox": s.bbox} for s in spans
        ],
    )


# CN120329282A p27, text region (128, 1069, 1066, 1354).
_PARAGRAPH: _Box = (128.0, 1069.0, 1066.0, 1354.0)
_DRAWINGS: list[tuple[str, _Box]] = [
    ("mol-right", (898.0, 1107.0, 1021.0, 1183.0)),
    ("mol-left", (783.0, 1115.0, 881.0, 1183.0)),
    ("mol-row4", (324.0, 1235.0, 417.0, 1345.0)),
]
_PROSE: list[tuple[_Box, str]] = [
    ((125.0, 1064.0, 1062.0, 1103.0), "[0061] 在本发明一优选实施方案中，所述Rb为F、"),
    ((125.0, 1130.0, 780.0, 1168.0), "CH2CH3、-CH2-S(=0)(=NH)-CH3、"),
    ((1032.0, 1133.0, 1065.0, 1163.0), "-S"),
    ((129.0, 1190.0, 1063.0, 1233.0), "(=0)(=NCH3)-CH3、-CH2-S(O)2-CH3、"),
    ((133.0, 1279.0, 320.0, 1313.0), "(CH2)2-S(O)2-CH3、"),
    ((431.0, 1278.0, 1065.0, 1314.0), "-CH2CH(CH3)-S(O)2-CH3、-(CH2)2-OC"),
]
_GLYPHS: list[tuple[_Box, str]] = [
    ((930.0, 1104.0, 965.0, 1126.0), "mv"),
    ((894.0, 1125.0, 958.0, 1153.0), "HN=S"),
    ((939.0, 1155.0, 956.0, 1173.0), "O"),
    ((813.0, 1112.0, 848.0, 1130.0), "ww"),
]


def test_a_drawing_printed_inside_a_paragraph_is_masked_and_tokenized_in_place(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The drawing's glyphs never reach prose, and its token keeps its place.

    Also pins the two boundaries: a paragraph with no drawing reads exactly as
    it did before, and a drawing outside every text region earns no token.
    """
    plain_region: _Box = (128.0, 200.0, 1066.0, 240.0)
    plain_line: tuple[_Box, str] = ((130.0, 205.0, 900.0, 235.0), "[0060] 环B为")
    outside: tuple[str, _Box] = ("mol-standalone", (128.0, 600.0, 300.0, 700.0))
    lines = _PROSE + _GLYPHS + [plain_line, ((140.0, 620.0, 280.0, 660.0), "Ar")]
    image = _inked((1400, 1100), [box for box, _ in lines])
    original = image.copy()
    boxes = [("para", _PARAGRAPH), ("plain", plain_region)]
    molecules = [*_DRAWINGS, outside]

    engine = _InkEngine(lines)
    monkeypatch.setattr(page_text, "_get_engine", lambda: engine)
    unmasked = page_text.read_text_in_boxes(image, boxes)

    engine = _InkEngine(lines)
    monkeypatch.setattr(page_text, "_get_engine", lambda: engine)
    masked = _read(image, boxes, molecules, engine)

    text = masked["para"]
    # Unmasked, the drawing's own labels are read as part of the sentence.
    assert "HN=S" in unmasked["para"]
    assert not any(glyph in text for glyph in ("HN=S", "mv", "ww"))
    # The recognizer was handed white pixels where the drawings are, and the
    # caller's render — also used by MolDet and the table recognizer — is intact.
    assert np.array_equal(image, original)
    assert engine.seen is not None
    for _key, box in _DRAWINGS:
        x0, y0, x1, y1 = (int(v) for v in box)
        assert engine.seen[y0:y1, x0:x1].min() == 255
    assert engine.seen[1130:1168, 125:780].min() == 0

    # Row 2 reads prose, left drawing, right drawing, then the trailing "-S";
    # row 4 reads left prose, drawing, right prose. A raster (top, left) sort
    # would lift both tall drawings above the prose they sit beside.
    assert text.index("CH2CH3") < text.index("[MOL:1]")
    assert text.index("[MOL:1]") < text.index("[MOL:0]")
    assert text.index("[MOL:0]") < text.index("-S (=0)")
    assert text.index("(CH2)2-S(O)2-CH3") < text.index("[MOL:2]")
    assert text.index("[MOL:2]") < text.index("-CH2CH(CH3)")
    assert "[MOL:3]" not in text

    # Rejected neighbours: no drawing in this paragraph, and no text region
    # around the standalone drawing.
    assert masked["plain"] == unmasked["plain"] == "[0060] 环B为"
    assert len(page_tokens(boxes, molecules)) == 3


# CN120943813A p46, text region (127, 306, 1063, 451): one drawing mid-sentence.
_STEREO: _Box = (127.0, 306.0, 1063.0, 451.0)
_STEREO_PROSE: list[tuple[_Box, str]] = [
    (
        (128.0, 308.0, 1061.0, 339.0),
        "[0184]用楔形实线键和楔形虚线键表示一个立体中心的绝对构",
    ),
    ((128.0, 370.0, 521.0, 399.0), "型，用直形实线键和直形虚线键"),
    ((560.0, 369.0, 903.0, 399.0), "表示立体中心的相对构型。例如"),
    ((982.0, 368.0, 1063.0, 400.0), "代表甲"),
    ((131.0, 427.0, 404.0, 450.0), "基和氨基位于环戊烷同侧。"),
]


def test_a_mid_sentence_drawing_keeps_the_sentence_in_the_documents_order(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A second corpus shape: the row's prose fragments start at 368/369/370.

    The raster sort ordered them 代表甲 → 表示… → 型，…, which reads the sentence
    backwards. Row order restores it, with the drawing where it is printed.
    """
    drawing: tuple[str, _Box] = ("mol-stereo", (899.0, 356.0, 983.0, 413.0))
    glyph: tuple[_Box, str] = ((956.0, 392.0, 984.0, 411.0), "NH")
    lines = [*_STEREO_PROSE, glyph]
    image = _inked((460, 1100), [box for box, _ in lines])
    boxes = [("stereo", _STEREO)]

    engine = _InkEngine(lines)
    monkeypatch.setattr(page_text, "_get_engine", lambda: engine)
    unmasked = page_text.read_text_in_boxes(image, boxes)["stereo"]

    engine = _InkEngine(lines)
    monkeypatch.setattr(page_text, "_get_engine", lambda: engine)
    text = _read(image, boxes, [drawing], engine)["stereo"]

    assert unmasked.index("代表甲") < unmasked.index("型，用直形实线键")
    assert "NH" in unmasked
    assert "NH" not in text
    assert text.index("绝对构") < text.index("型，用直形实线键")
    assert text.index("型，用直形实线键") < text.index("表示立体中心的相对构型")
    assert text.index("例如") < text.index("[MOL:0]") < text.index("代表甲")
    assert text.index("代表甲") < text.index("基和氨基位于环戊烷同侧")
