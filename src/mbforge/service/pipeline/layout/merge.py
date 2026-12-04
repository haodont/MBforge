"""Region merging for the layout producer (R1 / R2 / R5 intra, R3 / R4 cross).

Applied in order:

  R1  same-label duplicate boxes      — keep the higher-scoring box     (IoU > 0.7)
  R2  inline child suppression        — a text-stream sub-block is demoted to a span
  R5  text-box overlap merging        — any two text boxes that intersect are unioned
  R3  cross-model 1:1 yield           — an image/chart region coinciding with one
                                        molecule box becomes that molecule  (IoU > 0.7)
  R4  cross-model 1:N container       — an image/chart region containing several
                                        molecule boxes keeps them as ``children``

R3/R4 run here because the layout producer owns **both** detectors: Hiro regions
and MolDet molecule boxes are produced from the same 144 DPI render, so the
cross-model arbitration is a layout concern. ``cross_module=False`` leaves it to
``pipeline.artifacts.evidence_join._join_evidence_dedupe`` instead.

R4 is R3's necessary complement: a figure holding several molecules must stay a
container. Collapsing it to one molecule turns "a 16-molecule synthesis route"
into "one molecule".

⚠️ R2/R5 match by **label**, so their wordlists are detector-specific. The
defaults below are Hiro's; a different detector must override them through
``params`` or its R2/R5 hits silently drop to zero.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

from mbforge.service.pipeline.detection.bbox_filter import bbox_area, bbox_iou
from mbforge.service.pipeline.layout.regions import px_box_to_pdf

#: R5 scope = every label the text-recognition step will consume as text.
#:
#: This set must cover **all** labels that are read as text downstream. The
#: source project measured duplicate reads caused by two regions with identical
#: bboxes but different labels (``figure_title`` vs ``text``) — 220 duplicate
#: lines, 7.3% of the page. Missing a text-ish label here reintroduces that.
HIRO_TEXTY_LABELS: frozenset[str] = frozenset(
    {
        "text",
        "title",
        "sec",
        "mnote",
        "cap",
        "figno",
        "lineno",
        "colno",
        "ref",
        "toc",
        "bib",
        "srep",
        "eqn",
    }
)

#: R2: labels allowed to be swallowed by a parent text block.
HIRO_INLINE_CHILD_LABELS: frozenset[str] = frozenset(
    {"eqn", "figno", "lineno", "colno", "cap", "mnote", "ref", "toc"}
)

#: R2 parent labels: only these "body" blocks may swallow inline children.
HIRO_R2_PARENT_LABELS: frozenset[str] = frozenset({"text", "sec", "title"})

#: Molecule region type/label. The ``kind`` must change with the ``type``: the
#: evidence layer arbitrates molecule against image by *category*, and the
#: category is derived from ``kind``, so a region re-typed to molecule must
#: carry its label.
_MOLECULE_TYPE = "molecule"
_MOLECULE_KIND = "molecule"

#: Region types that may contain molecules (cross-model R3/R4 containers).
_CONTAINER_TYPES: frozenset[str] = frozenset({"image", "chart"})

#: Merge tuning. All thresholds are the source project's measured values.
DEFAULTS: dict[str, Any] = {
    "iou_dup": 0.7,  # R1 same-label duplicate threshold
    "contain_ratio": 0.8,  # containment coverage threshold (R2/R4)
    "child_area_ratio": 0.01,  # R2: child area / parent area upper bound
    "iou_yield": 0.7,  # R3: region ↔ molecule 1:1 yield threshold
    "cross_module": True,  # False = skip R3/R4, leave it to the evidence layer
    "texty_labels": None,  # None = HIRO_TEXTY_LABELS
    "inline_child_labels": None,  # None = HIRO_INLINE_CHILD_LABELS
    "r2_parent_labels": None,  # None = HIRO_R2_PARENT_LABELS
    "table_join_max_gap_px": 400,  # R6: vertical gap that still joins one table
    "table_extend_max_px": 900,  # R6: how far a table may reach into the gap below
}


def coverage(inner: Sequence[float], outer: Sequence[float]) -> float:
    """Fraction of *inner*'s area covered by *outer*."""
    area = bbox_area(inner)
    if area <= 0:
        return 0.0
    ix0, iy0 = max(inner[0], outer[0]), max(inner[1], outer[1])
    ix1, iy1 = min(inner[2], outer[2]), min(inner[3], outer[3])
    inter = max(0.0, ix1 - ix0) * max(0.0, iy1 - iy0)
    return inter / area


def intersection_area(a: Sequence[float], b: Sequence[float]) -> float:
    ix0, iy0 = max(a[0], b[0]), max(a[1], b[1])
    ix1, iy1 = min(a[2], b[2]), min(a[3], b[3])
    if ix1 <= ix0 or iy1 <= iy0:
        return 0.0
    return (ix1 - ix0) * (iy1 - iy0)


def union_box(
    a: Sequence[float], b: Sequence[float]
) -> tuple[float, float, float, float]:
    return (
        min(a[0], b[0]),
        min(a[1], b[1]),
        max(a[2], b[2]),
        max(a[3], b[3]),
    )


def _molecule_region(molecule: dict[str, Any]) -> dict[str, Any]:
    """Normalize a molecule box into the region shape used downstream."""
    return {
        "region_id": str(molecule.get("region_id", "")),
        "doc_id": str(molecule.get("doc_id", "")),
        "page": int(molecule.get("page", 0)),
        "kind": _MOLECULE_KIND,
        "type": _MOLECULE_TYPE,
        "label": _MOLECULE_KIND,
        "cls_id": int(molecule.get("cls_id", -1)),
        "score": float(molecule.get("score", 0.0)),
        "source": str(molecule.get("source", "molecule_det")),
        "reading_order": molecule.get("reading_order"),
        "bbox_px": list(molecule["bbox_px"]),
        "bbox_pdf": list(molecule["bbox_pdf"]),
        "children": [],
        "meta": dict(molecule.get("meta") or {}),
    }


def _r1_drop_duplicates(
    regs: list[dict[str, Any]], config: dict[str, Any], stats: dict[str, int]
) -> list[dict[str, Any]]:
    """R1: same-label duplicate boxes."""
    dropped: set[int] = set()
    for i in range(len(regs)):
        if i in dropped:
            continue
        for j in range(i + 1, len(regs)):
            if j in dropped or regs[i]["label"] != regs[j]["label"]:
                continue
            if bbox_iou(regs[i]["bbox_px"], regs[j]["bbox_px"]) > config["iou_dup"]:
                loser = j if regs[i]["score"] >= regs[j]["score"] else i
                keep = i if loser == j else j
                dropped.add(loser)
                regs[keep]["meta"].setdefault("merged_from", []).append(
                    {
                        "reason": "dup",
                        "label": regs[loser]["label"],
                        "score": regs[loser]["score"],
                        "bbox_px": regs[loser]["bbox_px"],
                    }
                )
                regs[keep]["source"] = "merged"
                stats["r1_dup_removed"] += 1
    return [region for index, region in enumerate(regs) if index not in dropped]


def _r2_suppress_inline_children(
    regs: list[dict[str, Any]],
    config: dict[str, Any],
    stats: dict[str, int],
    inline_child: Any,
    r2_parent_labels: Any,
) -> list[dict[str, Any]]:
    """R2: inline child suppression."""
    suppressed: set[int] = set()
    for i, child in enumerate(regs):
        if child["label"] not in inline_child:
            continue
        child_box = child["bbox_px"]
        child_area = bbox_area(child_box)
        if child_area <= 0:
            continue
        for j, parent in enumerate(regs):
            if i == j or parent["type"] != "text":
                continue
            if parent["label"] not in r2_parent_labels:
                continue
            parent_area = bbox_area(parent["bbox_px"])
            if (
                parent_area <= 0
                or child_area >= parent_area * config["child_area_ratio"]
            ):
                continue
            if coverage(child_box, parent["bbox_px"]) > config["contain_ratio"]:
                suppressed.add(i)
                parent["meta"].setdefault("spans", []).append(
                    {
                        "label": child["label"],
                        "score": child["score"],
                        "bbox_px": child["bbox_px"],
                    }
                )
                parent["source"] = "merged"
                stats["r2_suppressed"] += 1
                break
    return [region for index, region in enumerate(regs) if index not in suppressed]


def _r5_merge_overlapping_text(
    regs: list[dict[str, Any]],
    config: dict[str, Any],
    stats: dict[str, int],
    texty_labels: Any,
    page_height_pt: float,
    px_per_pt: float,
) -> list[dict[str, Any]]:
    """R5: text-box overlap merging."""
    # The source project measured 288 overlapping pairs among 6605 text boxes on
    # 100 pages (4.4%), in two shapes: full containment (248 pairs) and partial
    # overlap. Handling only containment still left 238 duplicate lines (7.8%),
    # so any intersection merges — union-find grouping, highest score wins.
    texty_indexes = [
        index for index, region in enumerate(regs) if region["label"] in texty_labels
    ]
    if len(texty_indexes) <= 1:
        return regs
    parent = {index: index for index in texty_indexes}

    def find(x: int) -> int:
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    for a_pos in range(len(texty_indexes)):
        for b_pos in range(a_pos + 1, len(texty_indexes)):
            i, j = texty_indexes[a_pos], texty_indexes[b_pos]
            if intersection_area(regs[i]["bbox_px"], regs[j]["bbox_px"]) > 0:
                root_i, root_j = find(i), find(j)
                if root_i != root_j:
                    parent[max(root_i, root_j)] = min(root_i, root_j)

    groups: dict[int, list[int]] = {}
    for index in texty_indexes:
        groups.setdefault(find(index), []).append(index)

    dropped_r5: list[int] = []
    for members in groups.values():
        if len(members) == 1:
            continue
        members.sort(key=lambda index: -regs[index]["score"])
        representative = regs[members[0]]
        box = tuple(float(value) for value in regs[members[0]]["bbox_px"])
        for index in members[1:]:
            box = union_box(box, regs[index]["bbox_px"])
            dropped_r5.append(index)
            representative["meta"].setdefault("merged_text", []).append(
                {
                    "label": regs[index]["label"],
                    "score": regs[index]["score"],
                    "bbox_px": regs[index]["bbox_px"],
                }
            )
        representative["bbox_px"] = [round(value, 2) for value in box]
        representative["bbox_pdf"] = [
            round(value, 2) for value in px_box_to_pdf(box, page_height_pt, px_per_pt)
        ]
        representative["source"] = "merged"
        stats["r5_text_merged"] += len(members) - 1
    if dropped_r5:
        drop_set = set(dropped_r5)
        regs = [region for index, region in enumerate(regs) if index not in drop_set]
    return regs


def _r3_r4_arbitrate_molecules(
    regs: list[dict[str, Any]],
    mols: list[dict[str, Any]],
    config: dict[str, Any],
    stats: dict[str, int],
) -> set[int]:
    """R3/R4: cross-model molecule arbitration; returns absorbed indexes."""
    # ``cross_module=False`` skips both and appends molecules flat, leaving the
    # region ↔ molecule arbitration to ``evidence_join._join_evidence_dedupe``.
    used: set[int] = set()
    if not mols or not config["cross_module"]:
        return used
    containers = [
        region for region in regs if str(region.get("type")) in _CONTAINER_TYPES
    ]
    for region in containers:
        region_box = region["bbox_px"]
        inside = [
            index
            for index, molecule in enumerate(mols)
            if index not in used
            and coverage(molecule["bbox_px"], region_box) > config["contain_ratio"]
        ]
        if not inside:
            continue
        # R3 — 1:1: the region and the molecule are the same object.
        if (
            len(inside) == 1
            and bbox_iou(mols[inside[0]]["bbox_px"], region_box) > config["iou_yield"]
        ):
            molecule = mols[inside[0]]
            used.add(inside[0])
            region["type"] = _MOLECULE_TYPE
            region["label"] = _MOLECULE_KIND
            region["kind"] = _MOLECULE_KIND
            region["score"] = float(molecule.get("score", region["score"]))
            region["bbox_px"] = list(molecule["bbox_px"])
            region["bbox_pdf"] = list(molecule["bbox_pdf"])
            region["source"] = "merged"
            region["meta"]["merged_from"] = ["layout_hiro", _MOLECULE_KIND]
            stats["r3_yielded"] += 1
            continue
        # R4 — 1:N: keep the region as a container, molecules become children.
        children = []
        for index in sorted(
            inside,
            key=lambda i: (mols[i]["bbox_px"][1], mols[i]["bbox_px"][0]),
        ):
            used.add(index)
            child = _molecule_region(mols[index])
            child["reading_order"] = len(children)
            children.append(child)
        region["children"] = children
        region["source"] = "merged"
        region["meta"]["container"] = True
        region["meta"]["molecule_count"] = len(children)
        stats["r4_containers"] += 1
        stats["r4_children"] += len(children)
    return used


def _append_standalone_molecules(
    regs: list[dict[str, Any]],
    mols: list[dict[str, Any]],
    used: set[int],
    stats: dict[str, int],
) -> None:
    # Molecules no container absorbed become standalone molecule regions.
    for index, molecule in enumerate(mols):
        if index in used:
            continue
        stats["molecules_standalone"] += 1
        regs.append(_molecule_region(molecule))


def _renumber(regs: list[dict[str, Any]]) -> None:
    for seq, region in enumerate(regs):
        region["reading_order"] = seq
        region["region_id"] = (
            f"{region['doc_id']}-{region['page']}-{region['type']}-{seq}"
        )
        for child_seq, child in enumerate(region.get("children") or []):
            child["region_id"] = f"{region['region_id']}.mol{child_seq}"
            child["reading_order"] = child_seq


TABLE_TYPE = "table"


def _same_column(a: Sequence[float], b: Sequence[float]) -> bool:
    """Whether two boxes sit in the same vertical column of the page."""
    overlap = min(a[2], b[2]) - max(a[0], b[0])
    narrower = min(a[2] - a[0], b[2] - b[0])
    return narrower > 0 and overlap >= 0.8 * narrower


def _comparable_halves(a: Sequence[float], b: Sequence[float]) -> bool:
    """Whether two stacked table boxes are two halves of one printed table.

    A page band the detector also calls a table — the rule above a table's title,
    a header strip — sits next to a real table with no gap at all, so a plain
    gap test merges it and the table's top edge jumps to the page margin. Two
    halves of one printed table are of the same order of size; a strip is not.
    """
    taller = max(a[3] - a[1], b[3] - b[1])
    shorter = min(a[3] - a[1], b[3] - b[1])
    return taller > 0 and shorter >= 0.25 * taller


def _joinable_above(
    joined: Sequence[dict[str, Any]], table: dict[str, Any], max_gap: float
) -> dict[str, Any] | None:
    """The open table this one continues, if any.

    A page prints several tables side by side, so the table that ends just above
    this one is not necessarily the last one added — an interleaved table from
    the next column would break the chain and leave the two halves of one printed
    table separate (US20250289792A1 p71: the left column's 78-120 and 121-138).
    """
    best: dict[str, Any] | None = None
    best_gap = float("inf")
    for candidate in joined:
        gap = float(table["bbox_px"][1]) - float(candidate["bbox_px"][3])
        if not -5.0 <= gap <= max_gap:
            continue
        if not _same_column(candidate["bbox_px"], table["bbox_px"]):
            continue
        if not _comparable_halves(candidate["bbox_px"], table["bbox_px"]):
            continue
        if gap < best_gap:
            best, best_gap = candidate, gap
    return best


def _r6_join_split_tables(
    regs: list[dict[str, Any]],
    config: dict[str, Any],
    stats: dict[str, int],
    page_height_pt: float,
    px_per_pt: float,
) -> list[dict[str, Any]]:
    """Rejoin one printed table that the detector split into stacked regions.

    On a long table the detector closes a region at a horizontal band it read as a
    break and opens another below it — and the cut lands between two printed rows,
    so the rows in the gap belong to no region and are never read
    (US20250289792A1 p71: 89-90, 131-138 lost, 10 readings).

    The table is the thing that is continuous, not the detector's blocks, so two
    table regions in the same column separated by less than
    ``table_join_max_gap_px`` are one table again, and the joined box reaches into
    the whitespace below it (up to the next region, ``table_extend_max_px``) so a
    table cut before its last rows still covers them. Reading further is safe
    because the table recognizer keeps only the rows that carry a measured value.
    """
    max_gap = float(config["table_join_max_gap_px"])
    max_extend = float(config["table_extend_max_px"])
    page_bottom = float(page_height_pt) * float(px_per_pt)

    tables = sorted(
        (region for region in regs if str(region.get("type")) == TABLE_TYPE),
        key=lambda region: float(region["bbox_px"][1]),
    )
    if not tables:
        return regs

    joined: list[dict[str, Any]] = []
    absorbed: set[int] = set()
    for table in tables:
        upper = _joinable_above(joined, table, max_gap)
        if upper is not None:
            gap = float(table["bbox_px"][1]) - float(upper["bbox_px"][3])
            if -5.0 <= gap <= max_gap:
                upper["bbox_px"] = list(union_box(upper["bbox_px"], table["bbox_px"]))
                absorbed.add(id(table))
                stats["r6_tables_joined"] += 1
                continue
        joined.append(table)

    remaining = [region for region in regs if id(region) not in absorbed]
    for table in joined:
        box = [float(value) for value in table["bbox_px"]]
        limit = min(box[3] + max_extend, page_bottom)
        for other in remaining:
            if other is table:
                continue
            other_box = [float(value) for value in other["bbox_px"]]
            if other_box[1] <= box[3]:
                continue
            if not _same_column(box, other_box):
                continue
            if str(other.get("type")) == TABLE_TYPE:
                # The next table down reads its own rows; reaching into it would
                # read them twice.
                limit = box[3]
                break
            limit = min(limit, other_box[1])
        if limit > box[3] + 1.0:
            box[3] = limit
            table["bbox_px"] = box
            stats["r6_tables_extended"] += 1

    for table in joined:
        table["bbox_pdf"] = [
            round(value, 2)
            for value in px_box_to_pdf(table["bbox_px"], page_height_pt, px_per_pt)
        ]
    return remaining


def merge(
    regions: Sequence[dict[str, Any]],
    molecules: Sequence[dict[str, Any]] | None = None,
    *,
    page_height_pt: float,
    px_per_pt: float,
    params: dict[str, Any] | None = None,
) -> tuple[list[dict[str, Any]], dict[str, int]]:
    """Apply R1/R2/R5 (intra) and R3/R4 (cross-model) then renumber regions.

    ``molecules`` are the MolDet boxes already assembled into region shape (see
    :func:`mbforge.service.pipeline.layout.regions.molecule_regions`). Returns
    ``(regions, stats)``; the reading order is (re)assigned afterwards on this
    final set by :func:`mbforge.service.pipeline.layout.reading_order.assign`.
    """
    config = {**DEFAULTS, **(params or {})}
    texty_labels = config["texty_labels"] or HIRO_TEXTY_LABELS
    inline_child = config["inline_child_labels"] or HIRO_INLINE_CHILD_LABELS
    r2_parent_labels = config["r2_parent_labels"] or HIRO_R2_PARENT_LABELS

    stats = {
        "r1_dup_removed": 0,
        "r2_suppressed": 0,
        "r5_text_merged": 0,
        "r3_yielded": 0,
        "r4_containers": 0,
        "r4_children": 0,
        "molecules_standalone": 0,
        "r6_tables_joined": 0,
        "r6_tables_extended": 0,
    }

    # Shallow-copy each region: R5 mutates bbox in place on the survivors.
    regs = [
        dict(region, meta=dict(region.get("meta") or {}), children=[])
        for region in regions
    ]
    regs = _r1_drop_duplicates(regs, config, stats)
    regs = _r2_suppress_inline_children(
        regs, config, stats, inline_child, r2_parent_labels
    )
    regs = _r5_merge_overlapping_text(
        regs, config, stats, texty_labels, page_height_pt, px_per_pt
    )
    regs = _r6_join_split_tables(regs, config, stats, page_height_pt, px_per_pt)
    mols = [dict(molecule) for molecule in (molecules or [])]
    used = _r3_r4_arbitrate_molecules(regs, mols, config, stats)
    _append_standalone_molecules(regs, mols, used, stats)
    _renumber(regs)
    return regs, stats


__all__ = [
    "DEFAULTS",
    "HIRO_INLINE_CHILD_LABELS",
    "HIRO_R2_PARENT_LABELS",
    "HIRO_TEXTY_LABELS",
    "coverage",
    "merge",
    "union_box",
]
