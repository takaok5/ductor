"""Unit tests for Telegram message dispatch helpers."""

from __future__ import annotations

from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from ductor_bot.cli.stream_events import UserInputOption, UserInputQuestion, UserInputRequestEvent
from ductor_bot.messenger.telegram.message_dispatch import (
    _REACTION_DEFAULT,
    _REACTION_SYSTEM,
    _REACTION_THINKING,
    NonStreamingDispatch,
    ReactionTracker,
    StreamingDispatch,
    _clear_user_input_notice_cache,
    run_non_streaming_message,
    run_streaming_message,
)
from ductor_bot.orchestrator.registry import OrchestratorResult
from ductor_bot.session.key import SessionKey


def _make_bot() -> MagicMock:
    bot = MagicMock()
    bot.set_message_reaction = AsyncMock()
    return bot


def _emitted_emojis(bot: MagicMock) -> list[str | None]:
    """Extract the emoji arg from each set_message_reaction call.

    Returns None for "clear" calls (empty reaction list) and the emoji
    string otherwise. Assumes every call had exactly one ReactionTypeEmoji.
    """
    out: list[str | None] = []
    for call in bot.set_message_reaction.call_args_list:
        reactions = call.kwargs.get("reaction", [])
        if not reactions:
            out.append(None)
        else:
            out.append(reactions[0].emoji)
    return out


class _MirrorProbe:
    def __init__(self) -> None:
        self.finished = False
        self.calls: list[tuple[str, str]] = []

    def begin(self) -> None:
        self.calls.append(("begin", ""))

    def append_text(self, text: str) -> None:
        self.calls.append(("text", text))

    def mark_tool(self, tool_name: str) -> None:
        self.calls.append(("tool", tool_name))

    def mark_system(self, status: str) -> None:
        self.calls.append(("system", status))

    def mark_reasoning(self, delta: str) -> None:
        self.calls.append(("reasoning", delta))

    def mark_waiting_for_input(self) -> None:
        self.calls.append(("input", ""))

    def complete(self, final_text: str) -> None:
        self.finished = True
        self.calls.append(("complete", final_text))

    def cancel(self) -> None:
        self.calls.append(("cancel", ""))


async def test_reaction_tracker_disabled_is_noop() -> None:
    bot = _make_bot()
    tracker = ReactionTracker(bot, chat_id=1, message_id=42, enabled=False)

    await tracker.set_thinking()
    await tracker.set_tool("Read")
    await tracker.set_system()
    await tracker.clear()

    bot.set_message_reaction.assert_not_awaited()


async def test_reaction_tracker_stages_map_to_emoji() -> None:
    bot = _make_bot()
    tracker = ReactionTracker(bot, chat_id=1, message_id=42, enabled=True)

    await tracker.set_thinking()
    await tracker.set_tool("Read")  # 👀
    await tracker.set_tool("Edit")  # ✍️
    await tracker.set_tool("Bash")  # 👨‍💻
    await tracker.set_tool("UnknownTool")  # fallback → default (🤔)
    await tracker.set_system()
    await tracker.clear()

    emitted = _emitted_emojis(bot)
    assert emitted == [
        _REACTION_THINKING,
        "\U0001f440",
        "✍️",
        "\U0001f468‍\U0001f4bb",
        _REACTION_DEFAULT,
        _REACTION_SYSTEM,
        None,  # clear emits empty reaction list
    ]


async def test_reaction_tracker_dedups_consecutive_same_stage() -> None:
    bot = _make_bot()
    tracker = ReactionTracker(bot, chat_id=1, message_id=42, enabled=True)

    await tracker.set_thinking()
    await tracker.set_thinking()  # dedup: no second call
    await tracker.set_thinking()  # dedup: no third call

    assert bot.set_message_reaction.await_count == 1


async def test_reaction_tracker_swallows_errors() -> None:
    bot = _make_bot()
    bot.set_message_reaction.side_effect = RuntimeError("bad request")
    tracker = ReactionTracker(bot, chat_id=1, message_id=42, enabled=True)

    # Must not raise despite the underlying call raising.
    await tracker.set_thinking()
    await tracker.set_tool("Edit")
    await tracker.clear()

    # Every call still attempted the bot API — it just did not propagate.
    assert bot.set_message_reaction.await_count >= 1


async def test_non_streaming_reacts_on_trigger_message_not_reply_to() -> None:
    """MED #10: reaction anchors on the user's current trigger, not reply_to.

    Previously ``run_non_streaming_message`` used ``reply_to.message_id``
    for the tracker. When ``reply_to`` pointed at a prior bot message
    (e.g., the message quoted in a user reply) the reaction landed on the
    wrong message, diverging from the streaming path which always uses
    the current trigger.
    """
    bot = _make_bot()

    trigger = MagicMock()
    trigger.message_id = 777  # user's current message

    replied_to = MagicMock()
    replied_to.message_id = 123  # prior bot message the user replied to

    scene = MagicMock()
    scene.status_reaction = True
    scene.technical_footer = False

    orchestrator = MagicMock()
    result = MagicMock()
    result.text = "reply"
    result.model_name = None
    orchestrator.handle_message = AsyncMock(return_value=result)

    dispatch = NonStreamingDispatch(
        bot=bot,
        orchestrator=orchestrator,
        key=SessionKey(chat_id=1),
        text="hello",
        allowed_roots=[Path("/tmp")],
        message=trigger,
        reply_to=replied_to,
        scene_config=scene,
    )

    with (
        patch(
            "ductor_bot.messenger.telegram.message_dispatch.send_rich",
            new_callable=AsyncMock,
        ),
        patch("ductor_bot.messenger.telegram.message_dispatch.TypingContext") as typing_ctx,
    ):
        typing_ctx.return_value.__aenter__ = AsyncMock()
        typing_ctx.return_value.__aexit__ = AsyncMock()
        await run_non_streaming_message(dispatch)

    # Every reaction call must target the trigger message, never reply_to.
    assert bot.set_message_reaction.await_count >= 1
    for call in bot.set_message_reaction.call_args_list:
        assert call.kwargs["message_id"] == 777, (
            f"expected reaction on trigger (777), got {call.kwargs['message_id']}"
        )


async def test_non_streaming_labels_provider_response() -> None:
    bot = _make_bot()
    trigger = MagicMock()
    trigger.message_id = 778

    orch = MagicMock()
    orch.config.provider = "codex"
    orch.handle_message = AsyncMock(return_value=OrchestratorResult(text="Fatto"))

    dispatch = NonStreamingDispatch(
        bot=bot,
        orchestrator=orch,
        key=SessionKey(chat_id=1),
        text="hello",
        allowed_roots=[Path("/tmp")],
        message=trigger,
        reply_to=trigger,
    )

    with (
        patch(
            "ductor_bot.messenger.telegram.message_dispatch.build_contextual_reply_keyboard",
            new_callable=AsyncMock,
            return_value=None,
        ),
        patch(
            "ductor_bot.messenger.telegram.message_dispatch.send_rich",
            new_callable=AsyncMock,
        ) as send_rich_mock,
        patch("ductor_bot.messenger.telegram.message_dispatch.TypingContext") as typing_ctx,
    ):
        typing_ctx.return_value.__aenter__ = AsyncMock()
        typing_ctx.return_value.__aexit__ = AsyncMock()
        await run_non_streaming_message(dispatch)

    assert send_rich_mock.await_args.args[2] == "**Risposta Codex**\n\nFatto"


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(pytest.main([__file__, "-v"]))


async def test_streaming_reasoning_only_still_sends_final_answer() -> None:
    """Reasoning text must never suppress the final Telegram answer."""
    from ductor_bot.config import StreamingConfig

    bot = _make_bot()
    bot.send_message = AsyncMock(return_value=MagicMock())
    message = MagicMock()
    message.message_id = 55

    editor = MagicMock()
    editor.has_content = False
    editor.append_text = AsyncMock()
    editor.append_tool = AsyncMock()
    editor.append_system = AsyncMock()
    editor.finalize = AsyncMock()

    orch = MagicMock()
    orch.config.provider = "codex"

    async def _handle_streaming(*_args, **kwargs):
        await kwargs["on_reasoning_delta"]("I am thinking through the patch")
        return OrchestratorResult(text="Final answer delivered")

    orch.handle_message_streaming = AsyncMock(side_effect=_handle_streaming)

    dispatch = StreamingDispatch(
        bot=bot,
        orchestrator=orch,
        message=message,
        key=SessionKey(chat_id=1),
        text="hello",
        streaming_cfg=StreamingConfig(
            show_reasoning_stream=True,
            show_tool_progress=True,
            show_thinking_indicator=False,
        ),
        allowed_roots=[Path("/tmp")],
    )

    with (
        patch(
            "ductor_bot.messenger.telegram.message_dispatch.create_stream_editor",
            return_value=editor,
        ),
        patch(
            "ductor_bot.messenger.telegram.message_dispatch.send_rich",
            new_callable=AsyncMock,
        ) as send_rich_mock,
        patch(
            "ductor_bot.messenger.telegram.message_dispatch.send_files_from_text",
            new_callable=AsyncMock,
        ) as send_files_mock,
        patch("ductor_bot.messenger.telegram.message_dispatch.TypingContext") as typing_ctx,
    ):
        typing_ctx.return_value.__aenter__ = AsyncMock()
        typing_ctx.return_value.__aexit__ = AsyncMock()

        result = await run_streaming_message(dispatch)

    assert result == "Final answer delivered"
    send_rich_mock.assert_awaited_once()
    assert send_rich_mock.await_args.args[2] == "**Risposta Codex**\n\nFinal answer delivered"
    send_files_mock.assert_not_awaited()


async def test_streaming_first_text_chunk_labels_provider_response() -> None:
    from ductor_bot.config import StreamingConfig

    bot = _make_bot()
    message = MagicMock()
    message.message_id = 56

    editor = MagicMock()
    editor.has_content = True
    editor.append_text = AsyncMock()
    editor.append_tool = AsyncMock()
    editor.append_system = AsyncMock()
    editor.finalize = AsyncMock()

    orch = MagicMock()
    orch.config.provider = "codex"

    async def _handle_streaming(*_args, **kwargs):
        await kwargs["on_text_delta"]("Prima riga")
        return OrchestratorResult(text="Prima riga")

    orch.handle_message_streaming = AsyncMock(side_effect=_handle_streaming)

    dispatch = StreamingDispatch(
        bot=bot,
        orchestrator=orch,
        message=message,
        key=SessionKey(chat_id=1),
        text="hello",
        streaming_cfg=StreamingConfig(),
        allowed_roots=[Path("/tmp")],
    )

    with (
        patch(
            "ductor_bot.messenger.telegram.message_dispatch.create_stream_editor",
            return_value=editor,
        ),
        patch(
            "ductor_bot.messenger.telegram.message_dispatch.send_rich",
            new_callable=AsyncMock,
        ) as send_rich_mock,
        patch(
            "ductor_bot.messenger.telegram.message_dispatch.send_files_from_text",
            new_callable=AsyncMock,
        ),
        patch("ductor_bot.messenger.telegram.message_dispatch.TypingContext") as typing_ctx,
    ):
        typing_ctx.return_value.__aenter__ = AsyncMock()
        typing_ctx.return_value.__aexit__ = AsyncMock()
        await run_streaming_message(dispatch)

    assert editor.append_text.await_args.args[0] == "**Risposta Codex**\n\nPrima riga"
    send_rich_mock.assert_not_awaited()


async def test_streaming_updates_lunel_stream_mirror() -> None:
    from ductor_bot.config import StreamingConfig

    bot = _make_bot()
    message = MagicMock()
    message.message_id = 57

    editor = MagicMock()
    editor.has_content = True
    editor.append_text = AsyncMock()
    editor.append_tool = AsyncMock()
    editor.append_system = AsyncMock()
    editor.finalize = AsyncMock()

    mirror = _MirrorProbe()
    orch = MagicMock()
    orch.config.provider = "codex"

    async def _handle_streaming(*_args, **kwargs):
        await kwargs["on_text_delta"]("Prima riga")
        await kwargs["on_tool_activity"]("Read")
        return OrchestratorResult(text="Prima riga")

    orch.handle_message_streaming = AsyncMock(side_effect=_handle_streaming)

    dispatch = StreamingDispatch(
        bot=bot,
        orchestrator=orch,
        message=message,
        key=SessionKey(chat_id=1),
        text="hello",
        streaming_cfg=StreamingConfig(),
        allowed_roots=[Path("/tmp")],
    )

    with (
        patch(
            "ductor_bot.messenger.telegram.message_dispatch.create_stream_editor",
            return_value=editor,
        ),
        patch(
            "ductor_bot.messenger.telegram.message_dispatch.create_stream_mirror",
            return_value=mirror,
        ),
        patch(
            "ductor_bot.messenger.telegram.message_dispatch.send_rich",
            new_callable=AsyncMock,
        ),
        patch(
            "ductor_bot.messenger.telegram.message_dispatch.send_files_from_text",
            new_callable=AsyncMock,
        ),
        patch("ductor_bot.messenger.telegram.message_dispatch.TypingContext") as typing_ctx,
    ):
        typing_ctx.return_value.__aenter__ = AsyncMock()
        typing_ctx.return_value.__aexit__ = AsyncMock()
        await run_streaming_message(dispatch)

    assert ("begin", "") in mirror.calls
    assert ("text", "Prima riga") in mirror.calls
    assert ("tool", "Read") in mirror.calls
    assert ("complete", "Prima riga") in mirror.calls
    assert ("cancel", "") not in mirror.calls


async def test_streaming_tool_progress_can_be_disabled() -> None:
    from ductor_bot.config import StreamingConfig

    bot = _make_bot()
    message = MagicMock()
    message.message_id = 77

    editor = MagicMock()
    editor.has_content = False
    editor.append_text = AsyncMock()
    editor.append_tool = AsyncMock()
    editor.append_system = AsyncMock()
    editor.finalize = AsyncMock()

    orch = MagicMock()

    async def _handle_streaming(*_args, **kwargs):
        await kwargs["on_tool_activity"]("Read")
        return OrchestratorResult(text="done", stream_fallback=True)

    orch.handle_message_streaming = AsyncMock(side_effect=_handle_streaming)

    dispatch = StreamingDispatch(
        bot=bot,
        orchestrator=orch,
        message=message,
        key=SessionKey(chat_id=1),
        text="hello",
        streaming_cfg=StreamingConfig(show_tool_progress=False),
        allowed_roots=[Path("/tmp")],
    )

    with (
        patch(
            "ductor_bot.messenger.telegram.message_dispatch.create_stream_editor",
            return_value=editor,
        ),
        patch(
            "ductor_bot.messenger.telegram.message_dispatch.send_rich",
            new_callable=AsyncMock,
        ),
        patch(
            "ductor_bot.messenger.telegram.message_dispatch.send_files_from_text",
            new_callable=AsyncMock,
        ),
        patch("ductor_bot.messenger.telegram.message_dispatch.TypingContext") as typing_ctx,
    ):
        typing_ctx.return_value.__aenter__ = AsyncMock()
        typing_ctx.return_value.__aexit__ = AsyncMock()
        await run_streaming_message(dispatch)

    editor.append_tool.assert_not_awaited()


async def test_streaming_renders_user_input_request() -> None:
    from ductor_bot.config import StreamingConfig

    _clear_user_input_notice_cache()
    bot = _make_bot()
    message = MagicMock()
    message.message_id = 88

    editor = MagicMock()
    editor.has_content = False
    editor.append_text = AsyncMock()
    editor.append_tool = AsyncMock()
    editor.append_system = AsyncMock()
    editor.finalize = AsyncMock()

    request_event = UserInputRequestEvent(
        type="system",
        subtype="user_input_request",
        token="abc123",
        request_id=51,
        thread_id="th-input",
        turn_id="turn-input",
        item_id="item-input",
        chat_id=1,
        topic_id=None,
        questions=[
            UserInputQuestion(
                id="q1",
                header="Plan approval",
                question="Approve this plan?",
                options=[UserInputOption(label="Approve", description="Proceed")],
            )
        ],
    )

    orch = MagicMock()

    async def _handle_streaming(*_args, **kwargs):
        await kwargs["on_user_input_request"](request_event)
        return OrchestratorResult(text="done", stream_fallback=True)

    orch.handle_message_streaming = AsyncMock(side_effect=_handle_streaming)

    dispatch = StreamingDispatch(
        bot=bot,
        orchestrator=orch,
        message=message,
        key=SessionKey(chat_id=1),
        text="/plan draft",
        streaming_cfg=StreamingConfig(),
        allowed_roots=[Path("/tmp")],
    )

    with (
        patch(
            "ductor_bot.messenger.telegram.message_dispatch.create_stream_editor",
            return_value=editor,
        ),
        patch(
            "ductor_bot.messenger.telegram.message_dispatch.send_rich",
            new_callable=AsyncMock,
        ) as send_rich_mock,
        patch(
            "ductor_bot.messenger.telegram.message_dispatch.send_files_from_text",
            new_callable=AsyncMock,
        ),
        patch("ductor_bot.messenger.telegram.message_dispatch.TypingContext") as typing_ctx,
    ):
        typing_ctx.return_value.__aenter__ = AsyncMock()
        typing_ctx.return_value.__aexit__ = AsyncMock()
        await run_streaming_message(dispatch)

    request_call = send_rich_mock.await_args_list[0]
    assert "Approve this plan?" in request_call.args[2]
    markup = request_call.args[3].reply_markup
    assert markup.inline_keyboard[0][0].callback_data == "cui:abc123:0:0"


async def test_streaming_updates_duplicate_user_input_request_notice() -> None:
    from ductor_bot.config import StreamingConfig

    _clear_user_input_notice_cache()
    bot = _make_bot()
    bot.edit_message_text = AsyncMock()
    message = MagicMock()
    message.message_id = 88

    editor = MagicMock()
    editor.has_content = False
    editor.append_text = AsyncMock()
    editor.append_tool = AsyncMock()
    editor.append_system = AsyncMock()
    editor.finalize = AsyncMock()

    def _request(token: str) -> UserInputRequestEvent:
        return UserInputRequestEvent(
            type="system",
            subtype="user_input_request",
            token=token,
            request_id=51,
            thread_id="th-input",
            turn_id="turn-input",
            item_id="item-input",
            chat_id=1,
            topic_id=None,
            questions=[
                UserInputQuestion(
                    id="q1",
                    header="Plan approval",
                    question="Approve this plan?",
                    options=[UserInputOption(label="Approve", description="Proceed")],
                )
            ],
        )

    orch = MagicMock()

    async def _handle_streaming(*_args, **kwargs):
        await kwargs["on_user_input_request"](_request("first"))
        await kwargs["on_user_input_request"](_request("second"))
        return OrchestratorResult(text="done", stream_fallback=True)

    orch.handle_message_streaming = AsyncMock(side_effect=_handle_streaming)
    sent_msg = MagicMock()
    sent_msg.message_id = 123

    dispatch = StreamingDispatch(
        bot=bot,
        orchestrator=orch,
        message=message,
        key=SessionKey(chat_id=1),
        text="/plan draft",
        streaming_cfg=StreamingConfig(),
        allowed_roots=[Path("/tmp")],
    )

    with (
        patch(
            "ductor_bot.messenger.telegram.message_dispatch.create_stream_editor",
            return_value=editor,
        ),
        patch(
            "ductor_bot.messenger.telegram.message_dispatch.send_rich",
            new_callable=AsyncMock,
            return_value=sent_msg,
        ) as send_rich_mock,
        patch(
            "ductor_bot.messenger.telegram.message_dispatch.send_files_from_text",
            new_callable=AsyncMock,
        ),
        patch("ductor_bot.messenger.telegram.message_dispatch.TypingContext") as typing_ctx,
    ):
        typing_ctx.return_value.__aenter__ = AsyncMock()
        typing_ctx.return_value.__aexit__ = AsyncMock()
        await run_streaming_message(dispatch)

    assert send_rich_mock.await_count == 2
    request_call = send_rich_mock.await_args_list[0]
    assert "Approve this plan?" in request_call.args[2]
    bot.edit_message_text.assert_awaited_once()
    assert bot.edit_message_text.call_args.kwargs["message_id"] == 123
    markup = bot.edit_message_text.call_args.kwargs["reply_markup"]
    assert markup.inline_keyboard[0][0].callback_data == "cui:second:0:0"
    _clear_user_input_notice_cache()
