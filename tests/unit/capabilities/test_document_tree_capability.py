"""Contract test for the compressed document-tree read capability."""

from __future__ import annotations

import asyncio

import pytest

from mbforge.foundation.errors import NotFoundError
from mbforge.service.capabilities import CapabilityContext, get_capability, invoke
from mbforge.service.capabilities import read_tree as read_tree_capabilities

_CONTEXT = CapabilityContext(library_root="/tmp/library", mode="readonly")


def _payload() -> dict:
    leaf = {
        "node_id": "example:1/table:1",
        "kind": "table",
        "label": "表1",
        "status": "complete",
        "page": 98,
        "child_count": 0,
        "children": [],
    }
    examples = [
        {
            "node_id": "example:1",
            "kind": "example",
            "label": "实施例1",
            "status": "complete",
            "page_start": 48,
            "page_end": 48,
            "counts": {"readings": 1, "readings_bound": 1},
            "summary": "实施例1: 1 readings (1 bound)",
            "child_count": 1,
            "children": [leaf],
        },
        {
            "node_id": "example:2",
            "kind": "example",
            "label": "实施例2",
            "status": "unresolved",
            "page_start": 49,
            "page_end": 49,
            "counts": {"readings": 0, "readings_bound": 0},
            "summary": "实施例2",
            "child_count": 0,
            "children": [],
        },
    ]
    return {
        "version": 6,
        "doc_id": "8cb5ee26",
        "revision": 3,
        "projection_status": "current",
        "root": {
            "node_id": "document",
            "kind": "document",
            "label": "8cb5ee26",
            "status": "partial",
            "summary": "2 sections, 1 readings (1 bound), 0 issues",
            "counts": {"sections": 2, "readings": 1, "readings_bound": 1},
            "child_count": 2,
            "children": examples,
        },
    }


def test_get_document_tree_pages_nodes_and_rejects_unknown_ids(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        read_tree_capabilities,
        "load_document_tree",
        lambda *_args, **_kwargs: _payload(),
    )
    assert get_capability("get_document_tree") is not None

    page = asyncio.run(
        invoke(
            "get_document_tree",
            _CONTEXT,
            {"doc_id": "8cb5ee26", "depth": 1, "limit": 1},
        )
    )
    assert page.data.node["node_id"] == "document"
    assert page.data.node["child_count"] == 2
    assert [child["node_id"] for child in page.data.node["children"]] == ["example:1"]
    assert page.truncated is True
    assert page.next_offset == 1

    # Expanding one node returns that node alone and keeps the full child count.
    example = asyncio.run(
        invoke(
            "get_document_tree",
            _CONTEXT,
            {"doc_id": "8cb5ee26", "node_id": "example:1", "depth": 0},
        )
    )
    assert example.data.node["node_id"] == "example:1"
    assert example.data.node["children"] == []
    assert example.data.node["child_count"] == 1
    assert example.truncated is False

    with pytest.raises(NotFoundError):
        asyncio.run(
            invoke(
                "get_document_tree",
                _CONTEXT,
                {"doc_id": "8cb5ee26", "node_id": "example:99"},
            )
        )
