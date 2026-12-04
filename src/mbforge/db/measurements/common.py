"""Shared projection for measurement rows."""

from __future__ import annotations

import json
from typing import Any

_MEASUREMENT_COLUMNS: tuple[str, ...] = (
    "measurement_id",
    "doc_id",
    "entry_id",
    "assay_method_id",
    "metric",
    "activity_type",
    "measurement_kind",
    "original_value",
    "original_unit",
    "canonical_value",
    "canonical_unit",
    "operator",
    "scale",
    "value_text",
    "qualitative_raw",
    "qualitative_rank",
    "qualitative_scheme",
    "qualitative_label",
    "target",
    "species",
    "assay_type",
    "assay_description",
    "raw_text",
    "page_num",
    "table_idx",
    "row_idx",
    "col_idx",
    "row_label",
    "reference_raw",
    "reference_key",
    "reference_type",
    "evidence_ids",
    "provenance",
    "evidence_grade",
    "review_status",
    "linking_status",
)

_JSON_COLUMNS = ("evidence_ids", "provenance")


def _row_to_measurement(row: Any) -> dict[str, Any]:
    """Project a measurements row, decoding its JSON columns."""
    data = dict(row)
    for column in _JSON_COLUMNS:
        raw = data.get(column)
        default: Any = [] if column == "evidence_ids" else {}
        try:
            decoded = json.loads(raw) if isinstance(raw, str) else (raw or default)
        except json.JSONDecodeError:
            decoded = default
        if not isinstance(decoded, type(default)):
            decoded = default
        data[column] = decoded
    return data
