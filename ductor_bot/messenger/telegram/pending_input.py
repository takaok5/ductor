"""Telegram rendering and callback parsing for provider user-input requests."""

from __future__ import annotations

from dataclasses import dataclass

from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup

from ductor_bot.cli.stream_events import UserInputQuestion, UserInputRequestEvent
from ductor_bot.messenger.telegram.callback_data import encode_callback_data
from ductor_bot.messenger.telegram.ux_state import TelegramUxState, ux_state_spec
from ductor_bot.text.response_format import SEP, fmt

CUI_PREFIX = "cui:"


@dataclass(frozen=True, slots=True)
class UserInputCallback:
    token: str
    question_index: int
    option_index: int


def user_input_callback_data(token: str, question_index: int, option_index: int) -> str:
    return encode_callback_data(f"{CUI_PREFIX}{token}:{question_index}:{option_index}")


def parse_user_input_callback(data: str) -> UserInputCallback | None:
    if not data.startswith(CUI_PREFIX):
        return None
    parts = data[len(CUI_PREFIX) :].split(":")
    if len(parts) != 3:
        return None
    token, raw_question, raw_option = parts
    if not token:
        return None
    try:
        question_index = int(raw_question)
        option_index = int(raw_option)
    except ValueError:
        return None
    return UserInputCallback(token, question_index, option_index)


def build_user_input_request_text(event: UserInputRequestEvent) -> str:
    spec = ux_state_spec(TelegramUxState.NEEDS_INPUT)
    body: list[str] = []
    questions = event.questions or []
    if len(questions) > 1:
        body.append("Reply with one line per question, in order.")
    for idx, question in enumerate(questions, start=1):
        body.extend(_question_lines(question, idx=idx, show_index=len(questions) > 1))
    if not body:
        body.append(spec.body)
    body.append(spec.next_tip)
    return fmt(f"**{spec.title}**", SEP, *body)


def build_user_input_request_markup(event: UserInputRequestEvent) -> InlineKeyboardMarkup | None:
    if len(event.questions) != 1:
        return None
    question = event.questions[0]
    if not question.options:
        return None
    rows = [
        [
            InlineKeyboardButton(
                text=option.label,
                callback_data=user_input_callback_data(event.token, 0, option_index),
            )
        ]
        for option_index, option in enumerate(question.options)
    ]
    return InlineKeyboardMarkup(inline_keyboard=rows)


def _question_lines(
    question: UserInputQuestion,
    *,
    idx: int,
    show_index: bool,
) -> list[str]:
    lines: list[str] = []
    title = question.header.strip()
    if title:
        prefix = f"{idx}. " if show_index else ""
        lines.append(f"**{prefix}{title}**")
    prompt = question.question.strip()
    if prompt:
        lines.append(prompt)
    if question.is_secret:
        lines.append("Secret requested. Telegram replies are visible in chat history.")
    for option in question.options:
        description = f" - {option.description}" if option.description else ""
        lines.append(f"- {option.label}{description}")
    return lines
