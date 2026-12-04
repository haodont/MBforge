"""Contract tests for the Markdown assembly of evidence (esmiles_insert).

``insert_esmiles_blocks`` turns the SQL evidence rows plus the molecule
candidates into ``document.md``: block order, labels and paragraph structure
are the visible contract the API serves.
"""

from __future__ import annotations

from pathlib import Path

from mbforge.domain.evidence import SourceEvidence
from mbforge.domain.evidence_kind import register_kinds
from mbforge.domain.molecule import Molecule
from mbforge.domain.types import DetectionSource
from mbforge.service.pipeline.artifacts.evidence_models import PageFrame
from mbforge.service.pipeline.layout.labels import kind_vocab
from mbforge.service.pipeline.markdown.esmiles_insert import insert_esmiles_blocks

# This module mints producer labels of its own, so it declares them here rather
# than depending on another test having imported a producer first.
register_kinds(kind_vocab())


def _source(
    doc_id: str,
    *,
    page: int,
    bbox: tuple[float, float, float, float],
    kind: str,
    raw_text: str = "",
) -> SourceEvidence:
    return SourceEvidence.create(
        doc_id=doc_id,
        page=page,
        bbox=bbox,
        kind=kind,
        raw_text=raw_text,
    )


def test_markdown_orders_evidence_by_geometry_and_labels_candidates(
    tmp_path: Path,
) -> None:
    """Reading order, image/molecule tie-break and candidate filtering."""
    text_evidence = _source(
        "doc",
        page=1,
        bbox=(10.0, 160.0, 100.0, 170.0),
        kind="text",
        raw_text="Paragraph text.",
    )
    image_evidence = _source(
        "doc",
        page=1,
        bbox=(10.0, 120.0, 80.0, 150.0),
        kind="figcx",
        raw_text="storage/doc/images/figure.png",
    )
    molecule_evidence = _source(
        "doc",
        page=1,
        bbox=(10.0, 80.0, 40.0, 100.0),
        kind="molecule",
        raw_text="storage/doc/crops/mol.png",
    )
    candidate = Molecule(
        canonical_smiles="CCO",
        esmiles="CCO",
        detections=[
            DetectionSource(source="image", evidence_id=molecule_evidence.evidence_id)
        ],
        properties={"candidate_id": "candidate-1", "refs": ["4A"]},
    )
    output_path = tmp_path / "document.md"

    insert_esmiles_blocks(
        [text_evidence, image_evidence, molecule_evidence],
        str(output_path),
        candidates=[candidate],
        pages=[PageFrame(page=1, width=200.0, height=200.0)],
        doc_id="doc",
    )

    content = output_path.read_text(encoding="utf-8")
    assert content.index("Paragraph text.") < content.index("image evidence=")
    assert content.index("image evidence=") < content.index("```esmiles")
    assert "%% candidate=candidate-1" in content
    assert "%% label=4A" in content

    # The evidence map is gone: SQL is the single source of truth.
    assert not (tmp_path / "document.map.json").exists()

    # Same box for an image and a molecule: the image is rendered first, and
    # only accepted candidates (with a structure) are labelled.
    tie_image = _source(
        "doc",
        page=1,
        bbox=(20.0, 100.0, 40.0, 120.0),
        kind="figcx",
        raw_text="storage/doc/images/figure.png",
    )
    tie_molecule = _source(
        "doc",
        page=1,
        bbox=(20.0, 100.0, 40.0, 120.0),
        kind="molecule",
        raw_text="storage/doc/crops/mol.png",
    )
    rejected_evidence = _source(
        "doc",
        page=1,
        bbox=(20.0, 60.0, 40.0, 80.0),
        kind="molecule",
        raw_text="storage/doc/crops/rejected.png",
    )
    empty_evidence = _source(
        "doc",
        page=1,
        bbox=(20.0, 40.0, 40.0, 50.0),
        kind="molecule",
        raw_text="storage/doc/crops/empty.png",
    )
    accepted = Molecule(
        canonical_smiles="CCO",
        esmiles="CCO",
        detections=[
            DetectionSource(source="image", evidence_id=tie_molecule.evidence_id)
        ],
        properties={"candidate_id": "accepted"},
    )
    rejected = Molecule(
        canonical_smiles="CCC",
        esmiles="CCC",
        status="rejected",
        detections=[
            DetectionSource(source="image", evidence_id=rejected_evidence.evidence_id)
        ],
        properties={"candidate_id": "rejected"},
    )
    empty = Molecule(
        canonical_smiles="",
        esmiles="",
        detections=[
            DetectionSource(source="image", evidence_id=empty_evidence.evidence_id)
        ],
        properties={"candidate_id": "empty"},
    )
    tie_path = tmp_path / "tie.md"

    insert_esmiles_blocks(
        [tie_image, tie_molecule, rejected_evidence, empty_evidence],
        str(tie_path),
        candidates=[accepted, rejected, empty],
        pages=[PageFrame(page=1, width=200.0, height=200.0)],
        doc_id="doc",
    )

    content = tie_path.read_text(encoding="utf-8")
    assert content.index("image evidence=") < content.index("```esmiles")
    assert "%% candidate=accepted" in content
    assert "%% candidate=rejected" not in content
    assert "%% candidate=empty" not in content

    # A candidate on a page with no text is still rendered under its page.
    page_two_molecule = _source(
        "doc",
        page=2,
        bbox=(10.0, 20.0, 40.0, 50.0),
        kind="molecule",
        raw_text="storage/doc/crops/mol.png",
    )
    page_two_candidate = Molecule(
        canonical_smiles="CCN",
        esmiles="CCN",
        detections=[
            DetectionSource(source="image", evidence_id=page_two_molecule.evidence_id)
        ],
        properties={"candidate_id": "candidate-2"},
    )
    page_two_path = tmp_path / "page-two.md"

    insert_esmiles_blocks(
        [page_two_molecule],
        str(page_two_path),
        candidates=[page_two_candidate],
        pages=[PageFrame(page=2, width=200.0, height=200.0)],
        doc_id="doc",
    )

    content = page_two_path.read_text(encoding="utf-8")
    assert "<!-- PAGE 2 -->" in content
    assert "%% candidate=candidate-2" in content
    assert "CCN" in content


def test_markdown_preserves_paragraph_structure(tmp_path: Path) -> None:
    """Numbered paragraphs stay one block; sub-items and headings keep their level."""
    # A patent paragraph split by a page break is one block, not two: the
    # marker is the paragraph's real boundary, so the continuation belongs to
    # the block that already started rather than to a block of its own.
    opening = _source(
        "doc",
        page=1,
        bbox=(10.0, 700.0, 100.0, 720.0),
        kind="text",
        raw_text="[0003] MRGX2 is Gq-coupled … cultured mast cells (D.",
    )
    continuation = _source(
        "doc",
        page=2,
        bbox=(10.0, 800.0, 100.0, 810.0),
        kind="text",
        raw_text="Fujisawa et al., J Allergy Clin Immunol …).",
    )
    following = _source(
        "doc",
        page=2,
        bbox=(10.0, 600.0, 100.0, 610.0),
        kind="text",
        raw_text="[0004] MRGX2 is potentially involved in host defense.",
    )
    output_path = tmp_path / "paragraphs.md"

    insert_esmiles_blocks(
        [opening, continuation, following],
        str(output_path),
        pages=[
            PageFrame(page=1, width=200.0, height=900.0),
            PageFrame(page=2, width=200.0, height=900.0),
        ],
        doc_id="doc",
    )

    content = output_path.read_text(encoding="utf-8")
    assert content.count("[0003]") == 1
    assert content.count("Fujisawa") == 1
    paragraph = next(line for line in content.splitlines() if line.startswith("[0003]"))
    assert paragraph.endswith("(D. Fujisawa et al., J Allergy Clin Immunol …).")
    # Rendered with the page its first fragment sits on, not the page it ends on.
    assert content.index("[0003]") < content.index("<!-- PAGE 2 -->")

    # A paragraph's deeper-left-edge fragments keep their level in Markdown.
    head = _source(
        "doc",
        page=1,
        bbox=(85.0, 700.0, 500.0, 720.0),
        kind="text",
        raw_text="[0006] One aspect of the invention provides a compound:",
    )
    first = _source(
        "doc",
        page=1,
        bbox=(125.0, 600.0, 500.0, 610.0),
        kind="text",
        raw_text="(a) C1-4 alkyl which is substituted",
    )
    second = _source(
        "doc",
        page=1,
        bbox=(125.0, 500.0, 500.0, 510.0),
        kind="text",
        raw_text="(b) a cyclic group selected from",
    )
    nested_path = tmp_path / "nested.md"

    insert_esmiles_blocks(
        [head, first, second],
        str(nested_path),
        pages=[PageFrame(page=1, width=600.0, height=900.0)],
        doc_id="doc",
    )

    content = nested_path.read_text(encoding="utf-8")
    assert (
        "[0006] One aspect of the invention provides a compound:\n"
        "\n"
        "- (a) C1-4 alkyl which is substituted\n"
        "- (b) a cyclic group selected from\n"
    ) in content

    # The layout's centred block is the trustworthy heading signal.
    body = [
        _source(
            "doc",
            page=1,
            bbox=(85.0, 700.0 - index * 10.0 - 10.0, 500.0, 700.0 - index * 10.0),
            kind="text",
            raw_text=f"Body line {index}",
        )
        for index in range(3)
    ]
    heading = _source(
        "doc",
        page=1,
        bbox=(227.0, 400.0, 369.0, 410.0),
        kind="sec",
        raw_text="FIELD OF THE INVENTION",
    )
    heading_path = tmp_path / "heading.md"

    insert_esmiles_blocks(
        [*body, heading],
        str(heading_path),
        pages=[PageFrame(page=1, width=600.0, height=900.0)],
        doc_id="doc",
    )

    content = heading_path.read_text(encoding="utf-8")
    assert "## FIELD OF THE INVENTION" in content
    assert "Body line 0" in content


def test_an_inline_drawing_token_resolves_where_the_paragraph_printed_it(
    tmp_path: Path,
) -> None:
    """``[MOL:n]`` inside a paragraph becomes that drawing's evidence marker.

    Geometry and the printed sentence are ``CN120329282A`` p27 ``[0061]``, where
    three sulfoximines are drawn between the commas. The text channel numbered
    them by their own top edge, so the sentence prints ``[MOL:1] [MOL:0]``; each
    must still resolve to the drawing at that position, not to its neighbour.

    Boundaries: a drawing the sentence names is not also emitted as a block of
    its own, a standalone drawing keeps its block, and a table's ``[MOL:0]`` is
    not consumed by the paragraph's numbering.
    """
    paragraph = _source(
        "doc",
        page=27,
        bbox=(64.03, 164.77, 532.78, 307.64),
        kind="text",
        raw_text=(
            "[0061] 所述Rb为F、-CH2-S(=0)(=NH)-CH3、[MOL:1] [MOL:0] -S "
            "(=0)(=NCH3)-CH3、-(CH2)2-S(O)2-CH3、[MOL:2] -CH2CH(CH3)-S(O)2-CH3、"
            "[MOL:10]"
        ),
    )
    left = _source(
        "doc", page=27, bbox=(391.27, 250.55, 440.58, 284.39), kind="molecule"
    )
    right = _source(
        "doc", page=27, bbox=(449.22, 250.55, 510.41, 288.35), kind="molecule"
    )
    row_four = _source(
        "doc", page=27, bbox=(161.98, 169.55, 208.41, 224.63), kind="molecule"
    )
    standalone = _source(
        "doc", page=27, bbox=(64.03, 60.0, 200.0, 140.0), kind="molecule"
    )
    table = _source(
        "doc",
        page=27,
        bbox=(64.03, 400.0, 532.78, 500.0),
        kind="tab",
        raw_text="| Compound | Structure |\n| --- | --- |\n| 1a | [MOL:0] |",
    )
    recognized = Molecule(
        canonical_smiles="CCO",
        esmiles="CCO",
        detections=[DetectionSource(source="image", evidence_id=left.evidence_id)],
        properties={"candidate_id": "inline"},
    )
    outside = Molecule(
        canonical_smiles="CCN",
        esmiles="CCN",
        detections=[
            DetectionSource(source="image", evidence_id=standalone.evidence_id)
        ],
        properties={"candidate_id": "standalone"},
    )
    output_path = tmp_path / "inline.md"

    insert_esmiles_blocks(
        [paragraph, left, right, row_four, standalone, table],
        str(output_path),
        candidates=[recognized, outside],
        pages=[PageFrame(page=27, width=595.0, height=842.0)],
        doc_id="doc",
    )

    content = output_path.read_text(encoding="utf-8")
    sentence = next(line for line in content.splitlines() if line.startswith("[0061]"))
    assert "[MOL:0]" not in sentence
    assert "[MOL:1]" not in sentence
    assert "[MOL:2]" not in sentence
    # An unresolved token stays printed: expanding [MOL:1] must not eat the
    # head of [MOL:10] and leave a stray "0]" behind.
    assert sentence.endswith("[MOL:10]")
    assert sentence.index(f"evidence={left.evidence_id}") < sentence.index(
        f"evidence={right.evidence_id}"
    )
    assert sentence.index(f"evidence={right.evidence_id}") < sentence.index(
        f"evidence={row_four.evidence_id}"
    )
    assert sentence.index("-(CH2)2-S(O)2-CH3") < sentence.index(
        f"evidence={row_four.evidence_id}"
    )
    # Named in the sentence, so not printed a second time as its own block.
    assert "%% candidate=inline" not in content
    assert "%% candidate=standalone" in content
    # The table keeps its own token: paragraph numbering never reaches it.
    assert "| 1a | [MOL:0] |" in content


def test_cross_page_table_is_stitched_as_one_logical_table(tmp_path: Path) -> None:
    """A continuation tail is folded under the first page's header."""
    first = _source(
        "doc",
        page=1,
        bbox=(10.0, 5.0, 90.0, 25.0),
        kind="tab",
        raw_text="| Ex. | IC50 |\n| --- | --- |\n| 1 | 5 |",
    )
    second = _source(
        "doc",
        page=2,
        bbox=(10.0, 75.0, 90.0, 95.0),
        kind="tab",
        raw_text="| 2 | 6 |\n| --- | --- |\n| 3 | 7 |",
    )
    frames = [
        PageFrame(page=1, width=100.0, height=100.0),
        PageFrame(page=2, width=100.0, height=100.0),
    ]
    output_path = tmp_path / "document.md"

    insert_esmiles_blocks(
        [first, second],
        str(output_path),
        pages=frames,
        page_frames=frames,
        doc_id="doc",
    )

    content = output_path.read_text(encoding="utf-8")
    assert content.count("| Ex. | IC50 |") == 1
    assert (
        content.index("| 1 | 5 |")
        < content.index("| 2 | 6 |")
        < content.index("| 3 | 7 |")
    )


def test_cross_page_table_uses_repeated_column_header_not_prose_title(
    tmp_path: Path,
) -> None:
    """US20260027089A1 p61 prints a title above the repeated column header."""
    first = _source(
        "doc",
        page=1,
        bbox=(10.0, 5.0, 90.0, 25.0),
        kind="tab",
        raw_text=(
            "| Results for Select Compounds | Human MrgprX2 |  |\n"
            "| --- | --- | --- |\n"
            "| Compound | Structure (image) | Antagonist pIC50 |\n"
            "| E006 | [MOL:0] | 6.9 |"
        ),
    )
    second = _source(
        "doc",
        page=2,
        bbox=(10.0, 75.0, 90.0, 95.0),
        kind="tab",
        raw_text=(
            "| Results for Select Compounds | Human |  |\n"
            "| --- | --- | --- |\n"
            "| Compound | Structure (image) | Antagonist pIC50 |\n"
            "| E007 | [MOL:1] | 7.1 |"
        ),
    )
    frames = [
        PageFrame(page=1, width=100.0, height=100.0),
        PageFrame(page=2, width=100.0, height=100.0),
    ]
    output_path = tmp_path / "document.md"

    insert_esmiles_blocks(
        [first, second],
        str(output_path),
        pages=frames,
        page_frames=frames,
        doc_id="doc",
    )

    content = output_path.read_text(encoding="utf-8")
    assert content.count("| Compound | Structure (image) | Antagonist pIC50 |") == 1
    assert "| Results for Select Compounds" not in content
    assert content.index("| E006 |") < content.index("| E007 |")
