"""Public Grove SDK for Method authors (Spec v3.2).

Method packages under ``methods/<name>/`` may ONLY import from the Python
standard library and ``grove.api``."""

from __future__ import annotations

import json
import math
import random
from abc import ABC, abstractmethod
from collections.abc import Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath
from types import MappingProxyType
from typing import Any, ClassVar, Protocol, TypeAlias, runtime_checkable

from grove._api_checks import (
    ARTIFACT_ORIGINS,
    validate_artifact_subpath,
    validate_deliverable_entry,
    validate_env_mapping,
    validate_resources_mapping,
    validate_watch_mapping,
    validate_workdir_mapping,
    validated_argv,
)
from grove._api_metrics import (
    EXPERIMENT_RUNNER_ARGV,
    ResolvedMetric,
    build_prepare_request,
    metric_entry,
    node_metrics,
    prepare_baseline,
    resolve_metric,
    unpack_evaluation_output,
)
from grove.spec import (
    EventKind,
    FailReason,
    TaskKind,
    TaskStatus,
    parse_duration_seconds,
)


def freeze_json_value(value: Any, *, path: str = "meta") -> Any:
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
            frozen_dict[k] = freeze_json_value(v, path=f"{path}.{k}")
        return MappingProxyType(frozen_dict)
    if isinstance(value, (list, tuple)):
        return tuple(freeze_json_value(item, path=f"{path}[{idx}]") for idx, item in enumerate(value))
    raise TypeError(f"{path} contains non-JSON-serializable value of type {type(value).__name__}")


def thaw_json_value(value: Any) -> Any:
    """Convert frozen ``MappingProxyType`` / ``tuple`` trees back into plain JSON dicts/lists."""
    if isinstance(value, Mapping):
        return {str(k): thaw_json_value(v) for k, v in value.items()}
    if isinstance(value, tuple):
        return [thaw_json_value(v) for v in value]
    if isinstance(value, list):
        return [thaw_json_value(v) for v in value]
    return value


@dataclass(frozen=True, slots=True)
class Task:
    """Immutable descriptor for an atomic ``agent`` or ``script`` task (Spec v3.2 §3.3)."""

    kind: TaskKind
    name: str
    role: str | None = None
    title: str | None = None
    brief: str = ""
    deliverables: Sequence[str | Mapping[str, Any]] = ()
    argv: Sequence[str] | None = None
    cwd: str | None = None
    workdir: Mapping[str, Any] | None = None
    resources: Mapping[str, int] | None = None
    timeout: str | int | float | None = None
    watch: Mapping[str, Any] | None = None
    env: Mapping[str, str] | None = None
    meta: Mapping[str, Any] = field(default_factory=dict)
    tag: str | None = None
    max_retries: int = 0

    def __post_init__(self) -> None:
        try:
            parsed_kind = self.kind if isinstance(self.kind, TaskKind) else TaskKind(self.kind)
        except ValueError as exc:
            raise ValueError(f"Task.kind must be 'agent' or 'script', got {self.kind!r}") from exc
        object.__setattr__(self, "kind", parsed_kind)

        if isinstance(self.max_retries, bool) or not isinstance(self.max_retries, int) or self.max_retries < 0:
            raise ValueError(f"Task.max_retries must be an integer >= 0, got {self.max_retries!r}")
        if parsed_kind is TaskKind.AGENT and self.max_retries != 0:
            raise ValueError("Task.max_retries is only valid for script tasks")

        if not isinstance(self.name, str) or not self.name.strip():
            raise ValueError("Task.name must be a non-empty string")
        object.__setattr__(self, "name", self.name.strip())

        # What this task is for, in a sentence; shown in place of the role wherever tasks are named
        if self.title is not None:
            if not isinstance(self.title, str) or not self.title.strip():
                raise ValueError("Task.title must be a non-empty string when provided")
            object.__setattr__(self, "title", self.title.strip())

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
            object.__setattr__(self, "workdir", validate_workdir_mapping(self.workdir))

        if self.env is not None:
            object.__setattr__(self, "env", validate_env_mapping(self.env))

        if not isinstance(self.meta, Mapping):
            raise TypeError(f"Task.meta must be a mapping, got {type(self.meta).__name__}")
        object.__setattr__(self, "meta", freeze_json_value(self.meta, path="Task.meta"))

        if parsed_kind is TaskKind.AGENT:
            self._validate_agent_task()
        else:
            self._validate_script_task()

    def _validate_agent_task(self) -> None:
        """An agent task is told what to do (``role``, ``brief``, ``deliverables``); nothing of a script's is set."""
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
            raise TypeError("Task.deliverables must be a sequence of relative file path strings or mappings")
        validated_deliv = tuple(validate_deliverable_entry(d) for d in self.deliverables)
        object.__setattr__(self, "deliverables", validated_deliv)

    def _validate_script_task(self) -> None:
        """A script task is a command line; what only an agent has must be left out."""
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

        object.__setattr__(self, "argv", validated_argv(self.argv))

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
            object.__setattr__(self, "resources", validate_resources_mapping(self.resources))

        if self.watch is not None:
            object.__setattr__(self, "watch", validate_watch_mapping(self.watch))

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
            "title": self.title,
            "brief": self.brief,
            "deliverables": [dict(d) if isinstance(d, Mapping) else d for d in self.deliverables],
            "argv": list(self.argv) if self.argv is not None else None,
            "cwd": self.cwd,
            "workdir": thaw_json_value(self.workdir) if self.workdir is not None else None,
            "resources": dict(self.resources) if self.resources is not None else None,
            "timeout": self.timeout,
            "watch": thaw_json_value(self.watch) if self.watch is not None else None,
            "env": dict(self.env) if self.env is not None else None,
            "meta": thaw_json_value(self.meta),
            "tag": self.tag,
            **({"max_retries": self.max_retries} if self.max_retries else {}),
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
    title: str | None = None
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
        object.__setattr__(self, "meta", freeze_json_value(self.meta, path="TaskView.meta"))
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
            "title": self.title,
            "tag": self.tag,
            "meta": thaw_json_value(self.meta),
            "dispatch": self.dispatch,
            "parent_task_id": self.parent_task_id,
            "ref_task_ids": list(self.ref_task_ids),
            "created_at": self.created_at,
            "started_at": self.started_at,
            "finished_at": self.finished_at,
            "duration": self.duration,
        }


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
        object.__setattr__(self, "output_json", freeze_json_value(self.output_json, path="TaskDone.output_json"))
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
            object.__setattr__(self, "detail", freeze_json_value(self.detail, path="TaskError.detail"))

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
            "detail": thaw_json_value(self.detail) if self.detail is not None else None,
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
        object.__setattr__(self, "output_json", freeze_json_value(self.output_json, path="TaskFailed.output_json"))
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


@dataclass(frozen=True, slots=True)
class ArtifactSource:
    """Pure descriptor pointing to a file or directory to archive into a dataset slot."""

    path: str
    task_id: str | None = None
    base_dir: str | None = None
    origin: str = "task_dir"
    optional: bool = False

    def __post_init__(self) -> None:
        object.__setattr__(self, "path", validate_artifact_subpath(self.path))
        if self.task_id is not None:
            if not isinstance(self.task_id, str) or not self.task_id.strip():
                raise ValueError("ArtifactSource.task_id must be a non-empty string when set")
            object.__setattr__(self, "task_id", self.task_id.strip())
        if self.base_dir is not None:
            if not isinstance(self.base_dir, str) or not self.base_dir.strip():
                raise ValueError("ArtifactSource.base_dir must be a non-empty string when set")
            object.__setattr__(self, "base_dir", self.base_dir.strip())
        eff_origin = "base_dir" if (self.base_dir and self.origin == "task_dir" and not self.task_id) else self.origin
        if not isinstance(eff_origin, str) or eff_origin.strip() not in ARTIFACT_ORIGINS:
            raise ValueError(f"ArtifactSource.origin must be one of {sorted(ARTIFACT_ORIGINS)}, got {self.origin!r}")
        object.__setattr__(self, "origin", eff_origin.strip())
        if not isinstance(self.optional, bool):
            raise TypeError("ArtifactSource.optional must be a boolean")

    @classmethod
    def from_value(cls, raw: str | ArtifactSource | Mapping[str, Any]) -> ArtifactSource:
        if isinstance(raw, cls):
            return raw
        if isinstance(raw, str):
            return cls(path=raw)
        if isinstance(raw, Mapping):
            return cls(
                path=raw["path"],
                task_id=raw.get("task_id"),
                base_dir=raw.get("base_dir"),
                origin=str(raw.get("origin") or "task_dir"),
                optional=bool(raw.get("optional", False)),
            )
        raise TypeError(f"Expected str, Mapping, or ArtifactSource, got {type(raw).__name__}")

    def to_dict(self) -> dict[str, Any]:
        return {
            "path": self.path,
            "task_id": self.task_id,
            "base_dir": self.base_dir,
            "origin": self.origin,
            "optional": self.optional,
        }


def _normalize_str_tuple(values: Sequence[str], *, field_name: str) -> tuple[str, ...]:
    if isinstance(values, (str, bytes)) or not isinstance(values, Sequence):
        raise TypeError(f"{field_name} must be a sequence of strings")
    cleaned: list[str] = []
    for item in values:
        if not isinstance(item, str) or not item.strip():
            raise ValueError(f"{field_name} entries must be non-empty strings")
        val = item.strip()
        if val not in cleaned:
            cleaned.append(val)
    return tuple(cleaned)


@dataclass(frozen=True, slots=True)
class CollectRecord:
    """Domain-agnostic record descriptor queued by a method via ``ctx.collect(...)``."""

    key: str
    source_task_id: str | None = None
    eval_task_ids: Sequence[str] = ()
    parent_key: str | None = None
    outcome: str = "completed"
    tags: Sequence[str] = ()
    fidelity: Mapping[str, Any] = field(default_factory=dict)
    fields: Mapping[str, Any] = field(default_factory=dict)
    artifacts: Mapping[str, str | ArtifactSource | Mapping[str, Any]] = field(default_factory=dict)
    merge: bool = True

    def __post_init__(self) -> None:
        if not isinstance(self.key, str) or not self.key.strip():
            raise ValueError("CollectRecord.key must be a non-empty string")
        object.__setattr__(self, "key", self.key.strip())
        for opt_field in ("source_task_id", "parent_key"):
            val = getattr(self, opt_field)
            if val is not None:
                if not isinstance(val, str) or not val.strip():
                    raise ValueError(f"CollectRecord.{opt_field} must be a non-empty string when set")
                object.__setattr__(self, opt_field, val.strip())
        if not isinstance(self.outcome, str) or not self.outcome.strip():
            raise ValueError("CollectRecord.outcome must be a non-empty string")
        object.__setattr__(self, "outcome", self.outcome.strip())
        object.__setattr__(self, "eval_task_ids", _normalize_str_tuple(self.eval_task_ids, field_name="eval_task_ids"))
        object.__setattr__(self, "tags", _normalize_str_tuple(self.tags, field_name="tags"))
        if not isinstance(self.fidelity, Mapping):
            raise TypeError("CollectRecord.fidelity must be a mapping")
        object.__setattr__(self, "fidelity", freeze_json_value(self.fidelity, path="CollectRecord.fidelity"))
        if not isinstance(self.fields, Mapping):
            raise TypeError("CollectRecord.fields must be a mapping")
        object.__setattr__(self, "fields", freeze_json_value(self.fields, path="CollectRecord.fields"))
        if not isinstance(self.artifacts, Mapping):
            raise TypeError("CollectRecord.artifacts must be a mapping")
        norm_art = {str(k).strip(): ArtifactSource.from_value(v) for k, v in self.artifacts.items() if str(k).strip()}
        object.__setattr__(self, "artifacts", MappingProxyType(norm_art))
        if not isinstance(self.merge, bool):
            raise TypeError("CollectRecord.merge must be a boolean")

    @classmethod
    def from_value(cls, raw: CollectRecord | Mapping[str, Any]) -> CollectRecord:
        if isinstance(raw, cls):
            return raw
        if not isinstance(raw, Mapping):
            raise TypeError(f"Expected CollectRecord or Mapping, got {type(raw).__name__}")
        return cls(
            key=raw["key"],
            source_task_id=raw.get("source_task_id"),
            eval_task_ids=tuple(raw.get("eval_task_ids") or ()),
            parent_key=raw.get("parent_key"),
            outcome=str(raw.get("outcome") or "completed"),
            tags=tuple(raw.get("tags") or ()),
            fidelity=dict(raw.get("fidelity") or {}),
            fields=dict(raw.get("fields") or {}),
            artifacts=dict(raw.get("artifacts") or {}),
            merge=bool(raw.get("merge", True)),
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "key": self.key,
            "source_task_id": self.source_task_id,
            "eval_task_ids": list(self.eval_task_ids),
            "parent_key": self.parent_key,
            "outcome": self.outcome,
            "tags": list(self.tags),
            "fidelity": thaw_json_value(self.fidelity),
            "fields": thaw_json_value(self.fields),
            "artifacts": {k: v.to_dict() for k, v in self.artifacts.items()},  # type: ignore[union-attr]
            "merge": self.merge,
        }


@dataclass(frozen=True, slots=True)
class CollectionIssue:
    """Non-fatal validation or archival issue reported by ``ctx.collect(...)``."""

    record_key: str
    slot: str
    reason: str
    severity: str = "error"

    def to_dict(self) -> dict[str, str]:
        return {
            "record_key": self.record_key,
            "slot": self.slot,
            "reason": self.reason,
            "severity": self.severity,
        }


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

    @property
    def wall_seconds(self) -> float:
        """Elapsed wall time at this delivery, including pauses and queueing."""
        ...

    def publish(self, panels: Sequence[Mapping[str, Any]]) -> list[Any]:
        """Atomically replace ``views.json`` with validated panels; return rejected issues."""
        ...

    def headline(self, text: str, notify: bool = False) -> None:
        """Update single-line status headline; queue one-line host notification if ``notify=True``."""
        ...

    def log(self, text: str) -> None:
        """Append a structured log entry committed within the current delivery transaction."""
        ...


@runtime_checkable
class NodePanelsContextProtocol(ContextProtocol, Protocol):
    """Extended execution context supporting node-scoped panel publishing via ``ctx.publish_node(...)``."""

    def publish_node(self, node_id: str, panels: Sequence[Mapping[str, Any]]) -> list[Any]:
        """Atomically write ``views/nodes/<node_id>.json`` with validated node-scoped panels."""
        ...


@runtime_checkable
class DatasetContextProtocol(ContextProtocol, Protocol):
    """Extended execution context supporting transactional dataset collection via ``ctx.collect(...)``."""

    def collect(
        self,
        records: CollectRecord | Mapping[str, Any] | Sequence[CollectRecord | Mapping[str, Any]],
    ) -> list[CollectionIssue]:
        """Queue one or more dataset records to flush after transaction commit."""
        ...


# What a method measures its baseline in: each metric a number, or ``{"value": number, "unit": "ms" | None}``
BaselineMetrics: TypeAlias = Mapping[str, float | int | Mapping[str, Any]]


@runtime_checkable
class BaselineContextProtocol(ContextProtocol, Protocol):
    """Extended execution context that reads and records the run's baseline."""

    @property
    def baseline(self) -> Mapping[str, Any] | None:
        """Read-only view of the run's active baseline (configured via ``run.baseline`` or ``set_baseline``)."""
        ...

    def set_baseline(self, label: str | None, metrics: BaselineMetrics, task_id: str | None = None) -> None:
        """Record what the code the run started from measures. It becomes the baseline of the run: the base
        layer draws it on every chart whose axes name one of its metrics. Written once the event has
        committed; the last call of a run wins."""
        ...


def get_baseline(ctx: ContextProtocol) -> dict[str, Any] | None:
    """Return ``{label, metrics, values, task_id}`` when ``ctx`` carries a baseline, else ``None``."""
    raw = getattr(ctx, "baseline", None)
    if not isinstance(raw, Mapping):
        return None
    metrics_raw = raw.get("metrics")
    if not isinstance(metrics_raw, Mapping) or not metrics_raw:
        return None
    metrics_out: dict[str, dict[str, Any]] = {}
    values_out: dict[str, float] = {}
    for key, entry in metrics_raw.items():
        if isinstance(entry, Mapping) and isinstance(entry.get("value"), (int, float)) and not isinstance(
            entry.get("value"), bool
        ):
            val = float(entry["value"])
            metrics_out[str(key)] = {"value": val, "unit": entry.get("unit")}
            values_out[str(key)] = val
        elif isinstance(entry, (int, float)) and not isinstance(entry, bool):
            val = float(entry)
            metrics_out[str(key)] = {"value": val, "unit": None}
            values_out[str(key)] = val
    if not values_out:
        return None
    return {
        "label": str(raw.get("label") or "基线"),
        "metrics": metrics_out,
        "values": values_out,
        "task_id": raw.get("task_id") if isinstance(raw.get("task_id"), str) else None,
    }


def set_baseline(ctx: ContextProtocol, label: str | None, metrics: BaselineMetrics, task_id: str | None = None) -> bool:
    """Record the baseline through ``ctx`` when it can record one; on a context that cannot, nothing is
    recorded. Whether it was."""
    recorder = getattr(ctx, "set_baseline", None)
    if not callable(recorder):
        return False
    recorder(label, metrics, task_id)
    return True


def collect_records(
    ctx: ContextProtocol,
    records: CollectRecord | Mapping[str, Any] | Sequence[CollectRecord | Mapping[str, Any]],
) -> list[CollectionIssue]:
    """Queue dataset records when ``ctx`` supports ``collect(...)``; validate and no-op on minimal test doubles."""
    collector = getattr(ctx, "collect", None)
    if callable(collector):
        return list(collector(records))
    items = (
        [records]
        if isinstance(records, (CollectRecord, Mapping))
        else list(records)
        if isinstance(records, Sequence) and not isinstance(records, (str, bytes))
        else None
    )
    if items is None:
        msg = f"Expected CollectRecord or sequence, got {type(records).__name__}"
        return [CollectionIssue("_batch", "_record", msg)]
    issues: list[CollectionIssue] = []
    for idx, item in enumerate(items):
        try:
            CollectRecord.from_value(item)
        except (KeyError, TypeError, ValueError) as exc:
            raw_key = str(item.get("key") or f"#{idx}") if isinstance(item, Mapping) else f"#{idx}"
            issues.append(CollectionIssue(raw_key, "_record", str(exc)))
    return issues


class Method(ABC):
    """Abstract base class for pure, synchronous Grove method state machines."""

    # Optional validated input names containing project directories to protect in every worktree.
    protected_path_inputs: tuple[str, ...] = ()

    @abstractmethod
    def on_event(self, ctx: ContextProtocol, event: Event) -> list[Action]:
        """Advance ``ctx.state`` on an atomic ``event`` and return newly scheduled tasks or terminal signals."""

    def adapt_watch_argv(
        self, argv: list[str], *, task_name: str, meta: Mapping[str, Any], work_dir: Path, cwd: Path
    ) -> list[str]:
        """Route or reject an agent command before job allocation. Script tasks never use this hook."""
        return argv

    def on_finish(self, ctx: ContextProtocol, reason: str) -> None:
        """Optional hook invoked right before a run enters a terminal state via any path."""
        return


__all__ = [
    "EXPERIMENT_RUNNER_ARGV",
    "Action",
    "ArtifactSource",
    "Attention",
    "BaselineContextProtocol",
    "CollectRecord",
    "CollectionIssue",
    "CommitInfo",
    "CommitQueryProtocol",
    "ContextProtocol",
    "DatasetContextProtocol",
    "Event",
    "Finish",
    "Method",
    "NodePanelsContextProtocol",
    "Note",
    "ResolvedMetric",
    "Resumed",
    "RunPaths",
    "Started",
    "Task",
    "TaskDone",
    "TaskError",
    "TaskFailed",
    "TaskQueryProtocol",
    "TaskView",
    "build_prepare_request",
    "collect_records",
    "get_baseline",
    "metric_entry",
    "node_metrics",
    "prepare_baseline",
    "resolve_metric",
    "set_baseline",
    "unpack_evaluation_output",
    "validate_artifact_subpath",
]
