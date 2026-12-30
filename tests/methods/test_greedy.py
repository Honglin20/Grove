"""Comprehensive TDD unit, contract, panel, host-install, and RuntimeEngine E2E tests for ``methods/greedy``."""

from __future__ import annotations

import ast
import copy
import json
import random
import shutil
import subprocess
import sys
from collections.abc import Iterable, Mapping, Sequence
from pathlib import Path
from typing import Any

import pytest

from grove.api import (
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
from grove.host import install_host, split_agent_frontmatter
from grove.plot.charts import extract_pinned_stats, render_panel, render_panel_svg
from grove.plot.validator import PanelValidator
from grove.runtime.loader import (
    load_method,
    load_project_config,
    parse_method_manifest,
)
from grove.runtime.run import RuntimeEngine
from grove.spec import FailReason, NotesPolicy, RunStatus, TaskKind, TaskStatus

REPO_ROOT = Path(__file__).resolve().parents[2]

# The current interpreter as it can be written into a double-quoted YAML scalar: a Windows path
# holds backslashes, which YAML reads as escape sequences there.
PY_YAML = sys.executable.replace("\\", "/")
GREEDY_METHOD_DIR = REPO_ROOT / "methods" / "greedy"
GREEDY_EXAMPLE_DIR = REPO_ROOT / "examples" / "greedy"
NUMBER_GUESSING_DIR = REPO_ROOT / "examples" / "number-guessing"


def _greedy_flow() -> Any:
    """The method's own ``flow`` module, loaded the way the runtime loads it."""
    loaded = load_method(REPO_ROOT, "greedy")
    pkg_name = loaded.method_cls.__module__.rsplit(".", 1)[0]
    return sys.modules[f"{pkg_name}.flow"]


# ---------------------------------------------------------------------------
# Deterministic In-Memory Test Harness Implementing ContextProtocol
# ---------------------------------------------------------------------------


class _FakeTaskQuery(TaskQueryProtocol):
    def __init__(self, tasks: dict[str, TaskView]) -> None:
        self._tasks = tasks

    def get(self, task_id: str) -> TaskView | None:
        return self._tasks.get(task_id)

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
            names = {name} if isinstance(name, str) else {str(n) for n in name}

        out: list[TaskView] = []
        for tv in self._tasks.values():
            if statuses is not None and str(tv.status) not in statuses:
                continue
            if names is not None and tv.name not in names:
                continue
            out.append(tv)
        return out


class _FakeCommitQuery(CommitQueryProtocol):
    def __init__(self, commits: dict[str, CommitInfo]) -> None:
        self._commits = commits

    def get(self, task_id: str) -> CommitInfo | None:
        return self._commits.get(task_id)


class _Harness:
    """Pure synchronous event driver exercising ``Greedy.on_event`` with real ``PanelValidator``."""

    def __init__(
        self,
        tmp_path: Path,
        *,
        raw_inputs: Mapping[str, Any] | None = None,
        seed: int = 42,
    ) -> None:
        self.loaded = load_method(REPO_ROOT, "greedy")
        base_inputs: dict[str, Any] = {
            "goal": "Optimize target objective cleanly",
            "evaluator": ["python3", "evaluator.py", "--artifact", "$ARTIFACT", "--out", "$OUTPUT_JSON"],
        }
        if raw_inputs:
            base_inputs.update(raw_inputs)
        self.inputs = self.loaded.validate_inputs(base_inputs)
        self.seed = seed
        self.event_seq = 0
        self.task_seq = 0
        self.state: dict[str, Any] = {}
        self.run_dir = tmp_path / "sim_run"
        self.paths = RunPaths(
            run_dir=self.run_dir,
            work_dir=self.run_dir / "work",
            method_dir=GREEDY_METHOD_DIR,
            project_dir=tmp_path,
        )
        self.tasks_map: dict[str, TaskView] = {}
        self.task_specs: dict[str, Task] = {}
        self.commits_map: dict[str, CommitInfo] = {}
        self.validator = PanelValidator()
        self.latest_panels: list[dict[str, Any]] = []
        self.panel_issues: list[Any] = []
        self.headlines: list[tuple[str, bool]] = []
        self.logs: list[str] = []
        self.baselines: list[tuple[str | None, dict[str, Any], str | None]] = []

    def _make_ctx(self) -> ContextProtocol:
        harness = self
        rng = random.Random(f"{self.seed}:{self.event_seq}")

        class _Ctx:
            def __init__(self) -> None:
                self.state = harness.state
                self.inputs = harness.inputs
                self.env: Mapping[str, str] = {}
                self.paths = harness.paths
                self.tasks = _FakeTaskQuery(harness.tasks_map)
                self.commits = _FakeCommitQuery(harness.commits_map)
                self.rng = rng
                self.wall_seconds = 0.0

            def set_baseline(self, label: str | None, metrics: Any, task_id: str | None = None) -> None:
                harness.baselines.append((label, dict(metrics), task_id))

            def publish(self, panels: Sequence[Mapping[str, Any]]) -> list[Any]:
                valid, issues = harness.validator.validate_panels(panels)
                harness.latest_panels = valid
                harness.panel_issues.extend(issues)
                return list(issues)

            def headline(self, text: str, notify: bool = False) -> None:
                harness.headlines.append((text, notify))

            def log(self, text: str) -> None:
                harness.logs.append(text)

        ctx = _Ctx()
        assert isinstance(ctx, ContextProtocol)
        return ctx

    def send(self, event: Any) -> list[Any]:
        self.event_seq += 1
        # Round-trip state through JSON before & after every event to prove 100% JSON serializability
        self.state = json.loads(json.dumps(self.state))
        ctx = self._make_ctx()
        actions = self.loaded.instance.on_event(ctx, event)
        self.state = json.loads(json.dumps(ctx.state))

        registered: list[Any] = []
        for act in actions:
            if isinstance(act, Task):
                self.task_seq += 1
                tid = f"t-{self.task_seq:04d}"
                tdir = self.run_dir / "tasks" / tid
                tv = TaskView(
                    id=tid,
                    name=act.name,
                    kind=act.kind,
                    status=TaskStatus.RUNNING,
                    dir=tdir,
                    role=act.role,
                    tag=act.tag,
                    meta=act.meta,
                    dispatch=1 if act.kind is TaskKind.AGENT else 0,
                )
                self.tasks_map[tid] = tv
                self.task_specs[tid] = act
                registered.append((tid, act))
            else:
                registered.append(act)
        return registered

    def finish_done(
        self,
        tid: str,
        *,
        summary: str = "mutated candidate",
        output_json: Mapping[str, Any] | None = None,
    ) -> list[Any]:
        old = self.tasks_map[tid]
        done_view = TaskView(
            id=old.id,
            name=old.name,
            kind=old.kind,
            status=TaskStatus.DONE,
            dir=old.dir,
            role=old.role,
            tag=old.tag,
            meta=old.meta,
            dispatch=old.dispatch,
            duration=0.25,
        )
        self.tasks_map[tid] = done_view
        ev = TaskDone(
            task=done_view,
            summary=summary,
            output_json=dict(output_json or {}),
            exit_code=0,
            duration=0.25,
        )
        return self.send(ev)

    def finish_failed(
        self,
        tid: str,
        *,
        reason: FailReason = FailReason.EXIT,
        message: str = "evaluation exited 1",
        output_json: Mapping[str, Any] | None = None,
        exit_code: int | None = 1,
    ) -> list[Any]:
        old = self.tasks_map[tid]
        failed_view = TaskView(
            id=old.id,
            name=old.name,
            kind=old.kind,
            status=TaskStatus.FAILED,
            dir=old.dir,
            role=old.role,
            tag=old.tag,
            meta=old.meta,
            dispatch=old.dispatch,
            duration=0.25,
        )
        self.tasks_map[tid] = failed_view
        ev = TaskFailed(
            task=failed_view,
            error=TaskError(reason=reason, message=message),
            output_json=dict(output_json or {}),
            exit_code=exit_code,
            duration=0.25,
        )
        return self.send(ev)


# ---------------------------------------------------------------------------
# 1. Manifest, Input Schema, Pure-Plugin AST & Agent Template Tests
# ---------------------------------------------------------------------------


class TestGreedyManifestAndIsolation:
    def test_manifest_matches_master_plan_section_5_2(self) -> None:
        manifest = parse_method_manifest(GREEDY_METHOD_DIR)
        assert manifest["name"] == "greedy"
        assert manifest["spec"] == "3.2"
        assert manifest["notes"] is NotesPolicy.ACCEPT
        assert manifest["entry"] == "flow.py:Greedy"
        assert len(manifest["agent_files"]) == 1
        assert manifest["agent_files"][0].name == "mutator.md"

        expected_inputs = {
            "research": ("string", "research.md"),
            "spec": ("string", "research_spec.json"),
            "baseline_dir": ("string", ""),
            "evaluator": ("array", ["$GROVE_PYTHON", "evaluator.py", "--output-dir", "{output_dir}"]),
            "profiles": ("object", {}),
            "fixed_paths": ("array", ["evaluator.py"]),
            "eval_resources": ("object", {}),
            "guidance": ("string", ""),
            "goal": ("string", ""),
            "artifact": ("string", "solution.py"),
            "initial_program": ("string", ""),
            "use_worktree": ("boolean", False),
            "max_total_tasks": ("integer", 30),
            "max_concurrent_tasks": ("integer", 2),
            "max_debug_attempts": ("integer", 2),
            "direction": ("string", "max"),
            "eval_timeout": ("string", "10m"),
            "score_key": ("string", "fitness"),
        }
        schema = manifest["inputs_schema"]
        assert set(schema.keys()) == set(expected_inputs.keys())
        for key, (exp_type, exp_default) in expected_inputs.items():
            assert schema[key]["type"] == exp_type
            assert schema[key]["default"] == exp_default
        assert list(schema["direction"]["enum"]) == ["max", "min"]

    def test_input_validation_defaults_and_rejections(self) -> None:
        loaded = load_method(REPO_ROOT, "greedy")
        zero_cfg = loaded.validate_inputs({})
        assert zero_cfg["research"] == "research.md"
        assert "{output_dir}" in zero_cfg["evaluator"]

        resolved = loaded.validate_inputs(
            {
                "goal": "Minimize latency",
                "evaluator": ["python3", "eval.py"],
                "direction": "min",
                "score_key": "latency_ms",
            }
        )
        assert resolved["artifact"] == "solution.py"
        assert resolved["max_total_tasks"] == 30
        assert resolved["max_concurrent_tasks"] == 2
        assert resolved["max_debug_attempts"] == 2
        assert resolved["direction"] == "min"
        assert resolved["score_key"] == "latency_ms"

        with pytest.raises(ValueError, match="direction"):
            loaded.validate_inputs(
                {
                    "goal": "Bad direction",
                    "evaluator": ["python3", "eval.py"],
                    "direction": "sideways",
                }
            )

    def test_pure_plugin_rule_imports_only_stdlib_and_grove_api(self) -> None:
        py_files = sorted(GREEDY_METHOD_DIR.rglob("*.py"))
        assert len(py_files) >= 2
        stdlib_names = set(sys.stdlib_module_names) | {"__future__"}
        forbidden_io_modules = {"subprocess", "socket", "urllib", "http", "sqlite3", "shutil", "tempfile"}

        for py_file in py_files:
            source = py_file.read_text(encoding="utf-8")
            tree = ast.parse(source, filename=str(py_file))
            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    for alias in node.names:
                        top = alias.name.split(".")[0]
                        assert top in stdlib_names or alias.name == "grove.api", (
                            f"Forbidden import {alias.name!r} in {py_file}"
                        )
                        assert top not in forbidden_io_modules, (
                            f"External I/O module {alias.name!r} forbidden in pure state machine {py_file}"
                        )
                elif isinstance(node, ast.ImportFrom):
                    if node.level and node.level > 0:
                        continue
                    assert node.module is not None
                    top = node.module.split(".")[0]
                    if top == "grove":
                        assert node.module == "grove.api", (
                            f"Method plugin may only import from 'grove.api', got {node.module!r} in {py_file}"
                        )
                    else:
                        assert top in stdlib_names, f"Non-stdlib import {node.module!r} in {py_file}"
                        assert top not in forbidden_io_modules, (
                            f"External I/O module {node.module!r} forbidden in pure state machine {py_file}"
                        )
                elif isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
                    assert node.func.id != "open", f"Direct file open() call forbidden in {py_file}"

    def test_mutator_agent_frontmatter_and_host_neutral_body(self) -> None:
        agent_path = GREEDY_METHOD_DIR / "agents" / "mutator.md"
        assert agent_path.is_file()
        raw = agent_path.read_text(encoding="utf-8")
        parsed = split_agent_frontmatter(raw, fallback_name="fallback")
        assert parsed.role_name == "mutator"
        assert parsed.description
        assert parsed.neutral_tools == ("read", "write", "edit", "bash", "glob", "grep")
        assert "grove_done" in parsed.verbatim_body
        assert "{{" not in parsed.verbatim_body
        assert "}}" not in parsed.verbatim_body
        assert "mcp__grove__" not in parsed.verbatim_body

    def test_example_grove_yml_is_valid_and_references_number_guessing(self) -> None:
        cfg_file = GREEDY_EXAMPLE_DIR / "grove.yml"
        assert cfg_file.is_file()
        proj_cfg = load_project_config(GREEDY_EXAMPLE_DIR)
        assert proj_cfg.method_ref == "greedy"
        loaded = load_method(GREEDY_EXAMPLE_DIR, proj_cfg.method_ref)
        resolved = loaded.validate_inputs(proj_cfg.raw_inputs)
        assert resolved["initial_program"] == "../number-guessing/initial_program.py"
        assert (GREEDY_EXAMPLE_DIR / resolved["initial_program"]).resolve().is_file()
        eval_script = next(arg for arg in resolved["evaluator"] if "evaluator.py" in str(arg))
        assert (GREEDY_EXAMPLE_DIR / eval_script).resolve().is_file()


# ---------------------------------------------------------------------------
# 2. Monotonic Hill-Climbing ("max" and "min")
# ---------------------------------------------------------------------------


class TestMonotonicHillClimbing:
    def test_strict_monotonic_acceptance_max_direction_rejects_regressions_and_ties(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv("GROVE_HOME", str(tmp_path / "gh"))
        h = _Harness(
            tmp_path,
            raw_inputs={
                "max_total_tasks": 5,
                "max_concurrent_tasks": 1,
                "direction": "max",
                "initial_program": "initial_program.py",
            },
        )

        # 1. c0001 anchored on initial_program -> score 0.50 (initial best accepted)
        [(t1, impl1)] = h.send(Started())
        assert impl1.kind is TaskKind.AGENT
        assert impl1.name == "implement"
        assert impl1.role == "mutator"
        assert impl1.deliverables == ("solution.py",)
        assert "initial_program.py" in impl1.brief
        c1_id = impl1.meta["cand"]
        assert c1_id == "c0001"

        [(e1, eval1)] = h.finish_done(t1, summary="baseline shift")
        assert eval1.kind is TaskKind.SCRIPT
        assert eval1.name == "evaluate"
        [(t2, impl2)] = h.finish_done(e1, output_json={"fitness": 0.50})
        assert h.state["best_cand_id"] == "c0001"
        assert h.state["best_score"] == pytest.approx(0.50)
        assert h.state["improvements"] == 1

        # 2. c0002 must anchor on c0001; score 0.40 -> rejected
        assert impl2.meta["cand"] == "c0002"
        assert h.state["candidates"]["c0002"]["parent"] == "c0001"
        assert "c0001" in impl2.brief
        [(e2, _)] = h.finish_done(t2, summary="bad perturbation")
        [(t3, _impl3)] = h.finish_done(e2, output_json={"fitness": 0.40})
        assert h.state["best_cand_id"] == "c0001"
        assert h.state["best_score"] == pytest.approx(0.50)
        assert h.state["candidates"]["c0002"]["outcome"] == "rejected"

        # 3. c0003 STILL anchors on c0001; exact tie 0.50 -> strictly rejected!
        assert h.state["candidates"]["c0003"]["parent"] == "c0001"
        [(e3, _)] = h.finish_done(t3, summary="neutral refactor")
        [(t4, _impl4)] = h.finish_done(e3, output_json={"fitness": 0.50})
        assert h.state["best_cand_id"] == "c0001"
        assert h.state["best_score"] == pytest.approx(0.50)
        assert h.state["improvements"] == 1
        assert h.state["candidates"]["c0003"]["outcome"] == "rejected"

        # 4. c0004 anchors on c0001; score 0.85 -> strictly accepted as new best!
        assert h.state["candidates"]["c0004"]["parent"] == "c0001"
        [(e4, _)] = h.finish_done(t4, summary="binary midpoint jump")
        [(t5, impl5)] = h.finish_done(e4, output_json={"fitness": 0.85})
        assert h.state["best_cand_id"] == "c0004"
        assert h.state["best_score"] == pytest.approx(0.85)
        assert h.state["improvements"] == 2
        assert h.state["candidates"]["c0004"]["outcome"] == "accepted"

        # 5. c0005 now anchors on NEW best c0004; score 0.80 -> rejected -> budget_spent Finish!
        assert impl5.meta["cand"] == "c0005"
        assert h.state["candidates"]["c0005"]["parent"] == "c0004"
        assert "c0004" in impl5.brief
        [(e5, _)] = h.finish_done(t5, summary="overshot")
        [fin] = h.finish_done(e5, output_json={"fitness": 0.80})
        assert isinstance(fin, Finish)
        assert fin.reason == "budget_spent"
        assert "c0004" in fin.summary
        assert h.state["best_cand_id"] == "c0004"
        assert h.state["completed"] == 5

    def test_strict_monotonic_acceptance_min_direction_custom_score_key_and_zero_score(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv("GROVE_HOME", str(tmp_path / "gh"))
        h = _Harness(
            tmp_path,
            raw_inputs={
                "max_total_tasks": 5,
                "max_concurrent_tasks": 1,
                "direction": "min",
                "score_key": "tour_gap",
            },
        )

        [(t1, _)] = h.send(Started())
        [(e1, _)] = h.finish_done(t1)
        [(t2, _)] = h.finish_done(e1, output_json={"tour_gap": 12.5})
        assert h.state["best_cand_id"] == "c0001"
        assert h.state["best_score"] == pytest.approx(12.5)

        # Regression in min mode (15.0 > 12.5) -> rejected
        [(e2, _)] = h.finish_done(t2)
        [(t3, _)] = h.finish_done(e2, output_json={"tour_gap": 15.0})
        assert h.state["best_cand_id"] == "c0001"
        assert h.state["candidates"]["c0002"]["outcome"] == "rejected"

        # Exact tie in min mode (12.5 == 12.5) -> strictly rejected
        [(e3, _)] = h.finish_done(t3)
        [(t4, _)] = h.finish_done(e3, output_json={"tour_gap": 12.5})
        assert h.state["best_cand_id"] == "c0001"
        assert h.state["candidates"]["c0003"]["outcome"] == "rejected"

        # Zero score (0.0 < 12.5) -> accepted (never treated as falsy None!)
        [(e4, _)] = h.finish_done(t4)
        [(t5, _)] = h.finish_done(e4, output_json={"tour_gap": 0.0})
        assert h.state["best_cand_id"] == "c0004"
        assert h.state["best_score"] == 0.0
        assert h.state["improvements"] == 2

        # Negative score (-3.25 < 0.0) -> accepted -> Finish
        [(e5, _)] = h.finish_done(t5)
        [fin] = h.finish_done(e5, output_json={"tour_gap": -3.25})
        assert isinstance(fin, Finish)
        assert h.state["best_cand_id"] == "c0005"
        assert h.state["best_score"] == pytest.approx(-3.25)
        assert h.state["improvements"] == 3


# ---------------------------------------------------------------------------
# 3. Parallel Greedy Diversification & Anti-Duplication Memory
# ---------------------------------------------------------------------------


class TestParallelDiversification:
    def test_parallel_siblings_get_distinct_focus_angles_and_rejected_anchor_summaries(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv("GROVE_HOME", str(tmp_path / "gh"))
        h = _Harness(
            tmp_path,
            raw_inputs={
                "max_total_tasks": 6,
                "max_concurrent_tasks": 3,
                "max_debug_attempts": 0,
            },
            seed=99,
        )

        # Started opens round 1: 3 mutations of the same anchor with 3 distinct focus angles
        started_tasks = h.send(Started())
        assert len(started_tasks) == 3
        initial_foci = [
            h.state["candidates"][task.meta["cand"]]["focus"]
            for _, task in started_tasks
        ]
        assert len(set(initial_foci)) == 3
        initial_briefs = [task.brief for _, task in started_tasks]
        assert len(set(initial_briefs)) == 3
        assert all(h.state["candidates"][task.meta["cand"]]["round"] == 1 for _, task in started_tasks)
        # The last-minted member is told about its two in-flight siblings, by candidate id
        assert "c0001" in started_tasks[-1][1].brief
        assert "c0002" in started_tasks[-1][1].brief

        t1_id, t2_id, t3_id = (tid for tid, _ in started_tasks)

        # c0001 scores 0.60 first: the round is still open, so it only waits and nothing is minted
        [(e1_id, _)] = h.finish_done(t1_id, summary="established greedy anchor")
        assert h.finish_done(e1_id, output_json={"fitness": 0.60}) == []
        assert h.state["best_cand_id"] is None
        assert h.state["minted"] == 3
        assert h.state["candidates"]["c0001"]["status"] == "scored"

        # c0002 scores 0.42 and c0003 fails for good: the round closes on the last of the three
        [(e2_id, _)] = h.finish_done(t2_id, summary="tried unrolled cubic LUT")
        assert h.finish_done(e2_id, output_json={"fitness": 0.42}) == []
        [(e3_id, _)] = h.finish_done(t3_id, summary="recursive divide overflow")
        round2 = h.finish_failed(
            e3_id,
            message="RecursionError: maximum recursion depth exceeded",
            output_json={"fitness": None, "error": "RecursionError"},
        )

        # The best of the three, c0001, becomes the anchor exactly once
        assert h.state["best_cand_id"] == "c0001"
        assert h.state["best_score"] == pytest.approx(0.60)
        assert h.state["improvements"] == 1
        assert h.state["completed"] == 3
        assert h.state["candidates"]["c0001"]["outcome"] == "accepted"
        assert h.state["candidates"]["c0002"]["outcome"] == "rejected"
        assert h.state["candidates"]["c0003"]["outcome"] == "failed"

        # Round 2 opens at once: 3 mutations, all anchored on c0001, with 3 distinct foci
        assert h.state["round_no"] == 2
        assert len(round2) == 3
        foci2 = [h.state["candidates"][task.meta["cand"]]["focus"] for _, task in round2]
        assert len(set(foci2)) == 3
        assert all(h.state["candidates"][task.meta["cand"]]["parent"] == "c0001" for _, task in round2)
        assert all(h.state["candidates"][task.meta["cand"]]["round"] == 2 for _, task in round2)

        # Every member of round 2 is told what was already rejected or lost on this anchor
        for _, task in round2:
            assert "c0002" in task.brief
            assert "unrolled cubic LUT" in task.brief
            assert "c0003" in task.brief
            assert "RecursionError" in task.brief

    def test_every_order_of_a_round_says_how_many_mutations_the_round_proposes(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv("GROVE_HOME", str(tmp_path / "gh"))
        h = _Harness(
            tmp_path,
            raw_inputs={"max_total_tasks": 6, "max_concurrent_tasks": 3, "max_debug_attempts": 0},
        )

        # Round 1 is written while its members are minted one by one, yet every order already knows the
        # whole round's size: the three orders of round 1 must all say "1, 3 mutations"
        opened = h.send(Started())
        assert len(opened) == 3
        impls = [task for _, task in opened]
        for task in impls:
            assert "- **This Round**: 1, 3 mutations of the same anchor proposed at once;" in task.brief

        # Score round 1 (c0002 wins) and read round 2's three orders
        evals = [h.finish_done(tid, summary=f"impl {tid}")[0][0] for tid, _ in opened]
        assert h.finish_done(evals[0], output_json={"fitness": 0.60}) == []
        assert h.finish_done(evals[1], output_json={"fitness": 0.70}) == []
        round2 = h.finish_done(evals[2], output_json={"fitness": 0.65})
        assert h.state["best_cand_id"] == "c0002"
        assert len(round2) == 3
        for _, task in round2:
            assert "- **This Round**: 2, 3 mutations of the same anchor proposed at once;" in task.brief

    def test_round_waits_for_every_member_then_takes_the_best_as_the_next_root(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv("GROVE_HOME", str(tmp_path / "gh"))
        h = _Harness(
            tmp_path,
            raw_inputs={"max_total_tasks": 6, "max_concurrent_tasks": 3, "max_debug_attempts": 0},
        )
        opened = h.send(Started())
        assert len(opened) == 3
        t1, t2, t3 = (tid for tid, _ in opened)
        [(e1, _)] = h.finish_done(t1, summary="first")
        [(e2, _)] = h.finish_done(t2, summary="second")
        [(e3, _)] = h.finish_done(t3, summary="third")

        # Two members are scored, and still nothing is decided or minted: the round waits for the third
        assert h.finish_done(e3, output_json={"fitness": 0.70}) == []
        assert h.finish_done(e1, output_json={"fitness": 0.60}) == []
        assert h.state["best_cand_id"] is None
        assert h.state["minted"] == 3
        assert [h.state["candidates"][cid]["status"] for cid in ("c0001", "c0002", "c0003")] == [
            "scored",
            "running",
            "scored",
        ]

        # The last one is the best of the three: the round closes on it and the best becomes the root
        round2 = h.finish_done(e2, output_json={"fitness": 0.90})
        assert h.state["best_cand_id"] == "c0002"
        assert h.state["best_score"] == pytest.approx(0.90)
        assert h.state["improvements"] == 1
        outcomes = [h.state["candidates"][cid]["outcome"] for cid in ("c0001", "c0002", "c0003")]
        assert outcomes == ["rejected", "accepted", "rejected"]
        assert h.state["round_no"] == 2
        assert len(round2) == 3
        assert {h.state["candidates"][task.meta["cand"]]["parent"] for _, task in round2} == {"c0002"}
        assert {k: h.state["rounds"][0][k] for k in ("no", "anchor", "members", "winner")} == {
            "no": 1,
            "anchor": None,
            "members": ["c0001", "c0002", "c0003"],
            "winner": "c0002",
        }

        # The lineage column is the round (column 0 is the start the first round set out from), the parent is
        # the anchor, and every node carries a name and a summary
        lin = next(p for p in h.latest_panels if p["id"] == "greedy-lineage")["data"]
        nodes = {n["id"]: n for n in lin["nodes"]}
        assert lin["best"] == "c0002"
        assert nodes["start"]["gen"] == 0 and nodes["start"]["clickable"] is False and nodes["start"]["parent"] is None
        assert nodes["c0001"]["gen"] == 1 and nodes["c0003"]["gen"] == 1
        assert nodes["c0004"]["gen"] == 2 and nodes["c0005"]["gen"] == 2 and nodes["c0006"]["gen"] == 2
        assert nodes["c0001"]["parent"] == "start" and nodes["c0003"]["parent"] == "start"
        assert all(nodes[cid]["parent"] == "c0002" for cid in ("c0004", "c0005", "c0006"))
        assert nodes["c0002"]["name"] and nodes["c0002"]["summary"] == "second"
        assert nodes["c0002"]["badges"][0] == "第1轮"
        assert "选中" in nodes["c0002"]["badges"]
        assert "落选" in nodes["c0001"]["badges"]
        assert nodes["c0004"]["state"] == "running" and nodes["c0004"]["summary"] == "实现中"
        assert all(n["name"] for n in nodes.values())

    def test_round_without_improvement_keeps_the_anchor_and_tells_the_next_round(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv("GROVE_HOME", str(tmp_path / "gh"))
        h = _Harness(
            tmp_path,
            raw_inputs={"max_total_tasks": 4, "max_concurrent_tasks": 2, "max_debug_attempts": 0},
        )
        [(t1, _), (t2, _)] = h.send(Started())
        [(e1, _)] = h.finish_done(t1, summary="baseline a")
        [(e2, _)] = h.finish_done(t2, summary="baseline b")
        assert h.finish_done(e1, output_json={"fitness": 0.50}) == []
        # c0002 ties c0001: only one of them can be accepted
        [(t3, impl3), (t4, _)] = h.finish_done(e2, output_json={"fitness": 0.50})
        assert h.state["best_cand_id"] == "c0001"
        assert h.state["candidates"]["c0002"]["outcome"] == "rejected"
        assert h.state["candidates"][impl3.meta["cand"]]["parent"] == "c0001"
        # c0002 started from the same code c0001 did and lost to it, so round 2 is told about it too
        assert "c0002" in impl3.brief and "baseline b" in impl3.brief

        # Round 2 does not beat the anchor: the anchor stays and the run ends on the spent budget
        [(e3, _)] = h.finish_done(t3, summary="worse")
        [(e4, _)] = h.finish_done(t4, summary="also worse")
        assert h.finish_done(e3, output_json={"fitness": 0.30}) == []
        [fin] = h.finish_done(e4, output_json={"fitness": 0.40})
        assert isinstance(fin, Finish)
        assert fin.reason == "budget_spent"
        assert h.state["best_cand_id"] == "c0001"
        assert h.state["improvements"] == 1
        assert h.state["completed"] == 4
        assert len(h.state["rounds"]) == 2
        assert h.state["rounds"][1]["anchor"] == "c0001"
        assert "2 rounds" in fin.summary

    def test_last_round_is_cut_to_the_remaining_budget(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv("GROVE_HOME", str(tmp_path / "gh"))
        h = _Harness(
            tmp_path,
            raw_inputs={"max_total_tasks": 5, "max_concurrent_tasks": 3, "max_debug_attempts": 0},
        )
        first = h.send(Started())
        assert len(first) == 3
        evals = [h.finish_done(tid, summary="round one")[0][0] for tid, _ in first]
        assert len(evals) == 3
        assert h.finish_done(evals[0], output_json={"fitness": 0.50}) == []
        assert h.finish_done(evals[1], output_json={"fitness": 0.60}) == []
        second = h.finish_done(evals[2], output_json={"fitness": 0.70})
        assert len(second) == 2
        assert h.state["minted"] == 5
        assert all(h.state["candidates"][task.meta["cand"]]["round"] == 2 for _, task in second)

    def test_user_note_takes_a_free_slot_without_waiting_for_the_round(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv("GROVE_HOME", str(tmp_path / "gh"))
        h = _Harness(
            tmp_path,
            raw_inputs={"max_total_tasks": 4, "max_concurrent_tasks": 2, "max_debug_attempts": 0},
        )
        [(t1, _), (t2, _)] = h.send(Started())
        # Both slots are busy, so the note waits
        assert h.send(Note("Try a ternary split around c0001")) == []
        [(e1, _)] = h.finish_done(t1, summary="a")
        # A scored member frees its slot while it waits for its round: the note takes it at once
        [(tu, user_task)] = h.finish_done(e1, output_json={"fitness": 0.50})
        assert user_task.tag == "user"
        assert "ternary split" in user_task.brief
        user_cid = str(user_task.meta["cand"])
        assert h.state["candidates"][user_cid]["parent"] == "c0001"
        assert h.state["minted"] == 2  # the planned budget is untouched by a note
        assert h.state["best_cand_id"] is None  # round 1 is still open on c0002

        # The user's candidate is judged on its own and moves the best without waiting for c0002
        [(eu, _)] = h.finish_done(tu, summary="user leap")
        assert h.finish_done(eu, output_json={"fitness": 0.80}) == []
        assert h.state["best_cand_id"] == user_cid

        # Round 1 then closes against the user's 0.80; round 2 grows from the user's candidate
        [(e2, _)] = h.finish_done(t2, summary="b")
        round2 = h.finish_done(e2, output_json={"fitness": 0.60})
        assert h.state["best_cand_id"] == user_cid
        assert h.state["candidates"]["c0001"]["outcome"] == "rejected"
        assert h.state["candidates"]["c0002"]["outcome"] == "rejected"
        assert len(round2) == 2
        assert all(h.state["candidates"][task.meta["cand"]]["parent"] == user_cid for _, task in round2)


# ---------------------------------------------------------------------------
# 4. Debug Retry Loop
# ---------------------------------------------------------------------------


class TestDebugRetryLoop:
    def test_targeted_debug_retries_up_to_max_debug_attempts_then_succeeds(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv("GROVE_HOME", str(tmp_path / "gh"))
        h = _Harness(
            tmp_path,
            raw_inputs={
                "max_total_tasks": 1,
                "max_concurrent_tasks": 1,
                "max_debug_attempts": 2,
            },
        )

        [(t1, impl1)] = h.send(Started())
        assert impl1.name == "implement"
        [(e1, _)] = h.finish_done(t1, summary="draft v1")

        # Eval 1 fails -> dispatches debug #1
        [(d1, dbg1)] = h.finish_failed(
            e1,
            message="ZeroDivisionError: float division by zero",
            output_json={"fitness": None, "error": "ZeroDivisionError: float division by zero"},
        )
        assert dbg1.kind is TaskKind.AGENT
        assert dbg1.name == "debug"
        assert dbg1.role == "mutator"
        assert dbg1.meta["cand"] == "c0001"
        assert "ZeroDivisionError" in dbg1.brief
        assert f"{t1}/solution.py" in dbg1.brief

        # Debug #1 -> Eval 2 fails -> dispatches debug #2
        [(e2, _)] = h.finish_done(d1, summary="guarded denominator")
        [(d2, dbg2)] = h.finish_failed(
            e2,
            message="ValueError: out of bounds [1, 100000]",
            output_json={"fitness": None, "error": "ValueError: out of bounds [1, 100000]"},
        )
        assert dbg2.name == "debug"
        assert dbg2.role == "mutator"
        assert "ValueError: out of bounds" in dbg2.brief
        assert f"{d1}/solution.py" in dbg2.brief

        # Debug #2 -> Eval 3 succeeds!
        [(e3, _)] = h.finish_done(d2, summary="clamped output range")
        [fin] = h.finish_done(e3, output_json={"fitness": 0.94})
        assert isinstance(fin, Finish)
        assert h.state["best_cand_id"] == "c0001"
        assert h.state["best_score"] == pytest.approx(0.94)
        assert h.state["candidates"]["c0001"]["outcome"] == "accepted"

    def test_exhausting_max_debug_attempts_marks_candidate_failed_and_refills(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv("GROVE_HOME", str(tmp_path / "gh"))
        h = _Harness(
            tmp_path,
            raw_inputs={
                "max_total_tasks": 2,
                "max_concurrent_tasks": 1,
                "max_debug_attempts": 1,
            },
        )

        # c0001: implement fails at code delivery, 1 debug retry also fails at evaluation -> failed!
        [(t1, _)] = h.send(Started())
        [(d1, dbg1)] = h.finish_failed(
            t1,
            reason=FailReason.AGENT_FAILED,
            message="mutator syntax confusion",
        )
        assert dbg1.name == "debug"
        assert "mutator syntax confusion" in dbg1.brief

        [(e1, _)] = h.finish_done(d1, summary="attempted recovery")
        [(_t2, impl2)] = h.finish_failed(
            e1,
            message="SyntaxError: invalid syntax",
            output_json={"fitness": None, "error": "SyntaxError: invalid syntax"},
        )
        assert h.state["candidates"]["c0001"]["outcome"] == "failed"
        assert h.state["completed"] == 1
        assert impl2.name == "implement"
        assert impl2.meta["cand"] == "c0002"


# ---------------------------------------------------------------------------
# 5. Runtime User Note Insertion & Throttled Headlines
# ---------------------------------------------------------------------------


class TestNotesAndHeadlines:
    def test_user_note_priority_insertion_and_explicit_candidate_mention(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv("GROVE_HOME", str(tmp_path / "gh"))
        h = _Harness(
            tmp_path,
            raw_inputs={
                "max_total_tasks": 3,
                "max_concurrent_tasks": 1,
            },
        )

        [(t1, _)] = h.send(Started())
        [(e1, _)] = h.finish_done(t1)
        [(t2, _)] = h.finish_done(e1, output_json={"fitness": 0.50})
        # c0001 is best (0.50); c0002 is currently running (1/1 slot full, minted == 2)
        assert h.state["minted"] == 2

        # Inject two user Notes while concurrency slot is full -> queued in FIFO
        assert h.send(Note("Use golden-section search around current best")) == []
        assert h.send(Note("Based on c0001 try ternary split")) == []
        assert len(h.state["inserts"]) == 2

        # c0002 finishes with new best 0.70 -> Note 1 must dequeue BEFORE planned c0003!
        [(e2, _)] = h.finish_done(t2)
        [(tu1, user_task1)] = h.finish_done(e2, output_json={"fitness": 0.70})
        assert h.state["best_cand_id"] == "c0002"
        assert h.state["minted"] == 2  # Planned budget untouched by user Note!
        assert user_task1.tag == "user"
        assert "golden-section search" in user_task1.brief
        u1_cid = user_task1.meta["cand"]
        assert h.state["candidates"][u1_cid]["parent"] == "c0002"

        # Finish user Note 1 -> Note 2 dequeues next and honors explicit mention of c0001!
        [(eu1, _)] = h.finish_done(tu1)
        [(tu2, user_task2)] = h.finish_done(eu1, output_json={"fitness": 0.65})
        assert user_task2.tag == "user"
        assert "ternary split" in user_task2.brief
        u2_cid = user_task2.meta["cand"]
        assert h.state["candidates"][u2_cid]["parent"] == "c0001"

        # Finish user Note 2 -> planned candidate #3 finally runs, then Finish!
        [(eu2, _)] = h.finish_done(tu2)
        [(t3, planned3)] = h.finish_done(eu2, output_json={"fitness": 0.80})
        assert planned3.tag == "planned"
        assert h.state["minted"] == 3
        [(e3, _)] = h.finish_done(t3)
        [fin] = h.finish_done(e3, output_json={"fitness": 0.90})
        assert isinstance(fin, Finish)

    def test_headline_notifications_are_throttled_to_improvements_and_every_5_completed(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv("GROVE_HOME", str(tmp_path / "gh"))
        h = _Harness(
            tmp_path,
            raw_inputs={
                "max_total_tasks": 11,
                "max_concurrent_tasks": 1,
                "max_debug_attempts": 0,
            },
        )
        # Scores for 11 candidates: only #1 (0.50) and #7 (0.80) improve best!
        scores = [0.50, 0.40, 0.30, 0.20, 0.10, 0.45, 0.80, 0.70, 0.60, 0.75, 0.65]
        notify_completed_indices: list[int] = []

        [(cur_t, _)] = h.send(Started())
        for idx, sc in enumerate(scores, start=1):
            before = len([x for x in h.headlines if x[1]])
            [(ev_t, _)] = h.finish_done(cur_t)
            nxt = h.finish_done(ev_t, output_json={"fitness": sc})
            after = len([x for x in h.headlines if x[1]])
            if after > before:
                notify_completed_indices.append(idx)
            if idx < len(scores):
                [(cur_t, _)] = nxt
            else:
                assert isinstance(nxt[0], Finish)

        # Improvements at #1 and #7, plus multiples of 5 at #5 and #10!
        assert notify_completed_indices == [1, 5, 7, 10]


# ---------------------------------------------------------------------------
# 6. Bare-Evaluator Circuit Breaker (bare >= 5)
# ---------------------------------------------------------------------------


class TestBareEvaluatorCircuitBreaker:
    def test_bare_counter_resets_when_score_key_present_and_triggers_attention_at_5(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv("GROVE_HOME", str(tmp_path / "gh"))
        h = _Harness(
            tmp_path,
            raw_inputs={
                "max_total_tasks": 4,
                "max_concurrent_tasks": 1,
                "max_debug_attempts": 2,
            },
        )

        # c0001: 2 bare failures ({}) -> bare == 2,
        # then 1 normal failure WITH score_key ({fitness: None}) -> bare resets to 0!
        [(t1, _)] = h.send(Started())
        [(e1, _)] = h.finish_done(t1)
        [(d1, _)] = h.finish_failed(e1, output_json={})
        assert h.state["bare"] == 1
        [(e2, _)] = h.finish_done(d1)
        [(d2, _)] = h.finish_failed(e2, output_json={"wrong_key": 123})
        assert h.state["bare"] == 2
        [(e3, _)] = h.finish_done(d2)
        [(t2, _)] = h.finish_failed(e3, output_json={"fitness": None, "error": "candidate crash"})
        assert h.state["bare"] == 0  # Reset because score_key WAS present!

        # Now 5 consecutive bare evaluations missing "fitness" across c0002 (3 evals) + c0003 (2 evals)
        cur_code = t2
        for step in range(1, 5):
            [(ev_id, _)] = h.finish_done(cur_code)
            [(cur_code, _)] = h.finish_failed(ev_id, output_json={})
            assert h.state["bare"] == step

        # 5th consecutive bare evaluation -> triggers Attention + sets reevaluate!
        [(ev5_id, ev5_task)] = h.finish_done(cur_code)
        paused_cand_id = ev5_task.meta["cand"]
        [att] = h.finish_failed(ev5_id, output_json={})
        assert isinstance(att, Attention)
        assert "fitness" in att.message
        assert h.state["bare"] == 0
        assert h.state["reevaluate"] == paused_cand_id
        # Candidate must still be alive awaiting re-evaluation, NOT marked failed!
        assert h.state["candidates"][paused_cand_id]["status"] == "running"

        # Resumed immediately re-evaluates the paused candidate without losing its code!
        resumed_actions = h.send(Resumed(after=15.0))
        assert len(resumed_actions) == 1
        re_eval_tid, re_eval_task = resumed_actions[0]
        assert re_eval_task.kind is TaskKind.SCRIPT
        assert re_eval_task.name == "evaluate"
        assert re_eval_task.meta["cand"] == paused_cand_id

        # Now fixed evaluator returns valid fitness -> accepted as new best!
        [(_t4, impl4)] = h.finish_done(re_eval_tid, output_json={"fitness": 0.88})
        assert h.state["best_cand_id"] == paused_cand_id
        assert h.state["best_score"] == pytest.approx(0.88)
        assert impl4.meta["cand"] == "c0004"

    def test_concurrent_bare_evaluator_drains_reevaluate_on_queued_sibling_event(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv("GROVE_HOME", str(tmp_path / "gh"))
        h = _Harness(
            tmp_path,
            raw_inputs={
                "max_total_tasks": 2,
                "max_concurrent_tasks": 2,
                "max_debug_attempts": 2,
            },
        )
        [(t1, _), (t2, _)] = h.send(Started())
        [(e1, _)] = h.finish_done(t1)
        [(e2, _)] = h.finish_done(t2)

        # Drive 4 bare evaluations on c0001/c0002
        [(d1, _)] = h.finish_failed(e1, output_json={})
        [(d2, _)] = h.finish_failed(e2, output_json={})
        [(e1b, _)] = h.finish_done(d1)
        [(e2b, _)] = h.finish_done(d2)
        [(d1b, _)] = h.finish_failed(e1b, output_json={})
        [(d2b, _)] = h.finish_failed(e2b, output_json={})
        assert h.state["bare"] == 4

        # Both c0001 and c0002 launch their 3rd eval concurrently; c0001 triggers Attention at bare==5
        [(e1c, ev1_task)] = h.finish_done(d1b)
        [(e2c, _)] = h.finish_done(d2b)
        paused_cid = ev1_task.meta["cand"]
        [att] = h.finish_failed(e1c, output_json={})
        assert isinstance(att, Attention)
        assert h.state["reevaluate"] == paused_cid

        # Simulate RuntimeEngine._resume_existing_run when undelivered sibling event (e2c) is replayed directly
        resumed_batch = h.finish_done(e2c, output_json={"fitness": 0.62})
        # paused_cid MUST be re-evaluated immediately without leaking its running slot!
        assert h.state["reevaluate"] is None
        assert any(
            isinstance(it, tuple) and it[1].name == "evaluate" and it[1].meta["cand"] == paused_cid
            for it in resumed_batch
        )
        re_tid = next(it[0] for it in resumed_batch if isinstance(it, tuple) and it[1].meta["cand"] == paused_cid)
        [fin] = h.finish_done(re_tid, output_json={"fitness": 0.91})
        assert isinstance(fin, Finish)
        assert h.state["best_score"] == pytest.approx(0.91)



# ---------------------------------------------------------------------------
# 7. Deterministic Idempotent Replay
# ---------------------------------------------------------------------------


class TestDeterministicReplay:
    def test_identical_event_streams_and_seeds_produce_identical_states_and_tasks(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv("GROVE_HOME", str(tmp_path / "gh"))

        def run_trace(sub_dir: Path) -> tuple[dict[str, Any], list[dict[str, Any]], list[dict[str, Any]]]:
            h = _Harness(
                sub_dir,
                raw_inputs={
                    "max_total_tasks": 5,
                    "max_concurrent_tasks": 2,
                    "max_debug_attempts": 1,
                },
                seed=20261211,
            )
            emitted: list[dict[str, Any]] = []

            def normalize_text(value: str) -> str:
                # The traces differ only in the run directory, which may be spelled with either separator.
                return value.replace("\\", "/").replace(sub_dir.as_posix(), "<ROOT>")

            def normalize(obj: Any) -> Any:
                if isinstance(obj, str):
                    return normalize_text(obj)
                if isinstance(obj, dict):
                    return {k: normalize(v) for k, v in obj.items()}
                if isinstance(obj, list):
                    return [normalize(v) for v in obj]
                return obj

            def normalize_task(t: Task) -> dict[str, Any]:
                return normalize(t.to_dict())

            def record(items: list[Any]) -> None:
                for it in items:
                    if isinstance(it, tuple):
                        _, t = it
                        emitted.append(normalize_task(t))
                    else:
                        emitted.append(it.to_dict())

            s_tasks = h.send(Started())
            record(s_tasks)
            t1, _ = s_tasks[0]
            t2, _ = s_tasks[1]

            r1 = h.finish_done(t1, summary="step A")
            record(r1)
            r2 = h.finish_done(r1[0][0], output_json={"fitness": 0.55})
            record(r2)

            record(h.send(Note("Explore boundary damping")))

            r3 = h.finish_done(t2, summary="step B")
            record(r3)
            r4 = h.finish_failed(r3[0][0], output_json={"fitness": None, "error": "boom"})
            record(r4)

            cleaned_state = normalize(json.loads(json.dumps(h.state)))
            return cleaned_state, emitted, normalize(copy.deepcopy(h.latest_panels))

        state_a, tasks_a, panels_a = run_trace(tmp_path / "run_a")
        state_b, tasks_b, panels_b = run_trace(tmp_path / "run_b")
        assert state_a == state_b
        assert tasks_a == tasks_b
        assert panels_a == panels_b


# ---------------------------------------------------------------------------
# 8. Four Web Panels Contract Validation & Native SVG/HTML Rendering
# ---------------------------------------------------------------------------


class TestPanelsAndSvgRendering:
    def test_all_four_panels_pass_validator_with_zero_issues_and_render_clean_svg(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv("GROVE_HOME", str(tmp_path / "gh"))
        h = _Harness(
            tmp_path,
            raw_inputs={
                "max_total_tasks": 6,
                "max_concurrent_tasks": 2,
                "max_debug_attempts": 0,
            },
        )

        # Stage 1: Right after Started (0 scores yet, 2 running candidates)
        s_tasks = h.send(Started())
        assert h.panel_issues == []
        assert [p["id"] for p in h.latest_panels] == [
            "greedy-stats",
            "greedy-progress",
            "greedy-lineage",
            "greedy-table",
        ]
        for p in h.latest_panels:
            html_card = render_panel(p)
            assert html_card

        # Stage 2: round 1 (one accepted, one failed), round 2 with a user note that takes the slot a scored
        # member frees, and round 3 with one member scored and waiting and one still being implemented
        t1, _ = s_tasks[0]
        t2, _ = s_tasks[1]
        [(e1, _)] = h.finish_done(t1, summary="root score")
        [(e2, _)] = h.finish_done(t2, summary="parallel root")
        assert h.finish_failed(  # c0002 fails for good; round 1 is still open on c0001
            e2, output_json={"fitness": None, "error": "ValueError"}
        ) == []
        assert h.state["best_cand_id"] is None

        [(t3, _), (t4, _)] = h.finish_done(e1, output_json={"fitness": 0.45})  # c0001 wins round 1, round 2 opens
        assert h.state["best_cand_id"] == "c0001"
        assert h.send(Note("User guided leap")) == []  # both slots are busy

        [(e3, _)] = h.finish_done(t3, summary="rejected child")
        [(tu, user_task)] = h.finish_done(e3, output_json={"fitness": 0.30})  # scored member frees its slot
        assert user_task.tag == "user"
        assert h.state["minted"] == 4  # a note never spends planned budget
        [(eu, _)] = h.finish_done(tu, summary="user breakthrough")
        assert h.finish_done(eu, output_json={"fitness": 0.92}) == []  # user c0005 accepted (0.92); round 2 still open

        [(e4, _)] = h.finish_done(t4, summary="other child")
        [(t6, _), (t7, _)] = h.finish_done(e4, output_json={"fitness": 0.35})  # round 2 is lost: round 3 opens
        [(e6, _)] = h.finish_done(t6, summary="third round a")
        assert h.finish_done(e6, output_json={"fitness": 0.20}) == []  # c0006 scored, waits for c0007
        assert t7

        assert h.panel_issues == []
        by_id = {p["id"]: p for p in h.latest_panels}
        assert set(by_id.keys()) == {"greedy-stats", "greedy-progress", "greedy-lineage", "greedy-table"}

        # Verify greedy-stats & pinned items
        pinned = extract_pinned_stats(h.latest_panels)
        pinned_ids = {item["id"] for item in pinned}
        assert {"best_score", "candidate_progress"} <= pinned_ids
        stat_ids = [item["id"] for item in by_id["greedy-stats"]["data"]["items"]]
        assert len(stat_ids) >= 4

        # Verify greedy-progress monotonic step curve + valid attempts + null failed markers
        prog_data = by_id["greedy-progress"]["data"]
        best_pts = prog_data["series"][0]["points"]
        assert len(best_pts) >= 2
        ys = [pt[1] for pt in best_pts]
        assert ys == sorted(ys)  # Monotonic non-decreasing for direction="max"
        attempts = prog_data["attempts"]
        assert any(a[1] is None for a in attempts), "Expected null failed marker in greedy-progress"
        assert any(a[1] == pytest.approx(0.30) for a in attempts), "Expected rejected attempt point"
        prog_svg, prog_legend = render_panel_svg(by_id["greedy-progress"])
        assert "<svg" in prog_svg and "×" in prog_svg
        assert prog_legend

        # Verify greedy-lineage spine, side-leaves, best quality == 1.0, user badge, and ref
        lin_data = by_id["greedy-lineage"]["data"]
        best_cid = lin_data["best"]
        assert best_cid == h.state["best_cand_id"]
        nodes_by_id = {n["id"]: n for n in lin_data["nodes"]}
        # The tree has one root, the start the first round set out from: it was never dispatched or scored,
        # so there is nothing to inspect on it and it is not drawn as a candidate
        roots = [n for n in lin_data["nodes"] if n["parent"] is None]
        assert len(roots) == 1 and roots[0]["id"] == "start"
        assert roots[0]["clickable"] is False and "ref" not in roots[0] and roots[0]["insp"] == []
        assert (roots[0]["gen"], roots[0]["order"], roots[0]["quality"], roots[0]["state"]) == (0, 0, None, "done")
        # No initial program and no worktree: the start is named after the artifact
        assert roots[0]["label"] == "solution.py"
        assert nodes_by_id["c0001"]["parent"] == "start" and nodes_by_id["c0002"]["parent"] == "start"
        assert nodes_by_id[best_cid]["quality"] == 1.0
        assert nodes_by_id["c0002"]["state"] == "failed"
        assert nodes_by_id["c0002"]["quality"] is None
        assert nodes_by_id["c0001"]["state"] == "done"
        assert nodes_by_id["c0005"]["parent"] == "c0001"
        assert nodes_by_id["c0006"]["state"] == "running"  # scored, waiting for the rest of its round
        assert nodes_by_id["c0006"]["summary"] == "third round a"
        assert "等本轮评完" in nodes_by_id["c0006"]["badges"]
        assert nodes_by_id["c0007"]["summary"] == "实现中"
        # One column per round, column 0 being the start; the note sits next to the candidate it grew from
        assert [nodes_by_id[cid]["gen"] for cid in nodes_by_id] == [0, 1, 1, 2, 2, 2, 3, 3]
        # Every node is named after what it set out to do and summarises what came of it
        assert all(isinstance(n["name"], str) and n["name"] for n in nodes_by_id.values())
        assert all(isinstance(n["summary"], str) and n["summary"] for n in nodes_by_id.values())
        assert nodes_by_id["c0001"]["summary"] == "root score"
        assert nodes_by_id["c0005"]["name"] == "人工指定：User guided leap"
        assert nodes_by_id["c0002"]["summary"] == "ValueError"
        assert any("user" in (n.get("badges") or []) for n in lin_data["nodes"])
        for cid, node in nodes_by_id.items():
            assert node["state"] in ("pending", "running", "done", "failed")
            if cid == "start":
                continue  # already asserted above: no ref, nothing to inspect
            assert node["ref"] == {"meta": {"cand": cid}}
        lin_svg, lin_legend = render_panel_svg(by_id["greedy-lineage"])
        assert "<svg" in lin_svg and "★" in lin_svg and "data-ref=" in lin_svg
        assert lin_legend

        # Verify greedy-table columns, delta vs anchor, and scalar cells
        tbl_data = by_id["greedy-table"]["data"]
        assert len(tbl_data["rows"]) == len(nodes_by_id) - 1  # the start has no row of its own
        assert tbl_data["columns"] == [
            "轮次",
            "候选",
            "目的",
            "锚点父代",
            "fitness",
            "相对锚点 Δ",
            "尝试",
            "结果",
            "摘要",
        ]
        # User candidate anchored on c0001 (0.45) scored 0.92 -> positive delta "+0.47"
        user_row = next(r for r in tbl_data["rows"] if r[1] == best_cid)
        assert user_row[0] == "人工"
        assert user_row[2] == "人工指定：User guided leap"
        assert user_row[3] == "c0001"
        assert user_row[4] == pytest.approx(0.92)
        assert isinstance(user_row[5], str) and user_row[5].startswith("+")
        assert user_row[7] == "选中"
        assert user_row[8] == "user breakthrough"
        # A member still waiting for its round reports its stage, not an outcome
        waiting_row = next(r for r in tbl_data["rows"] if r[1] == "c0006")
        assert waiting_row[0] == 3 and waiting_row[3] == "c0005"
        assert "等本轮其他候选" in waiting_row[7]
        # A candidate without a parent grew straight from the start: the parent column names it the same
        # way the lineage tree does (not "HEAD", which is only the worktree case)
        first_round_rows = [r for r in tbl_data["rows"] if r[1] in ("c0001", "c0002")]
        assert first_round_rows and all(r[3] == "solution.py" for r in first_round_rows)

        # Verify on_finish refreshes panels with 0 issues
        ctx = h._make_ctx()
        h.loaded.instance.on_finish(ctx, "stopped")
        assert h.panel_issues == []

    def test_min_direction_true_minus_failed_only_svg_and_deep_spine_downsampling(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv("GROVE_HOME", str(tmp_path / "gh"))
        h = _Harness(
            tmp_path,
            raw_inputs={
                "max_total_tasks": 5,
                "max_concurrent_tasks": 1,
                "max_debug_attempts": 0,
                "direction": "min",
                "score_key": "loss",
            },
        )
        [(t1, _)] = h.send(Started())
        [(e1, _)] = h.finish_done(t1)
        # First candidate fails -> progress chart has failed attempts before any valid score
        [(t2, _)] = h.finish_failed(e1, output_json={"loss": None, "error": "diverged"})
        by_id_fail = {p["id"]: p for p in h.latest_panels}
        fail_svg, _ = render_panel_svg(by_id_fail["greedy-progress"])
        assert "<svg" in fail_svg and "×" in fail_svg

        # c0002 scores -1.0 (accepted), c0003 scores -1.00005 (accepted tiny delta), c0004 scores -0.5 (rejected)
        [(e2, _)] = h.finish_done(t2)
        [(t3, _)] = h.finish_done(e2, output_json={"loss": -1.0})
        [(e3, _)] = h.finish_done(t3)
        [(t4, _)] = h.finish_done(e3, output_json={"loss": -1.00005})
        [(e4, _)] = h.finish_done(t4)
        [(t5, _)] = h.finish_done(e4, output_json={"loss": -0.5})
        assert t5

        by_id = {p["id"]: p for p in h.latest_panels}
        stats_html = render_panel(by_id["greedy-stats"])
        assert "\u22121.00005" in stats_html
        assert "-1.00005" not in stats_html

        tbl_html = render_panel(by_id["greedy-table"])
        # In min mode, lowering loss (\u22120.00005) is an accepted improvement and MUST NOT be colored class="r down"
        assert 'class="r down"' not in tbl_html
        assert "\u22120.00005" in tbl_html

        # Now synthesize a deep 2150-node strictly improving greedy spine (> MAX_PANEL_POINTS == 2000)
        h.state["candidates"].clear()
        h.state["cand_order"].clear()
        for idx in range(1, 2151):
            cid = f"c{idx:04d}"
            parent = f"c{idx - 1:04d}" if idx > 1 else None
            sc = 100.0 - idx * 0.01
            h.state["candidates"][cid] = {
                "id": cid,
                "parent": parent,
                "anchor_score": (100.0 - (idx - 1) * 0.01) if idx > 1 else None,
                "gen": idx - 1,
                "order": 1,
                "tag": "planned",
                "focus": "local_refinement",
                "user_note": None,
                "attempt": 1,
                "debug_attempts": 0,
                "status": "done",
                "stage": "done",
                "outcome": "accepted",
                "score": sc,
                "metrics": {},
                "last_code_task": f"t-{idx}",
                "file": "solution.py",
                "last_summary": "improved",
                "last_error": "",
            }
            h.state["cand_order"].append(cid)
        h.state["best_cand_id"] = "c2150"
        h.state["best_score"] = 100.0 - 2150 * 0.01

        ctx = h._make_ctx()
        h.loaded.instance.on_finish(ctx, "completed")
        assert h.panel_issues == []
        lin_nodes = next(p for p in h.latest_panels if p["id"] == "greedy-lineage")["data"]["nodes"]
        assert len(lin_nodes) <= _greedy_flow()._NODE_SAMPLE_CAP
        # Sampled spine must stay connected as a single tree rooted at the start and ending at c2150!
        roots = [n for n in lin_nodes if n["parent"] is None]
        assert len(roots) == 1 and roots[0]["id"] == "start" and roots[0]["clickable"] is False
        by_id = {n["id"]: n for n in lin_nodes}
        assert by_id["c0001"]["parent"] == "start"  # its own parent was never a drawn candidate
        assert lin_nodes[-1]["id"] == "c2150"

    def test_the_start_is_named_after_the_code_the_first_round_sets_out_from(self) -> None:
        """The lineage root and the table's parent column name the start: the initial program's file, else
        the worktree HEAD, else the artifact."""
        start_label = _greedy_flow()._start_label

        assert start_label({"initial_program": "bench/initial_program.py", "artifact": "guess.py"}) == (
            "initial_program.py"
        )
        assert start_label({"initial_program": "", "use_worktree": True, "artifact": "guess.py"}) == "HEAD"
        assert start_label({"artifact": "guess.py"}) == "guess.py"
        # Nothing at all to start from (no initial program, no worktree, no artifact): still one root
        assert start_label({}) == "起点"


# ---------------------------------------------------------------------------
# 8b. WP10: the start point as the baseline, what each node measured, progress in the method's own units
# ---------------------------------------------------------------------------

# What the prepare task brings under the research contract
PREPARED: dict[str, Any] = {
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


def _greedy_panels(h: _Harness) -> dict[str, Any]:
    return {panel["id"]: panel["data"] for panel in h.latest_panels}


def _greedy_items(h: _Harness) -> dict[str, Any]:
    return {item["id"]: item for item in _greedy_panels(h)["greedy-stats"]["items"]}


def _greedy_nodes(h: _Harness) -> dict[str, Any]:
    return {node["id"]: node for node in _greedy_panels(h)["greedy-lineage"]["nodes"]}


def _readings(node: Mapping[str, Any]) -> list[tuple[str, float, str]]:
    return [(metric["id"], metric["value"], metric["direction"]) for metric in node.get("metrics", [])]


def _running(h: _Harness, name: str) -> str:
    """The one task named ``name`` that is running."""
    [tid] = [tid for tid, view in h.tasks_map.items() if view.status is TaskStatus.RUNNING and view.name == name]
    return tid


def _through(h: _Harness, output: Mapping[str, Any]) -> list[Any]:
    """Take the candidate being worked on through its evaluation."""
    h.finish_done(_running(h, "implement"))
    return h.finish_done(_running(h, "evaluate"), output_json=dict(output))


class TestStartPointFactsAndProgress:
    def test_the_start_point_is_reported_as_the_baseline(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setenv("GROVE_HOME", str(tmp_path / "gh"))
        # Under the research contract the prepare task brings what was measured of the starting code
        h = _Harness(tmp_path, raw_inputs={"evaluator": ["python3", "evaluator.py", "{output_dir}"]})
        [(prep, task)] = h.send(Started())
        assert task.name == "prepare" and h.baselines == []
        h.finish_done(prep, output_json=PREPARED)
        assert h.baselines == [("基线：起始代码", {"fitness": 0.6, "latency_ms": 2.0}, prep)]
        # In the light mode there is no start point, so nothing is ever reported as one
        light = _Harness(tmp_path / "light", raw_inputs={"max_total_tasks": 3, "max_concurrent_tasks": 1})
        [(t1, _)] = light.send(Started())
        [(e1, _)] = light.finish_done(t1)
        light.finish_done(e1, output_json={"fitness": 0.5})
        assert light.baselines == []

    def test_nodes_carry_what_they_measured(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setenv("GROVE_HOME", str(tmp_path / "gh"))
        h = _Harness(tmp_path, raw_inputs={"max_total_tasks": 3, "max_concurrent_tasks": 1})
        [(t1, _)] = h.send(Started())
        [(e1, _)] = h.finish_done(t1)
        # Before a score a candidate says nothing, and so does a start that was never measured
        assert "metrics" not in _greedy_nodes(h)["c0001"] and "metrics" not in _greedy_nodes(h)["start"]
        h.finish_done(e1, output_json={"fitness": 0.5, "metrics": {"latency_us": 1500}})
        nodes = _greedy_nodes(h)
        # The light mode gives a direction to the score alone
        assert _readings(nodes["c0001"]) == [("fitness", 0.5, "max")]
        assert "metrics" not in nodes["c0002"] and "metrics" not in nodes["start"]
        # Under the research contract every metric the spec gives a direction to is read, converted where due
        research = _Harness(
            tmp_path / "r",
            raw_inputs={
                "evaluator": ["python3", "evaluator.py", "{output_dir}"],
                "max_concurrent_tasks": 1,
            },
        )
        [(prep, _)] = research.send(Started())
        research.finish_done(prep, output_json=PREPARED)
        _through(research, {"metrics": {"primary": {"fitness": 0.7, "latency_us": 1500}, "auxiliary": {}}})
        nodes = _greedy_nodes(research)
        assert _readings(nodes["start"]) == [("fitness", 0.6, "max"), ("latency_ms", 2.0, "min")]
        [(measured)] = [node for node in nodes.values() if node.get("outcome") is not None]
        assert _readings(measured) == [("fitness", 0.7, "max"), ("latency_ms", 1.5, "min")]
        assert measured["metrics"][1]["label"] == "latency_ms（由 latency_us 换算）"

    def test_progress_is_counted_in_the_methods_own_units(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv("GROVE_HOME", str(tmp_path / "gh"))
        h = _Harness(tmp_path, raw_inputs={"max_total_tasks": 3, "max_concurrent_tasks": 1})
        h.send(Started())
        items = _greedy_items(h)
        progress = items["candidate_progress"]
        assert (progress["progress"], progress["value"], progress["total"], progress["unit"]) == (True, 0, 3, "个候选")
        assert "任务" not in json.dumps(items, ensure_ascii=False)
        # The best is declared the best; in the light mode it is the first valid score's
        assert items["best_score"]["best"] is True and items["best_score"]["value"] == "—"
        assert items["best_score"]["compare"] == "等待首个有效评分 · 方向 max"
        _through(h, {"fitness": 0.5})
        items = _greedy_items(h)
        assert (items["best_score"]["value"], items["best_score"]["compare"]) == (0.5, "根 c0001 · 方向 max")
        assert (items["candidate_progress"]["value"], items["candidate_progress"]["total"]) == (1, 3)
        # Under the research contract the baseline holds the best until a candidate passes it
        research = _Harness(
            tmp_path / "r",
            raw_inputs={"evaluator": ["python3", "evaluator.py", "{output_dir}"], "max_concurrent_tasks": 1},
        )
        [(prep, _)] = research.send(Started())
        research.finish_done(prep, output_json=PREPARED)
        items = _greedy_items(research)
        assert items["best_score"]["value"] == "—" and items["best_score"]["compare"] == "尚无候选超过基线"
        assert (items["candidate_progress"]["value"], items["candidate_progress"]["total"]) == (0, 4)
        _through(research, {"metrics": {"primary": {"fitness": 0.55}}})
        items = _greedy_items(research)
        assert items["best_score"]["value"] == "—" and items["best_score"]["compare"] == "尚无候选超过基线"
        _through(research, {"metrics": {"primary": {"fitness": 0.7}}})
        items = _greedy_items(research)
        assert (items["best_score"]["value"], items["best_score"]["compare"]) == (0.7, "根 c0002 · 方向 max")

# ---------------------------------------------------------------------------
# 9. Cross-Host Installation (install_host)
# ---------------------------------------------------------------------------


class TestHostInstallation:
    @pytest.mark.parametrize("host_name", ["claude", "cac", "codex", "opencode"])
    def test_install_host_compiles_greedy_mutator_cleanly(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, host_name: str
    ) -> None:
        monkeypatch.setenv("GROVE_HOME", str(tmp_path / "gh"))
        proj = tmp_path / f"proj_{host_name}"
        proj.mkdir()
        shutil.copy2(GREEDY_EXAMPLE_DIR / "grove.yml", proj / "grove.yml")

        receipt = install_host(proj, host=host_name, method_ref="greedy")
        assert receipt.host.value == host_name
        receipt_name = "install-codex.json" if host_name == "codex" else "install.json"
        assert (proj / ".grove" / receipt_name).is_file()

        if host_name in ("claude", "cac"):
            dot_dir = ".claude" if host_name == "claude" else ".cac"
            compiled_agent = proj / dot_dir / "agents" / "grove-greedy-mutator.md"
            assert compiled_agent.is_file()
            compiled_text = compiled_agent.read_text(encoding="utf-8")
            assert "mcp__grove__grove_done" in compiled_text
            assert "mcp__grove__grove_watch" in compiled_text
            orig_body = split_agent_frontmatter(
                (GREEDY_METHOD_DIR / "agents" / "mutator.md").read_text(encoding="utf-8"),
                fallback_name="mutator",
            ).verbatim_body
            compiled_body = split_agent_frontmatter(compiled_text, fallback_name="mutator").verbatim_body
            assert compiled_body == orig_body


# ---------------------------------------------------------------------------
# 10. Real RuntimeEngine End-to-End Runs (Single-File & Git Worktree Modes)
# ---------------------------------------------------------------------------


class TestRuntimeEngineEndToEnd:
    def test_runtime_engine_e2e_single_file_mode_with_number_guessing_evaluator(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv("GROVE_HOME", str(tmp_path / "gh"))
        proj = tmp_path / "single_file_proj"
        proj.mkdir()
        shutil.copy2(NUMBER_GUESSING_DIR / "evaluator.py", proj / "evaluator.py")
        shutil.copy2(NUMBER_GUESSING_DIR / "initial_program.py", proj / "initial_program.py")
        (proj / "grove.yml").write_text(
            "\n".join(
                [
                    "method: greedy",
                    "run:",
                    "  max_parallel: 2",
                    "  seed: 7",
                    "inputs:",
                    '  goal: "Guess secret integer in [1, 100000]"',
                    f'  evaluator: ["{PY_YAML}", "evaluator.py", "--artifact", "$ARTIFACT", "--out", "$OUTPUT_JSON"]',
                    '  artifact: "guess.py"',
                    '  initial_program: "initial_program.py"',
                    "  use_worktree: false",
                    "  max_total_tasks: 4",
                    "  max_concurrent_tasks: 2",
                    "  max_debug_attempts: 1",
                ]
            )
            + "\n",
            encoding="utf-8",
        )

        engine = RuntimeEngine(proj)
        started = engine.start_or_resume()
        run_id = started["run_id"]
        assert started["status"] == str(RunStatus.RUNNING)

        # Planned candidate guesses:
        # 1st: 50000 (valid, dist 7576 -> fitness 0.92424)
        # 2nd: invalid string -> triggers debug retry -> fixed to 10000 (rejected: fitness 0.67576 < 0.92424)
        # 3rd: 42000 (accepted: dist 424 -> fitness 0.99576)
        # 4th: 42424 (exact secret -> fitness 1.0!)
        planned_guesses = ["50000", '"not_an_int"', "10000", "42000", "42424"]
        guess_cursor = 0

        for _ in range(30):
            step = engine.next_step(run_id)
            if step.get("finished"):
                break
            dispatches = step["dispatch"]
            if dispatches:
                for disp in dispatches:
                    raw_order = Path(disp["order_path"])
                    order_path = raw_order if raw_order.is_absolute() else (proj / raw_order)
                    assert order_path.is_file()
                    val_expr = planned_guesses[min(guess_cursor, len(planned_guesses) - 1)]
                    guess_cursor += 1
                    artifact_file = order_path.parent / "guess.py"
                    artifact_file.write_text(f"def guess():\n    return {val_expr}\n", encoding="utf-8")
                    engine.complete_task(
                        run_id,
                        disp["task_id"],
                        disp["dispatch"],
                        status="ok",
                        summary=f"wrote guess {val_expr}",
                    )
            else:
                engine.wait_for_change(run_id, seconds=5.0)

        final_step = engine.next_step(run_id)
        assert final_step["status"] == str(RunStatus.FINISHED)
        assert final_step["finished"]["reason"] == "budget_spent"

        rdir = engine.run_dir(run_id)
        views = json.loads((rdir / "views.json").read_text(encoding="utf-8"))
        assert views["issues"] == []
        assert {p["id"] for p in views["panels"]} == {
            "greedy-stats",
            "greedy-progress",
            "greedy-lineage",
            "greedy-table",
        }
        assert (rdir / "run-page.html").is_file()
        assert (rdir / "summary.json").is_file()

        with engine._open_store(run_id) as st:
            run_row = st.get_run(run_id)
            assert run_row is not None
            final_state = json.loads(run_row.state_json)
            assert final_state["best_score"] == pytest.approx(1.0)
            assert final_state["improvements"] >= 2

    def test_verbatim_examples_greedy_grove_yml_with_live_add_note_e2e(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv("GROVE_HOME", str(tmp_path / "gh"))
        sandbox_examples = tmp_path / "examples"
        shutil.copytree(NUMBER_GUESSING_DIR, sandbox_examples / "number-guessing")
        (sandbox_examples / "greedy").mkdir(parents=True)
        # Copy examples/greedy/grove.yml verbatim and lower max_total_tasks to 2 for fast E2E execution.
        # The example names `python3`, which on Windows is often only the Microsoft Store alias.
        raw_yml = (GREEDY_EXAMPLE_DIR / "grove.yml").read_text(encoding="utf-8")
        fast_yml = (
            raw_yml.replace('"python3"', json.dumps(PY_YAML))
            .replace("max_total_tasks: 12", "max_total_tasks: 2")
            .replace("max_concurrent_tasks: 2", "max_concurrent_tasks: 1")
        )
        proj = sandbox_examples / "greedy"
        (proj / "grove.yml").write_text(fast_yml, encoding="utf-8")

        engine = RuntimeEngine(proj)
        started = engine.start_or_resume()
        run_id = started["run_id"]
        engine.add_note(run_id, "Try exact midpoint 42424")

        guesses = [40000, 42424, 41000]
        g_idx = 0
        for _ in range(25):
            step = engine.next_step(run_id)
            if step.get("finished"):
                break
            if step["dispatch"]:
                for disp in step["dispatch"]:
                    raw_order = Path(disp["order_path"])
                    order_path = raw_order if raw_order.is_absolute() else (proj / raw_order)
                    guess_val = guesses[min(g_idx, len(guesses) - 1)]
                    g_idx += 1
                    (order_path.parent / "guess.py").write_text(
                        f"def guess():\n    return {guess_val}\n",
                        encoding="utf-8",
                    )
                    engine.complete_task(
                        run_id,
                        disp["task_id"],
                        disp["dispatch"],
                        status="ok",
                        summary=f"guess={guess_val}",
                    )
            else:
                engine.wait_for_change(run_id, seconds=5.0)

        status_payload = engine.get_status(run_id)
        assert status_payload["status"] == str(RunStatus.FINISHED)
        with engine._open_store(run_id) as st:
            run_row = st.get_run(run_id)
            assert run_row is not None
            st_data = json.loads(run_row.state_json)
            assert st_data["best_score"] == pytest.approx(1.0)
            assert any(c["tag"] == "user" for c in st_data["candidates"].values())

    def test_boolean_and_string_scores_are_rejected_and_large_histories_downsample_under_2000_points(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv("GROVE_HOME", str(tmp_path / "gh"))
        h = _Harness(
            tmp_path,
            raw_inputs={
                "max_total_tasks": 3,
                "max_concurrent_tasks": 1,
                "max_debug_attempts": 0,
            },
        )
        [(t1, _)] = h.send(Started())
        [(e1, _)] = h.finish_done(t1)
        # Boolean True is isinstance(..., int) in Python, MUST NOT be accepted as numeric score 1.0!
        [(t2, _)] = h.finish_done(e1, output_json={"fitness": True})
        assert h.state["best_score"] is None
        assert h.state["candidates"]["c0001"]["outcome"] == "failed"

        [(e2, _)] = h.finish_done(t2)
        [(t3, _)] = h.finish_done(e2, output_json={"fitness": "0.95"})
        assert h.state["best_score"] is None
        assert h.state["candidates"]["c0002"]["outcome"] == "failed"
        assert t3

        # Synthetically populate > 1900 candidates & eval_history points and verify 0 validation issues
        for idx in range(10, 1960):
            cid = f"c{idx:04d}"
            sc = float(idx) * 0.0001
            h.state["candidates"][cid] = {
                "id": cid,
                "parent": "c0010" if idx > 10 else None,
                "anchor_score": 0.001 if idx > 10 else None,
                "gen": 1 if idx > 10 else 0,
                "order": idx,
                "tag": "planned",
                "focus": "local_refinement",
                "user_note": None,
                "attempt": 1,
                "debug_attempts": 0,
                "status": "done",
                "stage": "done",
                "outcome": "accepted" if idx in (10, 1959) else "rejected",
                "score": sc,
                "metrics": {},
                "last_code_task": f"t-{idx}",
                "file": "solution.py",
                "last_summary": "step",
                "last_error": "",
            }
            h.state["cand_order"].append(cid)
            h.state["eval_history"].append(
                {
                    "idx": idx,
                    "cand": cid,
                    "score": sc,
                    "best": sc,
                    "improved": True,
                    "tag": "planned",
                }
            )
        h.state["best_cand_id"] = "c1959"
        h.state["best_score"] = 1959 * 0.0001

        ctx = h._make_ctx()
        h.loaded.instance.on_finish(ctx, "completed")
        assert h.panel_issues == []
        assert len(h.latest_panels) == 4
        captions = " ".join(str(p.get("caption") or "") for p in h.latest_panels)
        assert "已抽样" in captions

    def test_runtime_engine_e2e_git_worktree_mode_preserves_clean_root_and_branches_from_best(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv("GROVE_HOME", str(tmp_path / "gh"))
        proj = tmp_path / "worktree_proj"
        proj.mkdir()

        # Initialize real multi-file Git repository
        (proj / "pkg").mkdir()
        (proj / "pkg" / "__init__.py").write_text("", encoding="utf-8")
        (proj / "pkg" / "weights.py").write_text("VALUE = 10\n", encoding="utf-8")
        (proj / "solution.py").write_text(
            "from pkg.weights import VALUE\n\ndef compute() -> int:\n    return VALUE\n",
            encoding="utf-8",
        )
        (proj / "evaluator.py").write_text(
            "\n".join(
                [
                    "import argparse, importlib.util, json, sys",
                    "from pathlib import Path",
                    "p = argparse.ArgumentParser()",
                    "p.add_argument('--artifact', required=True)",
                    "p.add_argument('--out', required=True)",
                    "a = p.parse_args()",
                    "sys.path.insert(0, str(Path.cwd()))",
                    "import solution",
                    "val = solution.compute()",
                    "Path(a.out).write_text(json.dumps({'fitness': float(val)}), encoding='utf-8')",
                ]
            )
            + "\n",
            encoding="utf-8",
        )

        subprocess.run(["git", "init"], cwd=proj, check=True, capture_output=True)
        subprocess.run(["git", "config", "user.email", "test@grove.local"], cwd=proj, check=True, capture_output=True)
        subprocess.run(["git", "config", "user.name", "Grove Test"], cwd=proj, check=True, capture_output=True)
        subprocess.run(["git", "add", "."], cwd=proj, check=True, capture_output=True)
        subprocess.run(["git", "commit", "-m", "initial multi-file project"], cwd=proj, check=True, capture_output=True)
        head_before = subprocess.run(
            ["git", "rev-parse", "HEAD"], cwd=proj, check=True, capture_output=True, text=True
        ).stdout.strip()

        (proj / "grove.yml").write_text(
            "\n".join(
                [
                    "method: greedy",
                    "run:",
                    "  max_parallel: 1",
                    "  seed: 11",
                    "  workspace:",
                    '    protected_paths: ["evaluator.py"]',
                    "inputs:",
                    '  goal: "Maximize multi-file compute() output via pkg/weights.py"',
                    f'  evaluator: ["{PY_YAML}", "evaluator.py", "--artifact", "$ARTIFACT", "--out", "$OUTPUT_JSON"]',
                    '  artifact: "solution.py"',
                    "  use_worktree: true",
                    "  max_total_tasks: 3",
                    "  max_concurrent_tasks: 1",
                    "  max_debug_attempts: 1",
                ]
            )
            + "\n",
            encoding="utf-8",
        )

        engine = RuntimeEngine(proj)
        started = engine.start_or_resume()
        run_id = started["run_id"]

        # Candidate 1 sets VALUE = 50 (accepted, best=50)
        # Candidate 2 branches from Candidate 1 (sees VALUE == 50!), sets VALUE = 30 (rejected, best stays 50)
        # Candidate 3 MUST branch from Candidate 1 (sees VALUE == 50, NOT 30!), sets VALUE = 95 (accepted, best=95)
        observed_inherited_values: list[str] = []
        target_values = [50, 30, 95]
        step_idx = 0

        for _ in range(25):
            step = engine.next_step(run_id)
            if step.get("finished"):
                break
            dispatches = step["dispatch"]
            if dispatches:
                disp = dispatches[0]
                with engine._open_store(run_id) as st:
                    t_row = st.get_task(run_id, disp["task_id"])
                    assert t_row is not None and t_row.worktree_path
                    wt_dir = Path(t_row.worktree_path)
                inherited = (wt_dir / "pkg" / "weights.py").read_text(encoding="utf-8").strip()
                observed_inherited_values.append(inherited)
                new_val = target_values[step_idx]
                step_idx += 1
                (wt_dir / "pkg" / "weights.py").write_text(f"VALUE = {new_val}\n", encoding="utf-8")
                engine.complete_task(
                    run_id,
                    disp["task_id"],
                    disp["dispatch"],
                    status="ok",
                    summary=f"updated pkg/weights.py VALUE={new_val}",
                )
            else:
                engine.wait_for_change(run_id, seconds=5.0)

        final_step = engine.next_step(run_id)
        assert final_step["status"] == str(RunStatus.FINISHED)

        # Proof that Candidate 3 branched from global best Candidate 1 (VALUE = 50),
        # NOT rejected Candidate 2 (VALUE = 30)!
        assert observed_inherited_values == ["VALUE = 10", "VALUE = 50", "VALUE = 50"]

        # Host Git repository remains 100% clean and unpolluted, while private refs/grove/<run_id>/* exist!
        head_after = subprocess.run(
            ["git", "rev-parse", "HEAD"], cwd=proj, check=True, capture_output=True, text=True
        ).stdout.strip()
        git_status = subprocess.run(
            ["git", "status", "--porcelain"], cwd=proj, check=True, capture_output=True, text=True
        ).stdout.strip()
        grove_refs = subprocess.run(
            ["git", "for-each-ref", f"refs/grove/{run_id}/"], cwd=proj, check=True, capture_output=True, text=True
        ).stdout.strip()
        assert head_after == head_before
        assert git_status == ""
        assert f"refs/grove/{run_id}/root" in grove_refs
        assert (proj / "pkg" / "weights.py").read_text(encoding="utf-8").strip() == "VALUE = 10"
