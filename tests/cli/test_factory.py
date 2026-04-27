"""Tests for CLI factory backend selection."""

from __future__ import annotations

from unittest.mock import patch

from ductor_bot.cli.base import CLIConfig
from ductor_bot.cli.factory import create_cli


def test_factory_uses_codex_exec_backend_by_default() -> None:
    with patch("ductor_bot.cli.codex_provider.which", return_value="/usr/bin/codex"):
        cli = create_cli(CLIConfig(provider="codex", codex_backend="exec"))
    assert cli.__class__.__name__ == "CodexCLI"


def test_factory_uses_codex_app_server_backend_when_configured() -> None:
    cli = create_cli(CLIConfig(provider="codex", codex_backend="app-server"))
    assert cli.__class__.__name__ == "CodexAppServerCLI"
