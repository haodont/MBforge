"""Stable vocabulary shared by the inference facade and its callers.

The facade owns one proxy per backend capability; the capability names below
are the keys of its call counters, so metrics and future request scheduling
speak the same names instead of re-deriving them from module paths.
"""

from __future__ import annotations

from enum import StrEnum


class InferenceCapability(StrEnum):
    """A process-wide model backend managed by the inference facade."""

    MOLDET = "moldet"
    MOLPARSER = "molparser"
    HIRO_LAYOUT = "hiro_layout"
    OCR_PAGE_TEXT = "ocr_page_text"
    OCR_CROP_LABELS = "ocr_crop_labels"
    OCR_LABEL_READER = "ocr_label_reader"
    #: Vocabulary-constrained caption reader for drawing designations. The
    #: reader only loads weights when a call actually asks for it.
    DESIGNATION_READER = "designation_reader"


CAPABILITIES: tuple[InferenceCapability, ...] = tuple(InferenceCapability)


__all__ = ["CAPABILITIES", "InferenceCapability"]
