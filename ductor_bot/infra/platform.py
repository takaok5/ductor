"""Shared platform helpers."""

from __future__ import annotations

import os
import subprocess
import sys


def is_windows() -> bool:
    """Return True when running on Windows."""
    return os.name == "nt"


def process_creation_flags(*, visible_terminal: bool = False) -> int:
    """Return process creation flags for the current platform.

    On Windows, headless mode uses ``CREATE_NO_WINDOW`` while visible mode
    uses ``CREATE_NEW_CONSOLE`` so the subprocess gets its own console window.
    On non-Windows the flags are always ``0``.
    """
    if sys.platform != "win32":
        return 0
    if visible_terminal:
        return getattr(subprocess, "CREATE_NEW_CONSOLE", 0)
    return getattr(subprocess, "CREATE_NO_WINDOW", 0)


CREATION_FLAGS: int = process_creation_flags()
