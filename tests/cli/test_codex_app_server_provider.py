"""Tests for the Codex app-server-backed CLI provider."""

from __future__ import annotations

import asyncio
from unittest.mock import AsyncMock, MagicMock, patch

from ductor_bot.cli.base import CLIConfig
from ductor_bot.cli.codex_app_server_provider import CodexAppServerCLI
from ductor_bot.cli.stream_events import AssistantTextDelta, ResultEvent, ThinkingEvent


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
    client.turn_interrupt.assert_awaited_with(thread_id="th-timeout", turn_id="turn-timeout")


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


def test_provider_uses_shared_manager_by_default() -> None:
    from ductor_bot.cli import codex_app_server_provider as provider_module

    cli = provider_module.CodexAppServerCLI(
        CLIConfig(provider="codex", model="gpt-5.4", working_dir="C:/repo")
    )
    assert cli._manager is provider_module._SHARED_MANAGER
