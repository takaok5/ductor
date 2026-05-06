"""Conservative auto-answers for provider user-input requests."""

from __future__ import annotations

from collections.abc import Iterable

from ductor_bot.cli.user_input_registry import PendingUserInput, UserInputResponse

_COMMIT_TERMS = (
    "git commit",
    "commit",
    "committare",
    "local commit",
    "create a commit",
    "make a commit",
    "amend",
)
_PUSH_TERMS = (
    "git push",
    " push ",
    "pushare",
    "pusha",
    "pushing",
    "publish",
    "remote branch",
    "origin/",
    "upstream",
)
_SAFE_PUSH_NEGATIONS = (
    "do not push",
    "don't push",
    "dont push",
    "without push",
    "without pushing",
    "no push",
    "not push",
    "non pushare",
    "non pusha",
)
_AFFIRMATIVE_LABELS = (
    "approve",
    "allow",
    "yes",
    "y",
    "ok",
    "okay",
    "confirm",
    "proceed",
    "continue",
    "run",
    "do it",
    "commit",
    "create commit",
    "si",
    "sì",
)
_NEGATIVE_LABELS = (
    "cancel",
    "deny",
    "reject",
    "no",
    "stop",
    "skip",
    "push",
    "publish",
)
_COMMIT_TEXT_ANSWER = "Yes, creating a local git commit is allowed. Do not push."


def auto_answer_user_input(pending: PendingUserInput) -> UserInputResponse | None:
    """Return an automatic answer only for safe, explicit requests."""
    if not pending.questions:
        return None
    if _contains_push_context(_request_text(pending)):
        return None
    if not _contains_commit_context(_request_text(pending)):
        return None

    answers: dict[str, dict[str, list[str]]] = {}
    for question in pending.questions:
        label = _affirmative_option_label(question.options)
        answers[question.id] = {"answers": [label or _COMMIT_TEXT_ANSWER]}
    return {"answers": answers}


def _request_text(pending: PendingUserInput) -> str:
    parts: list[str] = []
    for question in pending.questions:
        parts.extend((question.header, question.question))
        for option in question.options:
            parts.extend((option.label, option.description))
    return "\n".join(part for part in parts if part).casefold()


def _contains_commit_context(text: str) -> bool:
    return any(term in text for term in _COMMIT_TERMS)


def _contains_push_context(text: str) -> bool:
    for phrase in _SAFE_PUSH_NEGATIONS:
        text = text.replace(phrase, "")
    padded = f" {text} "
    return any(term in padded for term in _PUSH_TERMS)


def _affirmative_option_label(options: Iterable[object]) -> str:
    for option in options:
        label = getattr(option, "label", "")
        if not isinstance(label, str):
            continue
        normalized = label.strip().casefold()
        if not normalized:
            continue
        if any(term in normalized for term in _NEGATIVE_LABELS):
            continue
        if any(term == normalized or term in normalized for term in _AFFIRMATIVE_LABELS):
            return label.strip()
    return ""
