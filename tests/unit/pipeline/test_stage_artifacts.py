"""Tests for the SQL source-evidence mint and its readers.

Extract is the single producer: it mints ``SourceEvidence`` rows from the
layout regions plus the molecule pass and persists them. There is no branch
artifact, so these tests drive :func:`mint_evidence` and the SQL readers.
"""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path

import pytest

from mbforge.db.source_evidence import persist_source_evidence
from mbforge.domain.evidence import SourceEvidence
from mbforge.domain.molecule import Molecule
from mbforge.domain.types import DetectionSource, ExtractionResult
from mbforge.service.pipeline.artifacts.candidate_cache import (
    load_candidate_cache,
    save_candidate_cache,
)
from mbforge.service.pipeline.artifacts.evidence_join import (
    load_document_evidence,
    mint_evidence,
)
from mbforge.service.pipeline.artifacts.evidence_models import PageFrame
from mbforge.service.pipeline.artifacts.hydration import (
    hydrate_context_from_evidence,
    load_detections,
    load_extracted,
)
from mbforge.service.pipeline.extract.text import (
    ExtractedDocument,
    PageContent,
)
from mbforge.service.pipeline.run.context import PipelineContext

DOC = "doc-artifacts"


def _layout_extracted() -> ExtractedDocument:
    """An Extract document authored by the local layout producer."""
    text_bbox = (1.0, 2.0, 3.0, 4.0)
    chem_bbox = (10.0, 20.0, 30.0, 40.0)
    page = PageContent(
        page_num=1,
        text="Compound 1",
        regions=[
            {
                "region_id": "r0",
                "kind": "text",
                "type": "text",
                "bbox": list(text_bbox),
                "score": 0.9,
                "reading_order": 0,
                "source": "merged",
                "text": "Compound 1",
            },
            {
                "region_id": "r1",
                "kind": "chem",
                "type": "image",
                "bbox": list(chem_bbox),
                "score": 0.8,
                "reading_order": 1,
                "source": "layout_hiro",
                "text": "",
            },
        ],
    )
    return ExtractedDocument(
        raw_text="Compound 1",
        page_count=1,
        parser="layout",
        pages=[page],
        ocr_stats={},
    )


def _candidate() -> Molecule:
    detection = DetectionSource(
        source="image",
        page=0,
        bbox=(10.0, 20.0, 30.0, 40.0),
        image_path="crops/a.png",
        confidence=0.9,
        conf_moldet=0.95,
    )
    return Molecule(
        canonical_smiles="CCO",
        esmiles="CCO<sep>",
        name="EtOH",
        sources=["image"],
        detections=[detection],
        status="pending",
        properties={"ocr_labels": ["4A"]},
    )


def _result(candidate: Molecule | None = None) -> ExtractionResult:
    candidate = candidate or _candidate()
    detection = candidate.detections[0]
    return ExtractionResult(
        smiles=candidate.canonical_smiles,
        esmiles=candidate.esmiles,
        name=candidate.name,
        moldet_conf=detection.conf_moldet,
        bbox_pdf=detection.bbox,
        page_idx=detection.page,
        mol_img_path=detection.image_path,
        properties=dict(candidate.properties),
    )


def _frames() -> list[PageFrame]:
    return [PageFrame(page=1, width=100.0, height=100.0)]


def _archive_crop(tmp_path: Path) -> None:
    crop = tmp_path / "storage" / DOC / "crops" / "a.png"
    crop.parent.mkdir(parents=True, exist_ok=True)
    crop.write_bytes(b"png")


def _mint(
    tmp_path: Path,
    *,
    extracted: ExtractedDocument | None = None,
    results: list[ExtractionResult] | None = None,
) -> list[SourceEvidence]:
    return mint_evidence(
        extracted if extracted is not None else _layout_extracted(),
        _frames(),
        list(results or []),
        doc_id=DOC,
        library_root=tmp_path,
    )


def test_mint_maps_layout_regions_once_in_reading_order(tmp_path: Path) -> None:
    """Typed regions become evidence under their own label, in reading order."""
    evidence = _mint(tmp_path)

    assert {item.kind: item.bbox for item in evidence} == {
        "text": (1.0, 2.0, 3.0, 4.0),
        "chem": (10.0, 20.0, 30.0, 40.0),
    }
    # A region with no recognized text is still a legal row.
    chem = next(item for item in evidence if item.kind == "chem")
    assert chem.raw_text == ""

    # Column order beats the raster order for layout-authored evidence.
    extracted = _layout_extracted()
    left = (10.0, 5.0, 40.0, 15.0)  # left column — later in raster order
    right = (50.0, 10.0, 90.0, 20.0)  # right column — earlier in raster order
    extracted.pages[0].regions = [
        {
            "region_id": "right",
            "kind": "text",
            "type": "text",
            "bbox": list(right),
            "score": 0.9,
            "reading_order": 1,
            "source": "merged",
            "text": "right",
        },
        {
            "region_id": "left",
            "kind": "text",
            "type": "text",
            "bbox": list(left),
            "score": 0.9,
            "reading_order": 0,
            "source": "merged",
            "text": "left",
        },
    ]
    evidence = _mint(tmp_path, extracted=extracted)

    assert [item.bbox for item in evidence] == [left, right]


def test_mint_keeps_one_row_per_location(tmp_path: Path) -> None:
    """A location *is* the evidence ID, so two claims on one box collapse.

    The stronger claim keeps its ``kind``; the loser's content is folded in
    rather than dropped.
    """
    _archive_crop(tmp_path)
    candidate = _candidate()
    candidate.detections[0] = replace(
        candidate.detections[0],
        bbox=(1.0, 2.0, 3.0, 4.0),  # the text region's rect
    )

    evidence = _mint(tmp_path, results=[_result(candidate)])

    locations = [(item.page, item.bbox) for item in evidence]
    assert len(locations) == len(set(locations)), "one row per location"
    assert not any(item.kind == "text" for item in evidence)
    molecule = next(item for item in evidence if item.kind == "molecule")
    assert molecule.raw_text, "the winner keeps content"


def test_layout_region_retyped_to_molecule_never_invents_a_detection(
    tmp_path: Path,
) -> None:
    """A region-only molecule declares a location; overlap never drops content."""
    # No molecule detection backs the region, so its row carries no payload —
    # and its OCR text is structure-drawing noise that must not be mistaken for
    # one. Readers have to skip it rather than decode it as JSON.
    extracted = _layout_extracted()
    extracted.pages[0].regions[1].update(
        {"kind": "molecule", "type": "molecule", "text": "garbage ocr"}
    )

    evidence = _mint(tmp_path, extracted=extracted)
    molecule_rows = [item for item in evidence if item.kind == "molecule"]
    assert len(molecule_rows) == 1
    assert molecule_rows[0].raw_text == "", "a region-only molecule row has no payload"

    persist_source_evidence(tmp_path, evidence)

    assert load_detections(tmp_path, DOC) is None

    # An overlapping claim without content never displaces one that has it: the
    # layout region carries MolDet's own geometry but no payload, and its box
    # never matches the molecule pass' exactly (different render DPI). Letting
    # it win would drop the SMILES.
    _archive_crop(tmp_path)
    overlapped = _layout_extracted()
    overlapped.pages[0].regions[1].update(
        {"kind": "molecule", "type": "molecule", "bbox": [9.5, 19.5, 30.5, 40.5]}
    )
    candidate = _candidate()
    candidate.detections[0] = replace(
        candidate.detections[0], bbox=(10.0, 20.0, 30.0, 40.0)
    )

    evidence = _mint(tmp_path, extracted=overlapped, results=[_result(candidate)])

    molecules = [item for item in evidence if item.kind == "molecule"]
    assert len(molecules) == 1
    assert molecules[0].raw_text, "the content-bearing molecule keeps its payload"
    assert molecules[0].bbox == (10.0, 20.0, 30.0, 40.0)


def test_molecule_evidence_requires_its_crop_and_round_trips_layer_fields(
    tmp_path: Path,
) -> None:
    """A molecule row may not reference a crop that was never archived, and the
    SQL-backed reload keeps Layer 1 and Markush metadata distinct."""
    with pytest.raises(ValueError, match="not archived"):
        _mint(tmp_path, results=[_result()])

    _archive_crop(tmp_path)
    candidate = _candidate()
    candidate.esmiles = "CCO<sep>R1-definition"
    candidate.properties = {"markush": True, "groups": "R1=alkyl"}

    persist_source_evidence(tmp_path, _mint(tmp_path, results=[_result(candidate)]))

    restored, _ = load_detections(tmp_path, DOC)

    assert len(restored) == 1
    assert restored[0].canonical_smiles == "CCO"
    assert restored[0].esmiles == "CCO<sep>R1-definition"
    assert restored[0].properties["markush"] is True
    assert restored[0].properties["groups"] == "R1=alkyl"


def test_evidence_readers_restore_pages_and_hydrate_context(tmp_path: Path) -> None:
    """``load_extracted``/``hydrate_context_from_evidence`` rebuild the context."""
    _archive_crop(tmp_path)
    persist_source_evidence(tmp_path, _mint(tmp_path, results=[_result()]))

    restored = load_extracted(tmp_path, DOC)

    assert restored is not None
    assert restored.parser == "layout"
    assert restored.page_count == 1
    assert restored.pages[0].page_num == 1
    assert "Compound 1" in restored.pages[0].text

    document_md = tmp_path / "storage" / DOC / "document.md"
    document_md.write_text("# T\n", encoding="utf-8")

    ctx = PipelineContext(
        pdf_path=tmp_path / "x.pdf", library_root=tmp_path, doc_id=DOC
    )
    hydrate_context_from_evidence(ctx)

    assert ctx.extracted is not None
    assert ctx.extracted.page_count == 1
    assert len(ctx.candidates) == 1
    assert ctx.candidates[0].properties.get("ocr_labels") == ["4A"]
    assert ctx.document_md_path == document_md

    # A location is mandatory: evidence without a bbox is rejected outright.
    with pytest.raises(ValueError, match="bbox"):
        SourceEvidence.create(
            doc_id=DOC,
            page=1,
            bbox=None,  # type: ignore[arg-type]
            raw_text="legacy",
        )


def test_hydration_reuses_a_cached_candidate_and_fences_it_by_evidence(
    tmp_path: Path,
) -> None:
    """The attempt cache skips the SQL rebuild, but only for the same evidence."""
    _archive_crop(tmp_path)
    persist_source_evidence(tmp_path, _mint(tmp_path, results=[_result()]))
    evidence = load_document_evidence(tmp_path, DOC)
    staging = tmp_path / "storage" / DOC / ".staging"

    cached = _candidate()
    cached.properties["cache_marker"] = True
    cached.detections[0].evidence_id = "ev-cached"
    save_candidate_cache(staging, DOC, evidence, [cached])

    ctx = PipelineContext(
        pdf_path=tmp_path / "x.pdf",
        library_root=tmp_path,
        doc_id=DOC,
        staging_dir=staging,
    )
    hydrate_context_from_evidence(ctx)

    assert ctx.candidates[0].properties["cache_marker"] is True
    assert ctx.candidates[0].detections[0].evidence_id == "ev-cached"

    changed = [replace(evidence[0], evidence_id="ev-other")]
    assert load_candidate_cache(staging, DOC, changed) is None


def _layout_extracted_with_table() -> ExtractedDocument:
    """A layout document whose page carries a masked structure table."""
    extracted = _layout_extracted()
    extracted.pages[0].regions.append(
        {
            "region_id": "t0",
            "kind": "tab",
            "type": "table",
            "bbox": [5.0, 5.0, 95.0, 60.0],
            "score": 0.9,
            "reading_order": 2,
            "source": "merged",
            "text": "| Compound | Structure |\n| --- | --- |\n| 1 | [MOL:0] |",
            "molecule_cells": [
                {
                    "token": "[MOL:0]",
                    "region_id": "m1",
                    "bbox_pdf": [10.0, 20.0, 30.0, 40.0],
                }
            ],
        }
    )
    return extracted


def test_masked_table_cells_keep_the_label_read_from_the_crop(tmp_path: Path) -> None:
    """A masked structure cell reads as its printed number, not a placeholder.

    The layout producer blanks a table's structure drawings before cell OCR, so
    the cell carries ``[MOL:n]``. The molecule pass reads the printed number off
    the crop; minting evidence must fold that number back into the cell so the
    table stays readable and the molecule keeps its row/column position. A
    molecule with no readable label keeps its token rather than inventing one.
    """
    _archive_crop(tmp_path)
    labelled = next(
        item
        for item in _mint(
            tmp_path,
            extracted=_layout_extracted_with_table(),
            results=[replace(_result(), name="4A")],
        )
        if item.kind == "tab"
    )
    assert labelled.raw_text == "| Compound | Structure |\n| --- | --- |\n| 1 | 4A |"
    assert "[MOL:0]" not in labelled.raw_text

    unlabelled_root = tmp_path / "unlabelled"
    _archive_crop(unlabelled_root)
    unlabelled = next(
        item
        for item in _mint(
            unlabelled_root,
            extracted=_layout_extracted_with_table(),
            results=[replace(_result(), name="", properties={})],
        )
        if item.kind == "tab"
    )
    assert "[MOL:0]" in unlabelled.raw_text


def test_one_detection_mints_one_molecule_row_for_both_consumers(
    tmp_path: Path,
) -> None:
    """The mask and the recognizer must land on the same evidence id.

    One MolDet scan feeds two consumers: the layout pass masks the box out of
    text recognition, the molecule pass cuts it into a crop. Evidence identity
    is a hash of the rounded bbox, so when the crop path rounded to integer
    pixels first the two differed by ~0.17 pt at 200 DPI and minted a second,
    empty row — which is what a ``[MOL:n]`` token then resolved to, finding no
    structure. Both now convert through ``normalized_box_to_pdf``.
    """
    from types import SimpleNamespace

    from mbforge.service.pipeline.layout.drawing_tokens import evidence_tokens
    from mbforge.service.pipeline.layout.regions import (
        molecule_regions,
        normalized_box_to_pdf,
    )

    _archive_crop(tmp_path)
    normalized = (0.3981, 0.0919, 0.5137, 0.1406)
    page_px = (1653.0, 2339.0)  # A4 at the 200 DPI the single producer renders
    dpi = 200.0
    region = molecule_regions(
        [SimpleNamespace(bbox=normalized, score=0.9)],
        doc_id=DOC,
        page=1,
        page_size_px=page_px,
        dpi=dpi,
    )[0]
    bbox_pdf = normalized_box_to_pdf(normalized, page_size_px=page_px, dpi=dpi)
    assert tuple(region["bbox_pdf"]) == bbox_pdf

    paragraph = {
        "region_id": "p1",
        "kind": "text",
        "type": "text",
        "bbox": [10.0, 700.0, 500.0, 800.0],
        "reading_order": 0,
        "text": "所述Rb为[MOL:0]其中",
    }
    extracted = ExtractedDocument(
        raw_text="x",
        page_count=1,
        pages=[
            PageContent(
                page_num=1,
                text="x",
                regions=[
                    paragraph,
                    {
                        "region_id": region["region_id"],
                        "kind": "molecule",
                        "type": "molecule",
                        "bbox": list(bbox_pdf),
                        "reading_order": 1,
                        "text": "",
                    },
                ],
            )
        ],
    )
    candidate = _candidate()
    candidate.detections[0] = replace(candidate.detections[0], bbox=bbox_pdf)

    evidence = mint_evidence(
        extracted,
        [PageFrame(page=1, width=595.0, height=842.0)],
        [_result(candidate)],
        doc_id=DOC,
        library_root=tmp_path,
    )

    molecules = [item for item in evidence if item.kind == "molecule"]
    assert len(molecules) == 1, "one drawing, one row"
    assert molecules[0].raw_text, "the row a token resolves to carries the structure"

    tokens = [span for spans in evidence_tokens(evidence).values() for span in spans]
    assert [span.token for span in tokens] == ["[MOL:0]"]
    assert tokens[0].molecule == molecules[0].evidence_id
