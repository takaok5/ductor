"""Paginatable mobile diff selector."""

from __future__ import annotations

import inspect
from typing import TYPE_CHECKING

from ductor_bot.orchestrator.selectors.git_changes import (
    get_changed_files,
    get_diff_summary,
    get_file_diff_page,
)
from ductor_bot.orchestrator.selectors.models import Button, ButtonGrid, SelectorResponse
from ductor_bot.text.response_format import SEP, fmt

if TYPE_CHECKING:
    from ductor_bot.orchestrator.core import Orchestrator
    from ductor_bot.session.key import SessionKey

DF_PREFIX = "df:"


def is_diff_callback(data: str) -> bool:
    return data.startswith(DF_PREFIX)


async def diff_selector_start(orch: Orchestrator, key: SessionKey) -> SelectorResponse:
    return await _summary(orch, key)


async def handle_diff_callback(orch: Orchestrator, key: SessionKey, data: str) -> SelectorResponse:
    action = data[len(DF_PREFIX) :]
    if action.startswith("file:"):
        parts = action.split(":")
        if len(parts) >= 3:
            try:
                return await _file_page(orch, key, index=int(parts[1]), page=int(parts[2]))
            except ValueError:
                return await _summary(orch, key, note="Invalid diff page.")
    return await _summary(orch, key)


async def _summary(orch: Orchestrator, key: SessionKey, *, note: str = "") -> SelectorResponse:
    session = await _active_session(orch, key)
    repo_path = _str_attr(session, "repo_path")
    max_chars = _diff_max_chars(orch)
    summary = get_diff_summary(repo_path, max_chars=max_chars)
    rows: list[list[Button]] = [[Button("Refresh", "df:summary"), Button("Files", "qk:cmd:files")]]
    for index, item in enumerate(summary.changed.files[:6]):
        rows.append([Button(f"Diff {item.path[:30]}", f"df:file:{index}:0")])
    rows.append([Button("Control Panel", "qk:cmd:control")])
    body = summary.text if not note else f"{note}\n\n{summary.text}"
    return SelectorResponse(
        text=fmt("**Diff Summary**", "Primary: choose a file diff.", SEP, body),
        buttons=ButtonGrid(rows=rows),
    )


async def _file_page(orch: Orchestrator, key: SessionKey, *, index: int, page: int) -> SelectorResponse:
    session = await _active_session(orch, key)
    repo_path = _str_attr(session, "repo_path")
    changes = get_changed_files(repo_path)
    if index < 0 or index >= len(changes.files):
        return await _summary(orch, key, note="File is no longer available in the current diff.")
    item = changes.files[index]
    diff = get_file_diff_page(repo_path, item.path, page=page, max_chars=_diff_max_chars(orch))
    rows: list[list[Button]] = []
    nav: list[Button] = []
    if diff.page > 0:
        nav.append(Button("Prev", f"df:file:{index}:{diff.page - 1}"))
    if diff.page + 1 < diff.total_pages:
        nav.append(Button("Next", f"df:file:{index}:{diff.page + 1}"))
    if nav:
        rows.append(nav)
    rows.append([Button("Files", "qk:cmd:files"), Button("Summary", "df:summary")])
    rows.append([Button("Control Panel", "qk:cmd:control")])
    return SelectorResponse(
        text=fmt(
            f"**Diff: {item.path}**",
            f"Page: {diff.page + 1}/{diff.total_pages}",
            SEP,
            f"```diff\n{diff.text}\n```",
        ),
        buttons=ButtonGrid(rows=rows),
    )


async def _active_session(orch: Orchestrator, key: SessionKey) -> object | None:
    maybe_session = orch._sessions.get_active(key)
    return await maybe_session if inspect.isawaitable(maybe_session) else maybe_session


def _diff_max_chars(orch: Orchestrator) -> int:
    mobile = getattr(getattr(orch, "config", None), "mobile_control", None)
    value = getattr(mobile, "diff_max_chars", 3200)
    return int(value) if isinstance(value, int) else 3200


def _str_attr(obj: object | None, name: str) -> str | None:
    value = getattr(obj, name, None)
    return value if isinstance(value, str) and value else None
