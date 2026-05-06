"""Interactive repository selector for per-chat/topic working directories."""

from __future__ import annotations

import asyncio
import re
from pathlib import Path
from typing import TYPE_CHECKING

from ductor_bot.config import RepoConfig, update_config_file_async
from ductor_bot.orchestrator.selectors.models import Button, ButtonGrid, SelectorResponse
from ductor_bot.text.response_format import SEP, fmt

if TYPE_CHECKING:
    from ductor_bot.orchestrator.core import Orchestrator
    from ductor_bot.session.key import SessionKey

RSC_PREFIX = "rsc:"


class RepoSwitchBlockedError(ValueError):
    """Raised when switching the current scope repository is unsafe."""

    def __init__(self, response: SelectorResponse) -> None:
        super().__init__(response.text)
        self.response = response


def is_repo_selector_callback(data: str) -> bool:
    """Return True if *data* belongs to the repo selector."""
    return data.startswith(RSC_PREFIX)


def _find_repo(orch: Orchestrator, repo_name: str) -> RepoConfig | None:
    lowered = repo_name.strip().lower()
    for repo in orch._config.repos:
        if repo.name.strip().lower() == lowered:
            return repo
    return None


def _find_repo_by_path(orch: Orchestrator, repo_path: Path) -> RepoConfig | None:
    target = str(repo_path)
    for repo in orch._config.repos:
        try:
            current = str(Path(repo.path).expanduser().resolve())
        except OSError:
            current = str(Path(repo.path).expanduser())
        if current == target:
            return repo
    return None


def _looks_like_path(value: str) -> bool:
    candidate = value.strip().strip('"').strip("'")
    if not candidate:
        return False
    return bool(re.match(r"^[a-zA-Z]:[\\/]", candidate) or candidate.startswith("\\\\"))


def _slug_repo_name(path: Path) -> str:
    raw = path.name.strip().lower() or "repo"
    slug = re.sub(r"[^a-z0-9]+", "-", raw).strip("-")
    return slug or "repo"


def _unique_repo_name(orch: Orchestrator, base_name: str) -> str:
    existing = {repo.name.strip().lower() for repo in orch._config.repos}
    if base_name.lower() not in existing:
        return base_name
    suffix = 2
    while f"{base_name}-{suffix}".lower() in existing:
        suffix += 1
    return f"{base_name}-{suffix}"


async def _persist_repo_list(orch: Orchestrator) -> None:
    await update_config_file_async(
        orch.paths.config_path,
        repos=[repo.model_dump(mode="json") for repo in orch._config.repos],
    )


def _same_repo(current_name: str | None, current_path: str | None, name: str, path: str) -> bool:
    if current_name and current_name.strip().casefold() == name.strip().casefold():
        return True
    if not current_path:
        return False
    try:
        current = str(Path(current_path).expanduser().resolve()).casefold()
    except OSError:
        current = str(Path(current_path).expanduser()).casefold()
    try:
        target = str(Path(path).expanduser().resolve()).casefold()
    except OSError:
        target = str(Path(path).expanduser()).casefold()
    return current == target


def _task_matches_scope(task: object, *, scope_id: str, key: SessionKey) -> bool:
    task_scope = getattr(task, "scope_id", "")
    if scope_id and task_scope == scope_id:
        return True
    if task_scope:
        return False
    return getattr(task, "chat_id", None) == key.chat_id and getattr(task, "thread_id", None) == key.topic_id


def _active_task_blocked(orch: Orchestrator, key: SessionKey, scope_id: str) -> bool:
    hub = orch.task_hub
    if hub is None:
        return False
    return any(_task_matches_scope(task, scope_id=scope_id, key=key) for task in hub.active_tasks(key.chat_id))


async def repo_switch_guard_response(
    orch: Orchestrator,
    key: SessionKey,
    repo_name: str,
    repo_path: str,
    *,
    has_queued_prompt: bool = False,
) -> SelectorResponse | None:
    """Build a blocking response when changing repo would mutate a busy scope."""
    session = await orch._sessions.get_active(key)
    if session is None:
        return None
    if _same_repo(session.repo_name, session.repo_path, repo_name, repo_path):
        return None

    blockers: list[str] = []
    if orch.is_chat_busy(key.chat_id, key.topic_id):
        blockers.append("active foreground process")
    if _active_task_blocked(orch, key, session.scope_id):
        blockers.append("active background task")
    if orch.inflight_tracker.has_scope(session.scope_id):
        blockers.append("in-flight turn recovery record")
    if session.auto_continue_enabled:
        blockers.append("Auto continua is ON")
    if has_queued_prompt:
        blockers.append("queued prompt")

    if not blockers:
        return None

    choices = "\n".join(
        [
            f"- Start a new session/topic on repo `{repo_name}`.",
            "- Stop current scope, wait for it to finish, then retry switch.",
            "- Cancel and keep the current repository.",
        ]
    )
    body = fmt(
        "Repository switch blocked",
        SEP,
        f"Target: `{repo_name}`\nPath: `{repo_path}`",
        SEP,
        "Current scope is not safe to mutate:",
        "\n".join(f"- {blocker}" for blocker in blockers),
        SEP,
        "Safe choices:",
        choices,
    )
    return SelectorResponse(
        text=body,
        buttons=ButtonGrid(
            rows=[
                [Button(text="New session/topic", callback_data="qk:cmd:session")],
                [Button(text="Cancel", callback_data=f"{RSC_PREFIX}r")],
                [Button(text="Control Panel", callback_data="qk:cmd:control")],
            ]
        ),
    )


async def repo_switch_guard_response_for_name(
    orch: Orchestrator,
    key: SessionKey,
    repo_name: str,
    *,
    has_queued_prompt: bool = False,
) -> SelectorResponse | None:
    """Build a repo switch guard response for a configured repo name."""
    repo = _find_repo(orch, repo_name)
    if repo is None:
        return None
    path = await asyncio.to_thread(lambda: Path(repo.path).expanduser().resolve())
    return await repo_switch_guard_response(
        orch,
        key,
        repo.name,
        str(path),
        has_queued_prompt=has_queued_prompt,
    )


async def _raise_if_repo_switch_blocked(
    orch: Orchestrator,
    key: SessionKey,
    repo_name: str,
    repo_path: str,
    *,
    has_queued_prompt: bool = False,
) -> None:
    response = await repo_switch_guard_response(
        orch,
        key,
        repo_name,
        repo_path,
        has_queued_prompt=has_queued_prompt,
    )
    if response is not None:
        raise RepoSwitchBlockedError(response)


async def select_or_add_repo(
    orch: Orchestrator,
    key: SessionKey,
    repo_ref: str,
    *,
    has_queued_prompt: bool = False,
) -> tuple[str, str, bool]:
    """Select configured repo by name or add a new repo from a Windows path."""
    cleaned = repo_ref.strip()
    if not cleaned:
        msg = "Repository name or path is required."
        raise ValueError(msg)

    if not _looks_like_path(cleaned):
        name, path = await select_repo_by_name(
            orch,
            key,
            cleaned,
            has_queued_prompt=has_queued_prompt,
        )
        return name, path, False

    raw_path = cleaned.strip('"').strip("'")
    resolved = await asyncio.to_thread(lambda: Path(raw_path).expanduser().resolve())
    if not await asyncio.to_thread(resolved.is_dir):
        msg = f"Repository path does not exist: `{resolved}`"
        raise ValueError(msg)

    existing = _find_repo_by_path(orch, resolved)
    if existing is None:
        repo_name = _unique_repo_name(orch, _slug_repo_name(resolved))
        await _raise_if_repo_switch_blocked(
            orch,
            key,
            repo_name,
            str(resolved),
            has_queued_prompt=has_queued_prompt,
        )
        existing = RepoConfig(name=repo_name, path=str(resolved))
        orch._config.repos.append(existing)
        await _persist_repo_list(orch)
        added = True
    else:
        await _raise_if_repo_switch_blocked(
            orch,
            key,
            existing.name,
            str(resolved),
            has_queued_prompt=has_queued_prompt,
        )
        added = False

    await orch._sessions.set_repo(key, existing.name, str(resolved))
    return existing.name, str(resolved), added


async def select_repo_by_name(
    orch: Orchestrator,
    key: SessionKey,
    repo_name: str,
    *,
    has_queued_prompt: bool = False,
) -> tuple[str, str]:
    """Validate a configured repo and persist it for the session key."""
    repo = _find_repo(orch, repo_name)
    if repo is None:
        msg = f"Unknown repository `{repo_name}`."
        raise ValueError(msg)

    path = await asyncio.to_thread(lambda: Path(repo.path).expanduser().resolve())
    if not await asyncio.to_thread(path.is_dir):
        msg = f"Repository path does not exist: `{path}`"
        raise ValueError(msg)

    await _raise_if_repo_switch_blocked(
        orch,
        key,
        repo.name,
        str(path),
        has_queued_prompt=has_queued_prompt,
    )
    await orch._sessions.set_repo(key, repo.name, str(path))
    return repo.name, str(path)


async def repo_selector_start(orch: Orchestrator, key: SessionKey) -> SelectorResponse:
    """Build the initial ``/repo`` selector response."""
    return await _build_page(orch, key)


async def handle_repo_callback(
    orch: Orchestrator,
    key: SessionKey,
    data: str,
    *,
    has_queued_prompt: bool = False,
) -> SelectorResponse:
    """Route ``rsc:*`` callback actions for the repo selector."""
    action = data[len(RSC_PREFIX) :]
    if action == "r":
        return await _build_page(orch, key)
    if action.startswith("s:"):
        repo_name = action[2:]
        try:
            selected_name, selected_path = await select_repo_by_name(
                orch,
                key,
                repo_name,
                has_queued_prompt=has_queued_prompt,
            )
        except RepoSwitchBlockedError as exc:
            return exc.response
        except ValueError as exc:
            return await _build_page(orch, key, note=str(exc))
        return await _build_page(
            orch,
            key,
            note=f"Repository switched to `{selected_name}`.\nPath: `{selected_path}`",
        )
    return await _build_page(orch, key, note="Unknown repository action.")


async def _build_page(
    orch: Orchestrator,
    key: SessionKey,
    *,
    note: str = "",
) -> SelectorResponse:
    repos = orch._config.repos
    session = await orch._sessions.get_active(key)
    current_name = session.repo_name if session is not None else None

    if not repos:
        body = "No repositories configured. Use `/repo C:\\path\\to\\repo` to add one from Telegram."
        if note:
            body = f"{note}\n\n{body}"
        return SelectorResponse(text=fmt("Repository Selector", SEP, body))

    lines: list[str] = []
    rows: list[list[Button]] = []
    for repo in repos:
        marker = " [current]" if current_name == repo.name else ""
        lines.append(f"- **{repo.name}**{marker}\n  `{repo.path}`")
        rows.append([Button(text=repo.name, callback_data=f"{RSC_PREFIX}s:{repo.name}")])

    rows.append([Button(text="Refresh", callback_data=f"{RSC_PREFIX}r")])

    blocks = ["Repository Selector", SEP, "\n".join(lines)]
    blocks += [SEP, "Tip: `/repo C:\\path\\to\\repo` adds and selects a Windows path."]
    if note:
        blocks += [SEP, note]
    return SelectorResponse(text=fmt(*blocks), buttons=ButtonGrid(rows=rows))
