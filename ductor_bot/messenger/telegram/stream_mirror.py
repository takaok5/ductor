"""Realtime stream mirror consumed by Lunel double-control mode."""

from __future__ import annotations

import logging
import secrets
from collections.abc import Callable, Mapping
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from ductor_bot.infra.json_store import atomic_json_save, load_json
from ductor_bot.session.key import SessionKey
from ductor_bot.session.scope import ScopeKey
from ductor_bot.text.response_format import split_tool_label

logger = logging.getLogger(__name__)

MIRROR_FILENAME = "stream_mirror.json"
MIRROR_INDEX_FILENAME = "stream_mirror_index.json"
MIRROR_DIRNAME = "stream_mirrors"


def _utc_now() -> str:
    return datetime.now(UTC).isoformat()


def _as_mapping(value: object) -> Mapping[str, object]:
    return value if isinstance(value, Mapping) else {}


def _as_str(value: object) -> str:
    return value if isinstance(value, str) else ""


def _as_int(value: object) -> int | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, str):
        try:
            return int(value)
        except ValueError:
            return None
    return None


def resolve_codex_session_id(ductor_home: Path, key: SessionKey) -> str:
    """Resolve the active Codex session ID for a Telegram chat/topic."""
    return _session_id_from_inflight(ductor_home, key) or _session_id_from_sessions(ductor_home, key)


def _session_id_from_inflight(ductor_home: Path, key: SessionKey) -> str:
    raw = load_json(ductor_home / "inflight_turns.json")
    turns = _as_mapping(raw).get("turns")
    fallback = ""
    for value in _as_mapping(turns).values():
        turn = _as_mapping(value)
        if _as_int(turn.get("chat_id")) != key.chat_id:
            continue
        if _as_str(turn.get("provider")).lower() != "codex":
            continue
        session_id = _as_str(turn.get("session_id")).strip()
        if session_id:
            turn_topic_id = _as_int(turn.get("topic_id"))
            if turn_topic_id == key.topic_id:
                return session_id
            if key.topic_id is None and turn.get("topic_id") is None:
                return session_id
            if key.topic_id is None:
                fallback = fallback or session_id
    return fallback


def _session_id_from_sessions(ductor_home: Path, key: SessionKey) -> str:
    raw = load_json(ductor_home / "sessions.json")
    fallback = ""
    for value in _as_mapping(raw).values():
        record = _as_mapping(value)
        if _as_int(record.get("chat_id")) != key.chat_id:
            continue
        provider_sessions = _as_mapping(record.get("provider_sessions"))
        codex = _as_mapping(provider_sessions.get("codex"))
        session_id = _as_str(codex.get("session_id")).strip()
        if not session_id:
            continue
        record_topic_id = _as_int(record.get("topic_id"))
        if record_topic_id == key.topic_id:
            return session_id
        if key.topic_id is None and record.get("topic_id") is None:
            return session_id
        if key.topic_id is None:
            fallback = fallback or session_id
    return fallback


class StreamMirror:
    """Persist the latest visible streaming state to one atomic JSON file."""

    def __init__(  # noqa: PLR0913
        self,
        path: Path,
        *,
        key: SessionKey,
        input_message_id: int,
        prompt: str,
        provider: str,
        model: str,
        session_id: str = "",
        session_id_resolver: Callable[[], str] | None = None,
        run_id: str | None = None,
        scope: ScopeKey | None = None,
        legacy_path: Path | None = None,
        index_path: Path | None = None,
    ) -> None:
        self._path = path
        self._key = key
        self._scope = scope
        self._legacy_path = legacy_path
        self._index_path = index_path
        self._input_message_id = input_message_id
        self._prompt = prompt
        self._provider = provider
        self._model = model
        self._session_id = session_id
        self._session_id_resolver = session_id_resolver
        self._run_id = run_id or secrets.token_hex(4)
        self._started_at = _utc_now()
        self._text_parts: list[str] = []
        self._tools: list[dict[str, str]] = []
        self._sequence = 0
        self._status = "running"
        self._last_tool = ""
        self._last_system = ""
        self._last_reasoning = ""
        self._finished = False

    @property
    def finished(self) -> bool:
        return self._finished

    @property
    def has_text(self) -> bool:
        return bool("".join(self._text_parts).strip())

    def begin(self) -> None:
        self._write("running")

    def append_text(self, chunk: str) -> None:
        if not chunk:
            return
        self._text_parts.append(chunk)
        self._write("running")

    def mark_tool(self, tool_name: str) -> None:
        label = tool_name.strip()
        if not label:
            return
        self._last_tool = label
        display_name, detail = split_tool_label(label)
        entry = {
            "id": f"tool-{len(self._tools) + 1}",
            "name": display_name,
            "state": "running",
        }
        if display_name == "Shell" and detail:
            entry["kind"] = "shell"
            entry["command"] = detail
            entry["detail"] = detail
        elif display_name == "Worker" and detail:
            entry["kind"] = "worker"
            entry["agent"] = detail
            entry["detail"] = detail
        last = self._tools[-1] if self._tools else {}
        if last.get("name") != display_name or last.get("detail", "") != detail:
            self._tools.append(entry)
        self._write("running")

    def mark_system(self, status: str) -> None:
        self._last_system = status
        self._write("running")

    def mark_reasoning(self, delta: str) -> None:
        if not delta.strip():
            return
        self._last_reasoning = delta[-500:]
        self._write("running")

    def mark_waiting_for_input(self) -> None:
        self._write("waiting_for_input")

    def complete(self, final_text: str = "") -> None:
        if not self.has_text and final_text:
            self._text_parts.append(final_text)
        self._finish_tools("completed")
        self._finished = True
        self._write("completed")

    def cancel(self) -> None:
        if self._finished:
            return
        self._finish_tools("cancelled")
        self._finished = True
        self._write("cancelled")

    def _finish_tools(self, state: str) -> None:
        for tool in self._tools:
            if tool.get("state") == "running":
                tool["state"] = state

    def _write(self, status: str) -> None:
        self._status = status
        if not self._session_id and self._session_id_resolver is not None:
            try:
                self._session_id = self._session_id_resolver()
            except OSError:
                logger.debug("StreamMirror: session resolver failed", exc_info=True)
        self._sequence += 1
        updated_at = _utc_now()
        payload: dict[str, Any] = {
            "version": 1,
            "status": self._status,
            "sequence": self._sequence,
            "updated_at": updated_at,
            "started_at": self._started_at,
            "chat_id": self._key.chat_id,
            "topic_id": self._key.topic_id,
            "input_message_id": self._input_message_id,
            "message_id": self._message_id(),
            "provider": self._provider,
            "model": self._model,
            "session_id": self._session_id,
            "prompt_preview": self._prompt[:200],
            "text": "".join(self._text_parts),
            "last_tool": self._last_tool,
            "tools": [dict(tool) for tool in self._tools],
            "last_system": self._last_system,
            "last_reasoning": self._last_reasoning,
        }
        if self._scope is not None:
            payload["scope_id"] = self._scope.slug
            payload["scope"] = self._scope.to_dict()
            payload["mirror_path"] = str(self._path)
        try:
            atomic_json_save(self._path, payload)
            if self._legacy_path is not None and self._legacy_path != self._path:
                atomic_json_save(self._legacy_path, payload)
            self._write_index(payload, updated_at)
        except OSError:
            logger.debug("StreamMirror: write failed path=%s", self._path, exc_info=True)

    def _write_index(self, payload: dict[str, Any], updated_at: str) -> None:
        if self._scope is None or self._index_path is None:
            return
        raw = load_json(self._index_path) or {}
        mirrors_raw = raw.get("mirrors")
        mirrors: dict[str, Any] = dict(mirrors_raw) if isinstance(mirrors_raw, dict) else {}
        scope_id = self._scope.slug
        mirrors[scope_id] = {
            "scope_id": scope_id,
            "chat_id": self._scope.chat_id,
            "topic_id": self._scope.topic_id,
            "repo_path": self._scope.repo_path,
            "repo_id": self._scope.repo_id,
            "provider": self._provider,
            "model": self._model,
            "session_id": self._session_id,
            "status": self._status,
            "updated_at": updated_at,
            "started_at": self._started_at,
            "path": str(self._path),
            "message_id": payload["message_id"],
            "prompt_preview": payload["prompt_preview"],
            "last_tool": self._last_tool,
            "tool_count": len(self._tools),
        }
        atomic_json_save(
            self._index_path,
            {
                "version": 1,
                "updated_at": updated_at,
                "latest_scope_id": scope_id,
                "latest_path": str(self._path),
                "mirrors": mirrors,
            },
        )

    def _message_id(self) -> str:
        topic = self._key.topic_id if self._key.topic_id is not None else 0
        return f"ductor:{self._key.chat_id}:{topic}:{self._input_message_id}:{self._run_id}"


def create_stream_mirror(
    orchestrator: Any,
    key: SessionKey,
    *,
    input_message_id: int,
    prompt: str,
) -> StreamMirror | None:
    """Create a mirror for Codex streaming turns; return None for other providers."""
    config = getattr(orchestrator, "config", None)
    provider = _as_str(getattr(config, "provider", "")).strip().lower()
    if provider != "codex":
        return None
    paths = getattr(orchestrator, "paths", None)
    ductor_home = getattr(paths, "ductor_home", None)
    if not isinstance(ductor_home, Path):
        return None
    model = _as_str(getattr(config, "model", ""))

    def _resolve() -> str:
        return resolve_codex_session_id(ductor_home, key)

    session_id = _resolve()
    scope = _scope_from_orchestrator(orchestrator, key, session_id)
    session_id = session_id or scope.provider_session_id
    mirror_path = ductor_home / MIRROR_DIRNAME / f"{scope.slug}.json"
    return StreamMirror(
        mirror_path,
        key=key,
        input_message_id=input_message_id,
        prompt=prompt,
        provider=provider,
        model=model,
        session_id=session_id,
        session_id_resolver=_resolve,
        scope=scope,
        legacy_path=ductor_home / MIRROR_FILENAME,
        index_path=ductor_home / MIRROR_INDEX_FILENAME,
    )


def _scope_from_orchestrator(orchestrator: Any, key: SessionKey, session_id: str) -> ScopeKey:
    sessions = getattr(orchestrator, "_sessions", None)
    peek_active = getattr(sessions, "peek_active", None)
    if callable(peek_active):
        session = peek_active(key)
        if session is not None:
            scope = ScopeKey.from_session_data(session)
            if scope.provider_session_id or not session_id:
                return scope
            return ScopeKey.from_session_key(
                key,
                provider_session_id=session_id,
                repo_path=scope.repo_path,
                repo_id=scope.repo_id,
            )
    return ScopeKey.from_session_key(key, provider_session_id=session_id)
