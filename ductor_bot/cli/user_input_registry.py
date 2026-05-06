"""In-memory registry for provider requests waiting on user input."""

from __future__ import annotations

import asyncio
import contextlib
import secrets
import time
from dataclasses import dataclass
from typing import TypeVar

from ductor_bot.cli.stream_events import UserInputQuestion, UserInputRequestEvent
from ductor_bot.session.key import SessionKey

UserInputResponse = dict[str, dict[str, dict[str, list[str]]]]
T = TypeVar("T")


@dataclass(frozen=True, slots=True)
class UserInputAnswerOutcome:
    """Result of trying to answer a pending provider input request."""

    handled: bool
    label: str = ""
    is_secret: bool = False
    reason: str = ""


@dataclass(slots=True)
class PendingUserInput:
    """One provider request waiting for a Telegram reply."""

    token: str
    key: SessionKey
    request_id: int | str
    thread_id: str
    turn_id: str
    item_id: str
    questions: tuple[UserInputQuestion, ...]
    created_at: float
    _future: asyncio.Future[UserInputResponse]

    async def wait(self) -> UserInputResponse:
        return await self._future

    @property
    def done(self) -> bool:
        return self._future.done()

    def to_event(self) -> UserInputRequestEvent:
        return UserInputRequestEvent(
            type="system",
            subtype="user_input_request",
            token=self.token,
            request_id=self.request_id,
            thread_id=self.thread_id,
            turn_id=self.turn_id,
            item_id=self.item_id,
            chat_id=self.key.chat_id,
            topic_id=self.key.topic_id,
            questions=list(self.questions),
        )


class PendingUserInputRegistry:
    """Process-local registry shared by app-server provider and Telegram UI."""

    def __init__(self) -> None:
        self._by_token: dict[str, PendingUserInput] = {}
        self._by_key: dict[SessionKey, list[str]] = {}

    def clear(self) -> None:
        for pending in list(self._by_token.values()):
            if not pending.done:
                pending._future.cancel()
        self._by_token.clear()
        self._by_key.clear()

    def register(  # noqa: PLR0913
        self,
        key: SessionKey,
        *,
        request_id: int | str,
        thread_id: str,
        turn_id: str,
        item_id: str,
        questions: tuple[UserInputQuestion, ...],
    ) -> PendingUserInput:
        token = self._new_token()
        future: asyncio.Future[UserInputResponse] = asyncio.get_running_loop().create_future()
        pending = PendingUserInput(
            token=token,
            key=key,
            request_id=request_id,
            thread_id=thread_id,
            turn_id=turn_id,
            item_id=item_id,
            questions=questions,
            created_at=time.monotonic(),
            _future=future,
        )
        self._by_token[token] = pending
        self._by_key.setdefault(key, []).append(token)
        return pending

    def unregister(self, pending: PendingUserInput) -> None:
        self._remove(pending)

    def cancel(self, token: str) -> bool:
        pending = self._by_token.get(token)
        if pending is None:
            return False
        self._remove(pending)
        if not pending.done:
            pending._future.cancel()
        return True

    def has_pending_key(self, key: SessionKey) -> bool:
        return any(token in self._by_token for token in self._by_key.get(key, ()))

    def answer_option(
        self,
        token: str,
        *,
        question_index: int,
        option_index: int,
        key: SessionKey | None = None,
    ) -> UserInputAnswerOutcome:
        pending = self._by_token.get(token)
        if pending is None:
            return UserInputAnswerOutcome(handled=False, reason="expired")
        if key is not None and pending.key != key:
            return UserInputAnswerOutcome(handled=False, reason="expired")
        question = _at(pending.questions, question_index)
        if question is None:
            return UserInputAnswerOutcome(handled=False, reason="invalid_question")
        option = _at(tuple(question.options), option_index)
        if option is None:
            return UserInputAnswerOutcome(handled=False, reason="invalid_option")
        response = _response_for_answers(question.id, [option.label])
        return self._complete(
            pending,
            response,
            label=option.label,
            is_secret=question.is_secret,
        )

    def answer_text(self, key: SessionKey, text: str) -> UserInputAnswerOutcome:
        pending = self._latest_for_key(key)
        if pending is None:
            return UserInputAnswerOutcome(handled=False, reason="expired")
        stripped = text.strip()
        if not stripped:
            return UserInputAnswerOutcome(handled=False, reason="empty")
        response = _response_from_text(pending.questions, stripped)
        if not response:
            return UserInputAnswerOutcome(handled=False, reason="empty")
        is_secret = any(question.is_secret for question in pending.questions)
        label = "secret answer" if is_secret else stripped
        return self._complete(pending, response, label=label, is_secret=is_secret)

    def _complete(
        self,
        pending: PendingUserInput,
        response: UserInputResponse,
        *,
        label: str,
        is_secret: bool,
    ) -> UserInputAnswerOutcome:
        self._remove(pending)
        if pending.done:
            return UserInputAnswerOutcome(handled=False, reason="completed")
        pending._future.set_result(response)
        return UserInputAnswerOutcome(handled=True, label=label, is_secret=is_secret)

    def _latest_for_key(self, key: SessionKey) -> PendingUserInput | None:
        tokens = self._by_key.get(key)
        if not tokens:
            return None
        for token in reversed(tokens):
            pending = self._by_token.get(token)
            if pending is not None:
                return pending
        return None

    def _remove(self, pending: PendingUserInput) -> None:
        self._by_token.pop(pending.token, None)
        tokens = self._by_key.get(pending.key)
        if tokens is None:
            return
        with contextlib.suppress(ValueError):
            tokens.remove(pending.token)
        if not tokens:
            self._by_key.pop(pending.key, None)

    def _new_token(self) -> str:
        while True:
            token = secrets.token_urlsafe(6)
            if token not in self._by_token:
                return token


def _response_for_answers(question_id: str, answers: list[str]) -> UserInputResponse:
    return {"answers": {question_id: {"answers": answers}}}


def _response_from_text(
    questions: tuple[UserInputQuestion, ...],
    text: str,
) -> UserInputResponse:
    if not questions:
        return {"answers": {"answer": {"answers": [text]}}}
    if len(questions) == 1:
        return _response_for_answers(questions[0].id, [text])
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    if not lines:
        return {}
    answers: dict[str, dict[str, list[str]]] = {}
    for question, answer in zip(questions, lines, strict=False):
        answers[question.id] = {"answers": [answer]}
    return {"answers": answers}


def _at(values: tuple[T, ...], index: int) -> T | None:
    if index < 0 or index >= len(values):
        return None
    return values[index]


_SHARED_REGISTRY = PendingUserInputRegistry()


def get_pending_user_input_registry() -> PendingUserInputRegistry:
    return _SHARED_REGISTRY
