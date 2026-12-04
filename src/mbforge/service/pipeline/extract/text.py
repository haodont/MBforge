"""Extract-branch text and layout from the single local producer.

Page text, layout spans and coordinate frames all come from the local
Hiro-Layout producer (:mod:`mbforge.service.pipeline.layout.parse`), driven by
the one render/detect/recognize pass in
:mod:`mbforge.service.pipeline.detection.extraction.coordinator`. There is no
cloud OCR provider and no native PyMuPDF text source — page content is uniform
so the evidence model downstream (``source_evidence``) has a single coordinate
and ``block_type`` convention.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any

from mbforge.foundation.logger import get_logger
from mbforge.service.pipeline.cancellation import CancelCheck
from mbforge.service.pipeline.layout.parse import LayoutUnavailableError

logger = get_logger("mbforge.service.pipeline.extract.text")


@dataclass
class PageContent:
    page_num: int  # 1-based
    text: str
    ocr_dpi: int = 0
    regions: list[dict[str, Any]] = field(default_factory=list)
    """Typed layout regions as the detector emitted them.

    Each entry carries the producer's own ``kind`` label, ``bbox`` (PDF points,
    bottom-left) and any recognized ``text``.
    """
    ocr_backend: str | None = None
    ocr_attempts: int = 0
    ocr_elapsed_ms: int = 0
    ocr_error: str | None = None


@dataclass
class ExtractedDocument:
    raw_text: str
    page_count: int
    parser: str = "layout"
    title: str | None = None
    pages: list[PageContent] = field(default_factory=list)
    ocr_stats: dict[str, Any] = field(default_factory=dict)


def extract_document(
    pdf_path: str,
    *,
    doc_id: str,
    library_root: str,
    layout_config: dict | None = None,
    cancel_check: CancelCheck | None = None,
    staging_dir: str | None = None,
) -> tuple[ExtractedDocument, list[Any]]:
    """Extract layout, text and molecules in one scan of the document.

    One render and one MolDet pass per page feed both halves: the boxes mask the
    drawings out of text/table recognition and cut the crops MolParser reads.
    The molecule observations therefore carry the exact boxes the ``[MOL:n]``
    tokens were numbered from.

    Raises:
        LayoutUnavailableError: when the detector is unavailable, or when no
            page yielded any text — a run must not silently degrade into an
            evidenceless document.
    """
    from mbforge.foundation.config import load_global_config
    from mbforge.service.pipeline.detection.extraction import (
        extract_document_from_pdf,
    )
    from mbforge.service.pipeline.layout.parse import (
        DEFAULT_CONF,
        DEFAULT_TABLE_OCR_DPI,
    )
    from mbforge.service.ports import get_runtime

    detector = get_runtime().hiro_layout.get_hiro()
    if not detector.is_available():
        raise LayoutUnavailableError(
            "Hiro-Layout model is not available; cannot produce a local layout "
            f"(weights: {detector.model_path})"
        )

    config = layout_config or {}
    render_dpi = float(load_global_config().moldet.detection_dpi)
    layout_pages, results = extract_document_from_pdf(
        pdf_path,
        library_root,
        doc_id,
        layout_options={
            "doc_id": doc_id,
            "zoom": render_dpi / 72.0,
            "detector": detector,
            "conf": float(config.get("conf_threshold", DEFAULT_CONF)),
            "cross_model": bool(config.get("cross_model", True)),
            "params": config.get("params"),
            "pdf_path": str(pdf_path),
            "table_ocr_dpi": float(config.get("table_ocr_dpi", DEFAULT_TABLE_OCR_DPI)),
        },
        max_pages=config.get("max_pages_per_doc"),
        cancel_check=cancel_check,
        staging_dir=staging_dir,
    )
    return _document_from_pages(layout_pages, detector.backend), results


def _document_from_pages(layout_pages: list[Any], backend: str) -> ExtractedDocument:
    """Assemble the readable document from the parsed pages."""
    pages: list[PageContent] = []
    region_counts: list[int] = []
    for layout_page in layout_pages:
        regions = [_artifact_region(region) for region in layout_page.regions]
        page_text = "\n".join(
            str(region.get("text") or "").strip()
            for region in regions
            if str(region.get("text") or "").strip()
        )
        pages.append(
            PageContent(
                page_num=layout_page.page_num,
                text=page_text,
                ocr_dpi=round(layout_page.dpi),
                regions=regions,
                ocr_backend=f"layout:{backend}",
            )
        )
        region_counts.append(len(regions))

    full_text = "\n\n".join(page.text for page in pages if page.text.strip())
    if not full_text.strip():
        # Same rationale as a missing detector: an evidenceless document is a
        # defect, not a result.
        raise LayoutUnavailableError(
            f"the local layout producer read no text from any of the {len(pages)} "
            "page(s); refusing to publish an evidenceless document"
        )

    return ExtractedDocument(
        raw_text=full_text,
        page_count=len(pages),
        parser="layout",
        title=_extract_title(pages[0].text if pages else ""),
        pages=pages,
        ocr_stats={
            "pages_requested": len(pages),
            "pages_succeeded": sum(1 for page in pages if page.text.strip()),
            "pages_failed": sum(1 for page in pages if not page.text.strip()),
            "backend_counts": {backend: len(pages)},
            "regions": region_counts,
            "elapsed_ms": 0,
        },
    )


def _artifact_region(region: dict[str, Any]) -> dict[str, Any]:
    """Project a layout region onto the evidence region shape."""
    projected = {
        "region_id": str(region.get("region_id", "")),
        "kind": str(region.get("label", "")),
        "type": str(region.get("type", "")),
        "bbox": [round(float(v), 2) for v in region.get("bbox_pdf", [])],
        "score": round(float(region.get("score", 0.0)), 4),
        "reading_order": int(region.get("reading_order", 0)),
        "source": str(region.get("source", "")),
        "text": str(region.get("text") or ""),
    }
    # A masked table carries the token → molecule mapping (PDF points); the
    # evidence layer folds the printed label back into the cell through it.
    table_cells = region.get("table_cells")
    if table_cells:
        projected["table_cells"] = [
            {
                "row": int(cell.get("row", 0)),
                "column": int(cell.get("column", 0)),
                "text": str(cell.get("text") or ""),
                "confidence": float(cell.get("confidence") or 0.0),
                "source": str(cell.get("source") or ""),
            }
            for cell in table_cells
        ]
    cells = region.get("molecule_cells")
    if cells:
        projected["molecule_cells"] = [
            {
                "token": str(cell.get("token", "")),
                "region_id": str(cell.get("region_id", "")),
                "bbox_pdf": [round(float(v), 2) for v in cell.get("bbox_pdf") or []],
            }
            for cell in cells
        ]
    return projected


_WIPO_TITLE_RE = re.compile(r"^\(54\)\s*(?:Title|发明名称|题目)?\s*[:：]?\s*(.+)$")
_CJK_RE = re.compile(r"[一-鿿]")
_BIBLIO_RE = re.compile(r"^\(\d{1,3}\)\s+")
_ALL_CAPS_RE = re.compile(r"^[A-Z][A-Z\s&\-,/]{4,}$")
_HEADER_PHRASES = {
    "INTERNATIONAL APPLICATION PUBLISHED UNDER THE PATENT COOPERATION TREATY (PCT)",
    "INTERNATIONAL APPLICATION PUBLISHED UNDER THE PATENT COOPERATION TREATY",
}
# Publication/application dates must never become the document title
# (they are the first non-bibliographic line after ``(43)``/``(22)``).
_DATE_LIKE_RE = re.compile(
    r"^(?:\d{4}\s*年\s*\d{1,2}\s*月|\d{1,2}[./-]\d{1,2}[./-]\d{2,4}|"
    r"\d{4}[./-]\d{1,2}[./-]\d{1,2}|[A-Z][a-z]+\s+\d{1,2},\s*\d{4})"
)
_IMAGE_LINK_RE = re.compile(r"^!\[.*\]\(.*\)\s*$")


def _explicit_title(lines: list[str]) -> str | None:
    for line in lines:
        for prefix in ["Title:", "标题：", "题目："]:
            if line.strip().startswith(prefix):
                rest = line.strip()[len(prefix) :].strip()
                if rest and 3 < len(rest) < 200:
                    return rest
    return None


def _wipo_title(lines: list[str]) -> str | None:
    titles = [
        m.group(1).strip()
        for line in lines
        if (m := _WIPO_TITLE_RE.match(line.strip()))
        and 3 < len(m.group(1).strip()) < 200
    ]
    if not titles:
        return None
    return next((t for t in titles if _CJK_RE.search(t)), titles[0])


def _heuristic_title(lines: list[str]) -> str | None:
    candidate_with_caps = None  # remember the first ALL-CAPS line as fallback
    for line in lines:
        s = line.strip()
        if not s or not (3 < len(s) < 200) or s.isdigit():
            continue
        # OCR markdown may open with a logo/figure image reference.
        if _IMAGE_LINK_RE.match(s) or _DATE_LIKE_RE.match(s) or _BIBLIO_RE.match(s):
            continue
        if s in _HEADER_PHRASES:
            continue
        if _ALL_CAPS_RE.match(s):
            # Patent titles are often ALL-CAPS — remember as fallback but keep
            # scanning for a more specific line.
            if candidate_with_caps is None:
                candidate_with_caps = s
            continue
        return s
    return candidate_with_caps


def _extract_title(text: str) -> str | None:
    """Extract a title from the first page text.

    Strategy:
    1. If a line starts with ``Title:`` / ``标题：`` / ``题目：``, take the rest.
    2. WIPO bibliographic pages carry the real title on the ``(54)`` line
       (``(54) Title: ...`` / ``(54) 发明名称: ...``) — prefer it over any
       heuristic candidate, and prefer the CJK variant when both an English
       and a native-language ``(54)`` line exist.
    3. Otherwise pick the first substantive non-empty line, skipping:
       - PCT/WIPO bibliographic headers (``(NN) ...``)
       - Classification codes (``(51) ...``)
       - Image references and date-like lines (publication date, etc.)
       - Long ALL-CAPS lines
    4. Cap at 200 chars.
    """
    if not text:
        return None
    lines = text.split("\n")
    # The (54) block sits after applicants/inventors (~line 50), so scan deep.
    return (
        _explicit_title(lines[:30])
        or _wipo_title(lines[:100])
        or _heuristic_title(lines[:30])
    )
