"""Tests for the Codex app-server-backed CLI provider."""

from __future__ import annotations

import asyncio
from unittest.mock import AsyncMock, MagicMock, patch

from ductor_bot.cli.base import CLIConfig
from ductor_bot.cli.codex_app_server import get_scoped_codex_app_server_manager
from ductor_bot.cli.codex_app_server_provider import CodexAppServerCLI
from ductor_bot.cli.stream_events import (
    AssistantTextDelta,
    ResultEvent,
    SystemInitEvent,
    ThinkingEvent,
    UserInputRequestEvent,
)
from ductor_bot.cli.user_input_registry import get_pending_user_input_registry
from ductor_bot.session.key import SessionKey


async def test_send_streaming_uses_thread_start_and_turn_start() -> None:
    manager = MagicMock()
    manager.ensure = AsyncMock(return_value=MagicMock(ws_url="ws://127.0.0.1:5555"))
    client = AsyncMock()
    client.__aenter__.return_value = client
    client.__aexit__.return_value = None
    client.initialize = AsyncMock(return_value={})
    client.thread_start = AsyncMock(return_value={"thread": {"id": "th-1"}})
    client.turn_start = AsyncMock(return_value={"turnId": "turn-1"})
    client.start_reader = MagicMock()
    client.next_notification = AsyncMock(
        side_effect=[
            {"method": "item/reasoning/textDelta", "params": {"delta": "thinking"}},
            {"method": "item/agentMessage/delta", "params": {"delta": "hello"}},
            {"method": "turn/completed", "params": {"threadId": "th-1", "turn": {"status": "completed"}}},
        ]
    )

    with patch("ductor_bot.cli.codex_app_server_provider.CodexAppServerClient", return_value=client):
        cli = CodexAppServerCLI(
            CLIConfig(provider="codex", model="gpt-5.4", working_dir="C:/repo"), manager=manager
        )
        events = [event async for event in cli.send_streaming("hello")]

    assert any(isinstance(e, ThinkingEvent) for e in events)
    assert any(isinstance(e, AssistantTextDelta) and e.text == "hello" for e in events)
    assert any(isinstance(e, ResultEvent) and e.session_id == "th-1" for e in events)
    client.thread_start.assert_awaited_once()
    client.turn_start.assert_awaited_once()


async def test_send_streaming_returns_error_when_initialize_times_out() -> None:
    manager = MagicMock()
    manager.ensure = AsyncMock(return_value=MagicMock(ws_url="ws://127.0.0.1:5555"))
    client = AsyncMock()
    client.__aenter__.return_value = client
    client.__aexit__.return_value = None

    async def _hang_initialize() -> dict[str, object]:
        await asyncio.sleep(3600)
        return {}

    client.initialize = AsyncMock(side_effect=_hang_initialize)
    client.thread_start = AsyncMock(return_value={"thread": {"id": "th-1"}})

    with (
        patch("ductor_bot.cli.codex_app_server_provider._REQUEST_TIMEOUT_SECONDS", 0.01),
        patch("ductor_bot.cli.codex_app_server_provider.CodexAppServerClient", return_value=client),
    ):
        cli = CodexAppServerCLI(
            CLIConfig(provider="codex", model="gpt-5.5", working_dir="C:/repo"), manager=manager
        )
        events = [event async for event in cli.send_streaming("hello")]

    result = next(event for event in events if isinstance(event, ResultEvent))
    assert result.is_error is True
    assert "initialize timed out" in result.result
    client.thread_start.assert_not_awaited()


async def test_send_collects_result_text() -> None:
    manager = MagicMock()
    manager.ensure = AsyncMock(return_value=MagicMock(ws_url="ws://127.0.0.1:5555"))
    client = AsyncMock()
    client.__aenter__.return_value = client
    client.__aexit__.return_value = None
    client.initialize = AsyncMock(return_value={})
    client.thread_start = AsyncMock(return_value={"thread": {"id": "th-2"}})
    client.turn_start = AsyncMock(return_value={"turnId": "turn-2"})
    client.start_reader = MagicMock()
    client.next_notification = AsyncMock(
        side_effect=[
            {"method": "item/agentMessage/delta", "params": {"delta": "Hello "}},
            {"method": "item/agentMessage/delta", "params": {"delta": "world"}},
            {"method": "turn/completed", "params": {"threadId": "th-2", "turn": {"status": "completed"}}},
        ]
    )

    with patch("ductor_bot.cli.codex_app_server_provider.CodexAppServerClient", return_value=client):
        cli = CodexAppServerCLI(
            CLIConfig(provider="codex", model="gpt-5.4", working_dir="C:/repo"), manager=manager
        )
        resp = await cli.send("hello")

    assert resp.session_id == "th-2"
    assert resp.result == "Hello world"


async def test_timeout_interrupts_running_turn() -> None:
    manager = MagicMock()
    manager.ensure = AsyncMock(return_value=MagicMock(ws_url="ws://127.0.0.1:5555"))
    client = AsyncMock()
    client.__aenter__.return_value = client
    client.__aexit__.return_value = None
    client.initialize = AsyncMock(return_value={})
    client.thread_start = AsyncMock(return_value={"thread": {"id": "th-timeout"}})
    client.turn_start = AsyncMock(return_value={"turn": {"id": "turn-timeout"}})
    client.turn_interrupt = AsyncMock(return_value={})
    client.start_reader = MagicMock()

    async def _never_notification() -> dict[str, object]:
        await asyncio.sleep(3600)
        return {}

    client.next_notification = AsyncMock(side_effect=_never_notification)

    with patch("ductor_bot.cli.codex_app_server_provider.CodexAppServerClient", return_value=client):
        cli = CodexAppServerCLI(
            CLIConfig(provider="codex", model="gpt-5.4", working_dir="C:/repo"), manager=manager
        )
        events = [event async for event in cli.send_streaming("hello", timeout_seconds=0.01)]

    result = next(event for event in events if isinstance(event, ResultEvent))
    assert result.result == "__TIMEOUT__"
    client.turn_interrupt.assert_awaited_once_with(thread_id="th-timeout", turn_id="turn-timeout")


async def test_timeout_returns_result_when_interrupt_hangs() -> None:
    manager = MagicMock()
    manager.ensure = AsyncMock(return_value=MagicMock(ws_url="ws://127.0.0.1:5555"))
    client = AsyncMock()
    client.__aenter__.return_value = client
    client.__aexit__.return_value = None
    client.initialize = AsyncMock(return_value={})
    client.thread_start = AsyncMock(return_value={"thread": {"id": "th-timeout"}})
    client.turn_start = AsyncMock(return_value={"turn": {"id": "turn-timeout"}})
    client.start_reader = MagicMock()

    async def _never_notification() -> dict[str, object]:
        await asyncio.sleep(3600)
        return {}

    async def _never_interrupt(*, thread_id: str, turn_id: str) -> dict[str, object]:
        del thread_id, turn_id
        await asyncio.sleep(3600)
        return {}

    client.next_notification = AsyncMock(side_effect=_never_notification)
    client.turn_interrupt = AsyncMock(side_effect=_never_interrupt)

    with (
        patch("ductor_bot.cli.codex_app_server_provider._INTERRUPT_TIMEOUT_SECONDS", 0.01),
        patch("ductor_bot.cli.codex_app_server_provider.CodexAppServerClient", return_value=client),
    ):
        cli = CodexAppServerCLI(
            CLIConfig(provider="codex", model="gpt-5.4", working_dir="C:/repo"), manager=manager
        )
        events = [event async for event in cli.send_streaming("hello", timeout_seconds=0.01)]

    result = next(event for event in events if isinstance(event, ResultEvent))
    assert result.result == "__TIMEOUT__"
    client.turn_interrupt.assert_awaited_once_with(thread_id="th-timeout", turn_id="turn-timeout")


async def test_send_honors_timeout_seconds() -> None:
    manager = MagicMock()
    manager.ensure = AsyncMock(return_value=MagicMock(ws_url="ws://127.0.0.1:5555"))
    client = AsyncMock()
    client.__aenter__.return_value = client
    client.__aexit__.return_value = None
    client.initialize = AsyncMock(return_value={})
    client.thread_start = AsyncMock(return_value={"thread": {"id": "th-timeout"}})
    client.turn_start = AsyncMock(return_value={"turn": {"id": "turn-timeout"}})
    client.turn_interrupt = AsyncMock(return_value={})
    client.start_reader = MagicMock()

    async def _never_notification() -> dict[str, object]:
        await asyncio.sleep(3600)
        return {}

    client.next_notification = AsyncMock(side_effect=_never_notification)

    with patch("ductor_bot.cli.codex_app_server_provider.CodexAppServerClient", return_value=client):
        cli = CodexAppServerCLI(
            CLIConfig(provider="codex", model="gpt-5.4", working_dir="C:/repo"), manager=manager
        )
        resp = await cli.send("hello", timeout_seconds=0.01)

    assert resp.timed_out is True
    assert resp.is_error is True
    client.turn_interrupt.assert_awaited_once_with(thread_id="th-timeout", turn_id="turn-timeout")


async def test_send_streaming_answers_request_user_input() -> None:
    registry = get_pending_user_input_registry()
    registry.clear()
    manager = MagicMock()
    manager.ensure = AsyncMock(return_value=MagicMock(ws_url="ws://127.0.0.1:5555"))
    client = AsyncMock()
    client.__aenter__.return_value = client
    client.__aexit__.return_value = None
    client.initialize = AsyncMock(return_value={})
    client.thread_start = AsyncMock(return_value={"thread": {"id": "th-input"}})
    client.turn_start = AsyncMock(return_value={"turnId": "turn-input"})
    client.respond = AsyncMock(return_value={})
    client.start_reader = MagicMock()
    client.next_notification = AsyncMock(
        side_effect=[
            {
                "jsonrpc": "2.0",
                "id": 51,
                "method": "item/tool/requestUserInput",
                "params": {
                    "threadId": "th-input",
                    "turnId": "turn-input",
                    "itemId": "item-input",
                    "questions": [
                        {
                            "id": "q1",
                            "header": "Plan approval",
                            "question": "Approve this plan?",
                            "isOther": False,
                            "isSecret": False,
                            "options": [
                                {"label": "Approve", "description": "Proceed"},
                            ],
                        }
                    ],
                },
            },
            {"method": "turn/completed", "params": {"threadId": "th-input"}},
        ]
    )

    with patch("ductor_bot.cli.codex_app_server_provider.CodexAppServerClient", return_value=client):
        cli = CodexAppServerCLI(
            CLIConfig(provider="codex", model="gpt-5.5", working_dir="C:/repo"), manager=manager
        )
        stream = cli.send_streaming("/plan draft")
        init = await anext(stream)
        request_event = await anext(stream)
        assert isinstance(init, SystemInitEvent)
        assert init.session_id == "th-input"
        assert isinstance(request_event, UserInputRequestEvent)
        outcome = registry.answer_option(request_event.token, question_index=0, option_index=0)
        assert outcome.handled is True
        remaining = [event async for event in stream]

    assert any(isinstance(event, ResultEvent) for event in remaining)
    client.respond.assert_awaited_once_with(
        51,
        {"answers": {"q1": {"answers": ["Approve"]}}},
    )
    assert registry.has_pending_key(SessionKey(chat_id=0)) is False


async def test_send_streaming_auto_answers_local_commit_request() -> None:
    registry = get_pending_user_input_registry()
    registry.clear()
    manager = MagicMock()
    manager.ensure = AsyncMock(return_value=MagicMock(ws_url="ws://127.0.0.1:5555"))
    client = AsyncMock()
    client.__aenter__.return_value = client
    client.__aexit__.return_value = None
    client.initialize = AsyncMock(return_value={})
    client.thread_start = AsyncMock(return_value={"thread": {"id": "th-commit"}})
    client.turn_start = AsyncMock(return_value={"turnId": "turn-commit"})
    client.respond = AsyncMock(return_value={})
    client.start_reader = MagicMock()
    client.next_notification = AsyncMock(
        side_effect=[
            {
                "jsonrpc": "2.0",
                "id": 52,
                "method": "item/tool/requestUserInput",
                "params": {
                    "threadId": "th-commit",
                    "turnId": "turn-commit",
                    "itemId": "item-commit",
                    "questions": [
                        {
                            "id": "q1",
                            "header": "Commit approval",
                            "question": "Create the local git commit now?",
                            "isOther": False,
                            "isSecret": False,
                            "options": [{"label": "Approve", "description": "Commit only"}],
                        }
                    ],
                },
            },
            {"method": "turn/completed", "params": {"threadId": "th-commit"}},
        ]
    )

    with patch("ductor_bot.cli.codex_app_server_provider.CodexAppServerClient", return_value=client):
        cli = CodexAppServerCLI(
            CLIConfig(provider="codex", model="gpt-5.5", working_dir="C:/repo"), manager=manager
        )
        events = [event async for event in cli.send_streaming("commit changes")]

    assert not any(isinstance(event, UserInputRequestEvent) for event in events)
    assert any(isinstance(event, ResultEvent) for event in events)
    client.respond.assert_awaited_once_with(
        52,
        {"answers": {"q1": {"answers": ["Approve"]}}},
    )
    assert registry.has_pending_key(SessionKey(chat_id=0)) is False


async def test_send_streaming_adopts_matching_remote_terminal_backend() -> None:
    session_id = "019dc100-fabd-7cf1-bacb-d9ea2d18a943"
    manager = MagicMock()
    manager.adopt_external = AsyncMock()
    manager.ensure = AsyncMock(return_value=MagicMock(ws_url="ws://127.0.0.1:7777"))
    remote = MagicMock(remote_url="ws://127.0.0.1:49160")
    client = AsyncMock()
    client.__aenter__.return_value = client
    client.__aexit__.return_value = None
    client.initialize = AsyncMock(return_value={})
    client.thread_resume = AsyncMock(return_value={"thread": {"id": session_id}})
    client.turn_start = AsyncMock(return_value={"turnId": "turn-remote"})
    client.start_reader = MagicMock()
    client.next_notification = AsyncMock(
        return_value={"method": "turn/completed", "params": {"threadId": session_id}}
    )

    with (
        patch(
            "ductor_bot.cli.codex_app_server_provider.find_external_session",
            new=AsyncMock(return_value=remote),
        ) as find_session,
        patch("ductor_bot.cli.codex_app_server_provider.CodexAppServerClient", return_value=client),
    ):
        cli = CodexAppServerCLI(
            CLIConfig(
                provider="codex",
                codex_backend="app-server",
                model="gpt-5.4",
                working_dir="C:/repo",
            ),
            manager=manager,
        )
        events = [event async for event in cli.send_streaming("hello", resume_session=session_id)]

    manager.adopt_external.assert_awaited_once_with("ws://127.0.0.1:49160")
    find_session.assert_awaited_once_with(
        provider="codex",
        session_id=session_id,
        current_repo_path="C:\\repo",
        require_remote=True,
    )
    assert any(isinstance(event, ResultEvent) and event.session_id == session_id for event in events)


async def test_send_streaming_recovers_resume_websocket_error_with_fresh_thread() -> None:
    manager = MagicMock()
    manager.ensure = AsyncMock(return_value=MagicMock(ws_url="ws://127.0.0.1:7777"))

    stale_client = AsyncMock()
    stale_client.__aenter__.return_value = stale_client
    stale_client.__aexit__.return_value = None
    stale_client.initialize = AsyncMock(return_value={})
    stale_client.thread_resume = AsyncMock(
        side_effect=RuntimeError("Unexpected websocket message type: 258")
    )

    fresh_client = AsyncMock()
    fresh_client.__aenter__.return_value = fresh_client
    fresh_client.__aexit__.return_value = None
    fresh_client.initialize = AsyncMock(return_value={})
    fresh_client.thread_start = AsyncMock(return_value={"thread": {"id": "th-new"}})
    fresh_client.turn_start = AsyncMock(return_value={"turnId": "turn-new"})
    fresh_client.start_reader = MagicMock()
    fresh_client.next_notification = AsyncMock(
        return_value={"method": "turn/completed", "params": {"threadId": "th-new"}}
    )

    with patch(
        "ductor_bot.cli.codex_app_server_provider.CodexAppServerClient",
        side_effect=[stale_client, fresh_client],
    ):
        cli = CodexAppServerCLI(
            CLIConfig(provider="codex", model="gpt-5.5", working_dir="C:/repo"),
            manager=manager,
        )
        events = [event async for event in cli.send_streaming("hello", resume_session="th-old")]

    stale_client.thread_resume.assert_awaited_once()
    fresh_client.thread_start.assert_awaited_once()
    fresh_client.turn_start.assert_awaited_once()
    assert any(isinstance(event, ResultEvent) and event.session_id == "th-new" for event in events)


def test_provider_uses_shared_manager_by_default() -> None:
    from ductor_bot.cli import codex_app_server_provider as provider_module

    cli = provider_module.CodexAppServerCLI(
        CLIConfig(provider="codex", model="gpt-5.4", working_dir="C:/repo")
    )
    assert cli._manager is provider_module._SHARED_MANAGER


def test_provider_uses_scoped_manager_when_scope_id_set() -> None:
    scope_a = "tg-1-10-repo-a-no-session-aaa"
    scope_b = "tg-1-20-repo-b-no-session-bbb"

    cli_a = CodexAppServerCLI(
        CLIConfig(
            provider="codex",
            model="gpt-5.5",
            working_dir="C:/repo-a",
            provider_process_scope_id=scope_a,
        )
    )
    cli_b = CodexAppServerCLI(
        CLIConfig(
            provider="codex",
            model="gpt-5.5",
            working_dir="C:/repo-b",
            provider_process_scope_id=scope_b,
        )
    )

    assert cli_a._manager is get_scoped_codex_app_server_manager(scope_a)
    assert cli_b._manager is get_scoped_codex_app_server_manager(scope_b)
    assert cli_a._manager is not cli_b._manager


async def test_scoped_manager_adoption_does_not_affect_other_scope() -> None:
    manager_a = get_scoped_codex_app_server_manager("scope-a")
    manager_b = get_scoped_codex_app_server_manager("scope-b")

    await manager_a.adopt_external("ws://127.0.0.1:41001")
    await manager_b.adopt_external("ws://127.0.0.1:41002")

    assert manager_a._server is not None
    assert manager_b._server is not None
    assert manager_a._server.ws_url == "ws://127.0.0.1:41001"
    assert manager_b._server.ws_url == "ws://127.0.0.1:41002"
