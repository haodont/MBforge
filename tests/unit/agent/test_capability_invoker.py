"""Capability tools keep the token gate and annotate evidence handles.

Associated functions: ``CapabilityInvoker.invoke`` and
``register_capability_tools``. The regression is a Python agent that bypasses the
capability token or hands the model a raw evidence id it cannot cite.
"""

from __future__ import annotations

import json
from pathlib import Path

import httpx
import pytest

from mbforge.service.agent.tools import Toolbox
from mbforge.service.agent.tools.base import ToolError
from mbforge.service.agent.tools.capabilities import (
    CapabilityInfo,
    CapabilityInvoker,
    CapabilityManifest,
    register_capability_tools,
)
from mbforge.service.agent.tools.evidence import EvidenceIndex

EVIDENCE_ID = "a" * 32


def _manifest() -> CapabilityManifest:
    return CapabilityManifest(
        capabilities=(
            CapabilityInfo(
                name="query_activities",
                description="Read readings.",
                mutating=False,
                input_schema={
                    "type": "object",
                    "properties": {"doc_id": {"type": "string"}},
                    "required": ["doc_id"],
                },
            ),
            CapabilityInfo(
                name="decide_review",
                description="Decide a review item.",
                mutating=True,
                input_schema={
                    "type": "object",
                    "properties": {"item_id": {"type": "string"}},
                    "required": ["item_id"],
                },
            ),
        ),
        token_path="",
    )


async def test_mutating_call_sends_the_token_and_evidence_carries_a_ref(
    scratch: Path,
) -> None:
    token = scratch / "token"
    token.write_text("secret\n", encoding="utf-8")
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        if request.url.path.endswith("/decide_review"):
            return httpx.Response(200, json={"success": True, "data": {"ok": True}})
        return httpx.Response(
            200,
            json={
                "success": True,
                "data": {
                    "doc_id": "31fc2846",
                    "items": [
                        {
                            "evidence_id": EVIDENCE_ID,
                            "page": 3,
                            "value": 12,
                        }
                    ],
                },
            },
        )

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    invoker = CapabilityInvoker("http://agent.test", token, client=client)
    manifest = _manifest()
    box = Toolbox()
    index = EvidenceIndex()
    register_capability_tools(box, invoker, manifest, index)
    try:
        outcome = await box.execute("query_activities", {"doc_id": "31fc2846"})
        await box.execute("decide_review", {"item_id": "r1"})
    finally:
        await client.aclose()

    assert outcome.ok is True
    assert outcome.payload is not None
    assert outcome.payload["evidenceIndex"][0]["ref"] == "e1"
    assert '"ref": "e1"' in outcome.text
    decide = next(
        request for request in seen if request.url.path.endswith("/decide_review")
    )
    assert decide.headers["x-mbforge-token"] == "secret"
    query = next(
        request for request in seen if request.url.path.endswith("/query_activities")
    )
    assert "x-mbforge-token" not in query.headers


async def test_a_token_gated_failure_tells_the_model_not_to_retry(
    scratch: Path,
) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            403,
            json={
                "success": False,
                "error": "mutating capability requires edit mode",
                "error_code": "capability_forbidden",
            },
        )

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    invoker = CapabilityInvoker("http://agent.test", scratch / "missing", client=client)
    try:
        with pytest.raises(ToolError) as caught:
            await invoker.invoke("decide_review", {"item_id": "r1"}, mutating=True)
    finally:
        await client.aclose()
    assert "403" in caught.value.message
    assert "blocked" in (caught.value.detail or "")


async def test_image_results_are_split_from_the_model_text(
    scratch: Path,
) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "success": True,
                "data": {
                    "image_base64": "AAAA",
                    "mime_type": "image/png",
                    "page": 2,
                },
            },
        )

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    invoker = CapabilityInvoker("http://agent.test", "", client=client)
    manifest = CapabilityManifest(
        capabilities=(
            CapabilityInfo(
                name="inspect_visual",
                description="Inspect a page.",
                mutating=False,
                input_schema={"type": "object", "properties": {}},
            ),
        ),
        token_path="",
    )
    box = Toolbox()
    register_capability_tools(box, invoker, manifest, EvidenceIndex())
    try:
        outcome = await box.execute("inspect_visual", {"action": "page_image"})
    finally:
        await client.aclose()

    assert outcome.images[0].mime_type == "image/png"
    assert "image_base64" not in json.loads(outcome.text)
    assert outcome.payload is not None
    assert "image_base64" not in json.dumps(outcome.payload)
