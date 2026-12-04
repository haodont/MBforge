"""The one durable conversation for the Python agent.

A single ``conversation.json`` holds the PydanticAI message history the model
sees next to the workbench metadata (title/model/provider). Subagents and
research workers use their own temporary store; they are not conversations the
user can switch to. ``migrate_legacy`` imports the newest non-empty file from the
old ``agent/sessions/`` layout once and archives the rest.
"""

from __future__ import annotations

import json
import os
import shutil
import uuid
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path

from pydantic_ai.messages import ModelMessage, ModelMessagesTypeAdapter

#: The fixed filename under ``{library_root}/agent``.
CONVERSATION_FILENAME = "conversation.json"
LEGACY_SESSIONS_DIR = "sessions"


@dataclass
class Session:
    """The active conversation: one id, one history, one file."""

    session_id: str
    path: Path
    title: str
    created_at: str
    updated_at: str
    model: str
    provider: str
    history: list[ModelMessage] = field(default_factory=list)


class ConversationStore:
    """Load, save and migrate the single conversation file."""

    def __init__(self, path: Path) -> None:
        self.path = path

    def load(self) -> Session | None:
        if not self.path.is_file():
            return None
        return _read_session(self.path)

    def save(self, session: Session) -> None:
        session.path = self.path
        session.updated_at = _now()
        payload = {
            "version": 2,
            "session_id": session.session_id,
            "title": session.title,
            "created_at": session.created_at,
            "updated_at": session.updated_at,
            "model": session.model,
            "provider": session.provider,
            "history": json.loads(
                ModelMessagesTypeAdapter.dump_json(session.history).decode("utf-8")
            ),
        }
        _atomic_write(
            self.path,
            json.dumps(payload, ensure_ascii=False, indent=2) + "\n",
        )

    def load_or_create(self, *, title: str, model: str, provider: str) -> Session:
        existing = self.load()
        if existing is not None:
            return existing
        now = _now()
        session = Session(
            session_id=_new_id(),
            path=self.path,
            title=title,
            created_at=now,
            updated_at=now,
            model=model,
            provider=provider,
        )
        self.save(session)
        return session

    def quarantine(self) -> Path | None:
        """Move a corrupt conversation aside so a fresh one can be created."""
        if not self.path.is_file():
            return None
        target = self.path.with_name(
            f"{self.path.stem}.corrupt-{datetime.now(UTC).strftime('%Y%m%dT%H%M%S')}.json"
        )
        try:
            os.replace(self.path, target)
        except OSError:
            return None
        return target

    def migrate_legacy(self, sessions_dir: Path) -> bool:
        """Import the newest non-empty legacy session and archive the rest.

        Returns ``True`` when a conversation was written. A missing conversation
        plus a legacy directory is the only time this runs; a second call is a
        no-op. Empty legacy files are archived, not imported.
        """
        if self.path.exists() or not sessions_dir.is_dir():
            return False
        legacy = sorted(
            sessions_dir.glob("*.json"),
            key=lambda path: path.stat().st_mtime,
            reverse=True,
        )
        if not legacy:
            return False

        chosen: Session | None = None
        for path in legacy:
            try:
                candidate = _read_session(path)
            except (OSError, ValueError):
                continue
            if candidate.history:
                chosen = candidate
                break
        if chosen is None:
            return False

        chosen.path = self.path
        self.save(chosen)
        archive = self.path.parent / "archive" / "legacy-sessions"
        archive.mkdir(parents=True, exist_ok=True)
        for path in legacy:
            try:
                shutil.move(str(path), archive / path.name)
            except OSError:
                continue
        return True


def _read_session(path: Path) -> Session:
    payload = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(payload, dict):
        msg = f"conversation file has an invalid shape: {path}"
        raise ValueError(msg)
    history = ModelMessagesTypeAdapter.validate_python(payload.get("history") or [])
    return Session(
        session_id=str(payload.get("session_id") or path.stem),
        path=path,
        title=str(payload.get("title") or "New conversation"),
        created_at=str(payload.get("created_at") or ""),
        updated_at=str(payload.get("updated_at") or ""),
        model=str(payload.get("model") or ""),
        provider=str(payload.get("provider") or ""),
        history=list(history),
    )


def _new_id() -> str:
    return f"{datetime.now(UTC).strftime('%Y%m%dT%H%M%S')}-{uuid.uuid4().hex[:8]}"


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def _atomic_write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f"{path.name}.tmp")
    temporary.write_text(text, encoding="utf-8")
    os.replace(temporary, path)


__all__ = [
    "CONVERSATION_FILENAME",
    "LEGACY_SESSIONS_DIR",
    "ConversationStore",
    "Session",
]
