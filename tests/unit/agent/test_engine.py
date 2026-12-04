"""The PydanticAI turn loop drives our toolbox and persists the session.

Associated function: ``AgentEngine.run_turn``. The regression is a loop that
loses the tool result, does not emit the web updates, or fails to save the
framework's message history for a resume.
"""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

from pydantic_ai.messages import (
    CompactionPart,
    ModelRequest,
    ModelResponse,
    TextPart,
    UserPromptPart,
)
from pydantic_ai.models.test import TestModel

from mbforge.foundation.llm import ProviderSettings
from mbforge.service.agent import AgentEngine, ConversationStore
from mbforge.service.agent.runtime import create_agent
from mbforge.service.agent.tools.base import Toolbox, ToolDefinition, ToolOutcome
from mbforge.service.agent.updates import (
    Compaction,
    MessageCompleted,
    TextDelta,
    ToolCallCompleted,
    ToolCallStarted,
    TurnSettled,
)


def _settings() -> ProviderSettings:
    return ProviderSettings(
        provider="test",
        model="fake",
        base_url="https://example.invalid/v1",
        api_key="",
    )


async def test_turn_runs_a_tool_then_answers_and_saves_history(scratch: Path) -> None:
    calls: list[dict[str, Any]] = []

    async def echo(arguments: dict[str, Any]) -> ToolOutcome:
        calls.append(arguments)
        return ToolOutcome(text="echo:" + str(arguments.get("value")))

    box = Toolbox()
    box.register(
        ToolDefinition(
            name="echo",
            description="Echo a value.",
            parameters={
                "type": "object",
                "properties": {"value": {"type": "string"}},
                "required": ["value"],
                "additionalProperties": False,
            },
        ),
        echo,
    )
    model = TestModel(call_tools=["echo"], custom_output_text="finished")
    agent, runner = create_agent(_settings(), box, "You are a test agent.", model=model)
    store = ConversationStore(scratch / "conversation.json")
    session = store.load_or_create(
        title="New conversation", model="fake", provider="test"
    )
    engine = AgentEngine(
        agent=agent,
        runner=runner,
        session=session,
        store=store,
        workspace=scratch,
    )
    updates: list[Any] = []

    async def emit(update: Any) -> None:
        updates.append(update)

    outcome = await engine.run_turn("please echo", emit)

    assert outcome.aborted is False
    assert outcome.failed is False
    assert calls == [{"value": "a"}]
    kinds = [type(update) for update in updates]
    assert kinds.index(ToolCallStarted) < kinds.index(ToolCallCompleted)
    streamed = "".join(
        update.text for update in updates if isinstance(update, TextDelta)
    )
    assert streamed == "finished"
    assert isinstance(updates[-1], TurnSettled)
    assert any(
        isinstance(update, MessageCompleted) and update.role == "assistant"
        for update in updates
    )
    assert session.history
    reloaded = store.load()
    assert len(reloaded.history) == len(session.history)
    assert store.path.is_file()


async def test_steer_is_enqueued_into_the_running_turn(scratch: Path) -> None:
    """A queued direction reaches the model as a later user message."""
    model = TestModel(call_tools=[], custom_output_text="done")
    agent, runner = create_agent(
        _settings(), Toolbox(), "You are a test agent.", model=model
    )
    store = ConversationStore(scratch / "conversation.json")
    session = store.load_or_create(
        title="New conversation", model="fake", provider="test"
    )
    engine = AgentEngine(
        agent=agent,
        runner=runner,
        session=session,
        store=store,
        workspace=scratch,
    )
    updates: list[Any] = []

    async def emit(update: Any) -> None:
        updates.append(update)

    engine.steer("change direction")
    await engine.run_turn("hello", emit)

    users = [
        part.text
        for update in updates
        if isinstance(update, MessageCompleted) and update.role == "user"
        for part in update.parts
        if hasattr(part, "text")
    ]
    assert users == ["hello", "change direction"]
    assert len(session.history) == 4


async def test_aborted_turn_keeps_the_last_model_request_usage(scratch: Path) -> None:
    """A cancelled turn still reports the completed request's usage.

    The browser draws context/TPS from ``TurnSettled.usage``; an abort used to
    settle with ``usage=None`` even after a model request had reported tokens,
    which turned both rows into dashes. The last completed request is now
    captured before cancellation, so the panel keeps its numbers.
    """
    started = asyncio.Event()
    release = asyncio.Event()

    async def slow(arguments: dict[str, Any]) -> ToolOutcome:
        started.set()
        await release.wait()
        return ToolOutcome(text="done")

    box = Toolbox()
    box.register(
        ToolDefinition(
            name="slow",
            description="Wait until released.",
            parameters={
                "type": "object",
                "properties": {},
                "additionalProperties": False,
            },
        ),
        slow,
    )
    model = TestModel(call_tools=["slow"], custom_output_text="finished")
    agent, runner = create_agent(_settings(), box, "You are a test agent.", model=model)
    store = ConversationStore(scratch / "conversation.json")
    session = store.load_or_create(title="Abort", model="fake", provider="test")
    engine = AgentEngine(
        agent=agent,
        runner=runner,
        session=session,
        store=store,
        workspace=scratch,
    )
    updates: list[Any] = []

    async def emit(update: Any) -> None:
        updates.append(update)

    task = asyncio.create_task(engine.run_turn("call the slow tool", emit))
    await asyncio.wait_for(started.wait(), timeout=5)
    engine.abort()
    release.set()
    outcome = await asyncio.wait_for(task, timeout=5)

    assert outcome.aborted is True
    settled = updates[-1]
    assert isinstance(settled, TurnSettled)
    assert settled.aborted is True
    assert settled.usage is not None
    assert settled.usage.duration_ms is not None
    assert settled.usage.context_tokens is not None


def _history_turn(index: int) -> list[Any]:
    return [
        ModelRequest(parts=[UserPromptPart(content=f"question {index} " + "x" * 320)]),
        ModelResponse(parts=[TextPart(content=f"answer {index} " + "y" * 480)]),
    ]


async def test_threshold_compaction_summarizes_old_turns_and_keeps_recent_tail(
    scratch: Path,
) -> None:
    """Over-high-watermark history becomes one summary plus the recent tail.

    The browser log is unbounded, but the provider window is not: the request
    must send a compacted history, and that exact history must persist for the
    next resume.
    """
    model = TestModel(call_tools=[], custom_output_text="done")
    agent, runner = create_agent(
        _settings(), Toolbox(), "You are a test agent.", model=model
    )
    store = ConversationStore(scratch / "conversation.json")
    session = store.load_or_create(title="Compact", model="fake", provider="test")
    session.history = [
        message for index in range(8) for message in _history_turn(index)
    ]
    store.save(session)
    seen: list[str] = []

    async def summarize(digest: str) -> str:
        seen.append(digest)
        return "SUMMARY: the user kept asking about the same document."

    engine = AgentEngine(
        agent=agent,
        runner=runner,
        session=session,
        store=store,
        workspace=scratch,
        context_budget=1_200,
        summarizer=summarize,
    )
    updates: list[Any] = []

    async def emit(update: Any) -> None:
        updates.append(update)

    outcome = await engine.run_turn("next question", emit)

    assert outcome.failed is False
    assert seen
    summaries = [
        part
        for message in session.history
        if isinstance(message, ModelRequest)
        for part in message.parts
        if isinstance(part, CompactionPart)
    ]
    assert summaries and "same document" in summaries[0].content
    users = [
        part.content
        for message in session.history
        if isinstance(message, ModelRequest)
        for part in message.parts
        if isinstance(part, UserPromptPart)
    ]
    assert any(str(text).startswith("question 7") for text in users)
    assert not any(str(text).startswith("question 0") for text in users)
    events = [update for update in updates if isinstance(update, Compaction)]
    assert [event.status for event in events] == ["start", "done"]
    assert len(store.load().history) == len(session.history)


async def test_failed_summary_falls_back_to_budget_trimming(scratch: Path) -> None:
    """A provider failure in the summary call must not fail the turn."""
    model = TestModel(call_tools=[], custom_output_text="done")
    agent, runner = create_agent(
        _settings(), Toolbox(), "You are a test agent.", model=model
    )
    store = ConversationStore(scratch / "conversation.json")
    session = store.load_or_create(title="Compact", model="fake", provider="test")
    session.history = [
        message for index in range(8) for message in _history_turn(index)
    ]

    async def summarize(_: str) -> str:
        raise RuntimeError("summary provider unavailable")

    engine = AgentEngine(
        agent=agent,
        runner=runner,
        session=session,
        store=store,
        workspace=scratch,
        context_budget=1_200,
        summarizer=summarize,
    )
    updates: list[Any] = []

    async def emit(update: Any) -> None:
        updates.append(update)

    outcome = await engine.run_turn("next question", emit)

    assert outcome.failed is False
    summaries = [
        part
        for message in session.history
        if isinstance(message, ModelRequest)
        for part in message.parts
        if isinstance(part, CompactionPart)
    ]
    assert summaries == []
    users = [
        part.content
        for message in session.history
        if isinstance(message, ModelRequest)
        for part in message.parts
        if isinstance(part, UserPromptPart)
    ]
    assert any(str(text).startswith("question 7") for text in users)
    assert len(session.history) < 1 + 16
