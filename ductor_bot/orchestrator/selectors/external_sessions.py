"""Best-effort discovery of provider sessions opened outside the bot."""

from __future__ import annotations

import asyncio
import json
import os
import re
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any

_SESSION_RE = re.compile(
    r"\b[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\b",
    re.IGNORECASE,
)
_REMOTE_RE = re.compile(r"['\"]?--remote['\"]?(?:=|\s+)['\"]?(ws://[^'\"\s]+)", re.IGNORECASE)
_PROCESS_TIMEOUT_SECONDS = 4


@dataclass(slots=True, frozen=True)
class ExternalSessionSuggestion:
    provider: str
    session_id: str
    cwd: str | None = None
    model: str | None = None
    pid: int | None = None
    source: str = "running"
    remote: bool = False
    remote_url: str | None = None
    updated_at: float = 0.0


@dataclass(slots=True, frozen=True)
class CodexSessionPreview:
    session_id: str
    title: str
    last_role: str
    last_message: str
    cwd: str | None = None
    model: str | None = None
    updated_at: float = 0.0


async def discover_external_sessions(
    *,
    current_repo_path: str | None = None,
    limit: int = 8,
) -> list[ExternalSessionSuggestion]:
    """Return attachable sessions currently visible from the host OS."""
    suggestions = await asyncio.to_thread(_discover_running_codex_sessions)
    running_ids = {item.session_id for item in suggestions}
    history = await asyncio.to_thread(_discover_recent_codex_sessions, running_ids, limit * 3)
    suggestions.extend(history)
    return _sort_suggestions(suggestions, current_repo_path=current_repo_path)[:limit]


async def find_external_session(
    *,
    provider: str,
    session_id: str,
    current_repo_path: str | None = None,
    require_remote: bool = False,
) -> ExternalSessionSuggestion | None:
    """Find a running external session matching provider/session id."""
    if provider != "codex":
        return None
    suggestions = await discover_external_sessions(
        current_repo_path=current_repo_path,
        limit=20,
    )
    return next(
        (
            item
            for item in suggestions
            if item.provider == provider and item.session_id == session_id
            and (not require_remote or item.remote)
        ),
        None,
    )


async def adopt_codex_remote_backend(
    suggestion: ExternalSessionSuggestion | None,
    *,
    provider_process_scope_id: str = "",
) -> None:
    """Point the scoped Codex app-server client at a visible remote terminal backend."""
    if suggestion is None or suggestion.provider != "codex" or not suggestion.remote_url:
        return
    from ductor_bot.cli.codex_app_server import get_scoped_codex_app_server_manager

    await get_scoped_codex_app_server_manager(provider_process_scope_id).adopt_external(
        suggestion.remote_url
    )


def read_codex_session_preview(session_id: str) -> CodexSessionPreview | None:
    """Return a compact preview for a Codex session file."""
    session_file = _find_codex_session_file(session_id)
    if session_file is None:
        return None
    meta = _read_codex_session_file_meta(session_file)
    title = ""
    last_role = ""
    last_message = ""
    try:
        with session_file.open("r", encoding="utf-8", errors="replace") as handle:
            for line in handle:
                message = _message_from_session_line(line)
                if message is None:
                    continue
                role, text = message
                if not title and role == "user":
                    title = _compact_title(text)
                last_role = role
                last_message = _compact_body(text)
    except OSError:
        return None
    return CodexSessionPreview(
        session_id=session_id,
        title=title or _short_id(session_id),
        last_role=last_role or "unknown",
        last_message=last_message or "No readable message found.",
        cwd=_str_or_none(meta.get("cwd")),
        model=_str_or_none(meta.get("model")),
        updated_at=float(meta.get("updated_at") or 0.0),
    )


def _sort_suggestions(
    suggestions: list[ExternalSessionSuggestion],
    *,
    current_repo_path: str | None,
) -> list[ExternalSessionSuggestion]:
    current_key = _path_key(current_repo_path)

    def key(item: ExternalSessionSuggestion) -> tuple[int, int, float, str]:
        same_repo = current_key is not None and _path_key(item.cwd) == current_key
        return (0 if same_repo else 1, _source_priority(item), -item.updated_at, item.session_id)

    return sorted(suggestions, key=key)


def _source_priority(item: ExternalSessionSuggestion) -> int:
    if item.source == "running" and item.remote:
        return 0
    if item.source == "running":
        return 1
    return 2


def _path_key(value: str | None) -> str | None:
    if not value:
        return None
    try:
        return str(Path(value).expanduser().resolve()).casefold()
    except OSError:
        return str(Path(value).expanduser()).casefold()


def _discover_running_codex_sessions() -> list[ExternalSessionSuggestion]:
    rows = _windows_process_rows() if sys.platform == "win32" else _posix_process_rows()
    by_session: dict[tuple[str, bool], tuple[ExternalSessionSuggestion, dict[str, Any]]] = {}
    for row in rows:
        command_line = str(row.get("CommandLine") or row.get("args") or "")
        session_id = _extract_codex_resume_session(command_line)
        if session_id is None:
            continue
        pid = _int_or_none(row.get("ProcessId") or row.get("pid"))
        meta = _read_codex_session_meta(session_id)
        cwd = meta.get("cwd")
        model = meta.get("model")
        remote_url = _extract_codex_remote_url(command_line)
        suggestion = ExternalSessionSuggestion(
            provider="codex",
            session_id=session_id,
            cwd=cwd if isinstance(cwd, str) else None,
            model=model if isinstance(model, str) else None,
            pid=pid,
            source="running",
            remote=remote_url is not None,
            remote_url=remote_url,
            updated_at=float(meta.get("updated_at") or 0.0),
        )
        key = (session_id, suggestion.remote)
        existing = by_session.get(key)
        if existing is None or _suggestion_priority(suggestion, row) < _suggestion_priority(*existing):
            by_session[key] = (suggestion, row)
    return [item for item, _row in by_session.values()]


def _discover_recent_codex_sessions(
    skip_session_ids: set[str],
    limit: int,
) -> list[ExternalSessionSuggestion]:
    sessions_root = _codex_sessions_root()
    if sessions_root is None:
        return []
    try:
        files = sorted(
            sessions_root.rglob("*.jsonl"),
            key=lambda path: path.stat().st_mtime,
            reverse=True,
        )
    except OSError:
        return []

    suggestions: list[ExternalSessionSuggestion] = []
    seen: set[str] = set()
    for session_file in files:
        session_id = _session_id_from_path(session_file)
        if session_id is None or session_id in seen or session_id in skip_session_ids:
            continue
        seen.add(session_id)
        meta = _read_codex_session_file_meta(session_file)
        suggestions.append(
            ExternalSessionSuggestion(
                provider="codex",
                session_id=session_id,
                cwd=_str_or_none(meta.get("cwd")),
                model=_str_or_none(meta.get("model")),
                pid=None,
                source="history",
                remote=False,
                updated_at=float(meta.get("updated_at") or 0.0),
            )
        )
        if len(suggestions) >= limit:
            break
    return suggestions


def _windows_process_rows() -> list[dict[str, Any]]:
    command = (
        "Get-CimInstance Win32_Process | "
        "Where-Object { $_.CommandLine -match 'codex' -and $_.CommandLine -match 'resume' } | "
        "Select-Object ProcessId,ParentProcessId,Name,CommandLine | ConvertTo-Json -Compress"
    )
    try:
        result = subprocess.run(
            ["powershell.exe", "-NoProfile", "-Command", command],
            capture_output=True,
            check=False,
            text=True,
            timeout=_PROCESS_TIMEOUT_SECONDS,
        )
    except (OSError, subprocess.TimeoutExpired):
        return []
    return _json_rows(result.stdout)


def _posix_process_rows() -> list[dict[str, Any]]:
    try:
        result = subprocess.run(
            ["ps", "-eo", "pid=,args="],
            capture_output=True,
            check=False,
            text=True,
            timeout=_PROCESS_TIMEOUT_SECONDS,
        )
    except (OSError, subprocess.TimeoutExpired):
        return []
    rows: list[dict[str, Any]] = []
    for line in result.stdout.splitlines():
        stripped = line.strip()
        if not stripped:
            continue
        pid, _, args = stripped.partition(" ")
        rows.append({"pid": pid, "args": args})
    return rows


def _json_rows(raw: str) -> list[dict[str, Any]]:
    if not raw.strip():
        return []
    try:
        data = json.loads(raw)
    except json.JSONDecodeError:
        return []
    if isinstance(data, dict):
        return [data]
    if isinstance(data, list):
        return [item for item in data if isinstance(item, dict)]
    return []


def _extract_codex_resume_session(command_line: str) -> str | None:
    lowered = command_line.casefold()
    if "codex" not in lowered or "resume" not in lowered:
        return None
    resume_idx = lowered.find("resume")
    match = _SESSION_RE.search(command_line, resume_idx)
    return match.group(0) if match else None


def _extract_codex_remote_url(command_line: str) -> str | None:
    match = _REMOTE_RE.search(command_line)
    return match.group(1) if match else None


def _read_codex_session_meta(session_id: str) -> dict[str, str | float]:
    session_file = _find_codex_session_file(session_id)
    if session_file is None:
        return {}
    return _read_codex_session_file_meta(session_file)


def _read_codex_session_file_meta(session_file: Path) -> dict[str, str | float]:
    meta: dict[str, str | float] = {"updated_at": session_file.stat().st_mtime}
    try:
        with session_file.open("r", encoding="utf-8", errors="replace") as handle:
            for idx, line in enumerate(handle):
                if idx >= 80:
                    break
                _merge_codex_meta_line(meta, line)
                if meta.get("cwd") and meta.get("model"):
                    break
    except OSError:
        return meta
    return meta


def _merge_codex_meta_line(meta: dict[str, str | float], line: str) -> None:
    try:
        event = json.loads(line)
    except json.JSONDecodeError:
        return
    if not isinstance(event, dict):
        return
    payload = event.get("payload")
    if not isinstance(payload, dict):
        return
    event_type = event.get("type")
    if event_type == "session_meta":
        cwd = payload.get("cwd")
        if isinstance(cwd, str) and cwd:
            meta["cwd"] = cwd
    if event_type == "turn_context":
        model = payload.get("model")
        cwd = payload.get("cwd")
        if isinstance(model, str) and model:
            meta["model"] = model
        if isinstance(cwd, str) and cwd:
            meta.setdefault("cwd", cwd)


def _message_from_session_line(line: str) -> tuple[str, str] | None:  # noqa: C901, PLR0911
    try:
        event = json.loads(line)
    except json.JSONDecodeError:
        return None
    if not isinstance(event, dict):
        return None
    payload = event.get("payload")
    if not isinstance(payload, dict):
        return None
    event_type = event.get("type")
    if event_type == "event_msg":
        kind = payload.get("type")
        text = payload.get("message")
        if not isinstance(text, str) or not text.strip():
            return None
        if kind == "user_message":
            return "user", text
        if kind == "agent_message":
            return "assistant", text
        return None
    if event_type != "response_item" or payload.get("type") != "message":
        return None
    role = payload.get("role")
    if role not in {"user", "assistant"}:
        return None
    text = _content_text(payload.get("content"))
    if not text:
        return None
    return str(role), text


def _content_text(content: object) -> str:
    if isinstance(content, str):
        return content.strip()
    if not isinstance(content, list):
        return ""
    parts: list[str] = []
    for item in content:
        if not isinstance(item, dict):
            continue
        text = item.get("text")
        if isinstance(text, str) and text.strip():
            parts.append(text.strip())
    return "\n".join(parts).strip()


def _compact_title(text: str, *, limit: int = 96) -> str:
    compact = _one_line(text)
    if _looks_like_bootstrap(compact):
        return ""
    return _truncate(compact, limit)


def _compact_body(text: str, *, limit: int = 700) -> str:
    return _truncate(_one_line(text), limit)


def _one_line(text: str) -> str:
    return " ".join(text.strip().split())


def _looks_like_bootstrap(text: str) -> bool:
    lowered = text.casefold()
    return (
        lowered.startswith("# agents.md")
        or "<instructions>" in lowered
        or "<permissions instructions>" in lowered
        or "<skills_instructions>" in lowered
    )


def _truncate(text: str, limit: int) -> str:
    if len(text) <= limit:
        return text
    return text[: max(0, limit - 3)].rstrip() + "..."


def _find_codex_session_file(session_id: str) -> Path | None:
    sessions_root = _codex_sessions_root()
    if sessions_root is None:
        return None
    matches = list(sessions_root.rglob(f"*{session_id}.jsonl"))
    if not matches:
        return None
    return max(matches, key=lambda path: path.stat().st_mtime)


def _codex_sessions_root() -> Path | None:
    root = Path(os.environ.get("CODEX_HOME", str(Path.home() / ".codex"))).expanduser()
    sessions_root = root / "sessions"
    return sessions_root if sessions_root.is_dir() else None


def _session_id_from_path(path: Path) -> str | None:
    match = _SESSION_RE.search(path.name)
    return match.group(0) if match else None


def _str_or_none(value: object) -> str | None:
    return value if isinstance(value, str) and value else None


def _short_id(session_id: str) -> str:
    return session_id[:8] + "..."


def _process_priority(row: dict[str, Any]) -> int:
    name = str(row.get("Name") or "").casefold()
    if name == "powershell.exe":
        return 0
    if name in {"pwsh.exe", "cmd.exe"}:
        return 1
    if name == "codex.exe":
        return 2
    if name == "node.exe":
        return 3
    return 4


def _suggestion_priority(
    suggestion: ExternalSessionSuggestion,
    row: dict[str, Any],
) -> tuple[int, int]:
    return (0 if suggestion.remote else 1, _process_priority(row))


def _int_or_none(value: object) -> int | None:
    try:
        return int(str(value))
    except (TypeError, ValueError):
        return None
