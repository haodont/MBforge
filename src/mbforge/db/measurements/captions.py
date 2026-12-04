"""Multi-designation caption recognition."""

from __future__ import annotations

import re
from pathlib import Path

from mbforge.db.sqlite.database import DatabaseManager

_GROUP_SEPARATOR = r"(?:\s+or\s+|\s*[或、]\s*)"

_GROUP_CAPTION_RE = re.compile(
    r"(?P<first>[A-Za-z0-9][A-Za-z0-9-]{0,23})"
    r"(?P<rest>(?:" + _GROUP_SEPARATOR + r"[A-Za-z0-9][A-Za-z0-9-]{0,23}){1,})",
    re.IGNORECASE,
)
#: The member tokens inside a group caption, after the first one.

_GROUP_MEMBER_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9-]{0,23}")


#: A designation is a compound number, so it carries a letter, a hyphen or a
#: suffix — ``1-P4``, ``I-233-A``, ``ZINC16991592``. A bare integer is a count
#: (``the ring has 1 or 2 heteroatoms``), never a compound label.

_DESIGNATION_SHAPE_RE = re.compile(r"[A-Za-z-]")


def _group_members(match: re.Match[str]) -> list[str]:
    """The designations one group caption names."""
    members = [match.group("first"), *_GROUP_MEMBER_RE.findall(match.group("rest"))]
    return [
        member
        for member in members
        if member
        and member.lower() not in ("or", "and", "或")
        and _DESIGNATION_SHAPE_RE.search(member)
    ]


def group_caption_designations(
    library_root: str | Path, doc_id: str, drawn: set[str] | None = None
) -> set[str]:
    """Designations the document *only* ever prints inside a multi-designation caption.

    These are the readings MBForge declines to bind on purpose: one caption names
    a stereoisomer family (``1-P1 or 1-P2 or 1-P3 or 1-P4``) or a fractionated
    example (``I-233-A、I-233-B、I-233-C、I-233-D 中的一个或两个``), so no single
    structure is printed for one designation and no rule may pick one. Reporting
    them as ``label_not_read`` would hide a declared limitation behind recoverable
    extraction work.

    "Only" is the whole point and it is decided per designation, not per caption:
    ``1-P4`` is a member of the caption *and* is printed on its own in the activity
    table (``| 化合物1-P4 | 21 |``), so the document does state a designation for
    that reading and it must keep a recoverable reason. A designation counts as
    grouped only when no drawing carries it either — :func:`group_caption_designations`
    therefore takes the drawn labels out of the caption set.

    Prose also joins two words with ``or`` (``absence or presence``, ``CF3 or Cl``),
    so a name only counts when it is a designation some drawing or reading actually
    prints.
    """
    if not doc_id:
        return set()
    db = DatabaseManager.get(str(library_root))
    cited = {
        str(row["reference_key"] or "").strip()
        for row in db.execute(
            "SELECT DISTINCT reference_key FROM measurements WHERE doc_id = ?",
            (doc_id,),
        )
    }
    cited.discard("")
    drawn = set(drawn or ())
    # A document with no stored reading yet has nothing to attribute, so the
    # captions are reported without a candidate gate; once readings exist, a
    # member must be a designation one of them (or a drawing) actually prints.
    candidates = cited | drawn if cited else set()
    rows = db.execute(
        "SELECT raw_text FROM source_evidence WHERE doc_id = ? "
        "AND kind IN ('text', 'figno', 'cap', 'tab')",
        (doc_id,),
    )
    captioned: set[str] = set()
    for row in rows:
        text = row["raw_text"] if isinstance(row["raw_text"], str) else ""
        if not text:
            continue
        for match in _GROUP_CAPTION_RE.finditer(text):
            members = _group_members(match)
            if candidates:
                members = [m for m in members if m in candidates]
            if len(members) >= 2:
                captioned.update(members)
    # A drawing that carries the designation is the stronger statement, and the
    # caller already reports that case as ``structure_detected_unmatched``.
    return captioned - drawn
