"""Tests for Telegram callback helper utilities."""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock

from ductor_bot.messenger.telegram.formatting import TELEGRAM_MSG_LIMIT
from ductor_bot.orchestrator.selectors.models import Button, ButtonGrid, SelectorResponse


async def test_edit_selector_response_splits_long_text_and_keeps_buttons_on_last_chunk() -> None:
    from ductor_bot.messenger.telegram.callbacks import edit_selector_response

    bot = MagicMock()
    bot.edit_message_text = AsyncMock()
    bot.send_message = AsyncMock()
    buttons = ButtonGrid(rows=[[Button("Continue", "next")]])
    text = "A" * (TELEGRAM_MSG_LIMIT * 2 + 25)

    await edit_selector_response(bot, chat_id=1, message_id=42, resp=SelectorResponse(text, buttons))

    edited = bot.edit_message_text.call_args.kwargs
    assert len(edited["text"]) <= TELEGRAM_MSG_LIMIT
    assert edited["reply_markup"] is None

    sent_texts = [call.kwargs["text"] for call in bot.send_message.call_args_list]
    assert len(sent_texts) == 2
    assert all(len(chunk) <= TELEGRAM_MSG_LIMIT for chunk in sent_texts)
    assert bot.send_message.call_args.kwargs["reply_markup"] is not None


def test_button_grid_to_markup_indirects_long_callback_data() -> None:
    from ductor_bot.messenger.telegram.callback_data import resolve_callback_data
    from ductor_bot.messenger.telegram.callbacks import button_grid_to_markup

    payload = "rsc:s:" + "repo-" + "x" * 100
    markup = button_grid_to_markup(ButtonGrid(rows=[[Button("Repo", payload)]]))

    assert markup is not None
    callback_data = markup.inline_keyboard[0][0].callback_data
    assert callback_data is not None
    assert len(callback_data.encode("utf-8")) <= 64
    assert resolve_callback_data(callback_data) == payload
