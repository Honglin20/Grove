"""Blocking ``grove_wait`` monitor and streaming ``grove_watch`` child manager for ``RuntimeEngine``."""

from __future__ import annotations

import json
import os
import sys
import time
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

from grove.runtime._contracts import (
    JobRow,
    ResourcePoolProtocol,
    RunRow,
    TaskRow,
    WaitOutcome,
    WatchOutcome,
    WatchSpec,
)
from grove.runtime._engine_context import WAITER_IDLE_RECONCILE_SECONDS, _run_condition
from grove.runtime.loader import LoadedMethod, render_env_templates
from grove.runtime.locks import HeldLock, run_lock
from grove.runtime.schedule import SUBAGENT_WATCH_ORIGIN, WAITER_HEARTBEAT_TTL_SECONDS
from grove.runtime.store import SQLiteStore
from grove.runtime.workspace import build_worktree_pythonpath
from grove.spec import (
    ACTIVE_JOB_STATUSES,
    DEFAULT_WATCH_TIMEOUT_SECONDS,
    MAX_WAIT_SECONDS,
    TERMINAL_RUN_STATUSES,
    DispatchStatus,
    FailReason,
    JobStatus,
    RunStatus,
    TaskKind,
    TaskStatus,
    WatchEventKind,
)

WAITER_HEARTBEAT_REFRESH_SECONDS: float = 10.0


@dataclass(frozen=True, slots=True)
class WatchRequest:
    """Bundled parameters for one ``grove_watch`` operation."""

    run_id: str
    task_id: str
    held: HeldLock
    job_id: str | None = None
    argv: Sequence[str] | None = None
    cwd: str | None = None
    env: Mapping[str, str] | None = None
    resources: Mapping[str, int] | None = None
    from_offset: int = 0
    until_regex: Sequence[str] | str | None = None
    fail_regex: Sequence[str] | str | None = None
    idle_timeout: str | float | None = None
    timeout: int | float = DEFAULT_WATCH_TIMEOUT_SECONDS
    kill: bool = False


@dataclass(frozen=True, slots=True)
class _WatchStoreScope:
    """Open store + resolved run/task context for ``watch_subprocess_locked``."""

    engine: Any
    store: SQLiteStore
    res_pool: ResourcePoolProtocol
    run: RunRow
    task: TaskRow
    rdir: Path
    cfg: Mapping[str, Any]


def _set_waiter_lease(store: SQLiteStore, run_id: str, until: float | None) -> None:
    latest = store.get_run(run_id)
    if latest is not None and latest.waiter_lease_until != until:
        latest.waiter_lease_until = until
        latest.updated_at = time.time()
        store.update_run(latest)


def _check_wait_iteration(
    engine: Any,
    store: SQLiteStore,
    run_id: str,
    initial_cursor: int,
    initial_ready_agents: set[str],
) -> WaitOutcome | None:
    """Advance ``run_id`` once and return a terminal ``WaitOutcome`` if state changed or no work remains."""
    cur_run = engine.advance(run_id)
    ready_agents_now = {
        t.task_id for t in store.list_tasks(run_id, kind=TaskKind.AGENT, statuses=(TaskStatus.READY,))
    }
    running_agents = store.list_tasks(run_id, kind=TaskKind.AGENT, statuses=(TaskStatus.RUNNING,))
    active_scripts = store.list_tasks(
        run_id,
        kind=TaskKind.SCRIPT,
        statuses=(TaskStatus.READY, TaskStatus.RUNNING),
    )
    active_jobs = store.list_jobs(run_id, origin="script", active_only=True)
    cfg = json.loads(cur_run.config_json or "{}")
    max_parallel = int((cfg.get("run") or {}).get("max_parallel", 1))
    has_dispatchable_agent = bool(ready_agents_now) and len(running_agents) < max_parallel

    state_changed = (
        cur_run.event_cursor > initial_cursor
        or bool(ready_agents_now - initial_ready_agents)
        or has_dispatchable_agent
        or cur_run.status in TERMINAL_RUN_STATUSES
        or cur_run.status is RunStatus.ATTENTION
    )
    if state_changed:
        return WaitOutcome(changed=True, terminal=True)

    if not active_scripts and not active_jobs and not running_agents and cur_run.status is not RunStatus.STALLED:
        return WaitOutcome(changed=False, terminal=True)
    return None


def wait_for_change(
    engine: Any,
    run_id: str,
    *,
    seconds: int | float | None = None,
) -> dict[str, Any]:
    """``grove_wait``: zero-token blocking monitor for script/agent progress or stall backoff wakeup."""
    from grove.runtime.driver import bump_driver_progress
    from grove.runtime.waiter import (
        build_wait_command,
        clear_waiter_heartbeat,
        resolve_patrol_seconds,
        write_waiter_heartbeat,
    )

    rdir = engine.run_dir(run_id)
    bump_driver_progress(engine.project_dir, run_id)

    with run_lock(rdir), engine._open_store(run_id) as store:
        initial_run = store.get_run(run_id)
        if initial_run is None:
            raise ValueError(f"Run {run_id!r} not found")
        cfg = json.loads(initial_run.config_json or "{}")
        target_seconds = (
            float(resolve_patrol_seconds(cfg, project_dir=engine.project_dir))
            if seconds is None
            else float(seconds)
        )
        clamped = min(max(0.05, target_seconds), float(MAX_WAIT_SECONDS))
        if initial_run.status in TERMINAL_RUN_STATUSES or initial_run.status is RunStatus.ATTENTION:
            _set_waiter_lease(store, run_id, None)
            clear_waiter_heartbeat(rdir)
            return WaitOutcome(changed=False, terminal=True).to_payload()

        initial_cursor = initial_run.event_cursor
        initial_ready_agents = {
            t.task_id for t in store.list_tasks(run_id, kind=TaskKind.AGENT, statuses=(TaskStatus.READY,))
        }
        now = time.time()
        _set_waiter_lease(store, run_id, now + WAITER_HEARTBEAT_TTL_SECONDS)
        my_pid, _ = write_waiter_heartbeat(rdir, seconds=clamped, now=now)

    deadline = time.monotonic() + clamped
    last_refresh_mono = time.monotonic()
    cond = _run_condition(rdir)
    try:
        while True:
            with run_lock(rdir), engine._open_store(run_id) as store:
                outcome = _check_wait_iteration(engine, store, run_id, initial_cursor, initial_ready_agents)
                if outcome is not None:
                    return outcome.to_payload()
                now_mono = time.monotonic()
                if (now_mono - last_refresh_mono) >= WAITER_HEARTBEAT_REFRESH_SECONDS:
                    now_wall = time.time()
                    _set_waiter_lease(store, run_id, now_wall + WAITER_HEARTBEAT_TTL_SECONDS)
                    write_waiter_heartbeat(rdir, seconds=clamped, now=now_wall)
                    last_refresh_mono = now_mono

            remaining = deadline - time.monotonic()
            if remaining <= 0.0:
                from grove.runtime._activity import build_active_tasks_and_summary

                summary_lines: list[str] = []
                cur_headline: str | None = None
                cur_cfg: Mapping[str, Any] = cfg
                with run_lock(rdir), engine._open_store(run_id) as store:
                    cur_run = store.get_run(run_id)
                    if cur_run is not None:
                        cur_headline = cur_run.headline
                        cur_cfg = json.loads(cur_run.config_json or "{}")
                        _, summary_lines = build_active_tasks_and_summary(
                            store=store,
                            project_dir=engine.project_dir,
                            rdir=rdir,
                            run=cur_run,
                            tasks=store.list_tasks(run_id, statuses=(TaskStatus.READY, TaskStatus.RUNNING)),
                            now=time.time(),
                        )
                next_patrol = resolve_patrol_seconds(cur_cfg, project_dir=engine.project_dir)
                wait_cmd = build_wait_command(engine.project_dir, run_id, next_patrol)
                patrol_instruction = (
                    "RUN STILL ACTIVE (patrol window expired without a state change). "
                    "Inspect active_summary / headline to verify tasks are progressing healthily and print a concise "
                    "1-sentence semantic progress summary (never raw task IDs like t-0001). "
                    f"In a main session, re-arm background patrol via Bash(`{wait_cmd}`, run_in_background: true) "
                    "and immediately end your turn so the session stays idle for user chat; inside a grove-waiter "
                    f"subagent or fallback host, call grove_wait(run_id={run_id!r}, seconds={next_patrol}) again."
                )
                return WaitOutcome(
                    changed=False,
                    terminal=False,
                    active_summary=tuple(summary_lines),
                    headline=cur_headline,
                    instruction=patrol_instruction,
                ).to_payload()
            with cond:
                cond.wait(timeout=min(WAITER_IDLE_RECONCILE_SECONDS, remaining))
    finally:
        with run_lock(rdir), engine._open_store(run_id) as store:
            _set_waiter_lease(store, run_id, None)
            clear_waiter_heartbeat(rdir, pid=my_pid)


def _build_watch_spec_from_request(req: WatchRequest) -> WatchSpec | None:
    watch_map: dict[str, Any] = {}
    if req.until_regex:
        watch_map["until_regex"] = req.until_regex
    if req.fail_regex:
        watch_map["fail_regex"] = req.fail_regex
    if req.idle_timeout is not None:
        watch_map["idle_timeout"] = req.idle_timeout
    return WatchSpec.from_mapping(watch_map) if watch_map else None


def _kill_watched_job(scope: _WatchStoreScope, req: WatchRequest) -> dict[str, Any]:
    """Terminate an active ``subagent_watch`` job and release its resource leases."""
    if not req.job_id:
        raise ValueError("grove_watch with kill=True requires job_id")
    existing_job = scope.store.get_job(req.job_id)
    if existing_job is None or existing_job.run_id != req.run_id or existing_job.task_id != req.task_id:
        raise ValueError(f"Managed job {req.job_id!r} not found for task {req.task_id!r}")

    scope.engine.supervisor.terminate_job(existing_job)
    now = time.time()
    scope.res_pool.release_for_holder(run_id=req.run_id, holder_id=req.job_id)
    scope.store.release_leases_for_holder(req.run_id, req.job_id, released_at=now)

    log_tail = ""
    next_off = req.from_offset
    if existing_job.log_path and Path(existing_job.log_path).is_file():
        raw_bytes = Path(existing_job.log_path).read_bytes()
        next_off = max(req.from_offset, len(raw_bytes))
        log_tail = raw_bytes[req.from_offset :].decode("utf-8", errors="replace")

    killed_row = replace(
        existing_job,
        status=JobStatus.KILLED,
        term_reason=FailReason.KILLED,
        last_offset=next_off,
        finished_at=existing_job.finished_at or now,
    )
    scope.store.update_job(killed_row)
    return WatchOutcome(
        job_id=req.job_id,
        event=WatchEventKind.KILLED,
        terminal=True,
        next_offset=next_off,
        log_tail=log_tail,
        exit_code=killed_row.exit_code,
    ).to_payload()


def _resolve_watch_cwd(scope: _WatchStoreScope, raw_cwd: str | None) -> Path:
    if raw_cwd:
        raw_c = Path(raw_cwd)
        return raw_c.resolve() if raw_c.is_absolute() else (scope.engine.project_dir / raw_c).resolve()
    if scope.task.worktree_path and Path(scope.task.worktree_path).exists():
        return Path(scope.task.worktree_path)
    return scope.engine.project_dir


def _build_watched_child_env(
    scope: _WatchStoreScope,
    exec_cwd: Path,
    out_str: str,
    resource_env: Mapping[str, str],
    custom_env: Mapping[str, str] | None,
    loaded_method: LoadedMethod,
) -> dict[str, str]:
    """Assemble environment variables for a ``grove_watch`` child process."""
    run_cfg = scope.cfg.get("run") or {}
    ws_cfg = run_cfg.get("workspace") or {}
    ws_env_templates = ws_cfg.get("env") or {}
    editable_redir = bool(ws_cfg.get("python_editable_redirect", False))
    inputs = scope.cfg.get("inputs") or {}
    work_dir = scope.rdir / "work"
    task_dir = scope.rdir / "tasks" / scope.task.task_id
    method_dir_path = Path(scope.run.method_dir) if scope.run.method_dir else scope.engine.project_dir

    try:
        method_dir_path = loaded_method.method_dir
        method_env = loaded_method.resolve_env(
            inputs=inputs,
            project_dir=scope.engine.project_dir,
            run_dir=scope.rdir,
            work_dir=work_dir,
            task_workdir=exec_cwd,
        )
    except Exception:
        method_env = dict(scope.cfg.get("env") or {})

    ws_rendered_env = render_env_templates(
        ws_env_templates,
        inputs=inputs,
        project_dir=scope.engine.project_dir,
        method_dir=method_dir_path,
        run_dir=scope.rdir,
        work_dir=work_dir,
        task_workdir=exec_cwd,
    )

    child_env: dict[str, str] = {
        **os.environ,
        **method_env,
        **ws_rendered_env,
        **dict(resource_env),
        **dict(custom_env or {}),
        "GROVE_RUN_ID": scope.run.run_id,
        "GROVE_TASK_ID": scope.task.task_id,
        "GROVE_DISPATCH": str(max(1, scope.task.dispatch_count)),
        "GROVE_TASK_DIR": str(task_dir),
        "GROVE_RUN_DIR": str(scope.rdir),
        "GROVE_WORK_DIR": str(work_dir),
        "GROVE_METHOD_DIR": str(method_dir_path),
        "GROVE_PROJECT_DIR": str(scope.engine.project_dir),
        "GROVE_PYTHON": sys.executable,
        "GROVE_OUTPUT_JSON": out_str,
        "OUTPUT_JSON": out_str,
    }
    if scope.task.worktree_path:
        child_env["GROVE_WORK_TREE"] = scope.task.worktree_path
        if editable_redir:
            child_env["PYTHONPATH"] = build_worktree_pythonpath(
                Path(scope.task.worktree_path),
                existing_pythonpath=child_env.get("PYTHONPATH", ""),
                python_editable_redirect=True,
            )
    return child_env


def _spawn_watched_job(scope: _WatchStoreScope, req: WatchRequest, watch_spec: WatchSpec | None) -> JobRow:
    """Reserve, spawn, and record a new ``subagent_watch`` child process."""
    if not req.argv:
        raise ValueError("grove_watch requires either 'argv' (to spawn) or 'job_id' (to continue/kill)")
    if scope.run.status in TERMINAL_RUN_STATUSES:
        raise ValueError(
            f"Cannot spawn watched child process: run {req.run_id!r} is in terminal state {str(scope.run.status)!r}"
        )
    if scope.task.status is not TaskStatus.RUNNING:
        raise ValueError(
            f"Cannot spawn watched child process: task {req.task_id!r} is "
            f"{str(scope.task.status)!r} (expected 'running')"
        )

    new_jid = scope.store.next_job_id(req.run_id, req.task_id)
    exec_cwd = _resolve_watch_cwd(scope, req.cwd)
    loaded = scope.engine._load_run_method(scope.run)
    argv = loaded.instance.adapt_watch_argv(
        list(req.argv),
        task_name=scope.task.name,
        meta=json.loads(scope.task.meta_json),
        work_dir=scope.rdir / "work",
        cwd=exec_cwd,
    )
    jobs_dir = scope.rdir / "jobs"
    jobs_dir.mkdir(parents=True, exist_ok=True)
    (scope.rdir / "tasks" / req.task_id).mkdir(parents=True, exist_ok=True)

    log_p = jobs_dir / f"{new_jid}.log"
    hb_p = jobs_dir / f"{new_jid}.hb"
    exit_p = jobs_dir / f"{new_jid}.exit.json"
    out_p = jobs_dir / f"{new_jid}.output.json"
    out_str = str(out_p)
    resolved_argv = [
        str(a)
        .replace("$GROVE_OUTPUT_JSON", out_str)
        .replace("$OUTPUT_JSON", out_str)
        .replace("$GROVE_PYTHON", sys.executable)
        for a in argv
    ]

    resource_env: dict[str, str] = {}
    with scope.store.transaction():
        if req.resources:
            acquired = scope.res_pool.try_acquire(
                run_id=req.run_id,
                holder_kind="job",
                holder_id=new_jid,
                requests=req.resources,
            )
            if acquired is None:
                raise RuntimeError(f"Requested resources {dict(req.resources)!r} are currently unavailable")
            _, resource_env = acquired
        scope.store.insert_job(
            JobRow(
                job_id=new_jid,
                run_id=req.run_id,
                task_id=req.task_id,
                status=JobStatus.STARTING,
                argv_json=json.dumps(resolved_argv, ensure_ascii=False),
                cwd=str(exec_cwd),
                origin=SUBAGENT_WATCH_ORIGIN,
                resources_json=json.dumps(dict(req.resources or {}), ensure_ascii=False),
                log_path=str(log_p),
                hb_path=str(hb_p),
                exit_path=str(exit_p),
                output_json_path=out_str,
                started_at=time.time(),
            )
        )

    child_env = _build_watched_child_env(scope, exec_cwd, out_str, resource_env, req.env, loaded)
    spawn_watch = replace(watch_spec, until_regex=()) if watch_spec is not None else None
    try:
        spawned = scope.engine.supervisor.spawn_job(
            job_id=new_jid,
            run_id=req.run_id,
            task_id=req.task_id,
            argv=resolved_argv,
            cwd=exec_cwd,
            env=child_env,
            log_path=log_p,
            hb_path=hb_p,
            exit_path=exit_p,
            output_json_path=out_p,
            watch=spawn_watch,
            timeout_seconds=None,
        )
    except BaseException:
        with scope.store.transaction():
            scope.store.delete_job(new_jid)
            if req.resources:
                scope.res_pool.release_for_holder(run_id=req.run_id, holder_id=new_jid)
                scope.store.release_leases_for_holder(req.run_id, new_jid, released_at=time.time())
        raise

    target_job = replace(
        spawned,
        origin=SUBAGENT_WATCH_ORIGIN,
        resources_json=json.dumps(dict(req.resources or {})),
    )
    scope.store.replace_job(target_job)
    return target_job


def _touch_task_dispatch_activity(store: SQLiteStore, run_id: str, task_id: str) -> None:
    now = time.time()
    for disp in store.list_dispatches(run_id, task_id=task_id):
        if disp.status is DispatchStatus.RUNNING:
            store.touch_dispatch_activity(run_id, task_id, disp.dispatch, now=now)


def watch_subprocess_locked(engine: Any, req: WatchRequest) -> dict[str, Any]:
    """``grove_watch``: spawn, stream-monitor by byte cursor, or terminate a detached managed child process."""
    if req.from_offset < 0:
        raise ValueError(f"from_offset must be >= 0, got {req.from_offset}")
    window_seconds = min(max(0.05, float(req.timeout)), float(MAX_WAIT_SECONDS))
    watch_spec = _build_watch_spec_from_request(req)
    rdir = engine.run_dir(req.run_id)

    with engine._open_store(req.run_id) as store:
        run = store.get_run(req.run_id)
        if run is None:
            raise ValueError(f"Run {req.run_id!r} not found")
        task = store.get_task(req.run_id, req.task_id)
        if task is None:
            raise ValueError(f"Task {req.task_id!r} not found in run {req.run_id!r}")

        cfg = json.loads(run.config_json or "{}")
        res_pool = engine._make_resource_pool(store, ((cfg.get("run") or {}).get("resources")) or {})
        scope = _WatchStoreScope(
            engine=engine,
            store=store,
            res_pool=res_pool,
            run=run,
            task=task,
            rdir=rdir,
            cfg=cfg,
        )

        _touch_task_dispatch_activity(store, req.run_id, req.task_id)

        if req.kill:
            return _kill_watched_job(scope, req)

        if req.job_id is None:
            target_job = _spawn_watched_job(scope, req, watch_spec)
        else:
            found = store.get_job(req.job_id)
            if found is None or found.run_id != req.run_id or found.task_id != req.task_id:
                raise ValueError(f"Managed job {req.job_id!r} not found for task {req.task_id!r}")
            target_job = found

        req.held.suspend()
        try:
            outcome = engine.supervisor.watch_job(
                target_job,
                from_offset=req.from_offset,
                watch=watch_spec,
                window_seconds=window_seconds,
            )
        finally:
            req.held.resume()

        _touch_task_dispatch_activity(store, req.run_id, req.task_id)
        reconciled = replace(engine.supervisor.inspect_job(target_job), last_offset=outcome.next_offset)
        store.update_job(reconciled)
        if reconciled.status not in ACTIVE_JOB_STATUSES:
            res_pool.release_for_holder(run_id=req.run_id, holder_id=reconciled.job_id)
            store.release_leases_for_holder(
                req.run_id,
                reconciled.job_id,
                released_at=reconciled.finished_at or time.time(),
            )
        return outcome.to_payload()
