"""Unit, 7-island customs, Skill/MCP high-concurrency, panel-contract, and E2E cache-reuse tests for SimBridge."""

from __future__ import annotations

import ast
import importlib.util
import json
import random
import shutil
import subprocess
import sys
import time
from collections.abc import Iterable, Mapping, Sequence
from pathlib import Path
from typing import Any

import pytest
import yaml

from grove.api import (
    Action,
    CommitInfo,
    CommitQueryProtocol,
    ContextProtocol,
    Finish,
    Note,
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
from grove.runtime.orders import parse_order_header
from grove.runtime.run import RuntimeEngine
from grove.spec import FailReason, HostName, TaskStatus

REPO_ROOT = Path(__file__).resolve().parents[2]
SIMBRIDGE_DIR = REPO_ROOT / "methods" / "simbridge"
EXAMPLE_DIR = REPO_ROOT / "examples" / "simbridge-synthetic"


def _load_sub(name: str) -> Any:
    loaded = load_method(REPO_ROOT, "simbridge")
    pkg = loaded.method_cls.__module__.rsplit(".", 1)[0]
    full = f"{pkg}.{name}"
    if full in sys.modules:
        return sys.modules[full]
    spec = importlib.util.spec_from_file_location(full, SIMBRIDGE_DIR / f"{name}.py")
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
        statuses = (
            None
            if status is None
            else ({str(status)} if isinstance(status, (str, TaskStatus)) else {str(s) for s in status})
        )
        names = None if name is None else ({name} if isinstance(name, str) else set(name))
        out = []
        for tv in self._items.values():
            if statuses is not None and str(tv.status) not in statuses:
                continue
            if names is not None and tv.name not in names:
                continue
            out.append(tv)
        return out


class _MiniCommits(CommitQueryProtocol):
    def get(self, task_id: str) -> CommitInfo | None:
        return None


class _Driver:
    """In-memory state-machine driver that validates every published global & node panel."""

    def __init__(self, tmp_path: Path, overrides: Mapping[str, Any] | None = None) -> None:
        self.loaded = load_method(REPO_ROOT, "simbridge")
        self.method = self.loaded.method_cls()
        raw_inputs: dict[str, Any] = {
            "sim_dir": "wireless_sim_repo",
            "goal": "Bridge val_mse vs sim_gain_db gap across 7 islands and beat M000 & WB_BASE.",
            "train_cmd": ["$GROVE_PYTHON", "train.py", "--out-dir", "{out_dir}", "--seed", "{seed}"],
            "sim_cmd": [
                "$GROVE_PYTHON",
                "sim.py",
                "--model-dir",
                "{model_dir}",
                "--sim-dir",
                "{sim_dir}",
                "--out-dir",
                "{out_dir}",
            ],
            "train_metric": "val_mse",
            "train_direction": "min",
            "sim_metric": "sim_gain_db",
            "sim_direction": "max",
            "parallel_scientists": 2,
            "train_slots": 0,
            "sim_slots": 0,
            "report_every_sims": 2,
            "min_prospective_trials": 2,
            "max_repair": 2,
            **(dict(overrides or {})),
        }
        self.inputs = self.loaded.validate_inputs(raw_inputs)
        self.state: dict[str, Any] = {}
        self.run_dir = tmp_path / "run"
        self.proj_dir = tmp_path / "proj"
        (self.proj_dir / "wireless_sim_repo").mkdir(parents=True, exist_ok=True)
        (self.run_dir / "work").mkdir(parents=True, exist_ok=True)
        self.paths = RunPaths(
            run_dir=self.run_dir,
            work_dir=self.run_dir / "work",
            method_dir=SIMBRIDGE_DIR,
            project_dir=self.proj_dir,
        )
        self.tasks = _MiniTasks()
        self.commits = _MiniCommits()
        self.validator = PanelValidator()
        self.latest_panels: list[dict[str, Any]] = []
        self.node_panels: dict[str, list[dict[str, Any]]] = {}
        self.baseline_record: dict[str, Any] | None = None
        self._seq = 0
        self.wall = 0.0

    def _ctx(self) -> ContextProtocol:
        drv = self

        class _Ctx:
            state = drv.state
            inputs = drv.inputs
            env: Mapping[str, str] = {}
            paths = drv.paths
            tasks = drv.tasks
            commits = drv.commits
            rng = random.Random(42 + drv._seq)

            @property
            def wall_seconds(self) -> float:
                return drv.wall

            @property
            def baseline(self) -> Mapping[str, Any] | None:
                return drv.baseline_record

            def set_baseline(self, label: str | None, metrics: Mapping[str, Any], task_id: str | None = None) -> None:
                drv.baseline_record = {"label": label, "metrics": dict(metrics), "task_id": task_id}

            def publish(self, panels: Sequence[Mapping[str, Any]]) -> list[Any]:
                accepted, issues = drv.validator.validate_panels(panels)
                assert not issues, f"Rejected global panels: {issues}"
                drv.latest_panels = accepted
                return []

            def publish_node(self, node_id: str, panels: Sequence[Mapping[str, Any]]) -> list[Any]:
                accepted, issues = drv.validator.validate_panels(panels)
                assert not issues, f"Rejected node panels for {node_id}: {issues}"
                drv.node_panels[node_id] = accepted
                return []

            def headline(self, text: str, notify: bool = False) -> None:
                pass

            def log(self, text: str) -> None:
                pass

        return _Ctx()  # type: ignore[return-value]

    def register(self, actions: Sequence[Action]) -> list[Task]:
        out: list[Task] = []
        for act in actions:
            if isinstance(act, Task):
                self._seq += 1
                tid = f"t-{self._seq:04d}"
                tdir = self.run_dir / "tasks" / tid
                tdir.mkdir(parents=True, exist_ok=True)
                tv = TaskView(
                    id=tid,
                    name=act.name,
                    kind=act.kind,
                    status=TaskStatus.RUNNING,
                    dir=tdir,
                    role=act.role,
                    title=act.title,
                    meta=act.meta,
                    dispatch=1,
                )
                self.tasks.put(tv)
                out.append(act)
        return out

    def start(self) -> list[Action]:
        acts = self.method.on_event(self._ctx(), Started())
        self.register(acts)
        return acts

    def done(
        self,
        task_id: str,
        *,
        output_json: Mapping[str, Any] | None = None,
        files: Mapping[str, Any] | None = None,
        summary: str = "ok",
    ) -> list[Action]:
        tv = self.tasks.get(task_id)
        assert tv is not None
        for rel, content in (files or {}).items():
            target = tv.dir / rel
            target.parent.mkdir(parents=True, exist_ok=True)
            text = content if isinstance(content, str) else json.dumps(content, ensure_ascii=False)
            target.write_text(text, encoding="utf-8")
        done_tv = TaskView(
            id=tv.id,
            name=tv.name,
            kind=tv.kind,
            status=TaskStatus.DONE,
            dir=tv.dir,
            role=tv.role,
            title=tv.title,
            meta=tv.meta,
            dispatch=1,
        )
        self.tasks.put(done_tv)
        acts = self.method.on_event(self._ctx(), TaskDone(task=done_tv, summary=summary, output_json=output_json or {}))
        self.register(acts)
        return acts

    def fail(self, task_id: str, msg: str = "boom") -> list[Action]:
        tv = self.tasks.get(task_id)
        assert tv is not None
        fail_tv = TaskView(
            id=tv.id,
            name=tv.name,
            kind=tv.kind,
            status=TaskStatus.FAILED,
            dir=tv.dir,
            role=tv.role,
            title=tv.title,
            meta=tv.meta,
            dispatch=1,
        )
        self.tasks.put(fail_tv)
        acts = self.method.on_event(
            self._ctx(),
            TaskFailed(task=fail_tv, error=TaskError(reason=FailReason.EXIT, message=msg)),
        )
        self.register(acts)
        return acts

    def note(self, text: str) -> list[Action]:
        acts = self.method.on_event(self._ctx(), Note(text=text))
        self.register(acts)
        return acts


# ---------------------------------------------------------------------------
# 1. Manifest, AST Purity, 7 Default Islands, and 11 Host Agent Compilations
# ---------------------------------------------------------------------------


def test_simbridge_manifest_purity_and_roles() -> None:
    loaded = load_method(REPO_ROOT, "simbridge")
    assert loaded.name == "simbridge"
    assert loaded.spec == "3.2"

    # Package modules (excluding standalone subprocess scripts/) must only import stdlib + grove.api
    stdlib_names = sys.stdlib_module_names
    for py_file in sorted(SIMBRIDGE_DIR.glob("*.py")):
        tree = ast.parse(py_file.read_text(encoding="utf-8"), filename=str(py_file))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    top = alias.name.split(".")[0]
                    assert top in stdlib_names or alias.name == "grove.api", (
                        f"Forbidden import {alias.name} in {py_file}"
                    )
            elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
                top = node.module.split(".")[0]
                assert top in stdlib_names or node.module == "grove.api", (
                    f"Forbidden from-import {node.module} in {py_file}"
                )

    # flow.py must remain a pure in-memory state machine without direct open/read_text/write_text/subprocess calls
    flow_ast = ast.parse((SIMBRIDGE_DIR / "flow.py").read_text(encoding="utf-8"))
    forbidden_calls = {"open", "read_text", "write_text", "Popen", "run"}
    for node in ast.walk(flow_ast):
        if isinstance(node, ast.Call):
            fn_name = (
                node.func.id
                if isinstance(node.func, ast.Name)
                else (node.func.attr if isinstance(node.func, ast.Attribute) else "")
            )
            assert fn_name not in forbidden_calls, f"Impure I/O call {fn_name} inside flow.py"

    # All 11 role markdown files must compile cleanly on every host adapter
    expected_roles = {
        "architect",
        "blind_assessor",
        "director",
        "domain_analyst",
        "plumber",
        "reporter",
        "scientist",
        "sim_analyst",
        "sim_gatekeeper",
        "sim_monitor",
        "train_runner",
    }
    found_roles = {p.stem for p in loaded.agent_files}
    assert found_roles == expected_roles
    for host_name in (HostName.CLAUDE, HostName.CAC, HostName.CODEX, HostName.OPENCODE):
        adapter = get_host_adapter(host_name)
        for src in loaded.agent_files:
            parsed = split_agent_frontmatter(src.read_text(encoding="utf-8"), fallback_name=src.stem)
            compiled = adapter.compile_agent_markdown("simbridge", parsed)
            assert f"grove-simbridge-{parsed.role_name}" in compiled

    # Default method.yml validates even without sim_dir (for Skill/MCP setups like dl-sim) and enables all 7 islands
    validated_default = loaded.validate_inputs({})
    assert list(validated_default["enabled_islands"]) == [
        "block_fit",
        "arch_nas",
        "data_feature",
        "unconstrained",
        "whitebox_algo",
        "loss_calib",
        "graybox_hybrid",
    ]
    assert validated_default["train_slots"] == 0
    assert validated_default["sim_slots"] == 0
    assert validated_default["per_island_sim_queue_cap"] == 0
    assert validated_default["reuse_baseline"] is True
    assert validated_default["enable_staged_sim"] is True

    # Example grove.yml validates cleanly
    ex_cfg = yaml.safe_load((EXAMPLE_DIR / "grove.yml").read_text(encoding="utf-8"))
    assert ex_cfg["method"] == "simbridge"
    loaded.validate_inputs(ex_cfg["inputs"])


# ---------------------------------------------------------------------------
# 2. Anti-Boilerplate Summaries, Pareto Frontier, Scoring & Speculative Trees
# ---------------------------------------------------------------------------


def test_state_clean_change_tag_pareto_and_case_non_regression() -> None:
    st_mod = _load_sub("state")

    # Anti-boilerplate node summary sanitizer strips "复现 W0003", "复现W 0003", "基于 M002", "参考 E001"
    assert st_mod.clean_change_tag("复现W 0003：改为频时分离卷积") == "改为频时分离卷积"
    assert st_mod.clean_change_tag("复现 W0003: 基于 M002 改为频时分离卷积") == "改为频时分离卷积"
    assert st_mod.clean_change_tag("参考 E001 验证假设 H02：引入多普勒阻尼") == "引入多普勒阻尼"
    assert (
        st_mod.clean_change_tag("Reproduce W-0005 based on M001: 4bit pre-clipping", max_len=24) == "4bit pre-clipping"
    )

    # Pareto frontier retains strictly non-dominated (lower latency_ms, higher sim_gain) points sorted by latency
    cands = [
        {"id": "M000", "latency_ms": 2.40, "sim_gain": 1.85},
        {"id": "M001", "latency_ms": 2.20, "sim_gain": 1.50},  # lower latency than M000, but beat by M002
        {"id": "M002", "latency_ms": 1.15, "sim_gain": 2.90},  # dominates M000 & M001!
        {"id": "M003", "latency_ms": 1.60, "sim_gain": 2.75},  # dominated by M002 (slower AND lower gain)
        {"id": "M004", "latency_ms": 1.80, "sim_gain": 3.45},  # higher latency than M002, higher gain -> on front!
    ]
    front = st_mod.pareto_frontier_models(cands, sim_direction="max")
    assert [m["id"] for m in front] == ["M002", "M004"]

    # 50% latency reduction target & all-cases non-regression check
    s = st_mod.new_state({"latency_reduction": 0.50, "require_all_cases_non_regression": True, "sim_direction": "max"})
    s["models"]["M000"] = {
        "id": "M000",
        "island": "baseline",
        "stage": "simulated",
        "latency_ms": 2.40,
        "sim_gain": 1.85,
        "cases": {"Static": 5.90, "EVA70": 1.10, "ETU200": -0.20},
    }
    assert st_mod.target_latency_ms(s) == pytest.approx(1.20)
    m_pass = {
        "id": "M005",
        "island": "arch_nas",
        "stage": "simulated",
        "latency_ms": 1.18,
        "sim_gain": 2.60,
        "cases": {"Static": 5.90, "EVA70": 1.95, "ETU200": 0.35},
    }
    m_regress = {
        "id": "M006",
        "island": "arch_nas",
        "stage": "simulated",
        "latency_ms": 1.35,
        "sim_gain": 2.50,
        "cases": {"Static": 5.75, "EVA70": 2.10, "ETU200": 0.30},
    }
    assert st_mod.meets_latency_target(s, m_pass) is True
    assert st_mod.meets_latency_target(s, m_regress) is False
    assert st_mod.case_regression_summary(s, m_pass)["all_non_regressing"] is True
    reg_sum = st_mod.case_regression_summary(s, m_regress)
    assert reg_sum["all_non_regressing"] is False
    assert reg_sum["passed_n"] == 2 and reg_sum["worst_case"] == "Static"


def test_scoring_correlations_inversions_and_prospective_tiers() -> None:
    scoring = _load_sub("scoring")

    losses = [0.40, 0.30, 0.20, 0.10]
    gains = [1.0, 2.0, 3.0, 4.5]
    loss_or = [scoring.orient(x, "min") for x in losses]
    gain_or = [scoring.orient(y, "max") for y in gains]
    assert scoring.spearman_rho(loss_or, gain_or) == pytest.approx(1.0)
    assert scoring.kendall_tau(loss_or, gain_or) == pytest.approx(1.0)
    assert scoring.top_1_regret(loss_or, gains, sim_direction="max") == pytest.approx(0.0)

    sim_models = [
        {
            "id": "M000",
            "train_val": 0.120,
            "sim_gain": 2.10,
            "prereg": {},
            "cases": {"Static": 5.98, "Waterfall": 0.80},
        },
        {
            "id": "M001",
            "train_val": 0.085,
            "sim_gain": 1.15,
            "prereg": {},
            "cases": {"Static": 5.99, "Waterfall": -0.60},
        },
        {
            "id": "M002",
            "train_val": 0.132,
            "sim_gain": 3.40,
            "prereg": {"P_true": 3.3},
            "cases": {"Static": 5.97, "Waterfall": 2.40},
        },
        {
            "id": "M003",
            "train_val": 0.126,
            "sim_gain": 3.95,
            "prereg": {"P_true": 3.8},
            "cases": {"Static": 5.99, "Waterfall": 3.10},
        },
    ]

    invs = scoring.rank_inversion_pairs(sim_models, train_direction="min", sim_direction="max")
    assert invs and invs[0]["train_winner"] == "M001"

    shares = scoring.case_variance_shares(sim_models, sim_direction="max")
    assert shares[0]["case"] == "Waterfall"
    assert shares[0]["variance_share"] > 0.99

    p_retro = {
        "id": "P_overfit",
        "direction": "max",
        "scores": {"M000": 2.1, "M001": 1.15, "M002": 3.4, "M003": 3.95},
    }
    st_retro = scoring.evaluate_proxy_stats(p_retro, sim_models, sim_direction="max", min_prospective=2)
    assert st_retro["hist_tau"] == pytest.approx(1.0)
    assert st_retro["prospective_n"] == 0
    assert st_retro["top3_recall"] is None and st_retro["top1_regret"] is None
    assert st_retro["tier"] != "verified"

    p_true = {
        "id": "P_true",
        "direction": "max",
        "scores": {"M000": 2.0, "M001": 1.0, "M002": 3.3, "M003": 3.8},
    }
    st_true = scoring.evaluate_proxy_stats(p_true, sim_models, sim_direction="max", min_prospective=2)
    assert st_true["prospective_n"] == 2
    assert st_true["prospective_pair_acc"] == pytest.approx(1.0)
    assert st_true["prospective_tau"] == pytest.approx(1.0)
    assert st_true["tier"] == "verified"


def test_proxy_shortlist_uses_only_frozen_predictions_and_handles_ties() -> None:
    scoring = _load_sub("scoring")
    sims = [{"id": str(i), "sim_gain": i} for i in range(6)]
    sims.extend({"id": str(i), "sim_gain": i, "prereg": {"P": 23 - i}} for i in range(10, 14))
    # Backfill looks perfect and all 24 old-vs-new pairs agree, but every new-vs-new pair is wrong.
    p = {"id": "P", "scores": {m["id"]: m["sim_gain"] for m in sims}}
    stats = scoring.evaluate_proxy_stats(p, sims, sim_direction="max")
    assert stats["prospective_pair_acc"] == pytest.approx(24 / 30)
    assert stats["prospective_tau"] == -1
    assert stats["top3_recall"] == 0 and stats["top1_regret"] == 3
    assert stats["tier"] == "calibrating"

    # A constant predictor cannot get a perfect shortlist through input order.
    tied = [{"id": str(i), "sim_gain": i, "prereg": {"P": 0}} for i in range(4)]
    for batch in (tied, tied[::-1]):
        stats = scoring.evaluate_proxy_stats(p, batch, sim_direction="min")
        assert stats["top3_recall"] == pytest.approx(0.5)
        assert stats["top1_regret"] == pytest.approx(1.5)
        assert stats["tier"] != "verified"
    assert scoring.top_k_recall([4, 3, 2, 1], [4, 3, 3, 1]) == pytest.approx(0.75)


def test_proxy_shortlist_beats_global_correlation_without_overriding_explicit_stop_target() -> None:
    st = _load_sub("state")
    sims = [
        {
            "id": str(i),
            "stage": "simulated",
            "sim_gain": i,
            "prereg": {"head": head, "rank": rank},
        }
        for i, (head, rank) in enumerate(zip([2, 1, 0, 7, 6, 5, 4, 3], [0, 1, 3, 2, 4, 5, 6, 7], strict=True))
    ]
    state = {
        "cfg": {"sim_direction": "min", "min_prospective_trials": 4, "target_rank_corr": 0.8, "min_verified_models": 4},
        "models": {m["id"]: m for m in sims},
        "model_order": [m["id"] for m in sims],
        "proxies": {pid: {"id": pid, "direction": "min"} for pid in ("rank", "head")},
        "proxy_order": ["rank", "head"],
    }
    best, other = st.refresh_proxy_leaderboard(state)
    assert best["id"] == "head" and best["stats"]["tier"] == "verified"
    assert best["stats"]["top3_recall"] == 1
    assert best["stats"]["prospective_tau"] < other["stats"]["prospective_tau"]
    assert other["stats"]["top3_recall"] == pytest.approx(2 / 3)
    assert not st.convergence_reached(state)


def test_islands_tree_search_speculative_branching_and_agent_sim_scheduling() -> None:
    islands = _load_sub("islands")

    assert len(islands.resolve_enabled_islands(())) == 7
    cfg = {
        "enabled_islands": list(islands.DEFAULT_ISLAND_ORDER),
        "block_paths": ["blocks/core_attn.py"],
        "editable_paths": ["model.py", "blocks/"],
        "sim_direction": "max",
        "train_direction": "min",
        "latency_cap_ratio": 1.2,
        "per_island_sim_queue_cap": 0,
    }
    assert islands.island_editable_scope(cfg, "block_fit") == ["blocks/core_attn.py"]
    assert islands.island_editable_scope(cfg, "arch_nas") == ["model.py", "blocks/"]

    mock_state: dict[str, Any] = {
        "cfg": cfg,
        "island_weights": dict.fromkeys(islands.DEFAULT_ISLAND_ORDER, 1.0),
        "wb_baseline": {"ready": True, "name": "LMMSE", "sim_gain": 3.0},
        "model_order": ["M000", "M001", "M002", "M003", "M004", "M005"],
        "models": {
            "M000": {"id": "M000", "seq": 0, "island": "baseline", "stage": "simulated", "sim_gain": 2.0},
            "M001": {"id": "M001", "seq": 1, "island": "whitebox_algo", "stage": "simulated", "sim_gain": 3.1},
            "M002": {"id": "M002", "seq": 2, "island": "whitebox_algo", "stage": "simulated", "sim_gain": 3.3},
            "M003": {
                "id": "M003",
                "seq": 3,
                "island": "whitebox_algo",
                "stage": "ready_sim",
                "intent": "gain",
                "prereg": {"P01": 9.9},
            },
            "M004": {
                "id": "M004",
                "seq": 4,
                "island": "arch_nas",
                "stage": "ready_sim",
                "intent": "gain",
                "prereg": {"P01": 8.5},
            },
            "M005": {
                "id": "M005",
                "seq": 5,
                "island": "unconstrained",
                "stage": "training",
                "code_task": "t-code-5",
            },
        },
    }
    # Intra-island tree search picks strictly within whitebox_algo, M000 for empty islands,
    # AND speculatively branches off in-flight M005 on unconstrained without waiting for M005 to finish!
    assert islands.select_island_parent(mock_state, "whitebox_algo", rng=None) == "M002"
    assert islands.select_island_parent(mock_state, "block_fit", rng=None) == "M000"
    assert islands.select_island_parent(mock_state, "unconstrained", rng=None) == "M005"

    # Neither historic counts, a sentinel pass, a falsification quota nor a proxy can overrule the director.
    proxy_obj = {"id": "P01", "direction": "max"}
    m3, m4 = (mock_state["models"][i] for i in ("M003", "M004"))
    m4.update(intent="falsify", fast_sim_gain=2.3, prereg={"P01": 99})
    ready = [m4, m3]
    assert islands.fair_sim_schedule_order(mock_state, ready, best_proxy_obj=proxy_obj) == [m3, m4]
    mock_state["island_weights"]["arch_nas"] = 2
    assert islands.fair_sim_schedule_order(mock_state, ready, best_proxy_obj=proxy_obj) == [m4, m3]
    mock_state["island_weights"]["whitebox_algo"] = 3
    m0 = mock_state["models"]["M000"]
    assert islands.fair_sim_schedule_order(mock_state, [*ready, m0], best_proxy_obj=proxy_obj) == [m0, m3, m4]


# ---------------------------------------------------------------------------
# 3. State Machine: 7 Islands, Domain BG, 2-Stage Sim, Overviews & Zero-Spaghetti Graph
# ---------------------------------------------------------------------------


def test_state_machine_seven_islands_customs_loop_and_panels(tmp_path: Path) -> None:
    drv = _Driver(
        tmp_path,
        overrides={
            "train_cmd": [],
            "latency_reduction": 0.50,
            "report_every_sims": 2,
            "min_prospective_trials": 2,
        },
    )
    boot_acts = drv.start()
    assert len(boot_acts) == 1 and isinstance(boot_acts[0], Task) and boot_acts[0].name == "plumb"

    # 1st plumb attempt fails -> self-heals by re-dispatching plumber
    retry_acts = drv.fail("t-0001", "missing wrapper")
    assert len(retry_acts) == 1 and isinstance(retry_acts[0], Task) and retry_acts[0].name == "plumb"

    # 2nd plumb succeeds -> plumb_check loads WB_BASE -> Wave-0 launches domain_survey + M000 train + 2 Scientists
    chk_acts = drv.done("t-0002", files={"contract.json": {"sim_dir": "wireless_sim_repo"}})
    assert len(chk_acts) == 1 and isinstance(chk_acts[0], Task) and chk_acts[0].name == "plumb_check"

    wave0 = drv.done(
        "t-0003",
        output_json={
            "ok": True,
            "sim_dir": str(drv.proj_dir / "wireless_sim_repo"),
            "train_cmd": ["python3", "train.py"],
            "sim_cmd": [],
            "use_sim_skill": True,
            "train_metric": "val_mse",
            "train_direction": "min",
            "sim_metric": "sim_gain_db",
            "sim_direction": "max",
            "base_latency_ms": 2.40,
            "wb_baseline": {
                "ready": True,
                "name": "内置 LMMSE 白盒基线",
                "sim_gain": 2.45,
                "cases": {"Static": 5.9, "Waterfall": 1.4},
            },
        },
    )
    assert drv.state["wb_baseline"]["sim_gain"] == pytest.approx(2.45)
    wave0_names = [t.name for t in wave0 if isinstance(t, Task)]
    assert wave0_names.count("domain_survey") == 1
    assert wave0_names.count("model_train") == 1
    assert wave0_names.count("explore") == 2

    # domain_analyst completes shared domain_background.md (v1) -> cache_sync
    dom_tv = next(tv for tv in drv.tasks.list(status="running", name="domain_survey"))
    dom_sync_acts = drv.done(
        dom_tv.id,
        files={
            "domain_background.md": (
                "# Multi-Block Wireless Domain Background\n- Block1: Pilot conv\n- Block2: LLR head\n"
            ),
            "domain_map.json": {
                "summary": "梳理 2 个核心 Block 的物理含义、定点量化边界与 EVA70 哨兵场景",
                "blocks": [{"name": "pilot_conv", "role": "Subband interpolation", "latency_share": "65%"}],
                "sentinel_cases": ["Waterfall"],
            },
        },
    )
    assert any(isinstance(a, Task) and a.name == "cache_sync" for a in dom_sync_acts)
    for cs_tv in list(drv.tasks.list(status="running", name="cache_sync")):
        drv.done(cs_tv.id, output_json={"ok": True})
    assert drv.state["domain_bg"]["version"] == 1
    assert "domain_bg" in drv.node_panels

    # Scientist E001 registers BOTH a Script Proxy (P01_script) and an LLM Skill Proxy (P02_skill)
    exp_tasks = list(drv.tasks.list(status="running", name="explore"))
    drv.done(
        exp_tasks[0].id,
        files={
            "lab_note.md": "# Found 4-bit clipping mismatch",
            "outcome.json": {
                "summary": "Registered P01_script and P02_skill",
                "hypotheses": [{"id": "H01", "claim": "4-bit clipping + aging", "status": "confirmed"}],
            },
        },
    )
    bf_task = next(tv for tv in drv.tasks.list(status="running", name="proxy_backfill"))
    drv.done(
        bf_task.id,
        output_json={
            "ok": True,
            "discovered_proxies": [
                {"id": "P01_script", "name": "EESM Script Proxy", "kind": "script", "direction": "max"},
                {
                    "id": "P02_skill",
                    "name": "LLM Residual Skill",
                    "kind": "skill",
                    "direction": "max",
                    "skill_file": "SKILL.md",
                },
            ],
            "backfill_scores": {},
        },
    )

    # Baseline M000 finishes training -> locks Script & Skill pre-regs -> bypasses sim_gate -> enters sim_monitor!
    m0_train = next(tv for tv in drv.tasks.list(status="running", name="model_train"))
    drv.done(
        m0_train.id,
        output_json={
            "ok": True,
            "model_id": "M000",
            "train_val": 0.12,
            "latency_ms": 2.40,
            "artifact_dir": "/tmp/m0",
            "anon_artifact_dir": "/tmp/m0_anon",
        },
    )
    for tick in drv.tasks.list(status="running", name="watch_tick"):
        drv.done(tick.id, output_json={"live": []})
    pr_tv = next(tv for tv in drv.tasks.list(status="running", name="prereg_eval"))
    skill_acts = drv.done(
        pr_tv.id,
        output_json={
            "ok": True,
            "model_id": "M000",
            "discovered_proxies": [],
            "script_scores": {"P01_script": {"score": 1.8, "duration_sec": 0.05}},
            "pending_skills": ["P02_skill"],
            "blind_pack_path": "/tmp/pack.json",
        },
    )
    assert not any(isinstance(a, Task) and a.name in ("model_sim", "sim_monitor") for a in skill_acts)
    sk_tv = next(tv for tv in drv.tasks.list(status="running", name="prereg_skill"))
    sim_acts = drv.done(sk_tv.id, files={"prediction.json": {"proxy_score": 0.62, "confidence": 0.8}})
    assert any(isinstance(a, Task) and a.name == "sim_monitor" and a.role == "sim_monitor" for a in sim_acts)
    assert drv.state["models"]["M000"]["prereg"] == {"P01_script": 1.8, "P02_skill": 0.62}

    mon0_tv = next(tv for tv in drv.tasks.list(status="running", name="sim_monitor"))
    drv.done(
        mon0_tv.id,
        files={
            "sim_monitor.json": {
                "ok": True,
                "sim_gain": 1.85,
                "cases": {"Static": 5.9, "Waterfall": 0.7},
                "health_status": "healthy",
                "notes": "4/4 cases clean",
            }
        },
    )
    for cs_tv in list(drv.tasks.list(status="running", name="cache_sync")):
        drv.done(cs_tv.id, output_json={"ok": True})
    assert drv.baseline_record is not None

    # Finish 2nd initial exploration -> Director updates island_weights, retires P99_noisy, refines domain_bg v2,
    # chains E003, and dispatches M001 on `whitebox_algo`!
    drv.done(
        exp_tasks[1].id,
        files={
            "lab_note.md": "# Case audit",
            "outcome.json": {
                "summary": "Waterfall dominates",
                "next_ideas": ["Design Doppler-damped white-box LMMSE + hybrid calibrator"],
            },
        },
    )
    bf2_tv = next(tv for tv in drv.tasks.list(status="running", name="proxy_backfill"))
    drv.done(
        bf2_tv.id,
        output_json={
            "ok": True,
            "discovered_proxies": [
                {"id": "P99_noisy", "name": "Noisy Prototype", "kind": "script", "direction": "max"}
            ],
            "backfill_scores": {},
        },
    )

    dir_tv = next(tv for tv in drv.tasks.list(status="running", name="direct"))
    drv.done(
        dir_tv.id,
        files={
            "decision.json": {
                "mode": "dispatch",
                "retire_proxies": ["P99_noisy"],
                "island_weights": {"whitebox_algo": 1.6, "graybox_hybrid": 1.8},
                "actions": [
                    {"type": "refine_domain", "focus": "Add Block-2 LLR saturation analysis"},
                    {
                        "type": "explore",
                        "parent_exp": "E001",
                        "title": "Distill waterfall skill rules",
                        "focus": "Follow-up investigation from E001",
                    },
                    {
                        "type": "propose_model",
                        "island": "whitebox_algo",
                        "change_tag": "复现 W0003: 多普勒阻尼LMMSE",
                        "delta_vs_base": "基于 M000 改纯白盒多普勒LMMSE",
                        "parent": "M000",
                        "intent": "gain",
                        "inspired_by": ["E001", "P01_script"],
                        "brief": "Pure analytical LMMSE with 2.45 quantization pre-clipping",
                    },
                ],
            }
        },
    )
    assert drv.state["proxies"]["P99_noisy"]["status"] == "disabled"
    assert drv.state["island_weights"]["whitebox_algo"] == pytest.approx(1.6)
    assert drv.state["models"]["M001"]["needs_train"] is False
    # Anti-boilerplate stripped "复现 W0003:" and "基于 M000" automatically!
    assert "复现" not in drv.state["models"]["M001"]["change_tag"]
    assert "基于" not in drv.state["models"]["M001"]["delta_vs_base"]

    dom2_tv = next(tv for tv in drv.tasks.list(status="running", name="domain_survey"))
    drv.done(
        dom2_tv.id,
        files={
            "domain_background.md": "# Multi-Block Wireless Domain Background v2\n",
            "domain_map.json": {"summary": "v2: 补充 LLR 软解调温度敏感度矩阵"},
        },
    )
    for cs_tv in list(drv.tasks.list(status="running", name="cache_sync")):
        drv.done(cs_tv.id, output_json={"ok": True})
    assert drv.state["domain_bg"]["version"] == 2

    e3_tv = next(tv for tv in drv.tasks.list(status="running", name="explore"))
    drv.done(e3_tv.id, files={"lab_note.md": "# Follow-up", "outcome.json": {"summary": "Refined probes"}})
    bf3_tv = next(tv for tv in drv.tasks.list(status="running", name="proxy_backfill"))
    drv.done(bf3_tv.id, output_json={"ok": True, "discovered_proxies": [], "backfill_scores": {}})

    # M001 (`whitebox_algo`) skips `model_train`, reports latency_ms=1.05 once -> sim_gate REJECTS -> repair ->
    # Stage-1 `sim_fast` sentinel promotion -> Stage-2 `sim_monitor` full run -> `sim_analyze`!
    prop1_tv = next(tv for tv in drv.tasks.list(status="running", name="propose"))
    drv.done(
        prop1_tv.id,
        files={
            "proposal.json": {
                "change_tag": "复现 W0003: 多普勒阻尼LMMSE",
                "delta_vs_base": "纯白盒多普勒阻尼+预限幅",
                "novelty_tier": "novel",
                "hypothesis": "Doppler damping should reduce high-speed errors relative to static LMMSE.",
                "latency_ms": 1.05,
            }
        },
    )
    assert drv.state["models"]["M001"]["latency_ms"] == pytest.approx(1.05)
    cc1_tv = next(tv for tv in drv.tasks.list(status="running", name="cand_check"))
    pr1_acts = drv.done(
        cc1_tv.id,
        output_json={
            "ok": True,
            "changed_files": ["export_bundle.py"],
            "artifact_dir": "/tmp/m1_wb",
            "anon_artifact_dir": "/tmp/m1_wb_anon",
        },
    )
    assert not any(isinstance(a, Task) and a.name == "model_train" for a in pr1_acts), "whitebox_algo must skip train!"
    pr1_tv = next(tv for tv in drv.tasks.list(status="running", name="prereg_eval"))
    drv.done(
        pr1_tv.id,
        output_json={
            "ok": True,
            "model_id": "M001",
            "discovered_proxies": [],
            "script_scores": {"P01_script": {"score": 3.4, "duration_sec": 0.04}},
            "pending_skills": ["P02_skill"],
            "blind_pack_path": "/tmp/pack1.json",
        },
    )
    sk1_tv = next(tv for tv in drv.tasks.list(status="running", name="prereg_skill"))
    gate1_acts = drv.done(sk1_tv.id, files={"prediction.json": {"proxy_score": 0.91, "confidence": 0.9}})
    assert any(isinstance(a, Task) and a.name == "sim_gate" and a.role == "sim_gatekeeper" for a in gate1_acts)

    # Gatekeeper REJECTS 1st draft -> bounces back to `propose` (`architect`)!
    gate1_tv = next(tv for tv in drv.tasks.list(status="running", name="sim_gate"))
    reject_acts = drv.done(
        gate1_tv.id,
        files={
            "gate_decision.json": {
                "decision": "reject",
                "reason": "Missing subband normalization factor on tap 3",
                "fix_instructions": "Normalize tap[3] variance to match model_artifact.json interface",
            }
        },
    )
    assert drv.state["models"]["M001"]["gate_rejections"] == 1
    assert any(isinstance(a, Task) and a.name == "propose" and a.role == "architect" for a in reject_acts)

    # Architect fixes M001 -> cand_check -> prereg -> sim_gate APPROVES -> Stage-1 `sim_fast` -> Stage-2 `sim_monitor`!
    prop1_fix = next(tv for tv in drv.tasks.list(status="running", name="propose"))
    drv.done(
        prop1_fix.id,
        files={
            "proposal.json": {
                "change_tag": "多普勒阻尼LMMSE",
                "delta_vs_base": "多普勒阻尼+2.45量化限幅",
                "novelty_tier": "novel",
                "hypothesis": "Doppler damping should reduce high-speed errors relative to static LMMSE.",
                "latency_ms": 1.05,
            }
        },
    )
    cc1_fix = next(tv for tv in drv.tasks.list(status="running", name="cand_check"))
    drv.done(
        cc1_fix.id,
        output_json={
            "ok": True,
            "changed_files": ["export_bundle.py"],
            "artifact_dir": "/tmp/m1_wb_v2",
            "anon_artifact_dir": "/tmp/m1_wb_v2_anon",
        },
    )
    pr1_fix = next(tv for tv in drv.tasks.list(status="running", name="prereg_eval"))
    drv.done(
        pr1_fix.id,
        output_json={
            "ok": True,
            "model_id": "M001",
            "discovered_proxies": [],
            "script_scores": {"P01_script": {"score": 3.55, "duration_sec": 0.03}},
            "pending_skills": ["P02_skill"],
            "blind_pack_path": "/tmp/pack1_v2.json",
        },
    )
    sk1_fix = next(tv for tv in drv.tasks.list(status="running", name="prereg_skill"))
    drv.done(sk1_fix.id, files={"prediction.json": {"proxy_score": 0.94, "confidence": 0.92}})
    gate1_ok = next(tv for tv in drv.tasks.list(status="running", name="sim_gate"))
    fast_acts = drv.done(
        gate1_ok.id,
        files={
            "gate_decision.json": {"decision": "approve", "reason": "Interface verified & strong physical rationale"}
        },
    )
    assert any(isinstance(a, Task) and a.name == "sim_fast" for a in fast_acts), "Stage-1 sentinel fast sim must run!"

    fast1_tv = next(tv for tv in drv.tasks.list(status="running", name="sim_fast"))
    full_acts = drv.done(
        fast1_tv.id,
        files={
            "sim_monitor.json": {
                "ok": True,
                "sim_gain": 2.65,
                "cases": {"Waterfall": 2.65},
                "health_status": "healthy",
            }
        },
    )
    assert any(isinstance(a, Task) and a.name == "sim_monitor" for a in full_acts), "Sentinel win promotes to Full Sim!"

    mon1_tv = next(tv for tv in drv.tasks.list(status="running", name="sim_monitor"))
    ana_acts = drv.done(
        mon1_tv.id,
        files={
            "sim_monitor.json": {
                "ok": True,
                "sim_gain": 3.45,
                "cases": {"Static": 5.95, "Waterfall": 2.65},
                "health_status": "healthy",
            }
        },
    )
    assert any(isinstance(a, Task) and a.name == "sim_analyze" and a.role == "sim_analyst" for a in ana_acts)

    ana1_tv = next(tv for tv in drv.tasks.list(status="running", name="sim_analyze"))
    retry = drv.done(ana1_tv.id, files={"attribution.json": {}, "attribution.md": ""})
    assert any(isinstance(a, Task) and a.name == "sim_analyze" for a in retry)
    assert drv.state["models"]["M001"]["stage"] == "analyzing"
    assert drv.state["models"]["M001"]["sim_gain"] == 3.45
    ana1_tv = next(tv for tv in drv.tasks.list(status="running", name="sim_analyze"))
    ms_acts = drv.done(
        ana1_tv.id,
        files={
            "attribution.md": "# Deep attribution for M001\nBeat both M000 (1.85) and WB_BASE (2.45)!",
            "attribution.json": {
                "verdict_tag": "GAIN",
                "summary": "Surpassed WB_BASE by +1.00 dB via Doppler damping + 2.45 pre-clipping",
                "island_next_hint": "Combine M001 bundle with learned per-SNR LLR temperature in graybox_hybrid",
                "proxy_feedback": "Both P01_script and P02_skill accurately predicted gain over M000",
            },
        },
    )

    # report_every_sims == 2 -> Milestone R01 triggers automatically after sim_analyze closes M001!
    assert any(isinstance(a, Task) and a.name == "milestone_stats" for a in ms_acts)
    ms_stats_tv = next(tv for tv in drv.tasks.list(status="running", name="milestone_stats"))
    drv.done(
        ms_stats_tv.id,
        output_json={
            "ok": True,
            "milestone_id": "R01",
            "stats_path": "/tmp/s.json",
            "auto_markdown": "# Auto Milestone R01",
            "next_judgment": "Prioritize graybox_hybrid composing M001 whitebox bundle.",
            "next_priorities": ["Compose M001 in graybox_hybrid", "Probe ETU200 impulse regime"],
        },
    )
    ms_rep_tv = next(tv for tv in drv.tasks.list(status="running", name="milestone_report"))
    drv.done(
        ms_rep_tv.id,
        files={
            "milestone.md": "# Enriched R01",
            "digest.json": {
                "headline": "R01 complete: whitebox_algo beat WB_BASE",
                "next_judgment": "Launch graybox_hybrid borrowing M001 bundle.",
                "next_priorities": ["Borrow M001 in graybox_hybrid"],
                "markdown": "# Enriched R01",
            },
        },
    )

    # Director proposes M002 on `graybox_hybrid` passing cross-island parent="M001" -> auto-isolated to parent="M000"
    # + inspired_by=["M001"], AND M003 on `whitebox_algo` with parent="M001" -> intra-island tree edge M001 -> M003!
    dir2_tv = next(tv for tv in drv.tasks.list(status="running", name="direct"))
    drv.done(
        dir2_tv.id,
        files={
            "decision.json": {
                "mode": "dispatch",
                "actions": [
                    {
                        "type": "propose_model",
                        "island": "graybox_hybrid",
                        "change_tag": "灰盒LLR温度校准",
                        "parent": "M001",
                        "intent": "gain",
                        "brief": "Borrow M001 bundle from commons/bundles/M001 and add LLR calibration",
                    },
                    {
                        "type": "propose_model",
                        "island": "whitebox_algo",
                        "change_tag": "子带自适应门限LMMSE",
                        "parent": "M001",
                        "intent": "gain",
                        "brief": "Intra-island refinement of M001 on whitebox_algo",
                    },
                ],
            }
        },
    )
    assert drv.state["models"]["M002"]["parent"] == "M000", "Cross-island parent must not pollute Git branch lineage!"
    assert "M001" in drv.state["models"]["M002"]["inspired_by"]
    assert drv.state["models"]["M003"]["parent"] == "M001", "Intra-island tree search preserves M001 -> M003 parent!"

    prop_running = list(drv.tasks.list(status="running", name="propose"))
    prop2_tv = next(tv for tv in prop_running if tv.meta.get("model_id") == "M002")
    drv.done(
        prop2_tv.id,
        files={
            "proposal.json": {
                "change_tag": "灰盒LLR温度校准",
                "novelty_tier": "novel",
                "hypothesis": "Calibrating the LLR after clipping should recover errors in saturation.",
                "skip_train": True,
                "borrowed_bundles": ["M001"],
            }
        },
    )
    assert drv.state["models"]["M002"]["borrowed_bundles"] == ["M001"]
    assert drv.state["models"]["M002"]["skip_train"] is True

    # Verify redesigned goal-first SimBridge Web panels: full-width KPIs, best-so-far curves + turning points,
    # unified Proxy alignment center, Pareto scatter, Overview knowledge/domain_bg, and 1-island-per-row swimlanes!
    panel_by_id = {p["id"]: p for p in drv.latest_panels}
    assert {
        "simbridge-stats",
        "simbridge-islands-overview",
        "simbridge-knowledge",
        "simbridge-domain-bg",
        "simbridge-graph",
        "simbridge-gain-progress",
        "simbridge-proxy-progress",
        "simbridge-pareto-front",
        "simbridge-case-heatmap",
        "simbridge-islands-table",
        "simbridge-proxies-table",
        "simbridge-models-table",
        "simbridge-resources",
    }.issubset(panel_by_id.keys())

    # Dedicated full-width KPI row on Charts
    assert panel_by_id["simbridge-stats"]["span"] == 2

    # First progress panel must be Gain Progress (so Overview split & Home sparkline track real sim gain, not latency!)
    first_progress = next(p for p in drv.latest_panels if p["type"] == "progress")
    assert first_progress["id"] == "simbridge-gain-progress"
    assert first_progress["span"] == 2
    gain_series_ids = [s["id"] for s in first_progress["data"]["series"]]
    assert gain_series_ids[0] == "best_sim"
    assert "isl_whitebox_algo" in gain_series_ids
    gain_ms = first_progress["data"]["milestones"]
    assert any("M001[白盒]" in ms["label"] and "多普勒阻尼+2.45量化限幅" in ms["label"] for ms in gain_ms)
    assert len(first_progress["views"]) == 2

    # Prospective recall comes first. Keep the historical curve and scatter available for diagnosis.
    proxy_panel = panel_by_id["simbridge-proxy-progress"]
    assert proxy_panel["span"] == 2
    assert proxy_panel["type"] == "bars"
    assert proxy_panel["data"]["rows"][0]["value"] == 1.0
    assert "N=2" in proxy_panel["data"]["rows"][0]["label"]
    views = {v["type"]: v["data"] for v in proxy_panel["views"]}
    assert views["progress"]["series"][0]["id"] == "proxy_best_so_far"
    assert views["progress"]["series"][0]["draw"] == "step"
    assert "scatter" in views
    table = panel_by_id["simbridge-proxies-table"]["data"]
    assert table["columns"][table["direction_col"]] == "高增益召回率"
    assert table["rows"][1][5:7] == [1.0, 0.0]

    # Pareto frontier is a proper scatter panel (pairs in Overview split right pane) labeling frontier point M001
    pareto_panel = panel_by_id["simbridge-pareto-front"]
    assert pareto_panel["type"] == "scatter"
    assert pareto_panel["place"] == "charts"
    assert pareto_panel["span"] == 2
    front_pts = [pt for pt in pareto_panel["data"]["points"] if pt.get("front")]
    assert [pt["id"] for pt in front_pts] == ["M001"]
    assert "多普勒阻尼+2.45量化限幅" in front_pts[0]["label"]
    assert pareto_panel["data"]["baseline"]["label"] == "起始基线 M000"
    assert len(pareto_panel["views"]) == 2  # Full Sim + Sentinel Fast Sim views

    # Case heatmap defaults to Delta vs M000 view with switchable Absolute view
    hm_panel = panel_by_id["simbridge-case-heatmap"]
    assert len(hm_panel["views"]) == 2
    assert "差值" in hm_panel["views"][0]["label"]

    # Overview directly renders accumulated knowledge & domain background (like EvoTrias Notes) + clickable links
    know_panel = panel_by_id["simbridge-knowledge"]
    assert know_panel["place"] == "overview"
    assert "M001" in know_panel["data"]["text"] and "正向" in know_panel["data"]["text"]
    assert "Proxy 对账反馈" in know_panel["data"]["text"]
    assert "/node/R01" in know_panel["data"]["text"]
    assert any(v["label"] == "最新阶段汇报" for v in know_panel.get("views", []))

    dom_panel = panel_by_id["simbridge-domain-bg"]
    assert dom_panel["place"] == "overview"
    assert "/node/domain_bg" in dom_panel["data"]["text"]
    assert "LLR 软解调温度敏感度矩阵" in dom_panel["data"]["text"]
    assert "pilot_conv" in dom_panel["data"]["text"]

    # Verify strict 1-island-per-row swimlanes (nested under layout="lanes" root) & ZERO cross-lane wires!
    graph_panel = panel_by_id["simbridge-graph"]
    assert "place" not in graph_panel, "simbridge-graph must omit place so Grove Web mounts it as process_canvas!"
    groups_by_id = {g["id"]: g for g in graph_panel["data"]["groups"]}
    assert groups_by_id["sb_lanes"]["layout"] == "lanes"
    lane_groups = [g for g in graph_panel["data"]["groups"] if g.get("kind") == "lane"]
    assert len(lane_groups) >= 4
    assert all(g.get("parent") == "sb_lanes" for g in lane_groups)
    assert groups_by_id["grp_isl_whitebox_algo"]["role"] == "amber"
    node_groups = {n["id"]: n["group"] for n in graph_panel["data"]["nodes"]}
    assert "domain_bg" in node_groups and node_groups["domain_bg"] == "grp_boot"
    dom_node = next(n for n in graph_panel["data"]["nodes"] if n["id"] == "domain_bg")
    assert "domain_background.md" in dom_node["badges"]
    for edge in graph_panel["data"]["edges"]:
        assert node_groups[edge["from"]] == node_groups[edge["to"]], f"Cross-lane spaghetti wire detected: {edge}"
    edge_set = {(e["from"], e["to"], e["kind"]) for e in graph_panel["data"]["edges"]}
    assert ("plumb", "domain_bg", "flow") in edge_set
    assert ("domain_bg", "M000", "flow") in edge_set
    assert ("M001", "M003", "parent") in edge_set
    assert ("E001", "E003", "flow") in edge_set

    assert {"domain_bg", "M001", "M002", "P01_script", "E001", "director", "R01"}.issubset(drv.node_panels.keys())
    r01_ids = {p["id"] for p in drv.node_panels["R01"]}
    assert {"R01-island-gains", "R01-proxy-accuracy", "R01-align-scatter", "R01-report-and-next"}.issubset(r01_ids)

    # User requests clean wrap-up via grove_note("[finish]") -> drains active tasks -> final report -> Finish!
    drv.note("[finish] 收尾并生成最终报告")
    for p_tv in list(drv.tasks.list(status="running", name="propose")):
        drv.fail(p_tv.id, "aborted during wrap-up")
    for cc_tv in list(drv.tasks.list(status="running", name="cand_check")):
        drv.fail(cc_tv.id, "aborted during wrap-up")
    for p_tv in list(drv.tasks.list(status="running", name="propose")):
        drv.fail(p_tv.id, "aborted during wrap-up")
    for d_tv in list(drv.tasks.list(status="running", name="direct")):
        drv.done(d_tv.id, files={"decision.json": {"mode": "dispatch", "actions": []}})

    for sync in drv.tasks.list(status="running", name="cache_sync"):
        drv.done(sync.id, output_json={"ok": True})
    fin_stats = next(tv for tv in drv.tasks.list(status="running", name="milestone_stats"))
    drv.done(
        fin_stats.id,
        output_json={"ok": True, "milestone_id": "R02", "stats_path": "/tmp/sf.json", "auto_markdown": "# Final"},
    )
    fin_rep = next(tv for tv in drv.tasks.list(status="running", name="milestone_report"))
    end_acts = drv.done(
        fin_rep.id,
        files={
            "milestone.md": "# Final Report",
            "digest.json": {"headline": "Multi-island campaign succeeded", "markdown": "# Final Report"},
        },
    )
    assert len(end_acts) == 1 and isinstance(end_acts[0], Finish)
    assert end_acts[0].task_id == prop1_fix.id


# ---------------------------------------------------------------------------
# 4. Exact User Prompt Workflow: Skill/MCP (mfu-bottlenect + TRAINMCP + dl-sim),
#    Mid-Train Early-Stop Kill, Sentinel Stop & Unlimited Speculative Concurrency
# ---------------------------------------------------------------------------


def test_user_prompt_skill_mcp_mid_train_early_stop_and_speculative_concurrency(tmp_path: Path) -> None:
    drv = _Driver(
        tmp_path,
        overrides={
            "sim_dir": "",
            "train_cmd": [],
            "sim_cmd": [],
            "agentic_train": True,
            "latency_reduction": 0.50,
            "require_all_cases_non_regression": True,
            "train_slots": 0,
            "sim_slots": 2,
            "per_island_sim_queue_cap": 0,
            "parallel_scientists": 1,
            "execution_notes": (
                "使用 mfu-bottlenect 测量模型时延（要求下降50%）；"
                "使用本地/远程 GPU·NPU 或 TRAINMCP 执行完整训练并支持盘中早停；"
                "使用 dl-sim skill 进行分级与全场景仿真。"
            ),
        },
    )
    boot = drv.start()
    assert len(boot) == 1 and isinstance(boot[0], Task) and boot[0].name == "plumb"
    drv.done(
        "t-0001",
        files={
            "contract.json": {
                "use_agent_train": True,
                "use_sim_skill": True,
                "base_latency_ms": 2.40,
            }
        },
    )
    # Cached M000 reused at T=0 -> zero baseline training/simulation wait!
    chk_tv = next(tv for tv in drv.tasks.list(status="running", name="plumb_check"))
    w0 = drv.done(
        chk_tv.id,
        output_json={
            "ok": True,
            "sim_dir": "",
            "train_cmd": [],
            "sim_cmd": [],
            "use_agent_train": True,
            "use_sim_skill": True,
            "train_metric": "val_loss",
            "train_direction": "min",
            "sim_metric": "sim_gain_db",
            "sim_direction": "max",
            "wb_baseline": {"ready": True, "name": "传统白盒基线", "sim_gain": 2.50, "reused_cache": True},
            "cached_domain": {
                "ready": True,
                "path": str(drv.paths.work_dir / "commons" / "domain_background.md"),
                "summary": "已复用缓存业务背景",
                "sentinel_cases": ["Case_EVA70"],
            },
            "cached_m000": {
                "id": "M000",
                "train_val": 0.12,
                "latency_ms": 2.40,
                "sim_gain": 2.10,
                "cases": {"Case_Static": 5.80, "Case_EVA70": 1.10},
                "artifact_dir": "/tmp/m0_cached",
                "anon_artifact_dir": "/tmp/m0_cached_anon",
            },
        },
    )
    assert drv.state["models"]["M000"]["reused_cache"] is True
    assert drv.state["models"]["M000"]["stage"] == "simulated"
    # Director is dispatched IMMEDIATELY on Wave 0 because cached M000 is already simulated!
    assert any(isinstance(a, Task) and a.name == "direct" for a in w0)

    # Director launches 3 parallel proposals across unconstrained & arch_nas simultaneously (unbounded slots == 0)
    dir1 = next(tv for tv in drv.tasks.list(status="running", name="direct"))
    drv.done(
        dir1.id,
        files={
            "decision.json": {
                "mode": "dispatch",
                "actions": [
                    {
                        "type": "propose_model",
                        "island": "unconstrained",
                        "change_tag": "大核时频联合注意力",
                        "delta_vs_base": "改大核时频注意力",
                    },
                    {
                        "type": "propose_model",
                        "island": "arch_nas",
                        "change_tag": "重参数化深度可分离卷积",
                        "delta_vs_base": "深度可分离降时延53%",
                    },
                    {
                        "type": "propose_model",
                        "island": "block_fit",
                        "change_tag": "激进通道剪枝75%",
                        "delta_vs_base": "通道剪枝75%",
                    },
                ],
            }
        },
    )
    props = list(drv.tasks.list(status="running", name="propose"))
    assert len(props) == 3, "All 3 islands must propose concurrently with 0 artificial slot limits!"

    for p_tv in props:
        mid = str(p_tv.meta["model_id"])
        lat = 3.20 if mid == "M001" else (1.12 if mid == "M002" else 0.90)
        drv.done(
            p_tv.id,
            files={
                "proposal.json": {
                    "change_tag": drv.state["models"][mid]["change_tag"],
                    "delta_vs_base": drv.state["models"][mid]["delta_vs_base"],
                    "novelty_tier": "novel",
                    "hypothesis": f"Compare {mid} against baseline on fast fading.",
                    "latency_ms": lat,
                    "hw_info": "mfu-bottlenect NPU FP16",
                }
            },
        )
    for cc_tv in list(drv.tasks.list(status="running", name="cand_check")):
        # Verify node-reported latency is forwarded so cand_check skips redundant measurement
        drv.done(cc_tv.id, output_json={"ok": True, "changed_files": ["model.py"]})

    # All 3 enter `train_runner` concurrently on TRAINMCP / remote GPU·NPU!
    tr_tasks = list(drv.tasks.list(status="running", name="train_runner"))
    assert len(tr_tasks) == 3 and all(tv.role == "train_runner" for tv in tr_tasks)

    # While M001 (`unconstrained`) is STILL training, finish E001 so Director wakes up and speculatively branches M004
    # off in-flight parent M001 on `unconstrained` without stalling!
    exp1 = next(tv for tv in drv.tasks.list(status="running", name="explore"))
    drv.done(exp1.id, files={"lab_note.md": "# Probe", "outcome.json": {"summary": "EVA70 aging insight"}})
    bf1 = next(tv for tv in drv.tasks.list(status="running", name="proxy_backfill"))
    drv.done(bf1.id, output_json={"ok": True, "discovered_proxies": [], "backfill_scores": {}})

    dir2 = next(tv for tv in drv.tasks.list(status="running", name="direct"))
    drv.done(
        dir2.id,
        files={
            "decision.json": {
                "mode": "dispatch",
                "actions": [
                    {
                        "type": "propose_model",
                        "island": "unconstrained",
                        "parent": "M001",
                        "change_tag": "时频注意力+多普勒门控",
                        "delta_vs_base": "时频注意力加多普勒门控",
                    }
                ],
            }
        },
    )
    assert drv.state["models"]["M004"]["parent"] == "M001", "Unconstrained island must branch off in-flight M001!"

    # M001 diverges at Epoch 14/60 -> `train_runner` kills/early-stops M001 immediately to free TRAINMCP NPU!
    tr_m1 = next(tv for tv in tr_tasks if tv.meta.get("model_id") == "M001")
    drv.done(
        tr_m1.id,
        files={
            "train_result.json": {
                "status": "early_stopped",
                "full_trained": False,
                "epochs_completed": "14/60",
                "reason": "Val loss plateaued 35% worse than M000 at epoch 14 without learning rate recovery",
                "insight": "Unbounded large-kernel attention destabilizes early subband gradients",
            }
        },
    )
    assert drv.state["models"]["M001"]["stage"] == "early_stopped"
    assert drv.state["models"]["M001"]["full_trained"] is False

    # M002 & M003 complete FULL training (`full_trained: True`)
    for mid in ("M002", "M003"):
        tr_tv = next(tv for tv in tr_tasks if tv.meta.get("model_id") == mid)
        drv.done(
            tr_tv.id,
            files={
                "train_result.json": {
                    "status": "completed",
                    "full_trained": True,
                    "train_val": 0.105 if mid == "M002" else 0.145,
                    "artifact_dir": f"/tmp/{mid}_art",
                    "anon_artifact_dir": f"/tmp/{mid}_anon",
                }
            },
        )
    for pr_tv in list(drv.tasks.list(status="running", name="prereg_eval")):
        drv.done(
            pr_tv.id,
            output_json={
                "ok": True,
                "model_id": pr_tv.meta["model_id"],
                "discovered_proxies": [],
                "script_scores": {},
                "pending_skills": [],
            },
        )
    for g_tv in list(drv.tasks.list(status="running", name="sim_gate")):
        drv.done(g_tv.id, files={"gate_decision.json": {"decision": "approve", "reason": "Full-trained & valid"}})

    # Both M002 and M003 enter Stage-1 `sim_fast` concurrently (dl-sim sentinel case Case_EVA70)!
    fast_tasks = list(drv.tasks.list(status="running", name="sim_fast"))
    assert len(fast_tasks) == 2
    # M003 regresses badly on Case_EVA70 (0.40 < M000's 1.10) -> stopped at Stage 1 without wasting Full dl-sim!
    fast_m3 = next(tv for tv in fast_tasks if tv.meta.get("model_id") == "M003")
    m3_acts = drv.done(
        fast_m3.id,
        files={"sim_monitor.json": {"ok": True, "sim_gain": 0.40, "cases": {"Case_EVA70": 0.40}}},
    )
    assert drv.state["models"]["M003"]["stage"] == "fast_sim_stopped"
    assert not any(isinstance(a, Task) and a.name == "sim_monitor" for a in m3_acts)

    # M002 wins on Case_EVA70 (2.35 >= 1.10) -> promoted to Stage-2 Full All-Cases `dl-sim` (`sim_monitor`)!
    fast_m2 = next(tv for tv in fast_tasks if tv.meta.get("model_id") == "M002")
    m2_acts = drv.done(
        fast_m2.id,
        files={"sim_monitor.json": {"ok": True, "sim_gain": 2.35, "cases": {"Case_EVA70": 2.35}}},
    )
    assert any(isinstance(a, Task) and a.name == "sim_monitor" for a in m2_acts)
    mon_m2 = next(tv for tv in drv.tasks.list(status="running", name="sim_monitor"))
    drv.done(
        mon_m2.id,
        files={
            "sim_monitor.json": {
                "ok": True,
                "sim_gain": 3.15,
                "cases": {"Case_Static": 5.85, "Case_EVA70": 2.35},
                "health_status": "healthy",
            }
        },
    )
    for cs_tv in list(drv.tasks.list(status="running", name="cache_sync")):
        drv.done(cs_tv.id, output_json={"ok": True})
    ana_m2 = next(tv for tv in drv.tasks.list(status="running", name="sim_analyze"))
    drv.done(
        ana_m2.id,
        files={
            "attribution.md": "# M002 beat M000 & WB_BASE across all cases with -53% latency",
            "attribution.json": {"verdict_tag": "GAIN", "summary": "53% latency drop + all-cases gain"},
        },
    )
    st_mod = _load_sub("state")
    assert st_mod.meets_latency_target(drv.state, drv.state["models"]["M002"]) is True
    assert st_mod.case_regression_summary(drv.state, drv.state["models"]["M002"])["all_non_regressing"] is True


# ---------------------------------------------------------------------------
# 5. Real RuntimeEngine E2E Integration + Cross-Run Baseline Reuse on Synthetic Repo
# ---------------------------------------------------------------------------


def _git_commit_all(repo: Path, msg: str) -> None:
    subprocess.run(["git", "add", "-A"], cwd=repo, check=True, capture_output=True)
    subprocess.run(["git", "commit", "-m", msg], cwd=repo, check=True, capture_output=True)


def _write_offline_eesm_script_proxy(work_dir: Path) -> None:
    """Create a universal zero-sim offline Script Proxy scoring both neural and white-box exported bundles."""
    pdir = work_dir / "lab" / "proxies" / "P01_eesm_script"
    pdir.mkdir(parents=True, exist_ok=True)
    (pdir / "manifest.json").write_text(
        json.dumps(
            {
                "proxy_id": "P01_eesm_script",
                "name": "Universal Bundle Waterfall Aging & 4-bit Clipping Proxy",
                "kind": "script",
                "direction": "max",
                "entry": ["$GROVE_PYTHON", "run_proxy.py", "--model-dir", "{model_dir}", "--out", "{out_json}"],
                "hypothesis": "Penalizes uncalibrated LLR temp, >2.45 overflow, and undamped Doppler boost.",
            },
            indent=2,
        ),
        encoding="utf-8",
    )
    (pdir / "run_proxy.py").write_text(
        "import argparse, json\n"
        "from pathlib import Path\n"
        "ap = argparse.ArgumentParser()\n"
        "ap.add_argument('--model-dir', type=Path, required=True)\n"
        "ap.add_argument('--out', type=Path, required=True)\n"
        "args = ap.parse_args()\n"
        "art = args.model_dir / 'model_artifact.json'\n"
        "if not art.is_file():\n"
        "    art = args.model_dir / 'artifact' / 'model_artifact.json'\n"
        "w = json.loads(art.read_text(encoding='utf-8'))['weights']\n"
        "hf = float(w['hf_boost'])\n"
        "damp = float(w['temporal_damping'])\n"
        "clip_v = float(w['outlier_clip'])\n"
        "temp = float(w['llr_temperature'])\n"
        "pen = 0.35 * max(0.0, clip_v - 2.45) + 1.2 * (temp - 1.0) ** 2 + 0.8 * max(0.0, 0.5 * hf - damp + 0.35)\n"
        "score = round(10.0 - pen, 5)\n"
        "args.out.write_text(json.dumps({'proxy_score': score}), encoding='utf-8')\n",
        encoding="utf-8",
    )


def _write_offline_llm_skill_proxy(work_dir: Path) -> None:
    """Create a universal LLM Diagnostic Skill Proxy (SKILL.md) under work/lab/proxies/P02_diag_skill."""
    pdir = work_dir / "lab" / "proxies" / "P02_diag_skill"
    pdir.mkdir(parents=True, exist_ok=True)
    (pdir / "manifest.json").write_text(
        json.dumps(
            {
                "proxy_id": "P02_diag_skill",
                "name": "LLM Universal Bundle Calibration Diagnostic Skill",
                "kind": "skill",
                "direction": "max",
                "skill_file": "SKILL.md",
                "hypothesis": "LLM inspection of exported bundle calibration parameters and anchor comparison.",
            },
            indent=2,
        ),
        encoding="utf-8",
    )
    (pdir / "SKILL.md").write_text(
        "# Universal Bundle Waterfall Calibration Diagnostic Skill\n"
        "Inspect `model_artifact.json` offline (never run wireless_sim_repo): check `outlier_clip <= 2.6`, "
        "`llr_temperature` near `1.0`, and balanced `temporal_damping` against `hf_boost`.\n",
        encoding="utf-8",
    )


def test_simbridge_end_to_end_runtime_on_synthetic_wireless_repo(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("GROVE_HOME", str(tmp_path / "grove_home"))
    proj = tmp_path / "wireless_proj"
    shutil.copytree(EXAMPLE_DIR, proj)

    cfg = yaml.safe_load((proj / "grove.yml").read_text(encoding="utf-8"))
    cfg["inputs"]["parallel_scientists"] = 1
    cfg["inputs"]["report_every_sims"] = 2
    cfg["inputs"]["min_prospective_trials"] = 2
    cfg["inputs"]["min_verified_models"] = 4
    cfg["inputs"]["target_rank_corr"] = 0.85
    cfg["inputs"]["target_sim_gain"] = 4.67
    cfg["inputs"]["latency_reduction"] = 0.50
    (proj / "grove.yml").write_text(yaml.safe_dump(cfg, allow_unicode=True), encoding="utf-8")

    subprocess.run(["git", "init"], cwd=proj, check=True, capture_output=True)
    subprocess.run(["git", "config", "user.email", "sb@grove.local"], cwd=proj, check=True, capture_output=True)
    subprocess.run(["git", "config", "user.name", "SimBridge Test"], cwd=proj, check=True, capture_output=True)
    _git_commit_all(proj, "initial two-codebase wireless setup with WB_BASE and staged sim")

    sim_file_before = (proj / "wireless_sim_repo" / "run_wireless_sim.py").read_bytes()

    engine = RuntimeEngine(proj)
    started = engine.start_or_resume()
    run_id = started["run_id"]
    run_dir = proj / ".grove" / "runs" / run_id
    work_dir = run_dir / "work"

    director_phase = 0
    rejected_m002_once = False

    deadline = time.monotonic() + 100.0
    while time.monotonic() < deadline:
        nxt = engine.next_step(run_id)
        if nxt.get("finished") or nxt.get("status") == "finished":
            break
        assert "attention" not in str(nxt.get("status", "")).lower(), (nxt, engine.get_status(run_id))
        if not nxt.get("dispatch"):
            engine.wait_for_change(run_id, seconds=0.5)
            continue

        for disp in nxt["dispatch"]:
            tid = disp["task_id"]
            order_path = proj / disp["order_path"]
            order_md = order_path.read_text(encoding="utf-8")
            header = parse_order_header(order_md)
            assert header is not None
            dispatch_n = int(header["dispatch"])
            role = str(header["role"])
            tdir = order_path.parent

            if role == "domain_analyst":
                dom_md = (
                    "# 无线信道估计与软解调多 Block 共享业务背景\n\n"
                    "- **Block 1 (`subband_taps`)**: 频域子带插值，高频在 EVA70/ETU200 下有 1-2 TTI 多普勒老化；\n"
                    "- **Block 2 (`quant_llr_head`)**: 4-bit ADC 动态范围 [-2.5, +2.5]，决定 LDPC EESM 软解调温度。\n"
                )
                (tdir / "domain_background.md").write_text(dom_md, encoding="utf-8")
                (tdir / "domain_map.json").write_text(
                    json.dumps(
                        {
                            "summary": "逆向梳理子带插值与4-bit软解调双Block物理机理及高多普勒哨兵场景",
                            "blocks": [
                                {"name": "subband_taps", "role": "频域插值与老化阻尼", "latency_share": "60%"},
                                {"name": "quant_llr_head", "role": "4-bit限幅与LLR温度校准", "latency_share": "40%"},
                            ],
                            "sentinel_cases": ["Case_Vehicular_Waterfall_EVA70"],
                        },
                        ensure_ascii=False,
                    ),
                    encoding="utf-8",
                )
                assert engine.complete_task(run_id, tid, dispatch_n, status="ok", summary="Domain background v1 ready")[
                    "ok"
                ]

            elif role == "scientist":
                _write_offline_eesm_script_proxy(work_dir)
                _write_offline_llm_skill_proxy(work_dir)
                (tdir / "lab_note.md").write_text(
                    "# Discovered 4-bit clipping, Doppler aging & BUILTIN_WHITEBOX_WEIGHTS in wireless_sim_repo\n",
                    encoding="utf-8",
                )
                (tdir / "outcome.json").write_text(
                    json.dumps(
                        {
                            "summary": "Built universal P01_eesm_script and P02_diag_skill for all bundle types",
                            "registered_proxies": ["P01_eesm_script", "P02_diag_skill"],
                            "hypotheses": [
                                {
                                    "id": "H01",
                                    "claim": "4-bit clipping + LLR temp + Doppler aging",
                                    "status": "confirmed",
                                }
                            ],
                        }
                    ),
                    encoding="utf-8",
                )
                assert engine.complete_task(run_id, tid, dispatch_n, status="ok", summary="Proxies registered")["ok"]

            elif role == "director":
                actions_payload: list[dict[str, Any]] = []
                if director_phase == 0:
                    director_phase = 1
                    actions_payload = [
                        {
                            "type": "propose_model",
                            "island": "loss_calib",
                            "change_tag": "静态尖锐MSE反例",
                            "delta_vs_base": "高频增强无阻尼(证伪探针)",
                            "parent": "M000",
                            "intent": "falsify",
                            "inspired_by": ["E001"],
                            "brief": "Test static MSE vs wireless simulation rank inversion",
                        },
                        {
                            "type": "propose_model",
                            "island": "whitebox_algo",
                            "change_tag": "纯白盒多普勒LMMSE",
                            "delta_vs_base": "免训练多普勒阻尼LMMSE",
                            "parent": "M000",
                            "intent": "gain",
                            "inspired_by": ["E001", "P01_eesm_script"],
                            "brief": "Export pure LMMSE bundle beating built-in WB_BASE without neural training",
                        },
                    ]
                elif director_phase == 1 and "M002" in (engine.get_status(run_id)["state"].get("models") or {}):
                    m2_state = engine.get_status(run_id)["state"]["models"]["M002"]
                    if m2_state.get("stage") == "simulated":
                        director_phase = 2
                        actions_payload = [
                            {
                                "type": "propose_model",
                                "island": "graybox_hybrid",
                                "change_tag": "灰盒限幅+LLR温度校准",
                                "delta_vs_base": "融合白盒限幅+LLR温度1.0+降时延54%",
                                "parent": "M000",
                                "intent": "gain",
                                "inspired_by": ["M002", "P01_eesm_script"],
                                "brief": "Inspect commons/bundles/M002 and fuse calibrated LLR temperature=1.0",
                            },
                            {
                                "type": "explore",
                                "parent_exp": "E001",
                                "title": "Verify universal proxy invariance across white-box & hybrid bundles",
                                "focus": "Cross-check EVA70 & ETU200 calibration sensitivity",
                            },
                        ]
                    else:
                        actions_payload = [
                            {
                                "type": "explore",
                                "parent_exp": "E001",
                                "title": "Audit ETU200 impulse tail",
                                "focus": "Prepare hybrid calibration priors",
                            }
                        ]
                else:
                    actions_payload = [{"type": "milestone_report"}]
                (tdir / "decision.json").write_text(
                    json.dumps(
                        {
                            "mode": "dispatch",
                            "island_weights": {"whitebox_algo": 1.4, "graybox_hybrid": 1.6},
                            "actions": actions_payload,
                        },
                        ensure_ascii=False,
                    ),
                    encoding="utf-8",
                )
                assert engine.complete_task(
                    run_id, tid, dispatch_n, status="ok", summary="Dispatched multi-island wave"
                )["ok"]

            elif role == "architect":
                wt_path = proj / ".grove" / "wt" / run_id / tid
                if "`M001`" in order_md:
                    # Island 6 (`loss_calib`): falsification trap optimizing static clean MSE
                    (wt_path / "model.py").write_text(
                        "from __future__ import annotations\n"
                        "def model_config() -> dict[str, object]:\n"
                        "    return {'arch': 'trap_sharp', 'hf_boost': 0.78, 'temporal_damping': 0.0, "
                        "'outlier_clip': 10.0, 'llr_temperature': 2.2, 'shrinkage_l2': 0.0005, 'latency_ms': 2.35}\n",
                        encoding="utf-8",
                    )
                    (tdir / "proposal.json").write_text(
                        json.dumps(
                            {
                                "change_tag": "复现 W0001: 静态尖锐MSE反例",
                                "delta_vs_base": "无阻尼高频增强(证伪探针)",
                                "novelty_tier": "novel",
                                "latency_ms": 2.35,
                                "hypothesis": "Falsify raw static val_mse",
                            },
                            ensure_ascii=False,
                        ),
                        encoding="utf-8",
                    )
                elif "`M002`" in order_md:
                    # Island 5 (`whitebox_algo`): zero-train pure white-box bundle via export_bundle.py!
                    clip_val = 2.50 if "GATEKEEPER REJECTION" in order_md else 3.10
                    (wt_path / "export_bundle.py").write_text(
                        "import argparse, json\n"
                        "from pathlib import Path\n"
                        "ap = argparse.ArgumentParser()\n"
                        "ap.add_argument('--out-dir', type=Path, required=True)\n"
                        "args = ap.parse_args()\n"
                        "args.out_dir.mkdir(parents=True, exist_ok=True)\n"
                        "payload = {\n"
                        "    'arch': 'pure_whitebox_doppler_lmmse',\n"
                        "    'weights': {\n"
                        "        'taps': [0.90, 0.88, 0.82, 0.78],\n"
                        "        'hf_boost': 0.05,\n"
                        "        'temporal_damping': 0.40,\n"
                        f"        'outlier_clip': {clip_val},\n"
                        "        'llr_temperature': 1.18,\n"
                        "    },\n"
                        "}\n"
                        "out_f = args.out_dir / 'model_artifact.json'\n"
                        "out_f.write_text(json.dumps(payload, indent=2), encoding='utf-8')\n",
                        encoding="utf-8",
                    )
                    (tdir / "proposal.json").write_text(
                        json.dumps(
                            {
                                "change_tag": "纯白盒多普勒LMMSE",
                                "delta_vs_base": f"免训白盒多普勒LMMSE+限幅{clip_val}",
                                "novelty_tier": "novel",
                                "latency_ms": 0.85,
                                "hypothesis": "Analytical Wiener-LMMSE taps + Doppler damping without neural training",
                            },
                            ensure_ascii=False,
                        ),
                        encoding="utf-8",
                    )
                else:
                    # Island 7 (`graybox_hybrid` M003): borrows M002 prior + drops latency by 54% (1.10ms vs 2.40ms)!
                    m2_commons = work_dir / "commons" / "bundles" / "M002" / "model_artifact.json"
                    assert m2_commons.is_file()
                    m2_clip = float(json.loads(m2_commons.read_text(encoding="utf-8"))["weights"]["outlier_clip"])
                    (wt_path / "model.py").write_text(
                        "from __future__ import annotations\n"
                        "def model_config() -> dict[str, object]:\n"
                        "    return {'arch': 'graybox_hybrid_winner', 'hf_boost': 0.0, 'temporal_damping': 0.65, "
                        f"'outlier_clip': {min(2.45, m2_clip)}, 'llr_temperature': 1.0, 'shrinkage_l2': 0.055, "
                        "'latency_ms': 1.10}\n",
                        encoding="utf-8",
                    )
                    (tdir / "proposal.json").write_text(
                        json.dumps(
                            {
                                "change_tag": "灰盒限幅+LLR温度校准",
                                "delta_vs_base": "融合白盒限幅+LLR校准+降时延54%",
                                "novelty_tier": "novel",
                                "latency_ms": 1.10,
                                "hypothesis": "Compose M002 white-box clipping/aging prior with learned LLR temp=1.0",
                                "borrowed_bundles": ["M002"],
                            },
                            ensure_ascii=False,
                        ),
                        encoding="utf-8",
                    )
                assert engine.complete_task(
                    run_id, tid, dispatch_n, status="ok", summary="Implemented island proposal"
                )["ok"]

            elif role == "blind_assessor":
                marker = "Target prediction bundle directory to evaluate offline: `"
                art_str = order_md.split(marker, 1)[1].split("`", 1)[0]
                art_file = Path(art_str) / "model_artifact.json"
                if not art_file.is_file():
                    art_file = Path(art_str) / "artifact" / "model_artifact.json"
                w = json.loads(art_file.read_text(encoding="utf-8"))["weights"]
                skill_score = round(
                    10.0
                    - float(w["outlier_clip"]) * 0.4
                    - abs(float(w["llr_temperature"]) - 1.0) * 1.5
                    + float(w["temporal_damping"]) * 0.3,
                    4,
                )
                (tdir / "prediction.json").write_text(
                    json.dumps(
                        {
                            "proxy_score": skill_score,
                            "confidence": 0.92,
                            "rationale": "Inspected bundle clip, LLR temperature & Doppler damping offline",
                        }
                    ),
                    encoding="utf-8",
                )
                assert engine.complete_task(run_id, tid, dispatch_n, status="ok", summary=f"Skill={skill_score}")["ok"]

            elif role == "sim_gatekeeper":
                if "`M002`" in order_md and not rejected_m002_once:
                    rejected_m002_once = True
                    (tdir / "gate_decision.json").write_text(
                        json.dumps(
                            {
                                "decision": "reject",
                                "reason": "White-box bundle outlier_clip=3.10 exceeds 4-bit ADC full-scale (+/-2.5)",
                                "fix_instructions": "Bound outlier_clip <= 2.50 in export_bundle.py before simulation",
                            }
                        ),
                        encoding="utf-8",
                    )
                    assert engine.complete_task(
                        run_id, tid, dispatch_n, status="ok", summary="Bounced M002 for clip fix"
                    )["ok"]
                else:
                    (tdir / "gate_decision.json").write_text(
                        json.dumps(
                            {
                                "decision": "approve",
                                "reason": "Bundle schema verified; passes soft scientific admission",
                            }
                        ),
                        encoding="utf-8",
                    )
                    assert engine.complete_task(
                        run_id, tid, dispatch_n, status="ok", summary="Approved for simulation"
                    )["ok"]

            elif role == "sim_monitor":
                pytest.fail("Local simulation must run as a background script without claiming an agent")

            elif role == "sim_analyst":
                mid = order_md.split("## Post-Simulation Deep Attribution for `", 1)[1].split("`", 1)[0]
                arch_str = order_md.split("- Permanent Archive Directory: `", 1)[1].split("`", 1)[0]
                bul_str = order_md.split("- Public Voluntary Reading Room: `", 1)[1].split("`", 1)[0]
                tag = "DROP" if mid == "M001" else "GAIN"
                md_report = f"# Six-Dimension Attribution for {mid} [{tag}]\nVerified across 4 wireless scenarios.\n"
                # Routine results stay off the bulletin. Grove must still archive every task's report.
                assert Path(arch_str).name == mid
                if mid in ("M001", "M003"):
                    with Path(bul_str).open("a", encoding="utf-8") as bf:
                        bf.write(f"\n## [{tag}] {mid}\n- Wireless simulation finding.\n")
                (tdir / "attribution.md").write_text(md_report, encoding="utf-8")
                (tdir / "attribution.json").write_text(
                    json.dumps(
                        {
                            "verdict_tag": tag,
                            "summary": f"{mid} classified as {tag} across four cases",
                            "island_next_hint": "Exploit 2.45 pre-clipping + LLR temp=1.0",
                            "proxy_feedback": "Both Script and Skill proxies ranked candidate accurately",
                        }
                    ),
                    encoding="utf-8",
                )
                assert engine.complete_task(run_id, tid, dispatch_n, status="ok", summary=f"Analyzed {mid} ({tag})")[
                    "ok"
                ]

            elif role == "reporter":
                latest_md = (work_dir / "reports" / "LATEST_REPORT.md").read_text(encoding="utf-8")
                assert "高增益召回率" in latest_md and "混合配对准确率" in latest_md
                (tdir / "milestone.md").write_text(latest_md, encoding="utf-8")
                (tdir / "digest.json").write_text(
                    json.dumps(
                        {
                            "headline": "7-Island SimBridge beat both M000 & built-in LMMSE WB_BASE with -54% latency",
                            "next_judgment": "Universal Script & Skill proxies verified; graybox_hybrid leads SOTA.",
                            "next_priorities": [
                                "Adopt P01_eesm_script as fast offline pre-gate across all 7 islands",
                                "Deploy M003 graybox_hybrid calibration parameters",
                            ],
                            "markdown": latest_md,
                        }
                    ),
                    encoding="utf-8",
                )
                assert engine.complete_task(run_id, tid, dispatch_n, status="ok", summary="Published report")["ok"]
    else:
        raise TimeoutError(f"SimBridge E2E run did not finish within timeout: {engine.get_status(run_id)}")

    status = engine.get_status(run_id)
    assert status["status"] == "finished"
    for mid in ("M001", "M002", "M003"):
        assert len(status["state"]["models"][mid]["fast_sim_cases"]) == 1
        archive = work_dir / "benchmark" / "sim_archive" / mid
        assert (archive / "sim_record.json").exists()
        assert mid in (archive / "attribution.md").read_text(encoding="utf-8")
        record = json.loads((archive / "attribution.json").read_text(encoding="utf-8"))
        assert all(record[k] for k in ("analysis_summary", "proxy_feedback", "island_next_hint"))
    bulletin = (work_dir / "commons" / "bulletin.md").read_text(encoding="utf-8")
    assert "M001" in bulletin and "M003" in bulletin and "M002" not in bulletin
    st_data = status["state"]

    # 1. Simulation repo remained 100% untouched
    assert (proj / "wireless_sim_repo" / "run_wireless_sim.py").read_bytes() == sim_file_before

    # 2. Verify dual baselines, shared domain_background.md, anti-boilerplate tag on M001, 54% latency drop on M003,
    #    and all-4-cases non-regression on M003!
    assert (work_dir / "commons" / "domain_background.md").is_file()
    wb_gain = float(st_data["wb_baseline"]["sim_gain"])
    m0 = st_data["models"]["M000"]
    m1 = st_data["models"]["M001"]
    m2 = st_data["models"]["M002"]
    m3 = st_data["models"]["M003"]
    assert "复现" not in m1["change_tag"], "Boilerplate '复现 W0001:' must be stripped!"
    assert m0["latency_ms"] == pytest.approx(2.40)
    assert m3["latency_ms"] == pytest.approx(1.10)  # >50% latency reduction!
    assert all(float(m3["cases"][c]) >= float(m0["cases"][c]) for c in m0["cases"]), "M003 beat M000 on ALL 4 cases!"
    assert m3["sim_gain"] > m2["sim_gain"] > wb_gain > m0["sim_gain"]

    # 3. Verify Grove Web Process Canvas, `domain_bg` deliverable badge, Overviews, Smooth Pareto & Zero Spaghetti!
    from grove.web.archive import archive_html, build_archive_bundle
    from grove.web.node_panels import load_node_panels
    from grove.web.payload import build_run_payload

    web_payload = build_run_payload(run_dir)
    assert web_payload["dropped_panel_issues"] == []
    assert web_payload["process_canvas"]["kind"] == "graph"
    assert web_payload["process_canvas"]["best"] == "M003"
    assert "高增益召回率" in json.dumps(web_payload, ensure_ascii=False)

    expected_nodes = {
        "plumb",
        "domain_bg",
        "director",
        "E001",
        "P01_eesm_script",
        "P02_diag_skill",
        "M000",
        "M001",
        "M002",
        "M003",
        "R01",
    }
    canvas_nodes = {n["id"]: n for n in web_payload["process_canvas"]["nodes"]}
    enriched_nodes = {n["id"]: n for n in web_payload["nodes"]}
    assert expected_nodes.issubset(canvas_nodes.keys())
    assert "domain_background.md" in canvas_nodes["domain_bg"]["badges"]
    dom_delivs = [d["path"] for d in enriched_nodes["domain_bg"].get("deliverables", [])]
    assert any("domain_background.md" in p for p in dom_delivs), "domain_bg node must highlight domain_background.md!"

    for nid in ("domain_bg", "P01_eesm_script", "P02_diag_skill", "M002", "M003", "E001", "director", "R01"):
        np_res = load_node_panels(run_dir, nid, baseline=web_payload["baseline"])
        assert np_res["found"] is True and np_res["issues"] == [], f"Node panels failed for {nid}: {np_res}"

    _run_pl, bundle = build_archive_bundle(run_dir)
    rendered_html = archive_html(bundle)
    assert "simbridge" in rendered_html and "domain_background.md" in rendered_html

    # 4. Cross-Run Baseline Reuse Verification: start Run #2 on the same repo HEAD BEFORE mutating model.py!
    assert (proj / ".grove" / "simbridge_cache" / "baseline_m000" / "manifest.json").is_file()
    assert (proj / ".grove" / "simbridge_cache" / "wb_baseline.json").is_file()
    assert (proj / ".grove" / "simbridge_cache" / "domain_background.md").is_file()

    started2 = engine.start_or_resume()
    run2_id = started2["run_id"]
    assert run2_id != run_id
    cache_deadline = time.monotonic() + 15.0
    while time.monotonic() < cache_deadline:
        nxt2 = engine.next_step(run2_id)
        if nxt2.get("dispatch"):
            break
        engine.wait_for_change(run2_id, seconds=0.3)
    st2 = engine.get_status(run2_id)["state"]
    assert st2["models"]["M000"]["reused_cache"] is True, "Run #2 must reuse M000 from cache in 0 seconds!"
    assert st2["models"]["M000"]["stage"] == "simulated", "Run #2 must NOT re-train or re-simulate M000!"
    assert st2["wb_baseline"]["reused_cache"] is True, "Run #2 must reuse WB_BASE from cache!"
    assert st2["domain_bg"]["state"] == "done", "Run #2 must hydrate domain_background.md from cache!"
    engine.control_run(run2_id, action="stop")

    # 5. Finally verify `grove apply --in-place` of Run #1's winning M003!
    engine.apply_task_snapshot(run_id, in_place=True)
    assert "graybox_hybrid_winner" in (proj / "model.py").read_text(encoding="utf-8")


# ---------------------------------------------------------------------------
# 6. First-Principles Verification: Atomic Multi-Server Cluster Claims,
#    Progressive T=0 Parallel Startup, Zero-Idle Sim Feeding & Pareto Novelty
# ---------------------------------------------------------------------------


def test_first_principles_zero_idle_sim_cluster_coordination_and_pareto_novelty(tmp_path: Path) -> None:
    st_mod = _load_sub("state")
    claim_script = SIMBRIDGE_DIR / "scripts" / "cluster_claim.py"
    wdir = tmp_path / "cluster_work"

    # 1. Atomic multi-server GPU/NPU/TRAINMCP device claim prevents collision across parallel train_runners
    r1 = subprocess.run(
        [
            sys.executable,
            str(claim_script),
            "acquire",
            "--work-dir",
            str(wdir),
            "--model-id",
            "M001",
            "--pool",
            "gpu_srv_A",
            "--device",
            "cuda:0",
            "--free-total",
            "3",
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert r1.returncode == 0 and json.loads(r1.stdout)["ok"] is True

    # Sibling train_runner M002 attempting to grab the same shared GPU cuda:0 is atomically rejected
    r_conflict = subprocess.run(
        [
            sys.executable,
            str(claim_script),
            "acquire",
            "--work-dir",
            str(wdir),
            "--model-id",
            "M002",
            "--pool",
            "gpu_srv_A",
            "--device",
            "cuda:0",
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert r_conflict.returncode == 1 and json.loads(r_conflict.stdout)["held_by"] == "M001"

    # Queue-based TRAINMCP pool allows multiple concurrent remote submissions without false conflict
    for mid in ("M003", "M004"):
        rq = subprocess.run(
            [
                sys.executable,
                str(claim_script),
                "acquire",
                "--work-dir",
                str(wdir),
                "--model-id",
                mid,
                "--pool",
                "TRAINMCP",
                "--device",
                "remote",
            ],
            capture_output=True,
            text=True,
            check=False,
        )
        assert rq.returncode == 0

    r_rel = subprocess.run(
        [sys.executable, str(claim_script), "release", "--work-dir", str(wdir), "--model-id", "M001"],
        capture_output=True,
        text=True,
        check=False,
    )
    assert r_rel.returncode == 0

    # 2. Progressive T=0 Parallel Cold-Start (only baseline structure + latency_ms known; async WB_BASE + M000 train +
    #    Director Turn 1 ALL ignite in parallel) + Zero-Idle Sim Feeding when shared GPUs saturate!
    drv = _Driver(
        tmp_path / "fp_drv",
        overrides={
            "sim_dir": "",
            "train_cmd": [],
            "sim_cmd": [],
            "agentic_train": True,
            "latency_reduction": 0.50,
            "parallel_scientists": 1,
            "execution_notes": "mfu-bottlenect + TRAINMCP/shared GPU/NPU + dl-sim skill",
        },
    )
    drv.start()
    drv.done("t-0001", files={"contract.json": {"use_agent_train": True, "use_sim_skill": True, "run_wb_async": True}})
    chk_tv = next(tv for tv in drv.tasks.list(status="running", name="plumb_check"))
    w0 = drv.done(
        chk_tv.id,
        output_json={
            "ok": True,
            "sim_dir": "",
            "train_cmd": [],
            "sim_cmd": [],
            "use_agent_train": True,
            "use_sim_skill": True,
            "run_wb_async": True,
            "observed_free_devices": 4,
            "base_latency_ms": 2.40,
            "train_metric": "val_loss",
            "train_direction": "min",
            "sim_metric": "sim_gain_db",
            "sim_direction": "max",
            "wb_baseline": {"ready": False},
        },
    )
    w0_names = {t.name for t in w0 if isinstance(t, Task)}
    # At T=0, wb_sim, M000 train_runner, domain_survey, scientist explore, AND director ALL launch in parallel!
    assert {"wb_sim", "train_runner", "domain_survey", "explore", "direct"}.issubset(w0_names)

    # Director asks for premature refinement. The architect must change the mechanism before training.
    # Also dispatches an intermediate Pareto stepping-stone (1.65ms, -31% vs 2.40ms) + whitebox_algo Gen-1
    dir1 = next(tv for tv in drv.tasks.list(status="running", name="direct"))
    drv.done(
        dir1.id,
        files={
            "decision.json": {
                "mode": "dispatch",
                "actions": [
                    {
                        "type": "propose_model",
                        "island": "block_fit",
                        "parent": "M000",
                        "novelty_tier": "refinement",
                        "change_tag": "频时解耦中间态块",
                        "delta_vs_base": "频时解耦块(-31%时延)",
                    },
                    {
                        "type": "propose_model",
                        "island": "whitebox_algo",
                        "novelty_tier": "novel",
                        "novelty_axis": "physics_prior",
                        "change_tag": "一阶多普勒白盒",
                        "delta_vs_base": "一阶多普勒补偿白盒",
                    },
                ],
            }
        },
    )
    m1 = drv.state["models"]["M001"]
    assert m1["novelty_tier"] == "refinement"
    first = _tid(drv, "propose", "M001")
    rejected = drv.done(
        first, files={"proposal.json": {"novelty_tier": "refinement", "hypothesis": "Adjust width only"}}
    )
    assert m1["novelty_tier"] == "refinement" and m1["stage"] == "proposed"
    retry = next(t for t in rejected if isinstance(t, Task) and t.name == "propose")
    assert retry.workdir["from"] == f"task:{first}" and "refinement" in retry.brief
    assert not any(t.meta.get("model_id") == "M001" for t in drv.tasks.list(name="cand_check"))

    # Intermediate Pareto latency 1.65ms (> 1.20ms -50% target) passes cand_check without premature latency blocking!
    for p_tv in list(drv.tasks.list(status="running", name="propose")):
        mid = str(p_tv.meta["model_id"])
        drv.done(
            p_tv.id,
            files={
                "proposal.json": {
                    "change_tag": drv.state["models"][mid]["change_tag"],
                    "latency_ms": 1.65 if mid == "M001" else 0.80,
                    "novelty_tier": "novel",
                    "novelty_axis": "factorization" if mid == "M001" else "physics_prior",
                    "hypothesis": "Separate time and frequency" if mid == "M001" else "Correct Doppler drift",
                }
            },
        )
    for cc_tv in list(drv.tasks.list(status="running", name="cand_check")):
        mid = str(cc_tv.meta["model_id"])
        drv.done(
            cc_tv.id,
            output_json={
                "ok": True,
                "changed_files": ["model.py"],
                "artifact_dir": f"/tmp/{mid}_art",
                "anon_artifact_dir": f"/tmp/{mid}_anon",
            },
        )
    assert drv.state["models"]["M001"]["stage"] in ("ready_train", "training")
    assert m1["novelty_tier"] == "novel" and m1["novelty_axis"] == "factorization"

    # Shared GPU cluster gets temporarily saturated by colleagues -> M001 yields `deferred_no_resource` cleanly!
    tr_m1 = next(
        tv for tv in drv.tasks.list(status="running", name="train_runner") if tv.meta.get("model_id") == "M001"
    )
    drv.done(
        tr_m1.id,
        files={
            "train_result.json": {
                "status": "deferred_no_resource",
                "observed_free_devices": 0,
                "reason": "Colleagues temporarily occupying all 8 GPUs on shared servers",
            }
        },
    )
    assert drv.state["models"]["M001"]["stage"] == "ready_train"
    assert drv.state["cluster"]["saturated"] is True

    # Async WB_BASE finishes (2.45 dB) and whitebox_algo M002 finishes Full Sim (2.60 dB, beating WB_BASE!)
    wb_tv = next(tv for tv in drv.tasks.list(status="running", name="wb_sim"))
    drv.done(
        wb_tv.id,
        files={
            "sim_monitor.json": {
                "ok": True,
                "name": "内置LMMSE",
                "sim_gain": 2.45,
                "cases": {"Static": 5.8, "EVA70": 1.2},
            }
        },
    )
    for cs_tv in list(drv.tasks.list(status="running", name="cache_sync")):
        drv.done(cs_tv.id, output_json={"ok": True})
    assert drv.state["wb_baseline"]["sim_gain"] == pytest.approx(2.45)

    pr_m2 = next(tv for tv in drv.tasks.list(status="running", name="prereg_eval"))
    drv.done(pr_m2.id, output_json={"ok": True, "model_id": "M002", "script_scores": {}, "pending_skills": []})
    gate_m2 = next(tv for tv in drv.tasks.list(status="running", name="sim_gate"))
    drv.done(gate_m2.id, files={"gate_decision.json": {"decision": "approve", "reason": "Sound white-box"}})
    # Sentinel fast-sim unlocked from WB_BASE even while M000 is still training!
    fast_m2 = next(tv for tv in drv.tasks.list(status="running", name="sim_fast"))
    drv.done(fast_m2.id, files={"sim_monitor.json": {"ok": True, "sim_gain": 1.65, "cases": {"EVA70": 1.65}}})
    mon_m2 = next(tv for tv in drv.tasks.list(status="running", name="sim_monitor"))
    drv.done(
        mon_m2.id,
        files={"sim_monitor.json": {"ok": True, "sim_gain": 2.65, "cases": {"Static": 5.85, "EVA70": 1.65}}},
    )
    for cs_tv in list(drv.tasks.list(status="running", name="cache_sync")):
        drv.done(cs_tv.id, output_json={"ok": True})
    ana_m2 = next(tv for tv in drv.tasks.list(status="running", name="sim_analyze"))
    wake_acts = drv.done(
        ana_m2.id,
        files={"attribution.md": "# M002", "attribution.json": {"verdict_tag": "GAIN", "summary": "Beat WB_BASE"}},
    )

    # CRITICAL FIRST-PRINCIPLES CHECK:
    # Right now `cluster.saturated == True` (free_train == 0) AND `explore` E001 is still running (free_sci == 0),
    # YET because the simulation pipe just became IDLE (`sim_hungry == True`), `director` WAKES UP IMMEDIATELY
    # to keep iterating zero-train whitebox_algo so precious simulation slots never sit idle!
    assert any(isinstance(a, Task) and a.name == "direct" for a in wake_acts)

    assert not st_mod.breakthrough_models(drv.state), "A pending baseline cannot establish a breakthrough"
    # 3. Congestion- & Pareto-Aware Fast-Sim Funnel check
    drv.state["models"]["M000"].update(
        {
            "stage": "simulated",
            "sim_seq": 1,
            "latency_ms": 2.40,
            "sim_gain": 1.90,
            "cases": {"Static": 5.8, "EVA70": 1.0},
        }
    )
    drv.state["models"]["M005"] = {
        "id": "M005",
        "stage": "ready_sim",
        "latency_ms": 1.40,
    }
    drv.state["models"]["M006"] = {
        "id": "M006",
        "stage": "simulating",
        "latency_ms": 1.35,
    }
    # Now full_sim_backlog == 2 (congested!), and M002 (0.80ms) already achieved EVA70 = 1.65 (vs M000 = 1.00).
    # A mediocre slower candidate M007 (1.50ms) scoring only 1.05 on EVA70 barely beats M000 (1.00) but is dominated
    # in its latency bracket -> stopped at Stage 1 under high simulation congestion!
    m_mediocre = {"id": "M007", "island": "arch_nas", "intent": "gain", "latency_ms": 1.50}
    promo_congested, _reason = st_mod.should_promote_fast_sim(
        drv.state, m_mediocre, fast_gain=1.05, fast_cases={"EVA70": 1.05}
    )
    assert promo_congested is False, "Congested sim queue must stop dominated mediocre candidates at Stage 1!"

    # Meanwhile a faster Pareto-pioneering candidate M008 (0.65ms < all simulated models!) is promoted!
    m_pioneer = {"id": "M008", "island": "block_fit", "intent": "gain", "latency_ms": 0.65}
    promo_pioneer, _reason2 = st_mod.should_promote_fast_sim(
        drv.state, m_pioneer, fast_gain=1.05, fast_cases={"EVA70": 1.05}
    )
    assert promo_pioneer is True, "Faster Pareto-pioneering latency candidate must promote!"

    # And M002 (which beat M000 & WB_BASE) is now unlocked as a breakthrough parent eligible for refinement!
    bt_unlocked = [m["id"] for m in st_mod.breakthrough_models(drv.state)]
    assert "M002" in bt_unlocked


def _tid(d: _Driver, name: str, mid: str | None = None) -> str:
    return next(t.id for t in d.tasks.list(name=name, status="running") if not mid or t.meta["model_id"] == mid)


def _remote(d: _Driver, *, whitebox: bool = False) -> None:
    d.start()
    d.done("t-0001", files={"contract.json": {"use_agent_train": True, "use_sim_skill": True}})
    d.done(
        _tid(d, "plumb_check"),
        output_json={
            "ok": True,
            "sim_dir": "",
            "train_cmd": [],
            "sim_cmd": [],
            "use_agent_train": True,
            "use_sim_skill": True,
            "run_wb_async": whitebox,
            "observed_free_devices": 3,
            "train_metric": "loss",
            "train_direction": "min",
            "sim_metric": "gain",
            "sim_direction": "max",
            "case_ids": ["A/1", "B/1"],
        },
    )


def _nas(d: _Driver) -> str:
    d.done(
        _tid(d, "direct"),
        files={
            "decision.json": {
                "actions": [
                    {"type": "propose_model", "island": "arch_nas", "change_tag": "attention"},
                ]
            }
        },
    )
    code = _tid(d, "propose")
    d.done(
        code,
        files={
            "proposal.json": {
                "change_tag": "attention",
                "latency_ms": 1.2,
                "novelty_tier": "novel",
                "novelty_axis": "long_context",
                "hypothesis": "Attention should reduce burst errors under long delay spread.",
            }
        },
    )
    d.done(_tid(d, "cand_check"), output_json={"ok": True, "changed_files": ["model.py"]})
    return code


@pytest.mark.parametrize(
    "proposal",
    [
        {"novelty_tier": "refinement", "hypothesis": "Only change learning rate"},
        {"novelty_tier": "unknown", "hypothesis": "Test a new mechanism"},
        {"novelty_tier": "novel", "hypothesis": "  "},
        {},
    ],
)
def test_unsupported_novelty_never_reaches_training(tmp_path: Path, proposal: dict[str, str]) -> None:
    d = _Driver(tmp_path, {"train_cmd": [], "sim_cmd": [], "agentic_train": True})
    _remote(d)
    act = {"type": "propose_model", "island": "arch_nas"}
    d.done(_tid(d, "direct"), files={"decision.json": {"actions": [act]}})
    model = d.state["models"]["M001"]
    assert not model.get("novelty_tier")
    for _ in range(d.state["cfg"]["max_repair"]):
        d.done(_tid(d, "propose", "M001"), files={"proposal.json": proposal})
    assert model["stage"] == "failed"
    assert not any(t.meta.get("model_id") == "M001" for t in d.tasks.list(name="cand_check"))
    assert not any(t.meta.get("model_id") == "M001" for t in d.tasks.list(name="train_runner"))


def test_queued_training_single_poll_resume_cancel_and_repair(tmp_path: Path) -> None:
    from grove.api import Resumed

    d = _Driver(tmp_path, {"train_cmd": [], "sim_cmd": [], "agentic_train": True})
    _remote(d)
    for mid in ("M000", "M001"):
        if mid == "M001":
            code = _nas(d)
        d.done(
            _tid(d, "train_runner", mid),
            files={
                "train_result.json": {
                    "status": "submitted",
                    "job_id": mid,
                    "backend": "gpu-a",
                    "cluster_pools": {"gpu-a": "busy"},
                }
            },
        )
    assert not list(d.tasks.list(name="train_runner", status="running"))
    assert len(list(d.tasks.list(name="watch_tick", status="running"))) == 1
    assert not d.state["models"]["M001"]["full_trained"]
    d.state = json.loads(json.dumps(d.state))
    resumed = d.method.on_event(d._ctx(), Resumed(after=30))
    assert not any(isinstance(a, Task) and a.name in ("watch_tick", "train_runner") for a in resumed)

    d.done(_tid(d, "watch_tick"))
    observations = {
        "M000": {"job_id": "M000", "backend": "gpu-a", "status": "running"},
        "M001": {"job_id": "stale", "backend": "gpu-a", "status": "failed"},
    }
    d.done(_tid(d, "inspect_jobs"), files={"observations.json": {"jobs": observations}})
    assert set(d.state["jobs"]) == {"M000", "M001"}
    d.done(_tid(d, "watch_tick"))
    observations["M001"].update(job_id="M001", status="cancel_pending")
    d.done(_tid(d, "inspect_jobs"), files={"observations.json": {"jobs": observations}})
    assert d.state["jobs"]["M001"]["status"] == "cancel_pending"
    d.done(_tid(d, "watch_tick"))
    observations["M001"].update(status="failed", reason="shape mismatch at encoder.py:28")
    observations["M000"].update(
        status="completed", full_trained=True, train_val=0.1, artifact_dir="/tmp/real", anon_artifact_dir="/tmp/anon"
    )
    actions = d.done(_tid(d, "inspect_jobs"), files={"observations.json": {"jobs": observations}})
    repair = next(t for t in actions if isinstance(t, Task) and t.name == "propose")
    assert repair.workdir["from"] == f"task:{code}" and "shape mismatch" in repair.brief
    assert d.state["models"]["M002"]["parent"] == "M001"
    for key in ("novelty_tier", "novelty_axis", "hypothesis"):
        assert d.state["models"]["M002"][key] == d.state["models"]["M001"][key]
    assert d.state["models"]["M001"]["stage"] == "failed"
    assert not d.state["jobs"]
    assert _tid(d, "prereg_eval", "M000")


def test_deferred_training_rotates_the_single_probe_without_busy_retry(tmp_path: Path) -> None:
    d = _Driver(tmp_path, {"train_cmd": [], "sim_cmd": [], "train_slots": 1, "poll_seconds": 7})
    _remote(d)
    _nas(d)
    assert d.state["models"]["M001"]["stage"] == "ready_train"
    for blocked, next_mid in (("M000", "M001"), ("M001", "M000")):
        d.done(
            _tid(d, "train_runner", blocked),
            files={"train_result.json": {"status": "deferred_no_resource", "reason": "No compatible device"}},
        )
        assert not list(d.tasks.list(name="train_runner", status="running"))
        d.done(_tid(d, "watch_tick"))
        (probe,) = d.tasks.list(name="train_runner", status="running")
        assert probe.meta["model_id"] == next_mid


def test_refinement_of_measured_breakthrough_is_allowed_and_survives_repair(tmp_path: Path) -> None:
    d = _Driver(tmp_path, {"train_cmd": [], "sim_cmd": []})
    _remote(d)
    _nas(d)
    for i, mid in enumerate(("M000", "M001")):
        d.state["models"][mid].update(stage="simulated", sim_seq=i + 1, sim_gain=i + 1.0)
    request = {"island": "arch_nas", "parent": "M001", "novelty_tier": "refinement"}
    mid, _ = d.method._enqueue_model_proposal(d._ctx(), request)
    m = d.state["models"][mid]
    proposal = {**request, "novelty_axis": "width", "hypothesis": "Test width sensitivity of the verified block."}
    assert not d.method._apply_proposal_tags_and_novelty(d.state, m, proposal)
    assert m["novelty_tier"] == "refinement"
    actions = d.method._training_failure(d._ctx(), m, "bad shape")
    repair = next(a for a in actions if isinstance(a, Task) and a.name == "propose")
    child = d.state["models"][repair.meta["model_id"]]
    assert not d.method._apply_proposal_tags_and_novelty(d.state, child, proposal)
    assert child["novelty_tier"] == "refinement" and child["hypothesis"] == proposal["hypothesis"]
    assert d.method._apply_proposal_tags_and_novelty(d.state, child, {"novelty_tier": "novel"})


def test_backoff_no_busy_loop_and_invalid_receipt_blocks_sim(tmp_path: Path) -> None:
    d = _Driver(tmp_path, {"train_cmd": [], "sim_cmd": [], "poll_seconds": 7})
    _remote(d)
    for seconds in (7, 14):
        acts = d.done(_tid(d, "train_runner"), files={"train_result.json": {"status": "deferred_no_resource"}})
        assert not list(d.tasks.list(name="train_runner", status="running"))
        tick = next(a for a in acts if isinstance(a, Task) and a.name == "watch_tick")
        assert str(seconds) in tick.argv
        d.done(_tid(d, "watch_tick"))
    from grove.api import Attention

    failed = d.done(_tid(d, "train_runner"), files={"train_result.json": {"status": "failed"}})
    assert all(isinstance(a, Task) for a in failed)
    archive = next(t for t in d.tasks.list(name="cache_sync") if t.meta["sync_mode"] == "reflection")
    (notice,) = d.done(archive.id)
    assert isinstance(notice, Attention) and "Baseline training failed" in notice.message
    assert not d.state["models"]["M000"]["full_trained"]
    assert not list(d.tasks.list(name="prereg_eval"))


def test_shared_quota_and_case_manifest(tmp_path: Path) -> None:
    d = _Driver(tmp_path, {"train_cmd": [], "sim_cmd": [], "sim_slots": 1})
    _remote(d, whitebox=True)
    d.done(
        _tid(d, "train_runner"),
        files={
            "train_result.json": {
                "status": "completed",
                "full_trained": True,
                "train_val": 0.1,
                "artifact_dir": "/tmp/art",
                "anon_artifact_dir": "/tmp/anon",
            }
        },
    )
    d.done(_tid(d, "prereg_eval"), output_json={"script_scores": {}})
    assert not list(d.tasks.list(name="sim_monitor"))
    d.done(
        _tid(d, "wb_sim"),
        files={
            "sim_monitor.json": {
                "ok": True,
                "sim_gain": 1.0,
                "cases": {"A/1": 1.0, "B/1": 1.0},
            }
        },
    )
    d.done(
        _tid(d, "sim_monitor"),
        files={
            "sim_monitor.json": {
                "ok": True,
                "sim_gain": 2.0,
                "cases": {"A/1": 2.0},
            }
        },
    )
    assert d.state["models"]["M000"]["stage"] == "failed"
    assert "sim_gain" not in d.state["models"]["M000"]
    base = {"cases": {"A/1": 2.0, "B/1": 2.0}}
    partial = {"cases": {"A/1": 2.1}}
    assert not _load_sub("islands")._all_cases_pass_vs_m0(partial, base, "max")
    d.state["models"]["M000"].update(base)
    assert not _load_sub("state").case_regression_summary(d.state, partial)["all_non_regressing"]


def test_simulation_capacity_learns_from_running_not_tickets(tmp_path: Path) -> None:
    d = _Driver(tmp_path, {"train_cmd": [], "sim_cmd": []})
    _remote(d, whitebox=True)
    receipt = {"status": "submitted", "backend": "sim", "job_id": "w"}
    d.done(_tid(d, "wb_sim"), files={"sim_monitor.json": receipt})
    assert d.state["capacity"]["window"] == 1
    d.done(_tid(d, "watch_tick"))
    receipt.update(status="running")
    d.done(_tid(d, "inspect_jobs"), files={"observations.json": {"jobs": {"WB_BASE": receipt}}})
    assert d.state["capacity"]["window"] == 2
    d.done(
        _tid(d, "train_runner"),
        files={
            "train_result.json": {
                "status": "completed",
                "full_trained": True,
                "train_val": 0.1,
                "artifact_dir": "/tmp/art",
                "anon_artifact_dir": "/tmp/anon",
            }
        },
    )
    d.done(_tid(d, "prereg_eval"), output_json={"script_scores": {}})
    queued = {"status": "queued", "backend": "sim", "job_id": "a"}
    d.done(_tid(d, "sim_monitor"), files={"sim_monitor.json": queued})
    assert d.state["capacity"]["window"] == 1
    assert set(d.state["jobs"]) == {"M000", "WB_BASE"}
    d.done(_tid(d, "watch_tick"))
    for item in (queued, receipt):
        item.update(status="completed", ok=True, cases={"A/1": 1, "B/1": 2}, sim_gain=1.5)
    d.done(_tid(d, "inspect_jobs"), files={"observations.json": {"jobs": {"WB_BASE": receipt, "M000": queued}}})
    assert d.state["models"]["M000"]["stage"] == "simulated"
    assert not d.state["jobs"] and not d.state["wb_sim_busy"]


def test_concurrent_archive_keeps_every_result(tmp_path: Path) -> None:
    import os
    from concurrent.futures import ThreadPoolExecutor

    def store(i: int) -> None:
        payload = {"id": f"M00{i}", "cases": {"A/1": i}, "sim_gain": i}
        subprocess.run(
            [
                sys.executable,
                str(SIMBRIDGE_DIR / "scripts" / "cache_sync.py"),
                "--mode",
                "sim_record",
                "--work-dir",
                str(tmp_path),
                "--project-dir",
                str(tmp_path),
                "--out",
                str(tmp_path / f"{i}.json"),
            ],
            env={**os.environ, "SIMBRIDGE_SYNC_JSON": json.dumps(payload)},
            check=True,
        )

    with ThreadPoolExecutor(max_workers=4) as pool:
        list(pool.map(store, range(1, 5)))
    board = tmp_path / "benchmark"
    rows = json.loads((board / "public_ledger.json").read_text(encoding="utf-8"))["models"]
    assert {item["id"] for item in rows} == {f"M00{i}" for i in range(1, 5)}
    for item in rows:
        assert json.loads((board / "sim_archive" / item["id"] / "sim_record.json").read_text()) == item


def test_claude_tools_inherited_only_when_requested() -> None:
    adapter = get_host_adapter(HostName.CLAUDE)
    for src in load_method(REPO_ROOT, "simbridge").agent_files:
        parsed = split_agent_frontmatter(src.read_text(encoding="utf-8"), fallback_name=src.stem)
        compiled = adapter.compile_agent_markdown("simbridge", parsed)
        assert "tools" not in yaml.safe_load(compiled.split("---")[1])
    legacy = split_agent_frontmatter("# Example", fallback_name="x")
    assert "mcp__grove__grove_watch" in adapter.compile_agent_markdown("other", legacy)


def test_runtime_one_agent_can_design_while_training_is_remote(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("GROVE_HOME", str(tmp_path / "grove_home"))
    proj = tmp_path / "single"
    shutil.copytree(EXAMPLE_DIR, proj)
    config = yaml.safe_load((proj / "grove.yml").read_text(encoding="utf-8"))
    config["run"] = {"max_parallel": 1}
    config["inputs"].update(
        agentic_train=True,
        parallel_scientists=1,
        poll_seconds=20,
        sim_wb_baseline={"sim_gain": 1.0, "cases": {"A": 1.0}},
    )
    (proj / "grove.yml").write_text(yaml.safe_dump(config), encoding="utf-8")
    for args in (["init"], ["config", "user.email", "sb@grove.local"], ["config", "user.name", "Grove"]):
        subprocess.run(["git", *args], cwd=proj, capture_output=True, check=True)
    _git_commit_all(proj, "simbridge single slot")
    engine = RuntimeEngine(proj)
    run = engine.start_or_resume()["run_id"]
    try:
        cfg = json.loads((proj / ".grove" / "runs" / run / "config.json").read_text(encoding="utf-8"))
        assert "wireless_sim_repo" in cfg["run"]["workspace"]["protected_paths"]
        limit = time.monotonic() + 55
        submitted = False
        while time.monotonic() < limit:
            step = engine.next_step(run)
            if not step.get("dispatch"):
                engine.wait_for_change(run, seconds=0.2)
                continue
            (disp,) = step["dispatch"]
            order = proj / disp["order_path"]
            text = order.read_text(encoding="utf-8")
            header = parse_order_header(text)
            assert header
            role = header["role"]
            if role == "architect":
                state = engine.get_status(run)["state"]
                assert state["jobs"]["M000"]["job_id"] == "pending-42"
                assert state["models"]["M000"]["stage"] == "training"
                assert state["models"]["M001"]["island"] == "arch_nas"
                return
            if role == "train_runner":
                assert not submitted and "submission" in text.lower()
                submitted = True
                files = {"train_result.json": {"status": "running", "backend": "test", "job_id": "pending-42"}}
            elif role == "domain_analyst":
                files = {"domain_background.md": "# Channel", "domain_map.json": {"summary": "Channel"}}
            elif role == "scientist":
                files = {"lab_note.md": "# Test", "outcome.json": {"summary": "Explore"}}
            elif role == "director":
                files = {"decision.json": {"actions": [{"type": "propose_model", "island": "arch_nas"}]}}
            else:
                pytest.fail(f"Unexpected agent {role}")
            for name, data in files.items():
                (order.parent / name).write_text(json.dumps(data), encoding="utf-8")
            assert engine.complete_task(run, disp["task_id"], int(header["dispatch"]), status="ok", summary=role)["ok"]
        pytest.fail("No design work dispatched while training")
    finally:
        engine.control_run(run, action="stop")


def test_local_early_stop_targets_only_this_training_attempt(tmp_path: Path) -> None:
    import os

    live = tmp_path / "models/M007/train-2"
    out = tmp_path / "out.json"
    cmd = [sys.executable, "-u", "-c", "import time;print('epoch=9');time.sleep(40)"]
    env = {**os.environ, "SIMBRIDGE_TRAIN_CMD": json.dumps(cmd), "SIMBRIDGE_ATTEMPT": "train-2"}
    args = [
        sys.executable,
        str(SIMBRIDGE_DIR / "scripts/run_train.py"),
        "--vault-dir",
        str(tmp_path),
        "--model-id",
        "M007",
        "--out",
        str(out),
    ]
    with subprocess.Popen(args, env=env, stdout=subprocess.PIPE, text=True) as proc:
        assert proc.stdout.readline().strip() == "epoch=9"
        (live / "stop.request").write_text("diverged", encoding="utf-8")
        assert proc.wait(timeout=12) == 0
    assert json.loads(out.read_text()) == {"status": "early_stopped", "reason": "diverged"}
    assert (live / "done").exists()


def test_mixed_placement_uses_only_chosen_device(tmp_path: Path) -> None:
    d = _Driver(tmp_path, {"train_cmd": [], "sim_cmd": [], "agentic_train": True})
    _remote(d)
    d.state["plumb"]["train_cmd"] = ["python", "train.py"]
    pick = {"status": "local", "backend": "local-npu", "accelerator": "npu", "device": "4"}
    actions = d.done(_tid(d, "train_runner"), files={"train_result.json": pick})
    script = next(a for a in actions if isinstance(a, Task) and a.name == "model_train")
    assert script.kind == "script" and script.env["ASCEND_RT_VISIBLE_DEVICES"] == "4"
    assert script.env["SIMBRIDGE_LOCAL_CLAIM"] == "local-npu" and "CUDA_VISIBLE_DEVICES" not in script.env
    job = d.state["jobs"]["M000"]
    assert job["backend"] == "local-npu" and job["device"] == "4"
    d.done(_tid(d, "watch_tick"), output_json={"live": [job["local"]]})
    obs = {"M000": {"status": "completed", "backend": "local-npu", "job_id": job["job_id"], "progress": "epoch 3"}}
    d.done(_tid(d, "inspect_jobs"), files={"observations.json": {"jobs": obs}})
    assert d.state["jobs"]["M000"]["progress"] == "epoch 3"
    assert not d.state["models"]["M000"]["full_trained"]


def test_lost_receipt_must_match_original_key_and_backend(tmp_path: Path) -> None:
    d = _Driver(tmp_path, {"train_cmd": [], "sim_cmd": []})
    _remote(d)
    d.done(_tid(d, "train_runner"), files={"train_result.json": {"status": "unknown", "backend": "gpu-a"}})
    key = d.state["jobs"]["M000"]["submission_key"]
    for backend in ("gpu-b", "gpu-a"):
        d.done(_tid(d, "watch_tick"))
        obs = {"M000": {"status": "running", "backend": backend, "job_id": "recovered", "submission_key": key}}
        d.done(_tid(d, "inspect_jobs"), files={"observations.json": {"jobs": obs}})
        assert d.state["jobs"]["M000"]["job_id"] == ("" if backend == "gpu-b" else "recovered")
        assert not list(d.tasks.list(name="train_runner", status="running"))


def test_capacity_cache_scoped_to_simulation_version(tmp_path: Path) -> None:
    import os

    script_dir = SIMBRIDGE_DIR / "scripts"

    def plumb(version: str) -> dict:
        target = tmp_path / "plumb.json"
        cmd = [
            sys.executable,
            str(script_dir / "plumb_check.py"),
            "--project-dir",
            str(tmp_path),
            "--work-dir",
            str(tmp_path / "work"),
            "--vault-dir",
            str(tmp_path / "vault"),
            "--out",
            str(target),
        ]
        cfg = {"execution_notes": "training and simulation mcp", "simulation_version": version, "case_ids": ["a/1"]}
        subprocess.run(cmd, env={**os.environ, "SIMBRIDGE_CFG_JSON": json.dumps(cfg)}, check=True)
        return json.loads(target.read_text(encoding="utf-8"))

    first = plumb("v1")
    assert first["stable_sim_slots"] == 1
    payload = {"stable": 3, "seq": 1, "signature": first["signature"]}
    cmd = [
        sys.executable,
        str(script_dir / "cache_sync.py"),
        "--mode",
        "capacity",
        "--project-dir",
        str(tmp_path),
        "--work-dir",
        str(tmp_path / "work"),
        "--out",
        str(tmp_path / "capacity-out.json"),
    ]
    subprocess.run(cmd, env={**os.environ, "SIMBRIDGE_SYNC_JSON": json.dumps(payload)}, check=True)
    assert plumb("v1")["stable_sim_slots"] == 3
    assert plumb("v2")["stable_sim_slots"] == 1
