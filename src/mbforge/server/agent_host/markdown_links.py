"""Turn the model's opaque markers into workbench routes.

The model never authors a URL. It writes ``[[ev:<ref>]]`` for a citation and
``[[ui:<surface>]]`` for a workbench jump; this module owns the route shape, so
a marker that names something unknown stays literal instead of inventing a page.
The browser is the only consumer, so every route is relative.
"""

from __future__ import annotations

import re
from urllib.parse import urlencode

from mbforge.service.agent.tools.capabilities import EvidenceIndex

_EVIDENCE_MARKER = re.compile(r"\[\[ev:([^\]\s]+)\]\]")
_UI_MARKER = re.compile(r"\[\[ui:([a-z]+)(?::([^\]\s]+))?\]\]")

#: Review kinds the review center accepts (``ReviewKind``).
_REVIEW_KINDS = frozenset(
    {
        "low_conf_molecule",
        "review_required",
        "unparsable_smiles",
        "missing_evidence",
        "ambiguous_label",
        "smiles_correction",
        "ai_review",
        "designation_unbound",
        "table_cell_ocr",
    }
)

_DOC_ID = re.compile(r"[0-9a-fA-F]{8,64}")


def linkify_workbench_markdown(text: str, evidence: EvidenceIndex | None = None) -> str:
    """Resolve evidence handles and workbench markers in one assistant body."""

    def evidence_link(match: re.Match[str]) -> str:
        if evidence is None:
            return match.group(0)
        location = evidence.resolve(match.group(1))
        if location is None:
            return match.group(0)
        label = f"source p.{location.page}" if location.page is not None else "source"
        return f"[{label}](/e/{location.evidence_id})"

    def ui_link(match: re.Match[str]) -> str:
        name = match.group(1)
        rest = match.group(2)
        if name == "review":
            if rest is None:
                return "[review](/review)"
            kind, _, item_id = rest.partition(":")
            if kind not in _REVIEW_KINDS or not item_id:
                return match.group(0)
            return f"[review item](/review?{urlencode({'kind': kind, 'id': item_id})})"
        if name == "doc":
            if rest is None:
                return match.group(0)
            parts = rest.split(":")
            if len(parts) > 2 or not _DOC_ID.fullmatch(parts[0]):
                return match.group(0)
            query: dict[str, str] = {"doc": parts[0]}
            label = "document"
            if len(parts) == 2:
                if not parts[1].isdigit() or int(parts[1]) < 1:
                    return match.group(0)
                query["page"] = parts[1]
                label = f"document p.{parts[1]}"
            return f"[{label}](/open?{urlencode(query)})"
        if rest is not None:
            return match.group(0)
        routes = {
            "queue": ("queue", "/queue"),
            "molecules": ("molecules", "/molecules"),
            "workspace": ("workspace", "/workspace"),
        }
        row = routes.get(name)
        return f"[{row[0]}]({row[1]})" if row else match.group(0)

    return _UI_MARKER.sub(ui_link, _EVIDENCE_MARKER.sub(evidence_link, text))


__all__ = ["linkify_workbench_markdown"]
