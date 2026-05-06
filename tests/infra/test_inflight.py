"""Tests for inflight turn tracking."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path

from ductor_bot.infra.inflight import InflightTracker, InflightTurn
from ductor_bot.session.scope import ScopeKey


def _make_turn(
    chat_id: int = 100,
    *,
    provider: str = "claude",
    model: str = "opus",
    session_id: str = "sess-1",
    prompt_preview: str = "hello world",
    started_at: str | None = None,
    is_recovery: bool = False,
    path: str = "normal",
    topic_id: int | None = None,
    scope_id: str = "",
    transport: str = "tg",
    provider_session_id: str = "",
    repo_path: str = "",
    repo_id: str = "",
) -> InflightTurn:
    return InflightTurn(
        transport=transport,
        chat_id=chat_id,
        topic_id=topic_id,
        provider=provider,
        model=model,
        session_id=session_id,
        provider_session_id=provider_session_id,
        repo_path=repo_path,
        repo_id=repo_id,
        scope_id=scope_id,
        prompt_preview=prompt_preview,
        started_at=started_at or datetime.now(UTC).isoformat(),
        is_recovery=is_recovery,
        path=path,
    )


def _make_scope(
    *,
    topic_id: int,
    provider_session_id: str,
    repo_path: str,
) -> ScopeKey:
    return ScopeKey(
        transport="tg",
        chat_id=100,
        topic_id=topic_id,
        provider_session_id=provider_session_id,
        repo_path=repo_path,
    )


def _make_scoped_turn(scope: ScopeKey, *, prompt_preview: str) -> InflightTurn:
    return _make_turn(
        chat_id=scope.chat_id,
        topic_id=scope.topic_id,
        session_id=scope.provider_session_id,
        provider_session_id=scope.provider_session_id,
        repo_path=scope.repo_path,
        repo_id=scope.repo_id,
        scope_id=scope.slug,
        prompt_preview=prompt_preview,
        transport=scope.transport,
    )


class TestInflightTrackerLifecycle:
    def test_begin_creates_file(self, tmp_path: Path) -> None:
        tracker = InflightTracker(tmp_path / "inflight.json")
        tracker.begin(_make_turn(chat_id=100))
        assert (tmp_path / "inflight.json").exists()

    def test_complete_removes_entry(self, tmp_path: Path) -> None:
        tracker = InflightTracker(tmp_path / "inflight.json")
        tracker.begin(_make_turn(chat_id=100))
        tracker.complete(100)
        result = tracker.load_interrupted(max_age_seconds=9999)
        assert result == []

    def test_begin_complete_roundtrip(self, tmp_path: Path) -> None:
        tracker = InflightTracker(tmp_path / "inflight.json")
        turn = _make_turn(chat_id=100, prompt_preview="test prompt")
        tracker.begin(turn)
        interrupted = tracker.load_interrupted(max_age_seconds=9999)
        assert len(interrupted) == 1
        assert interrupted[0].chat_id == 100
        assert interrupted[0].prompt_preview == "test prompt"


class TestMultipleChatIds:
    def test_independent_tracking(self, tmp_path: Path) -> None:
        tracker = InflightTracker(tmp_path / "inflight.json")
        tracker.begin(_make_turn(chat_id=100))
        tracker.begin(_make_turn(chat_id=200))
        interrupted = tracker.load_interrupted(max_age_seconds=9999)
        assert len(interrupted) == 2
        chat_ids = {t.chat_id for t in interrupted}
        assert chat_ids == {100, 200}

    def test_complete_one_keeps_other(self, tmp_path: Path) -> None:
        tracker = InflightTracker(tmp_path / "inflight.json")
        tracker.begin(_make_turn(chat_id=100))
        tracker.begin(_make_turn(chat_id=200))
        tracker.complete(100)
        interrupted = tracker.load_interrupted(max_age_seconds=9999)
        assert len(interrupted) == 1
        assert interrupted[0].chat_id == 200


class TestScopedInflightTurns:
    def test_two_scopes_in_same_chat_are_tracked_independently(self, tmp_path: Path) -> None:
        path = tmp_path / "inflight.json"
        tracker = InflightTracker(path)
        scope_a = _make_scope(
            topic_id=10,
            provider_session_id="thread-a",
            repo_path="C:/repo-a",
        )
        scope_b = _make_scope(
            topic_id=20,
            provider_session_id="thread-b",
            repo_path="C:/repo-b",
        )

        tracker.begin(_make_scoped_turn(scope_a, prompt_preview="run A"))
        tracker.begin(_make_scoped_turn(scope_b, prompt_preview="run B"))

        persisted = json.loads(path.read_text(encoding="utf-8"))
        assert set(persisted["turns"]) == {scope_a.slug, scope_b.slug}
        interrupted = tracker.load_interrupted(max_age_seconds=9999)
        assert {turn.scope_id for turn in interrupted} == {scope_a.slug, scope_b.slug}
        assert {turn.topic_id for turn in interrupted} == {10, 20}
        assert {turn.repo_path for turn in interrupted} == {"C:/repo-a", "C:/repo-b"}

    def test_completing_one_scope_keeps_other_same_chat(self, tmp_path: Path) -> None:
        tracker = InflightTracker(tmp_path / "inflight.json")
        scope_a = _make_scope(
            topic_id=10,
            provider_session_id="thread-a",
            repo_path="C:/repo-a",
        )
        scope_b = _make_scope(
            topic_id=20,
            provider_session_id="thread-b",
            repo_path="C:/repo-b",
        )
        tracker.begin(_make_scoped_turn(scope_a, prompt_preview="run A"))
        tracker.begin(_make_scoped_turn(scope_b, prompt_preview="run B"))

        tracker.complete_scope(scope_a.slug)

        interrupted = tracker.load_interrupted(max_age_seconds=9999)
        assert len(interrupted) == 1
        assert interrupted[0].scope_id == scope_b.slug
        assert interrupted[0].prompt_preview == "run B"

    def test_has_scope_true_for_exact_scope(self, tmp_path: Path) -> None:
        tracker = InflightTracker(tmp_path / "inflight.json")
        scope = _make_scope(
            topic_id=10,
            provider_session_id="thread-a",
            repo_path="C:/repo-a",
        )
        tracker.begin(_make_scoped_turn(scope, prompt_preview="run A"))

        assert tracker.has_scope(scope.slug) is True

    def test_has_scope_false_after_complete_scope(self, tmp_path: Path) -> None:
        tracker = InflightTracker(tmp_path / "inflight.json")
        scope = _make_scope(
            topic_id=10,
            provider_session_id="thread-a",
            repo_path="C:/repo-a",
        )
        tracker.begin(_make_scoped_turn(scope, prompt_preview="run A"))

        tracker.complete_scope(scope.slug)

        assert tracker.has_scope(scope.slug) is False

    def test_legacy_chat_only_entry_loads_as_legacy_unknown_scope(self, tmp_path: Path) -> None:
        path = tmp_path / "inflight.json"
        path.write_text(
            json.dumps(
                {
                    "turns": {
                        "100": {
                            "chat_id": 100,
                            "provider": "codex",
                            "model": "gpt-5.5",
                            "session_id": "thread-legacy",
                            "prompt_preview": "legacy",
                            "started_at": datetime.now(UTC).isoformat(),
                            "is_recovery": False,
                            "path": "normal",
                        }
                    }
                }
            ),
            encoding="utf-8",
        )
        tracker = InflightTracker(path)

        interrupted = tracker.load_interrupted(max_age_seconds=9999)

        assert len(interrupted) == 1
        turn = interrupted[0]
        assert turn.chat_id == 100
        assert turn.topic_id is None
        assert turn.scope_id == ""
        assert turn.repo_path == ""
        assert turn.provider_session_id == ""
        assert turn.legacy_scope is True


class TestSafetyFilters:
    def test_is_recovery_skipped(self, tmp_path: Path) -> None:
        tracker = InflightTracker(tmp_path / "inflight.json")
        tracker.begin(_make_turn(chat_id=100, is_recovery=True))
        interrupted = tracker.load_interrupted(max_age_seconds=9999)
        assert interrupted == []

    def test_old_entries_skipped(self, tmp_path: Path) -> None:
        old_time = (datetime.now(UTC) - timedelta(hours=3)).isoformat()
        tracker = InflightTracker(tmp_path / "inflight.json")
        tracker.begin(_make_turn(chat_id=100, started_at=old_time))
        interrupted = tracker.load_interrupted(max_age_seconds=3600)
        assert interrupted == []

    def test_recent_entry_kept(self, tmp_path: Path) -> None:
        tracker = InflightTracker(tmp_path / "inflight.json")
        tracker.begin(_make_turn(chat_id=100))
        interrupted = tracker.load_interrupted(max_age_seconds=3600)
        assert len(interrupted) == 1


class TestEdgeCases:
    def test_no_file_returns_empty(self, tmp_path: Path) -> None:
        tracker = InflightTracker(tmp_path / "inflight.json")
        assert tracker.load_interrupted(max_age_seconds=9999) == []

    def test_corrupt_file_returns_empty(self, tmp_path: Path) -> None:
        path = tmp_path / "inflight.json"
        path.write_text("not json {{{")
        tracker = InflightTracker(path)
        assert tracker.load_interrupted(max_age_seconds=9999) == []

    def test_clear_removes_file(self, tmp_path: Path) -> None:
        tracker = InflightTracker(tmp_path / "inflight.json")
        tracker.begin(_make_turn(chat_id=100))
        tracker.clear()
        assert not (tmp_path / "inflight.json").exists()

    def test_clear_nonexistent_no_error(self, tmp_path: Path) -> None:
        tracker = InflightTracker(tmp_path / "inflight.json")
        tracker.clear()  # Should not raise

    def test_complete_nonexistent_chat_no_error(self, tmp_path: Path) -> None:
        tracker = InflightTracker(tmp_path / "inflight.json")
        tracker.complete(999)  # Should not raise

    def test_begin_overwrites_same_chat_id(self, tmp_path: Path) -> None:
        tracker = InflightTracker(tmp_path / "inflight.json")
        tracker.begin(_make_turn(chat_id=100, prompt_preview="first"))
        tracker.begin(_make_turn(chat_id=100, prompt_preview="second"))
        interrupted = tracker.load_interrupted(max_age_seconds=9999)
        assert len(interrupted) == 1
        assert interrupted[0].prompt_preview == "second"
