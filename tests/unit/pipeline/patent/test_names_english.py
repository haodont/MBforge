"""An English IUPAC name printed in an example heading becomes a name fact.

Exercises ``extract_compound_names`` (through
``mbforge.service.pipeline.patent.rules.names``): a WO/US filing heads its
examples with the compound's full systematic name, and the name is the only
handle the document prints for that compound when the activity table cites a
number. Before this, only Chinese parent-hydride suffixes were accepted, so those
documents stored zero names (US20250289792A1: 0).

Covers: the name-extraction prerequisite of the name→structure route, and the
guard that keeps a heading remainder which is not a chemistry name ("General
procedure") out of the facts.
"""

from __future__ import annotations

from mbforge.domain.evidence import SourceEvidence
from mbforge.service.pipeline.patent.rules.names import (
    _looks_like_a_name,
    _undo_line_break_hyphens,
    extract_compound_names,
)
from mbforge.service.pipeline.patent.sections import ParsedSection

IUPAC_HEADING = (
    "Example 169: 3-((4-isopropylphenyl)amino)-5-(methoxymethyl)-"
    "4H-benzo[e][1,2,4]thiadiazine 1,1-dioxide"
)


def _section(heading: str, page: int = 70) -> ParsedSection:
    return ParsedSection(
        section_id=f"sec-{page}",
        title=heading,
        kind="example",
        page_start=page,
        page_end=page,
        raw_text="",
        labels=[],
        esmiles_candidate_ids=[],
        evidence_ids=[f"e{page}"],
        title_evidence_ids=[f"e{page}"],
        heading_line=heading,
    )


def _blocks(page: int = 70) -> dict[str, SourceEvidence]:
    row = SourceEvidence.create(
        doc_id="doc",
        page=page,
        bbox=(10.0, 10.0, 90.0, 20.0),
        raw_text="",
        kind="sec",
    )
    return {f"e{page}": row}


def test_english_iupac_heading_name_is_recorded():
    names = extract_compound_names([_section(IUPAC_HEADING)], _blocks(), "doc")

    assert len(names) == 1
    assert names[0]["name_raw"].endswith("thiadiazine 1,1-dioxide")
    assert names[0]["label_key"] == "@example:169"


def test_heading_that_is_not_a_chemistry_name_is_refused():
    names = extract_compound_names(
        [_section("Example 170: General procedure")], _blocks(), "doc"
    )

    assert names == []


def test_name_broken_across_a_line_is_still_a_name() -> None:
    """US20250289792A1 p65: ``benzoni-trile`` is ``benzonitrile``.

    The page breaks a long systematic name at a hyphen and keeps it. The suffix
    test ran on the broken string, found no functional-class word, and refused
    the name — so the section registered none, and every reading citing that
    compound stayed unattributed for want of a name that was printed on the page.
    A ring ketone (``pyridin-2(1H)-one``) closes a name too.
    """
    assert _looks_like_a_name(
        _undo_line_break_hyphens(
            "2-(3-((2-methoxypropyl)amino)-1,1-dioxido-4H-"
            "benzo[e][1,2,4]thiadiazin-5-yl)benzoni-trile"
        )
    )
    assert _looks_like_a_name(
        _undo_line_break_hyphens(
            "3-(((5-(2,3-difluorophenyl)-1,1-di-oxido-4H-benzo[e][1,2,4]"
            "thiadiazin-3-yl)amino) methyl)-1-methylpyridin-2(1H)-one"
        )
    )
