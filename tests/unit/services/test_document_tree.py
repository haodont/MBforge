"""Tests for the compressed document catalog.

The strings are copied from the real corpus, not invented:

* CN120329282A p48/p49 — 实施例1 / 实施例2 headings;
* CN120118069A p98 — ``[0601]表1MRGPRX2钙流试验结果`` and its activity table;
* CN120118069A p88 — 实施例21 heading whose section span contains p98;
* US20240366606A1 p2 — ``FIG. 1A`` beside its figure;
* IL292693A p5 — the English ``Table 1`` prose that must stay a paragraph;
* CN119504738A p124/p125 — caption at the bottom, table at the top next page;
* US20250289792A1 p70/p71 — ``Table 1 lists…`` prose before a table;
* US20210128561A1 p28 — bare ``TABLE`` label above its table;
* US20220401435A1 p6 — ``FIG. 3G``/``FIG. 3H`` inside a two-panel image grid.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from mbforge.domain.evidence import SourceEvidence
from mbforge.domain.evidence_kind import (
    IMAGE,
    MOLECULE,
    TABLE,
    TEXT,
    register_kinds,
)
from mbforge.service.pipeline.patent.artifact import (
    PatentFactsArtifact,
    PatentSectionModel,
)
from mbforge.service.use_cases.documents import document_tree

register_kinds(
    {
        "text": TEXT,
        "tab": TABLE,
        "figcx": IMAGE,
        "molecule": MOLECULE,
        "figno": TEXT,
    }
)

DOC = "8cb5ee26"

TITLE_1 = (
    "实施例1：N-((1R,3S)-3-((6-氯-2-(三氟甲基)喹啉-4-基)氨基)环己基)"
    "-1-(2-(甲基磺酰基)乙基)-1H-吡唑-4-甲酰胺三氟乙酸盐(化合物1)的制备"
)
TITLE_2 = (
    "实施例2：3-氯-N-((1R,3S))-3-((6-氯-2-三氟甲基))喹啉-4-基)氨基)环己基)"
    "-1-(2-(甲磺酰基)乙基)-1H-吡唑-4-甲酰胺(化合物5)的制备"
)
TITLE_21 = (
    "实施例21：N-((1R,3S)-3-((7-氯-4-氧代-3-(2,2,2-三氟乙基)-3,4-二氢酞嗪-1-基)"
    "氨基)环己基)-1-甲基-1H-吡唑-4-甲酰胺(化合物24A)的制备"
)
TABLE_CAPTION = "[0601]表1MRGPRX2钙流试验结果"
TABLE_TEXT = "| 化合物 | IC50(nM) |\n| --- | --- |\n| 化合物22A | B |"
FIGURE_CAPTION = "FIG. 1A"
TABLE_PROSE = (
    "33. The compound of any of the preceding claims, wherein the compound "
    "selected from the Compounds in Table 1 herein, or a stereoisomer, solvates, "
    "tautomers, or pharmaceutically acceptable salts thereof."
)


def _row(
    page: int,
    raw_text: str,
    kind: str,
    bbox: tuple[float, float, float, float],
    order: int,
) -> SourceEvidence:
    return SourceEvidence.create(
        doc_id=DOC,
        page=page,
        raw_text=raw_text,
        kind=kind,
        bbox=bbox,
        reading_order=order,
    )


def _fixture() -> tuple[PatentFactsArtifact, list[SourceEvidence]]:
    figure = _row(2, "", "figcx", (90.3, 391.9, 249.9, 618.2), 0)
    figure_label = _row(2, FIGURE_CAPTION, "figno", (93.3, 598.5, 146.8, 613.6), 1)

    heading_1 = _row(48, TITLE_1, "text", (74.0, 700.0, 500.0, 720.0), 0)
    prose = _row(48, TABLE_PROSE, "text", (74.0, 620.0, 500.0, 670.0), 1)
    table_1 = _row(48, TABLE_TEXT, "tab", (74.0, 540.0, 296.0, 610.0), 2)

    heading_2 = _row(49, TITLE_2, "text", (74.0, 700.0, 500.0, 720.0), 0)
    paragraph_2 = _row(
        49,
        "取化合物5(100mg)溶于二氯甲烷，加入三乙胺，室温搅拌。",
        "text",
        (74.0, 600.0, 500.0, 660.0),
        1,
    )

    heading_21 = _row(88, TITLE_21, "text", (74.0, 700.0, 500.0, 720.0), 0)
    caption_21 = _row(98, TABLE_CAPTION, "text", (74.0, 690.0, 400.0, 705.0), 1)
    table_21 = _row(98, TABLE_TEXT, "tab", (74.0, 431.0, 296.0, 672.0), 2)
    molecule = _row(
        98,
        json.dumps(
            {
                "smiles": "CC(=O)O",
                "esmiles": "CC(=O)O",
                "name": "化合物22A",
            }
        ),
        "molecule",
        (120.0, 500.0, 160.0, 540.0),
        3,
    )

    evidence = [
        figure,
        figure_label,
        heading_1,
        prose,
        table_1,
        heading_2,
        paragraph_2,
        heading_21,
        caption_21,
        table_21,
        molecule,
    ]
    sections = [
        PatentSectionModel(
            section_id="section-1",
            title=TITLE_1,
            kind="example",
            page_start=48,
            page_end=48,
            evidence_ids=[
                heading_1.evidence_id,
                prose.evidence_id,
                table_1.evidence_id,
            ],
        ),
        PatentSectionModel(
            section_id="section-2",
            title=TITLE_2,
            kind="example",
            page_start=49,
            page_end=49,
            evidence_ids=[heading_2.evidence_id, paragraph_2.evidence_id],
        ),
        PatentSectionModel(
            section_id="section-21",
            title=TITLE_21,
            kind="example",
            page_start=88,
            page_end=103,
            evidence_ids=[
                heading_21.evidence_id,
                caption_21.evidence_id,
                table_21.evidence_id,
            ],
        ),
    ]
    measurement_1 = {
        "measurement_id": "m-1",
        "compound_entry_id": "entry-1",
        "mol_id": "CC(=O)O",
        "evidence_ids": [table_1.evidence_id],
        "metric": "IC50",
        "value": {"canonical_value": 12.0, "original_unit": "nM"},
    }
    measurement_21 = {
        "measurement_id": "m-21",
        "compound_entry_id": "entry-21",
        "mol_id": "CC(=O)O",
        "evidence_ids": [table_21.evidence_id],
        "metric": "IC50",
        "value": {"qualitative_value": "B"},
    }
    entries = [
        {
            "entry_id": "entry-1",
            "section_id": "section-1",
            "label_key": "1",
            "entity_id": "CC(=O)O",
            "structure_status": "resolved",
        },
        {
            "entry_id": "entry-2",
            "section_id": "section-2",
            "label_key": "5",
            "entity_id": None,
            "structure_status": "pending",
        },
        {
            "entry_id": "entry-21",
            "section_id": "section-21",
            "label_key": "24A",
            "entity_id": "CC(=O)O",
            "structure_status": "resolved",
        },
    ]
    issues = [
        {
            "code": "activity_value_unparsed",
            "message": "could not parse IC50 value deterministically",
            "severity": "warning",
            "evidence_ids": [table_1.evidence_id],
        }
    ]
    facts = PatentFactsArtifact(
        doc_id=DOC,
        revision=1,
        sections=sections,
        entries=entries,
        measurements=[measurement_1, measurement_21],
        issues=issues,
    )
    return facts, evidence


def _walk(root: dict):
    stack = [root]
    while stack:
        node = stack.pop()
        yield node
        stack.extend(node.get("children") or [])


def _node(root: dict, node_id: str) -> dict:
    for node in _walk(root):
        if node["node_id"] == node_id:
            return node
    raise AssertionError(f"missing node {node_id}")


def test_examples_are_ordered_nodes_and_captions_stay_with_their_object() -> None:
    facts, evidence = _fixture()
    root = document_tree.build_document_tree(doc_id=DOC, facts=facts, evidence=evidence)

    # A stable, readable catalog: the preamble first, then example 1, 2, 21.
    assert [child["node_id"] for child in root["children"]] == [
        "preamble",
        "example:1",
        "example:2",
        "example:3",
    ]
    assert [
        child["node_id"] for child in root["children"] if child["kind"] == "example"
    ] == ["example:1", "example:2", "example:3"]

    preamble_figure = _node(root, "preamble/figure:1")
    assert preamble_figure["caption"] == FIGURE_CAPTION
    assert [child["kind"] for child in preamble_figure["children"]] == [
        "image",
        "caption",
    ]

    # ``[0601]表1…`` is a real CN caption printed immediately above its table.
    table_21 = _node(root, "example:3/table:1")
    assert table_21["caption"] == TABLE_CAPTION
    assert [child["kind"] for child in table_21["children"]] == [
        "caption",
        "table",
        "molecule",
    ]
    assert table_21["counts"] == {"readings": 1, "readings_bound": 1, "molecules": 1}

    # An English sentence that merely mentions ``Table 1`` is a paragraph, so
    # the table it precedes has no caption.
    table_1 = _node(root, "example:1/table:1")
    assert table_1["caption"] is None
    paragraph = _node(root, "example:1/paragraph:1")
    assert paragraph["preview"].startswith("33. The compound")

    example_1 = _node(root, "example:1")
    assert example_1["counts"]["readings"] == 1
    assert example_1["counts"]["readings_bound"] == 1
    assert example_1["counts"]["issues"] == 1
    assert example_1["status"] == "partial"
    assert _node(root, "example:2")["status"] == "unresolved"

    assert root["counts"]["readings"] == 2
    assert root["counts"]["readings_bound"] == 2
    assert root["counts"]["sections"] == 3
    assert root["counts"]["preamble"] == 1
    assert root["counts"]["molecules"] == 1

    rebuilt = document_tree.build_document_tree(
        doc_id=DOC, facts=facts, evidence=evidence
    )
    assert rebuilt == root


def test_tree_cache_is_reused_until_the_committed_revision_changes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    facts, evidence = _fixture()
    state = {"facts": facts}
    monkeypatch.setattr(
        document_tree, "load_patent_facts", lambda _root, _doc: state["facts"]
    )
    monkeypatch.setattr(
        document_tree, "load_document_evidence", lambda _root, _doc: evidence
    )
    calls: list[int] = []
    original_build = document_tree.build_document_tree

    def counted(**kwargs: object) -> dict:
        calls.append(1)
        return original_build(**kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(document_tree, "build_document_tree", counted)

    first = document_tree.load_document_tree(tmp_path, DOC)
    cache = tmp_path / "storage" / DOC / "document_tree.json"
    assert first is not None
    assert first["revision"] == 1
    assert cache.is_file()
    assert calls == [1]

    # A matching revision reads the disk cache instead of touching SQL evidence.
    second = document_tree.load_document_tree(tmp_path, DOC)
    assert second == first
    assert calls == [1]

    state["facts"] = facts.model_copy(update={"revision": 2})
    third = document_tree.load_document_tree(tmp_path, DOC)
    assert third is not None
    assert third["revision"] == 2
    assert calls == [1, 1]
    assert json.loads(cache.read_text(encoding="utf-8"))["revision"] == 2


TITLE_39 = (
    "实施例39：(1S,3R)-N1-(6-氯-2-(三氟甲基)喹啉-4-基)-N3-(3-氯吡啶-2-基)"
    "环己烷-1,3-二胺(化合物17A)的合成"
)
CROSS_CAPTION = "[0893] 表1：MRGPRX2钙流试验结果"
CROSS_TABLE = "| 23 | 化合物23 | 69.3 |\n| --- | --- | --- |\n| 24 | 化合物24 | 23.97 |"
TITLE_169 = (
    "Example 169:3-((4-isopropylphenyl)amino)-5-(methoxymethyl)-"
    "4H-benzo[e][1,2,4]thiadiazine 1,1-dioxide"
)
PROSE_CAPTION = (
    "[0522] Table 1 lists hMRGX2 cellular potency (pEC5o) and binding affinity "
    "(pK) for the compounds shown in the table below."
)
PROSE_TABLE = (
    "| hMRGX2 Cellular Potency (pEC5o) and | GX2 Cellular Potency (pEC50) |\n"
    "| --- | --- |\n| Ex. | pEC50 | pKd |"
)


def _single_section_facts(
    title: str, start: int, end: int, evidence: list[SourceEvidence]
) -> PatentFactsArtifact:
    return PatentFactsArtifact(
        doc_id=DOC,
        revision=1,
        sections=[
            PatentSectionModel(
                section_id="section-cross-page",
                title=title,
                kind="example",
                page_start=start,
                page_end=end,
                evidence_ids=[row.evidence_id for row in evidence],
            )
        ],
    )


def test_table_caption_survives_a_page_break_only_when_it_is_last_content() -> None:
    """CN119504738A p124/p125: caption at the bottom, table at the top next page."""
    heading = _row(120, TITLE_39, "text", (74.0, 700.0, 500.0, 720.0), 0)
    caption = _row(124, CROSS_CAPTION, "text", (74.0, 690.0, 400.0, 705.0), 0)
    marker = _row(124, "[0894]", "text", (74.0, 660.0, 120.0, 675.0), 1)
    footnote = _row(124, "", "foot", (74.0, 20.0, 500.0, 35.0), 2)
    page_header = _row(125, "说明书", "sec", (259.0, 790.0, 335.0, 809.0), 0)
    page_head = _row(125, "", "head", (60.0, 789.0, 140.0, 803.0), 1)
    table = _row(125, CROSS_TABLE, "tab", (112.0, 654.0, 417.0, 780.0), 2)
    evidence = [heading, caption, marker, footnote, page_header, page_head, table]
    facts = _single_section_facts(TITLE_39, 120, 127, evidence)

    root = document_tree.build_document_tree(doc_id=DOC, facts=facts, evidence=evidence)
    table_node = _node(root, "example:1/table:1")
    assert table_node["caption"] == CROSS_CAPTION
    previews = {node.get("preview") for node in _walk(root)}
    assert "[0894]" not in previews


def test_caption_like_prose_is_not_attached_across_a_page_break() -> None:
    """US20250289792A1 p70/p71: ``Table 1 lists…`` is prose, not a caption."""
    heading = _row(70, TITLE_169, "text", (74.0, 700.0, 500.0, 720.0), 0)
    prose = _row(70, PROSE_CAPTION, "text", (74.0, 620.0, 500.0, 680.0), 1)
    page_header = _row(71, "说明书", "sec", (259.0, 790.0, 335.0, 809.0), 0)
    table = _row(71, PROSE_TABLE, "tab", (74.0, 600.0, 500.0, 780.0), 1)
    evidence = [heading, prose, page_header, table]
    facts = _single_section_facts(TITLE_169, 70, 71, evidence)

    root = document_tree.build_document_tree(doc_id=DOC, facts=facts, evidence=evidence)
    table_node = _node(root, "example:1/table:1")
    assert table_node["caption"] is None
    paragraph = _node(root, "example:1/paragraph:1")
    assert "Table 1 lists" in paragraph["preview"]


def test_bare_table_label_is_a_caption_and_standalone_molecules_stay_counted() -> None:
    """US20210128561A1 p28: ``TABLE`` above its table; molecules stay counts."""
    label = _row(28, "TABLE", "figno", (168.0, 673.0, 202.0, 684.0), 0)
    table = _row(28, CROSS_TABLE, "tab", (74.0, 431.0, 296.0, 672.0), 1)
    molecule = _row(
        28,
        json.dumps({"smiles": "CC", "name": "compound 1"}),
        "molecule",
        (120.0, 500.0, 160.0, 540.0),
        2,
    )
    evidence = [label, table, molecule]

    root = document_tree.build_document_tree(
        doc_id=DOC,
        facts=PatentFactsArtifact(doc_id=DOC, revision=1),
        evidence=evidence,
    )
    body = _node(root, "body:1")
    table_node = _node(root, "body:1/table:1")
    assert table_node["caption"] == "TABLE"
    assert body["counts"]["molecules"] == 1
    assert table_node["counts"]["molecules"] == 1


def test_figure_caption_geometry_survives_an_annotation_text_block() -> None:
    """US20220401435A1 p6: FIG. 3H sits inside its image, below a text annotation."""
    image_left = _row(6, "", "figcx", (75.2, 325.0, 292.6, 684.4), 0)
    annotation_left = _row(
        6,
        "Conventional Pi-Pi Stacked Hydrogen Bond Pi-Pi T-s",
        "text",
        (79.5, 356.7, 284.3, 420.5),
        1,
    )
    label_left = _row(6, "FIG. 3G", "figno", (151.6, 323.5, 246.0, 346.3), 2)
    image_right = _row(6, "", "figcx", (306.9, 320.1, 529.3, 684.3), 3)
    annotation_right = _row(
        6,
        "Interactions Conventional Pi-Pi Stacked Hydrogen B",
        "text",
        (312.0, 355.4, 515.0, 425.0),
        4,
    )
    label_right = _row(6, "FIG. 3H", "figno", (372.2, 323.4, 466.9, 346.6), 5)
    evidence = [
        image_left,
        annotation_left,
        label_left,
        image_right,
        annotation_right,
        label_right,
    ]

    root = document_tree.build_document_tree(
        doc_id=DOC,
        facts=PatentFactsArtifact(doc_id=DOC, revision=1),
        evidence=evidence,
    )
    body = _node(root, "body:1")
    figures = [node for node in body["children"] if node["kind"] == "figure"]
    assert [(node["label"], node["caption"]) for node in figures] == [
        ("FIG. 3G", "FIG. 3G"),
        ("FIG. 3H", "FIG. 3H"),
    ]
    assert all(len(node["children"]) == 2 for node in figures)
