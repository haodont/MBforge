"""The stores one agent session shares."""

from __future__ import annotations

from dataclasses import dataclass

from .goals import GoalStore
from .memory import MemoryStore
from .session import ConversationStore
from .skills import SkillLibrary
from .work_state import WorkStateStore


@dataclass
class AgentStores:
    memory: MemoryStore
    work_state: WorkStateStore
    goals: GoalStore
    skills: SkillLibrary
    conversation: ConversationStore


__all__ = ["AgentStores"]
