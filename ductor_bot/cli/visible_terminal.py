"""Persistent visible terminal host for Windows provider runs."""

from __future__ import annotations

import asyncio
import json
import time
from collections.abc import AsyncGenerator, Callable
from dataclasses import dataclass
from pathlib import Path
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any

from ductor_bot.cli.base import CLIConfig
from ductor_bot.cli.stream_events import ResultEvent, StreamEvent
from ductor_bot.cli.types import CLIResponse
from ductor_bot.infra.platform import process_creation_flags

if TYPE_CHECKING:
    from ductor_bot.cli.process_registry import TrackedProcess

_POLL_MS = 0.1

_HOST_SCRIPT = r"""
param([string]$RequestsDir)
$ErrorActionPreference = 'Continue'

Write-Host 'ductor terminal ready'
Write-Host "watching requests in: $RequestsDir"

while ($true) {
  $requestFile = Get-ChildItem -Path $RequestsDir -Filter '*.json' -ErrorAction SilentlyContinue |
    Sort-Object LastWriteTime |
    Select-Object -First 1

  if (-not $requestFile) {
    Start-Sleep -Milliseconds 100
    continue
  }

  $request = Get-Content $requestFile.FullName -Raw | ConvertFrom-Json
  Remove-Item $requestFile.FullName -Force -ErrorAction SilentlyContinue

  $outputFile = $request.output_file
  $doneFile = $request.done_file
  $cwd = $request.cwd
  $envMap = $request.env
  $command = @($request.command)

  if ($cwd) {
    Set-Location -LiteralPath $cwd
  }

  Write-Host ''
  Write-Host ('=' * 72)
  if ($cwd) {
    Write-Host "cwd: $cwd"
  }
  Write-Host ("running: " + ($command -join ' '))
  Write-Host ('=' * 72)

  if ($envMap) {
    foreach ($prop in $envMap.PSObject.Properties) {
      [System.Environment]::SetEnvironmentVariable($prop.Name, [string]$prop.Value, 'Process')
    }
  }

  if (Test-Path $outputFile) {
    Remove-Item $outputFile -Force -ErrorAction SilentlyContinue
  }
  if (Test-Path $doneFile) {
    Remove-Item $doneFile -Force -ErrorAction SilentlyContinue
  }

  $exitCode = 0
  try {
    if ($command.Count -gt 1) {
      & $command[0] @($command[1..($command.Count - 1)]) 2>&1 | Tee-Object -FilePath $outputFile -Append
    }
    else {
      & $command[0] 2>&1 | Tee-Object -FilePath $outputFile -Append
    }
    $exitCode = $LASTEXITCODE
    if ($null -eq $exitCode) { $exitCode = 0 }
  }
  catch {
    $_ | Out-String | Tee-Object -FilePath $outputFile -Append
    $exitCode = 1
  }

  @{ exit_code = $exitCode; completed_at = (Get-Date).ToString('o') } |
    ConvertTo-Json -Compress |
    Set-Content -Path $doneFile -Encoding utf8

  Write-Host "done (exit=$exitCode)"
}
""".strip()


@dataclass(slots=True)
class VisibleTerminalHost:
    process: asyncio.subprocess.Process
    requests_dir: Path
    tracked: TrackedProcess | None


class VisibleTerminalRegistry:
    def __init__(self) -> None:
        self._hosts: dict[tuple[int, int | None], VisibleTerminalHost] = {}
        self._lock = asyncio.Lock()

    async def ensure_host(self, config: CLIConfig) -> VisibleTerminalHost:
        key = (config.chat_id, config.topic_id)
        async with self._lock:
            existing = self._hosts.get(key)
            if existing is not None and existing.process.returncode is None:
                return existing

            ductor_home = await asyncio.to_thread(lambda: Path(config.ductor_home).expanduser().resolve())
            host_dir = ductor_home / "terminals" / f"{config.transport}_{config.chat_id}_{config.topic_id or 0}"
            requests_dir = host_dir / "requests"
            await asyncio.to_thread(lambda: requests_dir.mkdir(parents=True, exist_ok=True))
            script_path = host_dir / "visible_terminal_host.ps1"
            await asyncio.to_thread(lambda: script_path.write_text(_HOST_SCRIPT, encoding="utf-8"))

            process = await asyncio.create_subprocess_exec(
                "powershell.exe",
                "-NoLogo",
                "-NoExit",
                "-ExecutionPolicy",
                "Bypass",
                "-File",
                str(script_path),
                str(requests_dir),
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
                    "terminal-host",
                    topic_id=config.topic_id,
                    provider=config.provider,
                    model=config.model or "",
                    cwd=await asyncio.to_thread(lambda: str(Path(config.working_dir).resolve())),
                    visible=True,
                    busy=False,
                    persistent=True,
                )

            host = VisibleTerminalHost(process=process, requests_dir=requests_dir, tracked=tracked)
            self._hosts[key] = host
            return host


_REGISTRY = VisibleTerminalRegistry()


def _read_text_best_effort(path: Path) -> str:
    data = path.read_bytes()
    for encoding in ("utf-8-sig", "utf-16", "utf-16-le", "utf-8"):
        try:
            return data.decode(encoding)
        except UnicodeDecodeError:
            continue
    return data.decode("utf-8", errors="replace")


def _request_env(config: CLIConfig) -> dict[str, str]:
    from ductor_bot.cli.executor import _build_subprocess_env

    return _build_subprocess_env(config) or {}


async def run_visible_streaming_terminal(  # noqa: PLR0913
    config: CLIConfig,
    exec_cmd: list[str],
    use_cwd: str | None,
    line_handler: Callable[[str], AsyncGenerator[StreamEvent, None]],
    *,
    post_handler: Callable[[Any], AsyncGenerator[StreamEvent, None]] | None = None,
    resume_session: str | None = None,
) -> AsyncGenerator[StreamEvent, None]:
    host = await _REGISTRY.ensure_host(config)
    if config.process_registry is not None and host.tracked is not None:
        config.process_registry.mark_busy(
            host.tracked,
            label=config.process_label,
            provider=config.provider,
            model=config.model or "",
            cwd=use_cwd,
            resume_session=resume_session,
        )

    run_id = f"{int(time.time() * 1000)}-{config.chat_id}"
    output_file = host.requests_dir.parent / f"{run_id}.out"
    done_file = host.requests_dir.parent / f"{run_id}.done"
    request_file = host.requests_dir / f"{run_id}.json"

    request = {
        "command": exec_cmd,
        "cwd": use_cwd,
        "output_file": str(output_file),
        "done_file": str(done_file),
        "env": _request_env(config),
    }
    request_file.write_text(json.dumps(request), encoding="utf-8")

    try:
        position = 0
        while True:
            if await asyncio.to_thread(output_file.exists):
                text = await asyncio.to_thread(_read_text_best_effort, output_file)
                if len(text) > position:
                    chunk = text[position:]
                    position = len(text)
                    for line in chunk.splitlines():
                        async for event in line_handler(line.rstrip()):
                            yield event

            if await asyncio.to_thread(done_file.exists):
                break

            await asyncio.sleep(_POLL_MS)

        result_data = json.loads(await asyncio.to_thread(_read_text_best_effort, done_file))
        exit_code = int(result_data.get("exit_code", 0))

        handler = post_handler or _default_visible_post_handler
        async for event in handler(
            SimpleNamespace(process=SimpleNamespace(returncode=exit_code), stderr_bytes=b"")
        ):
            yield event
    finally:
        if config.process_registry is not None and host.tracked is not None:
            config.process_registry.mark_idle(host.tracked, resume_session=resume_session)


async def run_visible_oneshot_terminal(
    config: CLIConfig,
    exec_cmd: list[str],
    use_cwd: str | None,
    parse_output: Callable[[bytes, bytes, int | None], CLIResponse],
    *,
    resume_session: str | None = None,
) -> CLIResponse:
    host = await _REGISTRY.ensure_host(config)
    if config.process_registry is not None and host.tracked is not None:
        config.process_registry.mark_busy(
            host.tracked,
            label=config.process_label,
            provider=config.provider,
            model=config.model or "",
            cwd=use_cwd,
            resume_session=resume_session,
        )

    run_id = f"{int(time.time() * 1000)}-{config.chat_id}"
    output_file = host.requests_dir.parent / f"{run_id}.out"
    done_file = host.requests_dir.parent / f"{run_id}.done"
    request_file = host.requests_dir / f"{run_id}.json"
    request = {
        "command": exec_cmd,
        "cwd": use_cwd,
        "output_file": str(output_file),
        "done_file": str(done_file),
        "env": _request_env(config),
    }
    request_file.write_text(json.dumps(request), encoding="utf-8")

    try:
        while not await asyncio.to_thread(done_file.exists):  # noqa: ASYNC110
            await asyncio.sleep(_POLL_MS)

        result_data = json.loads(await asyncio.to_thread(_read_text_best_effort, done_file))
        exit_code = int(result_data.get("exit_code", 0))
        stdout_text = await asyncio.to_thread(_read_text_best_effort, output_file) if await asyncio.to_thread(output_file.exists) else ""
        stdout = stdout_text.encode("utf-8")
        return parse_output(stdout, b"", exit_code)
    finally:
        if config.process_registry is not None and host.tracked is not None:
            config.process_registry.mark_idle(host.tracked, resume_session=resume_session)


async def _default_visible_post_handler(result: object) -> AsyncGenerator[StreamEvent, None]:
    returncode = getattr(getattr(result, "process", None), "returncode", 0)
    if returncode != 0:
        yield ResultEvent(type="result", result="", is_error=True, returncode=returncode)
