"""Which region owns a structure drawing, its ``[MOL:n]`` token, and its molecule.

A patent prints substituents as drawings inside a paragraph
(``CN120329282A`` p27 ``[0061]`` draws three sulfoximines between the commas) and
compounds as drawings inside an activity table's structure column. Both are read
the same way: the drawing is masked before OCR and a token is left where it sat.

This module is the single definition of that ownership and numbering, called by
every end so they cannot disagree:

* :mod:`mbforge.service.pipeline.layout.parse` mints the tokens for text regions
  and table regions in one pass;
* :mod:`mbforge.service.pipeline.markdown.esmiles_insert` resolves a paragraph's
  tokens back to a drawing;
* :mod:`mbforge.service.pipeline.patent.table_structure_cells` resolves a table
  row's token back to the molecule that row measured.

Numbering is **per page across both kinds of region**, not per region: a
paragraph is assembled from several text regions, so a per-region counter would
make one ``[MOL:0]`` mean two different drawings inside one rendered paragraph.
A drawing belongs to exactly one region — the one covering most of it — so one
drawing yields exactly one token, and a consumer selects its own by ``region``.

Coordinates are **top-left origin, y down**, in whatever unit the caller uses.
The producer passes page pixels; readers holding PDF points (bottom-left origin)
convert with :func:`top_left_bbox`.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass

from mbforge.domain.evidence import SourceEvidence
from mbforge.domain.evidence_kind import MOLECULE, category_of
from mbforge.foundation.inference.drawings import best_container, owns
from mbforge.service.pipeline.layout.labels import is_masked_region


@dataclass(frozen=True)
class DrawingToken:
    """One drawing printed inside one region, and the token it leaves."""

    region: str
    molecule: str
    token: str
    bbox: tuple[float, float, float, float]


def top_left_bbox(bbox_pdf: Sequence[float]) -> tuple[float, float, float, float]:
    """PDF points (bottom-left origin) → the top-left-origin space used here.

    Only the ordering matters, so the y axis is negated rather than offset by a
    page height the evidence rows do not carry.
    """
    x0, y0, x1, y1 = (float(value) for value in bbox_pdf)
    return (x0, -y1, x1, -y0)


def page_tokens(
    regions: Sequence[tuple[str, Sequence[float]]],
    molecules: Sequence[tuple[str, Sequence[float]]],
) -> list[DrawingToken]:
    """Every drawing printed inside a region, numbered in reading order.

    *regions* are the page's OCR'd regions — text and table alike. Ordering is
    the drawing's own top edge then left edge, so the numbers follow the page
    rather than the detector's output order.
    """
    frames = [values for _key, values in regions]
    spans: list[DrawingToken] = []
    for molecule_key, values in molecules:
        index = best_container(values, frames)
        if index is None or not owns(values, frames[index]):
            continue
        spans.append(
            DrawingToken(
                region=regions[index][0],
                molecule=molecule_key,
                token="",
                bbox=(
                    float(values[0]),
                    float(values[1]),
                    float(values[2]),
                    float(values[3]),
                ),
            )
        )
    spans.sort(key=lambda span: (span.bbox[1], span.bbox[0], span.molecule))
    return [
        DrawingToken(span.region, span.molecule, f"[MOL:{number}]", span.bbox)
        for number, span in enumerate(spans)
    ]


def evidence_tokens(
    rows: Sequence[SourceEvidence],
) -> dict[int, list[DrawingToken]]:
    """Per page, the tokens the stored evidence can resolve to a drawing.

    The reader's half of the contract: it recomputes the producer's ownership
    and numbering from the same geometry, so a token names the drawing the
    producer masked rather than whichever one a separate sort happens to reach
    first. Callers filter by ``region`` and by the token actually being printed
    in that region's text.
    """
    by_page: dict[int, list[SourceEvidence]] = {}
    for item in rows:
        by_page.setdefault(item.page, []).append(item)
    resolved: dict[int, list[DrawingToken]] = {}
    for page, page_rows in by_page.items():
        spans = page_tokens(
            [
                (item.evidence_id, top_left_bbox(item.bbox))
                for item in page_rows
                if is_masked_region(item.kind)
            ],
            [
                (item.evidence_id, top_left_bbox(item.bbox))
                for item in page_rows
                if category_of(item.kind) == MOLECULE
            ],
        )
        if spans:
            resolved[page] = spans
    return resolved


__all__ = ["DrawingToken", "evidence_tokens", "page_tokens", "top_left_bbox"]
