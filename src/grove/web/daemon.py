"""The dashboard daemon as other processes see it: whether one already answers for a Grove home, how another
is started, and which run of a project its page opens on.

The daemon is ``python -m grove serve``. It is started detached and without a console of its own: the
interpreter is started the way a venv's launcher would have started it (``grove.runtime._proc``).
"""

from __future__ import annotations

import contextlib
import json
import os
import sqlite3
import subprocess
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

from grove.runtime import interpreter_launch
from grove.web.files import open_db_readonly

# How long the wait for a daemon just started lasts at most. It is an upper bound: the wait ends at the
# first successful probe, and a daemon that exits ends it at once. Under a venv on Windows the daemon is
# two process starts (the launcher's, then the interpreter's), which has taken longer than the 6 s this
# used to be, and ``grove_start`` then came back without a dashboard link.
SERVER_START_TIMEOUT_SECONDS = 30.0


def probe_live_server(grove_home: Path) -> tuple[str, int] | None:
    """``(host, port)`` of the daemon that answers for ``grove_home``; ``None`` where there is none."""
    meta_path = grove_home / "web.json"
    if not meta_path.is_file():
        return None
    try:
        meta = json.loads(meta_path.read_text(encoding="utf-8"))
        host = str(meta["host"])
        port = int(meta["port"])
        if port <= 0:
            return None
        with urllib.request.urlopen(f"http://{host}:{port}/api/health", timeout=0.6) as resp:
            if resp.status != 200:
                return None
            health = json.loads(resp.read().decode("utf-8"))
        if health.get("ok") is True and str(health.get("grove_home")) == str(grove_home.resolve()):
            return (host, port)
    except (OSError, ValueError, KeyError, json.JSONDecodeError, urllib.error.URLError):
        return None
    return None


def latest_run_id_in_project(project_dir: Path) -> str | None:
    """The run of ``project_dir`` that was updated last; ``None`` where the project has none."""
    runs_root = project_dir / ".grove" / "runs"
    if not runs_root.is_dir():
        return None
    best_id: str | None = None
    best_ts = -1.0
    for rdir in sorted(runs_root.iterdir()):
        db_path = rdir / "grove.db"
        if not rdir.is_dir() or not db_path.is_file():
            continue
        try:
            conn = open_db_readonly(db_path)
            try:
                row = conn.execute("SELECT run_id, updated_at FROM runs ORDER BY updated_at DESC LIMIT 1").fetchone()
            finally:
                conn.close()
            if row is not None:
                ts = float(row["updated_at"] or 0.0)
                if ts >= best_ts:
                    best_ts = ts
                    best_id = str(row["run_id"])
        except sqlite3.Error:  # type: ignore[name-defined]
            continue
    return best_id


def page_url(live: tuple[str, int], run_id: str | None) -> str:
    """Where a browser opens: the page of ``run_id``, or the home page where no run is named."""
    if run_id:
        return f"http://{live[0]}:{live[1]}/#/run/{run_id}/overview"
    return f"http://{live[0]}:{live[1]}/"


def is_asked_for(live: tuple[str, int] | None, port: int) -> bool:
    """Whether ``live`` is the daemon that was asked for: any one where ``port`` is ``0``, else that port."""
    return live is not None and (port == 0 or live[1] == port)


def spawn_server(grove_home: Path, *, project_dir: Path, host: str, port: int) -> subprocess.Popen:
    """Start the daemon detached for ``project_dir`` and return its process.

    The ``web.json`` of a daemon that is not answering goes first, so that nothing waits on a port nobody
    listens on. The daemon is started without a venv's launcher, which would keep a console of its own open
    for as long as it runs (``grove.runtime._proc``).
    """
    meta_path = grove_home / "web.json"
    if meta_path.exists():
        with contextlib.suppress(OSError):
            meta_path.unlink()

    launch = interpreter_launch()
    cmd = [
        launch.executable,
        "-m",
        "grove",
        "serve",
        "--project-dir",
        str(project_dir),
        "--host",
        host,
        "--port",
        str(port),
    ]

    env = dict(os.environ)
    env["GROVE_HOME"] = str(grove_home)
    # A checkout that is not installed (``PYTHONPATH`` to its ``src/``) must hand the daemon the same root
    src_root = str(Path(__file__).resolve().parents[2])
    py_parts = [p for p in env.get("PYTHONPATH", "").split(os.pathsep) if p]
    if src_root not in py_parts:
        env["PYTHONPATH"] = os.pathsep.join([src_root, *py_parts])
    env.update(launch.env)

    options: dict[str, Any] = {
        "cwd": str(project_dir if project_dir.is_dir() else grove_home),
        "env": env,
        "stdin": subprocess.DEVNULL,
        "stdout": subprocess.DEVNULL,
        "stderr": subprocess.DEVNULL,
    }
    if os.name == "nt":
        options["creationflags"] = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0) | getattr(
            subprocess, "DETACHED_PROCESS", 0
        )
    else:
        options["start_new_session"] = True
    return subprocess.Popen(cmd, **options)


def wait_for_server(grove_home: Path, process: subprocess.Popen, *, port: int = 0) -> tuple[str, int]:
    """``(host, port)`` of the daemon once it answers for ``grove_home``.

    The wait ends at the first answer, at once when the daemon exits, and after
    ``SERVER_START_TIMEOUT_SECONDS`` at the latest.
    """
    deadline = time.monotonic() + SERVER_START_TIMEOUT_SECONDS
    while time.monotonic() < deadline:
        live = probe_live_server(grove_home)
        if is_asked_for(live, port):
            return live
        if process.poll() is not None:
            break
        time.sleep(0.05)
    raise RuntimeError("Failed to start detached Grove read-only Web server")


__all__ = [
    "SERVER_START_TIMEOUT_SECONDS",
    "is_asked_for",
    "latest_run_id_in_project",
    "page_url",
    "probe_live_server",
    "spawn_server",
    "wait_for_server",
]
