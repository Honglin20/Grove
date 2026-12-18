"""ACID SQLite WAL persistence layer and atomic filesystem helpers for Grove v0.3.1.

Implements:
- WAL journal mode + explicit ``BEGIN IMMEDIATE`` write transactions + cross-process busy timeout
- Nested savepoint support so composable operations roll back cleanly without corrupting outer state
- Six canonical tables (``runs``, ``events``, ``tasks``, ``dispatches``, ``jobs``, ``leases``) mapping 1:1
  to ``grove.runtime._contracts`` row dataclasses
- Single-copy ``runs.state_json`` overwrite on event delivery with optional sparse checkpoints every
  ``SPARSE_STATE_CHECKPOINT_INTERVAL`` (200) events
- Atomic ``os.replace`` JSON/text writers and ``GROVE_HOME`` multi-project registry updates
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import sqlite3
import tempfile
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterable, Iterator, Mapping, Sequence

from grove.runtime._atomic import replace_file
from grove.runtime._contracts import (
    DispatchRow,
    EventRow,
    JobRow,
    LeaseRow,
    RunRow,
    TaskRow,
)
from grove.spec import (
    ACTIVE_JOB_STATUSES,
    SPARSE_STATE_CHECKPOINT_INTERVAL,
    DispatchStatus,
    EventKind,
    FailReason,
    JobStatus,
    RunStatus,
    TaskKind,
    TaskStatus,
    resolve_grove_home,
)

_SLUG_CLEAN_RE = re.compile(r"[^a-zA-Z0-9._-]+")

_SCHEMA_DDL = """
CREATE TABLE IF NOT EXISTS runs (
    run_id TEXT PRIMARY KEY,
    method_name TEXT NOT NULL,
    method_dir TEXT NOT NULL,
    project_dir TEXT NOT NULL,
    status TEXT NOT NULL,
    seed INTEGER NOT NULL,
    config_json TEXT NOT NULL DEFAULT '{}',
    state_json TEXT NOT NULL DEFAULT '{}',
    event_cursor INTEGER NOT NULL DEFAULT 0,
    headline TEXT NOT NULL DEFAULT '',
    pending_headline TEXT,
    finish_reason TEXT,
    finish_summary TEXT,
    finish_task_id TEXT,
    attention_message TEXT,
    root_commit TEXT,
    dashboard_url TEXT,
    waiter_lease_until REAL,
    wall_seconds REAL NOT NULL DEFAULT 0.0,
    active_seconds REAL NOT NULL DEFAULT 0.0,
    agent_seconds REAL NOT NULL DEFAULT 0.0,
    resource_seconds_json TEXT NOT NULL DEFAULT '{}',
    created_at REAL NOT NULL DEFAULT 0.0,
    updated_at REAL NOT NULL DEFAULT 0.0,
    finished_at REAL
);

CREATE TABLE IF NOT EXISTS events (
    seq INTEGER PRIMARY KEY AUTOINCREMENT,
    run_id TEXT NOT NULL,
    kind TEXT NOT NULL,
    payload_json TEXT NOT NULL DEFAULT '{}',
    task_id TEXT,
    delivered INTEGER NOT NULL DEFAULT 0,
    created_at REAL NOT NULL DEFAULT 0.0,
    delivered_at REAL,
    idempotency_key TEXT UNIQUE,
    checkpoint_state_json TEXT
);

CREATE INDEX IF NOT EXISTS idx_events_run_delivered ON events (run_id, delivered, seq);

CREATE TABLE IF NOT EXISTS tasks (
    task_id TEXT PRIMARY KEY,
    run_id TEXT NOT NULL,
    name TEXT NOT NULL,
    kind TEXT NOT NULL,
    status TEXT NOT NULL,
    role TEXT,
    tag TEXT,
    brief TEXT NOT NULL DEFAULT '',
    deliverables_json TEXT NOT NULL DEFAULT '[]',
    argv_json TEXT,
    cwd_spec TEXT,
    workdir_json TEXT,
    resources_json TEXT NOT NULL DEFAULT '{}',
    watch_json TEXT,
    env_json TEXT NOT NULL DEFAULT '{}',
    meta_json TEXT NOT NULL DEFAULT '{}',
    timeout_seconds REAL,
    dispatch_count INTEGER NOT NULL DEFAULT 0,
    retry_count INTEGER NOT NULL DEFAULT 0,
    parent_task_id TEXT,
    ref_task_ids_json TEXT NOT NULL DEFAULT '[]',
    worktree_path TEXT,
    base_commit TEXT,
    head_commit TEXT,
    diff_stat TEXT,
    patch_path TEXT,
    summary TEXT NOT NULL DEFAULT '',
    output_json TEXT NOT NULL DEFAULT '{}',
    error_reason TEXT,
    error_message TEXT,
    matched_line TEXT,
    exit_code INTEGER,
    log_path TEXT,
    created_event_seq INTEGER NOT NULL DEFAULT 0,
    created_at REAL NOT NULL DEFAULT 0.0,
    started_at REAL,
    finished_at REAL
);

CREATE INDEX IF NOT EXISTS idx_tasks_run_status ON tasks (run_id, kind, status);

CREATE TABLE IF NOT EXISTS dispatches (
    run_id TEXT NOT NULL,
    task_id TEXT NOT NULL,
    dispatch INTEGER NOT NULL,
    status TEXT NOT NULL,
    order_path TEXT NOT NULL,
    agent_session_id TEXT,
    summary TEXT NOT NULL DEFAULT '',
    error_reason TEXT,
    error_message TEXT,
    started_at REAL NOT NULL DEFAULT 0.0,
    finished_at REAL,
    duration_seconds REAL,
    PRIMARY KEY (run_id, task_id, dispatch)
);

CREATE INDEX IF NOT EXISTS idx_dispatches_run_task ON dispatches (run_id, task_id);

CREATE TABLE IF NOT EXISTS jobs (
    job_id TEXT PRIMARY KEY,
    run_id TEXT NOT NULL,
    task_id TEXT NOT NULL,
    status TEXT NOT NULL,
    argv_json TEXT NOT NULL,
    cwd TEXT NOT NULL,
    origin TEXT NOT NULL DEFAULT 'script',
    env_json TEXT NOT NULL DEFAULT '{}',
    watch_json TEXT,
    resources_json TEXT NOT NULL DEFAULT '{}',
    pid INTEGER,
    pgid INTEGER,
    proc_create_time REAL,
    log_path TEXT NOT NULL DEFAULT '',
    hb_path TEXT NOT NULL DEFAULT '',
    exit_path TEXT NOT NULL DEFAULT '',
    output_json_path TEXT NOT NULL DEFAULT '',
    last_offset INTEGER NOT NULL DEFAULT 0,
    exit_code INTEGER,
    term_reason TEXT,
    matched_line TEXT,
    output_json TEXT NOT NULL DEFAULT '{}',
    timeout_seconds REAL,
    started_at REAL NOT NULL DEFAULT 0.0,
    heartbeat_at REAL,
    finished_at REAL
);

CREATE INDEX IF NOT EXISTS idx_jobs_run_task ON jobs (run_id, task_id, status);

CREATE TABLE IF NOT EXISTS leases (
    lease_id TEXT PRIMARY KEY,
    run_id TEXT NOT NULL,
    pool_name TEXT NOT NULL,
    token TEXT NOT NULL,
    holder_kind TEXT NOT NULL,
    holder_id TEXT NOT NULL,
    acquired_at REAL NOT NULL DEFAULT 0.0,
    expires_at REAL,
    released_at REAL
);

CREATE INDEX IF NOT EXISTS idx_leases_active ON leases (pool_name, released_at);
CREATE INDEX IF NOT EXISTS idx_leases_holder ON leases (run_id, holder_id, released_at);
"""


def write_text_atomic(target: Path, content: str, *, mode: int | None = None) -> None:
    """Write ``content`` to ``target`` atomically via sibling temp file + ``os.replace``."""
    target = Path(target)
    target.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(
        prefix=f".{target.name}.",
        suffix=".tmp",
        dir=str(target.parent),
    )
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(content)
            handle.flush()
            os.fsync(handle.fileno())
        if mode is not None:
            os.chmod(tmp_path, mode)
        replace_file(tmp_path, target)
    except BaseException:
        tmp_path.unlink(missing_ok=True)
        raise


def write_json_atomic(target: Path, payload: Mapping[str, Any] | Sequence[Any]) -> None:
    """Serialize ``payload`` to formatted UTF-8 JSON and replace ``target`` atomically."""
    serialized = json.dumps(payload, indent=2, ensure_ascii=False) + "\n"
    write_text_atomic(target, serialized)


def project_registry_id(project_dir: Path) -> str:
    """Compute a deterministic filename stem ``<slug>-<hash12>`` for ``project_dir``."""
    resolved = Path(project_dir).resolve()
    raw_name = resolved.name or "project"
    slug = _SLUG_CLEAN_RE.sub("_", raw_name).strip("._-") or "project"
    digest = hashlib.sha256(str(resolved).encode("utf-8")).hexdigest()[:12]
    return f"{slug[:40]}-{digest}"


def update_project_registry(
    project_dir: Path,
    *,
    latest_run_id: str | None = None,
    updated_at: float | None = None,
    method_name: str | None = None,
    goal: str | None = None,
) -> Path:
    """Atomically register or update ``project_dir`` in ``<resolve_grove_home()>/projects/<id>.json``."""
    resolved_proj = Path(project_dir).resolve()
    projects_dir = resolve_grove_home() / "projects"
    projects_dir.mkdir(parents=True, exist_ok=True)
    reg_path = projects_dir / f"{project_registry_id(resolved_proj)}.json"

    existing: dict[str, Any] = {}
    if reg_path.exists():
        try:
            loaded = json.loads(reg_path.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                existing = loaded
        except (OSError, json.JSONDecodeError):
            existing = {}

    now = time.time() if updated_at is None else float(updated_at)
    record: dict[str, Any] = {
        "project_id": project_registry_id(resolved_proj),
        "project_name": resolved_proj.name or str(resolved_proj),
        "project_dir": str(resolved_proj),
        "updated_at": now,
        "latest_run_id": latest_run_id if latest_run_id is not None else existing.get("latest_run_id"),
    }
    if method_name is not None or "method_name" in existing:
        record["method_name"] = method_name if method_name is not None else existing.get("method_name")
    if goal is not None or "goal" in existing:
        record["goal"] = goal if goal is not None else existing.get("goal")

    write_json_atomic(reg_path, record)
    return reg_path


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
        finish_task_id=row["finish_task_id"] if "finish_task_id" in row.keys() else None,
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
    )


def _row_to_dispatch(row: sqlite3.Row) -> DispatchRow:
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


class SQLiteStore:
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

    def close(self) -> None:
        """Close the SQLite connection."""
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

    def list_runs(self) -> list[RunRow]:
        rows = self._conn.execute("SELECT * FROM runs ORDER BY created_at DESC").fetchall()
        return [_row_to_run(r) for r in rows]

    # ------------------------------------------------------------------
    # 2. events (with idempotency & single-copy state_json overwrite)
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
        """Return the event row ``seq`` of ``run_id`` (read inside the caller's transaction to be consistent)."""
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
        """Mark ``seq`` delivered, single-copy overwrite ``runs.state_json``, and write sparse checkpoint every 200 events.

        The event flip is conditional on ``delivered = 0`` and returns ``False`` (without touching the run row)
        when another caller already delivered it, so a stale read can never hand one event to the method twice.
        """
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
        count = self.count_tasks(run_id)
        idx = count + 1
        while True:
            candidate = f"t-{idx:04d}"
            exists = self._conn.execute(
                "SELECT 1 FROM tasks WHERE task_id = ?",
                (candidate,),
            ).fetchone()
            if exists is None:
                return candidate
            idx += 1

    def count_tasks(self, run_id: str) -> int:
        row = self._conn.execute(
            "SELECT COUNT(*) AS cnt FROM tasks WHERE run_id = ?",
            (run_id,),
        ).fetchone()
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
                    created_at, started_at, finished_at
                ) VALUES (
                    ?, ?, ?, ?, ?, ?, ?, ?,
                    ?, ?, ?, ?,
                    ?, ?, ?, ?,
                    ?, ?, ?,
                    ?, ?, ?,
                    ?, ?, ?, ?,
                    ?, ?, ?, ?,
                    ?, ?, ?, ?,
                    ?, ?, ?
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

    # ------------------------------------------------------------------
    # 4. dispatches
    # ------------------------------------------------------------------

    def insert_dispatch(self, disp: DispatchRow) -> None:
        with self.transaction():
            self._conn.execute(
                """
                INSERT INTO dispatches (
                    run_id, task_id, dispatch, status, order_path, agent_session_id,
                    summary, error_reason, error_message, started_at, finished_at, duration_seconds
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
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
                ),
            )

    def update_dispatch(self, disp: DispatchRow) -> None:
        with self.transaction():
            self._conn.execute(
                """
                UPDATE dispatches SET
                    status = ?, agent_session_id = ?, summary = ?,
                    error_reason = ?, error_message = ?,
                    finished_at = ?, duration_seconds = ?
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
                    disp.run_id,
                    disp.task_id,
                    disp.dispatch,
                ),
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
        """Remove a dispatch row (only used to roll back a claim whose work-order file could not be written)."""
        with self.transaction():
            self._conn.execute(
                "DELETE FROM dispatches WHERE run_id = ? AND task_id = ? AND dispatch = ?",
                (run_id, task_id, int(dispatch)),
            )

    # ------------------------------------------------------------------
    # 5. jobs
    # ------------------------------------------------------------------

    def next_job_id(self, run_id: str, task_id: str) -> str:
        row = self._conn.execute(
            "SELECT COUNT(*) AS cnt FROM jobs WHERE run_id = ?",
            (run_id,),
        ).fetchone()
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
                (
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
                ),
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
        """Remove a job row (only used to roll back a pre-spawn ``starting`` row when spawning failed)."""
        with self.transaction():
            self._conn.execute("DELETE FROM jobs WHERE job_id = ?", (job_id,))

    def replace_job(self, job: JobRow) -> None:
        """Overwrite the whole row of ``job.job_id`` (the authoritative post-spawn row replaces its reservation)."""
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
                (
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
                ),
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
                """
                UPDATE leases
                SET released_at = ?
                WHERE run_id = ? AND holder_id = ? AND released_at IS NULL
                """,
                (ts, run_id, holder_id),
            )
            return int(cur.rowcount or 0)


__all__ = [
    "SQLiteStore",
    "project_registry_id",
    "update_project_registry",
    "write_json_atomic",
    "write_text_atomic",
]
