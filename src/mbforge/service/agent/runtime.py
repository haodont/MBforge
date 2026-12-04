"""PydanticAI runtime: model, tools and the per-run tool guard.

The framework owns the turn loop. This module bridges the workbench's capability
toolbox into ``Tool.from_schema`` and adds the one policy PydanticAI does not
own: a repeated identical call is stopped instead of looping forever.
"""

from __future__ import annotations

import base64
import json
import time
from collections import deque
from collections.abc import Callable
from typing import Any

from pydantic_ai import Agent, BinaryContent, RunContext, Tool, ToolReturn
from pydantic_ai.models import Model

from mbforge.foundation.llm import (
    ProviderSettings,
    build_model,
    build_model_settings,
)

from .tools.base import (
    Toolbox,
    ToolOutcome,
    bind_tool_call,
    reset_tool_call,
)

TOOL_TIMEOUT = 300.0
MAX_REPEAT = 3
REPEAT_WINDOW = 12


class ToolRunner:
    """Convert a ``Toolbox`` into PydanticAI tools and execute one call."""

    def __init__(self, box: Toolbox) -> None:
        self.box = box
        self._recent: deque[str] = deque(maxlen=REPEAT_WINDOW)

    def reset(self) -> None:
        self._recent.clear()

    def tools(self) -> list[Tool]:
        tools: list[Tool] = []
        for definition in self.box.definitions():
            function = definition["function"]
            tools.append(
                self._tool(
                    name=str(function["name"]),
                    description=str(function.get("description") or ""),
                    schema=dict(function["parameters"]),
                )
            )
        return tools

    def _tool(self, *, name: str, description: str, schema: dict[str, Any]) -> Tool:
        async def call(
            ctx: RunContext,
            _name: str = name,
            **kwargs: Any,
        ) -> ToolReturn:
            return await self._execute(ctx, _name, kwargs)

        return Tool.from_schema(
            function=call,
            name=name,
            description=description,
            json_schema=schema,
            takes_ctx=True,
        )

    async def _execute(
        self, ctx: RunContext, name: str, arguments: dict[str, Any]
    ) -> ToolReturn:
        signature = f"{name}:{json.dumps(arguments, sort_keys=True, default=str)}"
        if self._recent.count(signature) >= MAX_REPEAT:
            return ToolReturn(
                return_value=(
                    "The same tool call was repeated without changing the approach. "
                    "Do not call it again; report the blocker or try a different tool."
                ),
                metadata={
                    "ok": False,
                    "payload": None,
                    "truncated": False,
                    "duration_ms": 0,
                    "error": "repeated_tool_call",
                },
            )
        self._recent.append(signature)
        started = time.monotonic()
        token = bind_tool_call(getattr(ctx, "tool_call_id", None))
        try:
            outcome = await self.box.execute(name, arguments)
        finally:
            reset_tool_call(token)
        duration_ms = int((time.monotonic() - started) * 1000)
        return _tool_return(ctx, outcome, duration_ms)


def _tool_return(ctx: RunContext, outcome: ToolOutcome, duration_ms: int) -> ToolReturn:
    content: list[Any] = []
    images: list[dict[str, str]] = []
    for image in outcome.images:
        try:
            data = base64.b64decode(image.data_base64)
        except (ValueError, TypeError):
            continue
        content.append(BinaryContent(data=data, media_type=image.mime_type))
        images.append({"mime_type": image.mime_type, "data_base64": image.data_base64})
    metadata = {
        "ok": outcome.ok,
        "payload": outcome.payload,
        "truncated": outcome.truncated,
        "duration_ms": duration_ms,
        "error": None if outcome.ok else outcome.text,
        "images": images,
        "call_id": getattr(ctx, "tool_call_id", None),
    }
    return ToolReturn(
        return_value=outcome.text,
        metadata=metadata,
        content=content or None,
    )


def create_agent(
    settings: ProviderSettings,
    box: Toolbox,
    instructions: str | Callable[[RunContext], str],
    *,
    retries: int = 2,
    model: Model | None = None,
) -> tuple[Agent[Any, str], ToolRunner]:
    """Build the PydanticAI agent and the runner that owns its tool policy."""
    runner = ToolRunner(box)
    agent: Agent[Any, str] = Agent(
        model=model or build_model(settings),
        tools=runner.tools(),
        instructions=instructions,
        model_settings=build_model_settings(settings),
        retries=retries,
        tool_timeout=TOOL_TIMEOUT,
        name="mbforge",
    )
    return agent, runner


__all__ = ["ToolRunner", "create_agent"]
