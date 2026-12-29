"""Three-phase ACID transaction coordinator (``Reconcile -> Deliver -> Launch``) for Grove v0.3.1.

``RuntimeEngine`` orchestrates state persistence, method event delivery, detached script execution,
work-order claiming, streaming child monitoring, user note injection, and 4D runtime accounting
against the frozen protocols in ``grove.runtime._contracts`` and ``grove.api``.
"""

from __future__ import annotations

import contextlib
import json
import os
import secrets
import time
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from grove.api import Event
from grove.runtime._contracts import (
    AgentRefreshResult,
    BudgetTrackerProtocol,
    FourDimMetrics,
    GuardProtocol,
    PanelValidatorProtocol,
    ProcessSupervisorProtocol,
    ResourcePoolProtocol,
    RunRow,
    TaskRow,
    WebExporterProtocol,
    WorkspaceManagerProtocol,
)
from grove.runtime._engine_apply import (
    ApplyRequest,
    apply_deliverable_task,
    apply_task_snapshot,
)
from grove.runtime._engine_context import (
    DEFAULT_GIT_EXCLUDES,
    STALL_BACKOFF_SCHEDULE,
    WAITER_IDLE_RECONCILE_SECONDS,
    ActiveRunExistsError,
    _DeliveryContext,
    _format_apply_command,
    _is_git_repo,
    _MethodExecutionFailure,
    _run_condition,
    _StoreCommitQuery,
    _StoreTaskQuery,
    _task_row_to_commit_info,
    _task_row_to_view,
    append_run_logs,
    build_sdk_event,
    compute_and_apply_metrics,
    read_stall_state,
    start_error_payload,
    sync_project_registry,
    write_stall_state,
)
from grove.runtime._engine_control import (
    add_note_locked,
    complete_task_locked,
    control_run_locked,
    get_status_locked,
    next_step_locked,
)
from grove.runtime._engine_deliver import DeliverScope, phase2_deliver
from grove.runtime._engine_launch import phase3_launch, prune_worktrees_safely
from grove.runtime._engine_lifecycle import (
    create_run_locked,
    format_start_result,
    list_methods,
    list_resumable_runs,
    prepare_method,
    refresh_declared_pools,
    require_idle_project,
    resume_existing_run,
)
from grove.runtime._engine_reconcile import (
    phase1_reconcile,
    update_post_advance_stall,
    wakeup_stalled_run_if_due,
)
from grove.runtime._engine_watch import WatchRequest, wait_for_change, watch_subprocess_locked
from grove.runtime._wiring import (
    clear_hook_bindings,
    default_exporter,
    default_panel_validator,
    refresh_method_agents,
)
from grove.runtime.budget import BudgetTracker
from grove.runtime.engine_mark import engine_of, note_engine, read_engine_mark, restore_engine_mark
from grove.runtime.guard import WorkspaceGuard
from grove.runtime.jobs import ProcessSupervisor
from grove.runtime.loader import (
    LoadedMethod,
    ProjectConfig,
    load_method,
    load_project_config,
    parse_method_manifest,
    resolve_method_dir,
)
from grove.runtime.locks import HeldLock, project_lock, run_lock, run_lock_path
from grove.runtime.resources import ResourcePool
from grove.runtime.store import SQLiteStore, write_text_atomic
from grove.runtime.workspace import WorkspaceManager
from grove.spec import (
    DEFAULT_WATCH_TIMEOUT_SECONDS,
    GUARD_SENTINEL_NAME,
    RESUMABLE_RUN_STATUSES,
    TERMINAL_RUN_STATUSES,
    EventKind,
    RunStatus,
)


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

    @property
    def supervisor(self) -> ProcessSupervisorProtocol:
        if self._supervisor is None:
            self._supervisor = ProcessSupervisor()
        return self._supervisor

    @property
    def budget(self) -> BudgetTrackerProtocol:
        if self._budget is None:
            self._budget = BudgetTracker()
        return self._budget

    @property
    def workspace(self) -> WorkspaceManagerProtocol:
        if self._workspace is None:
            self._workspace = WorkspaceManager()
        return self._workspace

    @property
    def guard(self) -> GuardProtocol:
        if self._guard is None:
            self._guard = WorkspaceGuard()
        return self._guard

    @property
    def panel_validator(self) -> PanelValidatorProtocol:
        if self._panel_validator is None:
            self._panel_validator = default_panel_validator()
        return self._panel_validator

    @property
    def exporter(self) -> WebExporterProtocol:
        if self._exporter is None:
            self._exporter = default_exporter()
        return self._exporter

    def _make_resource_pool(self, store: SQLiteStore, pool_configs: Mapping[str, Any]) -> ResourcePoolProtocol:
        return ResourcePool(store, pool_configs)

    @property
    def runs_root(self) -> Path:
        return self.project_dir / ".grove" / "runs"

    def run_dir(self, run_id: str) -> Path:
        return self.runs_root / run_id

    def _open_store(self, run_id: str) -> SQLiteStore:
        db_file = self.run_dir(run_id) / "grove.db"
        if not db_file.is_file():
            raise FileNotFoundError(f"Run {run_id!r} not found at {db_file}")
        return SQLiteStore(db_file)

    def _mint_run_id(self) -> str:
        stamp = datetime.now(UTC).strftime("%Y%m%d-%H%M%S")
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
            raise ValueError(f"Multiple active runs found ({[rid for _, rid in active_ids]}); specify run_id")
        if all_ids and (allow_terminal or not active_ids):
            all_ids.sort(reverse=True)
            return all_ids[0][1]
        raise ValueError(f"No valid Grove runs found under {self.runs_root}")

    def _read_stall_state(self, rdir: Path) -> dict[str, Any]:
        return read_stall_state(rdir)

    def _write_stall_state(self, rdir: Path, *, retries: int, wake_at: float | None, delay: float = 0.0) -> None:
        write_stall_state(rdir, retries=retries, wake_at=wake_at, delay=delay)

    def _force_stall_wakeup_for_test(self, run_id: str) -> None:
        rdir = self.run_dir(run_id)
        cur = read_stall_state(rdir)
        write_stall_state(
            rdir,
            retries=int(cur.get("retries", 1)),
            wake_at=0.0,
            delay=float(cur.get("delay", 60.0)),
        )

    def _append_run_logs(self, rdir: Path, seq: int, lines: Sequence[str]) -> None:
        append_run_logs(rdir, seq, lines)

    def _sync_registry(self, run: RunRow, cfg: Mapping[str, Any]) -> None:
        sync_project_registry(self.project_dir, run, cfg)

    def advance(self, run_id: str) -> RunRow:
        """Execute the 3-phase ``Reconcile -> Deliver -> Launch`` loop for ``run_id`` under the run lock."""
        rdir = self.run_dir(run_id)
        if not (rdir / "grove.db").is_file():
            raise FileNotFoundError(f"Run {run_id!r} not found at {rdir / 'grove.db'}")
        with run_lock(rdir):
            return self._advance_locked(run_id)

    def _advance_locked(self, run_id: str) -> RunRow:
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

            if run.status is RunStatus.STALLED:
                wakeup_stalled_run_if_due(store, run_id, rdir, time.time())

            for _ in range(4):
                self._phase1_reconcile(store, resource_pool, run_id)
                self._phase2_deliver(store, resource_pool, run_id, rdir, loaded, cfg)
                if not self._phase3_launch(store, resource_pool, run_id, rdir, loaded, cfg):
                    break

            run = store.get_run(run_id)
            assert run is not None
            update_post_advance_stall(store, run, rdir)
            self._prune_worktrees_safely(store, run_id)
            final_run = store.get_run(run_id)
            assert final_run is not None
            self._sync_registry(final_run, cfg)
            if final_run.status in TERMINAL_RUN_STATUSES:
                self._release_guard_sentinel()
            else:
                self._set_guard_sentinel(True, run_id)
            return final_run

    @staticmethod
    def _wake(run_dir: Path) -> None:
        cond = _run_condition(run_dir)
        with cond:
            cond.notify_all()

    def _load_run_method(self, run: RunRow) -> LoadedMethod:
        if run.method_dir and (Path(run.method_dir) / "method.yml").is_file():
            return load_method(self.project_dir, run.method_dir)
        return load_method(self.project_dir, run.method_name or run.method_dir)

    def _refresh_declared_pools(self, run_cfg: dict[str, Any], *, method_dir: str, method_name: str = "") -> bool:
        return refresh_declared_pools(self.project_dir, run_cfg, method_dir=method_dir, method_name=method_name)

    def _set_guard_sentinel(self, active: bool, run_id: str | None = None) -> None:
        marker = self.project_dir / ".grove" / GUARD_SENTINEL_NAME
        with contextlib.suppress(OSError):
            if active:
                marker.parent.mkdir(parents=True, exist_ok=True)
                if not marker.exists():
                    write_text_atomic(marker, f"{run_id or ''}\n")
            elif marker.is_file():
                marker.unlink()

    def _release_guard_sentinel(self) -> None:
        from grove.runtime.driver import clear_driver_state

        marker = self.project_dir / ".grove" / GUARD_SENTINEL_NAME
        if marker.is_file() and not self._list_resumable_runs():
            self._set_guard_sentinel(False)
            clear_driver_state(self.project_dir)

    def _list_resumable_runs(self) -> list[RunRow]:
        return list_resumable_runs(self.runs_root)

    def _phase1_reconcile(self, store: SQLiteStore, resource_pool: ResourcePoolProtocol, run_id: str) -> None:
        phase1_reconcile(
            self.supervisor,
            store,
            resource_pool,
            run_id,
            run_dir=self.run_dir(run_id),
            project_dir=self.project_dir,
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
        return build_sdk_event(store, run_id, rdir, kind, task_id, payload)

    def _compute_and_apply_metrics(self, store: SQLiteStore, run: RunRow, now: float) -> FourDimMetrics:
        return compute_and_apply_metrics(self.budget, store, run, now)

    def _phase2_deliver(
        self,
        store: SQLiteStore,
        resource_pool: ResourcePoolProtocol,
        run_id: str,
        rdir: Path,
        loaded: LoadedMethod,
        cfg: Mapping[str, Any],
    ) -> None:
        phase2_deliver(DeliverScope(self, store, resource_pool, run_id, rdir, loaded, cfg))

    def _phase3_launch(
        self,
        store: SQLiteStore,
        resource_pool: ResourcePoolProtocol,
        run_id: str,
        rdir: Path,
        loaded: LoadedMethod,
        cfg: Mapping[str, Any],
    ) -> bool:
        del rdir
        return phase3_launch(self, store, resource_pool, run_id, loaded, cfg)

    def _prune_worktrees_safely(self, store: SQLiteStore, run_id: str) -> None:
        prune_worktrees_safely(self.workspace, self.project_dir, store, run_id)

    def _require_idle_project(self) -> None:
        require_idle_project(self)

    def list_methods(self) -> dict[str, Any]:
        return list_methods(self)

    def prepare(self, method: str | None = None) -> dict[str, Any]:
        return prepare_method(self, method)

    def start_or_resume(self, run_id: str | None = None) -> dict[str, Any]:
        from grove.runtime.driver import bump_driver_progress, clear_driver_state

        if run_id is not None and run_id.strip():
            target = run_id.strip()
            with run_lock(self.run_dir(target)):
                note_engine(self.run_dir(target))
                res = self._resume_existing_run(target)
            bump_driver_progress(self.project_dir, str(res.get("run_id") or target))
            return res
        clear_driver_state(self.project_dir)
        res = self._start_new_run()
        if res.get("run_id"):
            started = self.run_dir(str(res["run_id"]))
            with run_lock(started):
                note_engine(started)
            bump_driver_progress(self.project_dir, str(res["run_id"]))
        return res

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
        return create_run_locked(self, proj_cfg, loaded, resolved_inputs)

    def _resume_existing_run(self, run_id: str) -> dict[str, Any]:
        return resume_existing_run(self, run_id)

    def _drop_hook_bindings(self, **scope: str) -> None:
        clear_hook_bindings(self.project_dir, **scope)

    def _method_agent_files(self, method_dir: str, method_name: str = "") -> list[Path]:
        candidates: list[Path] = []
        if method_dir:
            candidates.append(Path(method_dir))
        if method_name:
            with contextlib.suppress(Exception):
                candidates.append(resolve_method_dir(self.project_dir, method_name))
        for cand in candidates:
            with contextlib.suppress(Exception):
                if (cand / "method.yml").is_file():
                    return [Path(agent_src) for agent_src in parse_method_manifest(cand)["agent_files"]]
        return []

    def _refresh_agents(self, method_name: str, agent_files: Sequence[Path]) -> AgentRefreshResult:
        try:
            return refresh_method_agents(self.project_dir, method_name, agent_files)
        except Exception as exc:
            raise ValueError(f"Cannot compile the role files of method {method_name!r}: {exc}") from exc

    @staticmethod
    def _start_result(updated: RunRow, refresh: AgentRefreshResult, notes: Sequence[str] = ()) -> dict[str, Any]:
        return format_start_result(updated, refresh, notes)

    def next_step(self, run_id: str | None = None, *, exited: Sequence[str] = ()) -> dict[str, Any]:
        target_id = self._resolve_target_run_id(run_id)
        rdir = self.run_dir(target_id)
        with run_lock(rdir):
            note_engine(rdir)
            try:
                return self._next_step_locked(target_id, exited=tuple(exited or ()))
            finally:
                self._wake(rdir)

    def _next_step_locked(self, target_id: str, *, exited: Sequence[str] = ()) -> dict[str, Any]:
        return next_step_locked(self, target_id, exited=exited)

    def complete_task(
        self,
        run_id: str,
        task_id: str,
        dispatch: int,
        *,
        status: str = "ok",
        summary: str = "",
    ) -> dict[str, Any]:
        rdir = self.run_dir(run_id)
        with run_lock(rdir):
            note_engine(rdir)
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
        return complete_task_locked(self, run_id, task_id, dispatch, status=status, summary=summary)

    def wait_for_change(self, run_id: str, *, seconds: int | float | None = None) -> dict[str, Any]:
        rdir = self.run_dir(run_id)
        with run_lock(rdir):
            prev_mark = read_engine_mark(rdir)
            prev_alive = engine_of(rdir)["alive"] is True
            note_engine(rdir)
        try:
            return wait_for_change(self, run_id, seconds=seconds)
        finally:
            if prev_alive and prev_mark is not None and prev_mark.get("pid") != os.getpid():
                with run_lock(rdir):
                    cur_mark = read_engine_mark(rdir)
                    if cur_mark is not None and cur_mark.get("pid") == os.getpid():
                        restore_engine_mark(rdir, prev_mark)

    def watch_subprocess(self, run_id: str, task_id: str, **kwargs: Any) -> dict[str, Any]:
        rdir = self.run_dir(run_id)
        with HeldLock(run_lock_path(rdir)) as held:
            note_engine(rdir)
            try:
                return self._watch_subprocess_locked(run_id, task_id, held=held, **kwargs)
            finally:
                self._wake(rdir)

    def _watch_subprocess_locked(self, run_id: str, task_id: str, **kwargs: Any) -> dict[str, Any]:
        held = kwargs.pop("held")
        timeout = kwargs.pop("timeout", DEFAULT_WATCH_TIMEOUT_SECONDS)
        req = WatchRequest(run_id=run_id, task_id=task_id, held=held, timeout=timeout, **kwargs)
        return watch_subprocess_locked(self, req)

    def add_note(self, run_id: str, text: str) -> dict[str, Any]:
        rdir = self.run_dir(run_id)
        with run_lock(rdir):
            try:
                return self._add_note_locked(run_id, text)
            finally:
                self._wake(rdir)

    def _add_note_locked(self, run_id: str, text: str) -> dict[str, Any]:
        return add_note_locked(self, run_id, text)

    def get_status(self, run_id: str | None = None) -> dict[str, Any]:
        target_id = self._resolve_target_run_id(run_id, allow_terminal=True)
        rdir = self.run_dir(target_id)
        if not (rdir / "grove.db").is_file():
            raise FileNotFoundError(f"Run {target_id!r} not found at {rdir / 'grove.db'}")
        with run_lock(rdir):
            return self._get_status_locked(target_id)

    def _get_status_locked(self, target_id: str) -> dict[str, Any]:
        return get_status_locked(self, target_id)

    def control_run(self, run_id: str, *, action: str = "stop", jobs: str = "kill") -> dict[str, Any]:
        if action not in ("stop", "yield"):
            raise ValueError(f"Unsupported control action {action!r}; supported: 'stop', 'yield'")
        if jobs not in ("wait", "kill"):
            raise ValueError(f"jobs policy must be 'wait' or 'kill', got {jobs!r}")
        rdir = self.run_dir(run_id)
        with run_lock(rdir):
            try:
                return self._control_run_locked(run_id, action=action, jobs=jobs)
            finally:
                self._wake(rdir)

    def _control_run_locked(self, run_id: str, *, action: str, jobs: str) -> dict[str, Any]:
        return control_run_locked(self, run_id, action=action, jobs=jobs)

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
        req = ApplyRequest(
            run_id=run_id,
            task_id=task_id,
            branch=branch,
            patch_out=patch_out,
            in_place=in_place,
            force=force,
            checkout=checkout,
        )
        return apply_task_snapshot(self, req)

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
        req = ApplyRequest(patch_out=patch_out, in_place=in_place, force=force)
        return apply_deliverable_task(self.project_dir, run_row, task_row, rdir, req)


__all__ = [
    "DEFAULT_GIT_EXCLUDES",
    "GUARD_SENTINEL_NAME",
    "STALL_BACKOFF_SCHEDULE",
    "WAITER_IDLE_RECONCILE_SECONDS",
    "ActiveRunExistsError",
    "RuntimeEngine",
    "_DeliveryContext",
    "_MethodExecutionFailure",
    "_StoreCommitQuery",
    "_StoreTaskQuery",
    "_format_apply_command",
    "_is_git_repo",
    "_run_condition",
    "_task_row_to_commit_info",
    "_task_row_to_view",
    "start_error_payload",
]
