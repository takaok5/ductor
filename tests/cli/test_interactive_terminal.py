"""Tests for interactive terminal launcher behavior."""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock, patch

from ductor_bot.cli.base import CLIConfig
from ductor_bot.cli.interactive_terminal import (
    _build_provider_command,
    _terminal_key,
    _terminal_launcher_args,
)


async def test_codex_app_server_terminal_uses_remote_endpoint() -> None:
    manager = MagicMock()
    manager.ensure = AsyncMock(return_value=MagicMock(ws_url="ws://127.0.0.1:8123"))

    with (
        patch("ductor_bot.cli.interactive_terminal.which", return_value="codex"),
        patch(
            "ductor_bot.cli.interactive_terminal.get_shared_codex_app_server_manager",
            return_value=manager,
        ),
    ):
        cmd = await _build_provider_command(
            CLIConfig(provider="codex", codex_backend="app-server", model="gpt-5.4"),
            "sess-123",
        )

    assert cmd == [
        "codex",
        "resume",
        "--dangerously-bypass-approvals-and-sandbox",
        "--enable",
        "multi_agent",
        "--remote",
        "ws://127.0.0.1:8123",
        "-m",
        "gpt-5.4",
        "sess-123",
    ]


async def test_codex_terminal_keeps_required_flags_with_custom_params() -> None:
    with patch("ductor_bot.cli.interactive_terminal.which", return_value="codex"):
        cmd = await _build_provider_command(
            CLIConfig(
                provider="codex",
                model="gpt-5.5",
                cli_parameters=["--enable", "multi_agent", "--search"],
            ),
            "sess-456",
        )

    assert cmd.count("--enable") == 1
    assert "multi_agent" in cmd
    assert "--search" in cmd
    assert cmd[-1] == "sess-456"


async def test_codex_terminal_permission_normal_uses_configured_sandbox() -> None:
    with patch("ductor_bot.cli.interactive_terminal.which", return_value="codex"):
        cmd = await _build_provider_command(
            CLIConfig(
                provider="codex",
                model="gpt-5.5",
                permission_mode="normal",
                sandbox_mode="read-only",
            ),
            "sess-789",
        )

    assert "--dangerously-bypass-approvals-and-sandbox" not in cmd
    assert cmd[cmd.index("--sandbox") + 1] == "read-only"
    assert "multi_agent" in cmd


def test_terminal_key_includes_codex_backend() -> None:
    exec_key = _terminal_key(CLIConfig(provider="codex", codex_backend="exec", chat_id=1))
    app_key = _terminal_key(CLIConfig(provider="codex", codex_backend="app-server", chat_id=1))

    assert exec_key != app_key


async def test_terminal_launcher_uses_direct_cmd_even_when_windows_terminal_exists() -> None:
    def fake_which(name: str) -> str | None:
        return {"codex": "codex", "wt": "wt.exe"}.get(name)

    with patch("ductor_bot.cli.interactive_terminal.which", side_effect=fake_which):
        args = await _terminal_launcher_args(
            CLIConfig(provider="codex", model="gpt-5.5", working_dir="C:/repo"),
            "019dc100-fabd-7cf1-bacb-d9ea2d18a943",
            resolved_cwd="C:\\repo",
        )

    assert args[:3] == ["cmd.exe", "/d", "/k"]
    assert "codex resume" in args[3]
    assert "--dangerously-bypass-approvals-and-sandbox" in args[3]
    assert "019dc100-fabd-7cf1-bacb-d9ea2d18a943" in args[3]


async def test_codex_app_server_launcher_uses_direct_cmd_to_avoid_wt_parsing() -> None:
    manager = MagicMock()
    manager.ensure = AsyncMock(return_value=MagicMock(ws_url="ws://127.0.0.1:57039"))

    def fake_which(name: str) -> str | None:
        return {"codex": "C:/Users/FAT-E/AppData/Roaming/npm/codex.CMD", "wt": "wt.exe"}.get(name)

    with (
        patch("ductor_bot.cli.interactive_terminal.which", side_effect=fake_which),
        patch(
            "ductor_bot.cli.interactive_terminal.get_shared_codex_app_server_manager",
            return_value=manager,
        ),
    ):
        args = await _terminal_launcher_args(
            CLIConfig(
                provider="codex",
                codex_backend="app-server",
                model="gpt-5.5",
                working_dir="C:/FORMAZIONE_APP",
            ),
            "019dd0da-29df-7ac0-b1b0-04c3da7025fa",
            resolved_cwd="C:\\FORMAZIONE_APP",
        )

    assert args[:3] == ["cmd.exe", "/d", "/k"]
    assert args[3].startswith("cd /d C:\\FORMAZIONE_APP &&")
    assert "--remote ws://127.0.0.1:57039" in args[3]
    assert "codex.CMD resume" in args[3]


async def test_terminal_launcher_falls_back_to_cmd_without_windows_terminal() -> None:
    def fake_which(name: str) -> str | None:
        return "codex" if name == "codex" else None

    with patch("ductor_bot.cli.interactive_terminal.which", side_effect=fake_which):
        args = await _terminal_launcher_args(
            CLIConfig(provider="codex", model="gpt-5.5", working_dir="C:/repo"),
            "sess-456",
            resolved_cwd="C:\\repo",
        )

    assert args[:3] == ["cmd.exe", "/d", "/k"]
    assert "codex resume" in args[3]
    assert "sess-456" in args[3]
