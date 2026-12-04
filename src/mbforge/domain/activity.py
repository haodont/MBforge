"""Activity domain objects: measurements, assay methods, measurement values.

An :class:`ActivityMeasurement` exists as first-class data even when the
measured compound has no recognized structure — ``compound_entry_id`` and
``mol_id`` are both optional and unlinked measurements are never dropped.

The Patent stage emits these document-local measurements before downstream linking.
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation
from typing import Any

from mbforge.foundation.ids import stable_id

#: Linking lifecycle value (string — round-trips through JSON).
LINK_PENDING = "pending"


def is_log_potency_metric(metric: str) -> bool:
    """Whether a metric is a dimensionless pIC/pEC/pKi/pKd-style endpoint."""
    compact = "".join(unicodedata.normalize("NFKC", metric).split())
    return bool(
        re.fullmatch(r"p(?:IC|EC|ED|GI|AC|CC)\d+|pK[di]", compact, re.IGNORECASE)
    )


#: Canonical spelling of every unit a reading may print. Keys are NFKC-normalized,
#: casefolded, whitespace-free, with the micro sign folded to ``u``.
UNIT_ALIASES: dict[str, str] = {
    "nm": "nM",
    "nanomolar": "nM",
    "um": "μM",
    "micromolar": "μM",
    "mm": "mM",
    "millimolar": "mM",
    "pm": "pM",
    "picomolar": "pM",
    "m": "M",
    "molar": "M",
    "%": "%",
    "percent": "%",
    "fold": "fold",
    "x": "fold",
    "ng/ml": "ng/mL",
    "h*ng/ml": "h*ng/mL",
    "min": "min",
}

#: Printed spellings, longest first so ``mM`` never loses to ``M`` under
#: ``re.IGNORECASE``. Already escaped; embed as ``(?:{UNIT_PATTERN})``.
UNIT_PATTERN = "|".join(
    re.escape(spelling)
    for spelling in sorted(
        (
            "h*ng/mL",
            "ng/mL",
            "nanomolar",
            "micromolar",
            "millimolar",
            "picomolar",
            "molar",
            "nM",
            "μM",
            "µM",
            "uM",
            "mM",
            "pM",
            "fold",
            "min",
            "M",
            "%",
            "x",
        ),
        key=len,
        reverse=True,
    )
)


def _compact_unit(value: object) -> str:
    return (
        unicodedata.normalize("NFKC", str(value or ""))
        .strip()
        .casefold()
        .replace("μ", "u")
        .replace(" ", "")
    )


def canonical_unit_spelling(value: object) -> str:
    """Canonical unit spelling, or the stripped input when the unit is unknown."""
    raw = str(value or "").strip()
    return UNIT_ALIASES.get(_compact_unit(raw), raw)


def is_known_unit(value: object) -> bool:
    """Whether the unit is one :data:`UNIT_ALIASES` can canonicalize."""
    return _compact_unit(value) in UNIT_ALIASES


def assay_method_id(doc_id: str, section_id: str, discriminator: str = "") -> str:
    """Deterministic assay-method ID: doc + owning section (+ which assay).

    A section can print several assays (``测试例1`` … ``测试例4``); the
    discriminator keeps their IDs distinct without inventing a new section.
    """
    return stable_id("assay", doc_id, section_id, discriminator)


def measurement_id(
    doc_id: str, page: int | None, metric: str, raw_value: str, row_label: str
) -> str:
    """Deterministic measurement ID from doc + evidence position + value.

    Includes the raw value text so two different numbers in the same
    cell/row never collide; re-runs reproduce the same ID.
    """
    return stable_id(
        "measurement", doc_id, str(page or ""), metric, raw_value, row_label
    )


def _to_decimal(value: Any) -> Decimal | None:
    if value is None:
        return None
    if isinstance(value, Decimal):
        return value
    try:
        return Decimal(str(value))
    except InvalidOperation:
        return None


@dataclass(frozen=True)
class MeasurementValue:
    """Original and canonical readings of one activity number.

    Decimal in the domain layer; JSON stores the raw string plus numeric
    fields — Decimal↔float conversion only happens at the file boundary.
    ``raw_text`` keeps the printed form verbatim.
    """

    raw_text: str = ""
    operator: str = ""
    original_value: Decimal | None = None
    original_unit: str = ""
    canonical_value: Decimal | None = None
    canonical_unit: str = ""
    qualitative_value: str = ""
    #: Ordinal reading of a qualitative bin, with the scale that defines it.
    #: A bin symbol alone is not interpretable; the scheme names where the
    #: ordering came from (``plus``, ``word``, or a document legend).
    qualitative_rank: int | None = None
    qualitative_scheme: str = ""
    qualitative_label: str = ""
    operator_original: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "raw_text": self.raw_text,
            "operator": self.operator,
            "operator_original": self.operator_original,
            "original_value": (
                float(self.original_value) if self.original_value is not None else None
            ),
            "original_unit": self.original_unit,
            "canonical_value": (
                float(self.canonical_value)
                if self.canonical_value is not None
                else None
            ),
            "canonical_unit": self.canonical_unit,
            "qualitative_value": self.qualitative_value,
            "qualitative_rank": self.qualitative_rank,
            "qualitative_scheme": self.qualitative_scheme,
            "qualitative_label": self.qualitative_label,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> MeasurementValue:
        return cls(
            raw_text=data.get("raw_text", ""),
            operator=data.get("operator", ""),
            operator_original=data.get("operator_original", ""),
            original_value=_to_decimal(data.get("original_value")),
            original_unit=data.get("original_unit", ""),
            canonical_value=_to_decimal(data.get("canonical_value")),
            canonical_unit=data.get("canonical_unit", ""),
            qualitative_value=data.get("qualitative_value", ""),
            qualitative_rank=data.get("qualitative_rank"),
            qualitative_scheme=data.get("qualitative_scheme", ""),
            qualitative_label=data.get("qualitative_label", ""),
        )


@dataclass
class AssayMethod:
    """A bioassay described in the document (one per assay section).

    ``comparison_key`` stays ``None`` until a human confirms it or (M5)
    (target, system, endpoint, unit) match exactly — never auto-generated
    before then.
    """

    assay_method_id: str
    doc_id: str
    target: str | None = None
    system: str | None = None
    endpoint: str | None = None
    assay_type: str | None = None
    conditions: dict[str, Any] = field(default_factory=dict)
    raw_text: str = ""
    section_id: str = ""
    page_start: int = 0
    page_end: int = 0
    comparison_key: str | None = None
    evidence_ids: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "assay_method_id": self.assay_method_id,
            "doc_id": self.doc_id,
            "target": self.target,
            "system": self.system,
            "endpoint": self.endpoint,
            "assay_type": self.assay_type,
            "conditions": self.conditions,
            "raw_text": self.raw_text,
            "section_id": self.section_id,
            "page_start": self.page_start,
            "page_end": self.page_end,
            "comparison_key": self.comparison_key,
            "evidence_ids": list(self.evidence_ids),
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> AssayMethod:
        return cls(
            assay_method_id=data["assay_method_id"],
            doc_id=data["doc_id"],
            target=data.get("target"),
            system=data.get("system"),
            endpoint=data.get("endpoint"),
            assay_type=data.get("assay_type"),
            conditions=data.get("conditions") or {},
            raw_text=data.get("raw_text", ""),
            section_id=data.get("section_id", ""),
            page_start=data.get("page_start", 0),
            page_end=data.get("page_end", 0),
            comparison_key=data.get("comparison_key"),
            evidence_ids=list(data["evidence_ids"]),
        )


@dataclass
class ActivityMeasurement:
    """One measured value tied to (optionally) an entry and an assay.

    ``compound_entry_id``/``assay_method_id``/``mol_id`` are all nullable:
    an unlinked measurement is valid data, never dropped.
    """

    measurement_id: str
    doc_id: str
    value: MeasurementValue
    compound_entry_id: str | None = None
    assay_method_id: str | None = None
    mol_id: str | None = None
    metric: str | None = None
    linking_status: str = LINK_PENDING
    evidence_ids: list[str] = field(default_factory=list)
    provenance: dict[str, Any] = field(default_factory=dict)
    measurement_kind: str = "quantitative"
    #: Where the reading sits in the document. A reading that cannot point at its
    #: page and table cell is not citable, so these travel with it instead of
    #: being recoverable only by joining the evidence row.
    page_num: int | None = None
    table_idx: int | None = None
    row_idx: int | None = None
    col_idx: int | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "measurement_id": self.measurement_id,
            "doc_id": self.doc_id,
            "compound_entry_id": self.compound_entry_id,
            "assay_method_id": self.assay_method_id,
            "mol_id": self.mol_id,
            "metric": self.metric,
            "linking_status": self.linking_status,
            "measurement_kind": self.measurement_kind,
            "value": self.value.to_dict(),
            "evidence_ids": list(self.evidence_ids),
            "provenance": self.provenance,
            "page_num": self.page_num,
            "table_idx": self.table_idx,
            "row_idx": self.row_idx,
            "col_idx": self.col_idx,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> ActivityMeasurement:
        return cls(
            measurement_id=data["measurement_id"],
            doc_id=data["doc_id"],
            value=MeasurementValue.from_dict(data.get("value") or {}),
            compound_entry_id=data.get("compound_entry_id"),
            assay_method_id=data.get("assay_method_id"),
            mol_id=data.get("mol_id"),
            metric=data.get("metric"),
            linking_status=data.get("linking_status", LINK_PENDING),
            evidence_ids=list(data["evidence_ids"]),
            provenance=data.get("provenance") or {},
            measurement_kind=data.get("measurement_kind", "quantitative"),
            page_num=data.get("page_num"),
            table_idx=data.get("table_idx"),
            row_idx=data.get("row_idx"),
            col_idx=data.get("col_idx"),
        )
