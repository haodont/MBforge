"""The migrated pi-agent designs keep their formats and semantics.

Associated functions: ``MemoryStore`` (layered markdown memory + deterministic
compaction), ``WorkStateStore`` (the migrated WORK_STATE.json ledger),
``GoalStore`` (goal snapshot/event) and ``SkillLibrary`` (docs/skills
frontmatter). The regression is a port that forces the old data into a new
schema or loses the compaction/cold-rule behavior.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path

from mbforge.contracts.agent import AgentEvent
from mbforge.service.agent.goals import GoalStore
from mbforge.service.agent.memory import MemoryStore, parse_entries
from mbforge.service.agent.skills import SkillLibrary
from mbforge.service.agent.tools.base import Toolbox
from mbforge.service.agent.tools.goal import register_goal_tool
from mbforge.service.agent.tools.memory import register_memory_tool
from mbforge.service.agent.work_state import WorkStateStore


def test_memory_compacts_the_ephemeral_layer_into_hot(scratch: Path) -> None:
    store = MemoryStore(scratch / "memory")
    store.ensure()
    for index in range(17):
        store.add(f"note {index}", "project")

    active = store.list_active()
    assert active["ephemeral_count"] == 0
    hot = parse_entries(str(active["hot"]))
    assert hot
    assert any("note" in entry.content for entry in hot)
    assert "Hot memory" in store.prompt_section()


def test_work_state_add_close_and_prompt(scratch: Path) -> None:
    store = WorkStateStore(scratch / "work_state.json")
    thread = store.add(
        kind="hypothesis",
        title="The label OCR is the bottleneck",
        detail="Measure per-call latency",
        refs=["docs/qa/extract-perf-20261016.md"],
    )
    assert store.list("open")["count"] == 1
    assert thread["id"] in store.prompt_section()

    closed = store.close(thread["id"])
    assert closed["status"] == "done"
    assert store.list("open")["count"] == 0


def test_goal_tool_returns_a_contract_event_and_completes(scratch: Path) -> None:
    goals = GoalStore(scratch / "goals.json")
    work = WorkStateStore(scratch / "work_state.json")
    box = Toolbox()
    register_goal_tool(box, goals, work)

    import asyncio

    async def run() -> list[dict]:
        begin = await box.execute(
            "goal",
            {
                "action": "begin",
                "objective": "Bind every reading in one document",
                "requirements": [{"id": "r1", "text": "measure coverage"}],
            },
        )
        assert begin.ok
        assert begin.payload is not None
        assert begin.payload["goal_event"]["action"] == "begin"
        assert begin.payload["goal_event"]["goal"]["id"].startswith("g-")

        progress = await box.execute(
            "goal",
            {
                "action": "progress",
                "requirements": [
                    {"id": "r1", "text": "measure coverage", "status": "done"}
                ],
            },
        )
        assert progress.payload["goal_event"]["action"] == "progress"

        complete = await box.execute("goal", {"action": "complete"})
        assert complete.ok
        assert complete.payload["goal_event"]["action"] == "complete"
        return [begin.payload, progress.payload, complete.payload]

    payloads = asyncio.run(run())
    assert goals.active() is None
    assert payloads[2]["goal_event"]["unmet"] == []
    assert work.list("open")["count"] == 0


def test_memory_tool_uses_the_migrated_store(scratch: Path) -> None:
    store = MemoryStore(scratch / "memory")
    box = Toolbox()
    register_memory_tool(box, store)

    import asyncio

    async def run() -> None:
        added = await box.execute(
            "memory", {"action": "add", "content": "prefer tables", "type": "feedback"}
        )
        assert added.ok
        assert added.payload["saved"] is True
        listed = await box.execute("memory", {"action": "list"})
        assert listed.ok
        assert "ephemeral_count" in listed.payload

    asyncio.run(run())


def test_skill_library_reads_frontmatter(scratch: Path) -> None:
    root = scratch / "skills" / "demo"
    root.mkdir(parents=True)
    (root / "SKILL.md").write_text(
        "---\nname: demo\ndescription: A demo skill.\n---\n\n# Demo\n\nBody.\n",
        encoding="utf-8",
    )
    library = SkillLibrary(scratch / "skills")

    assert library.list()[0].name == "demo"
    assert "demo: A demo skill." in library.index_text()
    assert "Body." in library.read("demo")


def test_migrated_work_state_file_is_readable(scratch: Path) -> None:
    path = scratch / "work_state.json"
    path.write_text(
        json.dumps(
            {
                "version": 1,
                "threads": [
                    {
                        "id": "wt-1234abcd",
                        "kind": "follow_up",
                        "title": "A pending check",
                        "detail": "waiting",
                        "status": "open",
                        "refs": [],
                        "created_at": "2026-11-16T00:00:00Z",
                        "updated_at": "2026-11-16T00:00:00Z",
                    }
                ],
                "updated_at": "2026-11-16T00:00:00Z",
            }
        ),
        encoding="utf-8",
    )
    store = WorkStateStore(path)
    assert store.list("open")["threads"][0]["id"] == "wt-1234abcd"


def test_goal_event_matches_the_web_contract(scratch: Path) -> None:
    goals = GoalStore(scratch / "goals.json")
    goal = goals.begin(
        objective="Bind every reading",
        requirements=[{"id": "r1", "text": "measure coverage"}],
    )
    event = goals.event("begin", goal)

    parsed = AgentEvent.model_validate(
        {"seq": 1, "ts": datetime.now(UTC), "kind": "goal", **event}
    )

    assert parsed.kind == "goal"
    assert parsed.root.goal is not None
    assert parsed.root.goal.id == goal["id"]
