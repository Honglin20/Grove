"""Run catalog, method preparation, creation, and resumption helpers for ``RuntimeEngine``."""

from __future__ import annotations

import json
import os
import secrets
import sqlite3
import time
from collections.abc import Mapping, Sequence
from dataclasses import replace
from pathlib import Path
from typing import Any

from grove.runtime._contracts import AgentRefreshResult, RunRow
from grove.runtime._engine_context import (
    DEFAULT_GIT_EXCLUDES,
    ActiveRunExistsError,
    _is_git_repo,
    compute_and_apply_metrics,
    write_stall_state,
)
from grove.runtime._engine_launch import prune_worktrees_safely
from grove.runtime.baseline import resolve_configured_baseline, write_baseline
from grove.runtime.loader import (
    LoadedMethod,
    ProjectConfig,
    _builtin_methods_root,
    discover_available_methods,
    load_project_config,
    parse_method_manifest,
    resolve_method_dir,
)
from grove.runtime.locks import project_lock
from grove.runtime.store import SQLiteStore, write_json_atomic
from grove.spec import (
    ACTIVE_JOB_STATUSES,
    RESUMABLE_RUN_STATUSES,
    TERMINAL_RUN_STATUSES,
    DispatchStatus,
    EventKind,
    FailReason,
    RunStatus,
    TaskKind,
    TaskStatus,
)


def list_resumable_runs(runs_root: Path) -> list[RunRow]:
    """Return every non-terminal run of this project (newest first)."""
    active: list[tuple[float, RunRow]] = []
    if not runs_root.is_dir():
        return []
    for child in sorted(runs_root.iterdir()):
        db_file = child / "grove.db"
        if not db_file.is_file():
            continue
        try:
            with SQLiteStore(db_file) as st:
                row = st.get_run(child.name)
        except sqlite3.Error:
            continue
        if row is not None and row.status in RESUMABLE_RUN_STATUSES:
            active.append((row.updated_at, row))
    active.sort(key=lambda item: item[0], reverse=True)
    return [row for _, row in active]


def _reconcile_terminal_run_jobs(engine: Any, st: SQLiteStore, row: RunRow, now: float) -> bool:
    """Reconcile lingering background jobs of a terminal run; return True if any job is still alive."""
    live_jobs = st.list_jobs(row.run_id, active_only=True)
    if not live_jobs:
        return False
    cfg = json.loads(row.config_json or "{}")
    res_pool = engine._make_resource_pool(st, (cfg.get("run") or {}).get("resources") or {})
    still_alive = False
    reconciled_any = False
    for job_row in live_jobs:
        inspected = engine.supervisor.inspect_job(job_row)
        if inspected != job_row:
            st.update_job(inspected)
        if inspected.status in ACTIVE_JOB_STATUSES:
            still_alive = True
        else:
            reconciled_any = True
            res_pool.release_for_holder(run_id=row.run_id, holder_id=inspected.job_id)
            st.release_leases_for_holder(row.run_id, inspected.job_id, released_at=inspected.finished_at or now)
            t_row = st.get_task(row.run_id, inspected.task_id)
            if t_row is not None and t_row.status is TaskStatus.RUNNING:
                st.update_task(
                    replace(t_row, status=TaskStatus.CANCELLED, finished_at=inspected.finished_at or now)
                )
    if reconciled_any and not still_alive:
        prune_worktrees_safely(engine.workspace, engine.project_dir, st, row.run_id)
    return still_alive


def require_idle_project(engine: Any) -> None:
    """Call under ``project_lock`` before replacing roles or creating a run."""
    active = list_resumable_runs(engine.runs_root)
    if active:
        raise ActiveRunExistsError(active[0].run_id, str(active[0].status))
    if not engine.runs_root.is_dir():
        return
    now = time.time()
    for child in sorted(engine.runs_root.iterdir(), reverse=True):
        db_file = child / "grove.db"
        if not db_file.is_file():
            continue
        try:
            with SQLiteStore(db_file) as st:
                row = st.get_run(child.name)
                if row is None or row.status not in TERMINAL_RUN_STATUSES:
                    continue
                if _reconcile_terminal_run_jobs(engine, st, row, now):
                    raise ActiveRunExistsError(row.run_id, "stopping")
        except sqlite3.Error:
            continue


def _catalog_entry_for_method(mdir: Path, source: str) -> dict[str, Any]:
    """Build one ``list_methods`` catalog item, tolerating malformed manifests."""
    try:
        manifest = parse_method_manifest(mdir)
    except Exception as exc:
        return {
            "name": mdir.name,
            "source": source,
            "description": f"[invalid manifest: {exc}]",
            "when_to_use": [],
            "constraints": [],
            "recommended_max_parallel": "",
            "notes_policy": "reject",
            "required_inputs": [],
            "agents_count": 0,
        }

    req_inputs = [
        k for k, spec in manifest["inputs_schema"].items() if "ask" in spec and "default" not in spec
    ]
    return {
        "name": manifest["name"],
        "source": source,
        "description": manifest["description"],
        "when_to_use": list(manifest.get("when_to_use") or ()),
        "constraints": list(manifest.get("constraints") or ()),
        "recommended_max_parallel": manifest.get("recommended_max_parallel") or "",
        "notes_policy": str(manifest["notes"]),
        "required_inputs": req_inputs,
        "agents_count": len(manifest["agent_files"]),
    }


def list_methods(engine: Any) -> dict[str, Any]:
    """Read-only catalog of all visible built-in and project-local methods."""
    proj_methods_root = (engine.project_dir / "methods").resolve()
    builtin_root = _builtin_methods_root().resolve()
    items: list[dict[str, Any]] = []
    for mdir in discover_available_methods(engine.project_dir):
        resolved_mdir = mdir.resolve()
        source = (
            "builtin"
            if resolved_mdir.is_relative_to(builtin_root)
            else ("project" if resolved_mdir.is_relative_to(proj_methods_root) else "builtin")
        )
        items.append(_catalog_entry_for_method(mdir, source))

    active = list_resumable_runs(engine.runs_root)
    active_info = (
        {"run_id": active[0].run_id, "method": active[0].method_name, "status": str(active[0].status)}
        if active
        else None
    )
    return {"methods": items, "active_run": active_info}


def _compute_concurrency_hint(manifest: Mapping[str, Any], existing: Mapping[str, Any] | None) -> str:
    """Advise raising ``run.max_parallel`` when a method concurrency input exceeds ``max_parallel``."""
    cur_max_parallel = int(((existing or {}).get("run") or {}).get("max_parallel", 1))
    existing_inputs = ((existing or {}).get("inputs") or {}) if isinstance(existing, Mapping) else {}
    for param_name, spec in manifest["inputs_schema"].items():
        raw_cfg_val = existing_inputs.get(param_name) if isinstance(existing_inputs, Mapping) else None
        is_cfg_int = isinstance(raw_cfg_val, int) and not isinstance(raw_cfg_val, bool)
        eff_val = raw_cfg_val if is_cfg_int else spec.get("default")
        if (
            any(tok in param_name for tok in ("concurrent", "concurrency", "parallel", "batch"))
            and isinstance(eff_val, int)
            and not isinstance(eff_val, bool)
            and eff_val > cur_max_parallel
        ):
            return (
                f"Input {param_name!r} is {eff_val} while run.max_parallel is {cur_max_parallel}; "
                f"consider setting run.max_parallel: {eff_val} in grove.yml "
                f"to dispatch worker agents concurrently."
            )
    return ""


def prepare_method(engine: Any, method: str | None = None) -> dict[str, Any]:
    """List available methods when ``method`` is omitted, or compile native roles and describe ``method``."""
    if method is None or not str(method).strip():
        return list_methods(engine)

    with project_lock(engine.project_dir):
        require_idle_project(engine)
        manifest = parse_method_manifest(resolve_method_dir(engine.project_dir, method))
        existing: dict[str, Any] | None = None
        existing_error: str | None = None
        if (engine.project_dir / "grove.yml").is_file():
            try:
                existing = load_project_config(engine.project_dir).to_dict()
                existing.pop("project_dir", None)
            except Exception as exc:
                existing_error = str(exc)
        refresh = engine._refresh_agents(manifest["name"], manifest["agent_files"])
        concurrency_hint = _compute_concurrency_hint(manifest, existing)

        payload: dict[str, Any] = {
            "method": manifest["name"],
            "description": manifest["description"],
            "when_to_use": list(manifest.get("when_to_use") or ()),
            "constraints": list(manifest.get("constraints") or ()),
            "recommended_max_parallel": manifest.get("recommended_max_parallel") or "",
            "notes_policy": str(manifest["notes"]),
            "inputs_schema": {k: dict(v) for k, v in manifest["inputs_schema"].items()},
            "existing_config": existing,
            "agents": list(refresh.agents),
            "agents_refreshed": refresh.changed,
            "confirmation_required": True,
        }
        if existing_error is not None:
            payload["existing_config_error"] = existing_error
        if concurrency_hint:
            payload["concurrency_hint"] = concurrency_hint
        return payload


def refresh_declared_pools(
    project_dir: Path,
    run_cfg: dict[str, Any],
    *,
    method_dir: str,
    method_name: str = "",
) -> bool:
    """Refresh ``run_cfg['resources']`` from current ``grove.yml`` when targeting the same method."""
    return _refresh_runtime_knobs_from_project(
        project_dir,
        {"run": run_cfg},
        method_dir=method_dir,
        method_name=method_name,
        pools_only=True,
    )


def _refresh_runtime_knobs_from_project(
    project_dir: Path,
    cfg: dict[str, Any],
    *,
    method_dir: str,
    method_name: str = "",
    pools_only: bool = False,
) -> bool:
    """Sync mutable runtime knobs (resources, budget, max_parallel, idle timeout, output) from ``grove.yml``."""
    try:
        proj_cfg = load_project_config(project_dir)
        current_dir = resolve_method_dir(project_dir, proj_cfg.method_ref)
    except Exception:
        return False
    same_dir = bool(method_dir) and os.path.normcase(str(current_dir)) == os.path.normcase(
        str(Path(method_dir).resolve())
    )
    same_name = False
    if not same_dir and method_name:
        try:
            same_name = parse_method_manifest(current_dir)["name"] == method_name
        except Exception:
            same_name = False
    if not same_dir and not same_name:
        return False
    run_cfg = cfg.setdefault("run", {})
    run_cfg["resources"] = dict(proj_cfg.resources or {})
    if not pools_only:
        run_cfg["budget"] = dict(proj_cfg.budget or {})
        run_cfg["max_parallel"] = int(proj_cfg.max_parallel)
        if proj_cfg.agent_idle_timeout is not None:
            run_cfg["agent_idle_timeout"] = proj_cfg.agent_idle_timeout
        if proj_cfg.patrol_interval is not None:
            run_cfg["patrol_interval"] = proj_cfg.patrol_interval
        else:
            run_cfg.pop("patrol_interval", None)
        if proj_cfg.output:
            cfg["output"] = proj_cfg.to_dict()["output"]
    return True


def format_start_result(
    updated: RunRow,
    refresh: AgentRefreshResult,
    notes: Sequence[str] = (),
) -> dict[str, Any]:
    """Build ``grove_start`` response payload."""
    result: dict[str, Any] = {
        "run_id": updated.run_id,
        "status": str(updated.status),
        "method": updated.method_name,
        "dashboard_url": updated.dashboard_url,
        "headline": updated.headline,
        "agents": list(refresh.agents),
        "agents_refreshed": refresh.changed,
    }
    if notes:
        result["notes"] = list(notes)
    return result


def create_run_locked(
    engine: Any,
    proj_cfg: ProjectConfig,
    loaded: LoadedMethod,
    resolved_inputs: Mapping[str, Any],
) -> dict[str, Any]:
    """Create a new run of ``engine.project_dir`` while holding ``project_lock``."""
    require_idle_project(engine)
    now = time.time()
    initial_baseline = resolve_configured_baseline(
        engine.project_dir,
        engine.runs_root,
        proj_cfg.baseline,
        at=now,
    )
    engine._drop_hook_bindings()
    refresh = engine._refresh_agents(loaded.name, loaded.agent_files)

    rel_ds_exclude: tuple[str, ...] = ()
    if proj_cfg.dataset:
        from grove.runtime.dataset import DatasetIngestor

        ingestor = DatasetIngestor(engine.project_dir, proj_cfg.dataset)
        ingestor.ensure_ready()
        if rel_ds := ingestor.relative_to_project():
            rel_ds_exclude = (f"/{rel_ds}/",)

    is_git = _is_git_repo(engine.project_dir)
    if is_git:
        engine.workspace.ensure_git_exclude(engine.project_dir, (*DEFAULT_GIT_EXCLUDES, *rel_ds_exclude))

    new_run_id = engine._mint_run_id()
    rdir = engine.run_dir(new_run_id)
    work_dir = rdir / "work"
    (rdir / "tasks").mkdir(parents=True, exist_ok=True)
    (rdir / "jobs").mkdir(parents=True, exist_ok=True)
    work_dir.mkdir(parents=True, exist_ok=True)

    root_commit = engine.workspace.capture_root_snapshot(engine.project_dir, new_run_id) if is_git else None
    seed = proj_cfg.seed if proj_cfg.seed is not None else secrets.randbelow(2**31 - 1) + 1

    resolved_base_env = loaded.resolve_env(
        inputs=resolved_inputs,
        project_dir=engine.project_dir,
        run_dir=rdir,
        work_dir=work_dir,
    )
    config_snapshot: dict[str, Any] = {
        "run_id": new_run_id,
        "method": loaded.name,
        "method_dir": str(loaded.method_dir),
        "project_dir": str(engine.project_dir),
        "seed": seed,
        "run": proj_cfg.to_dict()["run"],
        "inputs": resolved_inputs,
        "env": resolved_base_env,
    }
    for key in loaded.method_cls.protected_path_inputs:
        if configured := resolved_inputs.get(key):
            path = (engine.project_dir / configured).resolve()
            if path != engine.project_dir and path.is_relative_to(engine.project_dir):
                relative = path.relative_to(engine.project_dir).as_posix()
                protected = config_snapshot["run"]["workspace"].setdefault("protected_paths", [])
                if relative not in protected:
                    protected.append(relative)
    if proj_cfg.output:
        # What the project declared of its jobs' output (``grove.yml`` ``output:``) travels with the run
        config_snapshot["output"] = proj_cfg.to_dict()["output"]
    write_json_atomic(rdir / "config.json", config_snapshot)
    write_json_atomic(rdir / "views.json", {"run_id": new_run_id, "updated_at": now, "panels": [], "issues": []})
    if initial_baseline is not None:
        write_baseline(rdir, initial_baseline)

    run_row = RunRow(
        run_id=new_run_id,
        method_name=loaded.name,
        method_dir=str(loaded.method_dir),
        project_dir=str(engine.project_dir),
        status=RunStatus.RUNNING,
        seed=seed,
        config_json=json.dumps(config_snapshot, ensure_ascii=False),
        state_json="{}",
        event_cursor=0,
        root_commit=root_commit,
        dashboard_url=None,
        created_at=now,
        updated_at=now,
    )
    with SQLiteStore(rdir / "grove.db") as store:
        with store.transaction():
            store.insert_run(run_row)
            store.enqueue_event(
                new_run_id,
                EventKind.STARTED,
                payload={},
                created_at=now,
                idempotency_key=f"started:{new_run_id}",
            )
        try:
            dashboard_url: str | None = engine.exporter.ensure_server(
                project_dir=engine.project_dir,
                run_id=new_run_id,
            )
        except Exception:
            dashboard_url = None
        if dashboard_url is not None:
            run_row.dashboard_url = dashboard_url
            store.update_run(run_row)

    engine._set_guard_sentinel(True, new_run_id)
    updated = engine.advance(new_run_id)
    notes: list[str] = []
    if not proj_cfg.max_parallel_explicit and proj_cfg.max_parallel == 1:
        notes.append(
            "max_parallel is 1 (the default): agent tasks are dispatched one at a time. "
            "Set run.max_parallel in grove.yml to dispatch more of them in parallel."
        )
    return format_start_result(updated, refresh, notes)


def _requeue_interrupted_agents(store: SQLiteStore, run_id: str, now: float) -> None:
    """Abort running dispatches from the previous session and return in-flight agent tasks to ``READY``."""
    for in_flight in store.list_tasks(run_id, kind=TaskKind.AGENT, statuses=(TaskStatus.RUNNING,)):
        for disp in store.list_dispatches(run_id, task_id=in_flight.task_id):
            if disp.status is DispatchStatus.RUNNING:
                store.update_dispatch(
                    replace(
                        disp,
                        status=DispatchStatus.ABORTED,
                        error_reason=FailReason.AGENT_ABORTED,
                        error_message="Subagent interrupted; task requeued on resume",
                        finished_at=now,
                        duration_seconds=max(0.0, now - disp.started_at),
                    )
                )
        store.update_task(replace(in_flight, status=TaskStatus.READY))


def _prepare_terminal_reopen(
    engine: Any,
    store: SQLiteStore,
    run: RunRow,
    cfg: Mapping[str, Any],
    now: float,
) -> None:
    """Verify single-active-run & refreshed budget before reopening an interrupted terminal run."""
    reason = str(run.finish_reason or "")
    if run.status is RunStatus.FINISHED and not reason.startswith("budget_exceeded"):
        raise ValueError(
            f"Cannot resume run {run.run_id!r} in terminal state 'finished' (finish_reason={run.finish_reason!r})"
        )
    other_active = [r for r in list_resumable_runs(engine.runs_root) if r.run_id != run.run_id]
    if other_active:
        raise ActiveRunExistsError(other_active[0].run_id, str(other_active[0].status))
    budget_cfg = ((cfg.get("run") or {}).get("budget")) or {}
    if budget_cfg:
        metrics = compute_and_apply_metrics(engine.budget, store, run, now)
        still_exceeded = engine.budget.exceeded_reason(
            metrics=metrics,
            total_tasks=store.count_tasks(run.run_id),
            budget_config=budget_cfg,
        )
        if still_exceeded is not None:
            raise ValueError(
                f"Run {run.run_id!r} cannot resume while budget {still_exceeded!r} is still exceeded; "
                "increase run.budget in grove.yml first"
            )


def _requeue_cancelled_tasks(store: SQLiteStore, run_id: str) -> None:
    """Return tasks cancelled during a stop or budget cutoff back to ``READY`` on terminal resume."""
    for cancelled in store.list_tasks(run_id, statuses=(TaskStatus.CANCELLED,)):
        store.update_task(replace(cancelled, status=TaskStatus.READY, finished_at=None))


def resume_existing_run(engine: Any, run_id: str) -> dict[str, Any]:
    """Resume a paused, stalled, interrupted, or terminal run while holding ``run_lock``."""
    rdir = engine.run_dir(run_id)
    now = time.time()
    with engine._open_store(run_id) as store:
        run = store.get_run(run_id)
        if run is None:
            raise ValueError(f"Run {run_id!r} not found")

        was_terminal = run.status in TERMINAL_RUN_STATUSES
        cfg = json.loads(run.config_json or "{}")
        if _refresh_runtime_knobs_from_project(
            engine.project_dir,
            cfg,
            method_dir=run.method_dir,
            method_name=run.method_name,
        ):
            run.config_json = json.dumps(cfg, ensure_ascii=False)
            write_json_atomic(rdir / "config.json", cfg)

        if was_terminal:
            _prepare_terminal_reopen(engine, store, run, cfg, now)

        undelivered = store.list_undelivered_events(run_id)
        all_events = store.list_events(run_id)
        last_ts = all_events[-1].created_at if all_events else run.updated_at
        after_sec = max(0.0, now - last_ts)

        write_stall_state(rdir, retries=0, wake_at=None, delay=0.0)
        with store.transaction():
            run.status = RunStatus.RUNNING
            run.attention_message = None
            if was_terminal:
                run.finished_at = None
                run.finish_reason = None
                run.finish_summary = None
                _requeue_cancelled_tasks(store, run_id)
            run.updated_at = now
            store.update_run(run)
            _requeue_interrupted_agents(store, run_id, now)
            if not undelivered:
                store.enqueue_event(run_id, EventKind.RESUMED, payload={"after": after_sec}, created_at=now)

        try:
            dashboard_url = engine.exporter.ensure_server(project_dir=engine.project_dir, run_id=run_id)
        except Exception:
            dashboard_url = run.dashboard_url
        if dashboard_url != run.dashboard_url:
            run.dashboard_url = dashboard_url
            store.update_run(run)

    with project_lock(engine.project_dir):
        engine._drop_hook_bindings(run_id=run_id)
        refresh = engine._refresh_agents(
            run.method_name,
            engine._method_agent_files(run.method_dir, run.method_name),
        )

    engine._set_guard_sentinel(True, run_id)
    updated = engine.advance(run_id)
    return format_start_result(updated, refresh)
