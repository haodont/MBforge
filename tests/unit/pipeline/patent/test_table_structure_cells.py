"""Structure-column activity tables bind by the drawing each row prints.

Exercises ``bind_table_rows`` (through ``mbforge.service.pipeline.patent
.table_structure_cells``). Geometry and the printed table are ``WO2022111473A1``
p99, a reagent table whose second column draws the compound beside its number.

The token is resolved by the same ownership and page-wide numbering the producer
masked with, so a row gets its own drawing rather than whichever one a positional
sort reaches. Covers the two guards that keep a link from being invented: a row
printing two drawings, and a drawing the table holds but no row names.
"""

from __future__ import annotations

from mbforge.domain.evidence import SourceEvidence
from mbforge.domain.evidence_kind import register_kinds
from mbforge.service.pipeline.layout.labels import kind_vocab
from mbforge.service.pipeline.patent.table_structure_cells import (
    bind_table_rows,
    token_molecules,
)

register_kinds(kind_vocab())

#: WO2022111473A1 p99, as the table channel read it.
TABLE_TEXT = """| S60 | [MOL:0] | (S)-2-(methoxymethyl)pyrrolidine |
| --- | --- | --- |
| S61 | [MOL:1] | morpholine |
| S62 | [MOL:2] | 1-methylpiperazine |
| S63 | [MOL:3] | bis(2-methoxyethyl)amine |
| S64 | [MOL:4] | N,O-dimethylhydroxylamine |
| S65 | [MOL:5] | 2-(2-methoxyethoxy)-N-methylethan-1-amine |
| S66 | [MOL:6] | 3-methoxypyrrolidine |
"""

_TABLE_BBOX = (114.81, 338.32, 479.47, 773.83)
#: The page's drawings, top to bottom — the order the producer numbers them in.
_DRAWINGS = [
    (236.88, 723.60, 305.64, 764.64),
    (256.68, 657.00, 285.84, 707.76),
    (257.04, 580.68, 286.20, 641.88),
    (219.24, 536.04, 322.56, 565.20),
    (250.92, 489.60, 291.60, 518.76),
    (219.60, 442.44, 322.20, 471.24),
    (247.32, 369.72, 294.84, 425.52),
]
_SMILES = ["CC", "CCO", "CCC", "CCN", "CN", "CO", "CS"]


def _page(drawings=None) -> tuple[list[SourceEvidence], dict[str, str]]:
    """The stored evidence for one page, plus each drawing's molecule id."""
    boxes = _DRAWINGS if drawings is None else drawings
    table = SourceEvidence.create(
        doc_id="doc", page=99, bbox=_TABLE_BBOX, raw_text=TABLE_TEXT, kind="tab"
    )
    rows = [table]
    mol_by_evidence: dict[str, str] = {}
    for index, bbox in enumerate(boxes):
        item = SourceEvidence.create(
            doc_id="doc", page=99, bbox=bbox, raw_text="", kind="molecule"
        )
        rows.append(item)
        mol_by_evidence[item.evidence_id] = _SMILES[index % len(_SMILES)]
    return rows, mol_by_evidence


def _readings(table_evidence_id: str, labels: list[str]) -> list[dict]:
    return [
        {
            "measurement_id": f"m{row}",
            "evidence_ids": [table_evidence_id],
            "row_idx": row,
            "metric": "pIC50",
            "value": "7.5",
            "provenance": {"reference_raw": label, "reference_key": label},
        }
        for row, label in enumerate(labels)
    ]


def test_each_reading_row_binds_the_drawing_printed_beside_its_number() -> None:
    rows, mol_by_evidence = _page()
    table = rows[0]
    readings = _readings(
        table.evidence_id, ["S60", "S61", "S62", "S63", "S64", "S65", "S66"]
    )

    bound = bind_table_rows(
        page_rows=rows,
        table_text=TABLE_TEXT,
        table_evidence_id=table.evidence_id,
        mol_by_evidence=mol_by_evidence,
        measurements=readings,
    )

    assert bound == 7
    assert [reading["mol_id"] for reading in readings] == _SMILES


def test_an_unnamed_drawing_does_not_stop_the_named_rows_binding() -> None:
    """A drawing no row names carries an unprinted token; the rest still bind.

    The earlier resolver zipped tokens against drawings by position and refused
    the whole table when the counts disagreed, so one extra drawing lost every
    reading on the page.
    """
    extra = (400.0, 340.0, 460.0, 365.0)  # inside the table, below every row
    rows, mol_by_evidence = _page([*_DRAWINGS, extra])
    table = rows[0]
    readings = _readings(table.evidence_id, ["S60", "S61"])

    mapping = token_molecules(
        page_rows=rows,
        table_evidence_id=table.evidence_id,
        table_text=TABLE_TEXT,
        mol_by_evidence=mol_by_evidence,
    )
    assert len(mapping) == 7

    bound = bind_table_rows(
        page_rows=rows,
        table_text=TABLE_TEXT,
        table_evidence_id=table.evidence_id,
        mol_by_evidence=mol_by_evidence,
        measurements=readings,
    )
    assert bound == 2
    assert [reading["mol_id"] for reading in readings] == ["CC", "CCO"]


def test_a_row_printing_two_drawings_says_nothing_about_which_was_measured() -> None:
    two_per_row = TABLE_TEXT.replace("| S60 | [MOL:0] |", "| S60 | [MOL:0] [MOL:1] |")
    rows, mol_by_evidence = _page()
    table = SourceEvidence.create(
        doc_id="doc", page=99, bbox=_TABLE_BBOX, raw_text=two_per_row, kind="tab"
    )
    readings = _readings(table.evidence_id, ["S60", "S61"])

    bound = bind_table_rows(
        page_rows=[table, *rows[1:]],
        table_text=two_per_row,
        table_evidence_id=table.evidence_id,
        mol_by_evidence=mol_by_evidence,
        measurements=readings,
    )

    assert bound == 1
    assert "mol_id" not in readings[0]
    assert readings[1]["mol_id"] == "CCO"
