"""Small per-chat activity feed for mobile control panels."""

from __future__ import annotations

from collections import defaultdict, deque
from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import UTC, datetime

from ductor_bot.session.key import SessionKey


@dataclass(frozen=True, slots=True)
class ActivityEvent:
    """One compact activity event shown in Telegram mobile panels."""

    timestamp: datetime
    kind: str
    status: str
    title: str
    repo: str = ""
    detail: str = ""


@dataclass(slots=True)
class ActivityLog:
    """Bounded in-memory activity log keyed by chat/topic."""

    limit: int = 50
    _events: dict[tuple[int, int | None], deque[ActivityEvent]] = field(
        default_factory=lambda: defaultdict(deque)
    )

    def record(  # noqa: PLR0913
        self,
        key: SessionKey,
        *,
        kind: str,
        status: str,
        title: str,
        repo: str = "",
        detail: str = "",
    ) -> None:
        bucket = self._events[(key.chat_id, key.topic_id)]
        bucket.appendleft(
            ActivityEvent(
                timestamp=datetime.now(UTC),
                kind=kind,
                status=status,
                title=title.strip()[:120],
                repo=repo.strip()[:80],
                detail=detail.strip()[:160],
            )
        )
        while len(bucket) > self.limit:
            bucket.pop()

    def recent(self, key: SessionKey, *, limit: int | None = None) -> list[ActivityEvent]:
        events = list(self._events.get((key.chat_id, key.topic_id), ()))
        return events[: limit or self.limit]

    def format_recent(self, key: SessionKey, *, limit: int = 5) -> str:
        events = self.recent(key, limit=limit)
        return format_activity_events(events)


def format_activity_events(events: Iterable[ActivityEvent]) -> str:
    lines: list[str] = []
    for event in events:
        repo = f" · {event.repo}" if event.repo else ""
        detail = f" · {event.detail}" if event.detail else ""
        lines.append(
            f"- `{event.timestamp:%H:%M}` {event.kind}/{event.status}: {event.title}{repo}{detail}"
        )
    return "\n".join(lines) if lines else "No recent activity."
