"""Layout-guided page text recognition (local RapidOCR).

Reads the text inside the layout detector's ``text`` regions and returns the
joined ``raw_text`` per region. This is the producer of ``SourceEvidence.raw_text``
for layout-derived text regions, without which those regions cannot be
constructed as evidence at all (``SourceEvidence`` requires ``raw_text`` or
``labels`` to be non-empty).

Why the page is not simply OCR'd as a whole: on the source project's sample,
**38.2% of raw page-wide OCR lines landed inside structure diagrams / figures**
(49.1% on figure-heavy pages) — substituent symbols, reagent names, bond
labels. Those are pure noise for a text region. Detecting on the whole page and
then keeping only lines whose center falls inside a layout text region removes
them.

Why not OCR each block separately either: RapidOCR's detector is configured with
``limit_side_len=736, limit_type=min``, so a 939×174 text block gets upscaled
~4.2x — measured 1712 ms/page, slower than the whole page. Detecting once per
page and batching the recognition is the fast path (fixed overhead paid once).

A drawing printed *inside* a text region is masked before detection, not
filtered afterwards. RapidOCR merges a structure's atom labels into the prose
line sharing its baseline — on ``CN120329282A`` p27 the line
``CH2CH3、…-CH3、HN=`` ends with the drawing's own ``HN=`` — so dropping lines by
centre would keep half the noise. Blanking the box first removes it at the
source, and a ``[MOL:n]`` token is put back where the drawing sat.

Like :mod:`mbforge.foundation.inference.ocr.crop_labels`, this is **enrichment**: any
failure degrades to an empty result and never raises.
"""

from __future__ import annotations

import threading
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

import numpy as np

from mbforge.foundation.inference import drawings
from mbforge.foundation.inference.device import is_gpu_available
from mbforge.foundation.inference.ocr.normalise import normalise_ocr_text
from mbforge.foundation.logger import get_logger

logger = get_logger(__name__)

#: RapidOCR model selection (the source project's working point).
DEFAULT_OCR_VERSION = "PPOCRV6"
DEFAULT_MODEL_TYPE = "SMALL"

#: A detected line whose center falls inside a layout box is attributed to it.
_MIN_BOX_SIDE_PX = 4

#: A region the page pass left empty is re-read from its own crop, upscaled by this.
_REGION_RETRY_SCALE = 2

#: Bound on that retry: a failing page pass leaves every region "missing", and an
#: uncapped fan-out would turn one broken page into one engine call per region
#: (table cells go through the same function, so it would fan out per cell).
_MAX_REGION_RETRIES = 8

#: Consecutive engine errors after which the engine — not the region — is judged
#: broken and retrying stops.
_MAX_REGION_RETRY_ERRORS = 2

#: Process-wide RapidOCR engine, shared by every worker thread. RapidOCR loads
#: detection + recognition models, so a per-thread engine made an N-thread pool
#: hold N full copies and pay the model load N times.
_thread_engines = threading.local()
_engine_singleton = None
_engine_lock = threading.Lock()

_CJK_MIN = 0x2E80  # CJK radicals and up; covers CJK text and full-width punctuation
_NO_SPACE_AFTER = set("-([{/")  # don't add a space after these


def _is_cjk(ch: str) -> bool:
    return ord(ch) >= _CJK_MIN


def _needs_space(prev: str, nxt: str) -> bool:
    """Whether a line break between *prev* and *nxt* should become a space.

    - either side is CJK (incl. full-width punctuation) → no space
    - previous line ends with ``-([{/`` → no space (hyphenation, openers)
    - otherwise → space (English prose)

    The CJK test is deliberate: an "both sides are ASCII alnum" rule misses
    spaces at *punctuation* breaks and produces ``redness,swelling`` /
    ``M2),comparisons`` / ``;MacDonald``.
    """
    if _is_cjk(prev) or _is_cjk(nxt):
        return False
    return prev not in _NO_SPACE_AFTER


def join_lines(texts: Sequence[str]) -> str:
    """Join recognized lines into one ``raw_text``, handling CJK/Latin wrapping."""
    out = ""
    for text in texts:
        if not text:
            continue
        if out and _needs_space(out[-1], text[0]):
            out += " "
        out += text
    return out


def _create_engine():
    """Create the RapidOCR torch engine, or ``None`` when unavailable.

    CUDA when available, CPU otherwise: rapidocr raises ``DeviceConfigError``
    for ``use_cuda=True`` on a host without a GPU, which left the engine at
    ``None`` and every layout text region with an empty ``raw_text`` — and a
    text region with no text cannot become ``SourceEvidence`` at all.

    Direction classification is disabled on purpose: it rotates/mirrors crops,
    which would break the fixed 2 px/pt coordinate mapping between the layout
    regions and the recognized lines.
    """
    try:
        from rapidocr import EngineType, RapidOCR
        from rapidocr.utils.typings import ModelType, OCRVersion

        return RapidOCR(
            params={
                "Global.log_level": "error",
                "Global.use_cls": False,
                "Det.engine_type": EngineType.TORCH,
                "Det.ocr_version": getattr(OCRVersion, DEFAULT_OCR_VERSION),
                "Det.model_type": getattr(ModelType, DEFAULT_MODEL_TYPE),
                "Rec.engine_type": EngineType.TORCH,
                "Rec.ocr_version": getattr(OCRVersion, DEFAULT_OCR_VERSION),
                "Rec.model_type": getattr(ModelType, DEFAULT_MODEL_TYPE),
                "EngineConfig.torch.use_cuda": is_gpu_available(),
            }
        )
    except Exception as exc:  # noqa: BLE001 — enrichment: never fail the caller
        logger.warning("page text OCR engine unavailable (%s)", exc)
        return None


def _get_engine():
    """Return the process-wide RapidOCR engine, created once on first use.

    One instance serves every worker thread; ``read_text_in_boxes`` holds
    ``_engine_lock`` while using it because a RapidOCR engine is not documented
    as thread-safe.
    """
    global _engine_singleton
    if _engine_singleton is not None:
        return _engine_singleton
    with _engine_lock:
        if _engine_singleton is None:
            _engine_singleton = _create_engine()
    return _engine_singleton


def _clear_engines() -> None:
    """Drop the cached engine (unload hook)."""
    global _engine_singleton
    with _engine_lock:
        _engine_singleton = None


def _to_bgr(image: np.ndarray) -> np.ndarray:
    """RapidOCR's OpenCV pipeline expects BGR; page renders arrive as RGB."""
    if image.ndim == 2:
        return np.stack([image] * 3, -1)
    return np.ascontiguousarray(image[:, :, :3][:, :, ::-1])


@dataclass(frozen=True)
class TextRead:
    """One joined region read and the confidence of its weakest OCR line."""

    text: str
    confidence: float
    lines: int


def read_text_in_boxes(
    image: np.ndarray,
    boxes: Sequence[tuple[str, Sequence[float]]],
    *,
    molecule_spans: Sequence[Mapping[str, Any]] = (),
) -> dict[str, str]:
    """Recognize the text inside layout boxes and join it per region.

    Args:
        image: Page render, HWC uint8 **RGB** (the pipeline's convention).
        boxes: ``(region_id, (x0, y0, x1, y1))`` in **image pixels** (top-left).
        molecule_spans: drawings printed inside a text region, each
            ``{"region": region_id, "token": str, "bbox": (x0, y0, x1, y1)}`` in
            the same pixel space. They are blanked before detection and their
            token is put back at the drawing's place in the reading order.

    Returns:
        ``{region_id: raw_text}`` for regions with at least one recognized line
        or one drawing. Empty (never raising) when the engine is unavailable and
        nothing matched.
    """
    return {
        region_id: read.text
        for region_id, read in read_text_in_boxes_with_scores(
            image, boxes, molecule_spans=molecule_spans
        ).items()
    }


def read_text_in_boxes_with_scores(
    image: np.ndarray,
    boxes: Sequence[tuple[str, Sequence[float]]],
    *,
    molecule_spans: Sequence[Mapping[str, Any]] = (),
) -> dict[str, TextRead]:
    """Like :func:`read_text_in_boxes`, keeping each region's OCR confidence.

    A region's confidence is the weakest recognized line in it: one bad line is
    enough to make a cell or table region untrustworthy, and averaging would
    hide it. A region holding only a ``[MOL:n]`` drawing has confidence 1.0
    because no OCR text was guessed; an empty read has confidence 0.0.
    """
    if not boxes or image is None or image.size == 0:
        return {}

    spans = _spans_by_region(molecule_spans)
    engine = _get_engine()
    if engine is None:
        return {
            region_id: TextRead(text=text, confidence=1.0, lines=0)
            for region_id, text in _token_only(spans).items()
        }

    entries = _read_page_lines(engine, image, boxes, spans)
    missing = [region_id for region_id, _box in boxes if region_id not in entries]
    if missing:
        entries.update(_read_missing_regions(engine, image, boxes, missing, spans))
    for region_id, _text in _token_only(spans).items():
        entries.setdefault(region_id, [])
    return {
        region_id: _read_entry(region_items, spans.get(region_id) or ())
        for region_id, region_items in entries.items()
    }


def read_cell_images(
    images: Sequence[tuple[str, np.ndarray]],
) -> dict[str, TextRead]:
    """OCR each table-cell crop independently and keep its confidence.

    Unlike :func:`read_text_in_boxes`, detection runs inside every cell, so a
    printed line can never be assigned across a cell boundary. Recognition is
    batched across all detected cell lines; one cell's failure leaves the other
    cells readable.
    """
    if not images:
        return {}
    engine = _get_engine()
    if engine is None:
        return {}
    try:
        from rapidocr.utils.process_img import map_boxes_to_original
    except Exception as exc:  # noqa: BLE001 — rapidocr internals moved
        logger.warning("page text OCR internals unavailable (%s)", exc)
        return {}

    pending: list[tuple[str, Any]] = []
    crops_to_read: list[Any] = []
    try:
        with _engine_lock:
            for key, image in images:
                if image is None or image.size == 0:
                    continue
                prepared, operations = engine.preprocess_img(_to_bgr(image))
                crops, detection = engine.detect_and_crop(prepared, operations)
                if not crops:
                    continue
                line_boxes = map_boxes_to_original(
                    detection.boxes, operations, image.shape[0], image.shape[1]
                )
                for line_box, crop in zip(line_boxes, crops, strict=False):
                    pending.append((key, line_box))
                    crops_to_read.append(crop)
            if not crops_to_read:
                return {}
            recognized = engine.recognize_txt(crops_to_read)
    except Exception as exc:  # noqa: BLE001 — enrichment: degrade to empty
        logger.warning("table cell OCR failed (%s)", exc)
        return {}

    texts = list(getattr(recognized, "txts", None) or [])
    scores = list(getattr(recognized, "scores", None) or [])
    if len(scores) < len(texts):
        scores.extend([0.0] * (len(texts) - len(scores)))
    grouped: dict[str, list[_Entry]] = {}
    for (key, line_box), text, score in zip(pending, texts, scores, strict=False):
        if not text:
            continue
        entry = _line_entry(line_box, str(text), score)
        if entry is not None:
            grouped.setdefault(key, []).append(entry)
    return {key: _read_entry(entries, ()) for key, entries in grouped.items()}


def _read_entry(
    entries: Sequence[_Entry],
    spans: Sequence[Mapping[str, Any]],
    *,
    scale: float = 1.0,
) -> TextRead:
    text = normalise_ocr_text(_assemble(entries, spans, scale=scale))
    scores = [entry.score for entry in entries]
    confidence = min(scores) if scores else (1.0 if spans else 0.0)
    return TextRead(
        text=text, confidence=round(float(confidence), 4), lines=len(entries)
    )


def _spans_by_region(
    molecule_spans: Sequence[Mapping[str, Any]],
) -> dict[str, list[Mapping[str, Any]]]:
    grouped: dict[str, list[Mapping[str, Any]]] = {}
    for span in molecule_spans:
        region_id = str(span.get("region") or "")
        if region_id and str(span.get("token") or ""):
            grouped.setdefault(region_id, []).append(span)
    return grouped


def _token_only(spans: Mapping[str, list[Mapping[str, Any]]]) -> dict[str, str]:
    """What a region reads as when it holds drawings and no prose at all."""
    return {
        region_id: join_lines(
            [str(span["token"]) for span in sorted(items, key=_span_left)]
        )
        for region_id, items in spans.items()
    }


def _span_left(span: Mapping[str, Any]) -> tuple[float, float]:
    box = span.get("bbox") or (0.0, 0.0, 0.0, 0.0)
    return (float(box[1]), float(box[0]))


def _read_page_lines(
    engine: Any,
    image: np.ndarray,
    boxes: Sequence[tuple[str, Sequence[float]]],
    spans: Mapping[str, list[Mapping[str, Any]]],
) -> dict[str, list[_Entry]]:
    """One page-level detection pass; only lines inside a region are recognized."""
    try:
        from rapidocr.utils.process_img import map_boxes_to_original
    except Exception as exc:  # noqa: BLE001 — rapidocr internals moved
        logger.warning("page text OCR internals unavailable (%s)", exc)
        return {}

    arr_bgr = drawings.mask_drawings(
        _to_bgr(image),
        [span["bbox"] for items in spans.values() for span in items],
    )
    page_h, page_w = arr_bgr.shape[:2]

    # The shared engine serves every worker thread, and RapidOCR engines are not
    # documented as thread-safe, so one page's steps hold the lock together.
    try:
        with _engine_lock:
            prepared, operations = engine.preprocess_img(arr_bgr)
            crops, detection = engine.detect_and_crop(prepared, operations)
            if not crops:
                return {}
            line_boxes = map_boxes_to_original(
                detection.boxes, operations, page_h, page_w
            )
            # Recognize only lines whose centre falls inside a layout text
            # region. Every other detected line (structure diagrams, figure
            # labels, reagent text — the source project measured ~38% of a
            # page's lines there) is discarded below anyway, so recognizing it
            # first is pure GPU waste. Detection still runs once on the whole
            # page, which the module docstring records as the fast path.
            keep = [
                index
                for index, line_box in enumerate(line_boxes)
                if _region_for_box(boxes, line_box) is not None
            ]
            if not keep:
                return {}
            recognized = engine.recognize_txt([crops[index] for index in keep])
            line_boxes = [line_boxes[index] for index in keep]
    except Exception as exc:  # noqa: BLE001 — enrichment: degrade to empty
        logger.warning("page text OCR failed (%s)", exc)
        return {}

    texts = list(getattr(recognized, "txts", None) or [])
    scores = list(getattr(recognized, "scores", None) or [])
    if not scores:
        scores = [0.0] * len(texts)

    per_region: dict[str, list[_Entry]] = {}
    # Lengths come from RapidOCR internals; tolerate a mismatch rather than
    # aborting a whole page of enrichment over one stray entry.
    for line_box, text, score in zip(line_boxes, texts, scores, strict=False):
        if not text:
            continue
        region_id = _region_for_box(boxes, line_box)
        if region_id is None:
            continue
        entry = _line_entry(line_box, text, score)
        if entry is not None:
            per_region.setdefault(region_id, []).append(entry)

    return per_region


def _read_missing_regions(
    engine: Any,
    image: np.ndarray,
    boxes: Sequence[tuple[str, Sequence[float]]],
    missing: Sequence[str],
    spans: Mapping[str, list[Mapping[str, Any]]],
) -> dict[str, list[_Entry]]:
    """Read regions the page pass found no line in, from their own upscaled crop.

    The page-level detector drops very small boxes — measured on a real page: a
    paragraph marker alone in its text region produced no line at all, while the
    identical pixels read correctly once cropped and upscaled. Retrying only the
    regions that ended up empty keeps the cost at "one extra pass per dropped
    region" instead of re-reading the page, and any failure still degrades to an
    empty region rather than raising.

    The crop is masked the same way the page was, so a retry cannot read back
    the drawing glyphs the page pass was told to ignore.
    """
    lookup = dict(boxes)
    height, width = image.shape[:2]
    retried: dict[str, list[_Entry]] = {}
    attempted = 0
    errors = 0
    first_error: BaseException | None = None

    for region_id in missing:
        box = lookup.get(region_id)
        if box is None:
            continue
        x0, y0, x1, y1 = (round(float(value)) for value in box)
        x0, y0 = max(0, x0), max(0, y0)
        x1, y1 = min(width, x1), min(height, y1)
        if x1 - x0 < _MIN_BOX_SIDE_PX or y1 - y0 < _MIN_BOX_SIDE_PX:
            continue
        if attempted >= _MAX_REGION_RETRIES:
            break
        attempted += 1
        crop = image[y0:y1, x0:x1]
        upscaled = np.repeat(
            np.repeat(crop, _REGION_RETRY_SCALE, axis=0), _REGION_RETRY_SCALE, axis=1
        )
        region_spans = spans.get(region_id) or ()
        arr_bgr = drawings.mask_drawings(
            _to_bgr(upscaled),
            [
                [
                    float(span["bbox"][0]) - x0,
                    float(span["bbox"][1]) - y0,
                    float(span["bbox"][2]) - x0,
                    float(span["bbox"][3]) - y0,
                ]
                for span in region_spans
            ],
            scale=_REGION_RETRY_SCALE,
        )
        try:
            with _engine_lock:
                output = engine(arr_bgr)
        except Exception as exc:  # noqa: BLE001 — enrichment: degrade to empty
            errors += 1
            first_error = first_error or exc
            logger.debug("region retry failed for %s: %s", region_id, exc)
            if errors >= _MAX_REGION_RETRY_ERRORS:
                break
            continue

        # RapidOCR answers with a ``RapidOCROutput`` (``boxes``/``txts``/``scores``),
        # the same shape the page pass reads from ``recognize_txt``.
        line_boxes = getattr(output, "boxes", None)
        line_texts = getattr(output, "txts", None)
        line_scores = getattr(output, "scores", None)
        if line_texts is not None and line_scores is None:
            line_scores = [0.0] * len(line_texts)
        if line_texts is not None and len(line_scores) < len(line_texts):
            line_scores = list(line_scores) + [0.0] * (
                len(line_texts) - len(line_scores)
            )
        entries: list[_Entry] = []
        for line_box, text, score in zip(
            [] if line_boxes is None else line_boxes,
            [] if line_texts is None else line_texts,
            [] if line_scores is None else line_scores,
            strict=False,
        ):
            if not text:
                continue
            entry = _line_entry(line_box, str(text), score)
            if entry is not None:
                entries.append(entry)
        if entries:
            retried[region_id] = entries

    # One aggregated line per call instead of nothing: a page pass that fails
    # makes every region look missing, and a silently dead retry (the shape of the
    # engine output changed, say) is exactly the failure this log has to surface.
    if errors or attempted < len(missing):
        logger.warning(
            "page text region retry: %d/%d regions attempted, %d recovered, %d errors%s%s",
            attempted,
            len(missing),
            len(retried),
            errors,
            f", first error: {first_error}" if first_error is not None else "",
            f", capped at {_MAX_REGION_RETRIES}"
            if attempted >= _MAX_REGION_RETRIES < len(missing)
            else "",
        )
    return retried


@dataclass(frozen=True)
class _Entry:
    """One recognized line, or one drawing's token, at its place on the page."""

    top: float
    bottom: float
    left: float
    text: str
    score: float = 0.0


def _line_entry(line_box: Any, text: str, score: Any = 0.0) -> _Entry | None:
    """The geometry of one detected line, or ``None`` for an unusable box."""
    box = np.asarray(line_box, dtype=float)
    if box.size == 0:
        return None
    return _Entry(
        top=float(box[:, 1].min()),
        bottom=float(box[:, 1].max()),
        left=float(box[:, 0].min()),
        text=text,
        score=float(score or 0.0),
    )


def _rows(entries: Sequence[_Entry]) -> list[tuple[float, list[_Entry]]]:
    """Group lines into visual rows by vertical overlap, keyed by the row's top.

    The key is the first *line's* top and never changes, so a tall drawing added
    to a row later cannot move that row ahead of the one above it.
    """
    rows: list[tuple[float, list[_Entry]]] = []
    bottom = 0.0
    for entry in sorted(entries, key=lambda item: item.top):
        if rows and entry.top < bottom:
            rows[-1][1].append(entry)
            bottom = max(bottom, entry.bottom)
        else:
            rows.append((entry.top, [entry]))
            bottom = entry.bottom
    return rows


def _place_tokens(
    rows: list[tuple[float, list[_Entry]]], tokens: Sequence[_Entry]
) -> None:
    """Put each drawing on the row it overlaps most; a drawing alone gets its own."""
    for token in tokens:
        best_index, best_overlap = -1, 0.0
        for index, (_top, members) in enumerate(rows):
            overlap = min(max(e.bottom for e in members), token.bottom) - max(
                min(e.top for e in members), token.top
            )
            if overlap > best_overlap:
                best_index, best_overlap = index, overlap
        if best_index >= 0:
            rows[best_index][1].append(token)
        else:
            rows.append((token.top, [token]))


def _assemble(
    entries: Sequence[_Entry],
    spans: Sequence[Mapping[str, Any]],
    *,
    scale: float = 1.0,
) -> str:
    """Join one region's lines, with its drawings' tokens at their own place.

    Without a drawing the raster ``(top, left)`` order is kept verbatim. A
    drawing is taller than a text line, so with one present that order would
    lift it above the prose it sits beside — the region is read row by row
    instead, left to right inside each row.
    """
    if not spans:
        return join_lines(
            [e.text for e in sorted(entries, key=lambda e: (e.top, e.left, e.text))]
        )
    tokens = [
        _Entry(
            top=float(span["bbox"][1]) * scale,
            bottom=float(span["bbox"][3]) * scale,
            left=float(span["bbox"][0]) * scale,
            text=str(span["token"]),
        )
        for span in spans
    ]
    rows = _rows(entries)
    _place_tokens(rows, tokens)
    return join_lines(
        entry.text
        for _top, members in sorted(rows, key=lambda row: row[0])
        for entry in sorted(members, key=lambda item: item.left)
    )


def _region_for_point(
    boxes: Sequence[tuple[str, Sequence[float]]], x: float, y: float
) -> str | None:
    """Return the region id whose box contains ``(x, y)`` (first match wins)."""
    for region_id, box in boxes:
        x0, y0, x1, y1 = (float(value) for value in box)
        if x0 <= x <= x1 and y0 <= y <= y1:
            return region_id
    return None


def _region_for_box(
    boxes: Sequence[tuple[str, Sequence[float]]],
    line_box: Sequence[Sequence[float]],
) -> str | None:
    """Region containing the centre of a detected line box, or ``None``.

    The centre rule is the single definition of "this line belongs to that
    region"; the pre-recognition filter and the final assembly both use it, so
    they can never disagree.
    """
    box = np.asarray(line_box, dtype=float)
    if box.size == 0:
        return None
    center_x = (float(box[:, 0].min()) + float(box[:, 0].max())) / 2
    center_y = (float(box[:, 1].min()) + float(box[:, 1].max())) / 2
    return _region_for_point(boxes, center_x, center_y)


__all__ = [
    "DEFAULT_MODEL_TYPE",
    "DEFAULT_OCR_VERSION",
    "TextRead",
    "join_lines",
    "read_cell_images",
    "read_text_in_boxes",
    "read_text_in_boxes_with_scores",
]
