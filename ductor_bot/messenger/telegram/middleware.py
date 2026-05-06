"""Telegram bot middleware: auth filtering and sequential processing."""

from __future__ import annotations

import asyncio
import contextlib
import logging
import time
from collections.abc import Awaitable, Callable, Hashable
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from aiogram import BaseMiddleware
from aiogram.enums import ParseMode
from aiogram.types import (
    CallbackQuery,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    Message,
    ReplyParameters,
    TelegramObject,
)

from ductor_bot.bus.lock_pool import LockPool
from ductor_bot.log_context import set_log_context
from ductor_bot.messenger.telegram.abort import is_abort_message, is_interrupt_message
from ductor_bot.messenger.telegram.callback_data import encode_callback_data
from ductor_bot.messenger.telegram.dedup import DedupeCache, build_dedup_key
from ductor_bot.messenger.telegram.topic import (
    TopicNameCache,
    get_session_key,
    get_thread_id,
)
from ductor_bot.messenger.telegram.ux_state import queue_cancelled_html, queue_indicator_html

if TYPE_CHECKING:
    from aiogram import Bot

logger = logging.getLogger(__name__)

AbortHandler = Callable[[int, "Message"], Awaitable[bool]]
"""Async callback: (chat_id, message) -> handled?"""

AbortAllHandler = Callable[[int, "Message"], Awaitable[bool]]
"""Async callback for /stop_all: (chat_id, message) -> handled?"""

QuickCommandHandler = Callable[[int, "Message"], Awaitable[bool]]
"""Async callback for read-only commands that bypass the per-chat lock."""

PendingInputHandler = Callable[[int, "Message"], Awaitable[bool]]
"""Async callback for provider input replies that bypass the per-chat lock."""

QUICK_COMMANDS: frozenset[str] = frozenset(
    {
        "/status",
        "/commands",
        "/automation",
        "/memory",
        "/cron",
        "/diagnose",
        "/control",
        "/files",
        "/activity",
        "/help",
        "/model",
        "/response",
        "/new",
        "/attach",
        "/terminal",
        "/detach",
        "/repo",
        "/repos",
        "/projects",
        "/showfiles",
        "/sessions",
        "/stop_all",
        "/stop",
        "/active",
        "/tasks",
        "/agent_commands",
        "/info",
        "/where",
        "/leave",
    }
)

MQ_PREFIX = "mq:"
"""Callback data prefix for message queue cancel buttons."""

MQ_SEND_NOW_PREFIX = "mqs:"
"""Callback data prefix for queue promotion buttons."""

_QUEUE_COALESCE_WINDOW_SECONDS = 8.0
_QUEUE_HEAD_COALESCE_GRACE_SECONDS = 1.0
_QUEUE_LONG_TEXT_HEAD_GRACE_SECONDS = 8.0
_QUEUE_HEAD_INDICATOR_DELAY_SECONDS = 0.25
_TELEGRAM_SPLIT_TEXT_THRESHOLD = 3500


def _chat_id_from_lock_key(lock_key: tuple[Hashable, ...]) -> int:
    """Extract chat_id from legacy or scoped lock keys."""
    if lock_key and isinstance(lock_key[0], int):
        return lock_key[0]
    if len(lock_key) > 1 and isinstance(lock_key[1], int):
        return lock_key[1]
    return 0


def _topic_id_from_lock_key(lock_key: tuple[Hashable, ...]) -> object:
    """Extract topic-ish value for logs from legacy or scoped lock keys."""
    if lock_key and isinstance(lock_key[0], int):
        return lock_key[1] if len(lock_key) > 1 else None
    return lock_key[2] if len(lock_key) > 2 else None


def is_quick_command(text: str, bot_username: str | None = None) -> bool:
    """Return True if *text* is a command that can bypass the lock.

    Matches bare commands (``/status``), bot-mentioned commands
    (``/status@my_bot``), and commands with arguments (``/model sonnet``).
    Commands addressed to a different bot (``/status@other_bot``) are rejected.
    """
    stripped = text.strip()
    if not stripped:
        return False

    # Persistent Telegram reply keyboards send labels as plain messages. Treat
    # those labels as quick commands too, otherwise mobile controls queue behind
    # the active chat lock and appear unresponsive.
    from ductor_bot.messenger.telegram.sender import is_contextual_reply_keyboard_label

    if is_contextual_reply_keyboard_label(stripped):
        return True

    cmd_part = stripped.lower().split(None, 1)[0]
    if "@" in cmd_part:
        cmd, mention = cmd_part.split("@", 1)
        if bot_username and mention != bot_username.lower():
            return False
        return cmd in QUICK_COMMANDS
    return cmd_part in QUICK_COMMANDS


RejectedCallback = Callable[[int, str, str], None]
"""Sync callback for rejected group messages: (chat_id, chat_type, title)."""


class AuthMiddleware(BaseMiddleware):
    """Outer middleware: silently drop messages from unauthorized users/groups.

    In private chats only ``allowed_user_ids`` is checked.
    In group/supergroup chats **both** the group (``allowed_group_ids``)
    and the sender (``allowed_user_ids``) must be allowlisted.
    """

    def __init__(
        self,
        allowed_user_ids: set[int],
        *,
        allowed_group_ids: set[int] | None = None,
        on_rejected: RejectedCallback | None = None,
    ) -> None:
        self._allowed_users = allowed_user_ids
        self._allowed_groups = allowed_group_ids or set()
        self._on_rejected = on_rejected

    async def __call__(
        self,
        handler: Callable[[TelegramObject, dict[str, Any]], Awaitable[Any]],
        event: TelegramObject,
        data: dict[str, Any],
    ) -> Any:
        if isinstance(event, (Message, CallbackQuery)):
            user = event.from_user
        else:
            return await handler(event, data)

        if not user:
            return None

        # Resolve chat: Message.chat directly, CallbackQuery via .message.chat.
        chat = None
        if isinstance(event, Message):
            chat = event.chat
        elif isinstance(event, CallbackQuery) and event.message is not None:
            chat = getattr(event.message, "chat", None)

        chat_type = chat.type if chat else None

        if chat_type in ("group", "supergroup"):
            group_id = chat.id if chat else None
            if group_id not in self._allowed_groups:
                if self._on_rejected and chat:
                    self._on_rejected(chat.id, chat_type, chat.title or "")
                return None
            if user.id not in self._allowed_users:
                return None
        elif user.id not in self._allowed_users:
            return None

        return await handler(event, data)


@dataclass(slots=True)
class _QueueEntry:
    """A message waiting behind the per-chat lock."""

    entry_id: int
    chat_id: int
    message_id: int
    text_preview: str
    lock_key: tuple[Hashable, ...] = (0, None)
    cancelled: bool = False
    coalesced: bool = False
    promoted: bool = False
    created_at: float = field(default_factory=time.monotonic)
    event: Message | None = field(default=None, repr=False)
    indicator_msg_id: int | None = field(default=None, repr=False)
    handler: Callable[[TelegramObject, dict[str, Any]], Awaitable[Any]] | None = field(
        default=None,
        repr=False,
    )
    data: dict[str, Any] | None = field(default=None, repr=False)


class SequentialMiddleware(BaseMiddleware):
    """Outer middleware: dedup + per-chat lock ensures sequential processing.

    Tracks pending messages per chat so they can be individually cancelled
    (via inline keyboard) or bulk-discarded on ``/stop``.
    """

    def __init__(
        self,
        lock_pool: LockPool | None = None,
        topic_names: TopicNameCache | None = None,
    ) -> None:
        self._lock_pool = lock_pool if lock_pool is not None else LockPool()
        self._topic_names = topic_names
        self._dedup = DedupeCache()
        self._interrupt_handler: AbortHandler | None = None
        self._abort_handler: AbortHandler | None = None
        self._abort_all_handler: AbortAllHandler | None = None
        self._quick_command_handler: QuickCommandHandler | None = None
        self._pending_input_handler: PendingInputHandler | None = None
        self._pending: dict[int, list[_QueueEntry]] = {}
        self._coalescing_heads: set[tuple[Hashable, ...]] = set()
        self._indicator_tasks: set[asyncio.Task[None]] = set()
        self._entry_counter = 0
        self._bot: Bot | None = None
        self._bot_username: str | None = None

    @property
    def lock_pool(self) -> LockPool:
        """The underlying lock pool (shared with the message bus)."""
        return self._lock_pool

    def set_bot(self, bot: Bot) -> None:
        """Inject the Bot instance used to send/edit queue indicator messages."""
        self._bot = bot

    def set_bot_username(self, bot_username: str | None) -> None:
        """Set the bot username for command mention filtering."""
        self._bot_username = bot_username

    def set_interrupt_handler(self, handler: AbortHandler) -> None:
        """Register a callback invoked for interrupt triggers *before* the lock."""
        self._interrupt_handler = handler

    def set_abort_handler(self, handler: AbortHandler) -> None:
        """Register a callback invoked for abort triggers *before* the lock."""
        self._abort_handler = handler

    def set_abort_all_handler(self, handler: AbortAllHandler) -> None:
        """Register a callback invoked for 'stop all' triggers *before* the lock."""
        self._abort_all_handler = handler

    def set_quick_command_handler(self, handler: QuickCommandHandler) -> None:
        """Register a callback for read-only commands dispatched *before* the lock."""
        self._quick_command_handler = handler

    def set_pending_input_handler(self, handler: PendingInputHandler) -> None:
        """Register a callback for provider input replies before the lock."""
        self._pending_input_handler = handler

    def get_lock(self, lock_key: tuple[Hashable, ...] | int) -> asyncio.Lock:
        """Return the per-session lock, creating it if needed.

        Accepts either a ``(chat_id, topic_id)`` tuple (from
        ``SessionKey.lock_key``) or a plain ``chat_id`` integer for
        backward compatibility.

        Used by webhook wake dispatch to queue behind active conversations.
        """
        return self._lock_pool.get(lock_key)

    # -- Queue inspection & manipulation ---------------------------------------

    def has_pending(self, chat_id: int) -> bool:
        """Return True if *chat_id* has messages waiting in the queue."""
        return any(
            not entry.cancelled and not entry.coalesced for entry in self._pending.get(chat_id, [])
        )

    def has_pending_for_key(self, lock_key: tuple[Hashable, ...]) -> bool:
        """Return True if messages are queued for the exact chat/topic lock."""
        chat_id = _chat_id_from_lock_key(lock_key)
        return any(
            entry.lock_key == lock_key and not entry.cancelled and not entry.coalesced
            for entry in self._pending.get(chat_id, [])
        )

    def is_busy(self, chat_id: int) -> bool:
        """Return True if *chat_id* has any lock held or pending messages.

        Checks all topic-scoped locks for the given chat.
        """
        return self._lock_pool.any_locked_for_chat(chat_id) or self.has_pending(chat_id)

    async def cancel_entry(self, chat_id: int, entry_id: int) -> bool:
        """Cancel a single queued message and edit its indicator.

        Returns True if the entry was found and cancelled.
        """
        entries = self._pending.get(chat_id, [])
        for entry in entries:
            if entry.entry_id == entry_id and not entry.cancelled:
                entry.cancelled = True
                await self._edit_indicator(chat_id, entry, queue_cancelled_html())
                logger.info("Queue entry cancelled chat=%d entry=%d", chat_id, entry_id)
                return True
        return False

    async def promote_entry(self, chat_id: int, entry_id: int) -> bool:
        """Move a queued message to the front of its chat/topic queue."""
        entries = self._pending.get(chat_id, [])
        target: _QueueEntry | None = None
        for entry in entries:
            if entry.entry_id == entry_id and not entry.cancelled and not entry.coalesced:
                target = entry
                break
        if target is None:
            return False

        entries.remove(target)
        insert_at = 0
        for index, entry in enumerate(entries):
            if entry.lock_key == target.lock_key and not entry.cancelled and not entry.coalesced:
                insert_at = index
                break
        else:
            insert_at = len(entries)
        target.promoted = True
        entries.insert(insert_at, target)
        await self._edit_indicator(chat_id, target, self._indicator_html(chat_id, target))
        logger.info("Queue entry promoted chat=%d entry=%d", chat_id, entry_id)
        return True

    async def drain_pending(self, chat_id: int, lock_key: tuple[Hashable, ...] | None = None) -> int:
        """Cancel pending messages for *chat_id* and edit their indicators.

        When *lock_key* is provided, only messages for that chat/topic key are
        discarded. Omitting it preserves the legacy chat-wide drain behavior.

        Returns the number of entries discarded.
        """
        entries = self._pending.get(chat_id, [])
        count = 0
        for entry in entries:
            if lock_key is not None and entry.lock_key != lock_key:
                continue
            if not entry.cancelled:
                entry.cancelled = True
                await self._edit_indicator(chat_id, entry, "<i>[Message discarded.]</i>")
                count += 1
        logger.info("Queue drained chat=%d discarded=%d", chat_id, count)
        return count

    # -- Middleware entry point ------------------------------------------------

    async def _check_abort(self, chat_id: int, text: str, event: Message) -> bool:
        """Check for interrupt, abort-all and abort triggers. Returns True if handled."""
        # Check interrupt first so explicit soft-interrupt commands do not fall
        # through to any destructive controls.
        if self._interrupt_handler and is_interrupt_message(text):
            logger.debug("Interrupt trigger detected text=%s", text[:40])
            handled = await self._interrupt_handler(chat_id, event)
            if handled:
                return True

        if self._abort_handler and is_abort_message(text, self._bot_username):
            logger.debug("Abort trigger detected text=%s", text[:40])
            handled = await self._abort_handler(chat_id, event)
            if handled:
                await self.drain_pending(chat_id, lock_key=get_session_key(event).lock_key)
                return True

        return False

    async def _handle_pre_lock_message(self, chat_id: int, text: str, event: Message) -> bool:
        if text and await self._check_abort(chat_id, text, event):
            return True

        if self._pending_input_handler and text:
            handled = await self._pending_input_handler(chat_id, event)
            if handled:
                return True

        if self._quick_command_handler and text and is_quick_command(text, self._bot_username):
            logger.debug("Quick command bypass cmd=%s", text)
            handled = await self._quick_command_handler(chat_id, event)
            if handled:
                return True

        return False

    async def __call__(
        self,
        handler: Callable[[TelegramObject, dict[str, Any]], Awaitable[Any]],
        event: TelegramObject,
        data: dict[str, Any],
    ) -> Any:
        if not isinstance(event, Message) or not event.chat:
            return await handler(event, data)

        topic_label: str | None = None
        if event.is_topic_message and event.message_thread_id and self._topic_names:
            topic_label = self._topic_names.resolve(event.chat.id, event.message_thread_id)

        set_log_context(
            operation="msg",
            chat_id=event.chat.id if hasattr(event, "chat") else None,
            topic=topic_label,
        )

        chat_id = event.chat.id
        text = (event.text or "").strip()

        if await self._handle_pre_lock_message(chat_id, text, event):
            return None

        dedup_key = build_dedup_key(chat_id, event.message_id)
        if self._dedup.check(dedup_key):
            logger.debug("Message deduplicated msg_id=%d", event.message_id)
            return None

        session_key = get_session_key(event)
        lock = self.get_lock(session_key.lock_key)
        entry: _QueueEntry | None = None

        if lock.locked():
            entry = self._create_entry(chat_id, event, session_key.lock_key, handler, data)
            self._pending.setdefault(chat_id, []).append(entry)
            if self._should_delay_indicator(entry):
                self._schedule_delayed_indicator(chat_id, entry, event)
            else:
                await self._send_indicator(chat_id, entry, event)

        async with lock:
            if entry is not None:
                return await self._drain_queued_events(
                    handler,
                    data,
                    chat_id,
                    session_key.lock_key,
                    event,
                )

            event = await self._head_event(chat_id, event, session_key.lock_key)
            result = await handler(event, data)
            await self._drain_queued_events(
                handler,
                data,
                chat_id,
                session_key.lock_key,
                event,
            )
            return result

    # -- Internal helpers ------------------------------------------------------

    def _create_entry(
        self,
        chat_id: int,
        event: Message,
        lock_key: tuple[Hashable, ...],
        handler: Callable[[TelegramObject, dict[str, Any]], Awaitable[Any]],
        data: dict[str, Any],
    ) -> _QueueEntry:
        self._entry_counter += 1
        return _QueueEntry(
            entry_id=self._entry_counter,
            chat_id=chat_id,
            message_id=event.message_id,
            text_preview=(event.text or "")[:40],
            lock_key=lock_key,
            event=event,
            handler=handler,
            data=data,
        )

    @staticmethod
    def _entry_from_event(
        chat_id: int,
        event: Message,
        lock_key: tuple[Hashable, ...],
    ) -> _QueueEntry:
        return _QueueEntry(
            entry_id=0,
            chat_id=chat_id,
            message_id=event.message_id,
            text_preview=(event.text or "")[:40],
            lock_key=lock_key,
            event=event,
        )

    def _remove_entry(self, chat_id: int, entry: _QueueEntry) -> None:
        entries = self._pending.get(chat_id)
        if entries is None:
            return
        with contextlib.suppress(ValueError):
            entries.remove(entry)
        if not entries:
            del self._pending[chat_id]

    async def _queued_event(
        self,
        chat_id: int,
        entry: _QueueEntry,
        fallback_event: Message,
    ) -> Message | None:
        if entry.coalesced:
            await self._delete_indicator(chat_id, entry)
            return None
        if entry.cancelled:
            self._remove_entry(chat_id, entry)
            await self._delete_indicator(chat_id, entry)
            return None

        next_entry = self._first_active_entry_for_key(chat_id, entry.lock_key)
        if next_entry is not None and next_entry is not entry:
            entry = next_entry

        entries = self._collect_coalesced_entries(chat_id, entry)
        for queued in entries:
            await self._delete_indicator(chat_id, queued)

        active_entries = [queued for queued in entries if not queued.cancelled]
        if not active_entries:
            return None
        if len(active_entries) == 1:
            return active_entries[0].event or fallback_event

        logger.info(
            "Queue coalesced chat=%d topic=%s count=%d",
            chat_id,
            _topic_id_from_lock_key(active_entries[0].lock_key),
            len(active_entries),
        )
        return self._coalesced_event(active_entries)

    def _first_active_entry_for_key(
        self,
        chat_id: int,
        lock_key: tuple[Hashable, ...],
    ) -> _QueueEntry | None:
        for entry in self._pending.get(chat_id, []):
            if entry.lock_key == lock_key and not entry.cancelled and not entry.coalesced:
                return entry
        return None

    async def _drain_queued_events(
        self,
        handler: Callable[[TelegramObject, dict[str, Any]], Awaitable[Any]],
        data: dict[str, Any],
        chat_id: int,
        lock_key: tuple[Hashable, ...],
        fallback_event: Message,
    ) -> Any:
        """Run all queued prompts for one chat/topic while this waiter owns the lock."""
        result: Any = None
        while True:
            await self._delete_inactive_entries_for_key(chat_id, lock_key)
            entry = self._first_active_entry_for_key(chat_id, lock_key)
            if entry is None:
                return result
            queued_event = await self._queued_event(chat_id, entry, fallback_event)
            if queued_event is None:
                continue
            queued_handler = entry.handler or handler
            queued_data = entry.data if entry.data is not None else data
            result = await queued_handler(queued_event, queued_data)

    async def _delete_inactive_entries_for_key(
        self,
        chat_id: int,
        lock_key: tuple[Hashable, ...],
    ) -> None:
        for entry in list(self._pending.get(chat_id, [])):
            if entry.lock_key != lock_key:
                continue
            if not entry.cancelled and not entry.coalesced:
                continue
            self._remove_entry(chat_id, entry)
            await self._delete_indicator(chat_id, entry)

    async def _head_event(
        self,
        chat_id: int,
        event: Message,
        lock_key: tuple[Hashable, ...],
    ) -> Message:
        entry = self._entry_from_event(chat_id, event, lock_key)
        if not self._is_coalescible(entry):
            return event

        self._coalescing_heads.add(lock_key)
        try:
            await asyncio.sleep(self._head_coalesce_grace(event))
        finally:
            self._coalescing_heads.discard(lock_key)
        entries = self._collect_coalesced_entries(chat_id, entry, require_pending=False)
        if len(entries) <= 1:
            return event

        for queued in entries[1:]:
            queued.coalesced = True
            await self._delete_indicator(chat_id, queued)
        active_entries = [queued for queued in entries if not queued.cancelled]
        if len(active_entries) == 1:
            return event

        logger.info(
            "Queue head coalesced chat=%d topic=%s count=%d",
            chat_id,
            _topic_id_from_lock_key(active_entries[0].lock_key),
            len(active_entries),
        )
        return self._coalesced_event(active_entries)

    @staticmethod
    def _head_coalesce_grace(event: Message) -> float:
        text = event.text or ""
        if len(text) >= _TELEGRAM_SPLIT_TEXT_THRESHOLD:
            return _QUEUE_LONG_TEXT_HEAD_GRACE_SECONDS
        return _QUEUE_HEAD_COALESCE_GRACE_SECONDS

    def _should_delay_indicator(self, entry: _QueueEntry) -> bool:
        return entry.lock_key in self._coalescing_heads and self._is_coalescible(entry)

    def _schedule_delayed_indicator(
        self,
        chat_id: int,
        entry: _QueueEntry,
        event: Message,
    ) -> None:
        delay = self._head_coalesce_grace(event) + _QUEUE_HEAD_INDICATOR_DELAY_SECONDS
        task = asyncio.create_task(self._send_indicator_later(chat_id, entry, event, delay))
        self._indicator_tasks.add(task)
        task.add_done_callback(self._indicator_tasks.discard)

    async def _send_indicator_later(
        self,
        chat_id: int,
        entry: _QueueEntry,
        event: Message,
        delay: float,
    ) -> None:
        await asyncio.sleep(delay)
        if not self._entry_is_pending(chat_id, entry):
            return
        if entry.cancelled or entry.coalesced or entry.indicator_msg_id is not None:
            return
        await self._send_indicator(chat_id, entry, event)

    def _entry_is_pending(self, chat_id: int, entry: _QueueEntry) -> bool:
        return entry in self._pending.get(chat_id, [])

    def _collect_coalesced_entries(
        self,
        chat_id: int,
        entry: _QueueEntry,
        *,
        require_pending: bool = True,
    ) -> list[_QueueEntry]:
        entries = self._pending.get(chat_id)
        if not entries or (require_pending and entry not in entries):
            return []
        if entry.promoted:
            self._remove_entry(chat_id, entry)
            return [entry]
        if not self._is_coalescible(entry):
            self._remove_entry(chat_id, entry)
            return [entry]

        start_index = entries.index(entry) + 1 if require_pending else 0
        collected = [entry, *self._collect_following_coalescible_entries(entries, entry, start_index)]

        collected_ids = {id(candidate) for candidate in collected}
        remaining = [candidate for candidate in entries if id(candidate) not in collected_ids]
        if remaining:
            self._pending[chat_id] = remaining
        else:
            del self._pending[chat_id]
        for candidate in collected[1:]:
            candidate.coalesced = True
        return collected

    def _collect_following_coalescible_entries(
        self,
        entries: list[_QueueEntry],
        entry: _QueueEntry,
        start_index: int,
    ) -> list[_QueueEntry]:
        collected: list[_QueueEntry] = []
        previous_at = entry.created_at
        for candidate in list(entries)[start_index:]:
            if candidate.coalesced:
                continue
            if candidate.lock_key != entry.lock_key:
                continue
            age_delta = candidate.created_at - previous_at
            if age_delta < 0 or age_delta > _QUEUE_COALESCE_WINDOW_SECONDS:
                break
            if not candidate.cancelled and not self._is_coalescible(candidate):
                break
            collected.append(candidate)
            previous_at = candidate.created_at
        return collected

    @staticmethod
    def _is_coalescible(entry: _QueueEntry) -> bool:
        text = (entry.event.text if entry.event is not None else "") or ""
        stripped = text.strip()
        return bool(stripped and not stripped.startswith("/"))

    @staticmethod
    def _coalesced_event(entries: list[_QueueEntry]) -> Message:
        base = entries[0].event
        if base is None:
            msg = "Cannot coalesce empty message entries"
            raise RuntimeError(msg)
        merged_text = "\n\n".join(
            ((entry.event.text if entry.event is not None else "") or "").strip()
            for entry in entries
            if ((entry.event.text if entry.event is not None else "") or "").strip()
        )
        copier = getattr(base, "model_copy", None)
        if callable(copier):
            copied = copier(update={"text": merged_text})
            if isinstance(copied, Message):
                return copied
        base.text = merged_text
        return base

    async def _send_indicator(self, chat_id: int, entry: _QueueEntry, event: Message) -> None:
        if not self._bot:
            return
        keyboard = InlineKeyboardMarkup(
            inline_keyboard=[
                [
                    InlineKeyboardButton(
                        text="Invia subito",
                        callback_data=encode_callback_data(f"{MQ_SEND_NOW_PREFIX}{entry.entry_id}"),
                    ),
                    InlineKeyboardButton(
                        text="Cancel this queued prompt",
                        callback_data=encode_callback_data(f"{MQ_PREFIX}{entry.entry_id}"),
                    )
                ]
            ]
        )
        try:
            sent = await self._bot.send_message(
                chat_id,
                self._indicator_html(chat_id, entry),
                parse_mode=ParseMode.HTML,
                reply_parameters=ReplyParameters(
                    message_id=event.message_id,
                    allow_sending_without_reply=True,
                ),
                reply_markup=keyboard,
                message_thread_id=get_thread_id(event),
            )
            entry.indicator_msg_id = sent.message_id
            if entry.coalesced:
                await self._delete_indicator(chat_id, entry)
        except Exception:
            logger.debug("Failed to send queue indicator", exc_info=True)

    def _queue_position(self, chat_id: int, entry: _QueueEntry) -> int:
        entries = self._pending.get(chat_id, [])
        position = 1
        for candidate in entries:
            if candidate is entry:
                return position
            if not candidate.cancelled and not candidate.coalesced:
                position += 1
        return position

    def _indicator_html(self, chat_id: int, entry: _QueueEntry) -> str:
        return queue_indicator_html(
            position=self._queue_position(chat_id, entry),
            preview=entry.text_preview,
        )

    async def _edit_indicator(self, chat_id: int, entry: _QueueEntry, html: str) -> None:
        if not self._bot or not entry.indicator_msg_id:
            return
        try:
            await self._bot.edit_message_text(
                text=html,
                chat_id=chat_id,
                message_id=entry.indicator_msg_id,
                parse_mode=ParseMode.HTML,
                reply_markup=None,
            )
        except Exception:
            logger.debug("Failed to edit queue indicator", exc_info=True)

    async def _delete_indicator(self, chat_id: int, entry: _QueueEntry) -> None:
        if not self._bot or not entry.indicator_msg_id:
            return
        try:
            await self._bot.delete_message(chat_id, entry.indicator_msg_id)
            entry.indicator_msg_id = None
        except Exception:
            logger.debug("Failed to delete queue indicator", exc_info=True)
