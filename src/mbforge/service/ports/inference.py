"""Inference port consumed by pipeline stages.

Pipeline code depends on this protocol instead of importing the concrete
``moldet`` / ``molparser`` / OCR backends, so the process-wide facade can grow
scheduling and batching without touching call sites. Phase 1 exposes only the
same delegation surface the runtime provider already provided.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any, Protocol

from .runtime import (
    HiroLayoutCapability,
    MoldetCapability,
    MolparserCapability,
    OcrCropLabelsCapability,
    OcrLabelReaderCapability,
    OcrPageTextCapability,
)


class DesignationReaderCapability(Protocol):
    """Vocabulary-constrained caption reader for drawing designations."""

    def get_designation_reader(self) -> Any: ...


class InferencePort(Protocol):
    """The backend surface shared by pipeline stages through one owner."""

    moldet: MoldetCapability
    molparser: MolparserCapability
    hiro_layout: HiroLayoutCapability
    ocr_page_text: OcrPageTextCapability
    ocr_crop_labels: OcrCropLabelsCapability
    ocr_label_reader: OcrLabelReaderCapability
    designation_reader: DesignationReaderCapability

    def read_crop_labels(self, image: Any) -> Any: ...

    def metrics(self) -> dict[str, Any]: ...

    @property
    def call_counts(self) -> Mapping[str, int]: ...

    def reset_counts(self) -> None: ...


__all__ = ["DesignationReaderCapability", "InferencePort"]
