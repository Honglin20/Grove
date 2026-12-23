"""Dispatches, jobs, and leases table operations mixin for ``SQLiteStore``."""

from __future__ import annotations

import sqlite3
import time
from collections.abc import Iterator
from contextlib import AbstractContextManager
from typing import Any

from grove.runtime._contracts import DispatchRow, JobRow, LeaseRow
from grove.runtime._store_rows import _row_to_dispatch, _row_to_job, _row_to_lease
from grove.spec import ACTIVE_JOB_STATUSES


def _job_params(job: JobRow) -> tuple[Any, ...]:
    return (
        job.job_id,
        job.run_id,
        job.task_id,
        str(job.status),
        job.argv_json,
        job.cwd,
        job.origin,
        job.env_json,
        job.watch_json,
        job.resources_json,
        job.pid,
        job.pgid,
        job.proc_create_time,
        job.log_path,
        job.hb_path,
        job.exit_path,
        job.output_json_path,
        job.last_offset,
        job.exit_code,
        str(job.term_reason) if job.term_reason is not None else None,
        job.matched_line,
        job.output_json,
        job.timeout_seconds,
        job.started_at,
        job.heartbeat_at,
        job.finished_at,
    )


class _StoreJobsLeasesMixin:
    """CRUD methods for ``dispatches``, ``jobs``, and ``leases`` tables."""

    _conn: sqlite3.Connection

    def transaction(self) -> AbstractContextManager[Iterator[sqlite3.Connection]] | Any:
        raise NotImplementedError

    # ------------------------------------------------------------------
    # 4. dispatches
    # ------------------------------------------------------------------

    def insert_dispatch(self, disp: DispatchRow) -> None:
        with self.transaction():
            self._conn.execute(
                """
                INSERT INTO dispatches (
                    run_id, task_id, dispatch, status, order_path, agent_session_id,
                    summary, error_reason, error_message, started_at, finished_at,
                    duration_seconds, last_activity_at, transcript_path
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    disp.run_id,
                    disp.task_id,
                    disp.dispatch,
                    str(disp.status),
                    disp.order_path,
                    disp.agent_session_id,
                    disp.summary,
                    str(disp.error_reason) if disp.error_reason is not None else None,
                    disp.error_message,
                    disp.started_at,
                    disp.finished_at,
                    disp.duration_seconds,
                    disp.last_activity_at,
                    disp.transcript_path,
                ),
            )

    def update_dispatch(self, disp: DispatchRow) -> None:
        with self.transaction():
            self._conn.execute(
                """
                UPDATE dispatches SET
                    status = ?, agent_session_id = ?, summary = ?,
                    error_reason = ?, error_message = ?,
                    finished_at = ?, duration_seconds = ?,
                    last_activity_at = ?, transcript_path = ?
                WHERE run_id = ? AND task_id = ? AND dispatch = ?
                """,
                (
                    str(disp.status),
                    disp.agent_session_id,
                    disp.summary,
                    str(disp.error_reason) if disp.error_reason is not None else None,
                    disp.error_message,
                    disp.finished_at,
                    disp.duration_seconds,
                    disp.last_activity_at,
                    disp.transcript_path,
                    disp.run_id,
                    disp.task_id,
                    disp.dispatch,
                ),
            )

    def touch_dispatch_activity(
        self,
        run_id: str,
        task_id: str,
        dispatch: int,
        *,
        now: float | None = None,
        transcript_path: str | None = None,
    ) -> None:
        """Record subagent heartbeat activity on a running dispatch row."""
        ts = time.time() if now is None else float(now)
        with self.transaction():
            if transcript_path:
                self._conn.execute(
                    """
                    UPDATE dispatches
                    SET last_activity_at = MAX(COALESCE(last_activity_at, 0.0), ?),
                        transcript_path = COALESCE(NULLIF(?, ''), transcript_path)
                    WHERE run_id = ? AND task_id = ? AND dispatch = ?
                    """,
                    (ts, transcript_path, run_id, task_id, int(dispatch)),
                )
            else:
                self._conn.execute(
                    """
                    UPDATE dispatches
                    SET last_activity_at = MAX(COALESCE(last_activity_at, 0.0), ?)
                    WHERE run_id = ? AND task_id = ? AND dispatch = ?
                    """,
                    (ts, run_id, task_id, int(dispatch)),
                )

    def get_dispatch(self, run_id: str, task_id: str, dispatch: int) -> DispatchRow | None:
        row = self._conn.execute(
            "SELECT * FROM dispatches WHERE run_id = ? AND task_id = ? AND dispatch = ?",
            (run_id, task_id, dispatch),
        ).fetchone()
        return _row_to_dispatch(row) if row is not None else None

    def list_dispatches(self, run_id: str, *, task_id: str | None = None) -> list[DispatchRow]:
        if task_id is not None:
            rows = self._conn.execute(
                "SELECT * FROM dispatches WHERE run_id = ? AND task_id = ? ORDER BY dispatch ASC",
                (run_id, task_id),
            ).fetchall()
        else:
            rows = self._conn.execute(
                "SELECT * FROM dispatches WHERE run_id = ? ORDER BY started_at ASC, dispatch ASC",
                (run_id,),
            ).fetchall()
        return [_row_to_dispatch(r) for r in rows]

    def delete_dispatch(self, run_id: str, task_id: str, dispatch: int) -> None:
        with self.transaction():
            self._conn.execute(
                "DELETE FROM dispatches WHERE run_id = ? AND task_id = ? AND dispatch = ?",
                (run_id, task_id, int(dispatch)),
            )

    # ------------------------------------------------------------------
    # 5. jobs
    # ------------------------------------------------------------------

    def next_job_id(self, run_id: str, task_id: str) -> str:
        row = self._conn.execute("SELECT COUNT(*) AS cnt FROM jobs WHERE run_id = ?", (run_id,)).fetchone()
        idx = (int(row["cnt"]) if row is not None else 0) + 1
        while True:
            candidate = f"j-{task_id}-{idx:04d}"
            exists = self._conn.execute("SELECT 1 FROM jobs WHERE job_id = ?", (candidate,)).fetchone()
            if exists is None:
                return candidate
            idx += 1

    def insert_job(self, job: JobRow) -> None:
        with self.transaction():
            self._conn.execute(
                """
                INSERT INTO jobs (
                    job_id, run_id, task_id, status, argv_json, cwd, origin,
                    env_json, watch_json, resources_json, pid, pgid, proc_create_time,
                    log_path, hb_path, exit_path, output_json_path, last_offset,
                    exit_code, term_reason, matched_line, output_json, timeout_seconds,
                    started_at, heartbeat_at, finished_at
                ) VALUES (
                    ?, ?, ?, ?, ?, ?, ?,
                    ?, ?, ?, ?, ?, ?,
                    ?, ?, ?, ?, ?,
                    ?, ?, ?, ?, ?,
                    ?, ?, ?
                )
                """,
                _job_params(job),
            )

    def update_job(self, job: JobRow) -> None:
        with self.transaction():
            self._conn.execute(
                """
                UPDATE jobs SET
                    status = ?, pid = ?, pgid = ?, proc_create_time = ?,
                    last_offset = ?, exit_code = ?, term_reason = ?, matched_line = ?,
                    output_json = ?, heartbeat_at = ?, finished_at = ?
                WHERE job_id = ?
                """,
                (
                    str(job.status),
                    job.pid,
                    job.pgid,
                    job.proc_create_time,
                    job.last_offset,
                    job.exit_code,
                    str(job.term_reason) if job.term_reason is not None else None,
                    job.matched_line,
                    job.output_json,
                    job.heartbeat_at,
                    job.finished_at,
                    job.job_id,
                ),
            )

    def get_job(self, job_id: str) -> JobRow | None:
        row = self._conn.execute("SELECT * FROM jobs WHERE job_id = ?", (job_id,)).fetchone()
        return _row_to_job(row) if row is not None else None

    def delete_job(self, job_id: str) -> None:
        with self.transaction():
            self._conn.execute("DELETE FROM jobs WHERE job_id = ?", (job_id,))

    def replace_job(self, job: JobRow) -> None:
        with self.transaction():
            self._conn.execute(
                """
                INSERT OR REPLACE INTO jobs (
                    job_id, run_id, task_id, status, argv_json, cwd, origin,
                    env_json, watch_json, resources_json, pid, pgid, proc_create_time,
                    log_path, hb_path, exit_path, output_json_path, last_offset,
                    exit_code, term_reason, matched_line, output_json, timeout_seconds,
                    started_at, heartbeat_at, finished_at
                ) VALUES (
                    ?, ?, ?, ?, ?, ?, ?,
                    ?, ?, ?, ?, ?, ?,
                    ?, ?, ?, ?, ?,
                    ?, ?, ?, ?, ?,
                    ?, ?, ?
                )
                """,
                _job_params(job),
            )

    def list_jobs(
        self,
        run_id: str,
        *,
        task_id: str | None = None,
        origin: str | None = None,
        active_only: bool = False,
    ) -> list[JobRow]:
        clauses = ["run_id = ?"]
        params: list[Any] = [run_id]
        if task_id is not None:
            clauses.append("task_id = ?")
            params.append(task_id)
        if origin is not None:
            clauses.append("origin = ?")
            params.append(origin)
        if active_only:
            active_vals = [str(s) for s in ACTIVE_JOB_STATUSES]
            placeholders = ", ".join("?" for _ in active_vals)
            clauses.append(f"status IN ({placeholders})")
            params.extend(active_vals)

        sql = f"SELECT * FROM jobs WHERE {' AND '.join(clauses)} ORDER BY started_at ASC, job_id ASC"
        rows = self._conn.execute(sql, params).fetchall()
        return [_row_to_job(r) for r in rows]

    # ------------------------------------------------------------------
    # 6. leases
    # ------------------------------------------------------------------

    def insert_lease(self, lease: LeaseRow) -> None:
        with self.transaction():
            self._conn.execute(
                """
                INSERT INTO leases (
                    lease_id, run_id, pool_name, token, holder_kind, holder_id,
                    acquired_at, expires_at, released_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    lease.lease_id,
                    lease.run_id,
                    lease.pool_name,
                    lease.token,
                    lease.holder_kind,
                    lease.holder_id,
                    lease.acquired_at,
                    lease.expires_at,
                    lease.released_at,
                ),
            )

    def list_leases(
        self,
        run_id: str | None = None,
        *,
        pool_name: str | None = None,
        active_only: bool = False,
    ) -> list[LeaseRow]:
        clauses: list[str] = []
        params: list[Any] = []
        if run_id is not None:
            clauses.append("run_id = ?")
            params.append(run_id)
        if pool_name is not None:
            clauses.append("pool_name = ?")
            params.append(pool_name)
        if active_only:
            clauses.append("released_at IS NULL")
        where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        rows = self._conn.execute(
            f"SELECT * FROM leases {where_sql} ORDER BY acquired_at ASC, lease_id ASC",
            params,
        ).fetchall()
        return [_row_to_lease(r) for r in rows]

    def list_active_leases(self, pool_name: str | None = None) -> list[LeaseRow]:
        return self.list_leases(pool_name=pool_name, active_only=True)

    def release_leases_for_holder(
        self,
        run_id: str,
        holder_id: str,
        *,
        released_at: float | None = None,
    ) -> int:
        ts = time.time() if released_at is None else float(released_at)
        with self.transaction():
            cur = self._conn.execute(
                "UPDATE leases SET released_at = ? WHERE run_id = ? AND holder_id = ? AND released_at IS NULL",
                (ts, run_id, holder_id),
            )
            return int(cur.rowcount or 0)
