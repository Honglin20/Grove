"""Comprehensive Red-Green-Refactor TDD test suite for ``methods/evotrias`` (100% 16-Point FAST-Evolve Parity).

Covers:
1. Pure-plugin AST isolation (stdlib + ``grove.api`` only; zero global RNG, wall-clock, or direct I/O).
2. Host-neutral ``agents/{explorer,executor,notes_writer,meta_writer}.md`` frontmatter, body rules, and
   ``install_host``.
3. Parity 1: ``explore`` task dispatch & graceful fallback ``["自由探索"] * lineage_root_number``.
4. Parity 2 & 3: Root phase minting (``max_attempts=10``, ``initial_program`` ref, round-robin directions) &
   strict Root Barrier.
5. Parity 4 & 5: Rolling evolution refill (``max_concurrent_tasks``, ``max_attempts=3``) &
   ``implement`` vs ``debug`` retry routing.
6. Parity 6: Lineage-aware parent selection (meta-guidance best-anchoring, lineage-share, intra-rank, local UCB,
   elite protection, annealed temperature).
7. Parity 7: Cross-lineage reference selection (``p_migrate=0.1`` from external top-2 elites, intra-lineage Boltzmann,
   intra-first ordering).
8. Parity 8: 5-trigger Notes distillation, programmatic ``notes.json`` validation with up-to-3 feedback retries, and
   brief selection (10 errors + 5 anchor-relevant/shuffled pos/neg).
9. Parity 9 & 10: Sliding-window plateau detector (``window=5, threshold=0.0, patience=4``) & Meta-guidance lifecycle
   (validation retry, ``max_uses``, ``new_best``/``improved_anchor``/``no_gain``, ``avoid`` archive, minting pause).
10. Parity 11: User ``Note`` FIFO priority insertion (no budget deduction, ``c0001`` mention parsing, ``tag="user"``,
    ``"user"`` badge, uniform brief shape).
11. Parity 12: Objective ``script`` evaluation & 5-consecutive bare-JSON circuit breaker
    (``Attention`` -> ``Resumed`` re-evaluate).
12. Parity 13–16: Dual workspace modes, throttled ``headline(..., notify=True)``, 6 ``PanelValidator`` 0-issue panels +
    ``charts`` SVG rendering, deterministic seed replay, and ``RuntimeEngine`` E2E runs in both single-file
    (``examples/number-guessing/evaluator.py``) and Git worktree (``use_worktree: true``) modes.
"""

from __future__ import annotations

import ast
import copy
import json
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
from grove.host import install_host, split_agent_frontmatter
from grove.plot import charts
from grove.plot.validator import PanelValidator
from grove.runtime.loader import load_method
from grove.runtime.run import RuntimeEngine
from grove.spec import FailReason, HostName, TaskStatus

REPO_ROOT = Path(__file__).resolve().parents[2]

# The current interpreter as it can be written into a double-quoted YAML scalar: a Windows path
# holds backslashes, which YAML reads as escape sequences there.
PY_YAML = sys.executable.replace("\\", "/")
EVOTRIAS_DIR = REPO_ROOT / "methods" / "evotrias"
NUMBER_GUESSING_DIR = REPO_ROOT / "examples" / "number-guessing"


@pytest.fixture(autouse=True)
def _hermetic_grove_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Any:
    """Isolate GROVE_HOME per test and terminate any background web server spawned during E2E runs."""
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
# Deterministic In-Memory Harness for Fast Unit & State-Machine Verification
# ---------------------------------------------------------------------------


class _MemTasks(TaskQueryProtocol):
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
        st_set = (
            None
            if status is None
            else ({str(status)} if isinstance(status, (str, TaskStatus)) else {str(x) for x in status})
        )
        nm_set = None if name is None else ({name} if isinstance(name, str) else set(name))
        out: list[TaskView] = []
        for tv in self._by_id.values():
            if st_set is not None and str(tv.status) not in st_set:
                continue
            if nm_set is not None and tv.name not in nm_set:
                continue
            out.append(tv)
        return out


class _MemCommits(CommitQueryProtocol):
    def __init__(self) -> None:
        self._commits: dict[str, CommitInfo] = {}

    def get(self, task_id: str) -> CommitInfo | None:
        return self._commits.get(task_id)


class HarnessCtx(ContextProtocol):
    """Deterministic ContextProtocol test double verifying panel validity on every publish."""

    def __init__(
        self,
        base_dir: Path,
        inputs_override: Mapping[str, Any] | None = None,
        *,
        seed: int = 12345,
    ) -> None:
        self.base_dir = base_dir
        self.run_dir = base_dir / "run"
        self.work_dir = self.run_dir / "work"
        self.run_dir.mkdir(parents=True, exist_ok=True)
        self.work_dir.mkdir(parents=True, exist_ok=True)

        defaults: dict[str, Any] = {
            "goal": "Optimize integer search toward hidden target",
            "evaluator": ["python", "evaluator.py", "--artifact", "$ARTIFACT", "--out", "$OUTPUT_JSON"],
            "artifact": "solution.py",
            "initial_program": "initial_program.py",
            "use_worktree": False,
            "eval_resources": {},
            "max_total_tasks": 12,
            "lineage_root_number": 3,
            "max_concurrent_tasks": 2,
            "eval_timeout": "10m",
            "notes_enabled": True,
            "meta_evolve_enabled": True,
        }
        if inputs_override:
            defaults.update(inputs_override)

        self.state: dict[str, Any] = {}
        self.inputs: Mapping[str, Any] = defaults
        self.env: Mapping[str, str] = {}
        self.paths = RunPaths(
            run_dir=self.run_dir,
            work_dir=self.work_dir,
            method_dir=EVOTRIAS_DIR,
            project_dir=base_dir,
        )
        self.tasks = _MemTasks()
        self.commits = _MemCommits()
        self._seed = seed
        self._seq = 0
        self.rng = random.Random(seed)
        self.validator = PanelValidator()
        self.published_batches: list[list[dict[str, Any]]] = []
        self.validation_issues: list[Any] = []
        self.headlines: list[tuple[str, bool]] = []
        self.logs: list[str] = []
        self.baselines: list[tuple[str | None, dict[str, Any], str | None]] = []
        self._task_counter = 0

    def set_baseline(self, label: str | None, metrics: Any, task_id: str | None = None) -> None:
        self.baselines.append((label, dict(metrics), task_id))

    def step_event(self, method: Any, event: Event) -> list[Action]:
        self._seq += 1
        self.rng = random.Random(f"{self._seed}:{self._seq}")
        actions = method.on_event(self, event)
        # Round-trip JSON check: ctx.state MUST always be 100% pure JSON-serializable!
        encoded = json.dumps(self.state, ensure_ascii=False, allow_nan=False)
        self.state = json.loads(encoded)
        return actions

    def publish(self, panels: Sequence[Mapping[str, Any]]) -> list[Any]:
        valid, issues = self.validator.validate_panels(panels)
        self.published_batches.append(valid)
        self.validation_issues.extend(issues)
        return issues

    def headline(self, text: str, notify: bool = False) -> None:
        self.headlines.append((text, notify))

    def log(self, text: str) -> None:
        self.logs.append(text)

    def make_task_view(self, task: Task, status: TaskStatus = TaskStatus.DONE) -> TaskView:
        self._task_counter += 1
        tid = f"t-{self._task_counter:04d}"
        tdir = self.run_dir / "tasks" / tid
        tdir.mkdir(parents=True, exist_ok=True)
        tv = TaskView(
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
        self.tasks.add(tv)
        return tv

    def done_agent(
        self,
        task: Task,
        files: Mapping[str, Any] | None = None,
        *,
        summary: str = "completed agent work",
        commit: CommitInfo | None = None,
    ) -> TaskDone:
        tv = self.make_task_view(task, TaskStatus.DONE)
        for rel, content in (files or {}).items():
            fp = tv.dir / rel
            fp.parent.mkdir(parents=True, exist_ok=True)
            if isinstance(content, str):
                fp.write_text(content, encoding="utf-8")
            else:
                fp.write_text(json.dumps(content, ensure_ascii=False), encoding="utf-8")
        return TaskDone(task=tv, summary=summary, commit=commit)

    def done_script(self, task: Task, output_json: Mapping[str, Any]) -> TaskDone:
        tv = self.make_task_view(task, TaskStatus.DONE)
        return TaskDone(task=tv, output_json=output_json, exit_code=0)

    def fail_task(
        self,
        task: Task,
        reason: FailReason = FailReason.EXIT,
        message: str = "task failed",
        output_json: Mapping[str, Any] | None = None,
    ) -> TaskFailed:
        tv = self.make_task_view(task, TaskStatus.FAILED)
        return TaskFailed(
            task=tv,
            error=TaskError(reason=reason, message=message),
            output_json=output_json or {},
            exit_code=1,
        )


def _load_evotrias() -> tuple[Any, Any]:
    loaded = load_method(REPO_ROOT, "evotrias")
    pkg_name = loaded.method_cls.__module__.rsplit(".", 1)[0]
    pkg = sys.modules[pkg_name]
    return loaded.method_cls(), pkg


# ---------------------------------------------------------------------------
# 1. Pure Plugin Architecture & Role File Tests
# ---------------------------------------------------------------------------


class TestPurePluginAndRoles:
    def test_evotrias_python_modules_import_only_stdlib_and_grove_api(self) -> None:
        expected_files = {
            "__init__.py",
            "flow.py",
            "lineage.py",
            "selection.py",
            "notes.py",
            "plateau.py",
            "meta.py",
        }
        actual_files = {p.name for p in EVOTRIAS_DIR.glob("*.py")}
        assert expected_files <= actual_files

        internal_mods = {p.stem for p in EVOTRIAS_DIR.glob("*.py")}
        stdlib_names = set(sys.stdlib_module_names)

        for py_path in sorted(EVOTRIAS_DIR.glob("*.py")):
            source = py_path.read_text(encoding="utf-8")
            tree = ast.parse(source, filename=str(py_path))

            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    for alias in node.names:
                        top = alias.name.split(".")[0]
                        assert alias.name == "grove.api" or top in stdlib_names, (
                            f"{py_path.name} has forbidden import {alias.name!r}"
                        )
                elif isinstance(node, ast.ImportFrom):
                    if node.level and node.level > 0:
                        if node.module:
                            assert node.module.split(".")[0] in internal_mods
                    else:
                        assert node.module is not None
                        top = node.module.split(".")[0]
                        assert node.module == "grove.api" or top in stdlib_names, (
                            f"{py_path.name} has forbidden from-import {node.module!r}"
                        )
                elif isinstance(node, ast.Call):
                    # Ensure no global random.random/choice/shuffle or subprocess/open calls
                    if isinstance(node.func, ast.Name):
                        assert node.func.id not in {"open", "exec", "eval", "__import__"}, (
                            f"{py_path.name} calls forbidden builtin {node.func.id!r}"
                        )
                    elif isinstance(node.func, ast.Attribute) and isinstance(node.func.value, ast.Name):
                        assert not (
                            node.func.value.id == "random"
                            and node.func.attr in {"random", "choice", "choices", "shuffle", "randint", "uniform", "sample"}  # noqa: E501 - set literal of banned attrs reads best unwrapped
                        ), f"{py_path.name} calls global random.{node.func.attr} instead of ctx.rng!"
                        assert node.func.value.id != "subprocess", f"{py_path.name} uses subprocess!"

    def test_four_host_neutral_role_files_and_host_compilation(self, tmp_path: Path) -> None:
        roles = ("explorer", "executor", "notes_writer", "meta_writer")
        expected_tools = ("read", "write", "edit", "bash", "glob", "grep")

        for role in roles:
            md_path = EVOTRIAS_DIR / "agents" / f"{role}.md"
            assert md_path.is_file(), f"Missing agent role file {md_path}"
            raw = md_path.read_text(encoding="utf-8")
            parsed = split_agent_frontmatter(raw, fallback_name=role)
            assert parsed.role_name == role
            assert len(parsed.description) >= 12
            assert parsed.neutral_tools == expected_tools
            assert "{{" not in parsed.verbatim_body and "}}" not in parsed.verbatim_body
            assert "grove_done" in parsed.verbatim_body

        executor_body = (EVOTRIAS_DIR / "agents" / "executor.md").read_text(encoding="utf-8")
        # Must explicitly distinguish implement vs debug and forbid silent except fallback to parent
        assert "debug" in executor_body.lower()
        assert "except" in executor_body.lower()

        # Compile evotrias across all 4 supported hosts via install_host
        for host in (HostName.CLAUDE, HostName.CAC, HostName.CODEX, HostName.OPENCODE):
            proj = tmp_path / f"proj_{host}"
            proj.mkdir()
            (proj / "grove.yml").write_text(
                'method: evotrias\ninputs:\n  goal: test\n  evaluator: ["python", "eval.py"]\n',
                encoding="utf-8",
            )
            receipt = install_host(proj, host=host, method_ref="evotrias")
            assert receipt.host == host
            assert "evotrias" in receipt.method_names


# ---------------------------------------------------------------------------
# 2. Scheduling Phases: Explore, Root Phase, Root Barrier, Evolution Refill
# ---------------------------------------------------------------------------


class TestThreePhaseSchedulingAndRetries:
    def test_explore_directions_and_graceful_fallback(self, tmp_path: Path) -> None:
        method, _ = _load_evotrias()

        # Case A: explore fails -> falls back to ["自由探索"] * lineage_root_number
        ctx_fail = HarnessCtx(tmp_path / "fail_explore", {"lineage_root_number": 3, "max_concurrent_tasks": 3})
        actions = ctx_fail.step_event(method, Started())
        assert len(actions) == 1
        explore_task = actions[0]
        assert isinstance(explore_task, Task)
        assert explore_task.name == "explore" and explore_task.role == "explorer"
        assert list(explore_task.deliverables) == ["directions.json"]

        root_tasks = ctx_fail.step_event(
            method, ctx_fail.fail_task(explore_task, FailReason.AGENT_FAILED, "explorer crashed")
        )
        assert ctx_fail.state["directions"] == ["自由探索", "自由探索", "自由探索"]
        assert len(root_tasks) == 3
        assert all(isinstance(t, Task) and t.name == "implement" for t in root_tasks)

        # Case B: explore delivers malformed JSON -> also falls back cleanly
        ctx_bad = HarnessCtx(tmp_path / "bad_explore", {"lineage_root_number": 2, "max_concurrent_tasks": 2})
        [exp2] = ctx_bad.step_event(method, Started())
        assert isinstance(exp2, Task)
        roots2 = ctx_bad.step_event(method, ctx_bad.done_agent(exp2, {"directions.json": '{"directions": [123, ""]}'}))
        assert ctx_bad.state["directions"] == ["自由探索", "自由探索"]
        assert len(roots2) == 2

    def test_root_phase_strict_root_barrier_and_mixed_root_outcomes(self, tmp_path: Path) -> None:
        method, pkg = _load_evotrias()
        lineage_mod = pkg.lineage
        ctx = HarnessCtx(
            tmp_path / "barrier",
            {
                "lineage_root_number": 3,
                "max_concurrent_tasks": 2,
                "max_total_tasks": 6,
                "notes_enabled": False,
                "meta_evolve_enabled": False,
            },
        )
        [exp_task] = ctx.step_event(method, Started())
        assert isinstance(exp_task, Task)

        # Complete explore with 3 orthogonal directions -> concurrency=2 mints c0001 and c0002
        batch1 = ctx.step_event(
            method,
            ctx.done_agent(exp_task, {"directions.json": {"directions": ["Dir-A", "Dir-B", "Dir-C"]}}),
        )
        assert len(batch1) == 2
        t_c1, t_c2 = batch1[0], batch1[1]
        assert isinstance(t_c1, Task) and isinstance(t_c2, Task)
        assert t_c1.meta["cand"] == "c0001" and t_c2.meta["cand"] == "c0002"
        assert "Dir-A" in t_c1.brief and "initial_program.py" in t_c1.brief
        assert "Dir-B" in t_c2.brief

        c1 = lineage_mod.get(ctx.state, "c0001")
        assert c1["root"] is True and c1["parent"] is None and c1["gen"] == 0 and c1["lane"] == "c0001"
        assert c1["max_attempts"] == 10

        # Finish c0001 (implement -> evaluate -> score=0.4) -> mints 3rd root c0003 ("Dir-C")
        [eval_c1] = ctx.step_event(method, ctx.done_agent(t_c1, {"solution.py": "x=1"}))
        assert isinstance(eval_c1, Task) and eval_c1.name == "evaluate"
        after_c1 = ctx.step_event(method, ctx.done_script(eval_c1, {"fitness": 0.4}))
        assert len(after_c1) == 1
        t_c3 = after_c1[0]
        assert isinstance(t_c3, Task) and t_c3.meta["cand"] == "c0003"
        assert "Dir-C" in t_c3.brief

        # Now all 3 roots are minted (minted=3), c0002 and c0003 are still in-flight!
        assert lineage_mod.root_barrier(ctx.state, 3) is True

        # Finish c0002 -> c0003 is STILL in-flight! Concurrency has 1 free slot (in_flight=1 < 2),
        # MUST dispatch ZERO evolutionary tasks because Root Barrier is active!
        [eval_c2] = ctx.step_event(method, ctx.done_agent(t_c2, {"solution.py": "x=2"}))
        assert isinstance(eval_c2, Task)
        barrier_out = ctx.step_event(method, ctx.done_script(eval_c2, {"fitness": 0.7}))
        assert barrier_out == [], "Root barrier violated: evolutionary task dispatched while c0003 still running!"
        assert ctx.state["minted"] == 3
        assert lineage_mod.root_barrier(ctx.state, 3) is True

        # Exhaust all 10 attempts on c0003 (failed root ALSO clears root barrier!)
        cur_t3: Task = t_c3
        for attempt_idx in range(1, 10):
            [ev_t3] = ctx.step_event(method, ctx.done_agent(cur_t3, {"solution.py": "bad"}))
            assert isinstance(ev_t3, Task) and ev_t3.name == "evaluate"
            [dbg_t3] = ctx.step_event(
                method,
                ctx.fail_task(
                    ev_t3, FailReason.EXIT, f"syntax failure #{attempt_idx}", {"fitness": None, "error": "bad"}
                ),
            )
            assert isinstance(dbg_t3, Task) and dbg_t3.name == "debug"
            assert dbg_t3.meta["cand"] == "c0003" and dbg_t3.meta["attempt"] == attempt_idx + 1
            cur_t3 = dbg_t3

        # 10th attempt fails -> c0003 becomes all_failed -> Root Barrier CLEARS -> refills 2 evo tasks (c0004, c0005)!
        [ev_t3_last] = ctx.step_event(method, ctx.done_agent(cur_t3, {"solution.py": "bad10"}))
        assert isinstance(ev_t3_last, Task)
        evo_wave = ctx.step_event(
            method, ctx.fail_task(ev_t3_last, FailReason.EXIT, "final fail", {"fitness": None, "error": "bad10"})
        )
        assert lineage_mod.root_barrier(ctx.state, 3) is False
        assert lineage_mod.get(ctx.state, "c0003")["outcome"] == "all_failed"
        assert len(evo_wave) == 2
        for evo_t in evo_wave:
            assert isinstance(evo_t, Task) and evo_t.name == "implement"
            evo_cand = lineage_mod.get(ctx.state, evo_t.meta["cand"])
            assert evo_cand["root"] is False
            assert evo_cand["max_attempts"] == 3
            assert evo_cand["parent"] in ("c0001", "c0002")
            assert evo_cand["gen"] == 1

    def test_evo_candidate_3_attempt_budget_and_implement_fallback_when_no_code_delivered(
        self, tmp_path: Path
    ) -> None:
        method, pkg = _load_evotrias()
        lineage_mod = pkg.lineage
        ctx = HarnessCtx(
            tmp_path / "attempts",
            {
                "lineage_root_number": 1,
                "max_concurrent_tasks": 1,
                "max_total_tasks": 2,
                "notes_enabled": False,
                "meta_evolve_enabled": False,
            },
        )
        [exp] = ctx.step_event(method, Started())
        assert isinstance(exp, Task)
        [root_impl] = ctx.step_event(method, ctx.done_agent(exp, {"directions.json": {"directions": ["D1"]}}))
        assert isinstance(root_impl, Task)
        [root_eval] = ctx.step_event(method, ctx.done_agent(root_impl, {"solution.py": "ok"}))
        assert isinstance(root_eval, Task)
        [evo_impl1] = ctx.step_event(method, ctx.done_script(root_eval, {"fitness": 0.5}))
        assert isinstance(evo_impl1, Task) and evo_impl1.meta["cand"] == "c0002"

        # Attempt 1 fails in implement BEFORE delivering code -> Attempt 2 must fall back to implement (not debug)!
        [evo_impl2] = ctx.step_event(
            method, ctx.fail_task(evo_impl1, FailReason.DELIVERABLE_MISSING, "missing solution.py")
        )
        assert isinstance(evo_impl2, Task)
        assert evo_impl2.name == "implement"
        assert lineage_mod.get(ctx.state, "c0002")["attempt"] == 2

        # Attempt 2 delivers code, then evaluate fails -> Attempt 3 must run targeted debug!
        [evo_eval2] = ctx.step_event(method, ctx.done_agent(evo_impl2, {"solution.py": "buggy"}))
        assert isinstance(evo_eval2, Task)
        [evo_dbg3] = ctx.step_event(
            method,
            ctx.fail_task(
                evo_eval2, FailReason.EXIT, "ZeroDivisionError", {"fitness": None, "error": "ZeroDivisionError"}
            ),
        )
        assert isinstance(evo_dbg3, Task)
        assert evo_dbg3.name == "debug"
        assert "ZeroDivisionError" in evo_dbg3.brief
        assert evo_dbg3.meta["attempt"] == 3

        # Attempt 3 succeeds -> outcome == "repaired" and run finishes budget_spent!
        [evo_eval3] = ctx.step_event(method, ctx.done_agent(evo_dbg3, {"solution.py": "fixed"}))
        assert isinstance(evo_eval3, Task)
        [fin] = ctx.step_event(method, ctx.done_script(evo_eval3, {"fitness": 0.9}))
        assert isinstance(fin, Finish)
        assert fin.reason == "budget_spent"
        assert lineage_mod.get(ctx.state, "c0002")["outcome"] == "repaired"


# ---------------------------------------------------------------------------
# 3. Lineage-Aware Parent & Cross-Lineage Reference Selection
# ---------------------------------------------------------------------------


class TestSelectionAlgorithms:
    def test_parent_selection_empty_pool_guidance_anchor_and_lineage_aware_sampling(self) -> None:
        _, pkg = _load_evotrias()
        lineage_mod = pkg.lineage
        selection_mod = pkg.selection

        s: dict[str, Any] = {
            "lineage": lineage_mod.empty(),
            "minted": 5,
            "max_total_tasks": 50,
        }
        rng = random.Random(99)

        # 1. Empty scored pool -> parent is None
        assert selection_mod.parent(s, rng) is None

        # Add 2 lineages: lane c0001 (many visits, best=0.80) vs lane c0002 (under-visited, best=0.78)
        c1 = lineage_mod.open(s, "planned", root=True, parent=None, refs=[], direction="L1", attempts=10)
        lineage_mod.attempt(s, c1, fitness=0.80, metrics={})
        lineage_mod.finish(s, c1, outcome="success")

        c2 = lineage_mod.open(s, "planned", root=True, parent=None, refs=[], direction="L2", attempts=10)
        lineage_mod.attempt(s, c2, fitness=0.78, metrics={})
        lineage_mod.finish(s, c2, outcome="success")

        # Add multiple weaker children in lane c0001 to verify elite protection + UCB balance
        for idx in range(5):
            ch = lineage_mod.open(s, "planned", parent="c0001", refs=[], direction=None, attempts=3)
            lineage_mod.attempt(s, ch, fitness=0.20 + 0.02 * idx, metrics={})
            lineage_mod.finish(s, ch, outcome="success")

        # 2. When meta-guidance is assigned -> MUST anchor strictly on global best ("c0001")!
        for _ in range(20):
            assert selection_mod.parent(s, rng, guidance={"id": "g01", "title": "breakthrough"}) == "c0001"

        # 3. Without guidance -> both lineages get share, and elite c0001 beats weak children in lane c0001
        picks = [selection_mod.parent(s, rng) for _ in range(300)]
        assert "c0001" in picks and "c0002" in picks
        c1_lane_picks = [p for p in picks if p != "c0002"]
        assert c1_lane_picks.count("c0001") > len(c1_lane_picks) * 0.35

        # 4. Late-progress temperature annealing concentrates selection more strongly on elites than early progress
        s_early = copy.deepcopy(s)
        s_early["minted"] = 2
        s_late = copy.deepcopy(s)
        s_late["minted"] = 50
        early_best_hits = sum(1 for i in range(400) if selection_mod.parent(s_early, random.Random(i)) == "c0001")
        late_best_hits = sum(1 for i in range(400) if selection_mod.parent(s_late, random.Random(i)) == "c0001")
        assert late_best_hits >= early_best_hits

    def test_reference_selection_p_migrate_top2_external_elites_and_intra_first_ordering(self) -> None:
        _, pkg = _load_evotrias()
        lineage_mod = pkg.lineage
        selection_mod = pkg.selection

        s: dict[str, Any] = {
            "lineage": lineage_mod.empty(),
            "minted": 10,
            "max_total_tasks": 50,
        }
        # Lane 1 (parent's lane): c0001 (0.90 - parent), c0003 (0.75), c0004 (0.60)
        c1 = lineage_mod.open(s, "planned", root=True, parent=None, refs=[], direction="L1", attempts=10)
        lineage_mod.attempt(s, c1, fitness=0.90)
        lineage_mod.finish(s, c1, outcome="success")

        c2 = lineage_mod.open(s, "planned", root=True, parent=None, refs=[], direction="L2", attempts=10)
        lineage_mod.attempt(s, c2, fitness=0.88)  # External elite #1
        lineage_mod.finish(s, c2, outcome="success")

        c3 = lineage_mod.open(s, "planned", parent="c0001", refs=[], direction=None, attempts=3)
        lineage_mod.attempt(s, c3, fitness=0.75)
        lineage_mod.finish(s, c3, outcome="success")

        c4 = lineage_mod.open(s, "planned", parent="c0001", refs=[], direction=None, attempts=3)
        lineage_mod.attempt(s, c4, fitness=0.60)
        lineage_mod.finish(s, c4, outcome="success")

        # Lane 2 extra candidates: c0005 (0.82 - External elite #2), c0006 (0.10 - rank 3, MUST NEVER be migrated!)
        c5 = lineage_mod.open(s, "planned", parent="c0002", refs=[], direction=None, attempts=3)
        lineage_mod.attempt(s, c5, fitness=0.82)
        lineage_mod.finish(s, c5, outcome="success")

        c6 = lineage_mod.open(s, "planned", parent="c0002", refs=[], direction=None, attempts=3)
        lineage_mod.attempt(s, c6, fitness=0.10)
        lineage_mod.finish(s, c6, outcome="success")

        rng = random.Random(20261211)
        total_slots = 0
        migrated_slots = 0
        for _ in range(1000):
            refs = selection_mod.references(s, "c0001", rng)
            assert "c0001" not in refs
            assert len(refs) == len(set(refs))
            assert "c0006" not in refs, "Rank-3 non-elite from external lineage must never enter top-2 migration pool!"

            lanes_seq = [lineage_mod.get(s, r)["lane"] for r in refs]
            # Intra-lineage ("c0001") MUST always precede migrated external ("c0002") refs!
            seen_external = False
            for lid in lanes_seq:
                if lid != "c0001":
                    seen_external = True
                    migrated_slots += 1
                else:
                    assert not seen_external, f"Intra-lineage ref appeared after migrated ref: {refs}"
                total_slots += 1

        emp_p = migrated_slots / max(1, total_slots)
        assert 0.06 <= emp_p <= 0.14, f"Expected p_migrate ~ 0.10, observed {emp_p:.4f}"


# ---------------------------------------------------------------------------
# 4. Five-Trigger Notes Distillation, Validation Retry & Brief Injection
# ---------------------------------------------------------------------------


class TestNotesDistillationAndValidation:
    def test_all_five_canonical_triggers_and_quantile_gating(self) -> None:
        _, pkg = _load_evotrias()
        lineage_mod = pkg.lineage

        s: dict[str, Any] = {"lineage": lineage_mod.empty(), "best_fitness": None}

        # 1. Trigger (i): new_best
        r1 = lineage_mod.open(s, "planned", root=True, parent=None, refs=[], direction="D1", attempts=10)
        lineage_mod.attempt(s, r1, fitness=0.50)
        lineage_mod.finish(s, r1, outcome="success")
        s["best_fitness"] = 0.50

        r2 = lineage_mod.open(s, "planned", root=True, parent=None, refs=[], direction="D2", attempts=10)
        lineage_mod.attempt(s, r2, fitness=0.80)
        lineage_mod.finish(s, r2, outcome="success")
        s["best_fitness"] = 0.80
        reqs_new_best = lineage_mod.note_requests(s, r2)
        assert any(req["trigger"] == "new_best" and req["category"] == "positive" for req in reqs_new_best)

        # 2. Trigger (ii): positive improvement over parent (c0001=0.50 -> child=0.65, while global best=0.80)
        ch_imp = lineage_mod.open(s, "planned", parent="c0001", refs=[], direction=None, attempts=3)
        lineage_mod.attempt(s, ch_imp, fitness=0.65)
        lineage_mod.finish(s, ch_imp, outcome="success")
        reqs_imp = lineage_mod.note_requests(s, ch_imp)
        assert any(req["trigger"] == "improvement" and req["category"] == "positive" for req in reqs_imp)

        # 3. Trigger (iii): repaired candidate (attempt > 1)
        ch_rep = lineage_mod.open(s, "planned", parent="c0001", refs=[], direction=None, attempts=3)
        lineage_mod.attempt(s, ch_rep, fitness=None, error="IndexError: out of range")
        ch_rep["attempt"] = 2
        lineage_mod.attempt(s, ch_rep, fitness=0.50)
        lineage_mod.finish(s, ch_rep, outcome="repaired")
        reqs_rep = lineage_mod.note_requests(s, ch_rep)
        assert any(req["trigger"] == "repaired" and req["category"] == "error" for req in reqs_rep)

        # 4. Trigger (iv): significant regression vs parent (c0002=0.80 -> child=0.20)
        ch_reg = lineage_mod.open(s, "planned", parent="c0002", refs=[], direction=None, attempts=3)
        lineage_mod.attempt(s, ch_reg, fitness=0.20)
        lineage_mod.finish(s, ch_reg, outcome="success")
        reqs_reg = lineage_mod.note_requests(s, ch_reg)
        assert any(req["trigger"] == "regression" and req["category"] == "negative" for req in reqs_reg)

        # 5. Trigger (v): all_failed exhaustion
        ch_fail = lineage_mod.open(s, "planned", parent="c0002", refs=[], direction=None, attempts=3)
        for att in (1, 2, 3):
            ch_fail["attempt"] = att
            lineage_mod.attempt(s, ch_fail, fitness=None, error=f"TypeError #{att}")
        lineage_mod.finish(s, ch_fail, outcome="all_failed")
        reqs_fail = lineage_mod.note_requests(s, ch_fail)
        assert any(req["trigger"] == "all_failed" and req["category"] == "error" for req in reqs_fail)

        # 6. Post-warmup quantile threshold filtering: tiny micro-gain below median delta does NOT spam notes
        for gain in (0.20, 0.25, 0.30, 0.35):
            c_big = lineage_mod.open(s, "planned", parent="c0001", refs=[], direction=None, attempts=3)
            lineage_mod.attempt(s, c_big, fitness=0.50 + gain)
            lineage_mod.finish(s, c_big, outcome="success")
            s["best_fitness"] = max(s["best_fitness"], 0.50 + gain)
            lineage_mod.note_requests(s, c_big)

        c_tiny = lineage_mod.open(s, "planned", parent="c0001", refs=[], direction=None, attempts=3)
        lineage_mod.attempt(s, c_tiny, fitness=0.5001)  # +0.0001 << median positive delta
        lineage_mod.finish(s, c_tiny, outcome="success")
        assert lineage_mod.note_requests(s, c_tiny) == []

    def test_notes_validation_feedback_retries_up_to_3_then_clean_drop_and_brief_padding(
        self, tmp_path: Path
    ) -> None:
        method, pkg = _load_evotrias()
        notes_mod = pkg.notes
        lineage_mod = pkg.lineage
        selection_mod = pkg.selection

        ctx = HarnessCtx(
            tmp_path / "notes_retry",
            {"lineage_root_number": 1, "max_concurrent_tasks": 1, "max_total_tasks": 3, "meta_evolve_enabled": False},
        )
        [exp] = ctx.step_event(method, Started())
        assert isinstance(exp, Task)
        [r1_impl] = ctx.step_event(method, ctx.done_agent(exp, {"directions.json": {"directions": ["D1"]}}))
        assert isinstance(r1_impl, Task)
        [r1_eval] = ctx.step_event(method, ctx.done_agent(r1_impl, {"solution.py": "v1"}))
        assert isinstance(r1_eval, Task)

        # Root succeeds -> dispatches notes_writer + next candidate
        out = ctx.step_event(method, ctx.done_script(r1_eval, {"fitness": 0.6}))
        notes_tasks = [t for t in out if isinstance(t, Task) and t.name == "notes"]
        assert len(notes_tasks) == 1
        nt = notes_tasks[0]

        # Bad submission 1: placeholder word "TODO" & out-of-range confidence -> triggers Retry #1 with feedback
        bad_payload_1 = {
            "notes": [
                {
                    "title": "TODO fix title",
                    "lesson": "TODO write a real lesson here later",
                    "actionable_guidance": "Apply better search bounds in guess()",
                    "evidence_summary": "c0001 achieved fitness 0.60",
                    "confidence": 1.5,
                }
            ]
        }
        retry1_actions = ctx.step_event(method, ctx.done_agent(nt, {"notes.json": bad_payload_1}))
        retry1_tasks = [t for t in retry1_actions if isinstance(t, Task) and t.name == "notes"]
        assert len(retry1_tasks) == 1
        assert "校验失败" in retry1_tasks[0].brief or "validation" in retry1_tasks[0].brief.lower()

        # Bad submission 2 (missing fields) -> triggers Retry #2
        retry2_actions = ctx.step_event(
            method, ctx.done_agent(retry1_tasks[0], {"notes.json": {"notes": [{"title": "x"}]}})
        )
        retry2_tasks = [t for t in retry2_actions if isinstance(t, Task) and t.name == "notes"]
        assert len(retry2_tasks) == 1

        # Bad submission 3 (empty list) -> triggers Retry #3
        retry3_actions = ctx.step_event(method, ctx.done_agent(retry2_tasks[0], {"notes.json": {"notes": []}}))
        retry3_tasks = [t for t in retry3_actions if isinstance(t, Task) and t.name == "notes"]
        assert len(retry3_tasks) == 1

        # Bad submission 4 (after 3 retries exhausted) -> drops cleanly without halting run!
        after_drop = ctx.step_event(method, ctx.done_agent(retry3_tasks[0], {"notes.json": {"notes": []}}))
        assert [t for t in after_drop if isinstance(t, Task) and t.name == "notes"] == []
        assert not notes_mod.pending(ctx.state)

        # Now test brief selection: 12 error notes -> capped to 10 most recent;
        # 2 anchor-relevant pos/neg + 6 external pos/neg -> padded to 5 via deterministic ctx.rng shuffle!
        for i in range(12):
            notes_mod.enqueue(
                ctx.state,
                [
                    {
                        "cand_id": "c0001",
                        "lane": "c0001",
                        "trigger": "all_failed",
                        "category": "error",
                        "detail": f"err {i}",
                    }
                ],
            )
            assert notes_mod.commit(
                ctx.state,
                {
                    "notes": [
                        {
                            "cand_id": "c0001",
                            "lane": "c0001",
                            "category": "error",
                            "title": f"Error Pattern {i:02d}",
                            "lesson": f"Detailed failure root cause analysis number {i:02d} in candidate execution.",
                            "actionable_guidance": f"Validate array boundaries carefully for error case {i:02d}.",
                            "evidence_summary": f"Observed crash trace #{i:02d} during evaluation.",
                            "confidence": 0.8,
                        }
                    ]
                },
            )

        for i in range(8):
            lane = "c0001" if i < 2 else f"c900{i}"
            cat = "positive" if i % 2 == 0 else "negative"
            notes_mod.enqueue(
                ctx.state,
                [{"cand_id": lane, "lane": lane, "trigger": "improvement", "category": cat, "detail": f"strat {i}"}],
            )
            assert notes_mod.commit(
                ctx.state,
                {
                    "notes": [
                        {
                            "cand_id": lane,
                            "lane": lane,
                            "category": cat,
                            "title": f"Strategy Note {i:02d}",
                            "lesson": f"Algorithmic insight number {i:02d} explaining performance shift on target.",
                            "actionable_guidance": (
                                f"Use structured step sizing adjustment variant {i:02d} when mutating."
                            ),
                            "evidence_summary": f"Verified fitness delta on candidate {lane} in trial {i:02d}.",
                            "confidence": 0.9,
                        }
                    ]
                },
            )

        selected = notes_mod.select_for_brief(ctx.state, anchor_id="c0001", rng=random.Random(77))
        assert len(selected["errors"]) == 10
        assert selected["errors"][0]["title"] == "Error Pattern 02"
        assert selected["errors"][-1]["title"] == "Error Pattern 11"
        assert len(selected["strategies"]) == 5
        strat_titles = [n["title"] for n in selected["strategies"]]
        # Both anchor-relevant notes (00 and 01) MUST be included, padded with 3 shuffled notes to reach 5
        assert "Strategy Note 00" in strat_titles and "Strategy Note 01" in strat_titles

        cand = lineage_mod.get(ctx.state, "c0002")
        cand["parent"] = "c0001"
        brief_a = selection_mod.brief(ctx.state, ctx.inputs, cand, rng=random.Random(42))
        brief_b = selection_mod.brief(ctx.state, ctx.inputs, cand, rng=random.Random(42))
        assert brief_a == brief_b
        assert "Error Pattern 11" in brief_a and "Strategy Note 00" in brief_a


# ---------------------------------------------------------------------------
# 5. Plateau Detector & Meta-Guidance Lifecycle
# ---------------------------------------------------------------------------


class TestPlateauAndMetaGuidance:
    def test_plateau_window_5_threshold_0_patience_4_and_meta_lifecycle(self, tmp_path: Path) -> None:
        method, pkg = _load_evotrias()
        plateau_mod = pkg.plateau
        meta_mod = pkg.meta
        lineage_mod = pkg.lineage

        # Direct unit test of plateau detector: window=5, threshold=0.0, patience=4
        st: dict[str, Any] = {"watch": plateau_mod.empty(), "meta": meta_mod.empty()}
        for step in range(7):
            plateau_mod.observe(st, 0.50)
            assert plateau_mod.should_request(st) is False, f"Triggered prematurely at step {step + 1}"
        # 8th flat score -> 4th non-improving 5-score window (windows [0..4], [1..5], [2..6], [3..7]) -> triggers!
        plateau_mod.observe(st, 0.50)
        assert plateau_mod.should_request(st) is True

        # Now verify full state-machine integration: minting pause, validation retry, max_uses, outcome tracking,
        # avoid list!
        ctx = HarnessCtx(
            tmp_path / "meta_flow",
            {
                "lineage_root_number": 2,
                "max_concurrent_tasks": 2,
                "max_total_tasks": 25,
                "notes_enabled": False,
                "meta_evolve_enabled": True,
            },
        )
        [exp] = ctx.step_event(method, Started())
        assert isinstance(exp, Task)
        roots = ctx.step_event(method, ctx.done_agent(exp, {"directions.json": {"directions": ["D1", "D2"]}}))

        # Feed 8 flat evaluations (0.50) across roots + evolution to trigger plateau
        active_impls: list[Task] = [t for t in roots if isinstance(t, Task)]
        meta_task: Task | None = None
        evals_done = 0
        while evals_done < 8:
            t_impl = active_impls.pop(0)
            [t_eval] = ctx.step_event(method, ctx.done_agent(t_impl, {"solution.py": "guess=50000"}))
            assert isinstance(t_eval, Task)
            evals_done += 1
            nxt = ctx.step_event(method, ctx.done_script(t_eval, {"fitness": 0.50}))
            for act in nxt:
                if isinstance(act, Task):
                    if act.name == "meta":
                        meta_task = act
                    elif act.name == "implement":
                        active_impls.append(act)

        assert meta_task is not None and meta_task.role == "meta_writer"
        # While meta_writer is pending/running, refill MUST pause minting new evolutionary candidates!
        minted_during_meta = ctx.state["minted"]
        if active_impls:
            t_inflight = active_impls.pop(0)
            [ev_in] = ctx.step_event(method, ctx.done_agent(t_inflight, {"solution.py": "guess=50000"}))
            assert isinstance(ev_in, Task)
            paused_out = ctx.step_event(method, ctx.done_script(ev_in, {"fitness": 0.50}))
            assert [t for t in paused_out if isinstance(t, Task) and t.name == "implement"] == []
            assert ctx.state["minted"] == minted_during_meta

        # Submit INVALID meta.json (duplicate strategy_type) -> rejected with validation retry!
        dup_meta = {
            "guidances": [
                {
                    "title": "Binary Grid Partition",
                    "strategy_type": "search_space",
                    "diagnosis": "All candidates stuck near midpoint 50000 without probing quartiles.",
                    "actionable_plan": "Probe lower quartile 25000 and upper quartile 75000 systematically.",
                    "max_uses": 1,
                },
                {
                    "title": "Duplicate Strategy Type Entry",
                    "strategy_type": "search_space",
                    "diagnosis": "Duplicate strategy type should fail programmatic validation check.",
                    "actionable_plan": "Another search space plan with non-unique strategy_type field.",
                    "max_uses": 1,
                },
            ]
        }
        retry_out = ctx.step_event(method, ctx.done_agent(meta_task, {"meta.json": dup_meta}))
        retry_meta_tasks = [t for t in retry_out if isinstance(t, Task) and t.name == "meta"]
        assert len(retry_meta_tasks) == 1
        assert "strategy_type" in retry_meta_tasks[0].brief

        # Submit VALID meta.json with 2 distinct guidance items (max_uses=1 each)
        valid_meta = {
            "guidances": [
                {
                    "title": "Lower-Half Narrowing",
                    "strategy_type": "interval_bisection",
                    "diagnosis": "Candidates remained clustered around 50000 with zero gradient signal.",
                    "actionable_plan": "Shift candidate return value into [40000, 45000] interval to test lower basin.",
                    "max_uses": 1,
                },
                {
                    "title": "Extreme Upper Boundary Probe",
                    "strategy_type": "boundary_probe",
                    "diagnosis": "Upper boundary region near 99000 has never been sampled by any root.",
                    "actionable_plan": "Test candidate value 99000 to bound distance slope from the upper limit.",
                    "max_uses": 1,
                },
            ]
        }
        resumed_tasks = ctx.step_event(method, ctx.done_agent(retry_meta_tasks[0], {"meta.json": valid_meta}))
        new_impls = [t for t in resumed_tasks if isinstance(t, Task) and t.name == "implement"]
        assert len(new_impls) >= 1
        # Verify meta-guidance commit emitted throttled headline notification
        assert any("meta-guidance updated" in h and notify for h, notify in ctx.headlines)

        # Drain active_impls + new_impls so both g01 and g02 are assigned and evaluated:
        # g01 achieves new_best (0.92 > 0.50); g02 achieves no_gain (0.10 <= 0.50 -> archived into avoid list!)
        queue_tasks = active_impls + new_impls
        guided_seen: list[str] = []
        while len(guided_seen) < 2 and queue_tasks:
            ti = queue_tasks.pop(0)
            cid = ti.meta["cand"]
            cand = lineage_mod.get(ctx.state, cid)
            [te] = ctx.step_event(method, ctx.done_agent(ti, {"solution.py": "ok"}))
            assert isinstance(te, Task)
            g = cand.get("guidance")
            if g and g["id"] == "g01":
                # Anchored on global best!
                assert cand["parent"] is not None
                fit = 0.92
                guided_seen.append("g01")
            elif g and g["id"] == "g02":
                fit = 0.10
                guided_seen.append("g02")
            else:
                fit = 0.50
            more = ctx.step_event(method, ctx.done_script(te, {"fitness": fit}))
            queue_tasks.extend(t for t in more if isinstance(t, Task) and t.name == "implement")

        items_by_id = {it["id"]: it for it in ctx.state["meta"]["items"]}
        assert items_by_id["g01"]["outcome"] == "new_best"
        assert items_by_id["g02"]["outcome"] == "no_gain"
        avoid_titles = [a["title"] for a in ctx.state["meta"]["avoid"]]
        assert "Extreme Upper Boundary Probe" in avoid_titles

        # Verify next meta.request brief includes "Extreme Upper Boundary Probe" in avoid / do-not-repeat section!
        meta_mod.request(ctx.state)
        next_brief = meta_mod.pending(ctx.state)
        assert isinstance(next_brief, str) and "Extreme Upper Boundary Probe" in next_brief


# ---------------------------------------------------------------------------
# 6. User Note Insertion, Bare-JSON Circuit Breaker, Panels & Determinism
# ---------------------------------------------------------------------------


class TestUserNoteCircuitBreakerPanelsAndDeterminism:
    def test_user_note_fifo_priority_no_budget_consumption_and_mention_parsing(self, tmp_path: Path) -> None:
        method, pkg = _load_evotrias()
        lineage_mod = pkg.lineage
        ctx = HarnessCtx(
            tmp_path / "user_note",
            {
                "lineage_root_number": 2,
                "max_concurrent_tasks": 2,
                "max_total_tasks": 2,  # Exact budget for 2 roots ONLY!
                "notes_enabled": False,
                "meta_evolve_enabled": False,
            },
        )
        [exp] = ctx.step_event(method, Started())
        assert isinstance(exp, Task)
        [r1, r2] = ctx.step_event(method, ctx.done_agent(exp, {"directions.json": {"directions": ["A", "B"]}}))
        assert isinstance(r1, Task) and isinstance(r2, Task)
        assert ctx.state["minted"] == 2  # Planned budget already 100% minted!

        # Inject two user Notes while both slots are busy -> queued FIFO without exceeding max_concurrent_tasks!
        assert ctx.step_event(method, Note("基于 c0001 尝试黄金分割搜索")) == []
        assert ctx.step_event(method, Note("尝试牛顿插值法")) == []
        assert ctx.state["minted"] == 2

        # Complete r1 (c0001) -> slot opens -> dequeues 1st Note FIFO ahead of finishing!
        [ev1] = ctx.step_event(method, ctx.done_agent(r1, {"solution.py": "r1"}))
        assert isinstance(ev1, Task)
        [u1_task] = ctx.step_event(method, ctx.done_script(ev1, {"fitness": 0.65}))
        assert isinstance(u1_task, Task)
        assert u1_task.tag == "user"
        assert ctx.state["minted"] == 2, "User Note MUST NOT consume max_total_tasks!"
        u1_cand = lineage_mod.get(ctx.state, u1_task.meta["cand"])
        assert u1_cand["parent"] == "c0001"
        assert "黄金分割搜索" in u1_task.brief

        # Complete r2 (c0002) -> dequeues 2nd Note FIFO!
        [ev2] = ctx.step_event(method, ctx.done_agent(r2, {"solution.py": "r2"}))
        assert isinstance(ev2, Task)
        [u2_task] = ctx.step_event(method, ctx.done_script(ev2, {"fitness": 0.45}))
        assert isinstance(u2_task, Task) and u2_task.tag == "user"
        assert ctx.state["minted"] == 2

        # Check evo-lineage panel carries "user" badge on user-inserted candidates
        latest_panels = {p["id"]: p for p in ctx.published_batches[-1]}
        lin_nodes = {n["id"]: n for n in latest_panels["evo-lineage"]["data"]["nodes"]}
        assert "user" in lin_nodes[u1_task.meta["cand"]]["badges"]

        # Drain u1 and u2 -> run finishes cleanly with Finish("budget_spent")
        [ev_u1] = ctx.step_event(method, ctx.done_agent(u1_task, {"solution.py": "u1"}))
        assert isinstance(ev_u1, Task)
        assert ctx.step_event(method, ctx.done_script(ev_u1, {"fitness": 0.95})) == []
        [ev_u2] = ctx.step_event(method, ctx.done_agent(u2_task, {"solution.py": "u2"}))
        assert isinstance(ev_u2, Task)
        [fin] = ctx.step_event(method, ctx.done_script(ev_u2, {"fitness": 0.70}))
        assert isinstance(fin, Finish) and fin.reason == "budget_spent"

    def test_bare_evaluator_circuit_breaker_and_resumed_reevaluate(self, tmp_path: Path) -> None:
        method, _ = _load_evotrias()
        ctx = HarnessCtx(
            tmp_path / "bare_cb",
            {
                "lineage_root_number": 1,
                "max_concurrent_tasks": 1,
                "max_total_tasks": 3,
                "notes_enabled": False,
                "meta_evolve_enabled": False,
            },
        )
        [exp] = ctx.step_event(method, Started())
        assert isinstance(exp, Task)
        [impl] = ctx.step_event(method, ctx.done_agent(exp, {"directions.json": {"directions": ["D"]}}))
        assert isinstance(impl, Task)

        # 2 bare outputs -> then 1 valid output WITH "fitness" MUST reset bare counter to 0!
        [ev1] = ctx.step_event(method, ctx.done_agent(impl, {"solution.py": "x"}))
        assert isinstance(ev1, Task)
        [dbg1] = ctx.step_event(method, ctx.done_script(ev1, {}))  # bare = 1
        assert isinstance(dbg1, Task)
        [ev2] = ctx.step_event(method, ctx.done_agent(dbg1, {"solution.py": "x"}))
        assert isinstance(ev2, Task)
        [dbg2] = ctx.step_event(method, ctx.done_script(ev2, {}))  # bare = 2
        assert isinstance(dbg2, Task)
        [ev3] = ctx.step_event(method, ctx.done_agent(dbg2, {"solution.py": "x"}))
        assert isinstance(ev3, Task)
        [next_impl] = ctx.step_event(method, ctx.done_script(ev3, {"fitness": 0.5}))  # valid -> bare reset to 0!
        assert ctx.state["bare"] == 0
        assert isinstance(next_impl, Task)

        # Now 5 consecutive bare outputs -> trips Attention circuit breaker!
        cur_code_task = next_impl
        for _i in range(4):
            [ev_b] = ctx.step_event(method, ctx.done_agent(cur_code_task, {"solution.py": "y"}))
            assert isinstance(ev_b, Task)
            [nxt_b] = ctx.step_event(method, ctx.done_script(ev_b, {"wrong_key": 1}))
            assert isinstance(nxt_b, Task)
            cur_code_task = nxt_b
        assert ctx.state["bare"] == 4

        [ev_5] = ctx.step_event(method, ctx.done_agent(cur_code_task, {"solution.py": "y5"}))
        assert isinstance(ev_5, Task)
        paused_cand_id = ev_5.meta["cand"]
        [attn] = ctx.step_event(method, ctx.done_script(ev_5, {}))
        assert isinstance(attn, Attention)
        assert ctx.state["bare"] == 0
        assert ctx.state["reevaluate"] == paused_cand_id

        # Resumed immediately re-evaluates the exact same candidate!
        [reeval_task] = ctx.step_event(method, Resumed(after=12.5))
        assert isinstance(reeval_task, Task)
        assert reeval_task.name == "evaluate"
        assert reeval_task.meta["cand"] == paused_cand_id

    def test_six_panels_zero_validator_issues_svg_rendering_and_throttled_headlines(self, tmp_path: Path) -> None:
        method, _ = _load_evotrias()
        ctx = HarnessCtx(
            tmp_path / "panels_check",
            {
                "lineage_root_number": 2,
                "max_concurrent_tasks": 2,
                "max_total_tasks": 6,
                "notes_enabled": True,
                "meta_evolve_enabled": True,
            },
        )
        [exp] = ctx.step_event(method, Started())
        assert isinstance(exp, Task)
        q: list[Task] = [
            t
            for t in ctx.step_event(method, ctx.done_agent(exp, {"directions.json": {"directions": ["D1", "D2"]}}))
            if isinstance(t, Task)
        ]

        scores = [0.40, 0.30, 0.30, 0.30, 0.75, 0.60]
        s_idx = 0
        while q:
            t = q.pop(0)
            if t.name == "notes":
                nxt = ctx.step_event(
                    method,
                    ctx.done_agent(
                        t,
                        {
                            "notes.json": {
                                "notes": [
                                    {
                                        "title": "Bisection Convergence Step",
                                        "lesson": "Halving search interval improved proximity to hidden secret.",
                                        "actionable_guidance": (
                                            "Continue narrowing interval around highest-scoring midpoint."
                                        ),
                                        "evidence_summary": "Fitness rose from 0.40 to 0.75 on candidate evaluation.",
                                        "confidence": 0.88,
                                    }
                                ]
                            }
                        },
                    ),
                )
                q.extend(x for x in nxt if isinstance(x, Task))
            elif t.name in ("implement", "debug"):
                [ev_t] = ctx.step_event(method, ctx.done_agent(t, {"solution.py": "code"}))
                assert isinstance(ev_t, Task)
                sc = scores[min(s_idx, len(scores) - 1)]
                s_idx += 1
                nxt = ctx.step_event(method, ctx.done_script(ev_t, {"fitness": sc}))
                q.extend(x for x in nxt if isinstance(x, Task))

        # Zero panel validation issues across EVERY single event of the entire run!
        assert ctx.validation_issues == []
        assert len(ctx.published_batches) >= 6

        final_panels = ctx.published_batches[-1]
        panel_ids = [p["id"] for p in final_panels]
        assert set(panel_ids) == {
            "evo-stats",
            "evo-progress",
            "evo-lineage",
            "evo-guidance",
            "evo-notes",
            "evo-attempts",
        }

        # Check pinned items in evo-stats
        pinned = charts.extract_pinned_stats(final_panels)
        assert len(pinned) >= 2

        # Render every panel to HTML and SVG panels via grove.plot.charts
        for panel in final_panels:
            html_card = charts.render_panel(panel)
            assert f'data-panel-id="{panel["id"]}"' in html_card
            if panel["type"] in ("progress", "lineage"):
                svg, _ = charts.render_panel_svg(panel)
                assert svg.startswith("<svg") and svg.endswith("</svg>")

        # Check throttled headlines: notified ONLY on new best (0.40 at completed=1, 0.75 at completed=5)
        # or completed % 5 == 0
        notified = [txt for txt, flag in ctx.headlines if flag]
        assert len(notified) == 2
        assert "0.4" in notified[0] and "0.75" in notified[1]

    def test_deterministic_seed_replay_produces_identical_state_and_tasks(self, tmp_path: Path) -> None:
        def run_simulation(run_root: Path, seed: int) -> tuple[dict[str, Any], list[dict[str, Any]]]:
            method, _ = _load_evotrias()
            ctx = HarnessCtx(
                run_root,
                {
                    "lineage_root_number": 2,
                    "max_concurrent_tasks": 2,
                    "max_total_tasks": 7,
                    "notes_enabled": False,
                    "meta_evolve_enabled": False,
                },
                seed=seed,
            )
            emitted_tasks: list[dict[str, Any]] = []
            [exp] = ctx.step_event(method, Started())
            assert isinstance(exp, Task)
            q = [
                t
                for t in ctx.step_event(method, ctx.done_agent(exp, {"directions.json": {"directions": ["X", "Y"]}}))
                if isinstance(t, Task)
            ]
            step_n = 0
            while q:
                t = q.pop(0)
                emitted_tasks.append({"name": t.name, "meta": dict(t.meta), "brief": t.brief})
                [ev_t] = ctx.step_event(method, ctx.done_agent(t, {"solution.py": f"v={step_n}"}))
                assert isinstance(ev_t, Task)
                step_n += 1
                val = round(0.3 + ((step_n * 37) % 60) / 100.0, 4)
                nxt = ctx.step_event(method, ctx.done_script(ev_t, {"fitness": val}))
                q.extend(x for x in nxt if isinstance(x, Task))
            return ctx.state, emitted_tasks

        state_a, tasks_a = run_simulation(tmp_path / "sim_a", seed=2026)
        state_b, tasks_b = run_simulation(tmp_path / "sim_b", seed=2026)
        # Strip run-root-specific absolute task dir prefix in cand["file"] before comparing state
        # (separators first: the path may mix both on Windows)
        for st in (state_a, state_b):
            for c in st["lineage"]["cands"].values():
                if isinstance(c.get("file"), str):
                    c["file"] = c["file"].replace("\\", "/")
                    if "/tasks/" in c["file"]:
                        c["file"] = "tasks/" + c["file"].split("/tasks/", 1)[1]
        for lst in (tasks_a, tasks_b):
            for item in lst:
                item["brief"] = (
                    item["brief"].replace("\\", "/")
                    .replace((tmp_path / "sim_a").as_posix(), "<ROOT>")
                    .replace((tmp_path / "sim_b").as_posix(), "<ROOT>")
                )
        assert state_a == state_b
        assert tasks_a == tasks_b

    def test_worktree_multi_parent_wiring_improved_anchor_bool_rejection_and_mod5_headline(
        self, tmp_path: Path
    ) -> None:
        method, pkg = _load_evotrias()
        flow_mod = pkg.flow
        meta_mod = pkg.meta
        lineage_mod = pkg.lineage

        # 1. Boolean fitness values MUST be rejected by objective score() check
        assert flow_mod.score({"fitness": True}) is None
        assert flow_mod.score({"fitness": False}) is None
        assert flow_mod.score({"fitness": "0.9"}) is None
        assert flow_mod.score({"fitness": 0.75}) == 0.75

        # 2. Worktree mode: verify workdir={"from": ..., "parents": [parent_task, *ref_tasks]} & mod-5 headline
        ctx = HarnessCtx(
            tmp_path / "wt_unit",
            {
                "use_worktree": True,
                "lineage_root_number": 2,
                "max_concurrent_tasks": 2,
                "max_total_tasks": 6,
                "notes_enabled": False,
                "meta_evolve_enabled": False,
            },
        )
        [exp] = ctx.step_event(method, Started())
        assert isinstance(exp, Task)
        [r1, r2] = ctx.step_event(method, ctx.done_agent(exp, {"directions.json": {"directions": ["W1", "W2"]}}))
        assert isinstance(r1, Task) and isinstance(r2, Task)
        assert list(r1.deliverables) == []
        assert dict(r1.workdir or {}) == {"from": "HEAD", "parents": ()}

        # Complete r1 (0.90) with nested metrics dict/list to prove recursive MappingProxyType thawing
        [ev1] = ctx.step_event(method, ctx.done_agent(r1))
        assert isinstance(ev1, Task) and ev1.cwd and ev1.cwd.startswith("task:")
        assert ctx.step_event(
            method,
            ctx.done_script(ev1, {"fitness": 0.90, "metrics": {"nested": {"step": 1, "tags": ["fast", "exact"]}}}),
        ) == []

        # Complete r2 (0.60) -> barrier clears -> mints c0003 & c0004 with workdir from parent task!
        [ev2] = ctx.step_event(method, ctx.done_agent(r2))
        assert isinstance(ev2, Task)
        evo_tasks = ctx.step_event(method, ctx.done_script(ev2, {"fitness": 0.60}))
        assert len(evo_tasks) == 2

        # Drain c0003 (0.50), c0004 (0.50), and c0005 (0.50 -> completed == 5 triggers mod-5 headline!)
        q = [t for t in evo_tasks if isinstance(t, Task)]
        while ctx.state["completed"] < 5 and q:
            ti = q.pop(0)
            assert ti.workdir is not None and str(ti.workdir["from"]).startswith("task:")
            [te] = ctx.step_event(method, ctx.done_agent(ti))
            assert isinstance(te, Task)
            more = ctx.step_event(method, ctx.done_script(te, {"fitness": 0.50}))
            q.extend(x for x in more if isinstance(x, Task))

        assert any("Progress 5/6" in txt and flag for txt, flag in ctx.headlines)

        # 3. Verify improved_anchor outcome on meta-guidance
        # (improves over anchor 0.50 -> 0.70 while global best is 0.90)
        st_meta: dict[str, Any] = {
            "lineage": lineage_mod.empty(),
            "meta": meta_mod.empty(),
            "best_fitness": 0.50,
        }
        base_c = lineage_mod.open(st_meta, "planned", root=True, parent=None, refs=[], direction="B", attempts=10)
        lineage_mod.attempt(st_meta, base_c, fitness=0.50)
        lineage_mod.finish(st_meta, base_c, outcome="success")
        meta_mod.request(st_meta)
        assert meta_mod.commit(
            st_meta,
            {
                "guidances": [
                    {
                        "title": "Anchor Step Improvement",
                        "strategy_type": "step_tuning",
                        "diagnosis": "Stuck at 0.50 plateau across base root.",
                        "actionable_plan": "Refine local step factor around anchor candidate.",
                        "max_uses": 1,
                    }
                ]
            },
        )
        g_assigned = meta_mod.assign(st_meta)
        assert g_assigned is not None
        # Concurrent sibling raises global best to 0.90 before guided candidate finishes at 0.70 (> anchor 0.50)
        sib = lineage_mod.open(st_meta, "planned", parent="c0001", refs=[], direction=None, attempts=3)
        lineage_mod.attempt(st_meta, sib, fitness=0.90)
        lineage_mod.finish(st_meta, sib, outcome="success")
        st_meta["best_fitness"] = 0.90

        guided_c = lineage_mod.open(
            st_meta, "planned", parent="c0001", refs=[], direction=None, attempts=3, guidance=g_assigned
        )
        lineage_mod.attempt(st_meta, guided_c, fitness=0.70)
        lineage_mod.finish(st_meta, guided_c, outcome="success")
        meta_mod.observe_candidate(st_meta, guided_c)
        assert st_meta["meta"]["items"][0]["outcome"] == "improved_anchor"
        assert st_meta["meta"]["avoid"] == []


# ---------------------------------------------------------------------------
# 7. Real RuntimeEngine End-to-End Integration Tests (Single-File & Worktree)
# ---------------------------------------------------------------------------


def _drive_runtime_to_finish(
    engine: RuntimeEngine,
    proj: Path,
    run_id: str,
    agent_handler: Any,
    *,
    max_ticks: int = 80,
) -> dict[str, Any]:
    """Drive RuntimeEngine's real Reconcile -> Deliver -> Launch loop until finished."""
    run_dir = proj / ".grove" / "runs" / run_id
    for _ in range(max_ticks):
        step = engine.next_step(run_id)
        if step["status"] in ("finished", "stopped", "failed", "attention"):
            return step
        for disp in step["dispatch"]:
            agent_handler(engine, run_id, run_dir, disp)
        if step["spawn_waiter"]:
            engine.wait_for_change(run_id, seconds=5.0)
        elif not step["dispatch"]:
            time.sleep(0.05)
    raise AssertionError(f"Run {run_id} did not reach terminal status within {max_ticks} ticks")


class TestNodeNames:
    def test_node_name_says_what_the_candidate_was_minted_for(self) -> None:
        _, pkg = _load_evotrias()
        name = pkg.lineage._node_name
        # A user's note, then the meta-guidance being carried out
        assert name({"id": "c0001", "tag": "user", "direction": "把二次项调大"}) == "人工指定：把二次项调大"
        assert name({"id": "c0001", "tag": "user"}) == "人工指定"
        guided = {
            "id": "c0002", "tag": "planned", "parent": "c0001",
            "guidance": {"id": "g1", "title": "修复 NaN 并稳定二阶系数"},
        }
        assert name(guided) == "修复 NaN 并稳定二阶系数"
        # A root opens a lineage on a direction; the default one is not worth repeating
        assert name({"id": "c0001", "tag": "planned", "parent": None, "direction": "自由探索"}) == "起点候选"
        assert name(
            {"id": "c0001", "tag": "planned", "parent": None, "direction": "先保证稳定再提速"}
        ) == "起点 · 先保证稳定再提速"
        # A variant of a parent: its own lineage, or borrowing from another one
        cands = {"c0001": {"lane": "c0001"}, "c0003": {"lane": "c0003"}, "c0004": {"lane": "c0003"}}
        child = {"id": "c0005", "tag": "planned", "parent": "c0003", "lane": "c0003", "gen": 1, "refs": ["c0004"]}
        assert name(child, cands) == "谱系内变异 · 第 2 代"
        assert name({**child, "refs": ["c0001", "c0004"]}, cands) == "跨谱系借鉴 · 第 2 代"
        assert name({**child, "refs": ["c0009"]}, cands) == "谱系内变异 · 第 2 代"


class TestRuntimeEngineEndToEnd:
    def test_single_file_e2e_with_real_number_guessing_evaluator(self, tmp_path: Path) -> None:
        proj = tmp_path / "num_guess_proj"
        proj.mkdir()
        shutil.copy2(NUMBER_GUESSING_DIR / "evaluator.py", proj / "evaluator.py")
        shutil.copy2(NUMBER_GUESSING_DIR / "initial_program.py", proj / "initial_program.py")
        (proj / "grove.yml").write_text(
            "method: evotrias\n"
            "run:\n"
            "  max_parallel: 3\n"
            "  seed: 42\n"
            "inputs:\n"
            "  goal: Guess secret integer in [1, 100000]\n"
            f'  evaluator: ["{PY_YAML}", "evaluator.py", "--artifact", "$ARTIFACT", "--out", "$OUTPUT_JSON"]\n'
            "  artifact: guess.py\n"
            "  initial_program: initial_program.py\n"
            "  max_total_tasks: 4\n"
            "  lineage_root_number: 2\n"
            "  max_concurrent_tasks: 2\n",
            encoding="utf-8",
        )

        engine = RuntimeEngine(proj)
        started = engine.start_or_resume()
        run_id = started["run_id"]

        guesses = [50000, -999, 42000, 42400, 42424, 42420]
        g_idx = [0]

        def handle_agent(eng: RuntimeEngine, rid: str, rdir: Path, disp: Mapping[str, Any]) -> None:
            tid = disp["task_id"]
            role = disp["role"]
            tdir = rdir / "tasks" / tid
            if role == "explorer":
                (tdir / "directions.json").write_text(
                    json.dumps({"directions": ["Lower binary probe", "Midpoint refinement"]}),
                    encoding="utf-8",
                )
                eng.complete_task(rid, tid, disp["dispatch"], status="ok", summary="2 directions")
            elif role == "executor":
                val = guesses[min(g_idx[0], len(guesses) - 1)]
                g_idx[0] += 1
                (tdir / "guess.py").write_text(f"def guess() -> int:\n    return {val}\n", encoding="utf-8")
                eng.complete_task(rid, tid, disp["dispatch"], status="ok", summary=f"guess={val}")
            elif role == "notes_writer":
                payload = {
                    "notes": [
                        {
                            "title": "Narrow Around 42424 Target",
                            "lesson": "Values near 42400 dramatically reduced absolute distance metric.",
                            "actionable_guidance": (
                                "Refine integer guesses within [42400, 42450] and avoid negative ints."
                            ),
                            "evidence_summary": "Invalid -999 repaired cleanly and 42424 hit fitness 1.0.",
                            "confidence": 0.95,
                        }
                    ]
                }
                (tdir / "notes.json").write_text(json.dumps(payload), encoding="utf-8")
                eng.complete_task(rid, tid, disp["dispatch"], status="ok", summary="distilled note")
            elif role == "meta_writer":
                payload = {
                    "guidances": [
                        {
                            "title": "Fine Local Step",
                            "strategy_type": "local_refinement",
                            "diagnosis": "Approaching exact target integer.",
                            "actionable_plan": "Test step delta +/- 4 around current best integer.",
                            "max_uses": 2,
                        }
                    ]
                }
                (tdir / "meta.json").write_text(json.dumps(payload), encoding="utf-8")
                eng.complete_task(rid, tid, disp["dispatch"], status="ok", summary="wrote meta")

        final = _drive_runtime_to_finish(engine, proj, run_id, handle_agent)
        assert final["status"] == "finished"
        assert final["finished"]["reason"] == "budget_spent"

        st = engine.get_status(run_id)
        assert st["state"]["best_fitness"] == pytest.approx(1.0)
        assert st["state"]["completed"] == 4

        run_dir = proj / ".grove" / "runs" / run_id
        views = json.loads((run_dir / "views.json").read_text(encoding="utf-8"))
        assert views["issues"] == []
        assert len(views["panels"]) == 6
        assert (run_dir / "run-page.html").is_file()

    def test_worktree_git_dag_e2e_with_debug_branching_and_protected_evaluator(self, tmp_path: Path) -> None:
        proj = tmp_path / "wt_git_proj"
        proj.mkdir()
        subprocess.run(["git", "init"], cwd=proj, check=True, capture_output=True)
        subprocess.run(["git", "config", "user.email", "test@grove.local"], cwd=proj, check=True, capture_output=True)
        subprocess.run(["git", "config", "user.name", "Grove Test"], cwd=proj, check=True, capture_output=True)

        (proj / "pkg").mkdir()
        (proj / "pkg" / "__init__.py").write_text("", encoding="utf-8")
        (proj / "pkg" / "solver.py").write_text("def compute() -> int:\n    return 10\n", encoding="utf-8")
        (proj / "eval_repo.py").write_text(
            "import argparse, json, sys\n"
            "from pkg.solver import compute\n"
            "p = argparse.ArgumentParser()\n"
            "p.add_argument('--out', required=True)\n"
            "args = p.parse_args()\n"
            "v = compute()\n"
            "if v < 0:\n"
            "    json.dump({'fitness': None, 'error': 'negative value'}, open(args.out, 'w'))\n"
            "    sys.exit(1)\n"
            "json.dump({'fitness': float(v), 'metrics': {'v': v}}, open(args.out, 'w'))\n",
            encoding="utf-8",
        )
        subprocess.run(["git", "add", "."], cwd=proj, check=True, capture_output=True)
        subprocess.run(["git", "commit", "-m", "initial commit"], cwd=proj, check=True, capture_output=True)

        (proj / "grove.yml").write_text(
            "method: evotrias\n"
            "run:\n"
            "  max_parallel: 2\n"
            "  seed: 7\n"
            "  workspace:\n"
            "    protected_paths: ['eval_repo.py']\n"
            "inputs:\n"
            "  goal: Maximize pkg.solver.compute()\n"
            f'  evaluator: ["{PY_YAML}", "eval_repo.py", "--out", "$OUTPUT_JSON"]\n'
            "  artifact: pkg/solver.py\n"
            "  use_worktree: true\n"
            "  max_total_tasks: 3\n"
            "  lineage_root_number: 1\n"
            "  max_concurrent_tasks: 1\n"
            "  notes_enabled: false\n"
            "  meta_evolve_enabled: false\n",
            encoding="utf-8",
        )

        engine = RuntimeEngine(proj)
        run_id = engine.start_or_resume()["run_id"]
        seq_vals = [25, -5, 60, 120]
        idx_box = [0]

        def handle_wt_agent(eng: RuntimeEngine, rid: str, rdir: Path, disp: Mapping[str, Any]) -> None:
            tid = disp["task_id"]
            role = disp["role"]
            tdir = rdir / "tasks" / tid
            if role == "explorer":
                (tdir / "directions.json").write_text('{"directions": ["Scale return value"]}', encoding="utf-8")
                eng.complete_task(rid, tid, disp["dispatch"], status="ok", summary="1 direction")
            elif role == "executor":
                wt_dir = proj / ".grove" / "wt" / rid / tid
                assert wt_dir.is_dir(), f"Expected isolated Git worktree at {wt_dir}"
                v = seq_vals[min(idx_box[0], len(seq_vals) - 1)]
                idx_box[0] += 1
                (wt_dir / "pkg" / "solver.py").write_text(
                    f"def compute() -> int:\n    return {v}\n",
                    encoding="utf-8",
                )
                eng.complete_task(rid, tid, disp["dispatch"], status="ok", summary=f"compute()->{v}")

        final = _drive_runtime_to_finish(engine, proj, run_id, handle_wt_agent)
        assert final["status"] == "finished"
        st = engine.get_status(run_id)
        assert st["state"]["best_fitness"] == pytest.approx(120.0)
        assert st["state"]["lineage"]["cands"]["c0002"]["outcome"] == "repaired"

        # Verify permanent Git DAG refs were recorded under refs/grove/<run_id>/ without touching HEAD!
        refs_proc = subprocess.run(
            ["git", "for-each-ref", f"refs/grove/{run_id}/"],
            cwd=proj,
            check=True,
            capture_output=True,
            text=True,
        )
        assert f"refs/grove/{run_id}/" in refs_proc.stdout
        # Original repository working tree pkg/solver.py remains untouched ("return 10")
        assert "return 10" in (proj / "pkg" / "solver.py").read_text(encoding="utf-8")


# ---------------------------------------------------------------------------
# 9. WP10: the start point as the baseline, what each node measured, progress in the method's own units
# ---------------------------------------------------------------------------

# What the prepare task brings under the research contract
_EVO_PREPARED: dict[str, Any] = {
    "root": "a" * 40,
    "limits": {"max_proposals": 4, "max_concurrent_workers": 1},
    "research_body": "Find a better model.",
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
    "baseline_std": {},
    "baseline_run_dir": "",
    "baseline_files": [],
    "fixed": ["evaluator.py"],
}


# The inputs a run under the research contract is given
_EVO_RESEARCH: dict[str, Any] = {
    "evaluator": ["python", "evaluator.py", "{output_dir}"],
    "max_total_tasks": 6,
    "research": "research.md",
    "spec": "research_spec.json",
    "baseline_dir": "baseline",
}


def _evo_data(ctx: HarnessCtx, panel_id: str) -> dict[str, Any]:
    return {panel["id"]: panel["data"] for panel in ctx.published_batches[-1]}[panel_id]


def _evo_items(ctx: HarnessCtx) -> dict[str, Any]:
    return {item["id"]: item for item in _evo_data(ctx, "evo-stats")["items"]}


def _evo_nodes(ctx: HarnessCtx) -> dict[str, Any]:
    return {node["id"]: node for node in _evo_data(ctx, "evo-lineage")["nodes"]}


def _evo_readings(node: Mapping[str, Any]) -> list[tuple[str, float, str]]:
    return [(metric["id"], metric["value"], metric["direction"]) for metric in node.get("metrics", [])]


def _evo_at_work(ctx: HarnessCtx, method: Any, first: Task) -> tuple[Task, Task]:
    """From the first task of a started search to its first two candidates being implemented."""
    if first.name == "prepare":
        [explore] = ctx.step_event(method, ctx.done_script(first, _EVO_PREPARED))
    else:
        explore = first
    first_cand, second_cand, *_ = ctx.step_event(
        method, ctx.done_agent(explore, {"directions.json": {"directions": ["Dir-A", "Dir-B", "Dir-C"]}})
    )
    return first_cand, second_cand


def _evo_scored(ctx: HarnessCtx, method: Any, implement: Task, output: Mapping[str, Any]) -> list[Action]:
    """Take one candidate through its evaluation."""
    [evaluate] = ctx.step_event(method, ctx.done_agent(implement, {"solution.py": "x=1"}))
    assert evaluate.name == "evaluate"
    return ctx.step_event(method, ctx.done_script(evaluate, dict(output)))


class TestEvoTriasStartPointFactsAndProgress:
    def test_the_start_point_is_reported_as_the_baseline(self, tmp_path: Path) -> None:
        method, _pkg = _load_evotrias()
        # Under the research contract the prepare task brings what was measured of the starting code
        research = HarnessCtx(tmp_path / "r", _EVO_RESEARCH)
        [prep] = research.step_event(method, Started())
        assert prep.name == "prepare" and research.baselines == []
        research.step_event(method, research.done_script(prep, _EVO_PREPARED))
        assert research.baselines == [("基线：起始代码", {"fitness": 0.6, "latency_ms": 2.0}, "t-0001")]
        # In the light mode there is no start point, so nothing is ever reported as one
        light = HarnessCtx(tmp_path / "light", {"max_total_tasks": 6})
        (first, _) = _evo_at_work(light, method, light.step_event(method, Started())[0])
        _evo_scored(light, method, first, {"fitness": 0.4})
        assert light.baselines == []

    def test_nodes_carry_what_they_measured(self, tmp_path: Path) -> None:
        method, _pkg = _load_evotrias()
        light = HarnessCtx(tmp_path / "light", {"max_total_tasks": 6})
        (first, second) = _evo_at_work(light, method, light.step_event(method, Started())[0])
        # Before a score a candidate says nothing
        assert "metrics" not in _evo_nodes(light)["c0001"] and "metrics" not in _evo_nodes(light)["c0002"]
        _evo_scored(light, method, first, {"fitness": 0.4})
        # The light mode gives a direction to the score alone
        assert _evo_readings(_evo_nodes(light)["c0001"]) == [("fitness", 0.4, "max")]
        assert "metrics" not in _evo_nodes(light)[second.meta["cand"]]
        # Under the research contract every metric the spec gives a direction to is read, converted where due
        research = HarnessCtx(tmp_path / "r", _EVO_RESEARCH)
        (first, _second) = _evo_at_work(research, method, research.step_event(method, Started())[0])
        _evo_scored(research, method, first, {"metrics": {"primary": {"fitness": 0.7, "latency_us": 1500}}})
        measured = _evo_nodes(research)["c0001"]
        assert _evo_readings(measured) == [("fitness", 0.7, "max"), ("latency_ms", 1.5, "min")]
        assert measured["metrics"][1]["label"] == "latency_ms（由 latency_us 换算）"

    def test_progress_is_counted_in_the_methods_own_units(self, tmp_path: Path) -> None:
        method, _pkg = _load_evotrias()
        light = HarnessCtx(tmp_path / "light", {"max_total_tasks": 6})
        (first, _) = _evo_at_work(light, method, light.step_event(method, Started())[0])
        items = _evo_items(light)
        progress = items["candidate_progress"]
        assert (progress["progress"], progress["value"], progress["total"], progress["unit"]) == (
            True,
            0,
            6,
            "个候选",
        )
        assert "任务" not in json.dumps(items, ensure_ascii=False)
        # The best is declared the best; in the light mode it is the first score's
        assert items["best_fitness"]["best"] is True and items["best_fitness"]["value"] == "—"
        assert items["best_fitness"]["compare"] == "等待首个有效评分"
        _evo_scored(light, method, first, {"fitness": 0.4})
        items = _evo_items(light)
        assert (items["best_fitness"]["value"], items["best_fitness"]["compare"]) == (0.4, "最优候选 c0001")
        assert (items["candidate_progress"]["value"], items["candidate_progress"]["total"]) == (1, 6)
        # Under the research contract the baseline holds the best until a candidate passes it
        research = HarnessCtx(tmp_path / "r", _EVO_RESEARCH)
        (first, second) = _evo_at_work(research, method, research.step_event(method, Started())[0])
        items = _evo_items(research)
        assert items["best_fitness"]["value"] == "—" and items["best_fitness"]["compare"] == "尚无候选超过基线"
        assert (items["candidate_progress"]["value"], items["candidate_progress"]["total"]) == (0, 4)
        _evo_scored(research, method, first, {"metrics": {"primary": {"fitness": 0.55}}})
        items = _evo_items(research)
        assert items["best_fitness"]["value"] == "—" and items["best_fitness"]["compare"] == "尚无候选超过基线"
        _evo_scored(research, method, second, {"metrics": {"primary": {"fitness": 0.7}}})
        items = _evo_items(research)
        assert (items["best_fitness"]["value"], items["best_fitness"]["compare"]) == (0.7, "最优候选 c0002")

    def test_a_min_run_shows_what_was_measured_and_calls_the_lower_score_the_best(self, tmp_path: Path) -> None:
        method, _pkg = _load_evotrias()
        # The method keeps its scores sign-turned, so that bigger is always better in its own state; what the
        # panels say is what the evaluation reported, and the lower one is called the best
        light = HarnessCtx(tmp_path / "light", {"max_total_tasks": 6, "score_key": "r2", "direction": "min"})
        (first, second) = _evo_at_work(light, method, light.step_event(method, Started())[0])
        _evo_scored(light, method, first, {"r2": 0.3})
        _evo_scored(light, method, second, {"r2": 0.2})
        nodes = _evo_nodes(light)
        assert _evo_readings(nodes["c0001"]) == [("r2", 0.3, "min")]
        assert _evo_readings(nodes["c0002"]) == [("r2", 0.2, "min")]
        best = _evo_items(light)["best_fitness"]
        assert (best["value"], best["metric"], best["compare"]) == (0.2, "r2", "最优候选 c0002")
        # The method's own chart, table, badge and closing sentence say the same
        progress = _evo_data(light, "evo-progress")
        assert (progress["y"]["label"], progress["y"]["direction"]) == ("r2", "min")
        assert progress["series"][0]["points"] == [[1, 0.3], [2, 0.2]]
        assert progress["attempts"] == [[1, 0.3], [2, 0.2]]
        assert nodes["c0002"]["badges"] == ["0.2"]
        attempts = _evo_data(light, "evo-attempts")
        assert attempts["direction"] == "min"
        scores = {row[0]: row[5] for row in attempts["rows"]}
        assert (scores["c0001"], scores["c0002"]) == (0.3, 0.2)
        closing = sys.modules[f"{_pkg.__name__}.lineage"].summary(light.state)
        assert "历史最优 0.2 (c0002" in closing
        # Under the research contract a candidate worse than the baseline does not take the best from it
        research = HarnessCtx(tmp_path / "r", _EVO_RESEARCH)
        [prep] = research.step_event(method, Started())
        prepared = {
            **_EVO_PREPARED,
            "spec": {**_EVO_PREPARED["spec"], "directions": {"fitness": "min", "latency_ms": "min"}},
            "baseline": {"selected_runs": [1], "primary": {"fitness": 0.6, "latency_ms": 2.0}, "auxiliary": {}},
        }
        [explore] = research.step_event(method, research.done_script(prep, prepared))
        (first, second) = _evo_at_work(research, method, explore)
        _evo_scored(research, method, first, {"metrics": {"primary": {"fitness": 0.7}}})
        assert _evo_readings(_evo_nodes(research)["c0001"]) == [("fitness", 0.7, "min")]
        best = _evo_items(research)["best_fitness"]
        assert (best["value"], best["compare"]) == ("—", "尚无候选超过基线")
        _evo_scored(research, method, second, {"metrics": {"primary": {"fitness": 0.55}}})
        assert _evo_readings(_evo_nodes(research)["c0002"]) == [("fitness", 0.55, "min")]
        best = _evo_items(research)["best_fitness"]
        assert (best["value"], best["compare"]) == (0.55, "最优候选 c0002")
