"""Reusable dual-scope test helpers for anti-contamination scenarios."""

from __future__ import annotations

from dataclasses import dataclass

from ductor_bot.session.scope import ScopeKey


@dataclass(frozen=True, slots=True)
class DualScopeFixture:
    """Two independent Telegram/repo/provider scopes for routing tests."""

    scope_a: ScopeKey
    scope_b: ScopeKey

    def assert_binding(
        self,
        scope: ScopeKey,
        *,
        repo_path: str,
        provider_session_id: str,
    ) -> None:
        """Assert that a routed payload still belongs to *scope*."""
        if scope.repo_path != repo_path:
            raise AssertionError(
                f"repo_path mismatch: expected {scope.repo_path!r}, got {repo_path!r}"
            )
        if scope.provider_session_id != provider_session_id:
            raise AssertionError(
                "provider_session_id mismatch: "
                f"expected {scope.provider_session_id!r}, got {provider_session_id!r}"
            )


def build_dual_scope_fixture() -> DualScopeFixture:
    """Build two deterministic Telegram scopes with separate repos and sessions."""
    return DualScopeFixture(
        scope_a=ScopeKey(
            transport="tg",
            chat_id=10,
            topic_id=101,
            repo_path="C:/repo-a",
            provider_session_id="thread-a",
        ),
        scope_b=ScopeKey(
            transport="tg",
            chat_id=20,
            topic_id=202,
            repo_path="C:/repo-b",
            provider_session_id="thread-b",
        ),
    )
