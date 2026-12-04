"""The in-process host speaks the web contract.

Associated function: ``PythonAgentSession.send``/``start``. The regression is a
backend that mounts ``/api/v1/agent`` but never turns a prompt into the typed
event sequence the workbench transcript consumes.
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any

from fastapi import FastAPI
from fastapi.testclient import TestClient
from pydantic_ai import Agent
from pydantic_ai.messages import BinaryContent, ModelRequest, UserPromptPart
from pydantic_ai.models.function import FunctionModel
from pydantic_ai.models.test import TestModel

from mbforge.api.http import agent as agent_api
from mbforge.contracts.agent import PromptAction, PromptImage
from mbforge.foundation.llm import ProviderSettings
from mbforge.server.agent_host.event_hub import EventHub
from mbforge.server.agent_host.python_agent import PythonAgentSession
from mbforge.server.app import create_app
from mbforge.service.agent import AgentEngine, ConversationStore
from mbforge.service.agent.runtime import ToolRunner
from mbforge.service.agent.tools.base import Toolbox
from mbforge.service.agent.updates import TurnSettled

EVIDENCE_ID = "a" * 32


def _settings() -> ProviderSettings:
    return ProviderSettings(
        provider="test",
        model="fake",
        base_url="https://example.invalid/v1",
        api_key="",
    )


async def _collect_until_settled(
    session: PythonAgentSession,
    hub: EventHub,
    action: PromptAction | None = None,
) -> list[Any]:
    stream = hub.subscribe()
    try:
        await session.send(action or PromptAction(type="prompt", text="hello"))
        events: list[Any] = []
        while True:
            event = await asyncio.wait_for(stream.__anext__(), timeout=5)
            events.append(event)
            if event.kind == "settled":
                return events
    finally:
        await stream.aclose()


async def test_prompt_reaches_the_browser_as_contract_events(
    scratch: Path,
) -> None:
    hub = EventHub()
    session = PythonAgentSession(
        hub,
        library_root=scratch,
        backend_url="http://127.0.0.1:1",
        workspace=scratch,
        event_log=scratch / "agent" / "events.jsonl",
        settings=_settings(),
        model=TestModel(
            call_tools=[], custom_output_text="hello from the python agent"
        ),
    )
    await session.start()
    try:
        assert session.running
        events = await _collect_until_settled(session, hub)
    finally:
        await session.stop()

    kinds = [event.kind for event in events]
    assert kinds[0] == "message_end"
    assert events[0].root.role == "user"
    assert "delta" in kinds
    assert kinds[-1] == "settled"
    assistant = [
        event
        for event in events
        if event.kind == "message_end" and event.root.role == "assistant"
    ]
    assert assistant[0].root.parts[0].text == "hello from the python agent"
    settled = events[-1]
    assert settled.kind == "settled"
    assert settled.root.usage is not None
    assert settled.root.usage.context_tokens is not None
    assert settled.root.usage.context_tokens > 0
    assert settled.root.usage.context_window == 128_000
    assert settled.root.usage.duration_ms is not None
    assert settled.root.usage.duration_ms >= 1
    assert (scratch / "agent" / "events.jsonl").is_file()
    assert (scratch / "agent" / "conversation.json").is_file()
    assert not (scratch / "agent" / "sessions").exists()
    saved = json.loads(
        (scratch / "agent" / "conversation.json").read_text(encoding="utf-8")
    )
    assert saved["title"] == "hello"
    assert session.snapshot()["last_seq"] >= events[-1].seq


async def test_prompt_image_reaches_the_transcript_and_the_session(
    scratch: Path,
) -> None:
    """An attached screenshot is one turn's content, not a library reference.

    The browser sends inline base64; the host must echo it as a user image part
    and persist it in the PydanticAI history so resuming the session can send the
    same image to the model again.
    """
    png = (
        "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8"
        "/x8AAusB9Wl2n2kAAAAASUVORK5CYII="
    )
    seen: list[object] = []

    async def stream(messages: list[object], _info: object):
        for message in messages:
            if not isinstance(message, ModelRequest):
                continue
            for part in message.parts:
                if isinstance(part, UserPromptPart):
                    seen.append(part.content)
        yield "image seen"

    hub = EventHub()
    session = PythonAgentSession(
        hub,
        library_root=scratch,
        backend_url="http://127.0.0.1:1",
        workspace=scratch,
        event_log=scratch / "agent" / "events.jsonl",
        settings=_settings(),
        model=FunctionModel(stream_function=stream),
    )
    await session.start()
    try:
        events = await _collect_until_settled(
            session,
            hub,
            PromptAction(
                type="prompt",
                text="describe",
                images=[
                    PromptImage(type="image", mime_type="image/png", data_base64=png)
                ],
            ),
        )
    finally:
        await session.stop()

    assert any(
        isinstance(content, list)
        and "describe" in content
        and any(isinstance(item, BinaryContent) for item in content)
        for content in seen
    )

    user = next(
        event
        for event in events
        if event.kind == "message_end" and event.root.role == "user"
    )
    assert [part.type for part in user.root.parts] == ["text", "image"]
    assert user.root.parts[1].data_base64 == png

    saved = scratch / "agent" / "conversation.json"
    history = json.loads(saved.read_text(encoding="utf-8"))["history"]
    # PydanticAI stores BinaryContent with URL-safe base64; the bytes are the same.
    stored = png.replace("+", "-").replace("/", "_")
    assert stored in json.dumps(history)

    resumed = ConversationStore(saved).load()
    replayed = [
        item
        for message in resumed.history
        if isinstance(message, ModelRequest)
        for part in message.parts
        if isinstance(part, UserPromptPart) and isinstance(part.content, list)
        for item in part.content
        if isinstance(item, BinaryContent)
    ]
    assert replayed and replayed[0].data.startswith(b"\x89PNG\r\n\x1a\n")


async def test_tps_timing_excludes_tool_execution(scratch: Path) -> None:
    """The settle's duration is model time, not wall-clock turn time."""
    import time

    async def slow() -> str:
        await asyncio.sleep(0.5)
        return "slept"

    agent = Agent(
        model=TestModel(call_tools=["slow"]),
        tools=[slow],
        output_type=str,
    )
    store = ConversationStore(scratch / "agent" / "conversation.json")
    session = store.load_or_create(title="timing", model="test", provider="test")
    engine = AgentEngine(
        agent=agent,
        runner=ToolRunner(Toolbox()),
        session=session,
        store=store,
        workspace=scratch,
    )
    updates: list[Any] = []

    async def emit(update: Any) -> None:
        updates.append(update)

    started = time.monotonic()
    await engine.run_turn("call the slow tool", emit)
    total_ms = int((time.monotonic() - started) * 1000)
    settled = next(update for update in updates if isinstance(update, TurnSettled))
    assert settled.usage is not None
    assert settled.usage.duration_ms is not None
    assert total_ms - settled.usage.duration_ms >= 300


def test_prompt_http_accepts_inline_images() -> None:
    """The POST body accepts `images`; an old server without the field answered 422."""
    png = "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAusB9Wl2n2kAAAAASUVORK5CYII="

    class FakeSession:
        running = True
        engine = "ready"

        def __init__(self) -> None:
            self.action: PromptAction | None = None

        async def send(self, action: PromptAction) -> None:
            self.action = action

        def snapshot(self) -> dict[str, str]:
            return {"engine": "ready"}

    session = FakeSession()
    app = FastAPI()
    app.include_router(agent_api.router, prefix="/api/v1/agent")
    app.state.agent_session = session

    response = TestClient(app).post(
        "/api/v1/agent/prompt",
        json={
            "type": "prompt",
            "text": "look at this",
            "images": [{"type": "image", "mime_type": "image/png", "data_base64": png}],
        },
    )

    assert response.status_code == 200
    assert session.action is not None
    assert session.action.images[0].data_base64 == png


def test_create_app_mounts_a_startable_python_agent(
    monkeypatch, patch_config_root, scratch: Path
) -> None:
    """The composition root wires the in-process session, not a child process."""
    monkeypatch.setenv("MBFORGE_LLM_BASE_URL", "http://127.0.0.1:9/v1")
    monkeypatch.setenv("MBFORGE_LLM_MODEL", "fake")
    patch_config_root(scratch)
    app = create_app(serve_frontend=False)
    session = app.state.agent_session
    assert isinstance(session, PythonAgentSession)
    asyncio.run(session.start())
    try:
        state = session.snapshot()
        assert state["engine"] == "ready"
        assert state["model"] == "fake"
        assert state["session_id"]
        assert state["busy"] is False
    finally:
        asyncio.run(session.stop())


async def test_markdown_markers_become_workbench_routes(scratch: Path) -> None:
    """The host owns the browser route for the model's opaque markers."""
    model = TestModel(
        call_tools=[],
        custom_output_text=(
            "see [[ev:e1]] and [[ui:review]] and [[ui:doc:31fc2846:3]] and [[ui:nope]]"
        ),
    )
    hub = EventHub()
    session = PythonAgentSession(
        hub,
        library_root=scratch,
        backend_url="http://127.0.0.1:1",
        workspace=scratch,
        event_log=scratch / "agent" / "events.jsonl",
        settings=_settings(),
        model=model,
    )
    await session.start()
    assert session._toolset is not None
    session._toolset.evidence.remember(EVIDENCE_ID, "31fc2846", 4)
    try:
        events = await _collect_until_settled(session, hub)
    finally:
        await session.stop()

    assistant = next(
        event
        for event in events
        if event.kind == "message_end" and event.root.role == "assistant"
    )
    text = assistant.root.parts[0].text
    assert f"[source p.4](/e/{EVIDENCE_ID})" in text
    assert "[review](/review)" in text
    assert "[document p.3](/open?doc=31fc2846&page=3)" in text
    assert "[[ui:nope]]" in text


async def test_apply_settings_rebuilds_the_idle_engine(
    monkeypatch, scratch: Path
) -> None:
    """A saved profile swaps the model and keeps the same durable session."""
    from mbforge.foundation.config import AppConfig, LlmProfileConfig
    from mbforge.server.agent_host import python_agent

    hub = EventHub()
    session = PythonAgentSession(
        hub,
        library_root=scratch,
        backend_url="http://127.0.0.1:1",
        workspace=scratch,
        event_log=scratch / "agent" / "events.jsonl",
        settings=_settings(),
        model=TestModel(call_tools=[], custom_output_text="ok"),
    )
    session_id = None
    await session.start()
    try:
        session_id = session.snapshot()["session_id"]
        config = AppConfig(
            llm_profiles=[
                LlmProfileConfig(
                    id="next",
                    name="Next",
                    model="model-b",
                    base_url="https://example.invalid/v1",
                )
            ],
            llm_active_id="next",
        )
        monkeypatch.setattr(
            python_agent.app_config, "load_global_config", lambda: config
        )

        status = await session.apply_settings()

        assert status == "applied"
        state = session.snapshot()
        assert state["model"] == "model-b"
        assert state["session_id"] == session_id
        assert state["engine"] == "ready"
    finally:
        await session.stop()
