"""POSIX detached process-group supervision backend (`setsid`, `/proc/<pid>/stat`, `-pgid` cleanup).

Provides creation-time process identity verification to defeat PID-reuse races and
two-phase (`SIGTERM` -> `SIGKILL`) process-group & descendant tree termination.
Contains zero domain-specific or method-specific vocabulary.
"""

from __future__ import annotations

import datetime
import os
import signal
import subprocess
import time
from pathlib import Path
from typing import Any, Callable, Iterable, Mapping, Sequence

_PROC_ROOT = Path("/proc")
_DEAD_PROC_STATES: frozenset[str] = frozenset({"Z", "X", "x"})


def _parse_proc_stat_content(raw: str) -> tuple[str, float] | None:
    """Parse `(state, starttime_ticks)` from Linux `/proc/<pid>/stat` text.

    Field 2 (`comm`) is wrapped in parentheses and may itself contain spaces or `)`.
    Locating the rightmost `)` guarantees unambiguous field indexing:
    - `after[0]` is field 3 (`state`)
    - `after[19]` is field 22 (`starttime` in clock ticks since system boot)
    """
    rparen = raw.rfind(")")
    if rparen == -1 or rparen + 2 >= len(raw):
        return None
    after = raw[rparen + 2 :].split()
    if len(after) <= 19:
        return None
    state = after[0]
    try:
        starttime_ticks = float(int(after[19]))
    except ValueError:
        return None
    if starttime_ticks < 0.0:
        return None
    return (state, starttime_ticks)


def _parse_proc_stat_full(raw: str) -> tuple[str, int, int, float] | None:
    """Parse `(state, ppid, pgrp, starttime_ticks)` from `/proc/<pid>/stat`."""
    rparen = raw.rfind(")")
    if rparen == -1 or rparen + 2 >= len(raw):
        return None
    after = raw[rparen + 2 :].split()
    if len(after) <= 19:
        return None
    try:
        state = after[0]
        ppid = int(after[1])
        pgrp = int(after[2])
        starttime_ticks = float(int(after[19]))
    except ValueError:
        return None
    return (state, ppid, pgrp, starttime_ticks)


def _read_ps_stat(pid: int) -> tuple[str, float] | None:
    """Fallback process identity reader via `ps` for non-`/proc` POSIX platforms (e.g. macOS)."""
    if pid <= 0:
        return None
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return None
    except PermissionError:
        pass
    except OSError:
        return None

    env = dict(os.environ)
    env["LC_ALL"] = "C"
    try:
        completed = subprocess.run(
            ["ps", "-p", str(pid), "-o", "stat=,lstart="],
            capture_output=True,
            text=True,
            env=env,
            check=False,
            timeout=2.0,
        )
    except (OSError, subprocess.SubprocessError):
        return None

    if completed.returncode != 0:
        return None
    line = completed.stdout.strip()
    if not line:
        return None
    parts = line.split(None, 1)
    if len(parts) < 2:
        return None
    stat_token, lstart_raw = parts[0], " ".join(parts[1].split())
    state_char = stat_token[0] if stat_token else "?"
    try:
        parsed_dt = datetime.datetime.strptime(lstart_raw, "%a %b %d %H:%M:%S %Y")
        ts = max(0.0, parsed_dt.timestamp())
    except (ValueError, OverflowError, OSError):
        return None
    return (state_char, ts)


def _read_process_state_and_ctime(pid: int) -> tuple[str, float] | None:
    if pid <= 0:
        return None
    if _PROC_ROOT.is_dir():
        stat_file = _PROC_ROOT / str(pid) / "stat"
        try:
            raw = stat_file.read_text(encoding="utf-8", errors="replace")
        except OSError:
            return None
        return _parse_proc_stat_content(raw)
    return _read_ps_stat(pid)


def read_process_create_time(pid: int) -> float | None:
    """Return OS creation timestamp / boot-tick marker for live non-zombie `pid`, or `None`."""
    info = _read_process_state_and_ctime(pid)
    if info is None:
        return None
    state, ctime = info
    if state in _DEAD_PROC_STATES:
        return None
    return ctime


def is_process_alive(
    pid: int,
    expected_create_time: float | None = None,
    *,
    tolerance: float = 1.5,
) -> bool:
    """Return True iff `pid` is alive (non-zombie) and matches `expected_create_time`."""
    ctime = read_process_create_time(pid)
    if ctime is None:
        return False
    if expected_create_time is not None and abs(ctime - expected_create_time) > tolerance:
        return False
    return True


def discover_descendant_pgids_and_pids(root_pids: Iterable[int]) -> tuple[set[int], set[int]]:
    """Walk `/proc` (or `pgrep -P` fallback) to collect all live descendant `(pgids, pids)`."""
    seeds = {int(p) for p in root_pids if p and int(p) > 1}
    if not seeds:
        return (set(), set())

    found_pgids: set[int] = set()
    found_pids: set[int] = set()

    if _PROC_ROOT.is_dir():
        children_by_ppid: dict[int, list[int]] = {}
        pgrp_by_pid: dict[int, int] = {}
        live_pids: set[int] = set()
        try:
            entries = list(_PROC_ROOT.iterdir())
        except OSError:
            entries = []
        for entry in entries:
            name = entry.name
            if not name.isdigit():
                continue
            pid_val = int(name)
            try:
                raw = (entry / "stat").read_text(encoding="utf-8", errors="replace")
            except OSError:
                continue
            parsed = _parse_proc_stat_full(raw)
            if parsed is None:
                continue
            state, ppid, pgrp, _ = parsed
            if state in _DEAD_PROC_STATES:
                continue
            live_pids.add(pid_val)
            pgrp_by_pid[pid_val] = pgrp
            children_by_ppid.setdefault(ppid, []).append(pid_val)

        queue = [p for p in seeds if p in live_pids or p in children_by_ppid]
        visited: set[int] = set()
        while queue:
            curr = queue.pop()
            if curr in visited:
                continue
            visited.add(curr)
            if curr in live_pids:
                found_pids.add(curr)
                pg = pgrp_by_pid.get(curr, 0)
                if pg > 1:
                    found_pgids.add(pg)
            for child_pid in children_by_ppid.get(curr, ()):
                if child_pid not in visited:
                    queue.append(child_pid)
        return (found_pgids, found_pids)

    # Fallback when /proc is absent
    queue = list(seeds)
    visited_fb: set[int] = set()
    while queue:
        curr = queue.pop()
        if curr in visited_fb:
            continue
        visited_fb.add(curr)
        if is_process_alive(curr):
            found_pids.add(curr)
            try:
                pg = os.getpgid(curr)
                if pg > 1:
                    found_pgids.add(pg)
            except OSError:
                pass
        try:
            res = subprocess.run(
                ["pgrep", "-P", str(curr)],
                capture_output=True,
                text=True,
                check=False,
                timeout=1.0,
            )
            if res.returncode == 0:
                for line in res.stdout.splitlines():
                    line = line.strip()
                    if line.isdigit():
                        cpid = int(line)
                        if cpid not in visited_fb:
                            queue.append(cpid)
        except (OSError, subprocess.SubprocessError):
            pass
    return (found_pgids, found_pids)


def is_process_group_alive(pgid: int) -> bool:
    """Return True iff at least one live non-zombie process belongs to `pgid`."""
    if pgid <= 1:
        return False
    if _PROC_ROOT.is_dir():
        # Fast kernel check first: ESRCH means zero entries (even zombies) remain in pgid
        try:
            os.kill(-pgid, 0)
        except ProcessLookupError:
            return False
        except PermissionError:
            return True
        except OSError:
            return False

        # Filter out unreaped zombies so callers don't stall waiting on a defunct group leader
        try:
            entries = list(_PROC_ROOT.iterdir())
        except OSError:
            return True
        for entry in entries:
            if not entry.name.isdigit():
                continue
            try:
                raw = (entry / "stat").read_text(encoding="utf-8", errors="replace")
            except OSError:
                continue
            parsed = _parse_proc_stat_full(raw)
            if parsed is None:
                continue
            state, _, pgrp, _ = parsed
            if pgrp == pgid and state not in _DEAD_PROC_STATES:
                return True
        return False

    try:
        os.kill(-pgid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return False


def _signal_group(pgid: int, sig: int) -> None:
    if pgid <= 1:
        return
    try:
        os.killpg(pgid, sig)
    except (ProcessLookupError, PermissionError, OSError):
        pass


def _signal_pid(pid: int, sig: int) -> None:
    if pid <= 1:
        return
    try:
        os.kill(pid, sig)
    except (ProcessLookupError, PermissionError, OSError):
        pass


def terminate_process_group(
    pgid: int,
    *,
    root_pid: int | None = None,
    expected_create_time: float | None = None,
    extra_pgids: Iterable[int] = (),
    grace_seconds: float = 3.0,
    reap_fn: Callable[[], Any] | None = None,
) -> None:
    """Terminate an entire POSIX process group (and any sub-session descendants) cleanly.

    Sends `SIGTERM` to `-pgid` (and discovered descendant groups), polls every 5ms up to
    `grace_seconds`, and escalates to `SIGKILL` to guarantee zero surviving orphans.
    """
    my_pgid = os.getpgrp()
    target_pgids: set[int] = set()
    seed_pids: set[int] = set()

    # Verify root PID identity before signaling its pgid to prevent PID-reuse false kills
    root_verified_alive = True
    if root_pid is not None and expected_create_time is not None:
        root_verified_alive = is_process_alive(root_pid, expected_create_time)

    if root_verified_alive:
        if pgid > 1 and pgid != my_pgid:
            target_pgids.add(pgid)
        if root_pid is not None and root_pid > 1:
            seed_pids.add(root_pid)

    for extra in extra_pgids:
        if extra and int(extra) > 1 and int(extra) != my_pgid:
            target_pgids.add(int(extra))
            seed_pids.add(int(extra))

    desc_pgids, desc_pids = discover_descendant_pgids_and_pids(seed_pids)
    for dpg in desc_pgids:
        if dpg > 1 and dpg != my_pgid:
            target_pgids.add(dpg)

    if not target_pgids and not desc_pids:
        return

    for g in target_pgids:
        _signal_group(g, signal.SIGTERM)
    for p in desc_pids:
        if p != os.getpid():
            _signal_pid(p, signal.SIGTERM)

    if reap_fn is not None:
        try:
            reap_fn()
        except Exception:
            pass

    deadline = time.monotonic() + max(0.0, float(grace_seconds))
    while time.monotonic() < deadline:
        if reap_fn is not None:
            try:
                reap_fn()
            except Exception:
                pass
        if not any(is_process_group_alive(g) for g in target_pgids) and not any(
            is_process_alive(p) for p in desc_pids if p != os.getpid()
        ):
            return
        time.sleep(0.005)

    # Refresh descendants right before SIGKILL so processes forked during grace window also die
    more_pgids, more_pids = discover_descendant_pgids_and_pids(seed_pids | desc_pids)
    for dpg in more_pgids:
        if dpg > 1 and dpg != my_pgid:
            target_pgids.add(dpg)
    desc_pids |= more_pids

    for g in target_pgids:
        _signal_group(g, signal.SIGKILL)
    for p in desc_pids:
        if p != os.getpid():
            _signal_pid(p, signal.SIGKILL)

    if reap_fn is not None:
        try:
            reap_fn()
        except Exception:
            pass


def spawn_detached_wrapper(
    argv: Sequence[str],
    *,
    cwd: Path,
    env: Mapping[str, str],
) -> subprocess.Popen[bytes]:
    """Spawn a detached session-leader process (`setsid`) surviving parent exit."""
    return subprocess.Popen(
        list(argv),
        cwd=str(cwd),
        env=dict(env),
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        start_new_session=True,
        close_fds=True,
    )


__all__ = [
    "discover_descendant_pgids_and_pids",
    "is_process_alive",
    "is_process_group_alive",
    "read_process_create_time",
    "spawn_detached_wrapper",
    "terminate_process_group",
]
