"""Telegram bot: aiogram 3.x frontend for the orchestrator."""

from __future__ import annotations

import asyncio
import contextlib
import inspect
import logging
import secrets
from collections.abc import Awaitable, Callable, Hashable
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, cast

from aiogram import Bot, Dispatcher, F, Router
from aiogram.client.default import DefaultBotProperties
from aiogram.enums import ParseMode
from aiogram.exceptions import TelegramAPIError, TelegramBadRequest
from aiogram.filters import Command, CommandStart
from aiogram.types import (
    BotCommand,
    ChatMemberUpdated,
    FSInputFile,
    ReplyKeyboardMarkup,
    ReplyParameters,
)

from ductor_bot.bus.bus import MessageBus
from ductor_bot.bus.lock_pool import LockPool
from ductor_bot.cli.user_input_registry import get_pending_user_input_registry
from ductor_bot.commands import BOT_COMMANDS as _COMMAND_DEFS
from ductor_bot.commands import MULTIAGENT_SUB_COMMANDS as _MA_SUB_DEFS
from ductor_bot.config import AgentConfig
from ductor_bot.files.allowed_roots import resolve_allowed_roots
from ductor_bot.i18n import t
from ductor_bot.infra.restart import EXIT_RESTART, consume_restart_marker
from ductor_bot.infra.updater import UpdateObserver
from ductor_bot.infra.version import VersionInfo, get_current_version
from ductor_bot.log_context import set_log_context
from ductor_bot.messenger.notifications import NotificationService
from ductor_bot.messenger.telegram.buttons import parse_answer_callback
from ductor_bot.messenger.telegram.callback_data import encode_callback_data, resolve_callback_data
from ductor_bot.messenger.telegram.callbacks import (
    button_grid_to_markup,
    edit_selector_response,
    mark_button_choice,
    parse_ns_callback,
)
from ductor_bot.messenger.telegram.chat_tracker import ChatRecord, ChatTracker
from ductor_bot.messenger.telegram.file_browser import (
    file_browser_start,
    handle_file_browser_callback,
    is_file_browser_callback,
)
from ductor_bot.messenger.telegram.formatting import markdown_to_telegram_html
from ductor_bot.messenger.telegram.handlers import (
    handle_abort,
    handle_abort_all,
    handle_command,
    handle_interrupt,
    strip_mention,
)
from ductor_bot.messenger.telegram.media import (
    has_media,
    is_command_for_others,
    is_media_addressed,
    is_message_addressed,
    resolve_media_text,
)
from ductor_bot.messenger.telegram.message_dispatch import (
    NonStreamingDispatch,
    StreamingDispatch,
    run_non_streaming_message,
    run_streaming_message,
)
from ductor_bot.messenger.telegram.middleware import (
    MQ_PREFIX,
    MQ_SEND_NOW_PREFIX,
    AuthMiddleware,
    SequentialMiddleware,
    is_quick_command,
)
from ductor_bot.messenger.telegram.pending_input import parse_user_input_callback
from ductor_bot.messenger.telegram.sender import (
    SendRichOpts,
    build_contextual_reply_keyboard,
    build_main_reply_keyboard,
    is_contextual_reply_keyboard_label,
    resolve_contextual_reply_keyboard_action,
    send_rich,
)
from ductor_bot.messenger.telegram.sender import (
    send_files_from_text as _send_files_from_text,
)
from ductor_bot.messenger.telegram.task_setup import (
    ParsedTaskSetup,
    TaskSetupKind,
    TaskSetupWizard,
    apply_wizard_answer,
    create_from_setup,
    wizard_prompt,
)
from ductor_bot.messenger.telegram.topic import (
    TopicNameCache,
    get_session_key,
    get_thread_id,
)
from ductor_bot.messenger.telegram.typing import TypingContext as _TypingContext
from ductor_bot.messenger.telegram.ux_state import (
    TelegramUxState,
    queue_expired_html,
    ux_state_plain_text,
    ux_state_spec,
)
from ductor_bot.messenger.telegram.welcome import (
    build_welcome_keyboard,
    build_welcome_text,
    get_welcome_button_label,
    is_welcome_callback,
    resolve_welcome_callback,
)
from ductor_bot.multiagent.bus import AsyncInterAgentResult
from ductor_bot.orchestrator.auto_reply_prompts import build_loop_auto_reply_prompt
from ductor_bot.orchestrator.harness_status import HarnessStatus, extract_harness_status
from ductor_bot.orchestrator.selectors.git_changes import ChangedFiles, get_changed_files
from ductor_bot.orchestrator.selectors.models import Button, ButtonGrid, SelectorResponse
from ductor_bot.session.key import SessionKey
from ductor_bot.session.manager import SessionData
from ductor_bot.tasks.models import TaskResult
from ductor_bot.text.response_format import SEP, fmt
from ductor_bot.workspace.paths import DuctorPaths

if TYPE_CHECKING:
    from aiogram.types import CallbackQuery, InlineKeyboardMarkup, Message

    from ductor_bot.orchestrator.core import Orchestrator

logger = logging.getLogger(__name__)

_WELCOME_IMAGE = Path(__file__).resolve().parent / "ductor_images" / "welcome.png"
_CAPTION_LIMIT = 1024
_KEYBOARD_TIP_DELETE_SECONDS = 18.0
_BUSY_STATE_CHANGE_TEXT = ux_state_plain_text(TelegramUxState.BUSY)
_QK_PREFIX = "qk:"
_POST_RUN_PREFIX = "prf:"
_AUTO_CONTINUE_PREFIX = "acn:"
_POST_RUN_CONTINUE_PROMPT = (
    "## DUCTOR AUTO CONTINUA\n"
    "Trigger: the previous visible response ended with a continuation status.\n\n"
    "Continue the current task only within the active project protocol.\n"
    "This is not a heartbeat or health check; never reply HEARTBEAT_OK.\n"
    "Re-evaluate current state before acting, including any delegated/background task result, "
    "then perform exactly the next useful cycle.\n"
    "If the previous state was completed, continue with the next recommended action or the next planned cycle; "
    "do not stop only because the last visible status says completed.\n"
    "Do not merely acknowledge transport, bot status, heartbeat state, or the trigger text.\n"
    "Do not start unrelated work, and obey stop gates.\n"
    "If continuing requires a decision or approval, ask one clear question instead.\n"
    "End your visible response with exactly one final non-empty line in the project protocol format: "
    "STATO: <status> - <short reason>."
)
_POST_RUN_STATUS_RECOVERY_PROMPT = (
    "## DUCTOR AUTO CONTINUA RECOVERY\n"
    "Your previous visible response did not end with the required final STATO line.\n\n"
    "Re-evaluate the current task state before acting; missing STATO is not itself a blocker.\n"
    "This is not a heartbeat or health check; never reply HEARTBEAT_OK.\n"
    "If a delegated/background task was started, inspect or integrate its result instead of stopping only because "
    "the final status line was missing.\n"
    "If the safe next action is clear and no approval, decision, risk review, or verification gate is required, "
    "continue exactly one next cycle within the active project protocol.\n"
    "If a decision, approval, risk, or verification is required, ask one clear question instead.\n"
    "End your visible response with exactly one final non-empty line in the project protocol format: "
    "STATO: <status> - <short reason>."
)


@dataclass(frozen=True, slots=True)
class _AutoContinueScopeContext:
    session: object
    scope_id: str
    scope_lock_key: tuple[Hashable, ...]


@dataclass(frozen=True, slots=True)
class _PlanModeDraft:
    token: str
    text: str
    scope_id: str
    repo_path: str
    repo_id: str
    provider_session_id: str
_AUTO_CONTINUE_STATUSES = frozenset({"COMPLETATO", "CICLO COMPLETATO", "ANALISI COMPLETATA"})
_REPLY_KEYBOARD_SCHEMA_VERSION = "commands-palette-v2"

# Backward-compatible patch points used by tests.
TypingContext = _TypingContext
send_files_from_text = _send_files_from_text

_BOT_COMMANDS: list[BotCommand] = [
    BotCommand(command=cmd, description=desc) for cmd, desc in _COMMAND_DEFS
]

_CMD_DESC: dict[str, str] = {**dict(_COMMAND_DEFS), **dict(_MA_SUB_DEFS)}

_SPECIAL_ROUTER_COMMANDS = frozenset(
    {
        "agent_commands",
        "commands",
        "help",
        "info",
        "new",
        "restart",
        "session",
        "sessions",
        "showfiles",
        "stop",
        "stop_all",
        "tasks",
    }
)
_POWER_ROUTER_COMMANDS = ("memory", "cron", "diagnose", "upgrade", "repos", "projects", "detach")
_MAIN_AGENT_ROUTER_COMMANDS = ("agents", "agent_start", "agent_stop", "agent_restart")


def _generic_router_commands(agent_name: str) -> list[str]:
    """Return slash commands routed through the generic orchestrator handler."""
    commands = [cmd for cmd, _desc in _COMMAND_DEFS if cmd not in _SPECIAL_ROUTER_COMMANDS]
    commands.extend(cmd for cmd in _POWER_ROUTER_COMMANDS if cmd not in commands)
    if agent_name == "main":
        commands.extend(cmd for cmd in _MAIN_AGENT_ROUTER_COMMANDS if cmd not in commands)
    return commands


def _rebuild_commands() -> None:
    """Rebuild module-level command lists from current translations."""
    global _BOT_COMMANDS  # noqa: PLW0603
    from ductor_bot.commands import get_bot_commands, get_multiagent_sub_commands

    cmd_defs = get_bot_commands()
    ma_defs = get_multiagent_sub_commands()
    _BOT_COMMANDS = [BotCommand(command=cmd, description=desc) for cmd, desc in cmd_defs]
    _CMD_DESC.clear()
    _CMD_DESC.update({**dict(cmd_defs), **dict(ma_defs)})


def _help_line(command: str) -> str:
    """Return one command line for the help panel."""
    description = _CMD_DESC.get(command, "")
    return f"/{command} -- {description}" if description else f"/{command}"


def _build_help_text() -> str:
    visible_commands = "\n".join(_help_line(command) for command, _desc in _COMMAND_DEFS)
    return fmt(
        t("help.header"),
        SEP,
        visible_commands,
        SEP,
        "Power commands still available: `/automation`, `/session`, `/sessions`, `/detach`, `/projects`, `/tasks`, `/cron`, `/showfiles`, `/restart`",
        t("help.footer"),
    )


def _read_text_or_empty(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8")
    except OSError:
        return ""


def _is_mobile_control_text(text: str, bot_username: str | None) -> bool:
    """Return True when text is a Telegram control, not provider input."""
    stripped = text.strip()
    if not stripped:
        return False
    if stripped.startswith("/"):
        return True
    return is_contextual_reply_keyboard_label(stripped) or is_quick_command(stripped, bot_username)


def _bot_ductor_text(*blocks: str) -> str:
    return fmt("**Bot Ductor**", *blocks)


def _keyboard_nav_buttons() -> ButtonGrid:
    """Inline shortcuts shown after persistent-keyboard taps."""
    return ButtonGrid(
        rows=[
            [Button("Control Panel", "qk:cmd:control"), Button("Automation", "qk:cmd:automation")],
            [Button("Commands", "qk:cmd:commands"), Button("Files", "qk:cmd:files")],
            [Button("Activity", "qk:cmd:activity"), Button("Tasks", "qk:cmd:tasks")],
            [Button("Active", "qk:cmd:active"), Button("Terminal", "qk:cmd:terminal")],
            [Button("Repo", "qk:cmd:repo"), Button("Attach", "qk:cmd:attach")],
            [Button("Session Task", "qk:cmd:session"), Button("Response", "qk:cmd:response")],
            [Button("Session List", "qk:cmd:sessions")],
            [Button("New Chat", "qk:new:confirm"), Button("/stop_all", "qk:stopall:confirm")],
        ]
    )


def _button_grid(*rows: tuple[tuple[str, str], ...]) -> ButtonGrid:
    return ButtonGrid(rows=[[Button(text, data) for text, data in row] for row in rows])


_COMMAND_PALETTE_BUTTON_ROWS: tuple[tuple[tuple[str, str], ...], ...] = (
    (("Control", "qk:cmd:control"), ("Status", "qk:cmd:status")),
    (("Automation", "qk:cmd:automation"), ("Tasks", "qk:cmd:tasks")),
    (("Repo", "qk:cmd:repo"), ("Model", "qk:cmd:model")),
    (("Response", "qk:cmd:response"), ("Session Task", "qk:cmd:session")),
    (("Files", "qk:cmd:files"), ("Activity", "qk:cmd:activity")),
    (("Active", "qk:cmd:active"), ("Cron", "qk:cmd:cron")),
    (("Attach", "qk:cmd:attach"), ("Terminal", "qk:cmd:terminal")),
    (("Session List", "qk:cmd:sessions"),),
    (("New Chat", "qk:new:confirm"),),
    (("/stop_all", "qk:stopall:confirm"),),
)


_COMMAND_BUTTON_ROWS: dict[str, tuple[tuple[tuple[str, str], ...], ...]] = {
    "control": (
        (("Show Diff", "df:summary"), ("Files", "qk:cmd:files")),
        (("Active Runs", "qk:cmd:active"), ("Terminal", "qk:cmd:terminal")),
        (("Commands", "qk:cmd:commands"), ("Activity", "qk:cmd:activity")),
        (("Refresh", "ctl:refresh"),),
    ),
    "files": (
        (("Show Diff", "df:summary"), ("Refresh", "fls:refresh")),
        (("Control Panel", "qk:cmd:control"), ("Activity", "qk:cmd:activity")),
    ),
    "activity": (
        (("Refresh", "act:refresh"), ("Active Runs", "qk:cmd:active")),
        (("Files", "qk:cmd:files"), ("Control Panel", "qk:cmd:control")),
    ),
    "automation": (
        (("Avvia lavoro ora", "tnew:task"),),
        (("Programma a orario", "tnew:cron"), ("Ripeti ogni N min", "tnew:loop")),
        (("Webhook -> messaggio in chat", "tnew:webhook_wake"),),
        (("Webhook -> lavoro separato", "tnew:webhook_task"),),
        (("Vedi lavori", "qk:cmd:tasks"), ("Gestisci orari", "qk:cmd:cron")),
    ),
    "status": (
        (("Attach Center", "qk:cmd:attach"), ("Open Windows", "qk:cmd:terminal")),
        (("Active Runs", "qk:cmd:active"), ("Session Tools", "qk:cmd:session")),
        (("Repo", "qk:cmd:repo"), ("Model", "qk:cmd:model")),
    ),
    "commands": _COMMAND_PALETTE_BUTTON_ROWS,
    "help": _COMMAND_PALETTE_BUTTON_ROWS,
    "session": (
        (("Sessions", "qk:cmd:sessions"), ("Active Runs", "qk:cmd:active")),
        (("Attach Center", "qk:cmd:attach"), ("Status", "qk:cmd:status")),
    ),
    "sessions": (
        (("Session Tools", "qk:cmd:session"), ("Attach Center", "qk:cmd:attach")),
        (("Active Runs", "qk:cmd:active"), ("Status", "qk:cmd:status")),
    ),
    "active": (
        (("Attach Center", "qk:cmd:attach"), ("Open Windows", "qk:cmd:terminal")),
        (("Status", "qk:cmd:status"), ("Session Tools", "qk:cmd:session")),
        (("/stop_all", "qk:stopall:confirm"),),
    ),
    "attach": (
        (("Open Windows", "qk:cmd:terminal"), ("Active Runs", "qk:cmd:active")),
        (("Sessions", "qk:cmd:sessions"), ("Status", "qk:cmd:status")),
    ),
    "detach": (
        (("Open Windows", "qk:cmd:terminal"), ("Active Runs", "qk:cmd:active")),
        (("Sessions", "qk:cmd:sessions"), ("Status", "qk:cmd:status")),
    ),
    "terminal": (
        (("Attach Center", "qk:cmd:attach"), ("Active Runs", "qk:cmd:active")),
        (("Session Tools", "qk:cmd:session"), ("Status", "qk:cmd:status")),
    ),
    "repo": (
        (("Attach Center", "qk:cmd:attach"), ("Open Windows", "qk:cmd:terminal")),
        (("Model", "qk:cmd:model"), ("Status", "qk:cmd:status")),
    ),
    "model": (
        (("Status", "qk:cmd:status"), ("New Chat", "qk:new:confirm")),
        (("Attach Center", "qk:cmd:attach"), ("Session Tools", "qk:cmd:session")),
    ),
    "response": (
        (("Status", "qk:cmd:status"), ("Commands", "qk:cmd:commands")),
        (("Session Tools", "qk:cmd:session"), ("Model", "qk:cmd:model")),
    ),
    "tasks": (
        (("Automation", "qk:cmd:automation"), ("Refresh Tasks", "qk:cmd:tasks")),
        (("Cron", "qk:cmd:cron"), ("Active Runs", "qk:cmd:active")),
        (("Commands", "qk:cmd:commands"),),
    ),
    "cron": (
        (("Automation", "qk:cmd:automation"), ("Tasks", "qk:cmd:tasks")),
        (("Commands", "qk:cmd:commands"),),
        (("Status", "qk:cmd:status"), ("Active Runs", "qk:cmd:active")),
    ),
}


def _keyboard_command_buttons(command: str, buttons: ButtonGrid | None = None) -> ButtonGrid:
    if buttons is not None and buttons.rows:
        return buttons
    key = command.removeprefix("/")
    rows = _COMMAND_BUTTON_ROWS.get(key)
    return _button_grid(*rows) if rows is not None else _keyboard_nav_buttons()


def _confirm_buttons(confirm_data: str) -> ButtonGrid:
    return ButtonGrid(
        rows=[
            [Button("Confirm", confirm_data), Button("Cancel", "qk:cancel")],
            [Button("Status", "qk:cmd:status"), Button("Active", "qk:cmd:active")],
        ]
    )


def _result_buttons_or_nav(command: str, buttons: ButtonGrid | None) -> ButtonGrid:
    return _keyboard_command_buttons(command, buttons)


def _post_run_buttons(
    changes: ChangedFiles,
    *,
    follow_up: bool,
    harness_status: HarnessStatus | None = None,
    auto_continue_enabled: bool = False,
) -> ButtonGrid:
    if not follow_up:
        return ButtonGrid(
            rows=[
                [Button("Show Diff", "df:summary"), Button("Files", "qk:cmd:files")],
                [Button("Control Panel", "qk:cmd:control")],
            ]
        )

    rows: list[list[Button]] = []
    if changes.is_git_repo and changes.count > 0:
        rows.append([Button("Show Diff", "df:summary")])
    continue_allowed = _harness_status_allows_continue(harness_status)
    if follow_up and continue_allowed:
        auto_label = "Auto continua OFF" if auto_continue_enabled else "Auto continua ON"
        auto_data = "acn:off" if auto_continue_enabled else "acn:on"
        rows.append(
            [
                Button("Continua ora", f"{_POST_RUN_PREFIX}continue"),
                Button(auto_label, auto_data),
            ]
        )
    elif follow_up:
        auto_label = "Auto continua OFF" if auto_continue_enabled else "Auto continua ON"
        auto_data = "acn:off" if auto_continue_enabled else "acn:on"
        rows.append([Button(auto_label, auto_data), Button("Imposta automazioni", "qk:cmd:automation")])
    rows.extend(
        [
            [Button("Files", "qk:cmd:files"), Button("Control Panel", "qk:cmd:control")],
            [Button("Dismiss", f"{_POST_RUN_PREFIX}dismiss")],
        ]
    )
    return ButtonGrid(rows=rows)


def _harness_status_allows_continue(status: HarnessStatus | None) -> bool:
    if status is None:
        return True
    return status.code in _AUTO_CONTINUE_STATUSES


def _harness_status_text(status: HarnessStatus | None) -> str:
    if status is None:
        return ""
    actions = {
        "COMPLETATO": "Azione: puoi procedere con la prossima azione consigliata; Auto continua puo avviare il prossimo ciclo se attiva.",
        "CICLO COMPLETATO": "Azione: puoi premere Continua ora se vuoi il prossimo ciclo consigliato.",
        "PIANO PRONTO": "Azione: approva o correggi il piano scrivendo in chat. Non parte nulla da solo.",
        "ANALISI COMPLETATA": "Azione: puoi procedere con la priorita individuata; Auto continua puo avviare il prossimo ciclo se attiva.",
        "VERIFICA NECESSARIA": "Azione: esegui o conferma i controlli indicati prima di continuare.",
        "RISCHIO RILEVATO": "Azione: riduci il perimetro o riformula la richiesta.",
        "BLOCCATO": "Azione: serve una decisione; rispondi in chat.",
        "SESSIONE CHIUSA": "Azione: sessione chiusa; usa il comando di ripresa se vuoi riaprire.",
    }
    action = actions.get(status.code, "Azione: leggi lo stato e decidi il prossimo messaggio.")
    return fmt(f"Stato Codex: `{status.code}`", action)


def _keyboard_command_title(command: str) -> str:
    key = command.removeprefix("/")
    return {
        "active": "Active runs",
        "attach": "Attach center",
        "activity": "Activity",
        "automation": "Automation Center",
        "commands": "Command palette",
        "control": "Control Panel",
        "detach": "Detach session",
        "files": "Files changed",
        "help": "Command palette",
        "model": "Model picker",
        "response": "Response profiles",
        "repo": "Repository controls",
        "sessions": "Session manager",
        "status": "Status panel",
        "terminal": "Windows terminal",
        "tasks": "Task center",
        "cron": "Cron triggers",
    }.get(key, command)


def _keyboard_next_tip(command: str) -> str:
    key = command.removeprefix("/")
    return {
        "active": "Open a listed run, stop work if needed, or go back to Status.",
        "activity": "Refresh the feed, inspect active runs, or return to Control Panel.",
        "automation": "Crea messaggi automatici futuri o lavori separati. Non continua la chat attuale.",
        "attach": "Use a session action, preview before converting, or open Windows Terminal.",
        "control": "Use the primary action, inspect files/diff, or type a prompt normally.",
        "detach": "Reattach from Attach Center, or continue detached.",
        "files": "Review changed files, open a diff, or refresh before continuing.",
        "commands": "Tap a command button, or type any slash command manually.",
        "help": "Tap a command button, or type any slash command manually.",
        "model": "Pick a model button; state changes are blocked while a run is busy.",
        "response": "Pick how the agent should shape its replies in this chat/topic.",
        "repo": "Select a repo button, then attach/open a session in that repo.",
        "sessions": "Manage named sessions, or start one from Session Tools.",
        "status": "Use the buttons below for the next action; type a prompt to continue.",
        "terminal": "Use the existing Windows terminal or open Attach Center if it is stale.",
        "tasks": "Un lavoro e separato dalla chat attuale. Aggiorna lo stato o apri Automazioni.",
        "cron": "Gestisci gli orari, poi torna a Lavori o Comandi.",
    }.get(key, "Choose a next action from the buttons, or type a prompt.")


def _attach_callback_needs_lock(data: str) -> bool:
    if not data.startswith("asc:"):
        return False
    action = data[4:]
    return action != "r" and not action.startswith("previewwin:")


def _repo_callback_updates_keyboard(data: str) -> bool:
    return data.startswith(("rsc:s:", "rsc:confirm_s:"))


def _attach_callback_updates_keyboard(data: str) -> bool:
    if not data.startswith("asc:"):
        return False
    action = data[4:]
    if action.startswith("previewwin:"):
        return False
    if action == "r":
        return True
    return action == "detach" or action.startswith(
        (
            "ns:",
            "winns:",
            "pid:",
            "winpid:",
            "ext:",
            "win:",
            "confirmwin:",
        )
    )


def _command_token_and_args(text_lower: str) -> tuple[str, bool]:
    parts = text_lower.strip().split(None, 1)
    if not parts:
        return "", False
    command = parts[0].split("@", 1)[0]
    return command, len(parts) > 1


def _quick_command_needs_lock(text_lower: str) -> bool:
    command, has_args = _command_token_and_args(text_lower)
    if command in {"/detach", "/new", "/terminal"}:
        return True
    if command in {"/model", "/repo", "/repos", "/projects", "/attach"}:
        return has_args
    return False


def _reply_keyboard_command_needs_lock(command: str) -> bool:
    return command in {"/new", "/detach", "/terminal"}


def _model_callback_needs_lock(data: str) -> bool:
    return data.startswith(("ms:m:", "ms:r:"))


def _cron_callback_needs_lock(data: str) -> bool:
    action = data[4:].split(":", 1)[0] if data.startswith("crn:") else ""
    return action in {"ao", "af", "t"}


def _repo_callback_needs_lock(data: str) -> bool:
    return data.startswith(("rsc:s:", "rsc:confirm_s:"))


def _session_callback_needs_lock(data: str) -> bool:
    action = data[4:] if data.startswith("nsc:") else ""
    return action == "endall" or action.startswith("end:")


def _session_callback_updates_keyboard(data: str) -> bool:
    return _session_callback_needs_lock(data)


def _task_callback_needs_lock(data: str) -> bool:
    action = data[4:] if data.startswith("tsc:") else ""
    return action in {"cancelall", "cleanup"} or action.startswith("cancel:")


def _task_callback_updates_keyboard(data: str) -> bool:
    return _task_callback_needs_lock(data)


async def _cancel_task(task: asyncio.Task[None] | None) -> None:
    """Cancel an asyncio task and suppress CancelledError."""
    if task and not task.done():
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await task


class TelegramNotificationService:
    """NotificationService implementation for Telegram."""

    def __init__(self, bot: Bot, config: AgentConfig) -> None:
        self._bot = bot
        self._config = config

    async def notify(self, chat_id: int, text: str) -> None:
        await send_rich(self._bot, chat_id, text, None)

    async def notify_all(self, text: str) -> None:
        for uid in self._config.allowed_user_ids:
            await send_rich(self._bot, uid, text, None)


class TelegramBot:
    """Telegram frontend. All logic lives in the Orchestrator."""

    def __init__(
        self,
        config: AgentConfig,
        *,
        agent_name: str = "main",
        bus: MessageBus | None = None,
        lock_pool: LockPool | None = None,
    ) -> None:
        self._config = config
        self._agent_name = agent_name
        self._orchestrator: Orchestrator | None = None
        self._abort_all_callback: Callable[[], Awaitable[int]] | None = None

        self._bot = Bot(
            token=config.telegram_token,
            default=DefaultBotProperties(parse_mode=ParseMode.HTML),
        )
        self._notification_service: NotificationService = TelegramNotificationService(
            self._bot, config
        )
        self._bot_id: int | None = None
        self._bot_username: str | None = None

        self._dp = Dispatcher()
        self._router = Router(name="main")
        self._exit_code: int = 0
        self._restart_watcher: asyncio.Task[None] | None = None
        self._update_observer: UpdateObserver | None = None
        self._upgrade_lock = asyncio.Lock()
        self._group_audit_task: asyncio.Task[None] | None = None

        allowed = set(config.allowed_user_ids)
        allowed_groups = set(config.allowed_group_ids)
        allowed_channels = set(config.allowed_channel_ids)
        self._allowed_users = allowed
        self._allowed_groups = allowed_groups
        self._allowed_channels = allowed_channels
        self._chat_tracker: ChatTracker | None = None  # set in _on_startup
        self._topic_names = TopicNameCache()
        self._lock_pool = lock_pool or LockPool()
        self._bus = bus or MessageBus(lock_pool=self._lock_pool)
        self._task_setup_pending: dict[tuple[int, int | None], TaskSetupWizard] = {}
        self._plan_mode_pending: dict[tuple[Hashable, ...], _PlanModeDraft] = {}

        from ductor_bot.messenger.telegram.transport import TelegramTransport

        self._bus.register_transport(TelegramTransport(self))
        self._sequential = SequentialMiddleware(
            lock_pool=self._lock_pool, topic_names=self._topic_names
        )
        self._sequential.set_bot(self._bot)
        self._sequential.set_interrupt_handler(self._on_interrupt)
        self._sequential.set_abort_handler(self._on_abort)
        self._sequential.set_abort_all_handler(self._on_abort_all)
        self._sequential.set_pending_input_handler(self._on_pending_user_input_message)
        self._sequential.set_quick_command_handler(self._on_quick_command)
        on_rejected = self._on_group_rejected
        auth = AuthMiddleware(allowed, allowed_group_ids=allowed_groups, on_rejected=on_rejected)
        self._router.message.outer_middleware(auth)
        self._router.message.outer_middleware(self._sequential)
        self._router.callback_query.outer_middleware(
            AuthMiddleware(allowed, allowed_group_ids=allowed_groups, on_rejected=on_rejected)
        )

        self._register_handlers()
        self._register_member_handlers()
        self._dp.include_router(self._router)
        self._dp.startup.register(self._on_startup)

    @property
    def _orch(self) -> Orchestrator:
        if self._orchestrator is None:
            msg = "Orchestrator not initialized -- call after startup"
            raise RuntimeError(msg)
        return self._orchestrator

    @property
    def orchestrator(self) -> Orchestrator | None:
        """Public read-only access to the orchestrator (None before startup)."""
        return self._orchestrator

    async def _reply_keyboard_for_key(self, key: SessionKey) -> ReplyKeyboardMarkup:
        """Return contextual reply keyboard, falling back before startup."""
        if self._orchestrator is None:
            return build_main_reply_keyboard()
        return await build_contextual_reply_keyboard(self._orchestrator, key)

    def set_abort_all_callback(self, callback: Callable[[], Awaitable[int]]) -> None:
        """Set a callback that kills processes on ALL agents (set by supervisor)."""
        self._abort_all_callback = callback

    @property
    def dispatcher(self) -> Dispatcher:
        """Public read-only access to the aiogram Dispatcher."""
        return self._dp

    @property
    def bot_instance(self) -> Bot:
        """Public read-only access to the aiogram Bot instance."""
        return self._bot

    @property
    def config(self) -> AgentConfig:
        """Public read-only access to the agent configuration."""
        return self._config

    @property
    def notification_service(self) -> NotificationService:
        """Transport-agnostic notification interface."""
        return self._notification_service

    def register_startup_hook(self, hook: Callable[[], Awaitable[None]]) -> None:
        """Register a callback to run after bot startup (used by supervisor)."""
        self._dp.startup.register(hook)

    @property
    def sequential(self) -> SequentialMiddleware:
        """Public read-only access to the sequential middleware."""
        return self._sequential

    @property
    def lock_pool(self) -> LockPool:
        """Shared lock pool (used by middleware, bus, and API server)."""
        return self._lock_pool

    def _is_addressed(self, message: Message) -> bool:
        """True if the message is addressed to this bot instance."""
        if message.chat.type not in ("group", "supergroup"):
            return True
        return is_message_addressed(message, self._bot_id, self._bot_username)

    def _is_for_others(self, message: Message) -> bool:
        """True if the message is a command explicitly for another bot."""
        if message.chat.type not in ("group", "supergroup"):
            return False
        return is_command_for_others(message, self._bot_username)

    def file_roots(self, paths: DuctorPaths) -> list[Path] | None:
        """Allowed root directories for ``<file:...>`` tag sends."""
        return resolve_allowed_roots(self._config.file_access, paths.workspace)

    async def broadcast(self, text: str, opts: SendRichOpts | None = None) -> None:
        """Send a message to all allowed users."""
        for uid in self._config.allowed_user_ids:
            await send_rich(self._bot, uid, text, opts)

    async def _refresh_quick_keyboard_if_needed(self, *, commands_updated: bool) -> None:
        """Push the persistent Telegram keyboard when its schema changes."""
        if self._orchestrator is None or not self._config.allowed_user_ids:
            return
        marker = self._orch.paths.ductor_home / "telegram-keyboard-version"
        current = await asyncio.to_thread(_read_text_or_empty, marker)
        if current.strip() == _REPLY_KEYBOARD_SCHEMA_VERSION and not commands_updated:
            return
        opts = SendRichOpts(reply_keyboard=build_main_reply_keyboard())
        for uid in self._config.allowed_user_ids:
            await send_rich(
                self._bot,
                uid,
                "Command menu updated. Use Commands or /commands to open the full command palette.",
                opts,
            )
        from ductor_bot.infra.atomic_io import atomic_text_save

        await asyncio.to_thread(
            atomic_text_save,
            marker,
            _REPLY_KEYBOARD_SCHEMA_VERSION + "\n",
        )

    async def notify_startup(self, text: str) -> None:
        """Route startup-lifecycle notifications (#64).

        Fallback policy:
          * ``startup_targets`` empty (default) -> broadcast via ``notify_all``.
          * ``startup_targets`` non-empty but every entry disabled -> explicit
            silence (no fallback). This is how users opt out of lifecycle
            notifications without losing upgrade routing.

        Per-target failures are swallowed at warning level so a single bad
        target does not mask the rest.
        """
        configured = self._config.notifications.startup_targets
        if not configured:
            await self._notification_service.notify_all(text)
            return
        targets = [t for t in configured if t.enabled and t.chat_id is not None]
        for target in targets:
            try:
                assert target.chat_id is not None
                await send_rich(
                    self._bot,
                    target.chat_id,
                    text,
                    SendRichOpts(thread_id=target.topic_id),
                )
            except Exception:
                logger.warning(
                    "notify_startup: delivery failed for chat_id=%s topic_id=%s",
                    target.chat_id,
                    target.topic_id,
                    exc_info=True,
                )

    async def notify_upgrade(self, text: str, opts: SendRichOpts | None = None) -> None:
        """Route upgrade-available notifications (#64).

        Fallback policy (mirrors ``notify_startup``):
          * ``upgrade_targets`` empty (default) -> ``broadcast``.
          * ``upgrade_targets`` non-empty but every entry disabled -> explicit
            silence (no fallback).
        ``opts`` (reply_markup, etc.) is preserved on each per-target send.
        """
        configured = self._config.notifications.upgrade_targets
        if not configured:
            await self.broadcast(text, opts)
            return
        targets = [t for t in configured if t.enabled and t.chat_id is not None]
        for target in targets:
            try:
                assert target.chat_id is not None
                target_opts = SendRichOpts(
                    reply_markup=opts.reply_markup if opts else None,
                    allowed_roots=opts.allowed_roots if opts else None,
                    thread_id=target.topic_id,
                    reply_to_message_id=opts.reply_to_message_id if opts else None,
                )
                await send_rich(self._bot, target.chat_id, text, target_opts)
            except Exception:
                logger.warning(
                    "notify_upgrade: delivery failed for chat_id=%s topic_id=%s",
                    target.chat_id,
                    target.topic_id,
                    exc_info=True,
                )

    async def _on_startup(self) -> None:
        from ductor_bot.messenger.telegram.startup import run_startup

        await run_startup(self)
        self._sequential.set_bot_username(self._bot_username)

    def _register_handlers(self) -> None:
        r = self._router
        r.message(CommandStart(ignore_case=True))(self._on_start)
        r.message(Command("commands", ignore_case=True))(self._on_help)
        r.message(Command("help", ignore_case=True))(self._on_help)
        r.message(Command("info", ignore_case=True))(self._on_info)
        r.message(Command("stop_all", ignore_case=True))(self._on_stop_all)
        r.message(Command("stop", ignore_case=True))(self._on_stop)
        r.message(Command("restart", ignore_case=True))(self._on_restart)
        r.message(Command("new", ignore_case=True))(self._on_new)
        r.message(Command("session", ignore_case=True))(self._on_session)
        r.message(Command("sessions", ignore_case=True))(self._on_sessions)
        r.message(Command("tasks", ignore_case=True))(self._on_tasks)
        r.message(Command("showfiles", ignore_case=True))(self._on_showfiles)
        r.message(Command("agent_commands", ignore_case=True))(self._on_agent_commands)
        for cmd in _generic_router_commands(self._agent_name):
            r.message(Command(cmd, ignore_case=True))(self._on_command)
        r.message(F.forum_topic_created)(self._on_forum_topic_created)
        r.message(F.forum_topic_edited)(self._on_forum_topic_edited)
        r.message()(self._on_message)
        r.callback_query()(self._on_callback_query)

    def _register_member_handlers(self) -> None:
        """Register my_chat_member handlers on the dispatcher (not router).

        ``ChatMemberUpdated`` events bypass message middleware, so they go
        directly on the dispatcher.
        """
        from aiogram.filters import ChatMemberUpdatedFilter
        from aiogram.filters.chat_member_updated import (
            IS_MEMBER,
            IS_NOT_MEMBER,
        )

        self._dp.my_chat_member.register(
            self._on_bot_added,
            ChatMemberUpdatedFilter(IS_NOT_MEMBER >> IS_MEMBER),
        )
        self._dp.my_chat_member.register(
            self._on_bot_removed,
            ChatMemberUpdatedFilter(IS_MEMBER >> IS_NOT_MEMBER),
        )

    def _on_auth_hot_reload(self, config: AgentConfig, hot: dict[str, object]) -> None:
        """Update auth sets and language in-place when config is hot-reloaded."""
        if "allowed_user_ids" in hot:
            self._allowed_users.clear()
            self._allowed_users.update(config.allowed_user_ids)
            logger.info("Auth hot-reloaded: allowed_user_ids (%d)", len(self._allowed_users))
        if "allowed_group_ids" in hot:
            self._allowed_groups.clear()
            self._allowed_groups.update(config.allowed_group_ids)
            logger.info("Auth hot-reloaded: allowed_group_ids (%d)", len(self._allowed_groups))
            self._group_audit_task = asyncio.create_task(self._fire_audit())
        if "allowed_channel_ids" in hot:
            self._allowed_channels.clear()
            self._allowed_channels.update(config.allowed_channel_ids)
            logger.info("Auth hot-reloaded: allowed_channel_ids (%d)", len(self._allowed_channels))
        if "language" in hot:
            _rebuild_commands()
            self._lang_sync_task = asyncio.create_task(self._sync_commands())
            logger.info("Language hot-reloaded: commands re-synced")

    # -- Chat tracker (my_chat_member + /where + /leave) ------------------------

    def _on_group_rejected(self, chat_id: int, chat_type: str, title: str) -> None:
        """Callback from AuthMiddleware when a group message is rejected."""
        if self._chat_tracker:
            self._chat_tracker.record_rejected(chat_id, chat_type, title)

    async def _on_bot_added(self, event: ChatMemberUpdated) -> None:
        """Bot was added to a group or channel."""
        chat = event.chat
        is_channel = chat.type == "channel"
        if is_channel:
            allowed = chat.id in self._allowed_channels
            reject_key = "telegram.channel_not_whitelisted"
            chat_kind = "channel"
        else:
            allowed = chat.id in self._allowed_groups
            reject_key = "telegram.group_rejected"
            chat_kind = "group"
        if self._chat_tracker:
            self._chat_tracker.record_join(
                chat.id,
                chat.type,
                chat.title or "",
                allowed=allowed,
            )
        if not allowed:
            with contextlib.suppress(TelegramAPIError):
                await self._bot.send_message(
                    chat.id,
                    t(reject_key),
                )
            with contextlib.suppress(TelegramAPIError):
                await self._bot.leave_chat(chat.id)
            if self._chat_tracker:
                self._chat_tracker.record_leave(chat.id, "auto_left")
            logger.info(
                "Auto-left unauthorized %s chat_id=%d title=%s",
                chat_kind,
                chat.id,
                chat.title,
            )
            return
        await self._send_join_notification(chat.id)

    async def _on_bot_removed(self, event: ChatMemberUpdated) -> None:
        """Bot was removed from a group."""
        chat = event.chat
        status = "kicked" if event.new_chat_member.status == "kicked" else "left"
        if self._chat_tracker:
            self._chat_tracker.record_leave(chat.id, status)
        logger.info("Bot removed from group chat_id=%d status=%s", chat.id, status)

    async def _send_join_notification(self, chat_id: int) -> None:
        """Send JOIN_NOTIFICATION.md content and try to pin it."""
        if not self._orchestrator:
            return
        path = self._orch.paths.join_notification_path
        if not path.is_file():
            return
        text = path.read_text(encoding="utf-8").strip()
        if not text:
            return
        from ductor_bot.messenger.telegram.sender import _send_text_chunks

        msg = await _send_text_chunks(self._bot, chat_id, text)
        if msg:
            with contextlib.suppress(TelegramAPIError):
                await self._bot.pin_chat_message(chat_id, msg.message_id, disable_notification=True)

    _GROUP_AUDIT_INTERVAL = 86400  # 24 hours

    async def _fire_audit(self) -> None:
        """Fire-and-forget wrapper for ``audit_groups``."""
        await self.audit_groups()

    async def _run_group_audit_loop(self) -> None:
        """Run ``audit_groups`` every 24 hours."""
        while True:
            await asyncio.sleep(self._GROUP_AUDIT_INTERVAL)
            try:
                left = await self.audit_groups()
                if left:
                    logger.info("Periodic group audit: left %d group(s)", left)
            except Exception:
                logger.debug("Periodic group audit error", exc_info=True)

    async def audit_groups(self) -> int:
        """Leave groups where the bot is still a member but no longer allowed.

        Checks tracked active groups against ``allowed_group_ids`` and calls
        ``leave_chat`` for any that lost authorization.  Returns the number
        of groups left.
        """
        if not self._chat_tracker:
            return 0
        left = 0
        for rec in self._chat_tracker.get_all():
            if rec.status != "active":
                continue
            if rec.chat_type == "channel":
                if rec.chat_id in self._allowed_channels:
                    continue
            elif rec.chat_id in self._allowed_groups:
                continue
            # Not allowed — try to leave.
            try:
                await self._bot.leave_chat(rec.chat_id)
            except TelegramAPIError:
                logger.debug("audit_groups: leave_chat failed for %d", rec.chat_id, exc_info=True)
            self._chat_tracker.record_leave(rec.chat_id, "auto_left")
            logger.info("Audit: auto-left group %d (%s)", rec.chat_id, rec.title)
            left += 1
        return left

    @staticmethod
    def _where_line(r: ChatRecord) -> str:
        """Format a single chat record for /where output."""
        title = r.title or "untitled"
        return f"`{r.chat_id}` — {title} ({r.chat_type})"

    def _format_where(self) -> str:
        """Build the /where response text."""
        if not self._chat_tracker:
            return fmt(t("telegram.where_header"), SEP, t("telegram.where_no_tracker"))
        records = self._chat_tracker.get_all()
        if not records:
            return fmt(t("telegram.where_header"), SEP, t("telegram.where_empty"))

        sections: list[str] = []
        active = [r for r in records if r.status == "active" and r.allowed]
        rejected = [r for r in records if not r.allowed or r.status == "rejected"]
        left = [r for r in records if r.status in ("left", "kicked", "auto_left")]

        if active:
            lines = [self._where_line(r) for r in active]
            sections.append("**Active**\n" + "\n".join(lines))
        if rejected:
            lines = []
            for r in rejected:
                extra = f" — {r.rejected_count}x rejected" if r.rejected_count else ""
                lines.append(f"{self._where_line(r)}{extra}")
            sections.append("**Rejected**\n" + "\n".join(lines))
        if left:
            lines = [f"{self._where_line(r)} [{r.status}]" for r in left]
            sections.append("**Left**\n" + "\n".join(lines))

        return fmt(t("telegram.where_header"), SEP, *sections)

    async def _handle_where(self, chat_id: int, message: Message) -> None:
        """Handle /where: show all tracked chats/groups."""
        await send_rich(
            self._bot,
            chat_id,
            self._format_where(),
            SendRichOpts(
                reply_to_message_id=message.message_id,
                thread_id=get_thread_id(message),
            ),
        )

    async def _handle_leave(self, chat_id: int, message: Message) -> None:
        """Handle /leave <group_id>: manually leave a group."""
        thread_id = get_thread_id(message)
        parts = (message.text or "").strip().split(None, 1)
        if len(parts) < 2:
            await send_rich(
                self._bot,
                chat_id,
                fmt(t("telegram.leave_usage_header"), SEP, t("telegram.leave_usage")),
                SendRichOpts(reply_to_message_id=message.message_id, thread_id=thread_id),
            )
            return

        try:
            group_id = int(parts[1].strip())
        except ValueError:
            await send_rich(
                self._bot,
                chat_id,
                t("telegram.leave_invalid_id"),
                SendRichOpts(reply_to_message_id=message.message_id, thread_id=thread_id),
            )
            return

        try:
            await self._bot.leave_chat(group_id)
        except TelegramAPIError as exc:
            await send_rich(
                self._bot,
                chat_id,
                t("telegram.leave_failed", error=exc),
                SendRichOpts(reply_to_message_id=message.message_id, thread_id=thread_id),
            )
            return

        if self._chat_tracker:
            self._chat_tracker.record_leave(group_id, "left")

        await send_rich(
            self._bot,
            chat_id,
            t("telegram.left_group", group_id=group_id),
            SendRichOpts(reply_to_message_id=message.message_id, thread_id=thread_id),
        )

    # -- Welcome & help ---------------------------------------------------------

    async def _show_welcome(self, message: Message) -> None:
        """Send the welcome screen with auth status and quick-start buttons."""
        from ductor_bot.cli.auth import check_all_auth

        chat_id = message.chat.id
        thread_id = get_thread_id(message)
        user_name = message.from_user.first_name if message.from_user else ""

        auth_results = await asyncio.to_thread(check_all_auth)
        text = build_welcome_text(user_name, auth_results, self._config)
        keyboard = build_welcome_keyboard()
        key = get_session_key(message)
        reply_keyboard = await self._reply_keyboard_for_key(key)

        sent_with_image = await self._send_welcome_image(
            chat_id,
            text,
            keyboard,
            message,
            reply_keyboard=reply_keyboard,
            thread_id=thread_id,
        )
        if not sent_with_image:
            await send_rich(
                self._bot,
                chat_id,
                text,
                SendRichOpts(
                    reply_to_message_id=message.message_id,
                    reply_markup=keyboard,
                    reply_keyboard=reply_keyboard,
                    thread_id=thread_id,
                ),
            )

    async def _send_welcome_image(  # noqa: PLR0913
        self,
        chat_id: int,
        text: str,
        keyboard: InlineKeyboardMarkup,
        reply_to: Message,
        *,
        reply_keyboard: ReplyKeyboardMarkup | None = None,
        thread_id: int | None = None,
    ) -> bool:
        """Try to send welcome.png with caption. Returns True if caption was attached."""
        if not _WELCOME_IMAGE.is_file():
            return False

        html_caption: str | None = None
        if len(text) <= _CAPTION_LIMIT:
            html_caption = markdown_to_telegram_html(text)

        try:
            sent = await self._bot.send_photo(
                chat_id=chat_id,
                photo=FSInputFile(_WELCOME_IMAGE),
                caption=html_caption,
                parse_mode=ParseMode.HTML if html_caption else None,
                reply_markup=reply_keyboard or build_main_reply_keyboard(),
                reply_parameters=ReplyParameters(message_id=reply_to.message_id),
                message_thread_id=thread_id,
            )
            if html_caption:
                with contextlib.suppress(TelegramAPIError):
                    await self._bot.edit_message_reply_markup(
                        chat_id=chat_id,
                        message_id=sent.message_id,
                        reply_markup=keyboard,
                    )
        except TelegramBadRequest:
            logger.warning("Welcome image caption failed, retrying without")
            try:
                await self._bot.send_photo(
                    chat_id=chat_id,
                    photo=FSInputFile(_WELCOME_IMAGE),
                    reply_markup=reply_keyboard or build_main_reply_keyboard(),
                    reply_parameters=ReplyParameters(message_id=reply_to.message_id),
                    message_thread_id=thread_id,
                )
            except (TelegramAPIError, OSError):
                logger.exception("Failed to send welcome image")
                return False
            return False
        except (TelegramAPIError, OSError):
            logger.exception("Failed to send welcome image")
            return False
        return html_caption is not None

    async def _on_start(self, message: Message) -> None:
        """Handle /start: always show welcome screen."""
        if self._is_for_others(message):
            return
        if self._config.group_mention_only and not self._is_addressed(message):
            return
        await self._show_welcome(message)
        await self._send_join_notification(message.chat.id)

    async def _on_help(self, message: Message) -> None:
        """Handle /help and /commands: show command palette."""
        if self._is_for_others(message):
            return
        if self._config.group_mention_only and not self._is_addressed(message):
            return
        key = get_session_key(message)
        resp = await self._command_palette_response(key)
        await send_rich(
            self._bot,
            message.chat.id,
            resp.text,
            SendRichOpts(
                reply_to_message_id=message.message_id,
                reply_markup=button_grid_to_markup(resp.buttons),
                reply_keyboard=await self._reply_keyboard_for_key(key),
                thread_id=get_thread_id(message),
            ),
        )

    async def _command_palette_response(self, key: SessionKey) -> SelectorResponse:
        return SelectorResponse(
            await self._keyboard_panel_text(
                key,
                title="Command palette",
                body=_build_help_text(),
                next_tip=_keyboard_next_tip("/commands"),
            ),
            _keyboard_command_buttons("/commands"),
        )

    async def _on_agent_commands(self, message: Message) -> None:
        """Handle /agent_commands: explain multi-agent system + list commands."""
        if self._is_for_others(message):
            return
        if self._config.group_mention_only and not self._is_addressed(message):
            return
        chat_id = message.chat.id
        thread_id = get_thread_id(message)

        lines = [
            t("agents.telegram_explanation"),
            "",
            t("agents.commands_header"),
            "`/agents` — list all agents and their status",
            "`/agent_start <name>` — start a sub-agent",
            "`/agent_stop <name>` — stop a sub-agent",
            "`/agent_restart <name>` — restart a sub-agent",
            "",
            t("agents.setup_header"),
            t("agents.setup_instruction"),
        ]
        text = fmt(t("agents.system_header"), SEP, "\n".join(lines))
        await send_rich(
            self._bot,
            chat_id,
            text,
            SendRichOpts(reply_to_message_id=message.message_id, thread_id=thread_id),
        )

    async def _on_info(self, message: Message) -> None:
        """Handle /info: show project links and version."""
        if self._is_for_others(message):
            return
        if self._config.group_mention_only and not self._is_addressed(message):
            return
        from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup

        version = get_current_version()
        text = fmt(
            t("info.header"),
            t("info.version", version=version),
            SEP,
            t("info.telegram_description"),
        )
        keyboard = InlineKeyboardMarkup(
            inline_keyboard=[
                [
                    InlineKeyboardButton(
                        text="GitHub", url="https://github.com/PleasePrompto/ductor"
                    ),
                    InlineKeyboardButton(
                        text="Changelog",
                        url="https://github.com/PleasePrompto/ductor/releases",
                    ),
                ],
                [InlineKeyboardButton(text="PyPI", url="https://pypi.org/project/ductor/")],
            ],
        )
        await send_rich(
            self._bot,
            message.chat.id,
            text,
            SendRichOpts(
                reply_to_message_id=message.message_id,
                reply_markup=keyboard,
                thread_id=get_thread_id(message),
            ),
        )

    async def _on_showfiles(self, message: Message) -> None:
        """Handle /showfiles: interactive file browser for ~/.ductor."""
        text, keyboard = await file_browser_start(self._orch.paths)
        await send_rich(
            self._bot,
            message.chat.id,
            text,
            SendRichOpts(
                reply_to_message_id=message.message_id,
                reply_markup=keyboard,
                thread_id=get_thread_id(message),
            ),
        )

    # -- Interrupt, abort, commands, sessions ----------------------------------

    async def _on_interrupt(self, chat_id: int, message: Message) -> bool:
        return await handle_interrupt(
            self._orchestrator,
            self._bot,
            chat_id=chat_id,
            message=message,
        )

    async def _on_abort_all(self, chat_id: int, message: Message) -> bool:
        return await handle_abort_all(
            self._orchestrator,
            self._bot,
            chat_id=chat_id,
            message=message,
            abort_all_callback=self._abort_all_callback,
        )

    async def _on_abort(self, chat_id: int, message: Message) -> bool:
        return await handle_abort(
            self._orchestrator,
            self._bot,
            chat_id=chat_id,
            message=message,
        )

    async def _dispatch_direct_command(  # noqa: PLR0911
        self,
        chat_id: int,
        message: Message,
        text_lower: str,
    ) -> bool | None:
        """Handle commands that don't need the orchestrator. Returns True/None."""
        if text_lower.startswith("/where"):
            await self._handle_where(chat_id, message)
            return True
        if text_lower.startswith("/leave"):
            await self._handle_leave(chat_id, message)
            return True
        if text_lower.startswith(("/commands", "/help")):
            await self._on_help(message)
            return True
        if text_lower.startswith("/agent_commands"):
            await self._on_agent_commands(message)
            return True
        if text_lower.startswith("/info"):
            await self._on_info(message)
            return True
        if text_lower.startswith("/showfiles") and self._orchestrator is not None:
            await self._on_showfiles(message)
            return True
        if text_lower.startswith("/stop_all") and self._orchestrator is not None:
            await self._on_stop_all(message)
            return True
        return None

    async def _send_busy_state_change(self, key: SessionKey, message: Message) -> None:
        await send_rich(
            self._bot,
            key.chat_id,
            _BUSY_STATE_CHANGE_TEXT,
            SendRichOpts(
                reply_to_message_id=message.message_id,
                reply_keyboard=await self._reply_keyboard_for_key(key),
                thread_id=get_thread_id(message),
            ),
        )

    async def _send_busy_state_change_callback(
        self,
        key: SessionKey,
        *,
        thread_id: int | None = None,
    ) -> None:
        await self._bot.send_message(
            chat_id=key.chat_id,
            text=_BUSY_STATE_CHANGE_TEXT,
            reply_markup=await self._reply_keyboard_for_key(key),
            message_thread_id=thread_id,
        )

    def _state_change_blocked(self, key: SessionKey) -> bool:
        raw_busy = self._orch.is_chat_busy(key.chat_id, key.topic_id)
        busy = raw_busy if isinstance(raw_busy, bool) else False
        return self._sequential.get_lock(key.lock_key).locked() or busy

    def _clear_task_setup_pending_for_navigation(self, key: SessionKey) -> bool:
        """Cancel stale setup when the user leaves the setup flow via controls."""
        previous = self._task_setup_pending.pop(key.lock_key, None)
        if previous is None:
            return False
        logger.info("Task setup cancelled by navigation kind=%s", previous)
        return True

    async def _send_stale_keyboard_action(self, key: SessionKey, message: Message) -> None:
        await send_rich(
            self._bot,
            key.chat_id,
            "Azione tastiera non più disponibile. Tastiera aggiornata: riprova dal controllo corrente.",
            SendRichOpts(
                reply_to_message_id=message.message_id,
                reply_keyboard=await self._reply_keyboard_for_key(key),
                thread_id=get_thread_id(message),
            ),
        )

    async def _run_locked_quick_command(
        self,
        key: SessionKey,
        message: Message,
        runner: Callable[[], Awaitable[None]],
    ) -> bool:
        lock = self._sequential.get_lock(key.lock_key)
        raw_busy = self._orch.is_chat_busy(key.chat_id, key.topic_id)
        busy = raw_busy if isinstance(raw_busy, bool) else False
        if lock.locked() or busy:
            await self._send_busy_state_change(key, message)
            return True
        async with lock:
            await runner()
        return True

    def _target_key_for_new_command(self, message: Message, fallback: SessionKey) -> SessionKey:
        text = (message.text or "").strip()
        parts = text.split(None, 1)
        if len(parts) < 2:
            return fallback
        topic_arg = parts[1].strip()
        if not topic_arg.startswith("@"):
            return fallback
        topic_id = self._topic_names.find_by_name(fallback.chat_id, topic_arg[1:])
        if topic_id is None:
            return fallback
        return SessionKey(chat_id=fallback.chat_id, topic_id=topic_id)

    async def _handle_contextual_quick_label(
        self,
        key: SessionKey,
        message: Message,
    ) -> bool | None:
        reply_command = await resolve_contextual_reply_keyboard_action(self._orch, key, message.text or "")
        if reply_command is not None:
            if _reply_keyboard_command_needs_lock(reply_command):
                return await self._run_locked_quick_command(
                    key,
                    message,
                    lambda: self._handle_reply_keyboard_command(message, key, reply_command),
                )
            await self._handle_reply_keyboard_command(message, key, reply_command)
            return True

        if is_contextual_reply_keyboard_label(message.text or ""):
            await self._send_stale_keyboard_action(key, message)
            return True
        return None

    async def _on_quick_command(self, chat_id: int, message: Message) -> bool:
        """Handle a read-only command without the sequential lock.

        ``/model`` is special: when the chat is busy it returns an immediate
        "agent is working" message; otherwise it acquires the lock for an
        atomic model switch.
        """
        if (
            self._is_for_others(message)
            or (self._config.group_mention_only and not self._is_addressed(message))
            or not is_quick_command(message.text or "", getattr(self, "bot_instance_username", None))
        ):
            return False

        text_lower = (message.text or "").strip().lower()
        key = get_session_key(message)
        self._clear_task_setup_pending_for_navigation(key)
        direct = await self._dispatch_direct_command(chat_id, message, text_lower)
        orch = self._orchestrator
        if direct is not None or orch is None:
            return direct or False

        contextual_handled = await self._handle_contextual_quick_label(key, message)
        if contextual_handled is not None:
            return contextual_handled

        if _quick_command_needs_lock(text_lower):
            command, _has_args = _command_token_and_args(text_lower)
            lock_key = self._target_key_for_new_command(message, key) if command == "/new" else key
            if command == "/detach" and await self._detach_needs_confirmation(lock_key):
                await self._send_keyboard_confirmation(
                    message,
                    lock_key,
                    title="Detach visible session?",
                    body="The current attachment is visible in a Windows terminal. Detach only if Telegram should stop targeting it.",
                    confirm_data="qk:detach:yes",
                )
                return True
            runner = (
                (lambda: self._confirm_new_from_message(message, lock_key))
                if command == "/new"
                else (lambda: handle_command(orch, self._bot, message))
            )
            return await self._run_locked_quick_command(
                lock_key,
                message,
                runner,
            )

        await handle_command(orch, self._bot, message)
        return True

    async def _on_stop_all(self, message: Message) -> None:
        if self._is_for_others(message):
            return
        if self._config.group_mention_only and not self._is_addressed(message):
            return
        await self._send_keyboard_confirmation(
            message,
            get_session_key(message),
            title="Stop all agents?",
            body="This kills active runs on this agent and connected sub-agents.",
            confirm_data="qk:stopall:yes",
        )

    async def _on_stop(self, message: Message) -> None:
        if self._is_for_others(message):
            return
        if self._config.group_mention_only and not self._is_addressed(message):
            return
        await handle_abort(
            self._orchestrator,
            self._bot,
            chat_id=message.chat.id,
            message=message,
        )

    async def _on_command(self, message: Message) -> None:
        if self._is_for_others(message):
            return
        if self._config.group_mention_only and not self._is_addressed(message):
            return
        await handle_command(self._orch, self._bot, message)

    async def _on_new(self, message: Message) -> None:
        if self._is_for_others(message):
            return
        if self._config.group_mention_only and not self._is_addressed(message):
            return
        await self._confirm_new_from_message(message, self._target_key_for_new_command(message, get_session_key(message)))

    async def _confirm_new_from_message(self, message: Message, target_key: SessionKey) -> None:
        suffix = str(target_key.topic_id) if target_key.topic_id is not None else "main"
        await self._send_keyboard_confirmation(
            message,
            target_key,
            title="Start a new chat?",
            body="This resets the active provider session for this chat/topic.",
            confirm_data=f"qk:new:yes:{suffix}",
        )

    async def _on_forum_topic_created(self, message: Message) -> None:
        """Cache the name when a forum topic is created."""
        from ductor_bot.messenger.telegram.topic import get_topic_name_from_message

        name = get_topic_name_from_message(message)
        if name and message.message_thread_id is not None:
            self._topic_names.set(message.chat.id, message.message_thread_id, name)
            logger.debug(
                "Topic name cached: %d/%d = %s", message.chat.id, message.message_thread_id, name
            )

    async def _on_forum_topic_edited(self, message: Message) -> None:
        """Update the cache when a forum topic is renamed."""
        from ductor_bot.messenger.telegram.topic import get_topic_name_from_message

        name = get_topic_name_from_message(message)
        if name and message.message_thread_id is not None:
            self._topic_names.set(message.chat.id, message.message_thread_id, name)
            logger.debug(
                "Topic name updated: %d/%d = %s", message.chat.id, message.message_thread_id, name
            )

    def _build_session_help(self, *, repo_name: str | None = None, repo_path: str | None = None) -> str:
        """Build a concise /session help focused on immediate next actions."""
        repo_line = (
            f"Current repository: **{repo_name}**\n`{repo_path}`"
            if repo_name and repo_path
            else "No repository selected. Use `/repo` first."
        )
        return fmt(
            "**/session usage**",
            SEP,
            repo_line,
            "Start a named background session with:\n`/session <prompt>`",
            "Examples:\n`/session write tests for auth`\n`/session @codex review this module`",
            "Follow up later with:\n`@<name> <message>`",
            "See active sessions/processes with:\n`/active` or `/sessions`",
            "Attach to an existing session with:\n`/attach` or `/attach codex <session_id>`",
        )

    async def _on_session(self, message: Message) -> None:  # noqa: C901
        """Handle /session: submit a named background session."""
        import re

        text = (message.text or "").strip()
        parts = text.split(None, 1)
        chat_id = message.chat.id
        thread_id = get_thread_id(message)
        session_key = get_session_key(message)
        active_session = await self._orch._sessions.get_active(session_key)

        if len(parts) < 2 or not parts[1].strip():
            await send_rich(
                self._bot,
                chat_id,
                self._build_session_help(
                    repo_name=active_session.repo_name if active_session is not None else None,
                    repo_path=active_session.repo_path if active_session is not None else None,
                ),
                SendRichOpts(
                    reply_to_message_id=message.message_id,
                    reply_keyboard=await self._reply_keyboard_for_key(session_key),
                    thread_id=thread_id,
                ),
            )
            return

        prompt = parts[1].strip()

        # Parse optional @directive prefix:
        #   @provider [model] <prompt>    — e.g. @codex, @claude opus
        #   @model <prompt>               — e.g. @opus (infers provider)
        #   @session-name <prompt>        — follow-up to existing session
        provider_override: str | None = None
        model_override: str | None = None
        session_followup: str | None = None
        directive_match = re.match(r"@([a-zA-Z][a-zA-Z0-9_.-]*)\s+", prompt)
        if directive_match:
            directive_key = directive_match.group(1).lower()
            rest = prompt[directive_match.end() :]

            resolved = self._orch.resolve_session_directive(directive_key)
            if resolved:
                provider_override, model_override = resolved[0], resolved[1] or None
                prompt = rest
                # If key was a provider name, check for optional model after it
                if directive_key in ("claude", "codex", "gemini"):
                    model_match = re.match(r"([a-zA-Z][a-zA-Z0-9_.-]*)\s+", prompt)
                    if model_match:
                        candidate = model_match.group(1).lower()
                        if self._orch.is_known_model(candidate):
                            model_override = candidate
                            prompt = prompt[model_match.end() :]
            elif self._orch.get_named_session(chat_id, directive_key):
                session_followup = directive_key
                prompt = rest

        if session_followup is None and (
            active_session is None or not active_session.repo_name or not active_session.repo_path
        ):
            await send_rich(
                self._bot,
                chat_id,
                "No repository selected. Use `/repo` first, then start the session again.",
                SendRichOpts(
                    reply_to_message_id=message.message_id,
                    reply_keyboard=await self._reply_keyboard_for_key(session_key),
                    thread_id=thread_id,
                ),
            )
            return

        try:
            if session_followup:
                task_id = self._orch.submit_named_followup_bg(
                    chat_id, session_followup, prompt, message.message_id, thread_id
                )
                await send_rich(
                    self._bot,
                    chat_id,
                    fmt(
                        f"**[{session_followup}] Follow-up sent**",
                        SEP,
                        f"Task `{task_id}` queued.",
                    ),
                    SendRichOpts(
                        reply_to_message_id=message.message_id,
                        reply_keyboard=await self._reply_keyboard_for_key(session_key),
                        thread_id=thread_id,
                    ),
                )
            else:
                from ductor_bot.orchestrator.core import NamedSessionRequest

                ns_request = NamedSessionRequest(
                    message_id=message.message_id,
                    thread_id=thread_id,
                    provider_override=provider_override,
                    model_override=model_override,
                    repo_name=active_session.repo_name if active_session is not None else None,
                    repo_path=active_session.repo_path if active_session is not None else None,
                )
                task_id, session_name = self._orch.submit_named_session(
                    chat_id,
                    prompt,
                    ns_request,
                )
                ns = self._orch.get_named_session(chat_id, session_name)
                provider = ns.provider if ns else (provider_override or self._orch.config.provider)
                model = ns.model if ns else ""
                provider_label = {"claude": "Claude", "codex": "Codex", "gemini": "Gemini"}.get(
                    provider, provider
                )
                model_info = f" ({model})" if model else ""
                await send_rich(
                    self._bot,
                    chat_id,
                    fmt(
                        f"**Session `{session_name}` started**",
                        SEP,
                        f"Running on {provider_label}{model_info}.\n"
                        f"Follow up: `@{session_name} <message>`",
                    ),
                    SendRichOpts(
                        reply_to_message_id=message.message_id,
                        reply_keyboard=await self._reply_keyboard_for_key(session_key),
                        thread_id=thread_id,
                    ),
                )
        except ValueError as exc:
            await send_rich(
                self._bot,
                chat_id,
                str(exc),
                SendRichOpts(
                    reply_to_message_id=message.message_id,
                    reply_keyboard=await self._reply_keyboard_for_key(session_key),
                    thread_id=thread_id,
                ),
            )

    async def _on_sessions(self, message: Message) -> None:
        """Handle /sessions: show session management UI."""
        if self._config.group_mention_only and not self._is_addressed(message):
            return
        await handle_command(self._orch, self._bot, message)

    async def _on_tasks(self, message: Message) -> None:
        """Handle /tasks: show background task management UI."""
        if self._config.group_mention_only and not self._is_addressed(message):
            return
        await handle_command(self._orch, self._bot, message)

    async def _on_restart(self, message: Message) -> None:
        if self._config.group_mention_only and not self._is_addressed(message):
            return
        from ductor_bot.infra.restart import write_restart_sentinel

        chat_id = message.chat.id
        paths = self._orch.paths
        sentinel = paths.ductor_home / "restart-sentinel.json"
        await asyncio.to_thread(
            write_restart_sentinel, chat_id, t("startup.restart_default"), sentinel_path=sentinel
        )
        text = fmt(t("startup.restart_header"), SEP, t("startup.restart_body"))
        await send_rich(
            self._bot,
            message.chat.id,
            text,
            SendRichOpts(reply_to_message_id=message.message_id, thread_id=get_thread_id(message)),
        )
        self._exit_code = EXIT_RESTART
        await self._dp.stop_polling()

    # -- Callbacks -------------------------------------------------------------

    async def _on_callback_query(self, callback: CallbackQuery) -> None:
        """Handle inline keyboard button presses.

        Welcome quick-start (``w:`` prefix), model selector (``ms:`` prefix),
        and generic button callbacks are each routed to their own handler.

        All orchestrator interactions acquire the per-chat lock to prevent
        race conditions with concurrent webhook wake dispatch or model switches.
        """
        from aiogram.types import InaccessibleMessage

        await callback.answer()
        data = callback.data
        msg = callback.message
        if not data or msg is None or isinstance(msg, InaccessibleMessage):
            return

        chat_id = msg.chat.id
        key = get_session_key(msg)
        thread_id = get_thread_id(msg)
        resolved_data = resolve_callback_data(data)
        if resolved_data is None:
            await self._handle_unknown_callback(key, msg.message_id, data, thread_id=thread_id)
            return
        data = resolved_data
        set_log_context(operation="cb", chat_id=chat_id)
        logger.info("Callback data=%s", data[:40])
        self._record_mobile_activity(key, kind="callback", status="started", title=data[:80])

        # Resolve display label before data gets rewritten
        display_label: str = data
        if is_welcome_callback(data):
            display_label = get_welcome_button_label(data) or data
            resolved = resolve_welcome_callback(data)
            if not resolved:
                await self._handle_unknown_callback(key, msg.message_id, data, thread_id=thread_id)
                return
            data = resolved

        if await self._handle_user_input_callback(key, msg.message_id, data, msg):
            return

        if await self._route_special_callback(key, msg, data, thread_id=thread_id):
            return

        answer = parse_answer_callback(data)
        if answer is None:
            await self._handle_unknown_callback(key, msg.message_id, data, thread_id=thread_id)
            return
        display_label = answer

        await self._mark_button_choice(chat_id, msg, display_label)

        async with self._sequential.get_lock(key.lock_key):
            if self._config.streaming.enabled:
                await self._handle_streaming(msg, key, answer, thread_id=thread_id)
            else:
                await self._handle_non_streaming(msg, key, answer, thread_id=thread_id)

    async def _route_special_callback(
        self, key: SessionKey, msg: Message, data: str, *, thread_id: int | None = None
    ) -> bool:
        """Handle known callback namespaces. Returns True when handled."""
        message_id = msg.message_id
        handled = True
        if data.startswith(_POST_RUN_PREFIX):
            await self._handle_post_run_follow_up_callback(key, msg, data, thread_id=thread_id)
        elif data.startswith("pln:"):
            await self._handle_plan_mode_callback(key, msg, data, thread_id=thread_id)
        elif await self._route_prefix_callback(key, message_id, data, msg, thread_id=thread_id):
            pass
        else:
            handled = False

        from ductor_bot.orchestrator.selectors.model_selector import is_model_selector_callback

        if not handled and is_model_selector_callback(data):
            await self._handle_model_selector(key, message_id, data, thread_id=thread_id)
            handled = True

        from ductor_bot.orchestrator.selectors.cron_selector import is_cron_selector_callback

        if not handled and is_cron_selector_callback(data):
            await self._handle_cron_selector(key, message_id, data, thread_id=thread_id)
            handled = True

        if not handled and is_file_browser_callback(data):
            await self._handle_file_browser(key, message_id, data, thread_id=thread_id)
            handled = True

        if not handled and data.startswith("/"):
            await self._handle_slash_callback(key, message_id, data, thread_id=thread_id)
            handled = True

        return handled

    async def _handle_slash_callback(
        self,
        key: SessionKey,
        message_id: int,
        data: str,
        *,
        thread_id: int | None = None,
    ) -> None:
        command = data.strip().split(None, 1)[0].removeprefix("/")
        self._clear_task_setup_pending_for_navigation(key)
        if command == "new":
            await self._handle_keyboard_quick_callback(
                key,
                message_id,
                "qk:new:confirm",
                thread_id=thread_id,
            )
            return
        await self._handle_keyboard_quick_command(key, message_id, command, thread_id=thread_id)

    async def _handle_unknown_callback(
        self,
        key: SessionKey,
        message_id: int,
        data: str,
        *,
        thread_id: int | None = None,
    ) -> None:
        logger.warning("Ignoring unknown callback data=%s", data[:80])
        spec = ux_state_spec(TelegramUxState.EXPIRED)
        await edit_selector_response(
            self._bot,
            key.chat_id,
            message_id,
            SelectorResponse(
                await self._keyboard_panel_text(
                    key,
                    title=spec.title,
                    body=spec.body,
                    next_tip=spec.next_tip,
                ),
                _keyboard_nav_buttons(),
            ),
            thread_id=thread_id,
        )

    async def _handle_post_run_follow_up_callback(
        self,
        key: SessionKey,
        msg: Message,
        data: str,
        *,
        thread_id: int | None = None,
    ) -> None:
        action = data[len(_POST_RUN_PREFIX) :]
        if action == "dismiss":
            await edit_selector_response(
                self._bot,
                key.chat_id,
                msg.message_id,
                SelectorResponse(
                    await self._keyboard_panel_text(
                        key,
                        title="Next step dismissed",
                        body="No prompt was sent to the provider.",
                        next_tip="Use the controls below, or type a prompt normally.",
                    ),
                    _keyboard_nav_buttons(),
                ),
            )
            return

        if action == "continue":
            if self._state_change_blocked(key):
                await self._send_busy_state_change_callback(key, thread_id=thread_id)
                return
            await edit_selector_response(
                self._bot,
                key.chat_id,
                msg.message_id,
                SelectorResponse(
                    await self._keyboard_panel_text(
                        key,
                        title="Continuare questa chat?",
                        body="Invia un messaggio di continuazione strutturato che deve rispettare il protocollo del progetto attivo.",
                        next_tip="Conferma solo se vuoi un tentativo sicuro di continuazione.",
                    ),
                        ButtonGrid(
                            rows=[
                                [
                                    Button("Continua in sicurezza", f"{_POST_RUN_PREFIX}continue:yes"),
                                    Button("Annulla", f"{_POST_RUN_PREFIX}dismiss"),
                                ],
                            [Button("Imposta automazioni", "qk:cmd:automation"), Button("Control Panel", "qk:cmd:control")],
                        ]
                    ),
                ),
            )
            return

        if action == "continue:yes":
            if self._state_change_blocked(key):
                await self._send_busy_state_change_callback(key, thread_id=thread_id)
                return
            await edit_selector_response(
                self._bot,
                key.chat_id,
                msg.message_id,
                SelectorResponse(
                    await self._keyboard_panel_text(
                        key,
                        title="Continuing",
                        body="Sent a structured continue prompt to the provider.",
                        next_tip="Wait for the agent response before starting another run.",
                    ),
                    _keyboard_nav_buttons(),
                ),
            )
            async with self._sequential.get_lock(key.lock_key):
                if self._config.streaming.enabled:
                    await self._handle_streaming(
                        msg,
                        key,
                        _POST_RUN_CONTINUE_PROMPT,
                        thread_id=thread_id,
                    )
                else:
                    await self._handle_non_streaming(
                        msg,
                        key,
                        _POST_RUN_CONTINUE_PROMPT,
                        thread_id=thread_id,
                    )
            return

        await self._handle_unknown_callback(key, msg.message_id, data, thread_id=thread_id)

    async def _handle_plan_mode_message(self, message: Message, key: SessionKey, text: str) -> bool:
        if not text.strip().startswith("/plan"):
            return False
        session = await self._orch._sessions.get_active(key)
        token = secrets.token_urlsafe(12)
        draft = _PlanModeDraft(
            token=token,
            text=text,
            scope_id=str(getattr(session, "scope_id", "")) if session is not None else "",
            repo_path=str(getattr(session, "repo_path", "")) if session is not None else "",
            repo_id=str(getattr(session, "repo_id", "")) if session is not None else "",
            provider_session_id=str(getattr(session, "session_id", "")) if session is not None else "",
        )
        self._plan_mode_pending[key.lock_key] = draft
        await send_rich(
            self._bot,
            key.chat_id,
            await self._keyboard_panel_text(
                key,
                title="Plan draft ready",
                body="Approve explicitly to execute this plan in the current scope. If the repo/session changes, approval expires.",
                next_tip="Approve only from this chat/topic after reviewing the scope context.",
            ),
            SendRichOpts(
                reply_to_message_id=message.message_id,
                reply_markup=button_grid_to_markup(
                    ButtonGrid(
                        rows=[
                            [
                                Button("Approve plan", encode_callback_data(f"pln:approve:{token}")),
                                Button("Cancel", encode_callback_data(f"pln:reject:{token}")),
                            ]
                        ]
                    )
                ),
                thread_id=get_thread_id(message),
            ),
        )
        return True

    async def _handle_plan_mode_callback(
        self,
        key: SessionKey,
        msg: Message,
        data: str,
        *,
        thread_id: int | None = None,
    ) -> None:
        parts = data.split(":", 2)
        if len(parts) != 3:
            await self._handle_expired_plan_mode_callback(key, msg.message_id, thread_id=thread_id)
            return
        action, token = parts[1], parts[2]
        draft = self._plan_mode_pending.get(key.lock_key)
        if draft is None or draft.token != token or not await self._plan_mode_draft_matches(key, draft):
            self._plan_mode_pending.pop(key.lock_key, None)
            await self._handle_expired_plan_mode_callback(key, msg.message_id, thread_id=thread_id)
            return
        self._plan_mode_pending.pop(key.lock_key, None)
        if action == "reject":
            await edit_selector_response(
                self._bot,
                key.chat_id,
                msg.message_id,
                SelectorResponse(
                    await self._keyboard_panel_text(
                        key,
                        title="Plan cancelled",
                        body="No prompt was sent to the provider.",
                        next_tip="Type a new /plan command when ready.",
                    ),
                    _keyboard_nav_buttons(),
                ),
                thread_id=thread_id,
            )
            return
        if action != "approve":
            await self._handle_expired_plan_mode_callback(key, msg.message_id, thread_id=thread_id)
            return
        await edit_selector_response(
            self._bot,
            key.chat_id,
            msg.message_id,
            SelectorResponse(
                await self._keyboard_panel_text(
                    key,
                    title="Plan approved",
                    body="Executing the approved plan in this scope.",
                    next_tip="Wait for the agent response before starting another run.",
                ),
                _keyboard_nav_buttons(),
            ),
            thread_id=thread_id,
        )
        async with self._sequential.get_lock(key.lock_key):
            if self._config.streaming.enabled:
                await self._handle_streaming(msg, key, draft.text, thread_id=thread_id)
            else:
                await self._handle_non_streaming(msg, key, draft.text, thread_id=thread_id)

    async def _plan_mode_draft_matches(self, key: SessionKey, draft: _PlanModeDraft) -> bool:
        session = await self._orch._sessions.get_active(key)
        return bool(
            session is not None
            and str(getattr(session, "scope_id", "")) == draft.scope_id
            and str(getattr(session, "repo_path", "")) == draft.repo_path
            and str(getattr(session, "repo_id", "")) == draft.repo_id
            and str(getattr(session, "session_id", "")) == draft.provider_session_id
        )

    async def _handle_expired_plan_mode_callback(
        self,
        key: SessionKey,
        message_id: int,
        *,
        thread_id: int | None = None,
    ) -> None:
        await edit_selector_response(
            self._bot,
            key.chat_id,
            message_id,
            SelectorResponse(
                await self._keyboard_panel_text(
                    key,
                    title="Plan approval expired",
                    body="No prompt was sent. Create a fresh /plan draft for the current scope.",
                    next_tip="This prevents stale or cross-topic approvals from running in the wrong repo/session.",
                ),
                _keyboard_nav_buttons(),
            ),
            thread_id=thread_id,
        )

    async def _handle_user_input_callback(
        self,
        key: SessionKey,
        message_id: int,
        data: str,
        msg: Message,
    ) -> bool:
        parsed = parse_user_input_callback(data)
        if parsed is None:
            return False
        outcome = get_pending_user_input_registry().answer_option(
            parsed.token,
            question_index=parsed.question_index,
            option_index=parsed.option_index,
            key=key,
        )
        if not outcome.handled:
            await self._handle_expired_user_input_callback(key, message_id)
            return True
        label = "Answer received" if outcome.is_secret else outcome.label
        await self._mark_button_choice(key.chat_id, msg, label)
        return True

    async def _handle_expired_user_input_callback(
        self,
        key: SessionKey,
        message_id: int,
    ) -> None:
        spec = ux_state_spec(TelegramUxState.EXPIRED)
        await edit_selector_response(
            self._bot,
            key.chat_id,
            message_id,
            SelectorResponse(
                await self._keyboard_panel_text(
                    key,
                    title=spec.title,
                    body="Codex is no longer waiting for this answer. No prompt was sent.",
                    next_tip=spec.next_tip,
                ),
                _keyboard_nav_buttons(),
            ),
        )

    async def _route_prefix_callback(  # noqa: C901, PLR0911, PLR0912
        self,
        key: SessionKey,
        message_id: int,
        data: str,
        msg: Message | None = None,
        *,
        thread_id: int | None = None,
    ) -> bool:
        """Handle prefix-based callback namespaces. Returns True when handled."""
        chat_id = key.chat_id
        if data.startswith(MQ_SEND_NOW_PREFIX):
            await self._handle_queue_send_now(chat_id, message_id, data)
            return True

        if data.startswith(MQ_PREFIX):
            await self._handle_queue_cancel(chat_id, message_id, data)
            return True

        if data.startswith("upg:"):
            await self._handle_upgrade_callback(chat_id, message_id, data, thread_id=thread_id)
            return True

        if data.startswith(_QK_PREFIX):
            await self._handle_keyboard_quick_callback(key, message_id, data, thread_id=thread_id)
            return True

        if data.startswith("tnew:"):
            await self._handle_task_setup_callback(key, message_id, data, thread_id=thread_id)
            return True

        if data.startswith(_AUTO_CONTINUE_PREFIX):
            await self._handle_auto_continue_callback(key, message_id, data, msg, thread_id=thread_id)
            return True

        from ductor_bot.orchestrator.selectors.activity_selector import is_activity_callback
        from ductor_bot.orchestrator.selectors.control_panel import is_control_callback
        from ductor_bot.orchestrator.selectors.diff_selector import is_diff_callback
        from ductor_bot.orchestrator.selectors.files_selector import is_files_callback

        if is_control_callback(data):
            await self._handle_control_selector(key, message_id, data, thread_id=thread_id)
            return True

        if is_files_callback(data):
            await self._handle_files_selector(key, message_id, data, thread_id=thread_id)
            return True

        if is_diff_callback(data):
            await self._handle_diff_selector(key, message_id, data, thread_id=thread_id)
            return True

        if is_activity_callback(data):
            await self._handle_activity_selector(key, message_id, data, thread_id=thread_id)
            return True

        from ductor_bot.orchestrator.selectors.attach_selector import is_attach_selector_callback
        from ductor_bot.orchestrator.selectors.repo_selector import is_repo_selector_callback
        from ductor_bot.orchestrator.selectors.response_profile_selector import (
            is_response_profile_callback,
        )
        from ductor_bot.orchestrator.selectors.session_selector import is_session_selector_callback
        from ductor_bot.orchestrator.selectors.task_selector import is_task_selector_callback

        if is_session_selector_callback(data):
            await self._handle_session_selector(key, message_id, data, thread_id=thread_id)
            return True

        if is_task_selector_callback(data):
            await self._handle_task_selector(key, message_id, data, thread_id=thread_id)
            return True

        if is_response_profile_callback(data):
            await self._handle_response_profile_selector(key, message_id, data, thread_id=thread_id)
            return True

        if is_attach_selector_callback(data):
            await self._handle_attach_selector(key, message_id, data, thread_id=thread_id)
            return True

        if is_repo_selector_callback(data):
            await self._handle_repo_selector(key, message_id, data, thread_id=thread_id)
            return True

        if data.startswith("ns:"):
            await self._handle_ns_callback(key, data, thread_id=thread_id)
            return True

        return False

    async def _handle_control_selector(
        self,
        key: SessionKey,
        message_id: int,
        data: str,
        *,
        thread_id: int | None = None,
    ) -> None:
        from ductor_bot.orchestrator.selectors.control_panel import handle_control_callback

        resp = await handle_control_callback(self._orch, key, data)
        await edit_selector_response(self._bot, key.chat_id, message_id, resp, thread_id=thread_id)

    async def _handle_files_selector(
        self,
        key: SessionKey,
        message_id: int,
        data: str,
        *,
        thread_id: int | None = None,
    ) -> None:
        from ductor_bot.orchestrator.selectors.files_selector import handle_files_callback

        resp = await handle_files_callback(self._orch, key, data)
        await edit_selector_response(self._bot, key.chat_id, message_id, resp, thread_id=thread_id)

    async def _handle_diff_selector(
        self,
        key: SessionKey,
        message_id: int,
        data: str,
        *,
        thread_id: int | None = None,
    ) -> None:
        from ductor_bot.orchestrator.selectors.diff_selector import handle_diff_callback

        resp = await handle_diff_callback(self._orch, key, data)
        await edit_selector_response(self._bot, key.chat_id, message_id, resp, thread_id=thread_id)

    async def _handle_activity_selector(
        self,
        key: SessionKey,
        message_id: int,
        data: str,
        *,
        thread_id: int | None = None,
    ) -> None:
        from ductor_bot.orchestrator.selectors.activity_selector import handle_activity_callback

        resp = await handle_activity_callback(self._orch, key, data)
        await edit_selector_response(self._bot, key.chat_id, message_id, resp, thread_id=thread_id)

    async def _handle_response_profile_selector(
        self,
        key: SessionKey,
        message_id: int,
        data: str,
        *,
        thread_id: int | None = None,
    ) -> None:
        from ductor_bot.orchestrator.selectors.response_profile_selector import (
            handle_response_profile_callback,
        )

        resp = await handle_response_profile_callback(self._orch, key, data)
        await edit_selector_response(self._bot, key.chat_id, message_id, resp, thread_id=thread_id)

    async def _handle_keyboard_quick_callback(  # noqa: PLR0911
        self,
        key: SessionKey,
        message_id: int,
        data: str,
        *,
        thread_id: int | None = None,
    ) -> None:
        action = data[len(_QK_PREFIX) :]
        self._clear_task_setup_pending_for_navigation(key)
        if action == "cancel":
            await edit_selector_response(
                self._bot,
                key.chat_id,
                message_id,
                SelectorResponse(
                    await self._keyboard_panel_text(
                        key,
                        title="Cancelled",
                        body="No state was changed.",
                        next_tip="Choose another action below, or type a prompt.",
                    ),
                    _keyboard_command_buttons("/session"),
                ),
                thread_id=thread_id,
            )
            return

        if action == "new:confirm":
            suffix = str(key.topic_id) if key.topic_id is not None else "main"
            await edit_selector_response(
                self._bot,
                key.chat_id,
                message_id,
                SelectorResponse(
                    await self._keyboard_panel_text(
                        key,
                        title="Start a new chat?",
                        body="This resets the active provider session for this chat/topic.",
                        next_tip="Confirm only if you want a clean provider session.",
                    ),
                    _confirm_buttons(f"qk:new:yes:{suffix}"),
                ),
                thread_id=thread_id,
            )
            return

        if action == "stopall:confirm":
            await edit_selector_response(
                self._bot,
                key.chat_id,
                message_id,
                SelectorResponse(
                    await self._keyboard_panel_text(
                        key,
                        title="Stop all agents?",
                        body="This kills active runs on this agent and connected sub-agents.",
                        next_tip="Confirm only for emergency stop across agents.",
                    ),
                    _confirm_buttons("qk:stopall:yes"),
                ),
                thread_id=thread_id,
            )
            return

        if action == "new:yes" or action.startswith("new:yes:"):
            await self._handle_keyboard_new_confirm(
                self._new_target_key_from_action(key, action),
                message_id,
                thread_id=thread_id,
            )
            return

        if action == "stopall:yes":
            await self._handle_keyboard_stop_all_confirm(key, message_id, thread_id=thread_id)
            return

        if action == "detach:yes":
            await self._handle_keyboard_detach_confirm(key, message_id, thread_id=thread_id)
            return

        if action.startswith("cmd:"):
            await self._handle_keyboard_quick_command(
                key,
                message_id,
                action[4:],
                thread_id=thread_id,
            )
            return

        await self._handle_unknown_callback(key, message_id, data, thread_id=thread_id)

    def _new_target_key_from_action(self, key: SessionKey, action: str) -> SessionKey:
        parts = action.split(":", 2)
        if len(parts) < 3:
            return key
        if parts[2] == "main":
            return SessionKey(chat_id=key.chat_id)
        try:
            return SessionKey(chat_id=key.chat_id, topic_id=int(parts[2]))
        except ValueError:
            return key

    async def _handle_keyboard_new_confirm(
        self,
        key: SessionKey,
        message_id: int,
        *,
        thread_id: int | None = None,
    ) -> None:
        lock = self._sequential.get_lock(key.lock_key)
        raw_busy = self._orch.is_chat_busy(key.chat_id, key.topic_id)
        busy = raw_busy if isinstance(raw_busy, bool) else False
        if lock.locked() or busy:
            await self._send_busy_state_change_callback(key, thread_id=thread_id)
            return
        async with lock:
            result = await self._orch.handle_message(key, "/new")
        await edit_selector_response(
            self._bot,
            key.chat_id,
            message_id,
            SelectorResponse(
                await self._keyboard_panel_text(
                    key,
                    title="New chat started",
                    body=result.text,
                    next_tip="Choose repo/session controls below, or type your next prompt.",
                ),
                _keyboard_nav_buttons(),
            ),
            thread_id=thread_id,
        )
        await self._push_contextual_reply_keyboard(key, thread_id=thread_id)

    async def _handle_keyboard_detach_confirm(
        self,
        key: SessionKey,
        message_id: int,
        *,
        thread_id: int | None = None,
    ) -> None:
        lock = self._sequential.get_lock(key.lock_key)
        raw_busy = self._orch.is_chat_busy(key.chat_id, key.topic_id)
        busy = raw_busy if isinstance(raw_busy, bool) else False
        if lock.locked() or busy:
            await self._send_busy_state_change_callback(key, thread_id=thread_id)
            return
        async with lock:
            result = await self._orch.handle_message(key, "/detach")
        await edit_selector_response(
            self._bot,
            key.chat_id,
            message_id,
            SelectorResponse(
                await self._keyboard_panel_text(
                    key,
                    title="Detached",
                    body=result.text,
                    next_tip="Use Attach Center or Control Panel for the next action.",
                ),
                _keyboard_command_buttons("/attach"),
            ),
            thread_id=thread_id,
        )
        await self._push_contextual_reply_keyboard(key, thread_id=thread_id)

    async def _handle_keyboard_stop_all_confirm(
        self,
        key: SessionKey,
        message_id: int,
        *,
        thread_id: int | None = None,
    ) -> None:
        killed = await self._orch.abort_all()
        if self._abort_all_callback is not None:
            killed += await self._abort_all_callback()
        text = t("abort_all.done", count=killed) if killed else t("abort_all.nothing")
        await edit_selector_response(
            self._bot,
            key.chat_id,
            message_id,
            SelectorResponse(
                await self._keyboard_panel_text(
                    key,
                    title="Stop all complete",
                    body=text,
                    next_tip="Check Active Runs or Status before starting new work.",
                ),
                _keyboard_nav_buttons(),
            ),
            thread_id=thread_id,
        )
        await self._push_contextual_reply_keyboard(key, thread_id=thread_id)

    async def _handle_keyboard_quick_command(
        self,
        key: SessionKey,
        message_id: int,
        command: str,
        *,
        thread_id: int | None = None,
    ) -> None:
        if command in {"commands", "help"}:
            resp = await self._command_palette_response(key)
            await edit_selector_response(self._bot, key.chat_id, message_id, resp, thread_id=thread_id)
            await self._push_contextual_reply_keyboard(key, thread_id=thread_id)
            return

        if command == "session":
            active_session = await self._orch._sessions.get_active(key)
            await edit_selector_response(
                self._bot,
                key.chat_id,
                message_id,
                SelectorResponse(
                    await self._keyboard_panel_text(
                        key,
                        title="Session tools",
                        body=self._build_session_help(
                            repo_name=active_session.repo_name if active_session is not None else None,
                            repo_path=active_session.repo_path if active_session is not None else None,
                        ),
                        next_tip="Start with /session <prompt>, or manage existing sessions below.",
                    ),
                    _keyboard_command_buttons("/session"),
                ),
                thread_id=thread_id,
            )
            return

        if command == "detach" and await self._detach_needs_confirmation(key):
            await edit_selector_response(
                self._bot,
                key.chat_id,
                message_id,
                SelectorResponse(
                    await self._keyboard_panel_text(
                        key,
                        title="Detach visible session?",
                        body="The current attachment is visible in a Windows terminal. Detach only if Telegram should stop targeting it.",
                        next_tip="Confirm detach, or cancel and keep the current attachment.",
                    ),
                    _confirm_buttons("qk:detach:yes"),
                ),
                thread_id=thread_id,
            )
            return

        command_text = f"/{command}"
        if command in {"detach", "terminal"}:
            lock = self._sequential.get_lock(key.lock_key)
            raw_busy = self._orch.is_chat_busy(key.chat_id, key.topic_id)
            busy = raw_busy if isinstance(raw_busy, bool) else False
            if lock.locked() or busy:
                await self._send_busy_state_change_callback(key, thread_id=thread_id)
                return
            async with lock:
                result = await self._orch.handle_message(key, command_text)
        else:
            result = await self._orch.handle_message(key, command_text)
        await edit_selector_response(
            self._bot,
            key.chat_id,
            message_id,
            SelectorResponse(
                await self._keyboard_panel_text(
                    key,
                    title=_keyboard_command_title(command_text),
                    body=result.text,
                    next_tip=_keyboard_next_tip(command_text),
                ),
                _result_buttons_or_nav(command_text, result.buttons),
            ),
            thread_id=thread_id,
        )
        if command in {"detach", "repo", "terminal"}:
            await self._push_contextual_reply_keyboard(key, thread_id=thread_id)

    async def _detach_needs_confirmation(self, key: SessionKey) -> bool:
        maybe_session = self._orch._sessions.get_active(key)
        session = await maybe_session if inspect.isawaitable(maybe_session) else None
        return bool(
            session is not None
            and getattr(session, "attached_visible", False)
            and getattr(session, "attached_label", None)
        )

    async def _handle_model_selector(
        self,
        key: SessionKey,
        message_id: int,
        data: str,
        *,
        thread_id: int | None = None,
    ) -> None:
        """Handle model selector wizard by editing the message in-place."""
        from ductor_bot.orchestrator.selectors.model_selector import handle_model_callback

        if _model_callback_needs_lock(data):
            lock = self._sequential.get_lock(key.lock_key)
            if self._state_change_blocked(key):
                await self._send_busy_state_change_callback(key, thread_id=thread_id)
                return
            async with lock:
                resp = await handle_model_callback(self._orch, key, data)
        else:
            resp = await handle_model_callback(self._orch, key, data)
        await edit_selector_response(self._bot, key.chat_id, message_id, resp, thread_id=thread_id)
        if _model_callback_needs_lock(data):
            await self._push_contextual_reply_keyboard(key, thread_id=thread_id)

    async def _handle_cron_selector(
        self,
        key: SessionKey,
        message_id: int,
        data: str,
        *,
        thread_id: int | None = None,
    ) -> None:
        """Handle cron selector wizard by editing the message in-place."""
        from ductor_bot.orchestrator.selectors.cron_selector import handle_cron_callback

        if _cron_callback_needs_lock(data):
            lock = self._sequential.get_lock(key.lock_key)
            if self._state_change_blocked(key):
                await self._send_busy_state_change_callback(key, thread_id=thread_id)
                return
            async with lock:
                resp = await handle_cron_callback(self._orch, data)
        else:
            resp = await handle_cron_callback(self._orch, data)
        await edit_selector_response(self._bot, key.chat_id, message_id, resp, thread_id=thread_id)

    async def _handle_session_selector(
        self,
        key: SessionKey,
        message_id: int,
        data: str,
        *,
        thread_id: int | None = None,
    ) -> None:
        """Handle session selector wizard by editing the message in-place."""
        from ductor_bot.orchestrator.selectors.session_selector import handle_session_callback

        if _session_callback_needs_lock(data):
            lock = self._sequential.get_lock(key.lock_key)
            if self._state_change_blocked(key):
                await self._send_busy_state_change_callback(key, thread_id=thread_id)
                return
            async with lock:
                resp = await handle_session_callback(self._orch, key.chat_id, data)
                await self._clear_ended_named_attachment(key, data)
        else:
            resp = await handle_session_callback(self._orch, key.chat_id, data)
        await edit_selector_response(self._bot, key.chat_id, message_id, resp, thread_id=thread_id)
        if _session_callback_updates_keyboard(data):
            await self._push_contextual_reply_keyboard(key, thread_id=thread_id)

    async def _clear_ended_named_attachment(self, key: SessionKey, data: str) -> None:
        """Drop active ns:* attachment when the referenced named session ended."""
        action = data[4:] if data.startswith("nsc:") else ""
        maybe_session = self._orch._sessions.get_active(key)
        session = await maybe_session if inspect.isawaitable(maybe_session) else None
        label = session.attached_label if session is not None else None
        if not isinstance(label, str) or not label.startswith("ns:"):
            return
        if action == "endall" or (action.startswith("end:") and label == f"ns:{action[4:]}"):
            await self._orch._sessions.clear_attachment(key)

    async def _handle_task_selector(
        self,
        key: SessionKey,
        message_id: int,
        data: str,
        *,
        thread_id: int | None = None,
    ) -> None:
        """Handle task selector wizard by editing the message in-place."""
        from ductor_bot.orchestrator.selectors.task_selector import handle_task_callback

        hub = self._orch.task_hub
        if hub is None:
            return
        if _task_callback_needs_lock(data):
            lock = self._sequential.get_lock(key.lock_key)
            if self._state_change_blocked(key):
                await self._send_busy_state_change_callback(key, thread_id=thread_id)
                return
            async with lock:
                resp = await handle_task_callback(hub, key.chat_id, data)
        else:
            resp = await handle_task_callback(hub, key.chat_id, data)
        await edit_selector_response(self._bot, key.chat_id, message_id, resp, thread_id=thread_id)
        if _task_callback_updates_keyboard(data):
            await self._push_contextual_reply_keyboard(key, thread_id=thread_id)

    async def _handle_repo_selector(
        self,
        key: SessionKey,
        message_id: int,
        data: str,
        *,
        thread_id: int | None = None,
    ) -> None:
        """Handle repo selector wizard by editing the message in-place."""
        from ductor_bot.orchestrator.selectors.repo_selector import (
            handle_repo_callback,
            repo_switch_guard_response_for_name,
        )

        callback_data = f"rsc:s:{data[len('rsc:confirm_s:') :]}" if data.startswith("rsc:confirm_s:") else data
        repo_select_data = callback_data if callback_data.startswith("rsc:s:") else ""
        if repo_select_data:
            repo_name = repo_select_data[len("rsc:s:") :]
            guard = await repo_switch_guard_response_for_name(
                self._orch,
                key,
                repo_name,
                has_queued_prompt=self._sequential.has_pending_for_key(key.lock_key),
            )
            if guard is not None:
                await edit_selector_response(
                    self._bot,
                    key.chat_id,
                    message_id,
                    guard,
                    thread_id=thread_id,
                )
                return

        if data.startswith("rsc:s:") and await self._repo_switch_needs_confirmation(key, data):
            repo_name = data[len("rsc:s:") :]
            changes = await self._current_repo_changes(key)
            await edit_selector_response(
                self._bot,
                key.chat_id,
                message_id,
                SelectorResponse(
                    await self._keyboard_panel_text(
                        key,
                        title="Switch repository?",
                        body=f"Current repository has {changes.count} changed files. Review diff before switching if needed.",
                        next_tip="Confirm switch, or cancel and review Files/Show Diff first.",
                    ),
                    _confirm_buttons(f"rsc:confirm_s:{repo_name}"),
                ),
                thread_id=thread_id,
            )
            return

        if _repo_callback_needs_lock(data):
            lock = self._sequential.get_lock(key.lock_key)
            if self._state_change_blocked(key):
                await self._send_busy_state_change_callback(key, thread_id=thread_id)
                return
            async with lock:
                resp = await handle_repo_callback(
                    self._orch,
                    key,
                    callback_data,
                    has_queued_prompt=self._sequential.has_pending_for_key(key.lock_key),
                )
        else:
            resp = await handle_repo_callback(
                self._orch,
                key,
                callback_data,
                has_queued_prompt=self._sequential.has_pending_for_key(key.lock_key),
            )
        await edit_selector_response(self._bot, key.chat_id, message_id, resp, thread_id=thread_id)
        if _repo_callback_updates_keyboard(data):
            await self._push_contextual_reply_keyboard(key, thread_id=thread_id)

    async def _repo_switch_needs_confirmation(self, key: SessionKey, data: str) -> bool:
        repo_name = data[len("rsc:s:") :]
        maybe_session = self._orch._sessions.get_active(key)
        session = await maybe_session if inspect.isawaitable(maybe_session) else None
        if session is None or getattr(session, "repo_name", None) == repo_name:
            return False
        changes = await self._current_repo_changes(key)
        return changes.is_git_repo and changes.count > 0

    async def _current_repo_changes(self, key: SessionKey) -> ChangedFiles:
        maybe_session = self._orch._sessions.get_active(key)
        session = await maybe_session if inspect.isawaitable(maybe_session) else None
        repo_path = session.repo_path if session is not None and isinstance(session.repo_path, str) else None
        return get_changed_files(repo_path)

    async def _handle_attach_selector(
        self,
        key: SessionKey,
        message_id: int,
        data: str,
        *,
        thread_id: int | None = None,
    ) -> None:
        """Handle attach selector wizard by editing the message in-place."""
        from ductor_bot.orchestrator.selectors.attach_selector import handle_attach_callback

        if _attach_callback_needs_lock(data):
            lock = self._sequential.get_lock(key.lock_key)
            if self._state_change_blocked(key):
                await self._bot.send_message(
                    chat_id=key.chat_id,
                    text="Chat busy. Press Stop or wait for the active task before changing attachment.",
                    reply_markup=await self._reply_keyboard_for_key(key),
                    message_thread_id=thread_id,
                )
                return
            async with lock:
                resp = await handle_attach_callback(self._orch, key, data)
        else:
            resp = await handle_attach_callback(self._orch, key, data)
        await edit_selector_response(self._bot, key.chat_id, message_id, resp)
        if _attach_callback_updates_keyboard(data):
            await self._push_contextual_reply_keyboard(key, thread_id=thread_id)

    async def _push_contextual_reply_keyboard(
        self,
        key: SessionKey,
        *,
        thread_id: int | None = None,
    ) -> None:
        """Refresh Telegram's persistent reply keyboard with a disposable tip."""
        sent: object | None = None
        with contextlib.suppress(TelegramAPIError):
            sent = await self._bot.send_message(
                chat_id=key.chat_id,
                text=await self._keyboard_refresh_tip(key),
                reply_markup=await self._reply_keyboard_for_key(key),
                message_thread_id=thread_id,
            )
        message_id = getattr(sent, "message_id", None)
        if isinstance(message_id, int):
            task = asyncio.create_task(self._delete_keyboard_tip_later(key.chat_id, message_id))
            task.add_done_callback(lambda _: None)

    async def _keyboard_refresh_tip(self, key: SessionKey) -> str:
        """Build a short tip that explains the next useful mobile action."""
        from ductor_bot.orchestrator.context_indicators import (
            get_git_branch,
            model_indicator,
            repo_indicator,
        )

        if self._orchestrator is None:
            model = model_indicator(self._config.model)
            return f"Tastiera aggiornata. Ctx: `{model}`. Tip: scegli Repo, poi Attach Session."

        maybe_session = self._orch._sessions.get_active(key)
        session = await maybe_session if inspect.isawaitable(maybe_session) else None
        repo_name = session.repo_name if session is not None and isinstance(session.repo_name, str) else None
        repo_path = session.repo_path if session is not None and isinstance(session.repo_path, str) else None
        branch = await get_git_branch(repo_path)
        model_name = session.model if session is not None and isinstance(session.model, str) else self._config.model
        model = model_indicator(model_name)
        context = repo_indicator(repo_name, branch) if repo_name else "repo?"
        if self._orch.is_chat_busy(key.chat_id, key.topic_id):
            return f"Tastiera aggiornata. Ctx: `{context}` · `{model}`. Tip: Stop o Active Runs."
        if session is not None and session.attached_label:
            sid = session.session_id[:8] + "..." if session.session_id else "pending"
            return f"Tastiera aggiornata. Ctx: `{context}` · `{model}` · sid `{sid}`. Tip: scrivi o Open Windows."
        if session is not None and session.repo_name:
            return f"Tastiera aggiornata. Ctx: `{context}` · `{model}`. Tip: Attach Session o scrivi."
        return f"Tastiera aggiornata. Ctx: `{model}`. Tip: scegli Repo, poi Attach Session."

    async def _delete_keyboard_tip_later(self, chat_id: int, message_id: int) -> None:
        await asyncio.sleep(_KEYBOARD_TIP_DELETE_SECONDS)
        with contextlib.suppress(TelegramAPIError):
            await self._bot.delete_message(chat_id=chat_id, message_id=message_id)

    async def _handle_ns_callback(
        self, key: SessionKey, data: str, *, thread_id: int | None = None
    ) -> None:
        """Handle ``ns:<session_name>:<label>`` button callbacks from session results."""
        parsed = parse_ns_callback(data)
        if parsed is None:
            return
        session_name, label = parsed

        async with self._sequential.get_lock(key.lock_key):
            if self._config.streaming.enabled:
                from ductor_bot.orchestrator.flows import named_session_streaming

                result = await named_session_streaming(self._orch, key, session_name, label)
            else:
                from ductor_bot.orchestrator.flows import named_session_flow

                result = await named_session_flow(self._orch, key, session_name, label)

            if result.text:
                await send_rich(
                    self._bot,
                    key.chat_id,
                    result.text,
                    SendRichOpts(
                        allowed_roots=self.file_roots(self._orch.paths),
                        thread_id=thread_id,
                    ),
                )

    async def _handle_file_browser(
        self, key: SessionKey, message_id: int, data: str, *, thread_id: int | None = None
    ) -> None:
        """Handle file browser navigation or file request."""
        chat_id = key.chat_id
        text, keyboard, prompt = await handle_file_browser_callback(self._orch.paths, data)

        if prompt:
            # File request: remove the keyboard and send prompt to orchestrator
            with contextlib.suppress(TelegramBadRequest):
                await self._bot.edit_message_reply_markup(
                    chat_id=chat_id, message_id=message_id, reply_markup=None
                )
            async with self._sequential.get_lock(key.lock_key):
                if self._config.streaming.enabled:
                    fake_msg = await self._bot.send_message(
                        chat_id,
                        prompt,
                        parse_mode=None,
                        message_thread_id=thread_id,
                    )
                    await self._handle_streaming(fake_msg, key, prompt, thread_id=thread_id)
                else:
                    await self._handle_non_streaming(None, key, prompt, thread_id=thread_id)
            return

        # Directory navigation: edit message in-place
        with contextlib.suppress(TelegramBadRequest):
            await self._bot.edit_message_text(
                text=markdown_to_telegram_html(text),
                chat_id=chat_id,
                message_id=message_id,
                reply_markup=keyboard,
                parse_mode=ParseMode.HTML,
            )

    async def _handle_queue_cancel(self, chat_id: int, message_id: int, data: str) -> None:
        """Handle a ``mq:<entry_id>`` callback to cancel a queued message."""
        try:
            entry_id = int(data[len(MQ_PREFIX) :])
        except (ValueError, IndexError):
            return
        if await self._sequential.cancel_entry(chat_id, entry_id):
            return
        with contextlib.suppress(TelegramAPIError):
            await self._bot.edit_message_text(
                text=queue_expired_html(),
                chat_id=chat_id,
                message_id=message_id,
                parse_mode=ParseMode.HTML,
                reply_markup=None,
            )

    async def _handle_queue_send_now(self, chat_id: int, message_id: int, data: str) -> None:
        """Handle a queue promotion callback to send a queued message next."""
        try:
            entry_id = int(data[len(MQ_SEND_NOW_PREFIX) :])
        except (ValueError, IndexError):
            return
        if await self._sequential.promote_entry(chat_id, entry_id):
            return
        with contextlib.suppress(TelegramAPIError):
            await self._bot.edit_message_text(
                text=queue_expired_html(),
                chat_id=chat_id,
                message_id=message_id,
                parse_mode=ParseMode.HTML,
                reply_markup=None,
            )

    async def _mark_button_choice(self, chat_id: int, msg: Message, label: str) -> None:
        """Edit the bot message to append ``[USER ANSWER] label`` and remove the keyboard."""
        await mark_button_choice(self._bot, chat_id, msg, label)

    # -- Messages --------------------------------------------------------------

    async def _on_message(self, message: Message) -> None:
        text = await self._resolve_text(message)
        if text is None:
            return

        key = get_session_key(message)
        thread_id = get_thread_id(message)
        if await self._answer_pending_user_input_text(message, key, text):
            return

        if await self._handle_task_setup_message(message, key, text):
            return

        if await self._handle_plan_mode_message(message, key, text):
            return

        reply_command = await resolve_contextual_reply_keyboard_action(self._orch, key, text)
        if reply_command is not None:
            await self._handle_reply_keyboard_command(message, key, reply_command)
            return

        logger.debug("Message text=%s", text[:80])

        # #63: status_reaction (stage-based) wins over seen_reaction (one-shot).
        # Both enabled would fight over the same Telegram emoji slot.
        if self._config.scene.seen_reaction and not self._config.scene.status_reaction:
            await self._set_seen_reaction(message)

        if self._config.streaming.enabled:
            await self._handle_streaming(message, key, text, thread_id=thread_id)
        else:
            await self._handle_non_streaming(message, key, text, thread_id=thread_id)

    async def _on_pending_user_input_message(self, _chat_id: int, message: Message) -> bool:
        text = await self._resolve_text(message)
        if text is None:
            return False
        return await self._answer_pending_user_input_text(message, get_session_key(message), text)

    async def _answer_pending_user_input_text(
        self,
        message: Message,
        key: SessionKey,
        text: str,
    ) -> bool:
        registry = get_pending_user_input_registry()
        if not registry.has_pending_key(key):
            return False
        if _is_mobile_control_text(text, self._bot_username):
            return False
        outcome = registry.answer_text(key, text)
        if not outcome.handled:
            return False
        await send_rich(
            self._bot,
            key.chat_id,
            "Answer sent to Codex.",
            SendRichOpts(
                reply_to_message_id=message.message_id,
                reply_keyboard=await self._reply_keyboard_for_key(key),
                thread_id=get_thread_id(message),
            ),
        )
        return True

    async def _handle_task_setup_callback(
        self,
        key: SessionKey,
        message_id: int,
        data: str,
        *,
        thread_id: int | None = None,
    ) -> None:
        action = data[len("tnew:") :]
        if action == "cancel":
            self._task_setup_pending.pop(key.lock_key, None)
            await edit_selector_response(
                self._bot,
                key.chat_id,
                message_id,
                SelectorResponse(
                    await self._keyboard_panel_text(
                        key,
                        title="Configurazione annullata",
                        body="Non e stato creato nessun lavoro o automatismo.",
                        next_tip="Apri Lavori per ripartire, oppure scrivi un messaggio normale.",
                    ),
                    _keyboard_command_buttons("/tasks"),
                ),
            )
            return

        if action not in {"task", "cron", "loop", "webhook_wake", "webhook_task"}:
            await self._handle_unknown_callback(key, message_id, data, thread_id=thread_id)
            return

        if self._state_change_blocked(key):
            await self._send_busy_state_change_callback(key, thread_id=thread_id)
            return

        kind = cast("TaskSetupKind", action)
        wizard = TaskSetupWizard(kind=kind)
        self._task_setup_pending[key.lock_key] = wizard
        await edit_selector_response(
            self._bot,
            key.chat_id,
            message_id,
            SelectorResponse(
                await self._keyboard_panel_text(
                    key,
                    title="Configurazione guidata",
                    body=wizard_prompt(wizard),
                    next_tip="Rispondi solo al valore richiesto; poi verra fatta la domanda successiva.",
                ),
                ButtonGrid(
                    rows=[
                        [Button("Annulla setup", "tnew:cancel"), Button("Lavori", "qk:cmd:tasks")],
                        [Button("Automazioni", "qk:cmd:automation")],
                    ]
                ),
            ),
        )
        await self._push_contextual_reply_keyboard(key, thread_id=thread_id)

    async def _auto_continue_scope_context(  # noqa: PLR0911
        self,
        key: SessionKey,
        *,
        expected_scope_id: str = "",
        expected_repo_path: str = "",
        expected_repo_id: str = "",
        expected_provider_session_id: str = "",
    ) -> _AutoContinueScopeContext | None:
        maybe_session: object = self._orch._sessions.get_active(key)
        session = await maybe_session if inspect.isawaitable(maybe_session) else maybe_session
        if session is None:
            return None
        if isinstance(session, SessionData):
            session.refresh_scope_metadata()
            scope = session.scope_key
            if expected_scope_id and scope.slug != expected_scope_id:
                return None
            if expected_repo_path and scope.repo_path != expected_repo_path.replace("\\", "/").rstrip("/"):
                return None
            if expected_repo_id and scope.repo_id != expected_repo_id:
                return None
            if expected_provider_session_id and scope.provider_session_id != expected_provider_session_id:
                return None
            return _AutoContinueScopeContext(
                session=session,
                scope_id=scope.slug,
                scope_lock_key=scope.lock_key,
            )
        return _AutoContinueScopeContext(
            session=session,
            scope_id="",
            scope_lock_key=key.lock_key,
        )

    async def _handle_auto_continue_callback(
        self,
        key: SessionKey,
        message_id: int,
        data: str,
        msg: Message | None = None,
        *,
        thread_id: int | None = None,
    ) -> None:
        action = data[len(_AUTO_CONTINUE_PREFIX) :]
        if action not in {"on", "off"}:
            await self._handle_unknown_callback(key, message_id, data, thread_id=thread_id)
            return
        if self._state_change_blocked(key):
            await self._send_busy_state_change_callback(key, thread_id=thread_id)
            return
        enabled = action == "on"
        await self._orch._sessions.set_auto_continue(key, enabled)

        from ductor_bot.orchestrator.selectors.automation_selector import automation_selector_start

        resp = automation_selector_start(
            webhooks_enabled=self._orch.config.webhooks.enabled,
            heartbeat_enabled=self._orch.config.heartbeat.enabled,
            auto_continue_enabled=enabled,
            note="Auto continua attiva." if enabled else "Auto continua spenta.",
        )
        await edit_selector_response(self._bot, key.chat_id, message_id, resp, thread_id=thread_id)
        if enabled and msg is not None:
            await self._start_auto_continue_from_toggle(key, msg, thread_id=thread_id)

    async def _start_auto_continue_from_toggle(
        self,
        key: SessionKey,
        msg: Message,
        *,
        thread_id: int | None = None,
    ) -> None:
        await asyncio.sleep(0)
        ctx = await self._auto_continue_scope_context(key)
        scope_lock_key = ctx.scope_lock_key if ctx is not None else key.lock_key
        if self._sequential.has_pending_for_key(scope_lock_key):
            logger.info(
                "Auto continua immediate start paused: queued user messages chat_id=%s topic_id=%s",
                key.chat_id,
                key.topic_id,
            )
            await send_rich(
                self._bot,
                key.chat_id,
                _bot_ductor_text(
                    "**Auto continua in pausa**",
                    "Ci sono messaggi utente in coda. Li eseguo prima di avviare il ciclo automatico.",
                ),
                SendRichOpts(
                    reply_keyboard=await self._reply_keyboard_for_key(key),
                    thread_id=thread_id,
                ),
            )
            return

        async with self._sequential.get_lock(scope_lock_key):
            raw_busy = self._orch.is_chat_busy(key.chat_id, key.topic_id)
            if isinstance(raw_busy, bool) and raw_busy:
                await self._send_busy_state_change_callback(key, thread_id=thread_id)
                return
            logger.info(
                "Auto continua immediate start chat_id=%s topic_id=%s",
                key.chat_id,
                key.topic_id,
            )
            if self._config.streaming.enabled:
                await self._handle_streaming(msg, key, _POST_RUN_CONTINUE_PROMPT, thread_id=thread_id)
                return
            await self._handle_non_streaming(msg, key, _POST_RUN_CONTINUE_PROMPT, thread_id=thread_id)

    async def _handle_task_setup_message(
        self,
        message: Message,
        key: SessionKey,
        text: str,
    ) -> bool:
        wizard = self._task_setup_pending.get(key.lock_key)
        if wizard is None:
            return False

        if text.strip().lower() in {"/cancel", "cancel", "annulla"}:
            self._task_setup_pending.pop(key.lock_key, None)
            await send_rich(
                self._bot,
                key.chat_id,
                "Configurazione annullata. Non e stato creato nessun lavoro o automatismo.",
                SendRichOpts(
                    reply_to_message_id=message.message_id,
                    reply_keyboard=await self._reply_keyboard_for_key(key),
                    thread_id=get_thread_id(message),
                ),
            )
            return True

        try:
            parsed = apply_wizard_answer(wizard, text)
        except ValueError as exc:
            await send_rich(
                self._bot,
                key.chat_id,
                fmt("Serve una risposta diversa", SEP, str(exc), SEP, wizard_prompt(wizard)),
                SendRichOpts(
                    reply_to_message_id=message.message_id,
                    reply_keyboard=await self._reply_keyboard_for_key(key),
                    thread_id=get_thread_id(message),
                ),
            )
            return True

        if parsed is None:
            logger.info(
                "Task setup wizard advanced kind=%s step=%d",
                wizard.kind,
                wizard.step_index,
            )
            await send_rich(
                self._bot,
                key.chat_id,
                wizard_prompt(wizard),
                SendRichOpts(
                    reply_to_message_id=message.message_id,
                    reply_markup=button_grid_to_markup(
                        ButtonGrid(
                            rows=[
                                [Button("Annulla setup", "tnew:cancel"), Button("Automazioni", "qk:cmd:automation")],
                            ]
                        )
                    ),
                    reply_keyboard=await self._reply_keyboard_for_key(key),
                    thread_id=get_thread_id(message),
                ),
            )
            return True

        try:
            created = create_from_setup(
                self._orch,
                key,
                wizard.kind,
                parsed,
                message_id=message.message_id,
                parent_agent=self._agent_name,
            )
        except (OSError, RuntimeError, ValueError) as exc:
            self._task_setup_pending.pop(key.lock_key, None)
            logger.warning("Task setup creation failed kind=%s", wizard.kind, exc_info=True)
            await send_rich(
                self._bot,
                key.chat_id,
                fmt(
                    "Configurazione fallita",
                    SEP,
                    str(exc) or type(exc).__name__,
                    SEP,
                    "Non e stato creato nessun lavoro o automatismo. Apri Lavori per ripartire.",
                ),
                SendRichOpts(
                    reply_to_message_id=message.message_id,
                    reply_keyboard=await self._reply_keyboard_for_key(key),
                    thread_id=get_thread_id(message),
                ),
            )
            return True

        self._task_setup_pending.pop(key.lock_key, None)
        self._record_mobile_activity(key, kind="setup", status="completed", title=parsed.name[:80])
        await send_rich(
            self._bot,
            key.chat_id,
            created,
            SendRichOpts(
                reply_to_message_id=message.message_id,
                reply_markup=button_grid_to_markup(
                    _keyboard_command_buttons("/automation" if wizard.kind == "loop" else "/tasks")
                ),
                reply_keyboard=await self._reply_keyboard_for_key(key),
                thread_id=get_thread_id(message),
            ),
        )
        if wizard.kind == "loop":
            await self._start_loop_after_setup(key, parsed)
        return True

    async def _start_loop_after_setup(self, key: SessionKey, parsed: ParsedTaskSetup) -> None:
        """Start heartbeat machinery and queue the first loop run without blocking setup."""
        heartbeat = self._orch._observers.heartbeat
        if self._orch.config.heartbeat.enabled:
            if heartbeat.running:
                heartbeat.refresh_targets()
            else:
                await heartbeat.start()
        task = asyncio.create_task(self._run_loop_once_after_setup(key, parsed))
        task.add_done_callback(lambda _: None)

    async def _run_loop_once_after_setup(self, key: SessionKey, parsed: ParsedTaskSetup) -> None:
        """Run the first loop turn shortly after setup so the user gets immediate feedback."""
        await asyncio.sleep(0.25)
        try:
            ack_token = parsed.ack_token or self._orch.config.heartbeat.ack_token
            text = await self._orch.handle_heartbeat(
                key,
                prompt=build_loop_auto_reply_prompt(parsed.prompt, ack_token=ack_token),
                ack_token=ack_token,
                ignore_cooldown=True,
            )
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.warning("Loop first run failed", exc_info=True)
            return
        if not text:
            return
        await send_rich(
            self._bot,
            key.chat_id,
            text,
            SendRichOpts(
                reply_keyboard=await self._reply_keyboard_for_key(key),
                thread_id=key.topic_id,
            ),
        )

    async def _handle_reply_keyboard_command(
        self,
        message: Message,
        key: SessionKey,
        command: str,
    ) -> None:
        """Execute a persistent reply-keyboard label as its canonical command."""
        direct_handler = {
            "/commands": self._on_help,
            "/help": self._on_help,
            "/stop": self._on_stop,
        }.get(command)
        if direct_handler is not None:
            await direct_handler(message)
            return
        if command == "/new":
            await self._confirm_new_from_message(message, key)
            return
        if command == "/stop_all":
            await self._send_keyboard_confirmation(
                message,
                key,
                title="Stop all agents?",
                body="This kills active runs on this agent and connected sub-agents.",
                confirm_data="qk:stopall:yes",
            )
            return
        if command == "/session":
            await self._send_keyboard_session_help(message, key)
            return
        if command.startswith("asc:"):
            await self._handle_reply_keyboard_attach_action(message, key, command)
            return
        await self._send_keyboard_command_result(message, key, command)

    async def _send_keyboard_confirmation(
        self,
        message: Message,
        key: SessionKey,
        *,
        title: str,
        body: str,
        confirm_data: str,
    ) -> None:
        await send_rich(
            self._bot,
            key.chat_id,
            await self._keyboard_panel_text(
                key,
                title=title,
                body=body,
                next_tip="Confirm to continue, or cancel and choose another action.",
            ),
            SendRichOpts(
                reply_to_message_id=message.message_id,
                reply_markup=button_grid_to_markup(_confirm_buttons(confirm_data)),
                reply_keyboard=await self._reply_keyboard_for_key(key),
                thread_id=get_thread_id(message),
            ),
        )

    async def _send_keyboard_session_help(self, message: Message, key: SessionKey) -> None:
        active_session = await self._orch._sessions.get_active(key)
        await send_rich(
            self._bot,
            key.chat_id,
            await self._keyboard_panel_text(
                key,
                title="Session tools",
                body=self._build_session_help(
                    repo_name=active_session.repo_name if active_session is not None else None,
                    repo_path=active_session.repo_path if active_session is not None else None,
                ),
                next_tip="Start with /session <prompt>, or manage existing sessions below.",
            ),
            SendRichOpts(
                reply_to_message_id=message.message_id,
                reply_markup=button_grid_to_markup(_keyboard_command_buttons("/session")),
                reply_keyboard=await self._reply_keyboard_for_key(key),
                thread_id=get_thread_id(message),
            ),
        )

    async def _send_keyboard_command_result(
        self,
        message: Message,
        key: SessionKey,
        command: str,
    ) -> None:
        result = await self._orch.handle_message(key, command)
        self._record_mobile_activity(key, kind="command", status="completed", title=command)
        await send_rich(
            self._bot,
            key.chat_id,
            await self._keyboard_panel_text(
                key,
                title=_keyboard_command_title(command),
                body=result.text,
                next_tip=_keyboard_next_tip(command),
            ),
            SendRichOpts(
                reply_to_message_id=message.message_id,
                reply_markup=button_grid_to_markup(_result_buttons_or_nav(command, result.buttons)),
                reply_keyboard=await self._reply_keyboard_for_key(key),
                thread_id=get_thread_id(message),
            ),
        )

    async def _keyboard_context_line(self, key: SessionKey) -> str:
        from ductor_bot.orchestrator.context_indicators import (
            get_git_branch,
            model_indicator,
            repo_indicator,
            short_id,
        )

        if self._orchestrator is None:
            model = model_indicator(self._config.model)
            return f"Context: `no repo` · `{model}` · attach `none` · `ready`"

        maybe_session = self._orch._sessions.get_active(key)
        session = await maybe_session if inspect.isawaitable(maybe_session) else None
        repo_name = session.repo_name if session is not None and isinstance(session.repo_name, str) else None
        repo_path = session.repo_path if session is not None and isinstance(session.repo_path, str) else None
        branch = await get_git_branch(repo_path)
        model_name = session.model if session is not None and isinstance(session.model, str) else self._config.model
        repo = repo_indicator(repo_name, branch) if repo_name else "no repo"
        model = model_indicator(model_name)
        attached = session.attached_label if session is not None and session.attached_label else "none"
        sid = short_id(session.session_id if session is not None else "")
        scope = short_id(session.scope_id if session is not None else "")
        state = "busy" if self._orch.is_chat_busy(key.chat_id, key.topic_id) else "ready"
        return (
            f"Context: Scope `{repo}` · `{model}` · sid `{sid}` · scope `{scope}` · "
            f"attach `{attached}` · `{state}`"
        )

    async def _keyboard_panel_text(
        self,
        key: SessionKey,
        *,
        title: str,
        body: str,
        next_tip: str,
    ) -> str:
        return _bot_ductor_text(
            f"**{title}**",
            await self._keyboard_context_line(key),
            f"Next: {next_tip}",
            SEP,
            body,
        )

    async def _handle_reply_keyboard_attach_action(
        self,
        message: Message,
        key: SessionKey,
        action: str,
    ) -> None:
        """Execute a session action selected from the persistent keyboard."""
        from ductor_bot.orchestrator.selectors.attach_selector import handle_attach_callback

        if _attach_callback_needs_lock(action):
            lock = self._sequential.get_lock(key.lock_key)
            if lock.locked():
                await send_rich(
                    self._bot,
                    key.chat_id,
                    "Chat busy. Press Stop or wait for the active task before changing attachment.",
                    SendRichOpts(
                        reply_to_message_id=message.message_id,
                        reply_keyboard=await self._reply_keyboard_for_key(key),
                        thread_id=get_thread_id(message),
                    ),
                )
                return
            async with lock:
                resp = await handle_attach_callback(self._orch, key, action)
        else:
            resp = await handle_attach_callback(self._orch, key, action)
        await send_rich(
            self._bot,
            key.chat_id,
            resp.text,
            SendRichOpts(
                reply_to_message_id=message.message_id,
                reply_markup=button_grid_to_markup(resp.buttons),
                reply_keyboard=await self._reply_keyboard_for_key(key),
                thread_id=get_thread_id(message),
            ),
        )

    async def _set_seen_reaction(self, message: Message) -> None:
        """Set a seen reaction on the user message. Graceful degradation on failure."""
        try:
            from aiogram.types import ReactionTypeEmoji

            await self._bot.set_message_reaction(
                chat_id=message.chat.id,
                message_id=message.message_id,
                reaction=[ReactionTypeEmoji(emoji="\U0001f440")],
            )
        except Exception:
            logger.debug("Failed to set seen reaction", exc_info=True)

    async def _resolve_text(self, message: Message) -> str | None:
        """Extract processable text from *message* (plain text or media prompt)."""
        is_group = message.chat.type in ("group", "supergroup")

        if has_media(message):
            if is_group and (
                self._is_for_others(message)
                or (
                    self._config.group_mention_only
                    and not is_media_addressed(message, self._bot_id, self._bot_username)
                )
            ):
                return None
            paths = self._orch.paths
            return await resolve_media_text(
                self._bot, message, paths.telegram_files_dir, paths.workspace
            )
        if not message.text:
            return None
        if is_group:
            if self._is_for_others(message):
                return None
            if self._config.group_mention_only and not self._is_addressed(message):
                return None
        return strip_mention(message.text, self._bot_username)

    async def _handle_streaming(
        self,
        message: Message,
        key: SessionKey,
        text: str,
        *,
        thread_id: int | None = None,
        auto_continue_depth: int = 0,
    ) -> None:
        """Streaming flow: coalescer -> stream editor -> Telegram."""
        self._record_mobile_activity(key, kind="prompt", status="started", title=text[:80])
        result_text = await run_streaming_message(
            StreamingDispatch(
                bot=self._bot,
                orchestrator=self._orch,
                message=message,
                key=key,
                text=text,
                streaming_cfg=self._config.streaming,
                allowed_roots=self.file_roots(self._orch.paths),
                thread_id=thread_id,
                scene_config=self._config.scene,
            ),
        )
        self._record_mobile_activity(key, kind="run", status="completed", title=text[:80])
        await self._push_contextual_reply_keyboard(key, thread_id=thread_id)
        await self._send_mobile_run_summary(key, thread_id=thread_id, last_response_text=result_text)
        await self._maybe_auto_continue_after_run(
            message,
            key,
            result_text,
            thread_id=thread_id,
            auto_continue_depth=auto_continue_depth,
        )

    async def _handle_non_streaming(
        self,
        reply_to: Message | None,
        key: SessionKey,
        text: str,
        *,
        thread_id: int | None = None,
        auto_continue_depth: int = 0,
    ) -> None:
        """Non-streaming flow: one-shot orchestrator call -> Telegram delivery.

        ``reply_to`` doubles as the user's trigger message (passed as
        ``message`` so the reaction tracker anchors consistently with the
        streaming path — MED #10).
        """
        self._record_mobile_activity(key, kind="prompt", status="started", title=text[:80])
        result_text = await run_non_streaming_message(
            NonStreamingDispatch(
                bot=self._bot,
                orchestrator=self._orch,
                key=key,
                text=text,
                allowed_roots=self.file_roots(self._orch.paths),
                message=reply_to,
                reply_to=reply_to,
                thread_id=thread_id,
                scene_config=self._config.scene,
            ),
        )
        self._record_mobile_activity(key, kind="run", status="completed", title=text[:80])
        await self._send_mobile_run_summary(key, thread_id=thread_id, last_response_text=result_text)
        if reply_to is not None:
            await self._maybe_auto_continue_after_run(
                reply_to,
                key,
                result_text,
                thread_id=thread_id,
                auto_continue_depth=auto_continue_depth,
            )

    async def _maybe_auto_continue_after_run(  # noqa: PLR0913
        self,
        message: Message,
        key: SessionKey,
        result_text: str,
        *,
        thread_id: int | None = None,
        auto_continue_depth: int = 0,
        expected_scope_id: str = "",
        expected_repo_path: str = "",
        expected_repo_id: str = "",
        expected_provider_session_id: str = "",
    ) -> None:
        status = extract_harness_status(result_text)
        ctx = await self._auto_continue_scope_context(
            key,
            expected_scope_id=expected_scope_id,
            expected_repo_path=expected_repo_path,
            expected_repo_id=expected_repo_id,
            expected_provider_session_id=expected_provider_session_id,
        )
        if ctx is None:
            logger.info(
                "Auto continua skipped: scope mismatch chat_id=%s topic_id=%s depth=%s",
                key.chat_id,
                key.topic_id,
                auto_continue_depth,
            )
            return
        if getattr(ctx.session, "auto_continue_enabled", False) is not True:
            logger.info(
                "Auto continua skipped: disabled chat_id=%s topic_id=%s depth=%s",
                key.chat_id,
                key.topic_id,
                auto_continue_depth,
            )
            return
        if status is not None and status.code not in _AUTO_CONTINUE_STATUSES:
            logger.info(
                "Auto continua skipped: status=%s chat_id=%s topic_id=%s depth=%s",
                status.code,
                key.chat_id,
                key.topic_id,
                auto_continue_depth,
            )
            return
        await asyncio.sleep(0)
        if self._sequential.has_pending_for_key(ctx.scope_lock_key):
            logger.info(
                "Auto continua paused: queued user messages chat_id=%s topic_id=%s depth=%s",
                key.chat_id,
                key.topic_id,
                auto_continue_depth,
            )
            await send_rich(
                self._bot,
                key.chat_id,
                _bot_ductor_text(
                    "**Auto continua in pausa**",
                    "Ci sono messaggi utente in coda. Li eseguo prima di avviare un altro ciclo automatico.",
                ),
                SendRichOpts(
                    reply_keyboard=await self._reply_keyboard_for_key(key),
                    thread_id=thread_id,
                ),
            )
            return
        raw_busy = self._orch.is_chat_busy(key.chat_id, key.topic_id)
        if isinstance(raw_busy, bool) and raw_busy:
            logger.info(
                "Auto continua paused: chat busy chat_id=%s topic_id=%s depth=%s",
                key.chat_id,
                key.topic_id,
                auto_continue_depth,
            )
            await send_rich(
                self._bot,
                key.chat_id,
                _bot_ductor_text(
                    "**Auto continua in pausa**",
                    "La chat risulta ancora occupata. Non avvio un altro ciclo automaticamente.",
                ),
                SendRichOpts(
                    reply_keyboard=await self._reply_keyboard_for_key(key),
                    thread_id=thread_id,
                ),
            )
            return

        next_index = auto_continue_depth + 1
        if status is None:
            prompt = _POST_RUN_STATUS_RECOVERY_PROMPT
            notice = "Non trovo la riga finale STATO. Chiedo a Codex di ripristinare il protocollo e continuare solo se sicuro."
            logger.info(
                "Auto continua recovering missing final status chat_id=%s topic_id=%s depth=%s next_depth=%s",
                key.chat_id,
                key.topic_id,
                auto_continue_depth,
                next_index,
            )
        else:
            prompt = _POST_RUN_CONTINUE_PROMPT
            notice = f"STATO: {status.code} rilevato. Avvio il prossimo ciclo."
            logger.info(
                "Auto continua starting next cycle chat_id=%s topic_id=%s depth=%s next_depth=%s",
                key.chat_id,
                key.topic_id,
                auto_continue_depth,
                next_index,
            )
        await send_rich(
            self._bot,
            key.chat_id,
            _bot_ductor_text(
                "**Auto continua**",
                notice,
            ),
            SendRichOpts(
                reply_keyboard=await self._reply_keyboard_for_key(key),
                thread_id=thread_id,
            ),
        )
        if self._config.streaming.enabled:
            await self._handle_streaming(
                message,
                key,
                prompt,
                thread_id=thread_id,
                auto_continue_depth=next_index,
            )
            return
        await self._handle_non_streaming(
            message,
            key,
            prompt,
            thread_id=thread_id,
            auto_continue_depth=next_index,
        )

    async def _send_mobile_run_summary(
        self,
        key: SessionKey,
        *,
        thread_id: int | None = None,
        last_response_text: str = "",
    ) -> None:
        mobile = getattr(self._config, "mobile_control", None)
        if mobile is not None and not mobile.show_summary_after_run:
            return
        follow_up = mobile is None or getattr(mobile, "post_run_follow_up", True)
        maybe_session = self._orch._sessions.get_active(key)
        session = await maybe_session if inspect.isawaitable(maybe_session) else None
        repo_path = session.repo_path if session is not None and isinstance(session.repo_path, str) else None
        context_line = await self._keyboard_context_line(key)
        auto_continue_enabled = bool(
            session is not None and getattr(session, "auto_continue_enabled", False) is True
        )
        changes = get_changed_files(repo_path)
        harness_status = extract_harness_status(last_response_text)
        status_text = _harness_status_text(harness_status)
        continue_text = (
            "Continua ora invia un solo messaggio sicuro in questa chat."
            if _harness_status_allows_continue(harness_status)
            else "Continua ora non viene proposta per questo stato: serve prima una decisione o verifica."
        )
        if not follow_up and harness_status is None and (not changes.is_git_repo or changes.count == 0):
            return
        if changes.is_git_repo and changes.count > 0:
            body = fmt(
                f"Changed files: {changes.count}",
                status_text,
                "Primary: review diff before continuing.",
                continue_text,
                "Imposta automazioni crea messaggi futuri, ripetizioni, orari o webhook; non continua questa chat.",
            )
        elif changes.is_git_repo:
            body = fmt(
                "No changed files detected.",
                status_text,
                continue_text,
                "Imposta automazioni crea messaggi futuri, ripetizioni, orari o webhook; non continua questa chat.",
            )
        else:
            body = fmt(
                "No git diff available for the active context.",
                status_text,
                continue_text,
                "Imposta automazioni crea messaggi futuri, ripetizioni, orari o webhook; non continua questa chat.",
            )
        completed = ux_state_spec(TelegramUxState.COMPLETED)
        await send_rich(
            self._bot,
            key.chat_id,
            _bot_ductor_text(
                f"**{completed.title}**",
                context_line,
                body,
            ),
            SendRichOpts(
                reply_markup=button_grid_to_markup(
                    _post_run_buttons(
                        changes,
                        follow_up=follow_up,
                        harness_status=harness_status,
                        auto_continue_enabled=auto_continue_enabled,
                    )
                ),
                reply_keyboard=await self._reply_keyboard_for_key(key),
                thread_id=thread_id,
            ),
        )

    def _record_mobile_activity(
        self,
        key: SessionKey,
        *,
        kind: str,
        status: str,
        title: str,
    ) -> None:
        if self._orchestrator is None:
            return
        activity_log = getattr(self._orch, "activity_log", None)
        record = getattr(activity_log, "record", None)
        if callable(record):
            record(key, kind=kind, status=status, title=title)

    # -- Background handlers ---------------------------------------------------

    async def on_async_interagent_result(self, result: AsyncInterAgentResult) -> None:
        """Handle async inter-agent result via the message bus."""
        from ductor_bot.bus.adapters import from_interagent_result

        # Prefer the originating chat context carried by the result;
        # fall back to the sender agent's default DM.
        chat_id = result.chat_id or (
            self._config.allowed_user_ids[0] if self._config.allowed_user_ids else 0
        )
        if not chat_id:
            logger.warning("No chat_id available for async interagent result delivery")
            return
        set_log_context(operation="ia-async", chat_id=chat_id)
        await self._bus.submit(from_interagent_result(result, chat_id))

    async def on_task_result(self, result: TaskResult) -> None:
        """Handle background task result via the message bus."""
        from ductor_bot.bus.adapters import from_task_result

        chat_id = result.chat_id
        if not chat_id:
            chat_id = self._config.allowed_user_ids[0] if self._config.allowed_user_ids else 0
        if not chat_id:
            logger.warning("No chat_id for task result delivery (task=%s)", result.task_id)
            return
        set_log_context(operation="task", chat_id=chat_id)
        await self._bus.submit(from_task_result(result))

    async def on_task_question(
        self,
        task_id: str,
        question: str,
        prompt_preview: str,
        chat_id: int,
        thread_id: int | None = None,
    ) -> None:
        """Deliver a background task question via the message bus."""
        from ductor_bot.bus.adapters import from_task_question

        if not chat_id:
            chat_id = self._config.allowed_user_ids[0] if self._config.allowed_user_ids else 0
        if not chat_id:
            logger.warning("No chat_id for task question delivery (task=%s)", task_id)
            return
        set_log_context(operation="task", chat_id=chat_id)
        await self._bus.submit(
            from_task_question(task_id, question, prompt_preview, chat_id, topic_id=thread_id)
        )

    async def _handle_webhook_wake(self, chat_id: int, prompt: str) -> str | None:
        """Process webhook wake prompt via the message bus."""
        from ductor_bot.bus.envelope import LockMode

        set_log_context(operation="wh", chat_id=chat_id)
        key = SessionKey(chat_id=chat_id)
        lock = self._lock_pool.get(key.lock_key)
        async with lock:
            result = await self._orch.handle_message(key, prompt)

        # Deliver result — lock already released, skip bus lock
        from ductor_bot.bus.adapters import from_webhook_wake

        env = from_webhook_wake(chat_id, prompt)
        env.result_text = result.text
        env.lock_mode = LockMode.NONE  # Lock already held above
        await self._bus.submit(env)
        return result.text

    # -- Update notifications --------------------------------------------------

    async def _on_update_available(self, info: VersionInfo) -> None:
        """Notify all users about a new version via Telegram."""
        from ductor_bot.messenger.telegram.upgrade_handler import on_update_available

        await on_update_available(self, info)

    async def _handle_upgrade_callback(
        self, chat_id: int, message_id: int, data: str, *, thread_id: int | None = None
    ) -> None:
        """Handle ``upg:yes:<version>``, ``upg:no``, and ``upg:cl:<version>`` callbacks."""
        from ductor_bot.messenger.telegram.upgrade_handler import handle_upgrade_callback

        await handle_upgrade_callback(self, chat_id, message_id, data, thread_id=thread_id)

    async def _sync_commands(self) -> bool:
        from aiogram.types import (
            BotCommandScopeAllGroupChats,
            BotCommandScopeAllPrivateChats,
            BotCommandScopeChat,
        )

        desired = _BOT_COMMANDS
        desired_tuples = [(c.command, c.description) for c in desired]
        updated = False

        scopes: list[BotCommandScopeAllPrivateChats | BotCommandScopeAllGroupChats | BotCommandScopeChat | None] = [
            None,
            BotCommandScopeAllPrivateChats(),
            BotCommandScopeAllGroupChats(),
        ]
        scopes.extend(BotCommandScopeChat(chat_id=chat_id) for chat_id in self._config.allowed_user_ids)
        scopes.extend(BotCommandScopeChat(chat_id=chat_id) for chat_id in self._config.allowed_group_ids)

        for scope in scopes:
            try:
                current = (
                    await self._bot.get_my_commands()
                    if scope is None
                    else await self._bot.get_my_commands(scope=scope)
                )
            except TelegramAPIError:
                current = []

            current_tuples = [(c.command, c.description) for c in current]
            if current_tuples == desired_tuples:
                continue

            if scope is None:
                await self._bot.set_my_commands(desired)
                logger.info("Updated %d bot commands (default scope)", len(desired))
            else:
                await self._bot.set_my_commands(desired, scope=scope)
                logger.info("Updated %d bot commands for %s", len(desired), type(scope).__name__)
            updated = True
        return updated

    async def _watch_restart_marker(self) -> None:
        """Poll for restart-requested marker file."""
        paths = self._orch.paths
        marker = paths.ductor_home / "restart-requested"
        try:
            while True:
                await asyncio.sleep(2.0)
                if await asyncio.to_thread(consume_restart_marker, marker_path=marker):
                    logger.info("Restart marker detected, stopping polling")
                    self._exit_code = EXIT_RESTART
                    await self._dp.stop_polling()
        except asyncio.CancelledError:
            logger.debug("Restart watcher cancelled")

    async def run(self) -> int:
        """Start polling. Returns exit code (0 = normal, 42 = restart)."""
        logger.info("Starting Telegram bot (aiogram, long-polling)...")
        await self._bot.delete_webhook(drop_pending_updates=True)
        # Flush any lingering polling session from a previous instance (e.g.
        # after /agent_restart).  offset=-1 confirms all pending updates and
        # immediately takes over the polling slot on Telegram's servers,
        # preventing TelegramConflictError on the first real getUpdates call.
        with contextlib.suppress(Exception):
            from aiogram.methods import GetUpdates

            await self._bot(GetUpdates(offset=-1, timeout=0))
        allowed_updates = self._dp.resolve_used_update_types()
        logger.info("Polling allowed_updates=%s", ",".join(allowed_updates))
        await self._dp.start_polling(
            self._bot,
            allowed_updates=allowed_updates,
            close_bot_session=True,
            handle_signals=False,
        )
        return self._exit_code

    async def shutdown(self) -> None:
        await _cancel_task(self._restart_watcher)
        await _cancel_task(self._group_audit_task)
        if self._update_observer:
            await self._update_observer.stop()
        if self._orchestrator:
            await self._orchestrator.shutdown()

        # Release the Telegram polling session so a new bot instance can start.
        # Without this, Telegram rejects the next getUpdates call with
        # TelegramConflictError ("terminated by other getUpdates request").
        with contextlib.suppress(Exception):
            await self._dp.stop_polling()
        with contextlib.suppress(Exception):
            await self._bot.delete_webhook(drop_pending_updates=False)
        with contextlib.suppress(Exception):
            await self._bot.session.close()

        logger.info("Telegram bot shut down")
