"""Context fitting and summarization plans for PydanticAI history.

The model's window is the scarce resource, so the policy is budget-aware:

- old tool return payloads are pruned first (they are the largest, least
  reusable content);
- if the history is still above the high watermark, the oldest turns are
  summarized by the engine into a compact message and only the recent tail is
  kept verbatim;
- if summarization is unavailable, the deterministic tail keeps as many recent
  turns as fit instead of a fixed two.

The module is pure: it never calls a model. ``engine`` owns the summary call.
"""

from __future__ import annotations

import dataclasses
import json
import re
from collections.abc import Iterable, Sequence

from pydantic_ai.messages import (
    BinaryContent,
    CompactionPart,
    ModelMessage,
    ModelRequest,
    ModelResponse,
    SystemPromptPart,
    TextPart,
    ToolCallPart,
    ToolReturnPart,
    UserPromptPart,
)

#: Fraction of the usable budget that triggers compaction.
HIGH_WATERMARK = 0.8
#: Fraction of the usable budget the compacted history should fit.
TARGET_FRACTION = 0.55
#: The near tail kept verbatim; the rest of the budget is reserved for the summary.
TAIL_FRACTION = 0.6

#: ASCII fallback ratio; CJK characters are counted as one token each.
CHARS_PER_TOKEN = 3.2
MAX_TOOL_RETURN_CHARS = 20_000
MAX_SUMMARY_MESSAGE_CHARS = 4_000
MAX_SUMMARY_INPUT_CHARS = 80_000

_CJK = re.compile("[\u3040-\u30ff\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff\uac00-\ud7af]")


@dataclasses.dataclass(frozen=True)
class ContextResult:
    messages: list[ModelMessage]
    tokens_before: int
    tokens_after: int
    compacted: bool


@dataclasses.dataclass(frozen=True)
class SummaryPlan:
    """What a summary call replaces and what stays verbatim."""

    system: list[ModelMessage]
    older: list[ModelMessage]
    tail: list[ModelMessage]

    @property
    def has_older(self) -> bool:
        return bool(self.older)


def high_watermark(budget_tokens: int) -> int:
    return max(1, int(budget_tokens * HIGH_WATERMARK))


def target_budget(budget_tokens: int) -> int:
    return max(1, int(budget_tokens * TARGET_FRACTION))


def estimate_tokens(messages: Sequence[ModelMessage]) -> int:
    return sum(_message_tokens(message) for message in messages) + 4 * len(messages)


def trim_history(
    history: Sequence[ModelMessage], *, budget_tokens: int, force: bool = False
) -> ContextResult:
    """Deterministic fallback: prune tool payloads, then keep a fitting tail.

    This is used when summarization is unavailable or fails. It is budget-aware:
    unlike a fixed two-turn window, it keeps every recent turn that fits.
    """
    working = list(history)
    before = estimate_tokens(working)
    compacted = False
    if force or before > budget_tokens:
        working = _truncate_tool_returns(working)
        compacted = True
    if force or estimate_tokens(working) > budget_tokens:
        working = _drop_oldest_turns(working, budget_tokens)
        compacted = True
    return ContextResult(
        messages=working,
        tokens_before=before,
        tokens_after=estimate_tokens(working),
        compacted=compacted,
    )


def plan_summary(history: Sequence[ModelMessage], *, target_tokens: int) -> SummaryPlan:
    """Split history into the prefix to summarize and the recent tail to keep.

    The tail is filled newest-first up to ``TAIL_FRACTION`` of the target, with
    at least the newest turn; the summary gets the rest of the budget.
    """
    groups = _turn_groups(list(history))
    if groups and _is_system_only(groups[0]):
        system, turns = groups[0], groups[1:]
    else:
        system, turns = [], groups

    kept: list[list[ModelMessage]] = []
    used = estimate_tokens(system)
    tail_budget = max(1, int(target_tokens * TAIL_FRACTION))
    for group in reversed(turns):
        cost = estimate_tokens(group)
        if kept and used + cost > tail_budget:
            break
        kept.insert(0, group)
        used += cost
    if not kept and turns:
        kept = [turns[-1]]

    cut = len(turns) - len(kept)
    older = [message for group in turns[:cut] for message in group]
    tail = [message for group in kept for message in group]
    return SummaryPlan(system=list(system), older=older, tail=tail)


def build_summary_history(plan: SummaryPlan, summary: str) -> list[ModelMessage]:
    """A summary message followed by the recent tail, after any system prefix."""
    part = CompactionPart(content=summary)
    return [*plan.system, ModelRequest(parts=[part]), *plan.tail]


def render_for_summary(
    messages: Iterable[ModelMessage],
    *,
    max_message_chars: int = MAX_SUMMARY_MESSAGE_CHARS,
    max_total_chars: int = MAX_SUMMARY_INPUT_CHARS,
) -> str:
    """A readable, bounded transcript for the summarizer model."""
    lines: list[str] = []
    total = 0
    for message in messages:
        role = "assistant" if isinstance(message, ModelResponse) else "user"
        for part in getattr(message, "parts", ()):
            line = _render_part(part, role)
            if not line:
                continue
            if len(line) > max_message_chars:
                line = line[:max_message_chars] + " …"
            if total + len(line) > max_total_chars:
                lines.append(f"[older transcript truncated at {max_total_chars} chars]")
                return "\n".join(lines)
            lines.append(line)
            total += len(line) + 1
    return "\n".join(lines)


def _render_part(part: object, role: str) -> str:
    if isinstance(part, UserPromptPart):
        text = _content_text(part.content)
        return f"USER: {text}" if text else ""
    if isinstance(part, TextPart):
        return f"ASSISTANT: {part.content}" if part.content else ""
    if isinstance(part, ToolCallPart):
        args = json.dumps(part.args, ensure_ascii=False, default=str)
        if len(args) > 400:
            args = args[:400] + "…"
        return f"TOOL CALL {part.tool_name}: {args}"
    if isinstance(part, ToolReturnPart):
        text = _content_text(part.content)
        return f"TOOL RESULT {part.tool_name}: {text}" if text else ""
    if isinstance(part, CompactionPart) and part.content:
        return f"PREVIOUS SUMMARY: {part.content}"
    if isinstance(part, SystemPromptPart):
        return ""
    return ""


def _content_text(value: object) -> str:
    if isinstance(value, str):
        return value
    if isinstance(value, list):
        pieces = [str(item) for item in value if not isinstance(item, BinaryContent)]
        return "\n".join(pieces)
    return "" if value is None else str(value)


def _message_tokens(message: ModelMessage) -> int:
    total = 0
    for part in getattr(message, "parts", ()):
        for field in ("content", "user_prompt", "tool_name", "tool_call_id", "args"):
            value = getattr(part, field, None)
            if isinstance(value, str):
                total += _text_tokens(value)
            elif isinstance(value, list):
                # An inline image's base64 is not prompt text; 1k tokens is the
                # conservative charge for its presence in the window.
                total += sum(
                    1_024
                    if isinstance(item, BinaryContent)
                    else _text_tokens(str(item))
                    for item in value
                )
            elif isinstance(value, dict):
                total += _text_tokens(
                    json.dumps(value, ensure_ascii=False, default=str)
                )
    return total


def _text_tokens(text: str) -> int:
    cjk = len(_CJK.findall(text))
    return cjk + int((len(text) - cjk) / CHARS_PER_TOKEN)


def _turn_groups(messages: list[ModelMessage]) -> list[list[ModelMessage]]:
    groups: list[list[ModelMessage]] = []
    prefix: list[ModelMessage] = []
    current: list[ModelMessage] = []
    for message in messages:
        starts_turn = isinstance(message, ModelRequest) and any(
            isinstance(part, UserPromptPart) for part in message.parts
        )
        if starts_turn:
            if current:
                groups.append(current)
            current = [message]
            continue
        if not current:
            prefix.append(message)
        else:
            current.append(message)
    if current:
        groups.append(current)
    if prefix:
        groups.insert(0, prefix)
    return groups


def _drop_oldest_turns(
    messages: list[ModelMessage], budget_tokens: int
) -> list[ModelMessage]:
    groups = _turn_groups(messages)
    if groups and _is_system_only(groups[0]):
        system, turns = groups[0], groups[1:]
    else:
        system, turns = [], groups

    kept: list[list[ModelMessage]] = []
    used = estimate_tokens(system)
    for group in reversed(turns):
        cost = estimate_tokens(group)
        if kept and used + cost > budget_tokens:
            break
        kept.insert(0, group)
        used += cost
    return [message for group in [system, *kept] for message in group]


def _is_system_only(group: list[ModelMessage]) -> bool:
    return all(
        isinstance(message, ModelRequest)
        and any(isinstance(part, SystemPromptPart) for part in message.parts)
        and not any(isinstance(part, UserPromptPart) for part in message.parts)
        for message in group
    )


def _truncate_tool_returns(messages: list[ModelMessage]) -> list[ModelMessage]:
    indexes = [
        index
        for index, message in enumerate(messages)
        if isinstance(message, ModelRequest)
        and any(isinstance(part, ToolReturnPart) for part in message.parts)
    ]
    keep = set(indexes[-8:])
    result: list[ModelMessage] = []
    for index, message in enumerate(messages):
        if index in keep or not isinstance(message, ModelRequest):
            result.append(message)
            continue
        parts = []
        for part in message.parts:
            if isinstance(part, ToolReturnPart):
                content = part.content
                if isinstance(content, str) and len(content) > MAX_TOOL_RETURN_CHARS:
                    part = dataclasses.replace(
                        part,
                        content=content[:MAX_TOOL_RETURN_CHARS]
                        + "\n… older tool output truncated",
                    )
            parts.append(part)
        result.append(dataclasses.replace(message, parts=parts))
    return result


__all__ = [
    "CHARS_PER_TOKEN",
    "HIGH_WATERMARK",
    "MAX_SUMMARY_INPUT_CHARS",
    "MAX_SUMMARY_MESSAGE_CHARS",
    "MAX_TOOL_RETURN_CHARS",
    "TAIL_FRACTION",
    "TARGET_FRACTION",
    "ContextResult",
    "SummaryPlan",
    "build_summary_history",
    "estimate_tokens",
    "high_watermark",
    "plan_summary",
    "render_for_summary",
    "target_budget",
    "trim_history",
]
