"""File replacement that survives a concurrent reader.

On Windows ``os.replace`` fails with ``PermissionError`` while another process holds the destination
open, and ordinary readers do not grant delete sharing. A job heartbeat or exit receipt is written
exactly while the engine polls it, so without a retry the writer dies mid-flight. Every other error is
re-raised unchanged; on POSIX this is a plain ``os.replace``.
"""

from __future__ import annotations

import os
import time

REPLACE_TIMEOUT_SECONDS: float = 5.0
_FIRST_DELAY_SECONDS: float = 0.01
_MAX_DELAY_SECONDS: float = 0.08
_TRANSIENT_WINERRORS: frozenset[int | None] = frozenset({5, 32})  # access denied, sharing violation


def is_transient_replace_error(exc: OSError) -> bool:
    """Return True when ``os.replace`` failed only because the destination is momentarily open elsewhere."""
    return getattr(exc, "winerror", None) in _TRANSIENT_WINERRORS


def replace_file(
    src: str | os.PathLike[str],
    dst: str | os.PathLike[str],
    *,
    timeout: float = REPLACE_TIMEOUT_SECONDS,
) -> None:
    """``os.replace`` with a short retry loop around transient sharing violations."""
    deadline = time.monotonic() + max(0.0, float(timeout))
    delay = _FIRST_DELAY_SECONDS
    while True:
        try:
            os.replace(src, dst)
            return
        except OSError as exc:
            if not is_transient_replace_error(exc) or time.monotonic() >= deadline:
                raise
        time.sleep(delay)
        delay = min(delay * 2, _MAX_DELAY_SECONDS)


__all__ = ["REPLACE_TIMEOUT_SECONDS", "is_transient_replace_error", "replace_file"]
