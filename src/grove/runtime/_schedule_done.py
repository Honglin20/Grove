"""``grove_done`` verification, watch-job reconciliation, and worktree snapshot finalization."""

from __future__ import annotations

import json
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
    TaskRow,
    WorkspaceManagerProtocol,
)
from grove.runtime.store import SQLiteStore
from grove.spec import (
    ACTIVE_JOB_STATUSES,
    DispatchStatus,
    EventKind,
    FailReason,
    TaskKind,
    TaskStatus,
    deliverable_rel_path,
)

SUBAGENT_WATCH_ORIGIN: Final[str] = "subagent_watch"


class GroveDoneValidationError(ValueError):
    """Recoverable ``grove_done`` verification rejection so the subagent remedies the issue immediately."""

    def __init__(self, code: str, message: str, *, details: Mapping[str, Any] | None = None) -> None:
        self.code = code
        self.details = dict(details or {})
        super().__init__(message)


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


def _verify_active_dispatch(
    store: SQLiteStore,
    run_id: str,
    task_id: str,
    dispatch: int,
    status: str,
) -> tuple[TaskRow, DispatchRow]:
    if status not in ("ok", "failed"):
        raise GroveDoneValidationError("invalid_status", f"status must be 'ok' or 'failed', got {status!r}")

    task = store.get_task(run_id, task_id)
    if task is None:
        raise GroveDoneValidationError("unknown_task", f"Task {task_id!r} does not exist in run {run_id!r}")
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

    disp_row = store.get_dispatch(run_id, task_id, dispatch)
    if disp_row is None or disp_row.status is not DispatchStatus.RUNNING:
        raise GroveDoneValidationError(
            "invalid_dispatch",
            f"Dispatch #{dispatch} for task {task_id!r} is not currently active",
        )
    return task, disp_row


def _verify_deliverables_present(task: TaskRow, task_dir: Path) -> None:
    raw_deliverables = json.loads(task.deliverables_json or "[]")
    missing_or_empty: list[str] = []
    if isinstance(raw_deliverables, list):
        for entry in raw_deliverables:
            rel = deliverable_rel_path(entry).strip()
            if not rel:
                continue
            candidate = (task_dir / rel).resolve()
            if not candidate.is_relative_to(task_dir) or not candidate.is_file():
                missing_or_empty.append(f"{rel} (missing at {task_dir / rel})")
            elif candidate.stat().st_size == 0:
                missing_or_empty.append(f"{rel} (empty 0-byte file at {task_dir / rel})")

    if missing_or_empty:
        raise GroveDoneValidationError(
            "deliverable_missing",
            (
                f"Deliverable validation failed for task {task.task_id!r}: "
                f"{'; '.join(missing_or_empty)}. Write non-empty file(s) and call grove_done again."
            ),
            details={"missing_deliverables": missing_or_empty},
        )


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
    task, disp_row = _verify_active_dispatch(store, run.run_id, task_id, dispatch, status)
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
    if status == "ok":
        _verify_deliverables_present(task, task_dir)

    snapshot: CommitSnapshot | None = None
    if task.worktree_path and Path(task.worktree_path).exists():
        snapshot = workspace.finalize_worktree(
            project_dir=project_dir,
            run_id=run.run_id,
            task_id=task_id,
            worktree_path=Path(task.worktree_path),
            base_commit=task.base_commit or run.root_commit or "HEAD",
            patch_out_path=task_dir / "patch.diff",
            parent_task_id=task.parent_task_id,
            ref_task_ids=tuple(json.loads(task.ref_task_ids_json or "[]")),
            mounts=mounts,
        )

    dur = max(0.0, ts - disp_row.started_at)
    commit_payload = snapshot.to_commit_info().to_dict() if snapshot is not None else None
    is_ok = status == "ok"

    with store.transaction():
        store.update_dispatch(
            replace(
                disp_row,
                status=DispatchStatus.OK if is_ok else DispatchStatus.FAILED,
                summary=summary,
                error_reason=None if is_ok else FailReason.AGENT_FAILED,
                error_message=None if is_ok else summary,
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
        event_kind = EventKind.TASK_DONE if is_ok else EventKind.TASK_FAILED
        payload: dict[str, Any] = (
            {
                "summary": summary,
                "output_json": {},
                "exit_code": 0,
                "duration": dur,
                "finished_at": ts,
                "commit": commit_payload,
            }
            if is_ok
            else {
                "reason": str(FailReason.AGENT_FAILED),
                "message": summary or "Subagent reported status='failed'",
                "output_json": {},
                "duration": dur,
                "finished_at": ts,
                "commit": commit_payload,
            }
        )
        store.enqueue_event(
            run.run_id,
            event_kind,
            task_id=task_id,
            created_at=ts,
            idempotency_key=f"task_term:{task_id}",
            payload=payload,
        )

    return snapshot


__all__ = [
    "SUBAGENT_WATCH_ORIGIN",
    "GroveDoneValidationError",
    "reconcile_task_watch_jobs",
    "validate_and_record_done",
]
