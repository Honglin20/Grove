"""The foreground session that drives a project's run, and the progress it makes.

Two small files under ``.grove/``, each with a single writer so they never race:

- ``driver_session.json`` is written by the host ``PreToolUse`` hook whenever a *main* session (one without
  an ``agent_id``) calls a driving Grove tool (``grove_start`` / ``grove_next`` / ``grove_wait``). The last
  such session is the driver; the ``Stop`` hook keeps only that session from going idle, so other sessions
  opened in the same project are never held hostage by a run they do not drive.
- ``driver_progress.json`` is written by the engine (MCP server or CLI) on every driving call. Its ``seq``
  proves the driver really reached Grove since the last ``Stop`` block (the no-progress breaker), and its
  ``yielded`` flag lets the driver hand the turn back to the user on purpose (``grove_control(action="yield")``)
  until its next driving call.
"""

from __future__ import annotations

import contextlib
import json
import time
from pathlib import Path
from typing import Any, Final

from grove.runtime.store import write_json_atomic

DRIVER_SESSION_FILE: Final[str] = ".grove/driver_session.json"
DRIVER_PROGRESS_FILE: Final[str] = ".grove/driver_progress.json"
DRIVING_TOOL_NAMES: Final[frozenset[str]] = frozenset({"grove_start", "grove_next", "grove_wait"})


def _read(path: Path) -> dict[str, Any]:
    try:
        loaded = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return loaded if isinstance(loaded, dict) else {}


def read_driver_session(project_dir: Path) -> dict[str, Any]:
    """``{"session_id", "run_id", "at"}`` of the session driving the project's run, or ``{}``."""
    return _read(Path(project_dir) / DRIVER_SESSION_FILE)


def record_driver_session(project_dir: Path, session_id: str, *, run_id: str | None = None) -> None:
    """Remember ``session_id`` as the driver; a no-op when it already is (keeps the hook write-free)."""
    sid = str(session_id or "").strip()
    if not sid:
        return
    path = Path(project_dir) / DRIVER_SESSION_FILE
    prev = _read(path)
    rid = str(run_id or "").strip() or str(prev.get("run_id") or "")
    if prev.get("session_id") == sid and str(prev.get("run_id") or "") == rid:
        return
    with contextlib.suppress(OSError):
        write_json_atomic(path, {"session_id": sid, "run_id": rid, "at": time.time()})


def read_driver_progress(project_dir: Path) -> dict[str, Any]:
    """``{"run_id", "seq", "at", "yielded"}`` as the engine last wrote it, or ``{}``."""
    return _read(Path(project_dir) / DRIVER_PROGRESS_FILE)


def _write_progress(project_dir: Path, run_id: str, *, yielded: bool) -> None:
    path = Path(project_dir) / DRIVER_PROGRESS_FILE
    prev = _read(path)
    seq = int(prev.get("seq") or 0) if isinstance(prev.get("seq"), int) else 0
    with contextlib.suppress(OSError):
        write_json_atomic(
            path,
            {"run_id": str(run_id), "seq": seq + 1, "at": time.time(), "yielded": bool(yielded)},
        )


def bump_driver_progress(project_dir: Path, run_id: str) -> None:
    """A driving call reached the engine: count it and end any earlier yield."""
    _write_progress(project_dir, run_id, yielded=False)


def mark_driver_yielded(project_dir: Path, run_id: str) -> None:
    """The driver hands the turn back to the user until its next driving call."""
    _write_progress(project_dir, run_id, yielded=True)


def clear_driver_state(project_dir: Path) -> None:
    """Remove driver session and progress files when a run finishes or a new run starts."""
    for rel in (DRIVER_SESSION_FILE, DRIVER_PROGRESS_FILE):
        with contextlib.suppress(OSError):
            (Path(project_dir) / rel).unlink(missing_ok=True)


__all__ = [
    "DRIVER_PROGRESS_FILE",
    "DRIVER_SESSION_FILE",
    "DRIVING_TOOL_NAMES",
    "bump_driver_progress",
    "clear_driver_state",
    "mark_driver_yielded",
    "read_driver_progress",
    "read_driver_session",
    "record_driver_session",
]
