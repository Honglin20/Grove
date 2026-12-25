"""ACID SQLite WAL persistence layer and atomic filesystem helpers for Grove v0.3.1."""

from __future__ import annotations

import json
import sqlite3
import time
from collections.abc import Iterable, Iterator, Mapping
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from grove.runtime._contracts import EventRow, RunRow, TaskRow
from grove.runtime._store_jobs import _StoreJobsLeasesMixin
from grove.runtime._store_rows import (
    _row_to_dispatch,
    _row_to_event,
    _row_to_job,
    _row_to_lease,
    _row_to_run,
    _row_to_task,
)
from grove.runtime._store_schema import (
    _SCHEMA_DDL,
    _SLUG_CLEAN_RE,
    project_registry_id,
    update_project_registry,
    write_json_atomic,
    write_text_atomic,
)
from grove.spec import (
    SPARSE_STATE_CHECKPOINT_INTERVAL,
    EventKind,
    TaskKind,
    TaskStatus,
)


class SQLiteStore(_StoreJobsLeasesMixin):
    """WAL-mode SQLite persistence engine for Grove runs (``master-plan.md`` §4.1)."""

    def __init__(self, db_path: Path, *, busy_timeout_ms: int = 30000) -> None:
        self.db_path: Path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._busy_timeout_ms = int(busy_timeout_ms)
        self._conn = sqlite3.connect(
            str(self.db_path),
            timeout=max(1.0, self._busy_timeout_ms / 1000.0),
            isolation_level=None,
            check_same_thread=False,
        )
        self._conn.row_factory = sqlite3.Row
        self._sp_counter = 0
        self._configure_and_migrate()

    @property
    def conn(self) -> sqlite3.Connection:
        """Underlying autocommit-mode ``sqlite3.Connection`` (for ``ResourcePool`` & queries)."""
        return self._conn

    @property
    def connection(self) -> sqlite3.Connection:
        """Alias for ``conn``."""
        return self._conn

    def _configure_and_migrate(self) -> None:
        self._conn.execute(f"PRAGMA busy_timeout = {self._busy_timeout_ms}")
        self._conn.execute("PRAGMA journal_mode = WAL")
        self._conn.execute("PRAGMA synchronous = NORMAL")
        self._conn.execute("PRAGMA foreign_keys = ON")
        self._conn.executescript(_SCHEMA_DDL)
        cols = {str(r["name"]) for r in self._conn.execute("PRAGMA table_info(runs)").fetchall()}
        if "finish_task_id" not in cols:
            self._conn.execute("ALTER TABLE runs ADD COLUMN finish_task_id TEXT")
        disp_cols = {str(r["name"]) for r in self._conn.execute("PRAGMA table_info(dispatches)").fetchall()}
        if "last_activity_at" not in disp_cols:
            self._conn.execute("ALTER TABLE dispatches ADD COLUMN last_activity_at REAL")
        if "transcript_path" not in disp_cols:
            self._conn.execute("ALTER TABLE dispatches ADD COLUMN transcript_path TEXT")
        task_cols = {str(r["name"]) for r in self._conn.execute("PRAGMA table_info(tasks)").fetchall()}
        if "title" not in task_cols:
            self._conn.execute("ALTER TABLE tasks ADD COLUMN title TEXT")
        if "max_retries" not in task_cols:
            self._conn.execute("ALTER TABLE tasks ADD COLUMN max_retries INTEGER NOT NULL DEFAULT 0")

    def close(self) -> None:
        self._conn.close()

    def __enter__(self) -> SQLiteStore:
        return self

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        self.close()

    @contextmanager
    def transaction(self) -> Iterator[sqlite3.Connection]:
        """Execute an atomic ``BEGIN IMMEDIATE`` write transaction (or nested ``SAVEPOINT``)."""
        if not self._conn.in_transaction:
            self._conn.execute("BEGIN IMMEDIATE")
            try:
                yield self._conn
            except BaseException:
                if self._conn.in_transaction:
                    self._conn.execute("ROLLBACK")
                raise
            else:
                if self._conn.in_transaction:
                    self._conn.execute("COMMIT")
        else:
            self._sp_counter += 1
            sp_name = f"grove_sp_{self._sp_counter}"
            self._conn.execute(f"SAVEPOINT {sp_name}")
            try:
                yield self._conn
            except BaseException:
                self._conn.execute(f"ROLLBACK TO SAVEPOINT {sp_name}")
                self._conn.execute(f"RELEASE SAVEPOINT {sp_name}")
                raise
            else:
                self._conn.execute(f"RELEASE SAVEPOINT {sp_name}")

    # ------------------------------------------------------------------
    # 1. runs
    # ------------------------------------------------------------------

    def insert_run(self, run: RunRow) -> None:
        with self.transaction():
            self._conn.execute(
                """
                INSERT INTO runs (
                    run_id, method_name, method_dir, project_dir, status, seed,
                    config_json, state_json, event_cursor, headline, pending_headline,
                    finish_reason, finish_summary, finish_task_id, attention_message, root_commit,
                    dashboard_url, waiter_lease_until, wall_seconds, active_seconds,
                    agent_seconds, resource_seconds_json, created_at, updated_at, finished_at
                ) VALUES (
                    ?, ?, ?, ?, ?, ?,
                    ?, ?, ?, ?, ?,
                    ?, ?, ?, ?, ?,
                    ?, ?, ?, ?,
                    ?, ?, ?, ?, ?
                )
                """,
                (
                    run.run_id,
                    run.method_name,
                    run.method_dir,
                    run.project_dir,
                    str(run.status),
                    run.seed,
                    run.config_json,
                    run.state_json,
                    run.event_cursor,
                    run.headline,
                    run.pending_headline,
                    run.finish_reason,
                    run.finish_summary,
                    run.finish_task_id,
                    run.attention_message,
                    run.root_commit,
                    run.dashboard_url,
                    run.waiter_lease_until,
                    run.wall_seconds,
                    run.active_seconds,
                    run.agent_seconds,
                    run.resource_seconds_json,
                    run.created_at,
                    run.updated_at,
                    run.finished_at,
                ),
            )

    def update_run(self, run: RunRow) -> None:
        with self.transaction():
            self._conn.execute(
                """
                UPDATE runs SET
                    method_name = ?, method_dir = ?, project_dir = ?, status = ?, seed = ?,
                    config_json = ?, state_json = ?, event_cursor = ?, headline = ?,
                    pending_headline = ?, finish_reason = ?, finish_summary = ?, finish_task_id = ?,
                    attention_message = ?, root_commit = ?, dashboard_url = ?,
                    waiter_lease_until = ?, wall_seconds = ?, active_seconds = ?,
                    agent_seconds = ?, resource_seconds_json = ?, updated_at = ?, finished_at = ?
                WHERE run_id = ?
                """,
                (
                    run.method_name,
                    run.method_dir,
                    run.project_dir,
                    str(run.status),
                    run.seed,
                    run.config_json,
                    run.state_json,
                    run.event_cursor,
                    run.headline,
                    run.pending_headline,
                    run.finish_reason,
                    run.finish_summary,
                    run.finish_task_id,
                    run.attention_message,
                    run.root_commit,
                    run.dashboard_url,
                    run.waiter_lease_until,
                    run.wall_seconds,
                    run.active_seconds,
                    run.agent_seconds,
                    run.resource_seconds_json,
                    run.updated_at,
                    run.finished_at,
                    run.run_id,
                ),
            )

    def get_run(self, run_id: str) -> RunRow | None:
        row = self._conn.execute("SELECT * FROM runs WHERE run_id = ?", (run_id,)).fetchone()
        return _row_to_run(row) if row is not None else None

    # ------------------------------------------------------------------
    # 2. events
    # ------------------------------------------------------------------

    def enqueue_event(
        self,
        run_id: str,
        kind: EventKind,
        *,
        payload: Mapping[str, Any] | None = None,
        task_id: str | None = None,
        created_at: float | None = None,
        idempotency_key: str | None = None,
    ) -> EventRow:
        now = time.time() if created_at is None else float(created_at)
        payload_str = json.dumps(dict(payload or {}), ensure_ascii=False)
        with self.transaction():
            if idempotency_key is not None:
                existing = self._conn.execute(
                    "SELECT * FROM events WHERE idempotency_key = ?",
                    (idempotency_key,),
                ).fetchone()
                if existing is not None:
                    return _row_to_event(existing)

            cursor = self._conn.execute(
                """
                INSERT INTO events (
                    run_id, kind, payload_json, task_id, delivered, created_at, idempotency_key
                ) VALUES (?, ?, ?, ?, 0, ?, ?)
                """,
                (run_id, str(kind), payload_str, task_id, now, idempotency_key),
            )
            seq = int(cursor.lastrowid or 0)
            inserted = self._conn.execute("SELECT * FROM events WHERE seq = ?", (seq,)).fetchone()
            assert inserted is not None
            return _row_to_event(inserted)

    def list_undelivered_events(self, run_id: str) -> list[EventRow]:
        rows = self._conn.execute(
            "SELECT * FROM events WHERE run_id = ? AND delivered = 0 ORDER BY seq ASC",
            (run_id,),
        ).fetchall()
        return [_row_to_event(r) for r in rows]

    def get_event(self, run_id: str, seq: int) -> EventRow | None:
        row = self._conn.execute(
            "SELECT * FROM events WHERE run_id = ? AND seq = ?",
            (run_id, int(seq)),
        ).fetchone()
        return _row_to_event(row) if row is not None else None

    def list_events(self, run_id: str, *, delivered_only: bool = False) -> list[EventRow]:
        if delivered_only:
            rows = self._conn.execute(
                "SELECT * FROM events WHERE run_id = ? AND delivered = 1 ORDER BY seq ASC",
                (run_id,),
            ).fetchall()
        else:
            rows = self._conn.execute(
                "SELECT * FROM events WHERE run_id = ? ORDER BY seq ASC",
                (run_id,),
            ).fetchall()
        return [_row_to_event(r) for r in rows]

    def mark_event_delivered(
        self,
        run_id: str,
        seq: int,
        *,
        state_json: str,
        delivered_at: float | None = None,
    ) -> bool:
        ts = time.time() if delivered_at is None else float(delivered_at)
        sparse_checkpoint = (
            state_json
            if (SPARSE_STATE_CHECKPOINT_INTERVAL > 0 and seq % SPARSE_STATE_CHECKPOINT_INTERVAL == 0)
            else None
        )
        with self.transaction():
            cursor = self._conn.execute(
                """
                UPDATE events
                SET delivered = 1, delivered_at = ?, checkpoint_state_json = ?
                WHERE run_id = ? AND seq = ? AND delivered = 0
                """,
                (ts, sparse_checkpoint, run_id, seq),
            )
            if cursor.rowcount != 1:
                return False
            self._conn.execute(
                """
                UPDATE runs
                SET state_json = ?, event_cursor = MAX(event_cursor, ?), updated_at = ?
                WHERE run_id = ?
                """,
                (state_json, seq, ts, run_id),
            )
            return True

    # ------------------------------------------------------------------
    # 3. tasks
    # ------------------------------------------------------------------

    def next_task_id(self, run_id: str) -> str:
        idx = self.count_tasks(run_id) + 1
        while True:
            candidate = f"t-{idx:04d}"
            exists = self._conn.execute("SELECT 1 FROM tasks WHERE task_id = ?", (candidate,)).fetchone()
            if exists is None:
                return candidate
            idx += 1

    def count_tasks(self, run_id: str) -> int:
        row = self._conn.execute("SELECT COUNT(*) AS cnt FROM tasks WHERE run_id = ?", (run_id,)).fetchone()
        return int(row["cnt"]) if row is not None else 0

    def insert_task(self, task: TaskRow) -> None:
        with self.transaction():
            self._conn.execute(
                """
                INSERT INTO tasks (
                    task_id, run_id, name, kind, status, role, tag, brief,
                    deliverables_json, argv_json, cwd_spec, workdir_json,
                    resources_json, watch_json, env_json, meta_json,
                    timeout_seconds, dispatch_count, retry_count,
                    parent_task_id, ref_task_ids_json, worktree_path,
                    base_commit, head_commit, diff_stat, patch_path,
                    summary, output_json, error_reason, error_message,
                    matched_line, exit_code, log_path, created_event_seq,
                    created_at, started_at, finished_at, title, max_retries
                ) VALUES (
                    ?, ?, ?, ?, ?, ?, ?, ?,
                    ?, ?, ?, ?,
                    ?, ?, ?, ?,
                    ?, ?, ?,
                    ?, ?, ?,
                    ?, ?, ?, ?,
                    ?, ?, ?, ?,
                    ?, ?, ?, ?,
                    ?, ?, ?, ?, ?
                )
                """,
                (
                    task.task_id,
                    task.run_id,
                    task.name,
                    str(task.kind),
                    str(task.status),
                    task.role,
                    task.tag,
                    task.brief,
                    task.deliverables_json,
                    task.argv_json,
                    task.cwd_spec,
                    task.workdir_json,
                    task.resources_json,
                    task.watch_json,
                    task.env_json,
                    task.meta_json,
                    task.timeout_seconds,
                    task.dispatch_count,
                    task.retry_count,
                    task.parent_task_id,
                    task.ref_task_ids_json,
                    task.worktree_path,
                    task.base_commit,
                    task.head_commit,
                    task.diff_stat,
                    task.patch_path,
                    task.summary,
                    task.output_json,
                    str(task.error_reason) if task.error_reason is not None else None,
                    task.error_message,
                    task.matched_line,
                    task.exit_code,
                    task.log_path,
                    task.created_event_seq,
                    task.created_at,
                    task.started_at,
                    task.finished_at,
                    task.title,
                    task.max_retries,
                ),
            )

    def update_task(self, task: TaskRow) -> None:
        with self.transaction():
            self._conn.execute(
                """
                UPDATE tasks SET
                    status = ?, dispatch_count = ?, retry_count = ?,
                    parent_task_id = ?, ref_task_ids_json = ?, worktree_path = ?,
                    base_commit = ?, head_commit = ?, diff_stat = ?, patch_path = ?,
                    summary = ?, output_json = ?, error_reason = ?, error_message = ?,
                    matched_line = ?, exit_code = ?, log_path = ?,
                    started_at = ?, finished_at = ?
                WHERE run_id = ? AND task_id = ?
                """,
                (
                    str(task.status),
                    task.dispatch_count,
                    task.retry_count,
                    task.parent_task_id,
                    task.ref_task_ids_json,
                    task.worktree_path,
                    task.base_commit,
                    task.head_commit,
                    task.diff_stat,
                    task.patch_path,
                    task.summary,
                    task.output_json,
                    str(task.error_reason) if task.error_reason is not None else None,
                    task.error_message,
                    task.matched_line,
                    task.exit_code,
                    task.log_path,
                    task.started_at,
                    task.finished_at,
                    task.run_id,
                    task.task_id,
                ),
            )

    def get_task(self, run_id: str, task_id: str) -> TaskRow | None:
        row = self._conn.execute(
            "SELECT * FROM tasks WHERE run_id = ? AND task_id = ?",
            (run_id, task_id),
        ).fetchone()
        return _row_to_task(row) if row is not None else None

    def list_tasks(
        self,
        run_id: str,
        *,
        kind: TaskKind | None = None,
        statuses: Iterable[TaskStatus | str] | None = None,
        names: Iterable[str] | None = None,
    ) -> list[TaskRow]:
        clauses = ["run_id = ?"]
        params: list[Any] = [run_id]
        if kind is not None:
            clauses.append("kind = ?")
            params.append(str(kind))
        if statuses is not None:
            st_list = [str(s) for s in statuses]
            if not st_list:
                return []
            placeholders = ", ".join("?" for _ in st_list)
            clauses.append(f"status IN ({placeholders})")
            params.extend(st_list)
        if names is not None:
            n_list = [str(n) for n in names]
            if not n_list:
                return []
            placeholders = ", ".join("?" for _ in n_list)
            clauses.append(f"name IN ({placeholders})")
            params.extend(n_list)

        sql = f"SELECT * FROM tasks WHERE {' AND '.join(clauses)} ORDER BY created_at ASC, task_id ASC"
        rows = self._conn.execute(sql, params).fetchall()
        return [_row_to_task(r) for r in rows]


__all__ = [
    "_SCHEMA_DDL",
    "_SLUG_CLEAN_RE",
    "SQLiteStore",
    "_row_to_dispatch",
    "_row_to_event",
    "_row_to_job",
    "_row_to_lease",
    "_row_to_run",
    "_row_to_task",
    "project_registry_id",
    "update_project_registry",
    "write_json_atomic",
    "write_text_atomic",
]
