"""Tests for startup lifecycle detection and auto-recovery in _on_startup."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock

from ductor_bot.infra.startup_state import StartupInfo, StartupKind
from ductor_bot.text.response_format import (
    recovery_notification_text,
    startup_notification_text,
)


class TestStartupNotification:
    def test_first_start_produces_message(self) -> None:
        text = startup_notification_text(StartupKind.FIRST_START.value)
        assert text
        assert "First start" in text

    def test_reboot_produces_message(self) -> None:
        text = startup_notification_text(StartupKind.SYSTEM_REBOOT.value)
        assert text
        assert "reboot" in text.lower()

    def test_restart_is_silent(self) -> None:
        text = startup_notification_text(StartupKind.SERVICE_RESTART.value)
        assert text == ""


class TestRecoveryNotification:
    def test_foreground_recovery(self) -> None:
        text = recovery_notification_text("foreground", "fix the auth bug")
        assert "Interrupted" in text
        assert "fix the auth bug" in text

    def test_named_session_recovery(self) -> None:
        text = recovery_notification_text("named_session", "deploy", "redowl")
        assert "redowl" in text
        assert "deploy" in text


class TestStartupInfo:
    def test_round_trip(self) -> None:
        info = StartupInfo(
            kind=StartupKind.FIRST_START,
            boot_id="abc-123",
            started_at="2026-03-02T12:00:00+00:00",
        )
        assert info.kind == StartupKind.FIRST_START
        assert info.boot_id == "abc-123"


async def test_startup_adopts_latest_codex_remote_backend(monkeypatch) -> None:
    from ductor_bot.config import AgentConfig
    from ductor_bot.messenger.telegram.startup import _adopt_startup_codex_remote_backend
    from ductor_bot.orchestrator.selectors import external_sessions
    from ductor_bot.orchestrator.selectors.external_sessions import ExternalSessionSuggestion

    config = AgentConfig()
    config.execution.codex_backend = "app-server"
    latest = SimpleNamespace(
        provider="codex",
        session_id="019dc100-fabd-7cf1-bacb-d9ea2d18a943",
        repo_path="C:/FORMAZIONE_APP",
        last_active="2026-04-25T20:14:16+00:00",
    )
    older = SimpleNamespace(
        provider="codex",
        session_id="019dc000-fabd-7cf1-bacb-d9ea2d18a943",
        repo_path="C:/OLD",
        last_active="2026-04-25T10:00:00+00:00",
    )
    suggestion = ExternalSessionSuggestion(
        provider="codex",
        session_id=latest.session_id,
        pid=48836,
        remote=True,
        remote_url="ws://127.0.0.1:49160",
    )
    find_session = AsyncMock(return_value=suggestion)
    adopt_backend = AsyncMock()
    monkeypatch.setattr(external_sessions, "find_external_session", find_session)
    monkeypatch.setattr(external_sessions, "adopt_codex_remote_backend", adopt_backend)

    adopted = await _adopt_startup_codex_remote_backend(config, [older, latest])

    assert adopted is True
    find_session.assert_awaited_once_with(
        provider="codex",
        session_id=latest.session_id,
        current_repo_path="C:/FORMAZIONE_APP",
        require_remote=True,
    )
    adopt_backend.assert_awaited_once_with(suggestion)
