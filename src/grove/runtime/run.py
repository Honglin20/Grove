"""Three-phase ACID transaction coordinator (``Reconcile -> Deliver -> Launch``) for Grove v0.3.1.

``RuntimeEngine`` orchestrates state persistence, method event delivery, detached script execution,
work-order claiming, streaming child monitoring, user note injection, and 4D runtime accounting
against the frozen protocols in ``grove.runtime._contracts`` and ``grove.api``.
"""

from __future__ import annotations

import difflib
import json
import os
import random
import secrets
import sqlite3
import sys
import threading
import time
from dataclasses import replace
from datetime import datetime, timezone
from pathlib import Path
from types import MappingProxyType
from typing import TYPE_CHECKING, Any, Final, Iterable, Mapping, Sequence

from grove.api import (
    Action,
    Attention,
    CommitInfo,
    CommitQueryProtocol,
    ContextProtocol,
    Event,
    Finish,
    Note,
    Resumed,
    RunPaths,
    Started,
    Task,
    TaskDone,
    TaskError,
    TaskFailed,
    TaskQueryProtocol,
    TaskView,
)
from grove.runtime._contracts import (
    BudgetTrackerProtocol,
    FourDimMetrics,
    GuardProtocol,
    JobRow,
    PanelValidationIssue,
    PanelValidatorProtocol,
    ProcessSupervisorProtocol,
    ResourcePoolProtocol,
    RunRow,
    TaskRow,
    WaitOutcome,
    WatchOutcome,
    WatchSpec,
    WebExporterProtocol,
    WorkdirSpec,
    WorkspaceManagerProtocol,
)
from grove.runtime._proc import NO_WINDOW
from grove.runtime.loader import (
    LoadedMethod,
    MissingInputError,
    ProjectConfig,
    discover_available_methods,
    load_method,
    load_project_config,
    parse_method_manifest,
    render_env_templates,
    resolve_method_dir,
)
from grove.runtime.locks import HeldLock, project_lock, run_lock, run_lock_path
from grove.runtime.notes import enqueue_user_note
from grove.runtime.schedule import (
    SUBAGENT_WATCH_ORIGIN,
    WAITER_LEASE_MARGIN_SECONDS,
    acquire_waiter_lease_if_needed,
    claim_agent_dispatches,
    reclaim_exited_agents,
    resolve_task_base_commit,
    validate_and_record_done,
)
from grove.runtime.store import (
    SQLiteStore,
    project_registry_id,
    update_project_registry,
    write_json_atomic,
    write_text_atomic,
)
from grove.spec import (
    ACTIVE_JOB_STATUSES,
    DEFAULT_WAIT_SECONDS,
    DEFAULT_WATCH_TIMEOUT_SECONDS,
    GUARD_SENTINEL_NAME,
    MAX_WAIT_SECONDS,
    RESUMABLE_RUN_STATUSES,
    TERMINAL_RUN_STATUSES,
    DispatchStatus,
    EventKind,
    FailReason,
    JobStatus,
    RunStatus,
    TaskKind,
    TaskStatus,
    WatchEventKind,
)

if TYPE_CHECKING:
    from grove.host.base import AgentRefreshResult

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
            f"resume it with grove_start(run_id={run_id!r}) or stop it with grove_control before starting another method"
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
            if isinstance(status, (str, TaskStatus)):
                statuses = (str(status),)
            else:
                statuses = tuple(str(s) for s in status)

        names: tuple[str, ...] | None = None
        if name is not None:
            if isinstance(name, str):
                names = (name,)
            else:
                names = tuple(str(n) for n in name)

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
        state: dict[str, Any],
        inputs: Mapping[str, Any],
        env: Mapping[str, str],
        paths: RunPaths,
        tasks: TaskQueryProtocol,
        commits: CommitQueryProtocol,
        rng: random.Random,
        panel_validator: PanelValidatorProtocol,
    ) -> None:
        self.state = state
        self.inputs = MappingProxyType(dict(inputs))
        self.env = MappingProxyType(dict(env))
        self.paths = paths
        self.tasks = tasks
        self.commits = commits
        self.rng = rng
        self._panel_validator = panel_validator
        self._published_payload: tuple[list[dict[str, Any]], list[PanelValidationIssue]] | None = None
        self._latest_headline: str | None = None
        self._notified_headline: str | None = None
        self._logs: list[str] = []

    def publish(self, panels: Sequence[Mapping[str, Any]]) -> list[PanelValidationIssue]:
        valid, issues = self._panel_validator.validate_panels(panels)
        self._published_payload = (valid, issues)
        for issue in issues:
            self._logs.append(
                f"[panel_dropped] index={issue.panel_index} id={issue.panel_id!r} "
                f"type={issue.panel_type!r} field={issue.field}: {issue.reason}"
            )
        return list(issues)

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


class _FallbackPanelValidator(PanelValidatorProtocol):
    """Graceful fallback validator used only if ``grove.plot.validator`` is unavailable during isolated unit tests."""

    def validate_panels(
        self, panels: Sequence[Mapping[str, Any]]
    ) -> tuple[list[dict[str, Any]], list[PanelValidationIssue]]:
        valid: list[dict[str, Any]] = []
        issues: list[PanelValidationIssue] = []
        seen: set[str] = set()
        for idx, p in enumerate(panels):
            if not isinstance(p, Mapping):
                issues.append(PanelValidationIssue(idx, None, None, "panel", "panel must be a mapping"))
                continue
            pid = p.get("id")
            ptype = p.get("type")
            if not isinstance(pid, str) or not pid or pid in seen:
                issues.append(
                    PanelValidationIssue(
                        idx,
                        pid if isinstance(pid, str) else None,
                        ptype if isinstance(ptype, str) else None,
                        "id",
                        "missing or duplicate panel id",
                    )
                )
                continue
            if not isinstance(ptype, str) or not isinstance(p.get("data"), Mapping):
                issues.append(PanelValidationIssue(idx, pid, ptype if isinstance(ptype, str) else None, "data", "invalid data"))
                continue
            seen.add(pid)
            valid.append(dict(p))
        return valid, issues


class _FallbackExporter(WebExporterProtocol):
    """Graceful fallback exporter used only if ``grove.plot.export`` is not yet written during parallel Wave 1 tests."""

    def export_run_archive(self, run_dir: Path) -> Path:
        out = Path(run_dir) / "run-page.html"
        if not out.exists():
            out.write_text("<!doctype html><html><body>Grove Run Archive</body></html>\n", encoding="utf-8")
        summary_md = Path(run_dir) / "summary.md"
        if not summary_md.exists():
            summary_md.write_text("# Grove Run Summary\n", encoding="utf-8")
        summary_json = Path(run_dir) / "summary.json"
        if not summary_json.exists():
            summary_json.write_text("{}\n", encoding="utf-8")
        return out

    def ensure_server(
        self,
        *,
        project_dir: Path,
        host: str = "127.0.0.1",
        port: int = 0,
        run_id: str | None = None,
    ) -> str:
        return f"http://{host}:{port or 8765}"


def _is_git_repo(project_dir: Path) -> bool:
    if (project_dir / ".git").exists():
        return True
    import subprocess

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


class RuntimeEngine:
    """Canonical 3-phase ``Reconcile -> Deliver -> Launch`` coordinator (``master-plan.md`` §4.1)."""

    def __init__(
        self,
        project_dir: Path,
        *,
        supervisor: ProcessSupervisorProtocol | None = None,
        budget: BudgetTrackerProtocol | None = None,
        workspace: WorkspaceManagerProtocol | None = None,
        guard: GuardProtocol | None = None,
        panel_validator: PanelValidatorProtocol | None = None,
        exporter: WebExporterProtocol | None = None,
    ) -> None:
        self.project_dir: Path = Path(project_dir).resolve()
        self._supervisor = supervisor
        self._budget = budget
        self._workspace = workspace
        self._guard = guard
        self._panel_validator = panel_validator
        self._exporter = exporter

    # ------------------------------------------------------------------
    # Lazy Canonical Dependency Instantiation (master-plan.md §4.1)
    # ------------------------------------------------------------------

    @property
    def supervisor(self) -> ProcessSupervisorProtocol:
        if self._supervisor is None:
            from grove.runtime.jobs import ProcessSupervisor

            self._supervisor = ProcessSupervisor()
        return self._supervisor

    @property
    def budget(self) -> BudgetTrackerProtocol:
        if self._budget is None:
            from grove.runtime.budget import BudgetTracker

            self._budget = BudgetTracker()
        return self._budget

    @property
    def workspace(self) -> WorkspaceManagerProtocol:
        if self._workspace is None:
            from grove.runtime.workspace import WorkspaceManager

            self._workspace = WorkspaceManager()
        return self._workspace

    @property
    def guard(self) -> GuardProtocol:
        if self._guard is None:
            from grove.runtime.guard import WorkspaceGuard

            self._guard = WorkspaceGuard()
        return self._guard

    @property
    def panel_validator(self) -> PanelValidatorProtocol:
        if self._panel_validator is None:
            try:
                from grove.plot.validator import PanelValidator

                self._panel_validator = PanelValidator()
            except ImportError:
                self._panel_validator = _FallbackPanelValidator()
        return self._panel_validator

    @property
    def exporter(self) -> WebExporterProtocol:
        if self._exporter is None:
            try:
                from grove.plot.export import WebExporter

                self._exporter = WebExporter()
            except ImportError:
                self._exporter = _FallbackExporter()
        return self._exporter

    def _make_resource_pool(
        self,
        store: SQLiteStore,
        pool_configs: Mapping[str, Any],
    ) -> ResourcePoolProtocol:
        from grove.runtime.resources import ResourcePool

        return ResourcePool(store, pool_configs)

    # ------------------------------------------------------------------
    # Filesystem & Run Store Discovery Helpers
    # ------------------------------------------------------------------

    @property
    def runs_root(self) -> Path:
        return self.project_dir / ".grove" / "runs"

    def run_dir(self, run_id: str) -> Path:
        return self.runs_root / run_id

    def _open_store(self, run_id: str) -> SQLiteStore:
        rdir = self.run_dir(run_id)
        db_file = rdir / "grove.db"
        if not db_file.is_file():
            raise FileNotFoundError(f"Run {run_id!r} not found at {db_file}")
        return SQLiteStore(db_file)

    def _mint_run_id(self) -> str:
        stamp = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")
        candidate = f"r-{stamp}"
        if not (self.runs_root / candidate).exists():
            return candidate
        return f"r-{stamp}-{secrets.token_hex(2)}"

    def _resolve_target_run_id(self, run_id: str | None, *, allow_terminal: bool = False) -> str:
        if run_id is not None and run_id.strip():
            return run_id.strip()
        if not self.runs_root.is_dir():
            raise ValueError(f"No runs exist yet under {self.runs_root}")

        active_ids: list[tuple[float, str]] = []
        all_ids: list[tuple[float, str]] = []
        for child in sorted(self.runs_root.iterdir()):
            db_file = child / "grove.db"
            if not db_file.is_file():
                continue
            with SQLiteStore(db_file) as st:
                row = st.get_run(child.name)
                if row is None:
                    continue
                all_ids.append((row.updated_at, row.run_id))
                if row.status in RESUMABLE_RUN_STATUSES:
                    active_ids.append((row.updated_at, row.run_id))

        if len(active_ids) == 1:
            return active_ids[0][1]
        if len(active_ids) > 1:
            names = [rid for _, rid in active_ids]
            raise ValueError(f"Multiple active runs found ({names}); specify run_id explicitly")
        if allow_terminal and all_ids:
            all_ids.sort(reverse=True)
            return all_ids[0][1]
        if all_ids:
            all_ids.sort(reverse=True)
            return all_ids[0][1]
        raise ValueError(f"No valid Grove runs found under {self.runs_root}")

    def _read_stall_state(self, rdir: Path) -> dict[str, Any]:
        p = rdir / "stall.json"
        if not p.is_file():
            return {"retries": 0, "wake_at": None, "delay": 0.0}
        try:
            data = json.loads(p.read_text(encoding="utf-8"))
            return data if isinstance(data, dict) else {"retries": 0, "wake_at": None, "delay": 0.0}
        except (OSError, json.JSONDecodeError):
            return {"retries": 0, "wake_at": None, "delay": 0.0}

    def _write_stall_state(self, rdir: Path, *, retries: int, wake_at: float | None, delay: float = 0.0) -> None:
        write_json_atomic(
            rdir / "stall.json",
            {"retries": int(retries), "wake_at": wake_at, "delay": float(delay)},
        )

    def _force_stall_wakeup_for_test(self, run_id: str) -> None:
        """Fast-forward a stalled run's backoff timer for deterministic unit tests."""
        rdir = self.run_dir(run_id)
        cur = self._read_stall_state(rdir)
        self._write_stall_state(
            rdir,
            retries=int(cur.get("retries", 1)),
            wake_at=0.0,
            delay=float(cur.get("delay", 60.0)),
        )

    def _append_run_logs(self, rdir: Path, seq: int, lines: Sequence[str]) -> None:
        if not lines:
            return
        log_file = rdir / "run.log"
        now_iso = datetime.now(timezone.utc).isoformat()
        with log_file.open("a", encoding="utf-8") as handle:
            for entry in lines:
                handle.write(f"{now_iso} [seq={seq}] {entry}\n")

    def _sync_registry(self, run: RunRow, cfg: Mapping[str, Any]) -> None:
        inputs = cfg.get("inputs") or {}
        goal = str(inputs.get("goal") or inputs.get("objective") or "")
        # Rewrite the registry file only when something the Home page shows actually changed.
        payload = (run.run_id, str(run.status), run.method_name, goal, float(run.updated_at or 0.0))
        cache_key = project_registry_id(self.project_dir)
        if _REGISTRY_CACHE.get(cache_key) == payload:
            return
        update_project_registry(
            self.project_dir,
            latest_run_id=run.run_id,
            updated_at=run.updated_at,
            method_name=run.method_name,
            goal=goal,
        )
        _REGISTRY_CACHE[cache_key] = payload

    # ------------------------------------------------------------------
    # Three-Phase Advance: Reconcile -> Deliver -> Launch
    # ------------------------------------------------------------------

    def advance(self, run_id: str) -> RunRow:
        """Execute the 3-phase ``Reconcile -> Deliver -> Launch`` loop for ``run_id`` under the run lock.

        Every caller mutates run state through this lock (threads in one process plus any other
        process), so two entry points can never deliver the same event or launch the same script twice.
        """
        rdir = self.run_dir(run_id)
        if not (rdir / "grove.db").is_file():
            raise FileNotFoundError(f"Run {run_id!r} not found at {rdir / 'grove.db'}")
        with run_lock(rdir):
            return self._advance_locked(run_id)

    def _advance_locked(self, run_id: str) -> RunRow:
        """Advance body; callers must already hold the run lock."""
        rdir = self.run_dir(run_id)
        with self._open_store(run_id) as store:
            run = store.get_run(run_id)
            if run is None:
                raise ValueError(f"Run {run_id!r} missing from database")
            if run.status in TERMINAL_RUN_STATUSES:
                return run

            cfg = json.loads(run.config_json or "{}")
            pool_configs = (cfg.get("run") or {}).get("resources") or {}
            resource_pool = self._make_resource_pool(store, pool_configs)
            loaded = self._load_run_method(run)

            # Check stall backoff wakeup before Reconcile
            now = time.time()
            if run.status is RunStatus.STALLED:
                stall = self._read_stall_state(rdir)
                wake_at = stall.get("wake_at")
                if wake_at is not None and now >= float(wake_at):
                    delay = max(0.0, float(stall.get("delay") or 0.0))
                    self._write_stall_state(rdir, retries=int(stall.get("retries", 0)), wake_at=None, delay=0.0)
                    with store.transaction():
                        latest = store.get_run(run_id)
                        if latest is not None and latest.status is RunStatus.STALLED:
                            latest.status = RunStatus.RUNNING
                            latest.updated_at = now
                            store.update_run(latest)
                            store.enqueue_event(
                                run_id,
                                EventKind.RESUMED,
                                payload={"after": delay},
                                created_at=now,
                            )

            # Loop so any synchronous Layer-2 guard violation during Launch is delivered immediately
            for _ in range(4):
                self._phase1_reconcile(store, resource_pool, run_id)
                self._phase2_deliver(store, resource_pool, run_id, rdir, loaded, cfg)
                guard_failed = self._phase3_launch(store, resource_pool, run_id, rdir, loaded, cfg)
                if not guard_failed:
                    break

            # Post-advance stall detection & worktree pruning
            run = store.get_run(run_id)
            assert run is not None
            if run.status is RunStatus.RUNNING:
                undelivered = store.list_undelivered_events(run_id)
                active_tasks = store.list_tasks(run_id, statuses=(TaskStatus.READY, TaskStatus.RUNNING))
                if not undelivered and not active_tasks:
                    now_s = time.time()
                    stall = self._read_stall_state(rdir)
                    retries = int(stall.get("retries", 0))
                    if retries < len(STALL_BACKOFF_SCHEDULE):
                        delay = STALL_BACKOFF_SCHEDULE[retries]
                        self._write_stall_state(
                            rdir,
                            retries=retries + 1,
                            wake_at=now_s + delay,
                            delay=delay,
                        )
                        run.status = RunStatus.STALLED
                        run.updated_at = now_s
                        store.update_run(run)
                    else:
                        run.status = RunStatus.ATTENTION
                        run.attention_message = (
                            f"Run stalled with zero active tasks after {len(STALL_BACKOFF_SCHEDULE)} backoff retries"
                        )
                        run.updated_at = now_s
                        store.update_run(run)

            self._prune_worktrees_safely(store, run_id)
            final_run = store.get_run(run_id)
            assert final_run is not None
            self._sync_registry(final_run, cfg)
            if final_run.status in TERMINAL_RUN_STATUSES:
                # No subagent of this run can be alive any more: let the host hook take its fast path.
                self._release_guard_sentinel()
            else:
                # Heals a run that predates the marker, or one whose marker was deleted by hand.
                self._set_guard_sentinel(True, run_id)
            return final_run

    @staticmethod
    def _wake(run_dir: Path) -> None:
        """Wake every ``grove_wait`` blocked on this run in this process."""
        cond = _run_condition(run_dir)
        with cond:
            cond.notify_all()

    def _load_run_method(self, run: RunRow) -> LoadedMethod:
        """Load the run's method, falling back to ``method_name`` if a relocated venv moved ``method_dir``."""
        if run.method_dir and (Path(run.method_dir) / "method.yml").is_file():
            return load_method(self.project_dir, run.method_dir)
        return load_method(self.project_dir, run.method_name or run.method_dir)

    def _refresh_declared_pools(self, run_cfg: dict[str, Any], *, method_dir: str, method_name: str = "") -> bool:
        """On resume, resource-pool declarations follow the current ``grove.yml`` of the same method.

        Lets the user declare a pool the run asked for, then resume, without recreating the run.
        Returns ``True`` when ``run_cfg['resources']`` was replaced.
        """
        try:
            proj_cfg = load_project_config(self.project_dir)
            current_dir = resolve_method_dir(self.project_dir, proj_cfg.method_ref)
        except Exception:
            return False
        same_dir = bool(method_dir) and os.path.normcase(str(current_dir)) == os.path.normcase(
            str(Path(method_dir).resolve())
        )
        same_name = False
        if not same_dir and method_name:
            try:
                same_name = parse_method_manifest(current_dir)["name"] == method_name
            except Exception:
                same_name = False
        if not same_dir and not same_name:
            return False
        run_cfg["resources"] = dict(proj_cfg.resources or {})
        return True

    def _set_guard_sentinel(self, active: bool, run_id: str | None = None) -> None:
        """Create or remove ``<project>/.grove/guard.on``, the marker the host hook checks before doing any work."""
        marker = self.project_dir / ".grove" / GUARD_SENTINEL_NAME
        try:
            if active:
                marker.parent.mkdir(parents=True, exist_ok=True)
                if not marker.exists():
                    write_text_atomic(marker, f"{run_id or ''}\n")
            elif marker.is_file():
                marker.unlink()
        except OSError:
            pass

    def _release_guard_sentinel(self) -> None:
        """Remove the marker once no run of this project is unfinished.

        A finished run may still be advanced again while a newer run is active, so the terminal state
        of one run alone must not switch the guard off for its successor.
        """
        marker = self.project_dir / ".grove" / GUARD_SENTINEL_NAME
        if marker.is_file() and not self._list_resumable_runs():
            self._set_guard_sentinel(False)

    def _list_resumable_runs(self) -> list[RunRow]:
        """Return every non-terminal run of this project (newest first)."""
        active: list[tuple[float, RunRow]] = []
        if not self.runs_root.is_dir():
            return []
        for child in sorted(self.runs_root.iterdir()):
            db_file = child / "grove.db"
            if not db_file.is_file():
                continue
            try:
                with SQLiteStore(db_file) as st:
                    row = st.get_run(child.name)
            except sqlite3.Error:
                continue
            if row is not None and row.status in RESUMABLE_RUN_STATUSES:
                active.append((row.updated_at, row))
        active.sort(key=lambda item: item[0], reverse=True)
        return [row for _, row in active]

    def _phase1_reconcile(
        self,
        store: SQLiteStore,
        resource_pool: ResourcePoolProtocol,
        run_id: str,
    ) -> None:
        """Phase 1 (Reconcile): inspect active script jobs, release finished leases, enqueue idempotent events."""
        active_jobs = store.list_jobs(run_id, origin="script", active_only=True)
        now = time.time()
        for job in active_jobs:
            inspected = self.supervisor.inspect_job(job)
            if inspected != job:
                store.update_job(inspected)
            if inspected.status in ACTIVE_JOB_STATUSES:
                continue

            # Job terminated -> release resource leases immediately!
            resource_pool.release_for_holder(run_id=run_id, holder_id=inspected.job_id)
            store.release_leases_for_holder(run_id, inspected.job_id, released_at=inspected.finished_at or now)

            finished_ts = inspected.finished_at or now
            dur = max(0.0, finished_ts - inspected.started_at)
            try:
                out_obj = json.loads(inspected.output_json or "{}")
                if not isinstance(out_obj, dict):
                    out_obj = {}
            except json.JSONDecodeError:
                out_obj = {}

            # NOTE: Do NOT flip TaskRow.status here! Phase 2 Deliver flips TaskRow.status inside BEGIN IMMEDIATE.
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
            else:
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
                        "message": (
                            f"Script job {inspected.job_id} terminated with reason={reason} "
                            f"(exit_code={inspected.exit_code})"
                        ),
                        "matched_line": inspected.matched_line,
                        "output_json": out_obj,
                        "exit_code": inspected.exit_code,
                        "duration": dur,
                        "log_path": inspected.log_path or None,
                        "finished_at": finished_ts,
                    },
                )

    def _build_sdk_event(
        self,
        store: SQLiteStore,
        run_id: str,
        rdir: Path,
        kind: EventKind,
        task_id: str | None,
        payload: Mapping[str, Any],
    ) -> Event:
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

        commit_info: CommitInfo | None = None
        raw_commit = payload.get("commit")
        if isinstance(raw_commit, Mapping) and raw_commit.get("base_commit") and raw_commit.get("head_commit"):
            commit_info = CommitInfo(
                base_commit=str(raw_commit["base_commit"]),
                head_commit=str(raw_commit["head_commit"]),
                patch_path=Path(raw_commit["patch_path"]) if raw_commit.get("patch_path") else None,
                changed_files=tuple(raw_commit.get("changed_files") or ()),
                diff_stat=str(raw_commit.get("diff_stat") or ""),
            )
        else:
            commit_info = _task_row_to_commit_info(t_row)

        log_p = Path(payload["log_path"]) if payload.get("log_path") else (Path(t_row.log_path) if t_row.log_path else None)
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

    def _compute_and_apply_metrics(self, store: SQLiteStore, run: RunRow, now: float) -> FourDimMetrics:
        metrics = self.budget.compute_metrics(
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

    def _phase2_deliver(
        self,
        store: SQLiteStore,
        resource_pool: ResourcePoolProtocol,
        run_id: str,
        rdir: Path,
        loaded: LoadedMethod,
        cfg: Mapping[str, Any],
    ) -> None:
        """Phase 2 (Deliver): process each undelivered event in seq order inside ONE ``BEGIN IMMEDIATE`` transaction."""
        work_dir = rdir / "work"
        work_dir.mkdir(parents=True, exist_ok=True)
        inputs = cfg.get("inputs") or {}
        base_env = cfg.get("env") or {}
        budget_cfg = (cfg.get("run") or {}).get("budget") or {}

        undelivered = store.list_undelivered_events(run_id)
        for ev_row in undelivered:
            run_check = store.get_run(run_id)
            if run_check is None or run_check.status is not RunStatus.RUNNING:
                break

            now = time.time()
            export_on_commit = False
            pending_views: tuple[list[dict[str, Any]], list[PanelValidationIssue]] | None = None
            pending_logs: list[str] = []
            reset_stall = False

            try:
                with store.transaction():
                    run = store.get_run(run_id)
                    assert run is not None
                    if run.status is not RunStatus.RUNNING:
                        break

                    # Our undelivered snapshot was read outside this transaction: if another caller
                    # delivered this event meanwhile, skip it instead of handing it to the method twice.
                    fresh_row = store.get_event(run_id, ev_row.seq)
                    if fresh_row is None or fresh_row.delivered or ev_row.seq <= int(run.event_cursor):
                        continue

                    payload: dict[str, Any] = json.loads(ev_row.payload_json or "{}")

                    # 1. Flip event's TaskRow to terminal state FIRST inside BEGIN IMMEDIATE!
                    if ev_row.task_id and ev_row.kind in (EventKind.TASK_DONE, EventKind.TASK_FAILED):
                        t_row = store.get_task(run_id, ev_row.task_id)
                        if t_row is not None:
                            fin_ts = float(payload.get("finished_at") or now)
                            out_str = json.dumps(payload.get("output_json") or {}, ensure_ascii=False)
                            if ev_row.kind is EventKind.TASK_DONE:
                                store.update_task(
                                    replace(
                                        t_row,
                                        status=TaskStatus.DONE,
                                        summary=str(payload.get("summary") or t_row.summary or ""),
                                        output_json=out_str,
                                        exit_code=int(payload.get("exit_code", 0)),
                                        log_path=str(payload["log_path"]) if payload.get("log_path") else t_row.log_path,
                                        finished_at=fin_ts,
                                    )
                                )
                                reset_stall = True
                            else:
                                raw_ec = payload.get("exit_code")
                                store.update_task(
                                    replace(
                                        t_row,
                                        status=TaskStatus.FAILED,
                                        output_json=out_str,
                                        error_reason=FailReason(str(payload.get("reason") or FailReason.EXIT)),
                                        error_message=str(payload.get("message") or ""),
                                        matched_line=payload.get("matched_line"),
                                        exit_code=int(raw_ec) if raw_ec is not None else None,
                                        log_path=str(payload["log_path"]) if payload.get("log_path") else t_row.log_path,
                                        finished_at=fin_ts,
                                    )
                                )

                    # 2. Update 4D metrics & check base guardrails before on_event
                    metrics = self._compute_and_apply_metrics(store, run, now)
                    state_dict: dict[str, Any] = json.loads(run.state_json or "{}")
                    ctx = _DeliveryContext(
                        state=state_dict,
                        inputs=inputs,
                        env=base_env,
                        paths=RunPaths(
                            run_dir=rdir,
                            work_dir=work_dir,
                            method_dir=loaded.method_dir,
                            project_dir=self.project_dir,
                        ),
                        tasks=_StoreTaskQuery(store, run_id, rdir),
                        commits=_StoreCommitQuery(store, run_id),
                        rng=random.Random(f"{run.seed}:{ev_row.seq}"),
                        panel_validator=self.panel_validator,
                    )

                    pre_exceeded = self.budget.exceeded_reason(
                        metrics=metrics,
                        total_tasks=store.count_tasks(run_id),
                        budget_config=budget_cfg,
                    )
                    if pre_exceeded is not None:
                        selected_tid: str | None = None
                        summary_override = f"Budget {pre_exceeded} exceeded"
                        if ev_row.kind in (EventKind.TASK_DONE, EventKind.TASK_FAILED):
                            sdk_event = self._build_sdk_event(
                                store, run_id, rdir, ev_row.kind, ev_row.task_id, payload
                            )
                            try:
                                raw_actions = loaded.instance.on_event(ctx, sdk_event)
                                if isinstance(raw_actions, Sequence) and not isinstance(raw_actions, (str, bytes)):
                                    for act in raw_actions:
                                        if isinstance(act, Finish):
                                            selected_tid = act.task_id
                                            if act.summary:
                                                summary_override = f"{act.summary} (budget {pre_exceeded} exceeded)"
                                            break
                            except BaseException as exc:
                                raise _MethodExecutionFailure(exc) from exc
                        actions: list[Action] = [
                            Finish(
                                reason=f"budget_exceeded:{pre_exceeded}",
                                summary=summary_override,
                                task_id=selected_tid,
                            )
                        ]
                    else:
                        sdk_event = self._build_sdk_event(store, run_id, rdir, ev_row.kind, ev_row.task_id, payload)
                        try:
                            raw_actions = loaded.instance.on_event(ctx, sdk_event)
                            if raw_actions is None:
                                actions = []
                            elif isinstance(raw_actions, Sequence) and not isinstance(raw_actions, (str, bytes)):
                                actions = list(raw_actions)
                            else:
                                raise TypeError(
                                    f"Method.on_event must return a sequence of Task | Finish | Attention, got {type(raw_actions).__name__}"
                                )
                            for act in actions:
                                if not isinstance(act, (Task, Finish, Attention)):
                                    raise TypeError(
                                        f"Invalid action returned by Method.on_event: {type(act).__name__}"
                                    )
                        except BaseException as exc:
                            raise _MethodExecutionFailure(exc) from exc

                    # A script task asking for a pool the project never declared is a configuration
                    # error, not contention: surface it once and pause the run instead of letting every
                    # later launch attempt raise.
                    declared_pools = set((cfg.get("run") or {}).get("resources") or {})
                    for act in actions:
                        if isinstance(act, Task):
                            for pool_name in act.to_dict().get("resources") or {}:
                                if str(pool_name) not in declared_pools:
                                    raise _MethodExecutionFailure(
                                        ValueError(
                                            f"Script task {act.name!r} requests undeclared resource pool {pool_name!r}; "
                                            f"declare it under run.resources in grove.yml and resume the run"
                                        )
                                    )
                    signals = [act for act in actions if isinstance(act, (Finish, Attention))]
                    if len(signals) > 1 or (signals and len(actions) != 1):
                        raise _MethodExecutionFailure(
                            TypeError("Finish and Attention must each be returned alone, without Task items")
                        )

                    # 3. Persist newly scheduled TaskRows
                    finish_action: Finish | None = None
                    attention_action: Attention | None = None
                    jobs_to_terminate: list[JobRow] = []
                    for act in actions:
                        if isinstance(act, Task):
                            reset_stall = True
                            tid = store.next_task_id(run_id)
                            (rdir / "tasks" / tid).mkdir(parents=True, exist_ok=True)
                            parent_tid: str | None = None
                            ref_tids: list[str] = []
                            workdir_str: str | None = None
                            if act.workdir is not None:
                                wd_spec = WorkdirSpec.from_mapping(act.workdir)
                                workdir_str = json.dumps(wd_spec.to_dict(), ensure_ascii=False)
                                parent_tid = wd_spec.source_task_id or (wd_spec.parents[0] if wd_spec.parents else None)
                                ref_tids = list(wd_spec.parents)

                            t_dict = act.to_dict()
                            store.insert_task(
                                TaskRow(
                                    task_id=tid,
                                    run_id=run_id,
                                    name=act.name,
                                    kind=act.kind,
                                    status=TaskStatus.READY,
                                    role=act.role,
                                    tag=act.tag,
                                    brief=act.brief,
                                    deliverables_json=json.dumps(t_dict["deliverables"], ensure_ascii=False),
                                    argv_json=json.dumps(t_dict["argv"], ensure_ascii=False)
                                    if t_dict["argv"] is not None
                                    else None,
                                    cwd_spec=act.cwd,
                                    workdir_json=workdir_str,
                                    resources_json=json.dumps(t_dict["resources"] or {}, ensure_ascii=False),
                                    watch_json=json.dumps(t_dict["watch"], ensure_ascii=False)
                                    if t_dict["watch"] is not None
                                    else None,
                                    env_json=json.dumps(t_dict["env"] or {}, ensure_ascii=False),
                                    meta_json=json.dumps(t_dict["meta"], ensure_ascii=False),
                                    timeout_seconds=act.timeout_seconds,
                                    parent_task_id=parent_tid,
                                    ref_task_ids_json=json.dumps(ref_tids, ensure_ascii=False),
                                    created_event_seq=ev_row.seq,
                                    created_at=now,
                                )
                            )
                        elif isinstance(act, Finish):
                            finish_action = act
                        elif isinstance(act, Attention):
                            attention_action = act

                    # Re-check task budget guardrail right after minting new tasks
                    if finish_action is None and attention_action is None and budget_cfg:
                        post_exceeded = self.budget.exceeded_reason(
                            metrics=metrics,
                            total_tasks=store.count_tasks(run_id),
                            budget_config=budget_cfg,
                        )
                        if post_exceeded is not None:
                            finish_action = Finish(
                                reason=f"budget_exceeded:{post_exceeded}",
                                summary=f"Base budget {post_exceeded!r} limit reached",
                            )

                    # 4. Handle Finish or Attention terminal/pause transitions
                    if finish_action is not None:
                        try:
                            loaded.instance.on_finish(ctx, finish_action.reason)
                        except BaseException as fin_exc:
                            ctx.log(f"[on_finish_error] {type(fin_exc).__name__}: {fin_exc}")

                        for active_job in store.list_jobs(run_id, active_only=True):
                            jobs_to_terminate.append(active_job)
                            store.update_job(
                                replace(
                                    active_job,
                                    status=JobStatus.KILLED,
                                    term_reason=FailReason.KILLED,
                                    finished_at=now,
                                )
                            )
                            resource_pool.release_for_holder(run_id=run_id, holder_id=active_job.job_id)
                            store.release_leases_for_holder(run_id, active_job.job_id, released_at=now)

                        for disp in store.list_dispatches(run_id):
                            if disp.status is DispatchStatus.RUNNING:
                                store.update_dispatch(
                                    replace(
                                        disp,
                                        status=DispatchStatus.CANCELLED,
                                        finished_at=now,
                                        duration_seconds=max(0.0, now - disp.started_at),
                                    )
                                )

                        for leftover in store.list_tasks(run_id, statuses=(TaskStatus.READY, TaskStatus.RUNNING)):
                            store.update_task(
                                replace(leftover, status=TaskStatus.CANCELLED, finished_at=now)
                            )
                        self._compute_and_apply_metrics(store, run, now)
                        run.status = RunStatus.FINISHED
                        run.finish_reason = finish_action.reason
                        run.finish_summary = finish_action.summary
                        run.finish_task_id = finish_action.task_id
                        run.finished_at = now
                        run.waiter_lease_until = None
                        export_on_commit = True
                    elif attention_action is not None:
                        run.status = RunStatus.ATTENTION
                        run.attention_message = attention_action.message
                        run.waiter_lease_until = None

                    if ctx._latest_headline is not None:
                        run.headline = ctx._latest_headline
                    if ctx._notified_headline is not None:
                        run.pending_headline = ctx._notified_headline

                    # Single-copy state_json overwrite + sparse checkpoint every 200 events
                    serialized_state = json.dumps(ctx.state, ensure_ascii=False)
                    run.state_json = serialized_state
                    run.event_cursor = max(run.event_cursor, ev_row.seq)
                    run.updated_at = now
                    store.update_run(run)
                    if not store.mark_event_delivered(
                        run_id,
                        ev_row.seq,
                        state_json=serialized_state,
                        delivered_at=now,
                    ):
                        raise RuntimeError(f"Event #{ev_row.seq} of run {run_id!r} was delivered concurrently")

                    pending_views = ctx._published_payload
                    pending_logs = list(ctx._logs)

            except _MethodExecutionFailure as failure:
                # Transaction rolled back cleanly; keep event undelivered and move run to ATTENTION
                err_msg = (
                    f"Method.on_event raised {type(failure.cause).__name__} on event #{ev_row.seq} "
                    f"({ev_row.kind}): {failure.cause}"
                )
                with store.transaction():
                    cur_run = store.get_run(run_id)
                    if cur_run is not None:
                        cur_run.status = RunStatus.ATTENTION
                        cur_run.attention_message = err_msg
                        cur_run.waiter_lease_until = None
                        cur_run.updated_at = time.time()
                        store.update_run(cur_run)
                self._append_run_logs(rdir, ev_row.seq, [f"[on_event_rollback] {err_msg}"])
                break

            # Flush views.json, logs, stall reset, and archive export outside SQLite write lock
            for job_row in jobs_to_terminate:
                self.supervisor.terminate_job(job_row)
            if reset_stall:
                self._write_stall_state(rdir, retries=0, wake_at=None, delay=0.0)
            if pending_views is not None:
                valid_panels, issues = pending_views
                write_json_atomic(
                    rdir / "views.json",
                    {
                        "run_id": run_id,
                        "updated_at": now,
                        "panels": valid_panels,
                        "issues": [iss.to_dict() for iss in issues],
                    },
                )
            if pending_logs:
                self._append_run_logs(rdir, ev_row.seq, pending_logs)
            if export_on_commit:
                self._drop_hook_bindings(run_id=run_id)
                self.exporter.export_run_archive(rdir)
                break

    def _phase3_launch(
        self,
        store: SQLiteStore,
        resource_pool: ResourcePoolProtocol,
        run_id: str,
        rdir: Path,
        loaded: LoadedMethod,
        cfg: Mapping[str, Any],
    ) -> bool:
        """Phase 3 (Launch): verify Layer-2 guard, lease resources atomically, and spawn detached script jobs.

        Returns True if any task failed Layer-2 guard verification (so Deliver runs immediately).
        """
        run = store.get_run(run_id)
        if run is None or run.status is not RunStatus.RUNNING:
            return False

        ready_scripts = store.list_tasks(run_id, kind=TaskKind.SCRIPT, statuses=(TaskStatus.READY,))
        if not ready_scripts:
            return False

        run_cfg = cfg.get("run") or {}
        ws_cfg = run_cfg.get("workspace") or {}
        mounts = tuple(ws_cfg.get("mounts") or ())
        protected_paths = tuple(ws_cfg.get("protected_paths") or ())
        editable_redir = bool(ws_cfg.get("python_editable_redirect", False))
        ws_env_templates = ws_cfg.get("env") or {}
        inputs = cfg.get("inputs") or {}
        work_dir = rdir / "work"
        jobs_dir = rdir / "jobs"
        jobs_dir.mkdir(parents=True, exist_ok=True)

        guard_violation_occurred = False

        for task in ready_scripts:
            now = time.time()
            task_dir = rdir / "tasks" / task.task_id
            task_dir.mkdir(parents=True, exist_ok=True)

            exec_cwd: Path = self.project_dir
            guarded_worktree: tuple[Path, str] | None = None
            wt_path_str = task.worktree_path
            base_commit = task.base_commit
            parent_tid = task.parent_task_id
            ref_tids_json = task.ref_task_ids_json

            if task.workdir_json:
                spec = WorkdirSpec.from_mapping(json.loads(task.workdir_json))
                if not wt_path_str or not Path(wt_path_str).exists():
                    base_commit = resolve_task_base_commit(
                        store=store,
                        project_dir=self.project_dir,
                        run=run,
                        spec=spec,
                    )
                    wt_path = self.workspace.prepare_worktree(
                        project_dir=self.project_dir,
                        run_id=run_id,
                        task_id=task.task_id,
                        spec=spec,
                        root_commit=run.root_commit or base_commit,
                        mounts=mounts,
                        python_editable_redirect=editable_redir,
                    )
                    wt_path_str = str(wt_path)
                    if parent_tid is None:
                        parent_tid = spec.source_task_id or (spec.parents[0] if spec.parents else None)
                    ref_tids_json = json.dumps(list(spec.parents))
                exec_cwd = Path(wt_path_str)
                if base_commit or run.root_commit:
                    guarded_worktree = (exec_cwd, base_commit or run.root_commit or "HEAD")
            elif task.cwd_spec:
                if task.cwd_spec.startswith("task:"):
                    ref_tid = task.cwd_spec[len("task:") :].strip()
                    ref_task = store.get_task(run_id, ref_tid)
                    if ref_task is not None and ref_task.worktree_path and Path(ref_task.worktree_path).exists():
                        exec_cwd = Path(ref_task.worktree_path)
                        ref_base = ref_task.base_commit or run.root_commit
                        if ref_base:
                            guarded_worktree = (exec_cwd, ref_base)
                    elif ref_task is not None and ref_task.head_commit:
                        rematerialized = self.workspace.prepare_worktree(
                            project_dir=self.project_dir,
                            run_id=run_id,
                            task_id=ref_tid,
                            spec=WorkdirSpec(from_ref=f"task:{ref_tid}"),
                            root_commit=run.root_commit or ref_task.head_commit,
                            mounts=mounts,
                            python_editable_redirect=editable_redir,
                        )
                        store.update_task(replace(ref_task, worktree_path=str(rematerialized)))
                        exec_cwd = rematerialized
                        ref_base = ref_task.base_commit or run.root_commit
                        if ref_base:
                            guarded_worktree = (exec_cwd, ref_base)
                    else:
                        exec_cwd = rdir / "tasks" / ref_tid
                        exec_cwd.mkdir(parents=True, exist_ok=True)
                else:
                    raw_cwd = Path(task.cwd_spec)
                    exec_cwd = raw_cwd.resolve() if raw_cwd.is_absolute() else (self.project_dir / raw_cwd).resolve()

            # Layer-2 Physical Anti-Cheating Verification BEFORE script execution!
            if protected_paths and guarded_worktree is not None:
                wt_p, base_sha = guarded_worktree
                intact, tampered = self.guard.verify_and_restore_protected_paths(
                    worktree_path=wt_p,
                    base_commit=base_sha,
                    protected_paths=protected_paths,
                )
                if not intact:
                    store.enqueue_event(
                        run_id,
                        EventKind.TASK_FAILED,
                        task_id=task.task_id,
                        created_at=now,
                        idempotency_key=f"task_term:{task.task_id}",
                        payload={
                            "reason": str(FailReason.GUARD_VIOLATION),
                            "message": (
                                f"Protected paths tampered prior to script execution "
                                f"(restored from {base_sha}): {list(tampered)}"
                            ),
                            "detail": {"tampered_paths": list(tampered)},
                            "duration": 0.0,
                            "finished_at": now,
                        },
                    )
                    guard_violation_occurred = True
                    continue

            job_id = store.next_job_id(run_id, task.task_id)
            requests: dict[str, int] = json.loads(task.resources_json or "{}")
            resource_env: dict[str, str] = {}

            output_json_path = task_dir / "output.json"
            log_path = jobs_dir / f"{job_id}.log"
            hb_path = jobs_dir / f"{job_id}.hb"
            exit_path = jobs_dir / f"{job_id}.exit.json"

            # Assemble full task environment (Spec v3.2 §3.3)
            method_env = loaded.resolve_env(
                inputs=inputs,
                project_dir=self.project_dir,
                run_dir=rdir,
                work_dir=work_dir,
                task_workdir=exec_cwd,
            )
            ws_rendered_env = render_env_templates(
                ws_env_templates,
                inputs=inputs,
                project_dir=self.project_dir,
                method_dir=loaded.method_dir,
                run_dir=rdir,
                work_dir=work_dir,
                task_workdir=exec_cwd,
            )
            task_custom_env: dict[str, str] = json.loads(task.env_json or "{}")

            raw_argv: list[str] = json.loads(task.argv_json or "[]")
            out_str = str(output_json_path)
            resolved_argv = [
                arg.replace("$GROVE_OUTPUT_JSON", out_str)
                .replace("$OUTPUT_JSON", out_str)
                .replace("$GROVE_PYTHON", sys.executable)
                for arg in raw_argv
            ]
            watch_spec = (
                WatchSpec.from_mapping(json.loads(task.watch_json)) if task.watch_json else None
            )

            # Reserve the job BEFORE spawning (grove-v3.md §5.2): one transaction re-reads the task (a
            # concurrent launcher may have taken it), leases all tokens atomically in pool-name order,
            # writes the pid-less `starting` job row and flips the task RUNNING. If the process dies
            # between this commit and the spawn, reconcile waits out the startup grace and records `lost`
            # instead of leaving an untracked process behind.
            now_launch = time.time()
            with store.transaction():
                fresh_task = store.get_task(run_id, task.task_id)
                if fresh_task is None or fresh_task.status is not TaskStatus.READY:
                    continue
                if requests:
                    acquired = resource_pool.try_acquire(
                        run_id=run_id,
                        holder_kind="job",
                        holder_id=job_id,
                        requests=requests,
                    )
                    if acquired is None:
                        # Insufficient free tokens right now -> keep task queued in READY without deadlock!
                        continue
                    _, resource_env = acquired
                store.insert_job(
                    JobRow(
                        job_id=job_id,
                        run_id=run_id,
                        task_id=task.task_id,
                        status=JobStatus.STARTING,
                        argv_json=json.dumps(resolved_argv, ensure_ascii=False),
                        cwd=str(exec_cwd),
                        origin="script",
                        resources_json=task.resources_json,
                        log_path=str(log_path),
                        hb_path=str(hb_path),
                        exit_path=str(exit_path),
                        output_json_path=str(output_json_path),
                        started_at=now_launch,
                    )
                )
                store.update_task(
                    replace(
                        fresh_task,
                        status=TaskStatus.RUNNING,
                        worktree_path=wt_path_str,
                        base_commit=base_commit,
                        parent_task_id=parent_tid,
                        ref_task_ids_json=ref_tids_json,
                        log_path=str(log_path),
                        started_at=fresh_task.started_at if fresh_task.started_at is not None else now_launch,
                    )
                )

            full_env: dict[str, str] = {
                **os.environ,
                **method_env,
                **ws_rendered_env,
                **resource_env,
                **task_custom_env,
                "GROVE_RUN_ID": run_id,
                "GROVE_TASK_ID": task.task_id,
                "GROVE_DISPATCH": str(max(1, task.dispatch_count)),
                "GROVE_TASK_DIR": str(task_dir),
                "GROVE_RUN_DIR": str(rdir),
                "GROVE_WORK_DIR": str(work_dir),
                "GROVE_METHOD_DIR": str(loaded.method_dir),
                "GROVE_PROJECT_DIR": str(self.project_dir),
                "GROVE_PYTHON": sys.executable,
                "GROVE_OUTPUT_JSON": str(output_json_path),
                "OUTPUT_JSON": str(output_json_path),
            }
            if guarded_worktree is not None:
                full_env["GROVE_WORK_TREE"] = str(exec_cwd)
                if editable_redir:
                    try:
                        from grove.runtime.workspace import build_worktree_pythonpath

                        full_env["PYTHONPATH"] = build_worktree_pythonpath(
                            exec_cwd,
                            existing_pythonpath=full_env.get("PYTHONPATH", ""),
                            python_editable_redirect=True,
                        )
                    except ImportError:
                        shim_dir = str(exec_cwd / ".grove_pyshim")
                        prev_pp = full_env.get("PYTHONPATH", "")
                        full_env["PYTHONPATH"] = (
                            f"{shim_dir}{os.pathsep}{exec_cwd}{os.pathsep}{prev_pp}"
                            if prev_pp
                            else f"{shim_dir}{os.pathsep}{exec_cwd}"
                        )

            try:
                spawned = self.supervisor.spawn_job(
                    job_id=job_id,
                    run_id=run_id,
                    task_id=task.task_id,
                    argv=resolved_argv,
                    cwd=exec_cwd,
                    env=full_env,
                    log_path=log_path,
                    hb_path=hb_path,
                    exit_path=exit_path,
                    output_json_path=output_json_path,
                    watch=watch_spec,
                    timeout_seconds=task.timeout_seconds,
                )
            except BaseException:
                # Nothing was spawned: give the reservation back so a later advance can retry cleanly.
                with store.transaction():
                    store.delete_job(job_id)
                    cur_task = store.get_task(run_id, task.task_id)
                    if (
                        cur_task is not None
                        and cur_task.status is TaskStatus.RUNNING
                        and cur_task.log_path == str(log_path)
                    ):
                        store.update_task(
                            replace(
                                cur_task,
                                status=TaskStatus.READY,
                                log_path=fresh_task.log_path,
                                started_at=fresh_task.started_at,
                            )
                        )
                    if requests:
                        resource_pool.release_for_holder(run_id=run_id, holder_id=job_id)
                        store.release_leases_for_holder(run_id, job_id, released_at=time.time())
                raise

            # The authoritative row (pid, heartbeat, resolved watch) replaces the reservation.
            with store.transaction():
                store.replace_job(replace(spawned, origin="script", resources_json=task.resources_json))

        return guard_violation_occurred

    def _prune_worktrees_safely(self, store: SQLiteStore, run_id: str) -> None:
        wt_root = self.project_dir / ".grove" / "wt" / run_id
        if not wt_root.is_dir():
            return
        active_tasks = store.list_tasks(run_id, statuses=(TaskStatus.READY, TaskStatus.RUNNING))
        referenced: set[str] = set()
        for t in active_tasks:
            referenced.add(t.task_id)
            if t.parent_task_id:
                referenced.add(t.parent_task_id)
            for ref_id in json.loads(t.ref_task_ids_json or "[]"):
                referenced.add(str(ref_id))
            if t.cwd_spec and t.cwd_spec.startswith("task:"):
                referenced.add(t.cwd_spec[len("task:") :].strip())
            if t.workdir_json:
                spec = WorkdirSpec.from_mapping(json.loads(t.workdir_json))
                if spec.source_task_id:
                    referenced.add(spec.source_task_id)
                referenced.update(spec.parents)
        self.workspace.prune_unreferenced(
            project_dir=self.project_dir,
            run_id=run_id,
            referenced_task_ids=frozenset(referenced),
        )

    # ------------------------------------------------------------------
    # High-level operations backing MCP & CLI
    # ------------------------------------------------------------------

    def _require_idle_project(self) -> None:
        """Call under project_lock before replacing roles or creating a run."""
        active = self._list_resumable_runs()
        if active:
            raise ActiveRunExistsError(active[0].run_id, str(active[0].status))
        if not self.runs_root.is_dir():
            return
        now = time.time()
        for child in sorted(self.runs_root.iterdir(), reverse=True):
            db_file = child / "grove.db"
            if not db_file.is_file():
                continue
            try:
                with SQLiteStore(db_file) as st:
                    row = st.get_run(child.name)
                    if row is None or row.status not in TERMINAL_RUN_STATUSES:
                        continue
                    live_jobs = st.list_jobs(row.run_id, active_only=True)
                    if not live_jobs:
                        continue
                    cfg = json.loads(row.config_json or "{}")
                    res_pool = self._make_resource_pool(st, (cfg.get("run") or {}).get("resources") or {})
                    still_alive = False
                    reconciled_any = False
                    for job_row in live_jobs:
                        inspected = self.supervisor.inspect_job(job_row)
                        if inspected != job_row:
                            st.update_job(inspected)
                        if inspected.status in ACTIVE_JOB_STATUSES:
                            still_alive = True
                        else:
                            reconciled_any = True
                            res_pool.release_for_holder(run_id=row.run_id, holder_id=inspected.job_id)
                            st.release_leases_for_holder(
                                row.run_id,
                                inspected.job_id,
                                released_at=inspected.finished_at or now,
                            )
                            t_row = st.get_task(row.run_id, inspected.task_id)
                            if t_row is not None and t_row.status is TaskStatus.RUNNING:
                                st.update_task(
                                    replace(
                                        t_row,
                                        status=TaskStatus.CANCELLED,
                                        finished_at=inspected.finished_at or now,
                                    )
                                )
                    if reconciled_any and not still_alive:
                        self._prune_worktrees_safely(st, row.run_id)
                    if still_alive:
                        raise ActiveRunExistsError(row.run_id, "stopping")
            except sqlite3.Error:
                continue

    def list_methods(self) -> dict[str, Any]:
        """Read-only catalog of all visible built-in and project-local methods."""
        from grove.runtime.loader import _builtin_methods_root

        proj_methods_root = (self.project_dir / "methods").resolve()
        builtin_root = _builtin_methods_root().resolve()
        items: list[dict[str, Any]] = []
        for mdir in discover_available_methods(self.project_dir):
            resolved_mdir = mdir.resolve()
            source = (
                "builtin"
                if resolved_mdir.is_relative_to(builtin_root)
                else ("project" if resolved_mdir.is_relative_to(proj_methods_root) else "builtin")
            )
            try:
                manifest = parse_method_manifest(mdir)
            except Exception as exc:
                items.append(
                    {
                        "name": mdir.name,
                        "source": source,
                        "description": f"[invalid manifest: {exc}]",
                        "when_to_use": [],
                        "constraints": [],
                        "recommended_max_parallel": "",
                        "notes_policy": "reject",
                        "required_inputs": [],
                        "agents_count": 0,
                    }
                )
                continue
            req_inputs = [
                k
                for k, spec in manifest["inputs_schema"].items()
                if "ask" in spec and "default" not in spec
            ]
            items.append(
                {
                    "name": manifest["name"],
                    "source": source,
                    "description": manifest["description"],
                    "when_to_use": list(manifest.get("when_to_use") or ()),
                    "constraints": list(manifest.get("constraints") or ()),
                    "recommended_max_parallel": manifest.get("recommended_max_parallel") or "",
                    "notes_policy": str(manifest["notes"]),
                    "required_inputs": req_inputs,
                    "agents_count": len(manifest["agent_files"]),
                }
            )
        active = self._list_resumable_runs()
        active_info = (
            {
                "run_id": active[0].run_id,
                "method": active[0].method_name,
                "status": str(active[0].status),
            }
            if active
            else None
        )
        return {"methods": items, "active_run": active_info}

    def prepare(self, method: str | None = None) -> dict[str, Any]:
        """List available methods when ``method`` is omitted, or compile native roles and describe ``method``."""
        if method is None or not str(method).strip():
            return self.list_methods()

        with project_lock(self.project_dir):
            self._require_idle_project()
            manifest = parse_method_manifest(resolve_method_dir(self.project_dir, method))
            existing: dict[str, Any] | None = None
            existing_error: str | None = None
            if (self.project_dir / "grove.yml").is_file():
                try:
                    existing = load_project_config(self.project_dir).to_dict()
                    existing.pop("project_dir", None)
                except Exception as exc:
                    existing_error = str(exc)
            refresh = self._refresh_agents(manifest["name"], manifest["agent_files"])

            concurrency_hint = ""
            cur_max_parallel = int(((existing or {}).get("run") or {}).get("max_parallel", 1))
            existing_inputs = ((existing or {}).get("inputs") or {}) if isinstance(existing, Mapping) else {}
            for param_name, spec in manifest["inputs_schema"].items():
                raw_cfg_val = existing_inputs.get(param_name) if isinstance(existing_inputs, Mapping) else None
                eff_val = raw_cfg_val if isinstance(raw_cfg_val, int) and not isinstance(raw_cfg_val, bool) else spec.get("default")
                if (
                    any(tok in param_name for tok in ("concurrent", "concurrency", "parallel", "batch"))
                    and isinstance(eff_val, int)
                    and not isinstance(eff_val, bool)
                    and eff_val > cur_max_parallel
                ):
                    concurrency_hint = (
                        f"Input {param_name!r} is {eff_val} while run.max_parallel is "
                        f"{cur_max_parallel}; consider setting run.max_parallel: {eff_val} in grove.yml "
                        f"to dispatch worker agents concurrently."
                    )
                    break

            payload: dict[str, Any] = {
                "method": manifest["name"],
                "description": manifest["description"],
                "when_to_use": list(manifest.get("when_to_use") or ()),
                "constraints": list(manifest.get("constraints") or ()),
                "recommended_max_parallel": manifest.get("recommended_max_parallel") or "",
                "notes_policy": str(manifest["notes"]),
                "inputs_schema": {k: dict(v) for k, v in manifest["inputs_schema"].items()},
                "existing_config": existing,
                "agents": list(refresh.agents),
                "agents_refreshed": refresh.changed,
                "confirmation_required": True,
            }
            if existing_error is not None:
                payload["existing_config_error"] = existing_error
            if concurrency_hint:
                payload["concurrency_hint"] = concurrency_hint
            return payload

    def start_or_resume(self, run_id: str | None = None) -> dict[str, Any]:
        """``grove_start``: start a new run from ``grove.yml`` or resume an existing non-terminal ``run_id``.

        A project holds at most one non-terminal run. Starting while one exists raises
        ``ActiveRunExistsError``; the check and the creation share the project lock, so two sessions
        racing to start cannot both succeed.
        """
        if run_id is not None and run_id.strip():
            target = run_id.strip()
            with run_lock(self.run_dir(target)):
                return self._resume_existing_run(target)
        return self._start_new_run()

    def _start_new_run(self) -> dict[str, Any]:
        proj_cfg: ProjectConfig = load_project_config(self.project_dir)
        loaded: LoadedMethod = load_method(self.project_dir, proj_cfg.method_ref)
        resolved_inputs = loaded.validate_inputs(proj_cfg.raw_inputs)
        with project_lock(self.project_dir):
            return self._create_run_locked(proj_cfg, loaded, resolved_inputs)

    def _create_run_locked(
        self,
        proj_cfg: ProjectConfig,
        loaded: LoadedMethod,
        resolved_inputs: Mapping[str, Any],
    ) -> dict[str, Any]:
        """Create the first run of a project; callers hold the project lock."""
        self._require_idle_project()

        # No run of this project is unfinished, so no subagent binding can still be valid. Then make
        # the project carry exactly this method's roles (files of earlier methods are removed).
        self._drop_hook_bindings()
        refresh = self._refresh_agents(loaded.name, loaded.agent_files)

        is_git = _is_git_repo(self.project_dir)
        if is_git:
            self.workspace.ensure_git_exclude(self.project_dir, DEFAULT_GIT_EXCLUDES)

        new_run_id = self._mint_run_id()
        rdir = self.run_dir(new_run_id)
        work_dir = rdir / "work"
        (rdir / "tasks").mkdir(parents=True, exist_ok=True)
        (rdir / "jobs").mkdir(parents=True, exist_ok=True)
        work_dir.mkdir(parents=True, exist_ok=True)

        root_commit = self.workspace.capture_root_snapshot(self.project_dir, new_run_id) if is_git else None
        seed = proj_cfg.seed if proj_cfg.seed is not None else secrets.randbelow(2**31 - 1) + 1
        now = time.time()

        resolved_base_env = loaded.resolve_env(
            inputs=resolved_inputs,
            project_dir=self.project_dir,
            run_dir=rdir,
            work_dir=work_dir,
        )

        config_snapshot: dict[str, Any] = {
            "run_id": new_run_id,
            "method": loaded.name,
            "method_dir": str(loaded.method_dir),
            "project_dir": str(self.project_dir),
            "seed": seed,
            "run": proj_cfg.to_dict()["run"],
            "inputs": resolved_inputs,
            "env": resolved_base_env,
        }
        write_json_atomic(rdir / "config.json", config_snapshot)
        write_json_atomic(
            rdir / "views.json",
            {"run_id": new_run_id, "updated_at": now, "panels": [], "issues": []},
        )

        run_row = RunRow(
            run_id=new_run_id,
            method_name=loaded.name,
            method_dir=str(loaded.method_dir),
            project_dir=str(self.project_dir),
            status=RunStatus.RUNNING,
            seed=seed,
            config_json=json.dumps(config_snapshot, ensure_ascii=False),
            state_json="{}",
            event_cursor=0,
            root_commit=root_commit,
            dashboard_url=None,
            created_at=now,
            updated_at=now,
        )
        with SQLiteStore(rdir / "grove.db") as store:
            with store.transaction():
                store.insert_run(run_row)
                store.enqueue_event(
                    new_run_id,
                    EventKind.STARTED,
                    payload={},
                    created_at=now,
                    idempotency_key=f"started:{new_run_id}",
                )

            try:
                dashboard_url: str | None = self.exporter.ensure_server(
                    project_dir=self.project_dir, run_id=new_run_id
                )
            except Exception:
                dashboard_url = None
            if dashboard_url is not None:
                run_row.dashboard_url = dashboard_url
                store.update_run(run_row)

        # The run exists from here on, so the marker it owns cannot outlive a failed creation.
        self._set_guard_sentinel(True, new_run_id)
        updated = self.advance(new_run_id)
        notes: list[str] = []
        if not proj_cfg.max_parallel_explicit and proj_cfg.max_parallel == 1:
            notes.append(
                "max_parallel is 1 (the default): agent tasks are dispatched one at a time. "
                "Set run.max_parallel in grove.yml to dispatch more of them in parallel."
            )
        return self._start_result(updated, refresh, notes)

    def _resume_existing_run(self, run_id: str) -> dict[str, Any]:
        rdir = self.run_dir(run_id)
        now = time.time()
        with self._open_store(run_id) as store:
            run = store.get_run(run_id)
            if run is None:
                raise ValueError(f"Run {run_id!r} not found")
            if run.status in TERMINAL_RUN_STATUSES:
                raise ValueError(
                    f"Run {run_id!r} is in terminal status {str(run.status)!r} and cannot be resumed"
                )

            undelivered = store.list_undelivered_events(run_id)
            all_events = store.list_events(run_id)
            last_ts = all_events[-1].created_at if all_events else run.updated_at
            after_sec = max(0.0, now - last_ts)

            cfg = json.loads(run.config_json or "{}")
            run_cfg = cfg.get("run") or {}
            if self._refresh_declared_pools(run_cfg, method_dir=run.method_dir, method_name=run.method_name):
                run.config_json = json.dumps(cfg, ensure_ascii=False)

            self._write_stall_state(rdir, retries=0, wake_at=None, delay=0.0)
            with store.transaction():
                run.status = RunStatus.RUNNING
                run.attention_message = None
                run.updated_at = now
                store.update_run(run)
                # The subagents of the previous session are gone: put their in-flight agent tasks back
                # into the queue so the next grove_next re-dispatches them (dispatch numbers keep rising).
                for in_flight in store.list_tasks(run_id, kind=TaskKind.AGENT, statuses=(TaskStatus.RUNNING,)):
                    for disp in store.list_dispatches(run_id, task_id=in_flight.task_id):
                        if disp.status is DispatchStatus.RUNNING:
                            store.update_dispatch(
                                replace(
                                    disp,
                                    status=DispatchStatus.ABORTED,
                                    error_reason=FailReason.AGENT_ABORTED,
                                    error_message="Subagent interrupted; task requeued on resume",
                                    finished_at=now,
                                    duration_seconds=max(0.0, now - disp.started_at),
                                )
                            )
                    store.update_task(replace(in_flight, status=TaskStatus.READY))
                # Enqueue Resumed only when there is no undelivered crash-rollback event awaiting replay
                if not undelivered:
                    store.enqueue_event(
                        run_id,
                        EventKind.RESUMED,
                        payload={"after": after_sec},
                        created_at=now,
                    )

            try:
                dashboard_url = self.exporter.ensure_server(project_dir=self.project_dir, run_id=run_id)
            except Exception:
                dashboard_url = run.dashboard_url
            if dashboard_url != run.dashboard_url:
                run.dashboard_url = dashboard_url
                store.update_run(run)

        # The subagents of the previous session are gone, so none of their bindings is valid, and
        # the roles on disk follow the method as it is now (they may have been edited since).
        with project_lock(self.project_dir):
            self._drop_hook_bindings(run_id=run_id)
            refresh = self._refresh_agents(
                run.method_name,
                self._method_agent_files(run.method_dir, run.method_name),
            )

        self._set_guard_sentinel(True, run_id)
        updated = self.advance(run_id)
        return self._start_result(updated, refresh)

    def _drop_hook_bindings(self, **scope: str) -> None:
        """Tell the host layer that these subagents are over.

        Imported on use: runtime -> host is the one backward edge between the layers.
        """
        from grove.host.base import clear_hook_bindings

        clear_hook_bindings(self.project_dir, **scope)

    def _method_agent_files(self, method_dir: str, method_name: str = "") -> list[Path]:
        """Role files of ``method_dir`` (falling back to ``method_name`` when a relocated venv moved it)."""
        candidates: list[Path] = []
        if method_dir:
            candidates.append(Path(method_dir))
        if method_name:
            try:
                candidates.append(resolve_method_dir(self.project_dir, method_name))
            except Exception:
                pass
        for cand in candidates:
            try:
                if (cand / "method.yml").is_file():
                    return [Path(agent_src) for agent_src in parse_method_manifest(cand)["agent_files"]]
            except Exception:
                continue
        return []

    def _refresh_agents(self, method_name: str, agent_files: Sequence[Path]) -> AgentRefreshResult:
        """Compile the method's roles into the project; a role file that does not compile stops the start."""
        from grove.host.base import refresh_method_agents

        try:
            return refresh_method_agents(self.project_dir, method_name, agent_files)
        except Exception as exc:
            raise ValueError(f"Cannot compile the role files of method {method_name!r}: {exc}") from exc

    @staticmethod
    def _start_result(updated: RunRow, refresh: AgentRefreshResult, notes: Sequence[str] = ()) -> dict[str, Any]:
        """``grove_start`` payload: run identity plus what the session needs to know about the role files."""
        result: dict[str, Any] = {
            "run_id": updated.run_id,
            "status": str(updated.status),
            "method": updated.method_name,
            "dashboard_url": updated.dashboard_url,
            "headline": updated.headline,
            "agents": list(refresh.agents),
            "agents_refreshed": refresh.changed,
        }
        if notes:
            result["notes"] = list(notes)
        return result

    def next_step(
        self,
        run_id: str | None = None,
        *,
        exited: Sequence[str] = (),
    ) -> dict[str, Any]:
        """``grove_next``: reclaim exited agents, advance state, claim dispatches, and manage waiter lease."""
        target_id = self._resolve_target_run_id(run_id)
        rdir = self.run_dir(target_id)
        with run_lock(rdir):
            try:
                return self._next_step_locked(target_id, exited=tuple(exited or ()))
            finally:
                self._wake(rdir)

    def _next_step_locked(self, target_id: str, *, exited: Sequence[str] = ()) -> dict[str, Any]:
        """``grove_next`` body; callers hold the run lock."""
        rdir = self.run_dir(target_id)

        if exited:
            with self._open_store(target_id) as store:
                run_pre = store.get_run(target_id)
                if run_pre is not None and run_pre.status not in TERMINAL_RUN_STATUSES:
                    cfg_pre = json.loads(run_pre.config_json or "{}")
                    pool_cfgs = (cfg_pre.get("run") or {}).get("resources") or {}
                    reclaim_exited_agents(
                        store=store,
                        supervisor=self.supervisor,
                        resource_pool=self._make_resource_pool(store, pool_cfgs),
                        run_id=target_id,
                        exited=exited,
                    )
                for exited_id in exited:
                    self._drop_hook_bindings(run_id=target_id, task_id=exited_id)

        self.advance(target_id)

        with self._open_store(target_id) as store:
            run = store.get_run(target_id)
            assert run is not None
            cfg = json.loads(run.config_json or "{}")
            run_cfg = cfg.get("run") or {}
            max_parallel = int(run_cfg.get("max_parallel", 1))
            pool_cfgs = run_cfg.get("resources") or {}
            res_pool = self._make_resource_pool(store, pool_cfgs)

            dispatches = claim_agent_dispatches(
                store=store,
                workspace=self.workspace,
                supervisor=self.supervisor,
                resource_pool=res_pool,
                project_dir=self.project_dir,
                run_dir=rdir,
                work_dir=rdir / "work",
                run=run,
                max_parallel=max_parallel,
                inputs=cfg.get("inputs") or {},
                base_env=cfg.get("env") or {},
                workspace_cfg=run_cfg.get("workspace") or {},
            )
            spawn_waiter = acquire_waiter_lease_if_needed(store=store, run_id=target_id)

            # Atomically pop pending_headline so throttled terminal notifications emit once
            latest_run = store.get_run(target_id)
            assert latest_run is not None
            emitted_headline = latest_run.pending_headline
            if emitted_headline is not None:
                latest_run.pending_headline = None
                store.update_run(latest_run)

            result: dict[str, Any] = {
                "run_id": target_id,
                "status": str(latest_run.status),
                "dispatch": dispatches,
                "spawn_waiter": spawn_waiter,
            }
            if emitted_headline:
                result["headline"] = emitted_headline
            if latest_run.status is RunStatus.ATTENTION and latest_run.attention_message:
                result["attention"] = latest_run.attention_message
            if latest_run.status in TERMINAL_RUN_STATUSES:
                fin_payload: dict[str, Any] = {
                    "status": str(latest_run.status),
                    "reason": latest_run.finish_reason or str(latest_run.status),
                    "summary": latest_run.finish_summary or "",
                    "summary_md": str(rdir / "summary.md"),
                    "archive_html": str(rdir / "run-page.html"),
                }
                if latest_run.finish_task_id:
                    fin_payload["task_id"] = latest_run.finish_task_id
                    fin_payload["apply_command"] = _format_apply_command(target_id, latest_run.finish_task_id)
                result["finished"] = fin_payload
            return result

    def complete_task(
        self,
        run_id: str,
        task_id: str,
        dispatch: int,
        *,
        status: str = "ok",
        summary: str = "",
    ) -> dict[str, Any]:
        """``grove_done``: verify deliverables & active watch jobs, snapshot worktree, and advance run."""
        rdir = self.run_dir(run_id)
        with run_lock(rdir):
            try:
                return self._complete_task_locked(run_id, task_id, dispatch, status=status, summary=summary)
            finally:
                self._wake(rdir)

    def _complete_task_locked(
        self,
        run_id: str,
        task_id: str,
        dispatch: int,
        *,
        status: str,
        summary: str,
    ) -> dict[str, Any]:
        """``grove_done`` body; callers hold the run lock."""
        rdir = self.run_dir(run_id)
        with self._open_store(run_id) as store:
            run = store.get_run(run_id)
            if run is None:
                raise ValueError(f"Run {run_id!r} not found")
            if run.status in TERMINAL_RUN_STATUSES:
                raise ValueError(f"Run {run_id!r} is already in terminal state {str(run.status)!r}")

            cfg = json.loads(run.config_json or "{}")
            run_cfg = cfg.get("run") or {}
            mounts = tuple((run_cfg.get("workspace") or {}).get("mounts") or ())
            res_pool = self._make_resource_pool(store, run_cfg.get("resources") or {})

            validate_and_record_done(
                store=store,
                workspace=self.workspace,
                supervisor=self.supervisor,
                resource_pool=res_pool,
                project_dir=self.project_dir,
                run_dir=rdir,
                run=run,
                task_id=task_id,
                dispatch=int(dispatch),
                status=status,
                summary=summary,
                mounts=mounts,
            )

        self._drop_hook_bindings(run_id=run_id, task_id=task_id)  # the subagent is over either way
        updated_run = self.advance(run_id)
        with self._open_store(run_id) as store:
            updated_task = store.get_task(run_id, task_id)
            t_status = str(updated_task.status) if updated_task is not None else "unknown"

        return {
            "ok": True,
            "run_id": run_id,
            "task_id": task_id,
            "dispatch": int(dispatch),
            "task_status": t_status,
            "run_status": str(updated_run.status),
        }

    def wait_for_change(
        self,
        run_id: str,
        *,
        seconds: int | float = DEFAULT_WAIT_SECONDS,
    ) -> dict[str, Any]:
        """``grove_wait``: zero-token blocking monitor for background script completion or stall backoff wakeup.

        Sleeps on an in-process condition that every state-changing entry point signals, and re-runs the
        advance loop at most once per ``WAITER_IDLE_RECONCILE_SECONDS`` while idle to reconcile background
        scripts that finished on their own (their ``.exit.json`` is written by a detached process).
        """
        clamped = min(max(0.05, float(seconds)), float(MAX_WAIT_SECONDS))
        rdir = self.run_dir(run_id)

        with run_lock(rdir), self._open_store(run_id) as store:
            initial_run = store.get_run(run_id)
            if initial_run is None:
                raise ValueError(f"Run {run_id!r} not found")
            if initial_run.status in TERMINAL_RUN_STATUSES or initial_run.status is RunStatus.ATTENTION:
                return WaitOutcome(changed=False, terminal=True).to_payload()

            initial_cursor = initial_run.event_cursor
            initial_ready_agents = {
                t.task_id
                for t in store.list_tasks(run_id, kind=TaskKind.AGENT, statuses=(TaskStatus.READY,))
            }
            now = time.time()
            initial_run.waiter_lease_until = now + clamped + WAITER_LEASE_MARGIN_SECONDS
            initial_run.updated_at = now
            store.update_run(initial_run)

        deadline = time.monotonic() + clamped
        cond = _run_condition(rdir)
        while True:
            with run_lock(rdir), self._open_store(run_id) as store:
                cur_run = self.advance(run_id)
                ready_agents_now = {
                    t.task_id
                    for t in store.list_tasks(run_id, kind=TaskKind.AGENT, statuses=(TaskStatus.READY,))
                }
                active_scripts = store.list_tasks(
                    run_id,
                    kind=TaskKind.SCRIPT,
                    statuses=(TaskStatus.READY, TaskStatus.RUNNING),
                )
                active_jobs = store.list_jobs(run_id, origin="script", active_only=True)

                state_changed = (
                    cur_run.event_cursor > initial_cursor
                    or bool(ready_agents_now - initial_ready_agents)
                    or cur_run.status in TERMINAL_RUN_STATUSES
                    or cur_run.status is RunStatus.ATTENTION
                )
                if state_changed:
                    latest = store.get_run(run_id)
                    if latest is not None and latest.waiter_lease_until is not None:
                        latest.waiter_lease_until = None
                        store.update_run(latest)
                    return WaitOutcome(changed=True, terminal=True).to_payload()

                if not active_scripts and not active_jobs and cur_run.status is not RunStatus.STALLED:
                    latest = store.get_run(run_id)
                    if latest is not None and latest.waiter_lease_until is not None:
                        latest.waiter_lease_until = None
                        store.update_run(latest)
                    return WaitOutcome(changed=False, terminal=True).to_payload()

            remaining = deadline - time.monotonic()
            if remaining <= 0.0:
                return WaitOutcome(changed=False, terminal=False).to_payload()
            # Sleep without holding the run lock.
            with cond:
                cond.wait(timeout=min(WAITER_IDLE_RECONCILE_SECONDS, remaining))

    def watch_subprocess(self, run_id: str, task_id: str, **kwargs: Any) -> dict[str, Any]:
        """``grove_watch`` under the run lock; parameters are documented on ``_watch_subprocess_locked``.

        The lock is laid down around the long poll itself (``HeldLock.suspend``) so that a subagent
        blocked in a 20-minute window never stalls ``grove_done`` / ``grove_next`` of its siblings.
        """
        rdir = self.run_dir(run_id)
        with HeldLock(run_lock_path(rdir)) as held:
            try:
                return self._watch_subprocess_locked(run_id, task_id, held=held, **kwargs)
            finally:
                self._wake(rdir)

    def _watch_subprocess_locked(
        self,
        run_id: str,
        task_id: str,
        *,
        held: HeldLock,
        job_id: str | None = None,
        argv: Sequence[str] | None = None,
        cwd: str | None = None,
        env: Mapping[str, str] | None = None,
        resources: Mapping[str, int] | None = None,
        from_offset: int = 0,
        until_regex: Sequence[str] | str | None = None,
        fail_regex: Sequence[str] | str | None = None,
        idle_timeout: str | float | None = None,
        timeout: int | float = DEFAULT_WATCH_TIMEOUT_SECONDS,
        kill: bool = False,
    ) -> dict[str, Any]:
        """``grove_watch``: spawn, stream-monitor by byte cursor, or terminate a detached managed child process."""
        if from_offset < 0:
            raise ValueError(f"from_offset must be >= 0, got {from_offset}")
        window_seconds = min(max(0.05, float(timeout)), float(MAX_WAIT_SECONDS))

        watch_map: dict[str, Any] = {}
        if until_regex:
            watch_map["until_regex"] = until_regex
        if fail_regex:
            watch_map["fail_regex"] = fail_regex
        if idle_timeout is not None:
            watch_map["idle_timeout"] = idle_timeout
        watch_spec = WatchSpec.from_mapping(watch_map) if watch_map else None

        rdir = self.run_dir(run_id)
        with self._open_store(run_id) as store:
            run = store.get_run(run_id)
            if run is None:
                raise ValueError(f"Run {run_id!r} not found")
            task = store.get_task(run_id, task_id)
            if task is None:
                raise ValueError(f"Task {task_id!r} not found in run {run_id!r}")

            cfg = json.loads(run.config_json or "{}")
            run_cfg = cfg.get("run") or {}
            res_pool = self._make_resource_pool(store, run_cfg.get("resources") or {})

            # Mode 1: Terminate active watched job (kill=True)
            if kill:
                if not job_id:
                    raise ValueError("grove_watch with kill=True requires job_id")
                existing_job = store.get_job(job_id)
                if existing_job is None or existing_job.run_id != run_id or existing_job.task_id != task_id:
                    raise ValueError(f"Managed job {job_id!r} not found for task {task_id!r}")
                self.supervisor.terminate_job(existing_job)
                now = time.time()
                res_pool.release_for_holder(run_id=run_id, holder_id=job_id)
                store.release_leases_for_holder(run_id, job_id, released_at=now)

                log_tail = ""
                next_off = from_offset
                if existing_job.log_path and Path(existing_job.log_path).is_file():
                    raw_bytes = Path(existing_job.log_path).read_bytes()
                    next_off = max(from_offset, len(raw_bytes))
                    log_tail = raw_bytes[from_offset:].decode("utf-8", errors="replace")

                killed_row = replace(
                    existing_job,
                    status=JobStatus.KILLED,
                    term_reason=FailReason.KILLED,
                    last_offset=next_off,
                    finished_at=existing_job.finished_at or now,
                )
                store.update_job(killed_row)
                return WatchOutcome(
                    job_id=job_id,
                    event=WatchEventKind.KILLED,
                    terminal=True,
                    next_offset=next_off,
                    log_tail=log_tail,
                    exit_code=killed_row.exit_code,
                ).to_payload()

            # Mode 2: Spawn new detached watched child process
            if job_id is None:
                if not argv:
                    raise ValueError("grove_watch requires either 'argv' (to spawn) or 'job_id' (to continue/kill)")
                if run.status in TERMINAL_RUN_STATUSES:
                    raise ValueError(
                        f"Cannot spawn watched child process: run {run_id!r} is in terminal state {str(run.status)!r}"
                    )
                if task.status is not TaskStatus.RUNNING:
                    raise ValueError(
                        f"Cannot spawn watched child process: task {task_id!r} is {str(task.status)!r} (expected 'running')"
                    )
                new_jid = store.next_job_id(run_id, task_id)
                if cwd:
                    raw_c = Path(cwd)
                    exec_cwd = raw_c.resolve() if raw_c.is_absolute() else (self.project_dir / raw_c).resolve()
                elif task.worktree_path and Path(task.worktree_path).exists():
                    exec_cwd = Path(task.worktree_path)
                else:
                    exec_cwd = self.project_dir

                jobs_dir = rdir / "jobs"
                jobs_dir.mkdir(parents=True, exist_ok=True)
                task_dir = rdir / "tasks" / task_id
                task_dir.mkdir(parents=True, exist_ok=True)
                log_p = jobs_dir / f"{new_jid}.log"
                hb_p = jobs_dir / f"{new_jid}.hb"
                exit_p = jobs_dir / f"{new_jid}.exit.json"
                out_p = jobs_dir / f"{new_jid}.output.json"
                out_str = str(out_p)
                resolved_argv = [
                    str(a)
                    .replace("$GROVE_OUTPUT_JSON", out_str)
                    .replace("$OUTPUT_JSON", out_str)
                    .replace("$GROVE_PYTHON", sys.executable)
                    for a in argv
                ]

                # Reserve the job row BEFORE spawning (grove-v3.md §5.2) and lease its tokens in the
                # same transaction, so a crash in between reconciles as `lost` instead of orphaning a process.
                resource_env: dict[str, str] = {}
                with store.transaction():
                    if resources:
                        acquired = res_pool.try_acquire(
                            run_id=run_id,
                            holder_kind="job",
                            holder_id=new_jid,
                            requests=resources,
                        )
                        if acquired is None:
                            raise RuntimeError(f"Requested resources {dict(resources)!r} are currently unavailable")
                        _, resource_env = acquired
                    store.insert_job(
                        JobRow(
                            job_id=new_jid,
                            run_id=run_id,
                            task_id=task_id,
                            status=JobStatus.STARTING,
                            argv_json=json.dumps(resolved_argv, ensure_ascii=False),
                            cwd=str(exec_cwd),
                            origin=SUBAGENT_WATCH_ORIGIN,
                            resources_json=json.dumps(dict(resources or {}), ensure_ascii=False),
                            log_path=str(log_p),
                            hb_path=str(hb_p),
                            exit_path=str(exit_p),
                            output_json_path=out_str,
                            started_at=time.time(),
                        )
                    )

                ws_cfg = run_cfg.get("workspace") or {}
                ws_env_templates = ws_cfg.get("env") or {}
                editable_redir = bool(ws_cfg.get("python_editable_redirect", False))
                inputs = cfg.get("inputs") or {}
                work_dir = rdir / "work"
                method_dir_path = Path(run.method_dir) if run.method_dir else self.project_dir
                try:
                    loaded_method = self._load_run_method(run)
                    method_dir_path = loaded_method.method_dir
                    method_env = loaded_method.resolve_env(
                        inputs=inputs,
                        project_dir=self.project_dir,
                        run_dir=rdir,
                        work_dir=work_dir,
                        task_workdir=exec_cwd,
                    )
                except Exception:
                    method_env = dict(cfg.get("env") or {})
                ws_rendered_env = render_env_templates(
                    ws_env_templates,
                    inputs=inputs,
                    project_dir=self.project_dir,
                    method_dir=method_dir_path,
                    run_dir=rdir,
                    work_dir=work_dir,
                    task_workdir=exec_cwd,
                )

                child_env: dict[str, str] = {
                    **os.environ,
                    **method_env,
                    **ws_rendered_env,
                    **resource_env,
                    **dict(env or {}),
                    "GROVE_RUN_ID": run_id,
                    "GROVE_TASK_ID": task_id,
                    "GROVE_DISPATCH": str(max(1, task.dispatch_count)),
                    "GROVE_TASK_DIR": str(task_dir),
                    "GROVE_RUN_DIR": str(rdir),
                    "GROVE_WORK_DIR": str(work_dir),
                    "GROVE_METHOD_DIR": str(method_dir_path),
                    "GROVE_PROJECT_DIR": str(self.project_dir),
                    "GROVE_PYTHON": sys.executable,
                    "GROVE_OUTPUT_JSON": out_str,
                    "OUTPUT_JSON": out_str,
                }
                if task.worktree_path:
                    child_env["GROVE_WORK_TREE"] = task.worktree_path
                    if editable_redir:
                        from grove.runtime.workspace import build_worktree_pythonpath

                        child_env["PYTHONPATH"] = build_worktree_pythonpath(
                            Path(task.worktree_path),
                            existing_pythonpath=child_env.get("PYTHONPATH", ""),
                            python_editable_redirect=True,
                        )

                # Strip transient until_regex from persisted job.watch_json so continuation calls without
                # until_regex wait for exit instead of latching onto the spawn call's early-return pattern.
                spawn_watch = replace(watch_spec, until_regex=()) if watch_spec is not None else None
                try:
                    spawned = self.supervisor.spawn_job(
                        job_id=new_jid,
                        run_id=run_id,
                        task_id=task_id,
                        argv=resolved_argv,
                        cwd=exec_cwd,
                        env=child_env,
                        log_path=log_p,
                        hb_path=hb_p,
                        exit_path=exit_p,
                        output_json_path=out_p,
                        watch=spawn_watch,
                        timeout_seconds=None,
                    )
                except BaseException:
                    # Nothing was spawned: give the reservation back so the subagent can retry.
                    with store.transaction():
                        store.delete_job(new_jid)
                        if resources:
                            res_pool.release_for_holder(run_id=run_id, holder_id=new_jid)
                            store.release_leases_for_holder(run_id, new_jid, released_at=time.time())
                    raise

                target_job = replace(
                    spawned,
                    origin=SUBAGENT_WATCH_ORIGIN,
                    resources_json=json.dumps(dict(resources or {})),
                )
                store.replace_job(target_job)
            else:
                # Mode 3: Continue monitoring existing watched job
                found = store.get_job(job_id)
                if found is None or found.run_id != run_id or found.task_id != task_id:
                    raise ValueError(f"Managed job {job_id!r} not found for task {task_id!r}")
                target_job = found

            # The long poll must not keep the run lock: sibling subagents' grove_done / grove_next
            # would otherwise wait behind it for the whole window.
            held.suspend()
            try:
                outcome = self.supervisor.watch_job(
                    target_job,
                    from_offset=from_offset,
                    watch=watch_spec,
                    window_seconds=window_seconds,
                )
            finally:
                held.resume()
            reconciled = self.supervisor.inspect_job(target_job)
            reconciled = replace(reconciled, last_offset=outcome.next_offset)
            store.update_job(reconciled)

            if reconciled.status not in ACTIVE_JOB_STATUSES:
                res_pool.release_for_holder(run_id=run_id, holder_id=reconciled.job_id)
                store.release_leases_for_holder(
                    run_id,
                    reconciled.job_id,
                    released_at=reconciled.finished_at or time.time(),
                )
            return outcome.to_payload()

    def add_note(self, run_id: str, text: str) -> dict[str, Any]:
        """``grove_note``: validate ``notes: accept | reject`` policy, enqueue ``Note``, and advance."""
        rdir = self.run_dir(run_id)
        with run_lock(rdir):
            try:
                return self._add_note_locked(run_id, text)
            finally:
                self._wake(rdir)

    def _add_note_locked(self, run_id: str, text: str) -> dict[str, Any]:
        """``grove_note`` body; callers hold the run lock."""
        rdir = self.run_dir(run_id)
        with self._open_store(run_id) as store:
            run = store.get_run(run_id)
            if run is None:
                raise ValueError(f"Run {run_id!r} not found")
            loaded = self._load_run_method(run)
            with store.transaction():
                ev_row = enqueue_user_note(
                    store,
                    run,
                    notes_policy=loaded.notes,
                    text=text,
                )
                if run.status is RunStatus.STALLED:
                    run.status = RunStatus.RUNNING
                    run.updated_at = time.time()
                    store.update_run(run)
                    self._write_stall_state(rdir, retries=0, wake_at=None, delay=0.0)

        updated = self.advance(run_id)
        return {
            "ok": True,
            "run_id": run_id,
            "event_seq": ev_row.seq,
            "status": str(updated.status),
        }

    def get_status(self, run_id: str | None = None) -> dict[str, Any]:
        """``grove_status``: return run status, fresh 4D telemetry, task summary, and dashboard URL."""
        target_id = self._resolve_target_run_id(run_id, allow_terminal=True)
        rdir = self.run_dir(target_id)
        if not (rdir / "grove.db").is_file():
            raise FileNotFoundError(f"Run {target_id!r} not found at {rdir / 'grove.db'}")
        with run_lock(rdir):
            return self._get_status_locked(target_id)

    def _get_status_locked(self, target_id: str) -> dict[str, Any]:
        """``grove_status`` body; callers hold the run lock."""
        with self._open_store(target_id) as store:
            pre = store.get_run(target_id)
            if pre is None:
                raise ValueError(f"Run {target_id!r} not found")
            is_live = pre.status not in TERMINAL_RUN_STATUSES

        if is_live:
            self.advance(target_id)

        with self._open_store(target_id) as store:
            run = store.get_run(target_id)
            assert run is not None
            eval_now = run.finished_at if run.finished_at is not None else time.time()
            metrics = self.budget.compute_metrics(
                created_at=run.created_at,
                now=eval_now,
                dispatches=store.list_dispatches(target_id),
                jobs=store.list_jobs(target_id),
                leases=store.list_leases(target_id),
            )
            all_tasks = store.list_tasks(target_id)
            counts: dict[str, int] = {s.value: 0 for s in TaskStatus}
            counts["total"] = len(all_tasks)
            active_tasks_payload: list[dict[str, Any]] = []
            for t in all_tasks:
                counts[str(t.status)] = counts.get(str(t.status), 0) + 1
                if t.status in (TaskStatus.READY, TaskStatus.RUNNING):
                    active_tasks_payload.append(
                        {
                            "task_id": t.task_id,
                            "name": t.name,
                            "kind": str(t.kind),
                            "status": str(t.status),
                            "role": t.role,
                            "dispatch": t.dispatch_count,
                        }
                    )

            notes_policy = "accept"
            try:
                mdir = (
                    Path(run.method_dir)
                    if run.method_dir and (Path(run.method_dir) / "method.yml").is_file()
                    else resolve_method_dir(self.project_dir, run.method_name)
                )
                notes_policy = str(parse_method_manifest(mdir)["notes"])
            except Exception:
                pass

            return {
                "run_id": run.run_id,
                "method": run.method_name,
                "notes_policy": notes_policy,
                "status": str(run.status),
                "headline": run.headline,
                "dashboard_url": run.dashboard_url,
                "event_cursor": run.event_cursor,
                "finish_reason": run.finish_reason,
                "finish_summary": run.finish_summary,
                "finish_task_id": run.finish_task_id,
                "apply_command": _format_apply_command(run.run_id, run.finish_task_id),
                "attention_message": run.attention_message,
                "metrics": metrics.to_dict(),
                "task_counts": counts,
                "active_tasks": active_tasks_payload,
                "state": json.loads(run.state_json or "{}"),
            }

    def control_run(
        self,
        run_id: str,
        *,
        action: str = "stop",
        jobs: str = "kill",
    ) -> dict[str, Any]:
        """``grove_control``: explicitly stop an active run (terminal, non-resumable)."""
        if action != "stop":
            raise ValueError(f"Unsupported control action {action!r}; supported: 'stop'")
        if jobs not in ("wait", "kill"):
            raise ValueError(f"jobs policy must be 'wait' or 'kill', got {jobs!r}")

        rdir = self.run_dir(run_id)
        with run_lock(rdir):
            try:
                return self._control_run_locked(run_id, action=action, jobs=jobs)
            finally:
                self._wake(rdir)

    def _control_run_locked(self, run_id: str, *, action: str, jobs: str) -> dict[str, Any]:
        """``grove_control`` body; callers hold the run lock."""
        rdir = self.run_dir(run_id)
        now = time.time()
        pending_views: tuple[list[dict[str, Any]], list[PanelValidationIssue]] | None = None
        pending_logs: list[str] = []
        cursor_seq = 0

        with self._open_store(run_id) as store:
            run = store.get_run(run_id)
            if run is None:
                raise ValueError(f"Run {run_id!r} not found")
            cfg = json.loads(run.config_json or "{}")
            pool_cfgs = (cfg.get("run") or {}).get("resources") or {}
            res_pool = self._make_resource_pool(store, pool_cfgs)

            if run.status in TERMINAL_RUN_STATUSES:
                if run.status is RunStatus.STOPPED and jobs == "kill":
                    leftover_jobs = store.list_jobs(run_id, active_only=True)
                    if leftover_jobs:
                        for active_job in leftover_jobs:
                            self.supervisor.terminate_job(active_job)
                            store.update_job(
                                replace(
                                    active_job,
                                    status=JobStatus.KILLED,
                                    term_reason=FailReason.KILLED,
                                    finished_at=now,
                                )
                            )
                            res_pool.release_for_holder(run_id=run_id, holder_id=active_job.job_id)
                            store.release_leases_for_holder(run_id, active_job.job_id, released_at=now)
                        for task in store.list_tasks(run_id, statuses=(TaskStatus.READY, TaskStatus.RUNNING)):
                            store.update_task(replace(task, status=TaskStatus.CANCELLED, finished_at=now))
                        self._prune_worktrees_safely(store, run_id)
                return {"run_id": run_id, "status": str(run.status), "jobs_policy": jobs}

            if jobs == "kill":
                for active_job in store.list_jobs(run_id, active_only=True):
                    self.supervisor.terminate_job(active_job)
                    store.update_job(
                        replace(
                            active_job,
                            status=JobStatus.KILLED,
                            term_reason=FailReason.KILLED,
                            finished_at=now,
                        )
                    )
                    res_pool.release_for_holder(run_id=run_id, holder_id=active_job.job_id)
                    store.release_leases_for_holder(run_id, active_job.job_id, released_at=now)

            with store.transaction():
                for disp in store.list_dispatches(run_id):
                    if disp.status is DispatchStatus.RUNNING:
                        store.update_dispatch(
                            replace(
                                disp,
                                status=DispatchStatus.CANCELLED,
                                finished_at=now,
                                duration_seconds=max(0.0, now - disp.started_at),
                            )
                        )

                for task in store.list_tasks(run_id, statuses=(TaskStatus.READY, TaskStatus.RUNNING)):
                    if task.kind is TaskKind.SCRIPT and task.status is TaskStatus.RUNNING and jobs == "wait":
                        continue
                    store.update_task(
                        replace(task, status=TaskStatus.CANCELLED, finished_at=now)
                    )

                try:
                    loaded = self._load_run_method(run)
                    state_dict = json.loads(run.state_json or "{}")
                    ctx = _DeliveryContext(
                        state=state_dict,
                        inputs=cfg.get("inputs") or {},
                        env=cfg.get("env") or {},
                        paths=RunPaths(
                            run_dir=rdir,
                            work_dir=rdir / "work",
                            method_dir=loaded.method_dir,
                            project_dir=self.project_dir,
                        ),
                        tasks=_StoreTaskQuery(store, run_id, rdir),
                        commits=_StoreCommitQuery(store, run_id),
                        rng=random.Random(f"{run.seed}:stop"),
                        panel_validator=self.panel_validator,
                    )
                    try:
                        loaded.instance.on_finish(ctx, "stopped")
                    except BaseException as fin_exc:
                        ctx.log(f"[on_finish_error] {type(fin_exc).__name__}: {fin_exc}")
                    run.state_json = json.dumps(ctx.state, ensure_ascii=False)
                    if ctx._latest_headline is not None:
                        run.headline = ctx._latest_headline
                    if ctx._notified_headline is not None:
                        run.pending_headline = ctx._notified_headline
                    pending_views = ctx._published_payload
                    pending_logs = list(ctx._logs)
                except Exception:
                    pass

                self._compute_and_apply_metrics(store, run, now)
                run.status = RunStatus.STOPPED
                run.finish_reason = "stopped"
                run.finished_at = now
                run.updated_at = now
                run.waiter_lease_until = None
                cursor_seq = run.event_cursor
                store.update_run(run)

            if jobs == "kill":
                self._prune_worktrees_safely(store, run_id)
            self._sync_registry(run, cfg)

        if pending_views is not None:
            valid_panels, issues = pending_views
            write_json_atomic(
                rdir / "views.json",
                {
                    "run_id": run_id,
                    "updated_at": now,
                    "panels": valid_panels,
                    "issues": [iss.to_dict() for iss in issues],
                },
            )
        if pending_logs:
            self._append_run_logs(rdir, cursor_seq, pending_logs)

        self._drop_hook_bindings(run_id=run_id)
        self._release_guard_sentinel()
        self.exporter.export_run_archive(rdir)
        return {
            "run_id": run_id,
            "status": str(RunStatus.STOPPED),
            "jobs_policy": jobs,
        }

    def apply_task_snapshot(
        self,
        run_id: str | None = None,
        task_id: str | None = None,
        *,
        branch: str | None = None,
        patch_out: Path | None = None,
        in_place: bool = False,
        force: bool = False,
        checkout: bool = False,
    ) -> dict[str, Any]:
        """``grove apply``: export unified diff, create/checkout a Git branch, or write outputs in-place.

        Supports both Git worktree snapshots (``refs/grove/<run_id>/<task_id>``) and single-file /
        task-directory deliverable outputs, omitted ``run_id`` / ``task_id`` defaults (using ``finish_task_id``
        when recorded), and task metadata identifier aliases (e.g. candidate IDs).
        """
        raw_run = run_id.strip() if isinstance(run_id, str) and run_id.strip() else None
        raw_task = task_id.strip() if isinstance(task_id, str) and task_id.strip() else None

        # Single positional argument shorthand: `grove apply t-0002` or `grove apply c0001`
        if (
            raw_run is not None
            and raw_task is None
            and not (self.run_dir(raw_run) / "grove.db").is_file()
            and self.runs_root.is_dir()
            and any((p / "grove.db").is_file() for p in self.runs_root.iterdir() if p.is_dir())
        ):
            raw_task = raw_run
            raw_run = None

        resolved_run_id = raw_run or self._resolve_target_run_id(None, allow_terminal=True)
        rdir = self.run_dir(resolved_run_id)
        db_file = rdir / "grove.db"

        run_row: RunRow | None = None
        task_row: TaskRow | None = None
        resolved_task_id: str

        if db_file.is_file():
            with SQLiteStore(db_file) as store:
                run_row = store.get_run(resolved_run_id)
                if raw_task is None:
                    if run_row is not None and run_row.finish_task_id:
                        raw_task = run_row.finish_task_id
                    else:
                        done_agents = [
                            t
                            for t in store.list_tasks(
                                resolved_run_id,
                                kind=TaskKind.AGENT,
                                statuses=(TaskStatus.DONE,),
                            )
                            if t.head_commit or (t.deliverables_json and t.deliverables_json != "[]")
                        ]
                        if not done_agents:
                            raise ValueError(
                                f"Run {resolved_run_id!r} has no recorded finish_task_id or completed deliverable task; "
                                f"specify task_id explicitly"
                            )
                        raw_task = done_agents[-1].task_id

                lookup_tid = raw_task[len("task:") :].strip() if raw_task.startswith("task:") else raw_task
                task_row = store.get_task(resolved_run_id, lookup_tid)
                if task_row is None:
                    # Resolve metadata identifier alias (prefer worktree snapshot tasks over post-mortem tasks)
                    candidates_wt: list[TaskRow] = []
                    candidates_deliv: list[TaskRow] = []
                    for cand_t in reversed(store.list_tasks(resolved_run_id)):
                        if cand_t.status is not TaskStatus.DONE:
                            continue
                        try:
                            meta_map = json.loads(cand_t.meta_json or "{}")
                        except json.JSONDecodeError:
                            meta_map = {}
                        meta_vals = {str(v) for v in meta_map.values() if isinstance(v, (str, int))}
                        if lookup_tid not in meta_vals:
                            continue
                        if cand_t.head_commit:
                            candidates_wt.append(cand_t)
                        elif cand_t.kind is TaskKind.AGENT:
                            candidates_deliv.append(cand_t)
                    matched = (candidates_wt or candidates_deliv or [None])[0]
                    if matched is not None:
                        task_row = matched
                        resolved_task_id = matched.task_id
                    else:
                        resolved_task_id = lookup_tid
                else:
                    resolved_task_id = task_row.task_id
        else:
            if raw_task is None:
                raise FileNotFoundError(f"Run {resolved_run_id!r} not found at {db_file}")
            resolved_task_id = raw_task[len("task:") :].strip() if raw_task.startswith("task:") else raw_task

        if task_row is None or bool(task_row.head_commit):
            extra_kw: dict[str, Any] = {}
            if in_place or force or checkout:
                extra_kw = {"in_place": in_place, "force": force, "checkout": checkout}
            res = self.workspace.apply_snapshot(
                project_dir=self.project_dir,
                run_id=resolved_run_id,
                task_id=resolved_task_id,
                branch=branch,
                patch_out=patch_out,
                **extra_kw,
            )
            return {
                "run_id": resolved_run_id,
                "task_id": resolved_task_id,
                "mode": "worktree",
                "branch": branch,
                "checkout": checkout,
                "in_place": in_place,
                "patch_out": str(patch_out) if patch_out is not None else None,
                "result": str(res),
            }

        # Deliverable-backed task (executed without Git worktree mode)
        if branch is not None or checkout:
            raise ValueError(
                f"Task {resolved_task_id!r} was executed without Git worktree mode; "
                f"use --in-place or --patch-out instead of --branch/--checkout"
            )
        res_deliv = self._apply_deliverable_task(
            run_row=run_row,
            task_row=task_row,
            rdir=rdir,
            patch_out=patch_out,
            in_place=in_place,
            force=force,
        )
        return {
            "run_id": resolved_run_id,
            "task_id": resolved_task_id,
            "mode": "deliverables",
            "branch": None,
            "checkout": False,
            "in_place": in_place,
            "patch_out": str(patch_out) if patch_out is not None else None,
            "result": str(res_deliv),
        }

    def _apply_deliverable_task(
        self,
        *,
        run_row: RunRow | None,
        task_row: TaskRow,
        rdir: Path,
        patch_out: Path | None,
        in_place: bool,
        force: bool,
    ) -> Path | str:
        from grove.runtime._atomic import replace_file

        task_dir = rdir / "tasks" / task_row.task_id
        declared = [str(x) for x in json.loads(task_row.deliverables_json or "[]") if str(x).strip()]
        rel_files: list[str] = []
        for rel in declared:
            src_cand = (task_dir / rel).resolve()
            if src_cand.is_relative_to(task_dir.resolve()) and src_cand.is_file():
                rel_files.append(rel.replace("\\", "/"))
        if len(rel_files) > 1:
            filtered = [r for r in rel_files if not (r == "plan.json" and not (self.project_dir / r).exists())]
            if filtered:
                rel_files = filtered

        if not rel_files and task_dir.is_dir():
            reserved = {"order.md", "plan.md", "plan.json", "patch.diff", "output.json"}
            for fpath in sorted(task_dir.rglob("*")):
                if fpath.is_file():
                    rel_norm = fpath.relative_to(task_dir).as_posix()
                    if rel_norm not in reserved:
                        rel_files.append(rel_norm)

        if not rel_files:
            raise FileNotFoundError(
                f"Task {task_row.task_id!r} has neither a Git worktree snapshot nor deliverable files in {task_dir}"
            )

        pairs: list[tuple[str, Path, Path]] = []
        for rel in rel_files:
            src_p = (task_dir / rel).resolve()
            dst_p = (self.project_dir / rel).resolve()
            if not dst_p.is_relative_to(self.project_dir):
                raise ValueError(f"Deliverable path escapes project directory: {rel!r}")
            rel_parts = Path(rel).parts
            if rel_parts and rel_parts[0] in (".git", ".grove"):
                raise ValueError(f"Refusing to apply into reserved directory: {rel!r}")
            pairs.append((rel, src_p, dst_p))

        diff_chunks: list[str] = []
        for rel, src_p, dst_p in pairs:
            old_text = dst_p.read_text(encoding="utf-8", errors="replace") if dst_p.is_file() else ""
            new_text = src_p.read_text(encoding="utf-8", errors="replace")
            old_lines = old_text.splitlines(keepends=True)
            new_lines = new_text.splitlines(keepends=True)
            from_hdr = f"a/{rel}" if dst_p.is_file() else "/dev/null"
            diff_chunks.extend(
                difflib.unified_diff(old_lines, new_lines, fromfile=from_hdr, tofile=f"b/{rel}")
            )
        diff_text = "".join(diff_chunks)

        if in_place:
            if not force:
                for rel, src_p, dst_p in pairs:
                    if not dst_p.exists():
                        continue
                    if dst_p.is_file() and dst_p.read_bytes() == src_p.read_bytes():
                        continue
                    if run_row is not None and run_row.root_commit:
                        import subprocess

                        show_proc = subprocess.run(
                            ["git", "show", f"{run_row.root_commit}:{rel}"],
                            creationflags=NO_WINDOW,
                            cwd=self.project_dir,
                            capture_output=True,
                            check=False,
                        )
                        if show_proc.returncode == 0 and (not dst_p.is_file() or dst_p.read_bytes() != show_proc.stdout):
                            raise RuntimeError(
                                f"Refusing to overwrite locally modified file {rel!r}; pass --force to overwrite"
                            )
                    elif run_row is not None:
                        guard_ts = float(run_row.finished_at or run_row.updated_at or 0.0)
                        if guard_ts > 0.0 and dst_p.stat().st_mtime > guard_ts + 1.0:
                            raise RuntimeError(
                                f"Refusing to overwrite file {rel!r} modified after the run completed; "
                                f"pass --force to overwrite"
                            )

            import tempfile

            applied: list[str] = []
            for rel, src_p, dst_p in pairs:
                raw_bytes = src_p.read_bytes()
                dst_p.parent.mkdir(parents=True, exist_ok=True)
                fd, tmp_name = tempfile.mkstemp(prefix=f".{dst_p.name}.", suffix=".tmp", dir=str(dst_p.parent))
                tmp_p = Path(tmp_name)
                try:
                    with os.fdopen(fd, "wb") as handle:
                        handle.write(raw_bytes)
                        handle.flush()
                        os.fsync(handle.fileno())
                    replace_file(tmp_p, dst_p)
                except BaseException:
                    tmp_p.unlink(missing_ok=True)
                    raise
                applied.append(rel)

            if patch_out is None:
                return (
                    f"Applied {len(applied)} file(s) in-place from {task_row.run_id}/{task_row.task_id}: "
                    f"{', '.join(applied)}"
                )

        if patch_out is not None:
            out_p = Path(patch_out).resolve()
            write_text_atomic(out_p, diff_text)
            return out_p

        return diff_text


__all__ = ["DEFAULT_GIT_EXCLUDES", "RuntimeEngine", "STALL_BACKOFF_SCHEDULE"]
