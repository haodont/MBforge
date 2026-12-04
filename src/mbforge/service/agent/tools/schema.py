"""Turn a Pydantic input model into a tool schema gateways accept.

Pydantic emits ``$defs`` plus local ``$ref`` pointers. OpenAI-compatible tool
endpoints are inconsistent about dereferencing them, and a ``discriminator`` is
JSON-Schema vocabulary some gateways reject outright. Normalising once here is
what lets every capability publish its own model without a per-capability
adapter.
"""

from __future__ import annotations

from typing import Any

#: Keys that carry JSON-Schema semantics but not OpenAI tool-calling semantics.
_DROP_KEYS = frozenset({"discriminator", "$defs", "definitions", "$id", "$schema"})


def normalize_tool_schema(schema: dict[str, Any]) -> dict[str, Any]:
    """Return one self-contained object schema with every ``$ref`` inlined."""
    definitions = {}
    for key in ("$defs", "definitions"):
        value = schema.get(key)
        if isinstance(value, dict):
            definitions.update(value)
    resolved = _resolve(schema, definitions, frozenset())
    if not isinstance(resolved, dict):
        return {"type": "object", "properties": {}}
    if "type" not in resolved and "properties" not in resolved:
        resolved["type"] = "object"
    return resolved


def _resolve(node: Any, definitions: dict[str, Any], stack: frozenset[str]) -> Any:
    if isinstance(node, list):
        return [_resolve(item, definitions, stack) for item in node]
    if not isinstance(node, dict):
        return node
    reference = node.get("$ref")
    if isinstance(reference, str):
        name = reference.rsplit("/", 1)[-1]
        target = definitions.get(name)
        if target is not None and name not in stack:
            merged = dict(target)
            for key, value in node.items():
                if key != "$ref":
                    merged[key] = value
            return _resolve(merged, definitions, stack | {name})
        # A broken or recursive reference is better dropped than sent as a
        # schema the endpoint will reject for the whole tool.
        return {
            key: _resolve(value, definitions, stack)
            for key, value in node.items()
            if key != "$ref"
        }
    return {
        key: _resolve(value, definitions, stack)
        for key, value in node.items()
        if key not in _DROP_KEYS
    }


__all__ = ["normalize_tool_schema"]
