"""Compressed document tree capability.

The tree is a navigation surface over committed Patent facts and SQL evidence:
a caller starts at ``document`` and expands only the example/group it needs.
Every leaf keeps an ``evidence_id``, so a node summary is never a citation.
"""

from __future__ import annotations

import asyncio
from typing import Any, Literal

from pydantic import BaseModel, Field

from mbforge.foundation.errors import NotFoundError
from mbforge.service.capabilities.registry import (
    Capability,
    CapabilityContext,
    CapabilityResult,
    doc_id_field,
    register,
)
from mbforge.service.ports import get_repositories
from mbforge.service.use_cases.documents.document_tree import load_document_tree


class GetDocumentTreeInput(BaseModel):
    doc_id: str = doc_id_field()
    node_id: str = Field(
        "document",
        max_length=256,
        description=(
            "Node to read. Use the root id `document`, or a node_id returned by "
            "a previous call (for example `example:7`)."
        ),
    )
    depth: int = Field(
        1,
        ge=0,
        le=4,
        description=(
            "How many child levels to include below node_id. 0 returns only the "
            "node's own summary and counts."
        ),
    )
    offset: int = Field(0, ge=0, description="Number of node_id children to skip.")
    limit: int = Field(
        20, ge=1, le=100, description="Maximum children returned at each level."
    )
    include_text: bool = Field(
        False,
        description=(
            "Add the full raw SQL text to returned leaves. Off by default; the "
            "payload can grow quickly on table/paragraph-heavy nodes."
        ),
    )
    include_geometry: bool = Field(
        False,
        description="Add the PDF bbox to returned leaves (for human navigation).",
    )
    refresh: bool = Field(
        False,
        description="Rebuild the cached document_tree.json even when its revision matches.",
    )


class GetDocumentTreeOutput(BaseModel):
    doc_id: str
    revision: int
    projection_status: Literal["current", "pending", "legacy"] | None = None
    node: dict[str, Any]


def _find_node(root: dict[str, Any], node_id: str) -> dict[str, Any] | None:
    stack = [root]
    while stack:
        node = stack.pop()
        if node.get("node_id") == node_id:
            return node
        stack.extend(reversed(list(node.get("children") or [])))
    return None


def _slice_node(
    node: dict[str, Any],
    *,
    depth: int,
    offset: int,
    limit: int,
) -> tuple[dict[str, Any], bool]:
    """Return a bounded copy of *node* and whether its child page is truncated."""
    children = list(node.get("children") or [])
    result = {key: value for key, value in node.items() if key != "children"}
    result["child_count"] = len(children)
    if depth <= 0:
        result["children"] = []
        return result, False
    page = children[offset : offset + limit]
    result["children"] = [
        _slice_node(child, depth=depth - 1, offset=0, limit=limit)[0] for child in page
    ]
    return result, offset + limit < len(children)


def _decorate(
    root: dict[str, Any],
    *,
    library_root: str,
    include_text: bool,
    include_geometry: bool,
) -> None:
    if not include_text and not include_geometry:
        return
    repositories = get_repositories(library_root)
    stack = [root]
    while stack:
        node = stack.pop()
        evidence_id = str(node.get("evidence_id") or "")
        if evidence_id:
            row = repositories.evidence.get(evidence_id)
            if row is not None:
                if include_text:
                    node["text"] = row.raw_text
                if include_geometry:
                    node["bbox"] = list(row.bbox)
        stack.extend(node.get("children") or [])


async def get_document_tree(
    context: CapabilityContext, request: GetDocumentTreeInput
) -> CapabilityResult:
    payload = await asyncio.to_thread(
        load_document_tree,
        context.library_root,
        request.doc_id,
        refresh=request.refresh,
    )
    if payload is None:
        raise NotFoundError("patent facts not available", detail=request.doc_id)
    root = payload.get("root")
    if not isinstance(root, dict):
        raise NotFoundError("document tree is not readable", detail=request.doc_id)
    node = _find_node(root, request.node_id)
    if node is None:
        raise NotFoundError("document tree node not found", detail=request.node_id)

    sliced, truncated = _slice_node(
        node, depth=request.depth, offset=request.offset, limit=request.limit
    )
    if request.include_text or request.include_geometry:
        await asyncio.to_thread(
            _decorate,
            sliced,
            library_root=context.library_root,
            include_text=request.include_text,
            include_geometry=request.include_geometry,
        )
    return CapabilityResult(
        data=GetDocumentTreeOutput(
            doc_id=request.doc_id,
            revision=int(payload.get("revision") or 0),
            projection_status=payload.get("projection_status"),
            node=sliced,
        ),
        truncated=truncated,
        next_offset=request.offset + request.limit if truncated else None,
    )


register(
    Capability(
        name="get_document_tree",
        description=(
            "Read the compressed document catalog before opening raw evidence. "
            "Start with node_id=document: each section node is one example, "
            "preparation or assay, and group nodes bind a table/figure/formula "
            "to its caption. Expand one node at a time with node_id and depth; "
            "child_count is always the full count, children are paged with "
            "offset/limit. node_id is the stable node reference; a leaf's "
            "evidence_id is the citation handle, and include_text adds its exact "
            "SQL text. The file is cached at "
            "storage/{doc_id}/document_tree.json and rebuilt when the committed "
            "patent revision changes."
        ),
        input_model=GetDocumentTreeInput,
        output_model=GetDocumentTreeOutput,
        mutating=False,
        handler=get_document_tree,
    )
)
