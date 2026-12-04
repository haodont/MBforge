"""Structure drawings against the regions and images that contain them.

One definition of the three things every consumer of a masked drawing needs,
shared by the table recognizer, the page-text recognizer and the pipeline that
mints their ``[MOL:n]`` tokens:

* :func:`owns` — does this drawing belong to that region at all;
* :func:`best_container` — which of several containers holds most of it;
* :func:`mask_drawings` — blank it before OCR so its atom labels are never read
  as text.

They live in ``foundation`` because the recognizers need them and a backend may
not import the service layer. The token vocabulary itself stays in
:mod:`mbforge.service.pipeline.layout.drawing_tokens`.

All boxes are ``(x0, y0, x1, y1)`` in one caller-chosen space, top-left origin.
"""

from __future__ import annotations

from collections.abc import Sequence

import numpy as np

Box = tuple[float, float, float, float]


def as_box(values: Sequence[float]) -> Box | None:
    """Four floats, or ``None`` when the value is not a box."""
    if len(values) != 4:
        return None
    return (float(values[0]), float(values[1]), float(values[2]), float(values[3]))


def overlap_area(a: Sequence[float], b: Sequence[float]) -> float:
    """Area shared by two boxes; ``0`` when they miss or either is malformed."""
    left, right = as_box(a), as_box(b)
    if left is None or right is None:
        return 0.0
    return max(0.0, min(left[2], right[2]) - max(left[0], right[0])) * max(
        0.0, min(left[3], right[3]) - max(left[1], right[1])
    )


def owns(drawing: Sequence[float], region: Sequence[float]) -> bool:
    """Whether a drawing belongs to a region: centre inside, or >50% covered.

    A drawing that spills over a region's edge still belongs to it; one that
    merely clips a corner does not.
    """
    box, frame = as_box(drawing), as_box(region)
    if box is None or frame is None:
        return False
    x0, y0, x1, y1 = box
    rx0, ry0, rx1, ry1 = frame
    if rx0 <= (x0 + x1) / 2 <= rx1 and ry0 <= (y0 + y1) / 2 <= ry1:
        return True
    area = max(0.0, x1 - x0) * max(0.0, y1 - y0)
    return area > 0 and overlap_area(box, frame) / area > 0.5


def best_container(
    drawing: Sequence[float], containers: Sequence[Sequence[float]]
) -> int | None:
    """Index of the container holding the largest share of *drawing*.

    Overlap area, not the centre point: a drawing spilling into a neighbour
    still belongs to the container that holds most of it. ``None`` when it
    touches none.
    """
    best_index: int | None = None
    best_area = 0.0
    for index, container in enumerate(containers):
        area = overlap_area(drawing, container)
        if area > best_area:
            best_index, best_area = index, area
    return best_index


def clip_box(
    box: Sequence[float], width: float, height: float
) -> tuple[int, int, int, int] | None:
    """Clip a pixel box to the image; ``None`` when nothing is left."""
    values = as_box(box)
    if values is None:
        return None
    x0, y0 = max(0.0, values[0]), max(0.0, values[1])
    x1, y1 = min(float(width), values[2]), min(float(height), values[3])
    if x1 <= x0 or y1 <= y0:
        return None
    return int(x0), int(y0), int(np.ceil(x1)), int(np.ceil(y1))


def mask_drawings(
    image: np.ndarray,
    boxes: Sequence[Sequence[float]],
    *,
    scale: float = 1.0,
) -> np.ndarray:
    """A copy of *image* with every drawing box painted white.

    Always a copy: the untouched pixels are evidence. The table structure model
    reads the original crop, and one page render also feeds the molecule
    detector, so neither may see the mask.

    Masking happens **before** detection, not as a filter on its output: the
    recognizer merges a drawing's atom labels into the prose line sharing its
    baseline, so dropping whole lines afterwards keeps half the noise.

    *scale* converts the boxes into the image's own pixel space (the region
    retry reads a 2x-upscaled crop).
    """
    if not boxes:
        return image
    masked = image.copy()
    height, width = masked.shape[:2]
    for box in boxes:
        values = as_box(box)
        if values is None:
            continue
        clipped = clip_box(
            [value * scale for value in values], float(width), float(height)
        )
        if clipped is None:
            continue
        x0, y0, x1, y1 = clipped
        masked[y0:y1, x0:x1] = 255
    return masked


__all__ = [
    "as_box",
    "best_container",
    "clip_box",
    "mask_drawings",
    "overlap_area",
    "owns",
]
