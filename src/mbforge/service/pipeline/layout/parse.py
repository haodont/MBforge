"""Layout-driven page parsing: render → detect → merge → reading order → text.

This is the orchestration the Extract branch uses when the local layout
detector is enabled. It produces one :class:`LayoutPage` per PDF page, each
carrying the merged/ordered region list with ``raw_text`` filled in for text
regions.

Pipeline inside one page:

    render (144 DPI)  →  Hiro-Layout regions and MolDet molecules
                      →  merge R1/R2/R5 intra-detector + R3/R4 cross-model
                      →  column_sort reading order  →  layout-guided text OCR
                      →  table crops with drawings masked, cell text read

One render per page is reused by every consumer — region detector, molecule
detector and text recognizer — so none of them disagree about geometry (the
fixed 2 px/pt mapping shared with ``LayoutSpan`` and ``SourceEvidence``).
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import numpy as np
from PIL import Image

from mbforge.foundation.inference import table_opencv
from mbforge.foundation.logger import get_logger
from mbforge.service.pipeline.layout.drawing_tokens import DrawingToken, page_tokens
from mbforge.service.pipeline.layout.labels import TABLE, TEXT_REGION_TYPES
from mbforge.service.pipeline.layout.merge import merge
from mbforge.service.pipeline.layout.reading_order import (
    assign as assign_reading_order,
)
from mbforge.service.pipeline.layout.regions import (
    build_regions,
    molecule_regions,
    px_box_to_pdf,
    px_per_pt,
)
from mbforge.service.pipeline.layout.table_html import html_table_to_markdown

logger = get_logger(__name__)

#: Contract render zoom: 2 px/pt = 144 DPI (matches ``_OCR_RENDER_ZOOM``).
DEFAULT_RENDER_ZOOM = 2.0

#: Detector confidence threshold (the source project's measured working point).
DEFAULT_CONF = 0.4

#: Table crops are re-rendered at this DPI for OCR; layout stays at 144 DPI.
DEFAULT_TABLE_OCR_DPI = 300.0

#: Do not re-render a table whose layout crop already has this many pixels.
#: Two library PDFs use 2560x3300 pt pages; their full-page tables are ~40 MP at
#: the layout render, so a 300 DPI re-render would add ~180 MB for no more
#: printed detail. Small tables on a normal page are the ones that benefit.
_TABLE_LAYOUT_PIXELS_SHARP = 12_000_000


class LayoutUnavailableError(RuntimeError):
    """The local layout detector could not run (missing weights / onnxruntime).

    Raised instead of silently returning empty pages: a layout-driven run must
    fail loudly rather than produce a document with no evidence.
    """


@dataclass
class LayoutPage:
    """One parsed page: merged regions plus the page frame they live in."""

    page_num: int  # 1-based
    width_pt: float
    height_pt: float
    dpi: float
    regions: list[dict[str, Any]] = field(default_factory=list)
    stats: dict[str, Any] = field(default_factory=dict)


def render_page_rgb(page: Any, zoom: float = DEFAULT_RENDER_ZOOM) -> np.ndarray:
    """Render one PyMuPDF page to an HWC uint8 RGB array at *zoom* px/pt."""
    import pymupdf

    pixmap = page.get_pixmap(matrix=pymupdf.Matrix(zoom, zoom), alpha=False)
    array = np.frombuffer(pixmap.samples, dtype=np.uint8)
    return array.reshape(pixmap.height, pixmap.width, pixmap.n)[:, :, :3].copy()


def parse_page_image(
    image: np.ndarray,
    *,
    doc_id: str,
    page_num: int,
    zoom: float = DEFAULT_RENDER_ZOOM,
    detector: Any | None = None,
    conf: float = DEFAULT_CONF,
    cross_model: bool = True,
    params: dict[str, Any] | None = None,
    molecule_bboxes: Sequence[Any] | None = None,
    pdf_page: Any | None = None,
    table_ocr_dpi: float = DEFAULT_TABLE_OCR_DPI,
) -> LayoutPage:
    """Detect, merge, order and read one already-rendered page.

    ``image`` is HWC uint8 **RGB** at *zoom* px/pt. Text regions are always read
    with the local recognizer. ``table`` regions use the OpenCV reader: a drawn
    rule grid when present, otherwise OCR line rows (best-effort enrichment).

    ``pdf_page`` is the same page as a PyMuPDF page when the caller has it. Table
    crops are then re-rendered from the PDF at ``table_ocr_dpi`` while every
    layout region and token keeps the *zoom* pixel space; without it the table
    reader falls back to the already-rendered ``image``.

    ``molecule_bboxes`` are MolDet's normalized boxes when the caller already
    scanned this page. The single-producer Extract passes them so one scan feeds
    both the mask and the recognizer; ``None`` runs MolDet here, which is what a
    standalone layout caller does. Either way the boxes are the authoritative
    molecule source: they keep a drawn structure out of a table's cell text, so
    masking cannot depend on an option. ``cross_model`` only decides whether the
    merge rules may use them to re-type a figure region that is really one
    molecule (R3) and keep a multi-molecule figure as a container (R4).
    """
    from mbforge.service.ports import get_runtime

    dpi = float(zoom) * 72.0
    scale = px_per_pt(dpi)
    page_size_px = (float(image.shape[1]), float(image.shape[0]))

    boxes = get_runtime().hiro_layout.detect_regions(image, detector, threshold=conf)
    regions, page_frame = build_regions(
        boxes,
        doc_id=doc_id,
        page=page_num,
        page_size_px=page_size_px,
        dpi=dpi,
    )
    molecules = (
        molecule_regions(
            molecule_bboxes,
            doc_id=doc_id,
            page=page_num,
            page_size_px=page_size_px,
            dpi=dpi,
        )
        if molecule_bboxes is not None
        else _detect_molecules(
            image,
            doc_id=doc_id,
            page=page_num,
            page_size_px=page_size_px,
            dpi=dpi,
        )
    )
    regions, merge_stats = merge(
        regions,
        molecules if cross_model else [],
        page_height_pt=page_frame["height_pt"],
        px_per_pt=scale,
        params=params,
    )
    # Reading order must be assigned once, on the final post-merge set.
    regions = assign_reading_order(regions, page_frame)

    # One numbering for the whole page: a drawing inside a paragraph and one
    # inside a table cell are the same kind of object and must not both be
    # "[MOL:0]". Readers resolve either by recomputing this same pass.
    tokens = page_tokens(
        [
            (str(r["region_id"]), r["bbox_px"])
            for r in regions
            if str(r.get("type")) in TEXT_REGION_TYPES or str(r.get("type")) == TABLE
        ],
        [(str(m["region_id"]), m["bbox_px"]) for m in molecules if m.get("bbox_px")],
    )
    text_stats = _fill_text(regions, image, tokens=tokens)
    table_stats = _fill_tables(
        regions,
        image,
        tokens=tokens,
        pdf_by_region={str(m["region_id"]): m.get("bbox_pdf") for m in molecules},
        pdf_page=pdf_page,
        table_ocr_dpi=table_ocr_dpi,
        layout_dpi=dpi,
        page_height_pt=float(page_frame["height_pt"]),
        layout_scale=scale,
    )

    return LayoutPage(
        page_num=page_num,
        width_pt=page_frame["width_pt"],
        height_pt=page_frame["height_pt"],
        dpi=dpi,
        regions=regions,
        stats={
            "detected": len(boxes),
            "molecules_detected": len(molecules),
            "regions": len(regions),
            **merge_stats,
            **text_stats,
            **table_stats,
        },
    )


def _detect_molecules(
    image: np.ndarray,
    *,
    doc_id: str,
    page: int,
    page_size_px: tuple[float, float],
    dpi: float,
) -> list[dict[str, Any]]:
    """MolDet's molecule boxes for one page, in the shape the mask and merge read.

    MolDet runs **after** the region detector and never nested inside it:
    each detector owns its model instance and runs its own forward pass. Both
    work off the one page render, so their boxes share a coordinate space and
    can be compared directly.

    These boxes always feed the table mask (a drawing must never be read as
    cell text); ``cross_model`` only lets them reach the R3/R4 merge rules.

    A failed detection degrades to no molecules. Detection is still the
    authoritative molecule source, so R3/R4 stay inert rather than failing a
    page whose layout is perfectly good.
    """
    from mbforge.service.ports import get_runtime

    try:
        result = get_runtime().moldet.detect_molecules(Image.fromarray(image))
    except Exception as exc:  # noqa: BLE001 — enrichment must never break a run
        logger.warning("Layout molecule detection failed: %s", exc)
        return []

    return molecule_regions(
        result.bboxes,
        doc_id=doc_id,
        page=page,
        page_size_px=page_size_px,
        dpi=dpi,
    )


def _fill_text(
    regions: list[dict[str, Any]],
    image: np.ndarray,
    *,
    tokens: Sequence[DrawingToken],
) -> dict[str, int]:
    """Recognize text inside text regions and store it on each region.

    A drawing printed inside a paragraph is masked before recognition and
    leaves a ``[MOL:n]`` token at its place, the same contract the table channel
    uses. Without the mask its atom labels are read as prose: ``CN120329282A``
    p27 ``[0061]`` came out as ``-S(=0)(=NH)-mv ww HN=S CH2CH3``.
    """
    text_regions = [r for r in regions if str(r.get("type")) in TEXT_REGION_TYPES]
    if not text_regions:
        return {"text_regions": 0}

    from mbforge.service.ports import get_runtime

    boxes = [(str(r["region_id"]), r["bbox_px"]) for r in text_regions]
    spans = [
        {"region": token.region, "token": token.token, "bbox": token.bbox}
        for token in tokens
        if token.region in {str(r["region_id"]) for r in text_regions}
    ]
    try:
        recognized = get_runtime().ocr_page_text.read_text_in_boxes(
            image, boxes, molecule_spans=spans
        )
    except Exception as exc:  # noqa: BLE001 — enrichment must never break a run
        logger.warning("Layout text recognition failed: %s", exc)
        recognized = {}

    filled = 0
    for region in text_regions:
        text = (recognized.get(str(region["region_id"])) or "").strip()
        region["text"] = text
        filled += 1 if text else 0
    return {
        "text_regions": len(text_regions),
        "text_filled": filled,
        "text_molecules_masked": len(spans),
    }


def _crop_region(image: np.ndarray, bbox_px: Sequence[float]) -> Image.Image:
    """Crop one region from the rendered page by its px ``[x0, y0, x1, y1]`` bbox."""
    x0, y0, x1, y1 = (max(0, round(value)) for value in bbox_px)
    height, width = image.shape[:2]
    x0, y0 = min(x0, width - 1), min(y0, height - 1)
    x1, y1 = min(x1, width), min(y1, height)
    return Image.fromarray(image[y0:y1, x0:x1])


@dataclass(frozen=True)
class _TableCrop:
    """One table crop plus the transform from page-pixel bboxes to crop pixels."""

    image: Image.Image
    clip: tuple[float, float, float, float] | None
    origin: tuple[float, float]
    page_height_pt: float
    layout_scale: float
    high_res: bool

    def token_box(self, bbox: Sequence[float]) -> tuple[float, float, float, float]:
        """Map a page-pixel drawing box into this crop's pixel space."""
        if self.clip is None:
            x0, y0 = self.origin
            return (
                float(bbox[0]) - x0,
                float(bbox[1]) - y0,
                float(bbox[2]) - x0,
                float(bbox[3]) - y0,
            )
        left, bottom, right, top = self.clip
        width = float(self.image.width)
        height = float(self.image.height)
        scale_x = width / max(1e-6, right - left)
        scale_y = height / max(1e-6, top - bottom)
        x0, y0, x1, y1 = px_box_to_pdf(bbox, self.page_height_pt, self.layout_scale)
        return (
            (x0 - left) * scale_x,
            (top - y1) * scale_y,
            (x1 - left) * scale_x,
            (top - y0) * scale_y,
        )

    def refit(self, box: Sequence[float]) -> _TableCrop:
        """Return a crop restricted to *box* in this crop's top-left pixels."""
        width, height = self.image.width, self.image.height
        x0, y0, x1, y1 = (round(float(value)) for value in box)
        x0, y0 = max(0, min(width - 1, x0)), max(0, min(height - 1, y0))
        x1, y1 = max(x0 + 1, min(width, x1)), max(y0 + 1, min(height, y1))
        if (x0, y0, x1, y1) == (0, 0, width, height):
            return self
        if self.clip is None:
            clip = None
            origin = (self.origin[0] + x0, self.origin[1] + y0)
        else:
            left, bottom, right, top = self.clip
            scale_x = (right - left) / max(1, width)
            scale_y = (top - bottom) / max(1, height)
            clip = (
                left + x0 * scale_x,
                top - y1 * scale_y,
                left + x1 * scale_x,
                top - y0 * scale_y,
            )
            origin = (0.0, 0.0)
        return _TableCrop(
            image=self.image.crop((x0, y0, x1, y1)),
            clip=clip,
            origin=origin,
            page_height_pt=self.page_height_pt,
            layout_scale=self.layout_scale,
            high_res=self.high_res,
        )

    def page_pdf_box(self) -> tuple[float, float, float, float]:
        """This crop's bounds in PDF points (bottom-left origin)."""
        if self.clip is not None:
            return self.clip
        x0, y0 = self.origin
        return px_box_to_pdf(
            (x0, y0, x0 + self.image.width, y0 + self.image.height),
            self.page_height_pt,
            self.layout_scale,
        )

    def page_px_box(self) -> tuple[float, float, float, float]:
        """This crop's bounds in the layout render's top-left pixels."""
        if self.clip is None:
            x0, y0 = self.origin
            return (x0, y0, x0 + self.image.width, y0 + self.image.height)
        left, bottom, right, top = self.clip
        scale = self.layout_scale
        page_height_px = self.page_height_pt * scale
        return (
            left * scale,
            page_height_px - top * scale,
            right * scale,
            page_height_px - bottom * scale,
        )


def _render_table_crop(
    pdf_page: Any,
    bbox_pdf: Sequence[float],
    *,
    dpi: float,
    page_height_pt: float,
    layout_scale: float,
) -> _TableCrop | None:
    """Render one table region from the PDF at *dpi*, or ``None`` on failure."""
    try:
        import pymupdf

        # Layout boxes are PDF points with a bottom-left origin; PyMuPDF clips
        # in top-left pixels. Mirroring only one coordinate shifts the crop
        # vertically, pulling in prose above the table and cutting its last
        # rows off.
        left, bottom, right, top = (float(value) for value in bbox_pdf)
        clip = (
            pymupdf.Rect(left, page_height_pt - top, right, page_height_pt - bottom)
            & pdf_page.rect
        )
        if clip.is_empty or clip.width <= 0 or clip.height <= 0:
            return None
        zoom = float(dpi) / 72.0
        pixmap = pdf_page.get_pixmap(
            matrix=pymupdf.Matrix(zoom, zoom), clip=clip, alpha=False
        )
        array = np.frombuffer(pixmap.samples, dtype=np.uint8).reshape(
            pixmap.height, pixmap.width, pixmap.n
        )
        rgb = array[:, :, :3] if array.ndim == 3 else np.stack([array] * 3, -1)
        return _TableCrop(
            image=Image.fromarray(rgb.copy()),
            # Keep the crop's bounds in the bottom-left frame the token mapper
            # uses; ``clip`` above is only the renderer's top-left view.
            clip=(
                clip.x0,
                page_height_pt - clip.y1,
                clip.x1,
                page_height_pt - clip.y0,
            ),
            origin=(0.0, 0.0),
            page_height_pt=page_height_pt,
            layout_scale=layout_scale,
            high_res=True,
        )
    except Exception as exc:  # noqa: BLE001 — fall back to the layout render
        logger.warning("Table high-resolution render failed: %s", exc)
        return None


def _table_crop(
    image: np.ndarray,
    region: Mapping[str, Any],
    *,
    pdf_page: Any | None,
    table_ocr_dpi: float,
    layout_dpi: float,
    page_height_pt: float,
    layout_scale: float,
) -> _TableCrop:
    """High-resolution table crop when possible, layout render otherwise."""
    bbox_pdf = tuple(float(value) for value in region.get("bbox_pdf") or ())
    bbox_px = [float(value) for value in region["bbox_px"]]
    layout_pixels = max(0.0, bbox_px[2] - bbox_px[0]) * max(
        0.0, bbox_px[3] - bbox_px[1]
    )
    if (
        pdf_page is not None
        and table_ocr_dpi > layout_dpi + 0.5
        and len(bbox_pdf) == 4
        and layout_pixels < _TABLE_LAYOUT_PIXELS_SHARP
    ):
        rendered = _render_table_crop(
            pdf_page,
            bbox_pdf,
            dpi=table_ocr_dpi,
            page_height_pt=page_height_pt,
            layout_scale=layout_scale,
        )
        if rendered is not None:
            return rendered
    crop = _crop_region(image, region["bbox_px"])
    return _TableCrop(
        image=crop,
        clip=bbox_pdf if len(bbox_pdf) == 4 else None,
        origin=(float(region["bbox_px"][0]), float(region["bbox_px"][1])),
        page_height_pt=page_height_pt,
        layout_scale=layout_scale,
        high_res=False,
    )


def _refine_table_crop(
    crop: _TableCrop,
) -> tuple[_TableCrop, table_opencv.TableGrid | None]:
    """Trim a table crop to its rule grid and return the grid it now exposes."""
    box = table_opencv.table_content_box(np.asarray(crop.image))
    if box is None:
        return crop, None
    refined = crop.refit(box)
    if refined is crop:
        return crop, None
    return refined, table_opencv.detect_grid(np.asarray(refined.image))


def _fill_tables(
    regions: list[dict[str, Any]],
    image: np.ndarray,
    *,
    tokens: Sequence[DrawingToken],
    pdf_by_region: Mapping[str, Any],
    pdf_page: Any | None = None,
    table_ocr_dpi: float = DEFAULT_TABLE_OCR_DPI,
    layout_dpi: float,
    page_height_pt: float,
    layout_scale: float,
) -> dict[str, int]:
    """Recognize ``table`` region content and store HTML + Markdown.

    The OpenCV reader handles both ruled tables (drawn grid) and borderless
    tables (OCR line rows). The raw HTML is kept on ``region["html"]`` and the
    Markdown pipe table on ``region["text"]``. If conversion fails, text
    retains the raw HTML for ``SourceEvidence`` and review rather than guessing
    column alignment. Recognition is best-effort enrichment: missing OpenCV or
    a failed OCR leaves the region empty and never breaks the page.

    A table that draws structures inside its cells is parsed as text, always:
    the drawings it owns are blanked for cell-text recognition and replaced by
    the ``[MOL:n]`` token the page-wide pass numbered them with. The token keeps
    the molecule's row/column position; ``region["molecule_cells"]`` records
    token → molecule (PDF coordinates) so the evidence layer can fold in the
    printed label the molecule pass read from the crop.
    """
    table_regions = [r for r in regions if str(r.get("type")) == TABLE]
    if not table_regions:
        return {"table_regions": 0}

    filled = 0
    unconverted = 0
    masked_tables = 0
    masked_molecules = 0
    opencv_tables = 0
    high_res_tables = 0
    cell_reads = 0
    low_confidence_cells = 0
    for region in table_regions:
        try:
            crop = _table_crop(
                image,
                region,
                pdf_page=pdf_page,
                table_ocr_dpi=table_ocr_dpi,
                layout_dpi=layout_dpi,
                page_height_pt=page_height_pt,
                layout_scale=layout_scale,
            )
            high_res_tables += 1 if crop.high_res else 0
            source_crop = crop
            crop, grid = _refine_table_crop(crop)
            if crop is not source_crop:
                region["bbox_pdf"] = [
                    round(float(value), 2) for value in crop.page_pdf_box()
                ]
                region["bbox_px"] = [
                    round(float(value), 2) for value in crop.page_px_box()
                ]
            molecule_cells = [
                {
                    "token": token.token,
                    "bbox": list(crop.token_box(token.bbox)),
                    "bbox_pdf": list(pdf_by_region.get(token.molecule) or []),
                    "region_id": token.molecule,
                }
                for token in tokens
                if token.region == str(region["region_id"])
            ]
            if molecule_cells:
                region["molecule_cells"] = [
                    {
                        "token": item["token"],
                        "region_id": item["region_id"],
                        "bbox_pdf": item["bbox_pdf"],
                    }
                    for item in molecule_cells
                ]
                masked_tables += 1
                masked_molecules += len(molecule_cells)
            recognition = table_opencv.recognize_table(
                crop.image, molecule_cells=molecule_cells, grid=grid
            )
            html = recognition.html.strip()
            if recognition.cells:
                region["table_cells"] = [
                    {
                        "row": cell.row,
                        "column": cell.column,
                        "text": cell.text,
                        "confidence": round(cell.confidence, 4),
                        "source": cell.source,
                    }
                    for cell in recognition.cells
                ]
                cell_reads += len(recognition.cells)
                low_confidence_cells += sum(
                    1
                    for cell in recognition.cells
                    if cell.text
                    and cell.confidence < table_opencv.CELL_CONFIDENCE_FLOOR
                )
            if html:
                opencv_tables += 1
        except Exception as exc:  # noqa: BLE001 — enrichment must never break a run
            logger.warning("Layout table recognition failed: %s", exc)
            continue
        html = (html or "").strip()
        if not html:
            continue
        region["html"] = html
        markdown = html_table_to_markdown(html)
        if not markdown:
            region["text"] = html
            unconverted += 1
            logger.warning(
                "Layout table conversion failed at bbox %s; raw HTML retained",
                region["bbox_px"],
            )
            continue
        region["text"] = markdown
        filled += 1
    return {
        "table_regions": len(table_regions),
        "tables_filled": filled,
        "tables_unconverted": unconverted,
        "tables_molecule_masked": masked_tables,
        "table_molecules_masked": masked_molecules,
        "tables_opencv": opencv_tables,
        "tables_high_res": high_res_tables,
        "table_cells": cell_reads,
        "table_cells_low_confidence": low_confidence_cells,
    }


def parse_pdf_layout(
    pdf_path: str | Path,
    *,
    doc_id: str,
    zoom: float = DEFAULT_RENDER_ZOOM,
    detector: Any | None = None,
    conf: float = DEFAULT_CONF,
    cross_model: bool = True,
    max_pages: int | None = None,
    cancel_check: Any | None = None,
    params: dict[str, Any] | None = None,
    table_ocr_dpi: float = DEFAULT_TABLE_OCR_DPI,
) -> list[LayoutPage]:
    """Parse every page of a PDF through the local layout pipeline."""
    import pymupdf

    pages: list[LayoutPage] = []
    document = pymupdf.open(str(pdf_path))
    try:
        count = document.page_count
        if max_pages is not None:
            count = min(count, max_pages)
        for index in range(count):
            if cancel_check is not None:
                cancel_check()
            page = document.load_page(index)
            image = render_page_rgb(page, zoom)
            parsed = parse_page_image(
                image,
                doc_id=doc_id,
                page_num=index + 1,
                zoom=zoom,
                detector=detector,
                conf=conf,
                cross_model=cross_model,
                params=params,
                pdf_page=page,
                table_ocr_dpi=table_ocr_dpi,
            )
            pages.append(parsed)
            logger.info(
                "Layout page %d/%d: %d regions (%d text)",
                index + 1,
                count,
                len(parsed.regions),
                parsed.stats.get("text_filled", 0),
            )
    finally:
        document.close()
    return pages


__all__ = [
    "DEFAULT_CONF",
    "DEFAULT_RENDER_ZOOM",
    "DEFAULT_TABLE_OCR_DPI",
    "LayoutPage",
    "LayoutUnavailableError",
    "parse_page_image",
    "parse_pdf_layout",
    "render_page_rgb",
]
