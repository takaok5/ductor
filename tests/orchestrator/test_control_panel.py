"""Tests for the mobile Control Panel selector."""

from __future__ import annotations

import subprocess
from pathlib import Path
from unittest.mock import MagicMock

from ductor_bot.session.key import SessionKey


def _git(repo: Path, *args: str) -> None:
    subprocess.run(["git", *args], cwd=repo, check=True, capture_output=True, text=True)


def _init_dirty_repo(repo: Path) -> None:
    _git(repo, "init")
    (repo / "app.py").write_text("old\n", encoding="utf-8")
    _git(repo, "add", "app.py")
    _git(repo, "-c", "user.email=test@example.com", "-c", "user.name=Test", "commit", "-m", "init")
    (repo / "app.py").write_text("new\n", encoding="utf-8")


async def test_control_panel_prioritizes_repo_when_missing() -> None:
    from ductor_bot.orchestrator.selectors.control_panel import control_panel_start

    orch = MagicMock()
    orch._sessions.get_active.return_value = None
    orch.is_chat_busy.return_value = False
    orch.active_background_tasks.return_value = []
    orch.list_active_processes.return_value = []
    orch.activity_log.format_recent.return_value = "No recent activity."
    orch.config.model = "gpt-5.5"

    resp = await control_panel_start(orch, SessionKey(chat_id=1))

    assert "Control Panel" in resp.text
    assert "Primary: Choose Repo" in resp.text
    assert resp.buttons is not None
    assert resp.buttons.rows[0][0].text == "Choose Repo"


async def test_control_panel_prioritizes_diff_when_repo_dirty(tmp_path: Path) -> None:
    from ductor_bot.orchestrator.selectors.control_panel import control_panel_start

    orch = MagicMock()
    session = MagicMock(
        repo_name="ductor",
        repo_path=str(tmp_path),
        model="gpt-5.5",
        attached_label="external:codex",
        session_id="019dc100-fabd-7cf1-bacb-d9ea2d18a943",
    )
    orch._sessions.get_active.return_value = session
    orch.is_chat_busy.return_value = False
    orch.active_background_tasks.return_value = []
    orch.list_active_processes.return_value = []
    orch.activity_log.format_recent.return_value = "No recent activity."
    orch.config.model = "gpt-5.5"

    _init_dirty_repo(tmp_path)

    resp = await control_panel_start(orch, SessionKey(chat_id=1))

    assert "Control Panel" in resp.text
    assert "Changed:" in resp.text
    assert resp.buttons is not None
    assert any(button.callback_data == "df:summary" for row in resp.buttons.rows for button in row)


async def test_activity_selector_shows_recent_events() -> None:
    from ductor_bot.orchestrator.activity_log import ActivityLog
    from ductor_bot.orchestrator.selectors.activity_selector import activity_selector_start

    orch = MagicMock()
    orch.activity_log = ActivityLog(limit=5)
    key = SessionKey(chat_id=1)
    orch.activity_log.record(key, kind="command", status="completed", title="/control")

    resp = await activity_selector_start(orch, key)

    assert "Activity" in resp.text
    assert "/control" in resp.text
    assert resp.buttons is not None
    assert resp.buttons.rows[0][0].callback_data == "act:refresh"
