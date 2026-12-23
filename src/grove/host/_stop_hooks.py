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
from grove.spec import (
    DEFAULT_WAIT_SECONDS,
    GUARD_SENTINEL_NAME,
    DispatchStatus,
    RunStatus,
    TaskKind,
    TaskStatus,
)

STOP_HOOK_STATE_FILE: Final[str] = ".grove/stop_hook_state.json"
RAPID_STOP_WINDOW_SECONDS: Final[float] = 5.0
MAX_RAPID_STOP_BLOCKS: Final[int] = 5
ACTIVE_NO_IDLE_STATUSES: Final[frozenset[RunStatus]] = frozenset({RunStatus.RUNNING, RunStatus.STALLED})


def _block_response(reason: str) -> tuple[int, str, str]:
    """Claude Code / CAC structured ``Stop`` / ``SubagentStop`` block response (exit 0 + JSON decision)."""
    body = json.dumps({"decision": "block", "reason": reason}, ensure_ascii=False)
    return (0, body + "\n", "")


def _clear_stop_state(project_dir: Path) -> None:
    with contextlib.suppress(OSError):
        (Path(project_dir) / STOP_HOOK_STATE_FILE).unlink(missing_ok=True)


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
                if row is not None and row.status in ACTIVE_NO_IDLE_STATUSES:
                    return (row, hinted_db)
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


def _record_stop_block_or_trip_breaker(project_dir: Path, run_id: str, cursor: int) -> bool:
    """Track rapid consecutive blocks without progress; return ``True`` if allowed to block, ``False`` to trip."""
    from grove.runtime.store import write_json_atomic

    now = time.time()
    state_path = Path(project_dir) / STOP_HOOK_STATE_FILE
    prev = read_json_object(state_path)
    prev_run = str(prev.get("run_id") or "")
    prev_cursor = int(prev.get("last_cursor", -1)) if isinstance(prev.get("last_cursor"), int) else -1
    prev_at = float(prev.get("last_block_at", 0.0)) if isinstance(prev.get("last_block_at"), (int, float)) else 0.0
    prev_rapid = int(prev.get("rapid_blocks", 0)) if isinstance(prev.get("rapid_blocks"), int) else 0

    same_stall = prev_run == run_id and prev_cursor == cursor and (now - prev_at) < RAPID_STOP_WINDOW_SECONDS
    rapid_blocks = (prev_rapid + 1) if same_stall else 1
    if rapid_blocks > MAX_RAPID_STOP_BLOCKS:
        _clear_stop_state(project_dir)
        return False

    with contextlib.suppress(OSError):
        write_json_atomic(
            state_path,
            {
                "run_id": run_id,
                "last_cursor": cursor,
                "last_block_at": now,
                "rapid_blocks": rapid_blocks,
            },
        )
    return True


def _clear_waiter_lease_on_active_run(project_dir: Path) -> None:
    """Release ``waiter_lease_until`` on the active run when a ``grove-waiter`` subagent exits."""
    from grove.runtime.locks import run_lock
    from grove.runtime.store import SQLiteStore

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


def _find_subagent_binding(
    project_dir: Path,
    payload: Mapping[str, Any],
    load_binding_fn: Callable[[Path, str], dict[str, Any] | None],
) -> dict[str, Any] | None:
    """Match a ``SubagentStop`` payload to a saved hook binding across common host session-id fields."""
    seen: set[str] = set()
    for key in (
        "agent_id",
        "subagent_id",
        "agent_session_id",
        "agent_transcript_path",
        "transcript_path",
        "session_id",
    ):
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


def handle_stop_event(
    *,
    project_dir: Path,
    payload: Mapping[str, Any],
    load_binding_fn: Callable[[Path, str], dict[str, Any] | None],
    clear_bindings_fn: Callable[..., int],
) -> tuple[int, str, str]:
    """Prevent the main session from going idle while a Grove run is ``running`` or ``stalled``."""
    # Defensive: if a host fires ``Stop`` on a bound subagent, apply subagent rules instead.
    if _find_subagent_binding(project_dir, payload, load_binding_fn):
        return handle_subagent_stop_event(
            project_dir=project_dir,
            payload=payload,
            load_binding_fn=load_binding_fn,
            clear_bindings_fn=clear_bindings_fn,
        )

    found = _open_active_no_idle_run(project_dir)
    if found is None:
        _clear_stop_state(project_dir)
        return (0, "", "")

    run_row, db_file = found
    if not _record_stop_block_or_trip_breaker(project_dir, run_row.run_id, run_row.event_cursor):
        return (0, "", "")

    from grove.runtime.store import SQLiteStore

    with SQLiteStore(db_file) as store:
        ready_agents = store.list_tasks(run_row.run_id, kind=TaskKind.AGENT, statuses=(TaskStatus.READY,))
        running_agents = store.list_tasks(run_row.run_id, kind=TaskKind.AGENT, statuses=(TaskStatus.RUNNING,))
        active_scripts = store.list_tasks(
            run_row.run_id,
            kind=TaskKind.SCRIPT,
            statuses=(TaskStatus.READY, TaskStatus.RUNNING),
        )
        undelivered = store.list_undelivered_events(run_row.run_id)

    cfg = json.loads(run_row.config_json or "{}")
    max_parallel = int((cfg.get("run") or {}).get("max_parallel", 1))
    has_dispatchable = (bool(ready_agents) and len(running_agents) < max_parallel) or bool(undelivered)

    if has_dispatchable:
        return _block_response(
            f"Grove run {run_row.run_id!r} is still {str(run_row.status).upper()} "
            f"({len(ready_agents)} ready agent task(s), {len(undelivered)} pending event(s)). "
            f"Going idle while a run is active is disabled. Immediately call "
            f"grove_next(run_id={run_row.run_id!r}), launch any returned dispatch items in the background, "
            f"and then call grove_wait(run_id={run_row.run_id!r}, seconds={DEFAULT_WAIT_SECONDS})."
        )

    return _block_response(
        f"Grove run {run_row.run_id!r} is still {str(run_row.status).upper()} "
        f"(running_agents={len(running_agents)}, active_scripts={len(active_scripts)}). "
        f"Going idle while a run is active is disabled. Do NOT end your turn — immediately call "
        f"grove_wait(run_id={run_row.run_id!r}, seconds={DEFAULT_WAIT_SECONDS}), keep calling grove_wait "
        f"while terminal == false, and call grove_next(run_id={run_row.run_id!r}) once terminal == true."
    )


__all__ = [
    "ACTIVE_NO_IDLE_STATUSES",
    "MAX_RAPID_STOP_BLOCKS",
    "RAPID_STOP_WINDOW_SECONDS",
    "STOP_HOOK_STATE_FILE",
    "handle_stop_event",
    "handle_subagent_stop_event",
]
