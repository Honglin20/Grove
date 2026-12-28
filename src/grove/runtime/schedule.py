"""Work-order claiming, singleton waiter lease, abnormal-exit recovery, and ``grove_done`` verification."""

from __future__ import annotations

import contextlib
import json
import subprocess
import time
from collections.abc import Mapping, Sequence
from dataclasses import replace
from pathlib import Path
from typing import Any, Final

from grove.runtime._contracts import (
    DispatchRow,
    ProcessSupervisorProtocol,
    ResourcePoolProtocol,
    RunRow,
    TaskRow,
    WorkdirSpec,
    WorkspaceManagerProtocol,
)
from grove.runtime._proc import NO_WINDOW
from grove.runtime._schedule_done import (
    SUBAGENT_WATCH_ORIGIN,
    GroveDoneValidationError,
    reconcile_task_watch_jobs,
    validate_and_record_done,
)
from grove.runtime.orders import build_dispatch_prompt, write_work_order
from grove.runtime.plan import display_title
from grove.runtime.store import SQLiteStore
from grove.spec import (
    DispatchStatus,
    EventKind,
    FailReason,
    JobStatus,
    RunStatus,
    TaskKind,
    TaskStatus,
)

MAX_ABNORMAL_EXIT_RETRIES: Final[int] = 2
WAITER_LEASE_MARGIN_SECONDS: Final[float] = 60.0
WAITER_SPAWN_RESERVATION_SECONDS: Final[float] = 60.0
WAITER_HEARTBEAT_TTL_SECONDS: Final[float] = 45.0


def _dispatch_priority(task: TaskRow) -> int:
    """Optional method hint. Equal priorities retain the store's FIFO order."""
    value = json.loads(task.meta_json).get("dispatch_priority")
    return value if type(value) is int else 0


def resolve_git_ref_sha(project_dir: Path, ref_expr: str) -> str | None:
    """Resolve a git ref/SHA inside ``project_dir`` when ``project_dir`` is a git repository."""
    try:
        proc = subprocess.run(
            ["git", "rev-parse", "--verify", f"{ref_expr}^{{commit}}"],
            creationflags=NO_WINDOW,
            cwd=project_dir,
            capture_output=True,
            text=True,
            check=False,
        )
        if proc.returncode == 0 and proc.stdout.strip():
            return proc.stdout.strip()
    except OSError:
        return None
    return None


def resolve_task_base_commit(
    *,
    store: SQLiteStore,
    project_dir: Path,
    run: RunRow,
    spec: WorkdirSpec,
) -> str:
    """Determine the exact ``base_commit`` SHA for a ``WorkdirSpec`` checkout."""
    if spec.is_from_task and spec.source_task_id:
        src_task = store.get_task(run.run_id, spec.source_task_id)
        if src_task is not None and src_task.head_commit:
            return src_task.head_commit
        resolved_ref = resolve_git_ref_sha(project_dir, f"refs/grove/{run.run_id}/{spec.source_task_id}")
        if resolved_ref:
            return resolved_ref
    if spec.from_ref == "HEAD" and run.root_commit:
        return run.root_commit
    resolved = resolve_git_ref_sha(project_dir, spec.from_ref)
    if resolved:
        return resolved
    return run.root_commit or "HEAD"


def _reclaim_running_agent_task(
    *,
    store: SQLiteStore,
    supervisor: ProcessSupervisorProtocol,
    resource_pool: ResourcePoolProtocol | None,
    run_id: str,
    task: Any,
    ts: float,
    abort_message: str,
    exhausted_message: str,
) -> None:
    """Abort running dispatches of ``task`` and either re-queue it ``READY`` or enqueue ``TASK_FAILED``."""
    tid = task.task_id
    with store.transaction():
        for disp in store.list_dispatches(run_id, task_id=tid):
            if disp.status is DispatchStatus.RUNNING:
                dur = max(0.0, ts - disp.started_at)
                store.update_dispatch(
                    replace(
                        disp,
                        status=DispatchStatus.ABORTED,
                        error_reason=FailReason.AGENT_ABORTED,
                        error_message=abort_message,
                        finished_at=ts,
                        duration_seconds=dur,
                    )
                )

        if task.retry_count < MAX_ABNORMAL_EXIT_RETRIES:
            store.update_task(
                replace(
                    task,
                    status=TaskStatus.READY,
                    retry_count=task.retry_count + 1,
                )
            )
            return

        active_watches = reconcile_task_watch_jobs(
            store=store,
            supervisor=supervisor,
            resource_pool=resource_pool,
            run_id=run_id,
            task_id=tid,
            now=ts,
        )
        for wjob in active_watches:
            supervisor.terminate_job(wjob)
            store.update_job(
                replace(
                    wjob,
                    status=JobStatus.KILLED,
                    term_reason=FailReason.KILLED,
                    finished_at=ts,
                )
            )
            if resource_pool is not None:
                resource_pool.release_for_holder(run_id=run_id, holder_id=wjob.job_id)
            store.release_leases_for_holder(run_id, wjob.job_id, released_at=ts)

        total_dur = max(0.0, ts - (task.started_at or task.created_at))
        store.enqueue_event(
            run_id,
            EventKind.TASK_FAILED,
            task_id=tid,
            created_at=ts,
            idempotency_key=f"task_term:{tid}",
            payload={
                "reason": str(FailReason.AGENT_ABORTED),
                "message": exhausted_message,
                "duration": total_dur,
                "finished_at": ts,
            },
        )


def reclaim_exited_agents(
    *,
    store: SQLiteStore,
    supervisor: ProcessSupervisorProtocol,
    resource_pool: ResourcePoolProtocol | None,
    run_id: str,
    exited: Sequence[str],
    now: float | None = None,
) -> list[str]:
    """0-second abnormal-exit recovery for subagents that exited without calling ``grove_done``."""
    if not exited:
        return []
    ts = time.time() if now is None else float(now)
    reclaimed: list[str] = []

    run = store.get_run(run_id)
    if run is None:
        return []

    if "grove-waiter" in exited and run.waiter_lease_until is not None:
        with store.transaction():
            latest_run = store.get_run(run_id)
            if latest_run is not None:
                latest_run.waiter_lease_until = None
                latest_run.updated_at = ts
                store.update_run(latest_run)

    undelivered_task_ids = {
        ev.task_id
        for ev in store.list_undelivered_events(run_id)
        if ev.task_id is not None and ev.kind in (EventKind.TASK_DONE, EventKind.TASK_FAILED)
    }

    for raw_tid in exited:
        tid = str(raw_tid).strip()
        if not tid or tid == "grove-waiter" or tid in undelivered_task_ids:
            continue

        task = store.get_task(run_id, tid)
        if task is None or task.kind is not TaskKind.AGENT or task.status is not TaskStatus.RUNNING:
            continue

        reclaimed.append(tid)
        _reclaim_running_agent_task(
            store=store,
            supervisor=supervisor,
            resource_pool=resource_pool,
            run_id=run_id,
            task=task,
            ts=ts,
            abort_message="Subagent exited without calling grove_done",
            exhausted_message=(
                f"Subagent exited abnormally without calling grove_done "
                f"after {task.dispatch_count} dispatches "
                f"(retry limit {MAX_ABNORMAL_EXIT_RETRIES} exhausted)"
            ),
        )

    return reclaimed


def _dispatch_effective_activity(disp: DispatchRow) -> float:
    """Most recent observed activity timestamp for a running dispatch (hook heartbeat or transcript mtime)."""
    activity = max(float(disp.started_at or 0.0), float(disp.last_activity_at or 0.0))
    if disp.transcript_path:
        try:
            st = Path(disp.transcript_path).stat()
            activity = max(activity, float(st.st_mtime))
        except OSError:
            pass
    return activity


_GROVE_ORDER_NAMES: frozenset[str] = frozenset({"order.md", "orders"})


def _recent_tree_mtime(directory: Path | None, *, after: float, skip_orders: bool = False) -> float:
    """Latest subagent-written file mtime strictly after ``after`` inside ``directory``, or ``0.0``."""
    if directory is None or not directory.is_dir():
        return 0.0
    latest = 0.0
    try:
        for child in directory.rglob("*"):
            rel_parts = child.relative_to(directory).parts
            if not rel_parts or ".git" in rel_parts:
                continue
            if skip_orders and rel_parts[0] in _GROVE_ORDER_NAMES:
                continue
            try:
                if child.is_file():
                    mtime = float(child.stat().st_mtime)
                    if mtime > after:
                        latest = max(latest, mtime)
            except OSError:
                continue
    except OSError:
        return latest
    return latest


def _refresh_live_dispatch_activity(
    store: SQLiteStore,
    run_id: str,
    task: Any,
    running_disps: Sequence[DispatchRow],
    *,
    run_dir: Path | None,
    project_dir: Path | None,
) -> float:
    """Probe live transcript and post-dispatch worktree/task-dir writes, persisting fresh activity."""
    fallback_ts = float(task.started_at or task.created_at)
    best = max((_dispatch_effective_activity(d) for d in running_disps), default=fallback_ts)
    disp_start = max((float(d.started_at or 0.0) for d in running_disps), default=0.0)
    post_dispatch_floor = max(float(task.started_at or 0.0), disp_start) + 0.5
    wt_dir = Path(task.worktree_path) if getattr(task, "worktree_path", None) else None
    t_dir = (run_dir / "tasks" / task.task_id) if run_dir is not None else None
    fs_mtime = max(
        _recent_tree_mtime(wt_dir, after=post_dispatch_floor),
        _recent_tree_mtime(t_dir, after=post_dispatch_floor, skip_orders=True),
    )
    best = max(best, fs_mtime)

    if not running_disps:
        return best

    latest_disp = running_disps[-1]
    tx_path_str = latest_disp.transcript_path
    if not tx_path_str and project_dir is not None:
        from grove.runtime._wiring import locate_dispatch_transcript

        sib_ids = [
            str(d.agent_session_id)
            for d in store.list_dispatches(run_id, task_id=task.task_id)
            if d.dispatch != latest_disp.dispatch and d.agent_session_id
        ]
        found_tx = locate_dispatch_transcript(
            project_dir,
            run_id,
            task.task_id,
            agent_id=latest_disp.agent_session_id,
            exclude_agent_ids=sib_ids,
        )
        if found_tx is not None:
            tx_path_str = str(found_tx)
            with contextlib.suppress(OSError):
                best = max(best, float(found_tx.stat().st_mtime))

    prev_act = float(latest_disp.last_activity_at or 0.0)
    if tx_path_str != latest_disp.transcript_path or best > prev_act:
        store.update_dispatch(
            replace(
                latest_disp,
                transcript_path=tx_path_str,
                last_activity_at=max(prev_act, best),
            )
        )
    return best


def reclaim_stale_agents(
    *,
    store: SQLiteStore,
    supervisor: ProcessSupervisorProtocol,
    resource_pool: ResourcePoolProtocol | None,
    run_id: str,
    idle_timeout_seconds: float,
    now: float | None = None,
    run_dir: Path | None = None,
    project_dir: Path | None = None,
) -> list[str]:
    """Reclaim orphaned ``RUNNING`` agent tasks that exceeded ``idle_timeout_seconds`` without activity."""
    if idle_timeout_seconds <= 0.0:
        return []
    ts = time.time() if now is None else float(now)
    running_agents = store.list_tasks(run_id, kind=TaskKind.AGENT, statuses=(TaskStatus.RUNNING,))
    if not running_agents:
        return []

    undelivered_task_ids = {
        ev.task_id
        for ev in store.list_undelivered_events(run_id)
        if ev.task_id is not None and ev.kind in (EventKind.TASK_DONE, EventKind.TASK_FAILED)
    }
    reclaimed: list[str] = []
    for task in running_agents:
        if task.task_id in undelivered_task_ids:
            continue
        active_watches = reconcile_task_watch_jobs(
            store=store,
            supervisor=supervisor,
            resource_pool=resource_pool,
            run_id=run_id,
            task_id=task.task_id,
            now=ts,
        )
        if active_watches:
            continue
        running_disps = [
            d for d in store.list_dispatches(run_id, task_id=task.task_id) if d.status is DispatchStatus.RUNNING
        ]
        last_act = (
            max(_dispatch_effective_activity(d) for d in running_disps)
            if running_disps
            else float(task.started_at or task.created_at)
        )
        if (ts - last_act) >= idle_timeout_seconds:
            last_act = _refresh_live_dispatch_activity(
                store,
                run_id,
                task,
                running_disps,
                run_dir=run_dir,
                project_dir=project_dir,
            )
        if (ts - last_act) < idle_timeout_seconds:
            continue

        reclaimed.append(task.task_id)
        idle_s = int(ts - last_act)
        _reclaim_running_agent_task(
            store=store,
            supervisor=supervisor,
            resource_pool=resource_pool,
            run_id=run_id,
            task=task,
            ts=ts,
            abort_message=f"Subagent exceeded idle timeout ({idle_s}s >= {int(idle_timeout_seconds)}s)",
            exhausted_message=(
                f"Subagent exceeded idle timeout ({idle_s}s without activity) "
                f"after {task.dispatch_count} dispatches "
                f"(retry limit {MAX_ABNORMAL_EXIT_RETRIES} exhausted)"
            ),
        )
    return reclaimed


def claim_agent_dispatches(
    *,
    store: SQLiteStore,
    workspace: WorkspaceManagerProtocol,
    supervisor: ProcessSupervisorProtocol,
    resource_pool: ResourcePoolProtocol | None,
    project_dir: Path,
    run_dir: Path,
    work_dir: Path,
    run: RunRow,
    max_parallel: int,
    inputs: Mapping[str, Any],
    base_env: Mapping[str, str],
    workspace_cfg: Mapping[str, Any],
    now: float | None = None,
) -> list[dict[str, Any]]:
    """Claim up to ``max_parallel`` ready business ``agent`` tasks and write their ``order.md`` files."""
    if run.status is not RunStatus.RUNNING:
        return []

    ts = time.time() if now is None else now
    mounts = tuple(workspace_cfg.get("mounts") or ())
    protected_paths = tuple(workspace_cfg.get("protected_paths") or ())
    editable_redir = bool(workspace_cfg.get("python_editable_redirect", False))

    claimed: list[dict[str, Any]] = []
    while True:
        with store.transaction():
            running_agents = store.list_tasks(run.run_id, kind=TaskKind.AGENT, statuses=(TaskStatus.RUNNING,))
            if len(running_agents) >= int(max_parallel):
                break
            ready_agents = store.list_tasks(run.run_id, kind=TaskKind.AGENT, statuses=(TaskStatus.READY,))
            if not ready_agents:
                break
            task = max(ready_agents, key=_dispatch_priority)
            dispatch_num = task.dispatch_count + 1
            updated_task = replace(
                task,
                status=TaskStatus.RUNNING,
                dispatch_count=dispatch_num,
                started_at=task.started_at if task.started_at is not None else ts,
            )
            disp_row = DispatchRow(
                run_id=run.run_id,
                task_id=task.task_id,
                dispatch=dispatch_num,
                status=DispatchStatus.RUNNING,
                order_path="",
                started_at=ts,
                last_activity_at=ts,
            )
            store.update_task(updated_task)
            store.insert_dispatch(disp_row)

        task_dir = run_dir / "tasks" / task.task_id
        task_dir.mkdir(parents=True, exist_ok=True)
        try:
            wt_path_str = task.worktree_path
            base_commit = task.base_commit
            parent_tid = task.parent_task_id
            ref_tids_json = task.ref_task_ids_json

            if task.workdir_json and not wt_path_str:
                spec = WorkdirSpec.from_mapping(json.loads(task.workdir_json))
                base_commit = resolve_task_base_commit(
                    store=store,
                    project_dir=project_dir,
                    run=run,
                    spec=spec,
                )
                wt_path = workspace.prepare_worktree(
                    project_dir=project_dir,
                    run_id=run.run_id,
                    task_id=task.task_id,
                    spec=spec,
                    root_commit=run.root_commit or base_commit,
                    mounts=mounts,
                    python_editable_redirect=editable_redir,
                )
                wt_path_str = str(wt_path)
                if parent_tid is None:
                    parent_tid = spec.source_task_id or (spec.parents[0] if spec.parents else None)
                ref_tids_json = json.dumps(list(spec.parents))

            active_watches = reconcile_task_watch_jobs(
                store=store,
                supervisor=supervisor,
                resource_pool=resource_pool,
                run_id=run.run_id,
                task_id=task.task_id,
                now=ts,
            )

            updated_task = replace(
                updated_task,
                worktree_path=wt_path_str,
                base_commit=base_commit,
                parent_task_id=parent_tid,
                ref_task_ids_json=ref_tids_json,
            )

            task_env = {**dict(base_env), **json.loads(task.env_json or "{}")}
            order_abs, _ = write_work_order(
                run=run,
                task=updated_task,
                dispatch=dispatch_num,
                project_dir=project_dir,
                run_dir=run_dir,
                work_dir=work_dir,
                task_dir=task_dir,
                inputs=inputs,
                env=task_env,
                protected_paths=protected_paths,
                mounts=mounts,
                active_watch_jobs=active_watches,
            )
            order_rel = (
                order_abs.resolve().relative_to(project_dir.resolve()).as_posix()
                if order_abs.resolve().is_relative_to(project_dir.resolve())
                else order_abs.as_posix()
            )
        except BaseException:
            with store.transaction():
                current = store.get_task(run.run_id, task.task_id)
                if current is not None and current.dispatch_count == dispatch_num:
                    store.update_task(
                        replace(
                            current,
                            status=TaskStatus.READY,
                            dispatch_count=task.dispatch_count,
                            started_at=task.started_at,
                        )
                    )
                store.delete_dispatch(run.run_id, task.task_id, dispatch_num)
            raise

        with store.transaction():
            store.update_task(updated_task)
            store.update_dispatch(replace(disp_row, order_path=order_rel))

        claimed.append(
            {
                "task_id": task.task_id,
                "task_name": task.name,
                "title": task.title,
                # The work order is written now, before the agent states its purpose, so its title is the method's
                "display_title": display_title(task.name, task.title, ""),
                "role": task.role or "agent",
                "agent_name": f"grove-{run.method_name}-{task.role or 'agent'}",
                "dispatch": dispatch_num,
                "order_path": order_rel,
                "prompt": build_dispatch_prompt(order_rel),
            }
        )

    return claimed


def acquire_waiter_lease_if_needed(
    *,
    store: SQLiteStore,
    run_id: str,
    now: float | None = None,
) -> bool:
    """Atomically acquire singleton ``runs.waiter_lease_until`` when background scripts or stall timers are active."""
    ts = time.time() if now is None else float(now)
    with store.transaction():
        run = store.get_run(run_id)
        if run is None:
            return False

        active_scripts = store.list_tasks(
            run_id,
            kind=TaskKind.SCRIPT,
            statuses=(TaskStatus.READY, TaskStatus.RUNNING),
        )
        active_jobs = store.list_jobs(run_id, origin="script", active_only=True)
        needs_waiter = (run.status is RunStatus.STALLED) or (
            run.status is RunStatus.RUNNING and (bool(active_scripts) or bool(active_jobs))
        )
        if not needs_waiter:
            return False

        if run.waiter_lease_until is not None and run.waiter_lease_until > ts:
            return False

        run.waiter_lease_until = ts + WAITER_SPAWN_RESERVATION_SECONDS
        run.updated_at = ts
        store.update_run(run)
        return True


__all__ = [
    "MAX_ABNORMAL_EXIT_RETRIES",
    "SUBAGENT_WATCH_ORIGIN",
    "WAITER_HEARTBEAT_TTL_SECONDS",
    "WAITER_LEASE_MARGIN_SECONDS",
    "WAITER_SPAWN_RESERVATION_SECONDS",
    "GroveDoneValidationError",
    "acquire_waiter_lease_if_needed",
    "claim_agent_dispatches",
    "reclaim_exited_agents",
    "reclaim_stale_agents",
    "reconcile_task_watch_jobs",
    "resolve_git_ref_sha",
    "resolve_task_base_commit",
    "validate_and_record_done",
]
