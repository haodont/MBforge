"""The ``work_state`` tool over the migrated ledger."""

from __future__ import annotations

import json
from typing import Any

from mbforge.service.agent.work_state import WORK_THREAD_KINDS, WorkStateStore

from .base import Toolbox, ToolDefinition, ToolOutcome


def register_work_state_tool(box: Toolbox, store: WorkStateStore) -> None:
    async def work_state(arguments: dict[str, Any]) -> ToolOutcome:
        action = str(arguments.get("action") or "")
        link = arguments.get("link")
        link_dict = link if isinstance(link, dict) else None
        refs = arguments.get("refs")
        ref_list = [str(item) for item in refs] if isinstance(refs, list) else None
        if action == "list":
            return _result(store.list(str(arguments.get("status") or "open")))
        if action == "add":
            thread = store.add(
                kind=str(arguments.get("kind") or ""),
                title=str(arguments.get("title") or ""),
                detail=str(arguments.get("detail") or ""),
                refs=ref_list,
                link=link_dict,
            )
            return _result({"action": "add", "thread": thread})
        if action == "update":
            thread = store.update(
                str(arguments.get("id") or ""),
                title=(
                    str(arguments["title"])
                    if arguments.get("title") is not None
                    else None
                ),
                detail=(
                    str(arguments["detail"])
                    if arguments.get("detail") is not None
                    else None
                ),
                status=(str(arguments["status"]) if arguments.get("status") else None),
                refs=ref_list,
                link=link_dict,
            )
            return _result({"action": "update", "thread": thread})
        if action == "close":
            thread = store.close(str(arguments.get("id") or ""))
            return _result({"action": "close", "thread": thread})
        if action == "archive":
            return _result({"action": "archive", **store.archive()})
        raise ValueError("action must be list, add, update, close, or archive")

    box.register(
        ToolDefinition(
            name="work_state",
            description=(
                "Read and update the durable cross-session research ledger: the "
                "active objective plus hypothesis/follow_up/decision/note "
                "threads. It survives new sessions and is injected into the "
                "prompt. This is mutable research state, not library evidence."
            ),
            parameters={
                "type": "object",
                "properties": {
                    "action": {
                        "type": "string",
                        "enum": ["list", "add", "update", "close", "archive"],
                    },
                    "status": {
                        "type": "string",
                        "enum": ["open", "done", "all"],
                    },
                    "id": {"type": "string"},
                    "kind": {
                        "type": "string",
                        "enum": list(WORK_THREAD_KINDS),
                    },
                    "title": {"type": "string"},
                    "detail": {"type": "string"},
                    "refs": {
                        "type": "array",
                        "items": {"type": "string"},
                    },
                    "link": {
                        "type": "object",
                        "properties": {
                            "kind": {
                                "type": "string",
                                "enum": ["run", "review", "document", "goal"],
                            },
                            "id": {"type": "string"},
                            "sub": {"type": "string"},
                        },
                        "required": ["kind", "id"],
                        "additionalProperties": False,
                    },
                },
                "required": ["action"],
                "additionalProperties": False,
            },
            mutating=True,
        ),
        work_state,
    )


def _result(payload: dict[str, Any]) -> ToolOutcome:
    return ToolOutcome(
        text=json.dumps(payload, ensure_ascii=False),
        payload=payload,
    )


__all__ = ["register_work_state_tool"]
