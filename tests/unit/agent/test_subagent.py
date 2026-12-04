"""Independent-context subagents: read-only surface and bounded output.

Associated functions: ``build_subagent_box`` (the child never receives a
mutating tool or a way to delegate again) and ``SubagentRunner.run`` (the child
history is discarded; only a bounded answer returns to the parent).
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any, cast

import pytest
from pydantic_ai.models.test import TestModel

from mbforge.foundation.llm import ProviderSettings
from mbforge.service.agent.subagent import (
    MAX_ANSWER_CHARS,
    SubagentResult,
    SubagentRunner,
    build_subagent_box,
    link_child_refs,
)
from mbforge.service.agent.subagent_presets import SubagentCatalog
from mbforge.service.agent.tools.base import Toolbox
from mbforge.service.agent.tools.capabilities import (
    CapabilityInfo,
    CapabilityManifest,
)
from mbforge.service.agent.tools.evidence import EvidenceIndex
from mbforge.service.agent.tools.subagent import register_subagent_tool


def _settings() -> ProviderSettings:
    return ProviderSettings(
        provider="test",
        model="fake",
        base_url="https://example.invalid/v1",
        api_key="",
    )


def _manifest() -> CapabilityManifest:
    return CapabilityManifest(
        capabilities=(
            CapabilityInfo(
                name="query_activities",
                description="Read activities.",
                mutating=False,
                input_schema={"type": "object", "properties": {}},
            ),
            CapabilityInfo(
                name="submit_extraction",
                description="Write a run.",
                mutating=True,
                input_schema={"type": "object", "properties": {}},
            ),
        ),
        token_path="",
    )


def test_subagent_scopes_exclude_mutating_and_recursive_tools(scratch: Path) -> None:
    invoker = cast(Any, object())
    repo = build_subagent_box(
        "repo", invoker=invoker, manifest=_manifest(), workspace=scratch
    )
    assert set(repo.names()) == {"read", "ls", "find", "grep"}
    assert not {"write", "edit", "bash"} & set(repo.names())

    library = build_subagent_box(
        "library", invoker=invoker, manifest=_manifest(), workspace=scratch
    )
    assert set(library.names()) == {"query_activities"}
    assert set(repo.mutating_names()) == set()
    assert set(library.mutating_names()) == set()

    both = build_subagent_box(
        "both", invoker=invoker, manifest=_manifest(), workspace=scratch
    )
    assert set(both.names()) == {"read", "ls", "find", "grep", "query_activities"}
    for box in (repo, library, both):
        names = set(box.names())
        assert (
            not {
                "subagent",
                "research",
                "ask",
                "goal",
                "memory",
                "work_state",
                "skill",
                "sessions",
            }
            & names
        )


def test_child_short_refs_are_rewritten_to_parent_resolvable_ids() -> None:
    index = EvidenceIndex()
    index.remember("a" * 32, "31fc2846", 7)

    text = link_child_refs("see [[ev:e1]], not [[ev:e9]]", index)

    assert text == f"see [[ev:{'a' * 32}]], not [[ev:e9]]"


def _preset_text(name: str = "code-auditor", scope: str = "repo") -> str:
    return json.dumps(
        {
            "subagents": [
                {
                    "name": name,
                    "description": "Audit one repository change.",
                    "scope": scope,
                    "instructions": (
                        "You audit a repository change and report the exact "
                        "files and findings without proposing writes."
                    ),
                    "timeout_seconds": 120,
                    "max_answer_chars": 2000,
                }
            ]
        }
    )


def test_json_presets_register_names_and_reject_duplicates(scratch: Path) -> None:
    path = scratch / "subagents.json"
    path.write_text(_preset_text(), encoding="utf-8")

    catalog = SubagentCatalog.load(path)
    assert "code-auditor" in catalog.names()
    # Built-ins remain available and a user entry overrides one by name.
    assert "repo-investigator" in catalog.names()
    custom = catalog.get("code-auditor")
    assert custom is not None
    assert custom.scope == "repo"
    assert custom.timeout_seconds == 120

    with pytest.raises(ValueError, match="duplicate"):
        SubagentCatalog.from_text(
            json.dumps(
                {
                    "subagents": [
                        json.loads(_preset_text())["subagents"][0],
                        json.loads(_preset_text())["subagents"][0],
                    ]
                }
            )
        )


async def test_a_preset_supplies_scope_and_limits_to_the_child(scratch: Path) -> None:
    catalog = SubagentCatalog.from_text(_preset_text())
    runner = SubagentRunner(
        settings=_settings(),
        invoker=cast(Any, object()),
        manifest=CapabilityManifest(capabilities=(), token_path=""),
        workspace=scratch,
        model=TestModel(call_tools=[], custom_output_text="audited"),
        catalog=catalog,
    )
    box = Toolbox()
    register_subagent_tool(box, runner)
    schema = box.definition("subagent")
    assert schema is not None
    assert "code-auditor" in schema.parameters["properties"]["preset"]["enum"]

    result = await runner.run("audit the change", preset="code-auditor")

    assert result.error is None
    assert result.preset == "code-auditor"
    assert result.scope == "repo"
    assert result.answer == "audited"

    missing = await runner.run("audit the change", preset="not-registered")
    assert missing.error is not None
    assert "code-auditor" in missing.error


async def test_subagent_returns_answer_without_persisting_its_context(
    scratch: Path,
) -> None:
    output = "x" * (MAX_ANSWER_CHARS + 50)
    events: list[Any] = []
    runner = SubagentRunner(
        settings=_settings(),
        invoker=cast(Any, object()),
        manifest=CapabilityManifest(capabilities=(), token_path=""),
        workspace=scratch,
        model=TestModel(call_tools=[], custom_output_text=output),
        progress=events.append,
    )

    result = await runner.run("find the answer", scope="repo", call_id="call-1")

    assert result.error is None
    assert [event.phase for event in events] == ["start", "answer", "done"]
    assert all(event.call_id == "call-1" for event in events)
    assert result.truncated is True
    assert len(result.answer) == MAX_ANSWER_CHARS + len(
        f"\n… subagent answer truncated at {MAX_ANSWER_CHARS} characters"
    )
    # The child session lives only for the run: the parent library gets no
    # session directory or file from it.
    assert not (scratch / "agent").exists()


async def test_subagents_run_concurrently_without_a_serialization_guard(
    scratch: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Plural subagents are allowed; neither waits for the other to settle."""
    runner = SubagentRunner(
        settings=_settings(),
        invoker=cast(Any, object()),
        manifest=CapabilityManifest(capabilities=(), token_path=""),
        workspace=scratch,
    )
    started: list[str] = []
    both_started = asyncio.Event()
    release = asyncio.Event()

    async def slow(question: str, *_args: Any, **_kwargs: Any) -> SubagentResult:
        started.append(question)
        if len(started) == 2:
            both_started.set()
        await release.wait()
        return SubagentResult(scope="repo", answer=question)

    monkeypatch.setattr(runner, "_run_child", slow)
    first = asyncio.create_task(runner.run("first", scope="repo"))
    second = asyncio.create_task(runner.run("second", scope="repo"))
    await asyncio.wait_for(both_started.wait(), timeout=1)
    release.set()
    results = await asyncio.gather(first, second)

    assert started == ["first", "second"]
    assert [result.answer for result in results] == ["first", "second"]
