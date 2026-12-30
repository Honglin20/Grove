"""``Stop`` (no-idle enforcement) and ``SubagentStop`` (mandatory ``grove_done`` / 0s reclaim) hooks."""

from __future__ import annotations

import contextlib
import json
import sqlite3
import time
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any, Final

from grove.host.files import read_json_object
from grove.runtime.driver import read_driver_progress, read_driver_session
from grove.spec import (
    GUARD_SENTINEL_NAME,
    DispatchStatus,
    RunStatus,
    TaskKind,
    TaskStatus,
)

STOP_HOOK_STATE_FILE: Final[str] = ".grove/stop_hook_state.json"
MAX_NO_PROGRESS_STOP_BLOCKS: Final[int] = 3
# Backwards-compatible alias kept for callers/tests referencing the previous name.
MAX_RAPID_STOP_BLOCKS: Final[int] = MAX_NO_PROGRESS_STOP_BLOCKS
ACTIVE_NO_IDLE_STATUSES: Final[frozenset[RunStatus]] = frozenset({RunStatus.RUNNING, RunStatus.STALLED})
_SUBAGENT_ID_KEYS: Final[tuple[str, ...]] = ("agent_id", "subagent_id", "agent_session_id")


def _block_response(reason: str) -> tuple[int, str, str]:
    """Claude Code / CAC structured ``Stop`` / ``SubagentStop`` block response (exit 0 + JSON decision)."""
    body = json.dumps({"decision": "block", "reason": reason}, ensure_ascii=False)
    return (0, body + "\n", "")


def _clear_stop_state(project_dir: Path, session_id: str | None = None) -> None:
    """Clear stop-hook circuit-breaker state for ``session_id`` (or the whole file when omitted)."""
    from grove.runtime.store import write_json_atomic

    state_path = Path(project_dir) / STOP_HOOK_STATE_FILE
    if not session_id:
        with contextlib.suppress(OSError):
            state_path.unlink(missing_ok=True)
        return
    prev = read_json_object(state_path)
    sessions = prev.get("sessions")
    if not isinstance(sessions, dict) or session_id not in sessions:
        return
    updated = {k: v for k, v in sessions.items() if k != session_id}
    if not updated:
        with contextlib.suppress(OSError):
            state_path.unlink(missing_ok=True)
        return
    with contextlib.suppress(OSError):
        write_json_atomic(state_path, {"sessions": updated})


def _open_active_no_idle_run(project_dir: Path) -> tuple[Any, Path] | None:
    """Return ``(RunRow, db_file)`` for an active ``running``/``stalled`` run, or ``None``."""
    from grove.runtime.store import SQLiteStore

    runs_root = Path(project_dir) / ".grove" / "runs"
    if not runs_root.is_dir():
        return None

    sentinel = Path(project_dir) / ".grove" / GUARD_SENTINEL_NAME
    hinted_id = ""
    try:
        hinted_id = sentinel.read_text(encoding="utf-8").strip()
    except OSError:
        hinted_id = ""

    if hinted_id:
        hinted_db = runs_root / hinted_id / "grove.db"
        if hinted_db.is_file():
            try:
                with SQLiteStore(hinted_db) as store:
                    row = store.get_run(hinted_id)
                if row is not None:
                    if row.status in ACTIVE_NO_IDLE_STATUSES:
                        return (row, hinted_db)
                    if row.status is RunStatus.ATTENTION:
                        # A project holds at most one unfinished run; ATTENTION intentionally pauses for the user.
                        return None
            except sqlite3.Error:
                pass

    candidates: list[tuple[float, Any, Path]] = []
    for child in sorted(runs_root.iterdir()):
        db_file = child / "grove.db"
        if not db_file.is_file():
            continue
        try:
            with SQLiteStore(db_file) as store:
                row = store.get_run(child.name)
        except sqlite3.Error:
            continue
        if row is not None and row.status in ACTIVE_NO_IDLE_STATUSES:
            candidates.append((row.updated_at, row, db_file))
    if not candidates:
        return None
    candidates.sort(key=lambda item: item[0], reverse=True)
    _, best_row, best_db = candidates[0]
    return (best_row, best_db)


def _record_stop_block_or_trip_breaker(
    project_dir: Path,
    *,
    session_id: str,
    run_id: str,
    progress_seq: int,
    cursor: int,
) -> bool:
    """Track consecutive Stop blocks without any engine progress; return ``False`` when breaker trips.

    Unlike a wall-clock window, this keys on ``(run_id, progress_seq, cursor)``: any genuine driving tool
    call (``grove_start`` / ``grove_next`` / ``grove_wait``) bumps ``progress_seq`` and resets the counter,
    whereas repeated Stops with zero engine calls (e.g. dead MCP server or confused model, even if each
    turn takes >5s) trip the breaker after ``MAX_NO_PROGRESS_STOP_BLOCKS`` blocks.
    """
    from grove.runtime.store import write_json_atomic

    now = time.time()
    sid_key = session_id or "_default"
    state_path = Path(project_dir) / STOP_HOOK_STATE_FILE
    raw = read_json_object(state_path)
    sessions = raw.get("sessions") if isinstance(raw.get("sessions"), dict) else {}
    prev = sessions.get(sid_key) if isinstance(sessions.get(sid_key), dict) else {}

    prev_run = str(prev.get("run_id") or "")
    prev_seq = int(prev.get("progress_seq", -1)) if isinstance(prev.get("progress_seq"), int) else -1
    prev_cursor = int(prev.get("last_cursor", -1)) if isinstance(prev.get("last_cursor"), int) else -1
    prev_blocks = int(prev.get("no_progress_blocks", 0)) if isinstance(prev.get("no_progress_blocks"), int) else 0

    same_stall = prev_run == run_id and prev_seq == progress_seq and prev_cursor == cursor
    blocks = (prev_blocks + 1) if same_stall else 1
    if blocks > MAX_NO_PROGRESS_STOP_BLOCKS:
        _clear_stop_state(project_dir, sid_key)
        return False

    updated_sessions = dict(sessions)
    updated_sessions[sid_key] = {
        "run_id": run_id,
        "progress_seq": progress_seq,
        "last_cursor": cursor,
        "last_block_at": now,
        "no_progress_blocks": blocks,
    }
    with contextlib.suppress(OSError):
        write_json_atomic(state_path, {"sessions": updated_sessions})
    return True


def _clear_waiter_lease_on_active_run(project_dir: Path) -> None:
    """Release ``waiter_lease_until`` and ``waiter.hb`` on the active run when ``grove-waiter`` exits."""
    from grove.runtime.locks import run_lock
    from grove.runtime.store import SQLiteStore
    from grove.runtime.waiter import clear_waiter_heartbeat

    found = _open_active_no_idle_run(project_dir)
    if found is None:
        return
    run_row, db_file = found
    with run_lock(db_file.parent), SQLiteStore(db_file) as store:
        latest = store.get_run(run_row.run_id)
        if latest is not None and latest.waiter_lease_until is not None:
            latest.waiter_lease_until = None
            latest.updated_at = time.time()
            store.update_run(latest)
        clear_waiter_heartbeat(db_file.parent)


def _find_subagent_binding(
    project_dir: Path,
    payload: Mapping[str, Any],
    load_binding_fn: Callable[[Path, str], dict[str, Any] | None],
) -> dict[str, Any] | None:
    """Match a subagent hook payload to a saved binding strictly via subagent-only id fields.

    Never inspect ``session_id`` or ``transcript_path`` here: those belong to the main session.
    """
    seen: set[str] = set()
    for key in _SUBAGENT_ID_KEYS:
        raw = payload.get(key)
        if not isinstance(raw, str):
            continue
        candidate = raw.strip()
        if not candidate or candidate in seen:
            continue
        seen.add(candidate)
        found = load_binding_fn(project_dir, candidate)
        if found:
            return found
    return None


def handle_subagent_stop_event(
    *,
    project_dir: Path,
    payload: Mapping[str, Any],
    load_binding_fn: Callable[[Path, str], dict[str, Any] | None],
    clear_bindings_fn: Callable[..., int],
) -> tuple[int, str, str]:
    """Enforce ``grove_done`` before a bound subagent exits; reclaim in 0s if it still terminates."""
    agent_type = str(payload.get("agent_type") or payload.get("agent_name") or "").strip().lower()
    if agent_type == "grove-waiter":
        _clear_waiter_lease_on_active_run(project_dir)
        return (0, "", "")

    binding = _find_subagent_binding(project_dir, payload, load_binding_fn)
    if not binding:
        return (0, "", "")

    run_id = str(binding.get("run_id") or "")
    task_id = str(binding.get("task_id") or "")
    dispatch_num = int(binding.get("dispatch") or 0)
    db_file = Path(project_dir) / ".grove" / "runs" / run_id / "grove.db"
    if not (run_id and task_id and db_file.is_file()):
        return (0, "", "")

    from grove.runtime.jobs import ProcessSupervisor
    from grove.runtime.locks import run_lock
    from grove.runtime.resources import ResourcePool
    from grove.runtime.schedule import reclaim_exited_agents
    from grove.runtime.store import SQLiteStore

    with SQLiteStore(db_file) as store:
        run_row = store.get_run(run_id)
        task_row = store.get_task(run_id, task_id)
        disp_row = store.get_dispatch(run_id, task_id, dispatch_num) if dispatch_num > 0 else None
        still_running = (
            run_row is not None
            and run_row.status in ACTIVE_NO_IDLE_STATUSES
            and task_row is not None
            and task_row.status is TaskStatus.RUNNING
            and (disp_row is None or disp_row.status is DispatchStatus.RUNNING)
        )

    if not still_running:
        clear_bindings_fn(project_dir, run_id=run_id, task_id=task_id)
        return (0, "", "")

    if not bool(payload.get("stop_hook_active")):
        return _block_response(
            f"Grove task {task_id!r} (run {run_id!r}, dispatch {max(1, dispatch_num)}) is still RUNNING. "
            f"You MUST call grove_done(run_id={run_id!r}, task_id={task_id!r}, "
            f"dispatch={max(1, dispatch_num)}, status='ok'|'failed', summary='...') before ending your turn."
        )

    # Subagent still exiting after being warned: reclaim immediately so grove_wait wakes up in <= 1s.
    with run_lock(db_file.parent), SQLiteStore(db_file) as store:
        latest_run = store.get_run(run_id)
        if latest_run is not None and latest_run.status in ACTIVE_NO_IDLE_STATUSES:
            cfg = json.loads(latest_run.config_json or "{}")
            pool_cfgs = (cfg.get("run") or {}).get("resources") or {}
            reclaim_exited_agents(
                store=store,
                supervisor=ProcessSupervisor(),
                resource_pool=ResourcePool(store, pool_cfgs),
                run_id=run_id,
                exited=[task_id],
            )
    clear_bindings_fn(project_dir, run_id=run_id, task_id=task_id)
    return (0, "", "")


def _inspect_active_run_work(
    project_dir: Path,
    run_row: Any,
    db_file: Path,
) -> tuple[bool, int, int, int, int, int, str]:
    """Return ``(has_dispatchable, ready_cnt, running_cnt, script_cnt, pending_cnt, patrol_s, wait_cmd)``."""
    from grove.runtime.store import SQLiteStore
    from grove.runtime.waiter import build_wait_command, resolve_patrol_seconds

    with SQLiteStore(db_file) as store:
        ready_agents = store.list_tasks(run_row.run_id, kind=TaskKind.AGENT, statuses=(TaskStatus.READY,))
        running_agents = store.list_tasks(run_row.run_id, kind=TaskKind.AGENT, statuses=(TaskStatus.RUNNING,))
        active_scripts = store.list_tasks(
            run_row.run_id,
            kind=TaskKind.SCRIPT,
            statuses=(TaskStatus.READY, TaskStatus.RUNNING),
        )
        active_jobs = store.list_jobs(run_row.run_id, origin="script", active_only=True)
        undelivered = store.list_undelivered_events(run_row.run_id)

    has_unreconciled_exit = any(bool(j.exit_path) and Path(j.exit_path).is_file() for j in active_jobs)
    cfg = json.loads(run_row.config_json or "{}")
    max_parallel = int((cfg.get("run") or {}).get("max_parallel", 1))
    patrol_s = resolve_patrol_seconds(cfg, project_dir=project_dir)
    wait_cmd = build_wait_command(project_dir, run_row.run_id, patrol_s)
    pending_cnt = len(undelivered) + (1 if has_unreconciled_exit else 0)
    has_dispatchable = (bool(ready_agents) and len(running_agents) < max_parallel) or pending_cnt > 0
    return (
        has_dispatchable,
        len(ready_agents),
        len(running_agents),
        len(active_scripts),
        pending_cnt,
        patrol_s,
        wait_cmd,
    )


def handle_stop_event(
    *,
    project_dir: Path,
    payload: Mapping[str, Any],
    codex: bool = False,
    load_binding_fn: Callable[[Path, str], dict[str, Any] | None],
    clear_bindings_fn: Callable[..., int],
) -> tuple[int, str, str]:
    """Allow the driving session to go idle for chat once a background patrol waiter is verified live."""
    # Defensive: if a host fires ``Stop`` on a bound subagent (identified strictly by agent_id), apply subagent rules.
    if _find_subagent_binding(project_dir, payload, load_binding_fn):
        return handle_subagent_stop_event(
            project_dir=project_dir,
            payload=payload,
            load_binding_fn=load_binding_fn,
            clear_bindings_fn=clear_bindings_fn,
        )

    session_id = str(payload.get("session_id") or "").strip()
    found = _open_active_no_idle_run(project_dir)
    if found is None:
        _clear_stop_state(project_dir, session_id or None)
        return (0, "", "")

    run_row, db_file = found

    # Only keep the driving session accountable; unrelated sessions in the same project are free to stop.
    driver = read_driver_session(project_dir)
    driver_sid = str(driver.get("session_id") or "").strip()
    driver_rid = str(driver.get("run_id") or "").strip()
    # A user-level Codex hook must not take over an unrelated Claude or CAC run.
    driver_matches_run = not driver_rid or driver_rid == run_row.run_id
    unrelated = driver_sid and driver_matches_run and session_id and session_id != driver_sid
    if unrelated or (codex and (not driver_sid or not session_id or not driver_matches_run)):
        return (0, "", "")

    # Honour explicit yield (e.g. SKILL.md Section 4 agent checkpoint waiting for user to send "继续").
    progress = read_driver_progress(project_dir)
    progress_for_run = progress.get("run_id") == run_row.run_id
    if progress_for_run and progress.get("yielded") is True:
        _clear_stop_state(project_dir, session_id or None)
        return (0, "", "")

    from grove.runtime.waiter import is_waiter_alive

    has_disp, ready_cnt, running_cnt, script_cnt, pending_cnt, patrol_s, wait_cmd = _inspect_active_run_work(
        project_dir,
        run_row,
        db_file,
    )
    if not has_disp and is_waiter_alive(db_file.parent):
        _clear_stop_state(project_dir, session_id or None)
        return (0, "", "")

    progress_seq = int(progress.get("seq", 0)) if progress_for_run and isinstance(progress.get("seq"), int) else 0
    if not _record_stop_block_or_trip_breaker(
        project_dir,
        session_id=session_id,
        run_id=run_row.run_id,
        progress_seq=progress_seq,
        cursor=run_row.event_cursor,
    ):
        return (0, "", "")

    if codex:
        reason = (
            f"Grove run {run_row.run_id!r} is still {str(run_row.status).upper()}. "
            "Call grove_next, spawn returned agent_name roles with spawn_agent, then wait for the workers "
            "or use grove_wait for scripts. Continue until finished or attention."
        )
    elif has_disp:
        reason = (
            f"Grove run {run_row.run_id!r} is still {str(run_row.status).upper()} "
            f"({ready_cnt} ready agent task(s), {pending_cnt} pending event(s)). "
            f"Immediately call grove_next(run_id={run_row.run_id!r}), launch any returned dispatch items in the "
            f"background, arm background patrol via Bash(`{wait_cmd}`, run_in_background: true) "
            f"(patrol window seconds={patrol_s}; fallback: grove_wait(run_id={run_row.run_id!r}, seconds={patrol_s})), "
            "and then end your turn."
        )
    else:
        reason = (
            f"Grove run {run_row.run_id!r} is still {str(run_row.status).upper()} "
            f"(running_agents={running_cnt}, active_scripts={script_cnt}), and no background patrol process is active. "
            f"Call grove_next(run_id={run_row.run_id!r}) first if a previous task or patrol just completed, "
            "then launch "
            f"background patrol via Bash(`{wait_cmd}`, run_in_background: true) (patrol window seconds={patrol_s}; "
            f"fallback: grove_wait(run_id={run_row.run_id!r}, seconds={patrol_s})) and end your turn so the session "
            "stays idle for user chat."
        )
    return _block_response(reason)


__all__ = [
    "ACTIVE_NO_IDLE_STATUSES",
    "MAX_NO_PROGRESS_STOP_BLOCKS",
    "MAX_RAPID_STOP_BLOCKS",
    "STOP_HOOK_STATE_FILE",
    "handle_stop_event",
    "handle_subagent_stop_event",
]
