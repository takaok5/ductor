"""Smartphone-oriented Control Panel selector."""

from __future__ import annotations

import inspect
from typing import TYPE_CHECKING, cast

from ductor_bot.orchestrator.context_indicators import (
    get_git_branch,
    model_indicator,
    repo_indicator,
)
from ductor_bot.orchestrator.selectors.git_changes import get_changed_files
from ductor_bot.orchestrator.selectors.models import Button, ButtonGrid, SelectorResponse
from ductor_bot.text.response_format import SEP, fmt

if TYPE_CHECKING:
    from ductor_bot.orchestrator.core import Orchestrator
    from ductor_bot.session.key import SessionKey

CTL_PREFIX = "ctl:"


def is_control_callback(data: str) -> bool:
    return data.startswith(CTL_PREFIX)


async def control_panel_start(orch: Orchestrator, key: SessionKey) -> SelectorResponse:
    return await _build_panel(orch, key)


async def handle_control_callback(orch: Orchestrator, key: SessionKey, data: str) -> SelectorResponse:
    action = data[len(CTL_PREFIX) :]
    if action == "refresh":
        _record(orch, key, kind="control", status="viewed", title="Control Panel refreshed")
    return await _build_panel(orch, key)


async def _build_panel(orch: Orchestrator, key: SessionKey) -> SelectorResponse:
    session = await _active_session(orch, key)
    repo_name = _str_attr(session, "repo_name")
    repo_path = _str_attr(session, "repo_path")
    model_name = _str_attr(session, "model") or _str_attr(getattr(orch, "config", None), "model") or "unknown"
    branch = await get_git_branch(repo_path)
    repo_label = repo_indicator(repo_name, branch) if repo_name else "no repo"
    attach = _str_attr(session, "attached_label") or "none"
    busy = bool(orch.is_chat_busy(key.chat_id, key.topic_id))
    changed = get_changed_files(repo_path)
    active = _active_line(orch, key)
    activity = _activity_line(orch, key)
    primary = _primary_action(repo_name=repo_name, changed_count=changed.count, busy=busy, attach=attach)

    body = fmt(
        f"Repo: `{repo_label}`",
        f"Model: `{model_indicator(model_name)}`",
        f"Attach: `{attach}`",
        f"State: `{'busy' if busy else 'ready'}`",
        active,
        f"Changed: {changed.count} files" if changed.is_git_repo else f"Changed: {changed.error}",
        SEP,
        "Recent activity:",
        activity,
    )
    text = fmt(
        "**Control Panel**",
        f"Primary: {primary}",
        "Next: tap an action below, or type normally to prompt Codex.",
        SEP,
        body,
    )
    return SelectorResponse(text=text, buttons=_buttons(primary=primary, has_repo=bool(repo_name), busy=busy, dirty=changed.count > 0))


def _primary_action(*, repo_name: str | None, changed_count: int, busy: bool, attach: str) -> str:
    if busy:
        return "Active Runs"
    if not repo_name:
        return "Choose Repo"
    if changed_count:
        return "Show Diff"
    if attach != "none":
        return "Open Terminal"
    return "Attach Center"


def _buttons(*, primary: str, has_repo: bool, busy: bool, dirty: bool) -> ButtonGrid:
    rows: list[list[Button]] = []
    if primary == "Choose Repo":
        rows.append([Button("Choose Repo", "qk:cmd:repo"), Button("Help", "qk:cmd:help")])
    elif primary == "Active Runs":
        rows.append([Button("Active Runs", "qk:cmd:active"), Button("/stop", "/stop")])
    elif primary == "Show Diff":
        rows.append([Button("Show Diff", "df:summary"), Button("Files", "qk:cmd:files")])
    elif primary == "Open Terminal":
        rows.append([Button("Open Terminal", "qk:cmd:terminal"), Button("Show Diff", "df:summary")])
    else:
        rows.append([Button("Attach Center", "qk:cmd:attach"), Button("Terminal", "qk:cmd:terminal")])
    if has_repo and not dirty:
        rows.append([Button("Files", "qk:cmd:files"), Button("Activity", "qk:cmd:activity")])
    rows.append([Button("Refresh", "ctl:refresh"), Button("Help", "qk:cmd:help")])
    if busy:
        rows.append([Button("/stop_all", "qk:stopall:confirm")])
    return ButtonGrid(rows=rows)


async def _active_session(orch: Orchestrator, key: SessionKey) -> object | None:
    maybe_session = orch._sessions.get_active(key)
    return await maybe_session if inspect.isawaitable(maybe_session) else maybe_session


def _active_line(orch: Orchestrator, key: SessionKey) -> str:
    processes = orch.list_active_processes(key.chat_id, key.topic_id)
    if processes:
        proc = processes[0]
        label = proc.label or proc.provider or "run"
        return f"Running: `{label}` · pid `{proc.process.pid}`"
    tasks = orch.active_background_tasks(key.chat_id)
    if tasks:
        return f"Running: `{tasks[0].prompt[:60]}`"
    return "Running: none"


def _activity_line(orch: Orchestrator, key: SessionKey) -> str:
    activity_log = getattr(orch, "activity_log", None)
    if activity_log is None:
        return "No recent activity."
    return cast("str", activity_log.format_recent(key, limit=3))


def _record(orch: Orchestrator, key: SessionKey, *, kind: str, status: str, title: str) -> None:
    activity_log = getattr(orch, "activity_log", None)
    if activity_log is not None:
        activity_log.record(key, kind=kind, status=status, title=title)


def _str_attr(obj: object | None, name: str) -> str | None:
    value = getattr(obj, name, None)
    return value if isinstance(value, str) and value else None
