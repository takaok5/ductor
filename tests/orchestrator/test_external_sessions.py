"""Tests for Codex external session discovery."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path


def _write_session_file(
    root: Path,
    session_id: str,
    *,
    cwd: str = "C:/repo",
    model: str = "gpt-5.5",
) -> None:
    path = root / "sessions" / "2026" / "04" / "25" / f"rollout-{session_id}.jsonl"
    path.parent.mkdir(parents=True)
    lines = [
        {"type": "session_meta", "payload": {"cwd": cwd}},
        {"type": "turn_context", "payload": {"cwd": cwd, "model": model}},
        {
            "type": "event_msg",
            "payload": {"type": "user_message", "message": "Fix Collabora integration"},
        },
        {
            "type": "event_msg",
            "payload": {"type": "agent_message", "message": "I found the WOPI URL issue."},
        },
    ]
    path.write_text("\n".join(json.dumps(line) for line in lines), encoding="utf-8")


def test_running_discovery_keeps_local_and_remote_variants(
    tmp_path: Path,
    monkeypatch,
) -> None:
    from ductor_bot.orchestrator.selectors import external_sessions

    session_id = "019dc100-fabd-7cf1-bacb-d9ea2d18a943"
    _write_session_file(tmp_path, session_id)
    monkeypatch.setenv("CODEX_HOME", str(tmp_path))
    monkeypatch.setattr(external_sessions.sys, "platform", "win32")
    monkeypatch.setattr(
        external_sessions,
        "_windows_process_rows",
        lambda: [
            {
                "ProcessId": 100,
                "Name": "powershell.exe",
                "CommandLine": f"codex resume {session_id} -m gpt-5.5",
            },
            {
                "ProcessId": 101,
                "Name": "cmd.exe",
                "CommandLine": f"codex resume {session_id} -m gpt-5.5",
            },
            {
                "ProcessId": 200,
                "Name": "powershell.exe",
                "CommandLine": f"codex resume '--remote' 'ws://127.0.0.1:1' {session_id} -m gpt-5.5",
            },
            {
                "ProcessId": 201,
                "Name": "cmd.exe",
                "CommandLine": f"codex resume --remote ws://127.0.0.1:1 {session_id} -m gpt-5.5",
            },
        ],
    )

    rows = external_sessions._discover_running_codex_sessions()

    assert [(row.remote, row.pid) for row in rows] == [(False, 100), (True, 200)]
    remote = next(row for row in rows if row.remote)
    assert remote.remote_url == "ws://127.0.0.1:1"


def test_discovery_includes_recent_codex_sessions_without_running_process(
    tmp_path: Path,
    monkeypatch,
) -> None:
    from ductor_bot.orchestrator.selectors import external_sessions

    session_id = "019dc200-fabd-7cf1-bacb-d9ea2d18a944"
    _write_session_file(tmp_path, session_id, cwd="C:/recent", model="gpt-5.5")
    monkeypatch.setenv("CODEX_HOME", str(tmp_path))
    monkeypatch.setattr(external_sessions, "_discover_running_codex_sessions", list)

    rows = asyncio.run(discover_external_sessions(current_repo_path="C:/recent", limit=10))

    assert len(rows) == 1
    assert rows[0].session_id == session_id
    assert rows[0].source == "history"
    assert rows[0].pid is None


def test_read_codex_session_preview_extracts_title_and_last_message(
    tmp_path: Path,
    monkeypatch,
) -> None:
    from ductor_bot.orchestrator.selectors.external_sessions import read_codex_session_preview

    session_id = "019dc200-fabd-7cf1-bacb-d9ea2d18a944"
    _write_session_file(tmp_path, session_id, cwd="C:/recent", model="gpt-5.5")
    monkeypatch.setenv("CODEX_HOME", str(tmp_path))

    preview = read_codex_session_preview(session_id)

    assert preview is not None
    assert preview.title == "Fix Collabora integration"
    assert preview.last_role == "assistant"
    assert preview.last_message == "I found the WOPI URL issue."
    assert preview.cwd == "C:/recent"
    assert preview.model == "gpt-5.5"


async def discover_external_sessions(
    *,
    current_repo_path: str | None,
    limit: int,
):
    from ductor_bot.orchestrator.selectors.external_sessions import discover_external_sessions

    return await discover_external_sessions(current_repo_path=current_repo_path, limit=limit)
