"""Bot command definitions shared across layers.

Commands are ordered by usage frequency (most used first).
Descriptions are kept ≤22 chars so mobile clients don't truncate.
"""

from __future__ import annotations

from ductor_bot.i18n import t_cmd

# -- Core commands (every agent, shown in Telegram popup) ------------------
# Sorted by typical usage: daily actions → power-user → rare maintenance.


def get_bot_commands() -> list[tuple[str, str]]:
    """Return bot commands with translated descriptions."""
    return [
        ("commands", t_cmd("bot.commands")),
        ("control", t_cmd("bot.control")),
        ("automation", t_cmd("bot.automation")),
        ("files", t_cmd("bot.files")),
        ("activity", t_cmd("bot.activity")),
        ("repo", t_cmd("bot.repo")),
        ("active", t_cmd("bot.active")),
        ("terminal", t_cmd("bot.terminal")),
        ("lunel", t_cmd("bot.lunel")),
        ("attach", t_cmd("bot.attach")),
        ("new", t_cmd("bot.new")),
        ("session", t_cmd("bot.session")),
        ("sessions", t_cmd("bot.sessions")),
        ("status", t_cmd("bot.status")),
        ("model", t_cmd("bot.model")),
        ("response", t_cmd("bot.response")),
        ("tasks", t_cmd("bot.tasks")),
        ("cron", t_cmd("bot.cron")),
        ("showfiles", t_cmd("bot.showfiles")),
        ("agent_commands", t_cmd("bot.agent_commands")),
        ("info", t_cmd("bot.info")),
        ("stop", t_cmd("bot.stop")),
        ("stop_all", t_cmd("multiagent.stop_all")),
        ("help", t_cmd("bot.help")),
    ]


def get_multiagent_sub_commands() -> list[tuple[str, str]]:
    """Return multi-agent sub-commands with translated descriptions."""
    return [
        ("agents", t_cmd("multiagent.agents")),
        ("agent_start", t_cmd("multiagent.agent_start")),
        ("agent_stop", t_cmd("multiagent.agent_stop")),
        ("agent_restart", t_cmd("multiagent.agent_restart")),
        ("stop_all", t_cmd("multiagent.stop_all")),
    ]


# Backward-compatible module-level aliases.
# These are evaluated at import time, so i18n must be auto-initialized by then.
BOT_COMMANDS: list[tuple[str, str]] = get_bot_commands()
MULTIAGENT_SUB_COMMANDS: list[tuple[str, str]] = get_multiagent_sub_commands()
