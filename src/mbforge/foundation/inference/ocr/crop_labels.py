"""Crop-label OCR — read compound identifiers off molecule crop offcuts.

MolDet crop boxes routinely capture printed labels next to the drawn
structure (compound numbers like ``4A``/``8b``, Roman-style ids like
``II``/``I-1``, group formulas like ``CF3``/``NH``, stereo markers like ``(R)``).
These come from the DBSCAN
"others" image (see the pipeline ``detection.image_preprocessing`` module)
and are read locally with RapidOCR. The engine is selected by
``moldet.ocr_engine``:

- ``onnx`` (default): rapidocr_onnxruntime on CPU.
- ``torch``: rapidocr v3 TORCH engine on CUDA, wrapped in the shared GPU
  gate so it does not race MolDet/MolParser for VRAM.

The engine is created once **per thread** and reused (thread-local), so the
pipeline may read labels concurrently from its bounded OCR pool without
sharing a single non-thread-safe engine. The MolDet-style lifecycle
(singleton / unload / health) is exposed by ``label_reader``.
"""

from __future__ import annotations

import re
import threading
from typing import Any

import numpy as np
from PIL import Image

from mbforge.foundation.inference.ocr.geometry import tight_box
from mbforge.foundation.logger import get_logger

logger = get_logger(__name__)

#: Tuning of the torch label engine, kept as data so a performance baseline
#: records the values it actually measured (``scripts/bench_extract.py``).
#: ``use_cls`` is off because the label window holds upright printed text, so the
#: 0/180 classifier only costs a forward per call and rotates the boxes that
#: ``tight_box`` / ``_isolation_flags`` read; ``det_limit_side_len`` is lowered
#: because the erased label window is small and min-side 736 over-upscales it.
TORCH_ENGINE_TUNING: dict[str, Any] = {
    "use_cls": False,
    "det_limit_side_len": 256,
}

# Process-wide RapidOCR engine. One instance is created on first use and reused
# by every worker thread: RapidOCR loads detection + recognition models, so a
# per-thread engine made a 4-thread pool hold four full copies and pay the
# model load four times. ``_ENGINE_LOCK`` serializes calls into that one
# instance, since a RapidOCR engine is not documented as thread-safe.
_ENGINE = None
_ENGINE_NAME: str | None = None
_ENGINE_LOCK = threading.Lock()

# Compound-identifier whitelist. Patent schemes usually number compounds
# digit-leading (``1a``, ``4A``, ``10B``, ``11-a``), but some use Roman-style
# ids (``I``, ``II``, ``I-1``); everything else OCR
# reads off a crop is structure content (``NH``, ``CF3``, ``N-N``), stereo
# markers (``(R)``, ``(S)`` + mangled variants), R-group placeholders
# (``R1``) or reagent text (``TBAF``) — see the survey over
# tests/moldet_comparison_crops (5123 reads, 267 passed the old shape
# filter, ~all noise).
# ponytail: whitelist still rejects arbitrary letter-leading ids (``A-1``
# style); labels are enrichment only — a miss falls back to existing
# name/SMILES matching.
_IDENTIFIER_PATTERN = re.compile(
    r"^(?:\d+[A-Za-z]?(?:-[A-Za-z0-9]{1,3})?|(?=[IVXLCDM]*[IVX])[IVXLCDM]+(?:-[A-Za-z0-9]{1,3})?)$",
    re.IGNORECASE,
)
_MIN_CONFIDENCE = 0.9


def _engine_name() -> str:
    """Return the configured OCR engine name (``onnx`` or ``torch``)."""
    try:
        from mbforge.foundation.config import load_global_config

        cfg = load_global_config()
        moldet = getattr(cfg, "moldet", None)
        name = getattr(moldet, "ocr_engine", "torch") if moldet is not None else "torch"
        return (name or "torch").lower()
    except Exception:  # noqa: BLE001 - config probe falls back to the default
        return "torch"


def _fallback_enabled() -> bool:
    """Whether an unavailable torch engine may fall back to onnxruntime CPU."""
    try:
        from mbforge.foundation.config import load_global_config

        cfg = load_global_config()
        moldet = getattr(cfg, "moldet", None)
        if moldet is None:
            return True
        return bool(getattr(moldet, "ocr_engine_fallback", True))
    except Exception:  # noqa: BLE001 - config probe falls back to the default
        return True


def _ocr_mode() -> str:
    """Return the configured OCR deployment mode (``inprocess`` or ``daemon``)."""
    try:
        from mbforge.foundation.config import load_global_config

        cfg = load_global_config()
        moldet = getattr(cfg, "moldet", None)
        mode = (
            getattr(moldet, "ocr_mode", "inprocess")
            if moldet is not None
            else "inprocess"
        )
        return (mode or "inprocess").lower()
    except Exception:  # noqa: BLE001 - config probe falls back to the default
        return "inprocess"


def _try_onnx():
    """Return a rapidocr_onnxruntime engine, or ``None`` if the package is missing."""
    try:
        from rapidocr_onnxruntime import RapidOCR

        return RapidOCR()
    except Exception as exc:  # noqa: BLE001 - optional onnx backend missing disables enrichment
        logger.warning(
            "onnxruntime OCR backend unavailable (%s); crop-label OCR disabled", exc
        )
        return None


def _create_engine(name: str, device_id: int = 0):
    """Create the engine for ``name``; returns ``None`` when unavailable.

    - ``torch``: rapidocr v3 TORCH engine on CUDA (the primary, measured fast
      path). If CUDA/torch is unavailable and fallback is enabled AND
      onnxruntime is installed, falls back to onnx.
    - ``onnx``: rapidocr_onnxruntime CPU engine, or ``None`` if the package is
      missing (never forward-falls to torch).

    Never raises for a missing backend — OCR enrichment is allowed to be empty.
    ``device_id`` selects the CUDA device for the torch engine (used by the
    persistent-daemon path so OCR can sit on a dedicated/secondary GPU rather
    than competing with MolDet/MolParser on device 0).

    The torch engine's direction classification and detection min-side come from
    :data:`TORCH_ENGINE_TUNING`; the onnx engine is the package default.
    """
    if name == "torch":
        try:
            import torch

            if torch.cuda.is_available():
                from rapidocr import EngineType, RapidOCR

                return RapidOCR(
                    params={
                        "Global.use_cls": TORCH_ENGINE_TUNING["use_cls"],
                        "Det.limit_side_len": TORCH_ENGINE_TUNING["det_limit_side_len"],
                        "Det.engine_type": EngineType.TORCH,
                        "Cls.engine_type": EngineType.TORCH,
                        "Rec.engine_type": EngineType.TORCH,
                        "EngineConfig.torch.use_cuda": True,
                        "EngineConfig.torch.cuda_ep_cfg.device_id": device_id,
                    }
                )
        except Exception as exc:  # noqa: BLE001 - torch engine init failure falls back to onnx
            logger.warning("torch OCR engine unavailable (%s)", exc)
        if _fallback_enabled():
            onnx_engine = _try_onnx()
            if onnx_engine is not None:
                return onnx_engine
        return None
    return _try_onnx()


def _get_engine():
    """Return the process-wide RapidOCR engine, creating it once on demand.

    Every worker thread shares one engine (see the module-level comment), and
    :func:`run_engine` serializes calls into it.
    """
    global _ENGINE, _ENGINE_NAME
    if _ENGINE is not None:
        return _ENGINE
    with _ENGINE_LOCK:
        if _ENGINE is None:
            name = _engine_name()
            _ENGINE = _create_engine(name)
            _ENGINE_NAME = name
    return _ENGINE


def run_engine(engine, image):
    """Call *engine* on *image* under the shared-engine lock.

    RapidOCR engines are not documented as thread-safe, and there is now one
    shared instance, so concurrent crop-label OCR is serialized here. Returns
    the raw RapidOCR result (the engine's tuple/object output).
    """
    with _ENGINE_LOCK:
        return engine(image)


def engine_name() -> str:
    """The engine name in use (``onnx`` or ``torch``)."""
    if _ENGINE is not None and _ENGINE_NAME:
        return _ENGINE_NAME
    return _engine_name()


def _clear_engines() -> None:
    """Drop the cached engine and its name (unload hook)."""
    global _ENGINE, _ENGINE_NAME
    _ENGINE = None
    _ENGINE_NAME = None


def _is_label(text: str, conf: float) -> bool:
    value = (text or "").strip()
    return conf >= _MIN_CONFIDENCE and _IDENTIFIER_PATTERN.match(value) is not None


def filter_label_texts(reads: list[tuple[str, float]]) -> list[str]:
    """Reduce raw OCR reads to compound-identifier strings.

    Keeps digit-leading and Roman-style identifiers (``4A``, ``8b``, ``II``,
    ``I-1``) above the confidence floor, drops everything else (atom/group
    formulas read off the drawn structure, stereo/R-group markers, prose,
    low-confidence noise). Order preserved, duplicates removed.
    """
    labels: list[str] = []
    for text, conf in reads:
        if not _is_label(text, conf):
            continue
        value = text.strip()
        if value not in labels:
            labels.append(value)
    return labels


def _isolation_flags(boxes: list[tuple[int, int, int, int]]) -> list[bool]:
    """Flag reads that stand alone on their text line.

    A read is *not* isolated when another read's baseline band overlaps it
    (>30% of the smaller height) within 3× its height horizontally — i.e.
    it is part of a longer text line (body prose, next scheme entry) rather
    than a standalone compound-number print.
    # ponytail: heuristic window (3× height); a true number sharing a line
    with prose ("21 is ...") gets demoted — add letter-content checks only
    if a real document hits it.
    """
    flags = [True] * len(boxes)
    for i, (x0, y0, x1, y1) in enumerate(boxes):
        for j, (a0, b0, a1, b1) in enumerate(boxes):
            if i == j:
                continue
            overlap = min(y1, b1) - max(y0, b0)
            if overlap <= 0.3 * min(y1 - y0, b1 - b0):
                continue
            gap = max(a0 - x1, x0 - a1)
            if gap < 3 * (y1 - y0):
                flags[i] = False
                break
    return flags


def _raw_reads(result) -> list:
    """Normalize a RapidOCR result into ``[points, text, conf]`` reads.

    Backends differ in return shape and this must never crash the OCR path:
      - rapidocr_onnxruntime / rapidocr v2 (and v3 when a tuple is still
        returned): a bare reads list ``[[points, text, conf], ...]``, or a
        ``(reads_list, elapse)`` tuple.
      - rapidocr v3 torch: a ``RapidOCROutput`` object with ``.boxes``,
        ``.txts``, ``.scores`` attributes.
    Recognition keys off "all elements are read entries" instead of the tuple
    length: an offcut returning exactly two reads is still a bare reads list,
    not the ``(reads, elapse)`` form. Unknown shapes yield ``[]``.
    """
    if result is None:
        return []

    # Object form: v3 RapidOCROutput (datum: boxes, txts, scores).
    if hasattr(result, "txts") or hasattr(result, "boxes"):
        boxes = result.boxes
        txts = result.txts
        scores = result.scores
        if txts is None or boxes is None or scores is None:
            return []
        return [
            [list(b), str(t), float(c)]
            for b, t, c in zip(boxes, txts, scores, strict=False)
        ]

    # Container form: rebuild a normalized reads list from whatever nests the
    # read entries (bare list, or (reads, elapse) tuple).
    reads = []
    for item in result:
        if _is_read_entry(item):
            reads.append(_unpack_read(item))
        elif isinstance(item, (list, tuple)):
            # Possibly the reads_list inside a (reads, elapse) tuple.
            for inner in item:
                if _is_read_entry(inner):
                    reads.append(_unpack_read(inner))
    return reads


def _is_read_entry(entry) -> bool:
    # A single read is [points, text, conf] where points is a box (list) and
    # text/conf are scalars. A bare reads list or the reads_list inside a
    # (reads, elapse) tuple fails this: its own element[1] is another read's
    # box (a list), not a text string.
    return (
        isinstance(entry, (list, tuple))
        and len(entry) >= 3
        and isinstance(entry[0], (list, tuple))
        and isinstance(entry[1], str)
        and not isinstance(entry[-1], (list, tuple, dict))
    )


def _unpack_read(entry) -> list:
    """Return ``[points, text, conf]`` from a read entry.

    onnxruntime / v2 read shape is ``[points, text, conf]`` but may carry extra
    trailing elements on some offcuts; the tuple-path box is always the first
    element and ``(text, conf)`` the last two, so take them positionally robustly.
    """
    points = list(entry[0])
    text = str(entry[1])
    conf = float(entry[-1])
    return [points, text, conf]


def _label_reads_from_result(
    result,
) -> list[tuple[str, float, tuple[int, int, int, int], bool]]:
    """Post-process raw RapidOCR output into identifier reads.

    Handles both the tuple form (onnxruntime / v2) and the v3 ``RapidOCROutput``
    object. Shared by the in-process path and the OCR daemon so both produce
    identical (``text, conf, bbox, isolated``) results. Never crashes on unknown
    output shapes — labels are enrichment only.
    """
    raw = _raw_reads(result)
    flags = _isolation_flags([tight_box(points) for points, _, _ in raw])
    reads: list[tuple[str, float, tuple[int, int, int, int], bool]] = []
    for (points, text, conf), isolated in zip(raw, flags, strict=True):
        if not _is_label(text, float(conf)):
            continue
        value = text.strip()
        if any(value == seen for seen, _, _, _ in reads):
            continue
        reads.append((value, float(conf), tight_box(points), isolated))
    return reads


def extract_label_reads(
    image: Image.Image,
) -> list[tuple[str, float, tuple[int, int, int, int], bool]]:
    """OCR an "others" image; return identifier-like reads with positions.

    Each read is ``(text, confidence, (x0, y0, x1, y1), isolated)`` where
    the bbox is the tight pixel box on the input image and ``isolated``
    marks standalone prints (false = part of a longer text line). Empty
    list when RapidOCR is unavailable or the engine fails — labels are
    enrichment, never worth failing the extraction.
    """
    try:
        engine = _get_engine()
        if engine is None:
            return []
        arr = np.asarray(image.convert("RGB"))
        if engine_name() == "torch":
            result = run_engine(engine, arr)
        else:
            result, _ = run_engine(engine, arr)
    except Exception as exc:  # noqa: BLE001 — OCR is enrichment; never fail the caller
        logger.warning("Crop-label OCR failed: %s", exc)
        return []
    return _label_reads_from_result(result)
