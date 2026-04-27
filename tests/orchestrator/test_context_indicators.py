"""Tests for compact context indicators used in mobile UI."""

from __future__ import annotations

from pathlib import Path
from unittest.mock import MagicMock, patch


def test_repo_indicator_compacts_branch() -> None:
    from ductor_bot.orchestrator.context_indicators import repo_indicator

    assert repo_indicator("formazione", "feature/mobile-indicators") == "formazione@feature/mobil…"


def test_git_branch_falls_back_to_detached_commit(tmp_path: Path) -> None:
    from ductor_bot.orchestrator.context_indicators import _get_git_branch_sync

    empty = MagicMock(returncode=0, stdout="")
    commit = MagicMock(returncode=0, stdout="abc123\n")

    with patch("ductor_bot.orchestrator.context_indicators.subprocess.run", side_effect=[empty, commit]):
        assert _get_git_branch_sync(str(tmp_path)) == "detached:abc123"
