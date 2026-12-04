"""Function under test: ``drawing_labels._refine_caption_names``.

A drawing caption read from a crop loses the series head (`I-58` reads `1-58`) at
every render resolution; the document's prose keeps it. This pass re-reads only
those captions, against a vocabulary the document itself states, and the contracts
pinned here are the ones that make it safe:

- a corrected name keeps the raw read beside it, so a reviewer sees both;
- nothing happens when the document numbers with digits, when the re-read is not
  accepted, or when the label did not come from a crop at all.
"""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest
from PIL import Image

from mbforge.foundation.inference.ocr.designation_decode import DesignationRead
from mbforge.service.pipeline.detection.drawing_labels import _refine_caption_names


class _Reader:
    """Records the vocabulary it is asked for; answers with a scripted read."""

    def __init__(self, read: DesignationRead) -> None:
        self._read = read
        self.calls: list[set[str]] = []

    def read(self, image: np.ndarray, vocabulary: set[str]) -> DesignationRead:
        self.calls.append(set(vocabulary))
        return self._read


class _Pages(list):
    """The layout pages, each exposing the regions ``document_spellings`` reads."""


def _pages(*texts: str) -> _Pages:
    return _Pages(
        [SimpleNamespace(regions=[{"type": "text", "text": text} for text in texts])]
    )


def _result(
    crop: Path, *, label: str, source: str = "crop", name: str = ""
) -> SimpleNamespace:
    return SimpleNamespace(
        name=name,
        mol_img_path=str(crop),
        properties={
            "ocr_labels": [label],
            "ocr_labels_primary": label,
            "label_source": source,
        },
    )


@pytest.fixture
def crop(tmp_path: Path) -> Path:
    path = tmp_path / "label.png"
    Image.new("RGB", (60, 18), (255, 255, 255)).save(path)
    return path


def test_a_flattened_caption_head_is_recovered_and_the_raw_read_is_kept(
    crop: Path,
) -> None:
    reader = _Reader(
        DesignationRead(value="I-58", raw="1-58", accepted=True, confidence=0.9)
    )
    result = _result(crop, label="1-58")

    refined = _refine_caption_names(
        [result], _pages("称取化合物I-58(100mg)，加入DMSO"), reader=reader
    )

    assert refined == 1
    assert result.name == "I-58"
    assert result.properties["ocr_labels"] == ["1-58"]
    assert result.properties["label_source"] == "caption_lexicon"
    # The vocabulary carries the document's own ids plus this caption's series form.
    assert "I-58" in reader.calls[0]


def test_a_digit_numbered_document_is_not_rewritten(crop: Path) -> None:
    reader = _Reader(
        DesignationRead(value="I-58", raw="1-58", accepted=True, confidence=0.9)
    )
    result = _result(crop, label="1-58")

    refined = _refine_caption_names(
        [result], _pages("称取化合物1-58(100mg)"), reader=reader
    )

    assert refined == 0
    assert result.name == ""
    assert reader.calls == []


def test_a_rejected_read_leaves_the_caption_as_it_was(crop: Path) -> None:
    reader = _Reader(
        DesignationRead(value="1-58", raw="1-58", accepted=False, confidence=0.3)
    )
    result = _result(crop, label="1-58")

    refined = _refine_caption_names(
        [result], _pages("称取化合物I-58(100mg)"), reader=reader
    )

    assert refined == 0
    assert result.name == ""
    assert result.properties["ocr_labels"] == ["1-58"]


def test_a_label_the_page_text_printed_is_not_re_read(crop: Path) -> None:
    reader = _Reader(
        DesignationRead(value="I-58", raw="1-58", accepted=True, confidence=0.9)
    )
    result = _result(crop, label="1-58", source="page_text")

    refined = _refine_caption_names(
        [result], _pages("称取化合物I-58(100mg)"), reader=reader
    )

    assert refined == 0
    assert reader.calls == []
