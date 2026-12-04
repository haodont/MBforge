"""Pure page-box geometry shared by the label, text and table resolvers.

Every helper is a pure function over ``(x0, y0, x1, y1)`` tuples in one frame:
no OCR, no models, no database. Units are irrelevant as long as both boxes of a
comparison share them; distances are normalised by the drawing's own size where
the caller needs scale independence.
"""

from __future__ import annotations

from collections.abc import Sequence
from enum import StrEnum
from math import hypot

BBox = tuple[float, float, float, float]

#: Guards the normalisations against a degenerate (zero-size) box.
MIN_SPAN = 1.0
#: How far a print's centre may sit off the drawing's centre line, as a
#: fraction of the drawing's own size, and still count as in its band.
BAND_ALIGN_FRACTION = 0.75


class OffsetClass(StrEnum):
    """Where a designation's centre sits relative to the drawing's box."""

    ABOVE = "above"
    BELOW = "below"
    LEFT = "left"
    RIGHT = "right"
    INSIDE = "inside"


def ordered(bbox: Sequence[float]) -> BBox:
    """Return *bbox* as floats with ``x0 <= x1`` and ``y0 <= y1``."""
    x0, y0, x1, y1 = (float(value) for value in bbox)
    return (min(x0, x1), min(y0, y1), max(x0, x1), max(y0, y1))


def center(bbox: BBox) -> tuple[float, float]:
    return ((bbox[0] + bbox[2]) / 2.0, (bbox[1] + bbox[3]) / 2.0)


def size(bbox: BBox) -> tuple[float, float]:
    return (bbox[2] - bbox[0], bbox[3] - bbox[1])


def outward(value: float, low: float, high: float) -> float:
    """How far *value* lies outside ``[low, high]``; 0 when inside."""
    if value < low:
        return low - value
    if value > high:
        return value - high
    return 0.0


def overlap(low_a: float, high_a: float, low_b: float, high_b: float) -> float:
    """Length shared by two 1-D spans; 0 when they are disjoint."""
    return max(0.0, min(high_a, high_b) - max(low_a, low_b))


def gap(a: BBox, b: BBox) -> float:
    """Straight-line gap between two boxes; 0 when they overlap or touch."""
    gap_x = max(0.0, max(a[0], b[0]) - min(a[2], b[2]))
    gap_y = max(0.0, max(a[1], b[1]) - min(a[3], b[3]))
    return hypot(gap_x, gap_y)


def normalized_gap(label: BBox, structure: BBox) -> float:
    """The gap in units of the drawing's larger side, so layout scale drops out."""
    width, height = size(structure)
    return gap(label, structure) / max(width, height, MIN_SPAN)


def offset_class(label: BBox, structure: BBox) -> OffsetClass:
    """Classify where the print sits relative to the drawing.

    The axis a print leaves the box by, measured in the box's own units, is the
    axis that names the position. A number printed at the top-left corner of a
    drawing is therefore ``ABOVE`` when it clears the top edge by more than it
    clears the left edge — corner prints are inherently ambiguous, and the
    larger outward clearance is the deterministic answer.
    """
    label_x, label_y = center(label)
    width, height = size(structure)
    horizontal = outward(label_x, structure[0], structure[2]) / max(width, MIN_SPAN)
    vertical = outward(label_y, structure[1], structure[3]) / max(height, MIN_SPAN)
    if horizontal == 0.0 and vertical == 0.0:
        return OffsetClass.INSIDE
    if horizontal >= vertical:
        return OffsetClass.LEFT if label_x < structure[0] else OffsetClass.RIGHT
    return OffsetClass.ABOVE if label_y < structure[1] else OffsetClass.BELOW


def band_aligned(offset_class: OffsetClass, label: BBox, structure: BBox) -> bool:
    """Whether the read's baseline band lines up with the drawing's box.

    A number printed above a drawing belongs to that drawing's column, so its
    x-span must overlap the drawing's or its centre stay within the drawing's
    own width of the drawing's centre; a number printed beside it must line up
    vertically instead. A read that misses the band by more than that belongs to
    a different column or row.
    """
    label_x, label_y = center(label)
    structure_x, structure_y = center(structure)
    width, height = size(structure)
    if offset_class in (OffsetClass.ABOVE, OffsetClass.BELOW):
        return overlap(label[0], label[2], structure[0], structure[2]) > 0.0 or abs(
            label_x - structure_x
        ) <= BAND_ALIGN_FRACTION * max(width, MIN_SPAN)
    if offset_class in (OffsetClass.LEFT, OffsetClass.RIGHT):
        return overlap(label[1], label[3], structure[1], structure[3]) > 0.0 or abs(
            label_y - structure_y
        ) <= BAND_ALIGN_FRACTION * max(height, MIN_SPAN)
    return True


def intersects(a: BBox, b: BBox) -> bool:
    """Whether two boxes share any area (a touching edge does not count)."""
    return (
        overlap(a[0], a[2], b[0], b[2]) > 0.0 and overlap(a[1], a[3], b[1], b[3]) > 0.0
    )


def center_inside(inner: Sequence[float], outer: Sequence[float]) -> bool:
    """Whether *inner*'s centre lies within *outer*."""
    if len(inner) != 4 or len(outer) != 4:
        return False
    x, y = center((float(inner[0]), float(inner[1]), float(inner[2]), float(inner[3])))
    return float(outer[0]) <= x <= float(outer[2]) and float(outer[1]) <= y <= float(
        outer[3]
    )


__all__ = [
    "BAND_ALIGN_FRACTION",
    "MIN_SPAN",
    "BBox",
    "OffsetClass",
    "band_aligned",
    "center",
    "center_inside",
    "gap",
    "intersects",
    "normalized_gap",
    "offset_class",
    "ordered",
    "outward",
    "overlap",
    "size",
]
