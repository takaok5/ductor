"""Tests for the interactive task selector."""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock

from ductor_bot.orchestrator.selectors.models import SelectorResponse
from ductor_bot.orchestrator.selectors.task_selector import (
    handle_task_callback,
    task_selector_start,
)
from ductor_bot.tasks.models import TaskEntry


def _task(task_id: str, *, status: str) -> TaskEntry:
    return TaskEntry(
        task_id=task_id,
        chat_id=1,
        parent_agent="main",
        name=task_id,
        prompt_preview="prompt",
        provider="codex",
        model="gpt-5.5",
        status=status,
    )


def _callbacks(resp: SelectorResponse) -> list[str]:
    buttons = resp.buttons
    assert buttons is not None
    return [button.callback_data for row in buttons.rows for button in row]


def test_bulk_buttons_open_confirmation_panels() -> None:
    hub = MagicMock()
    hub.registry.list_all.return_value = [
        _task("running-1", status="running"),
        _task("running-2", status="running"),
        _task("done-1", status="done"),
    ]

    resp = task_selector_start(hub, chat_id=1)

    callbacks = _callbacks(resp)
    assert "tsc:confirm:cancelall" in callbacks
    assert "tsc:confirm:cleanup" in callbacks
    assert "tsc:cancelall" not in callbacks
    assert "tsc:cleanup" not in callbacks


async def test_cancel_all_requires_second_confirmation_tap() -> None:
    hub = MagicMock()
    hub.cancel_all = AsyncMock(return_value=2)
    hub.registry.list_all.return_value = []

    resp = await handle_task_callback(hub, 1, "tsc:confirm:cancelall")

    hub.cancel_all.assert_not_awaited()
    assert "Cancel all running tasks" in resp.text
    assert _callbacks(resp) == ["tsc:cancelall", "tsc:r"]

    await handle_task_callback(hub, 1, "tsc:cancelall")

    hub.cancel_all.assert_awaited_once_with(1)


async def test_cleanup_requires_second_confirmation_tap() -> None:
    hub = MagicMock()
    hub.registry.cleanup_finished.return_value = 3
    hub.registry.list_all.return_value = []

    resp = await handle_task_callback(hub, 1, "tsc:confirm:cleanup")

    hub.registry.cleanup_finished.assert_not_called()
    assert "Delete finished task entries" in resp.text
    assert _callbacks(resp) == ["tsc:cleanup", "tsc:r"]

    await handle_task_callback(hub, 1, "tsc:cleanup")

    hub.registry.cleanup_finished.assert_called_once_with(1)
