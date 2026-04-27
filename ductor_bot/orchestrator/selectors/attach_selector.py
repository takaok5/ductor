"""Attach selector for resumable named sessions and active tracked processes."""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING

from ductor_bot.orchestrator.context_indicators import get_git_branch
from ductor_bot.orchestrator.selectors.external_sessions import (
    ExternalSessionSuggestion,
    adopt_codex_remote_backend,
    discover_external_sessions,
    find_external_session,
    read_codex_session_preview,
)
from ductor_bot.orchestrator.selectors.models import Button, ButtonGrid, SelectorResponse
from ductor_bot.text.response_format import SEP, fmt

if TYPE_CHECKING:
    from ductor_bot.cli.process_registry import TrackedProcess
    from ductor_bot.orchestrator.core import Orchestrator
    from ductor_bot.session.key import SessionKey
    from ductor_bot.session.named import NamedSession

ASC_PREFIX = "asc:"


def is_attach_selector_callback(data: str) -> bool:
    return data.startswith(ASC_PREFIX)


def _repo_from_path(orch: Orchestrator, repo_path: str | None) -> tuple[str | None, str | None]:
    if not repo_path:
        return None, None
    repo_key = _path_key(repo_path)
    for repo in orch.config.repos:
        if repo.path == repo_path or _path_key(repo.path) == repo_key:
            return repo.name, repo.path
    return Path(repo_path).name or repo_path, repo_path


def _path_key(value: str) -> str:
    try:
        return str(Path(value).expanduser().resolve()).casefold()
    except OSError:
        return str(Path(value).expanduser()).casefold()


async def attach_selector_start(
    orch: Orchestrator,
    key: SessionKey,
    *,
    note: str = "",
) -> SelectorResponse:
    return await _build_page(orch, key, note=note)


async def handle_attach_callback(orch: Orchestrator, key: SessionKey, data: str) -> SelectorResponse:  # noqa: C901, PLR0911, PLR0912
    action = data[len(ASC_PREFIX) :]
    if action == "r":
        return await _build_page(orch, key)
    if action == "detach":
        await orch._sessions.clear_attachment(key)
        return await _build_page(orch, key, note="Attachment cleared.")
    if action.startswith("ns:"):
        name = action[3:]
        try:
            await attach_named_session(orch, key, name)
        except ValueError as exc:
            return await _build_page(orch, key, note=str(exc))
        return await _build_page(orch, key, note=f"Attached to named session `{name}`.")
    if action.startswith("winns:"):
        name = action[6:]
        try:
            pid = await open_named_session_in_windows(orch, key, name)
        except ValueError as exc:
            return await _build_page(orch, key, note=str(exc))
        return await _build_page(orch, key, note=f"Opened `{name}` in Windows (pid={pid}).")
    if action.startswith("pid:"):
        pid = int(action[4:])
        try:
            await attach_active_process(orch, key, pid)
        except ValueError as exc:
            return await _build_page(orch, key, note=str(exc))
        return await _build_page(orch, key, note=f"Attached to process `{pid}`.")
    if action.startswith("winpid:"):
        source_pid = int(action[7:])
        try:
            pid = await open_active_process_in_windows(orch, key, source_pid)
        except ValueError as exc:
            return await _build_page(orch, key, note=str(exc))
        return await _build_page(orch, key, note=f"Opened process `{source_pid}` session in Windows (pid={pid}).")
    if action.startswith("ext:"):
        try:
            provider, session_id = action[4:].split(":", 1)
            await attach_discovered_session(orch, key, provider=provider, session_id=session_id)
        except ValueError as exc:
            return await _build_page(orch, key, note=str(exc))
        return _session_attached_response(provider=provider, session_id=session_id)
    if action.startswith("previewwin:"):
        try:
            provider, session_id = action[11:].split(":", 1)
        except ValueError:
            return await _build_page(orch, key, note="Invalid preview action.")
        return await _build_open_preview(orch, key, provider=provider, session_id=session_id)
    if action.startswith("confirmwin:"):
        try:
            provider, session_id = action[11:].split(":", 1)
            pid = await open_external_session_in_windows(
                orch,
                key,
                provider=provider,
                session_id=session_id,
            )
        except ValueError as exc:
            return await _build_page(orch, key, note=str(exc))
        return _windows_terminal_ready_response(provider=provider, session_id=session_id, pid=pid)
    if action.startswith("win:"):
        try:
            provider, session_id = action[4:].split(":", 1)
            pid = await open_external_session_in_windows(
                orch,
                key,
                provider=provider,
                session_id=session_id,
            )
        except ValueError as exc:
            return await _build_page(orch, key, note=str(exc))
        return _windows_terminal_ready_response(provider=provider, session_id=session_id, pid=pid)
    return await _build_page(orch, key, note="Unknown attach action.")


def _windows_terminal_ready_response(*, provider: str, session_id: str, pid: int) -> SelectorResponse:
    return SelectorResponse(
        text=fmt(
            "Sync Windows terminal ready",
            SEP,
            f"Provider: `{provider}`",
            f"Session: `{_short_id(session_id)}`",
            f"PID: `{pid}`",
            "Use the persistent Telegram keyboard below for next actions.",
        )
    )


def _session_attached_response(*, provider: str, session_id: str) -> SelectorResponse:
    return SelectorResponse(
        text=fmt(
            "Session attached",
            SEP,
            f"Provider: `{provider}`",
            f"Session: `{_short_id(session_id)}`",
            "Use the persistent Telegram keyboard below for next actions.",
        )
    )


async def _build_open_preview(
    orch: Orchestrator,
    key: SessionKey,
    *,
    provider: str,
    session_id: str,
) -> SelectorResponse:
    active = await orch._sessions.get_active(key)
    suggestion = await find_external_session(
        provider=provider,
        session_id=session_id,
        current_repo_path=active.repo_path if active is not None else None,
    )
    preview = read_codex_session_preview(session_id)
    action = _open_action_label(suggestion)
    if preview is None:
        text = fmt(
            f"Confirm {action}",
            SEP,
            f"Session: `{_short_id(session_id)}`",
            "No session preview is available. Confirm only if this is the session you want.",
        )
    else:
        meta = [f"Session: `{_short_id(session_id)}`"]
        if preview.model:
            meta.append(f"Model: `{preview.model}`")
        if preview.cwd:
            meta.append(f"Repo: `{preview.cwd}`")
        text = fmt(
            f"Confirm {action}",
            SEP,
            f"Title: **{preview.title}**",
            "\n".join(meta),
            SEP,
            f"Last {preview.last_role} message:",
            f"> {preview.last_message}",
        )
    buttons = ButtonGrid(
        rows=[
            [
                Button(
                    text=f"Confirm {action}",
                    callback_data=f"{ASC_PREFIX}confirmwin:{provider}:{session_id}",
                ),
                Button(text="Cancel", callback_data=f"{ASC_PREFIX}r"),
            ]
        ]
    )
    return SelectorResponse(text=text, buttons=buttons)


def _open_action_label(suggestion: ExternalSessionSuggestion | None) -> str:
    if suggestion is not None and suggestion.source == "running" and suggestion.remote:
        return "Reuse"
    if suggestion is not None and suggestion.source == "running" and not suggestion.remote:
        return "Convert"
    return "Open"


async def attach_named_session(orch: Orchestrator, key: SessionKey, name: str) -> None:
    ns = orch.get_named_session(key.chat_id, name)
    if ns is None:
        raise ValueError(f"Named session `{name}` not found.")
    if not ns.session_id:
        raise ValueError(f"Named session `{name}` has no resumable session yet.")

    await orch._sessions.attach_session(
        key,
        provider=ns.provider,
        model=ns.model,
        session_id=ns.session_id,
        repo_name=ns.repo_name or None,
        repo_path=ns.repo_path or None,
        label=f"ns:{ns.name}",
        pid=None,
        visible=False,
    )


async def attach_active_process(orch: Orchestrator, key: SessionKey, pid: int) -> None:
    match = next((proc for proc in orch.list_active_processes(key.chat_id) if proc.process.pid == pid), None)
    if match is None:
        raise ValueError(f"Active process `{pid}` not found.")
    if not match.resume_session:
        raise ValueError(f"Process `{pid}` is not attachable yet.")

    repo_name, repo_path = _repo_from_path(orch, match.cwd)
    await orch._sessions.attach_session(
        key,
        provider=match.provider or orch.config.provider,
        model=match.model or orch.config.model,
        session_id=match.resume_session,
        repo_name=repo_name,
        repo_path=repo_path,
        label=match.label,
        pid=match.process.pid,
        visible=match.visible,
    )


async def attach_external_session(
    orch: Orchestrator,
    key: SessionKey,
    *,
    provider: str,
    session_id: str,
) -> None:
    """Attach manually to an external provider session id."""
    model = orch.default_model_for_provider(provider) or (orch.config.model if orch.config.provider == provider else "")
    active = await orch._sessions.get_active(key)
    await orch._sessions.attach_session(
        key,
        provider=provider,
        model=model,
        session_id=session_id,
        repo_name=active.repo_name if active is not None else None,
        repo_path=active.repo_path if active is not None else None,
        label=f"manual:{provider}",
        pid=None,
        visible=False,
    )


async def attach_discovered_session(
    orch: Orchestrator,
    key: SessionKey,
    *,
    provider: str,
    session_id: str,
) -> None:
    """Attach to a session suggested by host-process discovery."""
    active = await orch._sessions.get_active(key)
    suggestion = await find_external_session(
        provider=provider,
        session_id=session_id,
        current_repo_path=active.repo_path if active is not None else None,
    )
    if suggestion is None:
        await attach_external_session(orch, key, provider=provider, session_id=session_id)
        return
    if orch.config.execution.codex_backend == "app-server":
        await adopt_codex_remote_backend(suggestion)

    repo_name, repo_path = _repo_from_path(orch, suggestion.cwd)
    model = suggestion.model or orch.default_model_for_provider(provider) or ""
    await orch._sessions.attach_session(
        key,
        provider=provider,
        model=model,
        session_id=session_id,
        repo_name=repo_name if repo_path is not None else (active.repo_name if active is not None else None),
        repo_path=repo_path if repo_path is not None else (active.repo_path if active is not None else None),
        label=f"external:{provider}",
        pid=suggestion.pid,
        visible=suggestion.source == "running",
    )


async def open_named_session_in_windows(orch: Orchestrator, key: SessionKey, name: str) -> int:
    ns = orch.get_named_session(key.chat_id, name)
    if ns is None:
        raise ValueError(f"Named session `{name}` not found.")
    if not ns.session_id:
        raise ValueError(f"Named session `{name}` has no resumable session yet.")
    return await open_session_in_windows(
        orch,
        key,
        provider=ns.provider,
        model=ns.model,
        session_id=ns.session_id,
        repo_name=ns.repo_name or None,
        repo_path=ns.repo_path or None,
        label=f"terminal:{ns.provider}",
    )


async def open_active_process_in_windows(orch: Orchestrator, key: SessionKey, pid: int) -> int:
    match = next((proc for proc in orch.list_active_processes(key.chat_id) if proc.process.pid == pid), None)
    if match is None:
        raise ValueError(f"Active process `{pid}` not found.")
    if not match.resume_session:
        raise ValueError(f"Process `{pid}` is not attachable yet.")
    repo_name, repo_path = _repo_from_path(orch, match.cwd)
    return await open_session_in_windows(
        orch,
        key,
        provider=match.provider or orch.config.provider,
        model=match.model or orch.config.model,
        session_id=match.resume_session,
        repo_name=repo_name,
        repo_path=repo_path,
        label=f"terminal:{match.provider or orch.config.provider}",
    )


async def open_external_session_in_windows(
    orch: Orchestrator,
    key: SessionKey,
    *,
    provider: str,
    session_id: str,
) -> int:
    active = await orch._sessions.get_active(key)
    suggestion = await find_external_session(
        provider=provider,
        session_id=session_id,
        current_repo_path=active.repo_path if active is not None else None,
    )
    repo_name, repo_path = _repo_from_path(orch, suggestion.cwd if suggestion else None)
    model = (
        (suggestion.model if suggestion else None)
        or (active.model if active is not None and active.provider == provider else None)
        or orch.default_model_for_provider(provider)
        or orch.config.model
    )
    return await open_session_in_windows(
        orch,
        key,
        provider=provider,
        model=model,
        session_id=session_id,
        repo_name=repo_name if repo_path is not None else (active.repo_name if active is not None else None),
        repo_path=repo_path if repo_path is not None else (active.repo_path if active is not None else None),
        label=f"terminal:{provider}",
    )


async def open_session_in_windows(  # noqa: PLR0913
    orch: Orchestrator,
    key: SessionKey,
    *,
    provider: str,
    model: str,
    session_id: str,
    repo_name: str | None,
    repo_path: str | None,
    label: str,
) -> int:
    remote = await find_external_session(
        provider=provider,
        session_id=session_id,
        current_repo_path=repo_path,
        require_remote=orch.config.execution.codex_backend == "app-server",
    )
    if remote is not None and remote.pid is not None:
        if orch.config.execution.codex_backend == "app-server":
            await adopt_codex_remote_backend(remote)
        remote_repo_name, remote_repo_path = _repo_from_path(orch, remote.cwd)
        await orch._sessions.attach_session(
            key,
            provider=provider,
            model=remote.model or model,
            session_id=session_id,
            repo_name=remote_repo_name if remote_repo_path is not None else repo_name,
            repo_path=remote_repo_path if remote_repo_path is not None else repo_path,
            label=f"external:{provider}",
            pid=remote.pid,
            visible=True,
        )
        return remote.pid

    terminal = await orch.ensure_session_terminal(
        key,
        provider=provider,
        model=model,
        session_id=session_id,
        cwd=repo_path,
    )
    if terminal is None:
        raise ValueError("Visible terminal mode is disabled.")
    await orch._sessions.attach_session(
        key,
        provider=provider,
        model=model,
        session_id=session_id,
        repo_name=repo_name,
        repo_path=repo_path,
        label=label,
        pid=terminal.process.pid,
        visible=True,
    )
    return terminal.process.pid


def _render_named_sessions(sessions: list[NamedSession]) -> tuple[list[str], list[list[Button]]]:
    lines: list[str] = []
    rows: list[list[Button]] = []
    if not sessions:
        return lines, rows
    lines.append("Named sessions")
    for ns in sessions:
        sid = _short_id(ns.session_id) if ns.session_id else "pending"
        lines.append(f"- **{ns.name}** · {ns.provider}/{ns.model} · sid={sid}")
        if ns.session_id:
            rows.append(
                [
                    Button(text=f"Attach {ns.name}", callback_data=f"{ASC_PREFIX}ns:{ns.name}"),
                    Button(text="Open Windows", callback_data=f"{ASC_PREFIX}winns:{ns.name}"),
                ]
            )
    return lines, rows


def _render_active_processes(processes: list[TrackedProcess]) -> tuple[list[str], list[list[Button]]]:
    lines: list[str] = []
    rows: list[list[Button]] = []
    if not processes:
        return lines, rows
    lines.append("Active processes")
    for proc in processes:
        runtime = f"{proc.provider}/{proc.model}" if proc.provider and proc.model else proc.label
        sid = _short_id(proc.resume_session) if proc.resume_session else "pending"
        vis = "visible" if proc.visible else "headless"
        lines.append(f"- pid={proc.process.pid} · {runtime} · {vis} · sid={sid}")
        if proc.resume_session:
            rows.append(
                [
                    Button(text=f"Attach pid {proc.process.pid}", callback_data=f"{ASC_PREFIX}pid:{proc.process.pid}"),
                    Button(text="Open Windows", callback_data=f"{ASC_PREFIX}winpid:{proc.process.pid}"),
                ]
            )
    return lines, rows


def _render_external_sessions(
    sessions: list[ExternalSessionSuggestion],
) -> tuple[list[str], list[list[Button]]]:
    lines: list[str] = []
    rows: list[list[Button]] = []
    if not sessions:
        return lines, rows
    sections = [
        (
            "Sync-ready terminals",
            [item for item in sessions if item.source == "running" and item.remote],
            "Use Sync",
            "Preview Reuse",
            "remote sync ready",
        ),
        (
            "Local TUI (not synced)",
            [item for item in sessions if item.source == "running" and not item.remote],
            "Preview Convert",
            "Attach Local",
            "not synced; convert for mobile",
        ),
        (
            "Recent sessions",
            [item for item in sessions if item.source != "running"],
            "Preview Open",
            "Attach",
            "recent; open for mobile sync",
        ),
    ]
    for title, items, primary_label, secondary_label, hint in sections:
        if not items:
            continue
        lines.append(title)
        for item in items:
            sid = _short_id(item.session_id)
            model = item.model or "model?"
            pid = f"pid={item.pid} · " if item.pid is not None else ""
            cwd = f"\n  `{item.cwd}`" if item.cwd else ""
            lines.append(f"- {pid}{model} · sid={sid} · {hint}{cwd}")
            rows.append(_external_session_buttons(item, primary_label, secondary_label))
    return lines, rows


def _external_session_buttons(
    item: ExternalSessionSuggestion,
    primary_label: str,
    secondary_label: str,
) -> list[Button]:
    if item.remote:
        attach_button = Button(
            text=primary_label,
            callback_data=f"{ASC_PREFIX}ext:{item.provider}:{item.session_id}",
        )
        open_button = Button(
            text=secondary_label,
            callback_data=f"{ASC_PREFIX}previewwin:{item.provider}:{item.session_id}",
        )
        return [attach_button, open_button]
    open_button = Button(
        text=primary_label,
        callback_data=f"{ASC_PREFIX}previewwin:{item.provider}:{item.session_id}",
    )
    attach_button = Button(
        text=secondary_label,
        callback_data=f"{ASC_PREFIX}ext:{item.provider}:{item.session_id}",
    )
    return [open_button, attach_button]


async def _build_page(orch: Orchestrator, key: SessionKey, *, note: str = "") -> SelectorResponse:
    active_session = await orch._sessions.get_active(key)
    branch = await get_git_branch(active_session.repo_path if active_session else None)
    branch_line = f"\nBranch: `{branch}`" if branch else ""
    current_attach = (
        f"Current attachment: `{active_session.attached_label}`"
        if active_session and active_session.attached_label
        else "No active attachment."
    )
    current_repo = (
        f"Current repo: **{active_session.repo_name}**\n`{active_session.repo_path}`{branch_line}"
        if active_session and active_session.repo_name and active_session.repo_path
        else "No repo selected. Use `Repo` first for best session ranking."
    )
    named = orch.list_named_sessions(key.chat_id)
    processes = orch.list_active_processes(key.chat_id)
    external = await discover_external_sessions(
        current_repo_path=active_session.repo_path if active_session is not None else None,
    )
    lines = [current_repo, current_attach]
    rows: list[list[Button]] = []

    named_lines, named_rows = _render_named_sessions(named)
    proc_lines, proc_rows = _render_active_processes(processes)
    ext_lines, ext_rows = _render_external_sessions(external)
    if ext_lines:
        lines += [SEP, *ext_lines]
        rows += ext_rows
    if named_lines:
        lines += [SEP, *named_lines]
        rows += named_rows
    if proc_lines:
        lines += [SEP, *proc_lines]
        rows += proc_rows

    rows.append([Button(text="Refresh", callback_data=f"{ASC_PREFIX}r")])
    if active_session and active_session.attached_label:
        rows.append([Button(text="Detach", callback_data=f"{ASC_PREFIX}detach")])

    blocks = [
        "Attach Center",
        SEP,
        "\n".join(lines),
        SEP,
        "Mobile flow: preview a session -> confirm sync/open -> work from Telegram or Windows.",
        "Attach links Telegram to a session. Sync actions start or reuse a visible remote Codex terminal.",
        "For mobile, use `Use Sync`, `Preview Convert`, or `Preview Open` so Telegram and Windows share the app-server session.",
    ]
    if note:
        blocks += [SEP, note]
    return SelectorResponse(text=fmt(*blocks), buttons=ButtonGrid(rows=rows))


def _short_id(session_id: str | None) -> str:
    if not session_id:
        return "pending"
    return session_id[:8] + "..."
