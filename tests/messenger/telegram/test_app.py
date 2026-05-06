"""Tests for TelegramBot app setup and handler methods."""

from __future__ import annotations

import asyncio
import logging
from pathlib import Path
from typing import cast
from unittest.mock import AsyncMock, MagicMock, PropertyMock, patch

import pytest
from aiogram.exceptions import TelegramBadRequest
from aiogram.types import (
    CallbackQuery,
    Chat,
    InlineKeyboardMarkup,
    Message,
    ReplyKeyboardMarkup,
    User,
)

from ductor_bot.cli.stream_events import UserInputOption, UserInputQuestion
from ductor_bot.cli.user_input_registry import get_pending_user_input_registry
from ductor_bot.config import AgentConfig, StreamingConfig
from ductor_bot.session.key import SessionKey

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _make_config(
    *,
    streaming_enabled: bool = True,
    user_ids: list[int] | None = None,
    group_ids: list[int] | None = None,
    group_mention_only: bool = False,
) -> AgentConfig:
    return AgentConfig(
        telegram_token="test:token",
        allowed_user_ids=user_ids or [100],
        allowed_group_ids=group_ids or [],
        streaming=StreamingConfig(enabled=streaming_enabled),
        group_mention_only=group_mention_only,
    )


def _make_tg_bot(
    config: AgentConfig | None = None,
    *,
    bot_instance: MagicMock | None = None,
) -> tuple[MagicMock, MagicMock]:
    """Create a TelegramBot with mocked Bot and Orchestrator.

    Returns ``(tg_bot, bot_instance)`` where *tg_bot* is the TelegramBot and
    *bot_instance* is the mocked aiogram Bot for assertion.
    """
    from ductor_bot.messenger.telegram.app import TelegramBot

    cfg = config or _make_config()
    if bot_instance is None:
        bot_instance = MagicMock()
        bot_instance.edit_message_reply_markup = AsyncMock()
        bot_instance.edit_message_text = AsyncMock()
        bot_instance.send_message = AsyncMock()
        bot_instance.delete_message = AsyncMock()
        bot_instance.send_photo = AsyncMock()
        bot_instance.send_chat_action = AsyncMock()
        bot_instance.delete_webhook = AsyncMock()

    with patch("ductor_bot.messenger.telegram.app.Bot", return_value=bot_instance):
        tg_bot = TelegramBot(cfg)

    return tg_bot, bot_instance  # type: ignore[return-value]


def _make_orchestrator(
    *,
    handle_message_text: str = "Response",
    handle_streaming_text: str = "Streamed",
    stream_fallback: bool = True,
) -> MagicMock:
    orch = MagicMock()
    orch.handle_message = AsyncMock(
        return_value=MagicMock(text=handle_message_text, buttons=None),
    )
    orch.handle_message_streaming = AsyncMock(
        return_value=MagicMock(text=handle_streaming_text, stream_fallback=stream_fallback),
    )
    orch.abort = AsyncMock(return_value=1)
    orch.reset_session = AsyncMock()
    orch.shutdown = AsyncMock()

    paths = MagicMock()
    paths.workspace = Path("/tmp/test-workspace")
    paths.ductor_home = Path("/tmp/test-ductor")
    paths.telegram_files_dir = Path("/tmp/test-workspace/telegram_files")
    orch.paths = paths
    return orch


def _make_message(
    chat_id: int = 1,
    message_id: int = 10,
    text: str | None = "Hello",
    chat_type: str = "private",
    user_id: int = 100,
    *,
    topic_thread_id: int | None = None,
) -> MagicMock:
    msg = MagicMock(spec=Message)
    msg.chat = MagicMock(spec=Chat)
    msg.chat.id = chat_id
    msg.chat.type = chat_type
    type(msg).message_id = PropertyMock(return_value=message_id)
    msg.text = text
    msg.answer = AsyncMock(return_value=msg)

    user = MagicMock(spec=User)
    user.id = user_id
    user.first_name = "TestUser"
    msg.from_user = user

    # Media defaults: no media
    msg.photo = None
    msg.document = None
    msg.voice = None
    msg.video = None
    msg.audio = None
    msg.sticker = None
    msg.video_note = None

    # Forum topic support
    msg.is_topic_message = topic_thread_id is not None
    msg.message_thread_id = topic_thread_id

    return msg


def _make_callback_query(
    data: str = "Yes",
    chat_id: int = 1,
    message_id: int = 42,
    user_id: int = 100,
    msg_text: str | None = "Bot response",
    msg_html_text: str | None = "Bot response",
    *,
    topic_thread_id: int | None = None,
) -> MagicMock:
    cb = MagicMock(spec=CallbackQuery)
    cb.data = data
    cb.answer = AsyncMock()

    msg = MagicMock(spec=Message)
    msg.chat = MagicMock(spec=Chat)
    msg.chat.id = chat_id
    msg.chat.type = "private"
    type(msg).message_id = PropertyMock(return_value=message_id)
    msg.text = msg_text
    msg.html_text = msg_html_text
    msg.answer = AsyncMock(return_value=msg)
    msg.is_topic_message = topic_thread_id is not None
    msg.message_thread_id = topic_thread_id
    cb.message = msg

    user = MagicMock(spec=User)
    user.id = user_id
    cb.from_user = user

    return cb


def _inline_button_texts(markup: object) -> list[str]:
    markup = cast("InlineKeyboardMarkup", markup)
    return [button.text for row in markup.inline_keyboard for button in row]


# ---------------------------------------------------------------------------
# Init & lifecycle (existing)
# ---------------------------------------------------------------------------


class TestTelegramBotInit:
    def test_creates_dispatcher_and_router(self) -> None:
        tg_bot, _ = _make_tg_bot()
        assert tg_bot._dp is not None
        assert tg_bot._router is not None

    def test_registers_command_handlers(self) -> None:
        tg_bot, _ = _make_tg_bot()
        assert len(tg_bot._dp.sub_routers) > 0

    def test_generic_router_commands_cover_visible_mobile_commands(self) -> None:
        from ductor_bot.messenger.telegram.app import _generic_router_commands

        commands = set(_generic_router_commands("main"))
        assert {"repo", "active", "terminal", "attach", "status", "model", "cron", "automation"} <= commands
        assert {"repos", "projects", "detach"} <= commands
        assert {"commands", "new", "stop", "help", "tasks", "showfiles"}.isdisjoint(commands)
        assert {"agents", "agent_start", "agent_stop", "agent_restart"} <= commands

    def test_generic_router_commands_hide_multiagent_on_worker(self) -> None:
        from ductor_bot.messenger.telegram.app import _generic_router_commands

        commands = set(_generic_router_commands("worker"))
        assert {"agents", "agent_start", "agent_stop", "agent_restart"}.isdisjoint(commands)

    def test_quick_command_lock_classification(self) -> None:
        from ductor_bot.messenger.telegram.app import (
            _quick_command_needs_lock,
            _reply_keyboard_command_needs_lock,
        )

        assert _quick_command_needs_lock("/model gpt-5.5") is True
        assert _quick_command_needs_lock("/repo C:/work/project") is True
        assert _quick_command_needs_lock("/attach codex abc123") is True
        assert _quick_command_needs_lock("/detach") is True
        assert _quick_command_needs_lock("/new") is True
        assert _quick_command_needs_lock("/terminal") is True
        assert _quick_command_needs_lock("/model") is False
        assert _quick_command_needs_lock("/repo") is False
        assert _reply_keyboard_command_needs_lock("/detach") is True
        assert _reply_keyboard_command_needs_lock("/new") is True
        assert _reply_keyboard_command_needs_lock("/status") is False

    def test_registers_callback_query_handler(self) -> None:
        tg_bot, _ = _make_tg_bot()
        assert len(tg_bot._router.callback_query.handlers) > 0

    def test_orch_property_raises_before_startup(self) -> None:
        tg_bot, _ = _make_tg_bot()
        with pytest.raises(RuntimeError, match="Orchestrator not initialized"):
            _ = tg_bot._orch


class TestTelegramBotRun:
    async def test_run_returns_exit_code(self) -> None:
        tg_bot, bot_instance = _make_tg_bot()
        tg_bot._dp.resolve_used_update_types = MagicMock(return_value=["message", "callback_query"])
        tg_bot._dp.start_polling = AsyncMock()
        code = await tg_bot.run()
        bot_instance.delete_webhook.assert_called_once_with(drop_pending_updates=True)
        tg_bot._dp.start_polling.assert_called_once_with(
            bot_instance,
            allowed_updates=["message", "callback_query"],
            close_bot_session=True,
            handle_signals=False,
        )
        assert code == 0

    async def test_run_disables_aiogram_signal_handling(self) -> None:
        """start_polling must receive handle_signals=False so that aiogram
        does not overwrite the supervisor's SIGINT/SIGTERM handler."""
        tg_bot, _bot_instance = _make_tg_bot()
        tg_bot._dp.resolve_used_update_types = MagicMock(return_value=["message"])
        tg_bot._dp.start_polling = AsyncMock()
        await tg_bot.run()
        kwargs = tg_bot._dp.start_polling.call_args.kwargs
        assert kwargs.get("handle_signals") is False

    async def test_shutdown_cleans_up(self) -> None:
        tg_bot, _ = _make_tg_bot()
        tg_bot._orchestrator = MagicMock()
        tg_bot._orchestrator.shutdown = AsyncMock()
        await tg_bot.shutdown()
        tg_bot._orchestrator.shutdown.assert_called_once()

    async def test_shutdown_cancels_restart_watcher(self) -> None:
        tg_bot, _ = _make_tg_bot()
        tg_bot._orchestrator = MagicMock()
        tg_bot._orchestrator.shutdown = AsyncMock()

        # Create a real long-running task to verify cancellation
        tg_bot._restart_watcher = asyncio.create_task(asyncio.sleep(100))
        await tg_bot.shutdown()
        assert tg_bot._restart_watcher.cancelled()

    async def test_shutdown_releases_polling_session(self) -> None:
        """shutdown() must stop polling, delete webhook, and close the bot session
        so that a restarted instance doesn't hit TelegramConflictError."""
        tg_bot, bot_instance = _make_tg_bot()
        tg_bot._orchestrator = MagicMock()
        tg_bot._orchestrator.shutdown = AsyncMock()

        tg_bot._dp.stop_polling = AsyncMock()
        bot_instance.session = MagicMock()
        bot_instance.session.close = AsyncMock()

        await tg_bot.shutdown()

        tg_bot._dp.stop_polling.assert_called_once()
        bot_instance.delete_webhook.assert_called_once_with(drop_pending_updates=False)
        bot_instance.session.close.assert_called_once()


# ---------------------------------------------------------------------------
# _cancel_task
# ---------------------------------------------------------------------------


class TestCancelTask:
    async def test_cancel_task_none(self) -> None:
        from ductor_bot.messenger.telegram.app import _cancel_task

        await _cancel_task(None)

    async def test_cancel_task_done(self) -> None:
        from ductor_bot.messenger.telegram.app import _cancel_task

        task: asyncio.Task[None] = asyncio.create_task(asyncio.sleep(0))
        await task
        await _cancel_task(task)

    async def test_cancel_task_running(self) -> None:
        from ductor_bot.messenger.telegram.app import _cancel_task

        task: asyncio.Task[None] = asyncio.create_task(asyncio.sleep(100))
        await _cancel_task(task)
        assert task.cancelled()


# ---------------------------------------------------------------------------
# _on_help
# ---------------------------------------------------------------------------


class TestOnHelp:
    @patch("ductor_bot.messenger.telegram.app.send_rich", new_callable=AsyncMock)
    async def test_sends_help_text(self, mock_send: AsyncMock) -> None:
        tg_bot, bot_instance = _make_tg_bot()
        msg = _make_message(chat_id=42)

        await tg_bot._on_help(msg)

        mock_send.assert_called_once()
        call_kwargs = mock_send.call_args
        assert call_kwargs[0][0] is bot_instance
        assert call_kwargs[0][1] == 42
        text = call_kwargs[0][2]
        assert "Command Reference" in text
        assert "/help" in text

    @patch("ductor_bot.messenger.telegram.app.send_rich", new_callable=AsyncMock)
    async def test_help_lists_all_registered_commands(self, mock_send: AsyncMock) -> None:
        from ductor_bot.commands import BOT_COMMANDS

        tg_bot, _bot_instance = _make_tg_bot()
        msg = _make_message(chat_id=42)

        await tg_bot._on_help(msg)

        text = mock_send.call_args[0][2]
        for command, _desc in BOT_COMMANDS:
            assert f"/{command}" in text

    @patch("ductor_bot.messenger.telegram.app.send_rich", new_callable=AsyncMock)
    async def test_help_passes_reply_to(self, mock_send: AsyncMock) -> None:
        tg_bot, _ = _make_tg_bot()
        msg = _make_message()

        await tg_bot._on_help(msg)

        opts = mock_send.call_args[0][3]
        assert opts.reply_to_message_id == msg.message_id


# ---------------------------------------------------------------------------
# _on_start / _show_welcome
# ---------------------------------------------------------------------------


class TestOnStart:
    @patch("ductor_bot.messenger.telegram.app.send_rich", new_callable=AsyncMock)
    @patch("ductor_bot.messenger.telegram.app.build_welcome_keyboard")
    @patch("ductor_bot.messenger.telegram.app.build_welcome_text", return_value="Welcome!")
    @patch("ductor_bot.cli.auth.check_all_auth", return_value={})
    async def test_start_shows_welcome_without_image(
        self,
        _mock_auth: MagicMock,
        mock_text: MagicMock,
        mock_kb: MagicMock,
        mock_send: AsyncMock,
    ) -> None:
        tg_bot, _ = _make_tg_bot()
        msg = _make_message(chat_id=5)

        with patch.object(type(tg_bot), "_send_welcome_image", new_callable=AsyncMock) as mock_img:
            mock_img.return_value = False
            await tg_bot._on_start(msg)

        mock_send.assert_called_once()
        assert mock_send.call_args[0][1] == 5
        assert mock_send.call_args[0][2] == "Welcome!"

    @patch("ductor_bot.cli.auth.check_all_auth", return_value={})
    async def test_start_sends_image_when_available(self, _mock_auth: MagicMock) -> None:
        tg_bot, _bot_instance = _make_tg_bot()
        msg = _make_message(chat_id=5)

        with patch.object(type(tg_bot), "_send_welcome_image", new_callable=AsyncMock) as mock_img:
            mock_img.return_value = True
            await tg_bot._on_start(msg)
            mock_img.assert_called_once()


# ---------------------------------------------------------------------------
# _send_welcome_image
# ---------------------------------------------------------------------------


class TestSendWelcomeImage:
    async def test_returns_false_when_no_image_file(self) -> None:
        tg_bot, _ = _make_tg_bot()
        msg = _make_message()
        kb = MagicMock()

        with patch(
            "ductor_bot.messenger.telegram.app._WELCOME_IMAGE", Path("/nonexistent/file.png")
        ):
            result = await tg_bot._send_welcome_image(1, "text", kb, msg)

        assert result is False

    async def test_returns_true_with_short_caption(self) -> None:
        tg_bot, bot_instance = _make_tg_bot()
        msg = _make_message()
        kb = MagicMock()
        short_text = "Hi"

        with (
            patch("ductor_bot.messenger.telegram.app._WELCOME_IMAGE") as mock_path,
            patch(
                "ductor_bot.messenger.telegram.app.markdown_to_telegram_html",
                return_value="<b>Hi</b>",
            ),
        ):
            mock_path.is_file.return_value = True
            result = await tg_bot._send_welcome_image(1, short_text, kb, msg)

        assert result is True
        bot_instance.send_photo.assert_called_once()
        send_kwargs = bot_instance.send_photo.call_args.kwargs
        assert isinstance(send_kwargs["reply_markup"], ReplyKeyboardMarkup)
        assert send_kwargs["reply_markup"].keyboard[0][0].text == "Control Panel"
        bot_instance.edit_message_reply_markup.assert_called_once()
        assert bot_instance.edit_message_reply_markup.call_args.kwargs["reply_markup"] is kb

    async def test_returns_false_on_bad_request(self) -> None:
        tg_bot, bot_instance = _make_tg_bot()
        msg = _make_message()
        kb = MagicMock()

        bot_instance.send_photo = AsyncMock(
            side_effect=[TelegramBadRequest(method=MagicMock(), message="bad"), None]
        )

        with patch("ductor_bot.messenger.telegram.app._WELCOME_IMAGE") as mock_path:
            mock_path.is_file.return_value = True
            result = await tg_bot._send_welcome_image(1, "x", kb, msg)

        assert result is False
        assert bot_instance.send_photo.call_count == 2

    async def test_returns_false_on_generic_exception(self) -> None:
        tg_bot, bot_instance = _make_tg_bot()
        msg = _make_message()
        kb = MagicMock()

        bot_instance.send_photo = AsyncMock(side_effect=OSError("disk error"))

        with patch("ductor_bot.messenger.telegram.app._WELCOME_IMAGE") as mock_path:
            mock_path.is_file.return_value = True
            result = await tg_bot._send_welcome_image(1, "x", kb, msg)

        assert result is False


# ---------------------------------------------------------------------------
# _on_restart
# ---------------------------------------------------------------------------


class TestOnRestart:
    @patch("ductor_bot.messenger.telegram.app.send_rich", new_callable=AsyncMock)
    async def test_restart_writes_sentinel_and_stops(self, mock_send: AsyncMock) -> None:
        from ductor_bot.infra.restart import EXIT_RESTART

        tg_bot, _ = _make_tg_bot()
        orch = _make_orchestrator()
        tg_bot._orchestrator = orch
        tg_bot._dp.stop_polling = AsyncMock()
        msg = _make_message(chat_id=77)

        with patch("ductor_bot.infra.restart.write_restart_sentinel") as mock_sentinel:
            await tg_bot._on_restart(msg)

        mock_send.assert_called_once()
        text = mock_send.call_args[0][2]
        assert "Restarting" in text
        assert tg_bot._exit_code == EXIT_RESTART
        mock_sentinel.assert_called_once()
        sentinel_kwargs = mock_sentinel.call_args
        assert sentinel_kwargs[0][0] == 77


# ---------------------------------------------------------------------------
# _on_message
# ---------------------------------------------------------------------------


class TestOnMessage:
    async def test_routes_text_to_non_streaming(self) -> None:
        config = _make_config(streaming_enabled=False)
        tg_bot, _bot_instance = _make_tg_bot(config)
        orch = _make_orchestrator(handle_message_text="Non-streamed reply")
        tg_bot._orchestrator = orch

        msg = _make_message(text="Hello bot")

        with patch(
            "ductor_bot.messenger.telegram.app.run_non_streaming_message", new_callable=AsyncMock
        ) as mock_run:
            mock_run.return_value = "Non-streamed reply"
            await tg_bot._on_message(msg)

        mock_run.assert_awaited_once()
        dispatch = mock_run.call_args.args[0]
        assert dispatch.key.chat_id == 1
        assert dispatch.text == "Hello bot"
        assert dispatch.reply_to is msg

    async def test_routes_text_to_streaming(self) -> None:
        tg_bot, _ = _make_tg_bot()
        orch = _make_orchestrator()
        tg_bot._orchestrator = orch

        msg = _make_message(text="Hello streaming")

        with patch.object(tg_bot, "_handle_streaming", new_callable=AsyncMock) as mock_stream:
            await tg_bot._on_message(msg)

        from ductor_bot.session.key import SessionKey

        mock_stream.assert_called_once_with(
            msg, SessionKey(chat_id=1), "Hello streaming", thread_id=None
        )

    async def test_returns_early_for_none_text(self) -> None:
        tg_bot, _ = _make_tg_bot()
        orch = _make_orchestrator()
        tg_bot._orchestrator = orch

        msg = _make_message(text=None)
        await tg_bot._on_message(msg)

        orch.handle_message.assert_not_called()
        orch.handle_message_streaming.assert_not_called()

    @patch("ductor_bot.messenger.telegram.app.strip_mention", return_value="clean text")
    async def test_strips_mention_from_text(self, mock_strip: MagicMock) -> None:
        tg_bot, _ = _make_tg_bot()
        tg_bot.bot_instance_username = "testbot"
        orch = _make_orchestrator()
        tg_bot._orchestrator = orch

        msg = _make_message(text="@testbot clean text")

        with patch.object(tg_bot, "_handle_streaming", new_callable=AsyncMock) as mock_stream:
            await tg_bot._on_message(msg)

        from ductor_bot.session.key import SessionKey

        mock_stream.assert_called_once_with(
            msg, SessionKey(chat_id=1), "clean text", thread_id=None
        )

    async def test_old_dynamic_keyboard_label_is_treated_as_prompt(self) -> None:
        tg_bot, _bot_instance = _make_tg_bot()
        orch = _make_orchestrator()
        tg_bot._orchestrator = orch

        msg = _make_message(text="Repo: formazione")

        with patch.object(tg_bot, "_handle_streaming", new_callable=AsyncMock) as mock_stream:
            await tg_bot._on_message(msg)

        from ductor_bot.session.key import SessionKey

        mock_stream.assert_awaited_once_with(
            msg,
            SessionKey(chat_id=1),
            "Repo: formazione",
            thread_id=None,
        )
        orch.handle_message.assert_not_awaited()
        orch.handle_message_streaming.assert_not_called()

    async def test_quick_reply_keyboard_label_routes_to_action_specific_panel(self) -> None:
        tg_bot, bot_instance = _make_tg_bot()
        orch = _make_orchestrator()
        tg_bot._orchestrator = orch

        msg = _make_message(text="Files")

        handled = await tg_bot._on_quick_command(1, msg)

        from ductor_bot.session.key import SessionKey

        assert handled is True
        orch.handle_message.assert_awaited_once_with(SessionKey(chat_id=1), "/files")
        text = bot_instance.send_message.call_args.kwargs["text"]
        assert "Files changed" in text
        assert "Context:" in text
        assert "Next:" in text
        markup = bot_instance.send_message.call_args.kwargs["reply_markup"]
        assert markup is not None
        assert _inline_button_texts(markup) == [
            "Show Diff",
            "Refresh",
            "Control Panel",
            "Activity",
        ]

    async def test_reply_keyboard_commands_label_uses_command_palette(self) -> None:
        tg_bot, _ = _make_tg_bot()
        orch = _make_orchestrator()
        tg_bot._orchestrator = orch
        msg = _make_message(text="Commands")

        with patch("ductor_bot.messenger.telegram.app.send_rich", new_callable=AsyncMock) as mock_send:
            handled = await tg_bot._on_quick_command(1, msg)

        assert handled is True
        orch.handle_message.assert_not_awaited()
        text = mock_send.call_args.args[2]
        assert "Command palette" in text
        assert "Context:" in text
        assert "Next:" in text
        markup = mock_send.call_args.args[3].reply_markup
        assert markup is not None
        assert _inline_button_texts(markup) == [
            "Control",
            "Status",
            "Automation",
            "Tasks",
            "Repo",
            "Model",
            "Response",
            "Session Task",
            "Files",
            "Activity",
            "Active",
            "Cron",
            "Attach",
            "Terminal",
            "Session List",
            "New Chat",
            "/stop_all",
        ]

    async def test_help_label_still_opens_command_palette(self) -> None:
        tg_bot, _ = _make_tg_bot()
        orch = _make_orchestrator()
        tg_bot._orchestrator = orch
        msg = _make_message(text="Help")

        with patch("ductor_bot.messenger.telegram.app.send_rich", new_callable=AsyncMock) as mock_send:
            handled = await tg_bot._on_quick_command(1, msg)

        assert handled is True
        assert "Command palette" in mock_send.call_args.args[2]

    async def test_commands_callback_edits_to_command_palette(self) -> None:
        from ductor_bot.session.key import SessionKey

        tg_bot, bot_instance = _make_tg_bot()
        orch = _make_orchestrator()
        tg_bot._orchestrator = orch

        await tg_bot._handle_keyboard_quick_callback(
            SessionKey(chat_id=1),
            message_id=99,
            data="qk:cmd:commands",
        )

        orch.handle_message.assert_not_awaited()
        edit_kwargs = bot_instance.edit_message_text.call_args.kwargs
        assert "Command palette" in edit_kwargs["text"]
        assert "qk:cmd:tasks" in str(edit_kwargs["reply_markup"])

    async def test_reply_keyboard_control_label_routes_to_control_command(self) -> None:
        tg_bot, bot_instance = _make_tg_bot()
        orch = _make_orchestrator(handle_message_text="Control Panel")
        tg_bot._orchestrator = orch
        msg = _make_message(text="Control Panel")

        handled = await tg_bot._on_quick_command(1, msg)

        from ductor_bot.session.key import SessionKey

        assert handled is True
        orch.handle_message.assert_awaited_once_with(SessionKey(chat_id=1), "/control")
        assert "Control Panel" in bot_instance.send_message.call_args.kwargs["text"]

    async def test_inline_repo_label_message_routes_to_repo_panel_not_prompt(self) -> None:
        tg_bot, _bot_instance = _make_tg_bot()
        orch = _make_orchestrator(handle_message_text="Repository controls")
        tg_bot._orchestrator = orch
        msg = _make_message(text="Choose Repo")

        with patch.object(tg_bot, "_handle_streaming", new_callable=AsyncMock) as mock_stream:
            await tg_bot._on_message(msg)

        from ductor_bot.session.key import SessionKey

        mock_stream.assert_not_awaited()
        orch.handle_message.assert_awaited_once_with(SessionKey(chat_id=1), "/repo")

    async def test_pending_user_input_message_answers_request_not_prompt(self) -> None:
        registry = get_pending_user_input_registry()
        registry.clear()
        tg_bot, bot_instance = _make_tg_bot()
        orch = _make_orchestrator()
        tg_bot._orchestrator = orch
        key = SessionKey(chat_id=1)
        pending = registry.register(
            key,
            request_id=51,
            thread_id="th-input",
            turn_id="turn-input",
            item_id="item-input",
            questions=(
                UserInputQuestion(id="q1", header="Plan", question="Approve?", options=[]),
            ),
        )
        msg = _make_message(text="Use option B")

        handled = await tg_bot._on_pending_user_input_message(1, msg)

        assert handled is True
        assert await asyncio.wait_for(pending.wait(), timeout=0.1) == {
            "answers": {"q1": {"answers": ["Use option B"]}}
        }
        orch.handle_message_streaming.assert_not_called()
        assert "Answer sent to Codex" in bot_instance.send_message.call_args.kwargs["text"]

    async def test_diff_callback_routes_to_diff_selector(self) -> None:
        from ductor_bot.orchestrator.selectors.models import SelectorResponse
        from ductor_bot.session.key import SessionKey

        tg_bot, bot_instance = _make_tg_bot()
        orch = _make_orchestrator()
        tg_bot._orchestrator = orch

        with patch(
            "ductor_bot.orchestrator.selectors.diff_selector.handle_diff_callback",
            new_callable=AsyncMock,
            return_value=SelectorResponse(text="Diff Summary"),
        ) as mock_handler:
            await tg_bot._route_prefix_callback(SessionKey(chat_id=1), 99, "df:summary")

        mock_handler.assert_awaited_once_with(orch, SessionKey(chat_id=1), "df:summary")
        assert "Diff Summary" in bot_instance.edit_message_text.call_args.kwargs["text"]

    async def test_activity_callback_routes_to_activity_selector(self) -> None:
        from ductor_bot.orchestrator.selectors.models import SelectorResponse
        from ductor_bot.session.key import SessionKey

        tg_bot, bot_instance = _make_tg_bot()
        orch = _make_orchestrator()
        tg_bot._orchestrator = orch

        with patch(
            "ductor_bot.orchestrator.selectors.activity_selector.handle_activity_callback",
            new_callable=AsyncMock,
            return_value=SelectorResponse(text="Activity Feed"),
        ) as mock_handler:
            await tg_bot._route_prefix_callback(SessionKey(chat_id=1), 99, "act:refresh")

        mock_handler.assert_awaited_once_with(orch, SessionKey(chat_id=1), "act:refresh")
        assert "Activity Feed" in bot_instance.edit_message_text.call_args.kwargs["text"]

    async def test_mobile_run_summary_sends_diff_actions_when_files_changed(self) -> None:
        from ductor_bot.orchestrator.selectors.git_changes import ChangedFile, ChangedFiles
        from ductor_bot.session.key import SessionKey

        tg_bot, bot_instance = _make_tg_bot()
        orch = _make_orchestrator()
        session = MagicMock(repo_name="ductor", repo_path="C:/temp/ductor")
        orch._sessions.get_active = AsyncMock(return_value=session)
        tg_bot._orchestrator = orch

        with patch(
            "ductor_bot.messenger.telegram.app.get_changed_files",
            return_value=ChangedFiles(is_git_repo=True, files=[ChangedFile("M", "app.py")]),
        ):
            await tg_bot._send_mobile_run_summary(SessionKey(chat_id=1), thread_id=22)

        bot_instance.send_message.assert_awaited_once()
        text = bot_instance.send_message.call_args.kwargs["text"]
        assert "Run completed" in text
        assert "Changed files: 1" in text
        markup = bot_instance.send_message.call_args.kwargs["reply_markup"]
        assert _inline_button_texts(markup) == [
            "Show Diff",
            "Continua ora",
            "Auto continua ON",
            "Files",
            "Control Panel",
            "Dismiss",
        ]
        assert bot_instance.send_message.call_args.kwargs["message_thread_id"] == 22

    async def test_mobile_run_summary_sends_follow_up_when_no_files_changed(self) -> None:
        from ductor_bot.orchestrator.selectors.git_changes import ChangedFiles
        from ductor_bot.session.key import SessionKey

        tg_bot, bot_instance = _make_tg_bot()
        orch = _make_orchestrator()
        session = MagicMock(repo_name="ductor", repo_path="C:/temp/ductor")
        orch._sessions.get_active = AsyncMock(return_value=session)
        tg_bot._orchestrator = orch

        with patch(
            "ductor_bot.messenger.telegram.app.get_changed_files",
            return_value=ChangedFiles(is_git_repo=True, files=[]),
        ):
            await tg_bot._send_mobile_run_summary(SessionKey(chat_id=1), thread_id=22)

        bot_instance.send_message.assert_awaited_once()
        text = bot_instance.send_message.call_args.kwargs["text"]
        assert "Run completed" in text
        assert "No changed files detected" in text
        markup = bot_instance.send_message.call_args.kwargs["reply_markup"]
        assert _inline_button_texts(markup) == [
            "Continua ora",
            "Auto continua ON",
            "Files",
            "Control Panel",
            "Dismiss",
        ]
        assert bot_instance.send_message.call_args.kwargs["message_thread_id"] == 22

    async def test_mobile_run_summary_includes_scope_repo_session_context(self) -> None:
        from ductor_bot.orchestrator.selectors.git_changes import ChangedFiles
        from ductor_bot.session.key import SessionKey

        tg_bot, bot_instance = _make_tg_bot()
        orch = _make_orchestrator()
        session = MagicMock(
            repo_name="repo-a",
            repo_path="C:/repos/a",
            model="gpt-5.5",
            attached_label="manual:codex",
            session_id="019de43d-8772-7843-b13d-cf469cdf2be0",
            scope_id="tg-1-22-repo-a-thread-a",
        )
        orch._sessions.get_active = AsyncMock(return_value=session)
        orch.is_chat_busy.return_value = False
        tg_bot._orchestrator = orch

        with (
            patch(
                "ductor_bot.messenger.telegram.app.get_changed_files",
                return_value=ChangedFiles(is_git_repo=True, files=[]),
            ),
            patch(
                "ductor_bot.orchestrator.context_indicators.get_git_branch",
                new=AsyncMock(return_value="dev"),
            ),
        ):
            await tg_bot._send_mobile_run_summary(SessionKey(chat_id=1, topic_id=22), thread_id=22)

        text = bot_instance.send_message.call_args.kwargs["text"]
        assert "Context: Scope" in text
        assert "repo-a@dev" in text
        assert "sid <code>019de43d...</code>" in text
        assert "scope <code>tg-1-22-...</code>" in text

    async def test_mobile_run_summary_uses_harness_status_message(self) -> None:
        from ductor_bot.orchestrator.selectors.git_changes import ChangedFiles
        from ductor_bot.session.key import SessionKey

        tg_bot, bot_instance = _make_tg_bot()
        orch = _make_orchestrator()
        session = MagicMock(repo_name="ductor", repo_path="C:/temp/ductor")
        orch._sessions.get_active = AsyncMock(return_value=session)
        tg_bot._orchestrator = orch

        with patch(
            "ductor_bot.messenger.telegram.app.get_changed_files",
            return_value=ChangedFiles(is_git_repo=True, files=[]),
        ):
            await tg_bot._send_mobile_run_summary(
                SessionKey(chat_id=1),
                thread_id=22,
                last_response_text="Serve una scelta.\n\nSTATO: BLOCCATO - Serve una decisione.",
            )

        text = bot_instance.send_message.call_args.kwargs["text"]
        assert "Stato Codex: <code>BLOCCATO</code>" in text
        assert "serve una decisione" in text
        assert "Continua ora non viene proposta" in text
        markup = bot_instance.send_message.call_args.kwargs["reply_markup"]
        assert _inline_button_texts(markup) == [
            "Auto continua ON",
            "Imposta automazioni",
            "Files",
            "Control Panel",
            "Dismiss",
        ]

    async def test_post_run_continue_asks_for_confirmation_without_provider_prompt(self) -> None:
        from ductor_bot.session.key import SessionKey

        tg_bot, bot_instance = _make_tg_bot()
        orch = _make_orchestrator()
        orch.is_chat_busy = MagicMock(return_value=False)
        tg_bot._orchestrator = orch
        msg = _make_message(topic_thread_id=22)
        key = SessionKey(chat_id=1, topic_id=22)

        await tg_bot._handle_post_run_follow_up_callback(key, msg, "prf:continue", thread_id=22)

        orch.handle_message_streaming.assert_not_called()
        text = bot_instance.edit_message_text.call_args.kwargs["text"]
        assert "Continuare questa chat?" in text
        markup = bot_instance.edit_message_text.call_args.kwargs["reply_markup"]
        assert _inline_button_texts(markup) == [
            "Continua in sicurezza",
            "Annulla",
            "Imposta automazioni",
            "Control Panel",
        ]

    async def test_post_run_continue_confirmation_runs_prompt(self) -> None:
        from ductor_bot.session.key import SessionKey

        tg_bot, _bot_instance = _make_tg_bot()
        orch = _make_orchestrator()
        orch.is_chat_busy = MagicMock(return_value=False)
        tg_bot._orchestrator = orch
        msg = _make_message(topic_thread_id=22)
        key = SessionKey(chat_id=1, topic_id=22)

        with patch.object(tg_bot, "_handle_streaming", new_callable=AsyncMock) as mock_stream:
            await tg_bot._handle_post_run_follow_up_callback(
                key,
                msg,
                "prf:continue:yes",
                thread_id=22,
            )

        mock_stream.assert_awaited_once()
        call = mock_stream.await_args
        assert call is not None
        assert call.args[0] is msg
        assert call.args[1] == key
        assert "Continue the current task" in call.args[2]
        assert call.kwargs["thread_id"] == 22

    async def test_post_run_continue_confirmation_respects_busy_guard(self) -> None:
        from ductor_bot.session.key import SessionKey

        tg_bot, _bot_instance = _make_tg_bot()
        orch = _make_orchestrator()
        orch.is_chat_busy = MagicMock(return_value=True)
        tg_bot._orchestrator = orch
        msg = _make_message(topic_thread_id=22)
        key = SessionKey(chat_id=1, topic_id=22)

        with (
            patch.object(tg_bot, "_handle_streaming", new_callable=AsyncMock) as mock_stream,
            patch.object(
                tg_bot,
                "_send_busy_state_change_callback",
                new_callable=AsyncMock,
            ) as mock_busy,
        ):
            await tg_bot._handle_post_run_follow_up_callback(
                key,
                msg,
                "prf:continue:yes",
                thread_id=22,
            )

        mock_stream.assert_not_awaited()
        mock_busy.assert_awaited_once_with(key, thread_id=22)

    async def test_auto_continue_after_completed_status_runs_next_prompt(self, caplog: pytest.LogCaptureFixture) -> None:
        from ductor_bot.session.key import SessionKey

        tg_bot, _bot_instance = _make_tg_bot()
        orch = _make_orchestrator()
        orch._sessions.get_active = AsyncMock(return_value=MagicMock(auto_continue_enabled=True))
        orch.is_chat_busy = MagicMock(return_value=False)
        tg_bot._orchestrator = orch
        msg = _make_message(topic_thread_id=22)
        key = SessionKey(chat_id=1, topic_id=22)

        with (
            caplog.at_level(logging.INFO, logger="ductor_bot.messenger.telegram.app"),
            patch("ductor_bot.messenger.telegram.app.send_rich", new_callable=AsyncMock) as mock_send,
            patch.object(tg_bot, "_handle_streaming", new_callable=AsyncMock) as mock_stream,
        ):
            await tg_bot._maybe_auto_continue_after_run(
                msg,
                key,
                "Fatto.\n\nSTATO: CICLO COMPLETATO - Attendo comando.",
                thread_id=22,
            )

        assert "Auto continua starting next cycle" in caplog.text
        assert mock_send.await_args is not None
        assert "**Bot Ductor**" in mock_send.await_args.args[2]
        assert "**Auto continua**" in mock_send.await_args.args[2]
        mock_stream.assert_awaited_once()
        call = mock_stream.await_args
        assert call is not None
        assert call.args[0] is msg
        assert call.args[1] == key
        assert "Continue the current task" in call.args[2]
        assert "not a heartbeat" in call.args[2]
        assert "HEARTBEAT_OK" in call.args[2]
        assert "delegated/background task" in call.args[2]
        assert "next recommended action or the next planned cycle" in call.args[2]
        assert call.kwargs["thread_id"] == 22
        assert call.kwargs["auto_continue_depth"] == 1

    async def test_auto_continue_after_plain_completed_status_runs_next_prompt(self) -> None:
        from ductor_bot.session.key import SessionKey

        tg_bot, _bot_instance = _make_tg_bot()
        orch = _make_orchestrator()
        orch._sessions.get_active = AsyncMock(return_value=MagicMock(auto_continue_enabled=True))
        orch.is_chat_busy = MagicMock(return_value=False)
        tg_bot._orchestrator = orch
        msg = _make_message(topic_thread_id=22)
        key = SessionKey(chat_id=1, topic_id=22)

        with (
            patch("ductor_bot.messenger.telegram.app.send_rich", new_callable=AsyncMock),
            patch.object(tg_bot, "_handle_streaming", new_callable=AsyncMock) as mock_stream,
        ):
            await tg_bot._maybe_auto_continue_after_run(
                msg,
                key,
                "Fatto.\n\nSTATO: COMPLETATO - Ultima azione chiusa.",
                thread_id=22,
            )

        mock_stream.assert_awaited_once()
        call = mock_stream.await_args
        assert call is not None
        assert call.args[0] is msg
        assert call.args[1] == key
        assert "next recommended action or the next planned cycle" in call.args[2]
        assert call.kwargs["thread_id"] == 22
        assert call.kwargs["auto_continue_depth"] == 1

    async def test_auto_continue_after_analysis_completed_status_runs_next_prompt(self) -> None:
        from ductor_bot.session.key import SessionKey

        tg_bot, _bot_instance = _make_tg_bot()
        orch = _make_orchestrator()
        orch._sessions.get_active = AsyncMock(return_value=MagicMock(auto_continue_enabled=True))
        orch.is_chat_busy = MagicMock(return_value=False)
        tg_bot._orchestrator = orch
        msg = _make_message(topic_thread_id=22)
        key = SessionKey(chat_id=1, topic_id=22)

        with (
            patch("ductor_bot.messenger.telegram.app.send_rich", new_callable=AsyncMock),
            patch.object(tg_bot, "_handle_streaming", new_callable=AsyncMock) as mock_stream,
        ):
            await tg_bot._maybe_auto_continue_after_run(
                msg,
                key,
                "Analisi pronta.\n\n"
                "STATO: ANALISI COMPLETATA \u2013 Ho individuato la prossima priorita, ma non ho modificato codice.",
                thread_id=22,
            )

        mock_stream.assert_awaited_once()
        call = mock_stream.await_args
        assert call is not None
        assert call.args[0] is msg
        assert call.args[1] == key
        assert "Continue the current task" in call.args[2]
        assert call.kwargs["thread_id"] == 22
        assert call.kwargs["auto_continue_depth"] == 1

    async def test_auto_continue_pauses_when_user_messages_are_queued(self) -> None:
        from ductor_bot.messenger.telegram.middleware import _QueueEntry
        from ductor_bot.session.key import SessionKey

        tg_bot, _bot_instance = _make_tg_bot()
        orch = _make_orchestrator()
        orch._sessions.get_active = AsyncMock(return_value=MagicMock(auto_continue_enabled=True))
        orch.is_chat_busy = MagicMock(return_value=False)
        tg_bot._orchestrator = orch
        msg = _make_message(topic_thread_id=22)
        key = SessionKey(chat_id=1, topic_id=22)
        tg_bot._sequential._pending[1] = [
            _QueueEntry(
                entry_id=1,
                chat_id=1,
                message_id=99,
                text_preview="queued user prompt",
                lock_key=key.lock_key,
            )
        ]

        with (
            patch("ductor_bot.messenger.telegram.app.send_rich", new_callable=AsyncMock) as mock_send,
            patch.object(tg_bot, "_handle_streaming", new_callable=AsyncMock) as mock_stream,
        ):
            await tg_bot._maybe_auto_continue_after_run(
                msg,
                key,
                "Analisi pronta.\n\nSTATO: ANALISI COMPLETATA - Pronto a continuare.",
                thread_id=22,
            )

        mock_stream.assert_not_awaited()
        assert mock_send.await_args is not None
        sent_text = mock_send.await_args.args[2]
        assert "Auto continua in pausa" in sent_text
        assert "messaggi utente in coda" in sent_text

    async def test_auto_continue_pauses_for_current_scope_queue(self) -> None:
        from ductor_bot.messenger.telegram.middleware import _QueueEntry
        from ductor_bot.session import SessionData
        from ductor_bot.session.key import SessionKey

        tg_bot, _bot_instance = _make_tg_bot()
        orch = _make_orchestrator()
        session = SessionData(
            1,
            topic_id=22,
            repo_name="repo-a",
            repo_path="C:/repos/a",
            repo_id="repo-a",
            provider_sessions={"claude": {"session_id": "thread-a"}},
            auto_continue_enabled=True,
        )
        orch._sessions.get_active = AsyncMock(return_value=session)
        orch.is_chat_busy = MagicMock(return_value=False)
        tg_bot._orchestrator = orch
        msg = _make_message(topic_thread_id=22)
        key = SessionKey(chat_id=1, topic_id=22)
        tg_bot._sequential._pending[1] = [
            _QueueEntry(
                entry_id=1,
                chat_id=1,
                message_id=99,
                text_preview="queued current scope",
                lock_key=session.scope_key.lock_key,
            )
        ]

        with (
            patch("ductor_bot.messenger.telegram.app.send_rich", new_callable=AsyncMock) as mock_send,
            patch.object(tg_bot, "_handle_streaming", new_callable=AsyncMock) as mock_stream,
        ):
            await tg_bot._maybe_auto_continue_after_run(
                msg,
                key,
                "Fatto.\n\nSTATO: COMPLETATO - Task chiuso.",
                thread_id=22,
            )

        mock_stream.assert_not_awaited()
        assert mock_send.await_args is not None
        assert "Auto continua in pausa" in mock_send.await_args.args[2]

    async def test_auto_continue_ignores_queued_messages_from_other_scope(self) -> None:
        from ductor_bot.messenger.telegram.middleware import _QueueEntry
        from ductor_bot.session import SessionData
        from ductor_bot.session.key import SessionKey
        from ductor_bot.session.scope import ScopeKey

        tg_bot, _bot_instance = _make_tg_bot()
        orch = _make_orchestrator()
        key = SessionKey(chat_id=1, topic_id=22)
        session = SessionData(
            1,
            topic_id=22,
            repo_name="repo-b",
            repo_path="C:/repos/b",
            repo_id="repo-b",
            provider_sessions={"claude": {"session_id": "thread-b"}},
            auto_continue_enabled=True,
        )
        other_scope = ScopeKey.from_session_key(
            key,
            provider_session_id="thread-a",
            repo_path="C:/repos/a",
            repo_id="repo-a",
        )
        orch._sessions.get_active = AsyncMock(return_value=session)
        orch.is_chat_busy = MagicMock(return_value=False)
        tg_bot._orchestrator = orch
        msg = _make_message(topic_thread_id=22)
        tg_bot._sequential._pending[1] = [
            _QueueEntry(
                entry_id=1,
                chat_id=1,
                message_id=99,
                text_preview="queued other scope",
                lock_key=other_scope.lock_key,
            )
        ]

        with (
            patch("ductor_bot.messenger.telegram.app.send_rich", new_callable=AsyncMock),
            patch.object(tg_bot, "_handle_streaming", new_callable=AsyncMock) as mock_stream,
        ):
            await tg_bot._maybe_auto_continue_after_run(
                msg,
                key,
                "Fatto.\n\nSTATO: COMPLETATO - Task chiuso.",
                thread_id=22,
            )

        mock_stream.assert_awaited_once()

    async def test_auto_continue_task_result_scope_mismatch_skips(self) -> None:
        from ductor_bot.session import SessionData
        from ductor_bot.session.key import SessionKey
        from ductor_bot.session.scope import ScopeKey

        tg_bot, _bot_instance = _make_tg_bot()
        orch = _make_orchestrator()
        key = SessionKey(chat_id=1, topic_id=22)
        session = SessionData(
            1,
            topic_id=22,
            repo_name="repo-b",
            repo_path="C:/repos/b",
            repo_id="repo-b",
            provider_sessions={"claude": {"session_id": "thread-b"}},
            auto_continue_enabled=True,
        )
        expected = ScopeKey.from_session_key(
            key,
            provider_session_id="thread-a",
            repo_path="C:/repos/a",
            repo_id="repo-a",
        )
        orch._sessions.get_active = AsyncMock(return_value=session)
        orch.is_chat_busy = MagicMock(return_value=False)
        tg_bot._orchestrator = orch

        with (
            patch("ductor_bot.messenger.telegram.app.send_rich", new_callable=AsyncMock) as mock_send,
            patch.object(tg_bot, "_handle_streaming", new_callable=AsyncMock) as mock_stream,
        ):
            await tg_bot._maybe_auto_continue_after_run(
                _make_message(topic_thread_id=22),
                key,
                "Fatto.\n\nSTATO: COMPLETATO - Task chiuso.",
                thread_id=22,
                expected_scope_id=expected.slug,
                expected_repo_path="C:/repos/a",
                expected_repo_id="repo-a",
                expected_provider_session_id="thread-a",
            )

        mock_send.assert_not_awaited()
        mock_stream.assert_not_awaited()

    async def test_auto_continue_recovers_missing_final_status_when_enabled(self, caplog: pytest.LogCaptureFixture) -> None:
        from ductor_bot.session.key import SessionKey

        tg_bot, _bot_instance = _make_tg_bot()
        orch = _make_orchestrator()
        orch._sessions.get_active = AsyncMock(return_value=MagicMock(auto_continue_enabled=True))
        orch.is_chat_busy = MagicMock(return_value=False)
        tg_bot._orchestrator = orch
        msg = _make_message(topic_thread_id=22)
        key = SessionKey(chat_id=1, topic_id=22)

        with (
            caplog.at_level(logging.INFO, logger="ductor_bot.messenger.telegram.app"),
            patch("ductor_bot.messenger.telegram.app.send_rich", new_callable=AsyncMock) as mock_send,
            patch.object(tg_bot, "_handle_streaming", new_callable=AsyncMock) as mock_stream,
        ):
            await tg_bot._maybe_auto_continue_after_run(
                msg,
                key,
                "Fatto, ma manca lo stato finale.",
                thread_id=22,
            )

        assert "Auto continua recovering missing final status" in caplog.text
        assert mock_send.await_args is not None
        sent_text = mock_send.await_args.args[2]
        assert "**Bot Ductor**" in sent_text
        assert "Non trovo la riga finale STATO" in sent_text
        mock_stream.assert_awaited_once()
        call = mock_stream.await_args
        assert call is not None
        assert call.args[0] is msg
        assert call.args[1] == key
        assert "did not end with the required final STATO line" in call.args[2]
        assert "missing STATO is not itself a blocker" in call.args[2]
        assert "HEARTBEAT_OK" in call.args[2]
        assert call.kwargs["thread_id"] == 22
        assert call.kwargs["auto_continue_depth"] == 1

    async def test_auto_continue_has_no_chain_limit(self) -> None:
        from ductor_bot.session.key import SessionKey

        tg_bot, _bot_instance = _make_tg_bot()
        orch = _make_orchestrator()
        orch._sessions.get_active = AsyncMock(return_value=MagicMock(auto_continue_enabled=True))
        orch.is_chat_busy = MagicMock(return_value=False)
        tg_bot._orchestrator = orch
        msg = _make_message(topic_thread_id=22)

        with (
            patch("ductor_bot.messenger.telegram.app.send_rich", new_callable=AsyncMock),
            patch.object(tg_bot, "_handle_streaming", new_callable=AsyncMock) as mock_stream,
        ):
            await tg_bot._maybe_auto_continue_after_run(
                msg,
                SessionKey(chat_id=1, topic_id=22),
                "Fatto.\n\nSTATO: CICLO COMPLETATO - Attendo comando.",
                thread_id=22,
                auto_continue_depth=99,
            )

        mock_stream.assert_awaited_once()
        assert mock_stream.await_args is not None
        assert mock_stream.await_args.kwargs["auto_continue_depth"] == 100

    async def test_auto_continue_ignores_blocking_status(self) -> None:
        from ductor_bot.session.key import SessionKey

        tg_bot, _bot_instance = _make_tg_bot()
        orch = _make_orchestrator()
        orch._sessions.get_active = AsyncMock(return_value=MagicMock(auto_continue_enabled=True))
        tg_bot._orchestrator = orch
        msg = _make_message(topic_thread_id=22)

        with patch.object(tg_bot, "_handle_streaming", new_callable=AsyncMock) as mock_stream:
            await tg_bot._maybe_auto_continue_after_run(
                msg,
                SessionKey(chat_id=1, topic_id=22),
                "Serve scelta.\n\nSTATO: BLOCCATO - Serve una decisione.",
                thread_id=22,
            )

        mock_stream.assert_not_called()

    async def test_post_run_unknown_callback_fails_closed(self) -> None:
        from ductor_bot.session.key import SessionKey

        tg_bot, _bot_instance = _make_tg_bot()
        tg_bot._orchestrator = _make_orchestrator()
        key = SessionKey(chat_id=1)
        msg = _make_message()

        with patch.object(tg_bot, "_handle_unknown_callback", new_callable=AsyncMock) as mock_unknown:
            await tg_bot._handle_post_run_follow_up_callback(key, msg, "prf:missing")

        mock_unknown.assert_awaited_once_with(key, msg.message_id, "prf:missing", thread_id=None)

    async def test_callback_query_routes_post_run_namespace(self) -> None:
        from ductor_bot.session.key import SessionKey

        tg_bot, _bot_instance = _make_tg_bot()
        orch = _make_orchestrator()
        tg_bot._orchestrator = orch
        cb = _make_callback_query(data="prf:continue", topic_thread_id=77)

        with patch.object(
            tg_bot,
            "_handle_post_run_follow_up_callback",
            new_callable=AsyncMock,
        ) as mock_handler:
            await tg_bot._on_callback_query(cb)

        mock_handler.assert_awaited_once_with(
            SessionKey(chat_id=1, topic_id=77),
            cb.message,
            "prf:continue",
            thread_id=77,
        )
        orch.handle_message_streaming.assert_not_called()

    async def test_repo_switch_from_dirty_repo_asks_confirmation(self) -> None:
        from ductor_bot.orchestrator.selectors.git_changes import ChangedFile, ChangedFiles
        from ductor_bot.session.key import SessionKey

        tg_bot, bot_instance = _make_tg_bot()
        orch = _make_orchestrator()
        session = MagicMock(repo_name="ductor", repo_path="C:/temp/ductor")
        orch._sessions.get_active = AsyncMock(return_value=session)
        tg_bot._orchestrator = orch

        with (
            patch(
                "ductor_bot.messenger.telegram.app.get_changed_files",
                return_value=ChangedFiles(is_git_repo=True, files=[ChangedFile("M", "app.py")]),
            ),
            patch(
                "ductor_bot.orchestrator.selectors.repo_selector.handle_repo_callback",
                new_callable=AsyncMock,
            ) as mock_callback,
        ):
            await tg_bot._handle_repo_selector(SessionKey(chat_id=1), 99, "rsc:s:other")

        mock_callback.assert_not_awaited()
        edit_kwargs = bot_instance.edit_message_text.call_args.kwargs
        assert "Switch repository?" in edit_kwargs["text"]
        assert edit_kwargs["reply_markup"].inline_keyboard[0][0].callback_data == "rsc:confirm_s:other"

    async def test_detach_visible_attachment_asks_confirmation(self) -> None:
        tg_bot, bot_instance = _make_tg_bot()
        orch = _make_orchestrator()
        session = MagicMock(attached_visible=True, attached_label="terminal:codex")
        orch._sessions.get_active = AsyncMock(return_value=session)
        tg_bot._orchestrator = orch

        from ductor_bot.session.key import SessionKey

        await tg_bot._handle_keyboard_quick_command(SessionKey(chat_id=1), 99, "detach")

        orch.handle_message.assert_not_awaited()
        edit_kwargs = bot_instance.edit_message_text.call_args.kwargs
        assert "Detach visible session?" in edit_kwargs["text"]
        assert edit_kwargs["reply_markup"].inline_keyboard[0][0].callback_data == "qk:detach:yes"

    async def test_reply_keyboard_session_label_opens_session_help(self) -> None:
        from ductor_bot.session.key import SessionKey

        tg_bot, bot_instance = _make_tg_bot()
        orch = _make_orchestrator()
        session = MagicMock(repo_name="formazione", repo_path="C:/FORMAZIONE_APP")
        orch._sessions.get_active = AsyncMock(return_value=session)
        tg_bot._orchestrator = orch

        await tg_bot._handle_keyboard_quick_command(SessionKey(chat_id=1), 99, "session")

        edit_kwargs = bot_instance.edit_message_text.call_args.kwargs
        assert "Session tools" in edit_kwargs["text"]
        assert "Context:" in edit_kwargs["text"]
        assert "Next:" in edit_kwargs["text"]
        assert "/session usage" in edit_kwargs["text"]
        markup = edit_kwargs["reply_markup"]
        assert markup is not None
        assert _inline_button_texts(markup) == [
            "Sessions",
            "Active Runs",
            "Attach Center",
            "Status",
        ]

    async def test_reply_keyboard_sessions_label_uses_contextual_panel(self) -> None:
        from ductor_bot.session.key import SessionKey

        tg_bot, bot_instance = _make_tg_bot()
        orch = _make_orchestrator()
        tg_bot._orchestrator = orch

        await tg_bot._handle_keyboard_quick_command(SessionKey(chat_id=1), 99, "sessions")

        orch.handle_message.assert_awaited_once_with(SessionKey(chat_id=1), "/sessions")
        text = bot_instance.edit_message_text.call_args.kwargs["text"]
        assert "Session manager" in text
        assert "Context:" in text
        assert "Next:" in text
        markup = bot_instance.edit_message_text.call_args.kwargs["reply_markup"]
        assert markup is not None
        assert _inline_button_texts(markup) == [
            "Session Tools",
            "Attach Center",
            "Active Runs",
            "Status",
        ]

    async def test_reply_keyboard_new_chat_asks_confirmation(self) -> None:
        from ductor_bot.session.key import SessionKey

        tg_bot, bot_instance = _make_tg_bot()
        orch = _make_orchestrator()
        tg_bot._orchestrator = orch

        await tg_bot._handle_keyboard_quick_callback(
            SessionKey(chat_id=1),
            message_id=99,
            data="qk:new:confirm",
        )

        orch.handle_message.assert_not_awaited()
        text = bot_instance.edit_message_text.call_args.kwargs["text"]
        assert "Start a new chat?" in text
        assert "Context:" in text
        assert "Next:" in text
        markup = bot_instance.edit_message_text.call_args.kwargs["reply_markup"]
        assert markup.inline_keyboard[0][0].callback_data == "qk:new:yes:main"

    async def test_keyboard_quick_status_callback_edits_with_navigation(self) -> None:
        from ductor_bot.session.key import SessionKey

        tg_bot, bot_instance = _make_tg_bot()
        orch = _make_orchestrator()
        tg_bot._orchestrator = orch

        await tg_bot._handle_keyboard_quick_callback(
            SessionKey(chat_id=1),
            message_id=99,
            data="qk:cmd:status",
        )

        orch.handle_message.assert_awaited_once_with(SessionKey(chat_id=1), "/status")
        edit_kwargs = bot_instance.edit_message_text.call_args.kwargs
        assert "Status panel" in edit_kwargs["text"]
        assert "Context:" in edit_kwargs["text"]
        assert "Next:" in edit_kwargs["text"]
        assert _inline_button_texts(edit_kwargs["reply_markup"]) == [
            "Attach Center",
            "Open Windows",
            "Active Runs",
            "Session Tools",
            "Repo",
            "Model",
        ]

    async def test_stale_session_keyboard_label_is_treated_as_prompt(self) -> None:
        from ductor_bot.messenger.telegram import sender
        from ductor_bot.session.key import SessionKey

        sender._SESSION_ACTION_CACHE.clear()
        tg_bot, _bot_instance = _make_tg_bot()
        orch = _make_orchestrator()
        tg_bot._orchestrator = orch
        msg = _make_message(text="Action: Use 019dc100")

        with patch.object(tg_bot, "_handle_streaming", new_callable=AsyncMock) as mock_stream:
            await tg_bot._on_message(msg)

        mock_stream.assert_awaited_once_with(
            msg,
            SessionKey(chat_id=1),
            "Action: Use 019dc100",
            thread_id=None,
        )
        orch.handle_message.assert_not_awaited()
        orch.handle_message_streaming.assert_not_called()


# ---------------------------------------------------------------------------
# _resolve_text
# ---------------------------------------------------------------------------


class TestResolveText:
    async def test_plain_text_message(self) -> None:
        tg_bot, _ = _make_tg_bot()
        tg_bot.bot_instance_username = "mybot"
        tg_bot._orchestrator = _make_orchestrator()
        msg = _make_message(text="Hello")
        result = await tg_bot._resolve_text(msg)
        assert result == "Hello"

    async def test_none_when_no_text_and_no_media(self) -> None:
        tg_bot, _ = _make_tg_bot()
        tg_bot._orchestrator = _make_orchestrator()
        msg = _make_message(text=None)
        result = await tg_bot._resolve_text(msg)
        assert result is None

    @patch("ductor_bot.messenger.telegram.app.resolve_media_text", new_callable=AsyncMock)
    @patch("ductor_bot.messenger.telegram.app.has_media", return_value=True)
    async def test_media_in_private_chat(
        self, _mock_has: MagicMock, mock_resolve: AsyncMock
    ) -> None:
        tg_bot, _ = _make_tg_bot()
        tg_bot._orchestrator = _make_orchestrator()
        msg = _make_message(chat_type="private")
        mock_resolve.return_value = "[MEDIA PROMPT]"

        result = await tg_bot._resolve_text(msg)
        assert result == "[MEDIA PROMPT]"

    @patch("ductor_bot.messenger.telegram.app.is_media_addressed", return_value=False)
    @patch("ductor_bot.messenger.telegram.app.has_media", return_value=True)
    async def test_media_in_group_not_addressed_mention_only(
        self, _mock_has: MagicMock, _mock_addr: MagicMock
    ) -> None:
        cfg = _make_config(group_mention_only=True)
        tg_bot, _ = _make_tg_bot(cfg)
        tg_bot._orchestrator = _make_orchestrator()
        msg = _make_message(chat_type="group")

        result = await tg_bot._resolve_text(msg)
        assert result is None

    @patch("ductor_bot.messenger.telegram.app.resolve_media_text", new_callable=AsyncMock)
    @patch("ductor_bot.messenger.telegram.app.has_media", return_value=True)
    async def test_media_in_group_not_addressed_mention_not_required(
        self, _mock_has: MagicMock, mock_resolve: AsyncMock
    ) -> None:
        tg_bot, _ = _make_tg_bot()
        tg_bot._orchestrator = _make_orchestrator()
        msg = _make_message(chat_type="group")
        mock_resolve.return_value = "[MEDIA]"

        result = await tg_bot._resolve_text(msg)
        assert result == "[MEDIA]"

    @patch("ductor_bot.messenger.telegram.app.resolve_media_text", new_callable=AsyncMock)
    @patch("ductor_bot.messenger.telegram.app.is_media_addressed", return_value=True)
    @patch("ductor_bot.messenger.telegram.app.has_media", return_value=True)
    async def test_media_in_group_addressed(
        self, _mock_has: MagicMock, _mock_addr: MagicMock, mock_resolve: AsyncMock
    ) -> None:
        tg_bot, _ = _make_tg_bot()
        tg_bot._orchestrator = _make_orchestrator()
        msg = _make_message(chat_type="supergroup")
        mock_resolve.return_value = "[MEDIA]"

        result = await tg_bot._resolve_text(msg)
        assert result == "[MEDIA]"

    @patch("ductor_bot.messenger.telegram.app.is_command_for_others", return_value=True)
    @patch("ductor_bot.messenger.telegram.app.has_media", return_value=True)
    async def test_media_in_group_for_other_bot(
        self, _mock_has: MagicMock, _mock_others: MagicMock
    ) -> None:
        tg_bot, _ = _make_tg_bot()
        tg_bot._orchestrator = _make_orchestrator()
        msg = _make_message(chat_type="group")

        result = await tg_bot._resolve_text(msg)
        assert result is None


# ---------------------------------------------------------------------------
# _handle_streaming
# ---------------------------------------------------------------------------


class TestHandleStreaming:
    async def test_streaming_fallback_sends_rich(self) -> None:
        tg_bot, _ = _make_tg_bot()
        orch = _make_orchestrator(handle_streaming_text="Fallback", stream_fallback=True)
        tg_bot._orchestrator = orch

        msg = _make_message()

        from ductor_bot.session.key import SessionKey

        key = SessionKey(chat_id=1)
        with (
            patch("ductor_bot.messenger.telegram.app.run_streaming_message", new_callable=AsyncMock) as mock_run,
            patch.object(tg_bot, "_push_contextual_reply_keyboard", new_callable=AsyncMock) as mock_refresh,
        ):
            mock_run.return_value = "Fallback"
            await tg_bot._handle_streaming(msg, key, "test")

        mock_run.assert_awaited_once()
        mock_refresh.assert_awaited_once_with(key, thread_id=None)
        dispatch = mock_run.call_args.args[0]
        assert dispatch.key.chat_id == 1
        assert dispatch.text == "test"
        assert dispatch.message is msg

    async def test_streaming_success_sends_files_only(self) -> None:
        tg_bot, _ = _make_tg_bot()
        orch = _make_orchestrator(
            handle_streaming_text="Streamed <file:/tmp/out.png>", stream_fallback=False
        )
        tg_bot._orchestrator = orch

        msg = _make_message()

        from ductor_bot.session.key import SessionKey

        key = SessionKey(chat_id=1)
        with (
            patch("ductor_bot.messenger.telegram.app.run_streaming_message", new_callable=AsyncMock) as mock_run,
            patch.object(tg_bot, "_push_contextual_reply_keyboard", new_callable=AsyncMock) as mock_refresh,
        ):
            mock_run.return_value = "Streamed <file:/tmp/out.png>"
            await tg_bot._handle_streaming(msg, key, "test")

        mock_run.assert_awaited_once()
        mock_refresh.assert_awaited_once_with(key, thread_id=None)
        dispatch = mock_run.call_args.args[0]
        assert dispatch.key.chat_id == 1
        assert dispatch.text == "test"


# ---------------------------------------------------------------------------
# _on_callback_query (extended)
# ---------------------------------------------------------------------------


class TestCallbackQueryHandler:
    async def test_callback_answers_to_dismiss_spinner(self) -> None:
        tg_bot, _ = _make_tg_bot()
        tg_bot._orchestrator = _make_orchestrator()

        cb = _make_callback_query(data="Yes")
        await tg_bot._on_callback_query(cb)
        cb.answer.assert_called_once()

    async def test_callback_appends_user_answer_indicator(self) -> None:
        tg_bot, bot_instance = _make_tg_bot()
        tg_bot._orchestrator = _make_orchestrator()

        cb = _make_callback_query(data="ans:No", message_id=99)
        await tg_bot._on_callback_query(cb)

        bot_instance.edit_message_text.assert_called_once()
        call_kwargs = bot_instance.edit_message_text.call_args
        assert call_kwargs.kwargs["chat_id"] == 1
        assert call_kwargs.kwargs["message_id"] == 99
        assert call_kwargs.kwargs["reply_markup"] is None
        assert "[USER ANSWER] No" in call_kwargs.kwargs["text"]
        assert "ans:No" not in call_kwargs.kwargs["text"]

    async def test_callback_indicator_fallback_on_bad_request(self) -> None:
        tg_bot, bot_instance = _make_tg_bot()
        tg_bot._orchestrator = _make_orchestrator()

        bot_instance.edit_message_text = AsyncMock(
            side_effect=TelegramBadRequest(method=MagicMock(), message="too long")
        )
        cb = _make_callback_query(data="ans:Click", message_id=50)
        await tg_bot._on_callback_query(cb)

        bot_instance.edit_message_reply_markup.assert_called_once_with(
            chat_id=1, message_id=50, reply_markup=None
        )

    async def test_callback_indicator_caption_message_falls_back(self) -> None:
        tg_bot, bot_instance = _make_tg_bot()
        tg_bot._orchestrator = _make_orchestrator()

        cb = _make_callback_query(data="ans:Click", message_id=60, msg_text=None, msg_html_text=None)
        await tg_bot._on_callback_query(cb)

        bot_instance.edit_message_text.assert_not_called()
        bot_instance.edit_message_reply_markup.assert_called_once_with(
            chat_id=1, message_id=60, reply_markup=None
        )

    async def test_callback_sends_button_text_to_orchestrator(self) -> None:
        tg_bot, _ = _make_tg_bot()
        orch = _make_orchestrator()
        tg_bot._orchestrator = orch

        cb = _make_callback_query(data="ans:Approve")
        await tg_bot._on_callback_query(cb)

        from ductor_bot.session.key import SessionKey

        orch.handle_message_streaming.assert_called_once()
        call_args = orch.handle_message_streaming.call_args
        assert call_args[0][0] == SessionKey(chat_id=1)
        assert call_args[0][1] == "Approve"

    async def test_user_input_callback_answers_pending_request_not_provider(self) -> None:
        registry = get_pending_user_input_registry()
        registry.clear()
        tg_bot, bot_instance = _make_tg_bot()
        orch = _make_orchestrator()
        tg_bot._orchestrator = orch
        key = SessionKey(chat_id=1)
        pending = registry.register(
            key,
            request_id=51,
            thread_id="th-input",
            turn_id="turn-input",
            item_id="item-input",
            questions=(
                UserInputQuestion(
                    id="q1",
                    header="Plan",
                    question="Approve?",
                    options=[UserInputOption(label="Approve", description="Proceed")],
                ),
            ),
        )

        cb = _make_callback_query(data=f"cui:{pending.token}:0:0")
        await tg_bot._on_callback_query(cb)

        assert await asyncio.wait_for(pending.wait(), timeout=0.1) == {
            "answers": {"q1": {"answers": ["Approve"]}}
        }
        orch.handle_message_streaming.assert_not_called()
        bot_instance.edit_message_text.assert_called_once()
        assert "[USER ANSWER] Approve" in bot_instance.edit_message_text.call_args.kwargs["text"]

    async def test_stale_user_input_callback_fails_closed(self) -> None:
        registry = get_pending_user_input_registry()
        registry.clear()
        tg_bot, bot_instance = _make_tg_bot()
        orch = _make_orchestrator()
        tg_bot._orchestrator = orch

        cb = _make_callback_query(data="cui:missing:0:0")
        await tg_bot._on_callback_query(cb)

        orch.handle_message_streaming.assert_not_called()
        assert "Button expired" in bot_instance.edit_message_text.call_args.kwargs["text"]
        assert "Codex is no longer waiting" in bot_instance.edit_message_text.call_args.kwargs["text"]

    async def test_unknown_callback_fails_closed_without_provider_prompt(self) -> None:
        tg_bot, bot_instance = _make_tg_bot()
        orch = _make_orchestrator()
        tg_bot._orchestrator = orch

        cb = _make_callback_query(data="Approve")
        await tg_bot._on_callback_query(cb)

        orch.handle_message_streaming.assert_not_called()
        bot_instance.edit_message_text.assert_called_once()
        assert "Button expired" in bot_instance.edit_message_text.call_args.kwargs["text"]

    async def test_indirect_answer_callback_resolves_before_provider_prompt(self) -> None:
        from ductor_bot.messenger.telegram.callback_data import encode_callback_data

        tg_bot, _bot_instance = _make_tg_bot()
        orch = _make_orchestrator()
        tg_bot._orchestrator = orch
        answer = "Approve " + "A" * 100
        cb = _make_callback_query(data=encode_callback_data(f"ans:{answer}"))

        with patch.object(tg_bot, "_handle_streaming", new_callable=AsyncMock) as mock_stream:
            await tg_bot._on_callback_query(cb)

        mock_stream.assert_awaited_once_with(cb.message, SessionKey(chat_id=1), answer, thread_id=None)
        orch.handle_message_streaming.assert_not_called()

    async def test_unknown_indirect_callback_fails_closed_without_provider_prompt(self) -> None:
        from ductor_bot.messenger.telegram.callback_data import INDIRECT_CALLBACK_PREFIX

        tg_bot, bot_instance = _make_tg_bot()
        orch = _make_orchestrator()
        tg_bot._orchestrator = orch

        cb = _make_callback_query(data=f"{INDIRECT_CALLBACK_PREFIX}missing")
        await tg_bot._on_callback_query(cb)

        orch.handle_message_streaming.assert_not_called()
        bot_instance.edit_message_text.assert_called_once()
        assert "Button expired" in bot_instance.edit_message_text.call_args.kwargs["text"]

    async def test_unknown_quick_callback_fails_closed_without_provider_prompt(self) -> None:
        tg_bot, bot_instance = _make_tg_bot()
        orch = _make_orchestrator()
        tg_bot._orchestrator = orch

        cb = _make_callback_query(data="qk:unknown")
        await tg_bot._on_callback_query(cb)

        orch.handle_message_streaming.assert_not_called()
        bot_instance.edit_message_text.assert_called_once()
        assert "Button expired" in bot_instance.edit_message_text.call_args.kwargs["text"]

    async def test_unknown_welcome_callback_fails_closed_without_provider_prompt(self) -> None:
        tg_bot, bot_instance = _make_tg_bot()
        orch = _make_orchestrator()
        tg_bot._orchestrator = orch

        cb = _make_callback_query(data="w:unknown")
        await tg_bot._on_callback_query(cb)

        orch.handle_message_streaming.assert_not_called()
        bot_instance.edit_message_text.assert_called_once()
        assert "Button expired" in bot_instance.edit_message_text.call_args.kwargs["text"]

    async def test_callback_ignores_empty_data(self) -> None:
        tg_bot, _ = _make_tg_bot()
        orch = _make_orchestrator()
        tg_bot._orchestrator = orch

        cb = _make_callback_query(data="")
        cb.data = ""
        await tg_bot._on_callback_query(cb)
        cb.answer.assert_called_once()
        orch.handle_message_streaming.assert_not_called()

    async def test_callback_ignores_no_message(self) -> None:
        tg_bot, _ = _make_tg_bot()
        orch = _make_orchestrator()
        tg_bot._orchestrator = orch

        cb = _make_callback_query()
        cb.message = None
        await tg_bot._on_callback_query(cb)
        cb.answer.assert_called_once()
        orch.handle_message_streaming.assert_not_called()

    async def test_pending_user_input_ignores_mobile_control_label(self) -> None:
        registry = get_pending_user_input_registry()
        registry.clear()
        tg_bot, bot_instance = _make_tg_bot()
        orch = _make_orchestrator(handle_message_text="Control Panel")
        tg_bot._orchestrator = orch
        key = SessionKey(chat_id=1)
        pending = registry.register(
            key,
            request_id=52,
            thread_id="th-input",
            turn_id="turn-input",
            item_id="item-input",
            questions=(UserInputQuestion(id="q1", header="Plan", question="Approve?"),),
        )
        msg = _make_message(text="Control Panel")

        await tg_bot._on_message(msg)

        assert pending.done is False
        assert registry.has_pending_key(key) is True
        orch.handle_message.assert_awaited_once_with(key, "/control")
        assert "Answer sent to Codex" not in bot_instance.send_message.call_args.kwargs["text"]
        registry.clear()

    async def test_pending_user_input_ignores_slash_command_text(self) -> None:
        registry = get_pending_user_input_registry()
        registry.clear()
        tg_bot, bot_instance = _make_tg_bot()
        orch = _make_orchestrator()
        tg_bot._orchestrator = orch
        key = SessionKey(chat_id=1)
        pending = registry.register(
            key,
            request_id=53,
            thread_id="th-input",
            turn_id="turn-input",
            item_id="item-input",
            questions=(UserInputQuestion(id="q1", header="Plan", question="Approve?"),),
        )
        msg = _make_message(text="/stop")

        handled = await tg_bot._answer_pending_user_input_text(msg, key, "/stop")

        assert handled is False
        assert pending.done is False
        assert registry.has_pending_key(key) is True
        bot_instance.send_message.assert_not_called()
        registry.clear()

    async def test_plan_mode_draft_does_not_execute_before_approval(self) -> None:
        tg_bot, bot_instance = _make_tg_bot()
        orch = _make_orchestrator()
        session = MagicMock(scope_id="scope-a", repo_path="C:/repo-a", repo_id="repo-a", session_id="thread-a")
        orch._sessions.get_active = AsyncMock(return_value=session)
        tg_bot._orchestrator = orch
        msg = _make_message(text="/plan Refactor safely", topic_thread_id=22)

        with patch.object(tg_bot, "_handle_streaming", new_callable=AsyncMock) as mock_stream:
            await tg_bot._on_message(msg)

        mock_stream.assert_not_awaited()
        bot_instance.send_message.assert_awaited_once()
        assert "Plan draft ready" in bot_instance.send_message.call_args.kwargs["text"]
        assert SessionKey(chat_id=1, topic_id=22).lock_key in tg_bot._plan_mode_pending

    async def test_plan_mode_approval_executes_matching_scope(self) -> None:
        tg_bot, _bot_instance = _make_tg_bot()
        orch = _make_orchestrator()
        session = MagicMock(scope_id="scope-a", repo_path="C:/repo-a", repo_id="repo-a", session_id="thread-a")
        orch._sessions.get_active = AsyncMock(return_value=session)
        tg_bot._orchestrator = orch
        key = SessionKey(chat_id=1, topic_id=22)
        msg = _make_message(text="/plan Refactor safely", topic_thread_id=22)
        await tg_bot._on_message(msg)
        draft = tg_bot._plan_mode_pending[key.lock_key]

        with patch.object(tg_bot, "_handle_streaming", new_callable=AsyncMock) as mock_stream:
            await tg_bot._route_special_callback(
                key,
                _make_message(topic_thread_id=22),
                f"pln:approve:{draft.token}",
                thread_id=22,
            )

        mock_stream.assert_awaited_once()
        await_args = mock_stream.await_args
        assert await_args is not None
        assert await_args.args[1] == key
        assert await_args.args[2] == "/plan Refactor safely"
        assert key.lock_key not in tg_bot._plan_mode_pending

    async def test_plan_mode_reject_clears_draft_without_execution(self) -> None:
        tg_bot, bot_instance = _make_tg_bot()
        orch = _make_orchestrator()
        session = MagicMock(scope_id="scope-a", repo_path="C:/repo-a", repo_id="repo-a", session_id="thread-a")
        orch._sessions.get_active = AsyncMock(return_value=session)
        tg_bot._orchestrator = orch
        key = SessionKey(chat_id=1, topic_id=22)
        await tg_bot._on_message(_make_message(text="/plan Refactor safely", topic_thread_id=22))
        draft = tg_bot._plan_mode_pending[key.lock_key]

        with patch.object(tg_bot, "_handle_streaming", new_callable=AsyncMock) as mock_stream:
            await tg_bot._route_special_callback(
                key,
                _make_message(topic_thread_id=22),
                f"pln:reject:{draft.token}",
                thread_id=22,
            )

        mock_stream.assert_not_awaited()
        assert "Plan cancelled" in bot_instance.edit_message_text.call_args.kwargs["text"]
        assert key.lock_key not in tg_bot._plan_mode_pending

    async def test_plan_mode_stale_approval_does_not_execute(self) -> None:
        tg_bot, bot_instance = _make_tg_bot()
        orch = _make_orchestrator()
        session_a = MagicMock(scope_id="scope-a", repo_path="C:/repo-a", repo_id="repo-a", session_id="thread-a")
        session_b = MagicMock(scope_id="scope-b", repo_path="C:/repo-b", repo_id="repo-b", session_id="thread-b")
        orch._sessions.get_active = AsyncMock(return_value=session_a)
        tg_bot._orchestrator = orch
        key = SessionKey(chat_id=1, topic_id=22)
        await tg_bot._on_message(_make_message(text="/plan Refactor safely", topic_thread_id=22))
        draft = tg_bot._plan_mode_pending[key.lock_key]
        orch._sessions.get_active = AsyncMock(return_value=session_b)

        with patch.object(tg_bot, "_handle_streaming", new_callable=AsyncMock) as mock_stream:
            await tg_bot._route_special_callback(
                key,
                _make_message(topic_thread_id=22),
                f"pln:approve:{draft.token}",
                thread_id=22,
            )

        mock_stream.assert_not_awaited()
        assert "Plan approval expired" in bot_instance.edit_message_text.call_args.kwargs["text"]
        assert key.lock_key not in tg_bot._plan_mode_pending

    async def test_plan_mode_cross_scope_approval_does_not_execute(self) -> None:
        tg_bot, bot_instance = _make_tg_bot()
        orch = _make_orchestrator()
        session = MagicMock(scope_id="scope-a", repo_path="C:/repo-a", repo_id="repo-a", session_id="thread-a")
        orch._sessions.get_active = AsyncMock(return_value=session)
        tg_bot._orchestrator = orch
        key_a = SessionKey(chat_id=1, topic_id=22)
        key_b = SessionKey(chat_id=1, topic_id=33)
        await tg_bot._on_message(_make_message(text="/plan Refactor safely", topic_thread_id=22))
        draft = tg_bot._plan_mode_pending[key_a.lock_key]

        with patch.object(tg_bot, "_handle_streaming", new_callable=AsyncMock) as mock_stream:
            await tg_bot._route_special_callback(
                key_b,
                _make_message(topic_thread_id=33),
                f"pln:approve:{draft.token}",
                thread_id=33,
            )

        mock_stream.assert_not_awaited()
        assert "Plan approval expired" in bot_instance.edit_message_text.call_args.kwargs["text"]

    async def test_model_selector_callback_edits_message(self) -> None:
        tg_bot, bot_instance = _make_tg_bot()
        orch = _make_orchestrator()
        tg_bot._orchestrator = orch

        from ductor_bot.orchestrator.selectors.models import (
            Button,
            ButtonGrid,
            SelectorResponse,
        )

        resp = SelectorResponse(
            text="Select Claude model:",
            buttons=ButtonGrid(rows=[[Button(text="OPUS", callback_data="ms:m:opus")]]),
        )
        with patch(
            "ductor_bot.orchestrator.selectors.model_selector.handle_model_callback",
            new_callable=AsyncMock,
            return_value=resp,
        ):
            cb = _make_callback_query(data="ms:p:claude", message_id=55)
            await tg_bot._on_callback_query(cb)

        bot_instance.edit_message_text.assert_called_once()
        orch.handle_message_streaming.assert_not_called()

    async def test_cron_selector_callback_edits_message(self) -> None:
        tg_bot, bot_instance = _make_tg_bot()
        orch = _make_orchestrator()
        tg_bot._orchestrator = orch

        from ductor_bot.orchestrator.selectors.models import (
            Button,
            ButtonGrid,
            SelectorResponse,
        )

        resp = SelectorResponse(
            text="Scheduled Tasks",
            buttons=ButtonGrid(rows=[[Button(text="Refresh", callback_data="crn:r:0")]]),
        )
        with patch(
            "ductor_bot.orchestrator.selectors.cron_selector.handle_cron_callback",
            new_callable=AsyncMock,
            return_value=resp,
        ):
            cb = _make_callback_query(data="crn:r:0", message_id=56)
            await tg_bot._on_callback_query(cb)

        bot_instance.edit_message_text.assert_called_once()
        orch.handle_message_streaming.assert_not_called()

    async def test_repo_selector_selection_refreshes_reply_keyboard(self) -> None:
        tg_bot, bot_instance = _make_tg_bot()
        orch = _make_orchestrator()
        session = MagicMock(repo_name="ductor", repo_path="C:/temp/ductor", attached_label=None)
        orch._sessions.get_active = AsyncMock(return_value=session)
        orch.is_chat_busy.return_value = False
        tg_bot._orchestrator = orch

        from ductor_bot.orchestrator.selectors.models import SelectorResponse

        with (
            patch(
                "ductor_bot.orchestrator.selectors.repo_selector.handle_repo_callback",
                new_callable=AsyncMock,
                return_value=SelectorResponse(text="Repository switched"),
            ),
            patch(
                "ductor_bot.messenger.telegram.app.edit_selector_response",
                new_callable=AsyncMock,
            ),
            patch(
                "ductor_bot.messenger.telegram.sender.discover_external_sessions",
                new_callable=AsyncMock,
                return_value=[],
            ),
            patch(
                "ductor_bot.messenger.telegram.sender.get_git_branch",
                new=AsyncMock(return_value="main"),
            ),
        ):
            from ductor_bot.session.key import SessionKey

            await tg_bot._handle_repo_selector(
                SessionKey(chat_id=1),
                message_id=56,
                data="rsc:s:ductor",
            )

        bot_instance.send_message.assert_awaited_once()
        assert "Tip:" in bot_instance.send_message.call_args.kwargs["text"]
        assert "Attach Session" in bot_instance.send_message.call_args.kwargs["text"]
        markup = bot_instance.send_message.call_args.kwargs["reply_markup"]
        assert markup.keyboard[0][0].text == "Control Panel"

    async def test_repo_selector_selection_reports_busy_when_chat_lock_held(self) -> None:
        tg_bot, bot_instance = _make_tg_bot()
        orch = _make_orchestrator()
        tg_bot._orchestrator = orch

        from ductor_bot.session.key import SessionKey

        key = SessionKey(chat_id=1)
        lock = tg_bot.sequential.get_lock(key.lock_key)

        with (
            patch(
                "ductor_bot.orchestrator.selectors.repo_selector.handle_repo_callback",
                new_callable=AsyncMock,
            ) as mock_callback,
            patch(
                "ductor_bot.messenger.telegram.sender.discover_external_sessions",
                new_callable=AsyncMock,
                return_value=[],
            ),
        ):
            async with lock:
                await tg_bot._handle_repo_selector(
                    key,
                    message_id=56,
                    data="rsc:s:ductor",
                )

        mock_callback.assert_not_awaited()
        bot_instance.send_message.assert_awaited_once()
        assert "Chat busy" in bot_instance.send_message.call_args.kwargs["text"]

    async def test_repo_selector_selection_reports_busy_when_orchestrator_busy(self) -> None:
        tg_bot, bot_instance = _make_tg_bot()
        orch = _make_orchestrator()
        orch.is_chat_busy.return_value = True
        tg_bot._orchestrator = orch

        from ductor_bot.session.key import SessionKey

        with patch(
            "ductor_bot.orchestrator.selectors.repo_selector.handle_repo_callback",
            new_callable=AsyncMock,
        ) as mock_callback:
            await tg_bot._handle_repo_selector(
                SessionKey(chat_id=1),
                message_id=56,
                data="rsc:s:ductor",
            )

        mock_callback.assert_not_awaited()
        bot_instance.send_message.assert_awaited_once()
        assert "Chat busy" in bot_instance.send_message.call_args.kwargs["text"]

    async def test_repo_selector_blocks_when_prompt_queued_for_key(self) -> None:
        tg_bot, _bot_instance = _make_tg_bot()
        orch = _make_orchestrator()
        from ductor_bot.config import RepoConfig

        orch._config.repos = [RepoConfig(name="next", path="C:/repo-next")]
        session = MagicMock(
            repo_name="current",
            repo_path="C:/repo-current",
            scope_id="scope-current",
            auto_continue_enabled=False,
        )
        orch._sessions.get_active = AsyncMock(return_value=session)
        orch.is_chat_busy.return_value = False
        orch.task_hub = None
        orch.inflight_tracker.has_scope.return_value = False
        tg_bot.sequential.has_pending_for_key = MagicMock(return_value=True)
        tg_bot._orchestrator = orch

        from ductor_bot.session.key import SessionKey

        key = SessionKey(chat_id=1)
        with (
            patch(
                "ductor_bot.orchestrator.selectors.repo_selector.handle_repo_callback",
                new_callable=AsyncMock,
            ) as mock_callback,
            patch(
                "ductor_bot.messenger.telegram.app.edit_selector_response",
                new_callable=AsyncMock,
            ) as mock_edit,
        ):
            await tg_bot._handle_repo_selector(key, message_id=56, data="rsc:s:next")

        mock_callback.assert_not_awaited()
        mock_edit.assert_awaited_once()
        response = mock_edit.call_args.args[3]
        assert "Repository switch blocked" in response.text
        assert "queued prompt" in response.text
        assert "new session/topic" in response.text

    async def test_repo_selector_guard_runs_before_dirty_confirmation(self) -> None:
        tg_bot, _bot_instance = _make_tg_bot()
        orch = _make_orchestrator()
        from ductor_bot.config import RepoConfig

        orch._config.repos = [RepoConfig(name="next", path="C:/repo-next")]
        session = MagicMock(
            repo_name="current",
            repo_path="C:/repo-current",
            scope_id="scope-current",
            auto_continue_enabled=True,
        )
        orch._sessions.get_active = AsyncMock(return_value=session)
        orch.is_chat_busy.return_value = False
        orch.task_hub = None
        orch.inflight_tracker.has_scope.return_value = False
        tg_bot.sequential.has_pending_for_key = MagicMock(return_value=False)
        tg_bot._orchestrator = orch

        from ductor_bot.orchestrator.selectors.git_changes import ChangedFile, ChangedFiles
        from ductor_bot.session.key import SessionKey

        key = SessionKey(chat_id=1)
        with (
            patch(
                "ductor_bot.messenger.telegram.app.get_changed_files",
                return_value=ChangedFiles(
                    is_git_repo=True,
                    files=[
                        ChangedFile(status="M", path="a.py"),
                        ChangedFile(status="M", path="b.py"),
                        ChangedFile(status="M", path="c.py"),
                    ],
                ),
            ),
            patch(
                "ductor_bot.messenger.telegram.app.edit_selector_response",
                new_callable=AsyncMock,
            ) as mock_edit,
        ):
            await tg_bot._handle_repo_selector(key, message_id=56, data="rsc:s:next")

        response = mock_edit.call_args.args[3]
        assert "Repository switch blocked" in response.text
        assert "Switch repository?" not in response.text

    async def test_repo_selector_block_response_has_safe_choices_and_no_callback_mutation(
        self,
    ) -> None:
        tg_bot, _bot_instance = _make_tg_bot()
        orch = _make_orchestrator()
        from ductor_bot.config import RepoConfig

        orch._config.repos = [RepoConfig(name="next", path="C:/repo-next")]
        session = MagicMock(
            repo_name="current",
            repo_path="C:/repo-current",
            scope_id="scope-current",
            auto_continue_enabled=True,
        )
        orch._sessions.get_active = AsyncMock(return_value=session)
        orch.is_chat_busy.return_value = False
        orch.task_hub = None
        orch.inflight_tracker.has_scope.return_value = False
        tg_bot.sequential.has_pending_for_key = MagicMock(return_value=False)
        tg_bot._orchestrator = orch

        from ductor_bot.session.key import SessionKey

        with patch(
            "ductor_bot.messenger.telegram.app.edit_selector_response",
            new_callable=AsyncMock,
        ) as mock_edit:
            await tg_bot._handle_repo_selector(
                SessionKey(chat_id=1),
                message_id=56,
                data="rsc:s:next",
            )

        response = mock_edit.call_args.args[3]
        assert "new session/topic" in response.text
        assert "stop current scope" in response.text.lower()
        assert "cancel" in response.text.lower()
        assert response.buttons is not None
        labels = [button.text for row in response.buttons.rows for button in row]
        assert "New session/topic" in labels
        callback_data = [button.callback_data for row in response.buttons.rows for button in row]
        assert all("stop" not in data and "confirm_s" not in data for data in callback_data)

    async def test_session_selector_end_clears_named_attachment_and_refreshes_keyboard(self) -> None:
        tg_bot, bot_instance = _make_tg_bot()
        orch = _make_orchestrator()
        session = MagicMock(
            repo_name="ductor",
            repo_path="C:/temp/ductor",
            model="gpt-5.5",
            attached_label="ns:focus",
            session_id="019dc100-fabd-7cf1-bacb-d9ea2d18a943",
        )
        orch._sessions.get_active = AsyncMock(return_value=session)
        orch._sessions.clear_attachment = AsyncMock()
        orch.is_chat_busy.return_value = False
        tg_bot._orchestrator = orch

        from ductor_bot.orchestrator.selectors.models import SelectorResponse
        from ductor_bot.session.key import SessionKey

        key = SessionKey(chat_id=1, topic_id=22)
        with (
            patch(
                "ductor_bot.orchestrator.selectors.session_selector.handle_session_callback",
                new_callable=AsyncMock,
                return_value=SelectorResponse(text="Ended"),
            ) as mock_callback,
            patch(
                "ductor_bot.messenger.telegram.app.edit_selector_response",
                new_callable=AsyncMock,
            ),
            patch(
                "ductor_bot.messenger.telegram.sender.discover_external_sessions",
                new_callable=AsyncMock,
                return_value=[],
            ),
        ):
            await tg_bot._handle_session_selector(
                key,
                message_id=58,
                data="nsc:end:focus",
                thread_id=22,
            )

        mock_callback.assert_awaited_once_with(orch, 1, "nsc:end:focus")
        orch._sessions.clear_attachment.assert_awaited_once_with(key)
        bot_instance.send_message.assert_awaited_once()
        assert bot_instance.send_message.call_args.kwargs["message_thread_id"] == 22

    async def test_session_selector_end_reports_busy_when_topic_lock_held(self) -> None:
        tg_bot, bot_instance = _make_tg_bot()
        orch = _make_orchestrator()
        tg_bot._orchestrator = orch

        from ductor_bot.session.key import SessionKey

        key = SessionKey(chat_id=1, topic_id=22)
        lock = tg_bot.sequential.get_lock(key.lock_key)
        with patch(
            "ductor_bot.orchestrator.selectors.session_selector.handle_session_callback",
            new_callable=AsyncMock,
        ) as mock_callback:
            async with lock:
                await tg_bot._handle_session_selector(
                    key,
                    message_id=58,
                    data="nsc:end:focus",
                    thread_id=22,
                )

        mock_callback.assert_not_awaited()
        bot_instance.send_message.assert_awaited_once()
        assert "Chat busy" in bot_instance.send_message.call_args.kwargs["text"]

    async def test_task_cancel_refreshes_reply_keyboard(self) -> None:
        tg_bot, bot_instance = _make_tg_bot()
        orch = _make_orchestrator()
        orch.task_hub = MagicMock()
        orch.is_chat_busy.return_value = False
        tg_bot._orchestrator = orch

        from ductor_bot.orchestrator.selectors.models import SelectorResponse
        from ductor_bot.session.key import SessionKey

        key = SessionKey(chat_id=1, topic_id=22)
        with (
            patch(
                "ductor_bot.orchestrator.selectors.task_selector.handle_task_callback",
                new_callable=AsyncMock,
                return_value=SelectorResponse(text="Cancelled"),
            ) as mock_callback,
            patch(
                "ductor_bot.messenger.telegram.app.edit_selector_response",
                new_callable=AsyncMock,
            ),
            patch(
                "ductor_bot.messenger.telegram.sender.discover_external_sessions",
                new_callable=AsyncMock,
                return_value=[],
            ),
        ):
            await tg_bot._handle_task_selector(
                key,
                message_id=59,
                data="tsc:cancel:task-1",
                thread_id=22,
            )

        mock_callback.assert_awaited_once_with(orch.task_hub, 1, "tsc:cancel:task-1")
        bot_instance.send_message.assert_awaited_once()
        assert bot_instance.send_message.call_args.kwargs["message_thread_id"] == 22

    async def test_task_cancel_reports_busy_when_topic_lock_held(self) -> None:
        tg_bot, bot_instance = _make_tg_bot()
        orch = _make_orchestrator()
        orch.task_hub = MagicMock()
        tg_bot._orchestrator = orch

        from ductor_bot.session.key import SessionKey

        key = SessionKey(chat_id=1, topic_id=22)
        lock = tg_bot.sequential.get_lock(key.lock_key)
        with patch(
            "ductor_bot.orchestrator.selectors.task_selector.handle_task_callback",
            new_callable=AsyncMock,
        ) as mock_callback:
            async with lock:
                await tg_bot._handle_task_selector(
                    key,
                    message_id=59,
                    data="tsc:cancel:task-1",
                    thread_id=22,
                )

        mock_callback.assert_not_awaited()
        bot_instance.send_message.assert_awaited_once()
        assert "Chat busy" in bot_instance.send_message.call_args.kwargs["text"]

    async def test_task_setup_callback_prompts_for_form(self) -> None:
        tg_bot, _ = _make_tg_bot()
        orch = _make_orchestrator()
        orch.is_chat_busy.return_value = False
        tg_bot._orchestrator = orch

        from ductor_bot.session.key import SessionKey

        key = SessionKey(chat_id=1, topic_id=22)
        with (
            patch.object(
                tg_bot,
                "_keyboard_panel_text",
                new_callable=AsyncMock,
                return_value="panel",
            ) as mock_panel,
            patch.object(tg_bot, "_push_contextual_reply_keyboard", new_callable=AsyncMock),
            patch(
                "ductor_bot.messenger.telegram.app.edit_selector_response",
                new_callable=AsyncMock,
            ) as mock_edit,
        ):
            await tg_bot._handle_task_setup_callback(
                key,
                message_id=59,
                data="tnew:cron",
                thread_id=22,
            )

        wizard = tg_bot._task_setup_pending[key.lock_key]
        assert wizard.kind == "cron"
        assert wizard.step_index == 0
        assert "Passo 1 di 3" in mock_panel.call_args.kwargs["body"]
        assert "Nome" in mock_panel.call_args.kwargs["body"]
        resp = mock_edit.call_args.args[3]
        callbacks = [button.callback_data for row in resp.buttons.rows for button in row]
        assert callbacks == ["tnew:cancel", "qk:cmd:tasks", "qk:cmd:automation"]

    async def test_auto_continue_callback_toggles_session_setting(self) -> None:
        tg_bot, _ = _make_tg_bot()
        orch = _make_orchestrator()
        orch.is_chat_busy.return_value = False
        orch._sessions.set_auto_continue = AsyncMock()
        tg_bot._orchestrator = orch

        from ductor_bot.session.key import SessionKey

        key = SessionKey(chat_id=1, topic_id=22)
        with patch(
            "ductor_bot.messenger.telegram.app.edit_selector_response",
            new_callable=AsyncMock,
        ) as mock_edit:
            await tg_bot._handle_auto_continue_callback(
                key,
                message_id=59,
                data="acn:on",
                thread_id=22,
            )

        orch._sessions.set_auto_continue.assert_awaited_once_with(key, True)
        resp = mock_edit.call_args.args[3]
        assert "Auto continua attiva" in resp.text
        assert "Auto continua: `attiva`" in resp.text
        callbacks = [button.callback_data for row in resp.buttons.rows for button in row]
        assert callbacks[0] == "acn:off"

    async def test_auto_continue_on_callback_starts_prompt_immediately_when_idle(self) -> None:
        tg_bot, _ = _make_tg_bot()
        orch = _make_orchestrator()
        orch.is_chat_busy.return_value = False
        orch._sessions.set_auto_continue = AsyncMock()
        tg_bot._orchestrator = orch

        from ductor_bot.session.key import SessionKey

        key = SessionKey(chat_id=1, topic_id=22)
        msg = _make_message(topic_thread_id=22)
        with (
            patch(
                "ductor_bot.messenger.telegram.app.edit_selector_response",
                new_callable=AsyncMock,
            ),
            patch.object(tg_bot, "_handle_streaming", new_callable=AsyncMock) as mock_stream,
        ):
            await tg_bot._route_special_callback(key, msg, "acn:on", thread_id=22)

        orch._sessions.set_auto_continue.assert_awaited_once_with(key, True)
        mock_stream.assert_awaited_once()
        call = mock_stream.await_args
        assert call is not None
        assert call.args[0] is msg
        assert call.args[1] == key
        assert "Continue the current task" in call.args[2]
        assert call.kwargs["thread_id"] == 22

    async def test_task_setup_callback_reports_busy_without_pending_state(self) -> None:
        tg_bot, _ = _make_tg_bot()
        orch = _make_orchestrator()
        orch.is_chat_busy.return_value = True
        tg_bot._orchestrator = orch

        from ductor_bot.session.key import SessionKey

        key = SessionKey(chat_id=1, topic_id=22)
        with (
            patch.object(
                tg_bot,
                "_send_busy_state_change_callback",
                new_callable=AsyncMock,
            ) as mock_busy,
            patch(
                "ductor_bot.messenger.telegram.app.edit_selector_response",
                new_callable=AsyncMock,
            ) as mock_edit,
        ):
            await tg_bot._handle_task_setup_callback(
                key,
                message_id=59,
                data="tnew:task",
                thread_id=22,
            )

        assert key.lock_key not in tg_bot._task_setup_pending
        mock_busy.assert_awaited_once_with(key, thread_id=22)
        mock_edit.assert_not_awaited()

    async def test_quick_command_clears_pending_task_setup_before_navigation(self) -> None:
        tg_bot, _bot_instance = _make_tg_bot()
        orch = _make_orchestrator(handle_message_text="Control Panel")
        tg_bot._orchestrator = orch

        from ductor_bot.session.key import SessionKey

        key = SessionKey(chat_id=1)
        from ductor_bot.messenger.telegram.task_setup import TaskSetupWizard

        tg_bot._task_setup_pending[key.lock_key] = TaskSetupWizard(kind="webhook_wake")
        msg = _make_message(text="Control Panel")

        handled = await tg_bot._on_quick_command(1, msg)

        assert handled is True
        assert key.lock_key not in tg_bot._task_setup_pending
        orch.handle_message.assert_awaited_once_with(key, "/control")

    async def test_quick_callback_clears_pending_task_setup_before_navigation(self) -> None:
        tg_bot, _bot_instance = _make_tg_bot()
        orch = _make_orchestrator(handle_message_text="Task Center")
        tg_bot._orchestrator = orch

        from ductor_bot.session.key import SessionKey

        key = SessionKey(chat_id=1)
        from ductor_bot.messenger.telegram.task_setup import TaskSetupWizard

        tg_bot._task_setup_pending[key.lock_key] = TaskSetupWizard(kind="webhook_wake")
        await tg_bot._handle_keyboard_quick_callback(key, message_id=59, data="qk:cmd:tasks")

        assert key.lock_key not in tg_bot._task_setup_pending
        orch.handle_message.assert_awaited_once_with(key, "/tasks")

    async def test_pending_task_setup_message_creates_task_without_provider_prompt(self) -> None:
        tg_bot, _ = _make_tg_bot()
        orch = _make_orchestrator()
        tg_bot._orchestrator = orch

        from ductor_bot.session.key import SessionKey

        key = SessionKey(chat_id=1, topic_id=22)
        from ductor_bot.messenger.telegram.task_setup import TaskSetupWizard

        tg_bot._task_setup_pending[key.lock_key] = TaskSetupWizard(
            kind="task",
            step_index=1,
            fields={"name": "Audit wizard"},
        )
        msg = _make_message(message_id=77, text="Check the flow", topic_thread_id=22)
        with (
            patch(
                "ductor_bot.messenger.telegram.app.create_from_setup",
                return_value="created task",
            ) as mock_create,
            patch("ductor_bot.messenger.telegram.app.send_rich", new_callable=AsyncMock) as mock_send,
            patch.object(tg_bot, "_reply_keyboard_for_key", new_callable=AsyncMock, return_value=None),
        ):
            await tg_bot._on_message(msg)

        assert key.lock_key not in tg_bot._task_setup_pending
        orch.handle_message_streaming.assert_not_called()
        parsed = mock_create.call_args.args[3]
        assert parsed.name == "Audit wizard"
        assert parsed.prompt == "Check the flow"
        assert mock_create.call_args.kwargs == {"message_id": 77, "parent_agent": "main"}
        opts = mock_send.call_args.args[3]
        assert mock_send.call_args.args[2] == "created task"
        assert opts.thread_id == 22
        assert opts.reply_markup is not None

    async def test_pending_loop_setup_message_creates_loop_without_provider_prompt(self) -> None:
        tg_bot, _ = _make_tg_bot()
        orch = _make_orchestrator()
        tg_bot._orchestrator = orch

        from ductor_bot.session.key import SessionKey

        key = SessionKey(chat_id=1, topic_id=22)
        from ductor_bot.messenger.telegram.task_setup import TaskSetupWizard

        tg_bot._task_setup_pending[key.lock_key] = TaskSetupWizard(
            kind="loop",
            step_index=2,
            fields={"name": "Ops loop", "interval": "15"},
        )
        msg = _make_message(message_id=78, text="Check active work", topic_thread_id=22)
        with (
            patch(
                "ductor_bot.messenger.telegram.app.create_from_setup",
                return_value="created loop",
            ) as mock_create,
            patch("ductor_bot.messenger.telegram.app.send_rich", new_callable=AsyncMock) as mock_send,
            patch.object(tg_bot, "_reply_keyboard_for_key", new_callable=AsyncMock, return_value=None),
            patch.object(tg_bot, "_start_loop_after_setup", new_callable=AsyncMock) as mock_start_loop,
        ):
            await tg_bot._on_message(msg)

        assert key.lock_key not in tg_bot._task_setup_pending
        orch.handle_message_streaming.assert_not_called()
        assert mock_create.call_args.args[2] == "loop"
        parsed = mock_create.call_args.args[3]
        assert parsed.name == "Ops loop"
        assert parsed.interval_minutes == 15
        assert parsed.prompt == "Check active work"
        assert mock_send.call_args.args[2] == "created loop"
        mock_start_loop.assert_awaited_once_with(key, parsed)

    async def test_start_loop_after_setup_starts_observer_and_schedules_first_run(self) -> None:
        tg_bot, _ = _make_tg_bot()
        orch = _make_orchestrator()
        heartbeat = MagicMock(running=False)
        heartbeat.start = AsyncMock()
        orch._observers.heartbeat = heartbeat
        orch.config.heartbeat.enabled = True
        tg_bot._orchestrator = orch

        from ductor_bot.messenger.telegram.task_setup import ParsedTaskSetup
        from ductor_bot.session.key import SessionKey

        def _fake_create_task(coro: object) -> MagicMock:
            close = getattr(coro, "close", None)
            if callable(close):
                close()
            task = MagicMock()
            task.add_done_callback = MagicMock()
            return task

        with patch("asyncio.create_task", side_effect=_fake_create_task) as mock_create_task:
            await tg_bot._start_loop_after_setup(
                SessionKey(chat_id=1),
                ParsedTaskSetup(name="Ops", prompt="Check", interval_minutes=15),
            )

        heartbeat.start.assert_awaited_once()
        mock_create_task.assert_called_once()

    async def test_loop_first_run_ignores_cooldown_and_sends_alert(self) -> None:
        tg_bot, _ = _make_tg_bot()
        orch = _make_orchestrator()
        orch.handle_heartbeat = AsyncMock(return_value="Loop result")
        orch.is_chat_busy.return_value = False
        tg_bot._orchestrator = orch

        from ductor_bot.messenger.telegram.task_setup import ParsedTaskSetup
        from ductor_bot.session.key import SessionKey

        with (
            patch("asyncio.sleep", new_callable=AsyncMock),
            patch("ductor_bot.messenger.telegram.app.send_rich", new_callable=AsyncMock) as mock_send,
            patch.object(tg_bot, "_reply_keyboard_for_key", new_callable=AsyncMock, return_value=None),
        ):
            await tg_bot._run_loop_once_after_setup(
                SessionKey(chat_id=1),
                ParsedTaskSetup(name="Ops", prompt="Check", interval_minutes=15, ack_token="OK"),
            )

        orch.handle_heartbeat.assert_awaited_once()
        call = orch.handle_heartbeat.await_args
        assert call.args[0] == SessionKey(chat_id=1)
        assert "## DUCTOR AUTO-REPLY LOOP" in call.kwargs["prompt"]
        assert "Check" in call.kwargs["prompt"]
        assert call.kwargs["ack_token"] == "OK"
        assert call.kwargs["ignore_cooldown"] is True
        assert mock_send.call_args.args[2] == "Loop result"

    async def test_pending_task_setup_invalid_text_stays_pending_without_provider_prompt(self) -> None:
        tg_bot, _ = _make_tg_bot()
        orch = _make_orchestrator()
        tg_bot._orchestrator = orch

        from ductor_bot.session.key import SessionKey

        key = SessionKey(chat_id=1)
        from ductor_bot.messenger.telegram.task_setup import TaskSetupWizard

        tg_bot._task_setup_pending[key.lock_key] = TaskSetupWizard(
            kind="loop",
            step_index=1,
            fields={"name": "Ops loop"},
        )
        msg = _make_message(message_id=78, text="soon")
        with (
            patch("ductor_bot.messenger.telegram.app.send_rich", new_callable=AsyncMock) as mock_send,
            patch.object(tg_bot, "_reply_keyboard_for_key", new_callable=AsyncMock, return_value=None),
        ):
            await tg_bot._on_message(msg)

        assert tg_bot._task_setup_pending[key.lock_key].kind == "loop"
        assert tg_bot._task_setup_pending[key.lock_key].step_index == 1
        orch.handle_message_streaming.assert_not_called()
        sent_text = mock_send.call_args.args[2]
        assert "Serve una risposta diversa" in sent_text
        assert "Intervallo" in sent_text

    async def test_pending_task_setup_message_advances_wizard_without_provider_prompt(self) -> None:
        tg_bot, _ = _make_tg_bot()
        orch = _make_orchestrator()
        tg_bot._orchestrator = orch

        from ductor_bot.messenger.telegram.task_setup import TaskSetupWizard
        from ductor_bot.session.key import SessionKey

        key = SessionKey(chat_id=1)
        tg_bot._task_setup_pending[key.lock_key] = TaskSetupWizard(kind="cron")
        msg = _make_message(message_id=80, text="Morning report")
        with (
            patch("ductor_bot.messenger.telegram.app.create_from_setup") as mock_create,
            patch("ductor_bot.messenger.telegram.app.send_rich", new_callable=AsyncMock) as mock_send,
            patch.object(tg_bot, "_reply_keyboard_for_key", new_callable=AsyncMock, return_value=None),
        ):
            await tg_bot._on_message(msg)

        assert tg_bot._task_setup_pending[key.lock_key].step_index == 1
        assert tg_bot._task_setup_pending[key.lock_key].fields["name"] == "Morning report"
        orch.handle_message_streaming.assert_not_called()
        mock_create.assert_not_called()
        assert "Passo 2 di 3" in mock_send.call_args.args[2]

    async def test_pending_task_setup_one_message_creates_without_provider_prompt(self) -> None:
        tg_bot, _ = _make_tg_bot()
        orch = _make_orchestrator()
        tg_bot._orchestrator = orch

        from ductor_bot.messenger.telegram.task_setup import TaskSetupWizard
        from ductor_bot.session.key import SessionKey

        key = SessionKey(chat_id=1)
        tg_bot._task_setup_pending[key.lock_key] = TaskSetupWizard(kind="cron")
        msg = _make_message(
            message_id=81,
            text="Name: Morning report\nSchedule: 0 9 * * 1-5\nPrompt: Generate summary",
        )
        with (
            patch(
                "ductor_bot.messenger.telegram.app.create_from_setup",
                return_value="Programmazione creata",
            ) as mock_create,
            patch("ductor_bot.messenger.telegram.app.send_rich", new_callable=AsyncMock) as mock_send,
            patch.object(tg_bot, "_reply_keyboard_for_key", new_callable=AsyncMock, return_value=None),
        ):
            await tg_bot._on_message(msg)

        assert key.lock_key not in tg_bot._task_setup_pending
        orch.handle_message_streaming.assert_not_called()
        mock_create.assert_called_once()
        parsed = mock_create.call_args.args[3]
        assert parsed.name == "Morning report"
        assert parsed.schedule == "0 9 * * 1-5"
        assert parsed.prompt == "Generate summary"
        assert mock_send.call_args.args[2] == "Programmazione creata"

    async def test_pending_task_setup_cancel_clears_state_without_provider_prompt(self) -> None:
        tg_bot, _ = _make_tg_bot()
        orch = _make_orchestrator()
        tg_bot._orchestrator = orch

        from ductor_bot.session.key import SessionKey

        key = SessionKey(chat_id=1)
        from ductor_bot.messenger.telegram.task_setup import TaskSetupWizard

        tg_bot._task_setup_pending[key.lock_key] = TaskSetupWizard(kind="webhook_wake")
        msg = _make_message(message_id=79, text="/cancel")
        with (
            patch("ductor_bot.messenger.telegram.app.send_rich", new_callable=AsyncMock) as mock_send,
            patch.object(tg_bot, "_reply_keyboard_for_key", new_callable=AsyncMock, return_value=None),
        ):
            await tg_bot._on_message(msg)

        assert key.lock_key not in tg_bot._task_setup_pending
        orch.handle_message_streaming.assert_not_called()
        assert "Configurazione annullata" in mock_send.call_args.args[2]

    async def test_attach_confirm_refreshes_reply_keyboard(self) -> None:
        tg_bot, bot_instance = _make_tg_bot()
        orch = _make_orchestrator()
        session = MagicMock(repo_name="ductor", repo_path="C:/temp/ductor", attached_label="terminal:codex")
        orch._sessions.get_active = AsyncMock(return_value=session)
        orch.is_chat_busy.return_value = False
        tg_bot._orchestrator = orch

        from ductor_bot.orchestrator.selectors.models import SelectorResponse

        with (
            patch(
                "ductor_bot.orchestrator.selectors.attach_selector.handle_attach_callback",
                new_callable=AsyncMock,
                return_value=SelectorResponse(text="Attached"),
            ),
            patch(
                "ductor_bot.messenger.telegram.app.edit_selector_response",
                new_callable=AsyncMock,
            ),
            patch(
                "ductor_bot.messenger.telegram.sender.discover_external_sessions",
                new_callable=AsyncMock,
                return_value=[],
            ),
        ):
            from ductor_bot.session.key import SessionKey

            await tg_bot._handle_attach_selector(
                SessionKey(chat_id=1),
                message_id=57,
                data="asc:confirmwin:codex:019dc100-fabd-7cf1-bacb-d9ea2d18a943",
            )

        bot_instance.send_message.assert_awaited_once()
        assert "Tip:" in bot_instance.send_message.call_args.kwargs["text"]
        assert "Open Windows" in bot_instance.send_message.call_args.kwargs["text"]
        markup = bot_instance.send_message.call_args.kwargs["reply_markup"]
        assert markup.keyboard[0][0].text == "Control Panel"

    async def test_attach_refresh_refreshes_reply_keyboard(self) -> None:
        tg_bot, bot_instance = _make_tg_bot()
        orch = _make_orchestrator()
        session = MagicMock(repo_name="ductor", repo_path="C:/temp/ductor", attached_label=None)
        orch._sessions.get_active = AsyncMock(return_value=session)
        orch.is_chat_busy.return_value = False
        tg_bot._orchestrator = orch

        from ductor_bot.orchestrator.selectors.models import SelectorResponse
        from ductor_bot.session.key import SessionKey

        with (
            patch(
                "ductor_bot.orchestrator.selectors.attach_selector.handle_attach_callback",
                new_callable=AsyncMock,
                return_value=SelectorResponse(text="Attach Center"),
            ),
            patch(
                "ductor_bot.messenger.telegram.app.edit_selector_response",
                new_callable=AsyncMock,
            ),
            patch(
                "ductor_bot.messenger.telegram.sender.discover_external_sessions",
                new_callable=AsyncMock,
                return_value=[],
            ),
        ):
            await tg_bot._handle_attach_selector(
                SessionKey(chat_id=1),
                message_id=57,
                data="asc:r",
            )

        bot_instance.send_message.assert_awaited_once()
        assert "Tastiera aggiornata" in bot_instance.send_message.call_args.kwargs["text"]

    async def test_keyboard_refresh_tip_uses_thread_and_auto_deletes(self) -> None:
        tg_bot, bot_instance = _make_tg_bot()
        orch = _make_orchestrator()
        session = MagicMock(repo_name="ductor", repo_path="C:/temp/ductor", attached_label=None)
        orch._sessions.get_active = AsyncMock(return_value=session)
        orch.is_chat_busy.return_value = False
        tg_bot._orchestrator = orch
        sent = MagicMock()
        sent.message_id = 88
        bot_instance.send_message.return_value = sent

        from ductor_bot.session.key import SessionKey

        with patch("ductor_bot.messenger.telegram.app._KEYBOARD_TIP_DELETE_SECONDS", 0.0):
            await tg_bot._push_contextual_reply_keyboard(SessionKey(chat_id=1), thread_id=22)
            await asyncio.sleep(0.01)

        assert bot_instance.send_message.call_args.kwargs["message_thread_id"] == 22
        bot_instance.delete_message.assert_awaited_once_with(chat_id=1, message_id=88)

    async def test_attach_preview_does_not_wait_for_chat_lock(self) -> None:
        tg_bot, _bot_instance = _make_tg_bot()
        orch = _make_orchestrator()
        tg_bot._orchestrator = orch

        from ductor_bot.orchestrator.selectors.models import SelectorResponse
        from ductor_bot.session.key import SessionKey

        key = SessionKey(chat_id=1)
        lock = tg_bot.sequential.get_lock(key.lock_key)

        with (
            patch(
                "ductor_bot.orchestrator.selectors.attach_selector.handle_attach_callback",
                new_callable=AsyncMock,
                return_value=SelectorResponse(text="Preview"),
            ) as mock_callback,
            patch(
                "ductor_bot.messenger.telegram.app.edit_selector_response",
                new_callable=AsyncMock,
            ) as mock_edit,
        ):
            async with lock:
                await tg_bot._handle_attach_selector(
                    key,
                    message_id=57,
                    data="asc:previewwin:codex:019dc100-fabd-7cf1-bacb-d9ea2d18a943",
                )

        mock_callback.assert_awaited_once()
        mock_edit.assert_awaited_once()

    async def test_attach_confirm_reports_busy_when_chat_lock_held(self) -> None:
        tg_bot, bot_instance = _make_tg_bot()
        orch = _make_orchestrator()
        session = MagicMock(repo_name="ductor", repo_path="C:/temp/ductor", attached_label=None)
        orch._sessions.get_active = AsyncMock(return_value=session)
        orch.is_chat_busy.return_value = True
        tg_bot._orchestrator = orch

        from ductor_bot.session.key import SessionKey

        key = SessionKey(chat_id=1)
        lock = tg_bot.sequential.get_lock(key.lock_key)

        with patch(
            "ductor_bot.orchestrator.selectors.attach_selector.handle_attach_callback",
            new_callable=AsyncMock,
        ) as mock_callback:
            async with lock:
                await tg_bot._handle_attach_selector(
                    key,
                    message_id=57,
                    data="asc:confirmwin:codex:019dc100-fabd-7cf1-bacb-d9ea2d18a943",
                )

        mock_callback.assert_not_awaited()
        bot_instance.send_message.assert_awaited_once()
        assert "Chat busy" in bot_instance.send_message.call_args.kwargs["text"]

    async def test_expired_queue_cancel_updates_indicator(self) -> None:
        tg_bot, bot_instance = _make_tg_bot()
        orch = _make_orchestrator()
        tg_bot._orchestrator = orch

        await tg_bot._handle_queue_cancel(1, 99, "mq:999")

        bot_instance.edit_message_text.assert_awaited_once()
        assert "already handled or expired" in bot_instance.edit_message_text.call_args.kwargs["text"]

    async def test_queue_send_now_promotes_entry(self) -> None:
        tg_bot, bot_instance = _make_tg_bot()
        orch = _make_orchestrator()
        tg_bot._orchestrator = orch
        tg_bot._sequential.promote_entry = AsyncMock(return_value=True)

        await tg_bot._handle_queue_send_now(1, 99, "mqs:123")

        tg_bot._sequential.promote_entry.assert_awaited_once_with(1, 123)
        bot_instance.edit_message_text.assert_not_awaited()

    async def test_expired_queue_send_now_updates_indicator(self) -> None:
        tg_bot, bot_instance = _make_tg_bot()
        orch = _make_orchestrator()
        tg_bot._orchestrator = orch

        await tg_bot._handle_queue_send_now(1, 99, "mqs:999")

        bot_instance.edit_message_text.assert_awaited_once()
        assert "already handled or expired" in bot_instance.edit_message_text.call_args.kwargs["text"]

    async def test_non_model_selector_callback_routes_normally(self) -> None:
        tg_bot, _ = _make_tg_bot()
        orch = _make_orchestrator()
        tg_bot._orchestrator = orch

        cb = _make_callback_query(data="ans:Approve")
        await tg_bot._on_callback_query(cb)
        orch.handle_message_streaming.assert_called_once()

    async def test_callback_inaccessible_message_ignored(self) -> None:
        from aiogram.types import InaccessibleMessage

        tg_bot, _ = _make_tg_bot()
        orch = _make_orchestrator()
        tg_bot._orchestrator = orch

        cb = _make_callback_query(data="ans:test")
        inaccessible = MagicMock(spec=InaccessibleMessage)
        cb.message = inaccessible
        await tg_bot._on_callback_query(cb)
        orch.handle_message_streaming.assert_not_called()

    async def test_callback_non_streaming_routes_to_handle_message(self) -> None:
        config = _make_config(streaming_enabled=False)
        tg_bot, _ = _make_tg_bot(config)
        orch = _make_orchestrator(handle_message_text="Non-streamed")
        tg_bot._orchestrator = orch

        cb = _make_callback_query(data="ans:Approve")

        with patch(
            "ductor_bot.messenger.telegram.app.run_non_streaming_message", new_callable=AsyncMock
        ) as mock_run:
            mock_run.return_value = "Non-streamed"
            await tg_bot._on_callback_query(cb)

        mock_run.assert_awaited_once()
        dispatch = mock_run.call_args.args[0]
        assert dispatch.key.chat_id == 1
        assert dispatch.text == "Approve"

    async def test_welcome_callback_routes_to_local_command_panel(self) -> None:
        tg_bot, _ = _make_tg_bot()
        orch = _make_orchestrator()
        tg_bot._orchestrator = orch

        cb = _make_callback_query(data="w:repo")
        await tg_bot._on_callback_query(cb)

        orch.handle_message.assert_awaited_once()
        assert orch.handle_message.await_args.args[1] == "/repo"
        orch.handle_message_streaming.assert_not_called()

    async def test_welcome_callback_shows_button_label_in_indicator(self) -> None:
        tg_bot, bot_instance = _make_tg_bot()
        tg_bot._orchestrator = _make_orchestrator()

        cb = _make_callback_query(data="w:repo")
        await tg_bot._on_callback_query(cb)

        call_kwargs = bot_instance.edit_message_text.call_args
        text = call_kwargs.kwargs["text"]
        assert "Repo" in text
        assert "w:repo" not in text

    async def test_welcome_callback_unknown_key_returns_early(self) -> None:
        tg_bot, _ = _make_tg_bot()
        orch = _make_orchestrator()
        tg_bot._orchestrator = orch

        cb = _make_callback_query(data="w:unknown")
        await tg_bot._on_callback_query(cb)
        orch.handle_message_streaming.assert_not_called()


# ---------------------------------------------------------------------------
# _handle_model_selector
# ---------------------------------------------------------------------------


class TestHandleModelSelector:
    async def test_edits_message_in_place(self) -> None:
        from ductor_bot.orchestrator.selectors.models import (
            Button,
            ButtonGrid,
            SelectorResponse,
        )
        from ductor_bot.session.key import SessionKey

        tg_bot, bot_instance = _make_tg_bot()
        tg_bot._orchestrator = _make_orchestrator()
        grid = ButtonGrid(rows=[[Button(text="OPUS", callback_data="ms:m:opus")]])
        resp = SelectorResponse(text="Pick a model:", buttons=grid)
        key = SessionKey(chat_id=1)

        with patch(
            "ductor_bot.orchestrator.selectors.model_selector.handle_model_callback",
            new_callable=AsyncMock,
            return_value=resp,
        ):
            await tg_bot._handle_model_selector(key, message_id=50, data="ms:p:claude")

        from aiogram.enums import ParseMode

        call_kwargs = bot_instance.edit_message_text.call_args
        assert call_kwargs is not None
        assert call_kwargs.kwargs["text"] == "Pick a model:"
        assert call_kwargs.kwargs["chat_id"] == 1
        assert call_kwargs.kwargs["message_id"] == 50
        assert call_kwargs.kwargs["parse_mode"] == ParseMode.HTML
        markup = call_kwargs.kwargs["reply_markup"]
        assert markup is not None
        assert markup.inline_keyboard[0][0].text == "OPUS"

    async def test_suppresses_bad_request(self) -> None:
        from ductor_bot.orchestrator.selectors.models import SelectorResponse
        from ductor_bot.session.key import SessionKey

        tg_bot, bot_instance = _make_tg_bot()
        tg_bot._orchestrator = _make_orchestrator()
        key = SessionKey(chat_id=1)

        bot_instance.edit_message_text = AsyncMock(
            side_effect=TelegramBadRequest(method=MagicMock(), message="msg not modified")
        )

        resp = SelectorResponse(text="Pick:")
        with patch(
            "ductor_bot.orchestrator.selectors.model_selector.handle_model_callback",
            new_callable=AsyncMock,
            return_value=resp,
        ):
            await tg_bot._handle_model_selector(key, message_id=50, data="ms:p:claude")

        # Should not raise

    async def test_model_selection_refreshes_reply_keyboard(self) -> None:
        from ductor_bot.orchestrator.selectors.models import SelectorResponse
        from ductor_bot.session.key import SessionKey

        tg_bot, bot_instance = _make_tg_bot()
        orch = _make_orchestrator()
        session = MagicMock(
            repo_name="ductor",
            repo_path="C:/temp/ductor",
            model="opus",
            attached_label=None,
            session_id="019dc100-fabd-7cf1-bacb-d9ea2d18a943",
        )
        orch._sessions.get_active = AsyncMock(return_value=session)
        orch.is_chat_busy.return_value = False
        tg_bot._orchestrator = orch
        key = SessionKey(chat_id=1)

        with (
            patch(
                "ductor_bot.orchestrator.selectors.model_selector.handle_model_callback",
                new_callable=AsyncMock,
                return_value=SelectorResponse(text="Model switched"),
            ),
            patch(
                "ductor_bot.messenger.telegram.app.edit_selector_response",
                new_callable=AsyncMock,
            ),
            patch(
                "ductor_bot.messenger.telegram.sender.discover_external_sessions",
                new_callable=AsyncMock,
                return_value=[],
            ),
        ):
            await tg_bot._handle_model_selector(key, message_id=50, data="ms:m:opus")

        bot_instance.send_message.assert_awaited_once()
        markup = bot_instance.send_message.call_args.kwargs["reply_markup"]
        assert markup.keyboard[0][0].text == "Control Panel"

    async def test_model_selection_reports_busy_when_chat_lock_held(self) -> None:
        from ductor_bot.session.key import SessionKey

        tg_bot, bot_instance = _make_tg_bot()
        orch = _make_orchestrator()
        tg_bot._orchestrator = orch
        key = SessionKey(chat_id=1)
        lock = tg_bot.sequential.get_lock(key.lock_key)

        with (
            patch(
                "ductor_bot.orchestrator.selectors.model_selector.handle_model_callback",
                new_callable=AsyncMock,
            ) as mock_callback,
            patch(
                "ductor_bot.messenger.telegram.sender.discover_external_sessions",
                new_callable=AsyncMock,
                return_value=[],
            ),
        ):
            async with lock:
                await tg_bot._handle_model_selector(key, message_id=50, data="ms:m:opus")

        mock_callback.assert_not_awaited()
        bot_instance.send_message.assert_awaited_once()
        assert "Chat busy" in bot_instance.send_message.call_args.kwargs["text"]


class TestHandleCronSelector:
    async def test_edits_message_in_place(self) -> None:
        from ductor_bot.orchestrator.selectors.models import (
            Button,
            ButtonGrid,
            SelectorResponse,
        )

        tg_bot, bot_instance = _make_tg_bot()
        tg_bot._orchestrator = _make_orchestrator()
        grid = ButtonGrid(rows=[[Button(text="Refresh", callback_data="crn:r:0")]])
        resp = SelectorResponse(text="Cron panel", buttons=grid)

        with patch(
            "ductor_bot.orchestrator.selectors.cron_selector.handle_cron_callback",
            new_callable=AsyncMock,
            return_value=resp,
        ):
            from ductor_bot.session.key import SessionKey

            await tg_bot._handle_cron_selector(SessionKey(chat_id=1), message_id=60, data="crn:r:0")

        from aiogram.enums import ParseMode

        call_kwargs = bot_instance.edit_message_text.call_args
        assert call_kwargs is not None
        assert call_kwargs.kwargs["text"] == "Cron panel"
        assert call_kwargs.kwargs["chat_id"] == 1
        assert call_kwargs.kwargs["message_id"] == 60
        assert call_kwargs.kwargs["parse_mode"] == ParseMode.HTML
        markup = call_kwargs.kwargs["reply_markup"]
        assert markup is not None
        assert markup.inline_keyboard[0][0].text == "Refresh"

    async def test_suppresses_bad_request(self) -> None:
        from ductor_bot.orchestrator.selectors.models import SelectorResponse

        tg_bot, bot_instance = _make_tg_bot()
        tg_bot._orchestrator = _make_orchestrator()

        bot_instance.edit_message_text = AsyncMock(
            side_effect=TelegramBadRequest(method=MagicMock(), message="msg not modified")
        )

        resp = SelectorResponse(text="Cron panel")
        with patch(
            "ductor_bot.orchestrator.selectors.cron_selector.handle_cron_callback",
            new_callable=AsyncMock,
            return_value=resp,
        ):
            from ductor_bot.session.key import SessionKey

            await tg_bot._handle_cron_selector(SessionKey(chat_id=1), message_id=60, data="crn:r:0")

        # Should not raise

    async def test_cron_toggle_reports_busy_when_topic_lock_held(self) -> None:
        from ductor_bot.session.key import SessionKey

        tg_bot, bot_instance = _make_tg_bot()
        tg_bot._orchestrator = _make_orchestrator()
        key = SessionKey(chat_id=1, topic_id=22)
        lock = tg_bot.sequential.get_lock(key.lock_key)

        with patch(
            "ductor_bot.orchestrator.selectors.cron_selector.handle_cron_callback",
            new_callable=AsyncMock,
        ) as mock_callback:
            async with lock:
                await tg_bot._handle_cron_selector(
                    key,
                    message_id=60,
                    data="crn:t:0:0:deadbeef",
                    thread_id=22,
                )

        mock_callback.assert_not_awaited()
        bot_instance.send_message.assert_awaited_once()
        assert "Chat busy" in bot_instance.send_message.call_args.kwargs["text"]


# ---------------------------------------------------------------------------
# _on_stop / _on_command / _on_new / _on_abort / _on_quick_command
# ---------------------------------------------------------------------------


class TestCommandHandlers:
    @patch(
        "ductor_bot.messenger.telegram.app.handle_abort", new_callable=AsyncMock, return_value=True
    )
    async def test_on_stop_calls_handle_abort(self, mock_abort: AsyncMock) -> None:
        tg_bot, _ = _make_tg_bot()
        tg_bot._orchestrator = _make_orchestrator()
        msg = _make_message(chat_id=5)

        await tg_bot._on_stop(msg)

        mock_abort.assert_called_once()
        assert mock_abort.call_args.kwargs["chat_id"] == 5

    @patch("ductor_bot.messenger.telegram.app.handle_command", new_callable=AsyncMock)
    async def test_on_command_calls_handle_command(self, mock_cmd: AsyncMock) -> None:
        tg_bot, _ = _make_tg_bot()
        orch = _make_orchestrator()
        tg_bot._orchestrator = orch
        msg = _make_message(text="/status")

        await tg_bot._on_command(msg)

        mock_cmd.assert_called_once_with(orch, tg_bot.bot_instance, msg)

    async def test_on_new_asks_for_confirmation(self) -> None:
        tg_bot, bot_instance = _make_tg_bot()
        orch = _make_orchestrator()
        tg_bot._orchestrator = orch
        msg = _make_message(text="/status")

        await tg_bot._on_new(msg)

        orch.handle_message.assert_not_awaited()
        markup = bot_instance.send_message.call_args.kwargs["reply_markup"]
        assert markup.inline_keyboard[0][0].callback_data == "qk:new:yes:main"

    async def test_keyboard_new_confirm_resets_after_confirmation(self) -> None:
        from ductor_bot.session.key import SessionKey

        tg_bot, bot_instance = _make_tg_bot()
        orch = _make_orchestrator(handle_message_text="New chat started")
        tg_bot._orchestrator = orch

        await tg_bot._handle_keyboard_quick_callback(
            SessionKey(chat_id=1),
            message_id=55,
            data="qk:new:yes:main",
        )

        orch.handle_message.assert_awaited_once_with(SessionKey(chat_id=1), "/new")
        assert "New chat started" in bot_instance.edit_message_text.call_args.kwargs["text"]

    async def test_on_stop_all_asks_for_confirmation(self) -> None:
        tg_bot, bot_instance = _make_tg_bot()
        orch = _make_orchestrator()
        tg_bot._orchestrator = orch
        msg = _make_message(text="/stop_all")

        await tg_bot._on_stop_all(msg)

        orch.abort_all.assert_not_called()
        markup = bot_instance.send_message.call_args.kwargs["reply_markup"]
        assert markup.inline_keyboard[0][0].callback_data == "qk:stopall:yes"

    @patch(
        "ductor_bot.messenger.telegram.app.handle_abort", new_callable=AsyncMock, return_value=True
    )
    async def test_on_abort_returns_handled(self, mock_abort: AsyncMock) -> None:
        tg_bot, _ = _make_tg_bot()
        tg_bot._orchestrator = _make_orchestrator()
        msg = _make_message(chat_id=9)

        result = await tg_bot._on_abort(9, msg)

        assert result is True
        mock_abort.assert_called_once()

    @patch("ductor_bot.messenger.telegram.app.handle_command", new_callable=AsyncMock)
    async def test_on_quick_command_delegates(self, mock_cmd: AsyncMock) -> None:
        tg_bot, _ = _make_tg_bot()
        orch = _make_orchestrator()
        tg_bot._orchestrator = orch
        msg = _make_message(text="/status")

        result = await tg_bot._on_quick_command(1, msg)

        assert result is True
        mock_cmd.assert_called_once()

    @patch("ductor_bot.messenger.telegram.app.handle_command", new_callable=AsyncMock)
    async def test_on_quick_stop_all_asks_confirmation(self, mock_cmd: AsyncMock) -> None:
        tg_bot, bot_instance = _make_tg_bot()
        orch = _make_orchestrator()
        tg_bot._orchestrator = orch
        msg = _make_message(text="/stop_all")

        result = await tg_bot._on_quick_command(1, msg)

        assert result is True
        mock_cmd.assert_not_called()
        orch.abort_all.assert_not_called()
        markup = bot_instance.send_message.call_args.kwargs["reply_markup"]
        assert markup.inline_keyboard[0][0].callback_data == "qk:stopall:yes"

    @patch("ductor_bot.messenger.telegram.app.handle_command", new_callable=AsyncMock)
    async def test_on_quick_command_reports_busy_for_state_change(self, mock_cmd: AsyncMock) -> None:
        from ductor_bot.session.key import SessionKey

        tg_bot, bot_instance = _make_tg_bot()
        orch = _make_orchestrator()
        tg_bot._orchestrator = orch
        msg = _make_message(text="/model opus")
        key = SessionKey(chat_id=1)
        lock = tg_bot.sequential.get_lock(key.lock_key)

        with patch(
            "ductor_bot.messenger.telegram.sender.discover_external_sessions",
            new_callable=AsyncMock,
            return_value=[],
        ):
            async with lock:
                result = await tg_bot._on_quick_command(1, msg)

        assert result is True
        mock_cmd.assert_not_called()
        bot_instance.send_message.assert_awaited_once()
        assert "Chat busy" in bot_instance.send_message.call_args.kwargs["text"]

    @patch("ductor_bot.messenger.telegram.app.handle_command", new_callable=AsyncMock)
    async def test_on_quick_command_reports_busy_from_registry(self, mock_cmd: AsyncMock) -> None:
        tg_bot, bot_instance = _make_tg_bot()
        orch = _make_orchestrator()
        orch.is_chat_busy.return_value = True
        tg_bot._orchestrator = orch
        msg = _make_message(text="/terminal")

        result = await tg_bot._on_quick_command(1, msg)

        assert result is True
        mock_cmd.assert_not_called()
        bot_instance.send_message.assert_awaited_once()
        assert "Chat busy" in bot_instance.send_message.call_args.kwargs["text"]

    async def test_on_quick_new_locks_target_topic_argument(self) -> None:
        from ductor_bot.session.key import SessionKey

        tg_bot, bot_instance = _make_tg_bot()
        tg_bot._orchestrator = _make_orchestrator()
        tg_bot._topic_names.set(1, 22, "Beta")
        msg = _make_message(text="/new @Beta", topic_thread_id=11)
        target_key = SessionKey(chat_id=1, topic_id=22)
        lock = tg_bot.sequential.get_lock(target_key.lock_key)

        with patch.object(tg_bot, "_on_new", new_callable=AsyncMock) as mock_new:
            async with lock:
                result = await tg_bot._on_quick_command(1, msg)

        assert result is True
        mock_new.assert_not_awaited()
        bot_instance.send_message.assert_awaited_once()
        assert "Chat busy" in bot_instance.send_message.call_args.kwargs["text"]

    async def test_on_quick_new_reports_busy_instead_of_queueing(self) -> None:
        from ductor_bot.session.key import SessionKey

        tg_bot, bot_instance = _make_tg_bot()
        orch = _make_orchestrator()
        tg_bot._orchestrator = orch
        msg = _make_message(text="/new")
        key = SessionKey(chat_id=1)
        lock = tg_bot.sequential.get_lock(key.lock_key)

        with patch.object(tg_bot, "_on_new", new_callable=AsyncMock) as mock_new:
            async with lock:
                result = await tg_bot._on_quick_command(1, msg)

        assert result is True
        mock_new.assert_not_awaited()
        bot_instance.send_message.assert_awaited_once()
        assert "Chat busy" in bot_instance.send_message.call_args.kwargs["text"]

    async def test_on_quick_command_returns_false_without_orchestrator(self) -> None:
        tg_bot, _ = _make_tg_bot()
        msg = _make_message()

        result = await tg_bot._on_quick_command(1, msg)

        assert result is False


# ---------------------------------------------------------------------------
# _handle_webhook_wake
# ---------------------------------------------------------------------------


class TestWebhookWake:
    async def test_calls_handle_message_and_sends_result(self) -> None:
        import ductor_bot.messenger.telegram.transport as _tgt

        tg_bot, _ = _make_tg_bot()
        orch = _make_orchestrator(handle_message_text="Webhook reply")
        tg_bot._orchestrator = orch

        with patch.object(_tgt, "send_rich", new_callable=AsyncMock) as mock_send:
            result = await tg_bot._handle_webhook_wake(1, "Wake prompt")

        from ductor_bot.session.key import SessionKey

        orch.handle_message.assert_called_once_with(SessionKey(chat_id=1), "Wake prompt")
        mock_send.assert_called_once()
        assert mock_send.call_args[0][2] == "Webhook reply"
        assert result == "Webhook reply"

    async def test_acquires_per_chat_lock(self) -> None:
        import ductor_bot.messenger.telegram.transport as _tgt

        tg_bot, _ = _make_tg_bot()
        orch = _make_orchestrator()
        tg_bot._orchestrator = orch

        lock = tg_bot.sequential.get_lock(1)
        lock_was_held = False

        original_handle = orch.handle_message

        async def check_lock(*args: object, **kwargs: object) -> object:
            nonlocal lock_was_held
            lock_was_held = lock.locked()
            return await original_handle(*args, **kwargs)

        orch.handle_message = AsyncMock(side_effect=check_lock)

        with patch.object(_tgt, "send_rich", new_callable=AsyncMock):
            await tg_bot._handle_webhook_wake(1, "test")
        assert lock_was_held

    async def test_queues_behind_active_message(self) -> None:
        """Webhook wake waits for active conversation turn to finish."""
        import ductor_bot.messenger.telegram.transport as _tgt

        tg_bot, _ = _make_tg_bot()
        orch = _make_orchestrator()
        tg_bot._orchestrator = orch

        order: list[str] = []
        lock = tg_bot.sequential.get_lock(1)

        with patch.object(_tgt, "send_rich", new_callable=AsyncMock):
            async with lock:

                async def slow_handle(*_a: object, **_k: object) -> MagicMock:
                    order.append("webhook")
                    return MagicMock(text="ok")

                orch.handle_message = AsyncMock(side_effect=slow_handle)
                task = asyncio.create_task(tg_bot._handle_webhook_wake(1, "test"))

                await asyncio.sleep(0.01)
                order.append("user_done")

            await task
        assert order == ["user_done", "webhook"]


# ---------------------------------------------------------------------------
# _watch_restart_marker
# ---------------------------------------------------------------------------


class TestWatchRestartMarker:
    async def test_detects_marker_and_stops(self, tmp_path: Path) -> None:
        from ductor_bot.infra.restart import EXIT_RESTART

        tg_bot, _ = _make_tg_bot()
        orch = _make_orchestrator()
        orch.paths.ductor_home = tmp_path
        tg_bot._orchestrator = orch
        # stop_polling raises CancelledError to break the while-True loop,
        # matching production behavior where shutdown cancels the task.
        tg_bot._dp.stop_polling = AsyncMock(side_effect=asyncio.CancelledError)

        marker = tmp_path / "restart-requested"
        marker.write_text("1")

        # Patch both sleep (to skip 2s poll) and to_thread (to run synchronously)
        with (
            patch.object(asyncio, "sleep", new_callable=AsyncMock),
            patch.object(asyncio, "to_thread", new_callable=AsyncMock) as mock_to_thread,
        ):
            mock_to_thread.return_value = True  # consume_restart_marker returns True
            await tg_bot._watch_restart_marker()

        assert tg_bot._exit_code == EXIT_RESTART
        tg_bot._dp.stop_polling.assert_called_once()

    async def test_handles_cancellation(self) -> None:
        tg_bot, _ = _make_tg_bot()
        orch = _make_orchestrator()
        tg_bot._orchestrator = orch
        tg_bot._dp.stop_polling = AsyncMock()

        with patch.object(
            asyncio, "sleep", new_callable=AsyncMock, side_effect=asyncio.CancelledError
        ):
            await tg_bot._watch_restart_marker()

        # CancelledError is caught internally, exit code stays 0
        assert tg_bot._exit_code == 0


# ---------------------------------------------------------------------------
# _sync_commands
# ---------------------------------------------------------------------------


class TestSyncCommands:
    async def test_sets_commands_when_different(self) -> None:
        tg_bot, bot_instance = _make_tg_bot()
        bot_instance.get_my_commands = AsyncMock(return_value=[])
        bot_instance.set_my_commands = AsyncMock()

        updated = await tg_bot._sync_commands()

        assert updated is True
        assert bot_instance.set_my_commands.await_count == 4

    async def test_skips_when_commands_match(self) -> None:
        from ductor_bot.messenger.telegram.app import _BOT_COMMANDS

        tg_bot, bot_instance = _make_tg_bot()
        desired = list(_BOT_COMMANDS)
        bot_instance.get_my_commands = AsyncMock(return_value=desired)
        bot_instance.set_my_commands = AsyncMock()

        updated = await tg_bot._sync_commands()

        assert updated is False
        bot_instance.set_my_commands.assert_not_called()

    async def test_syncs_scoped_commands_when_legacy_differs(self) -> None:
        """Private/group scopes are updated when they differ from desired."""
        from aiogram.types import BotCommand

        from ductor_bot.messenger.telegram.app import _BOT_COMMANDS

        tg_bot, bot_instance = _make_tg_bot()
        legacy = [BotCommand(command="old", description="legacy")]

        async def _get_my_commands(**kwargs: object) -> list[BotCommand]:
            if kwargs.get("scope"):
                return legacy
            return list(_BOT_COMMANDS)

        bot_instance.get_my_commands = AsyncMock(side_effect=_get_my_commands)
        bot_instance.set_my_commands = AsyncMock()

        await tg_bot._sync_commands()

        assert bot_instance.set_my_commands.await_count == 3

    async def test_updates_when_order_changes(self) -> None:
        """Reordering commands triggers an update (not just content diff)."""
        from ductor_bot.messenger.telegram.app import _BOT_COMMANDS

        tg_bot, bot_instance = _make_tg_bot()
        reversed_cmds = list(reversed(_BOT_COMMANDS))
        bot_instance.get_my_commands = AsyncMock(return_value=reversed_cmds)
        bot_instance.set_my_commands = AsyncMock()

        await tg_bot._sync_commands()

        assert bot_instance.set_my_commands.await_count == 4

    async def test_keyboard_refresh_pushes_new_schema_once(self, tmp_path: Path) -> None:
        tg_bot, _bot_instance = _make_tg_bot()
        orch = _make_orchestrator()
        orch.paths.ductor_home = tmp_path
        tg_bot._orchestrator = orch

        with patch("ductor_bot.messenger.telegram.app.send_rich", new_callable=AsyncMock) as mock_send:
            await tg_bot._refresh_quick_keyboard_if_needed(commands_updated=False)
            await tg_bot._refresh_quick_keyboard_if_needed(commands_updated=False)

        mock_send.assert_awaited_once()
        assert "Command menu updated" in mock_send.call_args.args[2]
        assert mock_send.call_args.args[3].reply_keyboard is not None
        assert (tmp_path / "telegram-keyboard-version").is_file()

    async def test_keyboard_refresh_pushes_when_commands_changed(self, tmp_path: Path) -> None:
        tg_bot, _bot_instance = _make_tg_bot()
        orch = _make_orchestrator()
        orch.paths.ductor_home = tmp_path
        tg_bot._orchestrator = orch
        (tmp_path / "telegram-keyboard-version").write_text(
            "commands-palette-v1\n",
            encoding="utf-8",
        )

        with patch("ductor_bot.messenger.telegram.app.send_rich", new_callable=AsyncMock) as mock_send:
            await tg_bot._refresh_quick_keyboard_if_needed(commands_updated=True)

        mock_send.assert_awaited_once()

    async def test_updates_chat_specific_legacy_commands(self) -> None:
        from aiogram.types import BotCommand

        from ductor_bot.messenger.telegram.app import _BOT_COMMANDS

        cfg = _make_config(user_ids=[100], group_ids=[-200])
        tg_bot, bot_instance = _make_tg_bot(cfg)
        legacy = [BotCommand(command="opencode_start", description="legacy")]

        async def _get_my_commands(**kwargs: object) -> list[BotCommand]:
            scope = kwargs.get("scope")
            if scope is None:
                return list(_BOT_COMMANDS)
            return legacy

        bot_instance.get_my_commands = AsyncMock(side_effect=_get_my_commands)
        bot_instance.set_my_commands = AsyncMock()

        await tg_bot._sync_commands()

        assert bot_instance.set_my_commands.await_count == 4


# ---------------------------------------------------------------------------
# /session help
# ---------------------------------------------------------------------------


class TestSessionHelp:
    def test_session_help_is_concise_and_actionable(self) -> None:
        tg_bot, _ = _make_tg_bot()
        tg_bot._orchestrator = _make_orchestrator()

        text = tg_bot._build_session_help()

        assert "/session <prompt>" in text
        assert "/active" in text
        assert "/attach" in text
        assert "write tests for auth" in text
        assert "Use `/repo` first" in text

    def test_session_help_shows_current_repo(self) -> None:
        tg_bot, _ = _make_tg_bot()

        text = tg_bot._build_session_help(repo_name="formazione", repo_path="C:/FORMAZIONE_APP")

        assert "Current repository: **formazione**" in text
        assert "C:/FORMAZIONE_APP" in text


class TestOnSession:
    @patch("ductor_bot.messenger.telegram.app.send_rich", new_callable=AsyncMock)
    async def test_session_without_repo_is_blocked(self, mock_send: AsyncMock) -> None:
        tg_bot, _ = _make_tg_bot()
        orch = _make_orchestrator()
        orch._sessions.get_active = AsyncMock(return_value=None)
        tg_bot._orchestrator = orch
        msg = _make_message(text="/session write tests")

        await tg_bot._on_session(msg)

        sent_text = mock_send.call_args[0][2]
        assert "Use `/repo` first" in sent_text
        assert isinstance(mock_send.call_args.args[3].reply_keyboard, ReplyKeyboardMarkup)


# ---------------------------------------------------------------------------
# _file_roots
# ---------------------------------------------------------------------------


class TestFileRoots:
    def test_all_mode_returns_none(self) -> None:
        config = _make_config()
        config.file_access = "all"
        tg_bot, _ = _make_tg_bot(config)
        tg_bot._orchestrator = _make_orchestrator()
        assert tg_bot.file_roots(tg_bot._orch.paths) is None

    def test_home_mode_returns_home_dir(self) -> None:
        config = _make_config()
        config.file_access = "home"
        tg_bot, _ = _make_tg_bot(config)
        tg_bot._orchestrator = _make_orchestrator()
        roots = tg_bot.file_roots(tg_bot._orch.paths)
        assert roots == [Path.home()]

    def test_workspace_mode_returns_workspace(self) -> None:
        config = _make_config()
        config.file_access = "workspace"
        tg_bot, _ = _make_tg_bot(config)
        tg_bot._orchestrator = _make_orchestrator()
        roots = tg_bot.file_roots(tg_bot._orch.paths)
        assert roots == [tg_bot._orch.paths.workspace]

    def test_unknown_mode_falls_back_to_workspace(self) -> None:
        config = _make_config()
        config.file_access = "something_invalid"
        tg_bot, _ = _make_tg_bot(config)
        tg_bot._orchestrator = _make_orchestrator()
        roots = tg_bot.file_roots(tg_bot._orch.paths)
        assert roots == [tg_bot._orch.paths.workspace]

    def test_default_config_is_all(self) -> None:
        config = AgentConfig()
        assert config.file_access == "all"


# ---------------------------------------------------------------------------
# Forum topic propagation
# ---------------------------------------------------------------------------


class TestForumTopicPropagation:
    """Verify thread_id flows through _handle_streaming and _on_callback_query."""

    async def test_handle_streaming_passes_thread_id(self) -> None:
        tg_bot, _ = _make_tg_bot()
        orch = _make_orchestrator(handle_streaming_text="Fallback", stream_fallback=True)
        tg_bot._orchestrator = orch

        msg = _make_message(topic_thread_id=88)

        from ductor_bot.session.key import SessionKey

        key = SessionKey(chat_id=1, topic_id=88)
        with (
            patch("ductor_bot.messenger.telegram.app.run_streaming_message", new_callable=AsyncMock) as mock_run,
            patch.object(tg_bot, "_push_contextual_reply_keyboard", new_callable=AsyncMock) as mock_refresh,
        ):
            mock_run.return_value = "Fallback"
            await tg_bot._handle_streaming(msg, key, "test", thread_id=88)

        dispatch = mock_run.call_args.args[0]
        assert dispatch.thread_id == 88
        mock_refresh.assert_awaited_once_with(key, thread_id=88)

    async def test_callback_query_passes_thread_id(self) -> None:
        config = _make_config(streaming_enabled=False)
        tg_bot, _ = _make_tg_bot(config)
        orch = _make_orchestrator(handle_message_text="Reply")
        tg_bot._orchestrator = orch

        cb = _make_callback_query(data="ans:Approve", topic_thread_id=77)

        with patch(
            "ductor_bot.messenger.telegram.app.run_non_streaming_message", new_callable=AsyncMock
        ) as mock_run:
            mock_run.return_value = "Reply"
            await tg_bot._on_callback_query(cb)

        dispatch = mock_run.call_args.args[0]
        assert dispatch.thread_id == 77

    async def test_on_message_non_streaming_passes_thread_id(self) -> None:
        config = _make_config(streaming_enabled=False)
        tg_bot, _ = _make_tg_bot(config)
        orch = _make_orchestrator(handle_message_text="Reply")
        tg_bot._orchestrator = orch

        msg = _make_message(text="Hello", topic_thread_id=55)

        with patch(
            "ductor_bot.messenger.telegram.app.run_non_streaming_message", new_callable=AsyncMock
        ) as mock_run:
            mock_run.return_value = "Reply"
            await tg_bot._on_message(msg)

        dispatch = mock_run.call_args.args[0]
        assert dispatch.thread_id == 55

    @patch("ductor_bot.messenger.telegram.app.send_rich", new_callable=AsyncMock)
    async def test_on_help_passes_thread_id(self, mock_send: AsyncMock) -> None:
        tg_bot, _ = _make_tg_bot()
        msg = _make_message(topic_thread_id=33)

        await tg_bot._on_help(msg)

        opts = mock_send.call_args[0][3]
        assert opts.thread_id == 33

    @patch("ductor_bot.messenger.telegram.app.send_rich", new_callable=AsyncMock)
    async def test_on_restart_passes_thread_id(self, mock_send: AsyncMock) -> None:
        tg_bot, _ = _make_tg_bot()
        tg_bot._orchestrator = _make_orchestrator()
        tg_bot._dp.stop_polling = AsyncMock()
        msg = _make_message(topic_thread_id=44)

        with patch("ductor_bot.infra.restart.write_restart_sentinel"):
            await tg_bot._on_restart(msg)

        opts = mock_send.call_args[0][3]
        assert opts.thread_id == 44
