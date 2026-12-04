"""Local repository tools.

These mirror the file and shell tools the pi agent exposed, because source work
is part of the same conversation as library work. They run in the agent process
and are a human trust boundary, not a sandbox; the system prompt restricts them
to repository work and forbids using them to reach library data.
"""

from __future__ import annotations

import asyncio
import fnmatch
import os
import re
import subprocess
from collections.abc import Iterable
from pathlib import Path
from typing import Any

from .base import Toolbox, ToolDefinition, ToolError, ToolOutcome

#: Directories that are never worth walking in a repository question.
_SKIP_DIRS = frozenset(
    {
        ".git",
        ".hg",
        ".svn",
        ".venv",
        "node_modules",
        "__pycache__",
        ".pytest_cache",
        ".ruff_cache",
        ".mypy_cache",
        "dist",
        "build",
        "library",
        "torchinductor_10954",
    }
)

_MAX_OUTPUT = 120_000


def register_local_tools(  # noqa: C901 - one block per tool keeps schema next to handler
    box: Toolbox, workspace: Path, *, read_only: bool = False
) -> None:
    root = workspace.resolve()

    def resolve(raw: Any, *, must_exist: bool = False) -> Path:
        value = str(raw or ".").strip()
        path = Path(value).expanduser()
        if not path.is_absolute():
            path = root / path
        resolved = path.resolve()
        if must_exist and not resolved.exists():
            raise ToolError(f"path does not exist: {value}")
        return resolved

    async def read(arguments: dict[str, Any]) -> ToolOutcome:
        path = resolve(arguments.get("path"), must_exist=True)
        if not path.is_file():
            raise ToolError(f"not a file: {path}")
        try:
            data = path.read_bytes()
        except OSError as exc:
            raise ToolError(f"could not read {path}", detail=str(exc)) from exc
        if b"\x00" in data[:4096]:
            raise ToolError(f"{path} looks binary; read it with a shell tool")
        text = data.decode("utf-8", errors="replace")
        offset = _positive_int(arguments.get("offset"), 1)
        limit = _positive_int(arguments.get("limit"), 400)
        lines = text.splitlines()
        start = max(offset - 1, 0)
        end = min(start + limit, len(lines))
        body = "\n".join(
            f"{number:>6}\t{lines[number - 1]}" for number in range(start + 1, end + 1)
        )
        suffix = ""
        if end < len(lines):
            suffix = f"\n… {len(lines) - end} more lines; continue at offset={end + 1}"
        return ToolOutcome(
            text=f"{path}\n{body}{suffix}" if body else f"{path}\n(empty file)",
            payload={"path": str(path), "lines": len(lines)},
        )

    async def write(arguments: dict[str, Any]) -> ToolOutcome:
        path = resolve(arguments.get("path"))
        content = str(arguments.get("content") or "")
        path.parent.mkdir(parents=True, exist_ok=True)
        try:
            path.write_text(content, encoding="utf-8")
        except OSError as exc:
            raise ToolError(f"could not write {path}", detail=str(exc)) from exc
        return ToolOutcome(
            text=f"wrote {len(content)} characters to {path}",
            payload={"path": str(path), "characters": len(content)},
        )

    async def edit(arguments: dict[str, Any]) -> ToolOutcome:
        path = resolve(arguments.get("path"), must_exist=True)
        old = str(arguments.get("old_string") or "")
        new = str(arguments.get("new_string") or "")
        if not old:
            raise ToolError("old_string must not be empty")
        try:
            text = path.read_text(encoding="utf-8")
        except OSError as exc:
            raise ToolError(f"could not read {path}", detail=str(exc)) from exc
        count = text.count(old)
        if count == 0:
            raise ToolError(
                "old_string was not found; read the file again and match it exactly"
            )
        replace_all = bool(arguments.get("replace_all"))
        if count > 1 and not replace_all:
            raise ToolError(
                f"old_string appears {count} times; add context or set replace_all"
            )
        updated = text.replace(old, new, -1 if replace_all else 1)
        path.write_text(updated, encoding="utf-8")
        return ToolOutcome(
            text=f"replaced {count if replace_all else 1} occurrence(s) in {path}",
            payload={"path": str(path), "replaced": count if replace_all else 1},
        )

    async def ls(arguments: dict[str, Any]) -> ToolOutcome:
        path = resolve(arguments.get("path") or ".", must_exist=True)
        if not path.is_dir():
            raise ToolError(f"not a directory: {path}")
        rows: list[str] = []
        for entry in sorted(path.iterdir(), key=lambda item: item.name.lower()):
            if entry.is_dir():
                rows.append(f"{entry.name}/")
            else:
                try:
                    size = entry.stat().st_size
                except OSError:
                    size = 0
                rows.append(f"{entry.name}  ({size} bytes)")
        return ToolOutcome(
            text="\n".join(rows) if rows else "(empty directory)",
            payload={"path": str(path), "entries": len(rows)},
        )

    async def find(arguments: dict[str, Any]) -> ToolOutcome:
        pattern = str(arguments.get("pattern") or "").strip()
        if not pattern:
            raise ToolError("pattern is required")
        base = resolve(arguments.get("path") or ".")
        limit = min(_positive_int(arguments.get("max_results"), 200), 1000)
        matches: list[str] = []
        for path in _iter_files(base):
            relative = path.relative_to(root) if path.is_relative_to(root) else path
            if fnmatch.fnmatch(str(relative), pattern) or fnmatch.fnmatch(
                path.name, pattern
            ):
                matches.append(str(relative))
                if len(matches) >= limit:
                    break
        return ToolOutcome(
            text="\n".join(matches) if matches else f"no files matched {pattern}",
            payload={"matches": matches},
        )

    async def grep(arguments: dict[str, Any]) -> ToolOutcome:
        pattern = str(arguments.get("pattern") or "")
        if not pattern:
            raise ToolError("pattern is required")
        base = resolve(arguments.get("path") or ".")
        glob = str(arguments.get("glob") or "").strip()
        limit = min(_positive_int(arguments.get("max_results"), 80), 500)
        try:
            expression = re.compile(pattern)
        except re.error as exc:
            raise ToolError(f"invalid regular expression: {exc}") from exc
        hits: list[str] = []
        for path in _iter_files(base):
            if glob and not fnmatch.fnmatch(path.name, glob):
                continue
            try:
                text = path.read_text(encoding="utf-8", errors="ignore")
            except OSError:
                continue
            for number, line in enumerate(text.splitlines(), 1):
                if expression.search(line):
                    relative = (
                        path.relative_to(root) if path.is_relative_to(root) else path
                    )
                    hits.append(f"{relative}:{number}: {line[:400]}")
                    if len(hits) >= limit:
                        break
            if len(hits) >= limit:
                break
        return ToolOutcome(
            text="\n".join(hits) if hits else f"no matches for {pattern}",
            payload={"matches": len(hits)},
        )

    async def bash(arguments: dict[str, Any]) -> ToolOutcome:
        command = str(arguments.get("command") or "").strip()
        if not command:
            raise ToolError("command is required")
        timeout = min(_positive_int(arguments.get("timeout"), 120), 900)
        try:
            completed = await asyncio.to_thread(
                subprocess.run,
                command,
                shell=True,
                cwd=root,
                capture_output=True,
                text=True,
                timeout=timeout,
                encoding="utf-8",
                errors="replace",
                check=False,
            )
        except subprocess.TimeoutExpired as exc:
            raise ToolError(
                f"command timed out after {timeout}s", detail=command
            ) from exc
        except OSError as exc:
            raise ToolError(f"could not run command: {exc}", detail=command) from exc
        output = "\n".join(
            part
            for part in (completed.stdout.strip(), completed.stderr.strip())
            if part
        )
        if len(output) > _MAX_OUTPUT:
            output = output[:_MAX_OUTPUT] + "\n… output truncated"
        return ToolOutcome(
            text=(
                f"exit code {completed.returncode}\n{output}"
                if output
                else f"exit code {completed.returncode} (no output)"
            ),
            payload={"exit_code": completed.returncode, "output": output},
            ok=completed.returncode == 0,
        )

    box.register(
        ToolDefinition(
            name="read",
            description=(
                "Read a UTF-8 text file. Returns numbered lines; use offset/limit "
                "to page through a long file. Content already returned in this "
                "conversation stays in context: do not re-read an unchanged range."
            ),
            parameters=_object(
                {
                    "path": {"type": "string", "description": "File path."},
                    "offset": {"type": "integer", "minimum": 1},
                    "limit": {"type": "integer", "minimum": 1, "maximum": 4000},
                },
                required=["path"],
            ),
        ),
        read,
    )
    box.register(
        ToolDefinition(
            name="ls",
            description="List one directory.",
            parameters=_object(
                {
                    "path": {
                        "type": "string",
                        "description": "Defaults to the repo root.",
                    }
                }
            ),
        ),
        ls,
    )
    box.register(
        ToolDefinition(
            name="find",
            description="Find files by a glob pattern, recursively.",
            parameters=_object(
                {
                    "pattern": {"type": "string"},
                    "path": {"type": "string"},
                    "max_results": {"type": "integer", "minimum": 1},
                },
                required=["pattern"],
            ),
        ),
        find,
    )
    box.register(
        ToolDefinition(
            name="grep",
            description=(
                "Search file contents with a Python regular expression. Narrow "
                "with path/glob, then read the matched file instead of running "
                "another search for the same fact."
            ),
            parameters=_object(
                {
                    "pattern": {"type": "string"},
                    "path": {"type": "string"},
                    "glob": {"type": "string", "description": "File-name glob."},
                    "max_results": {"type": "integer", "minimum": 1},
                },
                required=["pattern"],
            ),
        ),
        grep,
    )
    if read_only:
        return

    box.register(
        ToolDefinition(
            name="write",
            description="Create or overwrite a UTF-8 text file.",
            parameters=_object(
                {
                    "path": {"type": "string"},
                    "content": {"type": "string"},
                },
                required=["path", "content"],
            ),
            mutating=True,
        ),
        write,
    )
    box.register(
        ToolDefinition(
            name="edit",
            description=(
                "Replace an exact string in a file. The old_string must be unique "
                "unless replace_all is true."
            ),
            parameters=_object(
                {
                    "path": {"type": "string"},
                    "old_string": {"type": "string"},
                    "new_string": {"type": "string"},
                    "replace_all": {"type": "boolean"},
                },
                required=["path", "old_string", "new_string"],
            ),
            mutating=True,
        ),
        edit,
    )
    box.register(
        ToolDefinition(
            name="bash",
            description=(
                "Run a shell command in the repository root and return its exit "
                "code, stdout and stderr. Use for repository/source work only. "
                "Reserve it for git, tests, builds and scripts: for reading, "
                "searching and listing files use read/grep/find/ls instead of "
                "cat/grep/ls/find in the shell."
            ),
            parameters=_object(
                {
                    "command": {"type": "string"},
                    "timeout": {
                        "type": "integer",
                        "minimum": 1,
                        "maximum": 900,
                        "description": "Seconds; default 120.",
                    },
                },
                required=["command"],
            ),
            mutating=True,
        ),
        bash,
    )


def _iter_files(base: Path) -> Iterable[Path]:
    if base.is_file():
        yield base
        return
    for current, directories, files in os.walk(base):
        directories[:] = [
            name
            for name in directories
            if name not in _SKIP_DIRS and not name.startswith(".")
        ]
        current_path = Path(current)
        for name in files:
            yield current_path / name


def _object(
    properties: dict[str, Any], *, required: list[str] | None = None
) -> dict[str, Any]:
    schema: dict[str, Any] = {
        "type": "object",
        "properties": properties,
        "additionalProperties": False,
    }
    if required:
        schema["required"] = required
    return schema


def _positive_int(value: Any, default: int) -> int:
    try:
        number = int(value)
    except (TypeError, ValueError):
        return default
    return number if number > 0 else default


__all__ = ["register_local_tools"]
