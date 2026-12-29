"""Background patrol command builder, safe command parser, and OS-level waiter heartbeat tracking.

Tracks whether a background ``grove wait`` process (or ``grove-waiter`` subagent) is actively monitoring
an unfinished run so the host ``Stop`` hook can release the foreground conversation turn for smooth
multi-turn user chat without risking an unmonitored stall.
"""

from __future__ import annotations

import contextlib
import json
import math
import os
import shlex
import sys
import time
from collections.abc import Mapping
from pathlib import Path
from typing import Any, Final

from grove.runtime.jobs import _is_alive_cross_platform, _read_create_time_cross_platform
from grove.runtime.store import write_json_atomic
from grove.spec import DEFAULT_WAIT_SECONDS, MAX_WAIT_SECONDS, parse_duration_seconds

WAITER_HEARTBEAT_FILE: Final[str] = "waiter.hb"
WAITER_LAUNCH_FILE: Final[str] = "waiter.launch.json"
WAITER_SPAWN_GRACE_SECONDS: Final[float] = 15.0
# ``wait_for_change`` refreshes ``waiter.hb`` every 10s; older timestamps indicate an inactive caller.
WAITER_STALE_HEARTBEAT_SECONDS: Final[float] = 45.0

_FORBIDDEN_SHELL_METACHARS: Final[tuple[str, ...]] = (";", "|", "&", ">", "<", "`", "$(", "\n", "\r")
_WAIT_FLAGS_WITH_VALUE: Final[frozenset[str]] = frozenset({"--project-dir", "--run-id", "--seconds"})
_WAIT_BOOL_FLAGS: Final[frozenset[str]] = frozenset({"--json"})


def _read_json(path: Path) -> dict[str, Any] | None:
    try:
        loaded = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return loaded if isinstance(loaded, dict) else None


def _clamp_patrol_seconds(raw: Any) -> int | None:
    if raw is None or isinstance(raw, bool):
        return None
    try:
        sec = parse_duration_seconds(raw)
    except (TypeError, ValueError):
        return None
    return max(1, min(math.ceil(sec), MAX_WAIT_SECONDS))


def resolve_patrol_seconds(
    cfg: Mapping[str, Any] | None = None,
    *,
    project_dir: Path | None = None,
) -> int:
    """Resolve effective background patrol window in seconds (default ``180`` = 3 minutes).

    Honours live edits to ``run.patrol_interval`` in ``<project_dir>/grove.yml`` when readable,
    falling back to ``cfg['run']['patrol_interval']`` and finally ``DEFAULT_WAIT_SECONDS``.
    """
    if project_dir is not None:
        from grove.runtime.loader import load_project_config

        try:
            live_cfg = load_project_config(project_dir)
            if live_cfg.patrol_interval is not None:
                parsed_live = _clamp_patrol_seconds(live_cfg.patrol_interval)
                if parsed_live is not None:
                    return parsed_live
        except Exception:
            pass

    if isinstance(cfg, Mapping):
        run_cfg = cfg.get("run")
        if isinstance(run_cfg, Mapping):
            parsed = _clamp_patrol_seconds(run_cfg.get("patrol_interval"))
            if parsed is not None:
                return parsed
    return int(DEFAULT_WAIT_SECONDS)


def build_wait_command(
    project_dir: Path,
    run_id: str,
    seconds: int = DEFAULT_WAIT_SECONDS,
) -> str:
    """Build the single-command CLI invocation for background ``grove wait`` patrol."""
    clamped = max(1, min(int(seconds), MAX_WAIT_SECONDS))
    proj_abs = str(Path(project_dir).resolve())
    src_root = Path(__file__).resolve().parents[2]
    prefix = (
        f"env PYTHONPATH={shlex.quote(str(src_root))} "
        if src_root.name not in ("site-packages", "dist-packages")
        else ""
    )
    return (
        f"{prefix}{shlex.quote(sys.executable)} -m grove wait "
        f"--project-dir {shlex.quote(proj_abs)} "
        f"--run-id {shlex.quote(str(run_id))} "
        f"--seconds {clamped}"
    )


def _strip_env_prefix(tokens: list[str]) -> list[str]:
    idx = 0
    if idx < len(tokens) and tokens[idx] == "env":
        idx += 1
    while idx < len(tokens) and "=" in tokens[idx] and not tokens[idx].startswith("-"):
        key, _, _ = tokens[idx].partition("=")
        if key != "PYTHONPATH":
            return []
        idx += 1
    return tokens[idx:]


def _parse_wait_flag_tokens(flag_tokens: list[str]) -> dict[str, Any] | None:
    parsed: dict[str, Any] = {}
    idx = 0
    while idx < len(flag_tokens):
        tok = flag_tokens[idx]
        if tok in _WAIT_BOOL_FLAGS:
            parsed[tok.lstrip("-")] = True
            idx += 1
            continue
        flag_name, eq, inline_val = tok.partition("=")
        if flag_name not in _WAIT_FLAGS_WITH_VALUE:
            return None
        if eq:
            val = inline_val
            idx += 1
        else:
            if idx + 1 >= len(flag_tokens):
                return None
            val = flag_tokens[idx + 1]
            idx += 2
        if not val:
            return None
        key = flag_name.lstrip("-").replace("-", "_")
        if key == "seconds":
            try:
                sec_val = int(val)
            except ValueError:
                return None
            if sec_val < 1:
                return None
            parsed[key] = sec_val
        else:
            parsed[key] = val
    return parsed


def parse_safe_wait_command(command: str) -> dict[str, Any] | None:
    """Strictly parse a single safe ``grove wait`` shell command; return ``None`` on any chaining or unknown args."""
    raw = str(command or "").strip()
    if not raw or any(meta in raw for meta in _FORBIDDEN_SHELL_METACHARS):
        return None
    try:
        tokens = shlex.split(raw, posix=True)
    except ValueError:
        return None
    core = _strip_env_prefix(tokens)
    if len(core) >= 4 and core[1] == "-m" and core[2] in ("grove", "grove.cli") and core[3] == "wait":
        rest = core[4:]
    elif len(core) >= 2 and Path(core[0]).stem.lower() == "grove" and core[1] == "wait":
        rest = core[2:]
    else:
        return None
    return _parse_wait_flag_tokens(rest)


def record_waiter_launch(run_dir: Path, *, now: float | None = None) -> None:
    """Record a short startup grace window when ``PreToolUse`` observes a background waiter launch."""
    rdir = Path(run_dir)
    if not (rdir / "grove.db").is_file():
        return
    ts = time.time() if now is None else float(now)
    with contextlib.suppress(OSError):
        write_json_atomic(
            rdir / WAITER_LAUNCH_FILE,
            {"launched_at": ts, "grace_until": ts + WAITER_SPAWN_GRACE_SECONDS},
        )


def write_waiter_heartbeat(
    run_dir: Path,
    *,
    seconds: float,
    pid: int | None = None,
    create_time: float | None = None,
    now: float | None = None,
) -> tuple[int, float | None]:
    """Write or refresh ``<run_dir>/waiter.hb`` for the active ``grove wait`` caller."""
    rdir = Path(run_dir)
    cur_pid = os.getpid() if pid is None else int(pid)
    cur_ctime = _read_create_time_cross_platform(cur_pid) if create_time is None and pid is None else create_time
    ts = time.time() if now is None else float(now)
    with contextlib.suppress(OSError):
        write_json_atomic(
            rdir / WAITER_HEARTBEAT_FILE,
            {
                "pid": cur_pid,
                "create_time": cur_ctime,
                "updated_at": ts,
                "seconds": float(seconds),
            },
        )
        (rdir / WAITER_LAUNCH_FILE).unlink(missing_ok=True)
    return cur_pid, cur_ctime


def clear_waiter_heartbeat(run_dir: Path, *, pid: int | None = None) -> None:
    """Remove ``<run_dir>/waiter.hb`` when ``pid`` matches (or unconditionally when ``pid`` is ``None``)."""
    rdir = Path(run_dir)
    hb_path = rdir / WAITER_HEARTBEAT_FILE
    if pid is None:
        with contextlib.suppress(OSError):
            hb_path.unlink(missing_ok=True)
            (rdir / WAITER_LAUNCH_FILE).unlink(missing_ok=True)
        return
    existing = _read_json(hb_path)
    if existing is not None and existing.get("pid") == pid:
        with contextlib.suppress(OSError):
            hb_path.unlink(missing_ok=True)


def is_waiter_alive(run_dir: Path, *, now: float | None = None) -> bool:
    """Return True iff an OS-verified ``waiter.hb`` heartbeat or fresh launch grace window is active."""
    rdir = Path(run_dir)
    ts = time.time() if now is None else float(now)
    hb = _read_json(rdir / WAITER_HEARTBEAT_FILE)
    if hb is not None:
        raw_pid = hb.get("pid")
        updated_at = hb.get("updated_at")
        raw_ctime = hb.get("create_time")
        expected_ctime = float(raw_ctime) if isinstance(raw_ctime, (int, float)) else None
        if (
            isinstance(raw_pid, int)
            and raw_pid > 0
            and isinstance(updated_at, (int, float))
            and (ts - float(updated_at)) <= WAITER_STALE_HEARTBEAT_SECONDS
            and _is_alive_cross_platform(raw_pid, expected_ctime)
        ):
            return True

    launch = _read_json(rdir / WAITER_LAUNCH_FILE)
    if launch is not None:
        grace_until = launch.get("grace_until")
        if isinstance(grace_until, (int, float)) and float(grace_until) > ts:
            return True
    return False


__all__ = [
    "WAITER_HEARTBEAT_FILE",
    "WAITER_LAUNCH_FILE",
    "WAITER_SPAWN_GRACE_SECONDS",
    "WAITER_STALE_HEARTBEAT_SECONDS",
    "build_wait_command",
    "clear_waiter_heartbeat",
    "is_waiter_alive",
    "parse_safe_wait_command",
    "record_waiter_launch",
    "resolve_patrol_seconds",
    "write_waiter_heartbeat",
]
