"""Mobile Files Changed selector."""

from __future__ import annotations

import inspect
from typing import TYPE_CHECKING

from ductor_bot.orchestrator.selectors.git_changes import get_changed_files
from ductor_bot.orchestrator.selectors.models import Button, ButtonGrid, SelectorResponse
from ductor_bot.text.response_format import SEP, fmt

if TYPE_CHECKING:
    from ductor_bot.orchestrator.core import Orchestrator
    from ductor_bot.session.key import SessionKey

FLS_PREFIX = "fls:"


def is_files_callback(data: str) -> bool:
    return data.startswith(FLS_PREFIX)


async def files_selector_start(orch: Orchestrator, key: SessionKey) -> SelectorResponse:
    return await _build_files(orch, key)


async def handle_files_callback(orch: Orchestrator, key: SessionKey, data: str) -> SelectorResponse:
    del data
    return await _build_files(orch, key)


async def _build_files(orch: Orchestrator, key: SessionKey) -> SelectorResponse:
    session = await _active_session(orch, key)
    repo_path = _str_attr(session, "repo_path")
    changes = get_changed_files(repo_path)
    if not changes.is_git_repo:
        return SelectorResponse(
            text=fmt("**Files Changed**", SEP, changes.error or "Current repository is not a git repo."),
            buttons=ButtonGrid(rows=[[Button("Control Panel", "qk:cmd:control"), Button("Repo", "qk:cmd:repo")]]),
        )
    lines = [f"Changed: {changes.count} files"]
    if changes.files:
        lines.extend(f"{item.status} {item.path}" for item in changes.files[:20])
    else:
        lines.append("No file changes.")
    rows: list[list[Button]] = [[Button("Show Diff", "df:summary"), Button("Refresh", "fls:refresh")]]
    for index, item in enumerate(changes.files[:6]):
        rows.append([Button(f"Diff {item.path[:30]}", f"df:file:{index}:0")])
    rows.append([Button("Control Panel", "qk:cmd:control"), Button("Activity", "qk:cmd:activity")])
    return SelectorResponse(
        text=fmt(
            "**Files Changed**",
            "Primary: Show Diff" if changes.count else "Primary: Control Panel",
            "Next: tap a file diff, refresh, or type normally to prompt Codex.",
            SEP,
            "\n".join(lines),
        ),
        buttons=ButtonGrid(rows=rows),
    )


async def _active_session(orch: Orchestrator, key: SessionKey) -> object | None:
    maybe_session = orch._sessions.get_active(key)
    return await maybe_session if inspect.isawaitable(maybe_session) else maybe_session


def _str_attr(obj: object | None, name: str) -> str | None:
    value = getattr(obj, name, None)
    return value if isinstance(value, str) and value else None
