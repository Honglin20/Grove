"""Comprehensive tests for Atlas (methods/atlas), atlas-synthetic, and 6-method panel alignment."""

from __future__ import annotations

import ast
import importlib.util
import json
import random
import subprocess
import sys
from collections.abc import Iterable, Mapping, Sequence
from pathlib import Path
from types import MappingProxyType
from typing import Any

import pytest

from grove.api import (
    Action,
    Attention,
    CommitInfo,
    CommitQueryProtocol,
    ContextProtocol,
    Event,
    Finish,
    RunPaths,
    Started,
    Task,
    TaskDone,
    TaskError,
    TaskFailed,
    TaskQueryProtocol,
    TaskView,
)
from grove.plot.validator import PanelValidator
from grove.runtime.loader import load_method
from grove.spec import FailReason, TaskKind, TaskStatus

REPO_ROOT = Path(__file__).resolve().parents[2]
ATLAS_DIR = REPO_ROOT / "methods" / "atlas"
EXAMPLE_DIR = REPO_ROOT / "examples" / "atlas-synthetic"


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _load_atlas_sub(name: str) -> Any:
    loaded = load_method(REPO_ROOT, "atlas")
    pkg = loaded.method_cls.__module__.rsplit(".", 1)[0]
    full = f"{pkg}.{name}"
    if full in sys.modules:
        return sys.modules[full]
    spec = importlib.util.spec_from_file_location(full, ATLAS_DIR / f"{name}.py")
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    mod.__package__ = pkg
    sys.modules[full] = mod
    spec.loader.exec_module(mod)
    return mod


class _MiniTasks(TaskQueryProtocol):
    def __init__(self) -> None:
        self._items: dict[str, TaskView] = {}

    def put(self, tv: TaskView) -> None:
        self._items[tv.id] = tv

    def get(self, task_id: str) -> TaskView | None:
        return self._items.get(task_id)

    def list(
        self,
        *,
        status: TaskStatus | str | Iterable[TaskStatus | str] | None = None,
        name: str | Iterable[str] | None = None,
    ) -> list[TaskView]:
        return list(self._items.values())


class _MiniCommits(CommitQueryProtocol):
    def get(self, task_id: str) -> CommitInfo | None:
        return None


class _Driver:
    """Drives AtlasMethod while validating every ctx.publish & ctx.publish_node call."""

    def __init__(
        self,
        tmp_path: Path,
        *,
        project_dir: Path | None = None,
        overrides: Mapping[str, Any] | None = None,
        seed: int = 123,
    ) -> None:
        self.loaded = load_method(REPO_ROOT, "atlas")
        self.method = self.loaded.method_cls()
        raw_inputs: dict[str, Any] = {
            "model_paths": ["model.py"],
            "primary_metric": "val_loss",
            "primary_direction": "min",
            "rounds": 1,
            "final_top": 2,
            "lineages": 3,
            "seeds": 2,
            "view_min_train": 16,
            "latency_cmd": [sys.executable, "-c", "print(0.25)"],
            "enable_latency": True,
            "full_train_cmd": [
                sys.executable,
                str(EXAMPLE_DIR / "eval.py"),
                "--out-dir",
                "{out_dir}",
                "--cand-id",
                "{cand_id}",
            ],
            **(dict(overrides or {})),
        }
        self.inputs = self.loaded.validate_inputs(raw_inputs)
        self.state: dict[str, Any] = {}
        self.run_dir = tmp_path / "run"
        self.run_dir.mkdir(parents=True, exist_ok=True)
        self.proj_dir = project_dir or tmp_path / "proj"
        self.proj_dir.mkdir(parents=True, exist_ok=True)
        self.paths = RunPaths(
            run_dir=self.run_dir,
            work_dir=self.run_dir / "work",
            method_dir=ATLAS_DIR,
            project_dir=self.proj_dir,
        )
        self.tasks = _MiniTasks()
        self.commits = _MiniCommits()
        self.validator = PanelValidator()
        self.latest_panels: list[dict[str, Any]] = []
        self.node_panels: dict[str, list[dict[str, Any]]] = {}
        self.collected: list[dict[str, Any]] = []
        self.headlines: list[str] = []
        self._seq = 0
        self._seed = seed

    def _make_ctx(self) -> ContextProtocol:
        drv = self

        class _Ctx(ContextProtocol):
            def __init__(self) -> None:
                self.state = drv.state
                self.inputs = MappingProxyType(dict(drv.inputs))
                self.env = MappingProxyType({})
                self.paths = drv.paths
                self.tasks = drv.tasks
                self.commits = drv.commits
                self.rng = random.Random(f"{drv._seed}:{drv._seq}")

            @property
            def wall_seconds(self) -> float:
                return float(drv._seq)

            def publish(self, panels: Sequence[Mapping[str, Any]]) -> list[Any]:
                valid, issues = drv.validator.validate_panels(panels)
                assert issues == [], f"Panel validation failed: {issues}"
                drv.latest_panels = valid
                return issues

            def publish_node(self, node_id: str, panels: Sequence[Mapping[str, Any]]) -> list[Any]:
                valid, issues = drv.validator.validate_panels(panels)
                assert issues == [], f"Node panel validation failed for {node_id}: {issues}"
                drv.node_panels[node_id] = valid
                return issues

            def collect(self, records: Any) -> list[Any]:
                items = records if isinstance(records, list) else [records]
                drv.collected.extend(items)
                return []

            def headline(self, text: str, notify: bool = False) -> None:
                drv.headlines.append(text)

            def log(self, text: str) -> None:
                pass

        return _Ctx()

    def make_view(self, task: Task, tid: str) -> TaskView:
        tdir = self.run_dir / "tasks" / tid
        tdir.mkdir(parents=True, exist_ok=True)
        tv = TaskView(
            id=tid,
            name=task.name,
            kind=task.kind,
            status=TaskStatus.RUNNING,
            dir=tdir,
            role=task.role,
            title=task.title,
            meta=task.meta,
        )
        self.tasks.put(tv)
        return tv

    def send(self, event: Event) -> list[Action]:
        self._seq += 1
        return self.method.on_event(self._make_ctx(), event)


def _run_script_task(task: Task) -> tuple[int, str]:
    assert task.argv is not None
    proc = subprocess.run(list(task.argv), capture_output=True, text=True, check=False)
    return proc.returncode, proc.stdout + proc.stderr


# ---------------------------------------------------------------------------
# 1. Static Boundaries & Manifest
# ---------------------------------------------------------------------------


def test_atlas_manifest_and_agents_concise() -> None:
    loaded = load_method(REPO_ROOT, "atlas")
    assert loaded.name == "atlas"
    agent_files = sorted((ATLAS_DIR / "agents").glob("*.md"))
    assert len(agent_files) == 6
    for af in agent_files:
        lines = af.read_text(encoding="utf-8").splitlines()
        assert len(lines) <= 80, f"{af.name} exceeds 80 lines ({len(lines)})"


def test_atlas_ast_only_stdlib_and_grove_api() -> None:
    stdlib = set(sys.stdlib_module_names)
    violations: list[str] = []
    for py_file in sorted(ATLAS_DIR.rglob("*.py")):
        if "references" in py_file.parts:
            continue
        tree = ast.parse(py_file.read_text(encoding="utf-8"), filename=str(py_file))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    top = alias.name.split(".")[0]
                    if top not in stdlib and alias.name != "grove.api":
                        violations.append(f"{py_file.name}:{node.lineno} import {alias.name}")
            elif isinstance(node, ast.ImportFrom):
                if node.level > 0:
                    continue
                mod = node.module or ""
                top = mod.split(".")[0]
                if mod == "grove.api" or top in stdlib:
                    continue
                violations.append(f"{py_file.name}:{node.lineno} from {mod} import ...")
    assert not violations, "Forbidden imports in methods/atlas:\n" + "\n".join(violations)


# ---------------------------------------------------------------------------
# 2. Leakage, Views, Scoring & Pruning
# ---------------------------------------------------------------------------


def test_group_bucketing_zero_leakage_and_raw_test_isolation() -> None:
    views = _load_atlas_sub("views")
    group_ids = [f"g{i // 4}" for i in range(80)]
    buckets = views.bucket_groups(group_ids)
    ok, errs = views.check_no_leakage(buckets, group_ids)
    assert ok, errs

    # Overlap in raw test hash MUST fail
    bad_ok, bad_errs = views.check_no_leakage(
        buckets, group_ids, pool_hashes=["h1", "h2"], raw_test_hashes=["h2", "h3"]
    )
    assert not bad_ok and any("哈希" in e for e in bad_errs)

    # Synthetic example has zero hash overlap between pool and raw test
    spec = importlib.util.spec_from_file_location("syn_model_chk", EXAMPLE_DIR / "model.py")
    assert spec is not None and spec.loader is not None
    syn = importlib.util.module_from_spec(spec)
    sys.modules["syn_model_chk"] = syn
    spec.loader.exec_module(syn)
    assert not ({r["hash"] for r in syn.POOL_DATA} & {r["hash"] for r in syn.RAW_TEST_DATA})
    assert not ({r["group_id"] for r in syn.POOL_DATA} & {r["group_id"] for r in syn.RAW_TEST_DATA})


def test_scoring_direction_pareto_and_small_y_selection() -> None:
    scoring = _load_atlas_sub("scoring")
    assert scoring.z_score(0.8, 1.0, 0.1, "min") == pytest.approx(2.0)
    neg_inf = scoring.direction_score("latency", -2.0, 0.5, 1.0, accuracy_tolerance=1.0, dual_objective=True)
    assert neg_inf == float("-inf")
    assert scoring.direction_score("latency", -0.5, 0.5, 1.0, accuracy_tolerance=1.0, dual_objective=True) > 0.0
    assert scoring.direction_score("latency", 1.5, 2.0, 1.0, dual_objective=False) == pytest.approx(1.5)

    cands = [
        {"id": "c1", "agg_a": 2.0, "latency": 2.0, "outcome": "ok", "params": 100, "change_categories": ["scale"]},
        {
            "id": "c2",
            "agg_a": 0.5,
            "latency": 0.5,
            "outcome": "ok",
            "params": 20,
            "change_categories": ["decomposition"],
        },
        {
            "id": "c3",
            "agg_a": 0.2,
            "latency": 1.5,
            "outcome": "ok",
            "params": 50,
            "change_categories": ["representation"],
        },
        {
            "id": "c4",
            "agg_a": 0.8,
            "latency": 1.2,
            "outcome": "ok",
            "params": 80,
            "change_categories": ["routing_attention"],
            "lowfi_underestimated": True,
        },
        {
            "id": "c5",
            "agg_a": -0.2,
            "latency": 1.1,
            "outcome": "ok",
            "params": 120,
            "change_categories": ["normalization"],
        },
    ]
    front = scoring.pareto_front_ids(cands)
    assert front == {"c1", "c2", "c4"}
    assert len(scoring.select_final_candidates(cands, 1, dual_objective=True, final_priority="accuracy")) == 1
    assert {x["id"] for x in scoring.select_final_candidates(cands, 2, dual_objective=True)} == {"c1", "c2"}
    sel5 = scoring.select_final_candidates(cands, 5, dual_objective=True, lowfi_unreliable=True)
    assert len(sel5) == 5
    assert any(x["bucket"] == "diverse" for x in sel5)
    assert any(x["bucket"] == "anchor" for x in sel5)


def test_redundant_view_pruning_by_kendall_tau() -> None:
    views = _load_atlas_sub("views")
    probe_scores = {
        "p1": {"R0": [1.0, 1.01], "V_dup": [1.0, 1.02], "V_diff": [4.0, 4.02]},
        "p2": {"R0": [2.0, 2.01], "V_dup": [2.0, 2.02], "V_diff": [3.0, 3.01]},
        "p3": {"R0": [3.0, 3.01], "V_dup": [3.0, 3.02], "V_diff": [2.0, 2.01]},
        "p4": {"R0": [4.0, 4.01], "V_dup": [4.0, 4.02], "V_diff": [1.0, 1.02]},
    }
    kept, rows, _, _, skip = views.prune_redundant_views(["R0", "V_dup", "V_diff"], probe_scores)
    assert skip is None
    assert "R0" in kept and "V_diff" in kept and "V_dup" not in kept
    assert any(r["view"] == "V_dup" and r["action"] == "pruned" for r in rows)


# ---------------------------------------------------------------------------
# 3. Seven Fault Degradation Paths
# ---------------------------------------------------------------------------


def test_fault_adapter_fails_r_times_pauses_with_attention(tmp_path: Path) -> None:
    drv = _Driver(tmp_path, overrides={"max_repair": 2})
    acts = drv.send(Started())
    survey = acts[0]
    assert isinstance(survey, Task)
    tv = drv.make_view(survey, "t1")
    acts = drv.send(TaskDone(task=tv))
    chk = acts[0]
    assert isinstance(chk, Task)
    tv_c1 = drv.make_view(chk, "t2")
    acts = drv.send(TaskFailed(task=tv_c1, error=TaskError(FailReason.EXIT, "boom1")))
    assert isinstance(acts[0], Task) and acts[0].role == "surveyor"
    tv2 = drv.make_view(acts[0], "t3")
    acts = drv.send(TaskDone(task=tv2))
    tv_c2 = drv.make_view(acts[0], "t4")
    acts = drv.send(TaskFailed(task=tv_c2, error=TaskError(FailReason.EXIT, "boom2")))
    assert isinstance(acts[0], Attention)


def test_fault_views_fallback_residual_and_single_view(tmp_path: Path) -> None:
    drv = _Driver(tmp_path, overrides={"max_repair": 1})
    drv.send(Started())
    drv.state["phase"] = "B"
    drv.state["prep_done"]["survey"] = True
    # Simulated views_build returning qualified_non_r0=1 -> triggers fallback_residual degradation
    out_dir = drv.run_dir / "atlas"
    (out_dir / "views").mkdir(parents=True, exist_ok=True)
    (out_dir / "views" / "manifest.json").write_text(
        json.dumps({"order": ["R0"], "views": {"R0": {}}}), encoding="utf-8"
    )
    (out_dir / "split_evidence.json").write_text(
        json.dumps({"qualified_non_r0": 1, "candidates": [], "rejected": []}), encoding="utf-8"
    )
    vb_task = Task(
        kind="script",
        name="vb1",
        argv=["echo"],
        meta={"stage": "B", "step": "views_build", "fallback": "none", "out_dir": str(out_dir)},
    )
    tv = drv.make_view(vb_task, "vb1")
    acts = drv.send(TaskDone(task=tv))
    assert any(d["code"] == "fallback_residual" for d in drv.state["degradations"])
    assert isinstance(acts[0], Task) and "--fallback" in acts[0].argv and "residual" in acts[0].argv

    # Residual still returns <2 -> triggers single_view_mode degradation
    vb2 = acts[0]
    tv2 = drv.make_view(vb2, "vb2")
    acts2 = drv.send(TaskDone(task=tv2))
    assert any(d["code"] == "single_view_mode" for d in drv.state["degradations"])
    assert isinstance(acts2[0], Task) and "single" in acts2[0].argv


def test_fault_planner_violation_eval_fail_and_budget_exhausted(tmp_path: Path) -> None:
    drv = _Driver(tmp_path, overrides={"max_repair": 1, "lineages": 3, "rounds": 2, "gpu_hours_budget": 1.0})
    drv.send(Started())
    drv.state["phase"] = "D"
    drv.state["prep_done"] = {"survey": True, "views": True, "calib": True}
    drv.state["views"] = ["R0", "V01"]
    drv.state["baseline_metrics"] = {"R0": 1.0, "V01": 1.2}
    drv.state["sigma_by_view"] = {"R0": 0.1, "V01": 0.1}
    drv.state["baseline_latency"] = 0.25

    # Bad planner output -> fallback directions recorded in degradations
    pt = Task(kind="agent", name="plan1", role="planner", brief="b", meta={"stage": "D", "step": "plan_lineages"})
    tv_p = drv.make_view(pt, "plan1")
    (tv_p.dir / "directions.json").write_text('{"directions": []}', encoding="utf-8")
    acts = drv.send(TaskDone(task=tv_p))
    assert any(d["code"] == "fallback_directions" for d in drv.state["degradations"])
    assert len(acts) == 3

    # First candidate: violation -> NO repair, recorded in degradations
    prop1 = acts[0]
    tv_pr1 = drv.make_view(prop1, "pr1")
    (tv_pr1.dir / "plan.md").write_text("# bad edit\n", encoding="utf-8")
    (tv_pr1.dir / "hypothesis.json").write_text('{"modified_files": ["atlas_harness/adapter.py"]}', encoding="utf-8")
    chk_acts = drv.send(TaskDone(task=tv_pr1))
    chk_task = chk_acts[0]
    chk_out = Path(str(chk_task.meta["out_path"]))
    chk_out.parent.mkdir(parents=True, exist_ok=True)
    chk_out.write_text(json.dumps({"status": "violation", "reason": "forbidden path"}), encoding="utf-8")
    tv_chk = drv.make_view(chk_task, "chk1")
    next_acts = drv.send(TaskFailed(task=tv_chk, error=TaskError(FailReason.EXIT, "violation")))
    assert any(d["code"] == "candidate_violation" for d in drv.state["degradations"])
    assert drv.state["lineage"]["cands"][prop1.meta["cand"]]["outcome"] == "violation"
    assert isinstance(next_acts[0], Task)

    # Second candidate: eval job fails -> recorded in degradations, slot released
    prop2 = acts[1]
    tv_pr2 = drv.make_view(prop2, "pr2")
    (tv_pr2.dir / "plan.md").write_text("# ok edit\n", encoding="utf-8")
    (tv_pr2.dir / "hypothesis.json").write_text('{"modified_files": ["model.py"]}', encoding="utf-8")
    chk2 = drv.send(TaskDone(task=tv_pr2))[0]
    c2_out = Path(str(chk2.meta["out_path"]))
    c2_out.parent.mkdir(parents=True, exist_ok=True)
    c2_out.write_text(
        json.dumps({"status": "ok", "graph_hash": "gh_ok_2", "params": 5, "latency": 0.25}),
        encoding="utf-8",
    )
    ev_acts = drv.send(TaskDone(task=drv.make_view(chk2, "chk2")))
    assert len(ev_acts) >= 2
    for idx, ev_t in enumerate(ev_acts):
        tv_e = drv.make_view(ev_t, f"evfail{idx}")
        drv.send(TaskFailed(task=tv_e, error=TaskError(FailReason.EXIT, "oom")))
    assert any(d["code"] == "eval_job_failed" for d in drv.state["degradations"])

    # Simulate budget exhaustion -> triggers budget_exhausted degradation
    drv.state["gpu_hours_used"] = 2.0
    drv.send(TaskDone(task=drv.make_view(Task(kind="script", name="noop", argv=["echo"]), "noop")))
    drv.method._schedule_search_slots(drv._make_ctx())
    assert any(d["code"] == "budget_exhausted" for d in drv.state["degradations"])


# ---------------------------------------------------------------------------
# 4. Idempotency & Single/Dual Objective Panel Elasticity
# ---------------------------------------------------------------------------


def test_run_view_idempotent_cache_hit(tmp_path: Path) -> None:
    manifest_path = tmp_path / "manifest.json"
    out_dir = tmp_path / "ev_out"
    manifest_path.write_text(
        json.dumps({"views": {"R0": {"train": list(range(32)), "val": list(range(32, 48))}}, "order": ["R0"]}),
        encoding="utf-8",
    )
    cmd = [
        sys.executable,
        str(ATLAS_DIR / "scripts" / "run_view.py"),
        "--project-dir",
        str(EXAMPLE_DIR),
        "--manifest",
        str(manifest_path),
        "--key",
        "eval:c0001@R0@s0@b6",
        "--view-id",
        "R0",
        "--seed",
        "0",
        "--steps",
        "6",
        "--primary-metric",
        "val_loss",
        "--out-dir",
        str(out_dir),
    ]
    r1 = subprocess.run(cmd, capture_output=True, text=True, check=True)
    assert "step 1/6" in r1.stdout and "val_val_loss=" in r1.stdout
    r2 = subprocess.run(cmd, capture_output=True, text=True, check=True)
    assert "cache_hit key=eval:c0001@R0@s0@b6" in r2.stdout


def test_single_vs_dual_objective_panels_elasticity(tmp_path: Path) -> None:
    panels_mod = _load_atlas_sub("panels")
    for dual in (False, True):
        drv = _Driver(
            tmp_path / ("dual" if dual else "single"),
            overrides={"enable_latency": dual, "latency_cmd": [sys.executable, "-c", "print(0.2)"] if dual else []},
        )
        drv.send(Started())
        drv.state["views"] = ["R0", "V01"]
        drv.state["lineage"]["lanes"] = [
            {"id": "L1", "type": "accuracy", "status": "active"},
            {"id": "L2", "type": "radical", "status": "retired", "retire_reason": "stalled"},
        ]
        drv.state["lineage"]["cands"] = {
            "c0001": {
                "id": "c0001",
                "lane": "L1",
                "direction_type": "accuracy",
                "gen": 0,
                "order": 1,
                "parent": None,
                "agg_a": 1.2,
                "worst_z": 0.9,
                "latency": 0.2 if dual else None,
                "latency_feasible": True,
                "onnx_ok": True,
                "outcome": "ok",
                "params": 10,
                "view_z": {"R0": 1.2, "V01": 1.2},
                "change_categories": ["scale"],
            },
            "c0002": {
                "id": "c0002",
                "lane": "L1",
                "direction_type": "accuracy",
                "gen": 1,
                "order": 2,
                "parent": "c0001",
                "parent_agg_a": 1.2,
                "agg_a": 1.8,
                "worst_z": 1.4,
                "latency": 0.8 if dual else None,
                "latency_feasible": False,
                "onnx_ok": True,
                "outcome": "ok",
                "params": 20,
                "view_z": {"R0": 2.0, "V01": 1.6},
                "change_categories": ["representation"],
            },
        }
        drv.state["lineage"]["order"] = ["c0001", "c0002"]
        drv.state["lineage"]["best_id"] = "c0002"
        drv.state["lineage"]["best_agg_a"] = 1.8
        drv.state["lineage"]["history"] = [
            {"idx": 1, "cand": "c0001", "agg_a": 1.2, "title": "base+scale"},
            {"idx": 2, "cand": "c0002", "agg_a": 1.8, "title": "repr"},
        ]
        panels_mod.publish_all(drv._make_ctx())
        pids = {p["id"] for p in drv.latest_panels}
        if dual:
            assert "atlas-pareto" in pids
            pareto_p = next(p for p in drv.latest_panels if p["id"] == "atlas-pareto")
            assert any(pt["feasible"] is False for pt in pareto_p["data"]["points"])
        else:
            assert "atlas-pareto" not in pids
            assert "atlas-final-scatter" not in pids
            assert {"atlas-progress", "atlas-stems", "atlas-matrix", "atlas-view-tau", "atlas-cat-rate"} <= pids


# ---------------------------------------------------------------------------
# 5. End-to-End A–E on examples/atlas-synthetic/
# ---------------------------------------------------------------------------


def test_end_to_end_atlas_synthetic_a_to_e(tmp_path: Path) -> None:
    drv = _Driver(
        tmp_path,
        project_dir=EXAMPLE_DIR,
        overrides={
            "enable_latency": True,
            "latency_cmd": [sys.executable, "-c", "print(0.25)"],
            "rounds": 1,
            "lineages": 3,
            "seeds": 2,
            "final_top": 2,
            "view_min_train": 16,
            "max_steps": 12,
        },
    )
    queue: list[Action] = drv.send(Started())
    finished: Finish | None = None
    tid_seq = 0
    cand_counter = 0

    while queue and finished is None:
        act = queue.pop(0)
        if isinstance(act, Finish):
            finished = act
            break
        if isinstance(act, Attention):
            pytest.fail(f"Unexpected Attention pause: {act.message}")
        tid_seq += 1
        tid = f"t{tid_seq:03d}"
        tv = drv.make_view(act, tid)
        if act.kind == TaskKind.SCRIPT:
            rc, out = _run_script_task(act)
            if rc == 0:
                queue.extend(drv.send(TaskDone(task=tv)))
            else:
                queue.extend(drv.send(TaskFailed(task=tv, error=TaskError(FailReason.EXIT, out[-300:]))))
        else:
            step = act.meta.get("step")
            if step == "survey":
                (tv.dir / "contract.json").write_text(
                    json.dumps({"mode": "runner", "primary_metric": "val_loss", "primary_direction": "min"}),
                    encoding="utf-8",
                )
            elif step == "data_survey":
                (tv.dir / "axes.json").write_text(
                    json.dumps(
                        {
                            "axes": [
                                {
                                    "name": "regime",
                                    "source": "meta",
                                    "kind": "categorical",
                                    "evidence": "regime",
                                    "compute": "compute_regime",
                                },
                                {
                                    "name": "energy",
                                    "source": "input_stat",
                                    "kind": "continuous",
                                    "evidence": "energy",
                                    "compute": "compute_energy",
                                },
                                {
                                    "name": "noise_scale",
                                    "source": "input_stat",
                                    "kind": "continuous",
                                    "evidence": "noise",
                                    "compute": "compute_noise_scale",
                                },
                                {
                                    "name": "difficulty",
                                    "source": "difficulty",
                                    "kind": "continuous",
                                    "evidence": "err",
                                    "compute": "compute_difficulty",
                                },
                            ]
                        }
                    ),
                    encoding="utf-8",
                )
                (tv.dir / "compute_axes.py").write_text(
                    (EXAMPLE_DIR / "compute_axes.py").read_text(encoding="utf-8"), encoding="utf-8"
                )
            elif step == "plan_lineages":
                (tv.dir / "directions.json").write_text(
                    json.dumps(
                        {
                            "directions": [
                                {
                                    "id": "L1",
                                    "type": "accuracy",
                                    "hypothesis": "增大容量提升精度",
                                    "evidence": "probe 1.0",
                                    "change_categories": ["scale"],
                                },
                                {
                                    "id": "L2",
                                    "type": "latency",
                                    "hypothesis": "精简参数降低时延",
                                    "evidence": "lat 0.25",
                                    "change_categories": ["decomposition"],
                                },
                                {
                                    "id": "L3",
                                    "type": "radical",
                                    "hypothesis": "表示域特征变换",
                                    "evidence": "regime 2",
                                    "change_categories": ["representation"],
                                },
                            ]
                        }
                    ),
                    encoding="utf-8",
                )
            elif step == "propose":
                cand_counter += 1
                (tv.dir / "plan.md").write_text(f"# Synthetic variant {cand_counter}\n", encoding="utf-8")
                (tv.dir / "hypothesis.json").write_text(
                    json.dumps(
                        {"direction": "accuracy", "change_categories": ["scale"], "modified_files": ["model.py"]}
                    ),
                    encoding="utf-8",
                )
            elif step == "notes":
                (tv.dir / "notes.json").write_text('{"notes":[]}', encoding="utf-8")
            elif step == "meta":
                (tv.dir / "meta.json").write_text('{"hypothesis":"alt","type":"radical"}', encoding="utf-8")
            queue.extend(drv.send(TaskDone(task=tv)))

    assert finished is not None
    assert drv.state["final_done"]["report"] is True
    assert drv.state["protocol_fingerprint"]
    assert (drv.run_dir / "atlas" / "final_report.json").is_file()
    assert (drv.run_dir / "atlas" / "atlas_report.md").is_file()
    assert "prep_survey" in drv.node_panels
    assert "prep_views" in drv.node_panels
    assert any(k.startswith("c00") for k in drv.node_panels)
    assert any(r["key"].startswith("arch:") for r in drv.collected)
    assert any(r["key"].startswith("eval:") for r in drv.collected)
    assert any(r["key"].startswith("full:") for r in drv.collected)
    # Graph canvas present and valid
    assert any(p["id"] == "atlas-graph" and p["type"] == "graph" for p in drv.latest_panels)


# ---------------------------------------------------------------------------
# 6. Existing 6 Built-in Methods Panel Alignment
# ---------------------------------------------------------------------------


def test_six_builtin_methods_panel_alignment() -> None:
    validator = PanelValidator()

    # evotrias
    ev_loaded = load_method(REPO_ROOT, "evotrias")
    ev_pkg = ev_loaded.method_cls.__module__.rsplit(".", 1)[0]
    ev_panels_mod = sys.modules[f"{ev_pkg}.panels"]
    ev_out = ev_panels_mod.panels(
        {
            "effective_score_key": "acc",
            "effective_direction": "max",
            "lineage": {
                "cands": {
                    "c0001": {
                        "id": "c0001",
                        "lane": "c0001",
                        "gen": 0,
                        "order": 1,
                        "fitness": 0.8,
                        "outcome": "success",
                    }
                },
                "order": ["c0001"],
                "lanes": [{"id": "c0001", "label": "L1"}],
                "best_id": "c0001",
                "history": [{"idx": 1, "cand": "c0001", "fitness": 0.8}],
            },
            "notes": {"items": []},
            "meta": {"items": []},
        }
    )
    _, ev_issues = validator.validate_panels(ev_out)
    assert ev_issues == []
    ev_prog = next(p for p in ev_out if p["id"] == "evo-progress")
    ev_tbl = next(p for p in ev_out if p["id"] == "evo-attempts")
    assert ev_prog["data"]["series"][0]["nodes"] == ["c0001"]
    assert ev_prog["data"]["attempt_nodes"] == ["c0001"]
    assert len(ev_prog["data"]["milestones"]) == 1
    assert ev_tbl["data"]["row_nodes"] == ["c0001"]

    # nas_agent: includes feasible=False near-miss point and group/node fields
    nas_loaded = load_method(REPO_ROOT, "nas_agent")
    nas_pkg = nas_loaded.method_cls.__module__.rsplit(".", 1)[0]
    nas_panels_mod = sys.modules[f"{nas_pkg}.panels"]
    pub: list[dict[str, Any]] = []

    class _NasCtx:
        def __init__(self) -> None:
            self.inputs = MappingProxyType(
                {
                    "primary_metric": "acc",
                    "primary_direction": "max",
                    "secondary_metric": "params",
                    "secondary_direction": "min",
                    "max_params": 100.0,
                    "max_latency_ms": 0.0,
                    "max_architectures": 4,
                }
            )
            self.state: dict[str, Any] = {
                "architectures": [
                    {
                        "id": "a1",
                        "lane": "a1",
                        "arch_name": "ok",
                        "base_arch_id": "root",
                        "order": 1,
                        "stage": "completed",
                        "eval_index": 1,
                        "primary_val": 0.9,
                        "secondary_val": 50.0,
                        "feasible": True,
                    },
                    {
                        "id": "a2",
                        "lane": "a1",
                        "arch_name": "over",
                        "base_arch_id": "a1",
                        "order": 2,
                        "stage": "completed",
                        "eval_index": 2,
                        "primary_val": 0.95,
                        "secondary_val": 120.0,
                        "feasible": False,
                    },
                ],
                "best_curve": [[1, 0.9]],
                "progress_attempts": [[1, 0.9], [2, 0.95]],
            }

        def publish(self, panels: Any) -> list[Any]:
            pub.extend(panels)
            return []

    nas_ctx = _NasCtx()
    nas_panels_mod.publish_panels(nas_ctx, nas_ctx.state)
    _, nas_issues = validator.validate_panels(pub)
    assert nas_issues == []
    nas_pareto = next(p for p in pub if p["id"] == "nas-pareto")
    assert any(pt["feasible"] is False and pt["front"] is False for pt in nas_pareto["data"]["points"])
    assert all("group" in pt and "node" in pt for pt in nas_pareto["data"]["points"])
    nas_prog = next(p for p in pub if p["id"] == "nas-progress")
    assert nas_prog["data"]["attempt_nodes"] == ["a1", "a2"]
    assert nas_prog["data"]["series"][0]["nodes"] == ["a1"]
    nas_tbl = next(p for p in pub if p["id"] == "nas-table")
    assert set(nas_tbl["data"]["row_nodes"]) == {"a1", "a2"}


def test_atlas_round1_regressions(tmp_path: Path) -> None:
    from grove.api import Resumed

    # 阻塞-1: Stage A Attention -> Resumed dispatches contract_check
    drv = _Driver(tmp_path / "resume_a", overrides={"max_repair": 1})
    survey = drv.send(Started())[0]
    tv_s = drv.make_view(survey, "ts1")
    chk = drv.send(TaskDone(task=tv_s))[0]
    tv_c = drv.make_view(chk, "tc1")
    att = drv.send(TaskFailed(task=tv_c, error=TaskError(FailReason.EXIT, "bad adapter")))[0]
    assert isinstance(att, Attention)
    res_acts = drv.send(Resumed(after=1.0))
    assert len(res_acts) == 1 and isinstance(res_acts[0], Task) and res_acts[0].meta["step"] == "contract_check"

    # 阻塞-2: Minimal adapter missing A3/A5/A7/A10 MUST fail contract_check
    min_proj = tmp_path / "min_proj"
    (min_proj / "atlas_harness").mkdir(parents=True)
    (min_proj / "atlas_harness" / "adapter.py").write_text(
        "def pool_size(): return 4\n"
        "def build_model(): return {'w': 1.0}\n"
        "def example_input(): return [1.0]\n"
        "def make_loader(idx, split, bs, seed): return [[1]]\n"
        "def train_steps(indices, steps, seed=0): return [1.0, 0.5], {'metrics': {'val_loss': 0.5}}, {'w': 1.0}\n",
        encoding="utf-8",
    )
    rep_out = tmp_path / "min_contract.json"
    rc = subprocess.run(
        [
            sys.executable,
            str(ATLAS_DIR / "scripts" / "contract_check.py"),
            "--project-dir",
            str(min_proj),
            "--out",
            str(rep_out),
            "--enable-latency",
            "1",
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert rc.returncode == 1
    rep = json.loads(rep_out.read_text(encoding="utf-8"))
    failed_ids = {c["id"] for c in rep["checks"] if not c["passed"]}
    assert {"A3", "A5", "A7", "A8", "A10"} <= failed_ids

    # 重要-3: n_groups == 2 fails leakage check; AST rejects random & RAW_TEST_DATA
    views = _load_atlas_sub("views")
    g2 = ["g0", "g0", "g1", "g1"]
    b2 = views.bucket_groups(g2)
    assert b2["test"] == []
    ok2, errs2 = views.check_no_leakage(b2, g2)
    assert not ok2 and any("< 3" in e for e in errs2)
    ast_ok, ast_errs = views.check_compute_axes_ast("import random\nx = RAW_TEST_DATA\n")
    assert not ast_ok and len(ast_errs) >= 2

    # 重要-4: validate_directions rejects fabricated numbers against evidence_text
    scoring = _load_atlas_sub("scoring")
    _, ev_errs = scoring.validate_directions(
        {
            "directions": [
                {
                    "id": "L1",
                    "type": "accuracy",
                    "hypothesis": "扩大宽度提升泛化",
                    "evidence": "probe fake=999999",
                    "change_categories": ["scale"],
                }
            ]
        },
        1,
        dual_objective=False,
        evidence_text='{"r0_auc": 0.51, "budget_steps": 12}',
    )
    assert any("999999" in e for e in ev_errs)

    # 重要-1: concurrent duplicate graph_hash rejected in _handle_cand_check_result
    d2 = _Driver(tmp_path / "dedup", overrides={"lineages": 2, "rounds": 1, "max_repair": 1})
    d2.send(Started())
    d2.state["phase"] = "D"
    d2.state["prep_done"] = {"survey": True, "views": True, "calib": True}
    d2.state["views"] = ["R0"]
    d2.state["baseline_metrics"] = {"R0": 1.0}
    d2.state["sigma_by_view"] = {"R0": 0.1}
    d2.method._init_lanes(
        d2._make_ctx(),
        [
            {"id": "L1", "type": "accuracy", "hypothesis": "h1h1h1", "evidence": "e", "change_categories": ["scale"]},
            {"id": "L2", "type": "radical", "hypothesis": "h2h2h2", "evidence": "e", "change_categories": ["routing"]},
        ],
    )
    props = d2.method._schedule_search_slots(d2._make_ctx())
    c1, c2 = props[0].meta["cand"], props[1].meta["cand"]
    for cid in (c1, c2):
        out_p = d2.run_dir / "atlas" / "cands" / cid / "check.json"
        out_p.parent.mkdir(parents=True, exist_ok=True)
        out_p.write_text(
            json.dumps({"status": "ok", "graph_hash": "same_hash_123", "params": 4, "onnx_checked": False}),
            encoding="utf-8",
        )
        d2.method._handle_cand_check_result(d2._make_ctx(), {"cand": cid, "out_path": str(out_p)})
    assert d2.state["lineage"]["cands"][c2]["outcome"] == "duplicate"
    assert d2.state["lineage"]["cands"][c1]["onnx_ok"] is None

    # 重要-1: tampered manifest.json & fidelity.json rejected by cand_check.py and run_view.py
    l_dir = tmp_path / "lock_probe"
    (l_dir / "atlas_harness").mkdir(parents=True)
    ad = l_dir / "atlas_harness" / "adapter.py"
    ad.write_text((EXAMPLE_DIR / "atlas_harness" / "adapter.py").read_text(encoding="utf-8"), encoding="utf-8")
    mf = l_dir / "manifest.json"
    mf.write_text(json.dumps({"views": {"R0": {"train": [0, 1], "val": [2, 3]}}, "order": ["R0"]}), encoding="utf-8")
    fid = l_dir / "fidelity.json"
    fid.write_text('{"budget_steps": 4}', encoding="utf-8")
    import hashlib

    def _h(p: Path) -> str:
        return hashlib.sha256(p.read_bytes()).hexdigest()

    lock_f = l_dir / "harness.lock.json"
    lock_f.write_text(
        json.dumps({"adapter_hash": _h(ad), "manifest_hash": _h(mf), "fidelity_hash": _h(fid)}), encoding="utf-8"
    )
    fid.write_text('{"budget_steps": 99}', encoding="utf-8")
    chk_out = l_dir / "check.json"
    r_chk = subprocess.run(
        [
            sys.executable,
            str(ATLAS_DIR / "scripts" / "cand_check.py"),
            "--project-dir",
            str(l_dir),
            "--lock",
            str(lock_f),
            "--manifest",
            str(mf),
            "--fidelity",
            str(fid),
            "--out",
            str(chk_out),
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert r_chk.returncode == 1
    assert json.loads(chk_out.read_text(encoding="utf-8"))["status"] == "violation"
    r_rv = subprocess.run(
        [
            sys.executable,
            str(ATLAS_DIR / "scripts" / "run_view.py"),
            "--project-dir",
            str(l_dir),
            "--manifest",
            str(mf),
            "--lock",
            str(lock_f),
            "--fidelity",
            str(fid),
            "--key",
            "k1",
            "--view-id",
            "R0",
            "--out-dir",
            str(l_dir / "ev"),
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert r_rv.returncode != 0

    # 建议-2: global plateau selects active lane with highest watch.lane_stalls
    d2.state["watch"] = {"stall_count": 99, "patience": 4, "lane_stalls": {"L1": 0, "L2": 3}}
    d2.state["meta"] = {"requested": False, "count": 0}
    meta_acts = d2.method._schedule_search_slots(d2._make_ctx())
    assert any(isinstance(a, Task) and a.meta.get("step") == "meta" for a in meta_acts)
    assert d2.state["stalled_lane"] == "L2"
