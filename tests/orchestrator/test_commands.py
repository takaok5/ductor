"""Tests for command handlers."""

from __future__ import annotations

import json
from unittest.mock import AsyncMock, MagicMock, patch

from ductor_bot.cli.auth import AuthResult, AuthStatus
from ductor_bot.config import RepoConfig
from ductor_bot.orchestrator.commands import (
    cmd_active,
    cmd_attach,
    cmd_cron,
    cmd_detach,
    cmd_diagnose,
    cmd_lunel,
    cmd_memory,
    cmd_model,
    cmd_repo,
    cmd_response,
    cmd_sessions,
    cmd_status,
    cmd_terminal,
)
from ductor_bot.orchestrator.core import Orchestrator
from ductor_bot.session.key import SessionKey
from ductor_bot.tasks.models import TaskEntry

# -- cmd_model (wizard + direct switch) --

_AUTHED = {
    "claude": AuthResult("claude", AuthStatus.AUTHENTICATED),
    "codex": AuthResult("codex", AuthStatus.AUTHENTICATED),
}


async def test_model_list_returns_keyboard(orch: Orchestrator) -> None:
    with patch(
        "ductor_bot.orchestrator.selectors.model_selector.check_all_auth", return_value=_AUTHED
    ):
        result = await cmd_model(orch, SessionKey(chat_id=1), "/model")
    assert result.buttons is not None
    assert "Model Selector" in result.text


async def test_model_direct_switch(orch: Orchestrator) -> None:
    kill_mock = AsyncMock(return_value=0)
    object.__setattr__(orch._process_registry, "kill_all", kill_mock)
    result = await cmd_model(orch, SessionKey(chat_id=1), "/model sonnet")
    assert "opus" in result.text
    assert "sonnet" in result.text
    assert orch._config.model == "sonnet"
    kill_mock.assert_called_once_with(1)


async def test_model_already_set(orch: Orchestrator) -> None:
    result = await cmd_model(orch, SessionKey(chat_id=1), "/model opus")
    assert "Already running" in result.text


async def test_model_provider_change(orch: Orchestrator) -> None:
    object.__setattr__(orch._process_registry, "kill_all", AsyncMock(return_value=0))
    result = await cmd_model(orch, SessionKey(chat_id=1), "/model o3")
    assert "Provider:" in result.text


async def test_model_switch_persists_to_config(orch: Orchestrator) -> None:
    object.__setattr__(orch._process_registry, "kill_all", AsyncMock(return_value=0))
    await cmd_model(orch, SessionKey(chat_id=1), "/model sonnet")
    saved = json.loads(orch.paths.config_path.read_text(encoding="utf-8"))
    assert saved["model"] == "sonnet"
    assert saved["provider"] == "claude"


async def test_model_provider_change_persists_to_config(orch: Orchestrator) -> None:
    object.__setattr__(orch._process_registry, "kill_all", AsyncMock(return_value=0))
    await cmd_model(orch, SessionKey(chat_id=1), "/model o3")
    saved = json.loads(orch.paths.config_path.read_text(encoding="utf-8"))
    assert saved["model"] == "o3"
    assert saved["provider"] == "codex"


async def test_response_command_opens_profile_selector(orch: Orchestrator) -> None:
    result = await cmd_response(orch, SessionKey(chat_id=1), "/response")

    assert "Response profiles" in result.text
    assert "Current: `Default`" in result.text
    assert result.buttons is not None


async def test_response_command_sets_profile_on_session(orch: Orchestrator) -> None:
    result = await cmd_response(orch, SessionKey(chat_id=1), "/response technical")

    session = await orch._sessions.get_active(SessionKey(chat_id=1))
    assert session is not None
    assert session.response_profile == "technical"
    assert "Technical" in result.text


async def test_model_same_provider_does_not_show_reset(orch: Orchestrator) -> None:
    kill_mock = AsyncMock(return_value=0)
    object.__setattr__(orch._process_registry, "kill_all", kill_mock)
    result = await cmd_model(orch, SessionKey(chat_id=1), "/model sonnet")
    assert "Session reset" not in result.text
    assert "Provider:" not in result.text
    kill_mock.assert_called_once_with(1)


async def test_model_switch_in_topic_kills_only_that_topic(orch: Orchestrator) -> None:
    kill_mock = AsyncMock(return_value=1)
    object.__setattr__(orch._process_registry, "kill_all", kill_mock)

    result = await cmd_model(orch, SessionKey(chat_id=1, topic_id=22), "/model sonnet")

    assert "sonnet" in result.text
    kill_mock.assert_called_once_with(1, topic_id=22)


# -- cmd_status --


async def test_status_no_session(orch: Orchestrator) -> None:
    with patch("ductor_bot.orchestrator.commands.check_all_auth", return_value={}):
        result = await cmd_status(orch, SessionKey(chat_id=1), "/status")
    assert "No active session" in result.text
    assert "opus" in result.text


async def test_status_with_session(orch: Orchestrator) -> None:
    await orch._sessions.resolve_session(SessionKey(chat_id=1))
    with patch("ductor_bot.orchestrator.commands.check_all_auth", return_value={}):
        result = await cmd_status(orch, SessionKey(chat_id=1), "/status")
    assert "Session:" in result.text
    assert "Messages:" in result.text


async def test_status_prefers_session_model_over_config(orch: Orchestrator) -> None:
    await orch._sessions.resolve_session(
        SessionKey(chat_id=1), provider="codex", model="gpt-5.2-codex"
    )
    with patch("ductor_bot.orchestrator.commands.check_all_auth", return_value={}):
        result = await cmd_status(orch, SessionKey(chat_id=1), "/status")
    assert "Model: gpt-5.2-codex (configured: opus)" in result.text


async def test_status_shows_streaming_visibility_flags(orch: Orchestrator) -> None:
    orch._config.streaming.show_reasoning_stream = True
    orch._config.streaming.show_tool_progress = False
    orch._config.streaming.show_thinking_indicator = False

    with patch("ductor_bot.orchestrator.commands.check_all_auth", return_value={}):
        result = await cmd_status(orch, SessionKey(chat_id=1), "/status")

    assert "Reasoning stream: on" in result.text
    assert "Tool progress: off" in result.text
    assert "Thinking indicator: off" in result.text


async def test_repo_lists_configured_repositories(orch: Orchestrator) -> None:
    repo_dir = orch.paths.ductor_home / "workspace" / "formazione"
    repo_dir.mkdir(parents=True)
    orch._config.repos = [RepoConfig(name="formazione", path=str(repo_dir))]

    result = await cmd_repo(orch, SessionKey(chat_id=1), "/repo")

    assert result.buttons is not None
    assert "formazione" in result.text


async def test_repo_switch_persists_on_chat_session(orch: Orchestrator) -> None:
    repo_dir = orch.paths.ductor_home / "workspace" / "formazione"
    repo_dir.mkdir(parents=True)
    orch._config.repos = [RepoConfig(name="formazione", path=str(repo_dir))]

    result = await cmd_repo(orch, SessionKey(chat_id=1), "/repo formazione")

    assert "Repository switched" in result.text
    session = await orch._sessions.get_active(SessionKey(chat_id=1))
    assert session is not None
    assert session.repo_name == "formazione"
    assert session.repo_path == str(repo_dir)


async def test_repo_path_adds_repo_to_config_and_selects_it(orch: Orchestrator) -> None:
    repo_dir = orch.paths.ductor_home / "workspace" / "formedil-presenze"
    repo_dir.mkdir(parents=True)

    result = await cmd_repo(orch, SessionKey(chat_id=1), f"/repo {repo_dir}")

    assert "Repository added and switched" in result.text
    session = await orch._sessions.get_active(SessionKey(chat_id=1))
    assert session is not None
    assert session.repo_path == str(repo_dir)
    assert session.repo_name == "formedil-presenze"
    saved = json.loads(orch.paths.config_path.read_text(encoding="utf-8"))
    assert any(repo["path"] == str(repo_dir) for repo in saved["repos"])


async def test_repo_switch_blocked_when_auto_continue_enabled_keeps_current_repo(
    orch: Orchestrator,
) -> None:
    current_dir = orch.paths.ductor_home / "workspace" / "current"
    next_dir = orch.paths.ductor_home / "workspace" / "next"
    current_dir.mkdir(parents=True)
    next_dir.mkdir(parents=True)
    orch._config.repos = [
        RepoConfig(name="current", path=str(current_dir)),
        RepoConfig(name="next", path=str(next_dir)),
    ]
    key = SessionKey(chat_id=1)
    session = await orch._sessions.set_repo(key, "current", str(current_dir))
    session.auto_continue_enabled = True
    await orch._sessions.update_session(session)

    result = await cmd_repo(orch, key, "/repo next")

    assert "Repository switch blocked" in result.text
    assert "Auto continua" in result.text
    assert "new session/topic" in result.text
    current = await orch._sessions.get_active(key)
    assert current is not None
    assert current.repo_name == "current"
    assert current.repo_path == str(current_dir)


async def test_repo_switch_blocked_when_active_task_matches_scope(orch: Orchestrator) -> None:
    current_dir = orch.paths.ductor_home / "workspace" / "current"
    next_dir = orch.paths.ductor_home / "workspace" / "next"
    current_dir.mkdir(parents=True)
    next_dir.mkdir(parents=True)
    orch._config.repos = [
        RepoConfig(name="current", path=str(current_dir)),
        RepoConfig(name="next", path=str(next_dir)),
    ]
    key = SessionKey(chat_id=1, topic_id=22)
    session = await orch._sessions.set_repo(key, "current", str(current_dir))
    task = TaskEntry(
        task_id="task-1",
        chat_id=1,
        parent_agent="main",
        name="Task",
        prompt_preview="run",
        provider="codex",
        model="gpt-5.5",
        status="running",
        thread_id=22,
        scope_id=session.scope_id,
    )
    hub = MagicMock()
    hub.active_tasks.return_value = [task]
    object.__setattr__(orch, "_task_hub", hub)

    result = await cmd_repo(orch, key, "/repo next")

    assert "Repository switch blocked" in result.text
    assert "background task" in result.text
    current = await orch._sessions.get_active(key)
    assert current is not None
    assert current.repo_name == "current"


async def test_repo_path_blocked_does_not_append_repo_to_config(orch: Orchestrator) -> None:
    current_dir = orch.paths.ductor_home / "workspace" / "current"
    next_dir = orch.paths.ductor_home / "workspace" / "new-repo"
    current_dir.mkdir(parents=True)
    next_dir.mkdir(parents=True)
    orch._config.repos = [RepoConfig(name="current", path=str(current_dir))]
    key = SessionKey(chat_id=1)
    session = await orch._sessions.set_repo(key, "current", str(current_dir))
    session.auto_continue_enabled = True
    await orch._sessions.update_session(session)

    result = await cmd_repo(orch, key, f"/repo {next_dir}")

    assert "Repository switch blocked" in result.text
    assert all(repo.path != str(next_dir) for repo in orch._config.repos)
    saved = json.loads(orch.paths.config_path.read_text(encoding="utf-8"))
    assert all(repo["path"] != str(next_dir) for repo in saved.get("repos", []))


async def test_repo_switch_same_repo_allowed_even_when_guard_conditions_exist(
    orch: Orchestrator,
) -> None:
    repo_dir = orch.paths.ductor_home / "workspace" / "current"
    repo_dir.mkdir(parents=True)
    orch._config.repos = [RepoConfig(name="current", path=str(repo_dir))]
    key = SessionKey(chat_id=1)
    session = await orch._sessions.set_repo(key, "current", str(repo_dir))
    session.auto_continue_enabled = True
    await orch._sessions.update_session(session)

    result = await cmd_repo(orch, key, "/repo current")

    assert "Repository switched" in result.text
    assert "blocked" not in result.text.lower()


async def test_status_shows_selected_repository(orch: Orchestrator) -> None:
    repo_dir = orch.paths.ductor_home / "workspace" / "formazione"
    repo_dir.mkdir(parents=True)
    orch._config.repos = [RepoConfig(name="formazione", path=str(repo_dir))]
    await orch._sessions.set_repo(SessionKey(chat_id=1), "formazione", str(repo_dir))

    with (
        patch("ductor_bot.orchestrator.commands.check_all_auth", return_value={}),
        patch("ductor_bot.orchestrator.commands.get_git_branch", new=AsyncMock(return_value="dev")),
    ):
        result = await cmd_status(orch, SessionKey(chat_id=1), "/status")

    assert "Repository: formazione" in result.text
    assert "Branch: `dev`" in result.text


async def test_status_shows_active_processes(orch: Orchestrator) -> None:
    proc = MagicMock()
    proc.pid = 321
    proc.returncode = None
    orch.process_registry.register(
        chat_id=1,
        process=proc,
        label="main",
        provider="codex",
        model="gpt-5.4",
        cwd="C:/FORMAZIONE_APP",
        resume_session="codex-123",
        visible=False,
    )

    with patch("ductor_bot.orchestrator.commands.check_all_auth", return_value={}):
        result = await cmd_status(orch, SessionKey(chat_id=1), "/status")

    assert "Active processes:" in result.text
    assert "codex/gpt-5.4" in result.text
    assert "pid=321" in result.text


async def test_active_without_runs_shows_clear_instructions(orch: Orchestrator) -> None:
    result = await cmd_active(orch, SessionKey(chat_id=1), "/active")

    assert "No active runs." in result.text
    assert "/new" in result.text
    assert "/session <prompt>" in result.text
    assert "/attach" in result.text


async def test_active_lists_running_processes(orch: Orchestrator) -> None:
    proc = MagicMock()
    proc.pid = 777
    proc.returncode = None
    orch.process_registry.register(
        chat_id=1,
        process=proc,
        label="main",
        provider="codex",
        model="gpt-5.4",
        cwd="C:/FORMAZIONE_APP",
        resume_session="codex-123",
        visible=True,
        persistent=True,
    )

    result = await cmd_active(orch, SessionKey(chat_id=1), "/active")

    assert "Active processes:" in result.text
    assert "codex/gpt-5.4" in result.text
    assert "pid=777" in result.text
    assert "visible/persistent/busy" in result.text


async def test_sessions_lists_active_processes(orch: Orchestrator) -> None:
    proc = MagicMock()
    proc.pid = 654
    proc.returncode = None
    orch.process_registry.register(
        chat_id=1,
        process=proc,
        label="main",
        provider="claude",
        model="opus",
        cwd="C:/repo",
        resume_session="claude-xyz",
        visible=False,
    )

    result = await cmd_sessions(orch, SessionKey(chat_id=1), "/sessions")

    assert "Active processes" in result.text
    assert "claude/opus" in result.text
    assert "pid=654" in result.text


async def test_sessions_empty_shows_create_and_attach_hints(orch: Orchestrator) -> None:
    result = await cmd_sessions(orch, SessionKey(chat_id=1), "/sessions")

    assert "No active sessions." in result.text
    assert "/session <prompt>" in result.text
    assert "/attach" in result.text


async def test_attach_named_session_binds_current_chat(orch: Orchestrator) -> None:
    from ductor_bot.session.named import NamedSession

    orch._named_sessions.add(
        NamedSession(
            name="focusfox",
            chat_id=1,
            provider="codex",
            model="gpt-5.4",
            repo_name="formazione",
            repo_path="C:/FORMAZIONE_APP",
            session_id="codex-12345678",
            prompt_preview="prompt",
            status="idle",
            created_at=0.0,
        )
    )

    ensure_terminal = AsyncMock(return_value=None)
    object.__setattr__(orch, "ensure_session_terminal", ensure_terminal)

    result = await cmd_attach(orch, SessionKey(chat_id=1), "/attach focusfox")

    assert "Attached to named session `focusfox`" in result.text
    ensure_terminal.assert_not_awaited()
    session = await orch._sessions.get_active(SessionKey(chat_id=1))
    assert session is not None
    assert session.attached_label == "ns:focusfox"
    assert session.session_id == "codex-12345678"


async def test_detach_clears_attachment(orch: Orchestrator) -> None:
    await orch._sessions.attach_session(
        SessionKey(chat_id=1),
        provider="codex",
        model="gpt-5.4",
        session_id="codex-123",
        repo_name="formazione",
        repo_path="C:/FORMAZIONE_APP",
        label="ns:focusfox",
        pid=123,
        visible=False,
    )

    result = await cmd_detach(orch, SessionKey(chat_id=1), "/detach")

    assert "Attachment cleared" in result.text
    session = await orch._sessions.get_active(SessionKey(chat_id=1))
    assert session is not None
    assert session.attached_label is None
    assert session.attached_pid is None


async def test_terminal_without_session_shows_interactive_attach_selector(
    orch: Orchestrator,
) -> None:
    with patch(
        "ductor_bot.orchestrator.selectors.attach_selector.discover_external_sessions",
        new=AsyncMock(return_value=[]),
    ):
        result = await cmd_terminal(orch, SessionKey(chat_id=1), "/terminal")

    assert "Attach Center" in result.text
    assert "Choose a session, then press `Open Windows`." in result.text
    assert result.buttons is not None
    assert result.buttons.rows[-1][0].callback_data == "asc:r"


async def test_attach_manual_session_id(orch: Orchestrator) -> None:
    await orch._sessions.set_repo(SessionKey(chat_id=1), "formazione", "C:/FORMAZIONE_APP")
    ensure_terminal = AsyncMock(return_value=None)
    object.__setattr__(orch, "ensure_session_terminal", ensure_terminal)

    result = await cmd_attach(orch, SessionKey(chat_id=1), "/attach codex manual-sid-123")

    assert "Attached to external session `manual-sid-123`" in result.text
    ensure_terminal.assert_not_awaited()
    session = await orch._sessions.get_active(SessionKey(chat_id=1))
    assert session is not None
    assert session.provider == "codex"
    assert session.session_id == "manual-sid-123"
    assert session.attached_label == "manual:codex"


async def test_attach_selector_suggests_open_codex_sessions(orch: Orchestrator) -> None:
    from ductor_bot.orchestrator.selectors.external_sessions import ExternalSessionSuggestion

    suggestion = ExternalSessionSuggestion(
        provider="codex",
        session_id="019dc100-fabd-7cf1-bacb-d9ea2d18a943",
        cwd="C:/FORMAZIONE_APP",
        model="gpt-5.5",
        pid=1234,
    )

    with patch(
        "ductor_bot.orchestrator.selectors.attach_selector.discover_external_sessions",
        new=AsyncMock(return_value=[suggestion]),
    ):
        result = await cmd_attach(orch, SessionKey(chat_id=1), "/attach")

    assert "Local TUI" in result.text
    assert "not synced" in result.text
    assert "019dc100..." in result.text
    assert result.buttons is not None
    assert result.buttons.rows[0][0].text == "Preview Convert"
    assert result.buttons.rows[0][0].callback_data == (
        "asc:previewwin:codex:019dc100-fabd-7cf1-bacb-d9ea2d18a943"
    )
    assert result.buttons.rows[0][1].text == "Attach Local"
    assert result.buttons.rows[0][1].callback_data == (
        "asc:ext:codex:019dc100-fabd-7cf1-bacb-d9ea2d18a943"
    )


async def test_attach_selector_shows_remote_sessions_as_sync_ready(
    orch: Orchestrator,
) -> None:
    from ductor_bot.orchestrator.selectors.external_sessions import ExternalSessionSuggestion

    key = SessionKey(chat_id=1)
    await orch._sessions.set_repo(key, "formazione", "C:/FORMAZIONE_APP")
    suggestion = ExternalSessionSuggestion(
        provider="codex",
        session_id="019dc100-fabd-7cf1-bacb-d9ea2d18a943",
        cwd="C:/FORMAZIONE_APP",
        model="gpt-5.5",
        pid=1234,
        remote=True,
    )

    with (
        patch(
            "ductor_bot.orchestrator.selectors.attach_selector.discover_external_sessions",
            new=AsyncMock(return_value=[suggestion]),
        ),
        patch(
            "ductor_bot.orchestrator.selectors.attach_selector.get_git_branch",
            new=AsyncMock(return_value="feat/mobile"),
        ),
    ):
        result = await cmd_attach(orch, key, "/attach")

    assert "Sync-ready terminals" in result.text
    assert "Branch: `feat/mobile`" in result.text
    assert result.buttons is not None
    assert result.buttons.rows[0][0].text == "Use Sync"
    assert result.buttons.rows[0][0].callback_data == (
        "asc:ext:codex:019dc100-fabd-7cf1-bacb-d9ea2d18a943"
    )
    assert result.buttons.rows[0][1].text == "Preview Reuse"
    assert result.buttons.rows[0][1].callback_data == (
        "asc:previewwin:codex:019dc100-fabd-7cf1-bacb-d9ea2d18a943"
    )


async def test_attach_selector_shows_recent_sessions_as_open_sync(
    orch: Orchestrator,
) -> None:
    from ductor_bot.orchestrator.selectors.external_sessions import ExternalSessionSuggestion

    suggestion = ExternalSessionSuggestion(
        provider="codex",
        session_id="019dc200-fabd-7cf1-bacb-d9ea2d18a944",
        cwd="C:/FORMAZIONE_APP",
        model="gpt-5.5",
        source="history",
    )

    with patch(
        "ductor_bot.orchestrator.selectors.attach_selector.discover_external_sessions",
        new=AsyncMock(return_value=[suggestion]),
    ):
        result = await cmd_attach(orch, SessionKey(chat_id=1), "/attach")

    assert "Recent sessions" in result.text
    assert result.buttons is not None
    assert result.buttons.rows[0][0].text == "Preview Open"
    assert result.buttons.rows[0][0].callback_data == (
        "asc:previewwin:codex:019dc200-fabd-7cf1-bacb-d9ea2d18a944"
    )
    assert result.buttons.rows[0][1].text == "Attach"


async def test_attach_discovered_session_binds_repo_and_pid(orch: Orchestrator) -> None:
    from ductor_bot.orchestrator.selectors.attach_selector import handle_attach_callback
    from ductor_bot.orchestrator.selectors.external_sessions import ExternalSessionSuggestion

    repo_dir = orch.paths.ductor_home / "workspace" / "formazione"
    repo_dir.mkdir(parents=True)
    orch._config.repos = [RepoConfig(name="formazione", path=str(repo_dir))]
    suggestion = ExternalSessionSuggestion(
        provider="codex",
        session_id="019dc100-fabd-7cf1-bacb-d9ea2d18a943",
        cwd=str(repo_dir),
        model="gpt-5.5",
        pid=1234,
    )

    with patch(
        "ductor_bot.orchestrator.selectors.attach_selector.find_external_session",
        new=AsyncMock(return_value=suggestion),
    ):
        await handle_attach_callback(
            orch,
            SessionKey(chat_id=1),
            "asc:ext:codex:019dc100-fabd-7cf1-bacb-d9ea2d18a943",
        )

    session = await orch._sessions.get_active(SessionKey(chat_id=1))
    assert session is not None
    assert session.repo_name == "formazione"
    assert session.session_id == "019dc100-fabd-7cf1-bacb-d9ea2d18a943"
    assert session.attached_pid == 1234
    assert session.attached_visible is True


async def test_attach_remote_discovered_session_adopts_backend(orch: Orchestrator) -> None:
    from ductor_bot.orchestrator.selectors.attach_selector import handle_attach_callback
    from ductor_bot.orchestrator.selectors.external_sessions import ExternalSessionSuggestion

    key = SessionKey(chat_id=1)
    orch._config.execution.codex_backend = "app-server"
    suggestion = ExternalSessionSuggestion(
        provider="codex",
        session_id="019dc100-fabd-7cf1-bacb-d9ea2d18a943",
        cwd="C:/FORMAZIONE_APP",
        model="gpt-5.5",
        pid=1234,
        remote=True,
        remote_url="ws://127.0.0.1:49160",
    )

    with (
        patch(
            "ductor_bot.orchestrator.selectors.attach_selector.find_external_session",
            new=AsyncMock(return_value=suggestion),
        ),
        patch(
            "ductor_bot.orchestrator.selectors.attach_selector.adopt_codex_remote_backend",
            new=AsyncMock(),
        ) as adopt_backend,
    ):
        resp = await handle_attach_callback(
            orch,
            key,
            "asc:ext:codex:019dc100-fabd-7cf1-bacb-d9ea2d18a943",
        )

    adopt_backend.assert_awaited_once_with(suggestion)
    assert "Session attached" in resp.text
    assert "Attach Center" not in resp.text
    assert resp.buttons is None


async def test_convert_preview_shows_session_summary_before_open(
    orch: Orchestrator,
) -> None:
    from ductor_bot.orchestrator.selectors.attach_selector import handle_attach_callback
    from ductor_bot.orchestrator.selectors.external_sessions import (
        CodexSessionPreview,
        ExternalSessionSuggestion,
    )

    suggestion = ExternalSessionSuggestion(
        provider="codex",
        session_id="019dc100-fabd-7cf1-bacb-d9ea2d18a943",
        cwd="C:/FORMAZIONE_APP",
        model="gpt-5.5",
        pid=1234,
        remote=False,
    )
    preview = CodexSessionPreview(
        session_id=suggestion.session_id,
        title="Fix Collabora integration",
        last_role="assistant",
        last_message="I found the WOPI URL issue.",
        cwd="C:/FORMAZIONE_APP",
        model="gpt-5.5",
    )

    with (
        patch(
            "ductor_bot.orchestrator.selectors.attach_selector.find_external_session",
            new=AsyncMock(return_value=suggestion),
        ),
        patch(
            "ductor_bot.orchestrator.selectors.attach_selector.read_codex_session_preview",
            return_value=preview,
        ),
    ):
        resp = await handle_attach_callback(
            orch,
            SessionKey(chat_id=1),
            "asc:previewwin:codex:019dc100-fabd-7cf1-bacb-d9ea2d18a943",
        )

    assert "Confirm Convert" in resp.text
    assert "Fix Collabora integration" in resp.text
    assert "I found the WOPI URL issue." in resp.text
    assert resp.buttons is not None
    assert resp.buttons.rows[0][0].text == "Confirm Convert"
    assert resp.buttons.rows[0][0].callback_data == (
        "asc:confirmwin:codex:019dc100-fabd-7cf1-bacb-d9ea2d18a943"
    )
    assert resp.buttons.rows[0][1].text == "Cancel"


async def test_open_preview_shows_session_summary_before_open(
    orch: Orchestrator,
) -> None:
    from ductor_bot.orchestrator.selectors.attach_selector import handle_attach_callback
    from ductor_bot.orchestrator.selectors.external_sessions import (
        CodexSessionPreview,
        ExternalSessionSuggestion,
    )

    suggestion = ExternalSessionSuggestion(
        provider="codex",
        session_id="019dc200-fabd-7cf1-bacb-d9ea2d18a944",
        cwd="C:/FORMAZIONE_APP",
        model="gpt-5.5",
        source="history",
    )
    preview = CodexSessionPreview(
        session_id=suggestion.session_id,
        title="Faraday Collabora research",
        last_role="user",
        last_message="Continue the investigation.",
        cwd="C:/FORMAZIONE_APP",
        model="gpt-5.5",
    )

    with (
        patch(
            "ductor_bot.orchestrator.selectors.attach_selector.find_external_session",
            new=AsyncMock(return_value=suggestion),
        ),
        patch(
            "ductor_bot.orchestrator.selectors.attach_selector.read_codex_session_preview",
            return_value=preview,
        ),
    ):
        resp = await handle_attach_callback(
            orch,
            SessionKey(chat_id=1),
            "asc:previewwin:codex:019dc200-fabd-7cf1-bacb-d9ea2d18a944",
        )

    assert "Confirm Open" in resp.text
    assert "Faraday Collabora research" in resp.text
    assert "Continue the investigation." in resp.text
    assert resp.buttons is not None
    assert resp.buttons.rows[0][0].text == "Confirm Open"


async def test_remote_preview_uses_reuse_language(orch: Orchestrator) -> None:
    from ductor_bot.orchestrator.selectors.attach_selector import handle_attach_callback
    from ductor_bot.orchestrator.selectors.external_sessions import (
        CodexSessionPreview,
        ExternalSessionSuggestion,
    )

    suggestion = ExternalSessionSuggestion(
        provider="codex",
        session_id="019dc100-fabd-7cf1-bacb-d9ea2d18a943",
        cwd="C:/FORMAZIONE_APP",
        model="gpt-5.5",
        pid=48836,
        remote=True,
        remote_url="ws://127.0.0.1:49160",
    )
    preview = CodexSessionPreview(
        session_id=suggestion.session_id,
        title="Fix Collabora integration",
        last_role="assistant",
        last_message="Remote terminal is already open.",
        cwd="C:/FORMAZIONE_APP",
        model="gpt-5.5",
    )

    with (
        patch(
            "ductor_bot.orchestrator.selectors.attach_selector.find_external_session",
            new=AsyncMock(return_value=suggestion),
        ),
        patch(
            "ductor_bot.orchestrator.selectors.attach_selector.read_codex_session_preview",
            return_value=preview,
        ),
    ):
        resp = await handle_attach_callback(
            orch,
            SessionKey(chat_id=1),
            "asc:previewwin:codex:019dc100-fabd-7cf1-bacb-d9ea2d18a943",
        )

    assert "Confirm Reuse" in resp.text
    assert resp.buttons is not None
    assert resp.buttons.rows[0][0].text == "Confirm Reuse"


async def test_open_external_session_in_windows_starts_remote_terminal(
    orch: Orchestrator,
) -> None:
    from ductor_bot.orchestrator.selectors.attach_selector import handle_attach_callback
    from ductor_bot.orchestrator.selectors.external_sessions import ExternalSessionSuggestion

    key = SessionKey(chat_id=1)
    orch._config.execution.codex_backend = "app-server"
    orch._config.repos = [
        RepoConfig(name="formazione", path="C:/FORMAZIONE_APP"),
    ]
    await orch._sessions.set_repo(key, "formazione", "C:/FORMAZIONE_APP")
    suggestion = ExternalSessionSuggestion(
        provider="codex",
        session_id="019dc100-fabd-7cf1-bacb-d9ea2d18a943",
        cwd="C:/UNREGISTERED_APP",
        model="gpt-5.5",
        pid=1234,
        remote=False,
    )
    ensure_terminal = AsyncMock(return_value=MagicMock(process=MagicMock(pid=999)))
    object.__setattr__(orch, "ensure_session_terminal", ensure_terminal)

    async def _find_external_session(**kwargs: object) -> ExternalSessionSuggestion | None:
        return None if kwargs.get("require_remote") else suggestion

    with patch(
        "ductor_bot.orchestrator.selectors.attach_selector.find_external_session",
        new=AsyncMock(side_effect=_find_external_session),
    ):
        resp = await handle_attach_callback(
            orch,
            key,
            "asc:confirmwin:codex:019dc100-fabd-7cf1-bacb-d9ea2d18a943",
        )

    ensure_terminal.assert_awaited_once()
    assert "Sync Windows terminal ready" in resp.text
    assert "Provider: `codex`" in resp.text
    assert "Session: `019dc100...`" in resp.text
    assert "PID: `999`" in resp.text
    assert "Attach Center" not in resp.text
    assert resp.buttons is None
    session = await orch._sessions.get_active(key)
    assert session is not None
    assert session.attached_label == "terminal:codex"
    assert session.attached_pid == 999
    assert session.repo_name == "UNREGISTERED_APP"
    assert session.repo_path == "C:/UNREGISTERED_APP"


async def test_open_external_session_reuses_remote_backend_and_adopts(
    orch: Orchestrator,
) -> None:
    from ductor_bot.orchestrator.selectors.attach_selector import handle_attach_callback
    from ductor_bot.orchestrator.selectors.external_sessions import ExternalSessionSuggestion

    key = SessionKey(chat_id=1)
    orch._config.execution.codex_backend = "app-server"
    orch._config.repos = [
        RepoConfig(name="formazione", path="C:/FORMAZIONE_APP"),
    ]
    await orch._sessions.set_repo(key, "formazione", "C:/FORMAZIONE_APP")
    suggestion = ExternalSessionSuggestion(
        provider="codex",
        session_id="019dc100-fabd-7cf1-bacb-d9ea2d18a943",
        cwd="C:/UNREGISTERED_APP",
        model="gpt-5.5",
        pid=1234,
        remote=True,
        remote_url="ws://127.0.0.1:49160",
    )
    ensure_terminal = AsyncMock(return_value=MagicMock(process=MagicMock(pid=999)))
    object.__setattr__(orch, "ensure_session_terminal", ensure_terminal)

    with (
        patch(
            "ductor_bot.orchestrator.selectors.attach_selector.find_external_session",
            new=AsyncMock(return_value=suggestion),
        ),
        patch(
            "ductor_bot.orchestrator.selectors.attach_selector.adopt_codex_remote_backend",
            new=AsyncMock(),
        ) as adopt_backend,
    ):
        resp = await handle_attach_callback(
            orch,
            key,
            "asc:confirmwin:codex:019dc100-fabd-7cf1-bacb-d9ea2d18a943",
        )

    ensure_terminal.assert_not_awaited()
    adopt_backend.assert_awaited_once_with(suggestion)
    assert "PID: `1234`" in resp.text
    session = await orch._sessions.get_active(key)
    assert session is not None
    assert session.attached_pid == 1234
    assert session.repo_name == "UNREGISTERED_APP"
    assert session.repo_path == "C:/UNREGISTERED_APP"


async def test_attach_active_process_does_not_open_duplicate_terminal(orch: Orchestrator) -> None:
    from ductor_bot.orchestrator.selectors.attach_selector import attach_active_process

    proc = MagicMock()
    proc.pid = 777
    proc.returncode = None
    orch.process_registry.register(
        chat_id=1,
        process=proc,
        label="terminal:codex",
        provider="codex",
        model="gpt-5.5",
        cwd="C:/FORMAZIONE_APP",
        resume_session="codex-open-session",
        visible=True,
        busy=False,
        persistent=True,
    )
    ensure_terminal = AsyncMock(return_value=None)
    object.__setattr__(orch, "ensure_session_terminal", ensure_terminal)

    await attach_active_process(orch, SessionKey(chat_id=1), 777)

    ensure_terminal.assert_not_awaited()
    session = await orch._sessions.get_active(SessionKey(chat_id=1))
    assert session is not None
    assert session.session_id == "codex-open-session"
    assert session.attached_pid == 777


async def test_terminal_requires_active_session(orch: Orchestrator) -> None:
    with patch(
        "ductor_bot.orchestrator.selectors.attach_selector.discover_external_sessions",
        new=AsyncMock(return_value=[]),
    ):
        result = await cmd_terminal(orch, SessionKey(chat_id=1), "/terminal")

    assert "Attach Center" in result.text
    assert "Choose a session, then press `Open Windows`." in result.text
    assert result.buttons is not None


async def test_terminal_reuses_open_external_codex_session(orch: Orchestrator) -> None:
    from ductor_bot.orchestrator.selectors.external_sessions import ExternalSessionSuggestion

    key = SessionKey(chat_id=1)
    orch._config.repos = [
        RepoConfig(name="formazione", path="C:/FORMAZIONE_APP"),
    ]
    await orch._sessions.attach_session(
        key,
        provider="codex",
        model="gpt-5.5",
        session_id="019dc100-fabd-7cf1-bacb-d9ea2d18a943",
        repo_name="formazione",
        repo_path="C:/FORMAZIONE_APP",
        label="manual:codex",
        pid=None,
        visible=False,
    )
    ensure_terminal = AsyncMock(return_value=MagicMock(process=MagicMock(pid=999)))
    object.__setattr__(orch, "ensure_session_terminal", ensure_terminal)
    suggestion = ExternalSessionSuggestion(
        provider="codex",
        session_id="019dc100-fabd-7cf1-bacb-d9ea2d18a943",
        cwd="C:/UNREGISTERED_APP",
        model="gpt-5.5",
        pid=1234,
    )

    with patch(
        "ductor_bot.orchestrator.commands.find_external_session",
        new=AsyncMock(return_value=suggestion),
    ):
        result = await cmd_terminal(orch, key, "/terminal")

    ensure_terminal.assert_not_awaited()
    assert "Terminal already open" in result.text
    session = await orch._sessions.get_active(key)
    assert session is not None
    assert session.attached_label == "external:codex"
    assert session.attached_pid == 1234
    assert session.repo_name == "UNREGISTERED_APP"
    assert session.repo_path == "C:/UNREGISTERED_APP"


async def test_terminal_app_server_ignores_non_remote_external_session(
    orch: Orchestrator,
) -> None:
    from ductor_bot.orchestrator.selectors.external_sessions import ExternalSessionSuggestion

    key = SessionKey(chat_id=1)
    orch._config.execution.codex_backend = "app-server"
    await orch._sessions.attach_session(
        key,
        provider="codex",
        model="gpt-5.5",
        session_id="019dc100-fabd-7cf1-bacb-d9ea2d18a943",
        repo_name="formazione",
        repo_path="C:/FORMAZIONE_APP",
        label="manual:codex",
        pid=None,
        visible=False,
    )
    ensure_terminal = AsyncMock(return_value=MagicMock(process=MagicMock(pid=999)))
    object.__setattr__(orch, "ensure_session_terminal", ensure_terminal)
    suggestion = ExternalSessionSuggestion(
        provider="codex",
        session_id="019dc100-fabd-7cf1-bacb-d9ea2d18a943",
        cwd="C:/FORMAZIONE_APP",
        model="gpt-5.5",
        pid=1234,
        remote=False,
    )

    with patch(
        "ductor_bot.orchestrator.commands.find_external_session",
        new=AsyncMock(return_value=None if not suggestion.remote else suggestion),
    ):
        result = await cmd_terminal(orch, key, "/terminal")

    ensure_terminal.assert_awaited_once()
    assert "Terminal ready" in result.text


# -- cmd_lunel --


async def test_lunel_link_requires_active_codex_session(orch: Orchestrator) -> None:
    result = await cmd_lunel(orch, SessionKey(chat_id=1), "/lunel")

    assert "Link Lunel" in result.text
    assert "No active Codex session" in result.text


async def test_lunel_link_outputs_lifecycle_command_for_active_codex_session(
    orch: Orchestrator,
) -> None:
    key = SessionKey(chat_id=1)
    orch._config.execution.codex_backend = "app-server"
    await orch._sessions.attach_session(
        key,
        provider="codex",
        model="gpt-5.5",
        session_id="019de43d-8772-7843-b13d-cf469cdf2be0",
        repo_name="formazione",
        repo_path="C:/FORMAZIONE_APP",
        label="manual:codex",
        pid=None,
        visible=False,
    )
    result = await cmd_lunel(orch, key, "/lunel")

    assert "Link Lunel" in result.text
    assert "Doppio controllo sync" in result.text
    assert "lunel_link.ps1" in result.text
    assert "status" in result.text
    assert "reconnect" in result.text
    assert "stop" in result.text
    assert "C:/FORMAZIONE_APP" in result.text
    assert "019de43d-8772-7843-b13d-cf469cdf2be0" in result.text
    assert "-SessionId" in result.text
    assert "Auto continua: spenta." in result.text
    assert "codex resume" not in result.text
    assert "--remote" not in result.text


# -- cmd_memory --


async def test_memory_shows_content(orch: Orchestrator) -> None:
    orch.paths.mainmemory_path.write_text("# My Memories\n- Learned X")
    result = await cmd_memory(orch, SessionKey(chat_id=0), "/memory")
    assert "My Memories" in result.text


async def test_memory_empty(orch: Orchestrator) -> None:
    orch.paths.mainmemory_path.write_text("")
    result = await cmd_memory(orch, SessionKey(chat_id=0), "/memory")
    assert "empty" in result.text.lower()


# -- cmd_cron --


async def test_cron_no_jobs(orch: Orchestrator) -> None:
    result = await cmd_cron(orch, SessionKey(chat_id=0), "/cron")
    assert "No cron jobs" in result.text


async def test_cron_lists_jobs(orch: Orchestrator) -> None:
    from ductor_bot.cron.manager import CronJob

    orch._cron_manager.add_job(
        CronJob(
            id="test-job",
            title="Test Job",
            description="A test job",
            schedule="0 9 * * *",
            agent_instruction="do stuff",
            task_folder="test-task",
        ),
    )
    result = await cmd_cron(orch, SessionKey(chat_id=0), "/cron")
    assert result.buttons is not None
    assert "0 9 * * *" in result.text
    assert "Test Job" in result.text
    assert "active" in result.text


# -- cmd_diagnose --


async def test_diagnose_no_logs(orch: Orchestrator) -> None:
    result = await cmd_diagnose(orch, SessionKey(chat_id=0), "/diagnose")
    assert "Diagnostics" in result.text
    assert "No log file" in result.text


async def test_diagnose_with_logs(orch: Orchestrator) -> None:
    log_path = orch.paths.logs_dir / "agent.log"
    log_path.write_text("2024-01-01 INFO Started\n2024-01-01 ERROR Something broke\n")
    result = await cmd_diagnose(orch, SessionKey(chat_id=0), "/diagnose")
    assert "Something broke" in result.text


async def test_diagnose_shows_cache_status(orch: Orchestrator) -> None:
    """Should display Codex cache status in /diagnose output."""
    from datetime import UTC, datetime
    from unittest.mock import MagicMock

    from ductor_bot.cli.codex_cache import CodexModelCache
    from ductor_bot.cli.codex_discovery import CodexModelInfo

    # Create mock cache with test data
    mock_cache = CodexModelCache(
        last_updated=datetime.now(UTC).isoformat(),
        models=[
            CodexModelInfo(
                id="gpt-4o",
                display_name="GPT-4o",
                description="Test model",
                supported_efforts=("low", "medium", "high"),
                default_effort="medium",
                is_default=True,
            ),
        ],
    )

    # Mock the cache observer
    mock_observer = MagicMock()
    mock_observer.get_cache = MagicMock(return_value=mock_cache)
    orch._observers.codex_cache_obs = mock_observer

    result = await cmd_diagnose(orch, SessionKey(chat_id=0), "/diagnose")

    # Verify cache info is in output
    assert "Codex Model Cache" in result.text
    assert "Models cached: 1" in result.text
    assert "Default model: gpt-4o" in result.text


async def test_diagnose_shows_effective_runtime_target(orch: Orchestrator) -> None:
    orch._providers._available_providers = frozenset({"codex"})

    result = await cmd_diagnose(orch, SessionKey(chat_id=0), "/diagnose")

    assert "Configured: claude / opus" in result.text
    assert "Effective runtime: claude / opus" in result.text


# -- cmd_model (unknown model) --


async def test_model_unknown_name(orch: Orchestrator) -> None:
    """Unknown model names are treated as codex models and the switch succeeds."""
    object.__setattr__(orch._process_registry, "kill_all", AsyncMock(return_value=0))
    result = await cmd_model(orch, SessionKey(chat_id=1), "/model totally_fake_model")
    assert "Model switched" in result.text
    assert "totally_fake_model" in result.text
    assert orch._config.model == "totally_fake_model"
    assert orch._config.provider == "codex"
