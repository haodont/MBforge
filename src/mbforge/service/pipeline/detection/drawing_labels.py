"""One decision point for a drawing's printed designation.

The molecule pass reads a number off each crop, the page's own text names the
drawings the crop missed, and a constrained re-read repairs a caption whose
series head the recognizer flattened. Those used to run as three passes in the
stage, each recomputing the document's spelling census; this module owns the
order and the shared census so precedence is visible in one place:

1. ``repeated_print`` — a number every drawing of one compound shows;
2. ``page_text`` — the number printed beside the drawing on the page;
3. ``caption_lexicon`` — a crop caption re-read against the document's ids.

A pass never overwrites a name an earlier pass accepted; each result's
``label_source`` records which one did.
"""

from __future__ import annotations

from typing import Any

from mbforge.foundation.logger import get_logger

logger = get_logger(__name__)


def resolve_drawing_labels(
    results: list[Any],
    pages: list[Any],
    page_heights: dict[int, float],
    reader: Any | None = None,
) -> dict[str, int]:
    """Name drawings from the three sources, in precedence order.

    Returns the number of drawings each source named, so the stage can log one
    summary instead of one line per pass.
    """
    if not results:
        return {}
    from mbforge.service.pipeline.detection.normalization import (
        resolve_repeated_print_labels,
    )
    from mbforge.service.pipeline.detection.text_label_assignment import (
        document_spellings,
    )

    census = document_spellings(page.regions for page in pages)
    counts = {
        "repeated_print": resolve_repeated_print_labels(results),
        "page_text": _name_from_page_text(results, pages, page_heights, census),
        "caption_lexicon": _refine_caption_names(
            results, pages, reader=reader, census=census
        ),
    }
    if counts["repeated_print"]:
        logger.info(
            "Named %d drawings from a number printed on the same compound twice",
            counts["repeated_print"],
        )
    if counts["page_text"]:
        logger.info("Named %d drawings from the page's own text", counts["page_text"])
    if counts["caption_lexicon"]:
        logger.info(
            "Recovered the series head of %d caption labels from the document's "
            "own numbering",
            counts["caption_lexicon"],
        )
    return counts


def _name_from_page_text(
    results: list[Any],
    pages: list[Any],
    page_heights: dict[int, float],
    census: list[str] | None = None,
) -> int:
    """Give every drawing the number the page prints beside it.

    The molecule pass reads a compound number off the crop around a drawing, and
    a number printed in the margin never reaches that crop: a US application
    prints its compound list as ``[drawing][A-5]``. The page's own text has the
    number, with its position, so the drawing is named from there.

    Only drawings the crop pass left unnamed are considered, and only a number
    that names no drawing already is used.
    """
    from mbforge.domain.patent import designation_key
    from mbforge.service.pipeline.detection.text_label_assignment import (
        assign_text_labels,
        document_spellings,
        page_designations,
        to_top_down,
    )

    by_page: dict[int, list[Any]] = {}
    for result in results:
        if result.page_idx is None or result.bbox_pdf is None:
            continue
        by_page.setdefault(result.page_idx + 1, []).append(result)

    # One census for the whole document: a scan's drawing captions keep the
    # flattened head, so only its prose can say how the document numbers compounds.
    if census is None:
        census = document_spellings(page.regions for page in pages)

    named = 0
    for page in pages:
        page_results = by_page.get(page.page_num, [])
        height = page_heights.get(page.page_num)
        if not page_results or not height:
            continue
        free = [result for result in page_results if not str(result.name).strip()]
        if not free:
            continue
        taken = {
            designation_key(str(result.name))
            for result in page_results
            if str(result.name).strip()
        }
        designations = [
            designation
            for designation in page_designations(
                page.regions, height, document_tokens=census
            )
            if designation_key(designation.text) not in taken
        ]
        if not designations:
            continue
        structures = [
            (str(index), to_top_down(result.bbox_pdf, height))
            for index, result in enumerate(free)
        ]
        assignment = assign_text_labels(structures, designations)
        for token, structure_id in assignment.assignments.items():
            key = designation_key(token)
            if not key or key in taken:
                continue
            taken.add(key)
            result = free[int(structure_id)]
            result.name = key
            result.properties["ocr_labels"] = [key]
            result.properties["ocr_labels_primary"] = key
            result.properties["label_source"] = "page_text"
            named += 1
    return named


def _designation_reader() -> Any | None:
    """The process-wide caption reader, obtained through the inference facade.

    The reader is enrichment: when the runtime is not composed (unit tests) or
    the facade is absent, the module-level reader is used directly. Resolution
    never loads weights; only the first re-read triggers the ONNX session.
    """
    try:
        from mbforge.service.ports import get_runtime

        inference = get_runtime().inference
    except RuntimeError:
        inference = None
    if inference is not None:
        capability = getattr(inference, "designation_reader", None)
        if capability is not None:
            return capability.get_designation_reader()
    from mbforge.foundation.inference.ocr.designation_decode import (
        get_designation_reader,
    )

    return get_designation_reader()


def _refine_caption_names(
    results: list[Any],
    pages: list[Any],
    reader: Any | None = None,
    census: list[str] | None = None,
) -> int:
    """Re-read flattened caption crops against the document's own series.

    A drawing's caption is a short, context-free token, so the recognizer's prior
    prefers the digit form: on CN121717757A, 47 of 50 sampled captions read ``1-58``
    where the document numbers ``I-58`` — at every render resolution up to 600 DPI.
    The document's prose keeps the letter, so a re-read constrained to
    ``{the document's designations} ∪ {this caption's series form}`` recovers the
    head, and :func:`~mbforge.foundation.inference.ocr.designation_decode.tail_guard`
    keeps the digits untouched (an incomplete vocabulary then falls back to the
    visibly wrong raw read instead of inventing a neighbouring valid id).

    Only captions whose label came from a crop are touched, and the raw read is
    recorded beside the corrected one, so a reviewer can always see both.
    """
    from mbforge.domain.patent import designation_key
    from mbforge.service.pipeline.detection.text_label_assignment import (
        document_spellings,
        uses_roman_heads,
    )

    if not results:
        return 0
    if census is None:
        census = document_spellings(page.regions for page in pages)
    if not uses_roman_heads(census):
        return 0
    reader = reader if reader is not None else _designation_reader()
    if reader is None:
        return 0

    from pathlib import Path

    import numpy as np
    from PIL import Image

    refined = 0
    for result in results:
        properties = getattr(result, "properties", None)
        if not isinstance(properties, dict):
            continue
        if str(properties.get("label_source") or "") not in {"crop", ""}:
            continue
        labels = [
            str(item)
            for item in (properties.get("ocr_labels") or [])
            if designation_key(str(item))
        ]
        candidate = labels[0] if labels else str(getattr(result, "name", "") or "")
        if not candidate or not designation_key(candidate):
            continue
        tail = candidate.split("-", 1)[1] if "-" in candidate else ""
        crop_path = str(getattr(result, "mol_img_path", "") or "")
        if not tail or not crop_path or not Path(crop_path).is_file():
            continue
        try:
            image = np.asarray(Image.open(crop_path).convert("RGB"))
        except OSError:
            continue

        read = reader.read(image, set(census) | {"I-" + tail})
        if not read.accepted:
            continue
        result.name = read.value
        properties["ocr_labels"] = [read.raw]
        properties["ocr_labels_primary"] = read.raw
        properties["label_source"] = "caption_lexicon"
        refined += 1
    return refined
