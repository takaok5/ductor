"""Tests for foreground scope concurrency limiting."""

from __future__ import annotations

from ductor_bot.infra.scope_limiter import ForegroundScopeLimiter


def test_scope_limiter_allows_two_scopes_by_default() -> None:
    limiter = ForegroundScopeLimiter(max_parallel_scopes=2)

    first = limiter.try_acquire("scope-a")
    second = limiter.try_acquire("scope-b")

    assert first.allowed is True
    assert second.allowed is True
    assert limiter.active_scope_ids == frozenset({"scope-a", "scope-b"})


def test_scope_limiter_rejects_third_distinct_scope() -> None:
    limiter = ForegroundScopeLimiter(max_parallel_scopes=2)
    limiter.try_acquire("scope-a")
    limiter.try_acquire("scope-b")

    third = limiter.try_acquire("scope-c")

    assert third.allowed is False
    assert "2" in third.reason
    assert "parallel scopes" in third.reason


def test_scope_limiter_reentrant_for_existing_scope() -> None:
    limiter = ForegroundScopeLimiter(max_parallel_scopes=1)

    first = limiter.try_acquire("scope-a")
    second = limiter.try_acquire("scope-a")


    assert first.allowed is True
    assert second.allowed is True
    assert limiter.active_scope_ids == frozenset({"scope-a"})


def test_scope_limiter_release_removes_scope() -> None:
    limiter = ForegroundScopeLimiter(max_parallel_scopes=1)
    limiter.try_acquire("scope-a")

    limiter.release("scope-a")

    assert limiter.active_scope_ids == frozenset()
    assert limiter.try_acquire("scope-b").allowed is True
