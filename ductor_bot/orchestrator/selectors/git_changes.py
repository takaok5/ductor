"""Mobile-friendly git status and diff helpers."""

from __future__ import annotations

import fnmatch
import re
import subprocess
from dataclasses import dataclass, field
from pathlib import Path


@dataclass(frozen=True, slots=True)
class ChangedFile:
    status: str
    path: str


@dataclass(frozen=True, slots=True)
class ChangedFiles:
    is_git_repo: bool
    files: list[ChangedFile] = field(default_factory=list)
    error: str = ""

    @property
    def count(self) -> int:
        return len(self.files)


@dataclass(frozen=True, slots=True)
class DiffSummary:
    text: str
    changed: ChangedFiles


@dataclass(frozen=True, slots=True)
class DiffPage:
    text: str
    page: int = 0
    total_pages: int = 1
    hidden_reason: str = ""


_SENSITIVE_PATTERNS = (
    ".env",
    ".env.*",
    "*secrets.json",
    "*secret*.json",
    "*credentials.json",
    "*credential*.json",
    "*id_rsa*",
    "*id_ed25519*",
    "*.pem",
    "*.key",
)
_SECRET_LINE_RE = re.compile(
    r"(?i)("
    r"authorization\s*:\s*bearer\s+\S+"
    r"|['\"]?(?:api[_-]?key|apikey|token|password|secret|client[_-]?secret|private[_-]?key)['\"]?\s*[:=]\s*['\"]?[^'\"\s,]+"
    r"|private key"
    r")"
)


def get_changed_files(repo_path: str | None) -> ChangedFiles:
    repo = _repo_path(repo_path)
    if repo is None:
        return ChangedFiles(is_git_repo=False, error="No repository selected.")
    if not _is_git_repo(repo):
        return ChangedFiles(is_git_repo=False, error="Current repository is not a git repo.")
    result = _git(repo, "status", "--porcelain")
    if result.returncode != 0:
        return ChangedFiles(is_git_repo=False, error=result.stderr.strip() or "git status failed")
    files: list[ChangedFile] = []
    for raw in result.stdout.splitlines():
        if not raw:
            continue
        status = raw[:2].strip() or raw[:2]
        path = raw[3:].strip()
        if " -> " in path:
            path = path.rsplit(" -> ", 1)[1]
        files.append(ChangedFile(status=status, path=path.strip('"')))
    return ChangedFiles(is_git_repo=True, files=files)


def get_diff_summary(repo_path: str | None, *, max_chars: int = 3200) -> DiffSummary:
    changed = get_changed_files(repo_path)
    if not changed.is_git_repo:
        return DiffSummary(text=changed.error or "Current repository is not a git repo.", changed=changed)
    repo = _repo_path(repo_path)
    if repo is None:
        return DiffSummary(text="No repository selected.", changed=changed)
    result = _git(repo, "diff", "--stat", "HEAD", "--")
    stat = result.stdout.strip() if result.returncode == 0 else ""
    lines = [f"Changed files: {changed.count}"]
    if stat:
        lines += ["", stat]
    if changed.files:
        lines += ["", "Files:"]
        lines.extend(f"{item.status} {item.path}" for item in changed.files)
    else:
        lines.append("No file changes.")
    return DiffSummary(text=_trim("\n".join(lines), max_chars), changed=changed)


def get_file_diff_page(
    repo_path: str | None,
    file_path: str,
    *,
    page: int = 0,
    max_chars: int = 3200,
) -> DiffPage:
    repo = _repo_path(repo_path)
    if repo is None or not _is_git_repo(repo):
        return DiffPage(text="Current repository is not a git repo.")
    if is_sensitive_path(file_path):
        return DiffPage(
            text="Diff hidden: possible secret file. Use the terminal for manual review.",
            hidden_reason="sensitive path",
        )
    result = _git(repo, "diff", "HEAD", "--", file_path)
    if result.returncode != 0:
        return DiffPage(text=result.stderr.strip() or "git diff failed")
    text = redact_sensitive_diff(result.stdout.strip() or "No tracked diff for this file.")
    pages = _paginate(text, max_chars=max_chars)
    safe_page = min(max(page, 0), len(pages) - 1)
    return DiffPage(text=pages[safe_page], page=safe_page, total_pages=len(pages))


def redact_sensitive_diff(text: str) -> str:
    redacted: list[str] = []
    for line in text.splitlines():
        if _SECRET_LINE_RE.search(line):
            prefix = line[:1] if line[:1] in {"+", "-", " "} else ""
            redacted.append(f"{prefix}[REDACTED]")
        else:
            redacted.append(line)
    return "\n".join(redacted)


def is_sensitive_path(path: str) -> bool:
    normalized = path.replace("\\", "/").lower().rsplit("/", 1)[-1]
    full = path.replace("\\", "/").lower()
    return any(fnmatch.fnmatch(normalized, pattern) or fnmatch.fnmatch(full, pattern) for pattern in _SENSITIVE_PATTERNS)


def _repo_path(repo_path: str | None) -> Path | None:
    if not repo_path:
        return None
    path = Path(repo_path)
    return path if path.is_dir() else None


def _is_git_repo(repo: Path) -> bool:
    return _git(repo, "rev-parse", "--is-inside-work-tree").stdout.strip() == "true"


def _git(repo: Path, *args: str) -> subprocess.CompletedProcess[str]:
    try:
        return subprocess.run(
            ["git", *args],
            cwd=repo,
            check=False,
            capture_output=True,
            text=True,
            timeout=10,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        return subprocess.CompletedProcess(["git", *args], 1, "", str(exc))


def _paginate(text: str, *, max_chars: int) -> list[str]:
    if max_chars <= 0:
        return [""]
    pages: list[str] = []
    current: list[str] = []
    current_len = 0
    for line in text.splitlines() or [""]:
        extra = len(line) + 1
        if current and current_len + extra > max_chars:
            pages.append("\n".join(current)[:max_chars])
            current = []
            current_len = 0
        if extra > max_chars:
            pages.append(line[:max_chars])
            continue
        current.append(line)
        current_len += extra
    if current or not pages:
        pages.append("\n".join(current)[:max_chars])
    return pages


def _trim(text: str, max_chars: int) -> str:
    return text if len(text) <= max_chars else text[: max_chars - 20] + "\n... [truncated]"
