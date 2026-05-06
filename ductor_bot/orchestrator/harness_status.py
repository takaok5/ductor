"""Parse project harness status lines from provider responses."""

from __future__ import annotations

import re
from dataclasses import dataclass

_STATUS_RE = re.compile(
    r"^STATO:\s*(?P<code>[^\u2012\u2013\u2014\u2212-]+?)\s*"
    r"(?:[\u2012\u2013\u2014\u2212-]\s*(?P<detail>.*))?$"
)


@dataclass(frozen=True, slots=True)
class HarnessStatus:
    """Final ``STATO:`` line emitted by an operational project harness."""

    code: str
    detail: str
    line: str


def extract_harness_status(text: str) -> HarnessStatus | None:
    """Return the final harness status if the provider response ends with ``STATO:``."""
    for raw_line in reversed(text.splitlines()):
        line = raw_line.strip()
        if not line:
            continue
        match = _STATUS_RE.match(line)
        if match is None:
            return None
        return HarnessStatus(
            code=re.sub(r"\s+", " ", match.group("code").strip().upper()),
            detail=(match.group("detail") or "").strip(),
            line=line,
        )
    return None
