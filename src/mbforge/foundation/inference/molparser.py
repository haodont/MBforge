"""MolParser-Mobile-V2 backend — chemical structure image → E-SMILES 2.0.

Wraps the MolParser-Mobile-V2 recognition model (transformers custom
``MolParserVisionEncoderDecoderModel``, trust_remote_code) to convert molecule
crops into MBForge's three-layer representation:

- ``ExtractionResult.smiles``  — Layer 1 plain SMILES（RDKit 可解析）
- ``ExtractionResult.esmiles`` — Layer 2 full E-SMILES（``SMILES<sep>EXTENSION``）

V1 → V2: the checkpoint repo, not this module, carries the interface. The
deltas that matter here:

- input 224 → 384 and the timm tower ``vit_tiny_r_s16_p8_384``: read from
  ``preprocessor_config.json`` / ``config.json``, so nothing has to be passed
  in — but the ``timm`` version must know that architecture name.
- decoder budget 256 → 384 (``generation_config.json``). ``recognize`` hands
  ``max_length`` to ``generate()``, which *overrides* that file, so
  :func:`_generation_max_length` reads it back and passes it explicitly.
- ``use_cache`` true → false in the checkpoint config. Speed only: 60 crops
  decoded byte-identically with the cache on and off, and the recognizer
  hardcodes ``use_cache=True``, so the flag is left alone.
- E-SMILES 2.0 tags: ``<d>i:<dum></d>`` replaces ``<a>i:<dum></a>``, and
  ``<s>``/``<g>``/``<v>``/``<x>`` join ``<a>``/``<r>``. MBForge stores that tail
  verbatim as ``esmiles`` and never parses it, so the tags are inert here;
  ``parse_markush`` works from the plain SMILES' ``*`` atoms instead.
- ``markush`` narrows: a bare ``<d>`` no longer sets it; ``<r>`` or an
  unresolved label does. ``sru`` (whole-molecule repeat) is a *second* flag;
  polymers are out of MBForge's scope, so it is dropped on purpose — see the
  note in :func:`_result_from_caption`.

The model is loaded lazily on first request; ``predict`` and ``predict_batch``
expose synchronous entry points routers can call without blocking the event
loop. When weights are missing, ``load`` auto-fetches them on first use via
``ResourceManager.ensure("molparser")`` (ModelScope-first, HuggingFace
fallback), mirroring the moldet self-ensure path.
"""

from __future__ import annotations

import contextlib
import json
import os
import threading
from collections.abc import Iterator

import numpy as np
from PIL import Image

from mbforge.domain.types import ExtractionResult
from mbforge.foundation.inference.device import is_gpu_available
from mbforge.foundation.inference.load_guard import LoadGuard
from mbforge.foundation.logger import get_logger

logger = get_logger(__name__)

# ``transformers`` draws a tqdm bar while loading weights, and tqdm flushes
# ``sys.stderr`` from its status printer. A backend whose stderr handle is gone
# raises OSError there, which used to cost the whole model for no reason (see
# ``_flushable_stderr``). The bars are noise in a server process anyway.
os.environ.setdefault("HF_HUB_DISABLE_PROGRESS_BARS", "1")
os.environ.setdefault("TRANSFORMERS_VERBOSITY", "error")


def _configure_module_cache() -> None:
    """Point ``HF_MODULES_CACHE`` at a writable directory beside the weights.

    ``transformers`` materialises the checkpoint's own modeling code
    (``trust_remote_code``) into ``HF_MODULES_CACHE`` before ``AutoProcessor``
    can build anything. That default lives under the user profile
    (``~/.cache/huggingface/modules``), which a restricted backend process may
    be unable to create: the load then dies inside
    ``create_dynamic_module`` with ``PermissionError: [WinError 5]`` and every
    crop comes back empty. Keep the module cache inside the library, next to
    the weights, where the loading process can write. An explicitly configured
    value always wins.
    """
    if os.environ.get("HF_MODULES_CACHE"):
        return

    from mbforge.foundation.paths import get_model_cache_path

    try:
        cache = get_model_cache_path() / ".hf-modules"
        cache.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        logger.warning(
            "transformers module cache directory unavailable, keeping default: %s",
            exc,
        )
        return
    os.environ["HF_MODULES_CACHE"] = str(cache)


_configure_module_cache()

_MODEL = None
_AVAILABLE: bool = False
_ERROR: str = ""
_LOAD_LOCK = threading.Lock()
# One process-wide model instance is reused by every task. ``transformers``
# ``generate`` is not guaranteed thread-safe, so all inference goes through
# this lock: the model is loaded once and calls are serialized in-process.
_INFER_LOCK = threading.Lock()
#: A failed load (e.g. weights missing and downloads blocked) must not be
#: retried once per crop — see ``load_guard``.
_GUARD = LoadGuard("MolParser-Mobile-V2")

#: Used when a checkpoint ships no readable ``generation_config.json``. V2's own
#: file says 384 (V1: 256); the number is read from the checkpoint so a future
#: release with a longer budget cannot be silently truncated by this module.
_DEFAULT_MAX_LENGTH = 384


def _strip_trailing_sep(esmiles: str) -> str:
    """MolParser 的 ``esmi`` 对无标签分子追加孤立 ``<sep>``；MBForge 规范
    要求无扩展时退化为纯 SMILES，故剥离尾部 ``<sep>``。"""
    return esmiles[:-5] if esmiles.endswith("<sep>") else esmiles


def _generation_max_length(model_path: str | os.PathLike[str]) -> int:
    """The checkpoint's own decoder budget, for :meth:`recognize` to honour.

    ``MolParserRecognizer.recognize`` passes ``max_length`` to ``generate()``,
    which overrides the checkpoint's ``generation_config.json``; its own default
    of 256 is smaller than V2's 384 and truncates long E-SMILES tails without
    raising. Reading the file keeps the number with the checkpoint. A missing or
    malformed file falls back to :data:`_DEFAULT_MAX_LENGTH`.
    """
    path = os.path.join(os.fspath(model_path), "generation_config.json")
    try:
        with open(path, encoding="utf-8") as handle:
            value = json.load(handle).get("max_length")
    except (OSError, ValueError):
        return _DEFAULT_MAX_LENGTH
    return value if isinstance(value, int) and value > 0 else _DEFAULT_MAX_LENGTH


def _checkpoint_signature(model: object) -> str:
    """One-line identity of the loaded checkpoint (name + input size).

    The settings allow overriding the model directory, which is how a V1
    checkpoint can come back without anyone noticing; the load log states which
    one the process actually holds.
    """
    config = getattr(getattr(model, "model", None), "config", None)
    encoder = getattr(config, "encoder", None)
    return "{} (input {})".format(
        getattr(config, "model_name", "?"),
        getattr(encoder, "model_input_size", "?"),
    )


def _flushable_stderr() -> contextlib.AbstractContextManager[None] | None:
    """Return a guard that substitutes a sink when ``sys.stderr`` is broken.

    ``transformers`` builds a ``tqdm`` bar while it loads the weights, and
    ``tqdm`` flushes ``sys.stderr`` from its status printer. A process whose
    stderr handle is closed (a backend spawned with its stderr redirected and
    the pipe already gone) raises ``OSError: [Errno 22] Invalid argument``
    inside ``from_pretrained``, so the whole model fails to load for a reason
    that has nothing to do with the weights. Measured on CN120118069A: the load
    failed that way, every crop then produced an empty SMILES, and Extract
    still reported success.

    Probing the handle is cheap and only affects this load.
    """
    import sys

    stream = sys.stderr
    if stream is None:
        return None
    try:
        stream.flush()
    except (OSError, ValueError):
        return _sink_stderr()
    return None


@contextlib.contextmanager
def _sink_stderr() -> Iterator[None]:
    """Point ``sys.stderr`` at a throwaway buffer for the duration of a load."""
    import io
    import sys

    original = sys.stderr
    sys.stderr = io.StringIO()
    try:
        yield
    finally:
        sys.stderr = original


def load(device: str | None = None) -> None:
    """Lazy-load the MolParser-Mobile-V2 model (thread-safe).

    A failed attempt is remembered, so an unavailable model is not re-downloaded
    and re-loaded on every subsequent call (see ``load_guard``). Call
    :func:`unload` to clear that memory and force a fresh attempt.
    """
    global _MODEL, _AVAILABLE, _ERROR
    if _MODEL is not None:
        return
    if not _GUARD.should_attempt():
        return
    with _LOAD_LOCK:
        if _MODEL is not None:
            return
        if not _GUARD.should_attempt():
            return

        logger.info("Loading MolParser-Mobile-V2 model...")
        try:
            from mbforge.foundation.inference.assets import get_resource_resolver

            resolver = get_resource_resolver()
            path = resolver.get_molparser_path()
            if path is None:
                # Auto-fetch weights on first use when missing, mirroring
                # moldet's self-ensure. ensure() is idempotent and a fast
                # no-op when the weights are already present.
                logger.info(
                    "MolParser-Mobile-V2 weights missing; auto-downloading "
                    "(ModelScope UniParser/MolParser-Mobile-V2, HF fallback)..."
                )
                resolver.ensure("molparser")
                path = resolver.get_molparser_path()
            if path is None:
                from mbforge.foundation.paths import get_model_cache_dir

                _AVAILABLE = False
                _ERROR = (
                    "MolParser-Mobile-V2 model not found after auto-download "
                    "(check network / ModelScope). Place model files in "
                    f"{get_model_cache_dir()}/MolParser-Mobile-V2/ or retry "
                    "download from Settings."
                )
                _GUARD.record_failure(_ERROR)
                logger.warning(_ERROR)
                return

            logger.info("MolParser model path: %s", path)
            logger.info(
                "MolParser module cache: %s",
                os.environ.get("HF_MODULES_CACHE", "<transformers default>"),
            )
            dev = device or ("cuda" if is_gpu_available() else "cpu")
            logger.info("Loading MolParser on device: %s", dev)

            # Initialize CUDA context in the loading thread to avoid issues
            # when the model is first used in a different worker thread.
            if dev == "cuda":
                import torch

                logger.info("Initializing CUDA context for MolParser")
                dummy_tensor = torch.zeros(1, 1).cuda()
                del dummy_tensor
                torch.cuda.synchronize()
                logger.info("CUDA context initialized")

            from molparser.models.runtime import MolParserRecognizer

            # The decoder budget belongs to the checkpoint; hand it over
            # explicitly, because ``recognize`` would otherwise pin its own 256.
            max_length = _generation_max_length(path)

            # A broken stderr must not cost the model: transformers' progress
            # bar flushes it while loading weights (see _flushable_stderr).
            guard = _flushable_stderr()
            if guard is None:
                _MODEL = MolParserRecognizer(
                    str(path), device=dev, max_length=max_length
                )
            else:
                with guard:
                    _MODEL = MolParserRecognizer(
                        str(path), device=dev, max_length=max_length
                    )
            _AVAILABLE = True
            _GUARD.record_success()
            logger.info(
                "MolParser loaded on %s: %s, max_length %s",
                dev,
                _checkpoint_signature(_MODEL),
                max_length,
            )
        except Exception as exc:
            _ERROR = str(exc)
            _AVAILABLE = False
            _GUARD.record_failure(str(exc))
            logger.exception("MolParser-Mobile-V2 load failed: %s", exc)


def unload() -> None:
    """Release model and clear the failure cooldown (allows a fresh attempt)."""
    global _MODEL, _AVAILABLE, _ERROR
    _MODEL = None
    _AVAILABLE = False
    _ERROR = ""
    _GUARD.reset()


def health() -> dict[str, str]:
    return {
        "status": "ready" if _AVAILABLE else ("error" if _ERROR else "loading"),
        "error": _ERROR,
    }


def _result_from_caption(caption: str) -> ExtractionResult:
    """postprocess 原始 caption → Layer1 smiles + Layer2 esmiles."""
    from molparser.utils import postprocess_caption

    pp = postprocess_caption(caption) or {}
    markush = pp.get("markush") is True
    # ``sru`` is deliberately dropped: polymers are out of MBForge's scope, and
    # an SRU drawing is classified ``fragment``/``scaffold`` from its ``*`` atoms
    # either way, so persisting the flag would add a property no reader consumes.
    properties = {"markush": markush}
    if markush:
        properties["groups"] = pp.get("groups", "")
    return ExtractionResult(
        esmiles=_strip_trailing_sep(pp.get("esmi") or ""),
        smiles=pp.get("smi") or "",
        properties=properties,
    )


def _error_result(error: str) -> ExtractionResult:
    return ExtractionResult(
        esmiles="",
        smiles="",
        properties={"error": error},
    )


def predict(image: Image.Image | np.ndarray) -> ExtractionResult:
    """Predict a single crop.

    Delegates to :func:`predict_batch`: the load guard, the ndarray conversion
    and the failure contract live in one place, and a one-image batch costs the
    same call as the single-image path used to.
    """
    return predict_batch([image])[0]


def predict_batch(
    images: list[Image.Image | np.ndarray],
) -> list[ExtractionResult]:
    """Predict a batch of crops in a single backend call."""
    # Lazy-load model on first use
    if _MODEL is None:
        load()
    if not _AVAILABLE or _MODEL is None:
        error = _ERROR or "model not available"
        return [_error_result(error) for _ in images]

    try:
        pil_images: list[Image.Image] = []
        for image in images:
            if isinstance(image, np.ndarray):
                image = Image.fromarray(image)
            pil_images.append(image)
        with _INFER_LOCK:
            captions = _MODEL.recognize(pil_images)
            confs = _confidence_scores(pil_images, captions)
        results = [_result_from_caption(caption) for caption in captions]
        for result, conf in zip(results, confs, strict=True):
            if conf is not None:
                result.properties["rec_conf"] = conf
        return results
    except Exception as exc:  # noqa: BLE001 - batch predict degrades to per-image error results
        logger.warning("MolParser predict_batch failed: %s", exc)
        return [_error_result(str(exc)) for _ in images]


def _confidence_scores(
    images: list[Image.Image], captions: list[str]
) -> list[float | None]:
    """Optional recognition-confidence enrichment; never fails the batch."""
    from mbforge.foundation.inference import confidence_head

    bundle = confidence_head.get_head()
    if bundle is None:
        return [None] * len(captions)
    try:
        # Caller holds _INFER_LOCK: the recognizer's model is not thread-safe.
        return confidence_head.score_captions(
            _MODEL.model, _MODEL.processor, images, captions, bundle
        )
    except Exception as exc:  # noqa: BLE001 - enrichment degrades to absent confidence
        logger.warning("MolParser confidence scoring failed: %s", exc)
        return [None] * len(captions)
