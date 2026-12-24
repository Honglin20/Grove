"""Red-Green-Refactor TDD suite for Grove core-engine runtime modules.

Covers:
- grove.runtime.store.SQLiteStore (WAL, BEGIN IMMEDIATE, 6 canonical tables, single-copy state_json +
  sparse checkpoints, atomic views/config/registry)
- grove.runtime.loader (LoadedMethod, load_method via spec_from_file_location with relative imports,
  schema/input validation, env templates)
- grove.runtime.orders, grove.runtime.notes, grove.runtime.schedule (Spec 3.4 order.md + dispatch archive +
  active watch recovery hint, max_parallel, waiter singleton lease, 0s abnormal-exit reclaim up to 2 retries,
  grove_done deliverable & active-watch validation)
- grove.runtime.run.RuntimeEngine (3-phase Reconcile -> Deliver -> Launch, TaskRow flipped before on_event,
  deterministic ctx.rng, BaseException/SystemExit rollback -> attention, stalled exponential backoff,
  Layer-2 guard violation, resource contention queueing, all 9 high-level operations)
"""

from __future__ import annotations

import json
import os
import time
from collections.abc import Mapping, Sequence
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest

from grove.runtime._contracts import (
    BudgetTrackerProtocol,
    CommitSnapshot,
    DispatchRow,
    FourDimMetrics,
    GuardProtocol,
    JobRow,
    LeaseRow,
    PanelValidationIssue,
    PanelValidatorProtocol,
    ProcessSupervisorProtocol,
    RunRow,
    TaskRow,
    WatchOutcome,
    WatchSpec,
    WebExporterProtocol,
    WorkdirSpec,
    WorkspaceManagerProtocol,
)
from grove.spec import (
    ACTIVE_JOB_STATUSES,
    SPARSE_STATE_CHECKPOINT_INTERVAL,
    DispatchStatus,
    EventKind,
    FailReason,
    JobStatus,
    NotesPolicy,
    RunStatus,
    TaskKind,
    TaskStatus,
    WatchEventKind,
    parse_duration_seconds,
    resolve_grove_home,
)


@pytest.fixture(autouse=True)
def _hermetic_grove_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Any:
    """Guarantee every test uses an isolated temporary GROVE_HOME (never ~/.grove) and reaps any web daemon."""
    import signal

    isolated = tmp_path / "grove_home"
    monkeypatch.setenv("GROVE_HOME", str(isolated))
    yield isolated

    web_meta = isolated / "web.json"
    if web_meta.is_file():
        try:
            pid = int(json.loads(web_meta.read_text(encoding="utf-8")).get("pid") or 0)
            if pid > 0:
                os.kill(pid, signal.SIGTERM)
        except Exception:
            pass


# ---------------------------------------------------------------------------
# Protocol-Compliant Deterministic Fakes for Isolated Unit & Edge-Case Tests
# ---------------------------------------------------------------------------


class FakeProcessSupervisor(ProcessSupervisorProtocol):
    """Deterministic in-memory process supervisor implementing ProcessSupervisorProtocol."""

    def __init__(self) -> None:
        self.jobs: dict[str, JobRow] = {}
        self.spawn_calls: list[dict[str, Any]] = []
        self.terminated_ids: list[str] = []
        self.next_watch_outcomes: dict[str, list[WatchOutcome]] = {}
        self._pid_counter = 10000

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
    ) -> JobRow:
        self._pid_counter += 1
        now = time.time()
        log_path.parent.mkdir(parents=True, exist_ok=True)
        if not log_path.exists():
            log_path.write_text("", encoding="utf-8")
        self.spawn_calls.append(
            {
                "job_id": job_id,
                "run_id": run_id,
                "task_id": task_id,
                "argv": list(argv),
                "cwd": Path(cwd),
                "env": dict(env),
                "watch": watch,
                "timeout_seconds": timeout_seconds,
            }
        )
        row = JobRow(
            job_id=job_id,
            run_id=run_id,
            task_id=task_id,
            status=JobStatus.RUNNING,
            argv_json=json.dumps(list(argv)),
            cwd=str(cwd),
            env_json=json.dumps(dict(env)),
            watch_json=json.dumps(watch.to_dict()) if watch is not None else None,
            pid=self._pid_counter,
            pgid=self._pid_counter,
            proc_create_time=now,
            log_path=str(log_path),
            hb_path=str(hb_path),
            exit_path=str(exit_path),
            output_json_path=str(output_json_path),
            timeout_seconds=timeout_seconds,
            started_at=now,
            heartbeat_at=now,
        )
        self.jobs[job_id] = row
        return row

    def complete_script_job(
        self,
        job_id: str,
        *,
        exit_code: int = 0,
        output: Mapping[str, Any] | None = None,
        term_reason: FailReason | None = None,
        matched_line: str | None = None,
    ) -> None:
        cur = self.jobs[job_id]
        now = time.time()
        status = (
            JobStatus.EXITED
            if (exit_code == 0 and term_reason is None)
            else (JobStatus.KILLED if term_reason == FailReason.KILLED else JobStatus.FAILED)
        )
        self.jobs[job_id] = replace(
            cur,
            status=status,
            exit_code=exit_code,
            term_reason=term_reason,
            matched_line=matched_line,
            output_json=json.dumps(dict(output or {})),
            finished_at=now,
        )

    def inspect_job(self, job: JobRow) -> JobRow:
        if job.job_id in self.jobs:
            stored = self.jobs[job.job_id]
            return replace(
                job,
                status=stored.status,
                exit_code=stored.exit_code,
                term_reason=stored.term_reason,
                matched_line=stored.matched_line,
                output_json=stored.output_json,
                finished_at=stored.finished_at,
                heartbeat_at=stored.heartbeat_at,
                pid=stored.pid,
                pgid=stored.pgid,
            )
        return job

    def terminate_job(self, job: JobRow, *, grace_seconds: float = 3.0) -> None:
        self.terminated_ids.append(job.job_id)
        now = time.time()
        if job.job_id in self.jobs:
            self.jobs[job.job_id] = replace(
                self.jobs[job.job_id],
                status=JobStatus.KILLED,
                term_reason=FailReason.KILLED,
                exit_code=-9,
                finished_at=now,
            )

    def watch_job(
        self,
        job: JobRow,
        *,
        from_offset: int = 0,
        watch: WatchSpec | None = None,
        window_seconds: float = 600.0,
    ) -> WatchOutcome:
        queued = self.next_watch_outcomes.get(job.job_id)
        if queued:
            outcome = queued.pop(0)
            if outcome.terminal and job.job_id in self.jobs:
                self.jobs[job.job_id] = replace(
                    self.jobs[job.job_id],
                    status=JobStatus.EXITED if outcome.exit_code == 0 else JobStatus.FAILED,
                    exit_code=outcome.exit_code if outcome.exit_code is not None else 0,
                    finished_at=time.time(),
                )
            return outcome
        cur = self.jobs.get(job.job_id, job)
        log_text = (
            Path(cur.log_path).read_text(encoding="utf-8") if cur.log_path and Path(cur.log_path).exists() else ""
        )
        encoded = log_text.encode("utf-8")
        tail = encoded[from_offset:].decode("utf-8", errors="replace")
        if cur.status not in ACTIVE_JOB_STATUSES:
            return WatchOutcome(
                job_id=job.job_id,
                event=WatchEventKind.EXITED,
                terminal=True,
                next_offset=len(encoded),
                log_tail=tail,
                exit_code=cur.exit_code if cur.exit_code is not None else 0,
            )
        return WatchOutcome(
            job_id=job.job_id,
            event=WatchEventKind.WINDOW_TIMEOUT,
            terminal=False,
            next_offset=len(encoded),
            log_tail=tail,
        )


class FakeBudgetTracker(BudgetTrackerProtocol):
    def compute_metrics(
        self,
        *,
        created_at: float,
        now: float,
        dispatches: Sequence[DispatchRow],
        jobs: Sequence[JobRow],
        leases: Sequence[LeaseRow],
    ) -> FourDimMetrics:
        wall = max(0.0, now - created_at)
        intervals: list[tuple[float, float]] = []
        agent_sec = 0.0
        for d in dispatches:
            end = d.finished_at if d.finished_at is not None else now
            if end > d.started_at:
                intervals.append((d.started_at, end))
                agent_sec += end - d.started_at
        for j in jobs:
            end = j.finished_at if j.finished_at is not None else now
            if end > j.started_at:
                intervals.append((j.started_at, end))
        intervals.sort()
        merged: list[tuple[float, float]] = []
        for s_t, e_t in intervals:
            if not merged or s_t > merged[-1][1]:
                merged.append((s_t, e_t))
            else:
                merged[-1] = (merged[-1][0], max(merged[-1][1], e_t))
        active = sum(e_t - s_t for s_t, e_t in merged)
        res_sec: dict[str, float] = {}
        for lease in leases:
            l_end = lease.released_at if lease.released_at is not None else now
            if l_end > lease.acquired_at:
                res_sec[lease.pool_name] = res_sec.get(lease.pool_name, 0.0) + (l_end - lease.acquired_at)
        return FourDimMetrics(
            wall_seconds=wall,
            active_seconds=active,
            agent_seconds=agent_sec,
            resource_seconds=res_sec,
        )

    def exceeded_reason(
        self,
        *,
        metrics: FourDimMetrics,
        total_tasks: int,
        budget_config: Mapping[str, Any],
    ) -> str | None:
        if (
            "tasks" in budget_config
            and budget_config["tasks"] is not None
            and total_tasks > int(budget_config["tasks"])
        ):
            return "tasks"
        if (
            "walltime" in budget_config
            and budget_config["walltime"] is not None
            and metrics.wall_seconds >= parse_duration_seconds(budget_config["walltime"])
        ):
            return "walltime"
        if (
            "active_time" in budget_config
            and budget_config["active_time"] is not None
            and metrics.active_seconds >= parse_duration_seconds(budget_config["active_time"])
        ):
            return "active_time"
        return None


class FakeWorkspaceManager(WorkspaceManagerProtocol):
    def __init__(self) -> None:
        self.pruned: list[frozenset[str]] = []
        self.applied: list[dict[str, Any]] = []
        self._commit_seq = 0

    def ensure_git_exclude(self, project_dir: Path, entries: Sequence[str]) -> tuple[str, ...]:
        git_info = project_dir / ".git" / "info"
        if git_info.is_dir():
            excl = git_info / "exclude"
            existing = excl.read_text(encoding="utf-8") if excl.exists() else ""
            added = []
            for e in entries:
                if e not in existing.splitlines():
                    existing += f"{e}\n"
                    added.append(e)
            excl.write_text(existing, encoding="utf-8")
            return tuple(added)
        return ()

    def capture_root_snapshot(self, project_dir: Path, run_id: str) -> str:
        return "rootsha0000001"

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
    ) -> Path:
        wt = project_dir / ".grove" / "wt" / run_id / task_id
        wt.mkdir(parents=True, exist_ok=True)
        for src_item in project_dir.iterdir():
            if src_item.name in (".grove", ".git") or not src_item.is_file():
                continue
            (wt / src_item.name).write_text(src_item.read_text(encoding="utf-8"), encoding="utf-8")
        return wt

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
    ) -> CommitSnapshot:
        self._commit_seq += 1
        head = f"commitsha{self._commit_seq:06d}"
        patch_out_path.parent.mkdir(parents=True, exist_ok=True)
        patch_out_path.write_text("--- a/file.py\n+++ b/file.py\n@@ -1 +1 @@\n-x=1\n+x=2\n", encoding="utf-8")
        changed = tuple(sorted(p.name for p in worktree_path.iterdir() if p.is_file()))
        return CommitSnapshot(
            run_id=run_id,
            task_id=task_id,
            ref_name=f"refs/grove/{run_id}/{task_id}",
            base_commit=base_commit,
            head_commit=head,
            parent_task_id=parent_task_id,
            ref_task_ids=tuple(ref_task_ids),
            changed_files=changed,
            diff_stat=f"{len(changed)} files changed",
            patch_path=patch_out_path,
        )

    def prune_unreferenced(
        self,
        *,
        project_dir: Path,
        run_id: str,
        referenced_task_ids: frozenset[str],
    ) -> list[str]:
        self.pruned.append(referenced_task_ids)
        wt_root = project_dir / ".grove" / "wt" / run_id
        removed: list[str] = []
        if wt_root.is_dir():
            removed.extend(
                child.name for child in list(wt_root.iterdir()) if child.name not in referenced_task_ids
            )
        return removed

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
        self.applied.append(
            {
                "run_id": run_id,
                "task_id": task_id,
                "branch": branch,
                "patch_out": patch_out,
                "in_place": in_place,
                "force": force,
                "checkout": checkout,
            }
        )
        if patch_out is not None:
            patch_out.write_text("diff --git a/f b/f\n", encoding="utf-8")
            return patch_out
        return branch or f"refs/grove/{run_id}/{task_id}"


class FakeGuard(GuardProtocol):
    def __init__(self) -> None:
        self.tampered_worktrees: dict[Path, tuple[str, ...]] = {}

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
        target = str(tool_input.get("file_path") or tool_input.get("path") or tool_input.get("command") or "")
        for hp in hidden_paths:
            if hp and hp in target:
                return (False, f"Access to hidden path {hp!r} is forbidden")
        if tool_name.lower() in ("write", "edit") and target:
            resolved = Path(target).resolve()
            for pp in protected_paths:
                if resolved == (project_dir / pp).resolve():
                    return (False, f"Write to protected path {pp!r} is forbidden")
            if not any(resolved == d.resolve() or resolved.is_relative_to(d.resolve()) for d in allowed_write_dirs):
                return (False, f"Write outside allowed task directories: {target}")
        return (True, "")

    def verify_and_restore_protected_paths(
        self,
        *,
        worktree_path: Path,
        base_commit: str,
        protected_paths: Sequence[str],
    ) -> tuple[bool, tuple[str, ...]]:
        resolved = worktree_path.resolve()
        if resolved in self.tampered_worktrees:
            return (False, self.tampered_worktrees[resolved])
        return (True, ())


class FakePanelValidator(PanelValidatorProtocol):
    def validate_panels(
        self, panels: Sequence[Mapping[str, Any]]
    ) -> tuple[list[dict[str, Any]], list[PanelValidationIssue]]:
        valid: list[dict[str, Any]] = []
        issues: list[PanelValidationIssue] = []
        seen_ids: set[str] = set()
        for idx, panel in enumerate(panels):
            pid = panel.get("id")
            ptype = panel.get("type")
            if not isinstance(pid, str) or not pid or pid in seen_ids:
                issues.append(
                    PanelValidationIssue(
                        panel_index=idx,
                        panel_id=pid if isinstance(pid, str) else None,
                        panel_type=ptype if isinstance(ptype, str) else None,
                        field="id",
                        reason="missing or duplicate id",
                    )
                )
                continue
            if not isinstance(ptype, str) or "data" not in panel or not isinstance(panel["data"], Mapping):
                issues.append(
                    PanelValidationIssue(
                        panel_index=idx,
                        panel_id=pid,
                        panel_type=ptype if isinstance(ptype, str) else None,
                        field="data",
                        reason="missing type or data mapping",
                    )
                )
                continue
            seen_ids.add(pid)
            valid.append(dict(panel))
        return (valid, issues)


class FakeExporter(WebExporterProtocol):
    def __init__(self) -> None:
        self.exported_dirs: list[Path] = []
        self.server_requests: list[str | None] = []

    def export_run_archive(self, run_dir: Path) -> Path:
        self.exported_dirs.append(run_dir)
        out_html = run_dir / "run-page.html"
        out_html.write_text("<html>archive</html>", encoding="utf-8")
        (run_dir / "summary.md").write_text("# Summary\n", encoding="utf-8")
        (run_dir / "summary.json").write_text('{"ok": true}\n', encoding="utf-8")
        return out_html

    def ensure_server(
        self,
        *,
        project_dir: Path,
        host: str = "127.0.0.1",
        port: int = 0,
        run_id: str | None = None,
    ) -> str:
        self.server_requests.append(run_id)
        return "http://127.0.0.1:18765"


# ---------------------------------------------------------------------------
# Helper to Scaffold Synthetic Test Method Packages (Zero Forbidden Words)
# ---------------------------------------------------------------------------


def _write_test_method(
    methods_root: Path,
    name: str,
    *,
    flow_code: str,
    helper_code: str | None = None,
    notes: str = "accept",
    spec_ver: str = "3.1",
    inputs_yaml: str = "",
    env_yaml: str = "",
) -> Path:
    mdir = methods_root / name
    (mdir / "agents").mkdir(parents=True, exist_ok=True)
    yml_lines = [
        f"name: {name}",
        f'spec: "{spec_ver}"',
        f"description: Synthetic test method {name}",
        f"notes: {notes}",
        "entry: flow.py:SampleFlow",
    ]
    if env_yaml:
        yml_lines.append("env:")
        yml_lines.extend(f"  {line}" for line in env_yaml.strip().splitlines())
    if inputs_yaml:
        yml_lines.append("inputs:")
        yml_lines.extend(f"  {line}" for line in inputs_yaml.strip().splitlines())
    (mdir / "method.yml").write_text("\n".join(yml_lines) + "\n", encoding="utf-8")
    (mdir / "flow.py").write_text(flow_code, encoding="utf-8")
    if helper_code is not None:
        (mdir / "helper_util.py").write_text(helper_code, encoding="utf-8")
    (mdir / "agents" / "worker.md").write_text(
        "---\nname: worker\ndescription: Executes unit work orders\ntools: [read, write, edit, bash, glob, grep]\n"
        "---\nFollow the order carefully and invoke grove_done.\n",
        encoding="utf-8",
    )
    return mdir


# ---------------------------------------------------------------------------
# 1. SQLiteStore Tests (WAL, 6 Tables, Single-Copy State, Atomic JSON/Registry)
# ---------------------------------------------------------------------------


class TestSQLiteStore:
    def test_wal_mode_and_all_six_canonical_tables_roundtrip(self, tmp_path: Path) -> None:
        from grove.runtime.store import SQLiteStore

        db_path = tmp_path / "runs" / "r-001" / "grove.db"
        store = SQLiteStore(db_path)
        try:
            mode = store.conn.execute("PRAGMA journal_mode").fetchone()[0]
            assert str(mode).lower() == "wal"

            tables = {
                row[0]
                for row in store.conn.execute(
                    "SELECT name FROM sqlite_master WHERE type='table'"
                ).fetchall()
            }
            assert {"runs", "events", "tasks", "dispatches", "jobs", "leases"}.issubset(tables)

            now = 1700000000.0
            run = RunRow(
                run_id="r-001",
                method_name="alpha_flow",
                method_dir=str(tmp_path / "m"),
                project_dir=str(tmp_path),
                status=RunStatus.RUNNING,
                seed=42,
                created_at=now,
                updated_at=now,
            )
            with store.transaction():
                store.insert_run(run)
                ev1 = store.enqueue_event(
                    "r-001",
                    EventKind.STARTED,
                    payload={},
                    created_at=now,
                    idempotency_key="start:r-001",
                )
                # Duplicate idempotency_key returns existing event without inserting a second row
                ev1_dup = store.enqueue_event(
                    "r-001",
                    EventKind.STARTED,
                    payload={},
                    created_at=now + 1,
                    idempotency_key="start:r-001",
                )
                assert ev1.seq == ev1_dup.seq == 1

                t_row = TaskRow(
                    task_id="t-0001",
                    run_id="r-001",
                    name="step_a",
                    kind=TaskKind.AGENT,
                    status=TaskStatus.READY,
                    role="worker",
                    deliverables_json='["out.json"]',
                    created_event_seq=1,
                    created_at=now,
                )
                store.insert_task(t_row)

                d_row = DispatchRow(
                    run_id="r-001",
                    task_id="t-0001",
                    dispatch=1,
                    status=DispatchStatus.RUNNING,
                    order_path=".grove/runs/r-001/tasks/t-0001/order.md",
                    started_at=now,
                )
                store.insert_dispatch(d_row)

                j_row = JobRow(
                    job_id="j-0001",
                    run_id="r-001",
                    task_id="t-0001",
                    status=JobStatus.RUNNING,
                    argv_json='["python", "check.py"]',
                    cwd=str(tmp_path),
                    started_at=now,
                )
                store.insert_job(j_row)

                l_row = LeaseRow(
                    lease_id="lease-1",
                    run_id="r-001",
                    pool_name="slot_pool",
                    token="0",
                    holder_kind="job",
                    holder_id="j-0001",
                    acquired_at=now,
                )
                store.insert_lease(l_row)

            loaded_run = store.get_run("r-001")
            assert loaded_run is not None and loaded_run.seed == 42 and loaded_run.status is RunStatus.RUNNING
            assert len(store.list_undelivered_events("r-001")) == 1
            loaded_task = store.get_task("r-001", "t-0001")
            assert loaded_task is not None and loaded_task.kind is TaskKind.AGENT
            assert len(store.list_dispatches("r-001", task_id="t-0001")) == 1
            assert store.get_job("j-0001") is not None
            assert len(store.list_leases("r-001", active_only=True)) == 1
        finally:
            store.close()

    def test_single_copy_state_overwrite_and_sparse_200_checkpointing(self, tmp_path: Path) -> None:
        from grove.runtime.store import SQLiteStore

        store = SQLiteStore(tmp_path / "grove.db")
        try:
            store.insert_run(
                RunRow(
                    run_id="r-scale",
                    method_name="alpha_flow",
                    method_dir="/m",
                    project_dir=str(tmp_path),
                    status=RunStatus.RUNNING,
                    seed=7,
                )
            )
            total_events = SPARSE_STATE_CHECKPOINT_INTERVAL + 25
            for i in range(1, total_events + 1):
                ev = store.enqueue_event("r-scale", EventKind.NOTE, payload={"i": i})
                state_blob = json.dumps({"step": i, "buffer": "x" * 256})
                with store.transaction():
                    store.mark_event_delivered(
                        "r-scale",
                        ev.seq,
                        state_json=state_blob,
                        delivered_at=float(i),
                    )

            run = store.get_run("r-scale")
            assert run is not None
            assert run.event_cursor == total_events
            assert json.loads(run.state_json)["step"] == total_events

            rows = store.conn.execute(
                "SELECT seq, checkpoint_state_json FROM events ORDER BY seq ASC"
            ).fetchall()
            assert len(rows) == total_events
            non_null_seqs = [r["seq"] for r in rows if r["checkpoint_state_json"] is not None]
            assert non_null_seqs == [SPARSE_STATE_CHECKPOINT_INTERVAL]
        finally:
            store.close()

    def test_nested_transaction_savepoint_rollback_and_atomic_registry(self, tmp_path: Path) -> None:
        from grove.runtime.store import SQLiteStore, update_project_registry, write_json_atomic

        store = SQLiteStore(tmp_path / "grove.db")
        try:
            with store.transaction():
                store.insert_run(
                    RunRow(
                        run_id="r-tx",
                        method_name="alpha_flow",
                        method_dir="/m",
                        project_dir=str(tmp_path),
                        status=RunStatus.RUNNING,
                        seed=1,
                    )
                )
                with pytest.raises(RuntimeError, match="inner boom"), store.transaction():
                    store.enqueue_event("r-tx", EventKind.NOTE, payload={"bad": 1})
                    raise RuntimeError("inner boom")
            # Outer run committed, inner event rolled back!
            assert store.get_run("r-tx") is not None
            assert store.list_undelivered_events("r-tx") == []
        finally:
            store.close()

        views_path = tmp_path / "views.json"
        write_json_atomic(views_path, {"panels": [{"id": "p1"}], "issues": []})
        assert json.loads(views_path.read_text(encoding="utf-8"))["panels"][0]["id"] == "p1"

        proj_dir = tmp_path / "my_project"
        proj_dir.mkdir()
        reg_file = update_project_registry(proj_dir, latest_run_id="r-tx", updated_at=1234.5)
        assert reg_file.is_relative_to(resolve_grove_home())
        reg_data = json.loads(reg_file.read_text(encoding="utf-8"))
        assert reg_data["project_name"] == "my_project"
        assert reg_data["project_dir"] == str(proj_dir.resolve())
        assert reg_data["latest_run_id"] == "r-tx"


# ---------------------------------------------------------------------------
# 2. Method Loader, Package Relative Imports & Schema Validation Tests
# ---------------------------------------------------------------------------


class TestMethodLoader:
    def test_dynamic_package_loading_supports_relative_imports_and_isolation(self, tmp_path: Path) -> None:
        from grove.runtime.loader import load_method

        proj = tmp_path / "proj"
        methods_dir = proj / "methods"

        _write_test_method(
            methods_dir,
            "method_one",
            helper_code="TAG = 'from_one'\n",
            flow_code=(
                "from grove.api import Finish, Method\n"
                "from . import helper_util\n"
                "class SampleFlow(Method):\n"
                "    def on_event(self, ctx, event):\n"
                "        ctx.state['tag'] = helper_util.TAG\n"
                "        return [Finish('done', summary=helper_util.TAG)]\n"
            ),
            inputs_yaml=(
                "target:\n"
                "  type: string\n"
                "  ask: Target objective\n"
                "limit:\n"
                "  type: integer\n"
                "  default: 5\n"
                "mode:\n"
                "  type: string\n"
                "  default: fast\n"
                "  enum: [fast, thorough]\n"
            ),
            env_yaml=(
                'WORK_WORKSPACE: "{{ work.dir }}/sub"\n'
                'TARGET_LABEL: "{{ inputs.target }}"\n'
                'TASK_LOC: "{{ task.workdir }}/src"\n'
            ),
        )
        _write_test_method(
            methods_dir,
            "method_two",
            helper_code="TAG = 'from_two'\n",
            flow_code=(
                "from grove.api import Finish, Method\n"
                "from .helper_util import TAG\n"
                "class SampleFlow(Method):\n"
                "    def on_event(self, ctx, event):\n"
                "        return [Finish('done', summary=TAG)]\n"
            ),
        )

        m1 = load_method(proj, "method_one")
        m2 = load_method(proj, "method_two")

        assert m1.name == "method_one"
        assert m1.notes is NotesPolicy.ACCEPT
        assert len(m1.agent_files) == 1
        assert m2.name == "method_two"

        # Missing required 'ask' field raises descriptive ValueError
        with pytest.raises(ValueError, match="target"):
            m1.validate_inputs({})

        # Wrong type (bool for integer) or invalid enum rejected
        with pytest.raises((ValueError, TypeError), match="limit"):
            m1.validate_inputs({"target": "ok", "limit": True})
        with pytest.raises(ValueError, match="mode"):
            m1.validate_inputs({"target": "ok", "mode": "unknown"})
        with pytest.raises(ValueError, match=r"(?i)unknown"):
            m1.validate_inputs({"target": "ok", "undeclared_param": 1})

        resolved_inputs = m1.validate_inputs({"target": "minimize_latency"})
        assert resolved_inputs == {"target": "minimize_latency", "limit": 5, "mode": "fast"}

        rendered_env = m1.resolve_env(
            inputs=resolved_inputs,
            project_dir=proj,
            run_dir=proj / ".grove" / "runs" / "r1",
            work_dir=proj / ".grove" / "runs" / "r1" / "work",
            task_workdir=proj / ".grove" / "wt" / "r1" / "t1",
        )
        assert rendered_env["TARGET_LABEL"] == "minimize_latency"
        # The product renders {{ work.dir }} with the OS-native separator; normalize before
        # comparing so the assertion stays separator-insensitive.
        assert rendered_env["WORK_WORKSPACE"].replace("\\", "/").endswith("/work/sub")
        assert rendered_env["TASK_LOC"].replace("\\", "/").endswith("/t1/src")

    def test_incompatible_spec_version_rejected(self, tmp_path: Path) -> None:
        from grove.runtime.loader import load_method

        proj = tmp_path / "proj"
        _write_test_method(
            proj / "methods",
            "legacy_flow",
            spec_ver="2.0",
            flow_code=(
                "from grove.api import Finish, Method\n"
                "class SampleFlow(Method):\n"
                "    def on_event(self, ctx, event):\n"
                "        return [Finish()]\n"
            ),
        )
        with pytest.raises(ValueError, match="spec"):
            load_method(proj, "legacy_flow")


# ---------------------------------------------------------------------------
# 3. RuntimeEngine End-to-End State Machine, Edge Cases & Spec 3.1 Invariants
# ---------------------------------------------------------------------------


def _make_engine(proj: Path) -> tuple[Any, FakeProcessSupervisor, FakeWorkspaceManager, FakeGuard, FakeExporter]:
    from grove.runtime.run import RuntimeEngine

    sup = FakeProcessSupervisor()
    ws = FakeWorkspaceManager()
    guard = FakeGuard()
    exp = FakeExporter()
    engine = RuntimeEngine(
        proj,
        supervisor=sup,
        budget=FakeBudgetTracker(),
        workspace=ws,
        guard=guard,
        panel_validator=FakePanelValidator(),
        exporter=exp,
    )
    return engine, sup, ws, guard, exp


class TestRuntimeEngineLifecycle:
    def test_full_agent_and_script_lifecycle_and_task_flipped_before_on_event(self, tmp_path: Path) -> None:
        proj = tmp_path / "project"
        proj.mkdir()
        (proj / "app.py").write_text("VALUE = 1\n", encoding="utf-8")

        _write_test_method(
            proj / "methods",
            "pipe_flow",
            inputs_yaml="goal:\n  type: string\n  ask: Goal text\n",
            flow_code=(
                "from grove.api import Finish, Method, Note, Started, Task, TaskDone\n"
                "class SampleFlow(Method):\n"
                "    def on_event(self, ctx, event):\n"
                "        if isinstance(event, Started):\n"
                "            ctx.state['elapsed'] = ctx.wall_seconds\n"
                "            ctx.state['rng_first'] = ctx.rng.randint(1, 1000000)\n"
                "            ctx.headline('Started pipeline', notify=True)\n"
                "            issues = ctx.publish([\n"
                "                {'id': 's1', 'type': 'stats', 'data': {'items': "
                "[{'id': 'k', 'value': 1, 'pin': True}]}},\n"
                "                {'bad_panel_without_id': True},\n"
                "            ])\n"
                "            ctx.state['dropped_count'] = len(issues)\n"
                "            return [\n"
                "                Task(\n"
                "                    kind='agent',\n"
                "                    name='synthesize',\n"
                "                    role='worker',\n"
                "                    brief='Produce candidate.json',\n"
                "                    deliverables=['candidate.json'],\n"
                "                    workdir={'from': 'HEAD'},\n"
                "                )\n"
                "            ]\n"
                "        if isinstance(event, Note):\n"
                "            ctx.state.setdefault('notes', []).append(event.text)\n"
                "            return []\n"
                "        if isinstance(event, TaskDone) and event.task.name == 'synthesize':\n"
                "            # SPEC 3.1 INVARIANT: TaskRow.status MUST already be DONE inside on_event!\n"
                "            queried = ctx.tasks.get(event.task.id)\n"
                "            assert queried is not None and str(queried.status) == 'done'\n"
                "            payload = event.json('candidate.json')\n"
                "            ctx.state['candidate_val'] = payload['val']\n"
                "            ctx.state['commit_head'] = event.commit.head_commit if event.commit else None\n"
                "            return [\n"
                "                Task(\n"
                "                    kind='script',\n"
                "                    name='verify',\n"
                "                    argv=['python', 'verify.py', '--out', '$OUTPUT_JSON'],\n"
                "                    cwd=f'task:{event.task.id}',\n"
                "                )\n"
                "            ]\n"
                "        if isinstance(event, TaskDone) and event.task.name == 'verify':\n"
                "            queried_v = ctx.tasks.get(event.task.id)\n"
                "            assert queried_v is not None and str(queried_v.status) == 'done'\n"
                "            score = event.output_json.get('score', 0)\n"
                "            return [Finish('target_reached', summary=f'score={score}')]\n"
                "        return []\n"
                "    def on_finish(self, ctx, reason):\n"
                "        ctx.state['on_finish_called'] = reason\n"
                "        ctx.publish([{'id': 's1', 'type': 'stats', 'data': {'items': [{'id': 'k', 'value': 99}]}}])\n"
            ),
        )
        (proj / "grove.yml").write_text(
            "method: pipe_flow\nrun:\n  max_parallel: 2\n  seed: 12345\ninputs:\n  goal: Optimize latency\n",
            encoding="utf-8",
        )

        engine, sup, _ws, _guard, exp = _make_engine(proj)
        started = engine.start_or_resume()
        run_id = started["run_id"]
        assert started["status"] == "running"
        assert started["dashboard_url"] == "http://127.0.0.1:18765"

        run_dir = proj / ".grove" / "runs" / run_id
        views_data = json.loads((run_dir / "views.json").read_text(encoding="utf-8"))
        assert len(views_data["panels"]) == 1
        assert len(views_data["issues"]) == 1

        # Poll grove_next -> claims agent task t-0001 and emits throttled headline ONCE
        step1 = engine.next_step(run_id)
        assert step1["headline"] == "Started pipeline"
        assert step1["spawn_waiter"] is False
        assert len(step1["dispatch"]) == 1
        disp = step1["dispatch"][0]
        task_id = disp["task_id"]
        assert disp["role"] == "worker"

        # Second grove_next does NOT re-emit the already-notified headline
        step1_repeat = engine.next_step(run_id)
        assert "headline" not in step1_repeat
        assert step1_repeat["dispatch"] == []

        # Inspect order.md & dispatch archive
        order_file = proj / disp["order_path"]
        archive_file = run_dir / "tasks" / task_id / "orders" / "dispatch-1.md"
        assert order_file.exists() and archive_file.exists()
        order_text = order_file.read_text(encoding="utf-8")
        assert (
            f"run_id: {run_id} | task_id: {task_id} | dispatch: 1 | task_name: synthesize | role: worker"
            in order_text
        )
        assert "candidate.json" in order_text
        assert "grove_done" in order_text

        # Calling grove_done BEFORE writing deliverable fails without aborting task!
        with pytest.raises(ValueError, match=r"candidate.json"):
            engine.complete_task(run_id, task_id, 1, status="ok", summary="forgot file")

        # Empty 0-byte deliverable is also rejected!
        deliv_path = run_dir / "tasks" / task_id / "candidate.json"
        deliv_path.write_text("", encoding="utf-8")
        with pytest.raises(ValueError, match=r"candidate.json"):
            engine.complete_task(run_id, task_id, 1, status="ok", summary="empty file")

        # Write valid deliverable, plus inject a user Note
        deliv_path.write_text('{"val": 77}', encoding="utf-8")
        note_res = engine.add_note(run_id, "try extra cache")
        assert note_res["ok"] is True

        # Now grove_done succeeds, snapshots worktree, delivers TaskDone, and immediately spawns script 'verify'!
        done_res = engine.complete_task(run_id, task_id, 1, status="ok", summary="wrote candidate")
        assert done_res["ok"] is True
        assert len(sup.spawn_calls) == 1
        spawn_call = sup.spawn_calls[0]
        # $OUTPUT_JSON in argv was substituted with task output.json path!
        assert spawn_call["argv"][-1].endswith("output.json")
        assert "$OUTPUT_JSON" not in spawn_call["argv"][-1]
        assert spawn_call["cwd"] == (proj / ".grove" / "wt" / run_id / task_id)

        # Now background script is running -> grove_next acquires singleton waiter lease ONCE!
        step2 = engine.next_step(run_id)
        assert step2["spawn_waiter"] is True
        step2_dup = engine.next_step(run_id)
        assert step2_dup["spawn_waiter"] is False
        # If grove-waiter exits prematurely while script still runs, spawn_waiter becomes True again!
        step2_re = engine.next_step(run_id, exited=["grove-waiter"])
        assert step2_re["spawn_waiter"] is True

        # grove_wait times out cleanly with must_continue=True while script is still running
        wait_timeout = engine.wait_for_change(run_id, seconds=0.12)
        assert wait_timeout["changed"] is False
        assert wait_timeout["terminal"] is False
        assert wait_timeout["must_continue"] is True
        assert "grove_wait" in wait_timeout["instruction"]

        # Complete script job and verify grove_wait returns immediately with changed=True, terminal=True
        script_job_id = next(iter(sup.jobs.keys()))
        sup.complete_script_job(script_job_id, exit_code=0, output={"score": 95})
        wait_done = engine.wait_for_change(run_id, seconds=5)
        assert wait_done == {"changed": True, "terminal": True, "must_continue": False}

        # Run reached Finish -> exported archive, on_finish hook ran, resume rejected!
        final_next = engine.next_step(run_id)
        assert final_next["status"] == "finished"
        assert final_next["finished"]["reason"] == "target_reached"
        assert run_dir in exp.exported_dirs

        status_info = engine.get_status(run_id)
        assert status_info["status"] == "finished"
        assert status_info["state"]["on_finish_called"] == "target_reached"
        from grove.runtime.store import SQLiteStore

        with SQLiteStore(run_dir / "grove.db") as store:
            first = store.list_events(run_id)[0]
            assert status_info["state"]["elapsed"] == pytest.approx(first.delivered_at - first.created_at)
        assert status_info["state"]["notes"] == ["try extra cache"]
        assert status_info["state"]["commit_head"] is not None

        with pytest.raises(ValueError, match=r"(?i)terminal|cannot.*resume"):
            engine.start_or_resume(run_id)

    def test_abnormal_exit_requeue_watch_reattach_and_dangling_watch_gate(self, tmp_path: Path) -> None:
        proj = tmp_path / "project"
        proj.mkdir()
        _write_test_method(
            proj / "methods",
            "watch_flow",
            notes="reject",
            flow_code=(
                "from grove.api import Finish, Method, Started, Task, TaskDone, TaskFailed\n"
                "class SampleFlow(Method):\n"
                "    def on_event(self, ctx, event):\n"
                "        if isinstance(event, Started):\n"
                "            return [\n"
                "                Task(kind='agent', name=' step1 ', role='worker', deliverables=['res.json']),\n"
                "                Task(kind='agent', name='step2', role='worker', deliverables=['res.json']),\n"
                "                Task(kind='agent', name='step3', role='worker', deliverables=['res.json']),\n"
                "            ]\n"
                "        if isinstance(event, TaskFailed):\n"
                "            ctx.state['aborted_reason'] = str(event.error.reason)\n"
                "        return []\n"
            ),
        )
        # max_parallel=1 ensures only 1 business agent task is claimed at a time!
        (proj / "grove.yml").write_text("method: watch_flow\nrun:\n  max_parallel: 1\n", encoding="utf-8")

        engine, sup, _, _, _ = _make_engine(proj)
        run_id = engine.start_or_resume()["run_id"]
        run_dir = proj / ".grove" / "runs" / run_id

        # Method with notes: reject refuses grove_note
        with pytest.raises(ValueError, match="reject"):
            engine.add_note(run_id, "forbidden note")

        # Claim t-0001 (respecting max_parallel=1)
        s1 = engine.next_step(run_id)
        assert len(s1["dispatch"]) == 1
        t1 = s1["dispatch"][0]["task_id"]

        # Subagent spawns a detached child via grove_watch
        w_out = engine.watch_subprocess(
            run_id,
            t1,
            argv=["python", "long_probe.py"],
            timeout=1,
        )
        watch_job_id = w_out["job_id"]
        assert w_out["terminal"] is False
        assert w_out["must_continue"] is True

        # Write deliverable, then attempt grove_done WHILE watched job is still running -> REJECTED!
        (run_dir / "tasks" / t1 / "res.json").write_text('{"ok": 1}', encoding="utf-8")
        with pytest.raises(ValueError, match=watch_job_id):
            engine.complete_task(run_id, t1, 1, status="ok", summary="premature done")

        # Advance log offset via continuation watch
        Path(sup.jobs[watch_job_id].log_path).write_text("line1\nline2\n", encoding="utf-8")
        w_cont = engine.watch_subprocess(run_id, t1, job_id=watch_job_id, from_offset=0, timeout=1)
        assert w_cont["next_offset"] == len(b"line1\nline2\n")

        # Simulate subagent crash/turn-limit exit WITHOUT calling grove_done!
        # 1st abnormal exit -> re-queued (retry_count=1 -> dispatch=2),
        # and order.md includes watch_job_id & last_offset!
        s_re1 = engine.next_step(run_id, exited=[t1])
        assert len(s_re1["dispatch"]) == 1
        assert s_re1["dispatch"][0]["task_id"] == t1
        assert s_re1["dispatch"][0]["dispatch"] == 2
        order_2 = (proj / s_re1["dispatch"][0]["order_path"]).read_text(encoding="utf-8")
        assert watch_job_id in order_2
        assert str(w_cont["next_offset"]) in order_2
        assert (run_dir / "tasks" / t1 / "orders" / "dispatch-1.md").exists()
        assert (run_dir / "tasks" / t1 / "orders" / "dispatch-2.md").exists()

        # 2nd abnormal exit -> re-queued (retry_count=2 -> dispatch=3)
        s_re2 = engine.next_step(run_id, exited=[t1])
        assert len(s_re2["dispatch"]) == 1
        assert s_re2["dispatch"][0]["task_id"] == t1
        assert s_re2["dispatch"][0]["dispatch"] == 3

        # 3rd abnormal exit -> retry budget (2) exhausted!
        # Terminates leftover watch job and delivers TaskFailed(AGENT_ABORTED)!
        s_re3 = engine.next_step(run_id, exited=[t1])
        assert watch_job_id in sup.terminated_ids
        status_after = engine.get_status(run_id)
        assert status_after["state"]["aborted_reason"] == "agent_aborted"
        # Next task t-0002 is now claimed!
        assert len(s_re3["dispatch"]) == 1 and s_re3["dispatch"][0]["task_id"] == "t-0002"

        # Test explicit kill=True on grove_watch unblocks grove_done on t-0002
        t2 = s_re3["dispatch"][0]["task_id"]
        w2 = engine.watch_subprocess(run_id, t2, argv=["python", "hang.py"], timeout=1)
        kill_out = engine.watch_subprocess(run_id, t2, job_id=w2["job_id"], kill=True)
        assert kill_out["event"] == "killed"
        assert kill_out["terminal"] is True
        (run_dir / "tasks" / t2 / "res.json").write_text('{"ok": 2}', encoding="utf-8")
        done2 = engine.complete_task(run_id, t2, 1, status="ok", summary="cleaned up watch")
        assert done2["ok"] is True

    def test_on_event_base_exception_rollback_and_crash_replay_on_resume(self, tmp_path: Path) -> None:
        proj = tmp_path / "project"
        proj.mkdir()
        flag_file = tmp_path / "crash_switch.txt"
        flag_file.write_text("crash", encoding="utf-8")

        _write_test_method(
            proj / "methods",
            "crash_flow",
            flow_code=(
                "import sys\n"
                "from pathlib import Path\n"
                "from grove.api import Finish, Method, Note, Started\n"
                "class SampleFlow(Method):\n"
                "    def on_event(self, ctx, event):\n"
                "        if isinstance(event, Started):\n"
                "            ctx.state['counter'] = 1\n"
                "            return []\n"
                "        if isinstance(event, Note):\n"
                "            ctx.state['counter'] = 999\n"
                f"            if Path({str(flag_file)!r}).read_text().strip() == 'crash':\n"
                "                sys.exit('simulated SystemExit inside flow')\n"
                "            ctx.state['counter'] = 2\n"
                "            return [Finish('recovered', summary='replayed cleanly')]\n"
                "        return []\n"
            ),
        )
        (proj / "grove.yml").write_text("method: crash_flow\n", encoding="utf-8")

        engine, _, _, _, _ = _make_engine(proj)
        run_id = engine.start_or_resume()["run_id"]

        # Injecting Note triggers SystemExit inside on_event -> caught, rolled back, run enters ATTENTION!
        note_out = engine.add_note(run_id, "trigger crash")
        assert note_out["status"] == "attention"

        st = engine.get_status(run_id)
        assert st["status"] == "attention"
        assert "SystemExit" in (st["attention_message"] or "")
        # State mutation (counter=999) was rolled back!
        assert st["state"]["counter"] == 1

        # Fix the issue and resume -> undelivered Note event replays deterministically and finishes!
        flag_file.write_text("fixed", encoding="utf-8")
        resumed = engine.start_or_resume(run_id)
        assert resumed["status"] == "finished"
        st_final = engine.get_status(run_id)
        assert st_final["state"]["counter"] == 2
        assert st_final["finish_reason"] == "recovered"

    def test_layer2_guard_violation_and_resource_contention_and_control_stop(self, tmp_path: Path) -> None:
        proj = tmp_path / "project"
        proj.mkdir()
        (proj / "judge.py").write_text("SECRET = 42\n", encoding="utf-8")

        _write_test_method(
            proj / "methods",
            "guard_res_flow",
            flow_code=(
                "from grove.api import Method, Started, Task, TaskDone, TaskFailed\n"
                "class SampleFlow(Method):\n"
                "    def on_event(self, ctx, event):\n"
                "        if isinstance(event, Started):\n"
                "            return [\n"
                "                Task(kind='agent', name='edit_code', role='worker', workdir={'from': 'HEAD'}),\n"
                "                Task(kind='script', name='job_a', argv=['python', 'a.py'], resources={'slot': 1}),\n"
                "                Task(kind='script', name='job_b', argv=['python', 'b.py'], resources={'slot': 1}),\n"
                "            ]\n"
                "        if isinstance(event, TaskDone) and event.task.name == 'edit_code':\n"
                "            return [Task(kind='script', name='check_code', argv=['python', 'judge.py'], "
                "cwd=f'task:{event.task.id}')]\n"
                "        if isinstance(event, TaskFailed) and event.task.name == 'check_code':\n"
                "            ctx.state['guard_caught'] = str(event.error.reason)\n"
                "        return []\n"
            ),
        )
        (proj / "grove.yml").write_text(
            "method: guard_res_flow\n"
            "run:\n"
            "  resources:\n"
            "    slot:\n"
            "      tokens: ['0']\n"
            "      env:\n"
            "        SLOT_ID: '{token}'\n"
            "  workspace:\n"
            "    protected_paths: ['judge.py']\n",
            encoding="utf-8",
        )

        engine, sup, _ws, guard, _ = _make_engine(proj)
        run_id = engine.start_or_resume()["run_id"]

        # Only 1 token in 'slot' pool -> job_a launches, job_b stays queued in READY without deadlock!
        assert len(sup.spawn_calls) == 1
        assert sup.spawn_calls[0]["env"]["SLOT_ID"] == "0"

        # Claim agent task edit_code, simulate protected file tampering in its worktree
        disp = engine.next_step(run_id)["dispatch"][0]
        wt_path = (proj / ".grove" / "wt" / run_id / disp["task_id"]).resolve()
        guard.tampered_worktrees[wt_path] = ("judge.py",)

        # Completing edit_code schedules check_code -> Layer-2 guard catches tampering BEFORE execution!
        engine.complete_task(run_id, disp["task_id"], 1, status="ok", summary="edited")
        st = engine.get_status(run_id)
        assert st["state"]["guard_caught"] == "guard_violation"
        # check_code was NEVER spawned!
        assert len(sup.spawn_calls) == 1

        # When job_a finishes, its slot lease is released and job_b automatically launches!
        job_a_id = next(iter(sup.jobs.keys()))
        sup.complete_script_job(job_a_id, exit_code=0, output={})
        engine.advance(run_id)
        assert len(sup.spawn_calls) == 2

        # Test apply_task_snapshot and control_run(action='stop', jobs='kill')
        patch_target = tmp_path / "exported.patch"
        apply_res = engine.apply_task_snapshot(run_id, disp["task_id"], patch_out=patch_target)
        assert patch_target.exists()
        assert apply_res["task_id"] == disp["task_id"]

        ctrl = engine.control_run(run_id, action="stop", jobs="kill")
        assert ctrl["status"] == "stopped"
        assert len(sup.terminated_ids) >= 1

    def test_stalled_exponential_backoff_and_budget_exceeded(self, tmp_path: Path) -> None:
        proj = tmp_path / "project"
        proj.mkdir()
        _write_test_method(
            proj / "methods",
            "stall_flow",
            flow_code=(
                "from grove.api import Method, Resumed, Started, Task\n"
                "class SampleFlow(Method):\n"
                "    def on_event(self, ctx, event):\n"
                "        if isinstance(event, Started):\n"
                "            return []  # zero tasks -> triggers stalled backoff!\n"
                "        if isinstance(event, Resumed):\n"
                "            ctx.state['resumed_after'] = event.after\n"
                "            return [\n"
                "                Task(kind='agent', name='t1', role='worker'),\n"
                "                Task(kind='agent', name='t2', role='worker'),\n"
                "                Task(kind='agent', name='t3', role='worker'),\n"
                "            ]\n"
                "        return []\n"
            ),
        )
        (proj / "grove.yml").write_text(
            "method: stall_flow\nrun:\n  budget:\n    tasks: 2\n",
            encoding="utf-8",
        )
        engine, _, _, _, _ = _make_engine(proj)
        started = engine.start_or_resume()
        run_id = started["run_id"]
        assert started["status"] == "stalled"

        # Fast-forward stall wakeup timer and advance
        # -> delivers Resumed, creates 3 tasks > budget.tasks(2) -> finishes!
        engine._force_stall_wakeup_for_test(run_id)
        engine.advance(run_id)
        st = engine.get_status(run_id)
        assert st["state"]["resumed_after"] >= 60.0
        assert st["status"] == "finished"
        assert "tasks" in (st["finish_reason"] or "")

    def test_watch_subprocess_resource_seconds_single_counted_and_clamped_by_real_budget_tracker(
        self, tmp_path: Path
    ) -> None:
        from grove.runtime.run import RuntimeEngine
        from grove.runtime.store import SQLiteStore

        proj = tmp_path / "proj_watch_budget"
        proj.mkdir()
        _write_test_method(
            proj / "methods",
            "watch_budget_flow",
            flow_code=(
                "from grove.api import Method, Started, Task\n"
                "class SampleFlow(Method):\n"
                "    def on_event(self, ctx, event):\n"
                "        if isinstance(event, Started):\n"
                "            return [Task(kind='agent', name='work', role='worker')]\n"
                "        return []\n"
            ),
        )
        (proj / "grove.yml").write_text(
            "method: watch_budget_flow\n"
            "run:\n"
            "  resources:\n"
            "    slot:\n"
            "      tokens: ['0']\n"
            "      env:\n"
            "        SLOT_ID: '{token}'\n",
            encoding="utf-8",
        )

        sup = FakeProcessSupervisor()
        ws = FakeWorkspaceManager()
        guard = FakeGuard()
        exp = FakeExporter()
        # Use the REAL BudgetTracker (budget=None) to verify exact cross-slice accounting!
        engine = RuntimeEngine(proj, supervisor=sup, workspace=ws, guard=guard, exporter=exp)
        run_id = engine.start_or_resume()["run_id"]
        disp = engine.next_step(run_id)["dispatch"][0]
        tid = disp["task_id"]

        watch_res = engine.watch_subprocess(
            run_id,
            tid,
            argv=["python", "-c", "pass"],
            resources={"slot": 1},
            timeout=5,
        )
        jid = watch_res["job_id"]

        # Simulate deterministic 10.0s job window [base+5, base+15]
        # with lease released late at base+30 (15s offline gap)
        db_path = proj / ".grove" / "runs" / run_id / "grove.db"
        with SQLiteStore(db_path) as store:
            run_row = store.get_run(run_id)
            assert run_row is not None
            base = run_row.created_at - 60.0
            store.conn.execute("UPDATE runs SET created_at = ? WHERE run_id = ?", (base, run_id))
            store.conn.execute(
                "UPDATE jobs SET status = 'exited', exit_code = 0, started_at = ?, finished_at = ? WHERE job_id = ?",
                (base + 5.0, base + 15.0, jid),
            )
            store.conn.execute(
                "UPDATE leases SET acquired_at = ?, released_at = ? WHERE holder_id = ?",
                (base + 5.0, base + 30.0, jid),
            )

        status = engine.get_status(run_id)
        # Must be clamped to actual 10.0s job execution window and counted ONCE (never 25s + 10s = 35s!)
        assert status["metrics"]["resource_seconds"]["slot"] == pytest.approx(10.0, abs=1e-3)

    def test_control_run_flushes_on_finish_panels_headline_and_logs(self, tmp_path: Path) -> None:
        proj = tmp_path / "proj_ctrl_finish"
        proj.mkdir()
        _write_test_method(
            proj / "methods",
            "ctrl_finish_flow",
            flow_code=(
                "from grove.api import Method, Started, Task\n"
                "class SampleFlow(Method):\n"
                "    def on_event(self, ctx, event):\n"
                "        if isinstance(event, Started):\n"
                "            return [Task(kind='agent', name='step1', role='worker')]\n"
                "        return []\n"
                "    def on_finish(self, ctx, reason):\n"
                "        ctx.state['elapsed'] = ctx.wall_seconds\n"
                "        ctx.state['final_hook_reason'] = reason\n"
                "        ctx.headline(f'Halted: {reason}', notify=True)\n"
                "        ctx.log('on_finish stop hook flushed')\n"
                "        ctx.publish([\n"
                "            {'id': 'stop-stats', 'type': 'stats', 'data': {'items': "
                "[{'id': 's', 'caption': 'Stop', 'value': reason, 'pin': True}]}}\n"
                "        ])\n"
            ),
        )
        (proj / "grove.yml").write_text("method: ctrl_finish_flow\n", encoding="utf-8")

        engine, _, _, _, _ = _make_engine(proj)
        run_id = engine.start_or_resume()["run_id"]
        engine.control_run(run_id, action="stop", jobs="wait")

        rdir = proj / ".grove" / "runs" / run_id
        views = json.loads((rdir / "views.json").read_text(encoding="utf-8"))
        assert [p["id"] for p in views["panels"]] == ["stop-stats"]

        log_text = (rdir / "run.log").read_text(encoding="utf-8")
        assert "on_finish stop hook flushed" in log_text

        st = engine.get_status(run_id)
        assert st["status"] == "stopped"
        assert st["headline"] == "Halted: stopped"
        assert st["state"]["final_hook_reason"] == "stopped"
        from grove.runtime.store import SQLiteStore

        with SQLiteStore(rdir / "grove.db") as store:
            run = store.get_run(run_id)
            assert st["state"]["elapsed"] == pytest.approx(run.finished_at - run.created_at)


def test_a_task_carries_its_title_to_the_order_the_dispatch_and_the_status(tmp_path: Path) -> None:
    """WP2 of ``docs/status/2026-12-23-node-page-work-order.md``: a task is called by what it is for."""
    proj = tmp_path / "project"
    proj.mkdir()
    (proj / "app.py").write_text("VALUE = 1\n", encoding="utf-8")
    _write_test_method(
        proj / "methods",
        "titled_flow",
        flow_code=(
            "from grove.api import Method, Started, Task\n"
            "class SampleFlow(Method):\n"
            "    def on_event(self, ctx, event):\n"
            "        if isinstance(event, Started):\n"
            "            return [\n"
            "                Task(kind='agent', name='coder', role='worker',\n"
            "                     title='实现方案 1（通道减半）', brief='halve the channels',\n"
            "                     deliverables=['candidate.json']),\n"
            "                Task(kind='script', name='probe', title='评估方案 1',\n"
            "                     argv=['python', '-c', 'print(1)']),\n"
            "            ]\n"
            "        return []\n"
        ),
    )
    (proj / "grove.yml").write_text("method: titled_flow\nrun:\n  max_parallel: 1\n", encoding="utf-8")

    engine, sup, _ws, _guard, _exp = _make_engine(proj)
    run_id = engine.start_or_resume()["run_id"]
    rdir = proj / ".grove" / "runs" / run_id

    # max_parallel 1: the agent's task goes first, and its title is on the dispatch
    step = engine.next_step(run_id)
    assert len(step["dispatch"]) == 1
    disp = step["dispatch"][0]
    assert disp["task_id"] == "t-0001"
    assert disp["title"] == "实现方案 1（通道减半）"
    assert disp["display_title"] == "实现方案 1（通道减半）"
    assert (proj / disp["order_path"]).read_text(encoding="utf-8").splitlines()[0] == "# 工单：实现方案 1（通道减半）"
    assert disp["order_path"].replace("\\", "/").endswith("t-0001/order.md")

    # The status an agent reads names the task the same way (the script, still queued behind it, too)
    def called() -> dict[str, tuple[str | None, str]]:
        return {t["task_id"]: (t["title"], t["display_title"]) for t in engine.get_status(run_id)["active_tasks"]}

    titled, untitled = ("实现方案 1（通道减半）", "实现方案 1（通道减半）"), ("评估方案 1", "评估方案 1")
    assert called() == {"t-0001": titled, "t-0002": untitled}

    # The agent writes down its purpose before starting: that sentence is now the task's name
    task_dir = rdir / "tasks" / "t-0001"
    (task_dir / "candidate.json").write_text('{"val": 1}', encoding="utf-8")
    (task_dir / "plan.md").write_text("## 目的\n把通道数减半，并保持精度\n", encoding="utf-8")
    assert called()["t-0001"] == ("实现方案 1（通道减半）", "把通道数减半，并保持精度")

    assert engine.complete_task(run_id, "t-0001", 1, status="ok", summary="done")["ok"] is True
    # A script task's title travels with it too
    assert len(sup.spawn_calls) == 1
    from grove.runtime.store import SQLiteStore

    with SQLiteStore(rdir / "grove.db") as store:
        assert store.get_task(run_id, "t-0002").title == "评估方案 1"


def test_a_method_sets_the_baseline_through_ctx_and_it_lands_in_the_run_directory(tmp_path: Path) -> None:
    """WP3 of ``docs/status/2026-12-23-node-page-work-order.md``: written once the event has committed."""
    from grove.runtime.baseline import read_baseline
    from grove.web.payload import build_run_payload

    proj = tmp_path / "project"
    proj.mkdir()
    (proj / "app.py").write_text("VALUE = 1\n", encoding="utf-8")
    _write_test_method(
        proj / "methods",
        "baselined_flow",
        flow_code=(
            "from grove.api import Method, Started, Task, TaskDone\n"
            "class SampleFlow(Method):\n"
            "    def on_event(self, ctx, event):\n"
            "        if isinstance(event, Started):\n"
            "            ctx.set_baseline('基线：未改动的代码',\n"
            "                           {'accuracy': 0.9914, 'latency_us': 1351.3}, task_id='t-0000')\n"
            "            ctx.publish([{'id': 'sc', 'type': 'scatter', 'data': {\n"
            "                'x': {'label': 'latency_ms', 'direction': 'min'},\n"
            "                'y': {'label': 'accuracy', 'direction': 'max'},\n"
            "                'points': [{'id': 'c1', 'x': 1.354, 'y': 0.9899}]}}])\n"
            "            return [Task(kind='agent', name='coder', role='worker', deliverables=['candidate.json'])]\n"
            "        if isinstance(event, TaskDone):\n"
            "            ctx.set_baseline('基线：重测', {'accuracy': 0.9915})  # the last call of a run wins\n"
            "        return []\n"
        ),
    )
    (proj / "grove.yml").write_text("method: baselined_flow\n", encoding="utf-8")

    engine, _sup, _ws, _guard, _exp = _make_engine(proj)
    run_id = engine.start_or_resume()["run_id"]
    rdir = proj / ".grove" / "runs" / run_id
    step = engine.next_step(run_id)
    task_id = step["dispatch"][0]["task_id"]

    # On disk once the event that set it has committed, with the time it was written
    stored = read_baseline(rdir)
    assert stored is not None and stored["label"] == "基线：未改动的代码" and stored["task_id"] == "t-0000"
    assert stored["metrics"] == {
        "accuracy": {"value": 0.9914, "unit": None},
        "latency_us": {"value": 1351.3, "unit": "us"},
    }
    assert stored["at"] is not None and stored["at"] > 0
    # The page reads it, and draws it where the axes name its metrics
    payload = build_run_payload(rdir)
    assert payload["baseline"] == stored
    assert 'data-role="baseline"' in "".join(payload["chart_panels"])

    # The next event sets it again: the last call wins
    (rdir / "tasks" / task_id).joinpath("candidate.json").write_text('{"val": 1}', encoding="utf-8")
    assert engine.complete_task(run_id, task_id, 1, status="ok", summary="done")["ok"] is True
    engine.next_step(run_id)  # delivers the event
    again = read_baseline(rdir)
    assert again is not None and again["label"] == "基线：重测"
    assert again["metrics"] == {"accuracy": {"value": 0.9915, "unit": None}}


def test_a_baseline_set_during_an_event_that_fails_is_not_written(tmp_path: Path) -> None:
    from grove.runtime.baseline import BASELINE_FILE

    proj = tmp_path / "project"
    proj.mkdir()
    (proj / "app.py").write_text("VALUE = 1\n", encoding="utf-8")
    _write_test_method(
        proj / "methods",
        "failing_baseline_flow",
        flow_code=(
            "from grove.api import Method, Started\n"
            "class SampleFlow(Method):\n"
            "    def on_event(self, ctx, event):\n"
            "        if isinstance(event, Started):\n"
            "            ctx.set_baseline('基线', {'accuracy': 0.99})\n"
            "            raise RuntimeError('the method broke after setting its baseline')\n"
            "        return []\n"
        ),
    )
    (proj / "grove.yml").write_text("method: failing_baseline_flow\n", encoding="utf-8")

    engine, _sup, _ws, _guard, _exp = _make_engine(proj)
    run_id = engine.start_or_resume()["run_id"]
    rdir = proj / ".grove" / "runs" / run_id
    engine.next_step(run_id)
    assert not (rdir / BASELINE_FILE).exists()
    assert engine.get_status(run_id)["status"] == "attention"


def test_what_a_finished_task_declared_of_the_jobs_output_lands_in_the_run_directory(tmp_path: Path) -> None:
    """WP15 of ``docs/status/2026-12-23-node-page-work-order.md``: a task whose output has an ``output`` section
    (the prepare stage of the built-in methods) declares what the run's jobs print as progress and as readings.
    Written once the event has committed, as the baseline is; the run also keeps what the project declared."""
    from grove.runtime.patterns import PATTERNS_FILE, read_patterns

    declared = {"progress": ["Stage {done-1}/{total}"], "metrics": ["{name}: {value}"]}
    proj = tmp_path / "project"
    proj.mkdir()
    (proj / "app.py").write_text("VALUE = 1\n", encoding="utf-8")
    _write_test_method(
        proj / "methods",
        "declaring_flow",
        flow_code=(
            "from grove.api import Finish, Method, Started, Task, TaskDone\n"
            "class SampleFlow(Method):\n"
            "    def on_event(self, ctx, event):\n"
            "        if isinstance(event, Started):\n"
            "            return [Task(kind='script', name='prepare',\n"
            "                         argv=['python', 'prepare.py', '--out', '$OUTPUT_JSON'])]\n"
            "        if isinstance(event, TaskDone) and event.task.name == 'prepare':\n"
            "            return [Finish('done', summary='prepared')]\n"
            "        return []\n"
        ),
    )
    # The project declares on top of what the method might; the run keeps what it was started with
    (proj / "grove.yml").write_text(
        'method: declaring_flow\noutput:\n  progress:\n    - "Round {done}/{total}"\n', encoding="utf-8"
    )

    engine, sup, _ws, _guard, _exp = _make_engine(proj)
    run_id = engine.start_or_resume()["run_id"]
    rdir = proj / ".grove" / "runs" / run_id
    assert not (rdir / PATTERNS_FILE).exists()
    config = json.loads((rdir / "config.json").read_text(encoding="utf-8"))
    assert config["output"] == {"progress": ["Round {done}/{total}"], "metrics": []}

    engine.next_step(run_id)
    script_job_id = next(iter(sup.jobs.keys()))
    sup.complete_script_job(script_job_id, exit_code=0, output={"root": "abc123", "output": declared})
    assert engine.wait_for_change(run_id, seconds=5)["terminal"] is True

    stored = read_patterns(rdir)
    assert stored == declared
    record = json.loads((rdir / PATTERNS_FILE).read_text(encoding="utf-8"))
    assert record["progress"] == declared["progress"] and record["metrics"] == declared["metrics"]
    assert isinstance(record["task_id"], str) and record["at"] > 0
    assert engine.get_status(run_id)["status"] == "finished"


def test_a_declaration_that_cannot_be_read_is_not_kept_and_the_event_goes_through(tmp_path: Path) -> None:
    from grove.runtime.patterns import PATTERNS_FILE

    proj = tmp_path / "project"
    proj.mkdir()
    (proj / "app.py").write_text("VALUE = 1\n", encoding="utf-8")
    _write_test_method(
        proj / "methods",
        "bad_declaring_flow",
        flow_code=(
            "from grove.api import Finish, Method, Started, Task, TaskDone\n"
            "class SampleFlow(Method):\n"
            "    def on_event(self, ctx, event):\n"
            "        if isinstance(event, Started):\n"
            "            return [Task(kind='script', name='prepare',\n"
            "                         argv=['python', 'prepare.py', '--out', '$OUTPUT_JSON'])]\n"
            "        if isinstance(event, TaskDone) and event.task.name == 'prepare':\n"
            "            return [Finish('done', summary='prepared')]\n"
            "        return []\n"
        ),
    )
    (proj / "grove.yml").write_text("method: bad_declaring_flow\n", encoding="utf-8")
    engine, sup, _ws, _guard, _exp = _make_engine(proj)
    run_id = engine.start_or_resume()["run_id"]
    rdir = proj / ".grove" / "runs" / run_id
    engine.next_step(run_id)
    sup.complete_script_job(
        next(iter(sup.jobs.keys())), exit_code=0, output={"output": {"progress": ["no placeholder"]}}
    )
    assert engine.wait_for_change(run_id, seconds=5)["terminal"] is True
    assert not (rdir / PATTERNS_FILE).exists()
    assert engine.get_status(run_id)["status"] == "finished"
