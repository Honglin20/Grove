"""Comprehensive unit, state-machine, panel-contract, and script integration tests for BlockFit."""

from __future__ import annotations

import ast
import importlib.util
import json
import random
import shutil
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
from grove.host.registry import get_host_adapter
from grove.host.templates import split_agent_frontmatter
from grove.plot.validator import PanelValidator
from grove.runtime.loader import load_method
from grove.spec import FailReason, TaskStatus

REPO_ROOT = Path(__file__).resolve().parents[2]
BLOCKFIT_DIR = REPO_ROOT / "methods" / "blockfit"
EXAMPLE_DIR = REPO_ROOT / "examples" / "blockfit-synthetic"


def _load_sub(name: str) -> Any:
    loaded = load_method(REPO_ROOT, "blockfit")
    pkg = loaded.method_cls.__module__.rsplit(".", 1)[0]
    full = f"{pkg}.{name}"
    if full in sys.modules:
        return sys.modules[full]
    spec = importlib.util.spec_from_file_location(full, BLOCKFIT_DIR / f"{name}.py")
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
    """Drives BlockFit while validating every published panel and node panel."""

    def __init__(
        self,
        tmp_path: Path,
        *,
        overrides: Mapping[str, Any] | None = None,
        seed: int = 7,
    ) -> None:
        self.loaded = load_method(REPO_ROOT, "blockfit")
        self.method = self.loaded.method_cls()
        raw_inputs: dict[str, Any] = {
            "research_doc": "research.md",
            "block_target": "model.py::ChannelTransformerBlock",
            "full_train_cmd": [
                "python3",
                "train.py",
                "--out-dir",
                "{out_dir}",
                "--seed",
                "{seed}",
                "--lr-scale",
                "{lr_scale}",
            ],
            "latency_cmd": [
                "python3",
                "measure_block.py",
                "--item-dir",
                "{item_dir}",
                "--onnx",
                "{onnx}",
                "--out-dir",
                "{out_dir}",
            ],
            "primary_metric": "nmse_db",
            "primary_direction": "min",
            "acc_gain": 0.5,
            "acc_gain_mode": "abs",
            "latency_reduction": 0.25,
            "lineages": 2,
            "gpu_slots": 4,
            "calib_fractions": [0.25, 0.5],
            "lr_scales": [0.5, 1.0],
            "max_repair": 2,
            "campaign_candidates": 4,
            **(dict(overrides or {})),
        }
        self.inputs = self.loaded.validate_inputs(raw_inputs)
        self.state: dict[str, Any] = {}
        self.run_dir = tmp_path / "run"
        self.run_dir.mkdir(parents=True, exist_ok=True)
        self.proj_dir = tmp_path / "proj"
        self.proj_dir.mkdir(parents=True, exist_ok=True)
        (self.proj_dir / "research.md").write_text(
            "# Wireless spec\nSkill: /opt/skills/profiler/SKILL.md\n", encoding="utf-8"
        )
        self.paths = RunPaths(
            run_dir=self.run_dir,
            work_dir=self.run_dir / "work",
            method_dir=BLOCKFIT_DIR,
            project_dir=self.proj_dir,
        )
        self.tasks = _MiniTasks()
        self.commits = _MiniCommits()
        self.validator = PanelValidator()
        self.latest_panels: list[dict[str, Any]] = []
        self.node_panels: dict[str, list[dict[str, Any]]] = {}
        self.headlines: list[tuple[str, bool]] = []
        self._seq = 0
        self._wall = 0.0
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
                return float(drv._wall)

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

            def headline(self, text: str, notify: bool = False) -> None:
                drv.headlines.append((text, notify))

            def log(self, text: str) -> None:
                pass

        return _Ctx()

    def make_view(self, task: Task, tid: str | None = None) -> TaskView:
        real_id = tid or f"t-{self._seq:04d}-{task.name[:16]}"
        tdir = self.run_dir / "tasks" / real_id
        tdir.mkdir(parents=True, exist_ok=True)
        tv = TaskView(
            id=real_id,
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
        self._wall += 10.0
        actions = self.method.on_event(self._make_ctx(), event)
        json.dumps(self.state)
        for act in actions:
            if isinstance(act, Task) and act.kind.value == "agent":
                assert "=== BLOCKFIT OBJECTIVE CHARTER" in act.brief
                assert "BLOCKFIT_ORDER_JSON: " in act.brief
        return actions

    def done(
        self,
        task: Task,
        *,
        output_json: Mapping[str, Any] | None = None,
        files: Mapping[str, Any] | None = None,
        commit: CommitInfo | None = None,
        tid: str | None = None,
    ) -> list[Action]:
        tv = self.make_view(task, tid=tid)
        for rel, content in (files or {}).items():
            p = tv.dir / rel
            p.parent.mkdir(parents=True, exist_ok=True)
            if isinstance(content, str):
                p.write_text(content, encoding="utf-8")
            else:
                p.write_text(json.dumps(content), encoding="utf-8")
        ev = TaskDone(task=tv, output_json=dict(output_json or {}), commit=commit)
        return self.send(ev)

    def fail(self, task: Task, msg: str = "boom") -> list[Action]:
        tv = self.make_view(task)
        return self.send(TaskFailed(task=tv, error=TaskError(reason=FailReason.EXIT, message=msg)))


# ---------------------------------------------------------------------------
# 1. StaticPurity, Manifest, Roles, and SKILL.md Rule
# ---------------------------------------------------------------------------


def test_blockfit_manifest_purity_and_roles() -> None:
    loaded = load_method(REPO_ROOT, "blockfit")
    assert loaded.name == "blockfit"

    allowed_roots = set(sys.stdlib_module_names) | {"grove"}
    for py_file in sorted(BLOCKFIT_DIR.glob("*.py")):
        src = py_file.read_text(encoding="utf-8")
        tree = ast.parse(src, filename=str(py_file))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    root = alias.name.split(".")[0]
                    assert root in allowed_roots, f"Disallowed import {alias.name!r} in {py_file.name}"
            elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
                root = node.module.split(".")[0]
                assert root in allowed_roots, f"Disallowed import {node.module!r} in {py_file.name}"
        if py_file.name == "flow.py":
            for node in ast.walk(tree):
                if isinstance(node, ast.Attribute):
                    assert node.attr not in {"write_text", "write_bytes", "mkdir", "Popen"}, (
                        f"flow.py must remain pure; found .{node.attr}"
                    )

    expected_roles = {
        "surveyor",
        "domain_analyst",
        "profiler",
        "hw_analyst",
        "planner",
        "architect",
        "reviewer",
        "notes_writer",
        "campaign_lead",
    }
    agent_files = {p.stem: p for p in (BLOCKFIT_DIR / "agents").glob("*.md")}
    assert set(agent_files) == expected_roles
    claude = get_host_adapter("claude")
    for role, md_path in agent_files.items():
        parsed = split_agent_frontmatter(md_path.read_text(encoding="utf-8"), fallback_name=role)
        compiled = claude.compile_agent_markdown("blockfit", parsed)
        assert f"grove-blockfit-{role}" in compiled


def test_skill_md_has_run_to_completion_rule() -> None:
    skill_text = (REPO_ROOT / "src" / "grove" / "host" / "templates" / "SKILL.md").read_text(encoding="utf-8")
    assert "**Run-to-completion rule (all methods).**" in skill_text
    assert "Never ask the user whether to continue" in skill_text


# ---------------------------------------------------------------------------
# 2. Scoring, Tiers, Distance d, Promotion, and Acceptance Unit Tests
# ---------------------------------------------------------------------------


def test_scoring_tiers_distance_promotion_and_acceptance() -> None:
    scoring = _load_sub("scoring")

    # Latency tiers: base = 1.0 ms, target = 0.75 ms
    assert scoring.tier(0.70, 0.75, 1.0) == "A"
    assert scoring.tier(0.90, 0.75, 1.0) == "B"
    assert scoring.tier(1.20, 0.75, 1.0) == "C"
    assert scoring.tier(1.35, 0.75, 1.0) == "D"

    # Distance d == 0 inside acceptance box; positive outside
    assert scoring.distance(0.6, 0.70, need=0.5, sigma=0.1, l_target=0.75) == 0.0
    d_out = scoring.distance(0.3, 0.75 * 1.1, need=0.5, sigma=0.1, l_target=0.75)
    assert d_out == pytest.approx(3.0, rel=1e-3)

    # 2-seed quantitative acceptance requires mean gain >= need, every seed >= base_mean, and latency <= l_target
    c_good = {"full": {"0": -12.6, "1": -12.8}, "latency": 0.72, "mech_status": "pass"}
    res_ok = scoring.acceptance(c_good, base_mean=-12.0, need_full=0.5, l_target=0.75, direction="min")
    assert res_ok["accepted"] is True

    # Diagnostic mech_status does not bureaucratically block a quantitatively valid candidate
    c_diag_mech = {**c_good, "mech_status": "fail"}
    assert (
        scoring.acceptance(c_diag_mech, base_mean=-12.0, need_full=0.5, l_target=0.75, direction="min")["accepted"]
        is True
    )

    # Fails if block latency misses target
    c_slow = {**c_good, "latency": 0.80}
    assert (
        scoring.acceptance(c_slow, base_mean=-12.0, need_full=0.5, l_target=0.75, direction="min")["accepted"] is False
    )

    # Fails if one seed is worse than baseline mean even if average passes
    c_one_bad_seed = {"full": {"0": -13.5, "1": -11.9}, "latency": 0.72, "mech_status": "pass"}
    assert (
        scoring.acceptance(c_one_bad_seed, base_mean=-12.0, need_full=0.5, l_target=0.75, direction="min")["accepted"]
        is False
    )


def test_auto_fidelity_plan_scales_across_fast_medium_and_heavy_models() -> None:
    state_mod = _load_sub("state")
    cfg = state_mod.derive_config({"block_target": "model.py::Blk"})
    assert cfg["rung1_auto"] is True and cfg["user_fractions"] == []

    fast = state_mod.auto_fidelity_plan(
        {"sec_epoch_full": 0.4, "sec_val": 0.1, "epochs_full": 12, "steps_per_epoch_full": 12}, cfg
    )
    assert fast["regime"] == "fast"
    assert fast["grid"][-1]["ref"] is True and len(fast["grid"]) >= 2

    med = state_mod.auto_fidelity_plan(
        {"sec_epoch_full": 30.0, "sec_val": 2.0, "epochs_full": 40, "steps_per_epoch_full": 80}, cfg
    )
    assert med["regime"] == "medium"
    assert 15.0 <= med["t_r1_target_s"] <= 360.0

    heavy = state_mod.auto_fidelity_plan(
        {"sec_epoch_full": 600.0, "sec_val": 20.0, "epochs_full": 60, "steps_per_epoch_full": 500}, cfg
    )
    assert heavy["regime"] == "heavy"
    assert heavy["t_r1_target_s"] <= 1200.0
    assert int(heavy["full_timeout"].rstrip("s")) >= 4 * 36000


# ---------------------------------------------------------------------------
# 3. Flow State Machine: Never Stops Before Acceptance -> Drain -> Finish
# ---------------------------------------------------------------------------


def _bootstrap_to_search(drv: _Driver, *, use_profiler_agent: bool = False) -> list[Task]:
    actions = drv.send(Started())
    assert len(actions) == 1 and isinstance(actions[0], Task) and actions[0].role == "surveyor"

    actions = drv.done(
        actions[0],
        files={
            "contract.json": {
                "block_target": "model.py::ChannelTransformerBlock",
                "primary_metric": "nmse_db",
                "direction": "min",
                "full_train_cmd": [
                    "python3",
                    "train.py",
                    "--out-dir",
                    "{out_dir}",
                    "--seed",
                    "{seed}",
                    "--lr-scale",
                    "{lr_scale}",
                ],
            }
        },
        commit=CommitInfo(base_commit="aaaa", head_commit="bbbb"),
        tid="t-survey",
    )
    contract_task = next(a for a in actions if isinstance(a, Task) and a.meta.get("step") == "contract")

    actions = drv.done(
        contract_task,
        output_json={
            "passed": True,
            "fingerprint": "fp-locked",
            "block_count": 2,
            "sec_epoch_full": 1.0,
            "sec_val": 0.1,
            "steps_per_epoch_full": 20,
            "epochs_full": 10,
            "ablations": [{"name": "conv_mixer", "category": "token_mixer"}],
        },
    )

    in_flight: dict[str, Task] = {a.name: a for a in actions if isinstance(a, Task)}

    # Complete baseline export -> latency -> hw_analyst (minimal flexible bottleneck_map without rigid schema)
    exp_t = next(t for t in in_flight.values() if t.meta.get("step") == "base_export")
    in_flight.pop(exp_t.name)
    more = drv.done(exp_t, output_json={"export_dir": str(drv.run_dir / "exports"), "items": ["baseline"]})
    for a in more:
        if isinstance(a, Task):
            in_flight[a.name] = a

    lat_t = next(t for t in in_flight.values() if t.meta.get("step") == "base_lat")
    assert (lat_t.role == "profiler") is use_profiler_agent
    in_flight.pop(lat_t.name)
    lat_payload = {
        "items": {
            "baseline": {"latency_ms": 1.0, "ops": [{"op": "Softmax", "time_ms": 0.4, "share": 0.4, "bound": "memory"}]}
        }
    }
    more = drv.done(lat_t, output_json={} if use_profiler_agent else lat_payload, files={"latency.json": lat_payload})
    for a in more:
        if isinstance(a, Task):
            in_flight[a.name] = a

    hw_t = next(t for t in in_flight.values() if t.meta.get("step") == "hw")
    in_flight.pop(hw_t.name)
    more = drv.done(
        hw_t,
        files={
            "bottleneck_map.json": {"summary": "softmax memory bound"},
            "hw_rules.json": {"rules": []},
        },
    )
    for a in more:
        if isinstance(a, Task):
            in_flight[a.name] = a

    # Complete domain -> domain_check
    dom_t = next(t for t in in_flight.values() if t.meta.get("step") == "domain")
    in_flight.pop(dom_t.name)
    cf_file = drv.run_dir / "tasks" / "t-dom" / "counterfactuals.py"
    cf_file.parent.mkdir(parents=True, exist_ok=True)
    cf_file.write_text("def scramble(b, rng): return b\n", encoding="utf-8")
    more = drv.done(
        dom_t,
        tid="t-dom",
        files={
            "domain_model.json": {
                "task_anatomy": {"problem": "OFDM channel estimation"},
                "derivations": [
                    {
                        "id": "D1",
                        "chain": ["multipath L<<N", "-> delay sparsity", "-> IDFT tap crop"],
                        "testable": {"fn": "domain_probe.py::probe", "expect": {"op": ">=", "value": 0.8}},
                        "counterfactual": "counterfactuals.py::scramble",
                    }
                ],
            },
            "domain_probe.py": "def probe(api): return 0.95\n",
            "counterfactuals.py": "def scramble(b, rng): return b\n",
            "invariants.py": "",
        },
    )
    for a in more:
        if isinstance(a, Task):
            in_flight[a.name] = a

    dchk_t = next(t for t in in_flight.values() if t.meta.get("step") == "domain_check")
    in_flight.pop(dchk_t.name)
    more = drv.done(
        dchk_t,
        output_json={
            "confirmed": ["D1"],
            "refuted": [],
            "counterfactuals_ok": ["counterfactuals.py::scramble"],
            "hard_invariants": [],
        },
    )
    for a in more:
        if isinstance(a, Task):
            in_flight[a.name] = a

    # Complete baseline full x2 and all calib jobs until calib_plan appears
    while True:
        step_tasks = [t for t in list(in_flight.values()) if t.meta.get("step") in {"base_full", "calib"}]
        if not step_tasks:
            break
        t = step_tasks[0]
        in_flight.pop(t.name)
        val = -10.0 if t.meta.get("step") == "base_full" else -9.0
        more = drv.done(t, output_json={"metric": val, "nmse_db": val})
        for a in more:
            if isinstance(a, Task):
                in_flight[a.name] = a

    cplan_t = next(t for t in in_flight.values() if t.meta.get("step") == "calib_plan")
    in_flight.pop(cplan_t.name)
    more = drv.done(
        cplan_t,
        output_json={
            "rung1": {"fraction": 0.25, "epochs": 2, "cost_s": 5.0, "sigma": 0.1, "tau": 0.8},
            "rung2": {"fraction": 0.5, "epochs": 6, "cost_s": 15.0, "sigma": 0.08},
            "baseline_r1": -9.0,
            "kappa": 1.0,
            "slow_start": ["normalization"],
        },
    )
    for a in more:
        if isinstance(a, Task):
            in_flight[a.name] = a

    # Drain baseline rung2 jobs (and any baseline full jobs triggered when best_lr != 1) and diagnose -> plan
    while True:
        r2_tasks = [t for t in list(in_flight.values()) if t.meta.get("step") in {"base_r2", "base_full"}]
        if not r2_tasks:
            break
        t = r2_tasks[0]
        in_flight.pop(t.name)
        val = -10.0 if t.meta.get("step") == "base_full" else -9.5
        more = drv.done(t, output_json={"metric": val})
        for a in more:
            if isinstance(a, Task):
                in_flight[a.name] = a

    diag_t = next(t for t in in_flight.values() if t.meta.get("step") == "diagnose")
    in_flight.pop(diag_t.name)
    more = drv.done(diag_t, output_json={"diagnosis_md": str(drv.run_dir / "diagnosis.md"), "headline": "ready"})
    for a in more:
        if isinstance(a, Task):
            in_flight[a.name] = a

    # Planner returns 1 free-form custom category direction (topped up automatically without retry nitpicks!)
    plan_t = next(t for t in in_flight.values() if t.meta.get("step") == "plan")
    in_flight.pop(plan_t.name)
    more = drv.done(
        plan_t,
        files={
            "directions.json": {
                "directions": [
                    {
                        "id": "L1",
                        "title": "Delay-domain tap projection",
                        "category": "custom_delay_subspace",
                        "hypothesis": "Constant IDFT tap crop",
                    }
                ]
            }
        },
    )
    for a in more:
        if isinstance(a, Task):
            in_flight[a.name] = a
    assert drv.state["phase"] == "search"
    return list(in_flight.values())


def test_flow_attention_only_when_baseline_unrunnable(tmp_path: Path) -> None:
    drv = _Driver(tmp_path, overrides={"max_repair": 2})
    [s1] = drv.send(Started())
    assert isinstance(s1, Task)
    [c1] = drv.done(s1, files={"contract.json": {}})
    [s2] = drv.done(c1, output_json={"passed": False, "failures": ["broken loader"]})
    assert isinstance(s2, Task) and s2.role == "surveyor"
    [c2] = drv.done(s2, files={"contract.json": {}})
    [att] = drv.done(c2, output_json={"passed": False, "failures": ["still broken"]})
    assert isinstance(att, Attention)


def test_flow_autonomous_discovery_never_stops_before_quantitative_accept(tmp_path: Path) -> None:
    drv = _Driver(
        tmp_path,
        overrides={
            "primary_metric": "",
            "full_train_cmd": [],
            "calib_fractions": [],
            "rung1_job_target": "auto",
            "latency_cmd": [],
            "campaign_candidates": 1,
        },
    )
    tasks = _bootstrap_to_search(drv, use_profiler_agent=True)
    assert drv.state["cfg"]["metric"] == "nmse_db"
    assert drv.state["calib"]["auto_plan"]["regime"] == "fast"
    in_flight: dict[str, Task] = {t.name: t for t in tasks}

    def _add(acts: Sequence[Action]) -> list[Finish | Attention]:
        terms: list[Finish | Attention] = []
        for a in acts:
            if isinstance(a, Task):
                in_flight[a.name] = a
            elif isinstance(a, (Finish, Attention)):
                terms.append(a)
        return terms

    # Candidate 1: tier-A latency (0.65 <= 0.75) and strong rung2, BUT full-data 2-seed gain (0.3 < 0.5)
    # misses target -> MUST NOT Finish!
    p1 = next(t for t in in_flight.values() if t.meta.get("step") == "propose" and t.meta.get("cand") == "c0001")
    in_flight.pop(p1.name)
    assert (
        _add(
            drv.done(
                p1,
                tid="t-arch-c0001",
                files={
                    "plan.md": "# Delay crop",
                    "hypothesis.json": {
                        "title": "Partial delay crop",
                        "category": "custom_delay",
                        "derivation_ids": ["D1"],
                    },
                },
            )
        )
        == []
    )

    chk1 = next(t for t in in_flight.values() if t.meta.get("step") == "check" and t.meta.get("cand") == "c0001")
    rev1 = next(t for t in in_flight.values() if t.meta.get("step") == "review" and t.meta.get("cand") == "c0001")
    in_flight.pop(chk1.name)
    in_flight.pop(rev1.name)
    assert (
        _add(
            drv.done(
                chk1,
                output_json={"ok": True, "export_dir": "/tmp/e1", "graph_hash": "gh1", "params": 4000, "macs": 200000},
            )
        )
        == []
    )
    assert _add(drv.done(rev1, files={"review.json": {"verdict": "pass", "physics_ok": True, "novelty": 3}})) == []

    lat1 = next(t for t in in_flight.values() if t.meta.get("step") == "lat" and t.meta.get("cand") == "c0001")
    assert lat1.role == "profiler"
    in_flight.pop(lat1.name)
    assert _add(drv.done(lat1, files={"latency.json": {"items": {"cand": {"latency_ms": 0.65, "ops": []}}}})) == []

    r1_1 = next(t for t in in_flight.values() if t.meta.get("step") == "r1" and t.meta.get("cand") == "c0001")
    in_flight.pop(r1_1.name)
    assert _add(drv.done(r1_1, output_json={"metric": -9.8})) == []

    # Campaign review triggered after 1 evaluated candidate -> must NOT stop or emit Attention!
    camp_t = next(t for t in in_flight.values() if t.meta.get("step") == "campaign")
    in_flight.pop(camp_t.name)
    assert (
        _add(drv.done(camp_t, files={"campaign.json": {"retire": [], "directions": [], "domain_refresh": False}})) == []
    )
    assert drv.state["campaign"]["index"] == 2
    assert drv.state["phase"] == "search"

    while True:
        r2s = [t for t in list(in_flight.values()) if t.meta.get("step") == "r2" and t.meta.get("cand") == "c0001"]
        if not r2s:
            break
        t = r2s[0]
        in_flight.pop(t.name)
        assert _add(drv.done(t, output_json={"metric": -10.4})) == []

    for step_name, val in (("full", -10.3), ("full", -10.3), ("base_cf", -8.0), ("mech", -8.2)):
        t = next(
            x
            for x in list(in_flight.values())
            if x.meta.get("step") == step_name and (step_name == "base_cf" or x.meta.get("cand") == "c0001")
        )
        in_flight.pop(t.name)
        assert _add(drv.done(t, output_json={"metric": val})) == []

    assert drv.state["accepted"] == []
    assert drv.state["drift"] == 1
    assert drv.state["phase"] == "search"

    # Candidate 2: passes full-data 2-seed accuracy (-11.4, -11.3 vs -10.0) AND single-block latency (0.58 <= 0.75)
    # -> Finish(accepted)!
    p2 = next(t for t in in_flight.values() if t.meta.get("step") == "propose" and t.meta.get("cand") == "c0002")
    in_flight.pop(p2.name)
    assert (
        _add(
            drv.done(
                p2,
                tid="t-arch-c0002",
                files={
                    "plan.md": "# Constant-IDFT 8-tap mixer",
                    "hypothesis.json": {
                        "title": "IDFT 8-tap mixer",
                        "category": "representation",
                        "derivation_ids": ["D1"],
                    },
                },
            )
        )
        == []
    )

    chk2 = next(t for t in in_flight.values() if t.meta.get("step") == "check" and t.meta.get("cand") == "c0002")
    rev2 = next(t for t in in_flight.values() if t.meta.get("step") == "review" and t.meta.get("cand") == "c0002")
    in_flight.pop(chk2.name)
    in_flight.pop(rev2.name)
    assert (
        _add(
            drv.done(
                chk2,
                output_json={"ok": True, "export_dir": "/tmp/e2", "graph_hash": "gh2", "params": 3200, "macs": 120000},
            )
        )
        == []
    )
    assert _add(drv.done(rev2, files={"review.json": {"verdict": "pass", "physics_ok": True, "novelty": 5}})) == []

    lat2 = next(t for t in in_flight.values() if t.meta.get("step") == "lat" and t.meta.get("cand") == "c0002")
    in_flight.pop(lat2.name)
    assert _add(drv.done(lat2, files={"latency.json": {"items": {"cand": {"latency_ms": 0.58, "ops": []}}}})) == []

    r1_2 = next(t for t in in_flight.values() if t.meta.get("step") == "r1" and t.meta.get("cand") == "c0002")
    in_flight.pop(r1_2.name)
    assert _add(drv.done(r1_2, output_json={"metric": -9.9})) == []

    while True:
        r2s = [t for t in list(in_flight.values()) if t.meta.get("step") == "r2" and t.meta.get("cand") == "c0002"]
        if not r2s:
            break
        t = r2s[0]
        in_flight.pop(t.name)
        assert _add(drv.done(t, output_json={"metric": -10.6})) == []

    for step_name, val in (("full", -11.4), ("full", -11.3), ("mech", -8.0)):
        t = next(
            x for x in list(in_flight.values()) if x.meta.get("step") == step_name and x.meta.get("cand") == "c0002"
        )
        in_flight.pop(t.name)
        assert _add(drv.done(t, output_json={"metric": val})) == []

    assert drv.state["cands"]["c0002"]["mech_status"] == "pass"
    assert drv.state["accepted"] == ["c0002"]
    assert drv.state["phase"] == "drain"

    fin_t = next(t for t in in_flight.values() if t.meta.get("step") == "final")
    in_flight.pop(fin_t.name)
    terms = _add(drv.done(fin_t, output_json={"report": str(drv.run_dir / "final_report.md")}))
    assert len(terms) == 1 and isinstance(terms[0], Finish)
    assert terms[0].reason == "accepted"
    assert terms[0].task_id == "t-arch-c0002"


# ---------------------------------------------------------------------------
# 4. Real Script Integration Test on examples/blockfit-synthetic (Git + Torch + ONNX)
# ---------------------------------------------------------------------------


DELAY_BLOCK_REPLACEMENT = '''
class ChannelTransformerBlock(nn.Module):
    """Physics-grounded constant-IDFT 8-tap delay-domain denoising & mixing block (16-aligned FP32)."""

    def __init__(self, d_model: int = D_MODEL, n_heads: int = 4, d_ff: int = 32) -> None:
        super().__init__()
        self.d_model = d_model
        n_taps = 8
        k = torch.arange(N_SUBCARRIERS, dtype=torch.float32).unsqueeze(1)
        tau = torch.arange(n_taps, dtype=torch.float32).unsqueeze(0)
        ang = 2.0 * math.pi * k * tau / float(N_SUBCARRIERS)
        # Orthonormal truncated Fourier basis P (Nf x K) and P^T (K x Nf) -> low-pass delay-tap projection
        basis_cos = torch.cos(ang) * math.sqrt(2.0 / N_SUBCARRIERS)
        basis_sin = torch.sin(ang) * math.sqrt(2.0 / N_SUBCARRIERS)
        proj_basis = torch.cat([basis_cos, basis_sin[:, 1:]], dim=1)  # (32, 15)
        q_mat, _ = torch.linalg.qr(proj_basis)
        self.register_buffer("to_delay", q_mat.T.contiguous())   # (15, 32)
        self.register_buffer("to_freq", q_mat.contiguous())      # (32, 15)
        self.bn = nn.BatchNorm1d(d_model)
        self.tap_mix = nn.Linear(d_model, d_model)
        self.ff1 = nn.Linear(d_model, 32)
        self.ff2 = nn.Linear(32, d_model)

    def forward(self, x: torch.Tensor) -> torch.Tensor:
        h = self.bn(x.transpose(1, 2))
        taps = torch.matmul(h, self.to_delay.T).transpose(1, 2)  # (B, 15, C)
        taps = F.relu(self.tap_mix(taps))
        clean_freq = torch.matmul(taps.transpose(1, 2), self.to_freq.T).transpose(1, 2)
        x = x + clean_freq
        return x + self.ff2(F.relu(self.ff1(x)))
'''


def test_blockfit_scripts_end_to_end_on_synthetic_repo(tmp_path: Path) -> None:
    proj = shutil.copytree(EXAMPLE_DIR, tmp_path / "ofdm", ignore=shutil.ignore_patterns("__pycache__"))
    for git_args in (
        ["init", "-q"],
        ["config", "user.name", "BlockFitTest"],
        ["config", "user.email", "test@example.invalid"],
        ["add", "."],
        ["commit", "-qm", "baseline"],
    ):
        subprocess.run(["git", *git_args], cwd=proj, check=True)
    base_sha = subprocess.run(
        ["git", "rev-parse", "HEAD"], cwd=proj, capture_output=True, text=True, check=True
    ).stdout.strip()

    scripts = BLOCKFIT_DIR / "scripts"
    out_root = tmp_path / "out"

    # 1. Contract check
    cc = subprocess.run(
        [
            sys.executable,
            str(scripts / "contract_check.py"),
            "--block-target",
            "model.py::ChannelTransformerBlock",
            "--metric",
            "nmse_db",
            "--full-train-cmd",
            json.dumps(
                ["python", "train.py", "--out-dir", "{out_dir}", "--seed", "{seed}", "--lr-scale", "{lr_scale}"]
            ),
            "--fractions",
            "[0.25, 0.5]",
            "--out",
            str(out_root / "cc"),
        ],
        cwd=proj,
        capture_output=True,
        text=True,
        check=True,
    )
    cc_rep = json.loads(cc.stdout.strip().splitlines()[-1])
    assert cc_rep["passed"] is True
    fp = cc_rep["fingerprint"]

    # 2. Baseline block export + latency
    exp = subprocess.run(
        [
            sys.executable,
            str(scripts / "export_block.py"),
            "--block-target",
            "model.py::ChannelTransformerBlock",
            "--out",
            str(out_root / "bexp"),
        ],
        cwd=proj,
        capture_output=True,
        text=True,
        check=True,
    )
    exp_rep = json.loads(exp.stdout.strip().splitlines()[-1])
    lat_cmd = json.dumps(
        ["python", "measure_block.py", "--item-dir", "{item_dir}", "--onnx", "{onnx}", "--out-dir", "{out_dir}"]
    )
    lat = subprocess.run(
        [
            sys.executable,
            str(scripts / "latency_run.py"),
            "--export-dir",
            exp_rep["export_dir"],
            "--cmd",
            lat_cmd,
            "--out",
            str(out_root / "blat"),
        ],
        cwd=proj,
        capture_output=True,
        text=True,
        check=True,
    )
    base_lat = json.loads(lat.stdout.strip().splitlines()[-1])["items"]["baseline"]["latency_ms"]
    assert base_lat > 0.5

    # 3. Domain check on real multipath data
    dom_dir = tmp_path / "dom"
    dom_dir.mkdir()
    (dom_dir / "domain_model.json").write_text(
        json.dumps(
            {
                "derivations": [
                    {
                        "id": "D1",
                        "chain": [
                            "4-path OFDM channel",
                            "-> low-tap Fourier concentration",
                            "-> constant delay projection",
                        ],
                        "testable": {"fn": "domain_probe.py::low_tap_ratio", "expect": {"op": ">=", "value": 0.6}},
                        "counterfactual": "counterfactuals.py::scramble_freq",
                    }
                ]
            }
        ),
        encoding="utf-8",
    )
    (dom_dir / "domain_probe.py").write_text(
        "import torch\n"
        "def low_tap_ratio(api):\n"
        "    b = next(api.batches(1))\n"
        "    y = b[0]\n"
        "    yc = torch.complex(y[..., 0], y[..., 1])\n"
        "    taps = torch.fft.ifft(yc, dim=1)\n"
        "    e = (taps.abs() ** 2).sum(dim=0)\n"
        "    return float(e[:8].sum() / e.sum())\n",
        encoding="utf-8",
    )
    (dom_dir / "counterfactuals.py").write_text(
        "import torch\n"
        "def scramble_freq(batch, rng):\n"
        "    perm = list(range(batch[0].shape[1]))\n"
        "    rng.shuffle(perm)\n"
        "    idx = torch.tensor(perm, dtype=torch.long)\n"
        "    return (batch[0][:, idx], batch[1][:, idx], batch[2])\n",
        encoding="utf-8",
    )
    dc = subprocess.run(
        [
            sys.executable,
            str(scripts / "domain_check.py"),
            "--domain-dir",
            str(dom_dir),
            "--block-target",
            "model.py::ChannelTransformerBlock",
            "--out",
            str(out_root / "dc"),
        ],
        cwd=proj,
        capture_output=True,
        text=True,
        check=True,
    )
    dc_rep = json.loads(dc.stdout.strip().splitlines()[-1])
    assert dc_rep["confirmed"] == ["D1"]
    assert dc_rep["counterfactuals_ok"] == ["counterfactuals.py::scramble_freq"]

    # 4. Out-of-scope edit to outer model must be flagged as violation with generic feedback
    orig_model = (proj / "model.py").read_text(encoding="utf-8")
    (proj / "model.py").write_text(orig_model.replace("n_layers: int = 2", "n_layers: int = 3"), encoding="utf-8")
    bad_chk = subprocess.run(
        [
            sys.executable,
            str(scripts / "cand_check.py"),
            "--block-target",
            "model.py::ChannelTransformerBlock",
            "--base-commit",
            base_sha,
            "--fingerprint",
            fp,
            "--known-hashes",
            json.dumps([exp_rep["graph_hash"]]),
            "--out",
            str(out_root / "bad_cand"),
        ],
        cwd=proj,
        capture_output=True,
        text=True,
        check=True,
    )
    bad_rep = json.loads(bad_chk.stdout.strip().splitlines()[-1])
    assert bad_rep["ok"] is False and bad_rep["violation"] is True

    # 5. Valid in-scope physics + hardware block replacement passes cand_check and cuts block latency >35%
    before_cls, rest = orig_model.split("class ChannelTransformerBlock", 1)
    _, after_cls = rest.split("class OFDMChannelEstimator", 1)
    new_model_src = before_cls + DELAY_BLOCK_REPLACEMENT.lstrip() + "\n\nclass OFDMChannelEstimator" + after_cls
    (proj / "model.py").write_text(new_model_src, encoding="utf-8")

    good_chk = subprocess.run(
        [
            sys.executable,
            str(scripts / "cand_check.py"),
            "--block-target",
            "model.py::ChannelTransformerBlock",
            "--base-commit",
            base_sha,
            "--fingerprint",
            fp,
            "--known-hashes",
            json.dumps([exp_rep["graph_hash"]]),
            "--out",
            str(out_root / "good_cand"),
        ],
        cwd=proj,
        capture_output=True,
        text=True,
        check=True,
    )
    good_rep = json.loads(good_chk.stdout.strip().splitlines()[-1])
    assert good_rep["ok"] is True, good_rep

    clat = subprocess.run(
        [
            sys.executable,
            str(scripts / "latency_run.py"),
            "--export-dir",
            good_rep["export_dir"],
            "--cmd",
            lat_cmd,
            "--out",
            str(out_root / "clat"),
        ],
        cwd=proj,
        capture_output=True,
        text=True,
        check=True,
    )
    cand_lat = json.loads(clat.stdout.strip().splitlines()[-1])["items"]["cand"]["latency_ms"]
    assert cand_lat < 0.65 * base_lat


def test_visualization_suite_renders_all_latency_and_progress_charts(tmp_path: Path) -> None:
    from grove.plot import render_panel

    drv = _Driver(
        tmp_path,
        overrides={
            "latency_cmd": [],
            "acc_gain": 0.5,
            "latency_reduction": 0.25,
            "lineages": 2,
            "campaign_candidates": 4,
        },
    )
    in_flight: dict[str, Task] = {t.name: t for t in _bootstrap_to_search(drv, use_profiler_agent=True)}
    # Record baseline breakdown so regime comparison includes baseline + candidates
    drv.state["baseline"]["breakdown2"] = {"1": {"snr_low": -6.0, "snr_mid": -10.0, "snr_high": -14.0}}

    # Evaluate c0001 through R1 + R2 + Full with real op timings and regime breakdowns
    p1 = next(t for t in in_flight.values() if t.meta.get("step") == "propose" and t.meta.get("cand") == "c0001")
    in_flight.pop(p1.name)
    for a in drv.done(
        p1,
        tid="t-vis-c1",
        files={
            "plan.md": "# IDFT tap mixer",
            "hypothesis.json": {"title": "IDFT tap mixer", "category": "representation", "derivation_ids": ["D1"]},
        },
    ):
        if isinstance(a, Task):
            in_flight[a.name] = a

    chk1 = next(t for t in in_flight.values() if t.meta.get("step") == "check" and t.meta.get("cand") == "c0001")
    rev1 = next(t for t in in_flight.values() if t.meta.get("step") == "review" and t.meta.get("cand") == "c0001")
    in_flight.pop(chk1.name)
    in_flight.pop(rev1.name)
    for a in drv.done(
        chk1,
        output_json={"ok": True, "export_dir": "/tmp/v1", "graph_hash": "vgh1", "params": 3100, "macs": 110000},
    ):
        if isinstance(a, Task):
            in_flight[a.name] = a
    for a in drv.done(rev1, files={"review.json": {"verdict": "pass", "physics_ok": True, "novelty": 5}}):
        if isinstance(a, Task):
            in_flight[a.name] = a

    lat1 = next(t for t in in_flight.values() if t.meta.get("step") == "lat" and t.meta.get("cand") == "c0001")
    in_flight.pop(lat1.name)
    cand_ops = [
        {"op": "Softmax", "time_ms": 0.05, "share": 0.08, "bound": "memory"},
        {"op": "MatMul", "time_ms": 0.35, "share": 0.56, "bound": "compute"},
        {"op": "BatchNorm", "time_ms": 0.12, "share": 0.19, "bound": "memory"},
    ]
    for a in drv.done(lat1, files={"latency.json": {"items": {"cand": {"latency_ms": 0.62, "ops": cand_ops}}}}):
        if isinstance(a, Task):
            in_flight[a.name] = a

    r1_1 = next(t for t in in_flight.values() if t.meta.get("step") == "r1" and t.meta.get("cand") == "c0001")
    in_flight.pop(r1_1.name)
    bd1 = {"snr_low": -7.1, "snr_mid": -10.8, "snr_high": -14.6}
    for a in drv.done(r1_1, output_json={"metric": -9.9, "breakdown": bd1}):
        if isinstance(a, Task):
            in_flight[a.name] = a

    while True:
        r2s = [t for t in list(in_flight.values()) if t.meta.get("step") == "r2" and t.meta.get("cand") == "c0001"]
        if not r2s:
            break
        t = r2s[0]
        in_flight.pop(t.name)
        for a in drv.done(t, output_json={"metric": -10.7, "breakdown": bd1}):
            if isinstance(a, Task):
                in_flight[a.name] = a

    for step_name, val in (("full", -11.2), ("full", -11.1)):
        t = next(
            x for x in list(in_flight.values()) if x.meta.get("step") == step_name and x.meta.get("cand") == "c0001"
        )
        in_flight.pop(t.name)
        drv.done(t, output_json={"metric": val})

    by_id = {p["id"]: p for p in drv.latest_panels}
    expected_ids = {
        "blockfit-stats",
        "blockfit-graph",
        "blockfit-latency-progress",
        "blockfit-progress",
        "blockfit-pareto-full",
        "blockfit-pareto-r2",
        "blockfit-pareto-r1",
        "blockfit-op-breakdown",
        "blockfit-latency-stems",
        "blockfit-fastest-bars",
        "blockfit-regime-grouped",
        "blockfit-candidates",
        "blockfit-lineages",
        "blockfit-brief",
    }
    assert expected_ids.issubset(set(by_id)), f"Missing panels: {expected_ids - set(by_id)}"
    assert len(by_id["blockfit-pareto-full"]["views"]) == 3
    assert len(by_id["blockfit-op-breakdown"]["views"]) == 2

    # Every published panel (and every sub-view + per-node drawer panel) renders cleanly through grove.plot
    for panel in drv.latest_panels:
        html = render_panel(panel)
        assert isinstance(html, str) and len(html) > 20
        for view in panel.get("views") or ():
            sub_panel = {
                "id": f"{panel['id']}-view",
                "type": view.get("type") or panel["type"],
                "title": view.get("title") or panel.get("title") or "",
                "data": view["data"],
            }
            sub_html = render_panel(sub_panel)
            assert isinstance(sub_html, str) and len(sub_html) > 20

    assert "c0001" in drv.node_panels
    node_ids = {np["id"] for np in drv.node_panels["c0001"]}
    assert {"node-ops", "node-summary"}.issubset(node_ids)
    for np in drv.node_panels["c0001"]:
        assert len(render_panel(np)) > 20
