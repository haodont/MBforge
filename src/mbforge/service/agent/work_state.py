"""Cross-session research work ledger.

Reuses the pi agent's ``WORK_STATE.json`` schema unchanged, so the migrated
file opens without a conversion: one bounded list of typed threads (goal,
hypothesis, follow_up, decision, note) with refs and an optional server link.
The active threads are injected into each turn's prompt; closed threads are
archived rather than deleted.
"""

from __future__ import annotations

import json
import os
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import uuid4

WORK_THREAD_KINDS = ("goal", "hypothesis", "follow_up", "decision", "note")
WORK_LINK_KINDS = ("run", "review", "document", "goal")
WORK_STATUSES = ("open", "done")

MAX_THREADS = 50
MAX_ARCHIVE_THREADS = 500
MAX_TITLE_CHARS = 160
MAX_DETAIL_CHARS = 2_000
MAX_REFS = 16
MAX_REF_CHARS = 200
PROMPT_THREAD_LIMIT = 12
PROMPT_DETAIL_CHARS = 200


class WorkStateStore:
    """The durable ledger file plus its archive."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self.archive_path = path.with_name(f"{path.stem}.archive.json")

    # ------------------------------------------------------------------
    # io
    # ------------------------------------------------------------------

    def read(self) -> dict[str, Any]:
        if not self.path.exists():
            return {"version": 1, "threads": [], "updated_at": ""}
        try:
            value = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            msg = f"work state is unreadable: {self.path}: {exc}"
            raise ValueError(msg) from exc
        if not isinstance(value, dict):
            msg = f"work state has an invalid shape: {self.path}"
            raise ValueError(msg)
        threads = value.get("threads")
        if not isinstance(threads, list):
            threads = []
        return {
            "version": 1,
            "threads": [thread for thread in threads if isinstance(thread, dict)],
            "updated_at": str(value.get("updated_at") or ""),
        }

    def _write(self, state: dict[str, Any]) -> None:
        state["updated_at"] = _now()
        self._atomic_write(
            self.path, json.dumps(state, ensure_ascii=False, indent=2) + "\n"
        )

    def _read_archive(self) -> list[dict[str, Any]]:
        if not self.archive_path.exists():
            return []
        try:
            value = json.loads(self.archive_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return []
        return (
            [row for row in value if isinstance(row, dict)]
            if isinstance(value, list)
            else []
        )

    def _archive(self, threads: list[dict[str, Any]]) -> None:
        if not threads:
            return
        existing = self._read_archive()
        self._atomic_write(
            self.archive_path,
            json.dumps(
                [*threads, *existing][:MAX_ARCHIVE_THREADS],
                ensure_ascii=False,
                indent=2,
            )
            + "\n",
        )

    # ------------------------------------------------------------------
    # actions
    # ------------------------------------------------------------------

    def list(self, status: str = "open") -> dict[str, Any]:
        if status not in (*WORK_STATUSES, "all"):
            raise ValueError("status must be open, done, or all")
        state = self.read()
        rows = [
            thread
            for thread in state["threads"]
            if status == "all" or thread.get("status") == status
        ]
        return {"status": status, "count": len(rows), "threads": rows}

    def add(
        self,
        *,
        kind: str,
        title: str,
        detail: str = "",
        refs: list[str] | None = None,
        link: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        if kind not in WORK_THREAD_KINDS:
            raise ValueError(f"kind must be one of: {', '.join(WORK_THREAD_KINDS)}")
        thread = {
            "id": f"wt-{uuid4().hex[:8]}",
            "kind": kind,
            "title": _clean(title, "title", MAX_TITLE_CHARS),
            "detail": _clean(detail, "detail", MAX_DETAIL_CHARS, allow_empty=True),
            "status": "open",
            "refs": _refs(refs),
            "created_at": _now(),
            "updated_at": _now(),
        }
        if link is not None:
            thread["link"] = _link(link)
        state = self.read()
        state["threads"].insert(0, thread)
        self._write(state)
        self._compact()
        return thread

    def update(
        self,
        thread_id: str,
        *,
        title: str | None = None,
        detail: str | None = None,
        status: str | None = None,
        refs: list[str] | None = None,
        link: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        state = self.read()
        thread = next(
            (row for row in state["threads"] if row.get("id") == thread_id),
            None,
        )
        if thread is None:
            raise ValueError(f"work thread not found: {thread_id}")
        if title is not None:
            thread["title"] = _clean(title, "title", MAX_TITLE_CHARS)
        if detail is not None:
            thread["detail"] = _clean(
                detail, "detail", MAX_DETAIL_CHARS, allow_empty=True
            )
        if status is not None:
            if status not in WORK_STATUSES:
                raise ValueError("status must be open or done")
            thread["status"] = status
        if refs is not None:
            thread["refs"] = _refs(refs)
        if link is not None:
            thread["link"] = _link(link)
        thread["updated_at"] = _now()
        self._write(state)
        if thread.get("status") == "done":
            self._compact()
        return thread

    def close(self, thread_id: str) -> dict[str, Any]:
        return self.update(thread_id, status="done")

    def archive(self) -> dict[str, Any]:
        archived = self._compact()
        return {"archived": archived, "active": len(self.read()["threads"])}

    # ------------------------------------------------------------------
    # goal mirror
    # ------------------------------------------------------------------

    def mirror_goal(self, goal_id: str, title: str, detail: str) -> dict[str, Any]:
        """Keep one open goal thread mirroring the active goal."""
        state = self.read()
        for thread in state["threads"]:
            if (
                thread.get("kind") == "goal"
                and thread.get("status") == "open"
                and (thread.get("link") or {}).get("id") != goal_id
            ):
                thread["status"] = "done"
                thread["updated_at"] = _now()
        existing = next(
            (
                thread
                for thread in state["threads"]
                if thread.get("kind") == "goal"
                and (thread.get("link") or {}).get("id") == goal_id
            ),
            None,
        )
        if existing is not None:
            existing.update(
                {
                    "title": title[:MAX_TITLE_CHARS],
                    "detail": detail[:MAX_DETAIL_CHARS],
                    "status": "open",
                    "updated_at": _now(),
                }
            )
            self._write(state)
            return existing
        thread = {
            "id": f"wt-{uuid4().hex[:8]}",
            "kind": "goal",
            "title": title[:MAX_TITLE_CHARS],
            "detail": detail[:MAX_DETAIL_CHARS],
            "status": "open",
            "refs": [],
            "link": {"kind": "goal", "id": goal_id},
            "created_at": _now(),
            "updated_at": _now(),
        }
        state["threads"].insert(0, thread)
        self._write(state)
        return thread

    def close_goal(self, goal_id: str) -> None:
        state = self.read()
        changed = False
        for thread in state["threads"]:
            if (
                thread.get("kind") == "goal"
                and (thread.get("link") or {}).get("id") == goal_id
                and thread.get("status") == "open"
            ):
                thread["status"] = "done"
                thread["updated_at"] = _now()
                changed = True
        if changed:
            self._write(state)

    # ------------------------------------------------------------------
    # prompt
    # ------------------------------------------------------------------

    def prompt_section(self) -> str:
        state = self.read()
        open_threads = [
            thread for thread in state["threads"] if thread.get("status") == "open"
        ]
        if not open_threads:
            return ""
        goals = [thread for thread in open_threads if thread.get("kind") == "goal"]
        others = [thread for thread in open_threads if thread.get("kind") != "goal"]
        selected = [*goals, *others][:PROMPT_THREAD_LIMIT]
        lines = ["### Open work threads"]
        for thread in selected:
            detail = str(thread.get("detail") or "").replace("\n", " ").strip()
            if len(detail) > PROMPT_DETAIL_CHARS:
                detail = detail[: PROMPT_DETAIL_CHARS - 1] + "…"
            suffix = f" — {detail}" if detail else ""
            link = thread.get("link")
            linked = ""
            if isinstance(link, dict):
                linked = f" [{link.get('kind')}:{link.get('id')}]"
            title = str(thread.get("title") or "")
            if len(title) > MAX_TITLE_CHARS:
                title = title[: MAX_TITLE_CHARS - 1] + "…"
            lines.append(
                f"- {thread.get('id')} [{thread.get('kind')}] {title}{linked}{suffix}"
            )
        if len(open_threads) > len(selected):
            lines.append(f"- … {len(open_threads) - len(selected)} more open")
        return "\n".join(lines)

    # ------------------------------------------------------------------
    # compaction
    # ------------------------------------------------------------------

    def _compact(self) -> int:
        state = self.read()
        threads = state["threads"]
        open_threads = [t for t in threads if t.get("status") == "open"]
        done = [t for t in threads if t.get("status") != "open"]
        open_goals = [t for t in open_threads if t.get("kind") == "goal"]
        other_open = [t for t in open_threads if t.get("kind") != "goal"]
        kept_open = [*open_goals, *other_open[: max(0, MAX_THREADS - len(open_goals))]]
        kept_done = done[: max(0, MAX_THREADS - len(kept_open))]
        kept_ids = {str(t.get("id")) for t in [*kept_open, *kept_done] if t.get("id")}
        kept = [t for t in threads if str(t.get("id")) in kept_ids]
        archived = [t for t in threads if str(t.get("id")) not in kept_ids]
        if not archived:
            return 0
        state["threads"] = kept
        self._archive(archived)
        self._write(state)
        return len(archived)

    # ------------------------------------------------------------------
    # helpers
    # ------------------------------------------------------------------

    @staticmethod
    def _atomic_write(path: Path, text: str) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        temporary = path.with_name(f"{path.name}.tmp")
        temporary.write_text(text, encoding="utf-8")
        os.replace(temporary, path)


def _clean(value: str, field: str, limit: int, *, allow_empty: bool = False) -> str:
    text = " ".join(value.replace("\r\n", "\n").splitlines()).strip()
    if not text and not allow_empty:
        raise ValueError(f"{field} must not be empty")
    if len(text) > limit:
        raise ValueError(f"{field} must be at most {limit} characters")
    return text


def _refs(value: list[str] | None) -> list[str]:
    result = [
        _clean(str(item), "ref", MAX_REF_CHARS)
        for item in value or []
        if str(item).strip()
    ]
    return list(dict.fromkeys(result))[:MAX_REFS]


def _link(value: dict[str, Any]) -> dict[str, Any]:
    kind = str(value.get("kind") or "")
    if kind not in WORK_LINK_KINDS:
        raise ValueError(f"link kind must be one of: {', '.join(WORK_LINK_KINDS)}")
    result = {
        "kind": kind,
        "id": _clean(str(value.get("id") or ""), "link id", MAX_REF_CHARS),
    }
    sub = str(value.get("sub") or "").strip()
    if sub:
        result["sub"] = sub
    return result


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


__all__ = ["WORK_THREAD_KINDS", "WorkStateStore"]
