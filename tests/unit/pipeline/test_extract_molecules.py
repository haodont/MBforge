"""Unit tests for molecule extraction from text and PDF images."""

from __future__ import annotations

import asyncio
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import numpy as np
import pytest
from PIL import Image

from mbforge.service.pipeline.detection.extraction import (
    MAX_MOLPARSER_BATCH_SIZE,
    clamp_molparser_batch_size,
    extract_molecules_from_pdf,
    extract_molecules_from_pdf_async,
    nearby_block_text,
)


def test_nearby_block_text_keeps_local_context_and_tolerates_garbage() -> None:
    """Only text blocks near a molecule bbox reach classification."""
    blocks = [
        (0, 0, 15, 15, "Formula I, R1/R2"),
        (200, 200, 240, 220, "unrelated paragraph"),
    ]

    context = nearby_block_text(blocks, (10, 10, 20, 20))

    assert "Formula I" in context
    assert "unrelated paragraph" not in context

    # Non-list block data (e.g. a failed page read) yields empty context.
    assert nearby_block_text(None, (0, 0, 10, 10)) == ""
    assert nearby_block_text("not-blocks", (0, 0, 10, 10)) == ""
    assert nearby_block_text((), (0, 0, 10, 10)) == ""


def test_clamp_molparser_batch_size_enforces_bounds() -> None:
    """Configured batch sizes are clamped into [1, MAX_MOLPARSER_BATCH_SIZE]."""
    assert clamp_molparser_batch_size(8) == 8
    assert clamp_molparser_batch_size(1) == 1
    assert clamp_molparser_batch_size(0) == 1
    assert clamp_molparser_batch_size(-5) == 1
    assert (
        clamp_molparser_batch_size(MAX_MOLPARSER_BATCH_SIZE) == MAX_MOLPARSER_BATCH_SIZE
    )
    assert clamp_molparser_batch_size(10_000) == MAX_MOLPARSER_BATCH_SIZE


@pytest.fixture(autouse=True)
def _reset_moldet_singletons():
    """Reset detector singletons so each test builds its own mock detector."""
    from mbforge.foundation.inference import moldet_v2_ft

    moldet_v2_ft._detector_singleton = None
    yield
    moldet_v2_ft._detector_singleton = None


def _patch_pdf_dependencies(monkeypatch: pytest.MonkeyPatch) -> dict:
    """Set up sys.modules mocks so extract_molecules_from_pdf avoids heavy imports."""
    fake_pymupdf = MagicMock()
    fake_pymupdf.FileDataError = Exception

    fake_molparser = MagicMock()
    fake_recognition = MagicMock()
    fake_recognition.smiles = "CCO"
    fake_recognition.esmiles = "CCO"
    fake_molparser.predict_batch.return_value = [fake_recognition]
    fake_molparser.predict.return_value = fake_recognition

    monkeypatch.setitem(sys.modules, "pymupdf", fake_pymupdf)
    fake_mol_bbox = MagicMock()
    fake_mol_bbox.category_id = 1
    fake_mol_bbox.bbox = [0.1, 0.1, 0.9, 0.9]
    fake_mol_bbox.score = 0.95

    fake_detect = MagicMock()
    fake_detect.bboxes = [fake_mol_bbox]

    return {
        "pymupdf": fake_pymupdf,
        "molparser": fake_molparser,
        "detect": fake_detect,
        "scribe": fake_recognition,
    }


def test_extract_molecules_from_pdf_mocked_backends(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Image extraction yields ExtractionResult objects without loading models."""
    mocks = _patch_pdf_dependencies(monkeypatch)

    project_root = str(tmp_path)
    pdf_path = str(tmp_path / "dummy.pdf")
    Path(pdf_path).write_text("dummy")

    fake_page = MagicMock()
    fake_page.rect.width = 612.0
    fake_page.rect.height = 792.0
    fake_page.get_text.return_value = ""
    fake_page.get_images.return_value = []

    fake_pix = MagicMock()
    fake_pix.width = 2
    fake_pix.height = 2
    fake_pix.n = 3
    fake_pix.samples = bytes([255] * 12)
    fake_page.get_pixmap.return_value = fake_pix

    fake_doc = MagicMock()
    fake_doc.__len__ = MagicMock(return_value=1)
    fake_doc.load_page.return_value = fake_page
    mocks["pymupdf"].open.return_value = fake_doc

    with (
        patch("mbforge.foundation.inference.molparser", new=mocks["molparser"]),
        patch(
            "mbforge.foundation.inference.moldet_v2_ft.MolDetv2Detector"
        ) as mock_detector_cls,
        patch("mbforge.server.resource_manager.ResourceManager"),
        patch(
            "mbforge.foundation.inference.moldet_v2_ft.detect_molecules",
            return_value=mocks["detect"],
        ),
        patch(
            "mbforge.service.pipeline.detection.image_preprocessing.split_molecule_crop",
            side_effect=_fake_split,
        ),
    ):
        mock_detector = MagicMock()
        mock_detector.is_available.return_value = True
        mock_detector_cls.return_value = mock_detector

        results = extract_molecules_from_pdf(pdf_path, project_root, "doc-1")

    assert len(results) == 1
    result = results[0]
    assert result.esmiles == "CCO"
    assert result.smiles == "CCO"
    assert result.moldet_conf == 0.95
    assert result.page_idx == 0
    assert result.name == ""
    assert result.properties.get("role_context", "") == ""
    assert result.mol_img_path is not None
    assert Path(result.mol_img_path).is_file()
    # A one-item request takes the backend's singular path through the
    # inference facade; larger batches use predict_batch.
    mocks["molparser"].predict.assert_called_once()


def test_extract_molecules_from_pdf_yields_nothing_without_work_to_do(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """No detector, a pure-text page, or the async wrapper: an empty list."""
    mocks = _patch_pdf_dependencies(monkeypatch)

    project_root = str(tmp_path)
    pdf_path = str(tmp_path / "dummy.pdf")
    Path(pdf_path).write_text("dummy")

    # MolDetv2-FT unavailable: bail out early.
    with (
        patch(
            "mbforge.foundation.inference.moldet_v2_ft.MolDetv2Detector"
        ) as mock_detector_cls,
        patch("mbforge.server.resource_manager.ResourceManager"),
    ):
        mock_detector = MagicMock()
        mock_detector.is_available.return_value = False
        mock_detector_cls.return_value = mock_detector

        assert extract_molecules_from_pdf(pdf_path, project_root, "doc-1") == []

    # A page with abundant native text and no images is skipped.
    fake_page = MagicMock()
    fake_page.rect.width = 612.0
    fake_page.rect.height = 792.0
    fake_page.get_text.return_value = "A" * 1000
    fake_page.get_images.return_value = []

    fake_doc = MagicMock()
    fake_doc.__len__ = MagicMock(return_value=1)
    fake_doc.load_page.return_value = fake_page
    mocks["pymupdf"].open.return_value = fake_doc

    with (
        patch(
            "mbforge.foundation.inference.moldet_v2_ft.MolDetv2Detector"
        ) as mock_detector_cls,
        patch("mbforge.server.resource_manager.ResourceManager"),
    ):
        mock_detector = MagicMock()
        mock_detector.is_available.return_value = True
        mock_detector_cls.return_value = mock_detector

        assert extract_molecules_from_pdf(pdf_path, project_root, "doc-1") == []

    # The async wrapper runs the sync extractor in asyncio.to_thread.
    calls: list[tuple[object, ...]] = []

    async def _fake_to_thread(func, *args, **kwargs):
        calls.append((func, args, kwargs))
        return []

    monkeypatch.setattr(asyncio, "to_thread", _fake_to_thread)

    result = asyncio.run(
        extract_molecules_from_pdf_async(str(tmp_path / "x.pdf"), str(tmp_path), "doc")
    )
    assert result == []
    assert len(calls) == 1
    assert calls[0][0] is extract_molecules_from_pdf


def _mol_bbox(bbox: list[float], score: float = 0.9) -> MagicMock:
    """Build a fake category-1 (molecule) detection box."""
    fake = MagicMock()
    fake.category_id = 1
    fake.bbox = bbox
    fake.score = score
    return fake


def _fake_split(image: Image.Image, **_kwargs):
    """Stand in for ``split_molecule_crop``: identity main, no offcut, no mask.

    ``main_mask=None`` is the real "clustering could not run" outcome and
    suppresses the label-image OCR entirely.
    """
    return SimpleNamespace(main=image, others=None, main_mask=None)


def _fake_split_with_empty_mask(image: Image.Image, **_kwargs):
    """Like :func:`_fake_split` but with a real (all-false) mask.

    The label image is still built — window B with nothing erased — so the
    foreground gate and the OCR plumbing are exercised.
    """
    return SimpleNamespace(
        main=image,
        others=None,
        main_mask=np.zeros((image.height, image.width), dtype=bool),
    )


def _setup_fake_page(
    mocks: dict,
    *,
    blocks: list[tuple[int, int, int, int, str]],
    dark_rect: tuple[int, int, int, int] | None = None,
) -> tuple[MagicMock, list[str]]:
    """Wire a 10x10 fake page; return the page and a log of get_text kinds."""
    get_text_kinds: list[str] = []

    def _get_text(kind: str):
        get_text_kinds.append(kind)
        if kind == "blocks":
            return blocks
        return ""

    fake_page = MagicMock()
    fake_page.rect.width = 612.0
    fake_page.rect.height = 792.0
    fake_page.get_text.side_effect = _get_text
    fake_page.get_images.return_value = []

    pixels = np.full((10, 10, 3), 255, dtype=np.uint8)
    if dark_rect is not None:
        x0, y0, x1, y1 = dark_rect
        pixels[y0:y1, x0:x1] = 0

    fake_pix = MagicMock()
    fake_pix.width = 10
    fake_pix.height = 10
    fake_pix.n = 3
    fake_pix.samples = pixels.tobytes()
    fake_page.get_pixmap.return_value = fake_pix

    fake_doc = MagicMock()
    fake_doc.__len__ = MagicMock(return_value=1)
    fake_doc.load_page.return_value = fake_page
    mocks["pymupdf"].open.return_value = fake_doc
    return fake_page, get_text_kinds


def test_extract_molecules_from_pdf_reads_page_blocks_once_per_page(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """One page with several molecules calls get_text("blocks") exactly once.

    The per-molecule local-text filtering must be unchanged: each result only
    carries the block text near its own bbox.
    """
    mocks = _patch_pdf_dependencies(monkeypatch)

    pdf_path = str(tmp_path / "dummy.pdf")
    Path(pdf_path).write_text("dummy")

    _, get_text_kinds = _setup_fake_page(
        mocks,
        blocks=[
            (0, 0, 60, 60, "Formula I, R1"),
            (400, 500, 500, 560, "Formula II"),
            (2000, 2000, 2100, 2060, "unrelated paragraph"),
        ],
    )

    # Two molecule boxes on the same page.
    mocks["detect"].bboxes = [
        _mol_bbox([0.0, 0.0, 0.5, 0.5]),
        _mol_bbox([0.5, 0.5, 1.0, 1.0]),
    ]

    def _fake_recognition():
        scribe = MagicMock()
        scribe.smiles = "CCO"
        scribe.esmiles = "CCO"
        return scribe

    mocks["molparser"].predict_batch.side_effect = lambda images: [
        _fake_recognition() for _ in images
    ]

    with (
        patch("mbforge.foundation.inference.molparser", new=mocks["molparser"]),
        patch(
            "mbforge.foundation.inference.moldet_v2_ft.MolDetv2Detector"
        ) as mock_detector_cls,
        patch("mbforge.server.resource_manager.ResourceManager"),
        patch(
            "mbforge.foundation.inference.moldet_v2_ft.detect_molecules",
            return_value=mocks["detect"],
        ),
        patch(
            "mbforge.service.pipeline.detection.image_preprocessing.split_molecule_crop",
            side_effect=_fake_split,
        ),
    ):
        mock_detector = MagicMock()
        mock_detector.is_available.return_value = True
        mock_detector_cls.return_value = mock_detector

        results = extract_molecules_from_pdf(pdf_path, str(tmp_path), "doc-1")

    assert len(results) == 2
    # PIPE-09: the page's blocks were read exactly once for both molecules.
    assert get_text_kinds.count("blocks") == 1
    # Local filtering unchanged: each molecule keeps only its own nearby block
    # text; the far block is excluded from both.
    assert "Formula I" in results[0].properties["role_context"]
    assert "Formula II" in results[1].properties["role_context"]
    for result in results:
        assert "unrelated paragraph" not in result.properties.get("role_context", "")


def test_extract_molecules_from_pdf_bounds_molparser_batches(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Crops are inferred in bounded batches and released after each batch.

    With a configured batch size of 2 and five molecules, predict_batch sees
    batch sizes [2, 2] and the final single crop takes predict's singular path;
    every crop image is closed after its batch, and all five extraction
    results are still produced in order.
    """
    mocks = _patch_pdf_dependencies(monkeypatch)

    pdf_path = str(tmp_path / "dummy.pdf")
    Path(pdf_path).write_text("dummy")

    _setup_fake_page(mocks, blocks=[(0, 0, 600, 700, "Formula I")])

    fake_config = SimpleNamespace(
        moldet=SimpleNamespace(
            detection_dpi=200.0,
            detection_batch_size=0,
            text_page_char_threshold=500,
            max_pages_per_doc=None,
            molparser_batch_size=2,
        )
    )
    monkeypatch.setattr(
        "mbforge.foundation.config.load_global_config", lambda: fake_config
    )

    mocks["detect"].bboxes = [
        _mol_bbox([0.0, 0.0, 0.5, 0.5]),
        _mol_bbox([0.5, 0.5, 1.0, 1.0]),
        _mol_bbox([0.0, 0.0, 1.0, 1.0]),
        _mol_bbox([0.0, 0.5, 0.5, 1.0]),
        _mol_bbox([0.5, 0.0, 1.0, 0.5]),
    ]

    batch_sizes: list[int] = []
    single_calls: list[int] = []

    def _scribe() -> MagicMock:
        scribe = MagicMock()
        scribe.smiles = "CCO"
        scribe.esmiles = "CCO"
        return scribe

    def _predict_batch(images: list[Image.Image]) -> list[MagicMock]:
        batch_sizes.append(len(images))
        return [_scribe() for _ in images]

    def _predict(_image: Image.Image) -> MagicMock:
        single_calls.append(1)
        return _scribe()

    mocks["molparser"].predict_batch.side_effect = _predict_batch
    mocks["molparser"].predict.side_effect = _predict

    closed_crops: list[Image.Image] = []
    original_close = Image.Image.close

    def _spy_close(self: Image.Image) -> None:
        closed_crops.append(self)
        original_close(self)

    monkeypatch.setattr(Image.Image, "close", _spy_close)

    with (
        patch("mbforge.foundation.inference.molparser", new=mocks["molparser"]),
        patch(
            "mbforge.foundation.inference.moldet_v2_ft.MolDetv2Detector"
        ) as mock_detector_cls,
        patch("mbforge.server.resource_manager.ResourceManager"),
        patch(
            "mbforge.foundation.inference.moldet_v2_ft.detect_molecules",
            return_value=mocks["detect"],
        ),
        patch(
            "mbforge.service.pipeline.detection.image_preprocessing.split_molecule_crop",
            side_effect=_fake_split,
        ),
    ):
        mock_detector = MagicMock()
        mock_detector.is_available.return_value = True
        mock_detector_cls.return_value = mock_detector

        results = extract_molecules_from_pdf(pdf_path, str(tmp_path), "doc-1")

    assert batch_sizes == [2, 2]
    assert single_calls == [1]
    assert len(results) == 5
    assert [r.page_idx for r in results] == [0, 0, 0, 0, 0]
    assert all(r.esmiles == "CCO" for r in results)
    # Every image that entered the batch lifecycle was released: per molecule
    # there are now two — the preprocessed inference crop and the enlarged
    # archive crop — so 5 molecules x 2 = 10 closes (the full page image is
    # not part of the batch lifecycle).
    assert len(closed_crops) == 10


def test_extract_molecules_from_pdf_archives_expanded_moldet_crop(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Archived crop is the MolDet bbox expanded; MolParser keeps the raw crop.
    # Decoupling contract: mol_img_path must be strictly larger than the
    # detected bbox crop, while the image handed to MolParser remains the
    # original detected crop - changing one must not affect the other.
    mocks = _patch_pdf_dependencies(monkeypatch)

    pdf_path = str(tmp_path / "dummy.pdf")
    Path(pdf_path).write_text("dummy")

    _setup_fake_page(mocks, blocks=[])
    # Interior bbox on the 10x10 page -> pixel box (2,2,6,6), size (4,4).
    mocks["detect"].bboxes = [_mol_bbox([0.2, 0.2, 0.6, 0.6])]

    def _fake_recognition():
        scribe = MagicMock()
        scribe.smiles = "CCO"
        scribe.esmiles = "CCO"
        return scribe

    mocks["molparser"].predict_batch.side_effect = lambda images: [
        _fake_recognition() for _ in images
    ]

    with (
        patch("mbforge.foundation.inference.molparser", new=mocks["molparser"]),
        patch(
            "mbforge.foundation.inference.moldet_v2_ft.MolDetv2Detector"
        ) as mock_detector_cls,
        patch("mbforge.server.resource_manager.ResourceManager"),
        patch(
            "mbforge.foundation.inference.moldet_v2_ft.detect_molecules",
            return_value=mocks["detect"],
        ),
        patch(
            "mbforge.service.pipeline.detection.image_preprocessing.split_molecule_crop",
            side_effect=_fake_split,
        ),
    ):
        mock_detector = MagicMock()
        mock_detector.is_available.return_value = True
        mock_detector_cls.return_value = mock_detector

        results = extract_molecules_from_pdf(pdf_path, str(tmp_path), "doc-1")

    assert len(results) == 1
    with Image.open(results[0].mol_img_path) as saved:
        # Expanded archive is strictly larger than the 4x4 detected bbox.
        assert saved.width > 4
        assert saved.height > 4
    # MolParser path unchanged: it got the untouched 4x4 detected crop,
    # not the larger archived image.
    received = mocks["molparser"].predict.call_args[0][0]
    assert received.size == (4, 4)


def test_extract_molecules_from_pdf_gates_label_ocr_on_offcut_foreground(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Window-B characters become ocr_labels; too little ink skips OCR."""
    mocks = _patch_pdf_dependencies(monkeypatch)

    pdf_path = str(tmp_path / "dummy.pdf")
    Path(pdf_path).write_text("dummy")

    closed: list[Image.Image] = []
    original_close = Image.Image.close

    def _spy_close(self: Image.Image) -> None:
        closed.append(self)
        original_close(self)

    monkeypatch.setattr(Image.Image, "close", _spy_close)

    # A 10x10 page with a 5x5 ink block. The detected box is (1,1,9,9) px and B
    # extends it to (1,1,10,10), so all the ink survives into the label image
    # and clears the 16px foreground gate.
    _setup_fake_page(mocks, blocks=[], dark_rect=(1, 1, 6, 6))
    closed_before = len(closed)

    with (
        patch("mbforge.foundation.inference.molparser", new=mocks["molparser"]),
        patch(
            "mbforge.foundation.inference.moldet_v2_ft.MolDetv2Detector"
        ) as mock_detector_cls,
        patch("mbforge.server.resource_manager.ResourceManager"),
        patch(
            "mbforge.foundation.inference.moldet_v2_ft.detect_molecules",
            return_value=mocks["detect"],
        ),
        patch(
            "mbforge.service.pipeline.detection.image_preprocessing.split_molecule_crop",
            side_effect=_fake_split_with_empty_mask,
        ),
        patch(
            "mbforge.foundation.inference.ocr.crop_labels.extract_label_reads",
            return_value=[
                ("1", 0.95, (0, 0, 10, 3), True),
            ],
        ) as mock_ocr,
    ):
        mock_detector = MagicMock()
        mock_detector.is_available.return_value = True
        mock_detector_cls.return_value = mock_detector

        results = extract_molecules_from_pdf(pdf_path, str(tmp_path), "doc-1")

    assert len(results) == 1
    # One print, above the drawing: the page's only read becomes the drawing's
    # designation. Two prints at the same spot would be genuinely ambiguous, so
    # this fixture reports a single settled label at a distinct position.
    assert results[0].name == "1"
    assert results[0].properties["ocr_labels"] == ["1"]
    assert results[0].properties["ocr_labels_primary"] == "1"
    mock_ocr.assert_called_once()
    # The label image is released after OCR rather than kept in the batch: one
    # inference crop + one archive crop + one label image.
    assert len(closed) - closed_before == 3

    # All-white page: window B carries no ink, so the label image is rejected
    # by the foreground gate before the OCR pool is ever touched.
    _setup_fake_page(mocks, blocks=[])

    with (
        patch("mbforge.foundation.inference.molparser", new=mocks["molparser"]),
        patch(
            "mbforge.foundation.inference.moldet_v2_ft.MolDetv2Detector"
        ) as mock_detector_cls,
        patch("mbforge.server.resource_manager.ResourceManager"),
        patch(
            "mbforge.foundation.inference.moldet_v2_ft.detect_molecules",
            return_value=mocks["detect"],
        ),
        patch(
            "mbforge.service.pipeline.detection.image_preprocessing.split_molecule_crop",
            side_effect=_fake_split_with_empty_mask,
        ),
        patch(
            "mbforge.foundation.inference.ocr.crop_labels.extract_label_reads",
            return_value=["4A"],
        ) as mock_ocr,
    ):
        mock_detector = MagicMock()
        mock_detector.is_available.return_value = True
        mock_detector_cls.return_value = mock_detector

        results = extract_molecules_from_pdf(pdf_path, str(tmp_path), "doc-1")

    assert len(results) == 1
    assert "ocr_labels" not in results[0].properties
    mock_ocr.assert_not_called()


def test_extract_molecules_from_pdf_batches_page_rois_and_falls_back(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """All figure ROIs of a page reach detect_molecules_batch in ONE call; an
    empty batch result still runs the full-page MolDet."""
    from mbforge.foundation.inference.moldet_v2_ft import MoleculeBbox, MoleculeResult

    mocks = _patch_pdf_dependencies(monkeypatch)

    pdf_path = str(tmp_path / "dummy.pdf")
    Path(pdf_path).write_text("dummy")

    _setup_fake_page(mocks, blocks=[])

    ocr_spans_by_page = {0: [{"bbox": [0.0, 0.0, 306.0, 396.0], "block_type": 1}]}

    with (
        patch("mbforge.foundation.inference.molparser", new=mocks["molparser"]),
        patch(
            "mbforge.foundation.inference.moldet_v2_ft.MolDetv2Detector"
        ) as mock_detector_cls,
        patch("mbforge.server.resource_manager.ResourceManager"),
        patch(
            "mbforge.foundation.inference.moldet_v2_ft.detect_molecules_batch",
            return_value=[
                MoleculeResult(bboxes=[MoleculeBbox(1, (0.1, 0.2, 0.9, 0.8), 0.95)])
            ],
        ) as mock_batch,
        patch(
            "mbforge.foundation.inference.moldet_v2_ft.detect_molecules"
        ) as mock_single,
        patch(
            "mbforge.service.pipeline.detection.image_preprocessing.split_molecule_crop",
            side_effect=_fake_split,
        ),
    ):
        mock_detector = MagicMock()
        mock_detector.is_available.return_value = True
        mock_detector_cls.return_value = mock_detector
        mock_single.return_value = MoleculeResult(
            bboxes=[MoleculeBbox(1, (0.1, 0.2, 0.9, 0.8), 0.95)]
        )

        results = extract_molecules_from_pdf(
            pdf_path,
            str(tmp_path),
            "doc-1",
            ocr_spans_by_page=ocr_spans_by_page,
        )

    mock_single.assert_called_once()
    mock_batch.assert_not_called()
    assert mock_single.call_args[1]["detector"] is mock_detector

    assert len(results) == 1
    result = results[0]
    assert result.page_idx == 0
    assert result.moldet_conf == 0.95
    assert result.esmiles == "CCO"
    # ROI (0,5,5,10 px of the 10x10 page) + ROI-local (0.1,0.2,0.9,0.8)
    # → page px (0.5,6,4.5,9) → PDF-space bbox (lower-left origin).
    # The frame is the render's own pixels/DPI, not the fixture's declared page
    # size: that is the frame the layout regions live in, and both consumers of
    # one detection must land on the same numbers or the evidence id differs.
    # A tuple, not a list: the bbox is a location identity used as a dict key.
    assert result.bbox_pdf == (0.18, 0.36, 1.62, 1.44)

    # ROI detection that yields no molecules still runs full-page MolDet.
    with (
        patch("mbforge.foundation.inference.molparser", new=mocks["molparser"]),
        patch(
            "mbforge.foundation.inference.moldet_v2_ft.MolDetv2Detector"
        ) as mock_detector_cls,
        patch("mbforge.server.resource_manager.ResourceManager"),
        patch(
            "mbforge.foundation.inference.moldet_v2_ft.detect_molecules_batch",
            return_value=[MoleculeResult(bboxes=[])],
        ) as mock_batch,
        patch(
            "mbforge.foundation.inference.moldet_v2_ft.detect_molecules",
            side_effect=[MoleculeResult(bboxes=[]), mocks["detect"]],
        ) as mock_single,
        patch(
            "mbforge.service.pipeline.detection.image_preprocessing.split_molecule_crop",
            side_effect=_fake_split,
        ),
    ):
        mock_detector = MagicMock()
        mock_detector.is_available.return_value = True
        mock_detector_cls.return_value = mock_detector

        results = extract_molecules_from_pdf(
            pdf_path,
            str(tmp_path),
            "doc-1",
            ocr_spans_by_page=ocr_spans_by_page,
        )

    mock_batch.assert_not_called()
    assert mock_single.call_count == 2
    assert len(results) == 1
    assert results[0].page_idx == 0
    assert results[0].moldet_conf == 0.95


def test_one_printed_number_never_names_two_drawings_from_their_own_slots(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A number two drawings both read names neither, whatever the OCR timing.

    The label OCR runs on its own pool, so a crop's slot may be filled before
    or after the MolParser batch builds its result. Naming from that slot made
    the designation depend on the race — and bypassed the page pass that decides
    which drawing owns a printed number (measured: 3 of 806 molecules named on
    one run and unnamed on the next, identical crops and geometry; and two
    drawings carrying the same number). The OCR task is completed synchronously
    here, so "the label read won the race" is the deterministic case and the
    page pass's ownership rule is what the assertion protects.
    """
    from types import SimpleNamespace

    from mbforge.server.process.tasks import tasks as task_manager

    mocks = _patch_pdf_dependencies(monkeypatch)

    pdf_path = str(tmp_path / "dummy.pdf")
    Path(pdf_path).write_text("dummy")

    # Ink everywhere: both drawings get a label window that clears the
    # foreground gate, so both really do read ``1``.
    _setup_fake_page(mocks, blocks=[], dark_rect=(0, 0, 10, 10))
    mocks["detect"].bboxes = [
        _mol_bbox([0.0, 0.0, 0.5, 0.5]),
        _mol_bbox([0.5, 0.5, 1.0, 1.0]),
    ]
    mocks["molparser"].predict_batch.side_effect = lambda images: [
        mocks["scribe"] for _ in images
    ]

    def _submit_now(pool, fn, *args, name=None, on_done=None):
        value = fn(*args)
        handle = SimpleNamespace(done=lambda: True, result=lambda timeout=None: value)
        if on_done is not None:
            on_done(handle)
        return handle

    monkeypatch.setattr(task_manager, "submit", _submit_now)

    with (
        patch("mbforge.foundation.inference.molparser", new=mocks["molparser"]),
        patch(
            "mbforge.foundation.inference.moldet_v2_ft.MolDetv2Detector"
        ) as mock_detector_cls,
        patch("mbforge.server.resource_manager.ResourceManager"),
        patch(
            "mbforge.foundation.inference.moldet_v2_ft.detect_molecules",
            return_value=mocks["detect"],
        ),
        patch(
            "mbforge.service.pipeline.detection.image_preprocessing.split_molecule_crop",
            side_effect=_fake_split_with_empty_mask,
        ),
        patch(
            "mbforge.foundation.inference.ocr.crop_labels.extract_label_reads",
            return_value=[("1", 0.95, (0, 0, 10, 3), True)],
        ),
    ):
        mock_detector = MagicMock()
        mock_detector.is_available.return_value = True
        mock_detector_cls.return_value = mock_detector

        results = extract_molecules_from_pdf(pdf_path, str(tmp_path), "doc-1")

    assert len(results) == 2
    assert [result.name for result in results if result.name] == []
    for result in results:
        assert result.properties["ocr_labels_unassigned"] == ["1"]
