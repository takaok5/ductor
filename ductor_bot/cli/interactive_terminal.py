"""Launch and track real interactive provider terminals on Windows."""

from __future__ import annotations

import asyncio
import contextlib
import subprocess
from dataclasses import dataclass
from pathlib import Path
from shutil import which

from ductor_bot.cli.base import CLIConfig
from ductor_bot.cli.codex_app_server import get_shared_codex_app_server_manager
from ductor_bot.cli.codex_flags import with_codex_session_args
from ductor_bot.cli.process_registry import TrackedProcess
from ductor_bot.infra.platform import process_creation_flags
from ductor_bot.infra.process_tree import force_kill_process_tree, terminate_process_tree


@dataclass(slots=True)
class InteractiveTerminal:
    process: asyncio.subprocess.Process
    tracked: TrackedProcess | None
    session_id: str
    provider: str
    cwd: str


class InteractiveTerminalManager:
    def __init__(self) -> None:
        self._terminals: dict[tuple[int, int | None, str, str], InteractiveTerminal] = {}
        self._lock = asyncio.Lock()

    async def ensure(
        self,
        config: CLIConfig,
        *,
        session_id: str,
    ) -> InteractiveTerminal | None:
        if not config.visible_terminal or not session_id:
            return None

        key = _terminal_key(config)
        async with self._lock:
            existing = self._terminals.get(key)
            if existing is not None and existing.process.returncode is None:
                if existing.session_id == session_id:
                    return existing
                await _stop_terminal(config, existing)

            terminal = await _launch_terminal(config, session_id)
            self._terminals[key] = terminal
            return terminal


_MANAGER = InteractiveTerminalManager()


async def ensure_interactive_terminal(config: CLIConfig, *, session_id: str) -> InteractiveTerminal | None:
    return await _MANAGER.ensure(config, session_id=session_id)


async def _stop_terminal(config: CLIConfig, terminal: InteractiveTerminal) -> None:
    if terminal.process.returncode is None:
        with contextlib.suppress(ProcessLookupError):
            terminate_process_tree(terminal.process.pid)
        try:
            await asyncio.wait_for(terminal.process.wait(), timeout=5)
        except TimeoutError:
            with contextlib.suppress(ProcessLookupError):
                force_kill_process_tree(terminal.process.pid)
            with contextlib.suppress(ProcessLookupError, RuntimeError):
                await terminal.process.wait()
    if config.process_registry is not None and terminal.tracked is not None:
        config.process_registry.unregister(terminal.tracked)


def _terminal_key(config: CLIConfig) -> tuple[int, int | None, str, str]:
    backend = config.codex_backend if config.provider == "codex" else ""
    return (config.chat_id, config.topic_id, config.provider, backend)


async def _build_provider_command(config: CLIConfig, session_id: str) -> list[str]:
    if config.provider == "codex":
        cmd = [which("codex") or "codex", "resume"]
        cmd += with_codex_session_args(
            list(config.cli_parameters),
            permission_mode=config.permission_mode,
            sandbox_mode=config.sandbox_mode,
        )
        if config.codex_backend == "app-server":
            server = await get_shared_codex_app_server_manager().ensure()
            cmd += ["--remote", server.ws_url]
        if config.model:
            cmd += ["-m", config.model]
        cmd.append(session_id)
        return cmd

    if config.provider == "claude":
        cmd = [which("claude") or "claude", "--resume", session_id]
        if config.model:
            cmd += ["--model", config.model]
        return cmd

    raise ValueError(f"Interactive terminal not supported for provider {config.provider}")


async def _cmd_resume_script(config: CLIConfig, session_id: str, *, resolved_cwd: str) -> str:
    argv = await _build_provider_command(config, session_id)
    cd_cmd = f"cd /d {subprocess.list2cmdline([resolved_cwd])}"
    resume_cmd = subprocess.list2cmdline(argv)
    return f"{cd_cmd} && {resume_cmd}"


async def _terminal_launcher_args(
    config: CLIConfig,
    session_id: str,
    *,
    resolved_cwd: str,
) -> list[str]:
    title = f"ductor {config.provider} {session_id[:8]}"
    cmd_script = await _cmd_resume_script(config, session_id, resolved_cwd=resolved_cwd)
    cmd_args = ["cmd.exe", "/d", "/k", cmd_script]
    wt = which("wt") or which("wt.exe")
    if wt:
        return [
            wt,
            "new-tab",
            "--title",
            title,
            "--startingDirectory",
            resolved_cwd,
            *cmd_args,
        ]
    return cmd_args


async def _launch_terminal(config: CLIConfig, session_id: str) -> InteractiveTerminal:
    resolved_cwd = await asyncio.to_thread(lambda: str(Path(config.working_dir).resolve()))
    launcher_args = await _terminal_launcher_args(config, session_id, resolved_cwd=resolved_cwd)
    process = await asyncio.create_subprocess_exec(
        *launcher_args,
        stdin=None,
        stdout=None,
        stderr=None,
        creationflags=process_creation_flags(visible_terminal=True),
    )

    tracked = None
    if config.process_registry is not None:
        tracked = config.process_registry.register(
            config.chat_id,
            process,
            f"terminal:{config.provider}",
            topic_id=config.topic_id,
            provider=config.provider,
            model=config.model or "",
            cwd=resolved_cwd,
            resume_session=session_id,
            visible=True,
            busy=False,
            persistent=True,
        )

    return InteractiveTerminal(
        process=process,
        tracked=tracked,
        session_id=session_id,
        provider=config.provider,
        cwd=resolved_cwd,
    )
