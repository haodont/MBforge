"""Naming a drawing from the number the page prints beside it.

The contract under test is
``mbforge.service.pipeline.detection.text_label_assignment``: a page's own text
carries the compound numbers a US application prints beside its drawings, and
the drawings must end up named from there.

The boxes below are the real ones of ``US20210128561A1`` p7 (PDF points,
bottom-left origin): two columns of drawings, each number printed at the head
of its own drawing, in the gutter between the columns. That gutter is narrow
enough that the number sits almost as close to the *neighbouring* column's
drawing as to its own — which is why the page has to be matched as a whole
(one number names one drawing, one drawing carries one number) instead of
number by number.
"""

from __future__ import annotations

from mbforge.service.pipeline.detection.text_label_assignment import (
    TextDesignation,
    assign_text_labels,
    bare_designation,
    document_spellings,
    page_designations,
    reconcile_printed_spelling,
    to_top_down,
)

#: The printed page height (PDF points).
_PAGE_HEIGHT = 792.0

#: US20210128561A1 p7, left column: two drawings and the numbers at their head.
_LEFT_DRAWINGS = [
    (132.84, 550.44, 225.72, 650.88),
    (131.40, 409.68, 227.88, 525.24),
]
_RIGHT_DRAWINGS = [
    (354.60, 574.92, 469.08, 651.96),
    (354.60, 471.96, 469.08, 561.96),
]
#: The numbers, in the gutter to the right of each column's drawings.
_NUMBERS = [
    ("A-5", (279.92, 648.72, 296.12, 659.23)),
    ("A-6", (277.62, 520.02, 298.98, 537.15)),
    ("A-11", (510.62, 648.31, 530.73, 660.01)),
    ("A-12", (510.43, 559.35, 531.46, 571.93)),
]


def _regions(*items: tuple[str, tuple[float, float, float, float]]) -> list[dict]:
    return [{"kind": "text", "bbox": bbox, "text": text} for text, bbox in items]


def _structures() -> list[tuple[str, tuple[float, float, float, float]]]:
    drawings = _LEFT_DRAWINGS + _RIGHT_DRAWINGS
    return [
        (str(index), to_top_down(bbox, _PAGE_HEIGHT))
        for index, bbox in enumerate(drawings)
    ]


def test_only_a_bare_token_names_a_drawing() -> None:
    """A number the document prints on its own names a drawing; a phrase that
    mentions one does not, and a bare figure is not a compound."""
    assert bare_designation("A-5") == "A-5"
    assert bare_designation("化合物7") == "化合物7"
    assert bare_designation("  A-5  ") == "A-5"
    # A phrase mentions compounds without printing one.
    assert bare_designation("目标化合物11的制备") is None
    assert (
        bare_designation("A-5 to A-30 and the physiologically acceptable salts") is None
    )
    # A paragraph marker and a step are numbers the document uses for
    # something else.
    assert bare_designation("[0331]") is None
    assert bare_designation("1") is None
    assert bare_designation("") is None


def test_a_figure_caption_names_its_drawing_without_a_letter_rule() -> None:
    """A ``figno`` caption is a designation whatever its head looks like.

    CN121717757A numbers its claims-list drawings ``I-1``…``I-9``; the layout
    read the capital ``I`` as a digit and the activity table cites ``I-2``, so
    without this rule the drawing carried no designation at all and the reading
    stayed unowned. A caption with no letter (``14``) and a claims-list entry
    (``1-2``) both name a drawing; the same token read as prose still does not.
    """
    regions = [
        {"kind": "figno", "bbox": (146.63, 640.83, 160.56, 649.51), "text": "14"},
        {"kind": "figno", "bbox": (288.81, 425.85, 302.08, 435.10), "text": "1-2"},
        {"kind": "figno", "bbox": (439.81, 518.99, 505.68, 528.62), "text": "1-273-A"},
        {"kind": "text", "bbox": (61.31, 233.23, 99.48, 250.18), "text": "14"},
        {"kind": "text", "bbox": (61.31, 433.23, 99.48, 450.18), "text": "1-2"},
    ]

    reads = page_designations(regions, _PAGE_HEIGHT)

    # ``1-273-A`` keeps the series letter the page prints; the association
    # reconciles the spelling against the table.
    assert [read.text for read in reads] == ["14", "1-2", "I-273-A"]
    assert reads[1].bbox[0] == 288.81


def test_page_reads_carry_only_the_numbers_the_page_prints() -> None:
    """The page's text becomes reads; the phrases around it do not."""
    regions = _regions(
        *_NUMBERS,
        ("目标化合物11的制备", (74.23, 369.15, 296.40, 391.48)),
        ("[0331]", (61.43, 100.0, 99.08, 118.0)),
    )

    reads = page_designations(regions, _PAGE_HEIGHT)

    assert [read.text for read in reads] == ["A-5", "A-6", "A-11", "A-12"]
    # The reads carry the position they are printed at.
    assert reads[0].bbox[0] == 279.92


def test_each_number_keeps_the_drawing_of_its_own_column() -> None:
    """The gutter is narrow: a number sits almost as close to the neighbouring
    column's drawing as to its own. The page is matched as a whole, so every
    number keeps the drawing of its own column."""
    reads = page_designations(_regions(*_NUMBERS), _PAGE_HEIGHT)

    assignment = assign_text_labels(_structures(), reads)

    assert assignment.contested == ()
    assert assignment.assignments == {
        "A-5": "0",
        "A-6": "1",
        "A-11": "2",
        "A-12": "3",
    }


def test_a_number_without_a_drawing_is_reported_not_attached() -> None:
    """A printed number that stands clear of every drawing is left out of the
    assignment instead of claiming the nearest one."""
    reads = page_designations(
        _regions(("A-99", (40.0, 700.0, 60.0, 712.0))), _PAGE_HEIGHT
    )

    assignment = assign_text_labels(_structures(), reads)

    assert assignment.assignments == {}
    assert assignment.contested == ("A-99",)


def test_a_number_keeps_its_own_column_even_when_the_next_one_is_closer() -> None:
    """The gutter between two columns is narrow, and the next column's drawing
    can be closer to a number than its own column's drawing.

    The number is printed in the gutter *after* its own column, so it keeps the
    drawing of that column: a compound list numbers its compounds down the
    column they are drawn in.
    """
    left_column = [
        ("0", (76.0, 298.0, 175.0, 360.0)),
        ("1", (76.0, 215.0, 175.0, 280.0)),
    ]
    right_column = [
        ("2", (310.0, 296.0, 409.0, 358.0)),
    ]
    structures = [
        (structure_id, to_top_down(bbox, _PAGE_HEIGHT))
        for structure_id, bbox in [*left_column, *right_column]
    ]
    # The number sits in the gutter, much closer to the right column's drawing
    # than to the left column's.
    reads = page_designations(
        _regions(("B-46", (277.0, 360.0, 294.0, 372.0))), _PAGE_HEIGHT
    )

    assignment = assign_text_labels(structures, reads)

    assert assignment.assignments == {"B-46": "0"}
    assert assignment.contested == ()


# --- a caption printed under the drawing (CN layout) ---

#: CN121717757A p165: the scheme prints each compound number *under* its
#: drawing (``I-256-1``, ``I-256-2``, ``I-256-3``, ``I-60-3``, ``I-256-A``).
_CAPTION_DRAWINGS = [
    (150.0, 560.0, 230.0, 620.0),
    (300.0, 560.0, 380.0, 620.0),
]
#: The captions sit below their drawings (PDF points, bottom-left origin).
_CAPTIONS = [
    ("I-256-1", (150.0, 540.0, 230.0, 552.0)),
    ("I-256-2", (300.0, 540.0, 380.0, 552.0)),
]


def test_a_number_printed_under_the_drawing_names_it() -> None:
    """A CN patent prints the compound number as the caption of its drawing.

    The caption is not in the crop window and not beside the drawing, so only
    the page's own text can name it — and it sits at the drawing's foot.
    """
    structures = [
        (str(index), to_top_down(bbox, _PAGE_HEIGHT))
        for index, bbox in enumerate(_CAPTION_DRAWINGS)
    ]
    reads = page_designations(_regions(*_CAPTIONS), _PAGE_HEIGHT)

    assignment = assign_text_labels(structures, reads)

    assert assignment.contested == ()
    assert assignment.assignments == {"I-256-1": "0", "I-256-2": "1"}


# --- a caption the OCR read with the wrong letter ---

_CN_PROSE_WITH_SERIES = (
    "[0508] 将化合物I-60-3(100mg，0.29mmol)加入到二氯甲烷(10mL)中，加入二异丙基乙胺"
)


def test_a_caption_read_as_a_digit_takes_the_pages_spelling() -> None:
    """``1-60-3`` is the page's ``I-60-3``.

    The caption carries no letter, so it is not a designation at all and never
    reaches the naming pass; the page's own prose prints the compound with the
    series letter. The page's spelling is the compound's.
    """
    regions = _regions(
        ("1-60-3", (150.0, 540.0, 230.0, 552.0)),
        (_CN_PROSE_WITH_SERIES, (63.0, 300.0, 532.0, 390.0)),
    )

    assignment_reads = page_designations(regions, _PAGE_HEIGHT)

    assert [read.text for read in assignment_reads] == ["I-60-3"]


def test_two_standalone_spellings_are_left_to_a_reader() -> None:
    """When the page prints both spellings as captions, neither is chosen."""
    assert reconcile_printed_spelling("1-60-3", ["I-60-3", "1-60-3"]) == "1-60-3"


def test_a_page_that_prints_no_series_spelling_does_not_correct() -> None:
    """Without the page's own spelling there is nothing to correct to."""
    assert reconcile_printed_spelling("1-60-3", ["[0510]"]) == "1-60-3"


def test_a_centred_caption_names_its_drawing_above_or_below() -> None:
    """One page can print one column's caption over its drawing and another's under.

    CN121717757A p32 (claims) numbers nine drawings `I-1`…`I-9`; the left
    column's caption sits under its drawing while the middle column's sits over
    it, 7 pt away. The old rule accepted a centred caption only at the foot, so
    half the captions named no drawing and the table's `I-2` reading had no
    structure to bind to.
    """
    page_height = 842.0
    drawing_left = (87.11, 442.06, 173.14, 523.78)
    drawing_middle = (249.81, 339.82, 358.15, 419.74)
    regions = [
        # Under the left drawing (PDF y just below its 442.06 edge).
        {"kind": "figno", "bbox": (122.72, 426.29, 135.25, 435.07), "text": "1-1"},
        # Over the middle drawing (PDF y just above its 419.74 edge).
        {"kind": "figno", "bbox": (288.81, 425.85, 302.08, 435.10), "text": "1-2"},
    ]
    designations = page_designations(regions, page_height)
    structures = [
        ("left", to_top_down(drawing_left, page_height)),
        ("middle", to_top_down(drawing_middle, page_height)),
    ]

    assignment = assign_text_labels(structures, designations)

    assert assignment.assignments == {"1-1": "left", "1-2": "middle"}


def test_a_letterless_series_token_names_a_drawing_only_at_that_drawing() -> None:
    """A claims list numbers its compounds ``1-2`` … ``1-9`` with no letter.

    CN121717757A prints those tokens under each drawing of a regular grid; the
    activity table then cites the same compound as ``I-2``, so a token that is
    rejected outright leaves the reading unowned. The token is read only where
    a drawing prints it — the same ``1-3`` inside running prose is still a step,
    not a compound.
    """
    regions = [
        {"kind": "molecule", "bbox": (249.81, 372.26, 358.15, 452.18), "text": ""},
        {"kind": "text", "bbox": (286.19, 461.0, 300.02, 469.0), "text": "1-2"},
        {"kind": "text", "bbox": (61.31, 700.0, 99.48, 710.0), "text": "1-3"},
    ]

    reads = page_designations(regions, _PAGE_HEIGHT)

    assert [read.text for read in reads] == ["1-2"]


def test_a_caption_inside_the_swallowed_box_still_names_its_drawing() -> None:
    """A detection box that grew over its caption must not hide that caption.

    CN121717757A p137 prints ``1-256-A`` at y 461–470 inside a drawing box that
    runs 387–482: the print is above the foot band (470.4) by less than a point,
    so the caption was lost and the reading stayed unowned. A print in the box's
    lower half, no taller than a caption, names that drawing — and a print in the
    upper half, where a substituent label sits, still names nothing.
    """
    structures = [
        ("mol-137-a", (113.38, 387.34, 211.29, 481.66)),
        ("mol-137-b", (423.66, 266.75, 527.33, 362.50)),
    ]
    designations = [
        TextDesignation(text="1-256-A", bbox=(150.21, 461.18, 173.55, 469.51)),
        # Same box's upper half: a label drawn as part of the structure.
        TextDesignation(text="1-256-B", bbox=(150.21, 400.00, 173.55, 408.33)),
    ]

    result = assign_text_labels(structures, designations)

    assert result.assignments == {"1-256-A": "mol-137-a"}


def test_a_caption_row_assigns_all_four_columns_not_only_the_outer_two() -> None:
    """A table row prints its caption above each drawing, inside its columns.

    CN121717757A p137 prints ``1-255-A``…``1-255-D`` above four drawings of one
    row and only the outer two kept their designations: the print's x-range falls
    inside the drawing's, so it was judged a *foot* caption, failed the foot test
    and was dropped without ever being tried at the head. The vertical distance
    also keeps a caption with the row it heads rather than the row above.
    """
    row = (503.62, 586.77)
    structures = [
        ("mol-a", (113.38, row[0], 204.81, row[1])),
        ("mol-b", (212.73, row[0], 304.16, row[1])),
        ("mol-c", (304.16, row[0], 395.18, row[1])),
        ("mol-d", (435.90, row[0], 526.97, row[1])),
        # The row above, which no caption on this row belongs to.
        ("mol-above", (113.38, 387.34, 211.29, 481.66)),
    ]
    designations = [
        TextDesignation(text="1-255-A", bbox=(148.03, 490.40, 170.28, 498.55)),
        TextDesignation(text="1-255-B", bbox=(246.10, 490.38, 269.94, 498.17)),
        TextDesignation(text="1-255-C", bbox=(357.30, 490.75, 379.28, 498.48)),
        TextDesignation(text="1-255-D", bbox=(469.32, 491.05, 492.39, 498.42)),
    ]

    result = assign_text_labels(structures, designations)

    assert result.assignments == {
        "1-255-A": "mol-a",
        "1-255-B": "mol-b",
        "1-255-C": "mol-c",
        "1-255-D": "mol-d",
    }


def test_a_scan_page_falls_back_to_the_documents_own_numbering() -> None:
    """CN121717757A captions a scan's drawings `1-58`; the document numbers `I-…`.

    The page prints only the flattened spelling, so no page-local evidence can
    prefer the letter — the document's own designations have to decide.
    """
    document = ["I-2", "I-47-A", "I-233-A", "I-58"]

    assert reconcile_printed_spelling("1-58", ["1-58"], document) == "I-58"
    # One letter suffix is part of the series; a middle letter group is not.
    assert reconcile_printed_spelling("1-233-A", ["1-233-A"], document) == "I-233-A"
    assert reconcile_printed_spelling("1-C-1-2", ["1-C-1-2"], document) == "1-C-1-2"


def test_a_mixed_numbering_document_keeps_the_digit_head() -> None:
    """A document that numbers both ways makes the head undecidable, so it stands."""
    document = ["I-2", "1-2", "I-47-A"]

    assert reconcile_printed_spelling("1-58", ["1-58"], document) == "1-58"


def test_two_printed_spellings_outrank_the_document_convention() -> None:
    """The page's own ambiguity is stronger evidence than the document's habit."""
    document = ["I-2", "I-58"]

    assert (
        reconcile_printed_spelling("1-60-3", ["I-60-3", "1-60-3"], document) == "1-60-3"
    )


def test_the_document_census_counts_prose_and_ignores_captions() -> None:
    """A drawing caption is the isolated read being corrected, so it cannot vote.

    Counting captions would let the flattened spelling outvote the prose that keeps
    the series letter, and the document-level fallback would then never fire.
    """
    page_one = [
        {"kind": "text", "type": "text", "text": "称取化合物I-58(100mg)，加入DMSO"},
        {"kind": "figno", "type": "figure", "text": "1-58"},
    ]
    page_two = [
        {"kind": "figno", "type": "figure", "text": "1-59"},
        {"kind": "text", "type": "text", "text": "[0355]实施例1(化合物I-47-A)"},
    ]

    spellings = document_spellings([page_one, page_two])

    assert "I-58" in spellings
    assert "I-47-A" in spellings
    assert "1-58" not in spellings
    assert "1-59" not in spellings
