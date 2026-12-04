"""Patent domain entity: the compound entry described in a document.

A :class:`CompoundEntry` is the "Example 4 / Compound 4A / Preparation 2"
record a reader sees in a patent. It exists as first-class data even
when structure recognition fails — downstream structure linking is optional
(``entity_id`` may be ``None``) and tracked via status fields.

The Patent stage emits this document-local record before downstream linking.
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass, field
from typing import Any

from mbforge.foundation.ids import stable_id

#: What role the entry plays in the document narrative.
ROLE_EXAMPLE = "example"  # 实施例
ROLE_PREPARATION = "preparation"  # 制备例
ROLE_COMPOUND = "compound"  # 化合物编号（通式具体化）
ROLE_INTERMEDIATE = "intermediate"
ROLE_REAGENT = "reagent"

#: Structure/extraction/linking lifecycle values (strings on purpose —
#: they round-trip through JSON without enum plumbing).
STRUCTURE_MISSING = "missing"
STRUCTURE_PENDING = "pending"
STRUCTURE_RESOLVED = "resolved"

STATUS_PENDING = "pending"
STATUS_RESOLVED = "resolved"
STATUS_FAILED = "failed"

_COMPOUND_TOKEN = (
    # A series-letter prefix is how a US application numbers its compounds
    # (``A-1``, ``B-40``, ``C-67``); the bare number space stays as it was.
    # A CN application numbers the same series with a suffix group
    # (``I-256-A``, ``I-273-B``), and a stereochemical prefix states which
    # isomer (``cis-I-278``) — the key keeps that prefix, because ``cis-I-278``
    # and ``I-278`` are different compounds.
    r"(?:(?i:cis|trans)-)?"
    # No-hyphen codes are the other way English filings name compounds
    # (``GE0117``, ``S01``, ``E041``).  Metrics are blocked below, so a code
    # here is a designation, not the number of a measurement.
    r"(?:[A-Z]{1,4}\d{2,}"
    r"|E\d+|[A-Z]{1,2}-\d+[A-Za-z]?(?:-[A-Za-z0-9]{1,3})?"
    r"|\d+[A-Za-z]?(?:-[A-Za-z0-9]{1,3}){0,2})"
)

#: Letter prefixes that turn a code shape into a value or a unit: ``IC50``,
#: ``EC50``, ``KI`` and friends are measurements, and binding a reading to a
#: molecule named ``IC50`` would be silent nonsense.
_NOT_A_CODE = frozenset(
    {
        "IC",
        "EC",
        "KI",
        "KD",
        "PK",
        "PD",
        "MW",
        "UV",
        "IR",
        "NMR",
        "MS",
        "LC",
        "GC",
        "RT",
        "PH",
        "MP",
        "BP",
        "ED",
        "SD",
    }
)
_CODE_SHAPE = re.compile(r"(?P<letters>[A-Z]{1,4})(?P<digits>\d{2,})")
_COMPOUND_PREFIX_RE = re.compile(
    rf"^(?:化合物|compound|cmpd|cpd)\s*#?\s*(?P<token>{_COMPOUND_TOKEN})$",
    re.IGNORECASE,
)
_COMPOUND_BARE_RE = re.compile(rf"^(?P<token>{_COMPOUND_TOKEN})$")


def _compound_matchers() -> tuple[re.Pattern[str], ...]:
    """Built-in designation grammar plus configured extra patterns.

    The built-in regexes compile at import (no config read at module load). Extra
    shapes come from ``patent_rules.designation_patterns``; each is a full-match
    regex for a bare token such as ``XZ-123``. A cached, compiled tuple keeps the
    per-cell cost at one match — configuration is read once per distinct list.
    """
    from mbforge.foundation.config import load_patent_rules

    extras = tuple(load_patent_rules().designation_patterns)
    cached = getattr(_compound_matchers, "_cache", None)
    if cached is not None and cached[0] == extras:
        return cached[1]
    matchers = (
        _COMPOUND_PREFIX_RE,
        _COMPOUND_BARE_RE,
        *(re.compile(rf"^(?P<token>{pattern})$") for pattern in extras),
    )
    _compound_matchers._cache = (extras, matchers)  # type: ignore[attr-defined]
    return matchers


def _configured_not_a_code(token: str) -> bool:
    from mbforge.foundation.config import load_patent_rules

    return token.upper() in {
        value.upper() for value in load_patent_rules().designation_not_a_code
    }


def example_designation_key(value: object) -> str | None:
    """The example identity a printed designation names, or ``None``.

    ``实施例19`` and ``Example 19`` → ``@example:19``; ``化合物19`` names the
    compound space and yields ``None``. The already-stored key is accepted as it
    is, because the page-text naming pass records the key it matched on the
    structure's ``name`` and that round trip must not lose the identity.
    """
    cleaned = unicodedata.normalize("NFKC", str(value or "")).strip()
    if cleaned.startswith(EXAMPLE_KEY_PREFIX):
        return cleaned if len(cleaned) > len(EXAMPLE_KEY_PREFIX) else None
    key = designation_key(cleaned)
    return key if key.startswith(EXAMPLE_KEY_PREFIX) else None


def entry_id(doc_id: str, section_id: str, label_key: str) -> str:
    """Deterministic entry ID: doc + type + section + normalized label.

    Same (document, section, label) always yields the same ID, so a
    re-run does not duplicate entries.
    """
    return stable_id("entry", doc_id, section_id, label_key)


def compound_label_key(value: object) -> str | None:
    """Return an exact key for a compound designation, or ``None``."""
    cleaned = unicodedata.normalize("NFKC", str(value or "")).strip()
    cleaned = re.sub(r"^[#\s>*•·-]+", "", cleaned).strip()
    cleaned = re.sub(r"\s+", " ", cleaned).rstrip(".。 ")
    match = next(
        (
            found
            for matcher in _compound_matchers()
            if (found := matcher.fullmatch(cleaned)) is not None
        ),
        None,
    )
    if not match:
        return None
    token = match.group("token")
    code = _CODE_SHAPE.fullmatch(token)
    if code and code.group("letters") in _NOT_A_CODE:
        return None
    if _configured_not_a_code(token):
        return None
    return token


def label_key_for(label_raw: str) -> str:
    """Normalized label used for matching and stable IDs.

    Compound designations use the shared exact-token normalizer.
    """
    key = compound_label_key(label_raw)
    if key is not None:
        return key
    collapsed = " ".join(label_raw.split())
    return collapsed.rstrip(".")


#: Key space for the identity of an example section (``实施例7``). Activity
#: tables index their rows by example label, so an example designates the
#: compound it prepares; the prefix keeps that identity out of the compound
#: number space, where ``7`` and ``实施例7`` are not the same designation.
EXAMPLE_KEY_PREFIX = "@example:"


def example_label_key(token: str) -> str:
    """Return the identity key of an example section's own label."""
    return f"{EXAMPLE_KEY_PREFIX}{token}"


def designation_key(label_raw: str) -> str:
    """The key space a printed designation belongs to, or "" when it names none.

    ``化合物77`` → ``77``; ``实施例7`` / ``Example 7`` → ``@example:7``. Callers on
    both sides of the pipeline use this one derivation, so an association the model
    proposes and an entry the rules extracted can only meet in the same space.
    """
    cleaned = unicodedata.normalize("NFKC", str(label_raw or "")).strip()
    example_match = re.fullmatch(
        r"(?i)(?:example\s*#?\s*|实施例\s*|実施例\s*|實施例\s*|實例\s*|实例\s*|制备例\s*|对比例\s*)"
        r"(E?\d+[A-Za-z]?(?:-[A-Za-z0-9]{1,3})?)"
        r"(?:\s*组分\s*(\d+))?",
        re.sub(r"^[#\s>*•·-]+", "", cleaned).strip(),
    )
    if example_match:
        component = example_match.group(2)
        if component:
            # A printed component of an example designates its own thing:
            # ``实施例15 组分 1`` and ``实施例15 组分 2`` are two preparations.
            return example_label_key(f"{example_match.group(1)}组分{component}")
        return example_label_key(example_match.group(1))
    key = compound_label_key(cleaned)
    return key or ""


@dataclass
class CompoundEntry:
    """A compound entry as printed in the patent document."""

    entry_id: str
    doc_id: str
    label_raw: str
    label_key: str
    entry_role: str  # example/preparation/compound/intermediate/reagent
    name_raw: str = ""
    section_id: str = ""
    entity_id: str | None = None  # link to Molecule, optional
    structure_status: str = STRUCTURE_MISSING
    extraction_status: str = STATUS_PENDING
    linking_status: str = STATUS_PENDING
    review_status: str = STATUS_PENDING
    evidence_ids: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "entry_id": self.entry_id,
            "doc_id": self.doc_id,
            "label_raw": self.label_raw,
            "label_key": self.label_key,
            "entry_role": self.entry_role,
            "name_raw": self.name_raw,
            "section_id": self.section_id,
            "entity_id": self.entity_id,
            "structure_status": self.structure_status,
            "extraction_status": self.extraction_status,
            "linking_status": self.linking_status,
            "review_status": self.review_status,
            "evidence_ids": list(self.evidence_ids),
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> CompoundEntry:
        return cls(
            entry_id=data["entry_id"],
            doc_id=data["doc_id"],
            label_raw=data["label_raw"],
            label_key=data["label_key"],
            entry_role=data["entry_role"],
            name_raw=data.get("name_raw", ""),
            section_id=data.get("section_id", ""),
            entity_id=data.get("entity_id"),
            structure_status=data.get("structure_status", STRUCTURE_MISSING),
            extraction_status=data.get("extraction_status", STATUS_PENDING),
            linking_status=data.get("linking_status", STATUS_PENDING),
            review_status=data.get("review_status", STATUS_PENDING),
            evidence_ids=list(data["evidence_ids"]),
        )
