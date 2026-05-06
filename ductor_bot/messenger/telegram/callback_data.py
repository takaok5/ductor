"""Safe Telegram callback_data encoding with in-memory indirection."""

from __future__ import annotations

import secrets
import time
from collections import OrderedDict
from dataclasses import dataclass

MAX_CALLBACK_DATA_BYTES = 64
INDIRECT_CALLBACK_PREFIX = "cbx:"

_TOKEN_BYTES = 12
_MAX_CACHE_ENTRIES = 512
_TTL_SECONDS = 12 * 60 * 60


@dataclass(frozen=True, slots=True)
class _CallbackEntry:
    payload: str
    expires_at: float


_CACHE: OrderedDict[str, _CallbackEntry] = OrderedDict()


def encode_callback_data(payload: str) -> str:
    """Return Telegram-safe callback data, preserving long payloads via a token."""
    if _fits(payload):
        return payload

    _prune_expired()
    token = _new_token()
    _CACHE[token] = _CallbackEntry(payload=payload, expires_at=time.monotonic() + _TTL_SECONDS)
    while len(_CACHE) > _MAX_CACHE_ENTRIES:
        _CACHE.popitem(last=False)
    return f"{INDIRECT_CALLBACK_PREFIX}{token}"


def resolve_callback_data(data: str) -> str | None:
    """Resolve indirection tokens; return None for unknown or expired tokens."""
    if not data.startswith(INDIRECT_CALLBACK_PREFIX):
        return data

    token = data[len(INDIRECT_CALLBACK_PREFIX) :]
    entry = _CACHE.get(token)
    if entry is None:
        return None
    if entry.expires_at < time.monotonic():
        _CACHE.pop(token, None)
        return None
    _CACHE.move_to_end(token)
    return entry.payload


def clear_callback_data_cache() -> None:
    """Clear cached callback payloads for tests and controlled resets."""
    _CACHE.clear()


def _fits(payload: str) -> bool:
    return len(payload.encode("utf-8")) <= MAX_CALLBACK_DATA_BYTES


def _new_token() -> str:
    token = secrets.token_urlsafe(_TOKEN_BYTES)
    while token in _CACHE:
        token = secrets.token_urlsafe(_TOKEN_BYTES)
    return token


def _prune_expired() -> None:
    now = time.monotonic()
    expired = [token for token, entry in _CACHE.items() if entry.expires_at < now]
    for token in expired:
        _CACHE.pop(token, None)
