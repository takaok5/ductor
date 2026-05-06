"""Tests for conservative provider user-input auto-answers."""

from __future__ import annotations

from ductor_bot.cli.stream_events import UserInputOption, UserInputQuestion
from ductor_bot.cli.user_input_auto_reply import auto_answer_user_input
from ductor_bot.cli.user_input_registry import get_pending_user_input_registry
from ductor_bot.session.key import SessionKey


async def test_auto_answer_allows_local_commit_request() -> None:
    registry = get_pending_user_input_registry()
    registry.clear()
    pending = registry.register(
        SessionKey(chat_id=1),
        request_id=1,
        thread_id="th",
        turn_id="turn",
        item_id="item",
        questions=(
            UserInputQuestion(
                id="q1",
                header="Commit approval",
                question="Create the local git commit now?",
                options=[UserInputOption(label="Approve", description="Commit only")],
            ),
        ),
    )

    assert auto_answer_user_input(pending) == {"answers": {"q1": {"answers": ["Approve"]}}}


async def test_auto_answer_allows_commit_when_push_is_explicitly_negated() -> None:
    registry = get_pending_user_input_registry()
    registry.clear()
    pending = registry.register(
        SessionKey(chat_id=1),
        request_id=1,
        thread_id="th",
        turn_id="turn",
        item_id="item",
        questions=(
            UserInputQuestion(
                id="q1",
                header="Commit approval",
                question="Create a local commit without pushing?",
                options=[UserInputOption(label="Yes", description="No push")],
            ),
        ),
    )

    assert auto_answer_user_input(pending) == {"answers": {"q1": {"answers": ["Yes"]}}}


async def test_auto_answer_does_not_answer_push_request() -> None:
    registry = get_pending_user_input_registry()
    registry.clear()
    pending = registry.register(
        SessionKey(chat_id=1),
        request_id=1,
        thread_id="th",
        turn_id="turn",
        item_id="item",
        questions=(
            UserInputQuestion(
                id="q1",
                header="Push approval",
                question="Push the committed changes to origin/dev?",
                options=[UserInputOption(label="Approve", description="Run git push")],
            ),
        ),
    )

    assert auto_answer_user_input(pending) is None
