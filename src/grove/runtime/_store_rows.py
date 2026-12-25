"""Row-to-dataclass mappers for ``grove.runtime.store``."""

from __future__ import annotations

import sqlite3

from grove.runtime._contracts import (
    DispatchRow,
    EventRow,
    JobRow,
    LeaseRow,
    RunRow,
    TaskRow,
)
from grove.spec import (
    DispatchStatus,
    EventKind,
    FailReason,
    JobStatus,
    RunStatus,
    TaskKind,
    TaskStatus,
)


def _row_to_run(row: sqlite3.Row) -> RunRow:
    return RunRow(
        run_id=row["run_id"],
        method_name=row["method_name"],
        method_dir=row["method_dir"],
        project_dir=row["project_dir"],
        status=RunStatus(row["status"]),
        seed=int(row["seed"]),
        config_json=row["config_json"],
        state_json=row["state_json"],
        event_cursor=int(row["event_cursor"]),
        headline=row["headline"],
        pending_headline=row["pending_headline"],
        finish_reason=row["finish_reason"],
        finish_summary=row["finish_summary"],
        finish_task_id=row["finish_task_id"] if "finish_task_id" in tuple(row.keys()) else None,
        attention_message=row["attention_message"],
        root_commit=row["root_commit"],
        dashboard_url=row["dashboard_url"],
        waiter_lease_until=float(row["waiter_lease_until"]) if row["waiter_lease_until"] is not None else None,
        wall_seconds=float(row["wall_seconds"]),
        active_seconds=float(row["active_seconds"]),
        agent_seconds=float(row["agent_seconds"]),
        resource_seconds_json=row["resource_seconds_json"],
        created_at=float(row["created_at"]),
        updated_at=float(row["updated_at"]),
        finished_at=float(row["finished_at"]) if row["finished_at"] is not None else None,
    )


def _row_to_event(row: sqlite3.Row) -> EventRow:
    return EventRow(
        seq=int(row["seq"]),
        run_id=row["run_id"],
        kind=EventKind(row["kind"]),
        payload_json=row["payload_json"],
        task_id=row["task_id"],
        delivered=bool(row["delivered"]),
        created_at=float(row["created_at"]),
        delivered_at=float(row["delivered_at"]) if row["delivered_at"] is not None else None,
        idempotency_key=row["idempotency_key"],
        checkpoint_state_json=row["checkpoint_state_json"],
    )


def _row_to_task(row: sqlite3.Row) -> TaskRow:
    return TaskRow(
        task_id=row["task_id"],
        run_id=row["run_id"],
        name=row["name"],
        kind=TaskKind(row["kind"]),
        status=TaskStatus(row["status"]),
        role=row["role"],
        tag=row["tag"],
        brief=row["brief"],
        deliverables_json=row["deliverables_json"],
        argv_json=row["argv_json"],
        cwd_spec=row["cwd_spec"],
        workdir_json=row["workdir_json"],
        resources_json=row["resources_json"],
        watch_json=row["watch_json"],
        env_json=row["env_json"],
        meta_json=row["meta_json"],
        timeout_seconds=float(row["timeout_seconds"]) if row["timeout_seconds"] is not None else None,
        dispatch_count=int(row["dispatch_count"]),
        retry_count=int(row["retry_count"]),
        max_retries=int(row["max_retries"]) if "max_retries" in tuple(row.keys()) and row["max_retries"] else 0,
        parent_task_id=row["parent_task_id"],
        ref_task_ids_json=row["ref_task_ids_json"],
        worktree_path=row["worktree_path"],
        base_commit=row["base_commit"],
        head_commit=row["head_commit"],
        diff_stat=row["diff_stat"],
        patch_path=row["patch_path"],
        summary=row["summary"],
        output_json=row["output_json"],
        error_reason=FailReason(row["error_reason"]) if row["error_reason"] is not None else None,
        error_message=row["error_message"],
        matched_line=row["matched_line"],
        exit_code=int(row["exit_code"]) if row["exit_code"] is not None else None,
        log_path=row["log_path"],
        created_event_seq=int(row["created_event_seq"]),
        created_at=float(row["created_at"]),
        started_at=float(row["started_at"]) if row["started_at"] is not None else None,
        finished_at=float(row["finished_at"]) if row["finished_at"] is not None else None,
        title=row["title"],
    )


def _row_to_dispatch(row: sqlite3.Row) -> DispatchRow:
    keys = tuple(row.keys())
    raw_act = row["last_activity_at"] if "last_activity_at" in keys else None
    raw_tx = row["transcript_path"] if "transcript_path" in keys else None
    return DispatchRow(
        run_id=row["run_id"],
        task_id=row["task_id"],
        dispatch=int(row["dispatch"]),
        status=DispatchStatus(row["status"]),
        order_path=row["order_path"],
        agent_session_id=row["agent_session_id"],
        summary=row["summary"],
        error_reason=FailReason(row["error_reason"]) if row["error_reason"] is not None else None,
        error_message=row["error_message"],
        started_at=float(row["started_at"]),
        finished_at=float(row["finished_at"]) if row["finished_at"] is not None else None,
        duration_seconds=float(row["duration_seconds"]) if row["duration_seconds"] is not None else None,
        last_activity_at=float(raw_act) if raw_act is not None else None,
        transcript_path=str(raw_tx) if raw_tx is not None else None,
    )


def _row_to_job(row: sqlite3.Row) -> JobRow:
    return JobRow(
        job_id=row["job_id"],
        run_id=row["run_id"],
        task_id=row["task_id"],
        status=JobStatus(row["status"]),
        argv_json=row["argv_json"],
        cwd=row["cwd"],
        origin=row["origin"],
        env_json=row["env_json"],
        watch_json=row["watch_json"],
        resources_json=row["resources_json"],
        pid=int(row["pid"]) if row["pid"] is not None else None,
        pgid=int(row["pgid"]) if row["pgid"] is not None else None,
        proc_create_time=float(row["proc_create_time"]) if row["proc_create_time"] is not None else None,
        log_path=row["log_path"],
        hb_path=row["hb_path"],
        exit_path=row["exit_path"],
        output_json_path=row["output_json_path"],
        last_offset=int(row["last_offset"]),
        exit_code=int(row["exit_code"]) if row["exit_code"] is not None else None,
        term_reason=FailReason(row["term_reason"]) if row["term_reason"] is not None else None,
        matched_line=row["matched_line"],
        output_json=row["output_json"],
        timeout_seconds=float(row["timeout_seconds"]) if row["timeout_seconds"] is not None else None,
        started_at=float(row["started_at"]),
        heartbeat_at=float(row["heartbeat_at"]) if row["heartbeat_at"] is not None else None,
        finished_at=float(row["finished_at"]) if row["finished_at"] is not None else None,
    )


def _row_to_lease(row: sqlite3.Row) -> LeaseRow:
    return LeaseRow(
        lease_id=row["lease_id"],
        run_id=row["run_id"],
        pool_name=row["pool_name"],
        token=row["token"],
        holder_kind=row["holder_kind"],
        holder_id=row["holder_id"],
        acquired_at=float(row["acquired_at"]),
        expires_at=float(row["expires_at"]) if row["expires_at"] is not None else None,
        released_at=float(row["released_at"]) if row["released_at"] is not None else None,
    )
