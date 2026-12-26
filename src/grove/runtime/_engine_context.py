"""Shared execution context, SDK event builders, and run-directory state helpers for ``RuntimeEngine``."""

from __future__ import annotations

import json
import os
import random
import re
import subprocess
import threading
from collections.abc import Iterable, Mapping, Sequence
from datetime import UTC, datetime
from pathlib import Path
from types import MappingProxyType
from typing import Any, Final

from grove.api import (
    CommitInfo,
    CommitQueryProtocol,
    ContextProtocol,
    Event,
    Note,
    Resumed,
    RunPaths,
    Started,
    TaskDone,
    TaskError,
    TaskFailed,
    TaskQueryProtocol,
    TaskView,
)
from grove.runtime._contracts import (
    BudgetTrackerProtocol,
    FourDimMetrics,
    PanelValidationIssue,
    PanelValidatorProtocol,
    RunRow,
    TaskRow,
)
from grove.runtime._proc import NO_WINDOW
from grove.runtime.baseline import baseline_record
from grove.runtime.loader import MissingInputError
from grove.runtime.store import (
    SQLiteStore,
    project_registry_id,
    update_project_registry,
    write_json_atomic,
)
from grove.spec import EventKind, FailReason, TaskStatus

STALL_BACKOFF_SCHEDULE: Final[tuple[float, ...]] = (
    60.0,
    300.0,
    900.0,
    1800.0,
    1800.0,
    1800.0,
    1800.0,
    1800.0,
)

DEFAULT_GIT_EXCLUDES: Final[tuple[str, ...]] = (
    "/.grove/",
    "/grove.yml",
    "/.grove_pyshim/",
)

# While idle, ``grove_wait`` re-runs the advance loop this often to reconcile finished background
# scripts; anything that changes run state in this process wakes it immediately instead.
WAITER_IDLE_RECONCILE_SECONDS: Final[float] = 1.0

_WAIT_COND_GUARD = threading.Lock()
_WAIT_CONDITIONS: dict[str, threading.Condition] = {}
_REGISTRY_CACHE: dict[str, tuple[Any, ...]] = {}


_SAFE_NODE_ID_RE: Final[re.Pattern[str]] = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,127}$")


def validate_node_id(node_id: str) -> str:
    """Validate a safe single-segment node identifier for node-scoped panel files."""
    if not isinstance(node_id, str) or not node_id:
        raise ValueError("node_id must be a non-empty string")
    if "\x00" in node_id or "/" in node_id or "\\" in node_id or ".." in node_id:
        raise ValueError(f"Unsafe node_id: {node_id!r}")
    if _SAFE_NODE_ID_RE.fullmatch(node_id) is None:
        raise ValueError(f"node_id contains unsupported characters: {node_id!r}")
    return node_id


def _run_condition(run_dir: Path) -> threading.Condition:
    """Process-wide condition variable keyed by run directory (shared by every ``RuntimeEngine``)."""
    key = os.path.normcase(str(Path(run_dir).resolve()))
    with _WAIT_COND_GUARD:
        cond = _WAIT_CONDITIONS.get(key)
        if cond is None:
            cond = threading.Condition()
            _WAIT_CONDITIONS[key] = cond
        return cond


class ActiveRunExistsError(RuntimeError):
    """Raised by ``grove_start`` when the project already holds a non-terminal run (one active run per project)."""

    def __init__(self, run_id: str, status: str) -> None:
        self.run_id = run_id
        self.status = status
        super().__init__(
            f"Project already has an unfinished run {run_id!r} (status={status}); "
            f"resume it with grove_start(run_id={run_id!r}) or stop it with grove_control "
            "before starting another method"
        )


def start_error_payload(exc: BaseException) -> dict[str, Any] | None:
    """Machine-readable form of the two ``grove_start`` refusals a session must act on, else ``None``.

    ``missing_inputs`` carries the questions to ask the user; ``active_run_exists`` carries the run
    to resume or stop. Any other exception is reported as text, as before.
    """
    if isinstance(exc, MissingInputError):
        return {
            "error": "missing_inputs",
            "message": str(exc),
            "missing_inputs": dict(exc.missing_prompts),
        }
    if isinstance(exc, ActiveRunExistsError):
        return {
            "error": "active_run_exists",
            "message": str(exc),
            "run_id": exc.run_id,
            "status": exc.status,
        }
    return None


class _MethodExecutionFailure(Exception):
    """Internal wrapper escaping ``store.transaction()`` to force full SQLite rollback on ``on_event`` failure."""

    def __init__(self, cause: BaseException) -> None:
        self.cause = cause
        super().__init__(f"{type(cause).__name__}: {cause}")


def _task_row_to_view(row: TaskRow, run_dir: Path) -> TaskView:
    dur: float | None = None
    if row.started_at is not None and row.finished_at is not None and row.finished_at >= row.started_at:
        dur = row.finished_at - row.started_at
    return TaskView(
        id=row.task_id,
        name=row.name,
        kind=row.kind,
        status=row.status,
        dir=run_dir / "tasks" / row.task_id,
        role=row.role,
        title=row.title,
        tag=row.tag,
        meta=json.loads(row.meta_json or "{}"),
        dispatch=row.dispatch_count,
        parent_task_id=row.parent_task_id,
        ref_task_ids=tuple(json.loads(row.ref_task_ids_json or "[]")),
        created_at=row.created_at,
        started_at=row.started_at,
        finished_at=row.finished_at,
        duration=dur,
    )


def _task_row_to_commit_info(row: TaskRow) -> CommitInfo | None:
    if not row.base_commit or not row.head_commit:
        return None
    changed: tuple[str, ...] = ()
    if row.patch_path and Path(row.patch_path).is_file():
        files: list[str] = []
        try:
            for line in Path(row.patch_path).read_text(encoding="utf-8", errors="replace").splitlines():
                if line.startswith("+++ b/"):
                    fname = line[len("+++ b/") :].strip()
                    if fname and fname != "/dev/null" and fname not in files:
                        files.append(fname)
        except OSError:
            pass
        changed = tuple(files)
    return CommitInfo(
        base_commit=row.base_commit,
        head_commit=row.head_commit,
        patch_path=Path(row.patch_path) if row.patch_path else None,
        changed_files=changed,
        diff_stat=row.diff_stat or "",
    )


class _StoreTaskQuery(TaskQueryProtocol):
    """Consistent read-only ``ctx.tasks`` implementation reading inside the active delivery transaction."""

    def __init__(self, store: SQLiteStore, run_id: str, run_dir: Path) -> None:
        self._store = store
        self._run_id = run_id
        self._run_dir = run_dir

    def get(self, task_id: str) -> TaskView | None:
        row = self._store.get_task(self._run_id, task_id)
        return _task_row_to_view(row, self._run_dir) if row is not None else None

    def list(
        self,
        *,
        status: TaskStatus | str | Iterable[TaskStatus | str] | None = None,
        name: str | Iterable[str] | None = None,
    ) -> list[TaskView]:
        statuses: tuple[str, ...] | None = None
        if status is not None:
            statuses = (str(status),) if isinstance(status, (str, TaskStatus)) else tuple(str(s) for s in status)

        names: tuple[str, ...] | None = None
        if name is not None:
            names = (name,) if isinstance(name, str) else tuple(str(n) for n in name)

        rows = self._store.list_tasks(self._run_id, statuses=statuses, names=names)
        return [_task_row_to_view(r, self._run_dir) for r in rows]


class _StoreCommitQuery(CommitQueryProtocol):
    """Read-only ``ctx.commits`` implementation."""

    def __init__(self, store: SQLiteStore, run_id: str) -> None:
        self._store = store
        self._run_id = run_id

    def get(self, task_id: str) -> CommitInfo | None:
        row = self._store.get_task(self._run_id, task_id)
        if row is None:
            return None
        return _task_row_to_commit_info(row)


class _DeliveryContext(ContextProtocol):
    """Deterministic execution context supplied to ``Method.on_event`` and ``Method.on_finish``."""

    def __init__(
        self,
        *,
        wall_seconds: float,
        state: dict[str, Any],
        inputs: Mapping[str, Any],
        env: Mapping[str, str],
        paths: RunPaths,
        tasks: TaskQueryProtocol,
        commits: CommitQueryProtocol,
        rng: random.Random,
        panel_validator: PanelValidatorProtocol,
        baseline: Mapping[str, Any] | None = None,
    ) -> None:
        self._wall_seconds = wall_seconds
        self.state = state
        self.inputs = MappingProxyType(dict(inputs))
        self.env = MappingProxyType(dict(env))
        self.paths = paths
        self.tasks = tasks
        self.commits = commits
        self.rng = rng
        self._panel_validator = panel_validator
        self._initial_baseline: dict[str, Any] | None = dict(baseline) if isinstance(baseline, Mapping) else None
        self._published_payload: tuple[list[dict[str, Any]], list[PanelValidationIssue]] | None = None
        self._pending_node_panels: dict[str, tuple[list[dict[str, Any]], list[PanelValidationIssue]]] = {}
        self._pending_collections: list[Any] = []
        # The baseline the method set during this event, written to the run directory once it has committed
        self._pending_baseline: dict[str, Any] | None = None
        self._latest_headline: str | None = None
        self._notified_headline: str | None = None
        self._logs: list[str] = []

    @property
    def wall_seconds(self) -> float:
        return self._wall_seconds

    @property
    def baseline(self) -> Mapping[str, Any] | None:
        active = self._pending_baseline if self._pending_baseline is not None else self._initial_baseline
        return MappingProxyType(dict(active)) if active is not None else None

    def set_baseline(self, label: str | None, metrics: Any, task_id: str | None = None) -> None:
        self._pending_baseline = baseline_record(label, metrics, task_id=task_id)

    def publish(self, panels: Sequence[Mapping[str, Any]]) -> list[PanelValidationIssue]:
        valid, issues = self._panel_validator.validate_panels(panels)
        self._published_payload = (valid, issues)
        for issue in issues:
            self._logs.append(
                f"[panel_dropped] index={issue.panel_index} id={issue.panel_id!r} "
                f"type={issue.panel_type!r} field={issue.field}: {issue.reason}"
            )
        return list(issues)

    def publish_node(self, node_id: str, panels: Sequence[Mapping[str, Any]]) -> list[PanelValidationIssue]:
        safe_id = validate_node_id(node_id)
        valid, issues = self._panel_validator.validate_panels(panels)
        self._pending_node_panels[safe_id] = (valid, issues)
        for issue in issues:
            self._logs.append(
                f"[node_panel_dropped] node_id={safe_id!r} index={issue.panel_index} id={issue.panel_id!r} "
                f"type={issue.panel_type!r} field={issue.field}: {issue.reason}"
            )
        return list(issues)

    def collect(
        self,
        records: Any,
    ) -> list[Any]:
        from grove.api import CollectionIssue, CollectRecord

        items = (
            [records]
            if isinstance(records, (CollectRecord, Mapping))
            else list(records)
            if isinstance(records, Sequence) and not isinstance(records, (str, bytes))
            else None
        )
        if items is None:
            msg = f"Expected CollectRecord or sequence, got {type(records).__name__}"
            iss = CollectionIssue("_batch", "_record", msg)
            self._logs.append(f"[collect_dropped] {iss.reason}")
            return [iss]
        issues: list[CollectionIssue] = []
        for idx, item in enumerate(items):
            try:
                parsed = CollectRecord.from_value(item)
                self._pending_collections.append(parsed)
            except (KeyError, TypeError, ValueError) as exc:
                raw_key = str(item.get("key") or f"#{idx}") if isinstance(item, Mapping) else f"#{idx}"
                iss = CollectionIssue(raw_key, "_record", str(exc))
                issues.append(iss)
                self._logs.append(f"[collect_dropped] key={raw_key!r}: {exc}")
        return issues

    def headline(self, text: str, notify: bool = False) -> None:
        if not isinstance(text, str):
            raise TypeError("headline text must be a string")
        cleaned = text.strip()
        self._latest_headline = cleaned
        if notify and cleaned:
            self._notified_headline = cleaned

    def log(self, text: str) -> None:
        if not isinstance(text, str):
            raise TypeError("log text must be a string")
        self._logs.append(text)


def _is_git_repo(project_dir: Path) -> bool:
    if (project_dir / ".git").exists():
        return True
    try:
        proc = subprocess.run(
            ["git", "rev-parse", "--git-dir"],
            creationflags=NO_WINDOW,
            cwd=project_dir,
            capture_output=True,
            text=True,
            check=False,
        )
        return proc.returncode == 0
    except OSError:
        return False


def _format_apply_command(run_id: str, task_id: str | None) -> str | None:
    if not task_id or not str(task_id).strip():
        return None
    return f"grove apply {run_id} {str(task_id).strip()} --in-place"


def build_sdk_event(
    store: SQLiteStore,
    run_id: str,
    rdir: Path,
    kind: EventKind,
    task_id: str | None,
    payload: Mapping[str, Any],
) -> Event:
    """Construct a typed ``grove.api.Event`` from a persisted ``EventRow``."""
    if kind is EventKind.STARTED:
        return Started()
    if kind is EventKind.NOTE:
        return Note(text=str(payload.get("text", "")))
    if kind is EventKind.RESUMED:
        return Resumed(after=float(payload.get("after", 0.0)))

    assert task_id is not None, f"Event {kind} requires task_id"
    t_row = store.get_task(run_id, task_id)
    assert t_row is not None, f"Task {task_id} missing for event {kind}"
    t_view = _task_row_to_view(t_row, rdir)

    raw_commit = payload.get("commit")
    if isinstance(raw_commit, Mapping) and raw_commit.get("base_commit") and raw_commit.get("head_commit"):
        commit_info: CommitInfo | None = CommitInfo(
            base_commit=str(raw_commit["base_commit"]),
            head_commit=str(raw_commit["head_commit"]),
            patch_path=Path(raw_commit["patch_path"]) if raw_commit.get("patch_path") else None,
            changed_files=tuple(raw_commit.get("changed_files") or ()),
            diff_stat=str(raw_commit.get("diff_stat") or ""),
        )
    else:
        commit_info = _task_row_to_commit_info(t_row)

    fallback_log = Path(t_row.log_path) if t_row.log_path else None
    log_p = Path(payload["log_path"]) if payload.get("log_path") else fallback_log
    out_map = payload.get("output_json") if isinstance(payload.get("output_json"), Mapping) else {}
    dur = float(payload.get("duration") or 0.0)

    if kind is EventKind.TASK_DONE:
        return TaskDone(
            task=t_view,
            summary=str(payload.get("summary") or t_row.summary or ""),
            output_json=out_map,
            exit_code=int(payload.get("exit_code", 0)),
            duration=dur,
            log_path=log_p,
            commit=commit_info,
        )

    if kind is EventKind.TASK_FAILED:
        err = TaskError(
            reason=FailReason(str(payload.get("reason") or FailReason.EXIT)),
            message=str(payload.get("message") or ""),
            matched_line=payload.get("matched_line"),
            detail=payload.get("detail") if isinstance(payload.get("detail"), Mapping) else None,
        )
        raw_ec = payload.get("exit_code")
        return TaskFailed(
            task=t_view,
            error=err,
            output_json=out_map,
            exit_code=int(raw_ec) if raw_ec is not None else None,
            duration=dur,
            log_path=log_p,
            commit=commit_info,
        )

    raise ValueError(f"Unsupported EventKind: {kind!r}")


def compute_and_apply_metrics(
    budget: BudgetTrackerProtocol,
    store: SQLiteStore,
    run: RunRow,
    now: float,
) -> FourDimMetrics:
    """Recompute 4D metrics from store tables and update ``run`` fields in-memory."""
    metrics = budget.compute_metrics(
        created_at=run.created_at,
        now=now,
        dispatches=store.list_dispatches(run.run_id),
        jobs=store.list_jobs(run.run_id),
        leases=store.list_leases(run.run_id),
    )
    run.wall_seconds = metrics.wall_seconds
    run.active_seconds = metrics.active_seconds
    run.agent_seconds = metrics.agent_seconds
    run.resource_seconds_json = json.dumps(dict(metrics.resource_seconds))
    return metrics


def read_stall_state(rdir: Path) -> dict[str, Any]:
    p = rdir / "stall.json"
    if not p.is_file():
        return {"retries": 0, "wake_at": None, "delay": 0.0}
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {"retries": 0, "wake_at": None, "delay": 0.0}
    except (OSError, json.JSONDecodeError):
        return {"retries": 0, "wake_at": None, "delay": 0.0}


def write_stall_state(rdir: Path, *, retries: int, wake_at: float | None, delay: float = 0.0) -> None:
    write_json_atomic(
        rdir / "stall.json",
        {"retries": int(retries), "wake_at": wake_at, "delay": float(delay)},
    )


def append_run_logs(rdir: Path, seq: int, lines: Sequence[str]) -> None:
    if not lines:
        return
    log_file = rdir / "run.log"
    now_iso = datetime.now(UTC).isoformat()
    with log_file.open("a", encoding="utf-8") as handle:
        for entry in lines:
            handle.write(f"{now_iso} [seq={seq}] {entry}\n")


def sync_project_registry(project_dir: Path, run: RunRow, cfg: Mapping[str, Any]) -> None:
    inputs = cfg.get("inputs") or {}
    goal = str(inputs.get("goal") or inputs.get("objective") or "")
    payload = (run.run_id, str(run.status), run.method_name, goal, float(run.updated_at or 0.0))
    cache_key = project_registry_id(project_dir)
    if _REGISTRY_CACHE.get(cache_key) == payload:
        return
    update_project_registry(
        project_dir,
        latest_run_id=run.run_id,
        updated_at=run.updated_at,
        method_name=run.method_name,
        goal=goal,
    )
    _REGISTRY_CACHE[cache_key] = payload
