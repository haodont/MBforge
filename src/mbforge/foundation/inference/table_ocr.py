"""Page-text OCR helpers shared by the table readers.

The table readers live in ``foundation`` but OCR is owned by the process-wide
inference facade. The composition root installs the facade's counted readers
here, so per-cell crops and whole-crop line detection stay serialized and
visible in the inference metrics instead of calling RapidOCR directly. Each
cell read keeps the recognizer's confidence; a caller that has only text
callbacks still gets confidence ``0.0`` rather than an invented score.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any

import numpy as np

from mbforge.foundation.inference import drawings
from mbforge.foundation.logger import get_logger

logger = get_logger(__name__)

_LINES_READER: Callable[[np.ndarray], Any] | None = None
_CELL_IMAGES_READER: Callable[[Sequence[tuple[str, np.ndarray]]], Any] | None = None


@dataclass(frozen=True)
class CellRead:
    """One OCR result for a table cell, with the confidence it was read at."""

    text: str
    confidence: float


def configure_page_text_ocr(
    *,
    lines: Callable[[np.ndarray], Any] | None = None,
    cell_images: Callable[[Sequence[tuple[str, np.ndarray]]], Any] | None = None,
) -> None:
    """Install the facade's page-text OCR callbacks (composition root only)."""
    global _LINES_READER, _CELL_IMAGES_READER
    _LINES_READER = lines
    _CELL_IMAGES_READER = cell_images


def read_text_lines(
    image: np.ndarray,
) -> list[tuple[float, float, float, float, str]] | None:
    """Every recognized text line in the crop, boxed in crop pixels."""
    from mbforge.foundation.inference.ocr import page_text

    try:
        reader = _LINES_READER
        if reader is not None:
            return reader(image)
        engine = page_text._get_engine()
        if engine is None:
            return None
        result = engine(page_text._to_bgr(image))
        boxes = getattr(result, "boxes", None)
        recognized = getattr(result, "txts", None)
        if boxes is None or recognized is None:
            return None
        return [
            (
                min(point[0] for point in box),
                min(point[1] for point in box),
                max(point[0] for point in box),
                max(point[1] for point in box),
                str(value).strip(),
            )
            for box, value in zip(list(boxes), list(recognized), strict=False)
            if str(value).strip()
        ]
    except Exception as exc:  # noqa: BLE001 - enrichment must never raise
        logger.warning("Table line OCR failed: %s", exc)
        return None


def _valid_cell_boxes(
    image: np.ndarray,
    cell_boxes: Sequence[Sequence[float]],
    prefix: str,
) -> tuple[list[tuple[str, list[float]]], dict[str, int]]:
    height, width = image.shape[:2]
    valid: list[tuple[str, list[float]]] = []
    index_of: dict[str, int] = {}
    for index, box in enumerate(cell_boxes):
        x0, y0, x1, y1 = (float(value) for value in box)
        if x1 <= x0 or y1 <= y0:
            continue
        x0, y0 = max(0.0, x0 - 2), max(0.0, y0 - 2)
        x1, y1 = min(float(width), x1 + 2), min(float(height), y1 + 2)
        if x1 <= x0 or y1 <= y0:
            continue
        key = f"{prefix}-{index}"
        index_of[key] = index
        valid.append((key, [x0, y0, x1, y1]))
    return valid, index_of


def _as_cell_read(value: Any) -> CellRead:
    if isinstance(value, CellRead):
        return value
    if isinstance(value, Mapping):
        text = str(value.get("text") or "").strip()
        confidence = value.get("confidence", 0.0)
        return CellRead(text=text, confidence=float(confidence or 0.0))
    text_value = getattr(value, "text", None)
    if text_value is not None:
        confidence = getattr(value, "confidence", 0.0)
        return CellRead(
            text=str(text_value).strip(), confidence=float(confidence or 0.0)
        )
    return CellRead(text=str(value or "").strip(), confidence=0.0)


def read_cell_reads(
    image: np.ndarray,
    cell_boxes: Sequence[Sequence[float]],
    mask_boxes: Sequence[Sequence[float]] = (),
    *,
    prefix: str = "table-cell",
) -> dict[int, CellRead]:
    """Recognize every cell box independently and keep its OCR confidence.

    The table reader uses this as the primary cell text. A caller that installed
    a scored cell reader gets its exact scores; otherwise the page-text reader's
    :class:`~mbforge.foundation.inference.ocr.page_text.TextRead` is used. Plain
    text callbacks (older tests and integrations) still work with confidence 0.
    """
    if not cell_boxes:
        return {}
    valid, index_of = _valid_cell_boxes(image, cell_boxes, prefix)
    if not valid:
        return {}

    from mbforge.foundation.inference.ocr import page_text

    try:
        masked = drawings.mask_drawings(image, mask_boxes)
        cell_images = [
            (key, masked[round(box[1]) : round(box[3]), round(box[0]) : round(box[2])])
            for key, box in valid
        ]
        reader = _CELL_IMAGES_READER
        if reader is not None:
            recognized = reader(cell_images)
        else:
            recognized = page_text.read_cell_images(cell_images)
    except Exception as exc:  # noqa: BLE001 - enrichment must never raise
        logger.warning("Table cell OCR failed: %s", exc)
        return {}
    return {
        index_of[key]: _as_cell_read(value)
        for key, value in recognized.items()
        if key in index_of
    }


__all__ = [
    "CellRead",
    "configure_page_text_ocr",
    "read_cell_reads",
    "read_text_lines",
]
