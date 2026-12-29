"""Dispatch stepping, task completion, note injection, status queries, and stop control for ``RuntimeEngine``."""

from __future__ import annotations

import json
import random
import time
from collections.abc import Mapping, Sequence
from dataclasses import replace
from pathlib import Path
from typing import Any

from grove.api import RunPaths
from grove.runtime._activity import build_active_tasks_and_summary
from grove.runtime._contracts import (
    PanelValidationIssue,
    ProcessSupervisorProtocol,
    ResourcePoolProtocol,
    RunRow,
)
from grove.runtime._engine_context import (
    _DeliveryContext,
    _format_apply_command,
    _StoreCommitQuery,
    _StoreTaskQuery,
    append_run_logs,
    compute_and_apply_metrics,
    sync_project_registry,
    write_stall_state,
)
from grove.runtime._engine_launch import prune_worktrees_safely
from grove.runtime.baseline import read_baseline
from grove.runtime.driver import bump_driver_progress, mark_driver_yielded
from grove.runtime.loader import parse_method_manifest, resolve_method_dir
from grove.runtime.notes import enqueue_user_note
from grove.runtime.schedule import (
    acquire_waiter_lease_if_needed,
    claim_agent_dispatches,
    reclaim_exited_agents,
    validate_and_record_done,
)
from grove.runtime.store import SQLiteStore, write_json_atomic
from grove.runtime.waiter import (
    build_wait_command,
    clear_waiter_heartbeat,
    is_waiter_alive,
    resolve_patrol_seconds,
)
from grove.spec import (
    TERMINAL_RUN_STATUSES,
    DispatchStatus,
    FailReason,
    JobStatus,
    RunStatus,
    TaskKind,
    TaskStatus,
)


def _build_next_step_instruction(
    run_id: str,
    status: RunStatus,
    dispatches: Sequence[Mapping[str, Any]],
    *,
    wait_needed: bool,
    waiter_alive: bool,
    wait_command: str,
    patrol_seconds: int,
    has_attention: bool,
) -> str:
    """In-band continuation directive placed at the end of ``grove_next`` responses."""
    if status in TERMINAL_RUN_STATUSES:
        return (
            "Run reached a terminal state. Print the short completion summary "
            "(including apply_command if present) and stop."
        )
    if status is RunStatus.ATTENTION or has_attention:
        return f"Run {run_id!r} needs user attention. Report the attention message to the user and pause."
    patrol_clause = (
        f"background patrol is already active (seconds={patrol_seconds}); end your response immediately "
        "so the main session stays idle for user chat."
        if waiter_alive
        else (
            f"launch background patrol via Bash(`{wait_command}`, run_in_background: true) "
            f"(patrol window seconds={patrol_seconds}; NEVER block the main session on foreground grove_wait), "
            "then end your response immediately so the main session stays idle for user chat."
        )
    )
    if dispatches:
        return (
            "Briefly report the semantic progress update (headline / display_title, never raw t-xxxx IDs), launch "
            f"all {len(dispatches)} dispatched task(s) in parallel in the background, then {patrol_clause}"
        )
    if wait_needed:
        return (
            f"Run {run_id!r} is active ({status}). Briefly report current progress from headline / active_summary "
            f"(using semantic titles, never raw t-xxxx IDs), then {patrol_clause}"
        )
    return f"Call grove_next(run_id={run_id!r}) again to check for newly ready work or terminal status."


def next_step_locked(engine: Any, target_id: str, *, exited: Sequence[str] = ()) -> dict[str, Any]:
    """``grove_next`` body; callers hold the run lock."""
    bump_driver_progress(engine.project_dir, target_id)
    rdir = engine.run_dir(target_id)
    if exited:
        with engine._open_store(target_id) as store:
            run_pre = store.get_run(target_id)
            if run_pre is not None and run_pre.status not in TERMINAL_RUN_STATUSES:
                cfg_pre = json.loads(run_pre.config_json or "{}")
                pool_cfgs = (cfg_pre.get("run") or {}).get("resources") or {}
                reclaim_exited_agents(
                    store=store,
                    supervisor=engine.supervisor,
                    resource_pool=engine._make_resource_pool(store, pool_cfgs),
                    run_id=target_id,
                    exited=exited,
                )
            for exited_id in exited:
                engine._drop_hook_bindings(run_id=target_id, task_id=exited_id)

    engine.advance(target_id)
    with engine._open_store(target_id) as store:
        run = store.get_run(target_id)
        assert run is not None
        cfg = json.loads(run.config_json or "{}")
        run_cfg = cfg.get("run") or {}
        res_pool = engine._make_resource_pool(store, run_cfg.get("resources") or {})
        dispatches = claim_agent_dispatches(
            store=store,
            workspace=engine.workspace,
            supervisor=engine.supervisor,
            resource_pool=res_pool,
            project_dir=engine.project_dir,
            run_dir=rdir,
            work_dir=rdir / "work",
            run=run,
            max_parallel=int(run_cfg.get("max_parallel", 1)),
            inputs=cfg.get("inputs") or {},
            base_env=cfg.get("env") or {},
            workspace_cfg=run_cfg.get("workspace") or {},
        )
        spawn_waiter = acquire_waiter_lease_if_needed(store=store, run_id=target_id)

        latest_run = store.get_run(target_id)
        assert latest_run is not None
        emitted_headline = latest_run.pending_headline
        if emitted_headline is not None:
            latest_run.pending_headline = None
            store.update_run(latest_run)

        active_tasks = store.list_tasks(target_id, statuses=(TaskStatus.READY, TaskStatus.RUNNING))
        active_jobs = store.list_jobs(target_id, origin="script", active_only=True)
        _, summary_lines = build_active_tasks_and_summary(
            store=store,
            project_dir=engine.project_dir,
            rdir=rdir,
            run=latest_run,
            tasks=active_tasks,
            now=time.time(),
        )
        wait_needed = latest_run.status in (RunStatus.RUNNING, RunStatus.STALLED) and (
            bool(dispatches)
            or bool(active_tasks)
            or bool(active_jobs)
            or latest_run.status is RunStatus.STALLED
        )
        patrol_seconds = resolve_patrol_seconds(cfg, project_dir=engine.project_dir)
        wait_cmd = build_wait_command(engine.project_dir, target_id, patrol_seconds)
        waiter_alive = is_waiter_alive(rdir)

        result: dict[str, Any] = {
            "run_id": target_id,
            "status": str(latest_run.status),
            "dispatch": dispatches,
            "spawn_waiter": spawn_waiter,
            "wait_needed": wait_needed,
            "waiter_alive": waiter_alive,
            "patrol_seconds": patrol_seconds,
        }
        if wait_needed:
            result["wait_command"] = wait_cmd
        if emitted_headline:
            result["headline"] = emitted_headline
        if summary_lines:
            result["active_summary"] = summary_lines
        if latest_run.status is RunStatus.ATTENTION and latest_run.attention_message:
            result["attention"] = latest_run.attention_message
        if latest_run.status in TERMINAL_RUN_STATUSES:
            fin_payload: dict[str, Any] = {
                "status": str(latest_run.status),
                "reason": latest_run.finish_reason or str(latest_run.status),
                "summary": latest_run.finish_summary or "",
                "summary_md": str(rdir / "summary.md"),
                "archive_html": str(rdir / "run-page.html"),
            }
            if latest_run.finish_task_id:
                fin_payload["task_id"] = latest_run.finish_task_id
                fin_payload["apply_command"] = _format_apply_command(target_id, latest_run.finish_task_id)
            result["finished"] = fin_payload
        result["instruction"] = _build_next_step_instruction(
            target_id,
            latest_run.status,
            dispatches,
            wait_needed=wait_needed,
            waiter_alive=waiter_alive,
            wait_command=wait_cmd,
            patrol_seconds=patrol_seconds,
            has_attention=bool(latest_run.attention_message),
        )
        return result


def complete_task_locked(
    engine: Any,
    run_id: str,
    task_id: str,
    dispatch: int,
    *,
    status: str,
    summary: str,
) -> dict[str, Any]:
    """``grove_done`` body; callers hold the run lock."""
    rdir = engine.run_dir(run_id)
    with engine._open_store(run_id) as store:
        run = store.get_run(run_id)
        if run is None:
            raise ValueError(f"Run {run_id!r} not found")
        if run.status in TERMINAL_RUN_STATUSES:
            raise ValueError(f"Run {run_id!r} is already in terminal state {str(run.status)!r}")

        cfg = json.loads(run.config_json or "{}")
        run_cfg = cfg.get("run") or {}
        mounts = tuple((run_cfg.get("workspace") or {}).get("mounts") or ())
        res_pool = engine._make_resource_pool(store, run_cfg.get("resources") or {})
        validate_and_record_done(
            store=store,
            workspace=engine.workspace,
            supervisor=engine.supervisor,
            resource_pool=res_pool,
            project_dir=engine.project_dir,
            run_dir=rdir,
            run=run,
            task_id=task_id,
            dispatch=int(dispatch),
            status=status,
            summary=summary,
            mounts=mounts,
        )

    engine._drop_hook_bindings(run_id=run_id, task_id=task_id)
    updated_run = engine.advance(run_id)
    with engine._open_store(run_id) as store:
        updated_task = store.get_task(run_id, task_id)
        t_status = str(updated_task.status) if updated_task is not None else "unknown"
    return {
        "ok": True,
        "run_id": run_id,
        "task_id": task_id,
        "dispatch": int(dispatch),
        "task_status": t_status,
        "run_status": str(updated_run.status),
    }


def add_note_locked(engine: Any, run_id: str, text: str) -> dict[str, Any]:
    """``grove_note`` body; callers hold the run lock."""
    rdir = engine.run_dir(run_id)
    with engine._open_store(run_id) as store:
        run = store.get_run(run_id)
        if run is None:
            raise ValueError(f"Run {run_id!r} not found")
        loaded = engine._load_run_method(run)
        with store.transaction():
            ev_row = enqueue_user_note(store, run, notes_policy=loaded.notes, text=text)
            if run.status is RunStatus.STALLED:
                run.status = RunStatus.RUNNING
                run.updated_at = time.time()
                store.update_run(run)
                write_stall_state(rdir, retries=0, wake_at=None, delay=0.0)

    updated = engine.advance(run_id)
    return {
        "ok": True,
        "run_id": run_id,
        "event_seq": ev_row.seq,
        "status": str(updated.status),
    }


def _resolve_notes_policy(project_dir: Path, run: RunRow) -> str:
    try:
        mdir = (
            Path(run.method_dir)
            if run.method_dir and (Path(run.method_dir) / "method.yml").is_file()
            else resolve_method_dir(project_dir, run.method_name)
        )
        return str(parse_method_manifest(mdir)["notes"])
    except Exception:
        return "accept"


def get_status_locked(engine: Any, target_id: str) -> dict[str, Any]:
    """``grove_status`` body; callers hold the run lock."""
    rdir = engine.run_dir(target_id)
    with engine._open_store(target_id) as store:
        pre = store.get_run(target_id)
        if pre is None:
            raise ValueError(f"Run {target_id!r} not found")
        is_live = pre.status not in TERMINAL_RUN_STATUSES

    if is_live:
        engine.advance(target_id)

    with engine._open_store(target_id) as store:
        run = store.get_run(target_id)
        assert run is not None
        eval_now = run.finished_at if run.finished_at is not None else time.time()
        metrics = engine.budget.compute_metrics(
            created_at=run.created_at,
            now=eval_now,
            dispatches=store.list_dispatches(target_id),
            jobs=store.list_jobs(target_id),
            leases=store.list_leases(target_id),
        )
        all_tasks = store.list_tasks(target_id)
        counts: dict[str, int] = {s.value: 0 for s in TaskStatus}
        counts["total"] = len(all_tasks)
        for t in all_tasks:
            counts[str(t.status)] = counts.get(str(t.status), 0) + 1
        active_tasks_payload, active_summary = build_active_tasks_and_summary(
            store=store,
            project_dir=engine.project_dir,
            rdir=rdir,
            run=run,
            tasks=all_tasks,
            now=eval_now,
        )

        run_cfg_dict = json.loads(run.config_json or "{}")
        return {
            "run_id": run.run_id,
            "method": run.method_name,
            "notes_policy": _resolve_notes_policy(engine.project_dir, run),
            "status": str(run.status),
            "headline": run.headline,
            "dashboard_url": run.dashboard_url,
            "event_cursor": run.event_cursor,
            "patrol_seconds": resolve_patrol_seconds(run_cfg_dict, project_dir=engine.project_dir),
            "waiter_alive": is_waiter_alive(rdir),
            "finish_reason": run.finish_reason,
            "finish_summary": run.finish_summary,
            "finish_task_id": run.finish_task_id,
            "apply_command": _format_apply_command(run.run_id, run.finish_task_id),
            "attention_message": run.attention_message,
            "metrics": metrics.to_dict(),
            "task_counts": counts,
            "active_tasks": active_tasks_payload,
            "active_summary": active_summary,
            "state": json.loads(run.state_json or "{}"),
        }


def _kill_active_jobs(
    supervisor: ProcessSupervisorProtocol,
    store: SQLiteStore,
    res_pool: ResourcePoolProtocol,
    run_id: str,
    now: float,
) -> bool:
    """Terminate all active jobs of ``run_id`` and release their leases; return True if any existed."""
    active_jobs = store.list_jobs(run_id, active_only=True)
    for active_job in active_jobs:
        supervisor.terminate_job(active_job)
        store.update_job(
            replace(
                active_job,
                status=JobStatus.KILLED,
                term_reason=FailReason.KILLED,
                finished_at=now,
            )
        )
        res_pool.release_for_holder(run_id=run_id, holder_id=active_job.job_id)
        store.release_leases_for_holder(run_id, active_job.job_id, released_at=now)
    return bool(active_jobs)


def _run_stop_on_finish(
    engine: Any,
    store: SQLiteStore,
    run: RunRow,
    rdir: Path,
    cfg: Mapping[str, Any],
) -> tuple[tuple[list[dict[str, Any]], list[PanelValidationIssue]] | None, list[str]]:
    """Invoke ``Method.on_finish(ctx, 'stopped')`` best-effort inside the stop transaction."""
    try:
        loaded = engine._load_run_method(run)
        ctx = _DeliveryContext(
            wall_seconds=run.wall_seconds,
            state=json.loads(run.state_json or "{}"),
            inputs=cfg.get("inputs") or {},
            env=cfg.get("env") or {},
            paths=RunPaths(
                run_dir=rdir,
                work_dir=rdir / "work",
                method_dir=loaded.method_dir,
                project_dir=engine.project_dir,
            ),
            tasks=_StoreTaskQuery(store, run.run_id, rdir),
            commits=_StoreCommitQuery(store, run.run_id),
            rng=random.Random(f"{run.seed}:stop"),
            panel_validator=engine.panel_validator,
            baseline=read_baseline(rdir),
        )
        try:
            loaded.instance.on_finish(ctx, "stopped")
        except BaseException as fin_exc:
            ctx.log(f"[on_finish_error] {type(fin_exc).__name__}: {fin_exc}")
        run.state_json = json.dumps(ctx.state, ensure_ascii=False)
        if ctx._latest_headline is not None:
            run.headline = ctx._latest_headline
        if ctx._notified_headline is not None:
            run.pending_headline = ctx._notified_headline
        return ctx._published_payload, list(ctx._logs)
    except Exception:
        return None, []


def control_run_locked(engine: Any, run_id: str, *, action: str = "stop", jobs: str) -> dict[str, Any]:
    """``grove_control`` body; callers hold the run lock."""
    rdir = engine.run_dir(run_id)
    now = time.time()
    pending_views: tuple[list[dict[str, Any]], list[PanelValidationIssue]] | None = None
    pending_logs: list[str] = []
    cursor_seq = 0

    with engine._open_store(run_id) as store:
        run = store.get_run(run_id)
        if run is None:
            raise ValueError(f"Run {run_id!r} not found")
        if action == "yield":
            mark_driver_yielded(engine.project_dir, run_id)
            return {
                "run_id": run_id,
                "status": str(run.status),
                "action": "yield",
                "yielded": True,
                "jobs_policy": jobs,
            }
        cfg = json.loads(run.config_json or "{}")
        res_pool = engine._make_resource_pool(store, ((cfg.get("run") or {}).get("resources")) or {})

        if run.status in TERMINAL_RUN_STATUSES:
            if run.status is RunStatus.STOPPED and jobs == "kill" and _kill_active_jobs(
                engine.supervisor, store, res_pool, run_id, now
            ):
                for task in store.list_tasks(run_id, statuses=(TaskStatus.READY, TaskStatus.RUNNING)):
                    store.update_task(replace(task, status=TaskStatus.CANCELLED, finished_at=now))
                prune_worktrees_safely(engine.workspace, engine.project_dir, store, run_id)
            clear_waiter_heartbeat(rdir)
            return {"run_id": run_id, "status": str(run.status), "jobs_policy": jobs}

        if jobs == "kill":
            _kill_active_jobs(engine.supervisor, store, res_pool, run_id, now)

        with store.transaction():
            for disp in store.list_dispatches(run_id):
                if disp.status is DispatchStatus.RUNNING:
                    store.update_dispatch(
                        replace(
                            disp,
                            status=DispatchStatus.CANCELLED,
                            finished_at=now,
                            duration_seconds=max(0.0, now - disp.started_at),
                        )
                    )

            for task in store.list_tasks(run_id, statuses=(TaskStatus.READY, TaskStatus.RUNNING)):
                if task.kind is TaskKind.SCRIPT and task.status is TaskStatus.RUNNING and jobs == "wait":
                    continue
                store.update_task(replace(task, status=TaskStatus.CANCELLED, finished_at=now))

            compute_and_apply_metrics(engine.budget, store, run, now)
            pending_views, pending_logs = _run_stop_on_finish(engine, store, run, rdir, cfg)
            run.status = RunStatus.STOPPED
            run.finish_reason = "stopped"
            run.finished_at = now
            run.updated_at = now
            run.waiter_lease_until = None
            cursor_seq = run.event_cursor
            store.update_run(run)

        if jobs == "kill":
            prune_worktrees_safely(engine.workspace, engine.project_dir, store, run_id)
        sync_project_registry(engine.project_dir, run, cfg)

    if pending_views is not None:
        valid_panels, issues = pending_views
        write_json_atomic(
            rdir / "views.json",
            {
                "run_id": run_id,
                "updated_at": now,
                "panels": valid_panels,
                "issues": [iss.to_dict() for iss in issues],
            },
        )
    if pending_logs:
        append_run_logs(rdir, cursor_seq, pending_logs)

    clear_waiter_heartbeat(rdir)
    engine._drop_hook_bindings(run_id=run_id)
    engine._release_guard_sentinel()
    engine.exporter.export_run_archive(rdir)
    return {"run_id": run_id, "status": str(RunStatus.STOPPED), "jobs_policy": jobs}
