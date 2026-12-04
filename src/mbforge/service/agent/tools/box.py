"""Compose the agent's tool set for one session."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from mbforge.service.agent.stores import AgentStores

from .ask import HumanChannel, register_ask_tool
from .base import Toolbox, ToolError
from .capabilities import (
    CapabilityInvoker,
    CapabilityManifest,
    register_capability_tools,
)
from .evidence import EvidenceIndex
from .goal import register_goal_tool
from .local import register_local_tools
from .memory import register_memory_tool
from .research import register_research_tool
from .skills import register_skill_tool
from .work_state import register_work_state_tool


@dataclass
class Toolset:
    box: Toolbox
    manifest: CapabilityManifest | None
    evidence: EvidenceIndex
    capability_error: str | None = None


async def build_toolset(
    invoker: CapabilityInvoker,
    *,
    workspace: Path,
    human: HumanChannel | None = None,
    manifest: CapabilityManifest | None = None,
) -> Toolset:
    """Register capabilities, repository tools and the ask dialog.

    A backend that cannot answer the manifest leaves the repository tools
    usable; the engine reports the capability error as a notice instead of
    failing the whole session.
    """
    box = Toolbox()
    evidence = EvidenceIndex()
    capability_error: str | None = None
    if manifest is None:
        try:
            manifest = await invoker.fetch_manifest()
        except (ToolError, OSError) as exc:
            capability_error = str(exc)
    if manifest is not None:
        register_capability_tools(box, invoker, manifest, evidence)
    register_local_tools(box, workspace)
    if human is not None:
        register_ask_tool(box, human)
    return Toolset(
        box=box,
        manifest=manifest,
        evidence=evidence,
        capability_error=capability_error,
    )


def register_state_tools(box: Toolbox, stores: AgentStores) -> None:
    """Add the migrated pi-agent state tools to an existing tool set."""
    register_memory_tool(box, stores.memory)
    register_work_state_tool(box, stores.work_state)
    register_goal_tool(box, stores.goals, stores.work_state)
    register_skill_tool(box, stores.skills)


def register_research(box: Toolbox, runner: object | None) -> None:
    if runner is not None:
        register_research_tool(box, runner)  # type: ignore[arg-type]


def register_subagent(box: Toolbox, runner: object | None) -> None:
    if runner is not None:
        from .subagent import register_subagent_tool

        register_subagent_tool(box, runner)  # type: ignore[arg-type]


__all__ = [
    "Toolset",
    "build_toolset",
    "register_research",
    "register_state_tools",
]
