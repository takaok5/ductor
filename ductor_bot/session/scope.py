"""Canonical execution scope for multi-session/multi-repo routing."""

from __future__ import annotations

import re
from dataclasses import dataclass
from hashlib import sha256
from pathlib import PureWindowsPath
from typing import Any

from ductor_bot.session.key import SessionKey

_SAFE_SLUG_RE = re.compile(r"[^A-Za-z0-9_-]+")


def _clean_optional_str(value: object) -> str:
    return value if isinstance(value, str) else ""


def _clean_topic_id(value: object) -> int | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, str) and value.strip():
        try:
            return int(value)
        except ValueError:
            return None
    return None


def _clean_int(value: object) -> int:
    if isinstance(value, bool):
        return 0
    if isinstance(value, int):
        return value
    if isinstance(value, str) and value.strip():
        try:
            return int(value)
        except ValueError:
            return 0
    return 0


def _normalise_repo_path(repo_path: str) -> str:
    stripped = repo_path.strip()
    if not stripped:
        return ""
    return PureWindowsPath(stripped).as_posix().rstrip("/")


def _slug_part(value: str, *, fallback: str) -> str:
    cleaned = _SAFE_SLUG_RE.sub("-", value.strip()).strip("-")
    return cleaned or fallback


@dataclass(frozen=True, slots=True)
class ScopeKey:
    """Execution scope spanning transport, chat/topic, provider session, and repo.

    ``SessionKey`` remains the transport/chat/topic compatibility layer. This
    richer key is the explicit routing identity used by new multi-session
    paths where repo and provider session matter.
    """

    transport: str = "tg"
    chat_id: int = 0
    topic_id: int | None = None
    provider_session_id: str = ""
    repo_path: str = ""
    repo_id: str = ""

    @classmethod
    def from_session_key(
        cls,
        key: SessionKey,
        *,
        provider_session_id: str = "",
        repo_path: str | None = None,
        repo_id: str = "",
    ) -> ScopeKey:
        return cls(
            transport=key.transport,
            chat_id=key.chat_id,
            topic_id=key.topic_id,
            provider_session_id=provider_session_id,
            repo_path=_normalise_repo_path(repo_path or ""),
            repo_id=repo_id,
        )

    @classmethod
    def from_dict(cls, data: dict[str, object]) -> ScopeKey:
        return cls(
            transport=_clean_optional_str(data.get("transport")) or "tg",
            chat_id=_clean_int(data.get("chat_id")),
            topic_id=_clean_topic_id(data.get("topic_id")),
            provider_session_id=_clean_optional_str(data.get("provider_session_id")),
            repo_path=_normalise_repo_path(_clean_optional_str(data.get("repo_path"))),
            repo_id=_clean_optional_str(data.get("repo_id")),
        )

    @property
    def session_key(self) -> SessionKey:
        return SessionKey(
            transport=self.transport,
            chat_id=self.chat_id,
            topic_id=self.topic_id,
        )

    @property
    def repo_identity(self) -> str:
        return self.repo_id or _normalise_repo_path(self.repo_path)

    @property
    def lock_key(self) -> tuple[str, int, int | None, str, str]:
        return (
            self.transport,
            self.chat_id,
            self.topic_id,
            self.repo_identity,
            self.provider_session_id,
        )

    @property
    def storage_key(self) -> str:
        return self.slug

    @property
    def slug(self) -> str:
        topic = "root" if self.topic_id is None else str(self.topic_id)
        repo = self.repo_identity
        digest_source = "|".join(
            [
                self.transport,
                str(self.chat_id),
                topic,
                repo,
                self.provider_session_id,
            ]
        )
        digest = sha256(digest_source.encode("utf-8")).hexdigest()[:12]
        repo_label = _slug_part(repo.rsplit("/", 1)[-1], fallback="no-repo")
        session_label = _slug_part(self.provider_session_id[:16], fallback="no-session")
        return f"{self.transport}-{self.chat_id}-{topic}-{repo_label}-{session_label}-{digest}"

    def to_dict(self) -> dict[str, object]:
        return {
            "transport": self.transport,
            "chat_id": self.chat_id,
            "topic_id": self.topic_id,
            "provider_session_id": self.provider_session_id,
            "repo_path": self.repo_path,
            "repo_id": self.repo_id,
        }

    @classmethod
    def from_session_data(cls, session: Any) -> ScopeKey:
        return cls(
            transport=_clean_optional_str(getattr(session, "transport", "tg")) or "tg",
            chat_id=_clean_int(getattr(session, "chat_id", 0)),
            topic_id=_clean_topic_id(getattr(session, "topic_id", None)),
            provider_session_id=_clean_optional_str(getattr(session, "session_id", "")),
            repo_path=_normalise_repo_path(_clean_optional_str(getattr(session, "repo_path", ""))),
            repo_id=_clean_optional_str(getattr(session, "repo_id", "")),
        )
