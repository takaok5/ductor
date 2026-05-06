"""Small context indicators for mobile/status surfaces."""

from __future__ import annotations

import asyncio
import subprocess
from pathlib import Path

from ductor_bot.infra.platform import process_creation_flags

_GIT_TIMEOUT_SECONDS = 2.0


async def get_git_branch(repo_path: str | None) -> str | None:
    """Return current git branch for *repo_path*, or None outside a repo."""
    if not repo_path:
        return None
    return await asyncio.to_thread(_get_git_branch_sync, repo_path)


def _get_git_branch_sync(repo_path: str) -> str | None:
    path = Path(repo_path).expanduser()
    if not path.exists():
        return None
    branch = _run_git(path, "branch", "--show-current")
    if branch:
        return branch
    commit = _run_git(path, "rev-parse", "--short", "HEAD")
    return f"detached:{commit}" if commit else None


def _run_git(path: Path, *args: str) -> str | None:
    try:
        result = subprocess.run(
            ["git", "-C", str(path), *args],
            capture_output=True,
            check=False,
            creationflags=process_creation_flags(),
            text=True,
            timeout=_GIT_TIMEOUT_SECONDS,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    if result.returncode != 0:
        return None
    value = result.stdout.strip()
    return value or None


def compact_indicator(value: str | None, *, limit: int = 18) -> str:
    """Return a compact single-line indicator value."""
    if not value:
        return ""
    compact = " ".join(value.strip().split())
    if len(compact) <= limit:
        return compact
    return compact[: max(0, limit - 1)].rstrip() + "…"


def repo_indicator(repo_name: str | None, branch: str | None, *, limit: int = 28) -> str:
    """Return compact repo@branch display for buttons and mobile tips."""
    repo = compact_indicator(repo_name, limit=14) if repo_name else "repo?"
    if not branch:
        return repo
    value = f"{repo}@{compact_indicator(branch, limit=14)}"
    return compact_indicator(value, limit=limit)


def model_indicator(model: str | None, *, limit: int = 18) -> str:
    """Return compact model display."""
    return compact_indicator(model, limit=limit) or "model?"


def short_id(value: str | None, *, prefix: int = 8) -> str:
    """Return a stable short identifier for session/scope cues."""
    if not value:
        return "none"
    compact = "".join(value.strip().split())
    if len(compact) <= prefix + 3:
        return compact
    return f"{compact[:prefix]}..."
