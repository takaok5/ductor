"""Tests for the Ductor-to-Lunel realtime stream mirror."""

from __future__ import annotations

import json
from pathlib import Path

from ductor_bot.messenger.telegram.stream_mirror import (
    MIRROR_INDEX_FILENAME,
    StreamMirror,
    create_stream_mirror,
    resolve_codex_session_id,
)
from ductor_bot.session.key import SessionKey
from ductor_bot.session.manager import SessionData
from ductor_bot.session.scope import ScopeKey


def _read_json(path: Path) -> dict[str, object]:
    return json.loads(path.read_text(encoding="utf-8"))


def _scope(topic_id: int, repo_path: str, session_id: str) -> ScopeKey:
    return ScopeKey(
        transport="tg",
        chat_id=10,
        topic_id=topic_id,
        repo_path=repo_path,
        provider_session_id=session_id,
    )


def test_stream_mirror_accumulates_text_and_finishes(tmp_path: Path) -> None:
    mirror_path = tmp_path / "stream_mirror.json"
    mirror = StreamMirror(
        mirror_path,
        key=SessionKey(chat_id=10, topic_id=22),
        input_message_id=99,
        prompt="hello world",
        provider="codex",
        model="gpt-5.5",
        session_id="thread-1",
        run_id="run-1",
    )

    mirror.begin()
    mirror.append_text("Hello")
    mirror.append_text(" world")
    mirror.mark_tool("Read")
    mirror.complete("ignored fallback")

    data = _read_json(mirror_path)
    assert data["version"] == 1
    assert data["status"] == "completed"
    assert data["chat_id"] == 10
    assert data["topic_id"] == 22
    assert data["session_id"] == "thread-1"
    assert data["message_id"] == "ductor:10:22:99:run-1"
    assert data["text"] == "Hello world"
    assert data["last_tool"] == "Read"
    assert data["tools"] == [
        {
            "id": "tool-1",
            "name": "Read",
            "state": "completed",
        }
    ]
    assert data["sequence"] == 5


def test_stream_mirror_uses_final_text_when_no_delta_arrived(tmp_path: Path) -> None:
    mirror_path = tmp_path / "stream_mirror.json"
    mirror = StreamMirror(
        mirror_path,
        key=SessionKey(chat_id=10),
        input_message_id=99,
        prompt="hello world",
        provider="codex",
        model="gpt-5.5",
        session_id="thread-1",
        run_id="run-2",
    )

    mirror.begin()
    mirror.complete("final answer")

    data = _read_json(mirror_path)
    assert data["status"] == "completed"
    assert data["text"] == "final answer"
    assert data["message_id"] == "ductor:10:0:99:run-2"
    assert data["sequence"] == 2


def test_stream_mirror_structures_shell_tool_detail(tmp_path: Path) -> None:
    mirror_path = tmp_path / "stream_mirror.json"
    mirror = StreamMirror(
        mirror_path,
        key=SessionKey(chat_id=10),
        input_message_id=99,
        prompt="hello world",
        provider="codex",
        model="gpt-5.5",
        session_id="thread-1",
        run_id="run-3",
    )

    mirror.begin()
    mirror.mark_tool("Shell: git status --short")
    mirror.complete()

    data = _read_json(mirror_path)
    assert data["last_tool"] == "Shell: git status --short"
    assert data["tools"] == [
        {
            "id": "tool-1",
            "name": "Shell",
            "state": "completed",
            "kind": "shell",
            "command": "git status --short",
            "detail": "git status --short",
        }
    ]


def test_stream_mirror_keeps_distinct_shell_commands(tmp_path: Path) -> None:
    mirror_path = tmp_path / "stream_mirror.json"
    mirror = StreamMirror(
        mirror_path,
        key=SessionKey(chat_id=10),
        input_message_id=99,
        prompt="hello world",
        provider="codex",
        model="gpt-5.5",
        session_id="thread-1",
        run_id="run-4",
    )

    mirror.begin()
    mirror.mark_tool("Shell: git status --short")
    mirror.mark_tool("Shell: git diff --check")

    data = _read_json(mirror_path)
    tools = data["tools"]
    assert isinstance(tools, list)
    assert [tool["command"] for tool in tools if isinstance(tool, dict)] == [
        "git status --short",
        "git diff --check",
    ]


def test_stream_mirror_structures_worker_tool_detail(tmp_path: Path) -> None:
    mirror_path = tmp_path / "stream_mirror.json"
    mirror = StreamMirror(
        mirror_path,
        key=SessionKey(chat_id=10),
        input_message_id=99,
        prompt="hello world",
        provider="codex",
        model="gpt-5.5",
        session_id="thread-1",
        run_id="run-5",
    )

    mirror.begin()
    mirror.mark_tool("Worker: code-reviewer")

    data = _read_json(mirror_path)
    assert data["tools"] == [
        {
            "id": "tool-1",
            "name": "Worker",
            "state": "running",
            "kind": "worker",
            "agent": "code-reviewer",
            "detail": "code-reviewer",
        }
    ]


def test_stream_mirror_writes_distinct_scoped_files_and_index(tmp_path: Path) -> None:
    legacy_path = tmp_path / "stream_mirror.json"
    index_path = tmp_path / MIRROR_INDEX_FILENAME
    scope_a = _scope(11, "C:/repo-a", "thread-a")
    scope_b = _scope(22, "C:/repo-b", "thread-b")
    mirror_a = StreamMirror(
        tmp_path / "stream_mirrors" / f"{scope_a.slug}.json",
        key=scope_a.session_key,
        input_message_id=101,
        prompt="prompt A",
        provider="codex",
        model="gpt-5.5",
        session_id="thread-a",
        run_id="run-a",
        scope=scope_a,
        legacy_path=legacy_path,
        index_path=index_path,
    )
    mirror_b = StreamMirror(
        tmp_path / "stream_mirrors" / f"{scope_b.slug}.json",
        key=scope_b.session_key,
        input_message_id=202,
        prompt="prompt B",
        provider="codex",
        model="gpt-5.5",
        session_id="thread-b",
        run_id="run-b",
        scope=scope_b,
        legacy_path=legacy_path,
        index_path=index_path,
    )

    mirror_a.begin()
    mirror_a.mark_tool("Shell: git status --short")
    mirror_a.append_text("A")
    mirror_b.begin()
    mirror_b.mark_tool("Worker: code-reviewer")
    mirror_b.append_text("B")

    data_a = _read_json(tmp_path / "stream_mirrors" / f"{scope_a.slug}.json")
    data_b = _read_json(tmp_path / "stream_mirrors" / f"{scope_b.slug}.json")
    assert data_a["message_id"] == "ductor:10:11:101:run-a"
    assert data_b["message_id"] == "ductor:10:22:202:run-b"
    assert data_a["scope_id"] == scope_a.slug
    assert data_b["scope_id"] == scope_b.slug

    index = _read_json(index_path)
    mirrors = index["mirrors"]
    assert isinstance(mirrors, dict)
    assert set(mirrors) == {scope_a.slug, scope_b.slug}
    assert mirrors[scope_a.slug]["repo_path"] == "C:/repo-a"
    assert mirrors[scope_b.slug]["repo_path"] == "C:/repo-b"
    assert str(mirrors[scope_a.slug]["path"]).endswith(f"{scope_a.slug}.json")
    assert str(mirrors[scope_b.slug]["path"]).endswith(f"{scope_b.slug}.json")
    assert mirrors[scope_a.slug]["last_tool"] == "Shell: git status --short"
    assert mirrors[scope_a.slug]["tool_count"] == 1
    assert mirrors[scope_b.slug]["last_tool"] == "Worker: code-reviewer"
    assert mirrors[scope_b.slug]["tool_count"] == 1
    assert index["latest_scope_id"] == scope_b.slug
    assert str(index["latest_path"]).endswith(f"{scope_b.slug}.json")


def test_stream_mirror_preserves_legacy_latest_file_for_scoped_write(tmp_path: Path) -> None:
    legacy_path = tmp_path / "stream_mirror.json"
    scope = _scope(11, "C:/repo-a", "thread-a")
    mirror = StreamMirror(
        tmp_path / "stream_mirrors" / f"{scope.slug}.json",
        key=scope.session_key,
        input_message_id=101,
        prompt="prompt A",
        provider="codex",
        model="gpt-5.5",
        session_id="thread-a",
        run_id="run-a",
        scope=scope,
        legacy_path=legacy_path,
        index_path=tmp_path / MIRROR_INDEX_FILENAME,
    )

    mirror.begin()
    mirror.complete("final")

    legacy = _read_json(legacy_path)
    scoped = _read_json(tmp_path / "stream_mirrors" / f"{scope.slug}.json")
    assert legacy["message_id"] == scoped["message_id"]
    assert legacy["text"] == "final"
    assert legacy["scope_id"] == scope.slug


def test_create_stream_mirror_uses_scoped_file_and_legacy_latest(tmp_path: Path) -> None:
    key = SessionKey(chat_id=10, topic_id=22)
    session = SessionData(
        10,
        topic_id=22,
        provider="codex",
        model="gpt-5.5",
        repo_path="C:/repo-a",
        provider_sessions={"codex": {"session_id": "thread-a"}},
    )

    class Config:
        provider = "codex"
        model = "gpt-5.5"

    class Paths:
        ductor_home = tmp_path

    class Sessions:
        def peek_active(self, lookup: SessionKey) -> SessionData | None:
            return session if lookup == key else None

    class OrchestratorStub:
        config = Config()
        paths = Paths()
        _sessions = Sessions()

    mirror = create_stream_mirror(
        OrchestratorStub(),
        key,
        input_message_id=303,
        prompt="hello",
    )

    assert mirror is not None
    mirror.begin()
    index = _read_json(tmp_path / MIRROR_INDEX_FILENAME)
    mirrors = index["mirrors"]
    assert isinstance(mirrors, dict)
    entry = next(iter(mirrors.values()))
    assert entry["repo_path"] == "C:/repo-a"
    assert entry["session_id"] == "thread-a"
    assert entry["path"].endswith(".json")
    assert not entry["path"].endswith("stream_mirror.json")
    assert (tmp_path / "stream_mirror.json").exists()


def test_resolve_codex_session_id_prefers_matching_inflight_turn(tmp_path: Path) -> None:
    (tmp_path / "inflight_turns.json").write_text(
        json.dumps(
            {
                "turns": {
                    "10": {
                        "chat_id": 10,
                        "provider": "codex",
                        "model": "gpt-5.5",
                        "session_id": "thread-inflight",
                        "prompt_preview": "hello",
                        "started_at": "2026-05-03T00:00:00+00:00",
                        "is_recovery": False,
                        "path": "normal",
                    }
                }
            }
        ),
        encoding="utf-8",
    )
    (tmp_path / "sessions.json").write_text(
        json.dumps(
            {
                "tg:10": {
                    "transport": "tg",
                    "chat_id": 10,
                    "topic_id": None,
                    "provider_sessions": {"codex": {"session_id": "thread-session"}},
                }
            }
        ),
        encoding="utf-8",
    )

    assert resolve_codex_session_id(tmp_path, SessionKey(chat_id=10)) == "thread-inflight"


def test_resolve_codex_session_id_prefers_matching_topic_inflight_turn(tmp_path: Path) -> None:
    (tmp_path / "inflight_turns.json").write_text(
        json.dumps(
            {
                "turns": {
                    "scope-a": {
                        "chat_id": 10,
                        "topic_id": 11,
                        "provider": "codex",
                        "model": "gpt-5.5",
                        "session_id": "thread-a",
                        "prompt_preview": "hello A",
                        "started_at": "2026-05-03T00:00:00+00:00",
                        "is_recovery": False,
                        "path": "normal",
                        "scope_id": "scope-a",
                    },
                    "scope-b": {
                        "chat_id": 10,
                        "topic_id": 22,
                        "provider": "codex",
                        "model": "gpt-5.5",
                        "session_id": "thread-b",
                        "prompt_preview": "hello B",
                        "started_at": "2026-05-03T00:00:00+00:00",
                        "is_recovery": False,
                        "path": "normal",
                        "scope_id": "scope-b",
                    },
                }
            }
        ),
        encoding="utf-8",
    )

    assert resolve_codex_session_id(tmp_path, SessionKey(chat_id=10, topic_id=22)) == "thread-b"


def test_resolve_codex_session_id_does_not_fallback_across_topics(tmp_path: Path) -> None:
    (tmp_path / "inflight_turns.json").write_text(
        json.dumps(
            {
                "turns": {
                    "scope-a": {
                        "chat_id": 10,
                        "topic_id": 11,
                        "provider": "codex",
                        "model": "gpt-5.5",
                        "session_id": "thread-a",
                        "prompt_preview": "hello A",
                        "started_at": "2026-05-03T00:00:00+00:00",
                        "is_recovery": False,
                        "path": "normal",
                        "scope_id": "scope-a",
                    }
                }
            }
        ),
        encoding="utf-8",
    )
    (tmp_path / "sessions.json").write_text(
        json.dumps(
            {
                "tg:10:11": {
                    "transport": "tg",
                    "chat_id": 10,
                    "topic_id": 11,
                    "provider_sessions": {"codex": {"session_id": "thread-session-a"}},
                }
            }
        ),
        encoding="utf-8",
    )

    assert resolve_codex_session_id(tmp_path, SessionKey(chat_id=10, topic_id=22)) == ""


def test_resolve_codex_session_id_falls_back_to_matching_session(tmp_path: Path) -> None:
    (tmp_path / "sessions.json").write_text(
        json.dumps(
            {
                "tg:10:22": {
                    "transport": "tg",
                    "chat_id": 10,
                    "topic_id": 22,
                    "provider_sessions": {"codex": {"session_id": "thread-session"}},
                }
            }
        ),
        encoding="utf-8",
    )

    assert resolve_codex_session_id(tmp_path, SessionKey(chat_id=10, topic_id=22)) == "thread-session"
