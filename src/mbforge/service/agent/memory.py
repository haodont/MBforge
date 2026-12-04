"""Layered local memory, using the format the pi agent already produced.

The design is reused rather than reinvented: four typed sections in a hot
markdown file, an ephemeral layer that is not injected, a cold rule file, and a
deterministic promotion step once the ephemeral layer grows past 16 entries.
No vector store or memory service is involved — this is a single-user workbench
and the whole point is that the files stay readable and editable.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

MEMORY_TYPES = ("user", "feedback", "project", "reference")
TYPE_PREFIX = {"user": "u", "feedback": "f", "project": "p", "reference": "r"}
PREFIX_TYPE = {value: key for key, value in TYPE_PREFIX.items()}

MAX_LAYER_BYTES = 16 * 1024
MAX_ENTRY_CHARS = 2_000
MAX_EPHEMERAL_ENTRIES = 16
HOT_UPDATE_INTERVAL = 3

MEMORY_HEADER = (
    "# MBForge memory\n\n"
    "Hot working memory injected into each turn. Keep entries short; this file "
    "is not evidence.\n\n"
    "## user\n\n## feedback\n\n## project\n\n## reference\n"
)
EPHEMERAL_HEADER = (
    "# MBForge ephemeral memory\n\n"
    "Transient notes. Not injected into the prompt; view them with memory "
    'action "ephemeral".\n\n'
    "## user\n\n## feedback\n\n## project\n\n## reference\n"
)
COLD_HEADER = (
    "# MBForge cold memory\n\n"
    "Stable rules promoted from hot memory. Rarely changes.\n\n## rules\n"
)
ARCHIVE_HEADER = (
    "# MBForge memory archive\n\n"
    "Entries that left the active layers during compaction.\n"
)

_ENTRY = re.compile(r"^- \[([ufpr]-[0-9a-f]{8})\] (\d{4}-\d{2}-\d{2}): (.*)$")


@dataclass(frozen=True)
class MemoryEntry:
    id: str
    type: str
    date: str
    content: str
    line: str


class MemoryStore:
    """The active memory layers under one directory."""

    def __init__(self, root: Path) -> None:
        self.root = root
        self.hot_path = root / "MEMORY.md"
        self.ephemeral_path = root / "MEMORY.ephemeral.md"
        self.cold_path = root / "MEMORY.cold.md"
        self.state_path = root / "MEMORY.state.json"
        self.archive_path = root / "MEMORY.archive.md"

    # ------------------------------------------------------------------
    # files
    # ------------------------------------------------------------------

    def ensure(self) -> None:
        self.root.mkdir(parents=True, exist_ok=True)
        for path, header in (
            (self.hot_path, MEMORY_HEADER),
            (self.ephemeral_path, EPHEMERAL_HEADER),
            (self.cold_path, COLD_HEADER),
        ):
            if not path.exists():
                _atomic_write(path, header)

    def read_hot(self) -> str:
        return self._read_layer(self.hot_path, MEMORY_HEADER)

    def read_cold(self) -> str:
        return self._read_layer(self.cold_path, COLD_HEADER)

    def read_ephemeral(self) -> str:
        return self._read_layer(self.ephemeral_path, EPHEMERAL_HEADER)

    def _read_layer(self, path: Path, header: str) -> str:
        self.ensure()
        text = path.read_text(encoding="utf-8").lstrip("\ufeff")
        if len(text.encode("utf-8")) <= MAX_LAYER_BYTES:
            return text
        return (
            _truncate_utf8(text, MAX_LAYER_BYTES)
            + f"\n\n[{header.splitlines()[0]} truncated; edit {path}]\n"
        )

    # ------------------------------------------------------------------
    # tool actions
    # ------------------------------------------------------------------

    def add(self, content: str, memory_type: str) -> dict[str, object]:
        self.ensure()
        kind = _normalize_type(memory_type)
        text = _normalize_entry(content)
        entry_id = _entry_id(kind, text)
        current = self.ephemeral_path.read_text(encoding="utf-8")
        existing = next(
            (entry for entry in parse_entries(current) if entry.id == entry_id),
            None,
        )
        if existing is not None:
            return {"id": existing.id, "type": existing.type, "entry": existing.line}
        line = f"- [{entry_id}] {_today()}: {text}"
        _atomic_write(self.ephemeral_path, _insert_entry(current, kind, line))
        self.compact()
        return {"id": entry_id, "type": kind, "entry": line}

    def update(
        self,
        entry_id: str,
        *,
        content: str | None = None,
        memory_type: str | None = None,
    ) -> dict[str, object]:
        self.ensure()
        if content is None and memory_type is None:
            raise ValueError("memory update requires content or type")
        for path in (self.hot_path, self.ephemeral_path):
            text = path.read_text(encoding="utf-8")
            entry = next(
                (item for item in parse_entries(text) if item.id == entry_id),
                None,
            )
            if entry is None:
                continue
            updated_text = (
                _normalize_entry(content) if content is not None else entry.content
            )
            updated_type = _normalize_type(memory_type or entry.type)
            updated_id = _entry_id(updated_type, updated_text)
            line = f"- [{updated_id}] {_today()}: {updated_text}"
            _atomic_write(path, _remove_entry(text, entry_id))
            ephemeral = self.ephemeral_path.read_text(encoding="utf-8")
            _atomic_write(
                self.ephemeral_path,
                _insert_entry(ephemeral, updated_type, line),
            )
            self.compact()
            return {
                "id": updated_id,
                "previous_id": entry.id,
                "type": updated_type,
                "entry": line,
            }
        raise ValueError(f"memory entry not found: {entry_id}")

    def delete(self, entry_id: str) -> dict[str, object]:
        self.ensure()
        for path in (self.hot_path, self.ephemeral_path):
            text = path.read_text(encoding="utf-8")
            entry = next(
                (item for item in parse_entries(text) if item.id == entry_id),
                None,
            )
            if entry is None:
                continue
            _atomic_write(path, _remove_entry(text, entry_id))
            self._archive([entry.line])
            return {"id": entry_id, "removed": True}
        return {"id": entry_id, "removed": False}

    def list_active(self) -> dict[str, object]:
        hot = self.read_hot()
        cold = self.read_cold()
        ephemeral = parse_entries(self.read_ephemeral())
        return {
            "hot": hot,
            "cold": cold,
            "ephemeral_count": len(ephemeral),
        }

    def list_ephemeral(self) -> dict[str, object]:
        entries = parse_entries(self.read_ephemeral())
        return {
            "count": len(entries),
            "entries": [
                {
                    "id": entry.id,
                    "type": entry.type,
                    "date": entry.date,
                    "content": entry.content,
                }
                for entry in entries
            ],
        }

    # ------------------------------------------------------------------
    # maintenance
    # ------------------------------------------------------------------

    def compact(self) -> bool:
        """Fold an overfull ephemeral layer into hot memory, deterministically.

        The pi agent asked a model to compress here when one was available; the
        fallback was this merge. The Python agent has no second LLM call for
        housekeeping, so it reuses the deterministic path — same entry ids, same
        archive, same cold-rule cadence.
        """
        entries = parse_entries(self.read_ephemeral())
        if len(entries) <= MAX_EPHEMERAL_ENTRIES:
            return False
        self._archive([entry.line for entry in entries])
        _atomic_write(self.ephemeral_path, EPHEMERAL_HEADER)

        groups: dict[str, list[str]] = {}
        for entry in entries:
            groups.setdefault(entry.type, []).append(entry.content)
        hot = self.hot_path.read_text(encoding="utf-8")
        for kind, contents in groups.items():
            content = _merge_contents(contents)
            hot = _insert_entry(
                hot, kind, f"- [{_entry_id(kind, content)}] {_today()}: {content}"
            )
        _atomic_write(self.hot_path, hot)

        state = self._read_state()
        state["hot_updates"] = state.get("hot_updates", 0) + 1
        if state["hot_updates"] % HOT_UPDATE_INTERVAL == 0:
            hot, rule = self._promote_hot_rule(hot)
            if rule is not None:
                _atomic_write(self.hot_path, hot)
                self._append_cold_rule(rule)
        self._write_state(state)
        return True

    def _promote_hot_rule(self, hot: str) -> tuple[str, str | None]:
        entries = parse_entries(hot)
        preferred = [e for e in entries if e.type in ("user", "feedback")] or entries
        if not preferred:
            return hot, None
        candidate = preferred[0]
        return _remove_entry(hot, candidate.id), candidate.content

    def _append_cold_rule(self, rule: str) -> None:
        cold = self.cold_path.read_text(encoding="utf-8").rstrip()
        _atomic_write(self.cold_path, f"{cold}\n- [{_today()}] {rule}\n")

    def _archive(self, lines: list[str]) -> None:
        if not lines:
            return
        text = (
            self.archive_path.read_text(encoding="utf-8")
            if self.archive_path.exists()
            else ARCHIVE_HEADER
        )
        block = (
            f"\n## {datetime.now(UTC).isoformat(timespec='seconds')}\n\n"
            + "\n".join(lines)
        )
        _atomic_write(self.archive_path, text.rstrip() + block + "\n")

    def _read_state(self) -> dict[str, int]:
        try:
            value = json.loads(self.state_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {"hot_updates": 0}
        if not isinstance(value, dict) or not isinstance(value.get("hot_updates"), int):
            return {"hot_updates": 0}
        return {"hot_updates": max(0, value["hot_updates"])}

    def _write_state(self, state: dict[str, int]) -> None:
        _atomic_write(
            self.state_path,
            json.dumps({"hot_updates": state.get("hot_updates", 0)}, indent=2) + "\n",
        )

    # ------------------------------------------------------------------
    # prompt
    # ------------------------------------------------------------------

    def prompt_section(self) -> str:
        hot = _body_after_header(self.read_hot(), MEMORY_HEADER)
        cold = _body_after_header(self.read_cold(), COLD_HEADER)
        sections: list[str] = []
        if cold.strip():
            sections.append("### Cold memory\n\n" + cold.strip())
        if hot.strip():
            sections.append("### Hot memory\n\n" + hot.strip())
        return "\n\n".join(sections)


def parse_entries(text: str) -> list[MemoryEntry]:
    entries: list[MemoryEntry] = []
    for line in text.splitlines():
        match = _ENTRY.match(line.strip())
        if match is None:
            continue
        entry_id, date, content = match.groups()
        entries.append(
            MemoryEntry(
                id=entry_id,
                type=PREFIX_TYPE.get(entry_id[0], "project"),
                date=date,
                content=content,
                line=line.strip(),
            )
        )
    return entries


def _normalize_type(value: str) -> str:
    if value not in MEMORY_TYPES:
        msg = f"type must be one of: {', '.join(MEMORY_TYPES)}"
        raise ValueError(msg)
    return value


def _normalize_entry(value: str) -> str:
    text = " ".join(line.strip() for line in value.replace("\r\n", "\n").splitlines())
    text = text.strip()
    if not text:
        raise ValueError("memory content must not be empty")
    return text[:MAX_ENTRY_CHARS]


def _entry_id(memory_type: str, content: str) -> str:
    digest = hashlib.sha1(content.encode("utf-8")).hexdigest()[:8]
    return f"{TYPE_PREFIX[memory_type]}-{digest}"


def _merge_contents(contents: list[str]) -> str:
    unique = list(dict.fromkeys(contents))
    joined = " | ".join(unique)
    if len(joined) <= MAX_ENTRY_CHARS:
        return joined
    return joined[: MAX_ENTRY_CHARS - 20] + f"… (+{len(unique)})"


def _insert_entry(text: str, memory_type: str, line: str) -> str:
    lines = text.splitlines()
    section = f"## {memory_type}"
    try:
        index = lines.index(section)
    except ValueError:
        lines.extend(["", section, "", line])
        return "\n".join(lines) + "\n"
    lines.insert(index + 1, line)
    return "\n".join(lines) + "\n"


def _remove_entry(text: str, entry_id: str) -> str:
    marker = f"- [{entry_id}]"
    lines = [line for line in text.splitlines() if not line.strip().startswith(marker)]
    return "\n".join(lines) + "\n"


def _body_after_header(text: str, header: str) -> str:
    if text.startswith(header):
        return text[len(header) :]
    return text


def _today() -> str:
    return datetime.now(UTC).date().isoformat()


def _truncate_utf8(text: str, max_bytes: int) -> str:
    encoded = text.encode("utf-8")
    if len(encoded) <= max_bytes:
        return text
    end = max_bytes
    while end > 0 and (encoded[end] & 0xC0) == 0x80:
        end -= 1
    return encoded[:end].decode("utf-8", errors="ignore")


def _atomic_write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f"{path.name}.tmp")
    temporary.write_text(text, encoding="utf-8")
    os.replace(temporary, path)


__all__ = [
    "MEMORY_TYPES",
    "MemoryEntry",
    "MemoryStore",
    "parse_entries",
]
