"""Engine-neutral updates the terminal and the web host both render.

The Python loop does not import a transport contract: a CLI writes these to a
terminal and the web host maps them onto ``contracts.agent`` events. Keeping the
loop independent is what lets the same engine serve both surfaces without the
CLI depending on SSE field names.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Literal

from mbforge.contracts.agent import InterruptSpec

NoticeLevel = Literal["info", "warning", "error"]
DeltaChannel = Literal["text", "thinking"]


@dataclass(frozen=True)
class TextDelta:
    message_id: str
    channel: DeltaChannel
    text: str


@dataclass(frozen=True)
class TextPart:
    text: str


@dataclass(frozen=True)
class ThinkingPart:
    text: str


@dataclass(frozen=True)
class ImagePart:
    mime_type: str
    data_base64: str


@dataclass(frozen=True)
class ToolCallPart:
    call_id: str
    tool: str
    arguments: dict[str, object] = field(default_factory=dict)


@dataclass(frozen=True)
class ToolResultPart:
    call_id: str
    ok: bool
    payload: dict[str, object] | None = None
    truncated: bool = False
    duration_ms: int | None = None


@dataclass(frozen=True)
class EvidencePart:
    evidence_id: str


MessagePart = (
    TextPart | ThinkingPart | ImagePart | ToolCallPart | ToolResultPart | EvidencePart
)


@dataclass(frozen=True)
class MessageCompleted:
    message_id: str
    role: Literal["user", "assistant", "tool"]
    parts: tuple[MessagePart, ...]


@dataclass(frozen=True)
class ToolCallStarted:
    call_id: str
    tool: str
    arguments: dict[str, object]


@dataclass(frozen=True)
class ToolCallCompleted:
    call_id: str
    tool: str
    ok: bool
    payload: dict[str, object] | None
    truncated: bool
    duration_ms: int
    error: str | None = None


@dataclass(frozen=True)
class EvidenceFound:
    evidence_id: str


@dataclass(frozen=True)
class Notice:
    level: NoticeLevel
    message: str


@dataclass(frozen=True)
class Compaction:
    status: Literal["start", "done", "failed"]
    reason: Literal["manual", "threshold", "overflow"]
    tokens_before: int | None = None
    tokens_after: int | None = None


@dataclass(frozen=True)
class InterruptAsked:
    interrupt_id: str
    spec: InterruptSpec


@dataclass(frozen=True)
class InterruptResolved:
    interrupt_id: str
    answer: str | bool | None = None
    cancelled: bool = False
    expired: bool = False


@dataclass(frozen=True)
class TurnUsage:
    input_tokens: int | None = None
    output_tokens: int | None = None
    total_tokens: int | None = None
    context_tokens: int | None = None
    context_window: int | None = None
    duration_ms: int | None = None


@dataclass(frozen=True)
class TurnSettled:
    turn_id: str
    aborted: bool = False
    usage: TurnUsage | None = None


@dataclass(frozen=True)
class TurnFailed:
    code: str
    message: str


AgentUpdate = (
    TextDelta
    | MessageCompleted
    | ToolCallStarted
    | ToolCallCompleted
    | EvidenceFound
    | Notice
    | Compaction
    | InterruptAsked
    | InterruptResolved
    | TurnSettled
    | TurnFailed
)


__all__ = [
    "AgentUpdate",
    "Compaction",
    "EvidenceFound",
    "EvidencePart",
    "ImagePart",
    "InterruptAsked",
    "InterruptResolved",
    "MessageCompleted",
    "MessagePart",
    "Notice",
    "TextDelta",
    "TextPart",
    "ThinkingPart",
    "ToolCallCompleted",
    "ToolCallPart",
    "ToolCallStarted",
    "ToolResultPart",
    "TurnFailed",
    "TurnSettled",
    "TurnUsage",
]
