"""The compressed document catalog consumed by agents and the browser.

The tree is a *navigation projection* over the committed Patent facts and the
canonical SQL evidence rows. It is not a second fact store:

* every leaf points at exactly one ``evidence_id``;
* a section node is one example/preparation/assay the document declares;
* a group node is one printed object with its caption (table, figure, formula);
* children are ordered by the document's own reading order, so example 1 is
  always followed by example 2 when the document prints them in that order.

The projection is cached as ``storage/{doc_id}/document_tree.json``. A cache is
reused only while its ``version``/``doc_id``/``revision`` match the committed
facts; otherwise it is rebuilt from SQL evidence, so the file is disposable and
the committed facts remain authoritative.
"""

from __future__ import annotations

import json
import re
from collections import Counter
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from mbforge.domain.evidence import SourceEvidence
from mbforge.domain.evidence_kind import (
    IMAGE,
    MOLECULE,
    TABLE,
    TEXT_CATEGORIES,
    category_of,
    register_kinds,
)
from mbforge.foundation.layout import LibraryLayout
from mbforge.foundation.logger import get_logger
from mbforge.service.pipeline.artifacts.evidence_join import load_document_evidence
from mbforge.service.pipeline.artifacts.json_io import (
    read_json_object,
    write_json_atomic,
)
from mbforge.service.pipeline.layout.labels import kind_vocab, region_type_of
from mbforge.service.use_cases.documents.patent_facts import load_patent_facts

logger = get_logger(__name__)

#: Bump when a node field or the grouping rules change; old caches are rebuilt.
TREE_VERSION = 6

#: A leaf carries a preview, never the whole payload. Full text is fetched only
#: when a caller explicitly asks for it.
PREVIEW_CHARS = 160

#: A caption must be short enough to be a caption rather than prose.
_CAPTION_MAX_CHARS = 300

_TABLE_CAPTION_RE = re.compile(r"^\s*(?:表|table)\s*[0-9A-Za-z]", re.IGNORECASE)
_FIGURE_CAPTION_RE = re.compile(
    r"^\s*(?:图\s*[0-9]|fig(?:ure)?(?![A-Za-z])\.?\s*[0-9A-Za-z])", re.IGNORECASE
)
# A patent prints its publication paragraph marker before the caption
# (``[0601]表1…``); the marker is page furniture, not part of the caption.
_CAPTION_MARKER_RE = re.compile(r"^\s*(?:[\[(]\s*\d{1,4}\s*[\])]|\d{1,4}[.、])\s*")
# A caption names its object; a sentence that merely mentions ``Table 1`` or
# ``FIG. 1`` is prose and must not be attached to the next object.
_CAPTION_PROSE_RE = re.compile(
    r"(?:lists|shows|summari[sz]|provides|presents|contains|describes|reports|"
    r"显示|列出|表明|总结|给出|描述)",
    re.IGNORECASE,
)
# Some filings print the bare word ``TABLE`` above the table instead of a
# numbered caption (real corpus: fbd7a293 p28).
_TABLE_LABEL_RE = re.compile(r"^\s*TABLE\s*$", re.IGNORECASE)
_PAGE_FURNITURE_KINDS = frozenset(
    {
        "head",
        "foot",
        "bib",
        "noise",
        "mnote",
        "lineno",
        "colno",
        "srep",
        "toc",
    }
)
_FORMULA_ID_RE = re.compile(
    r"^\s*(?:[（(]\s*(?:[0-9]{1,4}|[IVXivx]{1,8})\s*[)）]|"
    r"式\s*[（(]?\s*[0-9A-Za-zIVXivx]{1,8}\s*[)）]?)\s*$"
)
_EXAMPLE_TOKEN_RE = re.compile(
    r"(?:实施例|実施例|制备例|对比例|比较例|参考例|example)\s*([0-9]+[A-Za-z]?)",
    re.IGNORECASE,
)

# Evidence-kind registration belongs to the producer; importing the evidence
# reader normally does it, but a process that only opens the read capability
# must still be able to classify a label.
register_kinds(kind_vocab())


def _category(row: SourceEvidence) -> str:
    return category_of(row.kind)


def _preview(text: object) -> str:
    value = " ".join(str(text or "").split())
    if len(value) <= PREVIEW_CHARS:
        return value
    return f"{value[: PREVIEW_CHARS - 1]}…"


def _molecule_preview(raw_text: str) -> str:
    """Name/SMILES from a molecule observation; never the observation JSON."""
    try:
        payload = json.loads(raw_text)
    except (TypeError, ValueError):
        return _preview(raw_text)
    if not isinstance(payload, dict):
        return _preview(raw_text)
    for key in ("name", "smiles", "esmiles"):
        value = str(payload.get(key) or "").strip()
        if value:
            return _preview(value)
    return ""


def _is_text(row: SourceEvidence) -> bool:
    try:
        return _category(row) in TEXT_CATEGORIES and bool(row.raw_text.strip())
    except KeyError:
        return False


def _is_formula(row: SourceEvidence) -> bool:
    try:
        return region_type_of(row.kind) == "formula" and bool(row.raw_text.strip())
    except KeyError:
        return False


def _caption_text(row: SourceEvidence) -> str:
    return _CAPTION_MARKER_RE.sub("", row.raw_text.strip()).strip()


def _is_marker_only(row: SourceEvidence) -> bool:
    return _is_text(row) and not _caption_text(row)


def _is_table_caption(row: SourceEvidence) -> bool:
    text = _caption_text(row)
    if not _is_text(row) or not text or len(text) > _CAPTION_MAX_CHARS:
        return False
    if _CAPTION_PROSE_RE.search(text):
        return False
    return (
        _TABLE_CAPTION_RE.match(text) is not None
        or _TABLE_LABEL_RE.match(text) is not None
    )


def _is_figure_caption(row: SourceEvidence) -> bool:
    text = _caption_text(row)
    if not _is_text(row) or not text or len(text) > _CAPTION_MAX_CHARS:
        return False
    if _CAPTION_PROSE_RE.search(text):
        return False
    return _FIGURE_CAPTION_RE.match(text) is not None


def _is_formula_id(row: SourceEvidence) -> bool:
    # ``(21)`` is a formula number, not a publication marker; do not strip it.
    text = row.raw_text.strip()
    return _is_text(row) and len(text) <= 40 and _FORMULA_ID_RE.match(text) is not None


def _safe_category(row: SourceEvidence) -> str:
    try:
        return _category(row)
    except KeyError:
        return ""


def _is_page_furniture(row: SourceEvidence, max_y: float) -> bool:
    """True for a row that cannot separate a caption from its object.

    Page headers, footers, empty regions, molecule observations and bare
    paragraph markers are layout furniture. A ``sec`` block in the top margin is
    the printed page header (real corpus: ``说明书`` at the top of a CN page),
    not a content heading; ordinary text near the top is left alone because a
    table label/caption may sit there.
    """
    if row.kind in _PAGE_FURNITURE_KINDS:
        return True
    if not row.raw_text.strip():
        return True
    if _is_marker_only(row):
        return True
    category = _safe_category(row)
    if category in (IMAGE, MOLECULE):
        return True
    return row.kind == "sec" and row.bbox[1] >= max_y * 0.9


def _first_content_on_page(
    rows: Sequence[SourceEvidence],
    index: int,
    *,
    page: int,
    consumed: set[int],
    max_y: float,
) -> bool:
    for position in range(index - 1, -1, -1):
        row = rows[position]
        if row.page != page:
            break
        if position in consumed or _is_page_furniture(row, max_y):
            continue
        return False
    return True


def _find_table_caption(
    rows: Sequence[SourceEvidence],
    index: int,
    *,
    consumed: set[int],
    max_y_by_page: dict[int, float],
) -> int | None:
    """Find the caption printed immediately before a table, including a page break.

    A patent often prints the caption at the bottom of one page and the table at
    the top of the next. Crossing that break is allowed only when the table is
    the first content on its page and the previous page's last content is the
    caption; a paragraph or another table between them stops the search.
    """
    page = rows[index].page
    max_y = max_y_by_page.get(page, 0.0)

    for position in range(index - 1, -1, -1):
        row = rows[position]
        if row.page != page:
            break
        if position in consumed or _is_page_furniture(row, max_y):
            continue
        if _is_table_caption(row):
            return position
        return None

    if not _first_content_on_page(
        rows, index, page=page, consumed=consumed, max_y=max_y
    ):
        return None
    previous_page = page - 1
    for position in range(index - 1, -1, -1):
        row = rows[position]
        if row.page > previous_page:
            continue
        if row.page < previous_page:
            break
        if position in consumed or _is_page_furniture(
            row, max_y_by_page.get(previous_page, 0.0)
        ):
            continue
        if _is_table_caption(row):
            return position
        return None
    return None


def _contains(
    outer: Sequence[float], inner: Sequence[float], tolerance: float = 2.0
) -> bool:
    if len(outer) != 4 or len(inner) != 4:
        return False
    return (
        float(outer[0]) <= float(inner[0]) + tolerance
        and float(outer[1]) <= float(inner[1]) + tolerance
        and float(outer[2]) >= float(inner[2]) - tolerance
        and float(outer[3]) >= float(inner[3]) - tolerance
    )


def _area(bbox: Sequence[float]) -> float:
    return max(0.0, float(bbox[2]) - float(bbox[0])) * max(
        0.0, float(bbox[3]) - float(bbox[1])
    )


def _vertical_gap(image: Sequence[float], caption: Sequence[float]) -> float:
    if float(caption[1]) >= float(image[3]):
        return float(caption[1]) - float(image[3])
    if float(caption[3]) <= float(image[1]):
        return float(image[1]) - float(caption[3])
    return 0.0


def _horizontal_overlap(image: Sequence[float], caption: Sequence[float]) -> float:
    return min(float(image[2]), float(caption[2])) - max(
        float(image[0]), float(caption[0])
    )


def _assign_figure_captions(
    rows: Sequence[SourceEvidence],
) -> tuple[dict[int, list[int]], set[int]]:
    """Attach figure labels to the drawing that geometrically owns them.

    A caption printed inside its image (the common grid form) wins by
    containment; a caption just above/below with horizontal overlap is the
    fallback. A label outside every drawing is left unassigned rather than
    guessed onto a neighbour.
    """
    images = [
        (index, row) for index, row in enumerate(rows) if _safe_category(row) == IMAGE
    ]
    captions = [
        (index, row) for index, row in enumerate(rows) if _is_figure_caption(row)
    ]
    assigned: dict[int, list[int]] = {}
    for caption_index, caption in captions:
        best: tuple[tuple[int, float], int] | None = None
        for image_index, image in images:
            if image.page != caption.page:
                continue
            if _contains(image.bbox, caption.bbox):
                score = (0, _area(image.bbox))
            else:
                gap = _vertical_gap(image.bbox, caption.bbox)
                if gap > 60.0 or _horizontal_overlap(image.bbox, caption.bbox) <= 0:
                    continue
                score = (1, gap)
            if best is None or score < best[0]:
                best = (score, image_index)
        if best is not None:
            assigned.setdefault(best[1], []).append(caption_index)
    return assigned, {index for index, _ in captions}


def _leaf(
    node_id: str,
    kind: str,
    row: SourceEvidence,
    *,
    label: str | None = None,
) -> dict[str, Any]:
    preview = (
        _molecule_preview(row.raw_text)
        if kind == "molecule"
        else _preview(row.raw_text)
    )
    return {
        "node_id": node_id,
        "kind": kind,
        "label": label or kind.replace("_", " ").title(),
        "status": "complete",
        "page": row.page,
        "evidence_id": row.evidence_id,
        "preview": preview,
        "text_chars": len(row.raw_text),
        "child_count": 0,
        "children": [],
    }


def _group(
    node_id: str,
    kind: str,
    label: str,
    row: SourceEvidence,
    children: list[dict[str, Any]],
    *,
    counts: dict[str, int] | None = None,
    caption: str | None = None,
    summary: str = "",
) -> dict[str, Any]:
    group_counts = dict(counts or {})
    status = "complete"
    if group_counts.get("readings") is not None and group_counts.get(
        "readings", 0
    ) != group_counts.get("readings_bound", 0):
        status = "partial"
    return {
        "node_id": node_id,
        "kind": kind,
        "label": label,
        "status": status,
        "page": row.page,
        "caption": caption,
        "summary": summary,
        "counts": group_counts,
        "child_count": len(children),
        "children": children,
    }


def _is_bound(
    measurement: dict[str, Any], entry_by_id: dict[str, dict[str, Any]]
) -> bool:
    if str(measurement.get("mol_id") or "").strip():
        return True
    entry = entry_by_id.get(str(measurement.get("compound_entry_id") or ""))
    return bool(entry and str(entry.get("entity_id") or "").strip())


def _measurement_counts(
    measurements: Sequence[dict[str, Any]],
    entry_by_id: dict[str, dict[str, Any]],
    evidence_id: str | None = None,
) -> tuple[int, int]:
    selected = [
        measurement
        for measurement in measurements
        if evidence_id is None or evidence_id in (measurement.get("evidence_ids") or [])
    ]
    return len(selected), sum(
        1 for measurement in selected if _is_bound(measurement, entry_by_id)
    )


def _example_token(title: str) -> str | None:
    match = _EXAMPLE_TOKEN_RE.search(title)
    return match.group(1) if match is not None else None


def _section_kind(kind: str) -> str:
    normalized = re.sub(r"[^a-z]+", "", str(kind or "").casefold())
    return normalized or "section"


def _section_measurements(
    facts: Any,
    section: Any,
    evidence_ids: set[str],
    entry_by_id: dict[str, dict[str, Any]],
) -> list[dict[str, Any]]:
    """Readings the section owns, plus readings printed in its own blocks.

    The first pass follows the entry a reading names, so an example node shows
    its compounds' readings even when the activity table is printed in a later
    assay section. The second pass keeps a reading printed in this section when
    no entry owns it (an unbound reading). Both passes are deduplicated by
    ``measurement_id``.
    """
    selected: dict[str, dict[str, Any]] = {}
    for measurement in facts.measurements:
        if not isinstance(measurement, dict):
            continue
        entry = entry_by_id.get(str(measurement.get("compound_entry_id") or ""))
        if entry is not None and entry.get("section_id") == section.section_id:
            measurement_id = str(measurement.get("measurement_id") or "")
            if measurement_id:
                selected[measurement_id] = measurement
    for measurement in facts.measurements:
        if not isinstance(measurement, dict):
            continue
        if not set(measurement.get("evidence_ids") or []) & evidence_ids:
            continue
        measurement_id = str(measurement.get("measurement_id") or "")
        if measurement_id:
            selected.setdefault(measurement_id, measurement)
    return list(selected.values())


def _section_issues(
    facts: Any,
    evidence_ids: set[str],
    entry_ids: set[str],
    measurement_ids: set[str],
) -> list[dict[str, Any]]:
    selected: list[dict[str, Any]] = []
    seen: set[int] = set()
    for issue in facts.issues:
        if not isinstance(issue, dict):
            continue
        related = str(issue.get("related_fact_id") or "")
        if (
            set(issue.get("evidence_ids") or []) & evidence_ids
            or related in entry_ids
            or related in measurement_ids
        ):
            marker = id(issue)
            if marker not in seen:
                seen.add(marker)
                selected.append(issue)
    return selected


def _section_status(
    *,
    entries: Sequence[dict[str, Any]],
    readings: Sequence[dict[str, Any]],
    bound: int,
    issues: Sequence[dict[str, Any]],
    has_blocks: bool,
) -> str:
    unresolved_entries = [
        entry for entry in entries if not str(entry.get("entity_id") or "").strip()
    ]
    if not entries and not readings and not has_blocks:
        return "empty"
    if issues or len(unresolved_entries) > 0 or bound < len(readings):
        if bound or any(str(entry.get("entity_id") or "") for entry in entries):
            return "partial"
        return "unresolved"
    return "complete"


def _heading_id(section: Any) -> str | None:
    ids = list(getattr(section, "evidence_ids", []) or [])
    return ids[0] if ids else None


def _section_start(
    section: Any, index_by_id: dict[str, int], evidence: Sequence[SourceEvidence]
) -> int:
    for evidence_id in getattr(section, "evidence_ids", []) or []:
        position = index_by_id.get(str(evidence_id))
        if position is not None:
            return position
    page = getattr(section, "page_start", None)
    if isinstance(page, int):
        for position, row in enumerate(evidence):
            if row.page >= page:
                return position
    return len(evidence)


def _ordered_sections(
    sections: Sequence[Any],
    index_by_id: dict[str, int],
    evidence: Sequence[SourceEvidence],
) -> list[tuple[int, int, Any]]:
    ordered = [
        (_section_start(section, index_by_id, evidence), order, section)
        for order, section in enumerate(sections)
    ]
    ordered.sort(key=lambda item: (item[0], item[1]))
    return ordered


def _build_groups(  # noqa: C901 - one ordered pass over the section's blocks
    rows: Sequence[SourceEvidence],
    *,
    node_prefix: str,
    heading_id: str | None,
    measurements: Sequence[dict[str, Any]],
    entry_by_id: dict[str, dict[str, Any]],
) -> tuple[list[dict[str, Any]], Counter[str]]:
    """Turn one section's ordered evidence rows into groups and leaves."""
    consumed: set[int] = set()
    children: list[tuple[int, dict[str, Any]]] = []
    molecules: list[tuple[int, SourceEvidence]] = []
    counts: Counter[str] = Counter()
    table_number = figure_number = formula_number = paragraph_number = 0
    max_y_by_page: dict[int, float] = {}
    for row in rows:
        max_y_by_page[row.page] = max(
            max_y_by_page.get(row.page, 0.0), float(row.bbox[3])
        )
    # Reserve each table's caption before the text pass, so a caption printed
    # on the previous page is not also emitted as a paragraph.
    reserved_captions: set[int] = set()
    caption_by_table: dict[int, int] = {}
    for position, row in enumerate(rows):
        if _safe_category(row) != TABLE:
            continue
        caption_index = _find_table_caption(
            rows,
            position,
            consumed=reserved_captions,
            max_y_by_page=max_y_by_page,
        )
        if caption_index is not None:
            caption_by_table[position] = caption_index
            reserved_captions.add(caption_index)

    figure_captions, figure_labels = _assign_figure_captions(rows)

    def next_caption(index: int, predicate: Any) -> int | None:
        if index + 1 >= len(rows) or index + 1 in consumed:
            return None
        candidate = rows[index + 1]
        if candidate.page != rows[index].page or not predicate(candidate):
            return None
        return index + 1

    for index, row in enumerate(rows):
        if index in consumed:
            continue
        if heading_id is not None and row.evidence_id == heading_id:
            consumed.add(index)
            continue
        if index in reserved_captions or index in figure_labels:
            continue
        try:
            category = _category(row)
        except KeyError:
            category = ""

        if category == TABLE:
            caption_index = caption_by_table.get(index)
            caption = rows[caption_index] if caption_index is not None else None
            if caption_index is not None:
                consumed.add(caption_index)
            table_number += 1
            group_id = f"{node_prefix}/table:{table_number}"
            group_children: list[dict[str, Any]] = []
            if caption is not None:
                group_children.append(_leaf(f"{group_id}/caption", "caption", caption))
            group_children.append(_leaf(f"{group_id}/table", "table", row))
            readings, bound = _measurement_counts(
                measurements, entry_by_id, row.evidence_id
            )
            caption_text = _preview(caption.raw_text) if caption is not None else None
            children.append(
                (
                    caption_index if caption_index is not None else index,
                    _group(
                        group_id,
                        "table",
                        caption_text or "Table",
                        row,
                        group_children,
                        counts={"readings": readings, "readings_bound": bound},
                        caption=caption_text,
                        summary=(
                            f"{caption_text + ' — ' if caption_text else ''}"
                            f"{readings} readings ({bound} bound)"
                        ),
                    ),
                )
            )
            consumed.add(index)
            counts["tables"] += 1
            continue

        if category == IMAGE:
            caption_indices = figure_captions.get(index, [])
            caption_rows = [rows[position] for position in caption_indices]
            for position in caption_indices:
                consumed.add(position)
            figure_number += 1
            group_id = f"{node_prefix}/figure:{figure_number}"
            group_children = [_leaf(f"{group_id}/image", "image", row)]
            caption_texts = [_preview(caption.raw_text) for caption in caption_rows]
            for number, caption in enumerate(caption_rows, 1):
                group_children.append(
                    _leaf(
                        f"{group_id}/caption:{number}",
                        "caption",
                        caption,
                    )
                )
            caption_text = " — ".join(caption_texts) if caption_texts else None
            children.append(
                (
                    index,
                    _group(
                        group_id,
                        "figure",
                        caption_text or "Figure",
                        row,
                        group_children,
                        counts={"molecules": 0},
                        caption=caption_text,
                        summary=caption_text or "Figure",
                    ),
                )
            )
            consumed.add(index)
            counts["figures"] += 1
            continue

        if _is_formula(row):
            formula_number += 1
            group_id = f"{node_prefix}/formula:{formula_number}"
            group_children = [_leaf(f"{group_id}/formula", "formula", row)]
            id_index = next_caption(index, _is_formula_id)
            formula_id_text = None
            if id_index is not None:
                formula_id = rows[id_index]
                formula_id_text = _preview(formula_id.raw_text)
                group_children.append(
                    _leaf(f"{group_id}/formula_id", "formula_id", formula_id)
                )
                consumed.add(id_index)
            children.append(
                (
                    index,
                    _group(
                        group_id,
                        "formula",
                        "Formula",
                        row,
                        group_children,
                        counts={"molecules": 0},
                        summary=f"Formula {formula_id_text}"
                        if formula_id_text
                        else "Formula",
                    ),
                )
            )
            consumed.add(index)
            counts["formulas"] += 1
            continue

        if category == MOLECULE:
            molecules.append((index, row))
            consumed.add(index)
            continue

        if _is_text(row):
            if _is_page_furniture(row, max_y_by_page.get(row.page, 0.0)):
                consumed.add(index)
                continue
            # A caption printed above its object is consumed by the object's
            # group below; do not also emit it as a paragraph.
            if index + 1 < len(rows) and index + 1 not in consumed:
                next_row = rows[index + 1]
                if next_row.page == row.page:
                    try:
                        next_category = _category(next_row)
                    except KeyError:
                        next_category = ""
                    if _is_table_caption(row) and next_category == TABLE:
                        continue
                    if _is_figure_caption(row) and next_category == IMAGE:
                        continue
            paragraph_number += 1
            paragraph_id = f"{node_prefix}/paragraph:{paragraph_number}"
            children.append(
                (
                    index,
                    _leaf(paragraph_id, "paragraph", row, label="Paragraph"),
                )
            )
            consumed.add(index)
            counts["paragraphs"] += 1

    # A molecule row is usually the detector's own region, not the text block
    # that prints the drawing. Attach it to the smallest containing object so
    # the table/figure node owns the structure it prints. A molecule outside
    # every object is a recognition observation, not a navigable block: count
    # it on the section instead of paying one leaf per observation.
    rows_by_id = {row.evidence_id: row for row in rows}
    for _index, molecule in molecules:
        container = _containing_group(children, molecule, rows_by_id)
        if container is None:
            continue
        existing = int(container.get("counts", {}).get("molecules", 0))
        molecule_id = f"{container['node_id']}/molecule:{existing + 1}"
        container["counts"]["molecules"] = existing + 1
        container["children"].append(_leaf(molecule_id, "molecule", molecule))
        container["child_count"] = len(container["children"])

    counts["molecules"] = len(molecules)
    children.sort(key=lambda item: item[0])
    return [node for _, node in children], counts


def _containing_group(
    children: Sequence[tuple[int, dict[str, Any]]],
    molecule: SourceEvidence,
    rows_by_id: dict[str, SourceEvidence],
) -> dict[str, Any] | None:
    best: tuple[float, dict[str, Any]] | None = None
    for _, node in children:
        if node.get("kind") not in {"table", "figure", "formula"}:
            continue
        for child in node.get("children", []):
            if child.get("kind") in {"caption", "formula_id"}:
                continue
            evidence_id = child.get("evidence_id")
            row = rows_by_id.get(str(evidence_id or ""))
            if row is None or row.page != molecule.page:
                continue
            if not _contains(row.bbox, molecule.bbox):
                continue
            area = _area(row.bbox)
            if best is None or area < best[0]:
                best = (area, node)
    return best[1] if best is not None else None


def _section_node(
    section: Any,
    rows: Sequence[SourceEvidence],
    *,
    node_id: str,
    facts: Any,
    entry_by_id: dict[str, dict[str, Any]],
) -> dict[str, Any]:
    evidence_ids = {row.evidence_id for row in rows}
    entries = [
        entry
        for entry in facts.entries
        if isinstance(entry, dict) and entry.get("section_id") == section.section_id
    ]
    entry_ids = {str(entry.get("entry_id") or "") for entry in entries}
    measurements = _section_measurements(facts, section, evidence_ids, entry_by_id)
    measurement_ids = {
        str(measurement.get("measurement_id") or "")
        for measurement in measurements
        if measurement.get("measurement_id")
    }
    issues = _section_issues(facts, evidence_ids, entry_ids, measurement_ids)
    bound = sum(
        1 for measurement in measurements if _is_bound(measurement, entry_by_id)
    )
    children, block_counts = _build_groups(
        rows,
        node_prefix=node_id,
        heading_id=_heading_id(section),
        measurements=measurements,
        entry_by_id=entry_by_id,
    )
    counts = {
        "entries": len(entries),
        "readings": len(measurements),
        "readings_bound": bound,
        "issues": len(issues),
        **block_counts,
    }
    status = _section_status(
        entries=entries,
        readings=measurements,
        bound=bound,
        issues=issues,
        has_blocks=bool(children) or block_counts.get("molecules", 0) > 0,
    )
    summary_parts = []
    if entries:
        summary_parts.append(f"{len(entries)} entries")
    if measurements:
        summary_parts.append(f"{len(measurements)} readings ({bound} bound)")
    if block_counts:
        summary_parts.append(
            ", ".join(
                f"{value} {name}"
                for name, value in sorted(block_counts.items())
                if value
            )
        )
    if issues:
        summary_parts.append(f"{len(issues)} issues")
    node = {
        "node_id": node_id,
        "kind": _section_kind(section.kind),
        "label": section.title,
        "source_section_id": section.section_id,
        "heading_evidence_id": _heading_id(section),
        "status": status,
        "page_start": section.page_start,
        "page_end": section.page_end,
        "summary": f"{section.title}: {', '.join(summary_parts)}"
        if summary_parts
        else section.title,
        "counts": counts,
        "child_count": len(children),
        "children": children,
    }
    token = _example_token(section.title)
    if token is not None:
        node["token"] = token
    codes = sorted(
        {str(issue.get("code") or "") for issue in issues if issue.get("code")}
    )
    if codes:
        node["issue_codes"] = codes
    return node


def _preamble_node(rows: Sequence[SourceEvidence]) -> dict[str, Any]:
    children, block_counts = _build_groups(
        rows,
        node_prefix="preamble",
        heading_id=None,
        measurements=[],
        entry_by_id={},
    )
    counts = {
        **block_counts,
        "entries": 0,
        "readings": 0,
        "readings_bound": 0,
        "issues": 0,
    }
    return {
        "node_id": "preamble",
        "kind": "preamble",
        "label": "Front matter",
        "status": "complete" if children or counts.get("molecules") else "empty",
        "page_start": rows[0].page if rows else None,
        "page_end": rows[-1].page if rows else None,
        "summary": f"Front matter: {len(children)} blocks",
        "counts": counts,
        "child_count": len(children),
        "children": children,
    }


def build_document_tree(
    *,
    doc_id: str,
    facts: Any,
    evidence: Sequence[SourceEvidence],
) -> dict[str, Any]:
    """Build the catalog from one committed facts snapshot and SQL evidence."""
    ordered = list(evidence)
    index_by_id = {row.evidence_id: index for index, row in enumerate(ordered)}
    section_rows = _ordered_sections(facts.sections, index_by_id, ordered)

    entry_by_id = {
        str(entry.get("entry_id") or ""): entry
        for entry in facts.entries
        if isinstance(entry, dict) and entry.get("entry_id")
    }
    kind_numbers: Counter[str] = Counter()
    spans: list[tuple[int, int, Any]] = []
    for position, (start, _order, section) in enumerate(section_rows):
        end = (
            section_rows[position + 1][0]
            if position + 1 < len(section_rows)
            else len(ordered)
        )
        spans.append((start, max(start, end), section))

    preamble_rows = ordered[: spans[0][0]] if spans else []
    children: list[dict[str, Any]] = []
    if preamble_rows:
        children.append(_preamble_node(preamble_rows))

    for start, end, section in spans:
        kind = _section_kind(section.kind)
        kind_numbers[kind] += 1
        node_id = f"{kind}:{kind_numbers[kind]}"
        children.append(
            _section_node(
                section,
                ordered[start:end],
                node_id=node_id,
                facts=facts,
                entry_by_id=entry_by_id,
            )
        )

    if not spans and ordered:
        body_children, block_counts = _build_groups(
            ordered,
            node_prefix="body:1",
            heading_id=None,
            measurements=[],
            entry_by_id={},
        )
        children = [
            {
                "node_id": "body:1",
                "kind": "body",
                "label": "Body",
                "status": "complete"
                if body_children or block_counts.get("molecules")
                else "empty",
                "page_start": ordered[0].page,
                "page_end": ordered[-1].page,
                "summary": f"Body: {len(body_children)} blocks",
                "counts": {**block_counts, "entries": 0, "readings": 0},
                "child_count": len(body_children),
                "children": body_children,
            }
        ]

    # Section-level counts are useful on their own; the root totals come from the
    # committed facts so an example and its assay table do not double count them.
    root_counts = Counter(
        {
            "sections": len(spans),
            "examples": sum(1 for node in children if node.get("kind") == "example"),
            "preparations": sum(
                1 for node in children if node.get("kind") == "preparation"
            ),
            "assays": sum(1 for node in children if node.get("kind") == "bioassay"),
            "entries": len(facts.entries),
            "readings": len(facts.measurements),
            "readings_bound": sum(
                1
                for measurement in facts.measurements
                if _is_bound(measurement, entry_by_id)
            ),
            "issues": len(facts.issues),
            "entries_unresolved": sum(
                1
                for entry in facts.entries
                if isinstance(entry, dict)
                and not str(entry.get("entity_id") or "").strip()
            ),
        }
    )
    for node in children:
        for key in ("tables", "figures", "formulas", "paragraphs", "molecules"):
            root_counts[key] += int((node.get("counts") or {}).get(key, 0))
    root_counts["sections"] = len(spans) if spans else (1 if ordered else 0)
    root_counts["preamble"] = 1 if preamble_rows else 0

    root_status = (
        "empty"
        if not children
        else (
            "complete"
            if root_counts["readings_bound"] == root_counts["readings"]
            and not root_counts["issues"]
            and not root_counts["entries_unresolved"]
            else "partial"
        )
    )
    summary = (
        f"{root_counts['sections']} sections, "
        f"{root_counts['readings']} readings "
        f"({root_counts['readings_bound']} bound), "
        f"{root_counts['issues']} issues"
    )
    return {
        "node_id": "document",
        "kind": "document",
        "label": doc_id,
        "status": root_status,
        "summary": summary,
        "counts": dict(root_counts),
        "child_count": len(children),
        "children": children,
    }


def _cache_matches(cached: dict[str, Any] | None, facts: Any, doc_id: str) -> bool:
    return bool(
        isinstance(cached, dict)
        and cached.get("version") == TREE_VERSION
        and cached.get("doc_id") == doc_id
        and cached.get("revision") == facts.revision
        and isinstance(cached.get("root"), dict)
        and cached["root"].get("node_id") == "document"
    )


def load_document_tree(
    library_root: str | Path,
    doc_id: str,
    *,
    refresh: bool = False,
) -> dict[str, Any] | None:
    """Return the cached catalog, rebuilding it when the revision changed.

    The file is a projection: deleting it, or bumping :data:`TREE_VERSION`, only
    forces a rebuild. A failed write is logged and the freshly built tree is
    still returned, so a read never fails because the cache is unwritable.
    """
    facts = load_patent_facts(library_root, doc_id)
    if facts is None:
        return None
    path = LibraryLayout(library_root).document_tree_json(doc_id)
    if not refresh:
        cached = read_json_object(path, label="document tree")
        if _cache_matches(cached, facts, doc_id):
            return cached

    evidence = load_document_evidence(library_root, doc_id)
    root = build_document_tree(doc_id=doc_id, facts=facts, evidence=evidence)
    payload = {
        "version": TREE_VERSION,
        "doc_id": doc_id,
        "revision": facts.revision,
        "projection_status": facts.projection_status,
        "root": root,
    }
    try:
        write_json_atomic(path, payload)
    except OSError as exc:
        logger.warning(
            "Document tree built for %s but could not be cached at %s: %s",
            doc_id,
            path,
            exc,
        )
    return payload


__all__ = [
    "PREVIEW_CHARS",
    "TREE_VERSION",
    "build_document_tree",
    "load_document_tree",
]
