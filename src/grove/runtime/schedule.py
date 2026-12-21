"""Work-order claiming, singleton waiter lease, abnormal-exit recovery, and ``grove_done`` verification."""

from __future__ import annotations

import json
import subprocess
import time
from collections.abc import Mapping, Sequence
from dataclasses import replace
from pathlib import Path
from typing import Any, Final

from grove.runtime._contracts import (
    CommitSnapshot,
    DispatchRow,
    JobRow,
    ProcessSupervisorProtocol,
    ResourcePoolProtocol,
    RunRow,
    WorkdirSpec,
    WorkspaceManagerProtocol,
)
from grove.runtime._proc import NO_WINDOW
from grove.runtime.orders import build_dispatch_prompt, write_work_order
from grove.runtime.store import SQLiteStore
from grove.spec import (
    ACTIVE_JOB_STATUSES,
    MAX_WAIT_SECONDS,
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
SUBAGENT_WATCH_ORIGIN: Final[str] = "subagent_watch"


class GroveDoneValidationError(ValueError):
    """Recoverable ``grove_done`` verification rejection so the subagent remedies the issue immediately."""

    def __init__(self, code: str, message: str, *, details: Mapping[str, Any] | None = None) -> None:
        self.code = code
        self.details = dict(details or {})
        super().__init__(message)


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


def reconcile_task_watch_jobs(
    *,
    store: SQLiteStore,
    supervisor: ProcessSupervisorProtocol,
    resource_pool: ResourcePoolProtocol | None,
    run_id: str,
    task_id: str,
    now: float | None = None,
) -> list[JobRow]:
    """Reconcile any ``subagent_watch`` jobs owned by ``task_id`` and return those still active."""
    ts = time.time() if now is None else float(now)
    watch_jobs = store.list_jobs(run_id, task_id=task_id, origin=SUBAGENT_WATCH_ORIGIN)
    still_active: list[JobRow] = []
    for job in watch_jobs:
        if job.status not in ACTIVE_JOB_STATUSES:
            continue
        inspected = supervisor.inspect_job(job)
        if inspected != job:
            store.update_job(inspected)
        if inspected.status in ACTIVE_JOB_STATUSES:
            still_active.append(inspected)
        else:
            if resource_pool is not None:
                resource_pool.release_for_holder(run_id=run_id, holder_id=inspected.job_id)
            store.release_leases_for_holder(run_id, inspected.job_id, released_at=ts)
    return still_active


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
        with store.transaction():
            # Mark running dispatches as ABORTED
            for disp in store.list_dispatches(run_id, task_id=tid):
                if disp.status is DispatchStatus.RUNNING:
                    dur = max(0.0, ts - disp.started_at)
                    store.update_dispatch(
                        replace(
                            disp,
                            status=DispatchStatus.ABORTED,
                            error_reason=FailReason.AGENT_ABORTED,
                            error_message="Subagent exited without calling grove_done",
                            finished_at=ts,
                            duration_seconds=dur,
                        )
                    )

            if task.retry_count < MAX_ABNORMAL_EXIT_RETRIES:
                # Re-queue cleanly (preserving active watch jobs for crash re-attach!)
                store.update_task(
                    replace(
                        task,
                        status=TaskStatus.READY,
                        retry_count=task.retry_count + 1,
                    )
                )
            else:
                # Retry budget exhausted -> terminate any leftover watch jobs and enqueue TaskFailed(AGENT_ABORTED)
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
                        "message": (
                            f"Subagent exited abnormally without calling grove_done "
                            f"after {task.dispatch_count} dispatches "
                            f"(retry limit {MAX_ABNORMAL_EXIT_RETRIES} exhausted)"
                        ),
                        "duration": total_dur,
                        "finished_at": ts,
                    },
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
    """Claim up to ``max_parallel`` ready business ``agent`` tasks and write their ``order.md`` files.

    Selection and the ``READY -> RUNNING`` flip happen inside one ``BEGIN IMMEDIATE`` transaction per
    task, so two callers can never claim the same task: the loser re-reads inside its own transaction,
    sees the task ``RUNNING``, and moves on. The work-order file is written after the claim commits; if
    that write fails the claim is rolled back (task back to ``READY``, dispatch row removed).
    """
    if run.status is not RunStatus.RUNNING:
        return []

    ts = time.time() if now is None else now
    mounts = tuple(workspace_cfg.get("mounts") or ())
    protected_paths = tuple(workspace_cfg.get("protected_paths") or ())
    editable_redir = bool(workspace_cfg.get("python_editable_redirect", False))

    claimed: list[dict[str, Any]] = []
    while True:
        # 1. Claim ONE task atomically: re-count in-flight agents, take the first READY task, flip it
        #    RUNNING and record its dispatch number.
        with store.transaction():
            running_agents = store.list_tasks(run.run_id, kind=TaskKind.AGENT, statuses=(TaskStatus.RUNNING,))
            if len(running_agents) >= int(max_parallel):
                break
            ready_agents = store.list_tasks(run.run_id, kind=TaskKind.AGENT, statuses=(TaskStatus.READY,))
            if not ready_agents:
                break
            task = ready_agents[0]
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
            )
            store.update_task(updated_task)
            store.insert_dispatch(disp_row)

        # 2. Outside the transaction: prepare the worktree, reconcile watched children, write order.md.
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
            # Roll the claim back so the task is picked up by a later grove_next instead of hanging RUNNING.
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

        # 3. Persist the resolved worktree metadata and the order path now that order.md exists.
        with store.transaction():
            store.update_task(updated_task)
            store.update_dispatch(replace(disp_row, order_path=order_rel))

        claimed.append(
            {
                "task_id": task.task_id,
                "task_name": task.name,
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

        run.waiter_lease_until = ts + float(MAX_WAIT_SECONDS) + WAITER_LEASE_MARGIN_SECONDS
        run.updated_at = ts
        store.update_run(run)
        return True


def validate_and_record_done(
    *,
    store: SQLiteStore,
    workspace: WorkspaceManagerProtocol,
    supervisor: ProcessSupervisorProtocol,
    resource_pool: ResourcePoolProtocol | None,
    project_dir: Path,
    run_dir: Path,
    run: RunRow,
    task_id: str,
    dispatch: int,
    status: str,
    summary: str,
    mounts: Sequence[str] = (),
    now: float | None = None,
) -> CommitSnapshot | None:
    """Validate deliverables & active watch jobs for ``grove_done``, snapshot worktree, and enqueue terminal event."""
    if status not in ("ok", "failed"):
        raise GroveDoneValidationError("invalid_status", f"status must be 'ok' or 'failed', got {status!r}")

    task = store.get_task(run.run_id, task_id)
    if task is None:
        raise GroveDoneValidationError("unknown_task", f"Task {task_id!r} does not exist in run {run.run_id!r}")
    if task.kind is not TaskKind.AGENT:
        raise GroveDoneValidationError("invalid_task_kind", f"Task {task_id!r} is a script task, not an agent task")
    if task.status is not TaskStatus.RUNNING:
        raise GroveDoneValidationError(
            "task_not_running",
            f"Task {task_id!r} is in status {str(task.status)!r}, expected 'running'",
        )
    if dispatch != task.dispatch_count:
        raise GroveDoneValidationError(
            "stale_dispatch",
            f"Dispatch mismatch for task {task_id!r}: got dispatch={dispatch}, active dispatch={task.dispatch_count}",
        )

    disp_row = store.get_dispatch(run.run_id, task_id, dispatch)
    if disp_row is None or disp_row.status is not DispatchStatus.RUNNING:
        raise GroveDoneValidationError(
            "invalid_dispatch",
            f"Dispatch #{dispatch} for task {task_id!r} is not currently active",
        )

    ts = time.time() if now is None else float(now)

    # Physical anti-drop gate #3 (Spec 4.2): block grove_done while any subagent_watch job is still running!
    active_watches = reconcile_task_watch_jobs(
        store=store,
        supervisor=supervisor,
        resource_pool=resource_pool,
        run_id=run.run_id,
        task_id=task_id,
        now=ts,
    )
    if active_watches:
        active_desc = ", ".join(f"{j.job_id} (from_offset={j.last_offset})" for j in active_watches)
        raise GroveDoneValidationError(
            "active_watch_job",
            (
                f"Cannot complete task {task_id!r} while managed grove_watch child process(es) are still running: "
                f"{active_desc}. Continue monitoring with grove_watch until exit, or pass kill=True to terminate first."
            ),
            details={"active_job_ids": [j.job_id for j in active_watches]},
        )

    task_dir = (run_dir / "tasks" / task_id).resolve()
    task_dir.mkdir(parents=True, exist_ok=True)

    # Deliverable presence & non-empty verification when status == "ok"
    if status == "ok":
        deliverables: list[str] = json.loads(task.deliverables_json or "[]")
        missing_or_empty: list[str] = []
        for rel in deliverables:
            candidate = (task_dir / rel).resolve()
            if not candidate.is_relative_to(task_dir) or not candidate.is_file():
                missing_or_empty.append(f"{rel} (missing at {task_dir / rel})")
            elif candidate.stat().st_size == 0:
                missing_or_empty.append(f"{rel} (empty 0-byte file at {task_dir / rel})")

        if missing_or_empty:
            raise GroveDoneValidationError(
                "deliverable_missing",
                (
                    f"Deliverable validation failed for task {task_id!r}: "
                    f"{'; '.join(missing_or_empty)}. Write non-empty file(s) and call grove_done again."
                ),
                details={"missing_deliverables": missing_or_empty},
            )

    # Finalize Git worktree snapshot if present
    snapshot: CommitSnapshot | None = None
    if task.worktree_path and Path(task.worktree_path).exists():
        patch_out = task_dir / "patch.diff"
        snapshot = workspace.finalize_worktree(
            project_dir=project_dir,
            run_id=run.run_id,
            task_id=task_id,
            worktree_path=Path(task.worktree_path),
            base_commit=task.base_commit or run.root_commit or "HEAD",
            patch_out_path=patch_out,
            parent_task_id=task.parent_task_id,
            ref_task_ids=tuple(json.loads(task.ref_task_ids_json or "[]")),
            mounts=mounts,
        )

    dur = max(0.0, ts - disp_row.started_at)
    commit_payload = snapshot.to_commit_info().to_dict() if snapshot is not None else None

    with store.transaction():
        store.update_dispatch(
            replace(
                disp_row,
                status=DispatchStatus.OK if status == "ok" else DispatchStatus.FAILED,
                summary=summary,
                error_reason=None if status == "ok" else FailReason.AGENT_FAILED,
                error_message=None if status == "ok" else summary,
                finished_at=ts,
                duration_seconds=dur,
            )
        )
        # Keep TaskRow.status == RUNNING here; Phase 2 Deliver flips TaskRow.status FIRST inside BEGIN IMMEDIATE!
        store.update_task(
            replace(
                task,
                summary=summary,
                base_commit=snapshot.base_commit if snapshot is not None else task.base_commit,
                head_commit=snapshot.head_commit if snapshot is not None else task.head_commit,
                diff_stat=snapshot.diff_stat if snapshot is not None else task.diff_stat,
                patch_path=(
                    str(snapshot.patch_path)
                    if (snapshot is not None and snapshot.patch_path is not None)
                    else task.patch_path
                ),
            )
        )
        if status == "ok":
            store.enqueue_event(
                run.run_id,
                EventKind.TASK_DONE,
                task_id=task_id,
                created_at=ts,
                idempotency_key=f"task_term:{task_id}",
                payload={
                    "summary": summary,
                    "output_json": {},
                    "exit_code": 0,
                    "duration": dur,
                    "finished_at": ts,
                    "commit": commit_payload,
                },
            )
        else:
            store.enqueue_event(
                run.run_id,
                EventKind.TASK_FAILED,
                task_id=task_id,
                created_at=ts,
                idempotency_key=f"task_term:{task_id}",
                payload={
                    "reason": str(FailReason.AGENT_FAILED),
                    "message": summary or "Subagent reported status='failed'",
                    "output_json": {},
                    "duration": dur,
                    "finished_at": ts,
                    "commit": commit_payload,
                },
            )

    return snapshot


__all__ = [
    "MAX_ABNORMAL_EXIT_RETRIES",
    "SUBAGENT_WATCH_ORIGIN",
    "WAITER_LEASE_MARGIN_SECONDS",
    "GroveDoneValidationError",
    "acquire_waiter_lease_if_needed",
    "claim_agent_dispatches",
    "reclaim_exited_agents",
    "reconcile_task_watch_jobs",
    "resolve_git_ref_sha",
    "resolve_task_base_commit",
    "validate_and_record_done",
]
