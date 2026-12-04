"""Capability tools: the agent's only interface to library data.

The manifest publishes a Pydantic input schema and a mutating flag per
capability. This module compiles those into tool definitions, posts one call,
and annotates the result with session handles so the model can cite an evidence
row with ``[[ev:e7]]`` instead of transcribing a 32-character id.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import httpx

from .base import ImageData, Toolbox, ToolDefinition, ToolError, ToolOutcome
from .evidence import EvidenceIndex
from .schema import normalize_tool_schema

#: Tools whose rows are meant to be cited; the model gets an inline guideline.
CITATION_TOOLS = frozenset(
    {
        "search_evidence",
        "list_evidence",
        "verify_structures",
        "query_activities",
        "analyze_series",
    }
)

#: ``payload`` above this size is dropped from a web event (plan §16).
PAYLOAD_LIMIT = 256 * 1024


@dataclass(frozen=True)
class CapabilityInfo:
    name: str
    description: str
    mutating: bool
    input_schema: dict[str, Any]

    @classmethod
    def from_json(cls, raw: dict[str, Any]) -> CapabilityInfo:
        schema = raw.get("input_schema")
        return cls(
            name=str(raw.get("name") or ""),
            description=str(raw.get("description") or ""),
            mutating=bool(raw.get("mutating")),
            input_schema=schema if isinstance(schema, dict) else {},
        )


@dataclass(frozen=True)
class CapabilityManifest:
    capabilities: tuple[CapabilityInfo, ...]
    token_path: str

    @classmethod
    def from_json(cls, raw: dict[str, Any]) -> CapabilityManifest:
        rows = raw.get("capabilities")
        items = rows if isinstance(rows, list) else []
        return cls(
            capabilities=tuple(
                CapabilityInfo.from_json(item)
                for item in items
                if isinstance(item, dict) and item.get("name")
            ),
            token_path=str(raw.get("token_path") or ""),
        )


@dataclass
class InvokedCapability:
    data: Any
    truncated: bool = False
    next_offset: int | None = None


class CapabilityInvoker:
    """One HTTP client for the capability manifest and its calls."""

    def __init__(
        self,
        base_url: str,
        token_path: str | Path = "",
        *,
        client: httpx.AsyncClient | None = None,
        timeout: float = 120.0,
        max_text_chars: int = 160_000,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.token_path = Path(token_path) if token_path else None
        self._client = client or httpx.AsyncClient(
            timeout=httpx.Timeout(timeout, connect=10.0)
        )
        self._owns_client = client is None
        self._max_text_chars = max_text_chars

    async def aclose(self) -> None:
        if self._owns_client:
            await self._client.aclose()

    async def fetch_manifest(self) -> CapabilityManifest:
        response = await self._client.get(f"{self.base_url}/api/v1/capabilities")
        if response.status_code != 200:
            raise ToolError(
                f"capability manifest failed with HTTP {response.status_code}",
                detail=response.text[:400],
            )
        try:
            payload = response.json()
        except ValueError as exc:
            raise ToolError("capability manifest was not JSON") from exc
        return CapabilityManifest.from_json(payload)

    def _token(self) -> str | None:
        if self.token_path is None:
            return None
        try:
            value = self.token_path.read_text(encoding="utf-8").strip()
        except OSError:
            return None
        return value or None

    async def invoke(
        self, name: str, payload: dict[str, Any], *, mutating: bool
    ) -> InvokedCapability:
        headers = {"content-type": "application/json"}
        if mutating:
            token = self._token()
            if token:
                headers["x-mbforge-token"] = token
        response = await self._client.post(
            f"{self.base_url}/api/v1/capabilities/{name}",
            headers=headers,
            json=payload,
        )
        if response.status_code >= 400:
            message, detail = _failure(name, response.status_code, response.text)
            raise ToolError(message, detail=detail)
        try:
            body = response.json()
        except ValueError as exc:
            raise ToolError(f"capability {name} returned a non-JSON body") from exc
        if not body.get("success", False):
            raise ToolError(f"capability {name} returned an error")
        return InvokedCapability(
            data=body.get("data"),
            truncated=bool(body.get("truncated")),
            next_offset=body.get("next_offset"),
        )

    def text_for_model(self, data: Any) -> str:
        text = json.dumps(data, ensure_ascii=False, sort_keys=True)
        if len(text) <= self._max_text_chars:
            return text
        return (
            text[: self._max_text_chars]
            + f"\n… tool output truncated at {self._max_text_chars} characters"
        )


def _failure(name: str, status: int, body: str) -> tuple[str, str | None]:
    """Map one capability failure onto a model-usable message plus a hint."""
    parsed: dict[str, Any] | None = None
    try:
        value = json.loads(body)
        parsed = value if isinstance(value, dict) else None
    except ValueError:
        parsed = None
    if parsed is None:
        return (
            f"capability {name} failed with HTTP {status}",
            body[:400] or None,
        )
    parts = [
        str(parsed.get("error") or f"HTTP {status}"),
        str(parsed.get("detail") or ""),
    ]
    context = parsed.get("context")
    if isinstance(context, dict):
        errors = context.get("validation_errors")
        if isinstance(errors, list):
            for item in errors[:3]:
                if isinstance(item, dict) and item.get("msg"):
                    location = ".".join(str(part) for part in item.get("loc") or [])
                    parts.append(
                        f"{location}: {item['msg']}" if location else str(item["msg"])
                    )
    hint = _recovery_hint(status, parsed.get("error_code"))
    if hint:
        parts.append(f"next: {hint}")
    return (
        f"capability {name} failed with HTTP {status}",
        "; ".join(part for part in parts if part) or None,
    )


def _recovery_hint(status: int, error_code: Any) -> str | None:
    if error_code == "capability_forbidden":
        return "this write is blocked; report it instead of retrying"
    if error_code == "not_found":
        return "resolve the document or record from a tool result, not a guess"
    if error_code == "validation_error":
        return "fix the listed fields and retry once"
    if error_code in ("model_not_available", "resource_not_available"):
        return "model weights or resources are not ready; check get_worker_status"
    if error_code == "conflict":
        return "the record changed; re-read it before retrying"
    if status == 403:
        return "this call is not permitted in the current session"
    if status == 404:
        return "resolve the referenced item from a tool result"
    if status >= 500:
        return "report the backend failure instead of retrying in a loop"
    return None


def register_capability_tools(
    box: Toolbox,
    invoker: CapabilityInvoker,
    manifest: CapabilityManifest,
    index: EvidenceIndex,
) -> None:
    """Register every capability in the manifest as one tool."""
    for info in manifest.capabilities:
        definition = ToolDefinition(
            name=info.name,
            description=_description(info),
            parameters=normalize_tool_schema(info.input_schema),
            mutating=info.mutating,
        )

        async def handler(
            arguments: dict[str, Any],
            *,
            _name: str = info.name,
            _mutating: bool = info.mutating,
        ) -> ToolOutcome:
            result = await invoker.invoke(_name, arguments, mutating=_mutating)
            return _outcome(_name, arguments, result, invoker, index)

        box.register(definition, handler)


def _description(info: CapabilityInfo) -> str:
    if info.name not in CITATION_TOOLS:
        return info.description
    return (
        f"{info.description}\n\nWhen you state a fact from this tool's results, "
        "cite it inline as [[ev:<ref>]] using the `ref` field returned beside "
        "the row (for example [[ev:e7]]); the full evidence_id also resolves."
    )


def _outcome(
    name: str,
    arguments: dict[str, Any],
    result: InvokedCapability,
    invoker: CapabilityInvoker,
    index: EvidenceIndex,
) -> ToolOutcome:
    found = index.harvest(name, arguments, result.data)
    annotated = index.annotate(result.data)
    image = _image_payload(annotated)
    payload_data = image[1] if image is not None else annotated
    payload: dict[str, Any] = {
        "success": True,
        "capability": name,
        "data": payload_data,
        "truncated": result.truncated,
        "next_offset": result.next_offset,
        "evidenceIndex": [location.to_json() for location in found],
    }
    text_data: Any = payload_data
    if result.truncated or result.next_offset is not None:
        text_data = {
            "data": payload_data,
            "truncated": result.truncated,
            "next_offset": result.next_offset,
        }
    images: list[ImageData] = []
    if image is not None:
        text_data = {
            **image[1],
            "image": "attached as image content; inspect it, then cite the "
            "evidence/page ids you used",
        }
        images.append(ImageData(mime_type=image[0], data_base64=image[2]))
        payload["data"] = image[1]
    return ToolOutcome(
        text=invoker.text_for_model(text_data),
        payload=payload,
        truncated=result.truncated,
        images=images,
    )


def _image_payload(data: Any) -> tuple[str, dict[str, Any], str] | None:
    """Split ``image_base64`` out of a capability result."""
    if not isinstance(data, dict):
        return None
    encoded = data.get("image_base64")
    if not isinstance(encoded, str) or not encoded:
        return None
    metadata = {key: value for key, value in data.items() if key != "image_base64"}
    mime = data.get("mime_type")
    return (
        mime if isinstance(mime, str) and mime else "image/png",
        metadata,
        encoded,
    )


def payload_within_limit(payload: dict[str, Any] | None) -> bool:
    if payload is None:
        return True
    try:
        return len(json.dumps(payload, ensure_ascii=False)) <= PAYLOAD_LIMIT
    except (TypeError, ValueError):
        return False


__all__ = [
    "CITATION_TOOLS",
    "PAYLOAD_LIMIT",
    "CapabilityInfo",
    "CapabilityInvoker",
    "CapabilityManifest",
    "InvokedCapability",
    "payload_within_limit",
    "register_capability_tools",
]
