"""Phase 1 (Reconcile), Phase 3 (Launch), and unreferenced worktree pruning for ``RuntimeEngine``."""

from __future__ import annotations

import json
import os
import sys
import time
from collections.abc import Mapping
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

from grove.runtime._contracts import (
    JobRow,
    ResourcePoolProtocol,
    RunRow,
    TaskRow,
    WatchSpec,
    WorkdirSpec,
    WorkspaceManagerProtocol,
)
from grove.runtime.loader import LoadedMethod, render_env_templates
from grove.runtime.schedule import resolve_task_base_commit
from grove.runtime.store import SQLiteStore
from grove.runtime.workspace import build_worktree_pythonpath
from grove.spec import (
    EventKind,
    FailReason,
    JobStatus,
    RunStatus,
    TaskKind,
    TaskStatus,
)


@dataclass(frozen=True, slots=True)
class LaunchScope:
    """Shared context across one Phase 3 script launch pass."""

    engine: Any
    store: SQLiteStore
    resource_pool: ResourcePoolProtocol
    run: RunRow
    run_id: str
    rdir: Path
    loaded: LoadedMethod
    cfg: Mapping[str, Any]
    mounts: tuple[str, ...]
    protected_paths: tuple[str, ...]
    editable_redir: bool


@dataclass(frozen=True, slots=True)
class _PreparedScript:
    """Resolved execution paths, worktree metadata, and command vector for one ready script task."""

    exec_cwd: Path
    guarded_worktree: tuple[Path, str] | None
    wt_path_str: str | None
    base_commit: str | None
    parent_tid: str | None
    ref_tids_json: str
    job_id: str
    resolved_argv: list[str]
    watch_spec: WatchSpec | None
    log_path: Path
    hb_path: Path
    exit_path: Path
    output_json_path: Path


def _resolve_task_cwd_spec(scope: LaunchScope, cwd_spec: str) -> tuple[Path, tuple[Path, str] | None]:
    """Resolve ``cwd_spec`` (including ``task:<id>`` worktree reuse or rematerialization)."""
    if not cwd_spec.startswith("task:"):
        raw_cwd = Path(cwd_spec)
        resolved = raw_cwd.resolve() if raw_cwd.is_absolute() else (scope.engine.project_dir / raw_cwd).resolve()
        return resolved, None

    ref_tid = cwd_spec[len("task:") :].strip()
    ref_task = scope.store.get_task(scope.run_id, ref_tid)
    if ref_task is not None and ref_task.worktree_path and Path(ref_task.worktree_path).exists():
        exec_cwd = Path(ref_task.worktree_path)
        ref_base = ref_task.base_commit or scope.run.root_commit
        return exec_cwd, ((exec_cwd, ref_base) if ref_base else None)

    if ref_task is not None and ref_task.head_commit:
        rematerialized = scope.engine.workspace.prepare_worktree(
            project_dir=scope.engine.project_dir,
            run_id=scope.run_id,
            task_id=ref_tid,
            spec=WorkdirSpec(from_ref=f"task:{ref_tid}"),
            root_commit=scope.run.root_commit or ref_task.head_commit,
            mounts=scope.mounts,
            python_editable_redirect=scope.editable_redir,
        )
        scope.store.update_task(replace(ref_task, worktree_path=str(rematerialized)))
        ref_base = ref_task.base_commit or scope.run.root_commit
        return rematerialized, ((rematerialized, ref_base) if ref_base else None)

    exec_cwd = scope.rdir / "tasks" / ref_tid
    exec_cwd.mkdir(parents=True, exist_ok=True)
    return exec_cwd, None


def _prepare_script_paths(scope: LaunchScope, task: TaskRow) -> _PreparedScript:
    """Resolve worktree/cwd, job ID, log/exit paths, and substituted command arguments for ``task``."""
    task_dir = scope.rdir / "tasks" / task.task_id
    task_dir.mkdir(parents=True, exist_ok=True)

    exec_cwd: Path = scope.engine.project_dir
    guarded_worktree: tuple[Path, str] | None = None
    wt_path_str = task.worktree_path
    base_commit = task.base_commit
    parent_tid = task.parent_task_id
    ref_tids_json = task.ref_task_ids_json

    if task.workdir_json:
        spec = WorkdirSpec.from_mapping(json.loads(task.workdir_json))
        if not wt_path_str or not Path(wt_path_str).exists():
            base_commit = resolve_task_base_commit(
                store=scope.store,
                project_dir=scope.engine.project_dir,
                run=scope.run,
                spec=spec,
            )
            wt_path = scope.engine.workspace.prepare_worktree(
                project_dir=scope.engine.project_dir,
                run_id=scope.run_id,
                task_id=task.task_id,
                spec=spec,
                root_commit=scope.run.root_commit or base_commit,
                mounts=scope.mounts,
                python_editable_redirect=scope.editable_redir,
            )
            wt_path_str = str(wt_path)
            if parent_tid is None:
                parent_tid = spec.source_task_id or (spec.parents[0] if spec.parents else None)
            ref_tids_json = json.dumps(list(spec.parents))
        exec_cwd = Path(wt_path_str)
        if base_commit or scope.run.root_commit:
            guarded_worktree = (exec_cwd, base_commit or scope.run.root_commit or "HEAD")
    elif task.cwd_spec:
        exec_cwd, guarded_worktree = _resolve_task_cwd_spec(scope, task.cwd_spec)

    job_id = scope.store.next_job_id(scope.run_id, task.task_id)
    jobs_dir = scope.rdir / "jobs"
    artifacts_dir = task_dir / "artifacts"
    artifacts_dir.mkdir(parents=True, exist_ok=True)
    output_json_path = task_dir / "output.json"
    out_str = str(output_json_path)
    raw_argv: list[str] = json.loads(task.argv_json or "[]")
    resolved_argv = [
        arg.replace("$GROVE_OUTPUT_JSON", out_str)
        .replace("$OUTPUT_JSON", out_str)
        .replace("$GROVE_ARTIFACTS_DIR", str(artifacts_dir))
        .replace("$GROVE_TASK_DIR", str(task_dir))
        .replace("$GROVE_PYTHON", sys.executable)
        for arg in raw_argv
    ]
    watch_spec = WatchSpec.from_mapping(json.loads(task.watch_json)) if task.watch_json else None
    return _PreparedScript(
        exec_cwd=exec_cwd,
        guarded_worktree=guarded_worktree,
        wt_path_str=wt_path_str,
        base_commit=base_commit,
        parent_tid=parent_tid,
        ref_tids_json=ref_tids_json,
        job_id=job_id,
        resolved_argv=resolved_argv,
        watch_spec=watch_spec,
        log_path=jobs_dir / f"{job_id}.log",
        hb_path=jobs_dir / f"{job_id}.hb",
        exit_path=jobs_dir / f"{job_id}.exit.json",
        output_json_path=output_json_path,
    )


def _verify_script_guard(scope: LaunchScope, task: TaskRow, prep: _PreparedScript, now: float) -> bool:
    """Run Layer-2 protected-path check before script execution; returns True on guard violation."""
    if not scope.protected_paths or prep.guarded_worktree is None:
        return False
    wt_p, base_sha = prep.guarded_worktree
    intact, tampered = scope.engine.guard.verify_and_restore_protected_paths(
        worktree_path=wt_p,
        base_commit=base_sha,
        protected_paths=scope.protected_paths,
    )
    if intact:
        return False
    scope.store.enqueue_event(
        scope.run_id,
        EventKind.TASK_FAILED,
        task_id=task.task_id,
        created_at=now,
        idempotency_key=f"task_term:{task.task_id}",
        payload={
            "reason": str(FailReason.GUARD_VIOLATION),
            "message": (
                f"Protected paths tampered prior to script execution "
                f"(restored from {base_sha}): {list(tampered)}"
            ),
            "detail": {"tampered_paths": list(tampered)},
            "duration": 0.0,
            "finished_at": now,
        },
    )
    return True


def _reserve_script_job(
    scope: LaunchScope,
    task: TaskRow,
    prep: _PreparedScript,
    requests: Mapping[str, int],
) -> tuple[TaskRow, dict[str, str]] | None:
    """Atomically lease tokens, insert ``STARTING`` job row, and flip ``task`` to ``RUNNING``."""
    now_launch = time.time()
    resource_env: dict[str, str] = {}
    with scope.store.transaction():
        fresh_task = scope.store.get_task(scope.run_id, task.task_id)
        if fresh_task is None or fresh_task.status is not TaskStatus.READY:
            return None
        if requests:
            acquired = scope.resource_pool.try_acquire(
                run_id=scope.run_id,
                holder_kind="job",
                holder_id=prep.job_id,
                requests=requests,
            )
            if acquired is None:
                return None
            _, resource_env = acquired
        scope.store.insert_job(
            JobRow(
                job_id=prep.job_id,
                run_id=scope.run_id,
                task_id=task.task_id,
                status=JobStatus.STARTING,
                argv_json=json.dumps(prep.resolved_argv, ensure_ascii=False),
                cwd=str(prep.exec_cwd),
                origin="script",
                resources_json=task.resources_json,
                log_path=str(prep.log_path),
                hb_path=str(prep.hb_path),
                exit_path=str(prep.exit_path),
                output_json_path=str(prep.output_json_path),
                started_at=now_launch,
            )
        )
        scope.store.update_task(
            replace(
                fresh_task,
                status=TaskStatus.RUNNING,
                worktree_path=prep.wt_path_str,
                base_commit=prep.base_commit,
                parent_task_id=prep.parent_tid,
                ref_task_ids_json=prep.ref_tids_json,
                log_path=str(prep.log_path),
                started_at=fresh_task.started_at if fresh_task.started_at is not None else now_launch,
            )
        )
    return fresh_task, resource_env


def _assemble_script_env(
    scope: LaunchScope,
    task: TaskRow,
    prep: _PreparedScript,
    resource_env: Mapping[str, str],
) -> dict[str, str]:
    """Assemble full task environment (Spec v3.2 §3.3) including optional worktree PYTHONPATH shim."""
    inputs = scope.cfg.get("inputs") or {}
    ws_env_templates = ((scope.cfg.get("run") or {}).get("workspace") or {}).get("env") or {}
    work_dir = scope.rdir / "work"
    task_dir = scope.rdir / "tasks" / task.task_id

    method_env = scope.loaded.resolve_env(
        inputs=inputs,
        project_dir=scope.engine.project_dir,
        run_dir=scope.rdir,
        work_dir=work_dir,
        task_workdir=prep.exec_cwd,
    )
    ws_rendered_env = render_env_templates(
        ws_env_templates,
        inputs=inputs,
        project_dir=scope.engine.project_dir,
        method_dir=scope.loaded.method_dir,
        run_dir=scope.rdir,
        work_dir=work_dir,
        task_workdir=prep.exec_cwd,
    )
    task_custom_env: dict[str, str] = json.loads(task.env_json or "{}")
    out_str = str(prep.output_json_path)

    full_env: dict[str, str] = {
        **os.environ,
        **method_env,
        **ws_rendered_env,
        **dict(resource_env),
        **task_custom_env,
        "GROVE_RUN_ID": scope.run_id,
        "GROVE_TASK_ID": task.task_id,
        "GROVE_DISPATCH": str(max(1, task.dispatch_count)),
        "GROVE_TASK_DIR": str(task_dir),
        "GROVE_ARTIFACTS_DIR": str(task_dir / "artifacts"),
        "GROVE_RUN_DIR": str(scope.rdir),
        "GROVE_WORK_DIR": str(work_dir),
        "GROVE_METHOD_DIR": str(scope.loaded.method_dir),
        "GROVE_PROJECT_DIR": str(scope.engine.project_dir),
        "GROVE_PYTHON": sys.executable,
        "GROVE_OUTPUT_JSON": out_str,
        "OUTPUT_JSON": out_str,
    }
    if prep.guarded_worktree is not None:
        full_env["GROVE_WORK_TREE"] = str(prep.exec_cwd)
        if scope.editable_redir:
            full_env["PYTHONPATH"] = build_worktree_pythonpath(
                prep.exec_cwd,
                existing_pythonpath=full_env.get("PYTHONPATH", ""),
                python_editable_redirect=True,
            )
    return full_env


def _rollback_script_reservation(
    scope: LaunchScope,
    task: TaskRow,
    fresh_task: TaskRow,
    prep: _PreparedScript,
    has_requests: bool,
) -> None:
    """Release reserved ``STARTING`` job row and resource tokens if spawning raised."""
    with scope.store.transaction():
        scope.store.delete_job(prep.job_id)
        cur_task = scope.store.get_task(scope.run_id, task.task_id)
        if (
            cur_task is not None
            and cur_task.status is TaskStatus.RUNNING
            and cur_task.log_path == str(prep.log_path)
        ):
            scope.store.update_task(
                replace(
                    cur_task,
                    status=TaskStatus.READY,
                    log_path=fresh_task.log_path,
                    started_at=fresh_task.started_at,
                )
            )
        if has_requests:
            scope.resource_pool.release_for_holder(run_id=scope.run_id, holder_id=prep.job_id)
            scope.store.release_leases_for_holder(scope.run_id, prep.job_id, released_at=time.time())


def phase3_launch(
    engine: Any,
    store: SQLiteStore,
    resource_pool: ResourcePoolProtocol,
    run_id: str,
    loaded: LoadedMethod,
    cfg: Mapping[str, Any],
) -> bool:
    """Phase 3 (Launch): verify Layer-2 guard, lease resources atomically, and spawn detached script jobs."""
    rdir = engine.run_dir(run_id)
    run = store.get_run(run_id)
    if run is None or run.status is not RunStatus.RUNNING:
        return False

    ready_scripts = store.list_tasks(run_id, kind=TaskKind.SCRIPT, statuses=(TaskStatus.READY,))
    if not ready_scripts:
        return False

    ws_cfg = ((cfg.get("run") or {}).get("workspace")) or {}
    (rdir / "jobs").mkdir(parents=True, exist_ok=True)
    scope = LaunchScope(
        engine=engine,
        store=store,
        resource_pool=resource_pool,
        run=run,
        run_id=run_id,
        rdir=rdir,
        loaded=loaded,
        cfg=cfg,
        mounts=tuple(ws_cfg.get("mounts") or ()),
        protected_paths=tuple(ws_cfg.get("protected_paths") or ()),
        editable_redir=bool(ws_cfg.get("python_editable_redirect", False)),
    )

    guard_violation_occurred = False
    for task in ready_scripts:
        now = time.time()
        prep = _prepare_script_paths(scope, task)
        if _verify_script_guard(scope, task, prep, now):
            guard_violation_occurred = True
            continue

        requests: dict[str, int] = json.loads(task.resources_json or "{}")
        reserved = _reserve_script_job(scope, task, prep, requests)
        if reserved is None:
            continue
        fresh_task, resource_env = reserved
        full_env = _assemble_script_env(scope, task, prep, resource_env)

        try:
            spawned = engine.supervisor.spawn_job(
                job_id=prep.job_id,
                run_id=run_id,
                task_id=task.task_id,
                argv=prep.resolved_argv,
                cwd=prep.exec_cwd,
                env=full_env,
                log_path=prep.log_path,
                hb_path=prep.hb_path,
                exit_path=prep.exit_path,
                output_json_path=prep.output_json_path,
                watch=prep.watch_spec,
                timeout_seconds=task.timeout_seconds,
            )
        except BaseException:
            _rollback_script_reservation(scope, task, fresh_task, prep, bool(requests))
            raise

        with store.transaction():
            store.replace_job(replace(spawned, origin="script", resources_json=task.resources_json))

    return guard_violation_occurred


def prune_worktrees_safely(
    workspace: WorkspaceManagerProtocol,
    project_dir: Path,
    store: SQLiteStore,
    run_id: str,
) -> None:
    """Prune worktrees not referenced by any currently ``READY`` or ``RUNNING`` task."""
    wt_root = project_dir / ".grove" / "wt" / run_id
    if not wt_root.is_dir():
        return
    active_tasks = store.list_tasks(run_id, statuses=(TaskStatus.READY, TaskStatus.RUNNING))
    referenced: set[str] = set()
    for t in active_tasks:
        referenced.add(t.task_id)
        if t.parent_task_id:
            referenced.add(t.parent_task_id)
        for ref_id in json.loads(t.ref_task_ids_json or "[]"):
            referenced.add(str(ref_id))
        if t.cwd_spec and t.cwd_spec.startswith("task:"):
            referenced.add(t.cwd_spec[len("task:") :].strip())
        if t.workdir_json:
            spec = WorkdirSpec.from_mapping(json.loads(t.workdir_json))
            if spec.source_task_id:
                referenced.add(spec.source_task_id)
            referenced.update(spec.parents)
    workspace.prune_unreferenced(
        project_dir=project_dir,
        run_id=run_id,
        referenced_task_ids=frozenset(referenced),
    )
