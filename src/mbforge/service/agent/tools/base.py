"""One agent-callable tool and the box that dispatches it.

A tool is a JSON schema plus an async handler. Both capability tools and local
repository tools register here, so the engine has one call path and one error
shape regardless of where a tool executes.
"""

from __future__ import annotations

import json
from collections.abc import Awaitable, Callable
from contextvars import ContextVar, Token
from dataclasses import dataclass, field
from typing import Any

#: The tool call currently executing in this context. A tool handler that needs
#: to publish progress (the subagent) reads it; the runner sets it around the
#: dispatch so the value is correct even when several tool calls interleave.
_TOOL_CALL_ID: ContextVar[str | None] = ContextVar("mbforge_tool_call_id", default=None)


def current_tool_call_id() -> str | None:
    return _TOOL_CALL_ID.get()


def bind_tool_call(call_id: str | None) -> Token[str | None]:
    return _TOOL_CALL_ID.set(call_id)


def reset_tool_call(token: Token[str | None]) -> None:
    _TOOL_CALL_ID.reset(token)


@dataclass(frozen=True)
class ImageData:
    """One image a tool returned, already encoded for the model/web event."""

    mime_type: str
    data_base64: str


@dataclass(frozen=True)
class ToolDefinition:
    """The OpenAI tool schema plus the two facts the UI needs about it."""

    name: str
    description: str
    parameters: dict[str, Any]
    mutating: bool = False
    label: str | None = None

    def to_openai(self) -> dict[str, Any]:
        return {
            "type": "function",
            "function": {
                "name": self.name,
                "description": self.description,
                "parameters": self.parameters,
            },
        }


@dataclass
class ToolOutcome:
    """What a handler returns: model-facing text plus the raw payload.

    ``payload`` is what the web transcript stores for the row (the capability's
    own structured result). Local tools are free to leave it ``None``; the text
    is always what the model reads.
    """

    text: str
    payload: dict[str, Any] | None = None
    ok: bool = True
    truncated: bool = False
    images: list[ImageData] = field(default_factory=list)


class ToolError(Exception):
    """A tool refused or failed; the message is safe to send to the model."""

    def __init__(self, message: str, *, detail: str | None = None) -> None:
        self.message = message
        self.detail = detail
        super().__init__(message)

    def as_text(self) -> str:
        if self.detail:
            return f"{self.message}\n{self.detail}"
        return self.message


ToolHandler = Callable[[dict[str, Any]], Awaitable[ToolOutcome]]


class Toolbox:
    """Registered tools, their definitions and their executor."""

    def __init__(self) -> None:
        self._tools: dict[str, tuple[ToolDefinition, ToolHandler]] = {}

    def register(self, definition: ToolDefinition, handler: ToolHandler) -> None:
        if definition.name in self._tools:
            msg = f"duplicate tool: {definition.name}"
            raise RuntimeError(msg)
        self._tools[definition.name] = (definition, handler)

    def __contains__(self, name: object) -> bool:
        return name in self._tools

    def __len__(self) -> int:
        return len(self._tools)

    def definitions(self) -> list[dict[str, Any]]:
        return [definition.to_openai() for definition, _ in self._tools.values()]

    def definition(self, name: str) -> ToolDefinition | None:
        entry = self._tools.get(name)
        return entry[0] if entry else None

    def names(self) -> list[str]:
        return list(self._tools)

    def read_names(self) -> list[str]:
        return [
            definition.name
            for definition, _ in self._tools.values()
            if not definition.mutating
        ]

    def mutating_names(self) -> list[str]:
        return [
            definition.name
            for definition, _ in self._tools.values()
            if definition.mutating
        ]

    async def execute(self, name: str, arguments: dict[str, Any]) -> ToolOutcome:
        entry = self._tools.get(name)
        if entry is None:
            return ToolOutcome(
                text=f"Unknown tool: {name}. Use only the registered tools.",
                ok=False,
            )
        _, handler = entry
        try:
            return await handler(arguments)
        except ToolError as exc:
            return ToolOutcome(text=exc.as_text(), ok=False)
        except Exception as exc:  # noqa: BLE001 - a tool failure is a model-visible result
            return ToolOutcome(
                text=f"{type(exc).__name__}: {exc}",
                ok=False,
            )

    def summary(self) -> str:
        reads = self.read_names()
        writes = self.mutating_names()
        return (
            f"Read tools ({len(reads)}): {', '.join(reads) or 'none'}.\n"
            f"Mutating tools ({len(writes)}): {', '.join(writes) or 'none'}."
        )


def arguments_text(arguments: dict[str, Any], *, limit: int = 400) -> str:
    """A compact one-line argument summary for a terminal tool row."""
    try:
        text = json.dumps(arguments, ensure_ascii=False, sort_keys=True)
    except (TypeError, ValueError):
        text = str(arguments)
    return text if len(text) <= limit else f"{text[: limit - 1]}…"


__all__ = [
    "ToolDefinition",
    "ToolError",
    "ToolHandler",
    "ToolOutcome",
    "arguments_text",
    "bind_tool_call",
    "current_tool_call_id",
    "reset_tool_call",
]
