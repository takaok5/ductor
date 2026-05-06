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
    get_scoped_codex_app_server_manager,
    stop_all_codex_app_server_managers,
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


async def test_thread_start_omits_blank_model() -> None:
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
            await client.thread_start(CodexAppServerConfig(cwd="C:/repo", model=""))

    sent = ws.send_json.await_args.args[0]
    assert sent["method"] == "thread/start"
    assert "model" not in sent["params"]


async def test_turn_start_omits_blank_model() -> None:
    ws = AsyncMock()
    ws.receive = AsyncMock(
        return_value=WSMessage(
            WSMsgType.TEXT,
            '{"jsonrpc":"2.0","id":1,"result":{"turnId":"turn-1"}}',
            "",
        )
    )
    session = AsyncMock()
    session.ws_connect = AsyncMock(return_value=ws)

    with patch("ductor_bot.cli.codex_app_server.ClientSession", return_value=session):
        async with CodexAppServerClient("ws://127.0.0.1:5555") as client:
            await client.turn_start(thread_id="th-1", user_message="hello", model="")

    sent = ws.send_json.await_args.args[0]
    assert sent["method"] == "turn/start"
    assert "model" not in sent["params"]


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


async def test_read_loop_queues_server_requests_and_sends_results() -> None:
    ws = AsyncMock()
    ws.receive = AsyncMock(
        side_effect=[
            WSMessage(
                WSMsgType.TEXT,
                '{"jsonrpc":"2.0","id":41,"method":"item/tool/requestUserInput",'
                '"params":{"threadId":"th-1","turnId":"turn-1","itemId":"item-1","questions":[]}}',
                "",
            ),
            WSMessage(WSMsgType.CLOSED, None, None),
        ]
    )
    session = AsyncMock()
    session.ws_connect = AsyncMock(return_value=ws)

    with patch("ductor_bot.cli.codex_app_server.ClientSession", return_value=session):
        async with CodexAppServerClient("ws://127.0.0.1:5555") as client:
            client.start_reader()
            note = await client.next_notification(notification_timeout=0.1)
            await client.respond(41, {"answers": {"q1": {"answers": ["Approve"]}}})

    assert note["method"] == "item/tool/requestUserInput"
    assert ws.send_json.await_args.args[0] == {
        "jsonrpc": "2.0",
        "id": 41,
        "result": {"answers": {"q1": {"answers": ["Approve"]}}},
    }


async def test_turn_start_includes_plan_collaboration_mode() -> None:
    ws = AsyncMock()
    ws.receive = AsyncMock(
        return_value=WSMessage(
            WSMsgType.TEXT,
            '{"jsonrpc":"2.0","id":1,"result":{"turnId":"turn-plan"}}',
            "",
        )
    )
    session = AsyncMock()
    session.ws_connect = AsyncMock(return_value=ws)

    with patch("ductor_bot.cli.codex_app_server.ClientSession", return_value=session):
        async with CodexAppServerClient("ws://127.0.0.1:5555") as client:
            await client.turn_start(
                thread_id="th-plan",
                user_message="draft a plan",
                model="gpt-5.5",
                effort="xhigh",
                collaboration_mode="plan",
            )

    sent = ws.send_json.await_args.args[0]
    assert sent["params"]["collaborationMode"] == {
        "mode": "plan",
        "settings": {
            "model": "gpt-5.5",
            "reasoning_effort": "xhigh",
            "developer_instructions": None,
        },
    }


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

    await_args = create_proc.await_args
    assert await_args is not None
    args = await_args.args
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


async def test_stop_all_stops_scoped_managers() -> None:
    manager_a = get_scoped_codex_app_server_manager("stop-scope-a")
    manager_b = get_scoped_codex_app_server_manager("stop-scope-b")

    with (
        patch.object(manager_a, "stop", new=AsyncMock()) as stop_a,
        patch.object(manager_b, "stop", new=AsyncMock()) as stop_b,
    ):
        await stop_all_codex_app_server_managers()

    stop_a.assert_awaited_once()
    stop_b.assert_awaited_once()
