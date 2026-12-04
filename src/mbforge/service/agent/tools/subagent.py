"""The ``subagent`` tool: one self-contained task in a fresh read-only context."""

from __future__ import annotations

from typing import Any, cast

from mbforge.service.agent.subagent import SubagentRunner, SubagentScope

from .base import Toolbox, ToolDefinition, ToolOutcome, current_tool_call_id


def register_subagent_tool(box: Toolbox, runner: SubagentRunner) -> None:
    async def subagent(arguments: dict[str, Any]) -> ToolOutcome:
        task = str(arguments.get("task") or "").strip()
        if not task:
            raise ValueError("subagent requires a non-empty task")
        raw_scope = str(arguments.get("scope") or "both")
        if raw_scope not in ("library", "repo", "both"):
            raise ValueError("scope must be library, repo, or both")
        preset = str(arguments.get("preset") or "").strip() or None
        result = await runner.run(
            task,
            scope=cast(SubagentScope, raw_scope),
            preset=preset,
            call_id=current_tool_call_id(),
        )
        payload = {
            "preset": result.preset,
            "scope": result.scope,
            "answer": result.answer,
            "error": result.error,
            "truncated": result.truncated,
        }
        text = result.answer or result.error or "(subagent returned no answer)"
        return ToolOutcome(text=text, payload=payload, ok=result.error is None)

    presets = runner.catalog.describe()
    preset_note = (
        f" Registered presets (pass `preset`): {presets}."
        if presets
        else " No preset is registered; use `scope`."
    )
    box.register(
        ToolDefinition(
            name="subagent",
            description=(
                "Delegate one self-contained investigation to an independent "
                "read-only child agent. The child receives only your brief and "
                "read-only tools; its reasoning, tool calls and intermediate "
                "outputs never enter this conversation, so this is the way to "
                "keep a long code or library investigation out of the main "
                "context. Give the complete brief: the goal, exact ids/paths, "
                "constraints and the desired output shape. It cannot ask the "
                "user, write anything, or delegate further. Independent "
                "`subagent` calls issued in one step run concurrently; do not "
                "chain one onto another's partial result. Use `research` "
                "instead when you have 2-5 independent library sub-questions."
                f"{preset_note} When `preset` is set, its scope and limits "
                "replace the arguments below."
            ),
            parameters={
                "type": "object",
                "properties": {
                    "task": {
                        "type": "string",
                        "description": (
                            "Self-contained brief: the question, the documents/"
                            "ids/paths to inspect, constraints, and what the "
                            "answer must contain. The child cannot see this "
                            "conversation."
                        ),
                    },
                    "preset": {
                        "type": "string",
                        "enum": list(runner.catalog.names()),
                        "description": (
                            "One registered preset role; omit for a generic "
                            "read-only child."
                        ),
                    },
                    "scope": {
                        "type": "string",
                        "enum": ["library", "repo", "both"],
                        "default": "both",
                        "description": (
                            "Read-only tool surface for an unpreset child: "
                            "library capabilities, repository files, or both. "
                            "Ignored when preset is set."
                        ),
                    },
                },
                "required": ["task"],
                "additionalProperties": False,
            },
            label="subagent",
        ),
        subagent,
    )


__all__ = ["register_subagent_tool"]
