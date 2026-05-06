"""Inline selector for response profile presets."""

from __future__ import annotations

from typing import TYPE_CHECKING

from ductor_bot.orchestrator.response_profiles import (
    RESPONSE_PROFILES,
    normalize_response_profile,
    response_profile_label,
)
from ductor_bot.orchestrator.selectors.models import Button, ButtonGrid, SelectorResponse
from ductor_bot.text.response_format import SEP, fmt

if TYPE_CHECKING:
    from ductor_bot.orchestrator.core import Orchestrator
    from ductor_bot.session.key import SessionKey

RSP_PREFIX = "rsp:"


def is_response_profile_callback(data: str) -> bool:
    return data.startswith(RSP_PREFIX)


async def response_profile_selector_start(
    orch: Orchestrator,
    key: SessionKey,
    *,
    note: str = "",
) -> SelectorResponse:
    session = await orch._sessions.get_active(key)
    current = response_profile_label(session.response_profile if session is not None else "")
    return _build_response(current=current, note=note)


async def set_response_profile(
    orch: Orchestrator,
    key: SessionKey,
    profile_id: str,
) -> SelectorResponse:
    normalized = normalize_response_profile(profile_id)
    if normalized != profile_id.strip().lower() and profile_id.strip().lower() not in {
        "",
        "default",
        "off",
        "none",
        "no",
    }:
        return await response_profile_selector_start(
            orch,
            key,
            note=f"Unknown profile `{profile_id}`.",
        )
    await orch._sessions.set_response_profile(key, normalized)
    label = response_profile_label(normalized)
    return _build_response(current=label, note=f"Response profile set to `{label}`.")


async def handle_response_profile_callback(
    orch: Orchestrator,
    key: SessionKey,
    data: str,
) -> SelectorResponse:
    action = data[len(RSP_PREFIX) :]
    if action == "r":
        return await response_profile_selector_start(orch, key)
    if action.startswith("set:"):
        return await set_response_profile(orch, key, action[4:])
    return await response_profile_selector_start(orch, key, note="Unknown response profile action.")


def _build_response(*, current: str, note: str = "") -> SelectorResponse:
    lines = [f"Current: `{current}`", ""]
    lines.extend(
        f"- `{profile.profile_id}`: {profile.description}"
        for profile in RESPONSE_PROFILES.values()
    )
    lines.append("- `default`: no extra response instruction")
    body = "\n".join(lines)
    if note:
        body = f"{note}\n\n{body}"
    return SelectorResponse(
        text=fmt(
            "Response profiles",
            SEP,
            body,
            SEP,
            "Use `/response <profile>` or tap a preset. Applies to this chat/topic until changed.",
        ),
        buttons=_buttons(),
    )


def _buttons() -> ButtonGrid:
    rows = [
        [Button("Default", "rsp:set:default"), Button("Concise", "rsp:set:concise")],
        [Button("Technical", "rsp:set:technical"), Button("Report", "rsp:set:report")],
        [Button("Decision", "rsp:set:decision"), Button("Refresh", "rsp:r")],
        [Button("Commands", "qk:cmd:commands"), Button("Status", "qk:cmd:status")],
    ]
    return ButtonGrid(rows=rows)
