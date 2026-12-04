# Contract: mbforge.foundation.inference.ocr.page_text._create_engine
"""Page-text OCR engine device selection."""

from __future__ import annotations

import pytest

from mbforge.foundation.inference.ocr import page_text


@pytest.mark.parametrize("gpu", [True, False])
def test_create_engine_follows_device_capability(monkeypatch, gpu: bool) -> None:
    """A host without CUDA still gets a working engine, on CPU.

    ``use_cuda=True`` makes rapidocr raise ``DeviceConfigError``, which the
    factory swallows into ``None`` — every layout text region then reads as
    empty and cannot become ``SourceEvidence``. The GPU case is asserted too so
    the flag cannot be "fixed" by hardcoding it off.
    """
    import rapidocr

    captured: dict = {}

    class _FakeRapidOCR:
        def __init__(self, params: dict) -> None:
            captured.update(params)

    monkeypatch.setattr(rapidocr, "RapidOCR", _FakeRapidOCR)
    monkeypatch.setattr(page_text, "is_gpu_available", lambda: gpu)

    assert page_text._create_engine() is not None
    assert captured["EngineConfig.torch.use_cuda"] is gpu
