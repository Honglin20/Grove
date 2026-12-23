"""How the dashboard reads a run's files: databases opened read-only, JSON objects, whole text files,
and the small value helpers every builder of a page shares."""


from __future__ import annotations

import contextlib
import json
import os
import re
import sqlite3
import tempfile
from collections.abc import Mapping
from pathlib import Path, PurePosixPath
from typing import Any, Final

from grove.runtime import replace_file

# What a terminal is told with escape sequences (colours, cursor moves, a window title) is not text: a log
# that carries such codes, because a tool wrote them for a terminal, is read without them
TERMINAL_CODES_RE: Final[re.Pattern[str]] = re.compile(r"\x1b\[[0-?]*[ -/]*[@-~]|\x1b\][^\x07\x1b\n]*(?:\x07|\x1b\\)")


def open_db_readonly(db_path: Path) -> sqlite3.Connection:
    """Open an existing SQLite database strictly in read-only URI mode (``?mode=ro``)."""
    resolved = Path(db_path).resolve()
    uri = f"{resolved.as_uri()}?mode=ro"
    conn = sqlite3.connect(uri, uri=True, timeout=5.0, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    return conn


def validate_safe_rel_path(raw_path: str) -> str:
    """Validate a relative repository/task file path, rejecting traversal or option injection."""
    if not isinstance(raw_path, str) or not raw_path.strip():
        raise ValueError("File path cannot be empty")
    cleaned = raw_path.strip().replace("\\", "/")
    if cleaned.startswith(("/", "-")) or (len(cleaned) >= 2 and cleaned[1] == ":"):
        raise ValueError(f"Unsafe file path: {raw_path!r}")
    parts = list(PurePosixPath(cleaned).parts)
    if not parts or any(p in ("", ".", "..") or any(ord(c) < 32 for c in p) for p in parts):
        raise ValueError(f"Path traversal forbidden: {raw_path!r}")
    return "/".join(parts)


def safe_json_loads(raw: Any, default: Any) -> Any:
    if not isinstance(raw, str) or not raw.strip():
        return default
    try:
        return json.loads(raw)
    except json.JSONDecodeError:
        return default


def read_first(*paths: Path) -> str:
    """The text of the first of these files that exists; ``""`` where none does."""
    for path in paths:
        if path.is_file():
            return path.read_text(encoding="utf-8", errors="replace")
    return ""


def line_count(text: str) -> int:
    return text.count("\n") + (1 if text else 0)


def seconds_between(start: Any, end: Any) -> float | None:
    """``end - start`` for two numbers the store gave (never below zero); ``None`` where either is missing."""
    if not (isinstance(start, (int, float)) and isinstance(end, (int, float))):
        return None
    return max(0.0, float(end) - float(start))


def file_stamp(path: Path) -> tuple[int, int]:
    """``(mtime_ns, size)`` of a file, or ``(0, 0)`` when it is not there."""
    try:
        stat = path.stat()
    except OSError:
        return (0, 0)
    return (stat.st_mtime_ns, stat.st_size)


def one_line(value: Any) -> str:
    """A string with its line breaks and repeated spaces removed; ``""`` for anything that is not a string."""
    return " ".join(value.split()) if isinstance(value, str) else ""


def clip(text: str, limit: int) -> str:
    """``text`` cut to ``limit`` characters, with an ellipsis where it was cut."""
    return f"{text[: limit - 1]}…" if len(text) > limit else text


def is_number(value: Any) -> bool:
    """A number as the store gives it (``True`` and ``False`` are not scores)."""
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def mapping(value: Any) -> Mapping[str, Any]:
    """``value`` when it maps names to values, else nothing."""
    return value if isinstance(value, Mapping) else {}


def atomic_write_text(target: Path, content: str) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=f".{target.name}-", suffix=".tmp", dir=str(target.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(content)
        replace_file(tmp_name, target)
    finally:
        if os.path.exists(tmp_name):
            with contextlib.suppress(OSError):
                os.unlink(tmp_name)


__all__ = [
    "TERMINAL_CODES_RE",
    "atomic_write_text",
    "clip",
    "file_stamp",
    "is_number",
    "line_count",
    "mapping",
    "one_line",
    "open_db_readonly",
    "read_first",
    "safe_json_loads",
    "seconds_between",
    "validate_safe_rel_path",
]
