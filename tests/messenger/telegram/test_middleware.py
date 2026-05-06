"""Tests for AuthMiddleware and SequentialMiddleware."""

from __future__ import annotations

import asyncio
from typing import cast
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from aiogram.types import Message, TelegramObject


def _make_message(
    chat_id: int = 1,
    user_id: int = 100,
    text: str = "hello",
    *,
    topic_thread_id: int | None = None,
    chat_type: str = "private",
) -> MagicMock:
    """Create a mock aiogram Message."""
    msg = MagicMock(spec=Message)
    msg.chat = MagicMock()
    msg.chat.id = chat_id
    msg.chat.type = chat_type
    msg.from_user = MagicMock()
    msg.from_user.id = user_id
    msg.text = text
    msg.message_id = 1
    msg.is_topic_message = topic_thread_id is not None
    msg.message_thread_id = topic_thread_id
    return msg


class TestAuthMiddleware:
    """Test user ID filtering middleware."""

    async def test_allowed_user_passes(self) -> None:
        from ductor_bot.messenger.telegram.middleware import AuthMiddleware

        mw = AuthMiddleware(allowed_user_ids={100, 200})
        handler = AsyncMock(return_value="ok")
        msg = _make_message(user_id=100)

        result = await mw(handler, msg, {})
        handler.assert_called_once()
        assert result == "ok"

    async def test_blocked_user_dropped(self) -> None:
        from ductor_bot.messenger.telegram.middleware import AuthMiddleware

        mw = AuthMiddleware(allowed_user_ids={100})
        handler = AsyncMock()
        msg = _make_message(user_id=999)

        result = await mw(handler, msg, {})
        handler.assert_not_called()
        assert result is None

    async def test_no_from_user_dropped(self) -> None:
        from ductor_bot.messenger.telegram.middleware import AuthMiddleware

        mw = AuthMiddleware(allowed_user_ids={100})
        handler = AsyncMock()
        msg = _make_message()
        msg.from_user = None

        result = await mw(handler, msg, {})
        handler.assert_not_called()
        assert result is None

    async def test_non_message_event_passes(self) -> None:
        from ductor_bot.messenger.telegram.middleware import AuthMiddleware

        mw = AuthMiddleware(allowed_user_ids={100})
        handler = AsyncMock(return_value="pass")
        event = cast("TelegramObject", object())  # Not a Message or CallbackQuery

        result = await mw(handler, event, {})
        handler.assert_called_once()
        assert result == "pass"

    async def test_group_allowed_group_and_user_passes(self) -> None:
        """Message passes when both group and user are allowlisted."""
        from ductor_bot.messenger.telegram.middleware import AuthMiddleware

        mw = AuthMiddleware(allowed_user_ids={100}, allowed_group_ids={-1001})
        handler = AsyncMock(return_value="ok")
        msg = _make_message(user_id=100, chat_type="group", chat_id=-1001)

        result = await mw(handler, msg, {})
        handler.assert_called_once()
        assert result == "ok"

    async def test_group_blocked_group(self) -> None:
        """Message dropped when group is not in allowed_group_ids."""
        from ductor_bot.messenger.telegram.middleware import AuthMiddleware

        mw = AuthMiddleware(allowed_user_ids={100}, allowed_group_ids={-1002})
        handler = AsyncMock()
        msg = _make_message(user_id=100, chat_type="group", chat_id=-1001)

        result = await mw(handler, msg, {})
        handler.assert_not_called()
        assert result is None

    async def test_group_blocked_user_in_allowed_group(self) -> None:
        """Message dropped when user is not allowed, even if group is."""
        from ductor_bot.messenger.telegram.middleware import AuthMiddleware

        mw = AuthMiddleware(allowed_user_ids={100}, allowed_group_ids={-1001})
        handler = AsyncMock()
        msg = _make_message(user_id=999, chat_type="group", chat_id=-1001)

        result = await mw(handler, msg, {})
        handler.assert_not_called()
        assert result is None

    async def test_group_empty_group_ids_blocks_all(self) -> None:
        """Empty allowed_group_ids means no groups are allowed (fail-closed)."""
        from ductor_bot.messenger.telegram.middleware import AuthMiddleware

        mw = AuthMiddleware(allowed_user_ids={100})
        handler = AsyncMock()
        msg = _make_message(user_id=100, chat_type="group", chat_id=-1001)

        result = await mw(handler, msg, {})
        handler.assert_not_called()
        assert result is None

    async def test_supergroup_uses_group_check(self) -> None:
        """Supergroups also go through group allowlist check."""
        from ductor_bot.messenger.telegram.middleware import AuthMiddleware

        mw = AuthMiddleware(allowed_user_ids={100}, allowed_group_ids={-1001})
        handler = AsyncMock(return_value="ok")
        msg = _make_message(user_id=100, chat_type="supergroup", chat_id=-1001)

        result = await mw(handler, msg, {})
        handler.assert_called_once()
        assert result == "ok"

    async def test_private_message_ignores_group_ids(self) -> None:
        """Private messages only check allowed_user_ids, not group IDs."""
        from ductor_bot.messenger.telegram.middleware import AuthMiddleware

        mw = AuthMiddleware(allowed_user_ids={100}, allowed_group_ids=set())
        handler = AsyncMock(return_value="ok")
        msg = _make_message(user_id=100, chat_type="private")

        result = await mw(handler, msg, {})
        handler.assert_called_once()
        assert result == "ok"

    async def test_callback_query_in_group_checks_both(self) -> None:
        """CallbackQuery from a group enforces both group and user checks."""
        from aiogram.types import CallbackQuery

        from ductor_bot.messenger.telegram.middleware import AuthMiddleware

        mw = AuthMiddleware(allowed_user_ids={100}, allowed_group_ids={-1001})
        handler = AsyncMock(return_value="ok")

        cb = MagicMock(spec=CallbackQuery)
        cb.from_user = MagicMock()
        cb.from_user.id = 100
        cb.message = MagicMock()
        cb.message.chat = MagicMock()
        cb.message.chat.type = "group"
        cb.message.chat.id = -1001

        result = await mw(handler, cb, {})
        handler.assert_called_once()
        assert result == "ok"

    async def test_callback_query_blocked_group(self) -> None:
        """CallbackQuery from an unauthorized group is dropped."""
        from aiogram.types import CallbackQuery

        from ductor_bot.messenger.telegram.middleware import AuthMiddleware

        mw = AuthMiddleware(allowed_user_ids={100}, allowed_group_ids={-1002})
        handler = AsyncMock()

        cb = MagicMock(spec=CallbackQuery)
        cb.from_user = MagicMock()
        cb.from_user.id = 100
        cb.message = MagicMock()
        cb.message.chat = MagicMock()
        cb.message.chat.type = "group"
        cb.message.chat.id = -1001

        result = await mw(handler, cb, {})
        handler.assert_not_called()
        assert result is None

    async def test_on_rejected_fires_for_blocked_group(self) -> None:
        """on_rejected callback fires when a group message is rejected."""
        from ductor_bot.messenger.telegram.middleware import AuthMiddleware

        calls: list[tuple[int, str, str]] = []
        mw = AuthMiddleware(
            allowed_user_ids={100},
            allowed_group_ids={-1002},
            on_rejected=lambda cid, ct, t: calls.append((cid, ct, t)),
        )
        handler = AsyncMock()
        msg = _make_message(user_id=100, chat_type="group", chat_id=-1001)
        msg.chat.title = "Bad Group"

        await mw(handler, msg, {})
        assert calls == [(-1001, "group", "Bad Group")]
        handler.assert_not_called()

    async def test_on_rejected_not_fired_for_allowed_group(self) -> None:
        """on_rejected does NOT fire when the group is allowed."""
        from ductor_bot.messenger.telegram.middleware import AuthMiddleware

        calls: list[tuple[int, str, str]] = []
        mw = AuthMiddleware(
            allowed_user_ids={100},
            allowed_group_ids={-1001},
            on_rejected=lambda cid, ct, t: calls.append((cid, ct, t)),
        )
        handler = AsyncMock(return_value="ok")
        msg = _make_message(user_id=100, chat_type="group", chat_id=-1001)

        await mw(handler, msg, {})
        assert calls == []
        handler.assert_called_once()

    async def test_on_rejected_not_fired_for_private_chat(self) -> None:
        """on_rejected does NOT fire for rejected private messages."""
        from ductor_bot.messenger.telegram.middleware import AuthMiddleware

        calls: list[tuple[int, str, str]] = []
        mw = AuthMiddleware(
            allowed_user_ids={100},
            on_rejected=lambda cid, ct, t: calls.append((cid, ct, t)),
        )
        handler = AsyncMock()
        msg = _make_message(user_id=999, chat_type="private")

        await mw(handler, msg, {})
        assert calls == []


class TestSequentialMiddleware:
    """Test dedup + per-chat sequential lock."""

    async def test_sequential_processing(self) -> None:
        from ductor_bot.messenger.telegram.middleware import SequentialMiddleware

        mw = SequentialMiddleware()
        call_order: list[int] = []

        async def handler(_event: object, _data: dict[str, object]) -> None:
            call_order.append(1)
            await asyncio.sleep(0.01)
            call_order.append(2)

        msg = _make_message(chat_id=1)
        await mw(handler, msg, {})
        assert call_order == [1, 2]

    async def test_duplicate_message_dropped(self) -> None:
        from ductor_bot.messenger.telegram.middleware import SequentialMiddleware

        mw = SequentialMiddleware()
        handler = AsyncMock()
        msg = _make_message(chat_id=1)
        msg.message_id = 42

        # First call goes through
        await mw(handler, msg, {})
        assert handler.call_count == 1

        # Same message_id is deduped
        await mw(handler, msg, {})
        assert handler.call_count == 1

    async def test_abort_trigger_bypasses_lock(self) -> None:
        from ductor_bot.messenger.telegram.middleware import SequentialMiddleware

        mw = SequentialMiddleware()
        abort_handler = AsyncMock(return_value=True)
        mw.set_abort_handler(abort_handler)

        handler = AsyncMock()
        msg = _make_message(chat_id=1, text="/stop")

        result = await mw(handler, msg, {})
        abort_handler.assert_called_once()
        handler.assert_not_called()
        assert result is None

    async def test_natural_abort_words_reach_handler(self) -> None:
        from ductor_bot.messenger.telegram.middleware import SequentialMiddleware

        mw = SequentialMiddleware()
        abort_handler = AsyncMock(return_value=True)
        mw.set_abort_handler(abort_handler)

        for index, word in enumerate(
            ("stop", "abort", "halt", "wait", "hold", "exit", "quit", "cancel", "stopp", "warte"),
            start=1,
        ):
            handler = AsyncMock(return_value="handled")
            msg = _make_message(chat_id=1, text=word)
            msg.message_id = index
            result = await mw(handler, msg, {})
            assert result == "handled"
            handler.assert_called_once()

        abort_handler.assert_not_called()

    async def test_non_abort_reaches_handler(self) -> None:
        from ductor_bot.messenger.telegram.middleware import SequentialMiddleware

        mw = SequentialMiddleware()
        abort_handler = AsyncMock(return_value=False)
        mw.set_abort_handler(abort_handler)

        handler = AsyncMock(return_value="handled")
        msg = _make_message(chat_id=1, text="hello there")

        await mw(handler, msg, {})
        handler.assert_called_once()

    async def test_stop_all_command_uses_quick_handler_for_confirmation(self) -> None:
        from ductor_bot.messenger.telegram.middleware import SequentialMiddleware

        mw = SequentialMiddleware()
        quick_handler = AsyncMock(return_value=True)
        abort_all_handler = AsyncMock(return_value=True)
        mw.set_quick_command_handler(quick_handler)
        mw.set_abort_all_handler(abort_all_handler)

        handler = AsyncMock()
        msg = _make_message(chat_id=1, text="/stop_all")

        result = await mw(handler, msg, {})
        quick_handler.assert_awaited_once()
        abort_all_handler.assert_not_called()
        handler.assert_not_called()
        assert result is None

    async def test_stop_all_command_does_not_trigger_abort_handlers(self) -> None:
        from ductor_bot.messenger.telegram.middleware import SequentialMiddleware

        mw = SequentialMiddleware()
        abort_handler = AsyncMock(return_value=True)
        abort_all_handler = AsyncMock(return_value=True)
        mw.set_abort_handler(abort_handler)
        mw.set_abort_all_handler(abort_all_handler)

        handler = AsyncMock()
        msg = _make_message(chat_id=1, text="/stop_all")

        await mw(handler, msg, {})
        handler.assert_called_once()
        abort_all_handler.assert_not_called()
        abort_handler.assert_not_called()

    async def test_single_stop_uses_abort_not_abort_all(self) -> None:
        """'stop' should trigger abort, NOT abort_all."""
        from ductor_bot.messenger.telegram.middleware import SequentialMiddleware

        mw = SequentialMiddleware()
        abort_handler = AsyncMock(return_value=True)
        abort_all_handler = AsyncMock(return_value=True)
        mw.set_abort_handler(abort_handler)
        mw.set_abort_all_handler(abort_all_handler)

        handler = AsyncMock()
        msg = _make_message(chat_id=1, text="/stop")

        await mw(handler, msg, {})
        abort_handler.assert_called_once()
        abort_all_handler.assert_not_called()

    async def test_quick_command_bypasses_lock(self) -> None:
        from ductor_bot.messenger.telegram.middleware import SequentialMiddleware

        mw = SequentialMiddleware()
        quick_handler = AsyncMock(return_value=True)
        mw.set_quick_command_handler(quick_handler)

        handler = AsyncMock()
        msg = _make_message(chat_id=1, text="/status")

        result = await mw(handler, msg, {})
        quick_handler.assert_called_once_with(1, msg)
        handler.assert_not_called()
        assert result is None

    async def test_quick_command_while_lock_held(self) -> None:
        """Quick command responds immediately even while a CLI call holds the lock."""
        from ductor_bot.messenger.telegram.middleware import SequentialMiddleware

        mw = SequentialMiddleware()
        results: list[str] = []

        async def quick_handler(_chat_id: int, _message: object) -> bool:
            results.append("quick")
            return True

        mw.set_quick_command_handler(quick_handler)

        lock_acquired = asyncio.Event()
        release = asyncio.Event()

        async def slow_handler(_event: object, _data: dict[str, object]) -> None:
            lock_acquired.set()
            await release.wait()
            results.append("slow")

        slow_msg = _make_message(chat_id=1, text="do something long")
        task = asyncio.create_task(mw(slow_handler, slow_msg, {}))
        await lock_acquired.wait()

        quick_msg = _make_message(chat_id=1, text="/cron")
        quick_msg.message_id = 2
        await mw(AsyncMock(), quick_msg, {})

        assert results == ["quick"]

        release.set()
        await task
        assert results == ["quick", "slow"]

    async def test_non_quick_command_blocks_normally(self) -> None:
        from ductor_bot.messenger.telegram.middleware import SequentialMiddleware

        mw = SequentialMiddleware()
        quick_handler = AsyncMock(return_value=True)
        mw.set_quick_command_handler(quick_handler)

        handler = AsyncMock(return_value="handled")
        msg = _make_message(chat_id=1, text="/restart")

        await mw(handler, msg, {})
        quick_handler.assert_not_called()
        handler.assert_called_once()

    async def test_pending_input_handler_bypasses_locked_queue(self) -> None:
        from ductor_bot.messenger.telegram.middleware import SequentialMiddleware

        mw = SequentialMiddleware()
        pending_handler = AsyncMock(return_value=True)
        mw.set_pending_input_handler(pending_handler)
        handler = AsyncMock(return_value="queued")
        msg = _make_message(chat_id=1, text="Approve")
        lock = mw.get_lock((1, None))

        async with lock:
            result = await mw(handler, msg, {})

        assert result is None
        pending_handler.assert_awaited_once_with(1, msg)
        handler.assert_not_awaited()
        assert mw.has_pending(1) is False


class TestGetLock:
    """Tests for SequentialMiddleware.get_lock()."""

    def test_same_chat_returns_same_lock(self) -> None:
        from ductor_bot.messenger.telegram.middleware import SequentialMiddleware

        mw = SequentialMiddleware()
        lock_a = mw.get_lock(1)
        lock_b = mw.get_lock(1)
        assert lock_a is lock_b

    def test_different_chats_return_different_locks(self) -> None:
        from ductor_bot.messenger.telegram.middleware import SequentialMiddleware

        mw = SequentialMiddleware()
        lock_a = mw.get_lock(1)
        lock_b = mw.get_lock(2)
        assert lock_a is not lock_b

    def test_returns_asyncio_lock(self) -> None:
        from ductor_bot.messenger.telegram.middleware import SequentialMiddleware

        mw = SequentialMiddleware()
        lock = mw.get_lock(42)
        assert isinstance(lock, asyncio.Lock)

    async def test_lock_shared_with_middleware(self) -> None:
        """Lock returned by get_lock is the same one used by __call__."""
        from ductor_bot.messenger.telegram.middleware import SequentialMiddleware

        mw = SequentialMiddleware()
        lock = mw.get_lock(1)
        acquired = asyncio.Event()
        release = asyncio.Event()

        async def slow_handler(_event: object, _data: dict[str, object]) -> None:
            acquired.set()
            await release.wait()

        msg = _make_message(chat_id=1)
        task = asyncio.create_task(mw(slow_handler, msg, {}))
        await acquired.wait()

        # Lock should be held by the middleware call
        assert lock.locked()

        release.set()
        await task
        assert not lock.locked()


class TestIsQuickCommand:
    """Unit tests for is_quick_command()."""

    @pytest.mark.parametrize(
        ("text", "expected"),
        [
            ("/status", True),
            ("/memory", True),
            ("/cron", True),
            ("/diagnose", True),
            ("/control", True),
            ("/automation", True),
            ("/files", True),
            ("/activity", True),
            ("/commands", True),
            ("/help", True),
            ("/agent_commands", True),
            ("/info", True),
            ("/STATUS", True),
            ("  /status  ", True),
            ("/model", True),
            ("/model sonnet", True),
            ("/response", True),
            ("/response technical", True),
            ("/status@my_bot", True),
            ("/model@my_bot gpt-5.3-codex", True),
            ("/where", True),
            ("/leave", True),
            ("/leave -1001234567890", True),
            ("/new", True),
            ("/stop", True),
            ("/restart", False),
            ("Control Panel", True),
            ("Automation", True),
            ("Commands", True),
            ("Choose Repo", True),
            ("choose repo", True),
            ("Repo", True),
            ("Status", True),
            ("Status Panel", False),
            ("Attach Session", False),
            ("repo", False),
            ("attach", False),
            ("terminal", False),
            ("active", False),
            ("new", False),
            ("detached", False),
            ("Repo: formazione", False),
            ("Action: Preview Convert 019dc100", False),
            ("Action: Preview Open 019dc103", False),
            ("Action: Use 019dc100", False),
            ("Preview Convert 019dc100", False),
            ("Use deadbeef", False),
            ("open file", False),
            ("hello", False),
            ("", False),
        ],
    )
    def test_is_quick_command(self, text: str, expected: bool) -> None:
        from ductor_bot.messenger.telegram.middleware import is_quick_command

        assert is_quick_command(text) == expected

    async def test_reply_keyboard_label_bypasses_held_lock(self) -> None:
        from ductor_bot.messenger.telegram.middleware import SequentialMiddleware

        mw = SequentialMiddleware()
        quick_handler = AsyncMock(return_value=True)
        mw.set_quick_command_handler(quick_handler)
        lock = mw.get_lock((1, None))
        handler = AsyncMock()
        msg = _make_message(chat_id=1, text="Control Panel")

        async with lock:
            await mw(handler, msg, {})

        quick_handler.assert_awaited_once()
        handler.assert_not_called()
        assert not mw.has_pending(1)


class TestQueueManagement:
    """Tests for queue entry tracking and cancellation."""

    async def test_is_busy_when_lock_held(self) -> None:
        from ductor_bot.messenger.telegram.middleware import SequentialMiddleware

        mw = SequentialMiddleware()
        lock = mw.get_lock(1)

        assert not mw.is_busy(1)

        acquired = asyncio.Event()
        release = asyncio.Event()

        async def hold_lock() -> None:
            async with lock:
                acquired.set()
                await release.wait()

        task = asyncio.create_task(hold_lock())
        await acquired.wait()
        assert mw.is_busy(1)

        release.set()
        await task
        assert not mw.is_busy(1)

    async def test_has_pending_empty(self) -> None:
        from ductor_bot.messenger.telegram.middleware import SequentialMiddleware

        mw = SequentialMiddleware()
        assert not mw.has_pending(1)

    async def test_cancel_entry_marks_cancelled(self) -> None:
        from ductor_bot.messenger.telegram.middleware import SequentialMiddleware, _QueueEntry

        mw = SequentialMiddleware()
        entry = _QueueEntry(entry_id=1, chat_id=10, message_id=100, text_preview="test")
        mw._pending.setdefault(10, []).append(entry)

        assert not entry.cancelled
        result = await mw.cancel_entry(10, 1)
        assert result is True
        assert entry.cancelled

    async def test_cancel_entry_unknown_returns_false(self) -> None:
        from ductor_bot.messenger.telegram.middleware import SequentialMiddleware

        mw = SequentialMiddleware()
        result = await mw.cancel_entry(10, 999)
        assert result is False

    async def test_drain_pending_cancels_all(self) -> None:
        from ductor_bot.messenger.telegram.middleware import SequentialMiddleware, _QueueEntry

        mw = SequentialMiddleware()
        entries = [
            _QueueEntry(entry_id=i, chat_id=10, message_id=100 + i, text_preview=f"msg{i}")
            for i in range(3)
        ]
        mw._pending[10] = list(entries)

        count = await mw.drain_pending(10)
        assert count == 3
        assert all(e.cancelled for e in entries)

    async def test_drain_pending_skips_already_cancelled(self) -> None:
        from ductor_bot.messenger.telegram.middleware import SequentialMiddleware, _QueueEntry

        mw = SequentialMiddleware()
        e1 = _QueueEntry(entry_id=1, chat_id=10, message_id=101, text_preview="a")
        e2 = _QueueEntry(entry_id=2, chat_id=10, message_id=102, text_preview="b", cancelled=True)
        mw._pending[10] = [e1, e2]

        count = await mw.drain_pending(10)
        assert count == 1

    async def test_drain_pending_can_target_one_lock_key(self) -> None:
        from ductor_bot.messenger.telegram.middleware import SequentialMiddleware, _QueueEntry

        mw = SequentialMiddleware()
        topic_10 = _QueueEntry(
            entry_id=1,
            chat_id=10,
            message_id=101,
            text_preview="topic 10",
            lock_key=(10, 10),
        )
        topic_20 = _QueueEntry(
            entry_id=2,
            chat_id=10,
            message_id=102,
            text_preview="topic 20",
            lock_key=(10, 20),
        )
        mw._pending[10] = [topic_10, topic_20]

        count = await mw.drain_pending(10, lock_key=(10, 10))

        assert count == 1
        assert topic_10.cancelled is True
        assert topic_20.cancelled is False

    def test_has_pending_for_key_filters_cancelled_and_other_topics(self) -> None:
        from ductor_bot.messenger.telegram.middleware import SequentialMiddleware, _QueueEntry

        mw = SequentialMiddleware()
        mw._pending[10] = [
            _QueueEntry(
                entry_id=1,
                chat_id=10,
                message_id=101,
                text_preview="other",
                lock_key=(10, None),
            ),
            _QueueEntry(
                entry_id=2,
                chat_id=10,
                message_id=102,
                text_preview="cancelled",
                lock_key=(10, 22),
                cancelled=True,
            ),
            _QueueEntry(
                entry_id=3,
                chat_id=10,
                message_id=103,
                text_preview="active",
                lock_key=(10, 33),
            ),
        ]

        assert mw.has_pending_for_key((10, 22)) is False
        assert mw.has_pending_for_key((10, 33)) is True
        assert mw.has_pending_for_key((99, 33)) is False

    def test_has_pending_for_key_supports_scope_lock_key(self) -> None:
        from ductor_bot.messenger.telegram.middleware import SequentialMiddleware, _QueueEntry

        mw = SequentialMiddleware()
        scope_key = ("tg", 10, 22, "repo-a", "thread-a")
        other_scope = ("tg", 10, 22, "repo-b", "thread-b")
        mw._pending[10] = [
            _QueueEntry(
                entry_id=1,
                chat_id=10,
                message_id=101,
                text_preview="scoped",
                lock_key=scope_key,
            )
        ]

        assert mw.has_pending_for_key(scope_key) is True
        assert mw.has_pending_for_key(other_scope) is False

    async def test_promote_entry_sends_that_prompt_next(self) -> None:
        from ductor_bot.messenger.telegram.middleware import SequentialMiddleware

        mw = SequentialMiddleware()
        bot = AsyncMock()
        bot.send_message = AsyncMock(return_value=MagicMock(message_id=999))
        bot.delete_message = AsyncMock()
        bot.edit_message_text = AsyncMock()
        mw.set_bot(bot)

        acquired = asyncio.Event()
        release = asyncio.Event()
        handled_texts: list[str] = []

        async def slow_handler(_event: object, _data: dict[str, object]) -> None:
            acquired.set()
            await release.wait()
            handled_texts.append("slow")

        async def text_handler(event: object, _data: dict[str, object]) -> None:
            handled_texts.append(getattr(event, "text", "") or "")

        msg1 = _make_message(chat_id=1, text="first")
        msg1.message_id = 1
        task1 = asyncio.create_task(mw(slow_handler, msg1, {}))
        await acquired.wait()

        msg2 = _make_message(chat_id=1, text="second")
        msg2.message_id = 2
        msg3 = _make_message(chat_id=1, text="third")
        msg3.message_id = 3
        task2 = asyncio.create_task(mw(text_handler, msg2, {}))
        task3 = asyncio.create_task(mw(text_handler, msg3, {}))
        await asyncio.sleep(0.01)

        third_entry_id = mw._pending[1][1].entry_id
        assert await mw.promote_entry(1, third_entry_id) is True

        release.set()
        await task1
        await task2
        await task3

        assert handled_texts == ["slow", "third", "second"]

    async def test_cancelled_entry_skips_handler(self) -> None:
        """When a queued message is cancelled, the handler is not invoked."""
        from ductor_bot.messenger.telegram.middleware import SequentialMiddleware

        mw = SequentialMiddleware()
        bot = AsyncMock()
        bot.send_message = AsyncMock(return_value=MagicMock(message_id=999))
        bot.delete_message = AsyncMock()
        mw.set_bot(bot)

        acquired = asyncio.Event()
        release = asyncio.Event()
        handler_calls: list[str] = []

        async def slow_handler(_event: object, _data: dict[str, object]) -> None:
            acquired.set()
            await release.wait()
            handler_calls.append("slow")

        async def normal_handler(_event: object, _data: dict[str, object]) -> None:
            handler_calls.append("normal")

        msg1 = _make_message(chat_id=1, text="first")
        msg1.message_id = 1
        task1 = asyncio.create_task(mw(slow_handler, msg1, {}))
        await acquired.wait()

        msg2 = _make_message(chat_id=1, text="second")
        msg2.message_id = 2
        task2 = asyncio.create_task(mw(normal_handler, msg2, {}))
        await asyncio.sleep(0.01)

        assert mw.has_pending(1)
        entries = mw._pending.get(1, [])
        assert len(entries) == 1
        await mw.cancel_entry(1, entries[0].entry_id)

        release.set()
        await task1
        await task2

        assert handler_calls == ["slow"]

    async def test_abort_drains_pending(self) -> None:
        """Abort trigger drains the pending queue."""
        from ductor_bot.messenger.telegram.middleware import SequentialMiddleware

        mw = SequentialMiddleware()
        bot = AsyncMock()
        bot.send_message = AsyncMock(return_value=MagicMock(message_id=999))
        bot.edit_message_text = AsyncMock()
        bot.delete_message = AsyncMock()
        mw.set_bot(bot)

        abort_handler = AsyncMock(return_value=True)
        mw.set_abort_handler(abort_handler)

        acquired = asyncio.Event()
        release = asyncio.Event()
        handler_calls: list[str] = []

        async def slow_handler(_event: object, _data: dict[str, object]) -> None:
            acquired.set()
            await release.wait()
            handler_calls.append("slow")

        async def queued_handler(_event: object, _data: dict[str, object]) -> None:
            handler_calls.append("queued")

        msg1 = _make_message(chat_id=1, text="first")
        msg1.message_id = 1
        task1 = asyncio.create_task(mw(slow_handler, msg1, {}))
        await acquired.wait()

        msg2 = _make_message(chat_id=1, text="second")
        msg2.message_id = 2
        task2 = asyncio.create_task(mw(queued_handler, msg2, {}))
        await asyncio.sleep(0.01)

        stop_msg = _make_message(chat_id=1, text="/stop")
        stop_msg.message_id = 3
        await mw(AsyncMock(), stop_msg, {})

        release.set()
        await task1
        await task2

        assert handler_calls == ["slow"]
        abort_handler.assert_called_once()

    async def test_queued_text_messages_coalesce_into_one_handler_call(self) -> None:
        from ductor_bot.messenger.telegram.middleware import SequentialMiddleware

        mw = SequentialMiddleware()
        bot = AsyncMock()
        bot.send_message = AsyncMock(return_value=MagicMock(message_id=999))
        bot.delete_message = AsyncMock()
        mw.set_bot(bot)

        acquired = asyncio.Event()
        release = asyncio.Event()
        handled_texts: list[str] = []

        async def slow_handler(_event: object, _data: dict[str, object]) -> None:
            acquired.set()
            await release.wait()
            handled_texts.append("slow")

        async def text_handler(event: object, _data: dict[str, object]) -> None:
            handled_texts.append(getattr(event, "text", "") or "")

        msg1 = _make_message(chat_id=1, text="first")
        msg1.message_id = 1
        task1 = asyncio.create_task(mw(slow_handler, msg1, {}))
        await acquired.wait()

        msg2 = _make_message(chat_id=1, text="second")
        msg2.message_id = 2
        msg3 = _make_message(chat_id=1, text="third")
        msg3.message_id = 3
        task2 = asyncio.create_task(mw(text_handler, msg2, {}))
        task3 = asyncio.create_task(mw(text_handler, msg3, {}))
        await asyncio.sleep(0.01)

        release.set()
        await task1
        await task2
        await task3

        assert handled_texts == ["slow", "second\n\nthird"]
        assert bot.send_message.await_count == 2
        assert bot.delete_message.await_count == 2

    async def test_queued_command_blocks_text_coalescing_past_it(self) -> None:
        from ductor_bot.messenger.telegram.middleware import SequentialMiddleware

        mw = SequentialMiddleware()
        bot = AsyncMock()
        bot.send_message = AsyncMock(return_value=MagicMock(message_id=999))
        bot.delete_message = AsyncMock()
        mw.set_bot(bot)

        acquired = asyncio.Event()
        release = asyncio.Event()
        handled_texts: list[str] = []

        async def slow_handler(_event: object, _data: dict[str, object]) -> None:
            acquired.set()
            await release.wait()
            handled_texts.append("slow")

        async def text_handler(event: object, _data: dict[str, object]) -> None:
            handled_texts.append(getattr(event, "text", "") or "")

        msg1 = _make_message(chat_id=1, text="first")
        msg1.message_id = 1
        task1 = asyncio.create_task(mw(slow_handler, msg1, {}))
        await acquired.wait()

        msg2 = _make_message(chat_id=1, text="second")
        msg2.message_id = 2
        msg3 = _make_message(chat_id=1, text="/restart")
        msg3.message_id = 3
        msg4 = _make_message(chat_id=1, text="third")
        msg4.message_id = 4
        task2 = asyncio.create_task(mw(text_handler, msg2, {}))
        task3 = asyncio.create_task(mw(text_handler, msg3, {}))
        task4 = asyncio.create_task(mw(text_handler, msg4, {}))
        await asyncio.sleep(0.01)

        release.set()
        await task1
        await task2
        await task3
        await task4

        assert handled_texts == ["slow", "second", "/restart", "third"]

    async def test_idle_text_messages_coalesce_before_first_handler_call(self) -> None:
        from ductor_bot.messenger.telegram.middleware import SequentialMiddleware

        mw = SequentialMiddleware()
        bot = AsyncMock()
        bot.send_message = AsyncMock(return_value=MagicMock(message_id=999))
        bot.delete_message = AsyncMock()
        mw.set_bot(bot)
        handled_texts: list[str] = []

        async def text_handler(event: object, _data: dict[str, object]) -> None:
            handled_texts.append(getattr(event, "text", "") or "")

        msg1 = _make_message(chat_id=1, text="first")
        msg1.message_id = 1
        msg2 = _make_message(chat_id=1, text="second")
        msg2.message_id = 2
        msg3 = _make_message(chat_id=1, text="third")
        msg3.message_id = 3

        with (
            patch("ductor_bot.messenger.telegram.middleware._QUEUE_HEAD_COALESCE_GRACE_SECONDS", 0.05),
            patch("ductor_bot.messenger.telegram.middleware._QUEUE_HEAD_INDICATOR_DELAY_SECONDS", 0.01),
        ):
            task1 = asyncio.create_task(mw(text_handler, msg1, {}))
            await asyncio.sleep(0.01)
            task2 = asyncio.create_task(mw(text_handler, msg2, {}))
            task3 = asyncio.create_task(mw(text_handler, msg3, {}))
            await task1
            await task2
            await task3
            await asyncio.sleep(0.02)

        assert handled_texts == ["first\n\nsecond\n\nthird"]
        bot.send_message.assert_not_awaited()

    async def test_idle_command_blocks_text_coalescing_past_it(self) -> None:
        from ductor_bot.messenger.telegram.middleware import SequentialMiddleware

        mw = SequentialMiddleware()
        bot = AsyncMock()
        bot.send_message = AsyncMock(return_value=MagicMock(message_id=999))
        bot.delete_message = AsyncMock()
        mw.set_bot(bot)
        handled_texts: list[str] = []

        async def text_handler(event: object, _data: dict[str, object]) -> None:
            handled_texts.append(getattr(event, "text", "") or "")

        msg1 = _make_message(chat_id=1, text="first")
        msg1.message_id = 1
        msg2 = _make_message(chat_id=1, text="/restart")
        msg2.message_id = 2
        msg3 = _make_message(chat_id=1, text="third")
        msg3.message_id = 3

        with (
            patch("ductor_bot.messenger.telegram.middleware._QUEUE_HEAD_COALESCE_GRACE_SECONDS", 0.05),
            patch("ductor_bot.messenger.telegram.middleware._QUEUE_HEAD_INDICATOR_DELAY_SECONDS", 0.01),
        ):
            task1 = asyncio.create_task(mw(text_handler, msg1, {}))
            await asyncio.sleep(0.01)
            task2 = asyncio.create_task(mw(text_handler, msg2, {}))
            task3 = asyncio.create_task(mw(text_handler, msg3, {}))
            await task1
            await task2
            await task3

        assert handled_texts == ["first", "/restart", "third"]

    async def test_stop_kills_active_cli_process(self) -> None:
        """End-to-end style: /stop kills the active CLI process via process tree."""
        from ductor_bot.cli.process_registry import ProcessRegistry
        from ductor_bot.messenger.telegram.middleware import SequentialMiddleware

        mw = SequentialMiddleware()
        registry = ProcessRegistry()

        process = MagicMock(spec=asyncio.subprocess.Process)
        process.pid = 4242
        process.returncode = None
        process.wait = AsyncMock(return_value=0)
        process.terminate = MagicMock()
        process.kill = MagicMock()
        process.stdin = MagicMock()
        process.stdin.close = MagicMock()

        acquired = asyncio.Event()
        release = asyncio.Event()

        async def slow_handler(_event: object, _data: dict[str, object]) -> None:
            registry.register(chat_id=1, process=process, label="main")
            acquired.set()
            await release.wait()

        async def abort_handler(_chat_id: int, _msg: Message) -> bool:
            await registry.kill_all(1)
            return True

        mw.set_abort_handler(abort_handler)

        first_msg = _make_message(chat_id=1, text="long running")
        first_msg.message_id = 1
        slow_task = asyncio.create_task(mw(slow_handler, first_msg, {}))
        await acquired.wait()
        assert registry.has_active(1)

        stop_msg = _make_message(chat_id=1, text="/stop")
        stop_msg.message_id = 2

        with patch("ductor_bot.cli.process_registry.asyncio.sleep", new_callable=AsyncMock):
            await mw(AsyncMock(), stop_msg, {})

        assert process.stdin.close.called
        assert registry.was_aborted(1) is True
        assert registry.has_active(1) is False

        release.set()
        await slow_task


class TestForumTopicIndicator:
    """Tests for queue indicator message_thread_id propagation."""

    async def test_indicator_includes_thread_id_for_topic_message(self) -> None:
        from ductor_bot.messenger.telegram.middleware import SequentialMiddleware

        mw = SequentialMiddleware()
        bot = AsyncMock()
        sent_msg = MagicMock(message_id=999)
        bot.send_message = AsyncMock(return_value=sent_msg)
        bot.delete_message = AsyncMock()
        mw.set_bot(bot)

        acquired = asyncio.Event()
        release = asyncio.Event()

        async def slow_handler(_event: object, _data: dict[str, object]) -> None:
            acquired.set()
            await release.wait()

        # Both messages must share the same topic so they get the same lock key
        msg1 = _make_message(chat_id=1, text="first", topic_thread_id=42)
        msg1.message_id = 1
        task1 = asyncio.create_task(mw(slow_handler, msg1, {}))
        await acquired.wait()

        msg2 = _make_message(chat_id=1, text="second", topic_thread_id=42)
        msg2.message_id = 2
        task2 = asyncio.create_task(mw(AsyncMock(), msg2, {}))
        await asyncio.sleep(0.01)

        # Verify send_message was called with message_thread_id=42
        bot.send_message.assert_called_once()
        call_kwargs = bot.send_message.call_args.kwargs
        assert call_kwargs.get("message_thread_id") == 42
        call_args = bot.send_message.call_args.args
        assert "Prompt queued" in call_args[1]
        assert "Position: 1" in call_args[1]
        assert "second" in call_args[1]
        markup = call_kwargs["reply_markup"]
        assert markup.inline_keyboard[0][0].text == "Invia subito"
        assert markup.inline_keyboard[0][1].text == "Cancel this queued prompt"

        release.set()
        await task1
        await task2

    async def test_indicator_none_thread_id_for_normal_message(self) -> None:
        from ductor_bot.messenger.telegram.middleware import SequentialMiddleware

        mw = SequentialMiddleware()
        bot = AsyncMock()
        sent_msg = MagicMock(message_id=999)
        bot.send_message = AsyncMock(return_value=sent_msg)
        bot.delete_message = AsyncMock()
        mw.set_bot(bot)

        acquired = asyncio.Event()
        release = asyncio.Event()

        async def slow_handler(_event: object, _data: dict[str, object]) -> None:
            acquired.set()
            await release.wait()

        msg1 = _make_message(chat_id=1, text="first")
        msg1.message_id = 1
        task1 = asyncio.create_task(mw(slow_handler, msg1, {}))
        await acquired.wait()

        msg2 = _make_message(chat_id=1, text="second")
        msg2.message_id = 2
        task2 = asyncio.create_task(mw(AsyncMock(), msg2, {}))
        await asyncio.sleep(0.01)

        bot.send_message.assert_called_once()
        call_kwargs = bot.send_message.call_args.kwargs
        assert call_kwargs.get("message_thread_id") is None

        release.set()
        await task1
        await task2
