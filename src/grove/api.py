"""Public Grove SDK for Method authors (Spec v3.2).

Method packages under ``methods/<name>/`` may ONLY import from the Python
standard library and ``grove.api``.
"""

from __future__ import annotations

import json
import math
import random
import re
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath
from types import MappingProxyType
from typing import (
    Any,
    ClassVar,
    Iterable,
    Iterator,
    Mapping,
    Protocol,
    Sequence,
    TypeAlias,
    runtime_checkable,
)

from grove.spec import (
    FORBIDDEN_DELIVERABLE_PREFIXES,
    EventKind,
    FailReason,
    TaskKind,
    TaskStatus,
    parse_duration_seconds,
)

_WORKDIR_ALLOWED_KEYS: frozenset[str] = frozenset({"from", "parents"})
_WATCH_ALLOWED_KEYS: frozenset[str] = frozenset({"abort_regex", "idle_timeout", "output_regex"})


# ---------------------------------------------------------------------------
# Internal Deep-Freeze & Validation Helpers
# ---------------------------------------------------------------------------


def _freeze_json_value(value: Any, *, path: str = "meta") -> Any:
    """Validate JSON serializability (rejecting NaN/Infinity) and deeply freeze containers."""
    if value is None or isinstance(value, (bool, int, str)):
        return value
    if isinstance(value, float):
        if not math.isfinite(value):
            raise ValueError(f"{path} cannot contain non-finite float {value!r}")
        return value
    if isinstance(value, Mapping):
        frozen_dict: dict[str, Any] = {}
        for k, v in value.items():
            if not isinstance(k, str):
                raise TypeError(f"{path} keys must be strings, got {type(k).__name__}")
            frozen_dict[k] = _freeze_json_value(v, path=f"{path}.{k}")
        return MappingProxyType(frozen_dict)
    if isinstance(value, (list, tuple)):
        return tuple(_freeze_json_value(item, path=f"{path}[{idx}]") for idx, item in enumerate(value))
    raise TypeError(f"{path} contains non-JSON-serializable value of type {type(value).__name__}")


def _thaw_json_value(value: Any) -> Any:
    """Convert frozen ``MappingProxyType`` / ``tuple`` trees back into plain JSON dicts/lists."""
    if isinstance(value, Mapping):
        return {str(k): _thaw_json_value(v) for k, v in value.items()}
    if isinstance(value, tuple):
        return [_thaw_json_value(v) for v in value]
    if isinstance(value, list):
        return [_thaw_json_value(v) for v in value]
    return value


def _validate_deliverable_path(raw: str) -> str:
    """Validate a relative deliverable file path and enforce case-insensitive prefix rules."""
    if not isinstance(raw, str):
        raise TypeError(f"Deliverable path must be str, got {type(raw).__name__}")
    if not raw or not raw.strip():
        raise ValueError("Deliverable path cannot be empty")
    if raw != raw.strip():
        raise ValueError(f"Deliverable path cannot have leading or trailing whitespace: {raw!r}")
    if raw.endswith(("/", "\\")):
        raise ValueError(f"Deliverable path must name a file, not a directory: {raw!r}")

    norm = raw.replace("\\", "/")
    if norm.startswith("/") or Path(raw).is_absolute() or (len(norm) >= 2 and norm[1] == ":"):
        raise ValueError(f"Deliverable path must be relative to the task directory: {raw!r}")

    parts = norm.split("/")
    for part in parts:
        if part in ("", ".", "..") or part != part.strip() or any(ord(ch) < 32 for ch in part):
            raise ValueError(f"Unsafe relative deliverable path: {raw!r}")

    basename = parts[-1]
    lowered = basename.lower()
    for prefix in FORBIDDEN_DELIVERABLE_PREFIXES:
        if lowered.startswith(prefix):
            raise ValueError(
                f"Forbidden deliverable filename {basename!r} (in {raw!r}): "
                f"deliverables must not start with {FORBIDDEN_DELIVERABLE_PREFIXES} (case-insensitive)"
            )
    return norm


def _validate_workdir_mapping(workdir: Mapping[str, Any]) -> Mapping[str, Any]:
    if not isinstance(workdir, Mapping):
        raise TypeError(f"workdir must be a mapping, got {type(workdir).__name__}")
    unknown = set(workdir.keys()) - _WORKDIR_ALLOWED_KEYS
    if unknown:
        raise ValueError(f"Unknown keys in workdir: {sorted(unknown)}; allowed: {sorted(_WORKDIR_ALLOWED_KEYS)}")

    from_raw = workdir.get("from", "HEAD")
    if not isinstance(from_raw, str) or not from_raw.strip():
        raise ValueError("workdir['from'] must be a non-empty string")
    from_ref = from_raw.strip()
    if from_ref.startswith("-") or any(ch.isspace() or ord(ch) < 32 for ch in from_ref):
        raise ValueError(f"Invalid git ref in workdir['from']: {from_raw!r}")
    if from_ref.startswith("task:") and not from_ref[len("task:") :].strip():
        raise ValueError("workdir['from'] with 'task:' prefix must specify a non-empty task_id")

    parents_raw = workdir.get("parents", ())
    if parents_raw is None:
        parents_raw = ()
    if isinstance(parents_raw, (str, bytes)) or not isinstance(parents_raw, Sequence):
        raise ValueError("workdir['parents'] must be a sequence of task ID strings")

    parents_list: list[str] = []
    for item in parents_raw:
        if not isinstance(item, str) or not item.strip():
            raise ValueError("Each entry in workdir['parents'] must be a non-empty string")
        pid = item.strip()
        if pid.startswith("task:"):
            pid = pid[len("task:") :].strip()
            if not pid:
                raise ValueError(f"Invalid parent task reference in workdir['parents']: {item!r}")
        if pid.startswith("-") or any(ch.isspace() or ord(ch) < 32 for ch in pid):
            raise ValueError(f"Invalid parent task reference in workdir['parents']: {item!r}")
        if pid not in parents_list:
            parents_list.append(pid)

    return MappingProxyType({"from": from_ref, "parents": tuple(parents_list)})


def _compile_regex_list(raw: Any, *, field_name: str, require_named_group: bool = False) -> tuple[str, ...]:
    if isinstance(raw, str):
        items: Sequence[Any] = (raw,)
    elif isinstance(raw, Sequence) and not isinstance(raw, (bytes, bytearray)):
        items = raw
    else:
        raise ValueError(f"{field_name} must be a regex string or sequence of regex strings")

    if not items:
        raise ValueError(f"{field_name} cannot be empty when specified")

    compiled_patterns: list[str] = []
    for pat in items:
        if not isinstance(pat, str) or not pat:
            raise ValueError(f"{field_name} entries must be non-empty regex strings")
        try:
            compiled = re.compile(pat)
        except re.error as exc:
            raise ValueError(f"Invalid regex in {field_name}: {pat!r}: {exc}") from exc
        if require_named_group and not compiled.groupindex:
            raise ValueError(
                f"{field_name} pattern {pat!r} must define at least one named capture group (?P<name>...)"
            )
        compiled_patterns.append(pat)
    return tuple(compiled_patterns)


def _validate_watch_mapping(watch: Mapping[str, Any]) -> Mapping[str, Any]:
    if not isinstance(watch, Mapping):
        raise TypeError(f"watch must be a mapping, got {type(watch).__name__}")
    unknown = set(watch.keys()) - _WATCH_ALLOWED_KEYS
    if unknown:
        raise ValueError(f"Unknown keys in watch: {sorted(unknown)}; allowed: {sorted(_WATCH_ALLOWED_KEYS)}")

    normalized: dict[str, Any] = {}
    if watch.get("abort_regex") is not None:
        normalized["abort_regex"] = _compile_regex_list(
            watch["abort_regex"], field_name="watch.abort_regex", require_named_group=False
        )

    if watch.get("idle_timeout") is not None:
        raw_idle = watch["idle_timeout"]
        parse_duration_seconds(raw_idle)
        normalized["idle_timeout"] = raw_idle.strip() if isinstance(raw_idle, str) else raw_idle

    if watch.get("output_regex") is not None:
        raw_out = watch["output_regex"]
        checked = _compile_regex_list(raw_out, field_name="watch.output_regex", require_named_group=True)
        normalized["output_regex"] = checked[0] if isinstance(raw_out, str) else checked

    return MappingProxyType(normalized)


def _validate_resources_mapping(resources: Mapping[str, int]) -> Mapping[str, int]:
    if not isinstance(resources, Mapping):
        raise TypeError(f"resources must be a mapping of pool_name -> positive int, got {type(resources).__name__}")
    normalized: dict[str, int] = {}
    for pool, count in resources.items():
        if not isinstance(pool, str) or not pool.strip():
            raise ValueError("Resource pool name must be a non-empty string")
        if isinstance(count, bool) or not isinstance(count, int):
            raise TypeError(f"Resource count for {pool!r} must be an integer, got {type(count).__name__}")
        if count < 1:
            raise ValueError(f"Resource count for {pool!r} must be >= 1, got {count}")
        normalized[pool.strip()] = count
    return MappingProxyType(normalized)


def _validate_env_mapping(env: Mapping[str, str]) -> Mapping[str, str]:
    if not isinstance(env, Mapping):
        raise TypeError(f"env must be a mapping of str -> str, got {type(env).__name__}")
    normalized: dict[str, str] = {}
    for key, val in env.items():
        if not isinstance(key, str) or not key.strip() or "=" in key or "\x00" in key:
            raise ValueError(f"Invalid environment variable name: {key!r}")
        if not isinstance(val, str) or "\x00" in val:
            raise ValueError(f"Invalid environment variable value for {key!r}")
        normalized[key.strip()] = val
    return MappingProxyType(normalized)


# ---------------------------------------------------------------------------
# Tasks & Terminal/Pause Signals Returned by Method.on_event
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class Task:
    """Immutable descriptor for an atomic ``agent`` or ``script`` task (Spec v3.2 §3.3)."""

    kind: TaskKind
    name: str
    role: str | None = None
    brief: str = ""
    deliverables: Sequence[str] = ()
    argv: Sequence[str] | None = None
    cwd: str | None = None
    workdir: Mapping[str, Any] | None = None
    resources: Mapping[str, int] | None = None
    timeout: str | int | float | None = None
    watch: Mapping[str, Any] | None = None
    env: Mapping[str, str] | None = None
    meta: Mapping[str, Any] = field(default_factory=dict)
    tag: str | None = None

    def __post_init__(self) -> None:
        try:
            parsed_kind = self.kind if isinstance(self.kind, TaskKind) else TaskKind(self.kind)
        except ValueError as exc:
            raise ValueError(f"Task.kind must be 'agent' or 'script', got {self.kind!r}") from exc
        object.__setattr__(self, "kind", parsed_kind)

        if not isinstance(self.name, str) or not self.name.strip():
            raise ValueError("Task.name must be a non-empty string")
        object.__setattr__(self, "name", self.name.strip())

        if self.tag is not None:
            if not isinstance(self.tag, str) or not self.tag.strip():
                raise ValueError("Task.tag must be a non-empty string when provided")
            object.__setattr__(self, "tag", self.tag.strip())

        if self.timeout is not None:
            parse_duration_seconds(self.timeout)
            if isinstance(self.timeout, str):
                object.__setattr__(self, "timeout", self.timeout.strip())

        # Workdir is valid for BOTH agent and script tasks (grove-v3.md §3.3)
        if self.workdir is not None:
            object.__setattr__(self, "workdir", _validate_workdir_mapping(self.workdir))

        if self.env is not None:
            object.__setattr__(self, "env", _validate_env_mapping(self.env))

        if not isinstance(self.meta, Mapping):
            raise TypeError(f"Task.meta must be a mapping, got {type(self.meta).__name__}")
        object.__setattr__(self, "meta", _freeze_json_value(self.meta, path="Task.meta"))

        if parsed_kind is TaskKind.AGENT:
            if not isinstance(self.role, str) or not self.role.strip():
                raise ValueError("Agent Task requires a non-empty 'role'")
            object.__setattr__(self, "role", self.role.strip())

            if not isinstance(self.brief, str):
                raise TypeError("Agent Task 'brief' must be a string")

            if self.argv is not None:
                raise ValueError("Task.argv is only valid for script tasks")
            if self.cwd is not None:
                raise ValueError("Task.cwd is only valid for script tasks")
            if self.watch is not None:
                raise ValueError("Task.watch is only valid for script tasks")
            if self.resources is not None:
                raise ValueError("Task.resources is only valid for script tasks")

            if isinstance(self.deliverables, (str, bytes)) or not isinstance(self.deliverables, Sequence):
                raise TypeError("Task.deliverables must be a sequence of relative file path strings")
            validated_deliv = tuple(_validate_deliverable_path(d) for d in self.deliverables)
            object.__setattr__(self, "deliverables", validated_deliv)

        else:
            # parsed_kind is TaskKind.SCRIPT
            if self.role is not None:
                raise ValueError("Task.role is only valid for agent tasks")
            if not isinstance(self.brief, str):
                raise TypeError("Task.brief must be empty string for script tasks")
            if self.brief:
                raise ValueError("Task.brief is only valid for agent tasks")
            if isinstance(self.deliverables, (str, bytes)) or not isinstance(self.deliverables, Sequence):
                raise ValueError("Task.deliverables is only valid for agent tasks")
            if len(self.deliverables) > 0:
                raise ValueError("Task.deliverables is only valid for agent tasks")
            object.__setattr__(self, "deliverables", ())

            if (
                self.argv is None
                or isinstance(self.argv, (str, bytes))
                or not isinstance(self.argv, Sequence)
                or len(self.argv) == 0
            ):
                raise ValueError("Script Task requires a non-empty 'argv' sequence of strings")
            for idx, arg in enumerate(self.argv):
                if not isinstance(arg, str):
                    raise TypeError(f"Task.argv[{idx}] must be str, got {type(arg).__name__}")
            if not self.argv[0].strip():
                raise ValueError("Task.argv[0] (executable) cannot be empty")
            object.__setattr__(self, "argv", tuple(self.argv))

            if self.cwd is not None:
                if not isinstance(self.cwd, str) or not self.cwd.strip():
                    raise ValueError("Task.cwd must be a non-empty string when provided")
                cleaned_cwd = self.cwd.strip()
                if cleaned_cwd.startswith("task:") and not cleaned_cwd[len("task:") :].strip():
                    raise ValueError("Task.cwd with 'task:' prefix must specify a non-empty task_id")
                if self.workdir is not None:
                    raise ValueError("Script Task cannot specify both 'workdir' and 'cwd'")
                object.__setattr__(self, "cwd", cleaned_cwd)

            if self.resources is not None:
                object.__setattr__(self, "resources", _validate_resources_mapping(self.resources))

            if self.watch is not None:
                object.__setattr__(self, "watch", _validate_watch_mapping(self.watch))

    @property
    def timeout_seconds(self) -> float | None:
        """Return ``timeout`` normalized to seconds, or ``None`` if unset."""
        if self.timeout is None:
            return None
        return parse_duration_seconds(self.timeout)

    def to_dict(self) -> dict[str, Any]:
        """Serialize into plain JSON-compatible primitives for persistence."""
        return {
            "kind": str(self.kind),
            "name": self.name,
            "role": self.role,
            "brief": self.brief,
            "deliverables": list(self.deliverables),
            "argv": list(self.argv) if self.argv is not None else None,
            "cwd": self.cwd,
            "workdir": _thaw_json_value(self.workdir) if self.workdir is not None else None,
            "resources": dict(self.resources) if self.resources is not None else None,
            "timeout": self.timeout,
            "watch": _thaw_json_value(self.watch) if self.watch is not None else None,
            "env": dict(self.env) if self.env is not None else None,
            "meta": _thaw_json_value(self.meta),
            "tag": self.tag,
        }


@dataclass(frozen=True, slots=True)
class Finish:
    """Explicit run-completion signal returned by ``Method.on_event``."""

    reason: str = "completed"
    summary: str = ""
    task_id: str | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.reason, str) or not self.reason.strip():
            raise ValueError("Finish.reason must be a non-empty string")
        if not isinstance(self.summary, str):
            raise TypeError("Finish.summary must be a string")
        object.__setattr__(self, "reason", self.reason.strip())
        if self.task_id is not None:
            if not isinstance(self.task_id, str) or not self.task_id.strip():
                raise ValueError("Finish.task_id must be a non-empty string when provided")
            object.__setattr__(self, "task_id", self.task_id.strip())

    def to_dict(self) -> dict[str, str]:
        payload: dict[str, str] = {"reason": self.reason, "summary": self.summary}
        if self.task_id is not None:
            payload["task_id"] = self.task_id
        return payload


@dataclass(frozen=True, slots=True)
class Attention:
    """Explicit pause-for-human-intervention signal returned by ``Method.on_event``."""

    message: str

    def __post_init__(self) -> None:
        if not isinstance(self.message, str) or not self.message.strip():
            raise ValueError("Attention.message must be a non-empty string")
        object.__setattr__(self, "message", self.message.strip())

    def to_dict(self) -> dict[str, str]:
        return {"message": self.message}


# ---------------------------------------------------------------------------
# Read-Only Views & Git Snapshot Metadata
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class RunPaths:
    """Canonical filesystem paths exposed on ``ctx.paths`` (grove-v3.md §3.2)."""

    run_dir: Path
    work_dir: Path
    method_dir: Path
    project_dir: Path

    def __post_init__(self) -> None:
        object.__setattr__(self, "run_dir", Path(self.run_dir))
        object.__setattr__(self, "work_dir", Path(self.work_dir))
        object.__setattr__(self, "method_dir", Path(self.method_dir))
        object.__setattr__(self, "project_dir", Path(self.project_dir))


@dataclass(frozen=True, slots=True)
class CommitInfo(Mapping[str, Any]):
    """Git worktree commit snapshot metadata on ``event.commit`` and ``ctx.commits.get``."""

    base_commit: str
    head_commit: str
    patch_path: Path | None = None
    changed_files: tuple[str, ...] = ()
    diff_stat: str = ""

    def __post_init__(self) -> None:
        if not isinstance(self.base_commit, str) or not self.base_commit.strip():
            raise ValueError("CommitInfo.base_commit must be a non-empty string")
        if not isinstance(self.head_commit, str) or not self.head_commit.strip():
            raise ValueError("CommitInfo.head_commit must be a non-empty string")
        object.__setattr__(self, "base_commit", self.base_commit.strip())
        object.__setattr__(self, "head_commit", self.head_commit.strip())
        if self.patch_path is not None:
            object.__setattr__(self, "patch_path", Path(self.patch_path))
        object.__setattr__(self, "changed_files", tuple(str(f) for f in self.changed_files))

    def to_dict(self) -> dict[str, Any]:
        return {
            "base_commit": self.base_commit,
            "head_commit": self.head_commit,
            "patch_path": str(self.patch_path) if self.patch_path is not None else None,
            "changed_files": list(self.changed_files),
            "diff_stat": self.diff_stat,
        }

    def __getitem__(self, key: str) -> Any:
        mapping = {
            "base_commit": self.base_commit,
            "head_commit": self.head_commit,
            "patch_path": self.patch_path,
            "changed_files": self.changed_files,
            "diff_stat": self.diff_stat,
        }
        if key not in mapping:
            raise KeyError(key)
        return mapping[key]

    def __iter__(self) -> Iterator[str]:
        return iter(("base_commit", "head_commit", "patch_path", "changed_files", "diff_stat"))

    def __len__(self) -> int:
        return 5


@dataclass(frozen=True, slots=True)
class TaskView:
    """Consistent read-only snapshot of a task exposed on events and ``ctx.tasks``."""

    id: str
    name: str
    kind: TaskKind
    status: TaskStatus
    dir: Path
    role: str | None = None
    tag: str | None = None
    meta: Mapping[str, Any] = field(default_factory=dict)
    dispatch: int = 0
    parent_task_id: str | None = None
    ref_task_ids: tuple[str, ...] = ()
    created_at: float | None = None
    started_at: float | None = None
    finished_at: float | None = None
    duration: float | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.id, str) or not self.id.strip():
            raise ValueError("TaskView.id must be a non-empty string")
        if not isinstance(self.name, str) or not self.name.strip():
            raise ValueError("TaskView.name must be a non-empty string")
        if isinstance(self.dispatch, bool) or not isinstance(self.dispatch, int) or self.dispatch < 0:
            raise ValueError(f"TaskView.dispatch must be an integer >= 0, got {self.dispatch!r}")
        if self.duration is not None:
            if isinstance(self.duration, bool) or not isinstance(self.duration, (int, float)):
                raise TypeError("TaskView.duration must be numeric")
            if not math.isfinite(float(self.duration)) or float(self.duration) < 0.0:
                raise ValueError(f"TaskView.duration must be finite and >= 0, got {self.duration!r}")
            object.__setattr__(self, "duration", float(self.duration))
        parsed_kind = self.kind if isinstance(self.kind, TaskKind) else TaskKind(self.kind)
        parsed_status = self.status if isinstance(self.status, TaskStatus) else TaskStatus(self.status)
        object.__setattr__(self, "id", self.id.strip())
        object.__setattr__(self, "name", self.name.strip())
        object.__setattr__(self, "kind", parsed_kind)
        object.__setattr__(self, "status", parsed_status)
        object.__setattr__(self, "dir", Path(self.dir))
        object.__setattr__(self, "meta", _freeze_json_value(self.meta, path="TaskView.meta"))
        object.__setattr__(self, "ref_task_ids", tuple(str(x) for x in self.ref_task_ids))

    @property
    def task_id(self) -> str:
        """Alias for ``id``."""
        return self.id

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "name": self.name,
            "kind": str(self.kind),
            "status": str(self.status),
            "dir": str(self.dir),
            "role": self.role,
            "tag": self.tag,
            "meta": _thaw_json_value(self.meta),
            "dispatch": self.dispatch,
            "parent_task_id": self.parent_task_id,
            "ref_task_ids": list(self.ref_task_ids),
            "created_at": self.created_at,
            "started_at": self.started_at,
            "finished_at": self.finished_at,
            "duration": self.duration,
        }


# ---------------------------------------------------------------------------
# Five Atomic Events Delivered to Method.on_event (grove-v3.md §3.2)
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class Started:
    """Initial event emitted once when a new run starts."""

    EVENT_KIND: ClassVar[EventKind] = EventKind.STARTED


@dataclass(frozen=True, slots=True)
class TaskDone:
    """Event emitted when an ``agent`` passes ``grove_done`` or a ``script`` exits 0."""

    EVENT_KIND: ClassVar[EventKind] = EventKind.TASK_DONE

    task: TaskView
    summary: str = ""
    output_json: Mapping[str, Any] = field(default_factory=dict)
    exit_code: int = 0
    duration: float = 0.0
    log_path: Path | None = None
    commit: CommitInfo | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.task, TaskView):
            raise TypeError(f"TaskDone.task must be TaskView, got {type(self.task).__name__}")
        if not isinstance(self.summary, str):
            raise TypeError("TaskDone.summary must be a string")
        if isinstance(self.exit_code, bool) or not isinstance(self.exit_code, int):
            raise TypeError("TaskDone.exit_code must be an integer")
        if isinstance(self.duration, bool) or not isinstance(self.duration, (int, float)):
            raise TypeError("TaskDone.duration must be numeric")
        dur = float(self.duration)
        if not math.isfinite(dur) or dur < 0.0:
            raise ValueError(f"TaskDone.duration must be finite and >= 0, got {self.duration!r}")
        object.__setattr__(self, "duration", dur)
        if not isinstance(self.output_json, Mapping):
            raise TypeError("TaskDone.output_json must be a mapping")
        object.__setattr__(self, "output_json", _freeze_json_value(self.output_json, path="TaskDone.output_json"))
        if self.log_path is not None:
            object.__setattr__(self, "log_path", Path(self.log_path))
        if self.commit is not None and not isinstance(self.commit, CommitInfo):
            raise TypeError(f"TaskDone.commit must be CommitInfo | None, got {type(self.commit).__name__}")

    def json(self, rel_path: str, default: Any = None, *, strict: bool = False) -> Any:
        """Read and parse a JSON deliverable relative to ``self.task.dir``.

        Path traversal or absolute paths always raise ``ValueError``.
        When ``strict=False`` (default, matching ``docs/spec/methods.md``), missing files,
        OS read errors, or malformed JSON payloads return ``default`` instead of crashing
        the run transaction.
        When ``strict=True``, ``OSError`` and ``json.JSONDecodeError`` propagate.
        """
        if not isinstance(rel_path, str) or not rel_path.strip():
            raise ValueError("rel_path must be a non-empty relative path string")
        cleaned = rel_path.strip()
        norm = cleaned.replace("\\", "/")
        if norm.startswith("/") or Path(cleaned).is_absolute() or (len(norm) >= 2 and norm[1] == ":"):
            raise ValueError(f"Deliverable JSON path must be relative to task.dir: {rel_path!r}")

        pure = PurePosixPath(norm)
        if any(part in ("", ".", "..") for part in pure.parts):
            raise ValueError(f"Deliverable JSON path cannot traverse outside task.dir: {rel_path!r}")

        base_dir = self.task.dir.resolve()
        target = (base_dir / Path(*pure.parts)).resolve()
        if target == base_dir or not target.is_relative_to(base_dir):
            raise ValueError(f"Deliverable JSON path escapes task directory: {rel_path!r}")

        try:
            raw_text = target.read_text(encoding="utf-8")
            return json.loads(raw_text)
        except (OSError, json.JSONDecodeError, UnicodeDecodeError):
            if strict:
                raise
            return default


@dataclass(frozen=True, slots=True)
class TaskError:
    """Structured failure payload carried by ``TaskFailed.error``."""

    reason: FailReason
    message: str = ""
    matched_line: str | None = None
    detail: Mapping[str, Any] | None = None

    def __post_init__(self) -> None:
        try:
            parsed_reason = self.reason if isinstance(self.reason, FailReason) else FailReason(self.reason)
        except ValueError as exc:
            raise ValueError(f"Invalid task failure reason: {self.reason!r}") from exc
        object.__setattr__(self, "reason", parsed_reason)
        if not isinstance(self.message, str):
            raise TypeError("TaskError.message must be a string")
        if self.detail is not None:
            object.__setattr__(self, "detail", _freeze_json_value(self.detail, path="TaskError.detail"))

    def __str__(self) -> str:
        parts = [str(self.reason)]
        if self.message:
            parts.append(self.message)
        elif self.matched_line:
            parts.append(f"matched: {self.matched_line}")
        return ": ".join(parts)

    def to_dict(self) -> dict[str, Any]:
        return {
            "reason": str(self.reason),
            "message": self.message,
            "matched_line": self.matched_line,
            "detail": _thaw_json_value(self.detail) if self.detail is not None else None,
        }


@dataclass(frozen=True, slots=True)
class TaskFailed:
    """Event emitted when an ``agent`` or ``script`` task terminates in failure."""

    EVENT_KIND: ClassVar[EventKind] = EventKind.TASK_FAILED

    task: TaskView
    error: TaskError
    output_json: Mapping[str, Any] = field(default_factory=dict)
    exit_code: int | None = None
    duration: float = 0.0
    log_path: Path | None = None
    commit: CommitInfo | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.task, TaskView):
            raise TypeError(f"TaskFailed.task must be TaskView, got {type(self.task).__name__}")
        if not isinstance(self.error, TaskError):
            raise TypeError(f"TaskFailed.error must be TaskError, got {type(self.error).__name__}")
        if self.exit_code is not None and (isinstance(self.exit_code, bool) or not isinstance(self.exit_code, int)):
            raise TypeError("TaskFailed.exit_code must be int | None")
        if isinstance(self.duration, bool) or not isinstance(self.duration, (int, float)):
            raise TypeError("TaskFailed.duration must be numeric")
        dur = float(self.duration)
        if not math.isfinite(dur) or dur < 0.0:
            raise ValueError(f"TaskFailed.duration must be finite and >= 0, got {self.duration!r}")
        object.__setattr__(self, "duration", dur)
        if not isinstance(self.output_json, Mapping):
            raise TypeError("TaskFailed.output_json must be a mapping")
        object.__setattr__(self, "output_json", _freeze_json_value(self.output_json, path="TaskFailed.output_json"))
        if self.log_path is not None:
            object.__setattr__(self, "log_path", Path(self.log_path))
        if self.commit is not None and not isinstance(self.commit, CommitInfo):
            raise TypeError(f"TaskFailed.commit must be CommitInfo | None, got {type(self.commit).__name__}")


@dataclass(frozen=True, slots=True)
class Note:
    """Event emitted when a user injects runtime instructions via ``grove_note``."""

    EVENT_KIND: ClassVar[EventKind] = EventKind.NOTE

    text: str

    def __post_init__(self) -> None:
        if not isinstance(self.text, str):
            raise TypeError("Note.text must be a string")


@dataclass(frozen=True, slots=True)
class Resumed:
    """Event emitted when a run resumes after client reconnect or stall backoff."""

    EVENT_KIND: ClassVar[EventKind] = EventKind.RESUMED

    after: float

    def __post_init__(self) -> None:
        if isinstance(self.after, bool) or not isinstance(self.after, (int, float)):
            raise TypeError("Resumed.after must be numeric seconds")
        val = float(self.after)
        if not math.isfinite(val) or val < 0.0:
            raise ValueError(f"Resumed.after must be finite and >= 0, got {self.after!r}")
        object.__setattr__(self, "after", val)


Event: TypeAlias = Started | TaskDone | TaskFailed | Note | Resumed
Action: TypeAlias = Task | Finish | Attention


# ---------------------------------------------------------------------------
# Context Query Protocols & Method Base Class (grove-v3.md §3.2)
# ---------------------------------------------------------------------------


@runtime_checkable
class TaskQueryProtocol(Protocol):
    """Consistent read-only task query interface on ``ctx.tasks``."""

    def get(self, task_id: str) -> TaskView | None:
        """Look up a single task by ``task_id``, or return ``None`` if absent."""
        ...

    def list(
        self,
        *,
        status: TaskStatus | str | Iterable[TaskStatus | str] | None = None,
        name: str | Iterable[str] | None = None,
    ) -> list[TaskView]:
        """List tasks matching optional ``status`` and/or ``name`` filters."""
        ...


@runtime_checkable
class CommitQueryProtocol(Protocol):
    """Read-only Git worktree commit snapshot query interface on ``ctx.commits``."""

    def get(self, task_id: str) -> CommitInfo | None:
        """Return ``CommitInfo`` for ``task_id`` if a worktree commit exists."""
        ...


@runtime_checkable
class ContextProtocol(Protocol):
    """Execution context supplied to ``Method.on_event`` and ``Method.on_finish``."""

    state: dict[str, Any]
    inputs: Mapping[str, Any]
    env: Mapping[str, str]
    paths: RunPaths
    tasks: TaskQueryProtocol
    commits: CommitQueryProtocol
    rng: random.Random

    def publish(self, panels: Sequence[Mapping[str, Any]]) -> list[Any]:
        """Atomically replace ``views.json`` with validated panels; return rejected issues."""
        ...

    def headline(self, text: str, notify: bool = False) -> None:
        """Update single-line status headline; queue one-line host notification if ``notify=True``."""
        ...

    def log(self, text: str) -> None:
        """Append a structured log entry committed within the current delivery transaction."""
        ...


class Method(ABC):
    """Abstract base class for pure, synchronous Grove method state machines."""

    @abstractmethod
    def on_event(self, ctx: ContextProtocol, event: Event) -> list[Action]:
        """Advance ``ctx.state`` on an atomic ``event`` and return newly scheduled tasks or terminal signals."""

    def on_finish(self, ctx: ContextProtocol, reason: str) -> None:
        """Optional hook invoked right before a run enters a terminal state via any path."""
        return None


__all__ = [
    "Action",
    "Attention",
    "CommitInfo",
    "CommitQueryProtocol",
    "ContextProtocol",
    "Event",
    "Finish",
    "Method",
    "Note",
    "Resumed",
    "RunPaths",
    "Started",
    "Task",
    "TaskDone",
    "TaskError",
    "TaskFailed",
    "TaskQueryProtocol",
    "TaskView",
]
