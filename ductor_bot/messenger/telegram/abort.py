"""Abort trigger detection for the Telegram bot.

Mobile users can send short natural prompts, so destructive controls are
recognized only as explicit commands/buttons, not bare words.
"""

from __future__ import annotations

ABORT_WORDS: frozenset[str] = frozenset()


ABORT_ALL_PHRASES: frozenset[str] = frozenset()


def is_abort_trigger(text: str) -> bool:
    """Return *True* if *text* is a single bare-word abort trigger."""
    stripped = text.strip().lower()
    if " " in stripped:
        return False
    return stripped in ABORT_WORDS


def is_abort_all_trigger(text: str) -> bool:
    """Return *True* if *text* is a multi-word "stop all" trigger."""
    return text.strip().lower() in ABORT_ALL_PHRASES


def _is_addressed_command(command: str, expected: str, bot_username: str | None) -> bool:
    if command == expected:
        return True
    prefix = f"{expected}@"
    if not command.startswith(prefix):
        return False
    if not bot_username:
        return False
    return command[len(prefix) :].lower() == bot_username.lower()


def is_abort_message(text: str, bot_username: str | None = None) -> bool:
    """Return *True* if *text* is an explicit ``/stop`` command."""
    stripped = text.strip()
    command = stripped.lower().split(None, 1)[0] if stripped else ""
    return _is_addressed_command(command, "/stop", bot_username)


def is_abort_all_message(text: str, bot_username: str | None = None) -> bool:
    """Return *True* if *text* is an explicit ``/stop_all`` command."""
    stripped = text.strip()
    command = stripped.lower().split(None, 1)[0] if stripped else ""
    return _is_addressed_command(command, "/stop_all", bot_username)


# -- Interrupt detection (soft SIGINT, not kill) ------------------------------

INTERRUPT_WORDS: frozenset[str] = frozenset({"esc", "interrupt", "skip", "überspringen"})


def is_interrupt_trigger(text: str) -> bool:
    """Return *True* if *text* is a bare-word interrupt trigger."""
    stripped = text.strip().lower()
    if " " in stripped:
        return False
    return stripped in INTERRUPT_WORDS


def is_interrupt_message(text: str) -> bool:
    """Return *True* if *text* is a ``/interrupt`` command or bare-word interrupt."""
    stripped = text.strip()
    command = stripped.lower().split(None, 1)[0] if stripped else ""
    if command in ("/interrupt", "!interrupt") or command.startswith("/interrupt@"):
        return True
    return is_interrupt_trigger(stripped)
