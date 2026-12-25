"""SQLite DDL schema, atomic filesystem writers, and ``GROVE_HOME`` project registry helpers."""

from __future__ import annotations

import hashlib
import json
import os
import re
import tempfile
import time
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from grove.runtime._atomic import replace_file
from grove.spec import resolve_grove_home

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
    title TEXT,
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
    max_retries INTEGER NOT NULL DEFAULT 0,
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
    last_activity_at REAL,
    transcript_path TEXT,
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
