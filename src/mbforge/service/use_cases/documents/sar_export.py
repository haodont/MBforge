"""Build a structure-activity CSV from a document's committed molecules and readings.

One row is one ``(molecule, reading)`` pair. A molecule with several readings
keeps one row per reading; the same SMILES therefore repeats, which is the
honest shape for a long-format table. Only readings attributed to a structure
are exported by default: a reading with no structure is not a structure-activity
pair, and silently pairing it with a blank SMILES would invent a relationship.
"""

from __future__ import annotations

import csv
import io
import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from mbforge.service.use_cases.molecule.series import analyze_series

#: Machine-readable headers. A consumer can rename them without touching the
#: source data; the API contract documents this order.
SAR_CSV_COLUMNS: tuple[str, ...] = (
    "doc_id",
    "structure_doc_id",
    "mol_id",
    "compound",
    "smiles",
    "esmiles",
    "metric",
    "target",
    "species",
    "assay_type",
    "assay_description",
    "value",
    "unit",
    "operator",
    "value_original",
    "unit_original",
    "value_text",
    "page",
    "table_idx",
    "row_idx",
    "structure_evidence_id",
    "structure_page",
    "structure_bbox",
    "mass_check",
    "structure_role",
    "molecule_review_status",
    "activity_review_status",
    "attribution_method",
    "attribution_confidence",
    "attribution_review_status",
    "activity_evidence_ids",
)

_SAR_PAGE_SIZE = 500
_MAX_TOTAL_ROWS = 100_000
#: Only source-authored prose can start with a spreadsheet formula marker.
#: ``operator`` is a grammar symbol (`=`, `<`, `>`); quoting it would change the
#: meaning of a censored reading.
_FORMULA_UNSAFE_COLUMNS = frozenset(
    {
        "compound",
        "smiles",
        "esmiles",
        "target",
        "species",
        "assay_type",
        "assay_description",
        "value_text",
        "structure_role",
        "activity_evidence_ids",
    }
)


@dataclass(frozen=True)
class SarCsv:
    """The encoded CSV and the counts needed to describe the response."""

    content: bytes
    columns: tuple[str, ...]
    row_count: int
    molecule_count: int
    unmeasured: int


def _cell(column: str, value: Any) -> Any:
    """Serialize one CSV cell without letting spreadsheet software execute it."""
    if isinstance(value, dict | list):
        value = json.dumps(value, ensure_ascii=False, separators=(",", ":"))
    if (
        column in _FORMULA_UNSAFE_COLUMNS
        and isinstance(value, str)
        and value.lstrip().startswith(("=", "+", "-", "@"))
    ):
        return "'" + value
    return value


def _row(
    *,
    fallback_doc: str,
    molecule: dict[str, Any],
    activity: dict[str, Any] | None,
) -> dict[str, Any]:
    activity = activity or {}
    bbox = molecule.get("structure_bbox")
    return {
        "doc_id": fallback_doc,
        "structure_doc_id": molecule.get("source_doc") or fallback_doc,
        "mol_id": molecule.get("mol_id") or "",
        "compound": molecule.get("name") or "",
        "smiles": molecule.get("canonical_smiles") or "",
        "esmiles": molecule.get("esmiles") or "",
        "metric": activity.get("metric") or "",
        "target": activity.get("target") or "",
        "species": activity.get("species") or "",
        "assay_type": activity.get("assay_type") or "",
        "assay_description": activity.get("assay_description") or "",
        "value": activity.get("value_canonical"),
        "unit": activity.get("unit_canonical") or "",
        "operator": activity.get("operator") or "",
        "value_original": activity.get("value_original"),
        "unit_original": activity.get("unit_original") or "",
        "value_text": activity.get("value_text") or "",
        "page": activity.get("page_num"),
        "table_idx": activity.get("table_idx"),
        "row_idx": activity.get("row_idx"),
        "structure_evidence_id": molecule.get("structure_evidence_id") or "",
        "structure_page": molecule.get("structure_page"),
        "structure_bbox": json.dumps(bbox, separators=(",", ":")) if bbox else "",
        "mass_check": molecule.get("mass_check") or "",
        "structure_role": molecule.get("structure_role") or "",
        "molecule_review_status": molecule.get("review_status") or "",
        "activity_review_status": activity.get("review_status") or "",
        "attribution_method": activity.get("attribution_method") or "",
        "attribution_confidence": activity.get("attribution_confidence"),
        "attribution_review_status": activity.get("attribution_review_status") or "",
        "activity_evidence_ids": ";".join(activity.get("evidence_ids") or []),
    }


def _encode(rows: list[dict[str, Any]]) -> bytes:
    stream = io.StringIO(newline="")
    writer = csv.DictWriter(stream, fieldnames=SAR_CSV_COLUMNS, extrasaction="ignore")
    writer.writeheader()
    for row in rows:
        writer.writerow({key: _cell(key, value) for key, value in row.items()})
    # Excel opens a UTF-8 CSV without a BOM as mojibake on Windows.
    return stream.getvalue().encode("utf-8-sig")


def build_sar_csv(
    library_root: str | Path,
    doc_id: str,
    *,
    metric: str = "",
    target: str = "",
    include_unmeasured: bool = False,
) -> SarCsv:
    """Export one document's attributed readings as a long-format CSV.

    ``include_unmeasured`` keeps one row per structure with no reading for the
    requested metric. The activity columns are blank on those rows, so a
    consumer can distinguish "compound present, activity missing" from
    "compound absent"; the default omits them because a SAR table is a set of
    pairs.
    """
    rows: list[dict[str, Any]] = []
    molecules = 0
    unmeasured = 0
    offset = 0
    while True:
        page = analyze_series(
            str(library_root),
            doc_id=doc_id,
            metric=metric,
            target=target,
            offset=offset,
            limit=_SAR_PAGE_SIZE,
            measured_only=not include_unmeasured,
        )
        unmeasured = max(unmeasured, int(page.get("unmeasured") or 0))
        items = page.get("items") or []
        for molecule in items:
            molecules += 1
            activities = molecule.get("activities") or []
            if not activities:
                rows.append(_row(fallback_doc=doc_id, molecule=molecule, activity=None))
            else:
                for activity in activities:
                    rows.append(
                        _row(
                            fallback_doc=doc_id,
                            molecule=molecule,
                            activity=activity,
                        )
                    )
        if len(rows) > _MAX_TOTAL_ROWS:
            raise ValueError(
                f"SAR CSV exceeds {_MAX_TOTAL_ROWS} rows; narrow metric or target"
            )
        if not page.get("truncated"):
            break
        next_offset = page.get("next_offset")
        if next_offset is None or next_offset <= offset:
            break
        offset = int(next_offset)
    return SarCsv(
        content=_encode(rows),
        columns=SAR_CSV_COLUMNS,
        row_count=len(rows),
        molecule_count=molecules,
        unmeasured=unmeasured,
    )


__all__ = ["SAR_CSV_COLUMNS", "SarCsv", "build_sar_csv"]
