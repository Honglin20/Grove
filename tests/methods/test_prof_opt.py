"""Red-Green-Refactor TDD suite for the built-in ``prof_opt`` method (Spec v3.1).

Covers:
1. Pure-plugin AST isolation: ``methods/prof_opt/*.py`` imports ONLY Python stdlib and ``grove.api``,
   with zero external I/O, subprocesses, wall-clock calls, or global RNG usage.
2. Exact 8-node state machine topology (``docs/spec/methods.md`` §2 & ``master-plan.md`` §5.5):
   - Happy-path multi-round loop (``po_flatten -> po_contract -> po_baseline -> po_propose -> po_probe -> po_gate``)
   - All 5 execution node failures (self-reported, missing keys/types, ``TaskFailed``) -> ``po_repair``
   - ``po_repair`` ``rerun`` across all 5 valid targets vs non-rerun/invalid-target bailout -> ``close(closing=True)``
   - ``po_repair`` ``TaskFailed`` -> ``close(closing=True)``
   - ``po_gate`` ``loop`` vs ``report`` vs ``TaskFailed``/timeout -> ``close(closing=True)``
   - Detached async ``train`` job spawning (``resources``, ``watch``, ``meta``) & ``close()`` drain barrier
   - Simultaneous ``train`` completions dispatching ``po_report`` at most once
   - ``po_report`` ``TaskFailed`` -> ``Attention`` -> ``Resumed`` retry -> ``Finish("completed")``
   - ``notes: reject`` enforcement & deterministic replay idempotency
3. ``scripts/gate_node.sh`` POSIX bash execution across ``loop``, ``max_rounds``, ``idle_round_cap``,
   ``winner_found``, round-history files, and workspace script delegation.
4. Web panels (``po-flow``, ``po-stats``, ``po-trains``): 0 ``PanelValidator`` issues on every transition,
   valid ``steps`` SVG rendering, pinned stats, and ``install_host`` compilation for ``claude`` and ``cac``.
5. Real ``RuntimeEngine`` E2E run executing real ``gate_node.sh``, ``grove_watch``, concurrent detached
   ``train`` scripts with GPU token leases, ``po_repair`` self-healing, ``po_report`` ``Attention``/``Resumed``
   recovery, and ``WebExporter`` archive generation.
"""

from __future__ import annotations

import ast
import copy
import json
import os
import random
import subprocess
import sys
import time
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any, Iterable, Mapping, Sequence

import pytest

from grove.api import (
    Action,
    Attention,
    CommitInfo,
    CommitQueryProtocol,
    ContextProtocol,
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
from grove.host import install_host
from grove.plot.charts import extract_pinned_stats, render_panel, render_panel_svg
from grove.plot.validator import PanelValidator
from grove.runtime.loader import load_method
from grove.runtime.notes import NoteRejectedError
from grove.runtime.run import RuntimeEngine
from grove.spec import (
    VALID_NODE_STATES,
    VALID_STEP_EDGE_KINDS,
    FailReason,
    HostName,
    NotesPolicy,
    RunStatus,
    TaskKind,
    TaskStatus,
)

REPO_ROOT = Path(__file__).resolve().parents[2]
METHOD_DIR = REPO_ROOT / "methods" / "prof_opt"
GATE_SCRIPT = METHOD_DIR / "scripts" / "gate_node.sh"
EXPECTED_EIGHT_NODES = (
    "po_flatten",
    "po_contract",
    "po_baseline",
    "po_propose",
    "po_probe",
    "po_gate",
    "po_repair",
    "po_report",
)
EXECUTION_NODES = (
    "po_flatten",
    "po_contract",
    "po_baseline",
    "po_propose",
    "po_probe",
)
AGENT_ROLES = (
    "po_flatten",
    "po_contract",
    "po_baseline",
    "po_propose",
    "po_probe",
    "po_repair",
    "po_report",
)


@pytest.fixture(autouse=True)
def _isolated_grove_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Ensure GROVE_HOME is always isolated to tmp_path / 'gh' and reap any spawned web server."""
    import signal

    gh = tmp_path / "gh"
    monkeypatch.setenv("GROVE_HOME", str(gh))
    yield gh

    web_meta = gh / "web.json"
    if web_meta.is_file():
        try:
            pid = int(json.loads(web_meta.read_text(encoding="utf-8")).get("pid") or 0)
            if pid > 0:
                os.kill(pid, signal.SIGTERM)
        except Exception:
            pass


# ---------------------------------------------------------------------------
# Lightweight Deterministic In-Memory Harness Implementing ContextProtocol
# ---------------------------------------------------------------------------


class _FakeTaskStore(TaskQueryProtocol):
    def __init__(self, base_dir: Path) -> None:
        self._base_dir = base_dir
        self._counter = 0
        self.views: dict[str, TaskView] = {}
        self.specs: dict[str, Task] = {}

    def register(self, task: Task, *, status: str = "ready") -> TaskView:
        self._counter += 1
        tid = f"t-{self._counter:04d}"
        tdir = self._base_dir / "tasks" / tid
        tdir.mkdir(parents=True, exist_ok=True)
        view = TaskView(
            id=tid,
            name=task.name,
            kind=task.kind,
            status=TaskStatus(status),
            dir=tdir,
            role=task.role,
            tag=task.tag,
            meta=dict(task.meta),
            dispatch=1 if task.kind == TaskKind.AGENT else 0,
        )
        self.views[tid] = view
        self.specs[tid] = task
        return view

    def set_status(self, task_id: str, status: str) -> TaskView:
        cur = self.views[task_id]
        updated = TaskView(
            id=cur.id,
            name=cur.name,
            kind=cur.kind,
            status=TaskStatus(status),
            dir=cur.dir,
            role=cur.role,
            tag=cur.tag,
            meta=dict(cur.meta),
            dispatch=cur.dispatch,
        )
        self.views[task_id] = updated
        return updated

    def get(self, task_id: str) -> TaskView | None:
        return self.views.get(task_id)

    def list(
        self,
        *,
        status: TaskStatus | str | Iterable[TaskStatus | str] | None = None,
        name: str | Iterable[str] | None = None,
    ) -> list[TaskView]:
        status_set: set[str] | None = None
        if status is not None:
            if isinstance(status, (str, TaskStatus)):
                status_set = {str(status)}
            else:
                status_set = {str(s) for s in status}
        name_set: set[str] | None = None
        if name is not None:
            if isinstance(name, str):
                name_set = {name}
            else:
                name_set = {str(n) for n in name}

        out: list[TaskView] = []
        for v in self.views.values():
            if status_set is not None and str(v.status) not in status_set:
                continue
            if name_set is not None and v.name not in name_set:
                continue
            out.append(v)
        return out


class _FakeCommits(CommitQueryProtocol):
    def get(self, task_id: str) -> CommitInfo | None:
        return None


class _FakeContext(ContextProtocol):
    def __init__(
        self,
        base_dir: Path,
        *,
        max_rounds: int = 3,
        idle_round_cap: int = 5,
    ) -> None:
        self.state: dict[str, Any] = {}
        proj_dir = base_dir / "project"
        proj_dir.mkdir(parents=True, exist_ok=True)
        ws_dir = proj_dir / "artifacts" / "prof-opt"
        self.inputs: Mapping[str, Any] = {
            "project_root": str(proj_dir),
            "model_path": "models/net.py",
            "latency_reduction_min": 0.4,
            "accuracy_budget": 0.02,
            "profile_chip": "6613",
            "max_rounds": max_rounds,
            "seed": 0,
            "profile_precision": "INT8",
            "profile_core_num": 1,
            "idle_round_cap": idle_round_cap,
            "fresh_start": False,
            "full_train_epoch_cap": "",
        }
        self.env: Mapping[str, str] = {
            "PROF_OPT_WORKSPACE": str(ws_dir),
        }
        run_dir = base_dir / "run"
        work_dir = run_dir / "work"
        run_dir.mkdir(parents=True, exist_ok=True)
        work_dir.mkdir(parents=True, exist_ok=True)
        self.paths = RunPaths(
            run_dir=run_dir,
            work_dir=work_dir,
            method_dir=METHOD_DIR,
            project_dir=proj_dir,
        )
        self.task_store = _FakeTaskStore(run_dir)
        self.tasks: TaskQueryProtocol = self.task_store
        self.commits: CommitQueryProtocol = _FakeCommits()
        self.rng = random.Random(42)
        self.validator = PanelValidator()
        self.published_batches: list[list[dict[str, Any]]] = []
        self.validation_issues: list[Any] = []
        self.headlines: list[tuple[str, bool]] = []
        self.logs: list[str] = []

    def publish(self, panels: Sequence[Mapping[str, Any]]) -> list[Any]:
        valid, issues = self.validator.validate_panels(panels)
        self.published_batches.append(valid)
        self.validation_issues.extend(issues)
        return list(issues)

    def headline(self, text: str, notify: bool = False) -> None:
        self.headlines.append((text, notify))

    def log(self, text: str) -> None:
        self.logs.append(text)


def _deliver_done(
    method: Any,
    ctx: _FakeContext,
    view: TaskView,
    payload: Any = None,
    *,
    write_file: bool = True,
    duration: float = 1.25,
) -> list[Action]:
    ctx.task_store.set_status(view.id, "done")
    if view.kind == TaskKind.AGENT:
        if write_file and payload is not None:
            raw = payload if isinstance(payload, str) else json.dumps(payload, ensure_ascii=False)
            (view.dir / "output.json").write_text(raw, encoding="utf-8")
        ev = TaskDone(task=ctx.task_store.get(view.id) or view, summary="done", duration=duration)
    else:
        out_map = payload if isinstance(payload, Mapping) else {}
        ev = TaskDone(
            task=ctx.task_store.get(view.id) or view,
            output_json=out_map,
            exit_code=0,
            duration=duration,
        )
    actions = method.on_event(ctx, ev)
    for act in actions:
        if isinstance(act, Task):
            ctx.task_store.register(act, status="running")
    return actions


def _deliver_failed(
    method: Any,
    ctx: _FakeContext,
    view: TaskView,
    *,
    reason: FailReason = FailReason.AGENT_FAILED,
    message: str = "boom",
    matched_line: str | None = None,
    duration: float = 0.5,
) -> list[Action]:
    ctx.task_store.set_status(view.id, "failed")
    ev = TaskFailed(
        task=ctx.task_store.get(view.id) or view,
        error=TaskError(reason=reason, message=message, matched_line=matched_line),
        exit_code=1,
        duration=duration,
    )
    actions = method.on_event(ctx, ev)
    for act in actions:
        if isinstance(act, Task):
            ctx.task_store.register(act, status="running")
    return actions


# ---------------------------------------------------------------------------
# 1. Pure-Plugin AST Isolation & Manifest Discovery Tests
# ---------------------------------------------------------------------------


class TestProfOptArchitectureAndManifest:
    def test_method_python_files_import_only_stdlib_and_grove_api_with_zero_io(self) -> None:
        py_files = sorted(METHOD_DIR.rglob("*.py"))
        assert len(py_files) >= 3, "Expected __init__.py, flow.py, and panels.py in methods/prof_opt/"

        stdlib_names = set(sys.stdlib_module_names) | {"__future__"}
        forbidden_stdlib_io = {"subprocess", "socket", "urllib", "http", "sqlite3", "tempfile", "shutil"}

        for py_file in py_files:
            source = py_file.read_text(encoding="utf-8")
            tree = ast.parse(source, filename=str(py_file))

            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    for alias in node.names:
                        top = alias.name.split(".")[0]
                        assert top not in forbidden_stdlib_io, f"{py_file} imports forbidden I/O module {alias.name}"
                        assert alias.name == "grove.api" or top in stdlib_names, (
                            f"{py_file} imports non-stdlib / non-grove.api module: {alias.name!r}"
                        )
                elif isinstance(node, ast.ImportFrom):
                    if node.level and node.level >= 1:
                        # Intra-package relative import inside methods/prof_opt/
                        continue
                    mod = node.module or ""
                    top = mod.split(".")[0]
                    assert top not in forbidden_stdlib_io, f"{py_file} imports forbidden I/O module {mod}"
                    if top == "grove":
                        assert mod == "grove.api", f"{py_file} must only import from grove.api, got {mod!r}"
                    else:
                        assert top in stdlib_names, f"{py_file} imports unauthorized module {mod!r}"
                elif isinstance(node, ast.Call):
                    if isinstance(node.func, ast.Name):
                        assert node.func.id != "open", f"{py_file}:{node.lineno} must not call open()"
                    elif isinstance(node.func, ast.Attribute):
                        assert node.func.attr not in {
                            "write_text",
                            "write_bytes",
                            "read_text",
                            "read_bytes",
                            "mkdir",
                            "unlink",
                            "is_file",
                            "is_dir",
                            "exists",
                        }, f"{py_file}:{node.lineno} performs filesystem I/O .{node.func.attr}()"
                        if isinstance(node.func.value, ast.Name) and node.func.value.id == "time":
                            assert False, f"{py_file}:{node.lineno} must not call wall-clock time.{node.func.attr}()"
                        if isinstance(node.func.value, ast.Name) and node.func.value.id == "random":
                            assert False, f"{py_file}:{node.lineno} must use ctx.rng, not random.{node.func.attr}()"

    def test_load_method_discovers_prof_opt_manifest_inputs_env_and_agents(self, tmp_path: Path) -> None:
        loaded = load_method(tmp_path, "prof_opt")
        assert loaded.name == "prof_opt"
        assert loaded.spec == "3.1"
        assert loaded.notes is NotesPolicy.REJECT
        assert loaded.entry == "flow.py:ProfOpt"
        assert {p.stem for p in loaded.agent_files} == set(AGENT_ROLES)

        validated = loaded.validate_inputs(
            {
                "project_root": "/tmp/demo_proj",
                "model_path": "model/resnet.py",
                "latency_reduction_min": 0.5,
                "accuracy_budget": 0.02,
                "profile_chip": "6613",
                "max_rounds": 4,
            }
        )
        assert validated["idle_round_cap"] == 5
        assert validated["profile_precision"] == "INT8"
        resolved_env = loaded.resolve_env(inputs=validated, project_dir=tmp_path)
        assert resolved_env["PROF_OPT_WORKSPACE"] == "/tmp/demo_proj/artifacts/prof-opt"


# ---------------------------------------------------------------------------
# 2. Pure Synchronous 8-Node State Machine Unit Tests
# ---------------------------------------------------------------------------


class TestProfOptStateMachineUnit:
    def _make_method_and_ctx(
        self, tmp_path: Path, *, max_rounds: int = 3, idle_round_cap: int = 5
    ) -> tuple[Any, _FakeContext]:
        loaded = load_method(tmp_path, "prof_opt")
        ctx = _FakeContext(tmp_path, max_rounds=max_rounds, idle_round_cap=idle_round_cap)
        return loaded.instance, ctx

    def _start_and_advance_to_node(self, method: Any, ctx: _FakeContext, target_node: str) -> TaskView:
        actions = method.on_event(ctx, Started())
        assert len(actions) == 1 and isinstance(actions[0], Task)
        cur_view = ctx.task_store.register(actions[0], status="running")

        happy_outputs: dict[str, dict[str, Any]] = {
            "po_flatten": {"flatten_passed": True},
            "po_contract": {"viable": True},
            "po_baseline": {"status": "executed", "jobs": []},
            "po_propose": {"status": "executed", "vid": "v001"},
            "po_probe": {"status": "executed", "vid": "v001", "jobs": []},
        }
        while cur_view.name != target_node:
            nxt_actions = _deliver_done(method, ctx, cur_view, happy_outputs[cur_view.name])
            non_train = [a for a in nxt_actions if isinstance(a, Task) and a.name != "train"]
            assert len(non_train) == 1
            cur_view = ctx.task_store.list(name=non_train[0].name)[-1]
        return cur_view

    def test_happy_path_multi_round_loop_and_async_train_drain(self, tmp_path: Path) -> None:
        method, ctx = self._make_method_and_ctx(tmp_path, max_rounds=2, idle_round_cap=4)

        # 1. Started -> po_flatten
        a0 = method.on_event(ctx, Started())
        assert len(a0) == 1 and isinstance(a0[0], Task)
        assert a0[0].kind == TaskKind.AGENT and a0[0].name == "po_flatten" and a0[0].role == "po_flatten"
        assert list(a0[0].deliverables) == ["output.json"]
        assert ctx.state["round"] == 0
        t_flatten = ctx.task_store.register(a0[0], status="running")

        # 2. po_flatten -> po_contract
        a1 = _deliver_done(method, ctx, t_flatten, {"flatten_passed": True})
        assert len(a1) == 1 and isinstance(a1[0], Task) and a1[0].name == "po_contract"
        t_contract = ctx.task_store.list(name="po_contract")[-1]

        # 3. po_contract -> po_baseline
        a2 = _deliver_done(method, ctx, t_contract, {"viable": True})
        assert len(a2) == 1 and isinstance(a2[0], Task) and a2[0].name == "po_baseline"
        t_baseline = ctx.task_store.list(name="po_baseline")[-1]

        # 4. po_baseline -> detached train (baseline) + po_propose
        a3 = _deliver_done(
            method,
            ctx,
            t_baseline,
            {
                "status": "executed",
                "jobs": [{"vid": "baseline", "argv": ["python3", "train.py", "--mode", "base"]}],
            },
        )
        assert [t.name for t in a3 if isinstance(t, Task)] == ["train", "po_propose"]
        base_train_spec = a3[0]
        assert isinstance(base_train_spec, Task)
        assert base_train_spec.kind == TaskKind.SCRIPT
        assert dict(base_train_spec.resources or {}) == {"gpu": 1}
        assert base_train_spec.watch is not None
        assert base_train_spec.watch["idle_timeout"] == "30m"
        assert len(base_train_spec.watch["abort_regex"]) >= 2
        assert dict(base_train_spec.meta) == {"vid": "baseline"}

        t_train_base = ctx.task_store.list(name="train")[-1]
        t_propose_r0 = ctx.task_store.list(name="po_propose")[-1]

        # 5. Round 0 po_propose -> po_probe -> detached train (v001) + po_gate
        a4 = _deliver_done(method, ctx, t_propose_r0, {"status": "executed", "vid": "v001"})
        assert len(a4) == 1 and isinstance(a4[0], Task) and a4[0].name == "po_probe"
        t_probe_r0 = ctx.task_store.list(name="po_probe")[-1]

        a5 = _deliver_done(
            method,
            ctx,
            t_probe_r0,
            {
                "status": "executed",
                "jobs": [
                    {
                        "vid": "v001",
                        "argv": ["python3", "train.py", "--vid", "v001"],
                        "resources": {"gpu": 2},
                        "watch": {"abort_regex": ["OOM"], "idle_timeout": "15m"},
                    }
                ],
            },
        )
        assert [t.name for t in a5 if isinstance(t, Task)] == ["train", "po_gate"]
        v1_train_spec, gate_spec = a5[0], a5[1]
        assert isinstance(v1_train_spec, Task) and isinstance(gate_spec, Task)
        assert dict(v1_train_spec.resources or {}) == {"gpu": 2}
        assert v1_train_spec.watch is not None and v1_train_spec.watch["idle_timeout"] == "15m"
        assert dict(v1_train_spec.meta) == {"vid": "v001"}
        assert gate_spec.kind == TaskKind.SCRIPT
        assert gate_spec.timeout == "2m"
        assert gate_spec.argv is not None
        assert gate_spec.argv[0] == "bash"
        assert gate_spec.argv[1].endswith("scripts/gate_node.sh")
        assert "--max-rounds" in gate_spec.argv and "2" in gate_spec.argv
        assert "--idle-round-cap" in gate_spec.argv and "4" in gate_spec.argv

        t_train_v1 = ctx.task_store.list(name="train")[-1]
        t_gate_r0 = ctx.task_store.list(name="po_gate")[-1]

        # 6. po_gate returns decision == "loop" -> increments round to 1, notifies headline, enters po_propose
        a6 = _deliver_done(method, ctx, t_gate_r0, {"decision": "loop", "reason": "continue"})
        assert ctx.state["round"] == 1
        assert any("Round 1/2" in h and notify for h, notify in ctx.headlines)
        assert len(a6) == 1 and isinstance(a6[0], Task) and a6[0].name == "po_propose"
        t_propose_r1 = ctx.task_store.list(name="po_propose")[-1]

        # 7. Round 1 po_propose -> po_probe (no qualifying train) -> po_gate ("report")
        _deliver_done(method, ctx, t_propose_r1, {"status": "executed", "vid": "v002"})
        t_probe_r1 = ctx.task_store.list(name="po_probe")[-1]
        _deliver_done(method, ctx, t_probe_r1, {"status": "executed", "jobs": []})
        t_gate_r1 = ctx.task_store.list(name="po_gate")[-1]

        a_close = _deliver_done(method, ctx, t_gate_r1, {"decision": "report", "reason": "max_rounds"})
        # Two trains are still running -> close() MUST wait without killing trains or dispatching po_report!
        assert a_close == []
        assert ctx.state["closing"] is True
        assert any("2" in h and notify for h, notify in ctx.headlines)

        # 8. First train completes -> 1 train still running -> still waiting
        a_t1 = _deliver_done(method, ctx, t_train_base, {"val_acc": 0.912})
        assert a_t1 == []
        assert any("1" in h and notify for h, notify in ctx.headlines)

        # 9. Second (last) train completes -> po_report dispatched once!
        a_t2 = _deliver_done(method, ctx, t_train_v1, {"val_acc": 0.918})
        assert len(a_t2) == 1 and isinstance(a_t2[0], Task) and a_t2[0].name == "po_report"
        t_report = ctx.task_store.list(name="po_report")[-1]

        # 10. po_report completes -> Finish("completed")
        a_fin = _deliver_done(method, ctx, t_report, {"status": "succeeded", "reason": "v001 won"})
        assert len(a_fin) == 1 and isinstance(a_fin[0], Finish)
        assert a_fin[0].reason == "completed"
        assert "succeeded" in a_fin[0].summary and "v001 won" in a_fin[0].summary
        assert ctx.validation_issues == []

    @pytest.mark.parametrize(
        "node,bad_payload",
        [
            ("po_flatten", {"flatten_passed": False, "error": "dynamic control flow"}),
            ("po_flatten", {}),
            ("po_contract", {"viable": False, "error": "export failed"}),
            ("po_contract", {}),
            ("po_baseline", {"status": "failed", "error": "profiler missing"}),
            ("po_baseline", {}),
            ("po_baseline", {"status": "executed", "jobs": [{"vid": "bad_no_argv"}]}),
            ("po_propose", {"status": "error", "error": "syntax error in variant"}),
            ("po_propose", {}),
            ("po_probe", {"status": "rejected", "error": "shape mismatch"}),
            ("po_probe", {}),
        ],
    )
    def test_execution_node_self_reported_or_schema_failure_routes_to_po_repair(
        self, tmp_path: Path, node: str, bad_payload: dict[str, Any]
    ) -> None:
        method, ctx = self._make_method_and_ctx(tmp_path)
        target_view = self._start_and_advance_to_node(method, ctx, node)

        actions = _deliver_done(method, ctx, target_view, bad_payload)
        assert len(actions) == 1 and isinstance(actions[0], Task)
        repair_task = actions[0]
        assert repair_task.name == "po_repair"
        assert repair_task.role == "po_repair"
        assert node in ctx.state["failure"]
        assert repair_task.brief == ctx.state["failure"]

        # Verify po-flow marks the failed node as 'failed' and po_repair as 'running' with loop back-edge to node
        latest_flow = next(p for p in ctx.published_batches[-1] if p["id"] == "po-flow")
        steps_by_id = {st["id"]: st for st in latest_flow["data"]["steps"]}
        assert steps_by_id[node]["status"] == "failed"
        assert steps_by_id["po_repair"]["status"] == "running"
        assert {"to": node, "kind": "loop"} in steps_by_id["po_repair"]["next"]
        assert ctx.validation_issues == []

    @pytest.mark.parametrize("node", EXECUTION_NODES)
    def test_execution_node_task_failed_routes_to_po_repair_and_rerun_recovers(
        self, tmp_path: Path, node: str
    ) -> None:
        method, ctx = self._make_method_and_ctx(tmp_path)
        target_view = self._start_and_advance_to_node(method, ctx, node)

        actions = _deliver_failed(
            method,
            ctx,
            target_view,
            reason=FailReason.DELIVERABLE_MISSING,
            message=f"{node} missing output.json",
        )
        assert len(actions) == 1 and isinstance(actions[0], Task) and actions[0].name == "po_repair"
        assert node in actions[0].brief

        repair_view = ctx.task_store.list(name="po_repair")[-1]
        rerun_actions = _deliver_done(
            method,
            ctx,
            repair_view,
            {"action": "rerun", "target": node, "reason": "fixed issue"},
        )
        assert len(rerun_actions) == 1 and isinstance(rerun_actions[0], Task)
        assert rerun_actions[0].name == node
        assert ctx.validation_issues == []

    @pytest.mark.parametrize(
        "repair_output",
        [
            {"action": "report", "reason": "unrecoverable static export blocker"},
            {"action": "abort", "reason": "cannot repair"},
            {"action": "rerun", "target": "po_gate"},
            {"action": "rerun", "target": "po_report"},
            {"action": "rerun", "target": "unknown_node"},
            {},
        ],
    )
    def test_po_repair_bailout_or_invalid_target_drains_to_po_report(
        self, tmp_path: Path, repair_output: dict[str, Any]
    ) -> None:
        method, ctx = self._make_method_and_ctx(tmp_path)
        flatten_view = self._start_and_advance_to_node(method, ctx, "po_flatten")
        _deliver_failed(method, ctx, flatten_view, message="unfixable")
        repair_view = ctx.task_store.list(name="po_repair")[-1]

        actions = _deliver_done(method, ctx, repair_view, repair_output)
        assert ctx.state["closing"] is True
        assert len(actions) == 1 and isinstance(actions[0], Task) and actions[0].name == "po_report"

    def test_po_repair_task_failed_drains_instead_of_looping(self, tmp_path: Path) -> None:
        method, ctx = self._make_method_and_ctx(tmp_path)
        propose_view = self._start_and_advance_to_node(method, ctx, "po_propose")

        # Register an active background train to verify drain barrier waits on it
        train_view = ctx.task_store.register(
            Task(kind=TaskKind.SCRIPT, name="train", argv=["echo", "1"], meta={"vid": "base"}),
            status="running",
        )

        _deliver_failed(method, ctx, propose_view, message="propose crashed")
        repair_view = ctx.task_store.list(name="po_repair")[-1]
        actions = _deliver_failed(method, ctx, repair_view, message="repair crashed too")
        assert actions == []
        assert ctx.state["closing"] is True

        # Once background train finishes, po_report is dispatched
        after_train = _deliver_done(method, ctx, train_view, {"acc": 0.9})
        assert len(after_train) == 1 and isinstance(after_train[0], Task) and after_train[0].name == "po_report"

    def test_po_gate_failure_or_timeout_drains_directly_without_po_repair(self, tmp_path: Path) -> None:
        method, ctx = self._make_method_and_ctx(tmp_path)
        probe_view = self._start_and_advance_to_node(method, ctx, "po_probe")
        _deliver_done(method, ctx, probe_view, {"status": "executed", "jobs": []})
        gate_view = ctx.task_store.list(name="po_gate")[-1]

        actions = _deliver_failed(
            method,
            ctx,
            gate_view,
            reason=FailReason.TIMEOUT,
            message="gate_node.sh timed out after 2m",
        )
        assert ctx.state["closing"] is True
        assert len(actions) == 1 and isinstance(actions[0], Task) and actions[0].name == "po_report"

    def test_simultaneous_train_completions_dispatch_po_report_strictly_once(self, tmp_path: Path) -> None:
        method, ctx = self._make_method_and_ctx(tmp_path)
        probe_view = self._start_and_advance_to_node(method, ctx, "po_probe")

        # Spawn 2 train tasks from po_probe and advance to po_gate
        _deliver_done(
            method,
            ctx,
            probe_view,
            {
                "status": "executed",
                "jobs": [
                    {"vid": "v1", "argv": ["python3", "train.py", "1"]},
                    {"vid": "v2", "argv": ["python3", "train.py", "2"]},
                ],
            },
        )
        trains = ctx.task_store.list(name="train")
        assert len(trains) == 2
        gate_view = ctx.task_store.list(name="po_gate")[-1]

        # Close loop via po_gate -> report while both trains are still running
        assert _deliver_done(method, ctx, gate_view, {"decision": "report"}) == []

        # Simulate simultaneous reconcile batch where BOTH trains are already flipped to 'done'
        # BEFORE either TaskDone event is delivered, AND caller does not register returned actions until after both!
        t1_done = ctx.task_store.set_status(trains[0].id, "done")
        t2_done = ctx.task_store.set_status(trains[1].id, "done")

        act1 = method.on_event(ctx, TaskDone(task=t1_done, output_json={"acc": 0.90}))
        act2 = method.on_event(ctx, TaskDone(task=t2_done, output_json={"acc": 0.92}))

        report_tasks = [a for a in (*act1, *act2) if isinstance(a, Task) and a.name == "po_report"]
        assert len(report_tasks) == 1, f"Expected po_report dispatched strictly once, got {len(report_tasks)}"

    def test_background_train_failure_does_not_trigger_repair_and_unblocks_drain(self, tmp_path: Path) -> None:
        method, ctx = self._make_method_and_ctx(tmp_path)
        baseline_view = self._start_and_advance_to_node(method, ctx, "po_baseline")
        _deliver_done(
            method,
            ctx,
            baseline_view,
            {
                "status": "executed",
                "jobs": [
                    {"vid": "base", "argv": ["python3", "train.py"]},
                    {"vid": "v_oom", "argv": ["python3", "train_oom.py"]},
                ],
            },
        )
        t_base, t_oom = ctx.task_store.list(name="train")

        # While loop is still open at po_propose, t_oom hits CUDA out of memory -> no po_repair, returns []
        oom_open_actions = _deliver_failed(
            method,
            ctx,
            t_oom,
            reason=FailReason.MATCHED_ABORT,
            message="Aborted on regex",
            matched_line="RuntimeError: CUDA out of memory",
        )
        assert oom_open_actions == []
        assert ctx.state["node"] == "po_propose"

        # Advance po_propose -> po_probe -> po_gate ("report") while t_base is still running
        propose_view = ctx.task_store.list(name="po_propose")[-1]
        _deliver_done(method, ctx, propose_view, {"status": "executed"})
        probe_view = ctx.task_store.list(name="po_probe")[-1]
        _deliver_done(method, ctx, probe_view, {"status": "executed", "jobs": []})
        gate_view = ctx.task_store.list(name="po_gate")[-1]
        assert _deliver_done(method, ctx, gate_view, {"decision": "report"}) == []

        # Now t_base ALSO fails -> 0 active trains remain -> po_report must be dispatched!
        last_fail_actions = _deliver_failed(method, ctx, t_base, reason=FailReason.EXIT, message="exit 1")
        assert len(last_fail_actions) == 1
        assert isinstance(last_fail_actions[0], Task) and last_fail_actions[0].name == "po_report"

    def test_po_report_failure_attention_and_resumed_retry(self, tmp_path: Path) -> None:
        method, ctx = self._make_method_and_ctx(tmp_path)
        probe_view = self._start_and_advance_to_node(method, ctx, "po_probe")
        _deliver_done(method, ctx, probe_view, {"status": "executed", "jobs": []})
        gate_view = ctx.task_store.list(name="po_gate")[-1]
        _deliver_done(method, ctx, gate_view, {"decision": "report"})
        report_view = ctx.task_store.list(name="po_report")[-1]

        # 1. po_report fails -> sets retry=True and returns [Attention(failure)]
        fail_actions = _deliver_failed(method, ctx, report_view, message="report write failed")
        assert len(fail_actions) == 1 and isinstance(fail_actions[0], Attention)
        assert "po_report" in fail_actions[0].message
        assert ctx.state.get("retry") is True

        # 2. Resumed -> pops retry and re-enters po_report
        resumed_actions = method.on_event(ctx, Resumed(after=15.0))
        assert ctx.state.get("retry") is None
        assert len(resumed_actions) == 1 and isinstance(resumed_actions[0], Task)
        assert resumed_actions[0].name == "po_report"
        report_retry_view = ctx.task_store.register(resumed_actions[0], status="running")

        # 3. Extra Resumed when retry is unset -> returns []
        assert method.on_event(ctx, Resumed(after=5.0)) == []

        # 4. Retry of po_report succeeds -> Finish("completed")
        fin = _deliver_done(method, ctx, report_retry_view, {"status": "completed", "reason": "ok"})
        assert len(fin) == 1 and isinstance(fin[0], Finish) and fin[0].reason == "completed"

    def test_unexpected_task_name_and_direct_note_rejected(self, tmp_path: Path) -> None:
        method, ctx = self._make_method_and_ctx(tmp_path)
        method.on_event(ctx, Started())

        with pytest.raises(ValueError, match="reject"):
            method.on_event(ctx, Note(text="inject something"))

        bogus_view = ctx.task_store.register(
            Task(kind=TaskKind.SCRIPT, name="bogus_node", argv=["true"]),
            status="done",
        )
        with pytest.raises(RuntimeError):
            method.on_event(ctx, TaskDone(task=bogus_view))

    def test_deterministic_replay_produces_identical_state_and_panels(self, tmp_path: Path) -> None:
        def run_trace(sub: Path) -> tuple[dict[str, Any], list[list[dict[str, Any]]]]:
            m, c = self._make_method_and_ctx(sub, max_rounds=2)
            p_view = self._start_and_advance_to_node(m, c, "po_probe")
            _deliver_done(
                m,
                c,
                p_view,
                {"status": "executed", "jobs": [{"vid": "v1", "argv": ["echo", "1"]}]},
            )
            tr = c.task_store.list(name="train")[-1]
            gt = c.task_store.list(name="po_gate")[-1]
            _deliver_done(m, c, gt, {"decision": "report"})
            _deliver_done(m, c, tr, {"accuracy": 0.95})
            rep = c.task_store.list(name="po_report")[-1]
            _deliver_done(m, c, rep, {"status": "succeeded", "reason": "v1 best"})
            return copy.deepcopy(c.state), copy.deepcopy(c.published_batches)

        s1, p1 = run_trace(tmp_path / "run_a")
        s2, p2 = run_trace(tmp_path / "run_b")
        # Normalize workspace path strings before comparing
        assert json.dumps(p1, sort_keys=True) == json.dumps(p2, sort_keys=True)
        assert s1["round"] == s2["round"] and s1["closing"] == s2["closing"] and s1["node"] == s2["node"]


# ---------------------------------------------------------------------------
# 3. gate_node.sh Standalone Execution & Delegation Tests
# ---------------------------------------------------------------------------


class TestGateNodeScript:
    def test_gate_script_is_executable_and_handles_all_decision_branches(self, tmp_path: Path) -> None:
        assert GATE_SCRIPT.is_file(), f"Missing {GATE_SCRIPT}"
        assert os.access(GATE_SCRIPT, os.X_OK), f"{GATE_SCRIPT} must be executable (chmod +x)"

        ws = tmp_path / "artifacts" / "prof-opt"
        ws.mkdir(parents=True, exist_ok=True)
        out_json = tmp_path / "gate_out.json"

        def run_gate(max_rounds: int = 3, idle_cap: int = 2, extra_env: Mapping[str, str] | None = None) -> dict[str, Any]:
            if out_json.exists():
                out_json.unlink()
            env = {
                **os.environ,
                "PROF_OPT_WORKSPACE": str(ws),
                "GROVE_OUTPUT_JSON": str(out_json),
                **(dict(extra_env) if extra_env else {}),
            }
            proc = subprocess.run(
                [
                    "bash",
                    str(GATE_SCRIPT),
                    "--max-rounds",
                    str(max_rounds),
                    "--idle-round-cap",
                    str(idle_cap),
                ],
                env=env,
                capture_output=True,
                text=True,
                check=True,
            )
            file_payload = json.loads(out_json.read_text(encoding="utf-8"))
            stdout_payload = json.loads(proc.stdout.strip().splitlines()[-1])
            assert file_payload == stdout_payload
            return file_payload

        # 1. Round 1 of 3, idle 0 of 2 -> loop
        (ws / "state.json").write_text(
            json.dumps({"completed_rounds": 1, "idle_rounds": 0, "winner_found": False}),
            encoding="utf-8",
        )
        res_loop = run_gate(max_rounds=3, idle_cap=2)
        assert res_loop["decision"] == "loop"
        assert res_loop["reason"]

        # 2. Max rounds cap reached (3 of 3) -> report
        (ws / "state.json").write_text(
            json.dumps({"completed_rounds": 3, "idle_rounds": 0, "winner_found": False}),
            encoding="utf-8",
        )
        res_cap = run_gate(max_rounds=3, idle_cap=2)
        assert res_cap["decision"] == "report"
        assert "max_rounds" in res_cap["reason"] or "3" in res_cap["reason"]

        # 3. Idle round cap reached (2 of 2) -> report
        (ws / "state.json").write_text(
            json.dumps({"completed_rounds": 2, "idle_rounds": 2, "winner_found": False}),
            encoding="utf-8",
        )
        res_idle = run_gate(max_rounds=5, idle_cap=2)
        assert res_idle["decision"] == "report"
        assert "idle" in res_idle["reason"].lower()

        # 4. Early winner succeeded -> report
        (ws / "state.json").write_text(
            json.dumps({"completed_rounds": 1, "idle_rounds": 0, "winner_found": True}),
            encoding="utf-8",
        )
        res_win = run_gate(max_rounds=5, idle_cap=2)
        assert res_win["decision"] == "report"

        # 5. Fallback to rounds/*.json history directory when state.json is absent
        (ws / "state.json").unlink()
        rounds_dir = ws / "rounds"
        rounds_dir.mkdir(parents=True, exist_ok=True)
        (rounds_dir / "round_01.json").write_text(json.dumps({"status": "probed", "idle": False}), encoding="utf-8")
        assert run_gate(max_rounds=2, idle_cap=2)["decision"] == "loop"
        (rounds_dir / "round_02.json").write_text(json.dumps({"status": "probed", "idle": False}), encoding="utf-8")
        assert run_gate(max_rounds=2, idle_cap=2)["decision"] == "report"

        # 6. Delegation to deployed $PROF_OPT_WORKSPACE/scripts/gate_node.sh without infinite recursion
        ws_scripts = ws / "scripts"
        ws_scripts.mkdir(parents=True, exist_ok=True)
        ws_gate = ws_scripts / "gate_node.sh"
        ws_gate.write_text(
            '#!/usr/bin/env bash\n'
            'set -euo pipefail\n'
            'payload=\'{"decision":"report","reason":"custom_workspace_gate"}\'\n'
            '[ -n "${GROVE_OUTPUT_JSON:-}" ] && printf "%s\\n" "$payload" > "$GROVE_OUTPUT_JSON"\n'
            'printf "%s\\n" "$payload"\n',
            encoding="utf-8",
        )
        ws_gate.chmod(0o755)
        res_delegated = run_gate(max_rounds=10, idle_cap=5)
        assert res_delegated == {"decision": "report", "reason": "custom_workspace_gate"}


# ---------------------------------------------------------------------------
# 4. Web Panels (PanelValidator + SVG Rendering) & Host Agent Compilation
# ---------------------------------------------------------------------------


class TestProfOptPanelsAndHostCompilation:
    def test_panels_validate_with_zero_issues_and_render_valid_svg_and_cards(self, tmp_path: Path) -> None:
        loaded = load_method(tmp_path, "prof_opt")
        ctx = _FakeContext(tmp_path, max_rounds=4)
        method = loaded.instance

        a0 = method.on_event(ctx, Started())
        t_flat = ctx.task_store.register(a0[0], status="running")
        _deliver_done(method, ctx, t_flat, {"flatten_passed": True})
        t_con = ctx.task_store.list(name="po_contract")[-1]
        _deliver_done(method, ctx, t_con, {"viable": True})
        t_base = ctx.task_store.list(name="po_baseline")[-1]
        _deliver_done(
            method,
            ctx,
            t_base,
            {"status": "executed", "jobs": [{"vid": "baseline", "argv": ["python3", "train.py"]}]},
        )
        t_prop = ctx.task_store.list(name="po_propose")[-1]
        # Trigger a failure -> po_repair so steps panel exercises failed + running repair loop back-edge
        _deliver_done(method, ctx, t_prop, {"status": "failed", "error": "dim mismatch"})

        assert ctx.validation_issues == []
        panels = ctx.published_batches[-1]
        panel_ids = [p["id"] for p in panels]
        assert "po-flow" in panel_ids
        assert "po-stats" in panel_ids
        assert "po-trains" in panel_ids

        # 1. Inspect po-flow steps structure & parse rendered SVG XML
        flow_panel = next(p for p in panels if p["id"] == "po-flow")
        assert flow_panel["type"] == "steps"
        steps = flow_panel["data"]["steps"]
        assert tuple(st["id"] for st in steps) == EXPECTED_EIGHT_NODES
        for st in steps:
            assert st["status"] in VALID_NODE_STATES
            assert st["ref"] == {"name": st["id"]}
            assert isinstance(st["next"], list)
            for edge in st["next"]:
                assert edge["to"] in EXPECTED_EIGHT_NODES
                assert edge["kind"] in VALID_STEP_EDGE_KINDS

        svg_markup, legend_html = render_panel_svg(flow_panel, width=860)
        parsed_svg = ET.fromstring(svg_markup)
        assert parsed_svg.tag.endswith("svg")
        assert "po_propose" in svg_markup and "po_repair" in svg_markup
        assert legend_html

        # 2. Inspect po-stats pinned items & render all panels to HTML cards
        pinned = extract_pinned_stats(panels)
        pinned_ids = {item["id"] for item in pinned}
        assert len(pinned) >= 2
        assert "round" in pinned_ids
        assert "trains" in pinned_ids

        for p in panels:
            card_html = render_panel(p)
            assert f'data-panel-id="{p["id"]}"' in card_html

    def test_po_trains_table_best_first_ranking_and_2000_point_downsampling(self, tmp_path: Path) -> None:
        loaded = load_method(tmp_path, "prof_opt")
        ctx = _FakeContext(tmp_path, max_rounds=5)
        method = loaded.instance

        a0 = method.on_event(ctx, Started())
        t_flat = ctx.task_store.register(a0[0], status="running")
        _deliver_done(method, ctx, t_flat, {"flatten_passed": True})
        t_con = ctx.task_store.list(name="po_contract")[-1]
        _deliver_done(method, ctx, t_con, {"viable": True})
        t_base = ctx.task_store.list(name="po_baseline")[-1]
        _deliver_done(
            method,
            ctx,
            t_base,
            {"status": "executed", "jobs": [{"vid": "baseline", "argv": ["python3", "train.py"]}]},
        )
        t_prop = ctx.task_store.list(name="po_propose")[-1]
        _deliver_done(method, ctx, t_prop, {"status": "executed", "vid": "v001"})
        t_probe = ctx.task_store.list(name="po_probe")[-1]
        _deliver_done(
            method,
            ctx,
            t_probe,
            {"status": "executed", "jobs": [{"vid": "v001", "argv": ["python3", "train.py", "v001"]}]},
        )

        t_train_base, t_train_v1 = ctx.task_store.list(name="train")
        _deliver_done(method, ctx, t_train_base, {"val_acc": 0.910})
        _deliver_done(method, ctx, t_train_v1, {"val_acc": 0.925})

        trains_panel = next(p for p in ctx.published_batches[-1] if p["id"] == "po-trains")
        assert trains_panel["data"]["direction"] == "max"
        assert trains_panel["data"]["rows"][0][0] == "v001"
        assert trains_panel["data"]["rows"][1][0] == "baseline"
        rendered_table = render_panel(trains_panel)
        assert '<span class="v first">0.925</span>' in rendered_table

        # Inject > 2100 lower-is-better loss records to verify direction="min" + <=2000 downsampling
        ctx.state["trains"] = [
            {
                "seq": i + 1,
                "task_id": f"synthetic-{i + 1}",
                "vid": f"v{i + 1:04d}",
                "source": "po_probe",
                "round": i + 1,
                "status": "done",
                "metric": round(0.10 + i * 0.001, 4),
                "metric_dir": "min",
                "duration": 1.0,
                "outcome": "ok",
            }
            for i in range(2150)
        ]
        method.on_event(ctx, Resumed(after=1.0))
        assert ctx.validation_issues == []
        sampled_panel = next(p for p in ctx.published_batches[-1] if p["id"] == "po-trains")
        assert sampled_panel["data"]["direction"] == "min"
        assert len(sampled_panel["data"]["rows"]) <= 1800
        assert sampled_panel["data"]["rows"][0][0] == "v0001"
        assert "已抽样" in sampled_panel["caption"]

    @pytest.mark.parametrize("host_name,cfg_dir", [(HostName.CLAUDE, ".claude"), (HostName.CAC, ".cac")])
    def test_install_host_compiles_all_seven_host_neutral_agents_for_claude_and_cac(
        self, tmp_path: Path, host_name: HostName, cfg_dir: str
    ) -> None:
        # Audit raw agent files for strict host-neutrality & required operational instructions
        for role in AGENT_ROLES:
            agent_path = METHOD_DIR / "agents" / f"{role}.md"
            assert agent_path.is_file(), f"Missing agent role file {agent_path}"
            raw = agent_path.read_text(encoding="utf-8")
            assert raw.startswith("---\n"), f"{agent_path} missing YAML frontmatter"
            _, fm_text, body = raw.split("---\n", 2)
            assert f"name: {role}" in fm_text
            assert "tools: [read, write, edit, bash, glob, grep]" in fm_text
            assert "{{" not in body and "}}" not in body, f"{agent_path} body must contain zero template variables"
            for forbidden_host_tok in ("mcp__grove__", "grove_grove_", "run_in_background", "TaskOutput"):
                assert forbidden_host_tok not in body, f"{agent_path} leaks host token {forbidden_host_tok!r}"
            assert "output.json" in body
            assert "grove_done" in body

        assert "gate_node.sh" in (METHOD_DIR / "agents" / "po_flatten.md").read_text(encoding="utf-8")
        assert "grove_watch" in (METHOD_DIR / "agents" / "po_contract.md").read_text(encoding="utf-8")
        assert "grove_watch" in (METHOD_DIR / "agents" / "po_probe.md").read_text(encoding="utf-8")

        # Install into isolated project for claude / cac and verify compiled files & verbatim body preservation
        proj = tmp_path / f"proj_{host_name.value}"
        proj.mkdir(parents=True, exist_ok=True)
        receipt = install_host(proj, host=host_name, method_ref="prof_opt")
        assert "prof_opt" in receipt.method_names

        agents_out_dir = proj / cfg_dir / "agents"
        for role in AGENT_ROLES:
            compiled_path = agents_out_dir / f"grove-prof_opt-{role}.md"
            assert compiled_path.is_file(), f"Missing compiled agent {compiled_path}"
            compiled_text = compiled_path.read_text(encoding="utf-8")
            _, c_fm, c_body = compiled_text.split("---\n", 2)
            assert f"name: grove-prof_opt-{role}" in c_fm
            assert "mcp__grove__grove_done" in c_fm
            assert "mcp__grove__grove_watch" in c_fm
            orig_body = (METHOD_DIR / "agents" / f"{role}.md").read_text(encoding="utf-8").split("---\n", 2)[2]
            assert c_body == orig_body

    @pytest.mark.parametrize("host_name", [HostName.CLAUDE, HostName.CAC, HostName.CODEX, HostName.OPENCODE])
    def test_install_host_supports_all_four_registered_hosts(
        self, tmp_path: Path, host_name: HostName
    ) -> None:
        proj = tmp_path / f"proj_all_hosts_{host_name.value}"
        proj.mkdir(parents=True, exist_ok=True)
        receipt = install_host(proj, host=host_name, method_ref="prof_opt")
        assert "prof_opt" in receipt.method_names
        assert len(receipt.written_files) >= 7


# ---------------------------------------------------------------------------
# 5. Full Real RuntimeEngine E2E Integration Tests
# ---------------------------------------------------------------------------


def _setup_e2e_prof_opt_project(proj_dir: Path, *, max_rounds: int = 2) -> Path:
    proj_dir.mkdir(parents=True, exist_ok=True)
    (proj_dir / "model").mkdir(parents=True, exist_ok=True)
    (proj_dir / "model" / "resnet.py").write_text("class TinyModel:\n    pass\n", encoding="utf-8")

    train_script = proj_dir / "run_train.py"
    train_script.write_text(
        "import json, os, sys, time\n"
        "vid = sys.argv[1]\n"
        "acc = float(sys.argv[2])\n"
        "gpu_tok = os.environ.get('CUDA_VISIBLE_DEVICES', '')\n"
        "print(f'starting train vid={vid} gpu={gpu_tok}', flush=True)\n"
        "time.sleep(0.15)\n"
        "payload = {'vid': vid, 'val_acc': acc, 'gpu': gpu_tok, 'status': 'ok'}\n"
        "out_path = os.environ.get('GROVE_OUTPUT_JSON', '')\n"
        "if out_path:\n"
        "    with open(out_path, 'w', encoding='utf-8') as fh:\n"
        "        json.dump(payload, fh)\n"
        "print(json.dumps(payload), flush=True)\n",
        encoding="utf-8",
    )

    (proj_dir / "grove.yml").write_text(
        "method: prof_opt\n"
        "run:\n"
        "  max_parallel: 1\n"
        "  resources:\n"
        "    gpu:\n"
        "      tokens: ['0', '1']\n"
        "      env:\n"
        "        CUDA_VISIBLE_DEVICES: '{token}'\n"
        "inputs:\n"
        f"  project_root: {json.dumps(str(proj_dir))}\n"
        "  model_path: model/resnet.py\n"
        "  latency_reduction_min: 0.35\n"
        "  accuracy_budget: 0.02\n"
        "  profile_chip: '6613'\n"
        f"  max_rounds: {max_rounds}\n"
        "  idle_round_cap: 3\n",
        encoding="utf-8",
    )
    return train_script


class TestProfOptRuntimeEngineE2E:
    def test_runtime_engine_rejects_grove_note(self, tmp_path: Path) -> None:
        proj = tmp_path / "proj_note_reject"
        _setup_e2e_prof_opt_project(proj, max_rounds=1)
        engine = RuntimeEngine(proj)
        started = engine.start_or_resume()
        run_id = started["run_id"]

        with pytest.raises(NoteRejectedError, match="notes: reject"):
            engine.add_note(run_id, "try depthwise separable conv")

    def test_full_runtime_engine_e2e_with_real_gate_script_watch_concurrent_trains_repair_and_report_retry(
        self, tmp_path: Path
    ) -> None:
        proj = tmp_path / "proj_e2e"
        train_script = _setup_e2e_prof_opt_project(proj, max_rounds=2)
        ws_dir = proj / "artifacts" / "prof-opt"
        engine = RuntimeEngine(proj)

        started = engine.start_or_resume()
        run_id = started["run_id"]
        rdir = engine.run_dir(run_id)

        def claim_single_agent(expected_role: str) -> dict[str, Any]:
            step = engine.next_step(run_id)
            assert len(step["dispatch"]) == 1, f"Expected 1 dispatch for {expected_role}, got {step}"
            disp = step["dispatch"][0]
            assert disp["role"] == expected_role
            return disp

        def finish_agent(disp: dict[str, Any], output_obj: Mapping[str, Any], *, status: str = "ok") -> None:
            tdir = rdir / "tasks" / disp["task_id"]
            if status == "ok":
                (tdir / "output.json").write_text(json.dumps(dict(output_obj)), encoding="utf-8")
            engine.complete_task(
                run_id,
                disp["task_id"],
                disp["dispatch"],
                status=status,
                summary=f"{disp['role']} -> {status}",
            )

        # 1. po_flatten deploys gate_node.sh into $PROF_OPT_WORKSPACE/scripts/gate_node.sh
        d_flat = claim_single_agent("po_flatten")
        (ws_dir / "scripts").mkdir(parents=True, exist_ok=True)
        deployed_gate = ws_dir / "scripts" / "gate_node.sh"
        deployed_gate.write_bytes(GATE_SCRIPT.read_bytes())
        deployed_gate.chmod(0o755)
        (ws_dir / "state.json").write_text(
            json.dumps({"completed_rounds": 0, "idle_rounds": 0, "winner_found": False}),
            encoding="utf-8",
        )
        finish_agent(d_flat, {"flatten_passed": True})

        # 2. po_contract uses real grove_watch (engine.watch_subprocess) to probe a live command.
        # The window is an upper bound that only matters if the probe does not end; starting two
        # Python processes (the wrapper and the probe) can take seconds on Windows.
        d_con = claim_single_agent("po_contract")
        watch_res = engine.watch_subprocess(
            run_id,
            d_con["task_id"],
            argv=[sys.executable, "-c", "print('CONTRACT_PROBE_OK', flush=True)"],
            timeout=30,
        )
        assert watch_res["terminal"] is True
        assert watch_res["exit_code"] == 0
        assert "CONTRACT_PROBE_OK" in watch_res["log_tail"]
        finish_agent(d_con, {"viable": True})

        # 3. po_baseline spawns real detached train #1 (baseline) and immediately advances to po_propose
        d_base = claim_single_agent("po_baseline")
        finish_agent(
            d_base,
            {
                "status": "executed",
                "jobs": [
                    {
                        "vid": "baseline",
                        "argv": [sys.executable, str(train_script), "baseline", "0.910"],
                        "resources": {"gpu": 1},
                    }
                ],
            },
        )

        # 4. Round 0 po_propose self-reports failure -> po_repair reruns po_propose -> succeeds
        d_prop_fail = claim_single_agent("po_propose")
        finish_agent(d_prop_fail, {"status": "failed", "error": "channel mismatch in block3"})

        d_repair = claim_single_agent("po_repair")
        order_text = (proj / d_repair["order_path"]).read_text(encoding="utf-8")
        assert "po_propose" in order_text and "channel mismatch" in order_text
        finish_agent(d_repair, {"action": "rerun", "target": "po_propose"})

        d_prop_ok = claim_single_agent("po_propose")
        finish_agent(d_prop_ok, {"status": "executed", "vid": "v001"})

        # 5. Round 0 po_probe updates state.json (completed_rounds=1), spawns detached train #2 (v001),
        #    and triggers real po_gate script -> decision="loop" -> Round 1 po_propose!
        d_probe_r0 = claim_single_agent("po_probe")
        (ws_dir / "state.json").write_text(
            json.dumps({"completed_rounds": 1, "idle_rounds": 0, "winner_found": False}),
            encoding="utf-8",
        )
        finish_agent(
            d_probe_r0,
            {
                "status": "executed",
                "jobs": [
                    {
                        "vid": "v001",
                        "argv": [sys.executable, str(train_script), "v001", "0.914"],
                        "resources": {"gpu": 1},
                    }
                ],
            },
        )

        # Wait for real po_gate script to finish and transition to Round 1 po_propose
        # (background baseline train may finish right before po_gate, waking wait_for_change once early)
        gate_deadline = time.monotonic() + 15.0
        d_prop_r1: dict[str, Any] | None = None
        seen_headlines: list[str] = []
        while time.monotonic() < gate_deadline:
            wait_gate_0 = engine.wait_for_change(run_id, seconds=2)
            # The gate is a real process, so a window can expire with nothing changed while it is
            # still running; what must hold is that a change, when there is one, ends the wait.
            assert not wait_gate_0["changed"] or wait_gate_0["terminal"] is True
            step_r1 = engine.next_step(run_id)
            if step_r1.get("headline"):
                seen_headlines.append(str(step_r1["headline"]))
            if step_r1["dispatch"]:
                assert len(step_r1["dispatch"]) == 1 and step_r1["dispatch"][0]["role"] == "po_propose"
                d_prop_r1 = step_r1["dispatch"][0]
                break
            time.sleep(0.05)

        assert d_prop_r1 is not None, "Timed out waiting for po_gate -> Round 1 po_propose dispatch"
        assert any("Round 1/2" in h for h in seen_headlines), f"Expected Round 1/2 notification in {seen_headlines}"
        assert "Round 1/2" in (engine.get_status(run_id).get("headline") or "")
        finish_agent(d_prop_r1, {"status": "executed", "vid": "v002"})

        # 6. Round 1 po_probe updates state.json (completed_rounds=2 == max_rounds) -> po_gate returns "report"
        d_probe_r1 = claim_single_agent("po_probe")
        (ws_dir / "state.json").write_text(
            json.dumps({"completed_rounds": 2, "idle_rounds": 0, "winner_found": False}),
            encoding="utf-8",
        )
        finish_agent(d_probe_r1, {"status": "executed", "jobs": []})

        # Wait until po_gate and both detached train jobs finish and po_report becomes ready
        deadline = time.monotonic() + 15.0
        d_report_1: dict[str, Any] | None = None
        while time.monotonic() < deadline:
            engine.wait_for_change(run_id, seconds=2)
            st = engine.next_step(run_id)
            if st["dispatch"]:
                assert len(st["dispatch"]) == 1
                d_report_1 = st["dispatch"][0]
                break
            time.sleep(0.05)

        assert d_report_1 is not None and d_report_1["role"] == "po_report"

        # 7. Simulate po_report failure -> RunStatus.ATTENTION -> Resume -> po_report retry -> FINISHED!
        engine.complete_task(
            run_id,
            d_report_1["task_id"],
            d_report_1["dispatch"],
            status="failed",
            summary="transient report error",
        )
        attn_status = engine.get_status(run_id)
        assert attn_status["status"] == str(RunStatus.ATTENTION)
        assert "po_report" in (attn_status["attention_message"] or "")

        resumed = engine.start_or_resume(run_id)
        assert resumed["status"] == str(RunStatus.RUNNING)
        d_report_2 = claim_single_agent("po_report")
        finish_agent(
            d_report_2,
            {"status": "succeeded", "winner": "v001", "reason": "42% latency drop within accuracy budget"},
        )

        # 8. Verify terminal FINISHED state, single po_report prior to retry, 4D GPU telemetry, and exported archive!
        final_step = engine.next_step(run_id)
        assert final_step["status"] == str(RunStatus.FINISHED)
        assert "finished" in final_step
        assert final_step["finished"]["reason"] == "completed"
        assert "succeeded" in final_step["finished"]["summary"]

        final_status = engine.get_status(run_id)
        assert final_status["metrics"]["resource_seconds"].get("gpu", 0.0) > 0.0

        views_payload = json.loads((rdir / "views.json").read_text(encoding="utf-8"))
        assert views_payload["issues"] == []
        assert {p["id"] for p in views_payload["panels"]} == {"po-flow", "po-stats", "po-trains"}

        summary_json = json.loads((rdir / "summary.json").read_text(encoding="utf-8"))
        assert summary_json["dropped_panel_issues"] == []
        report_tasks = [t for t in summary_json["tasks"] if t["name"] == "po_report"]
        # Exactly 1 initial po_report + 1 resumed retry after explicit failure = 2 total (never double-dispatched by drain)
        assert len(report_tasks) == 2
        assert (rdir / "run-page.html").is_file()
        assert (rdir / "summary.md").is_file()
