"""The ``memory`` tool over the layered store."""

from __future__ import annotations

import json
from typing import Any

from mbforge.service.agent.memory import MEMORY_TYPES, MemoryStore

from .base import Toolbox, ToolDefinition, ToolOutcome


def register_memory_tool(box: Toolbox, store: MemoryStore) -> None:
    async def memory(arguments: dict[str, Any]) -> ToolOutcome:
        action = str(arguments.get("action") or "")
        if action == "add":
            content = str(arguments.get("content") or "").strip()
            if not content:
                raise ValueError('memory action "add" requires content')
            result = store.add(content, str(arguments.get("type") or "project"))
            return _result({**result, "saved": True})
        if action == "update":
            entry_id = str(arguments.get("id") or "").strip()
            if not entry_id:
                raise ValueError('memory action "update" requires id')
            result = store.update(
                entry_id,
                content=(
                    str(arguments["content"])
                    if arguments.get("content") is not None
                    else None
                ),
                memory_type=(str(arguments["type"]) if arguments.get("type") else None),
            )
            return _result({**result, "updated": True})
        if action == "delete":
            entry_id = str(arguments.get("id") or "").strip()
            if not entry_id:
                raise ValueError('memory action "delete" requires id')
            return _result(store.delete(entry_id))
        if action == "ephemeral":
            return _result(store.list_ephemeral())
        if action == "list":
            return _result(store.list_active())
        raise ValueError("action must be add, update, delete, list, or ephemeral")

    box.register(
        ToolDefinition(
            name="memory",
            description=(
                "Manage local memory. add/update/delete operate on the ephemeral "
                "layer; list returns the active cold/hot layers injected into "
                "context; ephemeral inspects notes that are not injected. Memory "
                "holds stable preferences/lessons, not work in progress."
            ),
            parameters={
                "type": "object",
                "properties": {
                    "action": {
                        "type": "string",
                        "enum": ["add", "update", "delete", "list", "ephemeral"],
                    },
                    "content": {"type": "string"},
                    "type": {"type": "string", "enum": list(MEMORY_TYPES)},
                    "id": {
                        "type": "string",
                        "description": "Entry id, such as u-1234abcd.",
                    },
                },
                "required": ["action"],
                "additionalProperties": False,
            },
            mutating=True,
        ),
        memory,
    )


def _result(payload: dict[str, Any]) -> ToolOutcome:
    return ToolOutcome(
        text=json.dumps(payload, ensure_ascii=False),
        payload=payload,
    )


__all__ = ["register_memory_tool"]
