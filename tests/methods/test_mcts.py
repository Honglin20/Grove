"""Red-Green-Refactor TDD test suite for the built-in ``mcts`` preset method.

Covers:
1. ``methods/mcts/method.yml`` 15-input contract, ``examples/mcts/grove.yml`` validity, and
   AST pure-plugin boundary verification (imports ONLY Python stdlib + ``grove.api``, zero I/O,
   zero wall-clock or global RNG calls).
2. Mathematical invariants in ``methods/mcts/tree.py``:
   - Scale-invariant dynamic min-max reward normalization (``direction`` in ``max`` / ``min``,
     ``1.0`` best, ``0.0`` worst / ``all_failed``, ``0.5`` when all valid scores are equal,
     exact affine invariance under ``s' = alpha * s + beta``).
   - Closed-form UCT + Virtual Loss equations and parallel branch diversification across
     concurrent expansions within a single ``refill()`` pass.
   - Progressive widening / expansion-UCT trade-off (growing deeper on breakthrough children
     and wider on disappointing children) and ``max_children_per_node`` enforcement.
   - Exact ancestor backpropagation and symmetric virtual-loss release on terminal rollouts.
3. ``MCTS(Method)`` state machine in ``methods/mcts/flow.py``:
   - Ancestor trajectory & sibling ``action_summary`` brief injection + ``TaskDone.summary`` capture.
   - ``implement -> evaluate -> debug -> evaluate`` retry lifecycle up to ``max_debug_attempts``.
   - User ``Note`` priority insertion anchoring on mentioned node ID (``n0002``) or best node.
   - Bare-evaluator circuit breaker (``bare >= 5`` -> ``Attention`` -> ``Resumed`` re-evaluation).
   - Throttled ``ctx.headline(..., notify=True)`` and 100% deterministic seed replay.
4. 4 Web panels (``mcts-stats``, ``mcts-progress``, ``mcts-lineage``, ``mcts-table``) passing
   ``PanelValidator`` with 0 issues + ``grove.plot.charts`` SVG/HTML rendering + >2000 point cap,
   and ``install_host`` compilation of ``methods/mcts/agents/expander.md``.
5. Real ``RuntimeEngine`` end-to-end runs in both single-file (``use_worktree: false`` with
   ``examples/number-guessing/evaluator.py``) and Git worktree (``use_worktree: true``) modes.
"""

from __future__ import annotations

import ast
import json
import math
import os
import random
import shutil
import signal
import subprocess
import sys
import time
from collections.abc import Iterable, Mapping, Sequence
from pathlib import Path
from typing import Any

import pytest

from grove.api import (
    Attention,
    CommitInfo,
    Finish,
    Method,
    Note,
    Resumed,
    RunPaths,
    Started,
    Task,
    TaskDone,
    TaskError,
    TaskFailed,
    TaskView,
)
from grove.host import install_host, split_agent_frontmatter
from grove.plot.charts import extract_pinned_stats, render_panel, render_panel_svg
from grove.plot.validator import PanelValidator
from grove.runtime.loader import (
    load_method,
    load_project_config,
    parse_method_manifest,
)
from grove.runtime.run import RuntimeEngine
from grove.spec import FailReason, HostName, NotesPolicy, RunStatus, TaskKind, TaskStatus

REPO_ROOT = Path(__file__).resolve().parents[2]
MCTS_DIR = REPO_ROOT / "methods" / "mcts"
EXAMPLE_MCTS_DIR = REPO_ROOT / "examples" / "mcts"
NUMBER_GUESSING_DIR = REPO_ROOT / "examples" / "number-guessing"


@pytest.fixture(autouse=True)
def _isolated_grove_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Any:
    """Enforce hermetic GROVE_HOME isolation and clean up any spawned web server daemon."""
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
# Lightweight Deterministic Context Harness for Pure State-Machine Unit Tests
# ---------------------------------------------------------------------------


class _FakeTaskQuery:
    def __init__(self) -> None:
        self._by_id: dict[str, TaskView] = {}

    def add(self, view: TaskView) -> None:
        self._by_id[view.id] = view

    def get(self, task_id: str) -> TaskView | None:
        return self._by_id.get(task_id)

    def list(
        self,
        *,
        status: TaskStatus | str | Iterable[TaskStatus | str] | None = None,
        name: str | Iterable[str] | None = None,
    ) -> list[TaskView]:
        statuses: set[str] | None = None
        if status is not None:
            statuses = {str(status)} if isinstance(status, (str, TaskStatus)) else {str(s) for s in status}
        names: set[str] | None = None
        if name is not None:
            names = {name} if isinstance(name, str) else set(name)

        out: list[TaskView] = []
        for tv in self._by_id.values():
            if statuses is not None and str(tv.status) not in statuses:
                continue
            if names is not None and tv.name not in names:
                continue
            out.append(tv)
        return out


class _FakeCommitQuery:
    def __init__(self) -> None:
        self._commits: dict[str, CommitInfo] = {}

    def get(self, task_id: str) -> CommitInfo | None:
        return self._commits.get(task_id)


class _HarnessContext:
    """Pure in-memory ContextProtocol implementation with deterministic per-event RNG seeding."""

    def __init__(
        self,
        base_dir: Path,
        inputs: Mapping[str, Any],
        *,
        seed: int = 42,
    ) -> None:
        self.state: dict[str, Any] = {}
        self.inputs = dict(inputs)
        self.env: dict[str, str] = {}
        self.paths = RunPaths(
            run_dir=base_dir / "run",
            work_dir=base_dir / "run" / "work",
            method_dir=MCTS_DIR,
            project_dir=base_dir / "project",
        )
        self.tasks = _FakeTaskQuery()
        self.commits = _FakeCommitQuery()
        self._seed = seed
        self._event_seq = 0
        self.rng = random.Random(seed)
        self.published_batches: list[list[dict[str, Any]]] = []
        self.headlines: list[tuple[str, bool]] = []
        self.logs: list[str] = []
        self.baselines: list[tuple[str | None, dict[str, Any], str | None]] = []
        self._task_counter = 0
        self._validator = PanelValidator()

    def set_baseline(self, label: str | None, metrics: Any, task_id: str | None = None) -> None:
        self.baselines.append((label, dict(metrics), task_id))

    @property
    def latest_panels(self) -> list[dict[str, Any]]:
        return self.published_batches[-1] if self.published_batches else []

    def step(self, method: Method, event: Any) -> list[Any]:
        self._event_seq += 1
        self.rng = random.Random(f"{self._seed}:{self._event_seq}")
        actions = method.on_event(self, event)
        # Validate JSON serializability of ctx.state after every atomic transition
        roundtrip = json.loads(json.dumps(self.state))
        self.state = roundtrip
        return actions

    def mint_view(self, task: Task, *, status: TaskStatus = TaskStatus.DONE) -> TaskView:
        self._task_counter += 1
        tid = f"t-{self._task_counter:04d}"
        tdir = self.paths.run_dir / "tasks" / tid
        view = TaskView(
            id=tid,
            name=task.name,
            kind=task.kind,
            status=status,
            dir=tdir,
            role=task.role,
            tag=task.tag,
            meta=task.meta,
            dispatch=1,
        )
        self.tasks.add(view)
        return view

    def publish(self, panels: Sequence[Mapping[str, Any]]) -> list[Any]:
        valid, issues = self._validator.validate_panels(panels)
        assert issues == [], f"Unexpected PanelValidator issues: {issues}"
        self.published_batches.append(valid)
        return issues

    def headline(self, text: str, notify: bool = False) -> None:
        self.headlines.append((text, notify))

    def log(self, text: str) -> None:
        self.logs.append(text)


def _default_inputs(**overrides: Any) -> dict[str, Any]:
    loaded = load_method(REPO_ROOT, "mcts")
    base = {
        "goal": "Optimize objective function via MCTS",
        "evaluator": ["python", "evaluator.py", "--artifact", "$ARTIFACT", "--out", "$OUTPUT_JSON"],
    }
    base.update(overrides)
    return loaded.validate_inputs(base)


def _load_tree_module() -> Any:
    loaded = load_method(REPO_ROOT, "mcts")
    pkg_name = loaded.method_cls.__module__.rsplit(".", 1)[0]
    return sys.modules[f"{pkg_name}.tree"]


# ---------------------------------------------------------------------------
# 1. Manifest Schema, Pure-Plugin AST Isolation & Example Config Contract
# ---------------------------------------------------------------------------


class TestMctsManifestAndBoundaries:
    def test_method_yml_matches_master_plan_contract(self) -> None:
        manifest = parse_method_manifest(MCTS_DIR)
        assert manifest["name"] == "mcts"
        assert manifest["spec"] == "3.2"
        assert manifest["notes"] is NotesPolicy.ACCEPT
        assert manifest["entry"] == "flow.py:MCTS"

        expected_inputs = {
            "research",
            "spec",
            "baseline_dir",
            "evaluator",
            "profiles",
            "fixed_paths",
            "eval_resources",
            "guidance",
            "goal",
            "artifact",
            "initial_program",
            "use_worktree",
            "max_total_tasks",
            "max_concurrent_tasks",
            "exploration_c",
            "virtual_loss",
            "stepping_stone_floor",
            "max_children_per_node",
            "max_debug_attempts",
            "direction",
            "eval_timeout",
            "score_key",
        }
        assert set(manifest["inputs_schema"].keys()) == expected_inputs

        loaded = load_method(REPO_ROOT, "mcts")
        assert issubclass(loaded.method_cls, Method)

        zero_cfg = loaded.validate_inputs({})
        assert zero_cfg["research"] == "research.md"
        assert zero_cfg["stepping_stone_floor"] == pytest.approx(0.75)

        resolved = loaded.validate_inputs(
            {
                "goal": "Maximize score",
                "evaluator": ["python", "eval.py", "$ARTIFACT"],
            }
        )
        assert resolved["artifact"] == "solution.py"
        assert resolved["initial_program"] == ""
        assert resolved["use_worktree"] is False
        assert resolved["eval_resources"] == {}
        assert resolved["max_total_tasks"] == 40
        assert resolved["max_concurrent_tasks"] == 4
        assert math.isclose(resolved["exploration_c"], 1.41421356, rel_tol=1e-9)
        assert math.isclose(resolved["virtual_loss"], 1.0, rel_tol=1e-9)
        assert resolved["max_children_per_node"] == 4
        assert resolved["max_debug_attempts"] == 2
        assert resolved["direction"] == "max"
        assert resolved["eval_timeout"] == "10m"
        assert resolved["score_key"] == "fitness"

        # Enum validation on direction
        assert loaded.validate_inputs({**resolved, "direction": "min"})["direction"] == "min"
        with pytest.raises(ValueError, match="direction"):
            loaded.validate_inputs({**resolved, "direction": "sideways"})

    def test_pure_plugin_ast_imports_only_stdlib_and_grove_api_with_zero_io(self) -> None:
        py_files = sorted(MCTS_DIR.rglob("*.py"))
        assert {p.name for p in py_files} >= {"__init__.py", "tree.py", "flow.py"}
        stdlib_names = sys.stdlib_module_names

        forbidden_calls = {"open", "exec", "eval", "compile", "__import__"}
        forbidden_modules = {"subprocess", "socket", "urllib", "http", "shutil", "tempfile"}

        for py_file in py_files:
            source = py_file.read_text(encoding="utf-8")
            tree = ast.parse(source, filename=str(py_file))
            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    for alias in node.names:
                        top = alias.name.split(".", 1)[0]
                        assert top not in forbidden_modules, f"Forbidden I/O module {alias.name} in {py_file}"
                        assert top in stdlib_names or alias.name == "grove.api", (
                            f"Illegal import {alias.name!r} in {py_file}"
                        )
                elif isinstance(node, ast.ImportFrom):
                    if node.level and node.level >= 1:
                        continue
                    assert node.module is not None
                    top = node.module.split(".", 1)[0]
                    assert top not in forbidden_modules, f"Forbidden I/O module {node.module} in {py_file}"
                    if top == "grove":
                        assert node.module == "grove.api", (
                            f"Method must import ONLY grove.api from grove, found {node.module!r} in {py_file}"
                        )
                    else:
                        assert top in stdlib_names, f"Non-stdlib import {node.module!r} in {py_file}"
                elif isinstance(node, ast.Call):
                    if isinstance(node.func, ast.Name):
                        assert node.func.id not in forbidden_calls, (
                            f"Forbidden builtin call {node.func.id}() in {py_file}"
                        )
                    elif isinstance(node.func, ast.Attribute):
                        # Disallow time.time() / global random.* / Path file I/O in state machine
                        assert node.func.attr not in {
                            "write_text",
                            "write_bytes",
                            "read_text",
                            "read_bytes",
                            "mkdir",
                            "unlink",
                        }, f"Forbidden filesystem I/O .{node.func.attr}() in {py_file}"
                        if isinstance(node.func.value, ast.Name) and node.func.value.id == "time":
                            pytest.fail(f"Wall-clock time.{node.func.attr}() forbidden in {py_file}")
                        if isinstance(node.func.value, ast.Name) and node.func.value.id == "random":
                            pytest.fail(f"Global random.{node.func.attr}() forbidden in {py_file}; use ctx.rng")

    def test_example_mcts_grove_yml_is_valid_and_references_existing_files(self) -> None:
        cfg = load_project_config(EXAMPLE_MCTS_DIR)
        assert cfg.method_ref == "mcts"
        loaded = load_method(EXAMPLE_MCTS_DIR, cfg.method_ref)
        resolved = loaded.validate_inputs(cfg.raw_inputs)
        assert resolved["goal"]
        init_prog = (EXAMPLE_MCTS_DIR / resolved["initial_program"]).resolve()
        assert init_prog.is_file(), f"Missing initial_program referenced by examples/mcts/grove.yml: {init_prog}"
        eval_script = (EXAMPLE_MCTS_DIR / resolved["evaluator"][1]).resolve()
        assert eval_script.is_file(), f"Missing evaluator referenced by examples/mcts/grove.yml: {eval_script}"


# ---------------------------------------------------------------------------
# 2. Mathematical Proofs: Scale-Invariant Normalization, UCT, Virtual Loss & Backprop
# ---------------------------------------------------------------------------


class TestMctsTreeMathematics:
    def test_dynamic_minmax_normalization_and_exact_affine_scale_invariance(self) -> None:
        load_method(REPO_ROOT, "mcts")
        tree_mod = _load_tree_module()

        # 1. Equal valid scores -> 0.5; None (all_failed) -> 0.0
        t_eq = tree_mod.new_tree()
        n1 = tree_mod.expand_node(t_eq, parent_id="root", tag="planned", focus="f1")
        tree_mod.backpropagate(t_eq, n1["id"], raw_score=42.0, direction="max")
        assert math.isclose(n1["value_sum"], 0.5, abs_tol=1e-12)
        assert n1["visits"] == 1

        n2 = tree_mod.expand_node(t_eq, parent_id="root", tag="planned", focus="f2")
        tree_mod.backpropagate(t_eq, n2["id"], raw_score=42.0, direction="max")
        assert math.isclose(n1["value_sum"], 0.5, abs_tol=1e-12)
        assert math.isclose(n2["value_sum"], 0.5, abs_tol=1e-12)

        n_fail = tree_mod.expand_node(t_eq, parent_id="root", tag="planned", focus="f3")
        tree_mod.backpropagate(t_eq, n_fail["id"], raw_score=None, direction="max")
        assert math.isclose(n_fail["value_sum"], 0.0, abs_tol=1e-12)
        assert n_fail["visits"] == 1
        assert math.isclose(t_eq["nodes"]["root"]["value_sum"], 1.0, abs_tol=1e-12)
        assert t_eq["nodes"]["root"]["visits"] == 3

        # 2. Direction "min" maps smallest raw score -> 1.0 and largest -> 0.0
        t_min = tree_mod.new_tree()
        a = tree_mod.expand_node(t_min, parent_id="root", tag="planned", focus="a")
        b = tree_mod.expand_node(t_min, parent_id="root", tag="planned", focus="b")
        c = tree_mod.expand_node(t_min, parent_id="root", tag="planned", focus="c")
        tree_mod.backpropagate(t_min, a["id"], raw_score=10.0, direction="min")
        tree_mod.backpropagate(t_min, b["id"], raw_score=50.0, direction="min")
        tree_mod.backpropagate(t_min, c["id"], raw_score=20.0, direction="min")
        assert math.isclose(a["value_sum"], 1.0, abs_tol=1e-12)
        assert math.isclose(b["value_sum"], 0.0, abs_tol=1e-12)
        assert math.isclose(c["value_sum"], 0.75, abs_tol=1e-12)

        # 3. Exact Affine Scale-Invariance Theorem: raw scores in [0, 1] vs [1000, 100000]
        unit_scores = [0.10, 0.85, 0.40, 0.62, 0.95, 0.25, 0.78]
        huge_scores = [1000.0 + 99000.0 * s for s in unit_scores]

        def run_sequence(scores: list[float]) -> tuple[dict[str, Any], list[str]]:
            tr = tree_mod.new_tree()
            selected_parents: list[str] = []
            for idx, sc in enumerate(scores):
                pid = tree_mod.select_expansion_parent(
                    tr,
                    exploration_c=1.41421356,
                    virtual_loss=1.0,
                    max_children_per_node=3,
                    rng=random.Random(100 + idx),
                )
                assert pid is not None
                selected_parents.append(pid)
                child = tree_mod.expand_node(tr, parent_id=pid, tag="planned", focus=f"step-{idx}")
                child["state"] = "done"
                child["raw_score"] = sc
                tree_mod.backpropagate(tr, child["id"], raw_score=sc, direction="max")
            return tr, selected_parents

        tr_unit, parents_unit = run_sequence(unit_scores)
        tr_huge, parents_huge = run_sequence(huge_scores)

        assert parents_unit == parents_huge
        for nid in tr_unit["nodes"]:
            u_node = tr_unit["nodes"][nid]
            h_node = tr_huge["nodes"][nid]
            assert u_node["visits"] == h_node["visits"]
            assert math.isclose(u_node["value_sum"], h_node["value_sum"], abs_tol=1e-12)
            if nid != "root":
                pid = u_node["parent"]
                uct_u = tree_mod.compute_uct(
                    tr_unit,
                    parent_id=pid,
                    child_id=nid,
                    exploration_c=1.41421356,
                    virtual_loss=1.0,
                )
                uct_h = tree_mod.compute_uct(
                    tr_huge,
                    parent_id=pid,
                    child_id=nid,
                    exploration_c=1.41421356,
                    virtual_loss=1.0,
                )
                assert math.isclose(uct_u, uct_h, abs_tol=1e-12)

    def test_closed_form_uct_and_virtual_loss_parallel_branch_spreading(self) -> None:
        load_method(REPO_ROOT, "mcts")
        tree_mod = _load_tree_module()

        tr = tree_mod.new_tree()
        # Open 4 top-level branches under root and complete their initial evaluations
        branch_scores = [("n0001", 95.0), ("n0002", 86.0), ("n0003", 78.0), ("n0004", 20.0)]
        for expected_id, sc in branch_scores:
            node = tree_mod.expand_node(tr, parent_id="root", tag="planned", focus="init")
            assert node["id"] == expected_id
            node["state"] = "done"
            node["raw_score"] = sc
            tree_mod.backpropagate(tr, node["id"], raw_score=sc, direction="max")

        # Verify exact closed-form UCT before any in-flight virtual loss
        # N_eff(root) = 4, n_eff(n0001) = 1, W(n0001) = 1.0
        c = 1.41421356
        vl = 1.0
        expected_uct_1 = 1.0 + c * math.sqrt(math.log(4.0) / 1.0)
        actual_uct_1 = tree_mod.compute_uct(tr, parent_id="root", child_id="n0001", exploration_c=c, virtual_loss=vl)
        assert math.isclose(actual_uct_1, expected_uct_1, rel_tol=1e-12)

        # Mint 3 concurrent expansions WITHOUT finishing any evaluation in between (same refill pass!)
        chosen_with_vl: list[str] = []
        minted_children: list[str] = []
        for slot in range(3):
            pid = tree_mod.select_expansion_parent(
                tr,
                exploration_c=c,
                virtual_loss=vl,
                max_children_per_node=4,
                rng=random.Random(slot),
            )
            assert pid is not None
            chosen_with_vl.append(pid)
            child = tree_mod.expand_node(tr, parent_id=pid, tag="planned", focus=f"concurrent-{slot}")
            minted_children.append(child["id"])

        # Virtual Loss MUST spread the 3 concurrent workers across the 3 distinct top branches!
        assert chosen_with_vl == ["n0001", "n0002", "n0003"]
        assert tr["nodes"]["root"]["virtual_inflight"] == 3
        assert tr["nodes"]["n0001"]["virtual_inflight"] == 1
        assert tr["nodes"]["n0002"]["virtual_inflight"] == 1
        assert tr["nodes"]["n0003"]["virtual_inflight"] == 1
        assert tr["nodes"]["n0004"]["virtual_inflight"] == 0

        # Verify exact UCT formula WITH active virtual loss on n0001:
        # N_eff(root) = 4 + 3 = 7, n_eff(n0001) = 1 + 1 = 2, Q_eff(n0001) = (1.0 - 1.0 * 1) / 2 = 0.0
        expected_uct_1_inflight = 0.0 + c * math.sqrt(math.log(7.0) / 2.0)
        actual_uct_1_inflight = tree_mod.compute_uct(
            tr,
            parent_id="root",
            child_id="n0001",
            exploration_c=c,
            virtual_loss=vl,
        )
        assert math.isclose(actual_uct_1_inflight, expected_uct_1_inflight, rel_tol=1e-12)

        # Contrast control: without virtual loss (vl=0) and tiny c=0.01, parallel workers pile onto n0001
        tr_no_vl = tree_mod.new_tree()
        for _, sc in branch_scores:
            nd = tree_mod.expand_node(tr_no_vl, parent_id="root", tag="planned", focus="init")
            nd["state"] = "done"
            nd["raw_score"] = sc
            tree_mod.backpropagate(tr_no_vl, nd["id"], raw_score=sc, direction="max")

        chosen_without_vl: list[str] = []
        for slot in range(3):
            pid = tree_mod.select_expansion_parent(
                tr_no_vl,
                exploration_c=0.01,
                virtual_loss=0.0,
                max_children_per_node=4,
                rng=random.Random(slot),
            )
            assert pid is not None
            chosen_without_vl.append(pid)
            tree_mod.expand_node(tr_no_vl, parent_id=pid, tag="planned", focus=f"no-vl-{slot}")
        assert chosen_without_vl == ["n0001", "n0001", "n0001"]

    def test_progressive_widening_grows_deeper_on_breakthrough_and_wider_on_regression(self) -> None:
        load_method(REPO_ROOT, "mcts")
        tree_mod = _load_tree_module()

        # Case A: Parent n0001 is mediocre (score 40), its 1st child n0003 achieves a breakthrough (score 100)!
        # Even though n0001 has only 1 of 4 children (1 < max_children_per_node=4), selection MUST descend
        # into breakthrough child n0003 (depth 2 -> depth 3) rather than wasting rollouts widening n0001!
        tr_deep = tree_mod.new_tree()
        p1 = tree_mod.expand_node(tr_deep, parent_id="root", tag="planned", focus="b1")
        p2 = tree_mod.expand_node(tr_deep, parent_id="root", tag="planned", focus="b2")
        p1["state"], p1["raw_score"] = "done", 40.0
        p2["state"], p2["raw_score"] = "done", 10.0
        tree_mod.backpropagate(tr_deep, p1["id"], raw_score=40.0, direction="max")
        tree_mod.backpropagate(tr_deep, p2["id"], raw_score=10.0, direction="max")

        c1 = tree_mod.expand_node(tr_deep, parent_id=p1["id"], tag="planned", focus="c1")
        c1["state"], c1["raw_score"] = "done", 100.0
        tree_mod.backpropagate(tr_deep, c1["id"], raw_score=100.0, direction="max")

        next_parent = tree_mod.select_expansion_parent(
            tr_deep,
            exploration_c=1.41421356,
            virtual_loss=1.0,
            max_children_per_node=2,  # root has 2/2 children; p1 has 1/2 children
            rng=random.Random(1),
        )
        assert next_parent == c1["id"], "Breakthrough child must beat widening mediocre parent so tree grows deeper"

        # Case B: Parent p1 is strong (score 95), its 1st child c1 regressed badly (score 15)!
        # Selection MUST widen p1 (spawning a 2nd sibling under p1) rather than descending into regressed c1!
        tr_wide = tree_mod.new_tree()
        w1 = tree_mod.expand_node(tr_wide, parent_id="root", tag="planned", focus="b1")
        w2 = tree_mod.expand_node(tr_wide, parent_id="root", tag="planned", focus="b2")
        w1["state"], w1["raw_score"] = "done", 95.0
        w2["state"], w2["raw_score"] = "done", 10.0
        tree_mod.backpropagate(tr_wide, w1["id"], raw_score=95.0, direction="max")
        tree_mod.backpropagate(tr_wide, w2["id"], raw_score=10.0, direction="max")

        bad_child = tree_mod.expand_node(tr_wide, parent_id=w1["id"], tag="planned", focus="c1")
        bad_child["state"], bad_child["raw_score"] = "done", 15.0
        tree_mod.backpropagate(tr_wide, bad_child["id"], raw_score=15.0, direction="max")

        next_parent_wide = tree_mod.select_expansion_parent(
            tr_wide,
            exploration_c=1.41421356,
            virtual_loss=1.0,
            max_children_per_node=2,
            rng=random.Random(1),
        )
        assert next_parent_wide == w1["id"], "Strong parent must widen to a 2nd sibling when 1st child regressed"

    def test_exploration_c_trades_off_exploitation_vs_underexplored_branches(self) -> None:
        load_method(REPO_ROOT, "mcts")
        tree_mod = _load_tree_module()

        tr = tree_mod.new_tree()
        b1 = tree_mod.expand_node(tr, parent_id="root", tag="planned", focus="b1")
        b2 = tree_mod.expand_node(tr, parent_id="root", tag="planned", focus="b2")
        b1["state"], b1["raw_score"] = "done", 100.0
        b2["state"], b2["raw_score"] = "done", 75.0
        tree_mod.backpropagate(tr, b1["id"], raw_score=100.0, direction="max")
        tree_mod.backpropagate(tr, b2["id"], raw_score=75.0, direction="max")

        # Give b1 three additional high-scoring visits so b1 has n=4 while b2 only has n=1 (and add min anchor 0.0)
        b3 = tree_mod.expand_node(tr, parent_id="root", tag="planned", focus="b3")
        b3["state"], b3["raw_score"] = "done", 0.0
        tree_mod.backpropagate(tr, b3["id"], raw_score=0.0, direction="max")

        for k in range(3):
            ch = tree_mod.expand_node(tr, parent_id=b1["id"], tag="planned", focus=f"sub-{k}")
            ch["state"], ch["raw_score"] = "done", 96.0
            tree_mod.backpropagate(tr, ch["id"], raw_score=96.0, direction="max")

        # Low exploration_c (0.05) exploits high-Q branch b1 subtree
        low_c_choice = tree_mod.select_expansion_parent(
            tr,
            exploration_c=0.05,
            virtual_loss=1.0,
            max_children_per_node=3,
            rng=random.Random(7),
        )
        assert tr["nodes"][low_c_choice]["branch"] == b1["id"]

        # High exploration_c (3.0) explores under-visited branch b2 (or b3) with n=1
        high_c_choice = tree_mod.select_expansion_parent(
            tr,
            exploration_c=3.0,
            virtual_loss=1.0,
            max_children_per_node=3,
            rng=random.Random(7),
        )
        assert high_c_choice == b2["id"]

    def test_deep_backpropagation_updates_exact_ancestor_chain_and_releases_virtual_loss(self) -> None:
        load_method(REPO_ROOT, "mcts")
        tree_mod = _load_tree_module()

        tr = tree_mod.new_tree()
        n1 = tree_mod.expand_node(tr, parent_id="root", tag="planned", focus="l1")
        n2 = tree_mod.expand_node(tr, parent_id="root", tag="planned", focus="l1-sib")
        n1["state"], n1["raw_score"] = "done", 50.0
        n2["state"], n2["raw_score"] = "done", 10.0
        tree_mod.backpropagate(tr, n1["id"], raw_score=50.0, direction="max")
        tree_mod.backpropagate(tr, n2["id"], raw_score=10.0, direction="max")

        n3 = tree_mod.expand_node(tr, parent_id=n1["id"], tag="planned", focus="l2")
        n3["state"], n3["raw_score"] = "done", 70.0
        tree_mod.backpropagate(tr, n3["id"], raw_score=70.0, direction="max")

        # Mint depth-3 node n4 under n3 -> virtual loss must increment on [n4, n3, n1, root] ONLY
        n4 = tree_mod.expand_node(tr, parent_id=n3["id"], tag="planned", focus="l3")
        assert n4["depth"] == 3
        assert n4["branch"] == n1["id"]
        for anc_id in (n4["id"], n3["id"], n1["id"], "root"):
            assert tr["nodes"][anc_id]["virtual_inflight"] == 1
        assert tr["nodes"][n2["id"]]["virtual_inflight"] == 0

        # Terminal evaluation of n4 with score 110.0:
        # Scores across tree: n2=10 (q=0.0), n1=50 (q=0.4), n3=70 (q=0.6), n4=110 (q=1.0)
        n4["state"], n4["raw_score"] = "done", 110.0
        tree_mod.backpropagate(tr, n4["id"], raw_score=110.0, direction="max")

        for nid, node in tr["nodes"].items():
            assert node["virtual_inflight"] == 0, f"Virtual loss leaked on {nid}"

        assert tr["nodes"][n4["id"]]["visits"] == 1
        assert math.isclose(tr["nodes"][n4["id"]]["value_sum"], 1.0, abs_tol=1e-12)
        assert tr["nodes"][n3["id"]]["visits"] == 2
        assert math.isclose(tr["nodes"][n3["id"]]["value_sum"], 0.6 + 1.0, abs_tol=1e-12)
        assert tr["nodes"][n1["id"]]["visits"] == 3
        assert math.isclose(tr["nodes"][n1["id"]]["value_sum"], 0.4 + 0.6 + 1.0, abs_tol=1e-12)
        assert tr["nodes"][n2["id"]]["visits"] == 1
        assert math.isclose(tr["nodes"][n2["id"]]["value_sum"], 0.0, abs_tol=1e-12)
        assert tr["nodes"]["root"]["visits"] == 4
        assert math.isclose(tr["nodes"]["root"]["value_sum"], 2.0, abs_tol=1e-12)


# ---------------------------------------------------------------------------
# 3. MCTS State Machine Lifecycle, Briefs, Debug Retries, Notes, Circuit Breaker & Replay
# ---------------------------------------------------------------------------


class TestMctsStateMachineBehavior:
    def test_parallel_expansion_injects_ancestor_trajectory_and_sibling_summaries(self, tmp_path: Path) -> None:
        loaded = load_method(REPO_ROOT, "mcts")
        mcts = loaded.instance
        ctx = _HarnessContext(
            tmp_path,
            _default_inputs(max_total_tasks=8, max_concurrent_tasks=3, max_children_per_node=3),
        )

        # Started dispatches 3 concurrent root expansions with distinct focus & sibling awareness
        init_tasks = ctx.step(mcts, Started())
        assert len(init_tasks) == 3
        assert all(isinstance(t, Task) and t.kind is TaskKind.AGENT and t.role == "expander" for t in init_tasks)
        assert [t.meta["node"] for t in init_tasks] == ["n0001", "n0002", "n0003"]
        # Second and third concurrent siblings already see preceding in-flight sibling entries in their briefs
        assert "n0001" in init_tasks[1].brief
        assert "n0001" in init_tasks[2].brief and "n0002" in init_tasks[2].brief

        # Complete n0001..n0003 with distinct action summaries and scores
        summaries = [
            ("Adopted binary partitioning with adaptive pivot", 85.0),
            ("Tried random walk perturbation", 30.0),
            ("Tried uniform grid sweep", 45.0),
        ]
        next_actions: list[Any] = []
        for task, (summary_txt, score_val) in zip(init_tasks, summaries, strict=False):
            impl_view = ctx.mint_view(task)
            eval_tasks = ctx.step(mcts, TaskDone(task=impl_view, summary=summary_txt))
            assert len(eval_tasks) == 1
            assert eval_tasks[0].kind is TaskKind.SCRIPT and eval_tasks[0].name == "evaluate"
            eval_view = ctx.mint_view(eval_tasks[0])
            next_actions = ctx.step(
                mcts,
                TaskDone(task=eval_view, output_json={"fitness": score_val}),
            )

        # Now n0001 is best (85.0). Refill should expand under n0001 and include n0001's trajectory summary!
        impl_after = [a for a in next_actions if isinstance(a, Task) and a.name == "implement"]
        assert len(impl_after) >= 1
        child_of_n1 = next(t for t in impl_after if ctx.state["tree"]["nodes"][t.meta["node"]]["parent"] == "n0001")
        assert "n0001" in child_of_n1.brief
        assert "Adopted binary partitioning with adaptive pivot" in child_of_n1.brief

        # Complete child_of_n1 with its own summary, then force a 2nd sibling under n0001 (via Note on n0001)
        c1_view = ctx.mint_view(child_of_n1)
        c1_eval = ctx.step(mcts, TaskDone(task=c1_view, summary="Added Newton step around pivot"))[0]
        c1_eval_view = ctx.mint_view(c1_eval)
        ctx.step(mcts, TaskDone(task=c1_eval_view, output_json={"fitness": 60.0}))

        note_tasks = ctx.step(
            mcts,
            Note("在 n0001 基础上尝试黄金分割收缩"),
        )
        # Ensure free slot exists if concurrent cap was full; let's inspect tree or run with free slot
        if not note_tasks:
            # Drain one in-flight task to free a concurrent slot for the queued Note
            inflight_nodes = [
                n for n in ctx.state["tree"]["nodes"].values() if n.get("id") != "root" and n.get("inflight")
            ]
            target_nid = inflight_nodes[0]["id"]
            dummy_impl = Task(kind="agent", name="implement", role="expander", meta={"node": target_nid})
            dv = ctx.mint_view(dummy_impl)
            ev_t = ctx.step(mcts, TaskDone(task=dv, summary="side branch"))[0]
            note_tasks = ctx.step(mcts, TaskDone(task=ctx.mint_view(ev_t), output_json={"fitness": 40.0}))

        user_task = next(t for t in note_tasks if isinstance(t, Task) and t.tag == "user")
        assert ctx.state["tree"]["nodes"][user_task.meta["node"]]["parent"] == "n0001"
        # Sibling summary under n0001 ("Added Newton step around pivot") MUST appear in the new sibling's brief!
        assert "Added Newton step around pivot" in user_task.brief

    def test_debug_retry_loop_holds_virtual_loss_until_terminal_and_Supports_min_direction(
        self, tmp_path: Path
    ) -> None:
        loaded = load_method(REPO_ROOT, "mcts")
        mcts = loaded.instance
        ctx = _HarnessContext(
            tmp_path,
            _default_inputs(
                max_total_tasks=2,
                max_concurrent_tasks=1,
                max_debug_attempts=2,
                direction="min",
                score_key="loss",
            ),
        )

        # Rollout 1: fails twice, repairs on debug #2 -> succeeds with loss=0.25!
        t1 = ctx.step(mcts, Started())[0]
        nid1 = t1.meta["node"]
        assert ctx.state["tree"]["nodes"]["root"]["virtual_inflight"] == 1

        v_impl1 = ctx.mint_view(t1)
        t_eval1 = ctx.step(mcts, TaskDone(task=v_impl1, summary="Initial solver"))[0]

        # Eval attempt 1 fails -> debug #1 dispatched, virtual loss MUST remain 1!
        v_eval1 = ctx.mint_view(t_eval1, status=TaskStatus.FAILED)
        dbg1_list = ctx.step(
            mcts,
            TaskFailed(
                task=v_eval1,
                error=TaskError(reason=FailReason.EXIT, message="ZeroDivisionError at line 14"),
                output_json={"loss": None, "error": "ZeroDivisionError at line 14"},
                exit_code=1,
            ),
        )
        assert len(dbg1_list) == 1
        assert dbg1_list[0].name == "debug" and dbg1_list[0].role == "expander"
        assert "ZeroDivisionError" in dbg1_list[0].brief
        assert ctx.state["tree"]["nodes"]["root"]["virtual_inflight"] == 1
        assert ctx.state["tree"]["nodes"][nid1]["visits"] == 0

        # Debug #1 succeeds -> eval attempt 2 fails -> debug #2 dispatched
        t_eval2 = ctx.step(mcts, TaskDone(task=ctx.mint_view(dbg1_list[0]), summary="Guarded denominator"))[0]
        dbg2_list = ctx.step(
            mcts,
            TaskFailed(
                task=ctx.mint_view(t_eval2, status=TaskStatus.FAILED),
                error=TaskError(reason=FailReason.EXIT, message="Shape mismatch"),
                output_json={"loss": None, "error": "Shape mismatch"},
                exit_code=1,
            ),
        )
        assert len(dbg2_list) == 1 and dbg2_list[0].name == "debug"

        # Debug #2 succeeds -> eval attempt 3 succeeds with loss = 0.25!
        t_eval3 = ctx.step(mcts, TaskDone(task=ctx.mint_view(dbg2_list[0]), summary="Fixed tensor shape"))[0]
        after_r1 = ctx.step(
            mcts,
            TaskDone(task=ctx.mint_view(t_eval3), output_json={"loss": 0.25}),
        )
        assert ctx.state["best_score"] == 0.25
        assert ctx.state["best_node_id"] == nid1
        assert ctx.state["tree"]["nodes"][nid1]["state"] == "done"

        # Rollout 2: exhausts both debug attempts -> all_failed -> virtual loss released & q=0 backpropagated -> Finish!
        t2 = after_r1[0]
        nid2 = t2.meta["node"]
        t2_eval1 = ctx.step(mcts, TaskDone(task=ctx.mint_view(t2), summary="Risky step"))[0]
        t2_dbg1 = ctx.step(
            mcts,
            TaskFailed(
                task=ctx.mint_view(t2_eval1, status=TaskStatus.FAILED),
                error=TaskError(reason=FailReason.EXIT, message="err1"),
                output_json={"loss": None, "error": "err1"},
            ),
        )[0]
        t2_eval2 = ctx.step(mcts, TaskDone(task=ctx.mint_view(t2_dbg1), summary="fix1"))[0]
        t2_dbg2 = ctx.step(
            mcts,
            TaskFailed(
                task=ctx.mint_view(t2_eval2, status=TaskStatus.FAILED),
                error=TaskError(reason=FailReason.EXIT, message="err2"),
                output_json={"loss": None, "error": "err2"},
            ),
        )[0]
        t2_eval3 = ctx.step(mcts, TaskDone(task=ctx.mint_view(t2_dbg2), summary="fix2"))[0]
        term_actions = ctx.step(
            mcts,
            TaskFailed(
                task=ctx.mint_view(t2_eval3, status=TaskStatus.FAILED),
                error=TaskError(reason=FailReason.EXIT, message="err3"),
                output_json={"loss": None, "error": "err3"},
            ),
        )
        assert len(term_actions) == 1 and isinstance(term_actions[0], Finish)
        assert ctx.state["tree"]["nodes"][nid2]["state"] == "failed"
        assert ctx.state["tree"]["nodes"]["root"]["virtual_inflight"] == 0
        assert ctx.state["tree"]["nodes"]["root"]["visits"] == 2

    def test_bare_evaluator_circuit_breaker_and_resumed_reevaluation(self, tmp_path: Path) -> None:
        loaded = load_method(REPO_ROOT, "mcts")
        mcts = loaded.instance
        ctx = _HarnessContext(
            tmp_path,
            _default_inputs(max_total_tasks=10, max_concurrent_tasks=1, max_debug_attempts=6),
        )

        cur = ctx.step(mcts, Started())[0]
        nid = cur.meta["node"]
        eval_task = ctx.step(mcts, TaskDone(task=ctx.mint_view(cur), summary="v1"))[0]

        # 4 consecutive bare outputs (missing 'fitness' key) trigger debug retries without Attention
        for attempt in range(4):
            res = ctx.step(mcts, TaskDone(task=ctx.mint_view(eval_task), output_json={"wrong_key": 1}))
            assert len(res) == 1 and isinstance(res[0], Task) and res[0].name == "debug"
            assert ctx.state["bare"] == attempt + 1
            eval_task = ctx.step(mcts, TaskDone(task=ctx.mint_view(res[0]), summary=f"retry-{attempt}"))[0]

        # 5th consecutive bare output triggers Attention circuit breaker and stores reevaluate!
        att_res = ctx.step(mcts, TaskDone(task=ctx.mint_view(eval_task), output_json={}))
        assert len(att_res) == 1 and isinstance(att_res[0], Attention)
        assert ctx.state["bare"] == 0
        assert ctx.state["reevaluate"] == nid

        # Resumed immediately re-evaluates nid!
        resumed_actions = ctx.step(mcts, Resumed(after=12.5))
        assert any(
            isinstance(a, Task) and a.name == "evaluate" and a.meta["node"] == nid for a in resumed_actions
        )

    def test_throttled_headline_and_deterministic_seed_replay(self, tmp_path: Path) -> None:
        def execute_trace(run_root: Path) -> tuple[dict[str, Any], list[tuple[str, bool]], list[dict[str, Any]]]:
            loaded = load_method(REPO_ROOT, "mcts")
            mcts = loaded.instance
            ctx = _HarnessContext(
                run_root,
                _default_inputs(max_total_tasks=6, max_concurrent_tasks=2, max_children_per_node=3),
                seed=20261211,
            )
            scores = [50.0, 40.0, 35.0, 30.0, 20.0, 95.0]
            pending: list[Task] = [t for t in ctx.step(mcts, Started()) if isinstance(t, Task)]
            score_idx = 0
            while pending:
                t = pending.pop(0)
                if t.name in ("implement", "debug"):
                    nxt = ctx.step(mcts, TaskDone(task=ctx.mint_view(t), summary=f"act-{t.meta['node']}"))
                else:
                    sc = scores[score_idx]
                    score_idx += 1
                    nxt = ctx.step(mcts, TaskDone(task=ctx.mint_view(t), output_json={"fitness": sc}))
                pending.extend(item for item in nxt if isinstance(item, Task))
            return ctx.state, ctx.headlines, ctx.latest_panels

        s1, h1, p1 = execute_trace(tmp_path / "rep1")
        s2, h2, p2 = execute_trace(tmp_path / "rep2")

        # Compare normalized state (excluding run_root path differences inside artifact_path)
        def strip_paths(obj: Any) -> Any:
            if isinstance(obj, dict):
                return {k: ("<path>" if k == "artifact_path" else strip_paths(v)) for k, v in obj.items()}
            if isinstance(obj, list):
                return [strip_paths(x) for x in obj]
            return obj

        assert strip_paths(s1) == strip_paths(s2)
        assert h1 == h2
        assert p1 == p2

        # Verify throttled notify=True headlines:
        # Scores were [50 (new best #1 -> notify), 40 (no), 35 (no), 30 (no), 20 (completed==5 -> notify),
        # 95 (new best #6 -> notify)]
        notified = [txt for txt, flag in h1 if flag]
        assert len(notified) == 3


# ---------------------------------------------------------------------------
# 4. Four Web Panels (PanelValidator + SVG Rendering) & Host Agent Compilation
# ---------------------------------------------------------------------------


class TestMctsPanelsAndHostCompilation:
    def test_all_four_panels_validate_with_zero_issues_and_render_svg_cleanly(self, tmp_path: Path) -> None:
        loaded = load_method(REPO_ROOT, "mcts")
        mcts = loaded.instance
        validator = PanelValidator()
        ctx = _HarnessContext(
            tmp_path,
            _default_inputs(max_total_tasks=5, max_concurrent_tasks=2, max_children_per_node=2, max_debug_attempts=0),
        )

        # 1. Right after Started (0 completed scores, 2 running nodes)
        t_init = ctx.step(mcts, Started())
        panels_start = ctx.latest_panels
        assert [p["id"] for p in panels_start] == [
            "mcts-stats",
            "mcts-progress",
            "mcts-lineage",
            "mcts-table",
        ]
        valid_start, issues_start = validator.validate_panels(panels_start)
        assert issues_start == [] and len(valid_start) == 4
        for p in valid_start:
            html_out = render_panel(p)
            assert html_out

        # 2. Complete one valid rollout, one failed rollout, and one user Note rollout
        e1 = ctx.step(mcts, TaskDone(task=ctx.mint_view(t_init[0]), summary="branch alpha"))[0]
        ctx.step(mcts, TaskDone(task=ctx.mint_view(e1), output_json={"fitness": 0.82}))

        e2 = ctx.step(mcts, TaskDone(task=ctx.mint_view(t_init[1]), summary="branch beta"))[0]
        ctx.step(
            mcts,
            TaskFailed(
                task=ctx.mint_view(e2, status=TaskStatus.FAILED),
                error=TaskError(reason=FailReason.EXIT, message="boom"),
                output_json={"fitness": None, "error": "boom"},
            ),
        )

        note_out = ctx.step(mcts, Note("基于 n0001 增加局部精修"))
        user_impl = next((t for t in note_out if isinstance(t, Task) and t.tag == "user"), None)
        if user_impl is not None:
            eu = ctx.step(mcts, TaskDone(task=ctx.mint_view(user_impl), summary="user local polish"))[0]
            ctx.step(mcts, TaskDone(task=ctx.mint_view(eu), output_json={"fitness": 0.94}))

        panels_mid = ctx.latest_panels
        valid_mid, issues_mid = validator.validate_panels(panels_mid)
        assert issues_mid == [] and len(valid_mid) == 4

        pinned = extract_pinned_stats(valid_mid)
        assert len(pinned) == 2

        by_id = {p["id"]: p for p in valid_mid}
        lineage_data = by_id["mcts-lineage"]["data"]
        assert lineage_data["best"] is not None
        # The tree's first node is the root every branch grows out of: no task was dispatched for it and it
        # was never scored, so there is nothing to inspect on it and it is not drawn as a candidate
        roots = [n for n in lineage_data["nodes"] if n["parent"] is None]
        assert len(roots) == 1
        root = roots[0]
        assert root["id"] == "root"
        assert root["clickable"] is False and "ref" not in root and root["insp"] == []
        assert (root["lane"], root["gen"], root["order"], root["quality"], root["state"]) == (
            "root", 0, 0, None, "done"
        )
        # No initial program and no worktree: the root is named after the artifact
        assert root["label"] == "solution.py"
        assert lineage_data["lanes"][0] == {"id": "root", "label": "起点", "role": "dim"}
        depth1 = [n for n in lineage_data["nodes"] if n is not root and n["gen"] == 1]
        assert depth1 and all(n["parent"] == "root" for n in depth1)
        for node in lineage_data["nodes"]:
            if node is root:
                continue
            assert node["ref"] == {"meta": {"node": node["id"]}}
            assert any(str(b).startswith("n=") for b in node["badges"])
            assert any(str(b).startswith("Q=") for b in node["badges"])
            # A node sits in its own depth's column: the root is generation 0
            assert node["badges"][0] == f"深{node['gen']}"

        # Both SVG panels render valid <svg> markup without exception
        for svg_pid in ("mcts-progress", "mcts-lineage"):
            svg_markup, _ = render_panel_svg(by_id[svg_pid])
            assert svg_markup.startswith("<svg") and svg_markup.endswith("</svg>")
        assert "<table" in render_panel(by_id["mcts-table"])

    def test_panels_enforce_2000_point_cap_with_deterministic_sampling(self, tmp_path: Path) -> None:
        loaded = load_method(REPO_ROOT, "mcts")
        mcts = loaded.instance
        validator = PanelValidator()
        ctx = _HarnessContext(
            tmp_path,
            _default_inputs(max_total_tasks=2200, max_concurrent_tasks=1, max_children_per_node=50),
        )
        ctx.step(mcts, Started())
        tree_mod = _load_tree_module()
        tr = ctx.state["tree"]

        # Synthesize > 2100 completed nodes and rollout attempts directly in state
        for i in range(2, 2150):
            parent_id = "root" if i <= 45 else f"n{((i - 2) % 44) + 1:04d}"
            nd = tree_mod.expand_node(tr, parent_id=parent_id, tag="planned", focus=f"bulk-{i}")
            sc = float(i) * 0.01
            nd["raw_score"] = sc
            nd["state"] = "done"
            nd["inflight"] = False
            tr["nodes"]["root"]["virtual_inflight"] = 0
            tr["nodes"][parent_id]["virtual_inflight"] = 0
            nd["virtual_inflight"] = 0
            tr["rollouts"].append({"node_id": nd["id"], "raw_score": sc})
            ctx.state["completed"] += 1
            ctx.state["minted"] += 1
            ctx.state["best_score"] = sc
            ctx.state["best_node_id"] = nd["id"]
            ctx.state["attempts_log"].append(
                {"seq": ctx.state["completed"], "node": nd["id"], "score": sc, "tag": "planned", "is_best": (i == 2149)}
            )
        tree_mod.recompute_normalized_values(tr, direction="max")

        ctx.step(mcts, Resumed(after=1.0))
        sampled_panels = ctx.latest_panels
        valid_sampled, issues_sampled = validator.validate_panels(sampled_panels)
        assert issues_sampled == [] and len(valid_sampled) == 4
        by_id = {p["id"]: p for p in valid_sampled}
        assert "已抽样" in by_id["mcts-progress"]["caption"]
        assert "已抽样" in by_id["mcts-lineage"]["caption"]
        assert "已抽样" in by_id["mcts-table"]["caption"]

    def test_install_host_compiles_expander_agent_preserving_body_verbatim(self, tmp_path: Path) -> None:
        expander_md = MCTS_DIR / "agents" / "expander.md"
        assert expander_md.is_file()
        raw_source = expander_md.read_text(encoding="utf-8")
        parsed = split_agent_frontmatter(raw_source, fallback_name="expander")
        assert parsed.role_name == "expander"
        assert set(parsed.neutral_tools) == {"read", "write", "edit", "bash", "glob", "grep"}
        assert "{{" not in parsed.verbatim_body
        assert "mcp__grove__" not in parsed.verbatim_body
        assert "grove_done" in parsed.verbatim_body

        proj = tmp_path / "host_proj"
        proj.mkdir()
        (proj / "grove.yml").write_text(
            "method: mcts\ninputs:\n  goal: demo\n  evaluator: [python, eval.py]\n",
            encoding="utf-8",
        )

        for host_name, agent_rel in (
            (HostName.CLAUDE, ".claude/agents/grove-mcts-expander.md"),
            (HostName.CAC, ".cac/agents/grove-mcts-expander.md"),
            (HostName.OPENCODE, ".opencode/agents/grove-mcts-expander.md"),
        ):
            receipt = install_host(proj, host=host_name, method_ref="mcts")
            compiled_path = proj / agent_rel
            assert compiled_path.is_file(), f"Missing compiled agent for {host_name}: { receipt }"
            compiled_parsed = split_agent_frontmatter(
                compiled_path.read_text(encoding="utf-8"),
                fallback_name="expander",
            )
            assert compiled_parsed.verbatim_body == parsed.verbatim_body

        codex_receipt = install_host(proj, host=HostName.CODEX, method_ref="mcts")
        assert any("mcts" in p or "config.toml" in p for p in codex_receipt.written_files)


# ---------------------------------------------------------------------------
# 5. Real RuntimeEngine End-to-End Runs (Single-File & Git Worktree Modes)
# ---------------------------------------------------------------------------


def _drive_engine_to_completion(
    engine: RuntimeEngine,
    run_id: str,
    agent_executor: Any,
    *,
    inject_note_at_completed: tuple[int, str] | None = None,
    timeout_s: float = 60.0,
) -> dict[str, Any]:
    """Drive real RuntimeEngine loop (grove_next -> agent -> grove_done / grove_wait) until finished.

    ``timeout_s`` has to cover the evaluator jobs, which are real processes: the runs in this file
    take 9-15 s on Windows 11.
    """
    deadline = time.monotonic() + timeout_s
    note_sent = False
    while time.monotonic() < deadline:
        step = engine.next_step(run_id)
        if step.get("finished"):
            return step["finished"]

        # Run what this step claimed before anything else: a claimed dispatch that is left alone
        # keeps its task `running` for good, and the run then waits for it until the timeout.
        dispatches = step.get("dispatch") or []
        for disp in dispatches:
            summary = agent_executor(disp)
            engine.complete_task(
                run_id,
                disp["task_id"],
                disp["dispatch"],
                status="ok",
                summary=summary,
            )

        if inject_note_at_completed is not None and not note_sent:
            target_cnt, note_txt = inject_note_at_completed
            status_payload = engine.get_status(run_id)
            if status_payload.get("status") == "running":
                with engine._open_store(run_id) as st:
                    run_row = st.get_run(run_id)
                    cur_state = json.loads((run_row.state_json if run_row else "{}") or "{}")
                if int(cur_state.get("completed", 0)) >= target_cnt:
                    note_sent = True
                    engine.add_note(run_id, note_txt)
                    continue

        if dispatches:
            continue

        if step.get("spawn_waiter"):
            engine.wait_for_change(run_id, seconds=2.0)
            continue

        time.sleep(0.02)

    raise TimeoutError(f"Run {run_id} did not reach terminal state within {timeout_s}s")


class TestMctsRuntimeEngineE2E:
    def test_single_file_e2e_with_real_number_guessing_evaluator_debug_and_note(self, tmp_path: Path) -> None:
        proj = tmp_path / "ng_mcts"
        proj.mkdir()
        shutil.copy2(NUMBER_GUESSING_DIR / "evaluator.py", proj / "evaluator.py")
        shutil.copy2(NUMBER_GUESSING_DIR / "initial_program.py", proj / "initial_program.py")

        (proj / "grove.yml").write_text(
            "method: mcts\n"
            "run:\n"
            "  max_parallel: 3\n"
            "  seed: 7\n"
            "inputs:\n"
            "  goal: Find the secret integer in [1, 100000]\n"
            '  evaluator: ["python", "evaluator.py", "--artifact", "$ARTIFACT", "--out", "$OUTPUT_JSON"]\n'
            "  artifact: guess.py\n"
            "  initial_program: initial_program.py\n"
            "  max_total_tasks: 6\n"
            "  max_concurrent_tasks: 2\n"
            "  max_children_per_node: 2\n"
            "  max_debug_attempts: 1\n",
            encoding="utf-8",
        )

        engine = RuntimeEngine(proj)
        started = engine.start_or_resume()
        run_id = started["run_id"]

        candidate_guesses = [30000, 40000, "INVALID_FIRST_TRY", 42000, 42400, 42424, 42420, 42424]
        call_counter = [0]

        def execute_agent(disp: Mapping[str, Any]) -> str:
            order_path = proj / disp["order_path"]
            order_text = order_path.read_text(encoding="utf-8")
            task_dir = order_path.parent
            idx = call_counter[0]
            call_counter[0] += 1

            is_debug = "task_name: debug" in order_text
            if is_debug:
                val = 41500
                (task_dir / "guess.py").write_text(f"def guess() -> int:\n    return {val}\n", encoding="utf-8")
                return f"Repaired return type to integer {val}"

            choice = candidate_guesses[min(idx, len(candidate_guesses) - 1)]
            if choice == "INVALID_FIRST_TRY":
                # Deliberately return out-of-type string to exercise real evaluator exit=1 -> debug repair!
                (task_dir / "guess.py").write_text("def guess():\n    return 'not-an-int'\n", encoding="utf-8")
                return "Attempted symbolic return"

            (task_dir / "guess.py").write_text(f"def guess() -> int:\n    return {choice}\n", encoding="utf-8")
            return f"Refined guess toward {choice}"

        finished = _drive_engine_to_completion(
            engine,
            run_id,
            execute_agent,
            inject_note_at_completed=(2, "基于 n0002 精确收敛到 42424"),
        )
        assert finished["status"] == str(RunStatus.FINISHED)

        rdir = engine.run_dir(run_id)
        assert (rdir / "views.json").is_file()
        assert (rdir / "run-page.html").is_file()
        assert (rdir / "summary.md").is_file()
        assert (rdir / "summary.json").is_file()

        archive_html = (rdir / "run-page.html").read_text(encoding="utf-8")
        assert "<svg" in archive_html and "lineage-node" in archive_html
        for expected_pid in ("mcts-stats", "mcts-progress", "mcts-table"):
            assert expected_pid in archive_html

        summary_payload = json.loads((rdir / "summary.json").read_text(encoding="utf-8"))
        assert summary_payload["dropped_panel_issues"] == []
        assert len(summary_payload["pinned_stats"]) == 2

        views_payload = json.loads((rdir / "views.json").read_text(encoding="utf-8"))
        panels = views_payload["panels"] if isinstance(views_payload, Mapping) else views_payload
        valid_panels, issues = PanelValidator().validate_panels(panels)
        assert issues == [] and len(valid_panels) == 4

        with engine._open_store(run_id) as store:
            run_row = store.get_run(run_id)
            assert run_row is not None
            final_state = json.loads(run_row.state_json or "{}")
            debug_tasks = [t for t in store.list_tasks(run_id) if t.name == "debug"]
        assert len(debug_tasks) >= 1, "Expected real evaluator failure to trigger at least one debug repair"
        assert math.isclose(final_state["best_score"], 1.0, rel_tol=1e-9)

    def test_git_worktree_e2e_preserves_clean_host_repo_and_records_commit_dag(self, tmp_path: Path) -> None:
        repo = tmp_path / "wt_mcts_repo"
        repo.mkdir()
        subprocess.run(["git", "init"], cwd=repo, check=True, capture_output=True)
        subprocess.run(["git", "config", "user.email", "test@grove.local"], cwd=repo, check=True)
        subprocess.run(["git", "config", "user.name", "Grove Test"], cwd=repo, check=True)

        (repo / "pkg").mkdir()
        (repo / "pkg" / "__init__.py").write_text("", encoding="utf-8")
        (repo / "pkg" / "solver.py").write_text(
            "def compute() -> float:\n    return 10.0\n",
            encoding="utf-8",
        )
        (repo / "eval_repo.py").write_text(
            "import json, sys\n"
            "from pkg.solver import compute\n"
            "val = float(compute())\n"
            "payload = {'fitness': val, 'metrics': {'val': val}}\n"
            "with open(sys.argv[1], 'w', encoding='utf-8') as f:\n"
            "    json.dump(payload, f)\n",
            encoding="utf-8",
        )
        subprocess.run(["git", "add", "-A"], cwd=repo, check=True)
        subprocess.run(["git", "commit", "-m", "init"], cwd=repo, check=True, capture_output=True)

        install_host(repo, host=HostName.CLAUDE, method_ref="mcts")
        (repo / "grove.yml").write_text(
            "method: mcts\n"
            "run:\n"
            "  max_parallel: 2\n"
            "  seed: 19\n"
            "  workspace:\n"
            '    protected_paths: ["eval_repo.py"]\n'
            "inputs:\n"
            "  goal: Maximize pkg.solver.compute() in multi-file repository\n"
            '  evaluator: ["python", "eval_repo.py", "$OUTPUT_JSON"]\n'
            "  artifact: pkg/solver.py\n"
            "  use_worktree: true\n"
            "  max_total_tasks: 5\n"
            "  max_concurrent_tasks: 2\n"
            "  max_children_per_node: 2\n"
            "  max_debug_attempts: 1\n",
            encoding="utf-8",
        )

        engine = RuntimeEngine(repo)
        # A project-level install leaves .claude/ and .mcp.json visible to git by design; record
        # the status before the run and require the run itself to leave it unchanged.
        status_before = subprocess.run(
            ["git", "status", "--porcelain"],
            cwd=repo,
            check=True,
            capture_output=True,
            text=True,
        ).stdout
        started = engine.start_or_resume()
        run_id = started["run_id"]
        step_counter = [0]

        def execute_wt_agent(disp: Mapping[str, Any]) -> str:
            step_counter[0] += 1
            wt_dir = repo / ".grove" / "wt" / run_id / disp["task_id"]
            assert wt_dir.is_dir(), f"Expected isolated Git worktree at {wt_dir}"
            solver_py = wt_dir / "pkg" / "solver.py"
            prev_text = solver_py.read_text(encoding="utf-8")
            # Build cumulatively on parent worktree's value to verify parent->child Git lineage inheritance!
            prev_val = 10.0
            for tok in prev_text.replace("\n", " ").split():
                try:
                    prev_val = float(tok)
                except ValueError:
                    continue
            new_val = prev_val + 15.0 * step_counter[0]
            solver_py.write_text(f"def compute() -> float:\n    return {new_val:.1f}\n", encoding="utf-8")
            return f"Increased solver output from {prev_val:.1f} to {new_val:.1f}"

        finished = _drive_engine_to_completion(engine, run_id, execute_wt_agent)
        assert finished["status"] == str(RunStatus.FINISHED)

        # Host repository working tree must remain untouched by the run: the tracked solver
        # is unchanged, `git status --porcelain` is byte-identical to the pre-run snapshot
        # (only the by-design install artifacts remain), and nothing under `.grove/`
        # (worktrees, run state) ever leaks into the host repo status.
        host_solver = (repo / "pkg" / "solver.py").read_text(encoding="utf-8")
        assert "return 10.0" in host_solver
        git_status = subprocess.run(
            ["git", "status", "--porcelain"],
            cwd=repo,
            check=True,
            capture_output=True,
            text=True,
        )
        assert git_status.stdout == status_before
        assert ".grove" not in git_status.stdout

        # Private refs/grove/<run_id>/* permanent Commit DAG snapshots exist and best > initial
        refs_proc = subprocess.run(
            ["git", "for-each-ref", f"refs/grove/{run_id}/", "--format=%(refname)"],
            cwd=repo,
            check=True,
            capture_output=True,
            text=True,
        )
        ref_lines = [ln for ln in refs_proc.stdout.splitlines() if ln.strip()]
        assert len(ref_lines) >= 6  # root + 5 candidate code tasks

        with engine._open_store(run_id) as store:
            run_row = store.get_run(run_id)
            assert run_row is not None
            final_state = json.loads(run_row.state_json or "{}")
        # Depth >= 2 node inherited parent's worktree (> 10 + single increment)
        max_depth = max(
            n["depth"] for nid, n in final_state["tree"]["nodes"].items() if nid != "root"
        )
        assert max_depth >= 2
        assert final_state["best_score"] > 50.0


# ---------------------------------------------------------------------------
# 6. WP10: the start point as the baseline, what each node measured, progress in the search's own units
# ---------------------------------------------------------------------------

# What the prepare task brings under the research contract
_MCTS_PREPARED: dict[str, Any] = {
    "root": "a" * 40,
    "limits": {"max_proposals": 4, "max_concurrent_workers": 1},
    "spec": {
        "directions": {"fitness": "max", "latency_ms": "min"},
        "metrics_schema": {
            "properties": {
                "primary": {"properties": {"fitness": {"type": "number"}, "latency_ms": {"type": "number"}}},
                "auxiliary": {"properties": {}},
            }
        },
        "result_schema": {},
    },
    "baseline": {"selected_runs": [1], "primary": {"fitness": 0.6, "latency_ms": 2.0}, "auxiliary": {}},
    "fixed": ["evaluator.py"],
}


def _mcts_data(ctx: _HarnessContext, panel_id: str) -> dict[str, Any]:
    return {panel["id"]: panel["data"] for panel in ctx.latest_panels}[panel_id]


def _mcts_items(ctx: _HarnessContext) -> dict[str, Any]:
    return {item["id"]: item for item in _mcts_data(ctx, "mcts-stats")["items"]}


def _mcts_nodes(ctx: _HarnessContext) -> dict[str, Any]:
    return {node["id"]: node for node in _mcts_data(ctx, "mcts-lineage")["nodes"]}


def _mcts_readings(node: Mapping[str, Any]) -> list[tuple[str, float, str]]:
    return [(metric["id"], metric["value"], metric["direction"]) for metric in node.get("metrics", [])]


def _mcts_implements(actions: list[Any]) -> list[Task]:
    return [task for task in actions if isinstance(task, Task) and task.name == "implement"]


def _mcts_evaluated(ctx: _HarnessContext, mcts: Any, implement: Task, output: Mapping[str, Any]) -> list[Any]:
    """Take one node's implementation through its evaluation."""
    [evaluate] = ctx.step(mcts, TaskDone(task=ctx.mint_view(implement), summary="changed"))
    assert evaluate.name == "evaluate"
    return ctx.step(mcts, TaskDone(task=ctx.mint_view(evaluate), output_json=dict(output)))


def _mcts_under_contract(base: Path, mcts: Any) -> tuple[_HarnessContext, Task]:
    """A search started under the research contract, its prepare task just answered: the context and the
    one implementation it dispatched."""
    ctx = _HarnessContext(
        base,
        _default_inputs(evaluator=["python", "evaluator.py", "{output_dir}"], max_concurrent_tasks=1),
    )
    [task] = ctx.step(mcts, Started())
    assert task.name == "prepare"
    actions = ctx.step(mcts, TaskDone(task=ctx.mint_view(task), output_json=_MCTS_PREPARED))
    (implement,) = _mcts_implements(actions)
    return ctx, implement


class TestMctsStartPointFactsAndProgress:
    def test_the_start_point_is_reported_as_the_baseline(self, tmp_path: Path) -> None:
        mcts = load_method(REPO_ROOT, "mcts").instance
        # Under the research contract the prepare task brings what was measured of the starting code
        ctx = _HarnessContext(
            tmp_path,
            _default_inputs(evaluator=["python", "evaluator.py", "{output_dir}"], max_concurrent_tasks=1),
        )
        [task] = ctx.step(mcts, Started())
        assert task.name == "prepare" and ctx.baselines == []
        view = ctx.mint_view(task)
        ctx.step(mcts, TaskDone(task=view, output_json=_MCTS_PREPARED))
        assert ctx.baselines == [("基线：起始代码", {"fitness": 0.6, "latency_ms": 2.0}, view.id)]
        # In the light mode there is no start point, so nothing is ever reported as one
        light = _HarnessContext(tmp_path / "light", _default_inputs(max_total_tasks=4, max_concurrent_tasks=1))
        (implement,) = light.step(mcts, Started())
        _mcts_evaluated(light, mcts, implement, {"fitness": 0.5})
        assert light.baselines == []

    def test_nodes_carry_what_they_measured(self, tmp_path: Path) -> None:
        mcts = load_method(REPO_ROOT, "mcts").instance
        ctx = _HarnessContext(tmp_path, _default_inputs(max_total_tasks=4, max_concurrent_tasks=1))
        (implement,) = ctx.step(mcts, Started())
        # Before a score a node says nothing, and so does a start that was never measured
        assert "metrics" not in _mcts_nodes(ctx)["n0001"] and "metrics" not in _mcts_nodes(ctx)["root"]
        (following,) = _mcts_implements(_mcts_evaluated(ctx, mcts, implement, {"fitness": 0.5}))
        nodes = _mcts_nodes(ctx)
        # The light mode gives a direction to the score alone
        assert _mcts_readings(nodes["n0001"]) == [("fitness", 0.5, "max")]
        assert "metrics" not in nodes[following.meta["node"]] and "metrics" not in nodes["root"]
        # Under the research contract every metric the spec gives a direction to is read, converted where due
        research, implement = _mcts_under_contract(tmp_path / "r", mcts)
        assert _mcts_readings(_mcts_nodes(research)["root"]) == [
            ("fitness", 0.6, "max"),
            ("latency_ms", 2.0, "min"),
        ]
        _mcts_evaluated(
            research,
            mcts,
            implement,
            {"metrics": {"primary": {"fitness": 0.7, "latency_us": 1500}, "auxiliary": {}}},
        )
        measured = _mcts_nodes(research)[implement.meta["node"]]
        assert _mcts_readings(measured) == [("fitness", 0.7, "max"), ("latency_ms", 1.5, "min")]
        assert measured["metrics"][1]["label"] == "latency_ms（由 latency_us 换算）"

    def test_progress_is_counted_in_the_searches_own_units(self, tmp_path: Path) -> None:
        mcts = load_method(REPO_ROOT, "mcts").instance
        ctx = _HarnessContext(tmp_path, _default_inputs(max_total_tasks=4, max_concurrent_tasks=1))
        (implement,) = ctx.step(mcts, Started())
        items = _mcts_items(ctx)
        progress = items["rollout_progress"]
        assert (progress["progress"], progress["value"], progress["total"], progress["unit"]) == (True, 0, 4, "次模拟")
        assert "任务" not in json.dumps(items, ensure_ascii=False)
        # The best is declared the best; in the light mode it is the first score's
        assert items["best_score"]["best"] is True and items["best_score"]["value"] == "—"
        assert items["best_score"]["compare"] == "方向 max · 等待首个评分"
        _mcts_evaluated(ctx, mcts, implement, {"fitness": 0.5})
        items = _mcts_items(ctx)
        assert (items["best_score"]["value"], items["best_score"]["compare"]) == (0.5, "节点 n0001 · 方向 max")
        assert (items["rollout_progress"]["value"], items["rollout_progress"]["total"]) == (1, 4)
        # Under the research contract the baseline holds the best until a node passes it
        research, implement = _mcts_under_contract(tmp_path / "r", mcts)
        items = _mcts_items(research)
        assert items["best_score"]["value"] == "—" and items["best_score"]["compare"] == "尚无候选超过基线"
        assert (items["rollout_progress"]["value"], items["rollout_progress"]["total"]) == (0, 4)
        actions = _mcts_evaluated(research, mcts, implement, {"metrics": {"primary": {"fitness": 0.55}}})
        (following,) = _mcts_implements(actions)
        items = _mcts_items(research)
        assert items["best_score"]["value"] == "—" and items["best_score"]["compare"] == "尚无候选超过基线"
        _mcts_evaluated(research, mcts, following, {"metrics": {"primary": {"fitness": 0.7}}})
        items = _mcts_items(research)
        assert items["best_score"]["value"] == 0.7
        assert items["best_score"]["compare"] == f"节点 {following.meta['node']} · 方向 max"
