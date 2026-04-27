"""Codex provider backed by the shared app-server websocket protocol."""

from __future__ import annotations

import asyncio
import contextlib
import time
from collections.abc import AsyncGenerator
from pathlib import Path
from typing import TYPE_CHECKING, Any

from ductor_bot.cli.base import BaseCLI, CLIConfig
from ductor_bot.cli.codex_app_server import (
    CodexAppServerClient,
    CodexAppServerConfig,
    CodexAppServerManager,
    get_shared_codex_app_server_manager,
)
from ductor_bot.cli.codex_app_server_events import parse_codex_app_notification
from ductor_bot.cli.stream_events import ResultEvent, StreamEvent, SystemInitEvent
from ductor_bot.cli.types import CLIResponse
from ductor_bot.orchestrator.selectors.external_sessions import find_external_session

if TYPE_CHECKING:
    from ductor_bot.cli.timeout_controller import TimeoutController

_SHARED_MANAGER = get_shared_codex_app_server_manager()
_REQUEST_TIMEOUT_SECONDS = 30.0
_ABORT_POLL_SECONDS = 0.5


class CodexAppServerCLI(BaseCLI):
    def __init__(self, config: CLIConfig, *, manager: CodexAppServerManager | None = None) -> None:
        self._config = config
        self._working_dir = str(Path(config.working_dir).resolve())
        self._manager = manager or _SHARED_MANAGER

    async def send(
        self,
        prompt: str,
        resume_session: str | None = None,
        continue_session: bool = False,
        timeout_seconds: float | None = None,
        timeout_controller: TimeoutController | None = None,
    ) -> CLIResponse:
        del continue_session, timeout_seconds, timeout_controller
        accumulated: list[str] = []
        session_id = resume_session
        async for event in self.send_streaming(prompt, resume_session=resume_session):
            if isinstance(event, ResultEvent):
                return CLIResponse(
                    session_id=event.session_id or session_id,
                    result=event.result or "".join(accumulated),
                    is_error=event.is_error,
                    returncode=event.returncode,
                )
            text = getattr(event, "text", "")
            if isinstance(text, str) and text:
                accumulated.append(text)
        return CLIResponse(session_id=session_id, result="".join(accumulated))

    async def send_streaming(
        self,
        prompt: str,
        resume_session: str | None = None,
        continue_session: bool = False,
        timeout_seconds: float | None = None,
        timeout_controller: TimeoutController | None = None,
    ) -> AsyncGenerator[StreamEvent, None]:
        del continue_session, timeout_controller
        await self._adopt_running_remote_backend(resume_session)
        server = await self._manager.ensure()
        async with CodexAppServerClient(server.ws_url) as client:
            await client.initialize()
            request_cfg = CodexAppServerConfig(
                cwd=self._working_dir,
                model=self._config.model,
                approval_policy="never" if self._config.permission_mode == "bypassPermissions" else "on-request",
                sandbox="danger-full-access"
                if self._config.permission_mode == "bypassPermissions"
                else self._config.sandbox_mode,
            )

            if resume_session:
                resume = await asyncio.wait_for(
                    client.thread_resume(resume_session, request_cfg),
                    timeout=_REQUEST_TIMEOUT_SECONDS,
                )
                thread = resume.get("thread", {}) if isinstance(resume, dict) else {}
                thread_id = thread.get("id") if isinstance(thread, dict) else resume_session
            else:
                started = await asyncio.wait_for(
                    client.thread_start(request_cfg),
                    timeout=_REQUEST_TIMEOUT_SECONDS,
                )
                thread = started.get("thread", {}) if isinstance(started, dict) else {}
                thread_id = thread.get("id") if isinstance(thread, dict) else None

            if not isinstance(thread_id, str) or not thread_id:
                raise RuntimeError("Codex app-server did not return a thread id")

            yield SystemInitEvent(type="system", subtype="init", session_id=thread_id)

            client.start_reader()
            turn_start = asyncio.create_task(client.turn_start(
                thread_id=thread_id,
                user_message=self._compose_prompt(prompt),
                cwd=self._working_dir,
                model=self._config.model,
                approval_policy=request_cfg.approval_policy,
                effort=self._config.reasoning_effort,
            ))

            async for event in _stream_turn_events(
                client=client,
                turn_start=turn_start,
                thread_id=thread_id,
                timeout_seconds=timeout_seconds,
                registry=self._config.process_registry,
                chat_id=self._config.chat_id,
            ):
                yield event

    def _compose_prompt(self, prompt: str) -> str:
        parts: list[str] = []
        if self._config.system_prompt:
            parts.append(self._config.system_prompt)
        parts.append(prompt)
        if self._config.append_system_prompt:
            parts.append(self._config.append_system_prompt)
        return "\n\n".join(parts)

    async def _adopt_running_remote_backend(self, resume_session: str | None) -> None:
        if self._config.provider != "codex" or self._config.codex_backend != "app-server":
            return
        if not resume_session:
            return
        suggestion = await find_external_session(
            provider="codex",
            session_id=resume_session,
            current_repo_path=self._working_dir,
            require_remote=True,
        )
        remote_url = suggestion.remote_url if suggestion is not None else None
        if remote_url:
            await self._manager.adopt_external(remote_url)


async def _stream_turn_events(  # noqa: C901, PLR0912, PLR0913
    *,
    client: CodexAppServerClient,
    turn_start: asyncio.Task[dict[str, Any]],
    thread_id: str,
    timeout_seconds: float | None,
    registry: object,
    chat_id: int,
) -> AsyncGenerator[StreamEvent, None]:
    deadline = time.monotonic() + timeout_seconds if timeout_seconds else None
    notification_task: asyncio.Task[dict[str, Any]] | None = None
    turn_started_response_seen = False
    turn_id: str | None = None
    completed = False

    try:
        while True:
            if _was_aborted(registry, chat_id):
                await _interrupt_turn(client, thread_id=thread_id, turn_id=turn_id)
                return

            if deadline is not None and time.monotonic() >= deadline:
                await _interrupt_turn(client, thread_id=thread_id, turn_id=turn_id)
                yield ResultEvent(
                    type="result",
                    session_id=thread_id,
                    result="__TIMEOUT__",
                    is_error=True,
                )
                return

            if notification_task is None:
                notification_task = asyncio.create_task(client.next_notification())

            waitables: set[asyncio.Task[object]] = {notification_task}
            if not turn_started_response_seen:
                waitables.add(turn_start)

            wait_timeout = _wait_timeout(deadline)
            done, _pending = await asyncio.wait(
                waitables,
                timeout=wait_timeout,
                return_when=asyncio.FIRST_COMPLETED,
            )
            if not done:
                continue

            if turn_start in done:
                turn_started_response_seen = True
                try:
                    response = turn_start.result()
                except Exception as exc:
                    yield ResultEvent(
                        type="result",
                        session_id=thread_id,
                        result=str(exc),
                        is_error=True,
                        returncode=1,
                    )
                    return
                turn_id = _turn_id_from_response(response) or turn_id

            if notification_task in done:
                notification = notification_task.result()
                notification_task = None
                turn_id = _turn_id_from_notification(notification) or turn_id
                for event in parse_codex_app_notification(notification):
                    if isinstance(event, ResultEvent) and event.session_id is None:
                        event.session_id = thread_id
                    yield event
                    if isinstance(event, ResultEvent):
                        completed = True
                        return
    finally:
        if notification_task is not None:
            notification_task.cancel()
            with contextlib.suppress(BaseException):
                await notification_task
        if not completed:
            await _interrupt_turn(client, thread_id=thread_id, turn_id=turn_id)
        if not turn_start.done():
            turn_start.cancel()
            with contextlib.suppress(BaseException):
                await turn_start


def _wait_timeout(deadline: float | None) -> float:
    if deadline is None:
        return _ABORT_POLL_SECONDS
    return max(0.0, min(_ABORT_POLL_SECONDS, deadline - time.monotonic()))


def _was_aborted(registry: object, chat_id: int) -> bool:
    checker = getattr(registry, "was_aborted", None)
    return bool(checker(chat_id)) if callable(checker) else False


async def _interrupt_turn(
    client: CodexAppServerClient,
    *,
    thread_id: str,
    turn_id: str | None,
) -> None:
    if not turn_id:
        return
    with contextlib.suppress(Exception):
        await client.turn_interrupt(thread_id=thread_id, turn_id=turn_id)


def _turn_id_from_response(response: dict[str, Any]) -> str | None:
    turn = response.get("turn")
    if isinstance(turn, dict):
        turn_id = turn.get("id")
        return turn_id if isinstance(turn_id, str) else None
    turn_id = response.get("turnId")
    return turn_id if isinstance(turn_id, str) else None


def _turn_id_from_notification(notification: dict[str, Any]) -> str | None:
    if notification.get("method") != "turn/started":
        return None
    params = notification.get("params")
    if not isinstance(params, dict):
        return None
    turn = params.get("turn")
    if not isinstance(turn, dict):
        return None
    turn_id = turn.get("id")
    return turn_id if isinstance(turn_id, str) else None
