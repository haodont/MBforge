"""Repository skills as Markdown, reusing the pi agent's SKILL.md format.

A skill is a named process document with YAML-ish frontmatter. The agent gets an
index in its prompt and reads the body with the ``skill`` tool; loading is lazy,
so a long SOP does not sit in every turn.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

MAX_SKILL_CHARS = 60_000


@dataclass(frozen=True)
class SkillInfo:
    name: str
    description: str
    path: Path


class SkillLibrary:
    """The ``docs/skills/<name>/SKILL.md`` tree."""

    def __init__(self, root: Path) -> None:
        self.root = root
        self._cache: dict[str, SkillInfo] | None = None

    def list(self) -> list[SkillInfo]:
        if self._cache is None:
            self._cache = self._scan()
        return list(self._cache.values())

    def read(self, name: str) -> str:
        info = self._all().get(name)
        if info is None:
            raise ValueError(f"skill not found: {name}")
        text = info.path.read_text(encoding="utf-8")
        if len(text) > MAX_SKILL_CHARS:
            return text[:MAX_SKILL_CHARS] + "\n… skill truncated"
        return text

    def index_text(self) -> str:
        skills = self.list()
        if not skills:
            return ""
        lines = ["### Skills (read one with skill action=read)"]
        for skill in skills:
            lines.append(f"- {skill.name}: {skill.description}")
        return "\n".join(lines)

    def _all(self) -> dict[str, SkillInfo]:
        if self._cache is None:
            self._cache = self._scan()
        return self._cache

    def _scan(self) -> dict[str, SkillInfo]:
        result: dict[str, SkillInfo] = {}
        if not self.root.is_dir():
            return result
        for path in sorted(self.root.glob("*/SKILL.md")):
            name, description = _frontmatter(path.read_text(encoding="utf-8"))
            skill_name = name or path.parent.name
            result[skill_name] = SkillInfo(
                name=skill_name,
                description=description or "No description.",
                path=path,
            )
        return result


def _frontmatter(text: str) -> tuple[str | None, str | None]:
    if not text.startswith("---"):
        return None, None
    end = text.find("\n---", 3)
    if end < 0:
        return None, None
    block = text[3:end].strip().splitlines()
    values: dict[str, str] = {}
    for line in block:
        if ":" not in line:
            continue
        key, _, value = line.partition(":")
        values[key.strip()] = value.strip()
    return values.get("name"), values.get("description")


__all__ = ["SkillInfo", "SkillLibrary"]
