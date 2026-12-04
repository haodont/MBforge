"""The agent turn loop's transport contract: one schema, either engine.

WHY this file is engine-neutral: ``docs/plan-web-first-agent.md`` §4 keeps two
implementations of the same event stream — today's pi RPC session and a future
Python turn loop — and the chat surface must not be rewritten when the second one
lands. So the vocabulary here belongs to neither engine (no ``entryId``, no
``sessionManager``, no ``toolCallId``): it is what a chat UI needs to draw a turn.
A payload added here is a promise two engines must keep, which is why every model
forbids extra keys — an unlisted field is drift the frontend cannot type-switch
on, not an extension.

Rules encoded in the models rather than left to prose: a field that names a
library row is checked for address markers (``://``, ``/``, ``\\``, ``~``), because
the rendered workbench link always comes from the frontend resolving an id — a
model-authored URL is an injection channel, not a shortcut. A tool result travels
as the capability's own structured payload, uninterpreted: the transport owns no
per-capability mapping, so the frontend reads the ids it needs and hydrates them
through its existing query hooks. ``delta`` is a typewriter; the ``message_end``
that replaces it is the authoritative body.

Host obligations, because three fields have no engine source: the relay mints
``seq``, ``ts`` and ``turn_id``, and it must persist its own append-only event log
— pi's session file stores messages, not deltas, tool executions or queue
changes, so ``Last-Event-ID`` replay is only as durable as that log. A relay
restart starts a new sequence and the client must full-resync.
"""

from __future__ import annotations

import base64
import binascii
import json
from datetime import datetime
from typing import Annotated, Any, Literal, get_args

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    RootModel,
    field_validator,
    model_validator,
)

#: Bumped when a kind is added, removed, or re-typed.
CONTRACT_VERSION = "1"

#: Every kind the stream carries, in ``EventPayload``'s union order -- a test pins
#: the two together, so a payload model added without listing its kind fails here
#: instead of silently dropping events.
EventKind = Literal[
    "delta",
    "message_end",
    "tool_call",
    "tool_result",
    "evidence_ref",
    "notice",
    "goal",
    "queue_pending",
    "compaction",
    "interrupt",
    "interrupt_resolved",
    "subagent",
    "settled",
    "error",
]

#: ``thinking`` renders collapsed and is never the stored answer.
DeltaChannel = Literal["text", "thinking"]

#: Whose words a settled message carries. The engine names these ``toolResult``,
#: ``bashExecution``, ``branchSummary`` and ``compactionSummary``; the relay maps
#: them. There is no role for the leading system message -- the effective prompt
#: belongs to ``GET /api/v1/agent/state``, not to a transcript.
MessageRole = Literal["user", "assistant", "tool", "bash", "custom", "summary"]

#: The four questions an agent may ask. The current engine's RPC dialog methods
#: map onto these one-to-one, and the contract says nothing about how the wait is
#: held: today the engine process blocks until the answer. See
#: ``docs/plan-web-first-agent.md`` §6 for what may and may not hang.
InterruptMethod = Literal["select", "confirm", "input", "editor"]

#: How the engine grades a notification about itself.
NoticeLevel = Literal["info", "warning", "error"]

#: A requirement's progress marker, as the goal tool tracks it.
RequirementStatus = Literal["pending", "doing", "done", "blocked"]

#: A string naming a library row must read as a key, not a place to fetch from.
_LOCATOR_MARKERS = ("://", "/", "\\", "~")


def _reject_locators(value: object) -> object:
    for item in value if isinstance(value, list) else [value]:
        if isinstance(item, str) and any(marker in item for marker in _LOCATOR_MARKERS):
            msg = f"contract identifiers carry library ids, not a locator: {item!r}"
            raise ValueError(msg)
    return value


class _ContractModel(BaseModel):
    """Root of every contract model: an unlisted key is drift, not an extension."""

    model_config = ConfigDict(extra="forbid")


class InterruptSpec(_ContractModel):
    """What the agent asks before it continues.

    ``options`` carries a ``select``, ``placeholder`` an ``input``, ``prefill`` an
    ``editor``. ``timeout_ms`` is the engine's own auto-resolve deadline: the
    engine answers it silently, so a client must expire the card at
    ``ts + timeout_ms`` rather than wait for a resolution that never arrives.
    """

    method: InterruptMethod
    title: str = Field(min_length=1)
    message: str | None = None
    options: list[str] = Field(default_factory=list)
    placeholder: str | None = None
    prefill: str | None = None
    timeout_ms: int | None = Field(default=None, ge=0)


class GoalRequirement(_ContractModel):
    """One acceptance criterion and how far it got."""

    id: str = Field(min_length=1)
    text: str
    status: RequirementStatus
    evidence: str | None = None
    note: str | None = None


class GoalSnapshot(_ContractModel):
    """What is being pursued -- the goal's definition, not its outcome.

    Field-for-field the goal tool's own record (``service/agent/goals.py``), so
    the host forwards rather than recomputing. Outcome fields sit on ``GoalEvent``
    because the tool reports them on ``complete`` without resending a definition.
    """

    id: str = Field(min_length=1)
    title: str
    objective: str | None = None
    status: Literal["active", "paused"] = "active"
    requirements: list[GoalRequirement] = Field(default_factory=list)
    constraints: list[str] = Field(default_factory=list)
    non_goals: list[str] = Field(default_factory=list)
    created_at: datetime | None = None


class _EventShell(_ContractModel):
    """Envelope every event carries.

    ``seq`` is monotonic within one session and never negative, and it is also
    the SSE ``id``: ``Last-Event-ID`` on reconnect is exactly the plan's
    ``after=seq`` replay cursor, so no bespoke client protocol is needed -- see the
    module docstring for who has to remember the sequence.
    """

    seq: int = Field(ge=0)
    ts: datetime


class _ToolCallFields(_ContractModel):
    call_id: str = Field(min_length=1)
    tool: str = Field(min_length=1)
    args: dict[str, Any] = Field(default_factory=dict)


class _ToolResultFields(_ContractModel):
    """``payload`` is the capability's own structured result, forwarded whole.

    The transport knows nothing about which field of which capability holds an
    evidence id: the frontend reads the ids out of ``payload`` and hydrates them
    through its existing query hooks. Extracting them server-side would need a
    per-capability map -- the projection plan §4 constraint 1 rejects. Because
    ``payload`` is not modelled field by field, the locator ban cannot reach inside
    it; what keeps that honest is that capability output models publish
    identifiers and display names, never a fetch address.
    """

    call_id: str = Field(min_length=1)
    ok: bool
    payload: dict[str, Any] | None = None
    truncated: bool = False
    duration_ms: int | None = Field(default=None, ge=0)


class _EvidenceFields(_ContractModel):
    evidence_id: str = Field(min_length=1)

    @field_validator("evidence_id", mode="before")
    @classmethod
    def _evidence_id_is_not_locator(cls, value: object) -> object:
        return _reject_locators(value)


class TextPart(_ContractModel):
    """Authoritative message body -- see ``MessageEndEvent``."""

    type: Literal["text"]
    text: str


class ThinkingPart(_ContractModel):
    type: Literal["thinking"]
    text: str


class ImagePart(_ContractModel):
    """An inline image, so a page render or a structure drawing shows as itself.

    Inline rather than referenced because the engine hands the bytes over inside a
    tool result; plan §5 renders it as an ``<img>``, and §16 bounds how large one
    may get before the relay has to trade it for a short-lived reference.
    """

    type: Literal["image"]
    mime_type: str = Field(min_length=1)
    data_base64: str = Field(min_length=1)


class ToolCallPart(_ToolCallFields):
    type: Literal["tool_call"]


class ToolResultPart(_ToolResultFields):
    type: Literal["tool_result"]


class EvidenceRefPart(_EvidenceFields):
    type: Literal["evidence_ref"]


#: What a settled message is made of. A part is never a rendered card: all
#: business display knowledge lives in the frontend.
MessagePart = Annotated[
    TextPart
    | ThinkingPart
    | ImagePart
    | ToolCallPart
    | ToolResultPart
    | EvidenceRefPart,
    Field(discriminator="type"),
]


class DeltaEvent(_EventShell):
    kind: Literal["delta"]
    message_id: str = Field(min_length=1)
    channel: DeltaChannel = "text"
    text: str


class MessageEndEvent(_EventShell):
    """The whole message; replaces every accumulated ``delta`` for ``message_id``."""

    kind: Literal["message_end"]
    message_id: str = Field(min_length=1)
    role: MessageRole
    parts: list[MessagePart] = Field(default_factory=list)


class ToolCallEvent(_EventShell, _ToolCallFields):
    kind: Literal["tool_call"]


class ToolResultEvent(_EventShell, _ToolResultFields):
    kind: Literal["tool_result"]


class EvidenceRefEvent(_EventShell, _EvidenceFields):
    kind: Literal["evidence_ref"]


class NoticeEvent(_EventShell):
    """One line the agent says about itself, not to the transcript.

    The harness has dozens of these (a model unavailable, memory unavailable, a
    blocked command). They are not messages and must not pollute a reply, but
    losing them would make a degraded run look healthy.
    """

    kind: Literal["notice"]
    message: str = Field(min_length=1)
    level: NoticeLevel = "info"


class GoalEvent(_EventShell):
    """One change to the goal, so its card updates without polling ``/state``.

    ``action`` is the goal tool's own lifecycle verb; its per-call trace verb
    (``tool``) feeds the trajectory and the eval fixture, not a transcript, so the
    relay does not forward it. ``requirements`` alone arrives on a progress update
    that does not resend the whole definition.
    """

    kind: Literal["goal"]
    action: Literal["begin", "update", "progress", "complete", "cancel"]
    goal_id: str = Field(min_length=1)
    goal: GoalSnapshot | None = None
    requirements: list[GoalRequirement] | None = None
    summary: str | None = None
    verification: list[str] | None = None
    risks: list[str] | None = None
    unmet: list[str] | None = None
    reason: str | None = None


class QueuePendingEvent(_EventShell):
    """The complete pending queue, both halves, every time it changes.

    A snapshot rather than a diff: ``steer`` and ``follow_up`` are the two ways a
    turn queues behind a running one and the composer must show which is which.
    """

    kind: Literal["queue_pending"]
    steering: list[str] = Field(default_factory=list)
    follow_up: list[str] = Field(default_factory=list)


class CompactionEvent(_EventShell):
    """Context compaction, so a long session does not read as a stalled one.

    Only the token estimates travel: the cut point and the kept-entry reference
    are engine bookkeeping the chat surface has no use for.
    """

    kind: Literal["compaction"]
    status: Literal["start", "done", "failed"]
    reason: Literal["manual", "threshold", "overflow"]
    tokens_before: int | None = Field(default=None, ge=0)
    tokens_after: int | None = Field(default=None, ge=0)


class InterruptEvent(_EventShell):
    """The question the turn is waiting on. Unanswered ones also stay in the
    agent-state snapshot, so a refresh or another device can still answer them."""

    kind: Literal["interrupt"]
    interrupt_id: str = Field(min_length=1)
    ui: InterruptSpec


class InterruptResolvedEvent(_EventShell):
    """How a question closed.

    ``answer`` is a picked or typed string or, for ``confirm``, a boolean -- the
    engine answers ``confirm`` with ``confirmed``, not with text. ``cancelled`` is
    the person dismissing it; ``expired`` is the engine's ``timeout_ms`` elapsing,
    which the engine resolves silently, so only the client watching its own
    deadline can report it and ``/state`` must then drop the question.
    """

    kind: Literal["interrupt_resolved"]
    interrupt_id: str = Field(min_length=1)
    answer: str | bool | None = None
    cancelled: bool = False
    expired: bool = False


SubagentPhase = Literal["start", "thinking", "tool", "answer", "done", "error"]


class SubagentEvent(_EventShell):
    """Live progress from a read-only child agent, keyed to its parent tool call.

    The child's own messages and tool results never enter the transcript or the
    parent session: this event is the whole visible trace. ``call_id`` is the
    parent ``subagent`` tool call, so the frontend updates that row instead of
    adding a second card. Only phase changes and tool starts/completions are
    emitted; token deltas stay out of the durable event log.
    """

    kind: Literal["subagent"]
    run_id: str = Field(min_length=1)
    call_id: str | None = None
    preset: str | None = None
    scope: Literal["library", "repo", "both"]
    phase: SubagentPhase
    step: int = Field(default=0, ge=0)
    tool: str = ""
    detail: str = ""
    elapsed_ms: int = Field(default=0, ge=0)
    answer_chars: int = Field(default=0, ge=0)


class TurnUsage(_ContractModel):
    """Token and timing counters for one settled turn.

    ``input_tokens``/``output_tokens`` come from the provider's usage report;
    ``context_tokens`` is the engine's estimate of what the next request will
    carry after history trimming. ``duration_ms`` is model-generation wall-clock
    time; tool execution between model requests is excluded, so
    ``output_tokens / duration`` is a generation rate.
    """

    input_tokens: int | None = Field(default=None, ge=0)
    output_tokens: int | None = Field(default=None, ge=0)
    total_tokens: int | None = Field(default=None, ge=0)
    context_tokens: int | None = Field(default=None, ge=0)
    context_window: int | None = Field(default=None, ge=0)
    duration_ms: int | None = Field(default=None, ge=0)


class SettledEvent(_EventShell):
    """The only signal that the agent will not continue on its own.

    ``turn_id`` names one chat turn and is required because the host mints it: the
    engine's own settle event carries no such id. It is deliberately not called
    ``run_id``, which in this product already means a pipeline run (queue, logs,
    artifacts).
    """

    kind: Literal["settled"]
    turn_id: str = Field(min_length=1)
    aborted: bool = False
    usage: TurnUsage | None = None


class ErrorEvent(_EventShell):
    """A failure that ends, or blocks, the turn.

    Tool-level failure is not this event: it travels on ``tool_result.ok`` with its
    ``call_id``, which is where the row already showing that call finds it. This
    kind is for the turn itself -- a provider stream that ended in error, an abort
    the engine reports outside a tool, an engine fault -- so ``code`` is the
    engine's stop reason or error class and ``call_id`` is set only when the
    failure traces to one call.
    """

    kind: Literal["error"]
    code: str = Field(min_length=1)
    message: str = Field(min_length=1)
    call_id: str | None = None


#: The discriminated payload of ``AgentEvent``. Adding a model here is the only
#: way to add a kind, so ``EVENT_KINDS`` cannot drift from it.
EventPayload = Annotated[
    DeltaEvent
    | MessageEndEvent
    | ToolCallEvent
    | ToolResultEvent
    | EvidenceRefEvent
    | NoticeEvent
    | GoalEvent
    | QueuePendingEvent
    | CompactionEvent
    | InterruptEvent
    | InterruptResolvedEvent
    | SubagentEvent
    | SettledEvent
    | ErrorEvent,
    Field(discriminator="kind"),
]


class AgentEvent(RootModel[EventPayload]):
    """One stream event: the flat envelope the plan documents.

    A root model so ``model_validate`` takes ``{"seq":…, "ts":…, "kind":…, …}``
    and ``model_dump(mode="json")`` hands the same dict back for the SSE ``data``.
    """

    @property
    def seq(self) -> int:
        return self.root.seq

    @property
    def kind(self) -> EventKind:
        return self.root.kind

    @property
    def ts(self) -> datetime:
        return self.root.ts


#: The browser compresses a screenshot before sending it; these are transport
#: bounds, not model limits. Four images keep one prompt's SSE frame and session
#: file bounded while still covering a multi-panel figure.
MAX_PROMPT_IMAGES = 4
MAX_PROMPT_IMAGE_BYTES = 6 * 1024 * 1024
_MAX_BASE64_CHARS = 8_500_000


class PromptImage(_ContractModel):
    """One image the person attached to a prompt.

    ``data_base64`` is decoded and size-checked here so an oversized or malformed
    payload never becomes a binary blob inside a turn or its durable session.
    The accepted media types are the ones the workbench can display and the
    OpenAI-compatible providers accept as ``image_url`` data.
    """

    type: Literal["image"] = "image"
    mime_type: Literal["image/png", "image/jpeg", "image/webp", "image/gif"]
    data_base64: str = Field(min_length=1, max_length=_MAX_BASE64_CHARS)

    @field_validator("data_base64")
    @classmethod
    def _valid_base64_image(cls, value: str) -> str:
        encoded = "".join(value.split())
        try:
            data = base64.b64decode(encoded, validate=True)
        except (binascii.Error, ValueError) as exc:
            msg = "image data is not valid base64"
            raise ValueError(msg) from exc
        if not data:
            msg = "image data is empty"
            raise ValueError(msg)
        if len(data) > MAX_PROMPT_IMAGE_BYTES:
            msg = f"image data exceeds {MAX_PROMPT_IMAGE_BYTES} bytes"
            raise ValueError(msg)
        return encoded


class PromptAction(_ContractModel):
    """Start a turn. ``attachments`` are library references the person already
    picked in the workbench -- never a server path. ``images`` are inline
    screenshots or drawings the browser read, bounded by the same part shape the
    transcript renders; the model receives them as image content, not as a URL."""

    type: Literal["prompt"]
    text: str = ""
    attachments: list[str] = Field(default_factory=list)
    images: list[PromptImage] = Field(
        default_factory=list, max_length=MAX_PROMPT_IMAGES
    )

    @field_validator("attachments", mode="before")
    @classmethod
    def _attachments_are_not_paths(cls, value: object) -> object:
        return _reject_locators(value)

    @model_validator(mode="after")
    def _requires_a_body(self) -> PromptAction:
        if not self.text.strip() and not self.images:
            msg = "a prompt needs text or an image"
            raise ValueError(msg)
        return self


class SteerAction(_ContractModel):
    """Change direction mid-run without interrupting the current turn."""

    type: Literal["steer"]
    text: str = Field(min_length=1)


class FollowUpAction(_ContractModel):
    """Queue a turn to run after the current one settles."""

    type: Literal["follow_up"]
    text: str = Field(min_length=1)


class InterruptResponseAction(_ContractModel):
    """Answer or dismiss one pending interrupt by id.

    ``answer`` mirrors ``InterruptResolvedEvent``: a string for ``select``,
    ``input`` and ``editor``, a boolean for ``confirm``.
    """

    type: Literal["interrupt_response"]
    interrupt_id: str = Field(min_length=1)
    answer: str | bool | None = None
    cancelled: bool = False


class AbortAction(_ContractModel):
    """Stop the running turn."""

    type: Literal["abort"]


#: What a client may send back -- the future POST body of the session routes.
SessionAction = Annotated[
    PromptAction | SteerAction | FollowUpAction | InterruptResponseAction | AbortAction,
    Field(discriminator="type"),
]


class PendingInterrupt(_ContractModel):
    """A question still open. It survives a refresh because it is a row, not a
    live connection -- but the engine process stays blocked on it meanwhile (§6)."""

    interrupt_id: str = Field(min_length=1)
    ui: InterruptSpec
    asked_at: datetime


class AgentState(_ContractModel):
    """What a client needs on connect, before it subscribes to the stream.

    The engine half (session, model, busy, queue, open questions) comes from the
    relay; the library half (review and ingest counts) comes from the backend's own
    stores, because the engine does not know them. ``seq`` survives a relay restart
    because it is restored from the persisted event log, so a cursor ahead of
    ``last_seq`` means the log was rotated or moved, not that a gap can be fetched:
    such a client must full-resync.
    """

    engine: Literal["starting", "ready", "offline", "failed"]
    session_id: str | None = None
    title: str | None = None
    model: str | None = None
    thinking_level: str | None = None
    busy: bool = False
    last_seq: int = Field(default=0, ge=0)
    pending_interrupts: list[PendingInterrupt] = Field(default_factory=list)
    goal: GoalSnapshot | None = None
    steering: list[str] = Field(default_factory=list)
    follow_up: list[str] = Field(default_factory=list)
    review_pending: int | None = None
    queue_active: int | None = None
    queue_backlog: int | None = None


#: Read back off the payload models so the frontend and the plan copy this list
#: instead of retyping it.
EVENT_KINDS: tuple[str, ...] = tuple(
    get_args(member.model_fields["kind"].annotation)[0]
    for member in get_args(get_args(EventPayload)[0])
)


def to_sse(event: AgentEvent) -> tuple[str, str, str]:
    """Map one event onto its SSE ``(id, event, data)`` fields.

    ``id`` is the sequence number reconnect replays from, ``event`` is the kind so
    a consumer may subscribe per kind, ``data`` is the flat JSON envelope.
    """
    body = event.model_dump(mode="json")
    return str(event.seq), event.kind, json.dumps(body, ensure_ascii=False)


__all__ = [
    "CONTRACT_VERSION",
    "EVENT_KINDS",
    "AbortAction",
    "AgentEvent",
    "AgentState",
    "CompactionEvent",
    "DeltaChannel",
    "DeltaEvent",
    "ErrorEvent",
    "EventKind",
    "EventPayload",
    "EvidenceRefEvent",
    "EvidenceRefPart",
    "FollowUpAction",
    "GoalEvent",
    "GoalRequirement",
    "GoalSnapshot",
    "ImagePart",
    "InterruptEvent",
    "InterruptMethod",
    "InterruptResolvedEvent",
    "InterruptResponseAction",
    "InterruptSpec",
    "MessageEndEvent",
    "MessagePart",
    "MessageRole",
    "NoticeEvent",
    "NoticeLevel",
    "PendingInterrupt",
    "PromptAction",
    "PromptImage",
    "QueuePendingEvent",
    "RequirementStatus",
    "SessionAction",
    "SettledEvent",
    "SteerAction",
    "SubagentEvent",
    "SubagentPhase",
    "TextPart",
    "ThinkingPart",
    "ToolCallEvent",
    "ToolCallPart",
    "ToolResultEvent",
    "ToolResultPart",
    "TurnUsage",
    "to_sse",
]
