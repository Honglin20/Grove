"""Internal typed data rows, value specs, and subsystem Protocols for ``grove.runtime``.

These frozen contracts are the shared boundary every runtime subsystem
(``run``, ``jobs``, ``workspace``, ``guard``, and the plot exporters) builds
against, so the files defining them stay unmodified by each subsystem.
Contains zero method-specific or domain-specific vocabulary.
"""

from __future__ import annotations

import json
import math
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from types import MappingProxyType
from typing import Any, Protocol, runtime_checkable

from grove.api import CommitInfo, freeze_json_value, thaw_json_value
from grove.spec import (
    DispatchStatus,
    EventKind,
    FailReason,
    HostName,
    JobStatus,
    RunStatus,
    TaskKind,
    TaskStatus,
    WatchEventKind,
    parse_duration_seconds,
)


def _ensure_non_negative_finite(value: float, *, name: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise TypeError(f"{name} must be numeric, got {type(value).__name__}")
    as_float = float(value)
    if not math.isfinite(as_float) or as_float < 0.0:
        raise ValueError(f"{name} must be finite and >= 0, got {value!r}")
    return as_float


# ---------------------------------------------------------------------------
# Four-Dimensional Academic Telemetry (grove-v3.md §5.6)
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class FourDimMetrics:
    """Domain-neutral four-dimensional runtime accounting metrics."""

    wall_seconds: float = 0.0
    active_seconds: float = 0.0
    agent_seconds: float = 0.0
    resource_seconds: Mapping[str, float] = field(default_factory=dict)

    def __post_init__(self) -> None:
        object.__setattr__(
            self, "wall_seconds", _ensure_non_negative_finite(self.wall_seconds, name="wall_seconds")
        )
        object.__setattr__(
            self, "active_seconds", _ensure_non_negative_finite(self.active_seconds, name="active_seconds")
        )
        object.__setattr__(
            self, "agent_seconds", _ensure_non_negative_finite(self.agent_seconds, name="agent_seconds")
        )
        if not isinstance(self.resource_seconds, Mapping):
            raise TypeError("resource_seconds must be a mapping of pool_name -> float")
        cleaned_res: dict[str, float] = {}
        for pool, secs in self.resource_seconds.items():
            if not isinstance(pool, str) or not pool.strip():
                raise ValueError("resource_seconds pool names must be non-empty strings")
            cleaned_res[pool.strip()] = _ensure_non_negative_finite(
                secs, name=f"resource_seconds[{pool!r}]"
            )
        object.__setattr__(self, "resource_seconds", MappingProxyType(cleaned_res))

    def to_dict(self) -> dict[str, Any]:
        return {
            "wall_seconds": self.wall_seconds,
            "active_seconds": self.active_seconds,
            "agent_seconds": self.agent_seconds,
            "resource_seconds": dict(self.resource_seconds),
        }

    @classmethod
    def from_dict(cls, payload: Mapping[str, Any]) -> FourDimMetrics:
        raw_res = payload.get("resource_seconds") or {}
        return cls(
            wall_seconds=float(payload.get("wall_seconds", 0.0)),
            active_seconds=float(payload.get("active_seconds", 0.0)),
            agent_seconds=float(payload.get("agent_seconds", 0.0)),
            resource_seconds=dict(raw_res),
        )


# ---------------------------------------------------------------------------
# Six Canonical SQLite Table Row Models (grove-v3.md §2 & §5.2)
# ---------------------------------------------------------------------------


@dataclass(slots=True)
class RunRow:
    """Row model for the ``runs`` table (single-copy ``state_json`` persistence)."""

    run_id: str
    method_name: str
    method_dir: str
    project_dir: str
    status: RunStatus
    seed: int
    config_json: str = "{}"
    state_json: str = "{}"
    event_cursor: int = 0
    headline: str = ""
    pending_headline: str | None = None
    finish_reason: str | None = None
    finish_summary: str | None = None
    finish_task_id: str | None = None
    attention_message: str | None = None
    root_commit: str | None = None
    dashboard_url: str | None = None
    waiter_lease_until: float | None = None
    wall_seconds: float = 0.0
    active_seconds: float = 0.0
    agent_seconds: float = 0.0
    resource_seconds_json: str = "{}"
    created_at: float = 0.0
    updated_at: float = 0.0
    finished_at: float | None = None

    def __post_init__(self) -> None:
        if not self.run_id or not self.run_id.strip():
            raise ValueError("RunRow.run_id must be non-empty")
        if not self.method_name or not self.method_name.strip():
            raise ValueError("RunRow.method_name must be non-empty")
        if not isinstance(self.status, RunStatus):
            self.status = RunStatus(self.status)
        if self.event_cursor < 0:
            raise ValueError("RunRow.event_cursor must be >= 0")

    def metrics(self) -> FourDimMetrics:
        parsed_resources = json.loads(self.resource_seconds_json) if self.resource_seconds_json else {}
        return FourDimMetrics(
            wall_seconds=self.wall_seconds,
            active_seconds=self.active_seconds,
            agent_seconds=self.agent_seconds,
            resource_seconds=parsed_resources,
        )


@dataclass(slots=True)
class EventRow:
    """Row model for the ``events`` table (compact event log; optional sparse checkpoints)."""

    seq: int
    run_id: str
    kind: EventKind
    payload_json: str = "{}"
    task_id: str | None = None
    delivered: bool = False
    created_at: float = 0.0
    delivered_at: float | None = None
    idempotency_key: str | None = None
    checkpoint_state_json: str | None = None

    def __post_init__(self) -> None:
        if isinstance(self.seq, bool) or not isinstance(self.seq, int) or self.seq < 1:
            raise ValueError(f"EventRow.seq must be an integer >= 1, got {self.seq!r}")
        if not self.run_id or not self.run_id.strip():
            raise ValueError("EventRow.run_id must be non-empty")
        if not isinstance(self.kind, EventKind):
            self.kind = EventKind(self.kind)


@dataclass(slots=True)
class TaskRow:
    """Row model for the ``tasks`` table."""

    task_id: str
    run_id: str
    name: str
    kind: TaskKind
    status: TaskStatus
    role: str | None = None
    title: str | None = None
    tag: str | None = None
    brief: str = ""
    deliverables_json: str = "[]"
    argv_json: str | None = None
    cwd_spec: str | None = None
    workdir_json: str | None = None
    resources_json: str = "{}"
    watch_json: str | None = None
    env_json: str = "{}"
    meta_json: str = "{}"
    timeout_seconds: float | None = None
    dispatch_count: int = 0
    retry_count: int = 0
    max_retries: int = 0
    parent_task_id: str | None = None
    ref_task_ids_json: str = "[]"
    worktree_path: str | None = None
    base_commit: str | None = None
    head_commit: str | None = None
    diff_stat: str | None = None
    patch_path: str | None = None
    summary: str = ""
    output_json: str = "{}"
    error_reason: FailReason | None = None
    error_message: str | None = None
    matched_line: str | None = None
    exit_code: int | None = None
    log_path: str | None = None
    created_event_seq: int = 0
    created_at: float = 0.0
    started_at: float | None = None
    finished_at: float | None = None

    def __post_init__(self) -> None:
        if not self.task_id or not self.task_id.strip():
            raise ValueError("TaskRow.task_id must be non-empty")
        if not self.run_id or not self.run_id.strip():
            raise ValueError("TaskRow.run_id must be non-empty")
        if not self.name or not self.name.strip():
            raise ValueError("TaskRow.name must be non-empty")
        if not isinstance(self.kind, TaskKind):
            self.kind = TaskKind(self.kind)
        if not isinstance(self.status, TaskStatus):
            self.status = TaskStatus(self.status)
        if self.error_reason is not None and not isinstance(self.error_reason, FailReason):
            self.error_reason = FailReason(self.error_reason)


@dataclass(slots=True)
class DispatchRow:
    """Row model for the ``dispatches`` table (work-order claims and completion receipts)."""

    run_id: str
    task_id: str
    dispatch: int
    status: DispatchStatus
    order_path: str
    agent_session_id: str | None = None
    summary: str = ""
    error_reason: FailReason | None = None
    error_message: str | None = None
    started_at: float = 0.0
    finished_at: float | None = None
    duration_seconds: float | None = None
    last_activity_at: float | None = None
    transcript_path: str | None = None

    def __post_init__(self) -> None:
        if isinstance(self.dispatch, bool) or not isinstance(self.dispatch, int) or self.dispatch < 1:
            raise ValueError(f"DispatchRow.dispatch must be an integer >= 1, got {self.dispatch!r}")
        if not isinstance(self.status, DispatchStatus):
            self.status = DispatchStatus(self.status)
        if self.error_reason is not None and not isinstance(self.error_reason, FailReason):
            self.error_reason = FailReason(self.error_reason)


@dataclass(slots=True)
class JobRow:
    """Row model for the ``jobs`` table (detached ``script`` tasks and ``grove_watch`` subprocesses)."""

    job_id: str
    run_id: str
    task_id: str
    status: JobStatus
    argv_json: str
    cwd: str
    origin: str = "script"
    env_json: str = "{}"
    watch_json: str | None = None
    resources_json: str = "{}"
    pid: int | None = None
    pgid: int | None = None
    proc_create_time: float | None = None
    log_path: str = ""
    hb_path: str = ""
    exit_path: str = ""
    output_json_path: str = ""
    last_offset: int = 0
    exit_code: int | None = None
    term_reason: FailReason | None = None
    matched_line: str | None = None
    output_json: str = "{}"
    timeout_seconds: float | None = None
    started_at: float = 0.0
    heartbeat_at: float | None = None
    finished_at: float | None = None

    def __post_init__(self) -> None:
        if not self.job_id or not self.job_id.strip():
            raise ValueError("JobRow.job_id must be non-empty")
        if not isinstance(self.status, JobStatus):
            self.status = JobStatus(self.status)
        if self.term_reason is not None and not isinstance(self.term_reason, FailReason):
            self.term_reason = FailReason(self.term_reason)
        if self.last_offset < 0:
            raise ValueError("JobRow.last_offset must be >= 0")


@dataclass(slots=True)
class LeaseRow:
    """Row model for the ``leases`` table (atomic resource token and singleton waiter locks)."""

    lease_id: str
    run_id: str
    pool_name: str
    token: str
    holder_kind: str
    holder_id: str
    acquired_at: float = 0.0
    expires_at: float | None = None
    released_at: float | None = None

    def __post_init__(self) -> None:
        for attr_name in ("lease_id", "run_id", "pool_name", "token", "holder_kind", "holder_id"):
            val = getattr(self, attr_name)
            if not isinstance(val, str) or not val.strip():
                raise ValueError(f"LeaseRow.{attr_name} must be a non-empty string")


# ---------------------------------------------------------------------------
# Streaming Watch, Git Worktree, Panel Validation & Host Install Specs
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class WatchSpec:
    """Validated streaming monitor specification shared by ``jobrun`` and ``grove_watch``."""

    abort_regex: tuple[str, ...] = ()
    until_regex: tuple[str, ...] = ()
    output_regex: tuple[str, ...] = ()
    idle_timeout_seconds: float | None = None
    timeout_seconds: float | None = None
    # What the job prints as a metric over time (``(?P<value>…)`` and, as it likes, ``step``, ``name``, ``split``,
    # ``unit``, ``done``, ``total``): read by the dashboard, never acted on
    metrics_regex: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        object.__setattr__(self, "abort_regex", tuple(self.abort_regex))
        object.__setattr__(self, "until_regex", tuple(self.until_regex))
        object.__setattr__(self, "output_regex", tuple(self.output_regex))
        object.__setattr__(self, "metrics_regex", tuple(self.metrics_regex))

        for pat in (*self.abort_regex, *self.until_regex):
            if not isinstance(pat, str) or not pat:
                raise ValueError("WatchSpec regex entries must be non-empty strings")
            try:
                re.compile(pat)
            except re.error as exc:
                raise ValueError(f"Invalid WatchSpec regex {pat!r}: {exc}") from exc

        for pat in self.output_regex:
            if not isinstance(pat, str) or not pat:
                raise ValueError("WatchSpec output_regex entries must be non-empty strings")
            try:
                compiled = re.compile(pat)
            except re.error as exc:
                raise ValueError(f"Invalid WatchSpec output_regex {pat!r}: {exc}") from exc
            if not compiled.groupindex:
                raise ValueError(
                    f"WatchSpec output_regex {pat!r} must define at least one named capture group (?P<name>...)"
                )

        for pat in self.metrics_regex:
            if not isinstance(pat, str) or not pat:
                raise ValueError("WatchSpec metrics_regex entries must be non-empty strings")
            try:
                compiled = re.compile(pat)
            except re.error as exc:
                raise ValueError(f"Invalid WatchSpec metrics_regex {pat!r}: {exc}") from exc
            if "value" not in compiled.groupindex:
                raise ValueError(f"WatchSpec metrics_regex {pat!r} must define a named capture group (?P<value>...)")

        if self.idle_timeout_seconds is not None:
            object.__setattr__(
                self, "idle_timeout_seconds", parse_duration_seconds(self.idle_timeout_seconds)
            )
        if self.timeout_seconds is not None:
            object.__setattr__(self, "timeout_seconds", parse_duration_seconds(self.timeout_seconds))

    @classmethod
    def from_mapping(cls, mapping: Mapping[str, Any] | None) -> WatchSpec:
        if not mapping:
            return cls()
        raw_abort = mapping.get("abort_regex") or mapping.get("fail_regex") or ()
        abort_tuple = (raw_abort,) if isinstance(raw_abort, str) else tuple(raw_abort)

        raw_until = mapping.get("until_regex") or ()
        until_tuple = (raw_until,) if isinstance(raw_until, str) else tuple(raw_until)

        raw_out = mapping.get("output_regex") or ()
        out_tuple = (raw_out,) if isinstance(raw_out, str) else tuple(raw_out)

        idle_raw = mapping.get("idle_timeout")
        if idle_raw is None:
            idle_raw = mapping.get("idle_timeout_seconds")
        timeout_raw = mapping.get("timeout")
        if timeout_raw is None:
            timeout_raw = mapping.get("timeout_seconds")

        raw_metrics = mapping.get("metrics_regex") or ()
        metrics_tuple = (raw_metrics,) if isinstance(raw_metrics, str) else tuple(raw_metrics)

        return cls(
            abort_regex=abort_tuple,
            until_regex=until_tuple,
            output_regex=out_tuple,
            idle_timeout_seconds=parse_duration_seconds(idle_raw) if idle_raw is not None else None,
            timeout_seconds=parse_duration_seconds(timeout_raw) if timeout_raw is not None else None,
            metrics_regex=metrics_tuple,
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "abort_regex": list(self.abort_regex),
            "until_regex": list(self.until_regex),
            "output_regex": list(self.output_regex),
            "idle_timeout_seconds": self.idle_timeout_seconds,
            "timeout_seconds": self.timeout_seconds,
            "metrics_regex": list(self.metrics_regex),
        }


@dataclass(frozen=True, slots=True)
class WatchOutcome:
    """Result payload returned by ``grove_watch`` enforcing 4-layer anti-drop invariants."""

    job_id: str
    event: WatchEventKind
    terminal: bool
    next_offset: int
    log_tail: str = ""
    matched_line: str | None = None
    exit_code: int | None = None
    must_continue: bool = False
    instruction: str | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.job_id, str) or not self.job_id.strip():
            raise ValueError("WatchOutcome.job_id must be a non-empty string")
        parsed_ev = self.event if isinstance(self.event, WatchEventKind) else WatchEventKind(self.event)
        object.__setattr__(self, "event", parsed_ev)
        if isinstance(self.next_offset, bool) or not isinstance(self.next_offset, int) or self.next_offset < 0:
            raise ValueError(f"WatchOutcome.next_offset must be an integer >= 0, got {self.next_offset!r}")

        if not self.terminal:
            object.__setattr__(self, "must_continue", True)
            if not self.instruction:
                default_instruction = (
                    f"PROCESS STILL RUNNING. Do NOT end your response. Immediately call "
                    f"grove_watch(job_id={self.job_id!r}, from_offset={self.next_offset}) "
                    f"to continue monitoring, or pass kill=true to abort."
                )
                object.__setattr__(self, "instruction", default_instruction)
        else:
            object.__setattr__(self, "must_continue", False)
            object.__setattr__(self, "instruction", None)

    def to_payload(self) -> dict[str, Any]:
        """Serialize with ``must_continue`` and ``instruction`` placed last for in-band self-prompting."""
        payload: dict[str, Any] = {
            "job_id": self.job_id,
            "event": str(self.event),
            "terminal": self.terminal,
        }
        if self.matched_line is not None:
            payload["matched_line"] = self.matched_line
        if self.exit_code is not None:
            payload["exit_code"] = self.exit_code
        payload["next_offset"] = self.next_offset
        payload["log_tail"] = self.log_tail
        payload["must_continue"] = self.must_continue
        if self.instruction is not None:
            payload["instruction"] = self.instruction
        return payload


@dataclass(frozen=True, slots=True)
class WaitOutcome:
    """Result payload returned by ``grove_wait`` enforcing anti-drop continuation invariants."""

    changed: bool
    terminal: bool
    active_summary: tuple[str, ...] = ()
    headline: str | None = None
    must_continue: bool = False
    instruction: str | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.changed, bool):
            raise TypeError("WaitOutcome.changed must be a bool")
        if not isinstance(self.terminal, bool):
            raise TypeError("WaitOutcome.terminal must be a bool")
        object.__setattr__(self, "active_summary", tuple(str(x) for x in (self.active_summary or ()) if str(x).strip()))
        if not self.terminal:
            object.__setattr__(self, "must_continue", True)
            if not self.instruction:
                from grove.spec import DEFAULT_WAIT_SECONDS

                default_instruction = (
                    "RUN STILL ACTIVE (patrol window expired without a state change). "
                    "Inspect active_summary / headline to verify tasks are progressing normally and output a concise "
                    "1-sentence semantic progress summary to the user (never raw task IDs like t-0001). "
                    "In a main session, re-arm the background patrol command (`grove wait ...` with "
                    "run_in_background: true) and immediately end your turn so the session stays idle for user chat; "
                    "inside a grove-waiter subagent or fallback host without background commands, call "
                    f"grove_wait(run_id=..., seconds={DEFAULT_WAIT_SECONDS}) again."
                )
                object.__setattr__(self, "instruction", default_instruction)
        else:
            object.__setattr__(self, "must_continue", False)
            object.__setattr__(self, "instruction", None)

    def to_payload(self) -> dict[str, Any]:
        """Serialize with ``must_continue`` and ``instruction`` placed last for in-band self-prompting."""
        payload: dict[str, Any] = {
            "changed": self.changed,
            "terminal": self.terminal,
        }
        if self.headline:
            payload["headline"] = self.headline
        if self.active_summary:
            payload["active_summary"] = list(self.active_summary)
        payload["must_continue"] = self.must_continue
        if self.instruction is not None:
            payload["instruction"] = self.instruction
        return payload


@dataclass(frozen=True, slots=True)
class JobHeartbeat:
    """Wire schema for ``jobs/<job_id>.hb`` written atomically by ``jobrun.py``."""

    job_id: str
    pid: int
    pgid: int
    create_time: float
    updated_at: float

    def __post_init__(self) -> None:
        if not isinstance(self.job_id, str) or not self.job_id.strip():
            raise ValueError("JobHeartbeat.job_id must be a non-empty string")
        object.__setattr__(self, "job_id", self.job_id.strip())
        if isinstance(self.pid, bool) or not isinstance(self.pid, int) or self.pid <= 0:
            raise ValueError(f"JobHeartbeat.pid must be an integer > 0, got {self.pid!r}")
        if isinstance(self.pgid, bool) or not isinstance(self.pgid, int) or self.pgid <= 0:
            raise ValueError(f"JobHeartbeat.pgid must be an integer > 0, got {self.pgid!r}")
        object.__setattr__(
            self, "create_time", _ensure_non_negative_finite(self.create_time, name="create_time")
        )
        object.__setattr__(
            self, "updated_at", _ensure_non_negative_finite(self.updated_at, name="updated_at")
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "job_id": self.job_id,
            "pid": self.pid,
            "pgid": self.pgid,
            "create_time": self.create_time,
            "updated_at": self.updated_at,
        }

    @classmethod
    def from_dict(cls, payload: Mapping[str, Any]) -> JobHeartbeat:
        return cls(
            job_id=str(payload["job_id"]),
            pid=int(payload["pid"]),
            pgid=int(payload["pgid"]),
            create_time=float(payload["create_time"]),
            updated_at=float(payload["updated_at"]),
        )


@dataclass(frozen=True, slots=True)
class JobExitReceipt:
    """Wire schema for ``jobs/<job_id>.exit.json`` written atomically via ``os.replace``."""

    job_id: str
    exit_code: int
    finished_at: float
    term_reason: FailReason | None = None
    matched_line: str | None = None
    output_json: Mapping[str, Any] = field(default_factory=dict)
    final_offset: int = 0

    def __post_init__(self) -> None:
        if not isinstance(self.job_id, str) or not self.job_id.strip():
            raise ValueError("JobExitReceipt.job_id must be a non-empty string")
        object.__setattr__(self, "job_id", self.job_id.strip())
        if isinstance(self.exit_code, bool) or not isinstance(self.exit_code, int):
            raise TypeError("JobExitReceipt.exit_code must be an integer")
        object.__setattr__(
            self, "finished_at", _ensure_non_negative_finite(self.finished_at, name="finished_at")
        )
        if self.term_reason is not None:
            parsed_reason = (
                self.term_reason if isinstance(self.term_reason, FailReason) else FailReason(self.term_reason)
            )
            object.__setattr__(self, "term_reason", parsed_reason)
        if not isinstance(self.output_json, Mapping):
            raise TypeError("JobExitReceipt.output_json must be a mapping")
        object.__setattr__(
            self, "output_json", freeze_json_value(self.output_json, path="JobExitReceipt.output_json")
        )
        if isinstance(self.final_offset, bool) or not isinstance(self.final_offset, int) or self.final_offset < 0:
            raise ValueError(f"JobExitReceipt.final_offset must be integer >= 0, got {self.final_offset!r}")

    def to_dict(self) -> dict[str, Any]:
        return {
            "job_id": self.job_id,
            "exit_code": self.exit_code,
            "finished_at": self.finished_at,
            "term_reason": str(self.term_reason) if self.term_reason is not None else None,
            "matched_line": self.matched_line,
            "output_json": thaw_json_value(self.output_json),
            "final_offset": self.final_offset,
        }

    @classmethod
    def from_dict(cls, payload: Mapping[str, Any]) -> JobExitReceipt:
        raw_reason = payload.get("term_reason")
        return cls(
            job_id=str(payload["job_id"]),
            exit_code=int(payload["exit_code"]),
            finished_at=float(payload["finished_at"]),
            term_reason=FailReason(raw_reason) if raw_reason is not None else None,
            matched_line=payload.get("matched_line"),
            output_json=dict(payload.get("output_json") or {}),
            final_offset=int(payload.get("final_offset", 0)),
        )


@dataclass(frozen=True, slots=True)
class WorkdirSpec:
    """Normalized Git worktree request parsed from ``Task.workdir``."""

    from_ref: str = "HEAD"
    parents: Sequence[str] = ()

    def __post_init__(self) -> None:
        if not isinstance(self.from_ref, str) or not self.from_ref.strip():
            raise ValueError("WorkdirSpec.from_ref must be a non-empty string")
        cleaned_from = self.from_ref.strip()
        if cleaned_from.startswith("-") or any(ch.isspace() or ord(ch) < 32 for ch in cleaned_from):
            raise ValueError(f"Invalid git ref in WorkdirSpec.from_ref: {self.from_ref!r}")
        if cleaned_from.startswith("task:") and not cleaned_from[len("task:") :].strip():
            raise ValueError("WorkdirSpec.from_ref with 'task:' prefix requires a task_id")
        object.__setattr__(self, "from_ref", cleaned_from)

        if isinstance(self.parents, (str, bytes)) or not isinstance(self.parents, Sequence):
            raise ValueError("WorkdirSpec.parents must be a sequence of task ID strings")
        normalized_parents: list[str] = []
        for item in self.parents:
            if not isinstance(item, str) or not item.strip():
                raise ValueError("Each entry in WorkdirSpec.parents must be a non-empty string")
            pid = item.strip()
            if pid.startswith("task:"):
                pid = pid[len("task:") :].strip()
                if not pid:
                    raise ValueError(f"Invalid parent task reference in WorkdirSpec.parents: {item!r}")
            if pid.startswith("-") or any(ch.isspace() or ord(ch) < 32 for ch in pid):
                raise ValueError(f"Invalid parent task reference in WorkdirSpec.parents: {item!r}")
            if pid not in normalized_parents:
                normalized_parents.append(pid)
        object.__setattr__(self, "parents", tuple(normalized_parents))

    @property
    def is_from_task(self) -> bool:
        return self.from_ref.startswith("task:")

    @property
    def source_task_id(self) -> str | None:
        if not self.is_from_task:
            return None
        return self.from_ref[len("task:") :]

    @classmethod
    def from_mapping(cls, mapping: Mapping[str, Any]) -> WorkdirSpec:
        raw_parents = mapping.get("parents")
        if raw_parents is None:
            parents_arg: Any = ()
        elif isinstance(raw_parents, (str, bytes)) or not isinstance(raw_parents, Sequence):
            raise ValueError("workdir['parents'] must be a sequence of task ID strings")
        else:
            parents_arg = tuple(raw_parents)
        return cls(
            from_ref=str(mapping.get("from", "HEAD")),
            parents=parents_arg,
        )

    def to_dict(self) -> dict[str, Any]:
        return {"from": self.from_ref, "parents": list(self.parents)}


@dataclass(frozen=True, slots=True)
class CommitSnapshot:
    """Internal Git snapshot receipt persisted in ``refs/grove/<run_id>/<task_id>``."""

    run_id: str
    task_id: str
    ref_name: str
    base_commit: str
    head_commit: str
    parent_task_id: str | None = None
    ref_task_ids: tuple[str, ...] = ()
    changed_files: tuple[str, ...] = ()
    diff_stat: str = ""
    patch_path: Path | None = None

    def __post_init__(self) -> None:
        object.__setattr__(self, "ref_task_ids", tuple(self.ref_task_ids))
        object.__setattr__(self, "changed_files", tuple(self.changed_files))
        if self.patch_path is not None:
            object.__setattr__(self, "patch_path", Path(self.patch_path))

    def to_commit_info(self) -> CommitInfo:
        return CommitInfo(
            base_commit=self.base_commit,
            head_commit=self.head_commit,
            patch_path=self.patch_path,
            changed_files=self.changed_files,
            diff_stat=self.diff_stat,
        )


@dataclass(frozen=True, slots=True)
class PanelValidationIssue:
    """Non-fatal panel validation error recorded when ``ctx.publish`` drops a malformed panel."""

    panel_index: int
    panel_id: str | None
    panel_type: str | None
    field: str
    reason: str

    def __post_init__(self) -> None:
        if isinstance(self.panel_index, bool) or not isinstance(self.panel_index, int) or self.panel_index < 0:
            raise ValueError("panel_index must be a non-negative integer")
        if not isinstance(self.field, str) or not self.field.strip():
            raise ValueError("field must be a non-empty string")
        if not isinstance(self.reason, str) or not self.reason.strip():
            raise ValueError("reason must be a non-empty string")

    def to_dict(self) -> dict[str, Any]:
        return {
            "panel_index": self.panel_index,
            "panel_id": self.panel_id,
            "panel_type": self.panel_type,
            "field": self.field,
            "reason": self.reason,
        }


@dataclass(frozen=True, slots=True)
class HostInstallReceipt:
    """Manifest written to ``.grove/install.json`` during non-destructive host setup.

    ``scope="project"``: the file lives in the project and every path is relative to it.
    ``scope="user"``: the file lives in ``$GROVE_HOME``, ``project_dir`` is the home directory, and
    the paths point at the user-level host configuration (``~/.claude/...``, ``~/.claude.json``).
    """

    host: HostName
    project_dir: Path
    method_names: tuple[str, ...] = ()
    written_files: tuple[str, ...] = ()
    backup_files: tuple[str, ...] = ()
    git_exclude_entries: tuple[str, ...] = ()
    installed_at: float = 0.0
    scope: str = "project"
    version: str = ""

    def __post_init__(self) -> None:
        parsed_host = self.host if isinstance(self.host, HostName) else HostName(self.host)
        object.__setattr__(self, "host", parsed_host)
        object.__setattr__(self, "project_dir", Path(self.project_dir))
        object.__setattr__(self, "method_names", tuple(self.method_names))
        object.__setattr__(self, "written_files", tuple(self.written_files))
        object.__setattr__(self, "backup_files", tuple(self.backup_files))
        object.__setattr__(self, "git_exclude_entries", tuple(self.git_exclude_entries))

    def to_dict(self) -> dict[str, Any]:
        return {
            "host": str(self.host),
            "scope": self.scope,
            "version": self.version,
            "project_dir": str(self.project_dir),
            "method_names": list(self.method_names),
            "written_files": list(self.written_files),
            "backup_files": list(self.backup_files),
            "git_exclude_entries": list(self.git_exclude_entries),
            "installed_at": self.installed_at,
        }


@dataclass(frozen=True, slots=True)
class AgentRefreshResult:
    """Outcome of compiling one method's role files into a project (``grove.host.registry.refresh_method_agents``).

    ``files`` are the names written under ``agents_dir``; ``agents`` the names of the roles; ``changed`` says
    whether anything there was written or removed this time.
    """

    method_name: str
    host: HostName
    agents_dir: Path
    files: tuple[str, ...]
    agents: tuple[str, ...]
    changed: bool


# ---------------------------------------------------------------------------
# Subsystem Boundary Protocols
# ---------------------------------------------------------------------------


@runtime_checkable
class ProcessSupervisorProtocol(Protocol):
    """Contract implemented by ``proc-watch`` (``grove.runtime.jobs.ProcessSupervisor``)."""

    def spawn_job(
        self,
        *,
        job_id: str,
        run_id: str,
        task_id: str,
        argv: Sequence[str],
        cwd: Path,
        env: Mapping[str, str],
        log_path: Path,
        hb_path: Path,
        exit_path: Path,
        output_json_path: Path,
        watch: WatchSpec | None = None,
        timeout_seconds: float | None = None,
    ) -> JobRow: ...

    def inspect_job(self, job: JobRow) -> JobRow: ...

    def terminate_job(self, job: JobRow, *, grace_seconds: float = 3.0) -> None: ...

    def watch_job(
        self,
        job: JobRow,
        *,
        from_offset: int = 0,
        watch: WatchSpec | None = None,
        window_seconds: float = 600.0,
    ) -> WatchOutcome: ...


@runtime_checkable
class ResourcePoolProtocol(Protocol):
    """Contract implemented by ``proc-watch`` (``grove.runtime.resources.ResourcePool``)."""

    def try_acquire(
        self,
        *,
        run_id: str,
        holder_kind: str,
        holder_id: str,
        requests: Mapping[str, int],
    ) -> tuple[list[LeaseRow], dict[str, str]] | None: ...

    def release_for_holder(self, *, run_id: str, holder_id: str) -> None: ...


@runtime_checkable
class BudgetTrackerProtocol(Protocol):
    """Contract implemented by ``proc-watch`` (``grove.runtime.budget.BudgetTracker``)."""

    def compute_metrics(
        self,
        *,
        created_at: float,
        now: float,
        dispatches: Sequence[DispatchRow],
        jobs: Sequence[JobRow],
        leases: Sequence[LeaseRow],
    ) -> FourDimMetrics: ...

    def exceeded_reason(
        self,
        *,
        metrics: FourDimMetrics,
        total_tasks: int,
        budget_config: Mapping[str, Any],
    ) -> str | None: ...


@runtime_checkable
class WorkspaceManagerProtocol(Protocol):
    """Contract implemented by ``wt-guard`` (``grove.runtime.workspace.WorkspaceManager``)."""

    def ensure_git_exclude(self, project_dir: Path, entries: Sequence[str]) -> tuple[str, ...]: ...

    def capture_root_snapshot(self, project_dir: Path, run_id: str) -> str: ...

    def prepare_worktree(
        self,
        *,
        project_dir: Path,
        run_id: str,
        task_id: str,
        spec: WorkdirSpec,
        root_commit: str,
        mounts: Sequence[str] = (),
        python_editable_redirect: bool = False,
    ) -> Path: ...

    def finalize_worktree(
        self,
        *,
        project_dir: Path,
        run_id: str,
        task_id: str,
        worktree_path: Path,
        base_commit: str,
        patch_out_path: Path,
        parent_task_id: str | None = None,
        ref_task_ids: Sequence[str] = (),
        mounts: Sequence[str] = (),
    ) -> CommitSnapshot: ...

    def prune_unreferenced(
        self,
        *,
        project_dir: Path,
        run_id: str,
        referenced_task_ids: frozenset[str],
    ) -> list[str]: ...

    def apply_snapshot(
        self,
        *,
        project_dir: Path,
        run_id: str,
        task_id: str,
        branch: str | None = None,
        patch_out: Path | None = None,
        in_place: bool = False,
        force: bool = False,
        checkout: bool = False,
    ) -> Path | str:
        """Export unified patch to ``patch_out``, create/checkout ``branch``,
        or apply files in-place from ``refs/grove/<run_id>/<task_id>``."""
        ...


@runtime_checkable
class GuardProtocol(Protocol):
    """Contract implemented by ``wt-guard`` (``grove.runtime.guard.WorkspaceGuard``)."""

    def check_tool_access(
        self,
        *,
        tool_name: str,
        tool_input: Mapping[str, Any],
        allowed_write_dirs: Sequence[Path],
        project_dir: Path,
        protected_paths: Sequence[str],
        hidden_paths: Sequence[str],
        mounts: Sequence[str] = (),
    ) -> tuple[bool, str]:
        """Evaluate PreToolUse sandbox access.

        Returns ``(allowed, deny_reason)``:
        - ``allowed is True``: tool invocation is permitted (``deny_reason == ""``).
        - ``allowed is False``: tool invocation MUST be denied with ``deny_reason``.
        """
        ...

    def verify_and_restore_protected_paths(
        self,
        *,
        worktree_path: Path,
        base_commit: str,
        protected_paths: Sequence[str],
    ) -> tuple[bool, tuple[str, ...]]:
        """Verify protected paths against ``base_commit`` Git blobs and physically restore tampering.

        Returns ``(intact, tampered_paths)``:
        - ``intact is True``: zero tampering detected (``tampered_paths == ()``).
        - ``intact is False``: one or more protected paths were modified/deleted, physically restored
          from ``base_commit``, and listed in ``tampered_paths`` (triggering ``FailReason.GUARD_VIOLATION``).
        """
        ...


@runtime_checkable
class PanelValidatorProtocol(Protocol):
    """Contract implemented by ``web-plot`` (``grove.plot.validator.PanelValidator``)."""

    def validate_panels(
        self, panels: Sequence[Mapping[str, Any]]
    ) -> tuple[list[dict[str, Any]], list[PanelValidationIssue]]: ...


@runtime_checkable
class WebExporterProtocol(Protocol):
    """Contract implemented by ``grove.web.export.WebExporter``."""

    def export_run_archive(self, run_dir: Path) -> Path:
        """Write standalone ``run-page.html``, ``summary.md``, and ``summary.json`` into ``run_dir``.

        Returns the path to ``run_dir / "run-page.html"`` (grove-v3.md §2).
        """
        ...

    def ensure_server(
        self,
        *,
        project_dir: Path,
        host: str = "127.0.0.1",
        port: int = 0,
        run_id: str | None = None,
    ) -> str:
        """Return the dashboard URL; when ``run_id`` is given the URL opens that run's page directly."""
        ...


__all__ = [
    "AgentRefreshResult",
    "BudgetTrackerProtocol",
    "CommitSnapshot",
    "DispatchRow",
    "EventRow",
    "FourDimMetrics",
    "GuardProtocol",
    "HostInstallReceipt",
    "JobExitReceipt",
    "JobHeartbeat",
    "JobRow",
    "LeaseRow",
    "PanelValidationIssue",
    "PanelValidatorProtocol",
    "ProcessSupervisorProtocol",
    "ResourcePoolProtocol",
    "RunRow",
    "TaskRow",
    "WaitOutcome",
    "WatchOutcome",
    "WatchSpec",
    "WebExporterProtocol",
    "WorkdirSpec",
    "WorkspaceManagerProtocol",
]
