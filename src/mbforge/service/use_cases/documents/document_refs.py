"""Resolve a human document reference to the canonical ``doc_id``.

``doc_id`` is the first :data:`DOC_ID_LENGTH` hex characters of the stored
bytes' SHA-256, so it is short enough to quote and still a content address:
identical bytes always produce the same id. The reference a person actually
has may also be the document title or the file name, and this module turns any
of those into the canonical id. Matching is exact by design — substring or
fuzzy matching could silently point a capability at the wrong patent, so an
ambiguous reference raises instead of guessing.
"""

from __future__ import annotations

import re
from typing import Any

from mbforge.foundation.errors import ValidationError

#: Length of a ``doc_id`` in hex characters (48 bits of the content hash).
DOC_ID_LENGTH = 8

_HEX = re.compile(r"\A[0-9a-f]+\Z")


def is_full_doc_id(reference: str) -> bool:
    """Return whether *reference* is a complete ``doc_id``."""
    return len(reference) == DOC_ID_LENGTH and bool(_HEX.match(reference))


def _candidates(rows: list[dict[str, Any]]) -> list[dict[str, str]]:
    return [
        {
            "doc_id": str(row["doc_id"]),
            "title": str(row.get("title") or ""),
            "file_name": str(row.get("file_name") or ""),
        }
        for row in rows
    ]


def _ambiguous(reference: str, rows: list[dict[str, Any]]) -> ValidationError:
    return ValidationError(
        "ambiguous document reference",
        detail=reference,
        context={"candidates": _candidates(rows)},
    )


def resolve_reference(rows: list[dict[str, Any]], reference: str) -> str | None:
    """Return the canonical ``doc_id`` for *reference*, or ``None``.

    *rows* are the registered document rows. The lookup order is an exact
    ``doc_id``, an exact file name, then an exact title. A reference that
    matches several documents raises :class:`ValidationError` instead of
    picking one: the caller must disambiguate.
    """
    ref = reference.strip()
    if not ref:
        return None

    for row in rows:
        if str(row["doc_id"]) == ref:
            return ref

    folded = ref.casefold()
    file_matches = [
        row for row in rows if str(row.get("file_name") or "").casefold() == folded
    ]
    if len(file_matches) == 1:
        return str(file_matches[0]["doc_id"])
    if len(file_matches) > 1:
        raise _ambiguous(ref, file_matches)

    title_matches = [
        row for row in rows if str(row.get("title") or "").casefold() == folded
    ]
    if len(title_matches) == 1:
        return str(title_matches[0]["doc_id"])
    if len(title_matches) > 1:
        raise _ambiguous(ref, title_matches)

    return None


__all__ = [
    "DOC_ID_LENGTH",
    "is_full_doc_id",
    "resolve_reference",
]
