"""Tests for canonical execution scope keys."""

from __future__ import annotations

from ductor_bot.session.key import SessionKey
from ductor_bot.session.scope import ScopeKey


def test_scope_key_distinguishes_same_topic_different_repos() -> None:
    base = SessionKey(chat_id=10, topic_id=22)

    repo_a = ScopeKey.from_session_key(
        base,
        provider_session_id="codex-a",
        repo_path="C:/work/repo-a",
    )
    repo_b = ScopeKey.from_session_key(
        base,
        provider_session_id="codex-b",
        repo_path="C:/work/repo-b",
    )

    assert repo_a.session_key == base
    assert repo_b.session_key == base
    assert repo_a.storage_key != repo_b.storage_key
    assert repo_a.lock_key != repo_b.lock_key
    assert repo_a.slug != repo_b.slug


def test_scope_key_serializes_to_json_safe_dict() -> None:
    scope = ScopeKey(
        transport="tg",
        chat_id=10,
        topic_id=22,
        provider_session_id="codex/session:1",
        repo_path="C:/work/repo-a",
    )

    payload = scope.to_dict()
    restored = ScopeKey.from_dict(payload)

    assert restored == scope
    assert payload == {
        "transport": "tg",
        "chat_id": 10,
        "topic_id": 22,
        "provider_session_id": "codex/session:1",
        "repo_path": "C:/work/repo-a",
        "repo_id": "",
    }
    assert all(ch.isalnum() or ch in "-_" for ch in scope.slug)


def test_scope_key_legacy_session_has_stable_empty_repo_session_components() -> None:
    key = SessionKey.parse("tg:10:22")
    scope = ScopeKey.from_session_key(key)

    assert scope.session_key == key
    assert scope.repo_identity == ""
    assert scope.provider_session_id == ""
    assert scope.lock_key == ("tg", 10, 22, "", "")
