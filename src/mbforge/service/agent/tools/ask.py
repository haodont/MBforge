"""The human-in-the-loop question tool.

The turn loop must be able to stop and ask before a decision. A CLI answers
inline; the web host turns the same request into an ``interrupt`` event and
waits for ``POST /api/v1/agent/interrupt_response``.
"""

from __future__ import annotations

from typing import Protocol

from mbforge.contracts.agent import InterruptSpec

from .base import Toolbox, ToolDefinition, ToolOutcome


class HumanChannel(Protocol):
    """Where an agent question is shown and how its answer comes back."""

    async def ask(self, spec: InterruptSpec) -> str | bool | None:
        """Return the chosen string, a boolean for ``confirm``, or None."""


def register_ask_tool(box: Toolbox, channel: HumanChannel) -> None:
    async def ask(arguments: dict[str, object]) -> ToolOutcome:
        raw_options = arguments.get("options")
        options = (
            [str(item) for item in raw_options] if isinstance(raw_options, list) else []
        )
        kind = str(arguments.get("kind") or "input")
        spec = InterruptSpec(
            method=kind,  # type: ignore[arg-type]
            title=str(arguments.get("title") or "Question"),
            message=(str(arguments["message"]) if arguments.get("message") else None),
            options=options,
            placeholder=(
                str(arguments["placeholder"]) if arguments.get("placeholder") else None
            ),
            prefill=(str(arguments["prefill"]) if arguments.get("prefill") else None),
            timeout_ms=(
                int(arguments["timeout_ms"])
                if isinstance(arguments.get("timeout_ms"), int)
                else None
            ),
        )
        answer = await channel.ask(spec)
        if answer is None:
            return ToolOutcome(
                text="The user cancelled the question. Do not repeat it; continue "
                "only if the task can proceed without the answer.",
                payload={"answer": None, "cancelled": True},
            )
        return ToolOutcome(
            text=f"The user answered: {answer}",
            payload={"answer": answer, "cancelled": False},
        )

    box.register(
        ToolDefinition(
            name="ask",
            description=(
                "Ask the user one blocking question when a decision cannot be "
                "resolved from the library or repository. Ask one question at a "
                "time; do not use it for confirmation of an ordinary answer."
            ),
            parameters={
                "type": "object",
                "properties": {
                    "kind": {
                        "type": "string",
                        "enum": ["select", "confirm", "input", "editor"],
                    },
                    "title": {"type": "string"},
                    "message": {"type": "string"},
                    "options": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": "Choices for kind=select.",
                    },
                    "placeholder": {"type": "string"},
                    "prefill": {"type": "string"},
                    "timeout_ms": {"type": "integer", "minimum": 0},
                },
                "required": ["kind", "title"],
                "additionalProperties": False,
            },
        ),
        ask,
    )


__all__ = ["HumanChannel", "register_ask_tool"]
