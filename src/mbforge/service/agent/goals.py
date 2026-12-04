"""The living goal contract and its web events.

Reuses the old goal tool's definition (id/title/objective/requirements/
constraints/non_goals/status) and the frontend's existing ``GoalCard`` contract.
The Python store persists goals in one JSON file and returns the exact payload
the host turns into a ``goal`` event.
"""

from __future__ import annotations

import json
import os
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import uuid4

REQUIREMENT_STATUSES = ("pending", "doing", "done", "blocked")
GOAL_STATUSES = ("active", "paused")

MAX_TITLE_CHARS = 160
MAX_OBJECTIVE_CHARS = 4_000
MAX_REQUIREMENT_CHARS = 400
MAX_LIST_ITEMS = 20
MAX_ITEM_CHARS = 400


class GoalStore:
    """One active goal plus its history, in a single readable JSON file."""

    def __init__(self, path: Path) -> None:
        self.path = path

    # ------------------------------------------------------------------
    # io
    # ------------------------------------------------------------------

    def _read(self) -> dict[str, Any]:
        if not self.path.exists():
            return {"version": 1, "active_id": None, "goals": []}
        try:
            value = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {"version": 1, "active_id": None, "goals": []}
        if not isinstance(value, dict):
            return {"version": 1, "active_id": None, "goals": []}
        goals = value.get("goals")
        return {
            "version": 1,
            "active_id": value.get("active_id"),
            "goals": [goal for goal in goals if isinstance(goal, dict)]
            if isinstance(goals, list)
            else [],
        }

    def _write(self, state: dict[str, Any]) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        temporary = self.path.with_name(f"{self.path.name}.tmp")
        temporary.write_text(
            json.dumps(state, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
        os.replace(temporary, self.path)

    # ------------------------------------------------------------------
    # actions
    # ------------------------------------------------------------------

    def active(self) -> dict[str, Any] | None:
        state = self._read()
        active_id = state.get("active_id")
        if not active_id:
            return None
        return next(
            (goal for goal in state["goals"] if goal.get("id") == active_id),
            None,
        )

    def begin(
        self,
        *,
        objective: str,
        title: str | None = None,
        requirements: list[Any] | None = None,
        constraints: list[str] | None = None,
        non_goals: list[str] | None = None,
    ) -> dict[str, Any]:
        state = self._read()
        for goal in state["goals"]:
            if goal.get("id") == state.get("active_id"):
                goal["status"] = "paused"
                goal["updated_at"] = _now()
        goal = {
            "id": f"g-{uuid4().hex[:8]}",
            "title": _text(title, MAX_TITLE_CHARS) or _text(objective, 60),
            "objective": _required(objective, "objective", MAX_OBJECTIVE_CHARS),
            "requirements": _requirements(requirements),
            "constraints": _strings(constraints, MAX_LIST_ITEMS, MAX_ITEM_CHARS),
            "non_goals": _strings(non_goals, MAX_LIST_ITEMS, MAX_ITEM_CHARS),
            "status": "active",
            "created_at": _now(),
            "updated_at": _now(),
        }
        state["goals"].insert(0, goal)
        state["goals"] = state["goals"][:20]
        state["active_id"] = goal["id"]
        self._write(state)
        return goal

    def update(
        self,
        goal_id: str | None = None,
        *,
        title: str | None = None,
        objective: str | None = None,
        status: str | None = None,
        constraints: list[str] | None = None,
        non_goals: list[str] | None = None,
    ) -> dict[str, Any]:
        state, goal = self._current(goal_id)
        if title is not None:
            goal["title"] = _required(title, "title", MAX_TITLE_CHARS)
        if objective is not None:
            goal["objective"] = _required(objective, "objective", MAX_OBJECTIVE_CHARS)
        if status is not None:
            if status not in GOAL_STATUSES:
                raise ValueError("status must be active or paused")
            goal["status"] = status
            # A paused goal remains the active one so it can be resumed and
            # still appears in /state and the goal card.
            state["active_id"] = goal["id"]
        if constraints is not None:
            goal["constraints"] = _strings(constraints, MAX_LIST_ITEMS, MAX_ITEM_CHARS)
        if non_goals is not None:
            goal["non_goals"] = _strings(non_goals, MAX_LIST_ITEMS, MAX_ITEM_CHARS)
        goal["updated_at"] = _now()
        self._write(state)
        return goal

    def progress(
        self, goal_id: str | None = None, requirements: list[Any] | None = None
    ) -> tuple[dict[str, Any], list[dict[str, Any]]]:
        state, goal = self._current(goal_id)
        updates = _requirements(requirements)
        if not updates:
            raise ValueError("progress requires at least one requirement")
        by_id = {item["id"]: item for item in goal["requirements"]}
        for update in updates:
            existing = by_id.get(update["id"])
            if existing is not None:
                existing.update(update)
            else:
                goal["requirements"].append(update)
                by_id[update["id"]] = update
        goal["updated_at"] = _now()
        self._write(state)
        return goal, updates

    def complete(
        self,
        goal_id: str | None = None,
        *,
        summary: str | None = None,
        verification: list[str] | None = None,
        risks: list[str] | None = None,
        unmet: list[str] | None = None,
    ) -> dict[str, Any]:
        state, goal = self._current(goal_id)
        state["active_id"] = None
        goal["completed_at"] = _now()
        goal["updated_at"] = _now()
        goal["summary"] = _text(summary, MAX_OBJECTIVE_CHARS)
        goal["verification"] = _strings(verification, MAX_LIST_ITEMS, MAX_ITEM_CHARS)
        goal["risks"] = _strings(risks, MAX_LIST_ITEMS, MAX_ITEM_CHARS)
        goal["unmet"] = (
            _strings(unmet, MAX_LIST_ITEMS, MAX_ITEM_CHARS)
            if unmet is not None
            else [
                item["text"]
                for item in goal["requirements"]
                if item.get("status") != "done"
            ]
        )
        self._write(state)
        return goal

    def cancel(
        self, goal_id: str | None = None, *, reason: str | None = None
    ) -> dict[str, Any]:
        state, goal = self._current(goal_id)
        state["active_id"] = None
        goal["cancelled_at"] = _now()
        goal["updated_at"] = _now()
        goal["cancel_reason"] = _text(reason, MAX_OBJECTIVE_CHARS)
        self._write(state)
        return goal

    def _current(self, goal_id: str | None) -> tuple[dict[str, Any], dict[str, Any]]:
        state = self._read()
        target = goal_id or state.get("active_id")
        if not target:
            raise ValueError("there is no active goal; call goal action=begin first")
        goal = next((item for item in state["goals"] if item.get("id") == target), None)
        if goal is None:
            raise ValueError(f"goal not found: {target}")
        return state, goal

    # ------------------------------------------------------------------
    # prompts / events
    # ------------------------------------------------------------------

    def prompt_section(self) -> str:
        goal = self.active()
        if goal is None:
            return ""
        done = sum(
            1 for item in goal.get("requirements") or [] if item.get("status") == "done"
        )
        lines = [
            "## Active goal contract",
            "",
            f"Goal {goal['id']}: {goal['title']}"
            + (" (paused)" if goal.get("status") == "paused" else ""),
            f"Objective: {goal['objective']}",
        ]
        requirements = goal.get("requirements") or []
        if requirements:
            lines.append(f"Requirements ({done}/{len(requirements)} done):")
            for item in requirements:
                evidence = (
                    f" (evidence: {item['evidence']})" if item.get("evidence") else ""
                )
                note = f" — {item['note']}" if item.get("note") else ""
                lines.append(
                    f"- [{item.get('status', 'pending')}] "
                    f"{item.get('id')}: {item.get('text')}{evidence}{note}"
                )
        else:
            lines.append(
                "Requirements: none yet — decompose the objective with "
                "goal action=progress."
            )
        if goal.get("constraints"):
            lines.append("Constraints:")
            lines.extend(f"- {item}" for item in goal["constraints"])
        if goal.get("non_goals"):
            lines.append("Non-goals:")
            lines.extend(f"- {item}" for item in goal["non_goals"])
        return "\n".join(lines)

    def event(
        self,
        action: str,
        goal: dict[str, Any] | None = None,
        *,
        requirements: list[dict[str, Any]] | None = None,
        summary: str | None = None,
        verification: list[str] | None = None,
        risks: list[str] | None = None,
        unmet: list[str] | None = None,
        reason: str | None = None,
    ) -> dict[str, Any]:
        payload: dict[str, Any] = {"action": action, "goal_id": (goal or {}).get("id")}
        if goal is not None:
            payload["goal"] = snapshot(goal)
        if requirements is not None:
            payload["requirements"] = requirements
        if summary is not None:
            payload["summary"] = summary
        if verification is not None:
            payload["verification"] = verification
        if risks is not None:
            payload["risks"] = risks
        if unmet is not None:
            payload["unmet"] = unmet
        if reason is not None:
            payload["reason"] = reason
        return payload


def snapshot(goal: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": goal["id"],
        "title": goal["title"],
        "objective": goal.get("objective"),
        "status": "paused" if goal.get("status") == "paused" else "active",
        "requirements": [
            {
                "id": item.get("id", f"r{index + 1}"),
                "text": item.get("text", ""),
                "status": item.get("status", "pending"),
                **({"evidence": item["evidence"]} if item.get("evidence") else {}),
                **({"note": item["note"]} if item.get("note") else {}),
            }
            for index, item in enumerate(goal.get("requirements") or [])
        ],
        "constraints": list(goal.get("constraints") or []),
        "non_goals": list(goal.get("non_goals") or []),
        "created_at": goal.get("created_at"),
    }


def _requirements(value: list[Any] | None) -> list[dict[str, Any]]:
    result: list[dict[str, Any]] = []
    for index, item in enumerate(value or []):
        if isinstance(item, str):
            text = item.strip()
            if text:
                result.append(
                    {
                        "id": f"r{index + 1}",
                        "text": text[:MAX_REQUIREMENT_CHARS],
                        "status": "pending",
                    }
                )
            continue
        if not isinstance(item, dict):
            continue
        text = str(item.get("text") or "").strip()
        if not text:
            continue
        status = str(item.get("status") or "pending")
        if status not in REQUIREMENT_STATUSES:
            status = "pending"
        row: dict[str, Any] = {
            "id": str(item.get("id") or f"r{index + 1}"),
            "text": text[:MAX_REQUIREMENT_CHARS],
            "status": status,
        }
        if item.get("evidence"):
            row["evidence"] = str(item["evidence"])[:MAX_ITEM_CHARS]
        if item.get("note"):
            row["note"] = str(item["note"])[:MAX_ITEM_CHARS]
        result.append(row)
    return result


def _strings(value: list[str] | None, limit: int, chars: int) -> list[str]:
    return [str(item).strip()[:chars] for item in value or [] if str(item).strip()][
        :limit
    ]


def _text(value: str | None, limit: int) -> str | None:
    if value is None:
        return None
    text = value.strip()
    return text[:limit] if text else None


def _required(value: str, field: str, limit: int) -> str:
    text = value.strip()
    if not text:
        raise ValueError(f"{field} must not be empty")
    if len(text) > limit:
        raise ValueError(f"{field} must be at most {limit} characters")
    return text


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


__all__ = ["GoalStore", "snapshot"]
