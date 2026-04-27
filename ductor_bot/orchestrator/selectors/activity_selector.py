"""Mobile activity feed selector."""

from __future__ import annotations

from typing import TYPE_CHECKING

from ductor_bot.orchestrator.selectors.models import Button, ButtonGrid, SelectorResponse
from ductor_bot.text.response_format import SEP, fmt

if TYPE_CHECKING:
    from ductor_bot.orchestrator.core import Orchestrator
    from ductor_bot.session.key import SessionKey

ACT_PREFIX = "act:"


def is_activity_callback(data: str) -> bool:
    return data.startswith(ACT_PREFIX)


async def activity_selector_start(orch: Orchestrator, key: SessionKey) -> SelectorResponse:
    return await _build_activity(orch, key)


async def handle_activity_callback(orch: Orchestrator, key: SessionKey, data: str) -> SelectorResponse:
    del data
    return await _build_activity(orch, key)


async def _build_activity(orch: Orchestrator, key: SessionKey) -> SelectorResponse:
    activity_log = getattr(orch, "activity_log", None)
    text = activity_log.format_recent(key, limit=10) if activity_log is not None else "No recent activity."
    return SelectorResponse(
        text=fmt(
            "**Activity**",
            "Primary: Control Panel",
            "Next: refresh activity, inspect active runs, or type normally to prompt Codex.",
            SEP,
            text,
        ),
        buttons=ButtonGrid(
            rows=[
                [Button("Refresh", "act:refresh"), Button("Active Runs", "qk:cmd:active")],
                [Button("Files", "qk:cmd:files"), Button("Control Panel", "qk:cmd:control")],
            ]
        ),
    )
