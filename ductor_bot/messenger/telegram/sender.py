"""Send utilities: rich text with file references, file sending."""

from __future__ import annotations

import asyncio
import html as html_mod
import inspect
import logging
import re
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, cast

from aiogram.enums import ParseMode
from aiogram.exceptions import TelegramBadRequest, TelegramNetworkError
from aiogram.types import (
    FSInputFile,
    InlineKeyboardMarkup,
    KeyboardButton,
    ReplyKeyboardMarkup,
    ReplyParameters,
)

from ductor_bot.files.tags import (
    FILE_PATH_RE,
    extract_file_paths,  # re-exported for existing callers/tests
    extract_file_references,
    guess_mime,
    path_from_file_reference,
)
from ductor_bot.messenger.send_opts import BaseSendOpts
from ductor_bot.messenger.telegram.buttons import extract_buttons
from ductor_bot.messenger.telegram.formatting import (
    markdown_to_telegram_html,
    split_html_message,
)
from ductor_bot.orchestrator.context_indicators import (
    get_git_branch,
)
from ductor_bot.orchestrator.selectors.external_sessions import (
    ExternalSessionSuggestion,
    discover_external_sessions,
)
from ductor_bot.security.paths import is_path_safe

if TYPE_CHECKING:
    from aiogram import Bot
    from aiogram.types import Message

    from ductor_bot.orchestrator.core import Orchestrator
    from ductor_bot.session.key import SessionKey


@dataclass(slots=True)
class SendRichOpts(BaseSendOpts):
    """Optional parameters for :func:`send_rich`."""

    reply_to_message_id: int | None = None
    reply_markup: InlineKeyboardMarkup | None = None
    reply_keyboard: ReplyKeyboardMarkup | None = None
    thread_id: int | None = None


@dataclass(frozen=True, slots=True)
class ReplyKeyboardState:
    """State used to render the persistent Telegram command keyboard."""

    repo_name: str | None = None
    branch_name: str | None = None
    model_name: str | None = None
    attached_label: str | None = None
    busy: bool = False
    session_actions: tuple[ReplyKeyboardSessionAction, ...] = ()


@dataclass(frozen=True, slots=True)
class ReplyKeyboardSessionAction:
    """One concrete session action shown directly in the reply keyboard."""

    label: str
    callback_data: str


logger = logging.getLogger(__name__)

__all__ = [
    "SendRichOpts",
    "build_main_reply_keyboard",
    "extract_file_paths",
    "send_file",
    "send_files_from_text",
    "send_rich",
]

_PHOTO_SUFFIXES = frozenset({".jpg", ".jpeg", ".png", ".gif", ".webp", ".bmp"})
_VIDEO_SUFFIXES = frozenset({".mp4"})
_AUDIO_SUFFIXES = frozenset({".mp3", ".m4a"})
_MAX_AUTO_FILE_ATTACHMENTS = 3
_SESSION_SHORT_ID_RE = re.compile(r"^[0-9a-f]{4,32}$", re.IGNORECASE)
_SESSION_ACTION_LABEL_PREFIX = "Action:"
_SESSION_ACTION_CACHE: dict[tuple[int, int | None, str], str] = {}

_STATIC_REPLY_KEYBOARD_COMMANDS: dict[str, str] = {
    "Control Panel": "/control",
    "Status": "/status",
    "Commands": "/commands",
    "Automation": "/automation",
    "Active Runs": "/active",
    "Files": "/files",
    "Repo": "/repo",
    "Terminal": "/terminal",
    "Help": "/help",
    "/commands": "/commands",
    "/stop_all": "/stop_all",
    "/stop": "/stop",
}
_INLINE_CONTROL_LABEL_COMMANDS: dict[str, str] = {
    "Active": "/active",
    "Activity": "/activity",
    "Attach": "/attach",
    "Attach Center": "/attach",
    "Automation": "/automation",
    "Automazioni": "/automation",
    "Annulla": "/control",
    "Annulla setup": "/control",
    "Auto continua OFF": "/automation",
    "Auto continua ON": "/automation",
    "Avvia lavoro ora": "/automation",
    "Cancel": "/control",
    "Choose Repo": "/repo",
    "Command Palette": "/commands",
    "Commands": "/commands",
    "Confirm": "/control",
    "Continua in sicurezza": "/control",
    "Continua ora": "/control",
    "Gestisci orari": "/cron",
    "Imposta automazioni": "/automation",
    "Lavori": "/tasks",
    "Model": "/model",
    "New Chat": "/new",
    "Open Windows": "/terminal",
    "Programma a orario": "/automation",
    "Refresh": "/control",
    "Repo": "/repo",
    "Ripeti ogni N min": "/automation",
    "Repeat Every N Min": "/automation",
    "Run at Time / Cron": "/automation",
    "Run Once in Background": "/automation",
    "See Running Tasks": "/tasks",
    "Session": "/session",
    "Session Task": "/session",
    "Session List": "/sessions",
    "Session Tools": "/session",
    "Sessions": "/sessions",
    "Set Auto-Prompts": "/automation",
    "Show Diff": "/files",
    "Status": "/status",
    "Task Status": "/tasks",
    "Manage Cron": "/cron",
    "Vedi lavori": "/tasks",
    "Webhook -> Background Task": "/automation",
    "Webhook -> Chat Prompt": "/automation",
    "Webhook -> lavoro separato": "/automation",
    "Webhook -> messaggio in chat": "/automation",
}
_CASELESS_CONTROL_LABEL_COMMANDS: dict[str, str] = {
    label.casefold(): command
    for label, command in {
        **_STATIC_REPLY_KEYBOARD_COMMANDS,
        **_INLINE_CONTROL_LABEL_COMMANDS,
    }.items()
    if " " in label
}
_DYNAMIC_REPLY_KEYBOARD_PREFIXES: tuple[tuple[str, str], ...] = ()

_REPLY_KEYBOARD_COMMANDS: dict[str, str] = dict(_STATIC_REPLY_KEYBOARD_COMMANDS)


def _keyboard_rows_for_state(
    state: ReplyKeyboardState | None,
) -> tuple[tuple[tuple[str, str], ...], ...]:
    state = state or ReplyKeyboardState()
    if state.busy:
        return (
            (("Control Panel", "/control"), ("/stop", "/stop")),
            (("Active Runs", "/active"), ("Files", "/files")),
            (("Automation", "/automation"), ("Commands", "/commands")),
            (("Terminal", "/terminal"), ("/stop_all", "/stop_all")),
        )
    return (
        (("Control Panel", "/control"), ("Status", "/status")),
        (("Automation", "/automation"), ("Commands", "/commands")),
        (("Active Runs", "/active"), ("Files", "/files")),
        (("Repo", "/repo"), ("Terminal", "/terminal")),
    )


def build_main_reply_keyboard(
    state: ReplyKeyboardState | None = None,
) -> ReplyKeyboardMarkup:
    """Return the persistent Telegram keyboard for the current command set."""
    rows = _keyboard_rows_for_state(state)
    return ReplyKeyboardMarkup(
        keyboard=[
            [KeyboardButton(text=label) for label, _command in row]
            for row in rows
        ],
        resize_keyboard=True,
        is_persistent=True,
        input_field_placeholder="Choose a command or type a message",
    )


def resolve_main_reply_keyboard_command(text: str) -> str | None:
    """Map a persistent keyboard label to its canonical command."""
    stripped = text.strip()
    direct = _REPLY_KEYBOARD_COMMANDS.get(stripped)
    if direct is not None:
        return direct
    if stripped.startswith("/"):
        return _REPLY_KEYBOARD_COMMANDS.get(stripped.casefold())
    key = stripped.casefold()
    for prefix, command in _DYNAMIC_REPLY_KEYBOARD_PREFIXES:
        if key.startswith(prefix):
            return command
    return None


def resolve_control_label_command(text: str) -> str | None:
    """Map known UI button labels to safe local commands."""
    stripped = text.strip()
    direct = resolve_main_reply_keyboard_command(stripped)
    if direct is not None:
        return direct
    direct = _INLINE_CONTROL_LABEL_COMMANDS.get(stripped)
    if direct is not None:
        return direct
    return _CASELESS_CONTROL_LABEL_COMMANDS.get(stripped.casefold())


def is_contextual_reply_keyboard_label(text: str) -> bool:
    """Return True when *text* looks like one of our persistent keyboard labels."""
    return resolve_control_label_command(text) is not None


async def resolve_contextual_reply_keyboard_action(
    orch: Orchestrator,
    key: SessionKey,
    text: str,
) -> str | None:
    """Resolve persistent keyboard labels to executable actions."""
    del orch
    del key
    return resolve_control_label_command(text)


def _cached_session_action(key: SessionKey, label: str) -> str | None:
    return _SESSION_ACTION_CACHE.get((key.chat_id, key.topic_id, label.strip().casefold()))


def _replace_cached_session_actions(
    key: SessionKey,
    actions: tuple[ReplyKeyboardSessionAction, ...],
) -> None:
    prefix = (key.chat_id, key.topic_id)
    for cache_key in [cache_key for cache_key in _SESSION_ACTION_CACHE if cache_key[:2] == prefix]:
        del _SESSION_ACTION_CACHE[cache_key]
    for action in actions[:3]:
        _SESSION_ACTION_CACHE[(key.chat_id, key.topic_id, action.label.casefold())] = action.callback_data


async def build_contextual_reply_keyboard(
    orch: Orchestrator,
    key: SessionKey,
) -> ReplyKeyboardMarkup:
    """Build the persistent keyboard from the current chat/session state."""
    session = await _active_session_or_none(orch, key)
    repo_path = _str_attr(session, "repo_path")
    branch_name = await get_git_branch(repo_path)
    raw_busy = orch.is_chat_busy(key.chat_id, key.topic_id)
    busy = raw_busy if isinstance(raw_busy, bool) else False
    _replace_cached_session_actions(key, ())
    state = ReplyKeyboardState(
        repo_name=_str_attr(session, "repo_name"),
        branch_name=branch_name,
        model_name=_str_attr(session, "model") or _str_attr(getattr(orch, "_config", None), "model"),
        attached_label=_str_attr(session, "attached_label"),
        busy=busy,
    )
    return build_main_reply_keyboard(state)


async def _active_session_or_none(orch: Orchestrator, key: SessionKey) -> object | None:
    sessions = getattr(orch, "_sessions", None)
    if sessions is None:
        return None
    maybe_session = sessions.get_active(key)
    if inspect.isawaitable(maybe_session):
        return cast("object | None", await maybe_session)
    return None


def _str_attr(obj: object | None, name: str) -> str | None:
    value = getattr(obj, name, None)
    return value if isinstance(value, str) and value else None


async def _session_actions_for_keyboard(
    *,
    current_repo_path: str | None,
) -> tuple[ReplyKeyboardSessionAction, ...]:
    suggestions = await _discover_keyboard_sessions(current_repo_path=current_repo_path, limit=8)
    actions: list[ReplyKeyboardSessionAction] = []
    used_labels: set[str] = set()
    used_session_ids: set[str] = set()
    for item in suggestions:
        if item.session_id in used_session_ids:
            continue
        action = _action_for_external_session(item)
        if action is None or action.label in used_labels:
            continue
        actions.append(action)
        used_labels.add(action.label)
        used_session_ids.add(item.session_id)
        if len(actions) >= 3:
            break
    return tuple(actions)


async def _discover_keyboard_sessions(
    *,
    current_repo_path: str | None,
    limit: int,
) -> list[ExternalSessionSuggestion]:
    return await discover_external_sessions(current_repo_path=current_repo_path, limit=limit)


def _action_for_external_session(
    item: ExternalSessionSuggestion,
) -> ReplyKeyboardSessionAction | None:
    provider = item.provider
    session_id = item.session_id
    if not provider or not session_id:
        return None
    short_id = session_id[:8]
    source = item.source
    remote = item.remote
    if source == "running" and remote:
        return ReplyKeyboardSessionAction(
            label=f"{_SESSION_ACTION_LABEL_PREFIX} Use {short_id}",
            callback_data=f"asc:ext:{provider}:{session_id}",
        )
    if source == "running":
        return ReplyKeyboardSessionAction(
            label=f"{_SESSION_ACTION_LABEL_PREFIX} Preview Convert {short_id}",
            callback_data=f"asc:previewwin:{provider}:{session_id}",
        )
    return ReplyKeyboardSessionAction(
        label=f"{_SESSION_ACTION_LABEL_PREFIX} Preview Open {short_id}",
        callback_data=f"asc:previewwin:{provider}:{session_id}",
    )


def _parse_session_action_label(text: str) -> tuple[str, str] | None:
    parts = text.strip().split()
    if not parts or parts[0].casefold() != _SESSION_ACTION_LABEL_PREFIX.casefold():
        return None
    if len(parts) == 4 and parts[1].casefold() in {"preview", "review"}:
        verb, short_id = parts[2].casefold(), parts[3]
    elif len(parts) == 3:
        verb, short_id = parts[1].casefold(), parts[2]
    else:
        return None
    if not _SESSION_SHORT_ID_RE.fullmatch(short_id):
        return None
    action = {"convert": "convert", "use": "use", "open": "open"}.get(verb)
    return (action, short_id) if action is not None else None


def _select_telegram_upload_mode(path: Path, mime: str) -> str:
    """Return best Telegram upload mode for this file.

    Non-matching or unsupported formats are sent as document.
    """
    suffix = path.suffix.lower()
    if mime.startswith("image/") and suffix in _PHOTO_SUFFIXES:
        return "photo"
    if mime.startswith("video/") and suffix in _VIDEO_SUFFIXES:
        return "video"
    if mime.startswith("audio/") and suffix in _AUDIO_SUFFIXES:
        return "audio"
    return "document"


async def _send_document(bot: Bot, chat_id: int, path: Path, thread_id: int | None) -> None:
    await bot.send_document(
        chat_id=chat_id,
        document=FSInputFile(path),
        message_thread_id=thread_id,
    )


async def _send_by_mode(
    bot: Bot,
    chat_id: int,
    path: Path,
    *,
    upload_mode: str,
    thread_id: int | None,
) -> None:
    if upload_mode == "document":
        await _send_document(bot, chat_id, path, thread_id)
        return

    input_file = FSInputFile(path)

    try:
        if upload_mode == "photo":
            await bot.send_photo(chat_id=chat_id, photo=input_file, message_thread_id=thread_id)
        elif upload_mode == "video":
            await bot.send_video(chat_id=chat_id, video=input_file, message_thread_id=thread_id)
        elif upload_mode == "audio":
            await bot.send_audio(chat_id=chat_id, audio=input_file, message_thread_id=thread_id)
        else:
            await _send_document(bot, chat_id, path, thread_id)
            return
    except TelegramBadRequest:
        logger.info(
            "%s upload rejected, retrying as document: %s",
            upload_mode.capitalize(),
            path.name,
        )
        await _send_document(bot, chat_id, path, thread_id)


async def send_files_from_text(
    bot: Bot,
    chat_id: int,
    text: str,
    *,
    allowed_roots: Sequence[Path] | None = None,
    thread_id: int | None = None,
) -> None:
    """Extract ``<file:/path>`` tags from *text* and send each file.

    Use after streaming, where text was already sent but file tags need
    separate handling.
    """
    await _send_file_references(
        bot,
        chat_id,
        extract_file_references(text),
        allowed_roots=allowed_roots,
        thread_id=thread_id,
    )


async def _send_text_chunks(  # noqa: PLR0913
    bot: Bot,
    chat_id: int,
    clean_text: str,
    *,
    reply_to_message_id: int | None = None,
    reply_keyboard: ReplyKeyboardMarkup | None = None,
    inline_reply_markup: InlineKeyboardMarkup | None = None,
    thread_id: int | None = None,
) -> Message | None:
    """Send *clean_text* as HTML chunks, falling back to plain text on error."""
    last_msg: Message | None = None
    html_text = markdown_to_telegram_html(clean_text)
    chunks = split_html_message(html_text)
    for i, chunk in enumerate(chunks):
        reply_markup = (
            inline_reply_markup
            if inline_reply_markup is not None and i == len(chunks) - 1
            else (reply_keyboard or build_main_reply_keyboard())
            if inline_reply_markup is None and i == 0
            else None
        )
        try:
            if reply_to_message_id and i == 0:
                last_msg = await bot.send_message(
                    chat_id=chat_id,
                    text=chunk,
                    parse_mode=ParseMode.HTML,
                    reply_markup=reply_markup,
                    reply_parameters=ReplyParameters(
                        message_id=reply_to_message_id,
                        allow_sending_without_reply=True,
                    ),
                    message_thread_id=thread_id,
                )
            else:
                last_msg = await bot.send_message(
                    chat_id=chat_id,
                    text=chunk,
                    parse_mode=ParseMode.HTML,
                    reply_markup=reply_markup,
                    message_thread_id=thread_id,
                )
        except TelegramNetworkError:
            logger.debug("Network error sending message (likely shutdown), skipping")
            return last_msg
        except TelegramBadRequest:
            logger.warning(
                "HTML send failed at chunk %d/%d, falling back to plain text", i, len(chunks)
            )
            # Only resend unsent chunks (i onwards) to avoid duplicating
            # content that was already delivered as HTML.
            remaining = "\n\n".join(chunks[i:])
            plain = html_mod.unescape(re.sub(r"<[^>]+>", "", remaining))
            plain_chunks = split_html_message(plain)
            for plain_i, pc in enumerate(plain_chunks):
                fallback_markup = (
                    inline_reply_markup
                    if inline_reply_markup is not None and plain_i == len(plain_chunks) - 1
                    else (reply_keyboard or build_main_reply_keyboard())
                    if inline_reply_markup is None and i == 0 and plain_i == 0
                    else None
                )
                last_msg = await bot.send_message(
                    chat_id=chat_id,
                    text=pc,
                    parse_mode=None,
                    reply_markup=fallback_markup,
                    message_thread_id=thread_id,
                )
            break
    return last_msg


async def send_rich(
    bot: Bot,
    chat_id: int,
    text: str,
    opts: SendRichOpts | None = None,
) -> Message | None:
    """Parse <file:/path> tags, send text first, then files.

    When *opts.reply_markup* is provided it is used directly; otherwise buttons
    are extracted from ``[button:...]`` markers in the text.
    """
    o = opts or SendRichOpts()
    file_paths = extract_file_references(text)
    clean_text = FILE_PATH_RE.sub("", text).strip()
    logger.debug("Sending rich text chars=%d files=%d", len(clean_text), len(file_paths))
    last_msg: Message | None = None

    if o.reply_markup is None:
        clean_text, button_markup = extract_buttons(clean_text)
    else:
        clean_text = extract_buttons(clean_text)[0]
        button_markup = o.reply_markup
    if clean_text:
        last_msg = await _send_text_chunks(
            bot,
            chat_id,
            clean_text,
            reply_to_message_id=o.reply_to_message_id,
            reply_keyboard=o.reply_keyboard,
            inline_reply_markup=button_markup,
            thread_id=o.thread_id,
        )

    await _send_file_references(
        bot,
        chat_id,
        file_paths,
        allowed_roots=o.allowed_roots,
        thread_id=o.thread_id,
    )
    return last_msg


async def _send_file_references(
    bot: Bot,
    chat_id: int,
    file_refs: Sequence[str],
    *,
    allowed_roots: Sequence[Path] | None,
    thread_id: int | None,
) -> None:
    for fp in file_refs[:_MAX_AUTO_FILE_ATTACHMENTS]:
        await send_file(
            bot,
            chat_id,
            path_from_file_reference(fp),
            allowed_roots=allowed_roots,
            thread_id=thread_id,
        )

    overflow = len(file_refs) - _MAX_AUTO_FILE_ATTACHMENTS
    if overflow <= 0:
        return
    await bot.send_message(
        chat_id=chat_id,
        text=(
            f"Attached {_MAX_AUTO_FILE_ATTACHMENTS} of {len(file_refs)} referenced files. "
            f"{overflow} more not sent automatically. Use /files to browse or request them."
        ),
        parse_mode=None,
        message_thread_id=thread_id,
    )


async def send_file(
    bot: Bot,
    chat_id: int,
    path: Path,
    *,
    allowed_roots: Sequence[Path] | None = None,
    thread_id: int | None = None,
) -> None:
    """Send a local file with Telegram media/document routing."""
    if allowed_roots is not None and not is_path_safe(path, allowed_roots):
        logger.warning("File path blocked (outside allowed roots): %s", path)
        await bot.send_message(
            chat_id=chat_id,
            text=(
                f"Could not send <code>{path.name}</code> — "
                f"file is outside the allowed directory.\n\n"
                f'Fix: set <code>"file_access": "all"</code> in '
                f"<code>config.json</code>, then <b>/restart</b>."
            ),
            parse_mode="HTML",
            message_thread_id=thread_id,
        )
        return

    if not await asyncio.to_thread(path.exists):
        logger.warning("File not found, skipping: %s", path)
        await bot.send_message(
            chat_id=chat_id,
            text=f"[File not found: {path.name}]",
            parse_mode=None,
            message_thread_id=thread_id,
        )
        return

    try:
        mime = guess_mime(path)
        upload_mode = _select_telegram_upload_mode(path, mime)
        await _send_by_mode(
            bot,
            chat_id,
            path,
            upload_mode=upload_mode,
            thread_id=thread_id,
        )

        logger.info("Sent file: %s (%s)", path.name, mime)
    except TelegramNetworkError:
        logger.debug("Network error sending file (likely shutdown), skipping: %s", path)
    except OSError:
        logger.exception("Failed to send file: %s", path)
        await bot.send_message(
            chat_id=chat_id,
            text=f"[Failed to send: {path.name}]",
            parse_mode=None,
            message_thread_id=thread_id,
        )
    except TelegramBadRequest:
        logger.exception("Telegram rejected file upload: %s", path)
        await bot.send_message(
            chat_id=chat_id,
            text=f"[Failed to send: {path.name}]",
            parse_mode=None,
            message_thread_id=thread_id,
        )
