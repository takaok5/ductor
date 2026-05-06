"""Tests for Telegram mobile UX state contract."""

from __future__ import annotations

from ductor_bot.messenger.telegram.ux_state import (
    TelegramUxState,
    queue_cancelled_html,
    queue_expired_html,
    queue_indicator_html,
    ux_state_plain_text,
    ux_state_spec,
)


def test_core_ux_states_have_mobile_contract() -> None:
    for state in TelegramUxState:
        spec = ux_state_spec(state)
        assert spec.title
        assert spec.body
        assert spec.next_tip


def test_busy_text_explains_no_provider_prompt_was_sent() -> None:
    text = ux_state_plain_text(TelegramUxState.BUSY)

    assert "active run" in text
    assert "No new provider prompt was sent" in text


def test_queue_indicator_includes_position_preview_and_action() -> None:
    html = queue_indicator_html(position=2, preview="Inspect risky <file>")

    assert "Prompt queued" in html
    assert "Position: 2" in html
    assert "Inspect risky &lt;file&gt;" in html
    assert "Cancel only this queued prompt" in html


def test_queue_terminal_states_are_explicit() -> None:
    assert "Prompt cancelled" in queue_cancelled_html()
    assert "will not be sent" in queue_cancelled_html()
    assert "already handled or expired" in queue_expired_html()
