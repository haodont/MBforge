"""Schemas, evidence handles and the single durable conversation.

Associated functions: ``normalize_tool_schema`` (a capability input model is
usable as a tool schema), ``EvidenceIndex`` (a result row carries the short
handle the model cites) and ``ConversationStore`` (one durable transcript).
"""

from __future__ import annotations

import json
import os
from pathlib import Path

from pydantic_ai.messages import (
    ModelMessagesTypeAdapter,
    ModelRequest,
    ModelResponse,
    TextPart,
    UserPromptPart,
)

from mbforge.service.agent.session import ConversationStore
from mbforge.service.agent.tools.evidence import EvidenceIndex
from mbforge.service.agent.tools.schema import normalize_tool_schema


def test_capability_schema_dereferences_and_drops_discriminator() -> None:
    schema = {
        "$defs": {
            "Inner": {
                "type": "object",
                "properties": {"value": {"type": "string"}},
                "required": ["value"],
            }
        },
        "type": "object",
        "properties": {
            "chosen": {
                "discriminator": {"propertyName": "kind"},
                "oneOf": [
                    {"$ref": "#/$defs/Inner"},
                    {"type": "object", "properties": {"other": {"type": "string"}}},
                ],
            }
        },
        "required": ["chosen"],
    }

    normalized = normalize_tool_schema(schema)

    assert normalized["type"] == "object"
    chosen = normalized["properties"]["chosen"]
    assert "discriminator" not in chosen
    assert chosen["oneOf"][0]["properties"]["value"] == {"type": "string"}
    assert "$defs" not in normalized


def test_evidence_rows_get_a_stable_ref_and_are_annotated() -> None:
    index = EvidenceIndex()
    payload = {
        "doc_id": "31fc2846",
        "items": [
            {"evidence_id": "a" * 32, "page": 3, "text": "IC50 = 12 nM"},
            {"evidence_ids": ["b" * 32], "page_num": 4, "value": 20},
        ],
    }

    found = index.harvest("query_activities", {"doc_id": "31fc2846"}, payload)
    annotate = index.annotate(payload)

    assert [location.ref for location in found] == ["e1", "e2"]
    assert annotate["items"][0]["ref"] == "e1"
    assert annotate["items"][1]["refs"] == ["e2"]
    assert annotate["items"][0]["evidence_id"] == "a" * 32
    assert index.harvest("query_activities", {}, payload)[0].ref == "e1"


def test_session_round_trips_pydanticai_history(scratch: Path) -> None:
    store = ConversationStore(scratch / "conversation.json")
    session = store.load_or_create(
        title="New conversation", model="fake", provider="test"
    )
    session.title = "A real title"
    session.history = [
        ModelRequest(parts=[UserPromptPart(content="hello")]),
        ModelResponse(parts=[TextPart(content="hi")]),
    ]
    store.save(session)

    loaded = store.load()

    assert loaded.title == "A real title"
    assert len(loaded.history) == 2
    assert isinstance(loaded.history[0], ModelRequest)
    assert store.path.is_file()
    assert loaded.session_id == session.session_id


def test_conversation_store_migrates_the_newest_nonempty_legacy_session(
    scratch: Path,
) -> None:
    """The one-time migration keeps the newest real transcript, not an empty file."""
    agent = scratch / "agent"
    legacy = agent / "sessions"
    legacy.mkdir(parents=True)

    def write(name: str, title: str, history: list[object], mtime: int) -> None:
        path = legacy / name
        path.write_text(
            json.dumps(
                {
                    "version": 2,
                    "session_id": path.stem,
                    "title": title,
                    "created_at": "2026-01-01T00:00:00+00:00",
                    "updated_at": "2026-01-01T00:00:00+00:00",
                    "model": "fake",
                    "provider": "test",
                    "history": json.loads(
                        ModelMessagesTypeAdapter.dump_json(history).decode("utf-8")
                    ),
                }
            ),
            encoding="utf-8",
        )
        os.utime(path, (mtime, mtime))

    write(
        "old-real.json",
        "Old real",
        [
            ModelRequest(parts=[UserPromptPart(content="hello")]),
            ModelResponse(parts=[TextPart(content="hi")]),
        ],
        100,
    )
    write("new-empty.json", "New empty", [], 200)

    store = ConversationStore(agent / "conversation.json")
    assert store.migrate_legacy(legacy) is True

    loaded = store.load()
    assert loaded is not None
    assert loaded.title == "Old real"
    assert len(loaded.history) == 2
    assert not list(legacy.glob("*.json"))
    assert (agent / "archive" / "legacy-sessions" / "old-real.json").is_file()
    assert (agent / "archive" / "legacy-sessions" / "new-empty.json").is_file()
