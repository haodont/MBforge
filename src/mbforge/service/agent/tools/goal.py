"""The ``goal`` tool and the web-facing goal events it returns."""

from __future__ import annotations

import json
from typing import Any

from mbforge.service.agent.goals import GoalStore, snapshot
from mbforge.service.agent.work_state import WorkStateStore

from .base import Toolbox, ToolDefinition, ToolOutcome


def register_goal_tool(
    box: Toolbox, goals: GoalStore, work_state: WorkStateStore
) -> None:
    async def goal(arguments: dict[str, Any]) -> ToolOutcome:
        action = str(arguments.get("action") or "")
        goal_id = str(arguments["goal_id"]) if arguments.get("goal_id") else None
        if action == "begin":
            goal_row = goals.begin(
                objective=str(arguments.get("objective") or ""),
                title=_optional(arguments, "title"),
                requirements=_list(arguments, "requirements"),
                constraints=_strings(arguments, "constraints"),
                non_goals=_strings(arguments, "non_goals"),
            )
            work_state.mirror_goal(
                goal_row["id"], goal_row["title"], goal_row["objective"]
            )
            event = goals.event("begin", goal_row)
            return _result(goal_row, event)
        if action == "update":
            goal_row = goals.update(
                goal_id,
                title=_optional(arguments, "title"),
                objective=_optional(arguments, "objective"),
                status=_optional(arguments, "status"),
                constraints=_strings(arguments, "constraints"),
                non_goals=_strings(arguments, "non_goals"),
            )
            event = goals.event("update", goal_row)
            return _result(goal_row, event)
        if action == "progress":
            goal_row, updates = goals.progress(
                goal_id, requirements=_list(arguments, "requirements")
            )
            event = goals.event("progress", goal_row, requirements=updates)
            return _result(goal_row, event)
        if action == "complete":
            goal_row = goals.complete(
                goal_id,
                summary=_optional(arguments, "summary"),
                verification=_strings(arguments, "verification"),
                risks=_strings(arguments, "risks"),
                unmet=_strings(arguments, "unmet"),
            )
            work_state.close_goal(goal_row["id"])
            event = goals.event(
                "complete",
                goal_row,
                summary=goal_row.get("summary"),
                verification=goal_row.get("verification"),
                risks=goal_row.get("risks"),
                unmet=goal_row.get("unmet"),
            )
            return _result(goal_row, event)
        if action == "cancel":
            goal_row = goals.cancel(goal_id, reason=_optional(arguments, "reason"))
            work_state.close_goal(goal_row["id"])
            event = goals.event(
                "cancel", goal_row, reason=goal_row.get("cancel_reason")
            )
            return _result(goal_row, event)
        raise ValueError("action must be begin, update, progress, complete, or cancel")

    box.register(
        ToolDefinition(
            name="goal",
            description=(
                "Keep a living goal contract for non-trivial work: begin with the "
                "objective, add requirements as they become clear, mark progress "
                "with evidence, and complete or cancel. The workbench shows the "
                "goal card from the returned event."
            ),
            parameters={
                "type": "object",
                "properties": {
                    "action": {
                        "type": "string",
                        "enum": [
                            "begin",
                            "update",
                            "progress",
                            "complete",
                            "cancel",
                        ],
                    },
                    "goal_id": {"type": "string"},
                    "title": {"type": "string"},
                    "objective": {"type": "string"},
                    "status": {"type": "string", "enum": ["active", "paused"]},
                    "requirements": {
                        "type": "array",
                        "items": {
                            "type": "object",
                            "properties": {
                                "id": {"type": "string"},
                                "text": {"type": "string"},
                                "status": {
                                    "type": "string",
                                    "enum": [
                                        "pending",
                                        "doing",
                                        "done",
                                        "blocked",
                                    ],
                                },
                                "evidence": {"type": "string"},
                                "note": {"type": "string"},
                            },
                            "required": ["text"],
                            "additionalProperties": False,
                        },
                    },
                    "constraints": {
                        "type": "array",
                        "items": {"type": "string"},
                    },
                    "non_goals": {
                        "type": "array",
                        "items": {"type": "string"},
                    },
                    "summary": {"type": "string"},
                    "verification": {
                        "type": "array",
                        "items": {"type": "string"},
                    },
                    "risks": {
                        "type": "array",
                        "items": {"type": "string"},
                    },
                    "unmet": {
                        "type": "array",
                        "items": {"type": "string"},
                    },
                    "reason": {"type": "string"},
                },
                "required": ["action"],
                "additionalProperties": False,
            },
            mutating=True,
        ),
        goal,
    )


def _result(goal_row: dict[str, Any], event: dict[str, Any]) -> ToolOutcome:
    payload = {"goal": snapshot(goal_row), "goal_event": event}
    return ToolOutcome(
        text=json.dumps(payload, ensure_ascii=False),
        payload=payload,
    )


def _optional(arguments: dict[str, Any], key: str) -> str | None:
    value = arguments.get(key)
    return str(value) if value is not None else None


def _strings(arguments: dict[str, Any], key: str) -> list[str] | None:
    value = arguments.get(key)
    return [str(item) for item in value] if isinstance(value, list) else None


def _list(arguments: dict[str, Any], key: str) -> list[Any] | None:
    value = arguments.get(key)
    return list(value) if isinstance(value, list) else None


__all__ = ["register_goal_tool"]
