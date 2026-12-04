"""Constraint-decoded drawing labels: the document's designations decide the head.

A caption beside a drawing is a short, context-free token, and the recognizer's
language prior prefers the digit form: on CN121717757A it read 47 of 50 sampled
labels as ``1-58`` while the document numbers compounds ``I-58`` — at every render
resolution up to 600 DPI, so more pixels never helped (measured).

The designation is not free text: it is one of a closed set the document states in
its own prose and entries. So the same weights and the same pixels can be decoded
against that set instead of against the whole character space:

1. greedy CTC gives the raw read, which is always kept;
2. a prefix beam search constrained to a trie of the document's designations gives
   a candidate;
3. the candidate is accepted only when it keeps the raw read's numeric tail — a
   constraint may rewrite the series head, never a digit. Without that guard an
   incomplete vocabulary produces a *plausible wrong* designation (measured: with
   the true id removed, 24 of 24 labels were rewritten into a neighbouring valid
   one); with it, they fall back to the visibly wrong raw read.

Measured on 24 real labels: greedy 12/24 exact, constrained 23/24, and with the
true id ablated the result collapses back to greedy's 12/24 instead of inventing.
"""

from __future__ import annotations

import math
import threading
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from pathlib import Path

import numpy as np

from mbforge.foundation.logger import get_logger

logger = get_logger(__name__)

#: Prefix beam width. The vocabulary is a few hundred ids, so 8 is ample.
_BEAM = 8

#: Recognizer the vocabulary decode runs on: the same PP-OCRv6 rec model the page
#: path uses, so the raw read and the constrained candidate come from one pass.
_REC_ONNX = "PP-OCRv6_rec_small.onnx"
_REC_DICT = "ppocrv6_dict.txt"

_lock = threading.Lock()
_reader: DesignationReader | None = None
_reader_failed = False


@dataclass(frozen=True)
class DesignationRead:
    """One caption read: what to use, what was read, and whether it was corrected."""

    value: str
    raw: str
    accepted: bool
    confidence: float


def _tail(token: str) -> str:
    """The numeric tail of a designation, i.e. everything after the first hyphen."""
    return token.split("-", 1)[1] if "-" in token else ""


def tail_guard(raw: str, candidate: str) -> bool:
    """Whether *candidate* may replace *raw*: same digits, possibly another head."""
    if not raw or not candidate:
        return False
    raw_tail = _tail(raw)
    return bool(raw_tail) and raw_tail == _tail(candidate)


def build_trie(vocabulary: Iterable[str]) -> dict[str, set[str]]:
    """Allowed next characters per prefix, over the closed designation set."""
    trie: dict[str, set[str]] = {}
    for word in vocabulary:
        for index in range(len(word)):
            trie.setdefault(word[:index], set()).add(word[index])
    return trie


def _bump(
    table: dict[str, tuple[float, float]], prefix: str, blank: float, nonblank: float
) -> None:
    """Accumulate blank/non-blank mass for one prefix."""
    current_blank, current_nonblank = table.get(prefix, (0.0, 0.0))
    table[prefix] = (current_blank + blank, current_nonblank + nonblank)


def greedy_decode(probs: np.ndarray, character: Sequence[str]) -> str:
    """CTC greedy: per-frame argmax, repeated frames collapsed, blanks dropped."""
    out: list[str] = []
    previous = -1
    for index in probs.argmax(axis=1):
        if index != previous and index != 0:
            out.append(character[index])
        previous = index
    return "".join(out)


def constrained_decode(
    probs: np.ndarray,
    character: Sequence[str],
    vocabulary: Iterable[str],
    beam: int = _BEAM,
) -> tuple[str, float]:
    """Best vocabulary-valid read and its mean per-frame probability.

    The mean (not the beam's product) is the honest confidence: a product over
    hundreds of frames underflows to zero for every candidate.
    """
    words = {word for word in vocabulary if word}
    if not words:
        return "", 0.0
    trie = build_trie(words)
    index_of: dict[str, int] = {}
    for index, token in enumerate(character):
        index_of.setdefault(token, index)

    beams: dict[str, tuple[float, float]] = {"": (1.0, 0.0)}
    for frame in probs:
        nxt: dict[str, tuple[float, float]] = {}
        for prefix, (p_blank, p_nonblank) in beams.items():
            total = p_blank + p_nonblank
            if total <= 0.0:
                continue
            _bump(nxt, prefix, total * float(frame[0]), 0.0)
            for char in trie.get(prefix, ()):
                char_index = index_of.get(char)
                if char_index is None:
                    continue
                new_prefix = prefix + char
                if prefix and prefix[-1] == char:
                    _bump(nxt, new_prefix, 0.0, p_nonblank * float(frame[char_index]))
                    _bump(nxt, new_prefix, 0.0, p_blank * float(frame[char_index]))
                else:
                    _bump(nxt, new_prefix, 0.0, total * float(frame[char_index]))
        if not nxt:
            break
        beams = dict(
            sorted(nxt.items(), key=lambda item: -(item[1][0] + item[1][1]))[:beam]
        )

    finished = {word: value for word, value in beams.items() if word in words}
    pool = finished or beams
    best = max(pool, key=lambda word: sum(pool[word]))
    confidence = float(probs.max(axis=1).mean()) if probs.size else 0.0
    return best, confidence


def decode_designation(
    probs: np.ndarray,
    character: Sequence[str],
    vocabulary: Iterable[str],
    beam: int = _BEAM,
) -> DesignationRead:
    """Decode one caption: greedy for the record, constrained for the value."""
    raw = greedy_decode(probs, character)
    candidate, confidence = constrained_decode(probs, character, vocabulary, beam=beam)
    if candidate and tail_guard(raw, candidate):
        return DesignationRead(
            value=candidate, raw=raw, accepted=candidate != raw, confidence=confidence
        )
    return DesignationRead(value=raw, raw=raw, accepted=False, confidence=confidence)


def _rapidocr_models_dir() -> Path:
    import rapidocr

    return Path(rapidocr.__file__).parent / "models"


class DesignationReader:
    """The vocabulary-constrained reader: one recognizer pass per caption crop."""

    def __init__(self, onnx_path: Path, dict_path: Path) -> None:
        import onnxruntime as ort

        from mbforge.foundation.inference.device import is_gpu_available

        providers: list[tuple[str, dict] | str] = ["CPUExecutionProvider"]
        if is_gpu_available():
            providers = [("CUDAExecutionProvider", {}), "CPUExecutionProvider"]
        self._session = ort.InferenceSession(str(onnx_path), providers=providers)
        with dict_path.open("rb") as handle:
            lines = [
                line.decode("utf-8").strip("\n").strip("\r\n")
                for line in handle.readlines()
            ]
        # The recognizer's class list: blank first, then the dictionary, then space.
        self.character: list[str] = ["blank", *lines, " "]

    def read(self, image: np.ndarray, vocabulary: Iterable[str]) -> DesignationRead:
        """Decode one RGB caption crop against *vocabulary*."""
        probs = self._probabilities(image)
        return decode_designation(probs, self.character, vocabulary)

    def _probabilities(self, image: np.ndarray) -> np.ndarray:
        """Per-frame character probabilities, in the recognizer's own preprocessing."""
        import cv2

        bgr = np.ascontiguousarray(image[:, :, ::-1])
        height, width = bgr.shape[:2]
        if height == 0 or width == 0:
            return np.zeros((0, len(self.character)), dtype=np.float32)
        target_height = 48
        resized_width = math.ceil(target_height * (width / float(height)))
        resized = cv2.resize(bgr, (resized_width, target_height)).astype("float32")
        resized = resized.transpose((2, 0, 1)) / 255.0
        resized -= 0.5
        resized /= 0.5
        padded = np.zeros((3, target_height, resized_width), dtype=np.float32)
        padded[:, :, :resized_width] = resized
        logits = self._session.run(None, {"x": padded[None, ...]})[0][0]
        shifted = logits - logits.max(axis=1, keepdims=True)
        probs = np.exp(shifted)
        probs /= probs.sum(axis=1, keepdims=True)
        return probs


def get_designation_reader() -> DesignationReader | None:
    """The process-wide reader, or ``None`` when unavailable (labels are enrichment)."""
    global _reader, _reader_failed
    if _reader is not None or _reader_failed:
        return _reader
    with _lock:
        if _reader is None and not _reader_failed:
            try:
                models = _rapidocr_models_dir()
                _reader = DesignationReader(models / _REC_ONNX, models / _REC_DICT)
            except Exception as exc:  # noqa: BLE001 — enrichment, degrade to no reader
                _reader_failed = True
                logger.warning("designation reader unavailable (%s)", exc)
    return _reader


def _clear_reader() -> None:
    """Drop the cached reader (tests / unload hook)."""
    global _reader, _reader_failed
    with _lock:
        _reader = None
        _reader_failed = False
