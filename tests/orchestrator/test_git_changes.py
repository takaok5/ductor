"""Tests for mobile-friendly git status and diff helpers."""

from __future__ import annotations

import subprocess
from pathlib import Path


def _git(repo: Path, *args: str) -> None:
    subprocess.run(["git", *args], cwd=repo, check=True, capture_output=True, text=True)


def _init_repo(repo: Path) -> None:
    _git(repo, "init")
    (repo / "app.py").write_text("print('old')\n", encoding="utf-8")
    _git(repo, "add", "app.py")
    _git(repo, "-c", "user.email=test@example.com", "-c", "user.name=Test", "commit", "-m", "init")


def test_changed_files_groups_modified_and_untracked(tmp_path: Path) -> None:
    from ductor_bot.orchestrator.selectors.git_changes import get_changed_files

    _init_repo(tmp_path)
    (tmp_path / "app.py").write_text("print('new')\n", encoding="utf-8")
    (tmp_path / "notes.md").write_text("hello\n", encoding="utf-8")

    changes = get_changed_files(str(tmp_path))

    assert changes.is_git_repo is True
    assert changes.count == 2
    assert [(item.status, item.path) for item in changes.files] == [("M", "app.py"), ("??", "notes.md")]


def test_diff_summary_and_file_pages_are_mobile_sized(tmp_path: Path) -> None:
    from ductor_bot.orchestrator.selectors.git_changes import get_diff_summary, get_file_diff_page

    _init_repo(tmp_path)
    (tmp_path / "app.py").write_text("\n".join(f"print({i})" for i in range(80)), encoding="utf-8")

    summary = get_diff_summary(str(tmp_path), max_chars=1200)
    page = get_file_diff_page(str(tmp_path), "app.py", page=0, max_chars=700)

    assert "app.py" in summary.text
    assert page.total_pages > 1
    assert len(page.text) <= 700
    assert "diff --git" in page.text


def test_secret_paths_and_secret_lines_are_redacted(tmp_path: Path) -> None:
    from ductor_bot.orchestrator.selectors.git_changes import (
        get_file_diff_page,
        redact_sensitive_diff,
    )

    _init_repo(tmp_path)
    (tmp_path / ".env").write_text("API_KEY=secret\n", encoding="utf-8")

    hidden = get_file_diff_page(str(tmp_path), ".env", page=0)
    redacted = redact_sensitive_diff(
        "+Authorization: Bearer abc\n"
        '+"api_key": "sk-json"\n'
        "+apiKey: yaml-secret\n"
        '+client_secret = "quoted"\n'
        "+safe = true"
    )

    assert hidden.hidden_reason == "sensitive path"
    assert "hidden" in hidden.text.lower()
    assert "[REDACTED]" in redacted
    assert "Bearer abc" not in redacted
    assert "sk-json" not in redacted
    assert "yaml-secret" not in redacted
    assert "quoted" not in redacted
    assert "+safe = true" in redacted


def test_non_git_repo_returns_clear_state(tmp_path: Path) -> None:
    from ductor_bot.orchestrator.selectors.git_changes import get_changed_files

    changes = get_changed_files(str(tmp_path))

    assert changes.is_git_repo is False
    assert changes.count == 0
