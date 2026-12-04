"""Function under test: ``designation_decode`` (vocabulary-constrained caption read).

The recognizer flattens the series head of an isolated drawing label (`I-58` reads
`1-58`) at every render resolution, so the fix is the decoder, not the pixels: the
same probabilities are decoded against the closed set of designations the document
states. These tests pin the two rules that decide whether that is safe — the tail
guard, and keeping the raw read whenever the vocabulary cannot be trusted.
"""

from __future__ import annotations

import numpy as np
import pytest

from mbforge.foundation.inference.ocr.designation_decode import (
    decode_designation,
    greedy_decode,
    tail_guard,
)

#: Class list for the synthetic probabilities: blank first, then the glyphs used.
_CHARACTER = ["blank", "I", "1", "l", "-", "2", "5", "8", "9"]


def _probs(spelling: str, head_confidence: float = 0.55) -> np.ndarray:
    """Per-frame probabilities that spell *spelling* one glyph per frame.

    The series head is deliberately ambiguous: the glyph is `1` (argmax) while `I`
    keeps a real share of the mass, which is what the recognizer's prior does on a
    real caption.
    """
    frames = []
    for glyph in spelling:
        frame = np.zeros(len(_CHARACTER), dtype=np.float32)
        index = _CHARACTER.index(glyph)
        head = glyph in ("1", "I", "l")
        frame[index] = head_confidence if head else 0.9
        if head:
            frame[_CHARACTER.index("I")] += 1.0 - head_confidence
            frame /= frame.sum()
        else:
            frame[index] = 1.0
        frames.append(frame)
    return np.stack(frames)


def test_the_vocabulary_decides_the_series_head_and_the_raw_read_is_kept() -> None:
    probs = _probs("1-58")

    assert greedy_decode(probs, _CHARACTER) == "1-58"

    read = decode_designation(probs, _CHARACTER, {"I-58", "I-59"})

    assert read.value == "I-58"
    assert read.accepted is True
    assert read.raw == "1-58"
    assert read.confidence > 0


def test_a_vocabulary_without_the_answer_falls_back_to_the_visibly_wrong_read() -> None:
    """An incomplete vocabulary must not produce a plausible wrong designation."""
    probs = _probs("1-58")

    read = decode_designation(probs, _CHARACTER, {"I-59"})

    # The candidate keeps the vocabulary's tail, not the read's, so the guard refuses.
    assert read.value == "1-58"
    assert read.accepted is False


def test_the_tail_guard_allows_only_the_head_to_change() -> None:
    assert tail_guard("1-58", "I-58") is True
    assert tail_guard("-2", "I-2") is True
    assert tail_guard("l-233-A", "I-233-A") is True
    assert tail_guard("1-58", "I-59") is False
    # No digits to hold on to: nothing may be "corrected".
    assert tail_guard("II", "I-2") is False
    assert tail_guard("", "I-2") is False


@pytest.mark.parametrize("vocabulary", [set(), {"no-designations-here"}])
def test_an_empty_or_unrelated_vocabulary_leaves_the_read_alone(
    vocabulary: set[str],
) -> None:
    probs = _probs("1-58")

    read = decode_designation(probs, _CHARACTER, vocabulary)

    assert read.value == "1-58"
    assert read.accepted is False
