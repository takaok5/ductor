"""Foreground execution limiter keyed by canonical scope id."""

from __future__ import annotations

from dataclasses import dataclass, field


@dataclass(frozen=True, slots=True)
class ScopeAcquireResult:
    """Result of trying to reserve foreground capacity for a scope."""

    allowed: bool
    reason: str = ""


@dataclass(slots=True)
class ForegroundScopeLimiter:
    """Limit concurrently active foreground scopes while allowing re-entry."""

    max_parallel_scopes: int
    _active_counts: dict[str, int] = field(default_factory=dict, init=False)

    def __post_init__(self) -> None:
        if self.max_parallel_scopes < 1:
            raise ValueError("max_parallel_scopes must be >= 1")

    @property
    def active_scope_ids(self) -> frozenset[str]:
        """Currently reserved scope ids."""
        return frozenset(self._active_counts)

    def try_acquire(self, scope_id: str) -> ScopeAcquireResult:
        """Reserve capacity for *scope_id* when the global cap allows it."""
        if scope_id in self._active_counts:
            self._active_counts[scope_id] += 1
            return ScopeAcquireResult(allowed=True)
        if len(self._active_counts) >= self.max_parallel_scopes:
            return ScopeAcquireResult(
                allowed=False,
                reason=(
                    f"Maximum of {self.max_parallel_scopes} parallel scopes is active; "
                    "wait for a running scope to finish."
                ),
            )
        self._active_counts[scope_id] = 1
        return ScopeAcquireResult(allowed=True)

    def release(self, scope_id: str) -> None:
        """Release one reservation for *scope_id*."""
        count = self._active_counts.get(scope_id)
        if count is None:
            return
        if count <= 1:
            del self._active_counts[scope_id]
            return
        self._active_counts[scope_id] = count - 1
