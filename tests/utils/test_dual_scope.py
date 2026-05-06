"""Tests for reusable dual-scope fixtures."""

from __future__ import annotations

import pytest

from tests.utils.dual_scope import build_dual_scope_fixture


def test_dual_scope_fixture_produces_distinct_scope_identities() -> None:
    fixture = build_dual_scope_fixture()

    assert fixture.scope_a.slug != fixture.scope_b.slug
    assert fixture.scope_a.storage_key != fixture.scope_b.storage_key
    assert fixture.scope_a.lock_key != fixture.scope_b.lock_key
    assert fixture.scope_a.chat_id != fixture.scope_b.chat_id
    assert fixture.scope_a.topic_id != fixture.scope_b.topic_id
    assert fixture.scope_a.repo_path == "C:/repo-a"
    assert fixture.scope_b.repo_path == "C:/repo-b"
    assert fixture.scope_a.provider_session_id == "thread-a"
    assert fixture.scope_b.provider_session_id == "thread-b"


def test_dual_scope_fixture_detects_scope_binding_mismatch() -> None:
    fixture = build_dual_scope_fixture()

    fixture.assert_binding(
        fixture.scope_a,
        repo_path="C:/repo-a",
        provider_session_id="thread-a",
    )
    with pytest.raises(AssertionError, match="repo_path"):
        fixture.assert_binding(
            fixture.scope_a,
            repo_path="C:/repo-b",
            provider_session_id="thread-a",
        )
    with pytest.raises(AssertionError, match="provider_session_id"):
        fixture.assert_binding(
            fixture.scope_b,
            repo_path="C:/repo-b",
            provider_session_id="thread-a",
        )
