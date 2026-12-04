"""Session-scoped evidence handles.

A capability result names full evidence ids; the model cites a short handle
(``e7``) that travels beside the row. This module owns that index: first-seen
order, stable handles on resume, and the deep-copy annotation that stamps
``ref``/``refs`` onto a result.
"""

from __future__ import annotations

import copy
import re
from collections.abc import Iterable
from dataclasses import dataclass
from typing import Any

_EVIDENCE_ID = re.compile(r"^[0-9a-fA-F]{8,64}$")


@dataclass(frozen=True)
class EvidenceLocation:
    evidence_id: str
    ref: str
    doc_id: str | None = None
    page: int | None = None

    def to_json(self) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "evidence_id": self.evidence_id,
            "ref": self.ref,
        }
        if self.doc_id is not None:
            payload["doc_id"] = self.doc_id
        if self.page is not None:
            payload["page"] = self.page
        return payload


class EvidenceIndex:
    """Session-scoped evidence ids and the short handles that cite them."""

    def __init__(self) -> None:
        self._by_id: dict[str, EvidenceLocation] = {}
        self._by_ref: dict[str, str] = {}
        self._counter = 0

    def clear(self) -> None:
        self._by_id.clear()
        self._by_ref.clear()
        self._counter = 0

    def remember(
        self, evidence_id: str, doc_id: str | None = None, page: int | None = None
    ) -> EvidenceLocation:
        existing = self._by_id.get(evidence_id)
        if existing is not None:
            if existing.doc_id is None and doc_id:
                updated = EvidenceLocation(evidence_id, existing.ref, doc_id, page)
                self._by_id[evidence_id] = updated
                return updated
            return existing
        self._counter += 1
        location = EvidenceLocation(
            evidence_id=evidence_id,
            ref=f"e{self._counter}",
            doc_id=doc_id,
            page=page,
        )
        self._by_id[evidence_id] = location
        self._by_ref[location.ref] = evidence_id
        return location

    def resolve(self, token: str) -> EvidenceLocation | None:
        direct = self._by_id.get(token)
        if direct is not None:
            return direct
        evidence_id = self._by_ref.get(token)
        if evidence_id is None:
            return None
        return self._by_id.get(evidence_id)

    def locations(self) -> list[EvidenceLocation]:
        return list(self._by_id.values())

    def harvest(
        self, tool_name: str, arguments: dict[str, Any], data: Any
    ) -> list[EvidenceLocation]:
        """Index every citable row in a result and return the new ones."""
        found: list[EvidenceLocation] = []
        result_doc = data.get("doc_id") if isinstance(data, dict) else None
        fallback_doc = (
            result_doc
            if isinstance(result_doc, str)
            else arguments.get("doc_id")
            if tool_name in {"list_evidence", "verify_structures"}
            else None
        )
        self._walk(data, fallback_doc if isinstance(fallback_doc, str) else None, found)
        return found

    def _walk(
        self, node: Any, fallback_doc: str | None, found: list[EvidenceLocation]
    ) -> None:
        if isinstance(node, list):
            for item in node:
                self._walk(item, fallback_doc, found)
            return
        if not isinstance(node, dict):
            return
        doc_id = node.get("doc_id") or node.get("structure_doc_id") or fallback_doc
        page = node.get("page")
        if not isinstance(page, int):
            page = node.get("page_num")
        if not isinstance(page, int):
            page = node.get("structure_page")
        ids: list[str] = []
        for key in ("evidence_id", "structure_evidence_id"):
            value = node.get(key)
            if isinstance(value, str) and _EVIDENCE_ID.match(value):
                ids.append(value)
        values = node.get("evidence_ids")
        if isinstance(values, list):
            ids.extend(
                value
                for value in values
                if isinstance(value, str) and _EVIDENCE_ID.match(value)
            )
        for evidence_id in ids:
            location = self.remember(
                evidence_id,
                doc_id if isinstance(doc_id, str) else None,
                page if isinstance(page, int) else None,
            )
            if location not in found:
                found.append(location)
        for key, value in node.items():
            if key in ("evidenceIndex", "evidence_locations"):
                continue
            if isinstance(value, (dict, list)):
                self._walk(
                    value, doc_id if isinstance(doc_id, str) else fallback_doc, found
                )

    def annotate(self, data: Any) -> Any:
        """Deep-copy a result and stamp each row with its session handle."""
        if not self._by_id:
            return copy.deepcopy(data)
        copied = copy.deepcopy(data)
        self._stamp(copied)
        return copied

    def _stamp(self, node: Any) -> None:
        if isinstance(node, list):
            for item in node:
                self._stamp(item)
            return
        if not isinstance(node, dict):
            return
        evidence_id = node.get("evidence_id")
        if isinstance(evidence_id, str):
            location = self._by_id.get(evidence_id)
            if location is not None:
                node["ref"] = location.ref
        evidence_ids = node.get("evidence_ids")
        if isinstance(evidence_ids, list):
            refs = [
                self._by_id[value].ref
                for value in evidence_ids
                if isinstance(value, str) and value in self._by_id
            ]
            if refs:
                node["refs"] = refs
        for value in node.values():
            if isinstance(value, (dict, list)):
                self._stamp(value)


def evidence_locations_from_payload(payload: Any) -> Iterable[str]:
    """Evidence ids a stored tool payload already carries, in first-seen order."""
    seen: set[str] = set()
    for item in _walk_ids(payload):
        if item not in seen:
            seen.add(item)
            yield item


def _walk_ids(node: Any) -> Iterable[str]:
    if isinstance(node, list):
        for item in node:
            yield from _walk_ids(item)
        return
    if not isinstance(node, dict):
        return
    for key in ("evidence_id", "structure_evidence_id"):
        value = node.get(key)
        if isinstance(value, str) and _EVIDENCE_ID.match(value):
            yield value
    values = node.get("evidence_ids")
    if isinstance(values, list):
        for value in values:
            if isinstance(value, str) and _EVIDENCE_ID.match(value):
                yield value
    for value in node.values():
        if isinstance(value, (dict, list)):
            yield from _walk_ids(value)


__all__ = [
    "EvidenceIndex",
    "EvidenceLocation",
    "evidence_locations_from_payload",
]
