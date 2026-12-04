"""The ``skill`` tool: list or read repository process documents."""

from __future__ import annotations

import json
from typing import Any

from mbforge.service.agent.skills import SkillLibrary

from .base import Toolbox, ToolDefinition, ToolOutcome


def register_skill_tool(box: Toolbox, skills: SkillLibrary) -> None:
    async def skill(arguments: dict[str, Any]) -> ToolOutcome:
        action = str(arguments.get("action") or "list")
        if action == "list":
            payload = {
                "skills": [
                    {
                        "name": item.name,
                        "description": item.description,
                    }
                    for item in skills.list()
                ]
            }
            return _result(payload)
        if action == "read":
            name = str(arguments.get("name") or "").strip()
            if not name:
                raise ValueError('skill action "read" requires name')
            return ToolOutcome(
                text=skills.read(name),
                payload={"name": name},
            )
        raise ValueError("action must be list or read")

    box.register(
        ToolDefinition(
            name="skill",
            description=(
                "List or read the repository's process skills (docs/skills). "
                "Read the relevant skill before a non-trivial pipeline, binding "
                "or retrieval task; the body is the SOP, not library evidence."
            ),
            parameters={
                "type": "object",
                "properties": {
                    "action": {"type": "string", "enum": ["list", "read"]},
                    "name": {"type": "string"},
                },
                "required": ["action"],
                "additionalProperties": False,
            },
        ),
        skill,
    )


def _result(payload: dict[str, Any]) -> ToolOutcome:
    return ToolOutcome(
        text=json.dumps(payload, ensure_ascii=False),
        payload=payload,
    )


__all__ = ["register_skill_tool"]
