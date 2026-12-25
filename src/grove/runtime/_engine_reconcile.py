"""Phase 1 (Reconcile) and stall backoff transitions for ``RuntimeEngine``."""

from __future__ import annotations

import json
import os
import time
from pathlib import Path

from grove.runtime._contracts import (
    JobRow,
    ProcessSupervisorProtocol,
    ResourcePoolProtocol,
    RunRow,
)
from grove.runtime._engine_context import (
    STALL_BACKOFF_SCHEDULE,
    read_stall_state,
    write_stall_state,
)
from grove.runtime.schedule import reclaim_stale_agents
from grove.runtime.store import SQLiteStore
from grove.spec import (
    ACTIVE_JOB_STATUSES,
    DEFAULT_AGENT_IDLE_TIMEOUT_SECONDS,
    EventKind,
    FailReason,
    JobStatus,
    RunStatus,
    TaskStatus,
    parse_duration_seconds,
)


def _clock_text(stamp: float | None) -> str:
    return time.strftime("%H:%M:%S", time.localtime(stamp)) if stamp else "—"


def _last_output_time(log_path: str | None) -> float | None:
    if not log_path:
        return None
    try:
        return os.path.getmtime(log_path)
    except OSError:
        return None


def lost_job_detail(supervisor: ProcessSupervisorProtocol, job: JobRow) -> str:
    """What is known when a job is declared lost, for the task's failure message.

    A job is declared lost only once its wrapper has gone unseen for a while (``runtime/jobs.py``), so this
    says how long that was and when the wrapper was last heard from.
    """
    confirm = float(getattr(supervisor, "lost_confirm_seconds", 0.0) or 0.0)
    return (
        f"wrapper not seen for {confirm:g}s on end; last heartbeat {_clock_text(job.heartbeat_at)}; "
        f"last output {_clock_text(_last_output_time(job.log_path))}; log {job.log_path or '—'}"
    )


def _failure_message(job: JobRow, reason: object, lost_detail: str | None) -> str:
    message = f"Script job {job.job_id} terminated with reason={reason} (exit_code={job.exit_code})"
    if reason == FailReason.LOST and lost_detail:
        return f"{message}; {lost_detail}"
    return message


def _enqueue_reconciled_job_event(
    store: SQLiteStore, run_id: str, inspected: JobRow, now: float, *, lost_detail: str | None = None
) -> None:
    """Enqueue idempotent ``TASK_DONE`` or ``TASK_FAILED`` for a terminated script job."""
    finished_ts = inspected.finished_at or now
    dur = max(0.0, finished_ts - inspected.started_at)
    try:
        out_obj = json.loads(inspected.output_json or "{}")
        if not isinstance(out_obj, dict):
            out_obj = {}
    except json.JSONDecodeError:
        out_obj = {}

    if inspected.status is JobStatus.EXITED and inspected.exit_code == 0 and inspected.term_reason is None:
        store.enqueue_event(
            run_id,
            EventKind.TASK_DONE,
            task_id=inspected.task_id,
            created_at=finished_ts,
            idempotency_key=f"task_term:{inspected.task_id}",
            payload={
                "summary": "",
                "output_json": out_obj,
                "exit_code": 0,
                "duration": dur,
                "log_path": inspected.log_path or None,
                "finished_at": finished_ts,
            },
        )
        return

    if inspected.term_reason is not None:
        reason = inspected.term_reason
    elif inspected.status is JobStatus.KILLED:
        reason = FailReason.KILLED
    elif inspected.status is JobStatus.LOST:
        reason = FailReason.LOST
    else:
        reason = FailReason.EXIT

    store.enqueue_event(
        run_id,
        EventKind.TASK_FAILED,
        task_id=inspected.task_id,
        created_at=finished_ts,
        idempotency_key=f"task_term:{inspected.task_id}",
        payload={
            "reason": str(reason),
            "message": _failure_message(inspected, reason, lost_detail),
            "matched_line": inspected.matched_line,
            "output_json": out_obj,
            "exit_code": inspected.exit_code,
            "duration": dur,
            "log_path": inspected.log_path or None,
            "finished_at": finished_ts,
        },
    )


def _resolve_agent_idle_timeout(run: RunRow | None) -> float | None:
    if run is None:
        return DEFAULT_AGENT_IDLE_TIMEOUT_SECONDS
    try:
        cfg = json.loads(run.config_json or "{}")
    except json.JSONDecodeError:
        return DEFAULT_AGENT_IDLE_TIMEOUT_SECONDS
    raw = (cfg.get("run") or {}).get("agent_idle_timeout") if isinstance(cfg, dict) else None
    if raw is None:
        return DEFAULT_AGENT_IDLE_TIMEOUT_SECONDS
    if isinstance(raw, (int, float)) and not isinstance(raw, bool) and float(raw) == 0.0:
        return None
    try:
        return parse_duration_seconds(raw)
    except ValueError:
        return DEFAULT_AGENT_IDLE_TIMEOUT_SECONDS


def _job_fail_reason(inspected: JobRow) -> FailReason:
    if inspected.term_reason is not None:
        return inspected.term_reason
    if inspected.status is JobStatus.KILLED:
        return FailReason.KILLED
    if inspected.status is JobStatus.LOST:
        return FailReason.LOST
    return FailReason.EXIT


_NON_RETRYABLE_SCRIPT_REASONS: frozenset[FailReason] = frozenset(
    {FailReason.GUARD_VIOLATION, FailReason.KILLED, FailReason.MATCHED_ABORT}
)


def _try_retry_transient_script(store: SQLiteStore, run_id: str, inspected: JobRow) -> bool:
    """Re-queue ``inspected.task_id`` as ``READY`` when a transient script failure has remaining ``max_retries``."""
    if inspected.status is JobStatus.EXITED and inspected.exit_code == 0 and inspected.term_reason is None:
        return False
    reason = _job_fail_reason(inspected)
    if reason in _NON_RETRYABLE_SCRIPT_REASONS:
        return False
    from dataclasses import replace

    t_row = store.get_task(run_id, inspected.task_id)
    if t_row is None or t_row.retry_count >= t_row.max_retries:
        return False
    store.update_task(
        replace(
            t_row,
            status=TaskStatus.READY,
            retry_count=t_row.retry_count + 1,
        )
    )
    return True


def phase1_reconcile(
    supervisor: ProcessSupervisorProtocol,
    store: SQLiteStore,
    resource_pool: ResourcePoolProtocol,
    run_id: str,
    *,
    run_dir: Path | None = None,
    project_dir: Path | None = None,
) -> None:
    """Phase 1 (Reconcile): inspect active script jobs, release finished leases, and reclaim stale agents."""
    active_jobs = store.list_jobs(run_id, origin="script", active_only=True)
    now = time.time()
    for job in active_jobs:
        inspected = supervisor.inspect_job(job)
        if inspected != job:
            store.update_job(inspected)
        if inspected.status in ACTIVE_JOB_STATUSES:
            continue

        resource_pool.release_for_holder(run_id=run_id, holder_id=inspected.job_id)
        store.release_leases_for_holder(run_id, inspected.job_id, released_at=inspected.finished_at or now)
        if _try_retry_transient_script(store, run_id, inspected):
            continue
        detail = lost_job_detail(supervisor, inspected) if inspected.status is JobStatus.LOST else None
        _enqueue_reconciled_job_event(store, run_id, inspected, now, lost_detail=detail)

    idle_timeout = _resolve_agent_idle_timeout(store.get_run(run_id))
    if idle_timeout is not None:
        reclaim_stale_agents(
            store=store,
            supervisor=supervisor,
            resource_pool=resource_pool,
            run_id=run_id,
            idle_timeout_seconds=idle_timeout,
            now=now,
            run_dir=run_dir,
            project_dir=project_dir,
        )


def wakeup_stalled_run_if_due(store: SQLiteStore, run_id: str, rdir, now: float) -> None:
    """Flip a ``STALLED`` run back to ``RUNNING`` and enqueue ``RESUMED`` once its backoff elapses."""
    stall = read_stall_state(rdir)
    wake_at = stall.get("wake_at")
    if wake_at is None or now < float(wake_at):
        return
    delay = max(0.0, float(stall.get("delay") or 0.0))
    write_stall_state(rdir, retries=int(stall.get("retries", 0)), wake_at=None, delay=0.0)
    with store.transaction():
        latest = store.get_run(run_id)
        if latest is not None and latest.status is RunStatus.STALLED:
            latest.status = RunStatus.RUNNING
            latest.updated_at = now
            store.update_run(latest)
            store.enqueue_event(run_id, EventKind.RESUMED, payload={"after": delay}, created_at=now)


def update_post_advance_stall(store: SQLiteStore, run: RunRow, rdir) -> None:
    """Transition an idle ``RUNNING`` run into ``STALLED`` backoff or ``ATTENTION``."""
    if run.status is not RunStatus.RUNNING:
        return
    if store.list_undelivered_events(run.run_id):
        return
    if store.list_tasks(run.run_id, statuses=(TaskStatus.READY, TaskStatus.RUNNING)):
        return

    now_s = time.time()
    stall = read_stall_state(rdir)
    retries = int(stall.get("retries", 0))
    if retries < len(STALL_BACKOFF_SCHEDULE):
        delay = STALL_BACKOFF_SCHEDULE[retries]
        write_stall_state(rdir, retries=retries + 1, wake_at=now_s + delay, delay=delay)
        run.status = RunStatus.STALLED
    else:
        run.status = RunStatus.ATTENTION
        run.attention_message = (
            f"Run stalled with zero active tasks after {len(STALL_BACKOFF_SCHEDULE)} backoff retries"
        )
    run.updated_at = now_s
    store.update_run(run)
