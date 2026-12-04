"""The persisted event log is what makes a restart replayable.

Associated function: ``AgentEventLog``/``EventHub.restore``. The regression is a
restart whose ``last_seq`` is zero while the transcript sits on disk, so a page
reload after a backend restart is blank.
"""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

from mbforge.contracts.agent import AgentEvent, DeltaEvent
from mbforge.server.agent_host.event_hub import EventHub
from mbforge.server.agent_host.event_log import AgentEventLog


def _event(seq: int, text: str) -> AgentEvent:
    return AgentEvent(
        DeltaEvent(
            seq=seq,
            ts=datetime.now(UTC),
            kind="delta",
            message_id="m-1",
            channel="text",
            text=text,
        )
    )


def test_restart_restores_the_sequence_and_the_replayable_tail(scratch: Path) -> None:
    path = scratch / "agent" / "events.jsonl"
    first = AgentEventLog(path)
    first.append(_event(first.next_seq, "one"))
    first.append(_event(first.next_seq, "two"))

    hub = EventHub()
    second = AgentEventLog(path)
    restored = second.restore_into(hub)

    assert restored == 2
    assert second.last_seq == 2
    assert hub.last_seq == 2
    replay = hub.after(0)
    assert [event.root.text for event in replay] == ["one", "two"]
    assert second.next_seq == 3
