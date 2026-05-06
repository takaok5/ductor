"""Track in-flight CLI turns for crash recovery.

Persists the currently running foreground turn per chat so it can be
recovered after a crash or restart.  Uses the same atomic JSON utilities
as the rest of the infra layer.
"""

from __future__ import annotations

import logging
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from ductor_bot.infra.json_store import atomic_json_save, load_json

logger = logging.getLogger(__name__)


@dataclass(slots=True)
class InflightTurn:
    """State of a single in-flight CLI turn."""

    chat_id: int
    provider: str
    model: str
    session_id: str
    prompt_preview: str
    started_at: str
    is_recovery: bool
    path: str  # "normal" | "background"
    transport: str = "tg"
    topic_id: int | None = None
    provider_session_id: str = ""
    repo_path: str = ""
    repo_id: str = ""
    scope_id: str = ""
    legacy_scope: bool = False


def _optional_int(value: object) -> int | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, str) and value.strip():
        try:
            return int(value)
        except ValueError:
            return None
    return None


def _str_value(value: object, *, default: str = "") -> str:
    return value if isinstance(value, str) else default


def _entry_chat_id(entry: object) -> int | None:
    if not isinstance(entry, dict):
        return None
    value = entry.get("chat_id")
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, str) and value.strip():
        try:
            return int(value)
        except ValueError:
            return None
    return None


def _turn_from_dict(data: dict[str, Any]) -> InflightTurn:
    """Reconstruct an InflightTurn from a JSON dict."""
    scope_id = _str_value(data.get("scope_id"))
    return InflightTurn(
        chat_id=int(data.get("chat_id", 0)),
        provider=str(data.get("provider", "")),
        model=str(data.get("model", "")),
        session_id=str(data.get("session_id", "")),
        prompt_preview=str(data.get("prompt_preview", "")),
        started_at=str(data.get("started_at", "")),
        is_recovery=bool(data.get("is_recovery", False)),
        path=str(data.get("path", "normal")),
        transport=_str_value(data.get("transport"), default="tg"),
        topic_id=_optional_int(data.get("topic_id")),
        provider_session_id=_str_value(data.get("provider_session_id")),
        repo_path=_str_value(data.get("repo_path")),
        repo_id=_str_value(data.get("repo_id")),
        scope_id=scope_id,
        legacy_scope=bool(data.get("legacy_scope", not scope_id)),
    )


class InflightTracker:
    """Write/remove inflight state atomically for crash recovery."""

    def __init__(self, path: Path) -> None:
        self._path = path

    def begin(self, turn: InflightTurn) -> None:
        """Mark a turn as in-flight (atomic write)."""
        data = self._load_raw()
        data[turn.scope_id or str(turn.chat_id)] = asdict(turn)
        atomic_json_save(self._path, {"turns": data})

    def complete(self, chat_id: int) -> None:
        """Remove completed turns for a chat (atomic write)."""
        data = self._load_raw()
        keys = [
            key
            for key, entry in data.items()
            if key == str(chat_id) or _entry_chat_id(entry) == chat_id
        ]
        if not keys:
            return
        for key in keys:
            del data[key]
        self._save_or_unlink(data)

    def complete_scope(self, scope_id: str) -> None:
        """Remove a completed scoped turn without touching sibling scopes."""
        if not scope_id:
            return
        data = self._load_raw()
        keys = [
            key
            for key, entry in data.items()
            if key == scope_id or (isinstance(entry, dict) and entry.get("scope_id") == scope_id)
        ]
        if not keys:
            return
        for key in keys:
            del data[key]
        self._save_or_unlink(data)

    def has_scope(self, scope_id: str) -> bool:
        """Return True when an in-flight turn exists for *scope_id*."""
        if not scope_id:
            return False
        data = self._load_raw()
        return any(
            key == scope_id or (isinstance(entry, dict) and entry.get("scope_id") == scope_id)
            for key, entry in data.items()
        )

    def load_interrupted(self, *, max_age_seconds: float) -> list[InflightTurn]:
        """Load turns that were in-flight at last shutdown.

        Filters:
        - ``is_recovery=True`` entries are never recovered (no infinite loops)
        - Entries older than *max_age_seconds* are dropped
        """
        data = self._load_raw()
        now = datetime.now(UTC)
        result: list[InflightTurn] = []
        for entry in data.values():
            turn = _turn_from_dict(entry)
            if turn.is_recovery:
                continue
            if turn.chat_id <= 0:
                continue
            try:
                started = datetime.fromisoformat(turn.started_at)
                if started.tzinfo is None:
                    started = started.replace(tzinfo=UTC)
                age = (now - started).total_seconds()
                if age > max_age_seconds:
                    continue
            except (ValueError, TypeError):
                continue
            result.append(turn)
        return result

    def clear(self) -> None:
        """Remove the inflight file entirely."""
        self._path.unlink(missing_ok=True)

    def _save_or_unlink(self, data: dict[str, Any]) -> None:
        if data:
            atomic_json_save(self._path, {"turns": data})
        else:
            self._path.unlink(missing_ok=True)

    def _load_raw(self) -> dict[str, Any]:
        """Load the raw turns dict from disk."""
        raw = load_json(self._path)
        if raw is None:
            return {}
        turns = raw.get("turns")
        if not isinstance(turns, dict):
            return {}
        return dict(turns)
