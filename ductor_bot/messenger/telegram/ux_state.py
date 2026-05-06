"""Canonical Telegram UX states for mobile bot service messages."""

from __future__ import annotations

import html
from dataclasses import dataclass
from enum import StrEnum

from ductor_bot.text.response_format import SEP, fmt


class TelegramUxState(StrEnum):
    """User-visible state names for Telegram control surfaces."""

    BUSY = "busy"
    QUEUED = "queued"
    NEEDS_INPUT = "needs_input"
    COMPLETED = "completed"
    BLOCKED = "blocked"
    EXPIRED = "expired"


@dataclass(frozen=True, slots=True)
class TelegramUxStateSpec:
    state: TelegramUxState
    title: str
    body: str
    next_tip: str


_STATE_SPECS: dict[TelegramUxState, TelegramUxStateSpec] = {
    TelegramUxState.BUSY: TelegramUxStateSpec(
        state=TelegramUxState.BUSY,
        title="Chat busy",
        body="Chat busy. An active run is using this chat/topic. No new provider prompt was sent.",
        next_tip="Press Stop, inspect Active Runs, or wait for the current run to finish.",
    ),
    TelegramUxState.QUEUED: TelegramUxStateSpec(
        state=TelegramUxState.QUEUED,
        title="Prompt queued",
        body="This prompt is waiting behind the active run.",
        next_tip="Cancel only this queued prompt if it was accidental.",
    ),
    TelegramUxState.NEEDS_INPUT: TelegramUxStateSpec(
        state=TelegramUxState.NEEDS_INPUT,
        title="Codex needs input",
        body="Codex is waiting for a user answer before it can continue.",
        next_tip="Use the buttons when available, or reply with the requested answer.",
    ),
    TelegramUxState.COMPLETED: TelegramUxStateSpec(
        state=TelegramUxState.COMPLETED,
        title="Run completed",
        body="The provider run finished and the bot is ready for your next action.",
        next_tip="Review changes before continuing, or choose a safe next action below.",
    ),
    TelegramUxState.BLOCKED: TelegramUxStateSpec(
        state=TelegramUxState.BLOCKED,
        title="Action blocked",
        body="The requested bot action was blocked by the current state.",
        next_tip="Use the current controls or wait for the active run to finish.",
    ),
    TelegramUxState.EXPIRED: TelegramUxStateSpec(
        state=TelegramUxState.EXPIRED,
        title="Button expired",
        body="This control is no longer available. No prompt was sent to the provider.",
        next_tip="Use the current controls below, or type a prompt normally.",
    ),
}


def ux_state_spec(state: TelegramUxState) -> TelegramUxStateSpec:
    """Return the canonical text contract for a Telegram UX state."""
    return _STATE_SPECS[state]


def ux_state_plain_text(state: TelegramUxState, *, detail: str = "") -> str:
    """Return a compact plain service message for non-panel surfaces."""
    spec = ux_state_spec(state)
    return fmt(spec.body, detail, spec.next_tip)


def ux_state_markdown(state: TelegramUxState, *, detail: str = "", next_tip: str = "") -> str:
    """Return a standalone Markdown service message."""
    spec = ux_state_spec(state)
    return fmt(f"**{spec.title}**", SEP, spec.body, detail, next_tip or spec.next_tip)


def queue_indicator_html(*, position: int, preview: str) -> str:
    """Return HTML for a queued prompt indicator."""
    spec = ux_state_spec(TelegramUxState.QUEUED)
    normalized_preview = preview.strip().replace("\n", " ")[:120] or "message"
    escaped_preview = html.escape(normalized_preview)
    return (
        f"<b>{html.escape(spec.title)}</b>\n\n"
        f"Position: {position}\n"
        f"Preview: <i>{escaped_preview}</i>\n\n"
        f"{html.escape(spec.next_tip)}"
    )


def queue_cancelled_html() -> str:
    """Return HTML shown when a queued prompt is cancelled."""
    return "<b>Prompt cancelled</b>\n\nThis queued prompt will not be sent to the provider."


def queue_expired_html() -> str:
    """Return HTML shown when a queue cancel button is stale."""
    return "<b>Prompt already handled or expired</b>\n\nNo queued prompt was changed."
