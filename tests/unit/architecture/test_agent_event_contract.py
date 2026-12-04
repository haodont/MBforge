"""Pin the agent event contract that both engines must serve.

Guards ``mbforge.contracts.agent``: ``AgentEvent`` / ``EventPayload`` (the stream
the future ``/api/v1/agent/events`` SSE route emits), ``MessagePart``,
``InterruptSpec``, ``GoalEvent``, ``SessionAction``, ``EVENT_KINDS`` and ``to_sse``
— the schema of ``docs/plan-web-first-agent.md`` §4 and §4.1 that the frontend
type-switches on.

One golden stream covers the whole surface (repo rule: a bigger usage test beats
several mini ones); the rest are semantic boundaries: every kind's mandatory
payload fields really are mandatory, an unknown kind cannot reach a client, the
four dialog shapes all parse, and no contract field is a locator.
"""

from __future__ import annotations

import json
from copy import deepcopy
from typing import Any, get_args

import pytest
from pydantic import BaseModel, TypeAdapter, ValidationError

from mbforge.contracts import agent as agent_contract
from mbforge.contracts.agent import (
    EVENT_KINDS,
    AbortAction,
    AgentEvent,
    AgentState,
    CompactionEvent,
    DeltaEvent,
    ErrorEvent,
    EventKind,
    EvidenceRefEvent,
    GoalEvent,
    ImagePart,
    InterruptEvent,
    InterruptResolvedEvent,
    InterruptSpec,
    MessageEndEvent,
    NoticeEvent,
    PromptAction,
    QueuePendingEvent,
    SessionAction,
    SettledEvent,
    SubagentEvent,
    ToolCallEvent,
    ToolResultEvent,
    to_sse,
)

#: Every public model the contract exposes, read off the module so a payload added
#: later cannot escape the locator audit.
_CONTRACT_MODELS: tuple[type[BaseModel], ...] = tuple(
    value
    for value in vars(agent_contract).values()
    if isinstance(value, type)
    and issubclass(value, BaseModel)
    and value.__module__ == agent_contract.__name__
    and not value.__name__.startswith("_")
)

_ACTION_ADAPTER = TypeAdapter(SessionAction)
_ENVELOPE = {"seq": 150, "ts": "2026-11-23T09:16:00Z"}
#: Envelope fields, mandatory on every kind and covered by their own tests.
_SHELL_FIELDS = frozenset({"seq", "ts", "kind"})

#: A realistic turn in the exact form the relay puts on the wire: the engine's
#: ``toolResult`` and ``bashExecution`` roles are already renamed, an inline page
#: image is already a part, and a ``confirm`` is already answered with a boolean.
_STREAM: list[dict[str, Any]] = [
    {
        "seq": 129,
        "ts": "2026-11-23T09:14:02Z",
        "kind": "delta",
        "message_id": "m-9",
        "channel": "text",
        "text": "我先读一下",
    },
    {
        "seq": 130,
        "ts": "2026-11-23T09:14:03Z",
        "kind": "delta",
        "message_id": "m-9",
        "channel": "thinking",
        "text": "先取 activity 表",
    },
    {
        "seq": 131,
        "ts": "2026-11-23T09:14:05Z",
        "kind": "message_end",
        "message_id": "m-9",
        "role": "assistant",
        "parts": [
            {"type": "thinking", "text": "先取 activity 表，再决定要不要看结构图"},
            {"type": "text", "text": "我先读一下实施例 77 的 IC50"},
            {"type": "evidence_ref", "evidence_id": "e7ab1c2d3e4f"},
        ],
    },
    {
        "seq": 132,
        "ts": "2026-11-23T09:14:05Z",
        "kind": "evidence_ref",
        "evidence_id": "e7ab1c2d3e4f",
    },
    {
        "seq": 133,
        "ts": "2026-11-23T09:14:06Z",
        "kind": "tool_call",
        "call_id": "t-7",
        "tool": "query_activities",
        "args": {"doc_id": "31fc28463eaa", "metric": "IC50"},
    },
    {
        "seq": 134,
        "ts": "2026-11-23T09:14:07Z",
        "kind": "tool_result",
        "call_id": "t-7",
        "ok": True,
        "payload": {
            "data": {"columns": ["entry", "ic50_nM"], "rows": [["77", 12.0]]},
            "evidenceIndex": {"e7": "e7ab1c2d3e4f"},
            "file_name": "US20210128561A1.pdf",
        },
        "truncated": True,
        "duration_ms": 1430,
    },
    {
        "seq": 135,
        "ts": "2026-11-23T09:14:08Z",
        "kind": "message_end",
        "message_id": "m-10",
        "role": "tool",
        "parts": [
            {"type": "image", "mime_type": "image/png", "data_base64": "iVBORw0KGgo="}
        ],
    },
    {
        "seq": 136,
        "ts": "2026-11-23T09:14:09Z",
        "kind": "message_end",
        "message_id": "m-11",
        "role": "bash",
        "parts": [{"type": "text", "text": "3 passed"}],
    },
    {
        "seq": 137,
        "ts": "2026-11-23T09:14:10Z",
        "kind": "notice",
        "message": "MolParser 冷却中，结构识别暂缺",
        "level": "warning",
    },
    {
        "seq": 138,
        "ts": "2026-11-23T09:14:11Z",
        "kind": "goal",
        "action": "begin",
        "goal_id": "g-2",
        "goal": {
            "id": "g-2",
            "title": "补齐 31fc 的 IC50 结合",
            "objective": "每条 reading 绑定到结构证据",
            "status": "active",
            "requirements": [
                {
                    "id": "r-1",
                    "text": "表 3 全量",
                    "status": "doing",
                    "evidence": None,
                    "note": None,
                }
            ],
            "constraints": [],
            "non_goals": [],
            "created_at": "2026-11-23T09:13:50Z",
        },
        "requirements": None,
        "summary": None,
        "verification": None,
        "risks": None,
        "unmet": None,
        "reason": None,
    },
    {
        "seq": 139,
        "ts": "2026-11-23T09:14:12Z",
        "kind": "goal",
        "action": "progress",
        "goal_id": "g-2",
        "goal": None,
        "requirements": [
            {
                "id": "r-1",
                "text": "表 3 全量",
                "status": "done",
                "evidence": None,
                "note": None,
            }
        ],
        "summary": None,
        "verification": None,
        "risks": None,
        "unmet": None,
        "reason": None,
    },
    {
        "seq": 140,
        "ts": "2026-11-23T09:14:13Z",
        "kind": "queue_pending",
        "steering": ["先看表 4"],
        "follow_up": ["再导出 SAR 表"],
    },
    {
        "seq": 141,
        "ts": "2026-11-23T09:14:14Z",
        "kind": "compaction",
        "status": "done",
        "reason": "threshold",
        "tokens_before": 150000,
        "tokens_after": 32000,
    },
    {
        "seq": 142,
        "ts": "2026-11-23T09:14:15Z",
        "kind": "interrupt",
        "interrupt_id": "i-3",
        "ui": {
            "method": "select",
            "title": "用哪一组对照",
            "message": None,
            "options": ["表 3 IC50", "表 4 IC90"],
            "placeholder": None,
            "prefill": None,
            "timeout_ms": 30000,
        },
    },
    {
        "seq": 143,
        "ts": "2026-11-23T09:14:18Z",
        "kind": "interrupt_resolved",
        "interrupt_id": "i-3",
        "answer": "表 3 IC50",
        "cancelled": False,
        "expired": False,
    },
    {
        "seq": 144,
        "ts": "2026-11-23T09:14:19Z",
        "kind": "interrupt",
        "interrupt_id": "i-4",
        "ui": {
            "method": "confirm",
            "title": "写入 12 条绑定？",
            "message": "会改动 patent_facts",
            "options": [],
            "placeholder": None,
            "prefill": None,
            "timeout_ms": None,
        },
    },
    {
        "seq": 145,
        "ts": "2026-11-23T09:14:22Z",
        "kind": "interrupt_resolved",
        "interrupt_id": "i-4",
        "answer": True,
        "cancelled": False,
        "expired": False,
    },
    {
        "seq": 146,
        "ts": "2026-11-23T09:14:23Z",
        "kind": "subagent",
        "run_id": "sub-1",
        "call_id": "call-9",
        "preset": "repo-investigator",
        "scope": "repo",
        "phase": "tool",
        "step": 2,
        "tool": "grep",
        "detail": "",
        "elapsed_ms": 4200,
        "answer_chars": 0,
    },
    {
        "seq": 147,
        "ts": "2026-11-23T09:14:24Z",
        "kind": "error",
        "code": "stream_error",
        "message": "provider 中断了这条流",
        "call_id": None,
    },
    {
        "seq": 148,
        "ts": "2026-11-23T09:14:25Z",
        "kind": "settled",
        "turn_id": "turn-5",
        "aborted": False,
        "usage": {
            "input_tokens": 1200,
            "output_tokens": 240,
            "total_tokens": 1440,
            "context_tokens": 4100,
            "context_window": 128000,
            "duration_ms": 2400,
        },
    },
]

_TOOL_RESULT = _STREAM[5]
_TYPES = [
    DeltaEvent,
    DeltaEvent,
    MessageEndEvent,
    EvidenceRefEvent,
    ToolCallEvent,
    ToolResultEvent,
    MessageEndEvent,
    MessageEndEvent,
    NoticeEvent,
    GoalEvent,
    GoalEvent,
    QueuePendingEvent,
    CompactionEvent,
    InterruptEvent,
    InterruptResolvedEvent,
    InterruptEvent,
    InterruptResolvedEvent,
    SubagentEvent,
    ErrorEvent,
    SettledEvent,
]


def test_agent_event_golden_stream_round_trips_without_loss() -> None:
    """The turn above parses and serializes back identical, in engine order."""
    parsed = [AgentEvent.model_validate(raw) for raw in _STREAM]

    assert [event.model_dump(mode="json") for event in parsed] == _STREAM
    assert [type(event.root) for event in parsed] == _TYPES
    assert parsed[-1].kind == "settled"
    assert parsed[-1].root.turn_id == "turn-5"


def test_every_kind_is_constructible_and_demands_its_payload_fields() -> None:
    """Each kind has a wire sample, and dropping one of its mandatory payload
    fields fails — that is the list of what the relay must supply."""
    samples = {event["kind"]: event for event in _STREAM}

    assert set(samples) == set(EVENT_KINDS)
    assert tuple(get_args(EventKind)) == EVENT_KINDS
    assert len(EVENT_KINDS) == len(set(EVENT_KINDS))

    for kind in EVENT_KINDS:
        event = AgentEvent.model_validate(samples[kind])
        assert event.kind == kind
        assert to_sse(event)[1] == kind
        required = {
            name
            for name, info in type(event.root).model_fields.items()
            if info.is_required() and name not in _SHELL_FIELDS
        }
        assert required or kind == "queue_pending", kind
        for name in required:
            partial = {
                key: value for key, value in samples[kind].items() if key != name
            }
            with pytest.raises(ValidationError, match=name):
                AgentEvent.model_validate(partial)


def test_agent_event_rejects_unknown_kind_and_card_projection() -> None:
    """An event the frontend cannot type-switch on is never emitted, and a rendered
    card or an engine event name is not a kind (plan §4 constraint 1, 3)."""
    for kind in ("card", "message_update", "entry_appended", "refs"):
        with pytest.raises(ValidationError) as unknown:
            AgentEvent.model_validate(_ENVELOPE | {"kind": kind, "payload": {}})
        assert unknown.value.errors()[0]["type"] == "union_tag_invalid", kind

    incomplete = {key: value for key, value in _TOOL_RESULT.items() if key != "call_id"}
    with pytest.raises(ValidationError) as missing:
        AgentEvent.model_validate(incomplete)
    assert ("tool_result", "call_id") in {
        tuple(error["loc"]) for error in missing.value.errors()
    }


def test_all_four_dialog_shapes_and_answers_parse() -> None:
    """``editor`` sends ``prefill`` and ``confirm`` answers with a boolean, so a
    contract that only carried text would reject the engine's own dialogs."""
    adapter = TypeAdapter(InterruptSpec)
    shapes: dict[str, dict[str, Any]] = {
        "select": {"options": ["a", "b"]},
        "input": {"placeholder": "IC50"},
        "editor": {"prefill": "line1\nline2"},
        "confirm": {"message": "会改动 patent_facts"},
    }

    for method, extra in shapes.items():
        spec = adapter.validate_python({"method": method, "title": "T", **extra})
        assert spec.method == method

    for answer in ("表 3 IC50", True, False, None):
        event = InterruptResolvedEvent.model_validate(
            _ENVELOPE
            | {
                "kind": "interrupt_resolved",
                "interrupt_id": "i-1",
                "answer": answer,
            }
        )
        assert type(event.answer) is type(answer)
    assert _STREAM[16]["answer"] is True


def test_agent_contract_carries_no_locator_field_or_value() -> None:
    """No model names a locator, and the fields that name a library row reject one."""
    banned = ("url", "href", "path", "file", "link", "bbox")
    offenders = {
        f"{model.__name__}.{name}"
        for model in _CONTRACT_MODELS
        for name in model.model_fields
        if any(token in name.lower() for token in banned)
    }
    assert offenders == set()

    smuggled = deepcopy(_STREAM[13])
    smuggled["ui"]["option_href"] = "http://127.0.0.1:18792/go?u=31fc28463eaa"
    with pytest.raises(ValidationError) as extra_key:
        AgentEvent.model_validate(smuggled)
    assert ("interrupt", "ui", "option_href") in {
        tuple(error["loc"]) for error in extra_key.value.errors()
    }

    with pytest.raises(ValidationError, match="library ids"):
        AgentEvent.model_validate(
            _ENVELOPE
            | {
                "kind": "evidence_ref",
                "evidence_id": "/storage/31fc/page-152.png",
            }
        )
    with pytest.raises(ValidationError, match="library ids"):
        PromptAction.model_validate(
            {"type": "prompt", "text": "看这张", "attachments": ["C:\\pdf\\us.xlsx"]}
        )


def test_tool_result_forwards_capability_payload_unscanned() -> None:
    """``payload`` is the capability's own shape, so the locator ban stops there.

    Pinning the deliberate limit: the envelope cannot validate a dict the transport
    must not interpret, and the frontend never treats a value inside ``payload`` as
    a fetch address. A row survives untouched, so the day a relay starts selecting
    ids per capability the golden round-trip fails instead of hiding it.
    """
    event = AgentEvent.model_validate(deepcopy(_TOOL_RESULT))

    assert isinstance(event.root, ToolResultEvent)
    assert event.root.payload == _TOOL_RESULT["payload"]
    assert event.root.payload["file_name"] == "US20210128561A1.pdf"
    assert event.root.payload["evidenceIndex"] == {"e7": "e7ab1c2d3e4f"}

    loose = deepcopy(_TOOL_RESULT)
    loose["payload"]["nested"] = {"file_name": "/storage/x/page-1.png"}
    assert AgentEvent.model_validate(loose).root.payload["nested"]["file_name"]


def test_session_actions_and_parts_are_closed_unions() -> None:
    """The POST bodies and the message parts are as bounded as the stream."""
    for action in (
        {"type": "prompt", "text": "跑一轮", "attachments": [], "images": []},
        {"type": "steer", "text": "先看表 4"},
        {"type": "follow_up", "text": "导出 SAR"},
        {
            "type": "interrupt_response",
            "interrupt_id": "i-4",
            "answer": True,
            "cancelled": False,
        },
        {"type": "abort"},
    ):
        assert _ACTION_ADAPTER.validate_python(action).model_dump(mode="json") == action

    with pytest.raises(ValidationError):
        _ACTION_ADAPTER.validate_python({"type": "switch_session", "path": "/tmp/x"})

    assert AbortAction.model_validate({"type": "abort"}).type == "abort"
    image = ImagePart.model_validate(
        {"type": "image", "mime_type": "image/png", "data_base64": "iVBORw0KGgo="}
    )
    assert image.type == "image"
    prompt_with_image = PromptAction.model_validate(
        {
            "type": "prompt",
            "text": "",
            "images": [
                {
                    "type": "image",
                    "mime_type": "image/png",
                    "data_base64": "iVBORw0KGgo=",
                }
            ],
        }
    )
    assert prompt_with_image.text == ""
    assert prompt_with_image.images[0].mime_type == "image/png"
    with pytest.raises(ValidationError, match="text or an image"):
        PromptAction.model_validate({"type": "prompt", "text": "  "})
    with pytest.raises(ValidationError, match="valid base64"):
        PromptAction.model_validate(
            {
                "type": "prompt",
                "text": "bad",
                "images": [
                    {
                        "type": "image",
                        "mime_type": "image/png",
                        "data_base64": "not-base64!",
                    }
                ],
            }
        )
    assert MessageEndEvent.model_validate(_STREAM[6]).parts[0].data_base64
    assert GoalEvent.model_validate(_STREAM[9]).goal is not None
    assert GoalEvent.model_validate(_STREAM[9]).goal.created_at is not None


def test_to_sse_maps_seq_to_the_last_event_id_cursor() -> None:
    """Reconnect resumes from ``Last-Event-ID``, so the id has to be ``seq``."""
    event = AgentEvent.model_validate(_TOOL_RESULT)

    sse_id, sse_event, sse_data = to_sse(event)

    assert sse_id == str(event.seq) == "134"
    assert sse_event == "tool_result"
    assert json.loads(sse_data) == _TOOL_RESULT
    assert "\n" not in sse_data


def test_agent_state_snapshot_carries_the_connect_surface() -> None:
    """The reconnect snapshot: minimal when the engine is offline, complete when
    it is ready, and never carrying a field the backend did not declare."""
    offline = AgentState.model_validate({"engine": "offline"})
    assert offline.last_seq == 0 and offline.pending_interrupts == []

    full = {
        "engine": "ready",
        "session_id": "01a22b07-3c4d",
        "title": "31fc 结合审计",
        "model": "deepseek/deepseek-v4.1-flash",
        "thinking_level": "medium",
        "busy": True,
        "last_seq": 147,
        "pending_interrupts": [
            {
                "interrupt_id": "i-4",
                "asked_at": "2026-11-23T09:14:19Z",
                "ui": {
                    "method": "confirm",
                    "title": "写入 12 条绑定？",
                    "message": "会改动 patent_facts",
                    "options": [],
                    "placeholder": None,
                    "prefill": None,
                    "timeout_ms": None,
                },
            }
        ],
        "goal": deepcopy(_STREAM[9]["goal"]),
        "steering": ["先看表 4"],
        "follow_up": [],
        "review_pending": 12,
        "queue_active": 1,
        "queue_backlog": 2,
    }
    parsed = AgentState.model_validate(full)

    assert parsed.model_dump(mode="json") == full
    assert parsed.pending_interrupts[0].ui.method == "confirm"
    with pytest.raises(ValidationError):
        AgentState.model_validate(full | {"pid": 4752})
