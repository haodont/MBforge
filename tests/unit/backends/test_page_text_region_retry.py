"""Function under test: ``page_text.read_text_in_boxes`` region retry.

Contracts pinned here:

1. a text region the page-level detection left without any line is read again
   from its own 2x-upscaled crop, with that crop's pixels, while a region the page
   pass already filled is never re-read (the retry must not double the work);
2. a page pass that fails leaves every region "missing", and the retry must not
   fan out into one engine call per region when the engine itself is broken.
"""

from __future__ import annotations

import logging
from types import SimpleNamespace

import numpy as np
import pytest

from mbforge.foundation.inference.ocr import page_text


def _quad(x0: float, y0: float, x1: float, y1: float) -> np.ndarray:
    return np.array([[x0, y0], [x1, y0], [x1, y1], [x0, y1]], dtype=float)


class _StubEngine:
    """The slice of RapidOCR's surface ``read_text_in_boxes`` depends on."""

    def __init__(
        self,
        page_lines,
        crop_lines,
        fail_page: bool = False,
        fail_crop: bool = False,
        page_scores=None,
        crop_scores=None,
    ):
        self._page_lines = page_lines
        self._crop_lines = crop_lines
        self._fail_page = fail_page
        self._fail_crop = fail_crop
        self._page_scores = page_scores
        self._crop_scores = crop_scores
        self.crop_calls = 0
        self.crop_arrays: list[np.ndarray] = []

    def preprocess_img(self, arr):
        if self._fail_page:
            raise RuntimeError("detector blew up")
        return arr, object()

    def detect_and_crop(self, prepared, operations):
        crops = [np.zeros((10, 10, 3), dtype=np.uint8) for _ in self._page_lines]
        boxes = (
            np.stack([_quad(*line[0]) for line in self._page_lines])
            if self._page_lines
            else np.zeros((0, 4, 2), dtype=float)
        )
        return crops, SimpleNamespace(boxes=boxes)

    def recognize_txt(self, crops):
        return SimpleNamespace(
            txts=[line[1] for line in self._page_lines],
            scores=(
                self._page_scores
                if self._page_scores is not None
                else [0.0] * len(self._page_lines)
            ),
        )

    def __call__(self, arr):
        # Same surface the page pass reads: a RapidOCROutput-like object.
        self.crop_calls += 1
        self.crop_arrays.append(arr)
        if self._fail_crop:
            raise RuntimeError("recognizer blew up")
        return SimpleNamespace(
            boxes=np.stack([line[0] for line in self._crop_lines]),
            txts=[line[1] for line in self._crop_lines],
            scores=(
                self._crop_scores
                if self._crop_scores is not None
                else [0.0] * len(self._crop_lines)
            ),
        )


@pytest.fixture
def page() -> np.ndarray:
    image = np.full((200, 400, 3), 255, dtype=np.uint8)
    # Distinct colour inside region "b" (x 200-300, y 0-100) so the retry crop's
    # content, not just its shape, can be asserted.
    image[0:100, 200:300] = np.array([10, 20, 30], dtype=np.uint8)
    return image


def _identity_mapping(monkeypatch: pytest.MonkeyPatch) -> None:
    import rapidocr.utils.process_img as process_img

    # ``map_boxes_to_original`` is imported inside the function; the stub returns
    # detection boxes already in page pixels, so the mapping is an identity.
    monkeypatch.setattr(
        process_img, "map_boxes_to_original", lambda boxes, ops, h, w: boxes
    )


def test_read_text_in_boxes_retries_only_regions_the_page_pass_left_empty(
    monkeypatch: pytest.MonkeyPatch, page: np.ndarray
) -> None:
    _identity_mapping(monkeypatch)
    engine = _StubEngine(
        page_lines=[((10.0, 10.0, 90.0, 40.0), "alpha")],
        crop_lines=[(_quad(0.0, 0.0, 50.0, 20.0), "beta")],
    )
    monkeypatch.setattr(page_text, "_get_engine", lambda: engine)

    boxes = [("a", [0.0, 0.0, 100.0, 100.0]), ("b", [200.0, 0.0, 300.0, 100.0])]
    texts = page_text.read_text_in_boxes(page, boxes)

    assert texts == {"a": "alpha", "b": "beta"}
    assert engine.crop_calls == 1
    # The retry reads the region's own pixels, upscaled 2x, in BGR.
    expected = np.repeat(np.repeat(page[0:100, 200:300], 2, axis=0), 2, axis=1)[
        :, :, ::-1
    ]
    assert engine.crop_arrays[0].shape == (200, 200, 3)
    assert np.array_equal(engine.crop_arrays[0], expected)


def test_scored_read_keeps_the_weakest_line_confidence(
    monkeypatch: pytest.MonkeyPatch, page: np.ndarray
) -> None:
    """One weak line makes the whole region untrustworthy, not an average."""
    _identity_mapping(monkeypatch)
    engine = _StubEngine(
        page_lines=[
            ((10.0, 10.0, 90.0, 40.0), "alpha"),
            ((10.0, 50.0, 90.0, 80.0), "beta"),
        ],
        crop_lines=[],
        page_scores=[0.93, 0.41],
    )
    monkeypatch.setattr(page_text, "_get_engine", lambda: engine)

    reads = page_text.read_text_in_boxes_with_scores(
        page, [("a", [0.0, 0.0, 100.0, 100.0])]
    )

    assert reads["a"].text == "alpha beta"
    assert reads["a"].confidence == 0.41
    assert reads["a"].lines == 2


def test_cell_images_are_detected_per_crop_and_scored(
    monkeypatch: pytest.MonkeyPatch, page: np.ndarray
) -> None:
    """Independent cell OCR detects inside each crop and returns its score."""

    class _CellEngine:
        def preprocess_img(self, arr):
            return arr, object()

        def detect_and_crop(self, prepared, operations):
            height, width = prepared.shape[:2]
            boxes = np.stack([_quad(0.0, 0.0, float(width), float(height))])
            return [np.zeros((5, 5, 3), dtype=np.uint8)], SimpleNamespace(boxes=boxes)

        def recognize_txt(self, crops):
            return SimpleNamespace(
                txts=["cell"] * len(crops), scores=[0.82] * len(crops)
            )

    _identity_mapping(monkeypatch)
    monkeypatch.setattr(page_text, "_get_engine", lambda: _CellEngine())

    reads = page_text.read_cell_images([("a", page[:40, :50]), ("b", page[:40, :50])])

    assert reads["a"].text == "cell"
    assert reads["a"].confidence == 0.82
    assert reads["a"].lines == 1
    assert reads["b"].confidence == 0.82


def test_read_text_in_boxes_does_not_fan_out_retries_when_the_page_pass_fails(
    monkeypatch: pytest.MonkeyPatch, page: np.ndarray, caplog: pytest.LogCaptureFixture
) -> None:
    _identity_mapping(monkeypatch)
    engine = _StubEngine(page_lines=[], crop_lines=[], fail_page=True, fail_crop=True)
    monkeypatch.setattr(page_text, "_get_engine", lambda: engine)

    boxes = [
        (f"r{index}", [0.0, float(index), 50.0, float(index) + 20.0])
        for index in range(12)
    ]

    with caplog.at_level(logging.WARNING, logger=page_text.__name__):
        texts = page_text.read_text_in_boxes(page, boxes)

    assert texts == {}
    # Two consecutive engine errors are enough to call the engine broken.
    assert engine.crop_calls == page_text._MAX_REGION_RETRY_ERRORS
    assert any("region retry" in record.message for record in caplog.records)
