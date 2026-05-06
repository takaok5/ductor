"""Tests for MatrixBot button callback routing."""

from __future__ import annotations

from typing import Any, cast
from unittest.mock import AsyncMock, MagicMock

from ductor_bot.bus.lock_pool import LockPool
from ductor_bot.messenger.matrix.bot import MatrixBot
from ductor_bot.messenger.telegram.buttons import answer_callback_data
from ductor_bot.session.key import SessionKey


def _make_bot_stub() -> Any:
    bot = cast("Any", MatrixBot.__new__(MatrixBot))
    bot._orchestrator = MagicMock()
    bot._orchestrator.handle_message = AsyncMock(return_value=MagicMock(text="Provider reply"))
    bot._id_map = MagicMock()
    bot._id_map.room_to_int.return_value = 123
    bot._lock_pool = LockPool()
    bot._send_rich = AsyncMock()
    bot._config = MagicMock()
    bot._config.streaming.enabled = False
    return bot


async def test_answer_callback_routes_label_to_provider() -> None:
    bot = _make_bot_stub()

    await bot._handle_button_callback("!room:s", "$event", answer_callback_data("Approve"))

    bot._orchestrator.handle_message.assert_awaited_once_with(
        SessionKey.matrix(123),
        "Approve",
    )
    bot._send_rich.assert_awaited_once_with("!room:s", "Provider reply")


async def test_unknown_matrix_callback_fails_closed() -> None:
    bot = _make_bot_stub()

    await bot._handle_button_callback("!room:s", "$event", "Approve")

    bot._orchestrator.handle_message.assert_not_awaited()
    bot._send_rich.assert_awaited_once()
    assert "No prompt was sent" in bot._send_rich.call_args.args[1]
