"""Named, preset subagent definitions loaded from JSON.

A preset is the role half of a child run: its name, description, read-only
scope, instructions and limits. The task is supplied at call time. Definitions
live in ``{library_root}/agent/subagents.json`` so a deployment can register its
own investigators without changing code:

```json
{
  "subagents": [
    {
      "name": "repo-investigator",
      "description": "Trace a repository code path to its root cause.",
      "scope": "repo",
      "instructions": "You investigate this repository's source ...",
      "timeout_seconds": 300,
      "max_answer_chars": 12000
    }
  ]
}
```

A bare JSON list is accepted as well. User entries override built-ins by name;
the built-ins keep the tool useful before any file exists. Invalid JSON or an
invalid preset raises ``ValueError`` so the host can log it and fall back rather
than starting a partially configured agent.
"""

from __future__ import annotations

import json
from collections.abc import Iterable
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError

SubagentScope = Literal["library", "repo", "both"]

#: Hard defaults shared with the runner.
DEFAULT_TIMEOUT_SECONDS = 240.0
MAX_TIMEOUT_SECONDS = 270.0
DEFAULT_MAX_ANSWER_CHARS = 12_000

#: The file relative to the library root.
SUBAGENT_PRESET_PARTS = ("agent", "subagents.json")


class SubagentPreset(BaseModel):
    """One named child role. It never carries write tools."""

    model_config = ConfigDict(extra="forbid")

    name: str = Field(pattern=r"^[a-z][a-z0-9_-]{1,47}$")
    description: str = Field("", max_length=300)
    scope: SubagentScope = "both"
    instructions: str = Field(min_length=10, max_length=20_000)
    timeout_seconds: float = Field(
        default=DEFAULT_TIMEOUT_SECONDS, ge=10.0, le=MAX_TIMEOUT_SECONDS
    )
    max_answer_chars: int = Field(default=DEFAULT_MAX_ANSWER_CHARS, ge=1_000, le=30_000)


class SubagentCatalog:
    """The preset table the tool schema and the runner read."""

    def __init__(self, presets: Iterable[SubagentPreset] = ()) -> None:
        self._by_name = {preset.name: preset for preset in presets}

    @property
    def presets(self) -> tuple[SubagentPreset, ...]:
        return tuple(self._by_name.values())

    def names(self) -> tuple[str, ...]:
        return tuple(self._by_name)

    def get(self, name: str) -> SubagentPreset | None:
        return self._by_name.get(name)

    def describe(self) -> str:
        """One line per preset for the tool description."""
        return "; ".join(
            f"{preset.name} — {preset.description or 'no description'}"
            for preset in self.presets
        )

    @classmethod
    def builtin(cls) -> SubagentCatalog:
        return cls(_BUILTIN_PRESETS)

    @classmethod
    def from_text(cls, text: str, *, include_builtins: bool = True) -> SubagentCatalog:
        """Parse one JSON document; user entries replace built-ins by name."""
        raw = json.loads(text)
        items = raw.get("subagents") if isinstance(raw, dict) else raw
        if not isinstance(items, list):
            msg = "subagent JSON must be a list or an object with a 'subagents' list"
            raise ValueError(msg)
        parsed: list[SubagentPreset] = []
        seen: set[str] = set()
        for item in items:
            try:
                preset = SubagentPreset.model_validate(item)
            except ValidationError as exc:
                raise ValueError(f"invalid subagent preset: {exc}") from exc
            if preset.name in seen:
                msg = f"duplicate subagent preset: {preset.name}"
                raise ValueError(msg)
            seen.add(preset.name)
            parsed.append(preset)
        base = cls.builtin() if include_builtins else cls()
        merged = {preset.name: preset for preset in base.presets}
        merged.update({preset.name: preset for preset in parsed})
        return cls(merged.values())

    @classmethod
    def load(cls, path: Path, *, include_builtins: bool = True) -> SubagentCatalog:
        """Read ``path``; a missing file means the built-ins are enough."""
        if not path.is_file():
            return cls.builtin() if include_builtins else cls()
        return cls.from_text(
            path.read_text(encoding="utf-8"), include_builtins=include_builtins
        )


_BUILTIN_PRESETS: tuple[SubagentPreset, ...] = (
    SubagentPreset(
        name="repo-investigator",
        description="Trace a repository code path and report the root cause.",
        scope="repo",
        instructions=(
            "You investigate this repository's source. Locate the owning "
            "definition, read only the ranges needed, and return the call chain "
            "or root cause with exact file paths, symbols and line numbers. State "
            "what you could not establish."
        ),
    ),
    SubagentPreset(
        name="library-researcher",
        description="Answer one focused question from stored library evidence.",
        scope="library",
        instructions=(
            "You answer one focused question from the MBForge library. Search "
            "before reading, use the canonical capability for the data (for "
            "example query_activities for readings), and cite exact evidence ids "
            "and page numbers. Do not infer a value a tool did not return."
        ),
    ),
)


__all__ = [
    "DEFAULT_MAX_ANSWER_CHARS",
    "DEFAULT_TIMEOUT_SECONDS",
    "MAX_TIMEOUT_SECONDS",
    "SUBAGENT_PRESET_PARTS",
    "SubagentCatalog",
    "SubagentPreset",
    "SubagentScope",
]
