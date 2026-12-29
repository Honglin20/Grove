"""Which process advances a run, said by the engine itself (``docs/status/2026-12-23-node-page-work-order.md``, WP8).

A run that says ``running`` while nothing pushes it looks alive on a page for ever: the engine that drove it
may be gone (its session was closed, the process was killed) and nothing in the run's database says so. So
every entry that drives a run states its process in ``<run directory>/engine.json``, and states it only when
the file does not already name it::

    {"pid": 4242, "create_time": 13379821200.0, "since": 1734691200.0}

The page reads the file and asks whether that process is still there (the creation time tells a process
number that was given to another process from the same process). A run without the file is one from before
this was written, or one that nobody drove yet: the page cannot tell, and says so (``alive`` is ``None``)
instead of guessing.

Reading a run does not drive it. ``grove_status`` and ``grove_note`` go through ``advance`` like the rest,
but a person's ``grove status`` in a terminal is a process that is gone a second later: they do not state
themselves, only ``grove_start``, ``grove_next``, ``grove_wait``, ``grove_complete`` and the job watch do.
"""

from __future__ import annotations

import contextlib
import json
import os
import time
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from grove.runtime.jobs import _is_alive_cross_platform, _read_create_time_cross_platform
from grove.runtime.store import write_json_atomic

ENGINE_FILE: str = "engine.json"


def read_engine_mark(run_dir: Path | str) -> dict[str, Any] | None:
    """What was stated about the process advancing the run, or ``None`` (no file, or one that cannot be read)."""
    try:
        mark = json.loads(Path(run_dir, ENGINE_FILE).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(mark, dict) or not isinstance(mark.get("pid"), int) or mark["pid"] <= 0:
        return None
    return mark


def this_process() -> tuple[int, float | None]:
    """This process: its number and when it was created."""
    pid = os.getpid()
    return pid, _read_create_time_cross_platform(pid)


def note_engine(run_dir: Path | str) -> None:
    """State that this process is the one advancing the run, unless the file already says so.

    Callers hold the run's lock. Nothing is written when the file names this process (with its creation
    time), so a driver that goes on calling costs one small read per call. Where there is no run (no
    ``grove.db``) nothing is made, and a file that cannot be written is not an error: the run goes on, and
    its page says it cannot tell.
    """
    run_dir = Path(run_dir)
    if not (run_dir / "grove.db").is_file():
        return
    pid, created = this_process()
    stated = read_engine_mark(run_dir)
    if stated is not None and stated.get("pid") == pid and stated.get("create_time") == created:
        return
    with contextlib.suppress(OSError):
        write_json_atomic(run_dir / ENGINE_FILE, {"pid": pid, "create_time": created, "since": time.time()})


def restore_engine_mark(run_dir: Path | str, mark: Mapping[str, Any]) -> None:
    """Restore an earlier driving process mark when that process is still alive."""
    run_dir = Path(run_dir)
    raw_pid = mark.get("pid")
    if not isinstance(raw_pid, int) or raw_pid <= 0 or not (run_dir / "grove.db").is_file():
        return
    created = mark.get("create_time")
    expected = float(created) if isinstance(created, (int, float)) else None
    if not _is_alive_cross_platform(raw_pid, expected):
        return
    with contextlib.suppress(OSError):
        write_json_atomic(run_dir / ENGINE_FILE, dict(mark))


def engine_of(run_dir: Path | str) -> dict[str, Any]:
    """``{"alive": …, "pid": …, "since": …}`` of the process that last stated itself as advancing the run.

    ``alive`` is ``None`` when nothing was stated. It is ``False`` when the process is gone, and also when a
    process with that number is there but was created at another time (the number was given to a new process).
    """
    stated = read_engine_mark(run_dir)
    if stated is None:
        return {"alive": None, "pid": None, "since": None}
    pid = int(stated["pid"])
    created = stated.get("create_time")
    alive = _is_alive_cross_platform(pid, float(created) if isinstance(created, (int, float)) else None)
    return {"alive": bool(alive), "pid": pid, "since": stated.get("since")}
