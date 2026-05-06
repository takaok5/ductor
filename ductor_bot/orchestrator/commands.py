"""Command handlers for all slash commands."""

from __future__ import annotations

import asyncio
import logging
import subprocess
from pathlib import Path
from typing import TYPE_CHECKING

from ductor_bot.cli.auth import check_all_auth
from ductor_bot.i18n import t
from ductor_bot.infra.version import check_pypi, get_current_version
from ductor_bot.orchestrator.context_indicators import get_git_branch
from ductor_bot.orchestrator.registry import OrchestratorResult
from ductor_bot.orchestrator.response_profiles import response_profile_label
from ductor_bot.orchestrator.selectors.activity_selector import activity_selector_start
from ductor_bot.orchestrator.selectors.attach_selector import (
    attach_active_process,
    attach_discovered_session,
    attach_external_session,
    attach_named_session,
    attach_selector_start,
)
from ductor_bot.orchestrator.selectors.automation_selector import automation_selector_start
from ductor_bot.orchestrator.selectors.control_panel import control_panel_start
from ductor_bot.orchestrator.selectors.cron_selector import cron_selector_start
from ductor_bot.orchestrator.selectors.external_sessions import (
    adopt_codex_remote_backend,
    find_external_session,
)
from ductor_bot.orchestrator.selectors.files_selector import files_selector_start
from ductor_bot.orchestrator.selectors.git_changes import get_changed_files
from ductor_bot.orchestrator.selectors.model_selector import model_selector_start, switch_model
from ductor_bot.orchestrator.selectors.models import Button, ButtonGrid
from ductor_bot.orchestrator.selectors.repo_selector import (
    RepoSwitchBlockedError,
    repo_selector_start,
    select_or_add_repo,
)
from ductor_bot.orchestrator.selectors.response_profile_selector import (
    response_profile_selector_start,
    set_response_profile,
)
from ductor_bot.orchestrator.selectors.session_selector import session_selector_start
from ductor_bot.orchestrator.selectors.task_selector import task_selector_start
from ductor_bot.text.response_format import SEP, fmt, new_session_text
from ductor_bot.workspace.loader import read_mainmemory

if TYPE_CHECKING:
    from ductor_bot.orchestrator.core import Orchestrator
    from ductor_bot.session.key import SessionKey
    from ductor_bot.session.manager import SessionData

logger = logging.getLogger(__name__)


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


# -- Command wrappers (registered by Orchestrator._register_commands) --


async def cmd_reset(orch: Orchestrator, key: SessionKey, _text: str) -> OrchestratorResult:
    """Handle /new: kill processes and reset only active provider session."""
    logger.info("Reset requested")
    if key.topic_id is None:
        await orch._process_registry.kill_all(key.chat_id)
    else:
        await orch._process_registry.kill_all(key.chat_id, topic_id=key.topic_id)
    provider = await orch.reset_active_provider_session(key)
    return OrchestratorResult(text=new_session_text(provider))


async def cmd_status(orch: Orchestrator, key: SessionKey, _text: str) -> OrchestratorResult:
    """Handle /status."""
    logger.info("Status requested")
    return OrchestratorResult(text=await _build_status(orch, key))


async def cmd_control(orch: Orchestrator, key: SessionKey, _text: str) -> OrchestratorResult:
    """Handle /control."""
    logger.info("Control requested")
    resp = await control_panel_start(orch, key)
    return OrchestratorResult(text=resp.text, buttons=resp.buttons)


async def cmd_automation(orch: Orchestrator, key: SessionKey, _text: str) -> OrchestratorResult:
    """Handle /automation."""
    logger.info("Automation requested")
    session = await orch._sessions.get_active(key)
    resp = automation_selector_start(
        webhooks_enabled=orch.config.webhooks.enabled,
        heartbeat_enabled=orch.config.heartbeat.enabled,
        auto_continue_enabled=bool(
            session is not None and getattr(session, "auto_continue_enabled", False) is True
        ),
    )
    return OrchestratorResult(text=resp.text, buttons=resp.buttons)


async def cmd_files(orch: Orchestrator, key: SessionKey, _text: str) -> OrchestratorResult:
    """Handle /files."""
    logger.info("Files requested")
    resp = await files_selector_start(orch, key)
    return OrchestratorResult(text=resp.text, buttons=resp.buttons)


async def cmd_activity(orch: Orchestrator, key: SessionKey, _text: str) -> OrchestratorResult:
    """Handle /activity."""
    logger.info("Activity requested")
    resp = await activity_selector_start(orch, key)
    return OrchestratorResult(text=resp.text, buttons=resp.buttons)


async def cmd_active(orch: Orchestrator, key: SessionKey, _text: str) -> OrchestratorResult:
    """Handle /active."""
    logger.info("Active requested")
    attach_resp = await attach_selector_start(orch, key)
    return OrchestratorResult(text=await _build_active(orch, key), buttons=attach_resp.buttons)


async def cmd_model(orch: Orchestrator, key: SessionKey, text: str) -> OrchestratorResult:
    """Handle /model [name]."""
    logger.info("Model requested")
    parts = text.split(None, 1)
    if len(parts) < 2:
        resp = await model_selector_start(orch, key)
        return OrchestratorResult(text=resp.text, buttons=resp.buttons)
    name = parts[1].strip()
    result_text = await switch_model(orch, key, name)
    return OrchestratorResult(text=result_text)


async def cmd_response(orch: Orchestrator, key: SessionKey, text: str) -> OrchestratorResult:
    """Handle /response [profile]."""
    logger.info("Response profile requested")
    parts = text.split(None, 1)
    if len(parts) < 2:
        resp = await response_profile_selector_start(orch, key)
        return OrchestratorResult(text=resp.text, buttons=resp.buttons)
    resp = await set_response_profile(orch, key, parts[1].strip())
    return OrchestratorResult(text=resp.text, buttons=resp.buttons)


async def cmd_repo(orch: Orchestrator, key: SessionKey, text: str) -> OrchestratorResult:
    """Handle /repo [name]."""
    logger.info("Repo requested")
    parts = text.split(None, 1)
    if len(parts) < 2:
        resp = await repo_selector_start(orch, key)
        return OrchestratorResult(text=resp.text, buttons=resp.buttons)

    repo_name = parts[1].strip()
    if await _repo_command_blocked_by_dirty_worktree(orch, key, repo_name):
        return OrchestratorResult(
            text=fmt(
                "Repository switch blocked",
                SEP,
                "Current repository has changed files. Review `/files` or `/control`, then use the Repo panel to confirm the switch.",
            )
        )
    try:
        selected_name, selected_path, added = await select_or_add_repo(orch, key, repo_name)
    except RepoSwitchBlockedError as exc:
        return OrchestratorResult(text=exc.response.text, buttons=exc.response.buttons)
    except ValueError as exc:
        return OrchestratorResult(text=str(exc))
    branch = await get_git_branch(selected_path)
    branch_line = f"Branch: `{branch}`" if branch else "Branch: `not a git repo`"
    return OrchestratorResult(
        text=fmt(
            "Repository added and switched" if added else "Repository switched",
            SEP,
            f"Name: `{selected_name}`",
            f"Path: `{selected_path}`",
            branch_line,
        )
    )


async def _repo_command_blocked_by_dirty_worktree(
    orch: Orchestrator,
    key: SessionKey,
    repo_ref: str,
) -> bool:
    session = await orch._sessions.get_active(key)
    if session is None or not session.repo_path:
        return False
    current_name = (session.repo_name or "").casefold()
    current_path = session.repo_path.casefold()
    requested = repo_ref.strip().strip('"').strip("'").casefold()
    if requested in {current_name, current_path}:
        return False
    changes = get_changed_files(session.repo_path)
    return changes.is_git_repo and changes.count > 0


async def cmd_repos(orch: Orchestrator, key: SessionKey, _text: str) -> OrchestratorResult:
    """Handle /repos."""
    logger.info("Repos requested")
    resp = await repo_selector_start(orch, key)
    return OrchestratorResult(text=resp.text, buttons=resp.buttons)


async def cmd_attach(orch: Orchestrator, key: SessionKey, text: str) -> OrchestratorResult:
    """Handle /attach [name|pid]."""
    logger.info("Attach requested")
    parts = text.split(None, 1)
    if len(parts) < 2:
        resp = await attach_selector_start(orch, key)
        return OrchestratorResult(text=resp.text, buttons=resp.buttons)

    target = parts[1].strip()
    try:
        manual = target.split(None, 1)
        if len(manual) == 2 and manual[0].lower() in {"codex", "claude", "gemini"}:
            provider = manual[0].lower()
            session_id = manual[1].strip()
            if provider == "codex":
                await attach_discovered_session(orch, key, provider=provider, session_id=session_id)
            else:
                await attach_external_session(orch, key, provider=provider, session_id=session_id)
            return OrchestratorResult(text=f"Attached to external session `{session_id}` ({provider}).")
        if target.isdigit():
            await attach_active_process(orch, key, int(target))
            return OrchestratorResult(text=f"Attached to process `{target}`.")
        await attach_named_session(orch, key, target)
        return OrchestratorResult(text=f"Attached to named session `{target}`.")
    except ValueError as exc:
        return OrchestratorResult(text=str(exc))


async def cmd_terminal(orch: Orchestrator, key: SessionKey, _text: str) -> OrchestratorResult:
    """Handle /terminal: open or reuse the real terminal for the current session."""
    logger.info("Terminal requested")
    session = await orch._sessions.get_active(key)
    if session is None or not session.session_id:
        resp = await attach_selector_start(
            orch,
            key,
            note="Choose a session, then press `Open Windows`.",
        )
        return OrchestratorResult(
            text=resp.text,
            buttons=resp.buttons,
        )

    external = await find_external_session(
        provider=session.provider,
        session_id=session.session_id,
        current_repo_path=session.repo_path,
        require_remote=orch.config.execution.codex_backend == "app-server",
    )
    if external is not None:
        if orch.config.execution.codex_backend == "app-server":
            await adopt_codex_remote_backend(external)
        repo_name, repo_path = _repo_from_path(orch, external.cwd)
        await orch._sessions.attach_session(
            key,
            provider=session.provider,
            model=external.model or session.model,
            session_id=session.session_id,
            repo_name=repo_name if repo_path is not None else session.repo_name,
            repo_path=repo_path if repo_path is not None else session.repo_path,
            label=f"external:{session.provider}",
            pid=external.pid,
            visible=True,
        )
        return OrchestratorResult(
            text=fmt(
                "Terminal already open",
                SEP,
                f"Provider: `{session.provider}`",
                f"Session: `{session.session_id[:8]}...`",
                f"PID: `{external.pid}`" if external.pid is not None else "PID: `unknown`",
                "Reusing the existing Windows terminal; not opening a second Codex TUI.",
            )
        )

    terminal = await orch.ensure_session_terminal(
        key,
        provider=session.provider,
        model=session.model,
        session_id=session.session_id,
        cwd=session.repo_path,
    )
    if terminal is None:
        return OrchestratorResult(text="Visible terminal mode is disabled.")

    await orch._sessions.attach_session(
        key,
        provider=session.provider,
        model=session.model,
        session_id=session.session_id,
        repo_name=session.repo_name,
        repo_path=session.repo_path,
        label=f"terminal:{session.provider}",
        pid=terminal.process.pid,
        visible=True,
    )

    return OrchestratorResult(
        text=fmt(
            "Terminal ready",
            SEP,
            f"Provider: `{session.provider}`",
            f"Session: `{session.session_id[:8]}...`",
            f"PID: `{terminal.process.pid}`",
        )
    )


async def cmd_lunel(orch: Orchestrator, key: SessionKey, _text: str) -> OrchestratorResult:
    """Handle /lunel: show how to sync Lunel with the active Codex session."""
    logger.info("Lunel link requested")
    session = await orch._sessions.get_active(key)
    return OrchestratorResult(text=await _build_lunel_link(orch, session))


async def _build_lunel_link(orch: Orchestrator, session: SessionData | None) -> str:
    if session is None or session.provider != "codex" or not session.session_id:
        return fmt(
            "Link Lunel",
            SEP,
            "No active Codex session to link.",
            "Send a Codex prompt from Telegram first, then run `/lunel` again.",
        )

    repo_path = session.repo_path or "."
    model = session.model or orch.config.model
    session_id = session.session_id
    tool_path = orch.paths.ductor_home / "workspace" / "tools" / "user_tools" / "lunel_link.ps1"
    status_command = _build_lunel_lifecycle_command(
        tool_path=tool_path,
        action="status",
        repo_path=str(repo_path),
        session_id=session_id,
        ductor_home=orch.paths.ductor_home,
    )
    reconnect_command = _build_lunel_lifecycle_command(
        tool_path=tool_path,
        action="reconnect",
        repo_path=str(repo_path),
        session_id=session_id,
        ductor_home=orch.paths.ductor_home,
    )
    stop_command = _build_lunel_lifecycle_command(
        tool_path=tool_path,
        action="stop",
        repo_path=str(repo_path),
        session_id=session_id,
        ductor_home=orch.paths.ductor_home,
    )

    auto_continue_line = (
        "Auto continua: attiva. Lunel e Telegram condividono la stessa sessione; evita invii simultanei."
        if session.auto_continue_enabled
        else "Auto continua: spenta."
    )
    return fmt(
        "Link Lunel",
        SEP,
        "Doppio controllo sync: ogni sessione Codex salvata/attachata da Ductor diventa la sessione AI controllabile in Lunel.",
        "Telegram e Lunel puntano alla stessa conversation/history Codex. Il comando sotto e solo diagnostico/lifecycle.",
        "Default: riusa la sessione mobile salvata, non genera QR nuovo, e forza i tab AI Lunel sul backend Codex syncato da Ductor.",
        f"Repository: `{repo_path}`",
        f"Codex session: `{session_id}`",
        f"Model: `{model}`",
        f"Tool: `{tool_path}`",
        auto_continue_line,
        SEP,
        "Diagnostica status:\n```powershell\n" + status_command + "\n```",
        "Reconnect bridge se il telefono perde il tunnel:\n```powershell\n" + reconnect_command + "\n```",
        "Stop bridge:\n```powershell\n" + stop_command + "\n```",
        SEP,
        "Sul telefono: apri i tab AI. La sessione Ductor/Codex attachata deve essere gia selezionabile e controllabile.",
        "Se il tunnel Lunel non e aperto, apri Past Sessions e seleziona il session code mostrato da `status`.",
        "Usa `-New` solo per creare un nuovo QR. Usa `-NoDoubleControl` solo per disattivare il doppio controllo.",
    )


def _build_lunel_lifecycle_command(
    *,
    tool_path: Path,
    action: str,
    repo_path: str,
    session_id: str,
    ductor_home: Path,
) -> str:
    args = [
        "powershell.exe",
        "-NoProfile",
        "-ExecutionPolicy",
        "Bypass",
        "-File",
        str(tool_path),
        action,
        "-DuctorHome",
        str(ductor_home),
    ]
    if action in {"start", "reconnect"}:
        args += [
            "-RootDir",
            repo_path,
            "-SessionId",
            session_id,
            "-ExtraPorts",
            "3000,15173",
        ]
    return subprocess.list2cmdline(args)


async def cmd_detach(orch: Orchestrator, key: SessionKey, _text: str) -> OrchestratorResult:
    """Handle /detach."""
    logger.info("Detach requested")
    cleared = await orch._sessions.clear_attachment(key)
    if cleared is None:
        return OrchestratorResult(text="No active attachment.")
    return OrchestratorResult(text="Attachment cleared.")


async def cmd_memory(orch: Orchestrator, _key: SessionKey, _text: str) -> OrchestratorResult:
    """Handle /memory."""
    logger.info("Memory requested")
    content = await asyncio.to_thread(read_mainmemory, orch.paths)
    if not content.strip():
        return OrchestratorResult(
            text=fmt(
                t("memory.header"),
                SEP,
                t("memory.empty"),
                SEP,
                t("memory.empty_tip"),
            ),
        )
    return OrchestratorResult(
        text=fmt(
            t("memory.header"),
            SEP,
            content,
            SEP,
            t("memory.filled_tip"),
        ),
    )


async def cmd_sessions(orch: Orchestrator, key: SessionKey, _text: str) -> OrchestratorResult:
    """Handle /sessions."""
    logger.info("Sessions requested")
    resp = await session_selector_start(orch, key.chat_id)
    return OrchestratorResult(text=resp.text, buttons=resp.buttons)


async def cmd_tasks(orch: Orchestrator, key: SessionKey, _text: str) -> OrchestratorResult:
    """Handle /tasks."""
    logger.info("Tasks requested")
    hub = orch.task_hub
    if hub is None:
        return OrchestratorResult(
            text=fmt(t("tasks.header"), SEP, t("tasks.disabled")),
        )
    resp = task_selector_start(hub, key.chat_id)
    return OrchestratorResult(text=resp.text, buttons=resp.buttons)


async def cmd_cron(orch: Orchestrator, _key: SessionKey, _text: str) -> OrchestratorResult:
    """Handle /cron."""
    logger.info("Cron requested")
    resp = await cron_selector_start(orch)
    return OrchestratorResult(text=resp.text, buttons=resp.buttons)


async def cmd_upgrade(_orch: Orchestrator, _key: SessionKey, _text: str) -> OrchestratorResult:
    """Handle /upgrade: check for updates and offer upgrade."""
    logger.info("Upgrade check requested")

    from ductor_bot.infra.install import detect_install_mode

    if detect_install_mode() == "dev":
        return OrchestratorResult(
            text=fmt(
                t("upgrade.dev_header"),
                SEP,
                t("upgrade.dev_body"),
            ),
        )

    info = await check_pypi(fresh=True)

    if info is None:
        return OrchestratorResult(
            text=t("upgrade.pypi_unreachable"),
        )

    if not info.update_available:
        keyboard = ButtonGrid(
            rows=[
                [
                    Button(
                        text=t("upgrade.btn_changelog", version=info.current),
                        callback_data=f"upg:cl:{info.current}",
                    )
                ],
            ]
        )
        return OrchestratorResult(
            text=fmt(
                t("upgrade.up_to_date_header"),
                SEP,
                t("upgrade.up_to_date_body", current=info.current, latest=info.latest),
            ),
            buttons=keyboard,
        )

    keyboard = ButtonGrid(
        rows=[
            [
                Button(
                    text=t("upgrade.btn_changelog", version=info.latest),
                    callback_data=f"upg:cl:{info.latest}",
                )
            ],
            [
                Button(
                    text=t("upgrade.btn_yes"),
                    callback_data=f"upg:yes:{info.latest}",
                ),
                Button(text=t("upgrade.btn_not_now"), callback_data="upg:no"),
            ],
        ]
    )

    return OrchestratorResult(
        text=fmt(
            t("upgrade.available_header"),
            SEP,
            t("upgrade.available_body", current=info.current, latest=info.latest),
        ),
        buttons=keyboard,
    )


def _build_codex_cache_block(orch: Orchestrator) -> str:
    """Build the Codex model cache section for /diagnose."""
    if not orch._observers.codex_cache_obs:
        return "\n🔄 " + t("diagnose.codex_cache_not_init")
    cache = orch._observers.codex_cache_obs.get_cache()
    if not cache or not cache.models:
        return "\n🔄 " + t("diagnose.codex_cache_not_loaded")
    default_model = next((m.id for m in cache.models if m.is_default), "N/A")
    return "\n🔄 " + t(
        "diagnose.codex_cache_info",
        updated=cache.last_updated,
        count=len(cache.models),
        default=default_model,
    )


def _build_diagnose_health_block(orch: Orchestrator) -> str:
    """Build the multi-agent health section for /diagnose."""
    supervisor = orch._supervisor
    if supervisor is None:
        return ""
    status_icon = {"running": "●", "starting": "◐", "crashed": "✖", "stopped": "○"}
    agent_lines = ["\n" + t("diagnose.health_header")]
    for name in sorted(supervisor.health.keys()):
        h = supervisor.health[name]
        icon = status_icon.get(h.status, "?")
        role = "main" if name == "main" else "sub"
        line = f"  {icon} `{name}` [{role}] — {h.status}"
        if h.status == "running" and h.uptime_human:
            line += f" ({h.uptime_human})"
        if h.restart_count > 0:
            line += f" | restarts: {h.restart_count}"
        if h.status == "crashed" and h.last_crash_error:
            line += f"\n      `{h.last_crash_error[:100]}`"
        agent_lines.append(line)
    return "\n".join(agent_lines)


def _resolve_log_path(orch: Orchestrator) -> Path:
    """Return the best available log file path.

    Sub-agents don't have their own log files — fall back to the central
    log in the main ductor home (parent of ``agents/<name>``).
    """
    log_path = orch.paths.logs_dir / "agent.log"
    if not log_path.exists():
        main_logs = orch.paths.ductor_home.parent.parent / "logs" / "agent.log"
        if main_logs.exists():
            return main_logs
    return log_path


async def cmd_diagnose(orch: Orchestrator, _key: SessionKey, _text: str) -> OrchestratorResult:
    """Handle /diagnose."""
    logger.info("Diagnose requested")
    version = get_current_version()
    effective_model, effective_provider = orch.resolve_runtime_target(orch._config.model)
    info_block = (
        f"{t('diagnose.version_line', version=version)}\n"
        f"{t('diagnose.configured_line', provider=orch._config.provider, model=orch._config.model)}\n"
        f"{t('diagnose.effective_line', provider=effective_provider, model=effective_model)}"
    )

    cache_block = _build_codex_cache_block(orch)
    agent_block = _build_diagnose_health_block(orch)

    log_tail = await _read_log_tail(_resolve_log_path(orch))
    log_block = (
        f"{t('diagnose.log_header')}\n```\n{log_tail}\n```" if log_tail else t("diagnose.no_log")
    )

    return OrchestratorResult(
        text=fmt(t("diagnose.header"), SEP, info_block, cache_block, agent_block, SEP, log_block),
    )


# -- Helpers ------------------------------------------------------------------


def _build_agent_health_block(orch: Orchestrator) -> str:
    """Build the multi-agent health section for /status (main agent only)."""
    supervisor = orch._supervisor
    if supervisor is None or len(supervisor.health) <= 1:
        return ""

    status_icon = {
        "running": "●",
        "starting": "◐",
        "crashed": "✖",
        "stopped": "○",
    }
    agent_lines = [t("status.agents_header")]
    for name in sorted(supervisor.health.keys()):
        if name == "main":
            continue
        h = supervisor.health[name]
        icon = status_icon.get(h.status, "?")
        line = f"  {icon} {name} — {h.status}"
        if h.status == "running" and h.uptime_human:
            line += f" ({h.uptime_human})"
        if h.restart_count > 0:
            line += f" ⟳{h.restart_count}"
        if h.status == "crashed" and h.last_crash_error:
            line += f"\n      {h.last_crash_error[:80]}"
        agent_lines.append(line)
    return "\n".join(agent_lines)


async def _build_status(orch: Orchestrator, key: SessionKey) -> str:  # noqa: C901
    """Build the /status response text."""
    runtime_model, _runtime_provider = orch.resolve_runtime_target(orch._config.model)
    configured_model = orch._config.model

    def _model_line(model_name: str) -> str:
        if model_name == configured_model:
            return t("status.model_line", model=model_name)
        return t("status.model_line_configured", model=model_name, configured=configured_model)

    session = await orch._sessions.get_active(key)
    branch = await get_git_branch(session.repo_path if session else None)
    branch_line = f"Branch: `{branch}`\n" if branch else ""
    repo_line = (
        f"Repository: {session.repo_name}\nPath: `{session.repo_path}`\n{branch_line}"
        if session and session.repo_name and session.repo_path
        else ""
    )
    attached_line = (
        f"Attached: `{session.attached_label}`"
        + (f" (pid={session.attached_pid})" if session.attached_pid is not None else "")
        + (" [visible]" if session.attached_visible else "")
        + "\n"
        if session and session.attached_label
        else ""
    )
    if session:
        sid_display = session.session_id[:8] + "..." if session.session_id else "pending"
        topic_line = (
            f"{t('status.topic_line', topic=session.topic_name)}\n" if session.topic_name else ""
        )
        session_block = (
            f"{topic_line}"
            f"{repo_line}"
            f"{attached_line}"
            f"{t('status.session_line', sid=sid_display)}\n"
            f"{t('status.messages_line', count=session.message_count)}\n"
            f"{t('status.tokens_line', tokens=f'{session.total_tokens:,}')}\n"
            f"{t('status.cost_line', cost=f'{session.total_cost_usd:.4f}')}\n"
            f"Response profile: {response_profile_label(session.response_profile)}\n"
            f"Auto continua: {'attiva' if session.auto_continue_enabled is True else 'spenta'}\n"
            f"{_model_line(session.model)}"
        )
    else:
        session_block = f"{repo_line}{attached_line}{t('status.no_session')}\n{_model_line(runtime_model)}"

    bg_tasks = orch.active_background_tasks(key.chat_id)
    bg_block = ""
    if bg_tasks:
        import time

        bg_lines = [t("status.bg_header", count=len(bg_tasks))]
        for bg_t in bg_tasks:
            age = time.monotonic() - bg_t.submitted_at
            bg_lines.append(f"  `{bg_t.task_id}` {bg_t.prompt[:40]}... ({age:.0f}s)")
        bg_block = "\n".join(bg_lines)

    auth = await asyncio.to_thread(check_all_auth)
    auth_lines: list[str] = []
    for provider, result in auth.items():
        age_label = f" ({result.age_human})" if result.age_human else ""
        auth_lines.append(f"  [{provider}] {result.status.value}{age_label}")
    auth_block = t("status.auth_header") + "\n" + "\n".join(auth_lines)

    active = orch.list_active_processes(key.chat_id, key.topic_id)
    active_block = ""
    if active:
        lines = ["Active processes:"]
        for proc in active:
            runtime = f"{proc.provider}/{proc.model}" if proc.provider and proc.model else proc.label
            suffix = "visible" if proc.visible else "headless"
            resume = f" sid={proc.resume_session[:8]}..." if proc.resume_session else ""
            cwd = f" cwd=`{proc.cwd}`" if proc.cwd else ""
            lines.append(f"  - {runtime} pid={proc.process.pid} {suffix}{resume}{cwd}")
        active_block = "\n".join(lines)

    streaming_cfg = orch._config.streaming
    streaming_block = "\n".join(
        [
            "Streaming visibility:",
            f"  Reasoning stream: {'on' if streaming_cfg.show_reasoning_stream else 'off'}",
            f"  Tool progress: {'on' if streaming_cfg.show_tool_progress else 'off'}",
            f"  Thinking indicator: {'on' if streaming_cfg.show_thinking_indicator else 'off'}",
        ]
    )

    agent_block = _build_agent_health_block(orch)

    blocks = [t("status.header"), SEP, session_block]
    if bg_block:
        blocks += [SEP, bg_block]
    if active_block:
        blocks += [SEP, active_block]
    blocks += [SEP, auth_block, SEP, streaming_block]
    if agent_block:
        blocks += [SEP, agent_block]
    return fmt(*blocks)


async def _build_active(orch: Orchestrator, key: SessionKey) -> str:
    """Build the /active response text."""
    session = await orch._sessions.get_active(key)
    branch = await get_git_branch(session.repo_path if session else None)
    lines: list[str] = []

    if session and session.repo_name and session.repo_path:
        lines.append(f"Repository: {session.repo_name}")
        lines.append(f"Path: `{session.repo_path}`")
        if branch:
            lines.append(f"Branch: `{branch}`")

    if session and session.attached_label:
        attach = f"Attached: `{session.attached_label}`"
        if session.attached_pid is not None:
            attach += f" (pid={session.attached_pid})"
        if session.attached_visible:
            attach += " [visible]"
        lines.append(attach)

    active = orch.list_active_processes(key.chat_id, key.topic_id)
    if active:
        lines.append("")
        lines.append("Active processes:")
        for proc in active:
            runtime = f"{proc.provider}/{proc.model}" if proc.provider and proc.model else proc.label
            suffix = "visible" if proc.visible else "headless"
            if proc.persistent:
                suffix += "/persistent"
            suffix += "/busy" if proc.busy else "/idle"
            resume = f" sid={proc.resume_session[:8]}..." if proc.resume_session else ""
            lines.append(f"- {runtime} pid={proc.process.pid} {suffix}{resume}")
            if proc.cwd:
                lines.append(f"  cwd: `{proc.cwd}`")
    else:
        lines.append("No active runs.")
        lines.append("Use `/new` then send a prompt.")
        lines.append("Use `/session <prompt>` to create a named session.")
        lines.append("Use `/attach` or `/attach codex <session_id>` to attach an existing session.")

    return fmt("**Active Runs**", SEP, "\n".join(lines))


async def _read_log_tail(log_path: Path, lines: int = 50) -> str:
    """Read the last *lines* of a log file without blocking the event loop."""

    def _read() -> str:
        if not log_path.is_file():
            return ""
        try:
            text = log_path.read_text(encoding="utf-8", errors="replace")
            return "\n".join(text.strip().splitlines()[-lines:])
        except OSError:
            return "(could not read log file)"

    return await asyncio.to_thread(_read)
