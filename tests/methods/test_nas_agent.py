"""Red-Green-Refactor TDD test suite for ``methods/nas_agent`` and ``examples/nas-agent``.

Covers:
1. Manifest schema validation (`method.yml`), AST stdlib+`grove.api` plugin purity, and host-neutral
   `agents/*.md` compilation (`install_host`).
2. 2D non-dominated Pareto frontier math (`pareto.py`) across all 4 objective direction pairs, ties,
   non-finite values, infeasible filtering, and quality normalization.
3. Structural attribution memory (`memory.py`) recording `reflection.json`, motif statistics, commit-diff
   credit assignment, and malformed/failed fallback synthesis.
4. Multi-agent pipeline state machine (`NasAgent` in `flow.py`):
   - `architect` -> `coder` (isolated Git worktree from `"HEAD"` or `task:<base_coder_task>`) -> `probe`
     (with mandatory `watch` OOM/NaN/NCCL `abort_regex` + `idle_timeout`) -> hardware constraint & proxy gate
     -> non-blocking async `train` + `reflector`.
   - `probe` `matched_abort` (NaN/OOM) & invalid output -> `coder` debug repair loop
     (`workdir={"from": "task:<last_coder_task>", "parents": [last_coder_task]}`) & retry exhaustion.
   - Probe-only mode (`train_cmd=[]`), malformed `proposal.json` graceful fallback, `architect` failure retry,
     user `Note` steering, and deterministic seed replay.
   - Async `train` non-blocking next `architect` round + clean drain barrier waiting for all in-flight
     pipeline stages, `train` jobs, and `reflector` tasks.
5. 5 Web panels (`nas-stats`, `nas-progress`, `nas-pareto`, `nas-lineage`, `nas-table`) validated with
   0 `PanelValidator` issues on every transition (including `<1` 2D point guard on `nas-pareto` and
   `constraint` rendering) + SVG rendering.
6. Real `RuntimeEngine` + real Git worktree + GPU token resource queuing E2E execution on `examples/nas-agent/`.
"""

from __future__ import annotations

import ast
import importlib.util
import json
import os
import random
import shutil
import signal
import subprocess
import sys
import time
import xml.etree.ElementTree as ET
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
from grove.runtime.loader import load_method, parse_method_manifest
from grove.runtime.run import RuntimeEngine
from grove.spec import FailReason, HostName, NotesPolicy, RunStatus, TaskKind, TaskStatus
from grove.web.nodes import node_facts

REPO_ROOT = Path(__file__).resolve().parents[2]

# The current interpreter as it can be written into a double-quoted YAML scalar: a Windows path
# holds backslashes, which YAML reads as escape sequences there.
PY_YAML = sys.executable.replace("\\", "/")
NAS_METHOD_DIR = REPO_ROOT / "methods" / "nas_agent"
NAS_EXAMPLE_DIR = REPO_ROOT / "examples" / "nas-agent"


@pytest.fixture(autouse=True)
def _isolated_grove_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Any:
    """Hermetically isolate GROVE_HOME for every test and reap any detached web server."""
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


def _load_nas_submodule(module_name: str) -> Any:
    """Load a helper module from `methods/nas_agent` via `load_method`'s dynamic package."""
    loaded = load_method(REPO_ROOT, "nas_agent")
    pkg_name = loaded.method_cls.__module__.rsplit(".", 1)[0]
    full_name = f"{pkg_name}.{module_name}"
    if full_name in sys.modules:
        return sys.modules[full_name]
    spec = importlib.util.spec_from_file_location(full_name, NAS_METHOD_DIR / f"{module_name}.py")
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    mod.__package__ = pkg_name
    sys.modules[full_name] = mod
    spec.loader.exec_module(mod)
    return mod


# ---------------------------------------------------------------------------
# Lightweight Deterministic Context Harness for Pure State-Machine Tests
# ---------------------------------------------------------------------------


class _HarnessTaskQuery(TaskQueryProtocol):
    def __init__(self) -> None:
        self._tasks: dict[str, TaskView] = {}

    def register(self, view: TaskView) -> None:
        self._tasks[view.id] = view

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


class _HarnessCommitQuery(CommitQueryProtocol):
    def __init__(self) -> None:
        self._commits: dict[str, CommitInfo] = {}

    def put(self, task_id: str, info: CommitInfo) -> None:
        self._commits[task_id] = info

    def get(self, task_id: str) -> CommitInfo | None:
        return self._commits.get(task_id)


class _HarnessDriver:
    """Drives `NasAgent.on_event` synchronously while validating every `ctx.publish` call."""

    def __init__(
        self,
        tmp_path: Path,
        *,
        overrides: Mapping[str, Any] | None = None,
        seed: int = 42,
    ) -> None:
        self.loaded = load_method(REPO_ROOT, "nas_agent")
        self.method = self.loaded.method_cls()
        raw_inputs: dict[str, Any] = {
            "goal": "Optimize TinyNet 2D Pareto front (accuracy up, params down)",
            "probe_cmd": ["python3", "scripts/probe.py", "--out", "$OUTPUT_JSON"],
            "train_cmd": ["python3", "scripts/train.py", "--out", "$OUTPUT_JSON"],
            # The pipeline tests start at the first proposal; the baseline is the subject of TestBaselineAndTargets
            "calibrate_baseline": False,
            **(dict(overrides or {})),
        }
        self.inputs = self.loaded.validate_inputs(raw_inputs)
        self.state: dict[str, Any] = {}
        self.run_dir = tmp_path / "harness_run"
        self.run_dir.mkdir(parents=True, exist_ok=True)
        self.paths = RunPaths(
            run_dir=self.run_dir,
            work_dir=self.run_dir / "work",
            method_dir=NAS_METHOD_DIR,
            project_dir=tmp_path,
        )
        self.tasks = _HarnessTaskQuery()
        self.commits = _HarnessCommitQuery()
        self.validator = PanelValidator()
        self.latest_panels: list[dict[str, Any]] = []
        self.headlines: list[tuple[str, bool]] = []
        self.logs: list[str] = []
        # What the method asked the runtime to record as the run's baseline: (label, metrics, task_id)
        self.baselines: list[tuple[str | None, dict[str, Any], str | None]] = []
        self._seed = seed
        self._seq = 0
        self._task_seq = 0
        self.scheduled: dict[str, tuple[Task, TaskView]] = {}

    def step(self, event: Event) -> list[tuple[str | None, Action]]:
        self._seq += 1
        if isinstance(event, (TaskDone, TaskFailed)):
            done_status = TaskStatus.DONE if isinstance(event, TaskDone) else TaskStatus.FAILED
            prev = self.tasks.get(event.task.id) or event.task
            updated_view = TaskView(
                id=prev.id,
                name=prev.name,
                kind=prev.kind,
                status=done_status,
                dir=prev.dir,
                role=prev.role,
                tag=prev.tag,
                meta=prev.meta,
                dispatch=max(1, prev.dispatch),
                parent_task_id=prev.parent_task_id,
                ref_task_ids=prev.ref_task_ids,
            )
            self.tasks.register(updated_view)
            if event.commit is not None:
                self.commits.put(event.task.id, event.commit)

        driver = self

        class _Ctx(ContextProtocol):
            def __init__(self) -> None:
                self.state = driver.state
                self.inputs = MappingProxyType(dict(driver.inputs))
                self.env = MappingProxyType({})
                self.paths = driver.paths
                self.tasks = driver.tasks
                self.commits = driver.commits
                self.rng = random.Random(f"{driver._seed}:{driver._seq}")

            def publish(self, panels: Sequence[Mapping[str, Any]]) -> list[Any]:
                valid, issues = driver.validator.validate_panels(panels)
                assert issues == [], f"PanelValidator found issues on seq #{driver._seq}: {issues}"
                driver.latest_panels = valid
                return issues

            def headline(self, text: str, notify: bool = False) -> None:
                driver.headlines.append((text, notify))

            def log(self, text: str) -> None:
                driver.logs.append(text)

            def set_baseline(self, label: Any, metrics: Any, task_id: Any = None) -> None:
                # The runtime records it in baseline.json; here it is only remembered
                driver.baselines.append((label, json.loads(json.dumps(dict(metrics))), task_id))

        ctx = _Ctx()
        actions = self.method.on_event(ctx, event)
        # Ensure state is 100% pure JSON-serializable on every single transition
        roundtrip = json.loads(json.dumps(self.state))
        self.state = roundtrip

        minted_out: list[tuple[str | None, Action]] = []
        for act in actions:
            if isinstance(act, Task):
                self._task_seq += 1
                tid = f"t-{self._task_seq:04d}"
                tdir = self.run_dir / "tasks" / tid
                tdir.mkdir(parents=True, exist_ok=True)
                parent_tid: str | None = None
                refs: tuple[str, ...] = ()
                if act.workdir is not None:
                    fr = str(act.workdir.get("from", "HEAD"))
                    if fr.startswith("task:"):
                        parent_tid = fr[len("task:") :]
                    refs = tuple(act.workdir.get("parents", ()))
                tv = TaskView(
                    id=tid,
                    name=act.name,
                    kind=act.kind,
                    status=TaskStatus.RUNNING,
                    dir=tdir,
                    role=act.role,
                    tag=act.tag,
                    meta=act.meta,
                    dispatch=1,
                    parent_task_id=parent_tid,
                    ref_task_ids=refs,
                )
                self.tasks.register(tv)
                self.scheduled[tid] = (act, tv)
                minted_out.append((tid, act))
            else:
                if isinstance(act, Finish):
                    self.method.on_finish(ctx, act.reason)
                minted_out.append((None, act))
        return minted_out

    def complete_agent(
        self,
        tid: str,
        *,
        deliverables: Mapping[str, Any] | None = None,
        raw_files: Mapping[str, str] | None = None,
        summary: str = "done",
        commit: CommitInfo | None = None,
    ) -> list[tuple[str | None, Action]]:
        _, tv = self.scheduled[tid]
        for rel, payload in (deliverables or {}).items():
            target = tv.dir / rel
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
        for rel, raw_txt in (raw_files or {}).items():
            target = tv.dir / rel
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(raw_txt, encoding="utf-8")
        return self.step(TaskDone(task=tv, summary=summary, commit=commit, duration=1.2))

    def complete_script(
        self,
        tid: str,
        *,
        output_json: Mapping[str, Any],
        exit_code: int = 0,
    ) -> list[tuple[str | None, Action]]:
        _, tv = self.scheduled[tid]
        return self.step(TaskDone(task=tv, output_json=output_json, exit_code=exit_code, duration=0.5))

    def fail_task(
        self,
        tid: str,
        *,
        reason: FailReason,
        message: str = "",
        matched_line: str | None = None,
        output_json: Mapping[str, Any] | None = None,
        exit_code: int | None = 1,
    ) -> list[tuple[str | None, Action]]:
        _, tv = self.scheduled[tid]
        err = TaskError(reason=reason, message=message, matched_line=matched_line)
        return self.step(
            TaskFailed(
                task=tv,
                error=err,
                output_json=output_json or {},
                exit_code=exit_code,
                duration=0.4,
            )
        )


# ---------------------------------------------------------------------------
# 1. Manifest, AST Plugin Purity & Cross-Host Agent Compilation
# ---------------------------------------------------------------------------


class TestManifestPurityAndHostInstall:
    def test_method_yml_schema_and_all_inputs(self) -> None:
        manifest = parse_method_manifest(NAS_METHOD_DIR)
        assert manifest["name"] == "nas_agent"
        assert manifest["spec"] == "3.2"
        assert manifest["notes"] == NotesPolicy.ACCEPT
        assert manifest["entry"] == "flow.py:NasAgent"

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
            "probe_cmd",
            "train_cmd",
            "max_architectures",
            "max_concurrent",
            "max_train_inflight",
            "max_coder_retries",
            "max_params",
            "max_latency_ms",
            "proxy_threshold",
            "probe_resources",
            "train_resources",
            "probe_timeout",
            "train_timeout",
            "idle_timeout",
            "primary_metric",
            "primary_direction",
            "secondary_metric",
            "secondary_direction",
            "calibrate_baseline",
            "primary_must_hold",
            "secondary_target_ratio",
            "train_output_regex",
            "probe_metrics_regex",
            "train_metrics_regex",
            "reflect_mode",
        }
        assert set(manifest["inputs_schema"].keys()) == expected_inputs

        loaded = load_method(REPO_ROOT, "nas_agent")
        zero_cfg = loaded.validate_inputs({})
        assert zero_cfg["probe_cmd"] == []
        assert zero_cfg["max_train_inflight"] == 4

        defaults = loaded.validate_inputs(
            {
                "goal": "Find compact network",
                "probe_cmd": ["python3", "probe.py"],
            }
        )
        assert defaults["train_cmd"] == []
        assert defaults["max_architectures"] == 16
        assert defaults["max_concurrent"] == 2
        assert defaults["max_coder_retries"] == 2
        assert defaults["max_params"] == 0
        assert defaults["max_latency_ms"] == 0
        assert defaults["proxy_threshold"] == 0.0
        assert defaults["probe_resources"] == {}
        assert defaults["train_resources"] == {"gpu": 1}
        assert defaults["probe_timeout"] == "10m"
        assert defaults["train_timeout"] == "2h"
        assert defaults["idle_timeout"] == "20m"
        assert defaults["primary_metric"] == "accuracy"
        assert defaults["primary_direction"] == "max"
        assert defaults["secondary_metric"] == "params"
        assert defaults["secondary_direction"] == "min"
        assert defaults["train_output_regex"] == ""
        # A run measures its baseline first and asks the primary metric to hold, unless told otherwise
        assert defaults["calibrate_baseline"] is True
        assert defaults["primary_must_hold"] is True
        assert defaults["secondary_target_ratio"] == 1.0
        assert defaults["probe_metrics_regex"] == []
        assert defaults["train_metrics_regex"] == []

        with pytest.raises(ValueError, match="primary_direction"):
            loaded.validate_inputs(
                {
                    "goal": "x",
                    "probe_cmd": ["python3", "probe.py"],
                    "primary_direction": "invalid",
                }
            )

    def test_pure_plugin_imports_only_stdlib_and_grove_api(self) -> None:
        py_files = sorted(NAS_METHOD_DIR.glob("*.py"))
        assert {p.name for p in py_files} >= {"__init__.py", "flow.py", "pareto.py", "memory.py"}

        stdlib_names = set(sys.stdlib_module_names)
        for py_path in py_files:
            tree = ast.parse(py_path.read_text(encoding="utf-8"), filename=str(py_path))
            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    for alias in node.names:
                        top = alias.name.split(".")[0]
                        assert top in stdlib_names or alias.name == "grove.api", (
                            f"Forbidden import {alias.name!r} in {py_path.name}"
                        )
                elif isinstance(node, ast.ImportFrom):
                    if node.level and node.level >= 1:
                        continue  # package-internal relative import (`from . import pareto`)
                    mod = node.module or ""
                    top = mod.split(".")[0]
                    assert mod == "grove.api" or top in stdlib_names, (
                        f"Forbidden from-import {mod!r} in {py_path.name}"
                    )

    def test_agents_frontmatter_and_install_host_all_adapters(self, tmp_path: Path) -> None:
        agent_dir = NAS_METHOD_DIR / "agents"
        expected_roles = {"architect", "coder", "reflector"}
        found_files = {p.stem: p for p in agent_dir.glob("*.md")}
        assert set(found_files.keys()) == expected_roles

        for role, md_path in found_files.items():
            raw = md_path.read_text(encoding="utf-8")
            parsed = split_agent_frontmatter(raw, fallback_name=role)
            assert parsed.role_name == role
            assert parsed.neutral_tools == ("read", "write", "edit", "bash", "glob", "grep")
            assert "{{" not in parsed.verbatim_body, f"{md_path.name} body must not contain template placeholders"
            assert "mcp__grove__" not in parsed.verbatim_body, f"{md_path.name} body must remain host-neutral"
            assert "grove_done" in parsed.verbatim_body

        for host in (HostName.CLAUDE, HostName.CAC, HostName.CODEX, HostName.OPENCODE):
            proj = tmp_path / f"proj_{host}"
            proj.mkdir(parents=True)
            (proj / "grove.yml").write_text(
                "method: nas_agent\ninputs:\n  goal: test\n  probe_cmd: ['python3', 'probe.py']\n",
                encoding="utf-8",
            )
            receipt = install_host(proj, host=host, method_ref="nas_agent")
            assert receipt.host == host
            assert "nas_agent" in receipt.method_names
            written_str = "\n".join(receipt.written_files)
            for role in expected_roles:
                suffix = "toml" if host == HostName.CODEX else "md"
                assert f"grove-nas_agent-{role}.{suffix}" in written_str


# ---------------------------------------------------------------------------
# 2. Exact 2D Pareto Dominance & Frontier Unit Tests (`pareto.py`)
# ---------------------------------------------------------------------------


class TestParetoFrontierMath:
    def test_2d_dominance_all_four_direction_combinations(self) -> None:
        pareto = _load_nas_submodule("pareto")

        # Default NAS: secondary=params (min), primary=accuracy (max)
        assert pareto.dominates_2d(800, 0.92, 1200, 0.90, x_direction="min", y_direction="max") is True
        assert pareto.dominates_2d(1200, 0.92, 1200, 0.90, x_direction="min", y_direction="max") is True
        assert pareto.dominates_2d(800, 0.90, 1200, 0.90, x_direction="min", y_direction="max") is True
        # Identical point does NOT strictly dominate itself
        assert pareto.dominates_2d(800, 0.90, 800, 0.90, x_direction="min", y_direction="max") is False
        # Trade-off points do NOT dominate each other
        assert pareto.dominates_2d(800, 0.85, 1200, 0.92, x_direction="min", y_direction="max") is False
        assert pareto.dominates_2d(1200, 0.92, 800, 0.85, x_direction="min", y_direction="max") is False

        # (min, min): latency_ms down, val_loss down
        assert pareto.dominates_2d(1.2, 0.15, 1.5, 0.20, x_direction="min", y_direction="min") is True
        assert pareto.dominates_2d(1.2, 0.25, 1.5, 0.20, x_direction="min", y_direction="min") is False

        # (max, max): throughput up, accuracy up
        assert pareto.dominates_2d(500, 0.95, 400, 0.91, x_direction="max", y_direction="max") is True
        assert pareto.dominates_2d(500, 0.88, 400, 0.91, x_direction="max", y_direction="max") is False

        # (max, min): throughput up, loss down
        assert pareto.dominates_2d(500, 0.10, 400, 0.12, x_direction="max", y_direction="min") is True

    def test_pareto_front_filtering_ties_infeasible_and_qualities(self) -> None:
        pareto = _load_nas_submodule("pareto")

        records = [
            {"id": "a0001", "secondary_val": 2000.0, "primary_val": 0.80, "feasible": True},
            {"id": "a0002", "secondary_val": 1000.0, "primary_val": 0.85, "feasible": True},  # dominates a0001
            {"id": "a0003", "secondary_val": 1600.0, "primary_val": 0.93, "feasible": True},  # trade-off front
            # tie with a0002 -> both front
            {"id": "a0004", "secondary_val": 1000.0, "primary_val": 0.85, "feasible": True},
            {"id": "a0005", "secondary_val": 500.0, "primary_val": 0.99, "feasible": False},  # infeasible -> excluded!
            {"id": "a0006", "secondary_val": None, "primary_val": 0.98, "feasible": True},  # missing x -> excluded
            {"id": "a0007", "secondary_val": 900.0, "primary_val": float("nan"), "feasible": True},  # NaN -> excluded
        ]

        front = pareto.pareto_front_ids(records, x_direction="min", y_direction="max")
        assert front == {"a0002", "a0003", "a0004"}

        ranked = pareto.rank_pareto_front(records, x_direction="min", y_direction="max")
        assert [r["id"] for r in ranked] == ["a0003", "a0002", "a0004"]

        qualities = pareto.normalize_qualities(records, direction="max")
        assert set(qualities.keys()) == {"a0001", "a0002", "a0003", "a0004"}
        assert qualities["a0003"] == pytest.approx(1.0)
        assert qualities["a0001"] == pytest.approx(0.0)
        assert 0.0 < qualities["a0002"] < 1.0


# ---------------------------------------------------------------------------
# 3. Structural Attribution Memory Unit Tests (`memory.py`)
# ---------------------------------------------------------------------------


class TestStructuralAttributionMemory:
    def test_record_reflection_and_malformed_fallback(self) -> None:
        memory = _load_nas_submodule("memory")
        mem = memory.init_memory()

        arch1 = {
            "id": "a0001",
            "arch_name": "BottleneckRes_d3",
            "base_arch_id": None,
            "structural_changes": ["Add pre-norm bottleneck residual block"],
            "primary_val": 0.88,
            "secondary_val": 950.0,
            "terminal_outcome": "pareto_advance",
        }
        commit1 = {
            "base_commit": "aaa111",
            "head_commit": "bbb222",
            "changed_files": ["src/tinynet/blocks.py", "src/tinynet/model.py"],
            "diff_stat": "2 files changed, 34 insertions(+), 12 deletions(-)",
        }
        lesson1 = memory.record_reflection(
            mem,
            arch=arch1,
            raw_reflection={
                "arch_id": "a0001",
                "outcome": "pareto_advance",
                "motif_tags": ["bottleneck_residual", "layernorm"],
                "structural_attribution": "Bottleneck 8->24->8 with skip cut params while stabilizing deep gradients.",
                "actionable_rule": "Preserve pre-norm bottleneck residual stem in blocks.py.",
                "confidence": "high",
            },
            commit_info=commit1,
        )
        assert lesson1["arch_id"] == "a0001"
        assert lesson1["changed_files"] == ["src/tinynet/blocks.py", "src/tinynet/model.py"]
        assert mem["motif_stats"]["bottleneck_residual"]["trials"] == 1
        assert mem["motif_stats"]["bottleneck_residual"]["pareto_hits"] == 1

        # Malformed reflection payload (None or non-dict) synthesizes clean deterministic fallback
        arch2 = {
            "id": "a0002",
            "arch_name": "WideDense_96",
            "base_arch_id": "a0001",
            "structural_changes": ["Expand hidden width to 256"],
            "terminal_outcome": "constraint_rejected",
            "rejection_reasons": ["params 18500 > max_params 2500"],
            "motif_tags": ["wide_dense"],
        }
        lesson2 = memory.record_reflection(mem, arch=arch2, raw_reflection="not-a-dict", commit_info=None)
        assert lesson2["arch_id"] == "a0002"
        assert lesson2["outcome"] == "constraint_rejected"
        assert "18500" in lesson2["structural_attribution"] or "max_params" in lesson2["structural_attribution"]
        assert mem["motif_stats"]["wide_dense"]["failures"] == 1

        prompt_txt = memory.format_memory_for_architect(mem)
        assert "BottleneckRes_d3" in prompt_txt
        assert "bottleneck_residual" in prompt_txt
        assert "WideDense_96" in prompt_txt


# ---------------------------------------------------------------------------
# 4. Multi-Agent Pipeline, OOM/NaN Repair, Async Train & Drain Barrier Tests
# ---------------------------------------------------------------------------


class TestNasAgentStateMachine:
    def test_probe_watch_contract_and_oom_nan_coder_debug_repair(self, tmp_path: Path) -> None:
        drv = _HarnessDriver(
            tmp_path,
            overrides={
                "max_architectures": 1,
                "max_concurrent": 1,
                "max_coder_retries": 2,
                "train_cmd": [],
            },
        )
        # 1. Started -> architect(a0001)
        out0 = drv.step(Started())
        assert len(out0) == 1
        arch_tid, arch_task = out0[0]
        assert arch_tid is not None
        assert isinstance(arch_task, Task)
        assert arch_task.kind == TaskKind.AGENT and arch_task.role == "architect"
        assert list(arch_task.deliverables) == ["proposal.json"]
        # Guard check: nas-pareto MUST NOT be dropped when 0 evaluated points exist!
        panel_ids_at_start = [p["id"] for p in drv.latest_panels]
        assert "nas-stats" in panel_ids_at_start
        assert "nas-pareto" not in panel_ids_at_start

        # 2. architect -> coder(a0001) in isolated Git worktree from HEAD
        out1 = drv.complete_agent(
            arch_tid,
            deliverables={
                "proposal.json": {
                    "arch_name": "GatedResTiny",
                    "base_arch_id": None,
                    "structural_changes": ["Add gated bottleneck block"],
                    "hypothesis": "Gating improves nonlinear separability",
                    "expected_tradeoff": "Lower params, higher accuracy",
                }
            },
        )
        assert len(out1) == 1
        coder_tid1, coder_task1 = out1[0]
        assert coder_tid1 is not None and isinstance(coder_task1, Task)
        assert coder_task1.role == "coder"
        assert dict(coder_task1.workdir or {}) == {"from": "HEAD", "parents": ()}
        assert list(coder_task1.deliverables) == ["impl.json"]

        # 3. coder -> probe(a0001) with mandatory OOM/NaN/NCCL watch stream guard
        commit1 = CommitInfo(
            base_commit="111aaa",
            head_commit="222bbb",
            changed_files=("src/tinynet/model.py",),
            diff_stat="1 file changed, 20 insertions(+)",
        )
        out2 = drv.complete_agent(
            coder_tid1,
            deliverables={"impl.json": {"arch_name": "GatedResTiny", "motif_tags": ["gated_bottleneck"]}},
            commit=commit1,
        )
        assert len(out2) == 1
        probe_tid1, probe_task1 = out2[0]
        assert probe_tid1 is not None and isinstance(probe_task1, Task)
        assert probe_task1.kind == TaskKind.SCRIPT and probe_task1.name == "probe"
        assert probe_task1.cwd == f"task:{coder_tid1}"
        assert probe_task1.watch is not None
        abort_pats = tuple(probe_task1.watch["abort_regex"])
        assert r"CUDA out of memory" in abort_pats
        assert r"OutOfMemoryError" in abort_pats
        assert r"(?:loss|grad)[\s:=]+(?:nan|NaN|inf)" in abort_pats
        assert r"RuntimeError: NCCL" in abort_pats
        assert probe_task1.watch["idle_timeout"] == "20m"

        # 4. Probe hits NaN matched_abort -> coder debug mode branched from task:<coder_tid1>!
        out3 = drv.fail_task(
            probe_tid1,
            reason=FailReason.MATCHED_ABORT,
            message="Watch abort pattern matched",
            matched_line="step 3: loss = NaN",
        )
        assert len(out3) == 1
        coder_tid2, coder_task2 = out3[0]
        assert coder_tid2 is not None and isinstance(coder_task2, Task)
        assert coder_task2.role == "coder"
        assert coder_task2.meta["mode"] == "debug"
        assert coder_task2.meta["retry"] == 1
        assert dict(coder_task2.workdir or {}) == {"from": f"task:{coder_tid1}", "parents": (coder_tid1,)}
        assert "loss = NaN" in coder_task2.brief

        # 5. Second probe hits OOM -> second coder debug retry branched from task:<coder_tid2>
        commit2 = CommitInfo(
            base_commit="222bbb",
            head_commit="333ccc",
            changed_files=("src/tinynet/model.py",),
            diff_stat="1 file changed, 5 insertions(+), 3 deletions(-)",
        )
        out4 = drv.complete_agent(
            coder_tid2,
            deliverables={"impl.json": {"summary": "Clamp logits"}},
            commit=commit2,
        )
        probe_tid2, _ = out4[0]
        assert probe_tid2 is not None
        out5 = drv.fail_task(
            probe_tid2,
            reason=FailReason.MATCHED_ABORT,
            matched_line="RuntimeError: CUDA out of memory",
        )
        coder_tid3, coder_task3 = out5[0]
        assert coder_tid3 is not None and isinstance(coder_task3, Task)
        assert coder_task3.meta["retry"] == 2
        assert dict(coder_task3.workdir or {}) == {"from": f"task:{coder_tid2}", "parents": (coder_tid2,)}
        assert "CUDA out of memory" in coder_task3.brief

        # 6. Repaired coder -> probe succeeds -> probe-only terminal -> reflector with CommitInfo diff!
        commit3 = CommitInfo(
            base_commit="333ccc",
            head_commit="444ddd",
            changed_files=("src/tinynet/blocks.py", "src/tinynet/model.py"),
            diff_stat="2 files changed, 14 insertions(+), 9 deletions(-)",
        )
        out6 = drv.complete_agent(
            coder_tid3,
            deliverables={"impl.json": {"summary": "Reduced intermediate expansion ratio"}},
            commit=commit3,
        )
        probe_tid3, _ = out6[0]
        assert probe_tid3 is not None
        out7 = drv.complete_script(
            probe_tid3,
            output_json={"params": 840, "latency_ms": 0.72, "proxy_score": 0.79, "accuracy": 0.91},
        )
        assert len(out7) == 1
        refl_tid, refl_task = out7[0]
        assert refl_tid is not None and isinstance(refl_task, Task)
        assert refl_task.role == "reflector"
        assert list(refl_task.deliverables) == ["reflection.json"]
        assert "src/tinynet/blocks.py" in refl_task.brief
        assert "2 files changed" in refl_task.brief

        # Now nas-pareto MUST be published with 1 front point!
        pareto_panel = next(p for p in drv.latest_panels if p["id"] == "nas-pareto")
        assert pareto_panel["data"]["points"] == [
            {"id": "a0001", "node": "a0001", "x": 840.0, "y": 0.91, "group": "root", "feasible": True, "front": True}
        ]

        # 7. Reflector completes -> Finish("completed")
        out8 = drv.complete_agent(
            refl_tid,
            deliverables={
                "reflection.json": {
                    "arch_id": "a0001",
                    "outcome": "pareto_advance",
                    "motif_tags": ["gated_bottleneck"],
                    "structural_attribution": (
                        "Clamped gated bottleneck prevented NaN and reached 0.91 acc at 840 params."
                    ),
                    "actionable_rule": "Use pre-norm before gating.",
                    "confidence": "high",
                }
            },
        )
        assert len(out8) == 1
        _, fin = out8[0]
        assert isinstance(fin, Finish)
        assert fin.reason == "completed"

    def test_async_train_nonblocking_next_architect_and_drain_barrier(self, tmp_path: Path) -> None:
        drv = _HarnessDriver(
            tmp_path,
            overrides={
                "max_architectures": 2,
                "max_concurrent": 1,
                "max_params": 2000,
                "max_latency_ms": 15.0,
                "proxy_threshold": 0.5,
                "train_resources": {"gpu": 1},
                "train_output_regex": r"final_acc=(?P<accuracy>[0-9.]+)",
            },
        )
        # Round 1: a0001 architect -> coder -> probe
        [(arch1_tid, _)] = drv.step(Started())
        assert arch1_tid is not None
        [(coder1_tid, _)] = drv.complete_agent(
            arch1_tid,
            deliverables={
                "proposal.json": {
                    "arch_name": "BaseStem",
                    "base_arch_id": None,
                    "structural_changes": ["Stem block"],
                    "hypothesis": "Baseline stem",
                    "expected_tradeoff": "Balanced",
                }
            },
        )
        assert coder1_tid is not None
        [(probe1_tid, _)] = drv.complete_agent(
            coder1_tid,
            deliverables={"impl.json": {"summary": "stem"}},
            commit=CommitInfo(base_commit="r0", head_commit="c1", changed_files=("model.py",), diff_stat="1 file"),
        )
        assert probe1_tid is not None

        # CRITICAL INVARIANT: Even with max_concurrent=1, qualifying probe immediately launches
        # detached async `train(a0001)` AND non-blockingly spawns `architect(a0002)`!
        probe1_actions = drv.complete_script(
            probe1_tid,
            output_json={"params": 1100, "latency_ms": 1.4, "proxy_score": 0.72},
        )
        assert len(probe1_actions) == 2
        train1_tid, train1_task = probe1_actions[0]
        arch2_tid, arch2_task = probe1_actions[1]
        assert train1_tid is not None and isinstance(train1_task, Task)
        assert arch2_tid is not None and isinstance(arch2_task, Task)
        assert train1_task.kind == TaskKind.SCRIPT and train1_task.name == "train"
        assert train1_task.cwd == f"task:{coder1_tid}"
        assert dict(train1_task.resources or {}) == {"gpu": 1}
        assert train1_task.watch is not None
        assert train1_task.watch["output_regex"] == r"final_acc=(?P<accuracy>[0-9.]+)"
        assert arch2_task.role == "architect" and arch2_task.meta["arch"] == "a0002"

        # Round 2 proceeds through coder & probe WHILE train(a0001) is still running!
        # Also verify a0002 branches its Git worktree from a0001's committed worktree (`task:<coder1_tid>`)!
        [(coder2_tid, coder2_task)] = drv.complete_agent(
            arch2_tid,
            deliverables={
                "proposal.json": {
                    "arch_name": "ChildBottleneck",
                    "base_arch_id": "a0001",
                    "structural_changes": ["Factorize stem into 1x2 bottleneck"],
                    "hypothesis": "Cut params by 35%",
                    "expected_tradeoff": "750 params",
                }
            },
        )
        assert coder2_tid is not None and isinstance(coder2_task, Task)
        assert dict(coder2_task.workdir or {}) == {"from": f"task:{coder1_tid}", "parents": (coder1_tid,)}

        [(probe2_tid, _)] = drv.complete_agent(
            coder2_tid,
            deliverables={"impl.json": {"summary": "child bottleneck"}},
            commit=CommitInfo(base_commit="c1", head_commit="c2", changed_files=("model.py",), diff_stat="1 file"),
        )
        assert probe2_tid is not None

        # a0002 qualifies -> spawns train(a0002). Now minted == max_architectures (2),
        # BOTH train(a0001) and train(a0002) are active -> Drain barrier MUST NOT Finish yet!
        probe2_actions = drv.complete_script(
            probe2_tid,
            output_json={"params": 750, "latency_ms": 0.9, "proxy_score": 0.81},
        )
        assert len(probe2_actions) == 1
        train2_tid, train2_task = probe2_actions[0]
        assert train2_tid is not None and isinstance(train2_task, Task)
        assert train2_task.name == "train"

        # Verify active_trains stat == 2
        stats_panel = next(p for p in drv.latest_panels if p["id"] == "nas-stats")
        active_stat = next(it for it in stats_panel["data"]["items"] if it["id"] == "active_trains")
        assert active_stat["value"] == 2

        # train(a0001) completes -> dispatches reflector(a0001), still NOT finished!
        [(refl1_tid, refl1_task)] = drv.complete_script(train1_tid, output_json={"accuracy": 0.86})
        assert refl1_tid is not None and isinstance(refl1_task, Task) and refl1_task.role == "reflector"

        # reflector(a0001) completes -> train(a0002) STILL running -> drain barrier returns []!
        assert drv.complete_agent(refl1_tid, deliverables={"reflection.json": {"outcome": "improved"}}) == []

        # train(a0002) completes -> dispatches reflector(a0002), still waiting on reflector(a0002)!
        [(refl2_tid, refl2_task)] = drv.complete_script(train2_tid, output_json={"accuracy": 0.92})
        assert refl2_tid is not None and isinstance(refl2_task, Task) and refl2_task.role == "reflector"

        # Verify constraint appears on nas-pareto because max_params=2000 > 0!
        pareto_panel = next(p for p in drv.latest_panels if p["id"] == "nas-pareto")
        assert pareto_panel["data"]["constraint"]["value"] == 2000.0
        # a0002 (750 params, 0.92 acc) dominates a0001 (1100 params, 0.86 acc)!
        pts_by_id = {pt["id"]: pt for pt in pareto_panel["data"]["points"]}
        assert pts_by_id["a0002"]["front"] is True
        assert pts_by_id["a0001"]["front"] is False

        # reflector(a0002) completes -> ALL pipelines, trains, and reflectors drained -> Finish!
        final_out = drv.complete_agent(refl2_tid, deliverables={"reflection.json": {"outcome": "pareto_advance"}})
        assert len(final_out) == 1
        _, fin = final_out[0]
        assert isinstance(fin, Finish)
        assert fin.reason == "completed"
        assert "a0002" in fin.summary

    def test_hardware_constraint_and_proxy_gate_rejections_skip_train(self, tmp_path: Path) -> None:
        drv = _HarnessDriver(
            tmp_path,
            overrides={
                "max_architectures": 3,
                "max_concurrent": 1,
                "max_params": 1500,
                "max_latency_ms": 5.0,
                "proxy_threshold": 0.60,
                "reflect_mode": "all",
            },
        )
        # Arch 1: Exceeds max_params (3000 > 1500) -> skips train -> goes straight to reflector!
        [(a1_tid, _)] = drv.step(Started())
        assert a1_tid is not None
        [(c1_tid, _)] = drv.complete_agent(a1_tid, deliverables={"proposal.json": {"arch_name": "TooBig"}})
        assert c1_tid is not None
        [(p1_tid, _)] = drv.complete_agent(c1_tid, deliverables={"impl.json": {}})
        assert p1_tid is not None
        [(r1_tid, r1_task)] = drv.complete_script(
            p1_tid,
            output_json={"params": 3000, "latency_ms": 2.0, "proxy_score": 0.90},
        )
        assert r1_tid is not None and isinstance(r1_task, Task)
        assert r1_task.role == "reflector"
        assert "max_params" in r1_task.brief

        # Completing reflector(a0001) launches architect(a0002) WITH the max_params failure lesson in brief!
        [(a2_tid, a2_task)] = drv.complete_agent(r1_tid, deliverables={"reflection.json": {}})
        assert a2_tid is not None and isinstance(a2_task, Task)
        assert a2_task.role == "architect"
        assert "TooBig" in a2_task.brief

        # Arch 2: Exceeds max_latency_ms (9.5 > 5.0) -> skips train -> reflector
        [(c2_tid, _)] = drv.complete_agent(a2_tid, deliverables={"proposal.json": {"arch_name": "TooSlow"}})
        assert c2_tid is not None
        [(p2_tid, _)] = drv.complete_agent(c2_tid, deliverables={"impl.json": {}})
        assert p2_tid is not None
        [(r2_tid, r2_task)] = drv.complete_script(
            p2_tid,
            output_json={"params": 900, "latency_ms": 9.5, "proxy_score": 0.85},
        )
        assert r2_tid is not None and isinstance(r2_task, Task)
        assert r2_task.role == "reflector"
        assert "max_latency_ms" in r2_task.brief

        # Arch 3: Below proxy_threshold (0.40 < 0.60) -> skips train -> reflector -> Finish
        [(a3_tid, _)] = drv.complete_agent(r2_tid, deliverables={"reflection.json": {}})
        assert a3_tid is not None
        [(c3_tid, _)] = drv.complete_agent(a3_tid, deliverables={"proposal.json": {"arch_name": "LowProxy"}})
        assert c3_tid is not None
        [(p3_tid, _)] = drv.complete_agent(c3_tid, deliverables={"impl.json": {}})
        assert p3_tid is not None
        [(r3_tid, r3_task)] = drv.complete_script(
            p3_tid,
            output_json={"params": 800, "latency_ms": 1.2, "proxy_score": 0.40},
        )
        assert r3_tid is not None and isinstance(r3_task, Task)
        assert r3_task.role == "reflector"
        assert "proxy_threshold" in r3_task.brief

        final_actions = drv.complete_agent(r3_tid, deliverables={"reflection.json": {}})
        assert len(final_actions) == 1
        assert isinstance(final_actions[0][1], Finish)

    def test_malformed_proposal_fallback_user_note_and_deterministic_replay(self, tmp_path: Path) -> None:
        def run_trace(sub_dir: Path) -> tuple[dict[str, Any], list[dict[str, Any]]]:
            drv = _HarnessDriver(
                sub_dir,
                overrides={"max_architectures": 2, "max_concurrent": 1, "train_cmd": []},
                seed=777,
            )
            [(a1_tid, _)] = drv.step(Started())
            assert a1_tid is not None
            # User injects Note referencing a0001 while a0001 is still running
            assert drv.step(Note("Branch from a0001 and add squeeze-excitation gating")) == []

            # a0001 architect writes corrupt non-JSON proposal.json -> graceful fallback!
            [(c1_tid, c1_task)] = drv.complete_agent(
                a1_tid,
                raw_files={"proposal.json": "{broken json!!!"},
                summary="Try residual bottleneck",
            )
            assert c1_tid is not None and isinstance(c1_task, Task)
            assert c1_task.role == "coder"
            [(p1_tid, _)] = drv.complete_agent(
                c1_tid,
                deliverables={"impl.json": {}},
                commit=CommitInfo(base_commit="r0", head_commit="h1"),
            )
            assert p1_tid is not None
            [(r1_tid, _)] = drv.complete_script(
                p1_tid,
                output_json={"params": 1200, "latency_ms": 1.0, "proxy_score": 0.70, "accuracy": 0.80},
            )
            assert r1_tid is not None
            [(a2_tid, a2_task)] = drv.complete_agent(r1_tid, deliverables={"reflection.json": {}})
            assert a2_tid is not None and isinstance(a2_task, Task)
            assert a2_task.tag == "user"
            assert "squeeze-excitation gating" in a2_task.brief
            assert "a0001" in a2_task.brief

            [(c2_tid, _)] = drv.complete_agent(
                a2_tid,
                deliverables={"proposal.json": {"arch_name": "SE_Child", "base_arch_id": "a0001"}},
            )
            assert c2_tid is not None
            [(p2_tid, _)] = drv.complete_agent(
                c2_tid,
                deliverables={"impl.json": {}},
                commit=CommitInfo(base_commit="h1", head_commit="h2"),
            )
            assert p2_tid is not None
            [(r2_tid, _)] = drv.complete_script(
                p2_tid,
                output_json={"params": 980, "latency_ms": 1.1, "proxy_score": 0.84, "accuracy": 0.90},
            )
            assert r2_tid is not None
            fin_out = drv.complete_agent(r2_tid, deliverables={"reflection.json": {}})
            assert isinstance(fin_out[0][1], Finish)
            return drv.state, drv.latest_panels

        s1, p1 = run_trace(tmp_path / "run_a")
        s2, p2 = run_trace(tmp_path / "run_b")
        assert s1 == s2
        assert p1 == p2


# ---------------------------------------------------------------------------
# 5. All 5 Web Panels Schema & SVG ChartKit Rendering Tests
# ---------------------------------------------------------------------------


class TestNasWebPanelsAndSvgRendering:
    def test_all_five_panels_render_valid_svg_and_pinned_stats(self, tmp_path: Path) -> None:
        drv = _HarnessDriver(
            tmp_path,
            overrides={
                "max_architectures": 2,
                "max_concurrent": 1,
                "train_cmd": [],
                "secondary_metric": "latency_ms",
                "secondary_direction": "min",
                "max_latency_ms": 5.0,
            },
        )
        [(a1, _)] = drv.step(Started())
        assert a1 is not None
        [(c1, _)] = drv.complete_agent(a1, deliverables={"proposal.json": {"arch_name": "FastNet"}})
        assert c1 is not None
        [(p1, _)] = drv.complete_agent(
            c1,
            deliverables={"impl.json": {}},
            commit=CommitInfo(base_commit="r0", head_commit="c1"),
        )
        assert p1 is not None
        [(r1, _)] = drv.complete_script(
            p1,
            output_json={"params": 900, "latency_ms": 1.25, "proxy_score": 0.80, "accuracy": 0.87},
        )
        assert r1 is not None
        [(a2, _)] = drv.complete_agent(r1, deliverables={"reflection.json": {}})
        assert a2 is not None
        [(c2, _)] = drv.complete_agent(
            a2,
            deliverables={"proposal.json": {"arch_name": "AccNet", "base_arch_id": "a0001"}},
        )
        assert c2 is not None
        [(p2, _)] = drv.complete_agent(
            c2,
            deliverables={"impl.json": {}},
            commit=CommitInfo(base_commit="c1", head_commit="c2"),
        )
        assert p2 is not None
        [(r2, _)] = drv.complete_script(
            p2,
            output_json={"params": 1400, "latency_ms": 2.10, "proxy_score": 0.86, "accuracy": 0.94},
        )
        assert r2 is not None
        drv.complete_agent(r2, deliverables={"reflection.json": {}})

        by_id = {p["id"]: p for p in drv.latest_panels}
        assert set(by_id.keys()) == {"nas-stats", "nas-progress", "nas-pareto", "nas-lineage", "nas-table"}

        # 1. Pinned stats check
        pinned = extract_pinned_stats(drv.latest_panels)
        assert len(pinned) == 2
        assert {it["id"] for it in pinned} == {"best_primary", "arch_progress"}

        # 2. nas-pareto constraint on max_latency_ms when secondary_metric == latency_ms
        assert by_id["nas-pareto"]["data"]["constraint"]["value"] == 5.0
        assert all(pt["front"] is True for pt in by_id["nas-pareto"]["data"]["points"])

        # 3. nas-lineage node refs & best node
        lineage_data = by_id["nas-lineage"]["data"]
        assert lineage_data["best"] == "a0002"
        for node in lineage_data["nodes"]:
            assert node["ref"] == {"meta": {"arch": node["id"]}}

        # 4. nas-table best-first ordering & 7 columns
        table_data = by_id["nas-table"]["data"]
        assert len(table_data["columns"]) == 7
        assert str(table_data["rows"][0][0]).startswith("a0002")

        # 5. Native SVG & HTML card rendering via ChartKit (valid XML check on every SVG chart)
        for svg_pid in ("nas-progress", "nas-pareto", "nas-lineage"):
            svg_markup, _ = render_panel_svg(by_id[svg_pid])
            assert svg_markup.startswith("<svg")
            ET.fromstring(svg_markup)

        for pid, panel in by_id.items():
            html_card = render_panel(panel)
            assert html_card, f"Empty render_panel output for {pid}"


# ---------------------------------------------------------------------------
# 5b. The baseline, the targets, what a node carries and what a task is called
#     (docs/status/2026-12-23-node-page-work-order.md, WP9)
# ---------------------------------------------------------------------------

CALIBRATED: dict[str, Any] = {
    "calibrate_baseline": True,
    "max_architectures": 1,
    "max_concurrent": 1,
}


def _panel(drv: _HarnessDriver, panel_id: str) -> dict[str, Any]:
    return next(p for p in drv.latest_panels if p["id"] == panel_id)


def _lineage_node(drv: _HarnessDriver, node_id: str) -> dict[str, Any]:
    return next(n for n in _panel(drv, "nas-lineage")["data"]["nodes"] if n["id"] == node_id)


def _stat(drv: _HarnessDriver, item_id: str) -> dict[str, Any]:
    return next(item for item in _panel(drv, "nas-stats")["data"]["items"] if item["id"] == item_id)


def _to_probe(drv: _HarnessDriver, baseline_output: Mapping[str, Any]) -> str:
    """Start a calibrated run with one candidate at a time, measure its baseline and take its first proposal to
    its evaluation; the evaluation task's id."""
    [(baseline_tid, _)] = drv.step(Started())
    [(architect_tid, _)] = drv.complete_script(baseline_tid, output_json=dict(baseline_output))
    [(coder_tid, _)] = drv.complete_agent(
        architect_tid,
        deliverables={"proposal.json": {"arch_name": "NarrowVGG_ChannelHalving", "hypothesis": "Fewer channels"}},
    )
    [(probe_tid, _)] = drv.complete_agent(coder_tid, deliverables={"impl.json": {}})
    return probe_tid


class TestBaselineAndTargets:
    def test_the_baseline_is_measured_before_any_proposal(self, tmp_path: Path) -> None:
        drv = _HarnessDriver(
            tmp_path,
            overrides={
                "calibrate_baseline": True,
                "secondary_metric": "latency_ms",
                "secondary_direction": "min",
            },
        )
        [(baseline_tid, task)] = drv.step(Started())
        assert task.kind == TaskKind.SCRIPT and task.name == "baseline"
        assert task.title == "基线评测：未改动的代码"
        assert list(task.argv) == list(drv.inputs["probe_cmd"]) and dict(task.workdir or {})["from"] == "HEAD"
        assert task.timeout == "10m" and task.watch is not None and task.watch["idle_timeout"] == "20m"
        # Nothing is proposed while the baseline is being measured, whatever else happens
        assert drv.step(Note("Try squeeze-and-excitation")) == []
        assert drv.step(Resumed(after=30.0)) == []
        assert [view.name for view in drv.tasks.list(status="running")] == ["baseline"]
        assert drv.baselines == []

        started = drv.complete_script(
            baseline_tid, output_json={"accuracy": 0.9914, "latency_us": 1351, "params": 541610, "proxy_score": 0.9}
        )
        # Only now are proposals asked for
        assert [action.name for _, action in started] == ["architect", "architect"]
        assert drv.baselines == [("基线：未改动的代码", {"accuracy": 0.9914, "latency_ms": 1.351}, baseline_tid)]
        assert drv.state["calibrating"] is False and drv.state["baseline"]["task_id"] == baseline_tid

    def test_a_failed_baseline_stops_and_asks_instead_of_proposing(self, tmp_path: Path) -> None:
        drv = _HarnessDriver(tmp_path, overrides={"calibrate_baseline": True})
        [(baseline_tid, _)] = drv.step(Started())
        asked = drv.fail_task(baseline_tid, reason=FailReason.EXIT, message="can't open file 'scripts/probe.py'")
        assert len(asked) == 1 and isinstance(asked[0][1], Attention)
        assert "scripts/probe.py" in asked[0][1].message
        assert drv.tasks.list(name="architect") == [] and drv.baselines == []
        # The run waits for the person: a note changes nothing, and the run is not over
        assert drv.step(Note("go on")) == []
        # The person who was asked says to go on: the baseline is measured again, not skipped
        [(again, task)] = drv.step(Resumed(after=60.0))
        assert task.name == "baseline" and task.title == "基线评测：未改动的代码"
        # An output that says nothing the run measures is no measurement either
        asked = drv.complete_script(again, output_json={"valid": True})
        assert len(asked) == 1 and isinstance(asked[0][1], Attention)
        assert "accuracy" in asked[0][1].message and "params" in asked[0][1].message
        assert drv.baselines == []
        [(third, _)] = drv.step(Resumed(after=120.0))
        started = drv.complete_script(third, output_json={"accuracy": 0.9, "proxy_score": 0.9})
        assert [action.name for _, action in started] == ["architect", "architect"] and len(drv.baselines) == 1

    def test_without_calibration_the_search_starts_at_once(self, tmp_path: Path) -> None:
        drv = _HarnessDriver(
            tmp_path,
            overrides={
                "calibrate_baseline": False,
                "max_architectures": 1,
                "max_concurrent": 1,
                "train_cmd": [],
            },
        )
        [(architect_tid, task)] = drv.step(Started())
        assert task.role == "architect" and task.title == "提出方案 1"
        [(coder_tid, _)] = drv.complete_agent(architect_tid, deliverables={"proposal.json": {"arch_name": "Wide"}})
        [(probe_tid, _)] = drv.complete_agent(coder_tid, deliverables={"impl.json": {}})
        [(reflector_tid, _)] = drv.complete_script(
            probe_tid, output_json={"accuracy": 0.8, "params": 900, "proxy_score": 0.8}
        )
        final = drv.complete_agent(reflector_tid, deliverables={"reflection.json": {}})
        assert isinstance(final[0][1], Finish) and drv.baselines == [] and drv.state["baseline"] is None

    def test_metrics_are_read_in_the_configured_unit_from_whatever_unit_the_output_used(self, tmp_path: Path) -> None:
        drv = _HarnessDriver(
            tmp_path,
            overrides={
                **CALIBRATED,
                "train_cmd": [],
                "secondary_metric": "latency_ms",
                "secondary_direction": "min",
            },
        )
        probe_tid = _to_probe(drv, {"accuracy": 0.9914, "latency_us": 1351})
        assert drv.baselines[0][1] == {"accuracy": 0.9914, "latency_ms": 1.351}
        [(_, action)] = drv.complete_script(
            probe_tid, output_json={"accuracy": 0.992, "latency_us": 675.2, "proxy_score": 0.9}
        )
        assert action.role == "reflector"
        assert drv.state["architectures"][0]["secondary_val"] == pytest.approx(0.6752)
        latency = next(item for item in _lineage_node(drv, "a0001")["metrics"] if item["id"] == "latency_ms")
        assert latency["value"] == pytest.approx(0.6752)
        assert latency["label"] == "latency_ms（由 latency_us 换算）"
        # Whatever unit an output writes, the run reads the one it is configured for; a number that names no unit
        # is taken as it is and is not said to be converted
        metrics = _load_nas_submodule("metrics")
        for output, expected, read_as in (
            ({"latency_us": 1351}, 1.351, "latency_us"),
            ({"latency_ns": 675200}, 0.6752, "latency_ns"),
            ({"latency_usec": 700}, 0.7, "latency_usec"),
            ({"latency_ms": 0.7}, 0.7, None),
            ({"latency": 675.2}, 675.2, None),
        ):
            arch: dict[str, Any] = {}
            read = metrics.read_metrics(arch, output, "accuracy", "latency_ms")
            assert read["secondary"] == pytest.approx(expected), output
            assert arch["converted_from"].get("secondary") == read_as, output

    def test_a_candidate_is_judged_against_the_baseline_and_the_target(self, tmp_path: Path) -> None:
        drv = _HarnessDriver(
            tmp_path,
            overrides={
                **CALIBRATED,
                "train_cmd": [],
                "secondary_metric": "latency_ms",
                "secondary_direction": "min",
                "secondary_target_ratio": 0.5,
                "reflect_mode": "all",
            },
        )
        probe_tid = _to_probe(drv, {"accuracy": 0.9914, "latency_ms": 1.351})
        [(_, action)] = drv.complete_script(
            probe_tid, output_json={"accuracy": 0.9899, "latency_ms": 1.354, "proxy_score": 0.8}
        )
        assert action.role == "reflector"
        arch = drv.state["architectures"][0]
        assert arch["feasible"] is False and arch["terminal_outcome"] == "constraint_rejected"
        assert arch["rejection_reasons"] == [
            "accuracy 0.9899 低于基线 0.9914",
            "latency_ms 1.354 高于目标 0.6755（基线 1.351 × 0.5）",
        ]
        assert all(panel["id"] != "nas-pareto" for panel in drv.latest_panels)
        node = _lineage_node(drv, "a0001")
        by_id = {item["id"]: item for item in node["metrics"]}
        assert by_id["accuracy"]["target"] == 0.9914
        assert by_id["latency_ms"]["target"] == pytest.approx(0.6755)
        assert node["outcome"] == "rejected"
        # What the base layer says of it: both metrics missed, each read against the baseline and the target
        assert node_facts(node, [], None)["summary"] == (
            "accuracy 0.9899（基线 0.9914，目标 0.9914）未达标 · "
            "latency_ms 1.354 ms（基线 1.351 ms，目标 0.6755 ms）未达标"
        )


class TestLineageFactsAndTitles:
    def test_every_task_says_what_it_is_for(self, tmp_path: Path) -> None:
        drv = _HarnessDriver(tmp_path, overrides={**CALIBRATED, "max_coder_retries": 2})
        [(baseline_tid, task)] = drv.step(Started())
        assert task.title == "基线评测：未改动的代码"
        [(architect_tid, task)] = drv.complete_script(baseline_tid, output_json={"accuracy": 0.99, "proxy_score": 0.9})
        assert task.title == "提出方案 1"
        [(coder_tid, task)] = drv.complete_agent(
            architect_tid, deliverables={"proposal.json": {"arch_name": "NarrowVGG_ChannelHalving"}}
        )
        assert task.title == "实现方案 1（NarrowVGG_ChannelHalving）"
        [(probe_tid, task)] = drv.complete_agent(coder_tid, deliverables={"impl.json": {}})
        assert task.title == "评估方案 1（第 1 次）"
        # The evaluation could not read the implementation: it is repaired, then evaluated a second time
        [(repair_tid, task)] = drv.fail_task(probe_tid, reason=FailReason.EXIT, message="shape mismatch")
        assert task.title == "修复方案 1 的实现（第 1 次）"
        [(second_probe_tid, task)] = drv.complete_agent(repair_tid, deliverables={"impl.json": {}})
        assert task.title == "评估方案 1（第 2 次）"
        started = drv.complete_script(
            second_probe_tid, output_json={"params": 900, "latency_ms": 1.2, "proxy_score": 0.95}
        )
        [(_, train_task)] = started
        assert train_task.name == "train" and train_task.title == "训练方案 1（NarrowVGG_ChannelHalving）"
        [(_, task)] = drv.complete_script(started[0][0], output_json={"accuracy": 0.95})
        assert task.title == "复盘方案 1"
        # A proposal that fails is asked for again, by name
        other = _HarnessDriver(tmp_path / "again", overrides={**CALIBRATED})
        [(base_tid, _)] = other.step(Started())
        [(architect_tid, _)] = other.complete_script(base_tid, output_json={"accuracy": 0.99, "proxy_score": 0.9})
        [(_, task)] = other.fail_task(architect_tid, reason=FailReason.AGENT_FAILED, message="bad tool call")
        assert task.title == "重新提出方案 1（第 2 次）"
        # The research contract's archive step
        archive = _load_nas_submodule("decisions").make_nas_archive_task("a0001", "report", "completed", order=1)
        assert archive.title == "归档方案 1"

    def test_lineage_nodes_carry_their_result_their_stage_and_hang_off_the_baseline(self, tmp_path: Path) -> None:
        drv = _HarnessDriver(
            tmp_path,
            overrides={
                **CALIBRATED,
                "secondary_metric": "latency_ms",
                "secondary_direction": "min",
                "secondary_target_ratio": 0.5,
            },
        )
        [(baseline_tid, _)] = drv.step(Started())
        [(architect_tid, _)] = drv.complete_script(baseline_tid, output_json={"accuracy": 0.9914, "latency_ms": 1.351})
        # A candidate whose proposal is not in yet has no name at all: nothing stands in for one
        proposed = _lineage_node(drv, "a0001")
        assert "name" not in proposed and proposed["stage"] == {"label": "提案", "index": 1, "total": 5}
        assert "pending_" not in json.dumps(_panel(drv, "nas-lineage"), ensure_ascii=False)
        root = _lineage_node(drv, "baseline")
        assert root["name"] == "基线：未改动的代码" and root["state"] == "done" and root["parent"] is None
        assert [item["id"] for item in root["metrics"]] == ["accuracy", "latency_ms"]
        assert root["metrics"][0]["value"] == 0.9914 and root["metrics"][1]["value"] == pytest.approx(1.351)
        assert proposed["parent"] == "baseline"

        [(coder_tid, _)] = drv.complete_agent(
            architect_tid, deliverables={"proposal.json": {"arch_name": "NarrowVGG_ChannelHalving"}}
        )
        assert _lineage_node(drv, "a0001")["stage"] == {"label": "实现", "index": 2, "total": 5}
        [(probe_tid, _)] = drv.complete_agent(coder_tid, deliverables={"impl.json": {}})
        assert _lineage_node(drv, "a0001")["stage"] == {"label": "评估", "index": 3, "total": 5}
        # The evaluation passed and says nothing yet: the candidate is training, and its node says what it is doing
        [(train_tid, _)] = drv.complete_script(
            probe_tid, output_json={"accuracy": 0.9925, "latency_us": 600.0, "proxy_score": 0.95}
        )
        training = _lineage_node(drv, "a0001")
        assert training["stage"] == {"label": "训练", "index": 4, "total": 5} and "metrics" not in training
        [(reflector_tid, _)] = drv.complete_script(train_tid, output_json={"accuracy": 0.992, "latency_us": 601.0})
        node = _lineage_node(drv, "a0001")
        assert node["stage"] == {"label": "复盘", "index": 5, "total": 5}
        assert node["metrics"] == [
            {
                "id": "accuracy",
                "label": "accuracy",
                "value": 0.992,
                "direction": "max",
                "baseline": 0.9914,
                "target": 0.9914,
            },
            {
                "id": "latency_ms",
                "label": "latency_ms（由 latency_us 换算）",
                "value": pytest.approx(0.601),
                "direction": "min",
                "baseline": 1.351,
                "target": pytest.approx(0.6755),
            },
        ]
        assert "summary" not in node and "outcome" not in node
        drv.complete_agent(reflector_tid, deliverables={"reflection.json": {}})
        assert _lineage_node(drv, "a0001")["outcome"] == "accepted"
        assert _panel(drv, "nas-lineage")["data"]["lanes"][0] == {"id": "baseline", "label": "基线"}


class TestPinnedNumbers:
    def test_nothing_is_the_best_until_a_candidate_beats_the_baseline(self, tmp_path: Path) -> None:
        def search(sub_dir: Path, candidate: dict[str, Any]) -> _HarnessDriver:
            drv = _HarnessDriver(
                sub_dir,
                overrides={**CALIBRATED, "train_cmd": [], "primary_must_hold": False},
            )
            probe_tid = _to_probe(drv, {"accuracy": 0.9914, "params": 541610})
            [(reflector_tid, _)] = drv.complete_script(probe_tid, output_json={"proxy_score": 0.9, **candidate})
            drv.complete_agent(reflector_tid, deliverables={"reflection.json": {}})
            return drv

        below = search(tmp_path / "below", {"accuracy": 0.9899, "params": 900})
        assert _panel(below, "nas-lineage")["data"]["best"] is None
        best = _stat(below, "best_primary")
        assert best["value"] == "—" and best["compare"] == "尚无方案超过基线"
        assert best["best"] is True and best["caption"] == "最优 accuracy"
        # The candidate is feasible (nothing was asked of the primary) and sits on the front; it is still not the best
        assert {point["id"] for point in _panel(below, "nas-pareto")["data"]["points"]} == {"a0001"}

        above = search(tmp_path / "above", {"accuracy": 0.9925, "params": 900})
        assert _panel(above, "nas-lineage")["data"]["best"] == "a0001"
        best = _stat(above, "best_primary")
        assert best["value"] == "0.9925" and best["compare"] == "a0001（NarrowVGG_ChannelHalving）· 比基线高 0.0011"

    def test_the_pinned_numbers_are_in_the_methods_own_units(self, tmp_path: Path) -> None:
        drv = _HarnessDriver(tmp_path, overrides={"calibrate_baseline": True, "max_concurrent": 1, "train_cmd": []})
        probe_tid = _to_probe(drv, {"accuracy": 0.99, "params": 541610})
        [(reflector_tid, _)] = drv.complete_script(
            probe_tid, output_json={"accuracy": 0.995, "params": 900, "proxy_score": 0.95}
        )
        assert reflector_tid is not None  # one candidate is evaluated and being reflected on
        progress = _stat(drv, "arch_progress")
        assert progress["progress"] is True and progress["value"] == 1 and progress["total"] == 16
        assert progress["compare"] == "已完成 1 / 16 · 已开始 1 · 进行中 1"
        assert _stat(drv, "probe_pass_rate")["caption"] == "评估通过率"
        assert _stat(drv, "probe_pass_rate")["compare"] == "1 / 1 次评估通过"
        assert _stat(drv, "active_trains")["caption"] == "训练中"


# ---------------------------------------------------------------------------
# 6. Real `RuntimeEngine` + Real Git Worktree + GPU Token Queuing E2E Run
# ---------------------------------------------------------------------------


def _init_git_copy_of_example(dest: Path) -> Path:
    shutil.copytree(NAS_EXAMPLE_DIR, dest)
    env = {
        **os.environ,
        "GIT_AUTHOR_NAME": "Grove Test",
        "GIT_AUTHOR_EMAIL": "test@grove.local",
        "GIT_COMMITTER_NAME": "Grove Test",
        "GIT_COMMITTER_EMAIL": "test@grove.local",
    }
    subprocess.run(["git", "init", "-q"], cwd=dest, env=env, check=True)
    install_host(dest, host=HostName.CLAUDE, method_ref="nas_agent")
    subprocess.run(["git", "add", "-A"], cwd=dest, env=env, check=True)
    subprocess.run(["git", "commit", "-q", "-m", "initial example snapshot"], cwd=dest, env=env, check=True)
    return dest


class TestRealRuntimeEngineWorktreeE2E:
    def test_example_micro_repo_standalone_probe_and_train(self, tmp_path: Path) -> None:
        proj = _init_git_copy_of_example(tmp_path / "nas_proj")
        probe_out = tmp_path / "probe_out.json"
        train_out = tmp_path / "train_out.json"
        env = {**os.environ, "PYTHONPATH": f"{proj / 'src'}:{proj}"}

        subprocess.run(
            [sys.executable, "scripts/probe.py", "--out", str(probe_out)],
            cwd=proj,
            env=env,
            check=True,
        )
        p_data = json.loads(probe_out.read_text(encoding="utf-8"))
        assert p_data["valid"] is True
        assert isinstance(p_data["params"], int) and p_data["params"] > 0
        assert p_data["latency_ms"] > 0.0
        assert 0.0 < p_data["proxy_score"] <= 1.0

        subprocess.run(
            [sys.executable, "scripts/train.py", "--epochs", "25", "--out", str(train_out)],
            cwd=proj,
            env=env,
            check=True,
        )
        t_data = json.loads(train_out.read_text(encoding="utf-8"))
        assert 0.4 <= t_data["accuracy"] <= 1.0
        assert t_data["params"] == p_data["params"]

    def test_full_runtime_engine_e2e_with_git_worktrees_and_gpu_queuing(self, tmp_path: Path) -> None:
        proj = _init_git_copy_of_example(tmp_path / "e2e_nas")
        # Override grove.yml for fast 2-architecture E2E with 1 GPU token (testing real token queuing!)
        (proj / "grove.yml").write_text(
            f"""method: nas_agent
run:
  max_parallel: 3
  seed: 123
  resources:
    gpu:
      tokens: ["0"]
      env:
        CUDA_VISIBLE_DEVICES: "{{tokens}}"
  workspace:
    mounts: ["data"]
    protected_paths: ["scripts/probe.py", "scripts/train.py"]
    env:
      PYTHONPATH: "{{{{ task.workdir }}}}/src:{{{{ task.workdir }}}}"
inputs:
  goal: "Discover compact high-accuracy TinyNet architectures on 4-class spiral+ring dataset"
  probe_cmd: ["{PY_YAML}", "scripts/probe.py", "--out", "$OUTPUT_JSON"]
  train_cmd: ["{PY_YAML}", "scripts/train.py", "--epochs", "35", "--out", "$OUTPUT_JSON"]
  max_architectures: 2
  max_concurrent: 2
  max_coder_retries: 1
  max_params: 2500
  max_latency_ms: 200.0
  proxy_threshold: 0.15
  train_resources: {{"gpu": 1}}
""",
            encoding="utf-8",
        )

        engine = RuntimeEngine(proj)
        started = engine.start_or_resume()
        run_id = started["run_id"]
        rdir = engine.run_dir(run_id)

        # Drive the main-session loop until finished
        deadline = time.time() + 45.0
        arch_variant_counter = 0

        while time.time() < deadline:
            nxt = engine.next_step(run_id)
            if nxt.get("finished") or nxt["status"] == str(RunStatus.FINISHED):
                break

            dispatches = nxt.get("dispatch") or []
            if not dispatches:
                # Wait briefly for detached background probe/train scripts to finish
                engine.wait_for_change(run_id, seconds=2.0)
                continue

            for disp in dispatches:
                tid = disp["task_id"]
                role = disp["role"]
                raw_order = Path(disp["order_path"])
                order_path = raw_order if raw_order.is_absolute() else (proj / raw_order)
                assert order_path.is_file()
                order_text = order_path.read_text(encoding="utf-8")
                task_dir = order_path.parent

                if role == "architect":
                    arch_variant_counter += 1
                    if arch_variant_counter == 1:
                        proposal = {
                            "arch_name": "GatedBottleneck_h20",
                            "base_arch_id": None,
                            "structural_changes": [
                                "Replace wide single-layer MLP with 2-stage GatedBottleneckBlock "
                                "(hidden=20, bottleneck=10)"
                            ],
                            "hypothesis": (
                                "Multiplicative gating + residual bottleneck cuts parameters "
                                "while modeling spiral curvature"
                            ),
                            "expected_tradeoff": "~700 params, higher accuracy",
                        }
                    else:
                        proposal = {
                            "arch_name": "DeepGatedSE_h24",
                            "base_arch_id": "a0001" if "a0001" in order_text else None,
                            "structural_changes": [
                                "Stack two GatedBottleneckBlocks with SqueezeExciteGate channel recalibration "
                                "(hidden=24, bottleneck=12)"
                            ],
                            "hypothesis": "Channel recalibration sharpens radial+angular feature interactions",
                            "expected_tradeoff": "~1100 params, top accuracy",
                        }
                    (task_dir / "proposal.json").write_text(json.dumps(proposal), encoding="utf-8")
                    res = engine.complete_task(run_id, tid, 1, status="ok", summary=f"Proposed {proposal['arch_name']}")
                    assert res["ok"] is True

                elif role == "coder":
                    wt_dir = proj / ".grove" / "wt" / run_id / tid
                    assert wt_dir.is_dir(), f"Expected isolated Git worktree at {wt_dir}"
                    # Mounted dataset must exist inside worktree
                    assert (wt_dir / "data" / "dataset.json").is_file()

                    model_py = wt_dir / "src" / "tinynet" / "model.py"
                    assert model_py.is_file()
                    if "GatedBottleneck_h20" in order_text:
                        model_py.write_text(
                            '''"""Compact gated bottleneck TinyNet variant synthesized in isolated worktree."""

from __future__ import annotations
from tinynet.blocks import GatedBottleneckBlock, LayerNorm, Linear, Module, Sequential


class TinyNet(Module):
    def __init__(self, in_dim: int = 8, num_classes: int = 4) -> None:
        self.net = Sequential(
            [
                Linear(in_dim, 20, seed=11),
                LayerNorm(20),
                GatedBottleneckBlock(20, bottleneck_dim=10, seed=23),
                GatedBottleneckBlock(20, bottleneck_dim=10, seed=37),
                Linear(20, num_classes, seed=53),
            ]
                        )

    def forward(self, x: list[list[float]]) -> list[list[float]]:
        return self.net.forward(x)

    def backward(self, grad_out: list[list[float]]) -> list[list[float]]:
        return self.net.backward(grad_out)

    def parameters(self) -> list[tuple[list[float], list[float]]]:
        return self.net.parameters()


def build_model(in_dim: int = 8, num_classes: int = 4) -> TinyNet:
    return TinyNet(in_dim=in_dim, num_classes=num_classes)
''',
                            encoding="utf-8",
                        )
                        tags = ["gated_bottleneck", "layernorm"]
                    else:
                        model_py.write_text(
                            '''"""Deep gated + SE TinyNet variant synthesized in isolated worktree."""

from __future__ import annotations
from tinynet.blocks import (
    GatedBottleneckBlock,
    LayerNorm,
    Linear,
    Module,
    Sequential,
    SqueezeExciteGate,
)


class TinyNet(Module):
    def __init__(self, in_dim: int = 8, num_classes: int = 4) -> None:
        self.net = Sequential(
            [
                Linear(in_dim, 24, seed=13),
                LayerNorm(24),
                GatedBottleneckBlock(24, bottleneck_dim=12, seed=29),
                SqueezeExciteGate(24, reduction=2, seed=41),
                GatedBottleneckBlock(24, bottleneck_dim=12, seed=59),
                Linear(24, num_classes, seed=71),
            ]
        )

    def forward(self, x: list[list[float]]) -> list[list[float]]:
        return self.net.forward(x)

    def backward(self, grad_out: list[list[float]]) -> list[list[float]]:
        return self.net.backward(grad_out)

    def parameters(self) -> list[tuple[list[float], list[float]]]:
        return self.net.parameters()


def build_model(in_dim: int = 8, num_classes: int = 4) -> TinyNet:
    return TinyNet(in_dim=in_dim, num_classes=num_classes)
''',
                            encoding="utf-8",
                        )
                        tags = ["gated_bottleneck", "squeeze_excite"]

                    (task_dir / "impl.json").write_text(
                        json.dumps(
                            {
                                "modified_files": ["src/tinynet/model.py"],
                                "motif_tags": tags,
                                "summary": "Synthesized gated bottleneck architecture",
                            }
                        ),
                        encoding="utf-8",
                    )
                    res = engine.complete_task(
                        run_id, tid, 1, status="ok", summary="Implemented architecture in worktree"
                    )
                    assert res["ok"] is True

                elif role == "reflector":
                    # Verify CommitInfo diff metadata was passed to reflector!
                    assert "src/tinynet/model.py" in order_text
                    (task_dir / "reflection.json").write_text(
                        json.dumps(
                            {
                                "outcome": "pareto_advance",
                                "motif_tags": ["gated_bottleneck"],
                                "structural_attribution": (
                                    "Gated bottleneck blocks cut params under 1400 while boosting spiral accuracy."
                                ),
                                "actionable_rule": "Combine pre-norm with low-rank gated residual blocks.",
                                "confidence": "high",
                            }
                        ),
                        encoding="utf-8",
                    )
                    res = engine.complete_task(run_id, tid, 1, status="ok", summary="Recorded structural attribution")
                    assert res["ok"] is True

        status = engine.get_status(run_id)
        assert status["status"] == str(RunStatus.FINISHED), f"Run did not finish cleanly: {status}"
        assert status["metrics"]["resource_seconds"].get("gpu", 0.0) > 0.0

        # Verify host repo git status is 100% clean & untouched, while refs/grove/<run_id>/* commits exist!
        git_st = subprocess.run(
            ["git", "status", "--porcelain"],
            cwd=proj,
            capture_output=True,
            text=True,
            check=True,
        )
        assert git_st.stdout.strip() == ""
        git_refs = subprocess.run(
            ["git", "for-each-ref", f"refs/grove/{run_id}"],
            cwd=proj,
            capture_output=True,
            text=True,
            check=True,
        )
        assert f"refs/grove/{run_id}/root" in git_refs.stdout
        assert len(git_refs.stdout.strip().splitlines()) >= 3  # root + 2 coder worktree commits

        # Verify views.json has 0 dropped panel issues and all 5 canonical panels!
        views = json.loads((rdir / "views.json").read_text(encoding="utf-8"))
        assert views["issues"] == []
        assert {p["id"] for p in views["panels"]} == {
            "nas-stats",
            "nas-progress",
            "nas-pareto",
            "nas-lineage",
            "nas-table",
        }
        assert (rdir / "run-page.html").is_file()
        assert (rdir / "summary.json").is_file()

        # The run measured its baseline before it proposed anything, and the runtime recorded it (A9.1, A9.10)
        recorded = json.loads((rdir / "baseline.json").read_text(encoding="utf-8"))
        assert recorded["label"] == "基线：未改动的代码" and recorded["task_id"]
        stats = next(p for p in views["panels"] if p["id"] == "nas-stats")
        rate = next(item for item in stats["data"]["items"] if item["id"] == "probe_pass_rate")
        # Both evaluations came back before the run ended: none is left out as still running
        passed, total = (int(part) for part in rate["compare"].split(" 次评估通过")[0].split(" / "))
        assert total == 2 and rate["value"] == f"{round(100.0 * passed / total):.0f}%"

    def test_real_runtime_probe_nan_abort_triggers_coder_debug_repair(self, tmp_path: Path) -> None:
        """Real `jobrun.py` streaming `watch.abort_regex` catches `loss = NaN` from `probe.py`
        and repairs in worktree."""
        proj = _init_git_copy_of_example(tmp_path / "nan_repair_nas")
        (proj / "grove.yml").write_text(
            f"""method: nas_agent
run:
  max_parallel: 2
  seed: 99
  workspace:
    mounts: ["data"]
    protected_paths: ["scripts/probe.py", "scripts/train.py"]
    env:
      PYTHONPATH: "{{{{ task.workdir }}}}/src:{{{{ task.workdir }}}}"
inputs:
  goal: "Test real streaming NaN abort detection and worktree coder debug repair"
  probe_cmd: ["{PY_YAML}", "scripts/probe.py", "--out", "$OUTPUT_JSON"]
  train_cmd: []
  max_architectures: 1
  max_concurrent: 1
  max_coder_retries: 1
""",
            encoding="utf-8",
        )

        engine = RuntimeEngine(proj)
        run_id = engine.start_or_resume()["run_id"]
        coder_calls = 0
        saw_debug_with_nan = False

        deadline = time.time() + 35.0
        while time.time() < deadline:
            nxt = engine.next_step(run_id)
            if nxt.get("finished") or nxt["status"] == str(RunStatus.FINISHED):
                break
            dispatches = nxt.get("dispatch") or []
            if not dispatches:
                engine.wait_for_change(run_id, seconds=2.0)
                continue

            for disp in dispatches:
                tid = disp["task_id"]
                role = disp["role"]
                raw_op = Path(disp["order_path"])
                order_path = raw_op if raw_op.is_absolute() else (proj / raw_op)
                order_text = order_path.read_text(encoding="utf-8")
                tdir = order_path.parent

                if role == "architect":
                    (tdir / "proposal.json").write_text(
                        json.dumps({"arch_name": "UnstableThenFixedNet", "base_arch_id": None}),
                        encoding="utf-8",
                    )
                    engine.complete_task(run_id, tid, 1, status="ok", summary="proposed")
                elif role == "coder":
                    coder_calls += 1
                    wt_dir = proj / ".grove" / "wt" / run_id / tid
                    model_py = wt_dir / "src" / "tinynet" / "model.py"
                    if coder_calls == 1:
                        # Inject unstable exploding forward pass that triggers real `loss = NaN` in probe.py
                        model_py.write_text(
                            """from tinynet.blocks import Linear, Module
class TinyNet(Module):
    def __init__(self, in_dim=8, num_classes=4):
        self.head = Linear(in_dim, num_classes, seed=1)
    def forward(self, x):
        return [[float('nan')] * 4 for _ in x]
    def backward(self, g):
        return g
    def parameters(self):
        return self.head.parameters()
def build_model(in_dim=8, num_classes=4):
    return TinyNet(in_dim, num_classes)
""",
                            encoding="utf-8",
                        )
                    else:
                        assert "mode=debug" in order_text
                        assert "loss = NaN" in order_text
                        saw_debug_with_nan = True
                        model_py.write_text(
                            """from tinynet.blocks import GatedBottleneckBlock, LayerNorm, Linear, Module, Sequential
class TinyNet(Module):
    def __init__(self, in_dim=8, num_classes=4):
        self.net = Sequential([
            Linear(in_dim, 16, seed=5),
            LayerNorm(16),
            GatedBottleneckBlock(16, bottleneck_dim=8, seed=11),
            Linear(16, num_classes, seed=17),
        ])
    def forward(self, x):
        return self.net.forward(x)
    def backward(self, g):
        return self.net.backward(g)
    def parameters(self):
        return self.net.parameters()
def build_model(in_dim=8, num_classes=4):
    return TinyNet(in_dim, num_classes)
""",
                            encoding="utf-8",
                        )
                    (tdir / "impl.json").write_text(json.dumps({"summary": f"attempt {coder_calls}"}), encoding="utf-8")
                    engine.complete_task(run_id, tid, 1, status="ok", summary="coded")
                elif role == "reflector":
                    (tdir / "reflection.json").write_text(json.dumps({"outcome": "pareto_advance"}), encoding="utf-8")
                    engine.complete_task(run_id, tid, 1, status="ok", summary="reflected")

        assert coder_calls == 2
        assert saw_debug_with_nan is True
        st = engine.get_status(run_id)
        assert st["status"] == str(RunStatus.FINISHED)
        assert st["state"]["architectures"][0]["stage"] == "completed"


class TestAdditionalEdgeCasesAndDownsampling:
    def test_architect_failure_retry_and_train_failure_reflection(self, tmp_path: Path) -> None:
        drv = _HarnessDriver(
            tmp_path,
            overrides={"max_architectures": 2, "max_concurrent": 1, "max_coder_retries": 0, "reflect_mode": "all"},
        )
        # a0001 architect fails once -> retries once -> succeeds; then async train fails with OOM!
        [(a1_try1, _)] = drv.step(Started())
        assert a1_try1 is not None
        [(a1_try2, a1_retry_task)] = drv.fail_task(
            a1_try1,
            reason=FailReason.AGENT_FAILED,
            message="malformed tool call",
        )
        assert a1_try2 is not None and isinstance(a1_retry_task, Task)
        assert a1_retry_task.role == "architect" and a1_retry_task.meta["retry"] == 1

        [(c1_tid, _)] = drv.complete_agent(a1_try2, deliverables={"proposal.json": {"arch_name": "TrainOOMNet"}})
        assert c1_tid is not None
        [(p1_tid, _)] = drv.complete_agent(
            c1_tid,
            deliverables={"impl.json": {}},
            commit=CommitInfo(base_commit="r0", head_commit="c1"),
        )
        assert p1_tid is not None
        [(tr1_tid, _), (a2_tid, _)] = drv.complete_script(
            p1_tid,
            output_json={"params": 1100, "latency_ms": 1.5, "proxy_score": 0.75},
        )
        assert tr1_tid is not None and a2_tid is not None

        # Train fails with OOM -> marks feasible=False, excludes from nas-pareto, dispatches reflector
        [(refl1_tid, refl1_task)] = drv.fail_task(
            tr1_tid,
            reason=FailReason.MATCHED_ABORT,
            matched_line="RuntimeError: CUDA out of memory",
        )
        assert refl1_tid is not None and isinstance(refl1_task, Task) and refl1_task.role == "reflector"
        assert "CUDA out of memory" in refl1_task.brief
        assert all(p["id"] != "nas-pareto" for p in drv.latest_panels)
        drv.complete_agent(refl1_tid, deliverables={"reflection.json": {}})

        # a0002 architect fails twice -> cleanly terminates run without crashing
        [(a2_try2, _)] = drv.fail_task(a2_tid, reason=FailReason.AGENT_ABORTED, message="crash 1")
        assert a2_try2 is not None
        fin_actions = drv.fail_task(a2_try2, reason=FailReason.AGENT_ABORTED, message="crash 2")
        assert len(fin_actions) == 1 and isinstance(fin_actions[0][1], Finish)

    def test_panel_2000_point_downsampling_guard(self, tmp_path: Path) -> None:
        drv = _HarnessDriver(tmp_path, overrides={"max_architectures": 2200, "train_cmd": []})
        drv.step(Started())
        # Populate > 2,050 evaluated architecture records directly in state and trigger Resumed publish
        archs: list[dict[str, Any]] = []
        best_curve: list[list[float]] = []
        attempts: list[list[float]] = []
        cur_best = 0.0
        for idx in range(1, 2055):
            aid = f"a{idx:04d}"
            acc = min(0.99, 0.40 + (idx % 50) * 0.01)
            params = 500 + (idx % 40) * 25
            cur_best = max(cur_best, acc)
            archs.append(
                {
                    "id": aid,
                    "order": idx,
                    "arch_name": f"Net_{idx}",
                    "base_arch_id": f"a{idx - 1:04d}" if idx > 1 else None,
                    "lane": "a0001",
                    "gen": min(idx - 1, 20),
                    "stage": "completed",
                    "feasible": True,
                    "primary_val": acc,
                    "secondary_val": float(params),
                    "params": params,
                    "latency_ms": 1.2,
                    "proxy_score": 0.8,
                    "on_pareto_front": False,
                }
            )
            best_curve.append([idx, cur_best])
            attempts.append([idx, acc])

        drv.state["planned_minted"] = 2200
        drv.state["total_minted"] = 2054
        drv.state["architectures"] = archs
        drv.state["best_curve"] = best_curve
        drv.state["progress_attempts"] = attempts
        drv.state["best_primary"] = cur_best
        drv.state["best_arch_id"] = "a0050"

        # _HarnessDriver.step runs PanelValidator and asserts issues == []!
        drv.step(Resumed(after=1.0))
        by_id = {p["id"]: p for p in drv.latest_panels}
        assert set(by_id.keys()) == {"nas-stats", "nas-progress", "nas-pareto", "nas-lineage", "nas-table"}
        assert "已抽样" in by_id["nas-progress"]["caption"]
        assert "已抽样" in by_id["nas-pareto"]["caption"]
        assert "已抽样" in by_id["nas-lineage"]["caption"]
        assert "已抽样" in by_id["nas-table"]["caption"]

    def test_ac_e4_frontier_only_skips_reflector_on_rejected_and_failed(self, tmp_path: Path) -> None:
        drv = _HarnessDriver(
            tmp_path,
            overrides={
                "max_architectures": 3,
                "max_concurrent": 1,
                "max_params": 1500,
                "max_coder_retries": 0,
                "train_cmd": [],
            },
        )
        assert drv.inputs["reflect_mode"] == "frontier_only"
        # 1. constraint_rejected -> 0 reflector, deterministic lesson recorded, moves directly to a0002
        [(a1, _)] = drv.step(Started())
        assert a1 is not None
        [(c1, _)] = drv.complete_agent(a1, deliverables={"proposal.json": {"arch_name": "TooHeavy"}})
        assert c1 is not None
        [(p1, _)] = drv.complete_agent(c1, deliverables={"impl.json": {}})
        assert p1 is not None
        [(a2, a2_task)] = drv.complete_script(
            p1, output_json={"params": 3000, "latency_ms": 2.0, "proxy_score": 0.9}
        )
        assert a2 is not None and isinstance(a2_task, Task) and a2_task.role == "architect"
        assert drv.state["architectures"][0]["stage"] == "rejected"
        assert len(drv.state["memory"]["lessons"]) == 1

        # 2. probe_failed -> 0 reflector, deterministic lesson recorded, moves directly to a0003
        [(c2, _)] = drv.complete_agent(a2, deliverables={"proposal.json": {"arch_name": "BrokenShape"}})
        assert c2 is not None
        [(p2, _)] = drv.complete_agent(c2, deliverables={"impl.json": {}})
        assert p2 is not None
        [(a3, a3_task)] = drv.fail_task(p2, reason=FailReason.EXIT, message="shape mismatch")
        assert a3 is not None and isinstance(a3_task, Task) and a3_task.role == "architect"
        assert drv.state["architectures"][1]["stage"] == "failed"
        assert len(drv.state["memory"]["lessons"]) == 2

        # 3. feasible frontier candidate -> spawns reflector as expected
        [(c3, _)] = drv.complete_agent(a3, deliverables={"proposal.json": {"arch_name": "FrontierNet"}})
        assert c3 is not None
        [(p3, _)] = drv.complete_agent(c3, deliverables={"impl.json": {}})
        assert p3 is not None
        [(refl, refl_task)] = drv.complete_script(
            p3, output_json={"params": 800, "latency_ms": 0.8, "proxy_score": 0.9, "accuracy": 0.95}
        )
        assert refl is not None and isinstance(refl_task, Task) and refl_task.role == "reflector"
        [(_, fin)] = drv.complete_agent(refl, deliverables={"reflection.json": {"outcome": "pareto_advance"}})
        assert isinstance(fin, Finish)

    def test_ac_e5_coder_forbids_full_probe_in_turn(self, tmp_path: Path) -> None:
        coder_md = (NAS_METHOD_DIR / "agents" / "coder.md").read_text(encoding="utf-8")
        assert "Never run the full `probe_cmd`" in coder_md
        drv = _HarnessDriver(tmp_path, overrides={"max_architectures": 1, "train_cmd": []})
        [(a1, _)] = drv.step(Started())
        assert a1 is not None
        [(_, coder_task)] = drv.complete_agent(a1, deliverables={"proposal.json": {"arch_name": "LeanNet"}})
        assert isinstance(coder_task, Task) and coder_task.role == "coder"
        assert "Do **NOT** run the full `probe_cmd`" in coder_task.brief
