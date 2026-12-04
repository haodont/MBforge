"""Durable agent event log.

The backend's ring is memory; this file is what makes a restart replayable. One
JSON object per line, capped at one ring of lines, so ``seq`` continues after a
restart and ``GET /events?after=…`` can still answer from disk history.
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from pathlib import Path

from pydantic import ValidationError

from mbforge.contracts.agent import AgentEvent
from mbforge.foundation.logger import get_logger
from mbforge.foundation.paths import SOURCE_ROOT

from .event_hub import EventHub

logger = get_logger(__name__)

#: Matches ``EventHub``'s ring size.
BUFFER_LIMIT = 2000

#: The variable the agent reads to place its event log (plan §15.1).
LIBRARY_ROOT_ENV = "MBFORGE_LIBRARY_ROOT"

#: Where the agent persists its event log, relative to the library root.
EVENT_LOG_PARTS = ("agent", "events.jsonl")


def event_log_path(env: Mapping[str, str]) -> Path:
    """The log path, resolved the way the agent resolves its library root."""
    root = (env.get(LIBRARY_ROOT_ENV) or "").strip()
    base = Path(root) if root else SOURCE_ROOT / "library"
    return base.joinpath(*EVENT_LOG_PARTS)


def read_event_log(path: Path, *, limit: int = BUFFER_LIMIT) -> list[AgentEvent]:
    """The last ``limit`` events of a persisted log, oldest first."""
    try:
        lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError as exc:
        logger.debug("No agent event log to restore: %s", exc)
        return []
    events: list[AgentEvent] = []
    for line in lines[-limit:]:
        if not line.strip():
            continue
        try:
            events.append(AgentEvent.model_validate_json(line))
        except ValidationError:
            logger.debug("Skipped a stored agent event that breaks the contract")
    return events


class AgentEventLog:
    """Append-only event log with a bounded line count."""

    def __init__(self, path: Path, *, limit: int = BUFFER_LIMIT) -> None:
        self.path = path
        self.limit = limit
        self._seq = _last_seq(path)
        self._lines = _line_count(path)

    @property
    def last_seq(self) -> int:
        return self._seq

    @property
    def next_seq(self) -> int:
        self._seq += 1
        return self._seq

    def restore_into(self, hub: EventHub) -> int:
        """Seed the live ring before a connection can subscribe."""
        events = read_event_log(self.path, limit=self.limit)
        if not events:
            return 0
        return int(hub.restore(events))

    def append(self, event: AgentEvent) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        try:
            with self.path.open("a", encoding="utf-8") as handle:
                handle.write(event.root.model_dump_json() + "\n")
        except OSError as exc:
            logger.warning("Could not persist an agent event: %s", exc)
            return
        self._lines += 1
        if self._lines > self.limit * 2:
            self._rotate()

    def _rotate(self) -> None:
        try:
            lines = self.path.read_text(encoding="utf-8", errors="replace").splitlines()
        except OSError:
            return
        keep = lines[-self.limit :]
        try:
            self.path.write_text("\n".join(keep) + "\n", encoding="utf-8")
        except OSError as exc:
            logger.warning("Could not rotate the agent event log: %s", exc)
            return
        self._lines = len(keep)


def _last_seq(path: Path) -> int:
    try:
        lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return 0
    for line in reversed(lines):
        try:
            value = json.loads(line)
        except ValueError:
            continue
        if isinstance(value, dict) and isinstance(value.get("seq"), int):
            return max(int(value["seq"]), 0)
    return 0


def _line_count(path: Path) -> int:
    try:
        return len(path.read_text(encoding="utf-8", errors="replace").splitlines())
    except OSError:
        return 0


__all__ = [
    "BUFFER_LIMIT",
    "EVENT_LOG_PARTS",
    "LIBRARY_ROOT_ENV",
    "AgentEventLog",
    "event_log_path",
    "read_event_log",
]
