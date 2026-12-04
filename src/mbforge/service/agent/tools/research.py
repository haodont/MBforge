"""The ``research`` tool: decompose a broad question into read-only workers."""

from __future__ import annotations

from typing import Any

from mbforge.service.agent.research import (
    MAX_TASKS,
    ResearchRunner,
    ResearchTask,
    format_findings,
)

from .base import Toolbox, ToolDefinition, ToolOutcome


def register_research_tool(box: Toolbox, runner: ResearchRunner) -> None:
    async def research(arguments: dict[str, Any]) -> ToolOutcome:
        raw_tasks = arguments.get("tasks")
        if not isinstance(raw_tasks, list) or not raw_tasks:
            raise ValueError("research requires at least one task")
        tasks: list[ResearchTask] = []
        for item in raw_tasks[:MAX_TASKS]:
            if not isinstance(item, dict):
                continue
            question = str(item.get("question") or "").strip()
            if not question:
                continue
            tasks.append(
                ResearchTask(
                    question=question,
                    focus=(str(item["focus"]).strip() if item.get("focus") else None),
                )
            )
        if not tasks:
            raise ValueError("research requires at least one non-empty question")
        concurrency = arguments.get("concurrency")
        findings = await runner.run(
            tasks,
            concurrency=int(concurrency) if isinstance(concurrency, int) else 3,
        )
        payload = {
            "findings": findings,
            "count": len(findings),
            "failed": sum(1 for finding in findings if finding.get("error")),
        }
        return ToolOutcome(
            text=format_findings(findings),
            payload=payload,
        )

    box.register(
        ToolDefinition(
            name="research",
            description=(
                "Delegate library research to isolated read-only workers and get "
                "back distilled findings with citations. Pass one sub-question "
                "for a narrow read, or 2-5 independent sub-questions for a broad "
                "or comparative question. You own synthesis and verification."
            ),
            parameters={
                "type": "object",
                "properties": {
                    "tasks": {
                        "type": "array",
                        "minItems": 1,
                        "maxItems": MAX_TASKS,
                        "items": {
                            "type": "object",
                            "properties": {
                                "question": {"type": "string"},
                                "focus": {"type": "string"},
                            },
                            "required": ["question"],
                            "additionalProperties": False,
                        },
                    },
                    "concurrency": {
                        "type": "integer",
                        "minimum": 1,
                        "maximum": MAX_TASKS,
                    },
                },
                "required": ["tasks"],
                "additionalProperties": False,
            },
        ),
        research,
    )


__all__ = ["register_research_tool"]
