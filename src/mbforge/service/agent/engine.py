"""The web agent's turn loop, backed by PydanticAI.

PydanticAI owns provider streaming, tool dispatch, retries, steering and
cancellation. This module translates its event stream into the workbench's
engine-neutral updates; the web host turns those into ``contracts.agent``
events. Keeping the translation here means the browser contract never depends on
a framework type.
"""

from __future__ import annotations

import base64
import time
from collections.abc import AsyncIterable, Awaitable, Callable, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from pydantic_ai import (
    Agent,
    AgentRunError,
    BinaryContent,
    ModelHTTPError,
    RunCancelled,
    RunContext,
    UsageLimitExceeded,
    UsageLimits,
)
from pydantic_ai.messages import (
    AgentStreamEvent,
    EnqueuedMessagesEvent,
    FunctionToolCallEvent,
    FunctionToolResultEvent,
    ModelRequest,
    PartDeltaEvent,
    PartEndEvent,
    PartStartEvent,
    TextPartDelta,
    ThinkingPartDelta,
    UserPromptPart,
)
from pydantic_ai.messages import (
    TextPart as ModelTextPart,
)
from pydantic_ai.messages import (
    ThinkingPart as ModelThinkingPart,
)
from pydantic_ai.messages import (
    ToolCallPart as ModelToolCallPart,
)

from mbforge.foundation.logger import get_logger

from .context import (
    ContextResult,
    SummaryPlan,
    build_summary_history,
    estimate_tokens,
    high_watermark,
    plan_summary,
    render_for_summary,
    target_budget,
    trim_history,
)
from .runtime import ToolRunner
from .session import ConversationStore, Session
from .updates import (
    AgentUpdate,
    Compaction,
    ImagePart,
    MessageCompleted,
    TextDelta,
    TextPart,
    ThinkingPart,
    ToolCallCompleted,
    ToolCallPart,
    ToolCallStarted,
    TurnFailed,
    TurnSettled,
    TurnUsage,
)

UpdateSink = Callable[[AgentUpdate], Awaitable[None]]

MAX_STEPS = 48
MAX_SUMMARY_CHARS = 12_000

logger = get_logger(__name__)


def _fit_summary(summary: str, max_chars: int = MAX_SUMMARY_CHARS) -> str:
    if len(summary) <= max_chars:
        return summary
    return summary[:max_chars].rstrip() + "\n… summary truncated"


def _summary_char_limit(plan: SummaryPlan, target_tokens: int) -> int:
    """Leave the summary the part of the target budget the tail does not use."""
    tail_tokens = estimate_tokens([*plan.system, *plan.tail]) + 8
    remaining = max(256, target_tokens - tail_tokens)
    return max(800, min(MAX_SUMMARY_CHARS, remaining))


SUMMARY_INSTRUCTIONS = """You compact a scientific-research conversation for an MBForge workbench.

Write a dense plain-text summary that preserves everything a later turn may rely on:
- the user's goals, constraints, preferences and corrections;
- decisions and rejected approaches, with the reason they were rejected;
- document names/ids, patent numbers, page numbers, evidence ids, molecule names/SMILES,
  measurements and values;
- open questions and the next steps that were agreed.

Do not invent facts and do not use headings or commentary about summarizing. Use the
conversation's language. Target at most 2,000 words."""


@dataclass
class TurnOutcome:
    turn_id: str
    aborted: bool = False
    failed: bool = False
    text: str = ""


@dataclass
class AgentEngine:
    agent: Agent[Any, str]
    runner: ToolRunner
    session: Session
    store: ConversationStore
    workspace: Path
    context_window: int = 128_000
    max_tokens: int | None = None
    context_budget: int | None = None
    summarizer: Callable[[str], Awaitable[str]] | None = None
    _run_ctx: RunContext | None = field(default=None, init=False)
    _pending_steer: list[str] = field(default_factory=list, init=False)
    _steering_display: list[str] = field(default_factory=list, init=False)
    _follow_up: list[str] = field(default_factory=list, init=False)
    _force_compact: bool = field(default=False, init=False)
    _message_index: int = field(default=0, init=False)
    _turn_index: int = field(default=0, init=False)
    _abort_requested: bool = field(default=False, init=False)
    _emitted_calls: set[str] = field(default_factory=set, init=False)
    _model_seconds: float = field(default=0.0, init=False)
    _last_usage: Any | None = field(default=None, init=False)
    _step_model_event: bool = field(default=False, init=False)
    _step_tool_result: bool = field(default=False, init=False)

    def __post_init__(self) -> None:
        self.workspace = self.workspace.resolve()

    @property
    def session_id(self) -> str:
        return self.session.session_id

    @property
    def title(self) -> str:
        return self.session.title

    # ------------------------------------------------------------------
    # controls
    # ------------------------------------------------------------------

    def abort(self) -> None:
        self._abort_requested = True
        if self._run_ctx is not None:
            self._run_ctx.cancel()

    def steer(self, text: str) -> None:
        value = text.strip()
        if not value:
            return
        self._steering_display.append(value)
        if self._run_ctx is not None:
            self._run_ctx.enqueue(value)
        else:
            self._pending_steer.append(value)

    def follow_up(self, text: str) -> None:
        value = text.strip()
        if value:
            self._follow_up.append(value)

    def pending_steering(self) -> list[str]:
        return list(self._steering_display)

    def pending_follow_up(self) -> list[str]:
        return list(self._follow_up)

    def take_follow_up(self) -> str | None:
        return self._follow_up.pop(0) if self._follow_up else None

    def request_compaction(self) -> None:
        self._force_compact = True

    # ------------------------------------------------------------------
    # turn
    # ------------------------------------------------------------------

    async def run_turn(
        self,
        text: str,
        emit: UpdateSink,
        images: Sequence[ImagePart] = (),
    ) -> TurnOutcome:
        self.runner.reset()
        self._run_ctx = None
        self._abort_requested = False
        self._emitted_calls.clear()
        self._model_seconds = 0.0
        self._last_usage = None
        self._turn_index += 1
        turn_id = f"turn-{self._turn_index}"
        outcome = TurnOutcome(turn_id=turn_id)
        context = await self._prepare_context()
        await self._emit_compaction(context, emit)
        await self._append_user(text, emit, images)
        prompt = _user_prompt(text, images)
        try:
            result = await self.agent.run(
                prompt,
                message_history=context.messages,
                usage_limits=UsageLimits(request_limit=MAX_STEPS),
                event_stream_handler=self._handler(emit),
            )
        except RunCancelled:
            outcome.aborted = True
            await emit(
                TurnSettled(
                    turn_id=turn_id,
                    aborted=True,
                    usage=self._turn_usage(self._context()),
                )
            )
            return outcome
        except UsageLimitExceeded as exc:
            outcome.failed = True
            await emit(TurnFailed(code="step_limit", message=str(exc)))
            await emit(
                TurnSettled(turn_id=turn_id, usage=self._turn_usage(self._context()))
            )
            return outcome
        except ModelHTTPError as exc:
            outcome.failed = True
            await emit(
                TurnFailed(
                    code="provider_error",
                    message=f"chat provider returned HTTP {exc.status_code}",
                )
            )
            await emit(
                TurnSettled(turn_id=turn_id, usage=self._turn_usage(self._context()))
            )
            return outcome
        except AgentRunError as exc:
            outcome.failed = True
            await emit(
                TurnFailed(code="agent_error", message=str(exc) or type(exc).__name__)
            )
            await emit(
                TurnSettled(turn_id=turn_id, usage=self._turn_usage(self._context()))
            )
            return outcome
        except Exception as exc:  # noqa: BLE001 - one failed turn must not kill the session
            outcome.failed = True
            await emit(
                TurnFailed(
                    code=type(exc).__name__,
                    message=str(exc) or type(exc).__name__,
                )
            )
            await emit(
                TurnSettled(turn_id=turn_id, usage=self._turn_usage(self._context()))
            )
            return outcome
        finally:
            self._run_ctx = None
            self._pending_steer.clear()
            self._steering_display.clear()

        self.session.history = [*self.session.history, *result.new_messages()]
        # Persist the exact history the request used plus this turn's messages.
        # If the answer pushed the estimate over the watermark, the next turn's
        # ``_prepare_context`` summarizes it before the provider call; trimming
        # here would drop turns without a summary.
        final_context = ContextResult(
            messages=list(self.session.history),
            tokens_before=estimate_tokens(self.session.history),
            tokens_after=estimate_tokens(self.session.history),
            compacted=False,
        )
        self.store.save(self.session)
        outcome.text = result.output or ""
        usage = result.usage
        await emit(
            TurnSettled(
                turn_id=turn_id,
                usage=self._turn_usage(final_context, usage),
            )
        )
        return outcome

    def _context(self) -> ContextResult:
        reserve = min(self.max_tokens or 8_192, self.context_window // 2)
        budget = self.context_budget or max(4_096, self.context_window - reserve)
        return trim_history(
            self.session.history,
            budget_tokens=budget,
            force=self._force_compact,
        )

    async def _prepare_context(self) -> ContextResult:
        """Summarize old turns when the history crosses the high watermark.

        The summary is best-effort: a provider failure falls back to the
        deterministic, budget-aware tail so the turn can still run.
        """
        reserve = min(self.max_tokens or 8_192, self.context_window // 2)
        budget = self.context_budget or max(4_096, self.context_window - reserve)
        before = estimate_tokens(self.session.history)
        if not self._force_compact and before <= high_watermark(budget):
            return ContextResult(
                messages=list(self.session.history),
                tokens_before=before,
                tokens_after=before,
                compacted=False,
            )

        target = target_budget(budget)
        plan = plan_summary(self.session.history, target_tokens=target)
        summary = ""
        if plan.has_older:
            digest = render_for_summary(plan.older)
            try:
                summary = (await self._summarize(digest)).strip()
            except Exception:
                logger.exception("context summarization failed")

        if summary:
            summary = _fit_summary(summary, _summary_char_limit(plan, target))
            self.session.history = build_summary_history(plan, summary)
            # A CJK summary can cost one token per character; fit the built
            # history rather than assuming the character cap was enough.
            if estimate_tokens(self.session.history) > target:
                overflow = estimate_tokens(self.session.history) - target
                summary = _fit_summary(summary, max(400, len(summary) - overflow * 4))
                self.session.history = build_summary_history(plan, summary)
        else:
            fallback = trim_history(
                self.session.history, budget_tokens=target, force=True
            )
            self.session.history = fallback.messages
        return ContextResult(
            messages=list(self.session.history),
            tokens_before=before,
            tokens_after=estimate_tokens(self.session.history),
            compacted=True,
        )

    async def _summarize(self, digest: str) -> str:
        if self.summarizer is not None:
            return await self.summarizer(digest)
        summarizer = Agent(
            model=self.agent.model,
            output_type=str,
            system_prompt=SUMMARY_INSTRUCTIONS,
        )
        result = await summarizer.run(digest)
        return result.output or ""

    def _turn_usage(
        self, context: ContextResult, reported: Any | None = None
    ) -> TurnUsage | None:
        """Snapshot the turn's usage, including aborted/failed turns.

        A completed ``agent.run`` reports authoritative ``RunUsage``; a turn
        that ended in ``RunCancelled`` or an error still keeps the last
        completed model request's usage (captured by the stream handler), so the
        UI can show context and TPS instead of an empty dash.
        """
        usage = reported if reported is not None else self._last_usage
        duration_ms = (
            max(1, int(self._model_seconds * 1000)) if self._model_seconds > 0 else None
        )
        if usage is None and duration_ms is None:
            return None
        return TurnUsage(
            input_tokens=getattr(usage, "input_tokens", None),
            output_tokens=getattr(usage, "output_tokens", None),
            total_tokens=getattr(usage, "total_tokens", None),
            context_tokens=context.tokens_after,
            context_window=self.context_window,
            # Tool execution happens between model requests and is not
            # generation time; `_model_seconds` accumulates only model spans.
            duration_ms=duration_ms,
        )

    async def _emit_compaction(self, context: ContextResult, emit: UpdateSink) -> None:
        if not context.compacted:
            return
        reason = "manual" if self._force_compact else "threshold"
        await emit(
            Compaction(
                status="start",
                reason=reason,
                tokens_before=context.tokens_before,
            )
        )
        await emit(
            Compaction(
                status="done",
                reason=reason,
                tokens_after=context.tokens_after,
            )
        )
        self._force_compact = False

    async def _append_user(
        self,
        text: str,
        emit: UpdateSink,
        images: Sequence[ImagePart] = (),
    ) -> None:
        parts: list[Any] = []
        if text.strip():
            parts.append(TextPart(text))
        parts.extend(
            ImagePart(mime_type=image.mime_type, data_base64=image.data_base64)
            for image in images
        )
        await emit(MessageCompleted(self._next_message_id(), "user", tuple(parts)))
        if (
            self.session.title in ("", "New session", "New conversation")
            and text.strip()
        ):
            self.session.title = text.strip().splitlines()[0][:60]

    def _handler(
        self, emit: UpdateSink
    ) -> Callable[[RunContext, AsyncIterable[AgentStreamEvent]], Awaitable[None]]:
        async def handler(
            ctx: RunContext, events: AsyncIterable[AgentStreamEvent]
        ) -> None:
            self._run_ctx = ctx
            if self._abort_requested:
                ctx.cancel()
            while self._pending_steer:
                ctx.enqueue(self._pending_steer.pop(0))
            started = time.perf_counter()
            self._step_model_event = False
            self._step_tool_result = False
            try:
                await self._stream_step(ctx, events, emit)
            finally:
                # Keep the last completed request's usage for a turn that is
                # cancelled or fails after it; the settle event still reports it.
                self._last_usage = getattr(ctx, "usage", None)
            # PydanticAI invokes this handler for model-request nodes and for
            # tool-execution nodes. Only the former is generation time; a tool
            # result marks the latter so it never inflates TPS.
            if self._step_model_event and not self._step_tool_result:
                self._model_seconds += time.perf_counter() - started

        return handler

    async def _stream_step(  # noqa: C901 - one branch per framework event kind
        self,
        ctx: RunContext,
        events: AsyncIterable[AgentStreamEvent],
        emit: UpdateSink,
    ) -> None:
        _ = ctx
        message_id = self._next_message_id()
        text = ""
        thinking = ""
        calls: dict[str, ToolCallPart] = {}
        async for event in events:
            if isinstance(event, (PartStartEvent, PartEndEvent)):
                self._step_model_event = True
                part = event.part
                if isinstance(part, ModelTextPart):
                    text = part.content or text
                elif isinstance(part, ModelThinkingPart):
                    thinking = part.content or thinking
                elif isinstance(part, ModelToolCallPart):
                    calls[part.tool_call_id] = _tool_part(part)
            elif isinstance(event, PartDeltaEvent):
                self._step_model_event = True
                delta = event.delta
                if isinstance(delta, TextPartDelta) and delta.content_delta:
                    text += delta.content_delta
                    await emit(TextDelta(message_id, "text", delta.content_delta))
                elif isinstance(delta, ThinkingPartDelta) and delta.content_delta:
                    thinking += delta.content_delta
                    await emit(TextDelta(message_id, "thinking", delta.content_delta))
            elif isinstance(event, FunctionToolCallEvent):
                self._step_model_event = True
                part = event.part
                calls[part.tool_call_id] = _tool_part(part)
                await emit(
                    ToolCallStarted(
                        part.tool_call_id,
                        part.tool_name,
                        dict(part.args) if isinstance(part.args, dict) else {},
                    )
                )
            elif isinstance(event, FunctionToolResultEvent):
                self._step_tool_result = True
                part = event.part
                metadata = part.metadata if isinstance(part.metadata, dict) else {}
                await emit(
                    ToolCallCompleted(
                        call_id=part.tool_call_id,
                        tool=part.tool_name,
                        ok=bool(metadata.get("ok", True)),
                        payload=metadata.get("payload"),
                        truncated=bool(metadata.get("truncated", False)),
                        duration_ms=int(metadata.get("duration_ms") or 0),
                        error=metadata.get("error"),
                    )
                )
                images = metadata.get("images")
                if isinstance(images, list) and images:
                    image_parts = tuple(
                        ImagePart(
                            mime_type=str(image.get("mime_type") or "image/png"),
                            data_base64=str(image.get("data_base64") or ""),
                        )
                        for image in images
                        if isinstance(image, dict) and image.get("data_base64")
                    )
                    if image_parts:
                        await emit(
                            MessageCompleted(
                                self._next_message_id(), "tool", image_parts
                            )
                        )
            elif isinstance(event, EnqueuedMessagesEvent):
                await self._emit_enqueued(event, emit)
        parts: list[Any] = []
        if thinking:
            parts.append(ThinkingPart(thinking))
        if text:
            parts.append(TextPart(text))
        for call_id, call in calls.items():
            if call_id in self._emitted_calls:
                continue
            self._emitted_calls.add(call_id)
            parts.append(call)
        if parts:
            await emit(MessageCompleted(message_id, "assistant", tuple(parts)))

    async def _emit_enqueued(
        self, event: EnqueuedMessagesEvent, emit: UpdateSink
    ) -> None:
        for message in event.messages:
            if not isinstance(message, ModelRequest):
                continue
            for part in message.parts:
                if isinstance(part, UserPromptPart):
                    text = (
                        part.content
                        if isinstance(part.content, str)
                        else str(part.content)
                    )
                    if text in self._steering_display:
                        self._steering_display.remove(text)
                    await emit(
                        MessageCompleted(
                            self._next_message_id(), "user", (TextPart(text),)
                        )
                    )

    def _next_message_id(self) -> str:
        self._message_index += 1
        return f"m-{self._message_index}"


def _user_prompt(text: str, images: Sequence[ImagePart]) -> str | list[Any]:
    """A bare string for text-only turns; content parts when images are attached."""
    if not images:
        return text
    content: list[Any] = []
    if text.strip():
        content.append(text)
    content.extend(
        BinaryContent(
            data=base64.b64decode(image.data_base64, validate=True),
            media_type=image.mime_type,
        )
        for image in images
    )
    return content


def _tool_part(part: ModelToolCallPart) -> ToolCallPart:
    return ToolCallPart(
        call_id=part.tool_call_id,
        tool=part.tool_name,
        arguments=dict(part.args) if isinstance(part.args, dict) else {},
    )


__all__ = ["AgentEngine", "TurnOutcome", "UpdateSink"]
