"""Tests for the minimal Codex app-server client."""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock, patch

from aiohttp import WSMessage, WSMsgType

from ductor_bot.cli.codex_app_server import (
    CodexAppServerClient,
    CodexAppServerConfig,
    CodexAppServerManager,
    CodexAppServerProcess,
    _read_listen_url,
)


async def test_read_listen_url_extracts_ws_endpoint() -> None:
    stdout = AsyncMock()
    stdout.readline = AsyncMock(
        side_effect=[b"codex app-server (WebSockets)\n", b"  listening on: ws://127.0.0.1:5555\n"]
    )

    url = await _read_listen_url(stdout)

    assert url == "ws://127.0.0.1:5555"


async def test_initialize_sends_jsonrpc_request() -> None:
    ws = AsyncMock()
    ws.receive = AsyncMock(
        return_value=WSMessage(
            WSMsgType.TEXT,
            '{"jsonrpc":"2.0","id":1,"result":{"serverInfo":{"name":"codex"}}}',
            "",
        )
    )
    session = AsyncMock()
    session.ws_connect = AsyncMock(return_value=ws)

    with patch("ductor_bot.cli.codex_app_server.ClientSession", return_value=session):
        async with CodexAppServerClient("ws://127.0.0.1:5555") as client:
            result = await client.initialize()

    assert result["serverInfo"]["name"] == "codex"
    sent = ws.send_json.await_args.args[0]
    assert sent["method"] == "initialize"
    assert sent["params"]["clientInfo"]["name"] == "ductor"


async def test_thread_start_builds_expected_params() -> None:
    ws = AsyncMock()
    ws.receive = AsyncMock(
        return_value=WSMessage(
            WSMsgType.TEXT,
            '{"jsonrpc":"2.0","id":1,"result":{"thread":{"id":"th-1"}}}',
            "",
        )
    )
    session = AsyncMock()
    session.ws_connect = AsyncMock(return_value=ws)

    with patch("ductor_bot.cli.codex_app_server.ClientSession", return_value=session):
        async with CodexAppServerClient("ws://127.0.0.1:5555") as client:
            await client.thread_start(CodexAppServerConfig(cwd="C:/repo", model="gpt-5.4"))

    sent = ws.send_json.await_args.args[0]
    assert sent["method"] == "thread/start"
    assert sent["params"]["cwd"] == "C:/repo"
    assert sent["params"]["model"] == "gpt-5.4"
    assert sent["params"]["sessionStartSource"] == "startup"


async def test_turn_start_queues_notifications_before_result() -> None:
    ws = AsyncMock()
    ws.receive = AsyncMock(
        side_effect=[
            WSMessage(
                WSMsgType.TEXT,
                '{"jsonrpc":"2.0","method":"turn/started","params":{"threadId":"th-1"}}',
                "",
            ),
            WSMessage(
                WSMsgType.TEXT,
                '{"jsonrpc":"2.0","id":1,"result":{"turnId":"turn-1"}}',
                "",
            ),
        ]
    )
    session = AsyncMock()
    session.ws_connect = AsyncMock(return_value=ws)

    with patch("ductor_bot.cli.codex_app_server.ClientSession", return_value=session):
        async with CodexAppServerClient("ws://127.0.0.1:5555") as client:
            result = await client.turn_start(thread_id="th-1", user_message="hello")
            note = await client.next_notification()

    assert result["turnId"] == "turn-1"
    assert note["method"] == "turn/started"


async def test_turn_interrupt_sends_jsonrpc_request() -> None:
    ws = AsyncMock()
    ws.receive = AsyncMock(
        return_value=WSMessage(
            WSMsgType.TEXT,
            '{"jsonrpc":"2.0","id":1,"result":{}}',
            "",
        )
    )
    session = AsyncMock()
    session.ws_connect = AsyncMock(return_value=ws)

    with patch("ductor_bot.cli.codex_app_server.ClientSession", return_value=session):
        async with CodexAppServerClient("ws://127.0.0.1:5555") as client:
            await client.turn_interrupt(thread_id="th-1", turn_id="turn-1")

    sent = ws.send_json.await_args.args[0]
    assert sent["method"] == "turn/interrupt"
    assert sent["params"] == {"threadId": "th-1", "turnId": "turn-1"}


async def test_manager_starts_app_server_with_multi_agent_enabled() -> None:
    manager = CodexAppServerManager()
    process = MagicMock()
    process.returncode = None
    process.stdout = AsyncMock()
    process.stdout.readline = AsyncMock(return_value=b"")

    with (
        patch("ductor_bot.cli.codex_app_server.which", return_value="codex"),
        patch(
            "ductor_bot.cli.codex_app_server.asyncio.create_subprocess_exec",
            new=AsyncMock(return_value=process),
        ) as create_proc,
        patch(
            "ductor_bot.cli.codex_app_server._read_listen_url",
            new=AsyncMock(return_value="ws://127.0.0.1:5555"),
        ),
    ):
        await manager.ensure()

    args = create_proc.await_args.args
    assert args[:4] == ("codex", "app-server", "--enable", "multi_agent")


async def test_manager_stop_terminates_shared_server_process() -> None:
    manager = CodexAppServerManager()
    process = MagicMock()
    process.pid = 1234
    process.returncode = None
    process.wait = AsyncMock(return_value=0)
    manager._server = CodexAppServerProcess(process=process, ws_url="ws://127.0.0.1:5555")

    with patch("ductor_bot.cli.codex_app_server.terminate_process_tree") as terminate:
        await manager.stop()

    terminate.assert_called_once_with(1234)
    process.wait.assert_awaited_once()
    assert manager._server is None


async def test_manager_adopts_external_server_without_owning_process() -> None:
    manager = CodexAppServerManager()

    with patch("ductor_bot.cli.codex_app_server._probe_ws_url", new=AsyncMock(return_value=True)):
        await manager.adopt_external("ws://127.0.0.1:7777")
        server = await manager.ensure()

    assert server.ws_url == "ws://127.0.0.1:7777"
    assert server.external is True
    assert server.process is None

    with patch("ductor_bot.cli.codex_app_server.terminate_process_tree") as terminate:
        await manager.stop()

    terminate.assert_not_called()
    assert manager._server is None


async def test_manager_replaces_unreachable_external_server() -> None:
    manager = CodexAppServerManager()
    process = MagicMock()
    process.returncode = None
    process.stdout = AsyncMock()
    process.stdout.readline = AsyncMock(return_value=b"")

    await manager.adopt_external("ws://127.0.0.1:7777")
    with (
        patch("ductor_bot.cli.codex_app_server._probe_ws_url", new=AsyncMock(return_value=False)),
        patch("ductor_bot.cli.codex_app_server.which", return_value="codex"),
        patch(
            "ductor_bot.cli.codex_app_server.asyncio.create_subprocess_exec",
            new=AsyncMock(return_value=process),
        ) as create_proc,
        patch(
            "ductor_bot.cli.codex_app_server._read_listen_url",
            new=AsyncMock(return_value="ws://127.0.0.1:5555"),
        ),
    ):
        server = await manager.ensure()

    create_proc.assert_awaited_once()
    assert server.ws_url == "ws://127.0.0.1:5555"
    assert server.external is False
