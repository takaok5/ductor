"""Codex provider backed by the shared app-server websocket protocol."""

from __future__ import annotations

import asyncio
import contextlib
import logging
import time
from collections.abc import AsyncGenerator
from pathlib import Path
from typing import TYPE_CHECKING, Any

from ductor_bot.cli.base import BaseCLI, CLIConfig
from ductor_bot.cli.codex_app_server import (
    CodexAppServerClient,
    CodexAppServerConfig,
    CodexAppServerManager,
    get_scoped_codex_app_server_manager,
    get_shared_codex_app_server_manager,
)
from ductor_bot.cli.codex_app_server_events import parse_codex_app_notification
from ductor_bot.cli.stream_events import (
    ResultEvent,
    StreamEvent,
    SystemInitEvent,
    UserInputOption,
    UserInputQuestion,
)
from ductor_bot.cli.types import CLIResponse
from ductor_bot.cli.user_input_auto_reply import auto_answer_user_input
from ductor_bot.cli.user_input_registry import PendingUserInput, get_pending_user_input_registry
from ductor_bot.orchestrator.selectors.external_sessions import find_external_session
from ductor_bot.session.key import SessionKey

if TYPE_CHECKING:
    from ductor_bot.cli.timeout_controller import TimeoutController

_SHARED_MANAGER = get_shared_codex_app_server_manager()
_REQUEST_TIMEOUT_SECONDS = 30.0
_INTERRUPT_TIMEOUT_SECONDS = 5.0
_ABORT_POLL_SECONDS = 0.5
logger = logging.getLogger(__name__)


class CodexAppServerCLI(BaseCLI):
    def __init__(self, config: CLIConfig, *, manager: CodexAppServerManager | None = None) -> None:
        self._config = config
        self._working_dir = str(Path(config.working_dir).resolve())
        self._manager = manager or get_scoped_codex_app_server_manager(
            config.provider_process_scope_id
        )

    async def send(
        self,
        prompt: str,
        resume_session: str | None = None,
        continue_session: bool = False,
        timeout_seconds: float | None = None,
        timeout_controller: TimeoutController | None = None,
    ) -> CLIResponse:
        del continue_session, timeout_controller
        accumulated: list[str] = []
        session_id = resume_session
        async for event in self.send_streaming(
            prompt,
            resume_session=resume_session,
            timeout_seconds=timeout_seconds,
        ):
            if isinstance(event, ResultEvent):
                timed_out = (event.result or "").startswith("__TIMEOUT__")
                return CLIResponse(
                    session_id=event.session_id or session_id,
                    result="" if timed_out else (event.result or "".join(accumulated)),
                    is_error=event.is_error,
                    returncode=event.returncode,
                    timed_out=timed_out,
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
            try:
                await asyncio.wait_for(client.initialize(), timeout=_REQUEST_TIMEOUT_SECONDS)
            except TimeoutError:
                yield ResultEvent(
                    type="result",
                    session_id=resume_session,
                    result="Codex app-server initialize timed out",
                    is_error=True,
                    returncode=1,
                )
                return
            request_cfg = CodexAppServerConfig(
                cwd=self._working_dir,
                model=self._config.model or None,
                approval_policy="never" if self._config.permission_mode == "bypassPermissions" else "on-request",
                sandbox="danger-full-access"
                if self._config.permission_mode == "bypassPermissions"
                else self._config.sandbox_mode,
            )

            if resume_session:
                try:
                    resume = await asyncio.wait_for(
                        client.thread_resume(resume_session, request_cfg),
                        timeout=_REQUEST_TIMEOUT_SECONDS,
                    )
                except Exception as exc:
                    if not _is_recoverable_resume_error(exc):
                        raise
                    logger.warning(
                        "Codex app-server resume failed; starting a fresh thread session=%s",
                        resume_session,
                        exc_info=True,
                    )
                    async for event in self._send_streaming_fresh_thread(
                        prompt,
                        server.ws_url,
                        request_cfg,
                        timeout_seconds,
                    ):
                        yield event
                    return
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
                collaboration_mode=self._config.codex_collaboration_mode,
            ))

            async for event in _stream_turn_events(
                client=client,
                turn_start=turn_start,
                thread_id=thread_id,
                timeout_seconds=timeout_seconds,
                registry=self._config.process_registry,
                key=SessionKey(chat_id=self._config.chat_id, topic_id=self._config.topic_id),
            ):
                yield event

    async def _send_streaming_fresh_thread(
        self,
        prompt: str,
        ws_url: str,
        request_cfg: CodexAppServerConfig,
        timeout_seconds: float | None,
    ) -> AsyncGenerator[StreamEvent, None]:
        async with CodexAppServerClient(ws_url) as client:
            try:
                await asyncio.wait_for(client.initialize(), timeout=_REQUEST_TIMEOUT_SECONDS)
            except TimeoutError:
                yield ResultEvent(
                    type="result",
                    session_id=None,
                    result="Codex app-server initialize timed out",
                    is_error=True,
                    returncode=1,
                )
                return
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
            turn_start = asyncio.create_task(
                client.turn_start(
                    thread_id=thread_id,
                    user_message=self._compose_prompt(prompt),
                    cwd=self._working_dir,
                    model=self._config.model,
                    approval_policy=request_cfg.approval_policy,
                    effort=self._config.reasoning_effort,
                    collaboration_mode=self._config.codex_collaboration_mode,
                )
            )

            async for event in _stream_turn_events(
                client=client,
                turn_start=turn_start,
                thread_id=thread_id,
                timeout_seconds=timeout_seconds,
                registry=self._config.process_registry,
                key=SessionKey(chat_id=self._config.chat_id, topic_id=self._config.topic_id),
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


def _is_recoverable_resume_error(exc: Exception) -> bool:
    message = str(exc).lower()
    return "websocket" in message or "unexpected websocket message type" in message


async def _stream_turn_events(  # noqa: C901, PLR0912, PLR0913, PLR0915
    *,
    client: CodexAppServerClient,
    turn_start: asyncio.Task[dict[str, Any]],
    thread_id: str,
    timeout_seconds: float | None,
    registry: object,
    key: SessionKey,
) -> AsyncGenerator[StreamEvent, None]:
    deadline = time.monotonic() + timeout_seconds if timeout_seconds else None
    notification_task: asyncio.Task[dict[str, Any]] | None = None
    turn_started_response_seen = False
    turn_id: str | None = None
    completed = False

    try:
        while True:
            if _was_aborted(registry, key.chat_id):
                await _interrupt_turn(client, thread_id=thread_id, turn_id=turn_id)
                return

            if deadline is not None and time.monotonic() >= deadline:
                await _interrupt_turn(client, thread_id=thread_id, turn_id=turn_id)
                completed = True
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
                pending_input = _pending_user_input_from_notification(notification, key)
                if pending_input is not None:
                    auto_response = auto_answer_user_input(pending_input)
                    if auto_response is not None:
                        get_pending_user_input_registry().unregister(pending_input)
                        await client.respond(pending_input.request_id, auto_response)
                        continue
                    yield pending_input.to_event()
                    try:
                        input_response = await _wait_for_user_input_response(
                            pending_input,
                            deadline=deadline,
                            registry=registry,
                            chat_id=key.chat_id,
                        )
                    finally:
                        get_pending_user_input_registry().unregister(pending_input)
                    if input_response is None:
                        await _interrupt_turn(client, thread_id=thread_id, turn_id=turn_id)
                        if deadline is not None and time.monotonic() >= deadline:
                            completed = True
                            yield ResultEvent(
                                type="result",
                                session_id=thread_id,
                                result="__TIMEOUT__",
                                is_error=True,
                            )
                        return
                    await client.respond(pending_input.request_id, input_response)
                    continue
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
        await asyncio.wait_for(
            client.turn_interrupt(thread_id=thread_id, turn_id=turn_id),
            timeout=_INTERRUPT_TIMEOUT_SECONDS,
        )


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


def _pending_user_input_from_notification(
    notification: dict[str, Any],
    key: SessionKey,
) -> PendingUserInput | None:
    if notification.get("method") != "item/tool/requestUserInput":
        return None
    request_id = notification.get("id")
    if not isinstance(request_id, (int, str)):
        return None
    params = notification.get("params")
    if not isinstance(params, dict):
        return None
    questions = _parse_user_input_questions(params.get("questions"))
    return get_pending_user_input_registry().register(
        key,
        request_id=request_id,
        thread_id=_string_param(params, "threadId"),
        turn_id=_string_param(params, "turnId"),
        item_id=_string_param(params, "itemId"),
        questions=questions,
    )


def _parse_user_input_questions(raw_questions: object) -> tuple[UserInputQuestion, ...]:
    if not isinstance(raw_questions, list):
        return ()
    questions: list[UserInputQuestion] = []
    for idx, raw_question in enumerate(raw_questions):
        if not isinstance(raw_question, dict):
            continue
        raw_options = raw_question.get("options")
        options: list[UserInputOption] = []
        if isinstance(raw_options, list):
            for raw_option in raw_options:
                if not isinstance(raw_option, dict):
                    continue
                label = str(raw_option.get("label") or "").strip()
                if not label:
                    continue
                options.append(
                    UserInputOption(
                        label=label,
                        description=str(raw_option.get("description") or ""),
                    )
                )
        question_id = str(raw_question.get("id") or f"q{idx + 1}")
        question_text = str(raw_question.get("question") or "")
        questions.append(
            UserInputQuestion(
                id=question_id,
                header=str(raw_question.get("header") or ""),
                question=question_text,
                is_other=bool(raw_question.get("isOther")),
                is_secret=bool(raw_question.get("isSecret")),
                options=options,
            )
        )
    return tuple(questions)


def _string_param(params: dict[str, Any], key: str) -> str:
    value = params.get(key)
    return value if isinstance(value, str) else ""


async def _wait_for_user_input_response(
    pending_input: PendingUserInput,
    *,
    deadline: float | None,
    registry: object,
    chat_id: int,
) -> dict[str, Any] | None:
    while True:
        if _was_aborted(registry, chat_id):
            return None
        if deadline is not None and time.monotonic() >= deadline:
            return None
        try:
            return await asyncio.wait_for(
                pending_input.wait(),
                timeout=_wait_timeout(deadline),
            )
        except TimeoutError:
            continue
