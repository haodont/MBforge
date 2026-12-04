"""A printed spectrum inherits the example section that prints it.

Exercises ``extract_characterization`` (through
``mbforge.service.pipeline.patent.rules.characterization``): an English filing
heads the section that prepares a compound with ``Example S01`` and prints that
compound's LC-MS below the heading, without a product phrase this parser
understands. The mass line must still be owned by the section — and must stay
unowned when the section's page prints more than one structure, because then a
product and its intermediates share the page and a mass could be bound to the
wrong one.

Covers: the ``printed_ms_unowned`` gap that blocks mass-based adjudication on
WO/US documents (d4be700e6b54 28/28, 5a66ab3bd92d 65/65 unowned).
"""

from __future__ import annotations

from mbforge.domain.evidence import SourceEvidence
from mbforge.domain.molecule import Molecule
from mbforge.domain.types import DetectionSource
from mbforge.service.pipeline.patent.rules.characterization import (
    extract_characterization,
)

MS_LINE = "[0168] LC-MS, M/Z(ESI): 271.1 [M+H]+"


def _evidence() -> list[SourceEvidence]:
    heading = SourceEvidence.create(
        doc_id="doc",
        page=68,
        bbox=(10.0, 10.0, 90.0, 20.0),
        raw_text="Example S01",
        kind="sec",
        reading_order=0,
    )
    body = SourceEvidence.create(
        doc_id="doc",
        page=68,
        bbox=(10.0, 30.0, 90.0, 40.0),
        raw_text=MS_LINE,
        kind="text",
        reading_order=1,
    )
    return [heading, body]


def _candidate(page: int, smiles: str) -> Molecule:
    return Molecule(
        mol_id=smiles,
        canonical_smiles=smiles,
        smiles=smiles,
        properties={"structure_role": "complete"},
        detections=[
            DetectionSource(
                source="image",
                page=page - 1,
                bbox=(10.0, 50.0, 90.0, 90.0),
                evidence_id=f"mol-{page}-{smiles}",
            )
        ],
    )


def test_spectrum_inherits_the_example_section_that_prints_it():
    items = extract_characterization(
        _evidence(), "doc", [_candidate(68, "CCc1c(C(C)CC)nc2[nH]c3ccccc3n2c1=O")]
    )

    assert [item["label_key"] for item in items] == ["S01"]
    assert items[0]["attribution"] == "resolved"


def test_spectrum_in_a_section_with_several_structures_stays_unowned():
    items = extract_characterization(
        _evidence(),
        "doc",
        [_candidate(68, "CCO"), _candidate(68, "CCC")],
    )

    assert [item["label_key"] for item in items] == [""]
    assert items[0]["attribution"] == "unresolved"
