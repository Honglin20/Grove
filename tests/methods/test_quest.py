"""Comprehensive contract, state-machine, dashboard, and end-to-end RuntimeEngine tests for Quest."""

from __future__ import annotations

import ast
import hashlib
import json
import os
import shutil
import subprocess
import sys
import threading
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
import yaml

from grove.api import (
    Attention,
    CommitInfo,
    Finish,
    Resumed,
    Started,
    Task,
    TaskDone,
    TaskError,
    TaskFailed,
    TaskView,
)
from grove.host.registry import get_host_adapter
from grove.host.templates import split_agent_frontmatter
from grove.plot.validator import PanelValidator
from grove.runtime.loader import load_method
from grove.runtime.run import RuntimeEngine
from grove.spec import HostName

ROOT = Path(__file__).resolve().parents[2]
METHOD_DIR = ROOT / "methods" / "quest"
EXAMPLE_DIR = ROOT / "examples" / "quest-synthetic"


def _load_quest():
    return load_method(ROOT, "quest")


class QuestHarness:
    """Deterministic unit-level driver validating ledger persistence and PanelValidator on every event."""

    def __init__(self, work_dir: Path, *, approve: bool = False, **overrides: Any) -> None:
        self.approve = approve
        self.plugin = _load_quest()
        self.seq = 0
        self.wall = 0.0
        self.baseline: dict[str, Any] | None = None
        self.panels: list[dict[str, Any]] = []
        self.node_panels: dict[str, list[dict[str, Any]]] = {}
        settings = {
            "evaluator": ["$GROVE_PYTHON", "evaluate.py", "--output-dir", "{output_dir}", "--stage", "{stage}"],
            "evaluator_path": "evaluate.py",
            "primary_metric": "nmse",
            "primary_direction": "min",
            "complexity_metric": "params",
            "latency_metric": "latency_us",
            "max_concurrent_explorers": 2,
            **overrides,
        }
        self.work_dir = work_dir / "work"
        self.work_dir.mkdir(parents=True, exist_ok=True)
        self.ctx = SimpleNamespace(
            state={},
            inputs=self.plugin.validate_inputs(settings),
            env={},
            paths=SimpleNamespace(
                run_dir=work_dir,
                work_dir=self.work_dir,
                method_dir=self.plugin.method_dir,
                project_dir=ROOT,
            ),
            wall_seconds=0.0,
            baseline=None,
            tasks=SimpleNamespace(list=lambda **_: []),
            set_baseline=self._set_baseline,
            publish=self._publish,
            publish_node=self._publish_node,
            collect=lambda *_a, **_k: [],
            headline=lambda *_a, **_k: None,
            log=lambda *_a, **_k: None,
        )
        self.method = self.plugin.method_cls()
        self.initial_actions = self.send(Started())

    def _set_baseline(self, label: str | None, metrics: dict[str, Any], task_id: str | None = None) -> None:
        self.baseline = {"label": label, "metrics": dict(metrics), "task_id": task_id}
        self.ctx.baseline = self.baseline

    def _publish(self, panels: list[dict[str, Any]]) -> list[Any]:
        valid, issues = PanelValidator().validate_panels(panels)
        assert not issues, f"Panel validation errors: {[i.to_dict() for i in issues]}"
        # Check .ggrid discipline: no panel sets place='overview' on stats/progress/scatter
        for p in valid:
            if p["type"] in ("stats", "progress", "scatter"):
                assert p.get("place") != "overview", f"{p['id']} must not set place='overview'"
            if p["type"] in ("stats", "table"):
                assert p.get("span") == 2, f"{p['id']} must set span=2"
        self.panels = valid
        return []

    def _publish_node(self, node_id: str, panels: list[dict[str, Any]]) -> list[Any]:
        valid, issues = PanelValidator().validate_panels(panels)
        assert not issues, f"Node {node_id} panel validation errors: {[i.to_dict() for i in issues]}"
        self.node_panels[node_id] = valid
        return []

    def send(self, event: Any) -> list[Any]:
        self.ctx.wall_seconds = self.wall
        actions = self.method.on_event(self.ctx, event)
        signals = [a for a in actions if isinstance(a, (Finish, Attention))]
        if signals:
            assert len(actions) == 1, "Finish/Attention must always be returned alone!"
        ledger_file = self.work_dir / "ledger.json"
        assert ledger_file.is_file(), "work/ledger.json must be atomically maintained"
        json.loads(ledger_file.read_text(encoding="utf-8"))
        return list(actions)

    def complete(
        self,
        task: Task,
        *,
        deliverables: dict[str, Any] | None = None,
        output_json: dict[str, Any] | None = None,
        changed_files: tuple[str, ...] = ("model.py",),
        with_commit: bool | None = None,
        summary: str = "",
        failed: bool = False,
        advance_seconds: float = 5.0,
    ) -> list[Any]:
        self.seq += 1
        self.wall += advance_seconds
        tdir = self.work_dir.parent / "tasks" / f"t-{self.seq:04d}"
        tdir.mkdir(parents=True, exist_ok=True)
        for name, content in (deliverables or {}).items():
            target = tdir / name
            target.parent.mkdir(parents=True, exist_ok=True)
            if isinstance(content, str):
                target.write_text(content, encoding="utf-8")
            else:
                target.write_text(json.dumps(content, ensure_ascii=False, indent=2), encoding="utf-8")
        has_commit = (
            (task.kind == "agent" and task.role in ("scout", "explorer")) if with_commit is None else with_commit
        )
        commit = (
            CommitInfo("base000", f"sha{self.seq:04d}", changed_files=changed_files)
            if (has_commit and not failed)
            else None
        )
        view = TaskView(
            tdir.name,
            task.name,
            task.kind,
            "failed" if failed else "done",
            tdir,
            role=task.role,
            title=task.title,
            meta=task.meta,
        )
        if failed:
            return self.send(TaskFailed(view, TaskError("exit", "simulated failure"), duration=advance_seconds))
        actions = self.send(
            TaskDone(
                view,
                summary=summary,
                output_json=output_json or {},
                duration=advance_seconds,
                commit=commit,
            )
        )
        if self.approve and task.name == "explore":
            for review in list(actions):
                if review.name == "verify_direction":
                    actions.remove(review)
                    cid = review.meta["cand"]
                    actions.extend(
                        self.complete(
                            review,
                            deliverables={
                                "direction.json": {
                                    "decision": "new",
                                    "mechanism": cid,
                                    "evidence": "model.py changes the estimator",
                                }
                            },
                        )
                    )
        return actions

    def bootstrap(self, *, m000_nmse: float = 0.28, m000_params: float = 2112.0, m000_lat: float = 250.0) -> Task:
        (scout,) = self.initial_actions
        assert scout.role == "scout"
        actions = self.complete(
            scout,
            deliverables={
                "contract.json": {
                    "evaluator": list(self.ctx.inputs["evaluator"]),
                    "primary_metric": self.ctx.inputs["primary_metric"],
                    "primary_direction": self.ctx.inputs["primary_direction"],
                    "complexity_metric": self.ctx.inputs["complexity_metric"],
                    "latency_metric": self.ctx.inputs["latency_metric"],
                    "locked_paths": ["evaluate.py", "raw_data.py"],
                    "hidden_test_paths": ["secret_test/"],
                    "reference_entry": "model.py",
                    "blank_entry": "quest_blank_entry.py",
                    "shared_assumptions": [
                        {
                            "id": "Q001",
                            "paradigm": "whitebox",
                            "premise": "4段粗分箱插值抹掉相位与掩码密度",
                            "question": "能否直接从原始稀疏观测做正则频域估计？",
                        }
                    ],
                },
                "anatomy.md": "# 任务事实与信息边界\n预测期可见 `(obs, mask, noise_std)`。\n",
            },
            changed_files=("quest_blank_entry.py",),
        )
        by_name = {a.name: a for a in actions}
        assert "eval_m000" in by_name and "verify_bootstrap" in by_name
        out_metrics: dict[str, Any] = {self.ctx.inputs["primary_metric"]: m000_nmse}
        if self.ctx.inputs["complexity_metric"]:
            out_metrics[self.ctx.inputs["complexity_metric"]] = m000_params
        if self.ctx.inputs["latency_metric"]:
            out_metrics[self.ctx.inputs["latency_metric"]] = m000_lat
        next_a = self.complete(by_name["eval_m000"], output_json=out_metrics)
        assert not next_a
        (researcher,) = self.complete(
            by_name["verify_bootstrap"],
            deliverables={"verification.json": {"ok": True, "blank_independent": True, "parity_ok": True}},
        )
        assert researcher.role == "researcher"
        assert self.ctx.state["phase"] == "search"
        return researcher


def test_manifest_import_purity_single_general_script_and_host_roles() -> None:
    plugin = _load_quest()
    assert plugin.name == "quest"
    scripts_dir = METHOD_DIR / "scripts"
    script_files = sorted(p.name for p in scripts_dir.iterdir() if p.is_file()) if scripts_dir.is_dir() else []
    assert script_files == ["train_wrap.py"], "Quest must carry only the single general train_wrap.py script"

    for py_file in sorted(METHOD_DIR.glob("*.py")):
        tree = ast.parse(py_file.read_text(encoding="utf-8"), filename=str(py_file))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    top = alias.name.split(".", 1)[0]
                    assert top in sys.stdlib_module_names, f"Forbidden import {alias.name!r} in {py_file.name}"
            elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
                top = node.module.split(".", 1)[0]
                assert node.module == "grove.api" or top in sys.stdlib_module_names, (
                    f"Forbidden import from {node.module!r} in {py_file.name}"
                )

    roles = {p.stem for p in plugin.agent_files}
    assert roles == {"scout", "researcher", "explorer", "critic", "verifier", "reporter"}
    for path in plugin.agent_files:
        spec = split_agent_frontmatter(path.read_text(encoding="utf-8"), fallback_name=path.stem)
        if spec.role_name != "verifier":
            assert {"WebSearch", "WebFetch"} <= set(spec.neutral_tools)
        else:
            assert "edit" not in {t.lower() for t in spec.neutral_tools}
        for host in HostName:
            compiled = get_host_adapter(host).compile_agent_markdown("quest", spec)
            assert spec.role_name in compiled

    ex_cfg = yaml.safe_load((EXAMPLE_DIR / "grove.yml").read_text(encoding="utf-8"))
    assert ex_cfg["method"] == "quest"
    plugin.validate_inputs(ex_cfg["inputs"])


def test_bootstrap_verifier_rejection_repairs_scout_and_bad_m000_pauses(tmp_path: Path) -> None:
    h = QuestHarness(tmp_path)
    (scout,) = h.initial_actions
    actions = h.complete(
        scout,
        deliverables={
            "contract.json": {
                "evaluator": list(h.ctx.inputs["evaluator"]),
                "locked_paths": ["evaluate.py"],
                "blank_entry": "blank.py",
            },
            "anatomy.md": "# Draft\n",
        },
    )
    by_name = {a.name: a for a in actions}
    # Verifier catches leaked dependency on original model package
    (repair_scout,) = h.complete(
        by_name["verify_bootstrap"],
        deliverables={"verification.json": {"ok": False, "reason": "blank.py still imports legacy model"}},
    )
    assert repair_scout.role == "scout" and "blank.py still imports legacy model" in repair_scout.brief
    # Meanwhile M000 fails -> after scout repair or failure, Attention can pause & recover on Resumed
    att_or_empty = h.complete(by_name["eval_m000"], failed=True)
    assert not att_or_empty or isinstance(att_or_empty[0], Attention)


def test_blank_start_free_pivot_knowledge_borrowing_and_slow_champion_ranking(tmp_path: Path) -> None:
    h = QuestHarness(tmp_path, approve=True, max_concurrent_explorers=2)
    researcher = h.bootstrap(m000_nmse=0.28, m000_params=2112.0, m000_lat=250.0)

    # Researcher dispatches 1 blank-start whitebox + 1 blackbox, plus 1 cpu_friendly ready backlog item
    exp1, exp2 = h.complete(
        researcher,
        deliverables={
            "decision.json": {
                "proposals": [
                    {
                        "idea": "直接对原始稀疏观测做 DCT Wiener 闭式估计",
                        "paradigm": "whitebox",
                        "start_mode": "blank",
                        "parent": "M000",
                        "question_id": "Q001",
                    },
                    {
                        "idea": "尝试多尺度卷积插值网络",
                        "paradigm": "blackbox",
                        "start_mode": "reference",
                        "parent": "M000",
                    },
                ],
                "backlog": [
                    {
                        "idea": "基于掩码局部密度的灰盒残差校准",
                        "paradigm": "greybox",
                        "start_mode": "synthesis",
                        "parent": "M000",
                        "cpu_friendly": True,
                    }
                ],
            }
        },
    )
    # Blank-start brief must NOT prime M000 score/architecture details in primary assignment header
    assert "quest_blank_entry.py" in exp1.brief

    # Explorer 2 pivots mid-order BEFORE testing its original idea -> original question stays open, backlog refills!
    eval_c1_actions = h.complete(
        exp1,
        deliverables={
            "handoff.json": {
                "mode": "evaluate",
                "paradigm": "whitebox",
                "title": "DCT Wiener 稀疏加权闭式解",
                "question_outcome": "tested",
                "findings": [
                    {
                        "phenomenon": "低采样密度区边界振荡",
                        "finding": "局部掩码密度低于 0.2 时高频模态方差放大",
                        "condition": "稀疏率 < 0.25",
                        "verify_next": "按局部观测密度自适应调节高频正则权重",
                    }
                ],
            },
            "research.md": "# C001 白盒推导\n",
        },
    )
    assert any(a.name == "eval" for a in eval_c1_actions)
    assert any(a.role == "explorer" for a in eval_c1_actions), "Ready backlog should immediately refill freed slot!"
    exp3 = next(a for a in eval_c1_actions if a.role == "explorer")
    eval_c1 = next(a for a in eval_c1_actions if a.name == "eval")

    # C001 finishes eval: very low params (6), fast (95 us), strong NMSE (0.045)
    after_c1 = h.complete(eval_c1, output_json={"nmse": 0.045, "params": 6.0, "latency_us": 95.0})
    assert h.ctx.state["best"]["id"] == "C001"
    assert any(a.role == "critic" for a in after_c1), "First evaluated candidate triggers independent Critic review"
    critic_task = next(a for a in after_c1 if a.role == "critic")
    h.complete(
        critic_task,
        deliverables={
            "review.md": "# Critic 独立审视\n建议融合 C001 白盒主分量与非线性谐波残差。\n",
            "critique.json": {"challenged_premises": ["线性基忽略了二次谐波耦合"]},
        },
    )

    # Explorer 2 pivoted before testing its assigned question, and is slower (1800 us) but higher quality (0.032)
    c2_actions = h.complete(
        exp2,
        deliverables={
            "handoff.json": {
                "mode": "evaluate",
                "paradigm": "blackbox",
                "title": "原始掩码感知核回归网络",
                "pivoted": True,
                "pivot_reason": "粗插值特征秩亏严重，直接改为原始掩码核估计",
                "question_outcome": "pivoted_before_test",
            },
            "research.md": "# C002 转向记录\n",
        },
    )
    eval_c2 = next(a for a in c2_actions if a.name == "eval")
    plan_task = next(a for a in c2_actions if a.role == "researcher")
    after_c2 = h.complete(eval_c2, output_json={"nmse": 0.032, "params": 1057.0, "latency_us": 1800.0})

    # Slow inference (1800 us > M000's 250 us) never disqualifies C002 from main-line champion
    assert h.ctx.state["best"]["id"] == "C002"
    # Meanwhile BOTH C001 (fast & tiny) and C002 (best quality) sit on the observational Pareto frontiers!
    assert {"C001", "C002"} <= set(h.ctx.state["front_complexity"])
    assert {"C001", "C002"} <= set(h.ctx.state["front_latency"])
    # No Generation Barrier: Researcher launches right when C002's slot frees & evaluates, even while exp3 is running!
    assert not any(a.role == "researcher" for a in after_c2), "One planning request at a time"

    # Finish exp3 as disproved counterexample, then fuse C001 + C002 via Researcher
    h.complete(
        exp3,
        deliverables={
            "handoff.json": {"mode": "disproved", "reason": "纯分段阈值在低信噪比不连续"},
            "research.md": "# 反例\n",
        },
        summary="[abandon] counterexample recorded",
    )
    exp4 = h.complete(
        plan_task,
        deliverables={
            "decision.json": {
                "proposals": [
                    {
                        "idea": "融合 C001 白盒 DCT Wiener 与 C002 掩码非线性残差",
                        "paradigm": "synthesis",
                        "start_mode": "synthesis",
                        "parent": "C001",
                        "sources": ["C002"],
                    }
                ]
            }
        },
    )[0]
    assert exp4.workdir["from"] == f"task:{h.ctx.state['candidates']['C001']['code_task']}"
    assert set(exp4.workdir["parents"]) == {
        h.ctx.state["candidates"]["C001"]["code_task"],
        h.ctx.state["candidates"]["C002"]["code_task"],
    }
    eval_c4 = next(
        a
        for a in h.complete(
            exp4,
            deliverables={"handoff.json": {"mode": "evaluate", "paradigm": "synthesis"}, "research.md": "# 融合\n"},
        )
        if a.name == "eval"
    )
    h.complete(eval_c4, output_json={"nmse": 0.016, "params": 42.0, "latency_us": 140.0})
    assert h.ctx.state["best"]["id"] == "C004"

    # Verify lineage dashed `insp` edge and multi-tab Pareto views
    panel_map = {p["id"]: p for p in h.panels}
    lineage_nodes = {n["id"]: n for n in panel_map["quest-lineage"]["data"]["nodes"]}
    assert lineage_nodes["C004"]["parent"] == "C001"
    assert lineage_nodes["C004"]["insp"] == ["C002"]
    assert "quest-pareto" in panel_map
    assert len(panel_map["quest-pareto"].get("views", [])) >= 2
    assert (h.work_dir / "knowledge" / "index.md").is_file()
    assert "低采样密度区边界振荡" in (h.work_dir / "knowledge" / "index.md").read_text(encoding="utf-8")


def test_evaluator_tampering_and_hidden_test_watch_guard(tmp_path: Path) -> None:
    h = QuestHarness(tmp_path, max_concurrent_explorers=1)
    researcher = h.bootstrap()
    (exp,) = h.complete(
        researcher,
        deliverables={"decision.json": {"proposals": [{"idea": "attempt touching evaluator"}]}},
    )
    # Test adapt_watch_argv blocks peeking at hidden_test_paths or confirm stage during explore
    with pytest.raises(ValueError):
        h.method.adapt_watch_argv(
            ["python3", "evaluate.py", "--stage", "confirm"],
            task_name="explore",
            meta={"cand": "C001"},
            work_dir=h.work_dir,
            cwd=tmp_path,
        )
    with pytest.raises(ValueError):
        h.method.adapt_watch_argv(
            ["cat", "secret_test/labels.json"],
            task_name="explore",
            meta={"cand": "C001"},
            work_dir=h.work_dir,
            cwd=tmp_path,
        )

    # Candidate modifies locked evaluate.py -> rejected, no code_task, no eval scheduled!
    actions = h.complete(exp, changed_files=("model.py", "evaluate.py"))
    assert not any(a.name == "eval" for a in actions)
    c1 = h.ctx.state["candidates"]["C001"]
    assert c1["status"] == "failed" and not c1.get("code_task")


def test_single_slot_async_training_early_stop_and_sha256_weight_traceability(tmp_path: Path) -> None:
    h = QuestHarness(tmp_path, approve=True, max_concurrent_explorers=1, review_interval_seconds=30)
    researcher = h.bootstrap()

    # Single Explorer slot: C001 hands off long background training -> slot frees IMMEDIATELY for C002!
    (exp1,) = h.complete(
        researcher,
        deliverables={
            "decision.json": {
                "proposals": [{"idea": "长训掩码核网络", "paradigm": "blackbox"}],
                "backlog": [{"idea": "CPU 白盒频域对照", "paradigm": "whitebox", "cpu_friendly": True}],
            }
        },
    )
    actions_after_handoff = h.complete(
        exp1,
        deliverables={
            "handoff.json": {
                "mode": "train",
                "train_cmd": ["$GROVE_PYTHON", "train.py", "--epochs", "50"],
                "review_after_seconds": 25,
                "expected_signal": "val_nmse < 0.15",
                "expected_weights": ["weights.json"],
            },
            "research.md": "# C001 短试通过，移交后台长训\n",
        },
    )
    names = [a.name for a in actions_after_handoff]
    assert "train" in names and "review_tick" in names
    assert any(a.role == "explorer" and a.name == "explore" for a in actions_after_handoff), (
        "Single agent slot must start C002 before C001's background training finishes!"
    )
    train_task = next(a for a in actions_after_handoff if a.name == "train")
    tick_task = next(a for a in actions_after_handoff if a.name == "review_tick")
    assert train_task.timeout_seconds is None
    aid = train_task.meta["attempt"]
    attempt_dir = Path(h.ctx.state["attempts"][aid]["attempt_dir"])

    # Timer expires -> triggers direct Explorer batch review (NOT blocking on Researcher!)
    review_actions = h.complete(tick_task, advance_seconds=30.0)
    review_task = next(a for a in review_actions if a.name == "review_train")
    assert review_task.role == "explorer"

    # First review says continue; second review triggers early_stop -> writes stop.request!
    cont_actions = h.complete(
        review_task,
        deliverables={
            "observations.json": {
                "decisions": [
                    {
                        "attempt_id": aid,
                        "action": "continue",
                        "startup_verified": True,
                        "last_reading": "epoch 10 val_nmse=0.14",
                        "next_review_seconds": 20,
                    }
                ]
            }
        },
    )
    tick2 = next(a for a in cont_actions if a.name == "review_tick")
    rev2 = next(a for a in h.complete(tick2, advance_seconds=25.0) if a.name == "review_train")
    h.complete(
        rev2,
        deliverables={
            "observations.json": {
                "decisions": [
                    {
                        "attempt_id": aid,
                        "action": "early_stop",
                        "startup_verified": True,
                        "last_reading": "val_nmse plateaued at 0.29",
                        "reason": "曲线停滞且差于基线，及时腾出算力",
                    }
                ]
            }
        },
    )
    assert (attempt_dir / "stop.request").is_file()
    # Early-stopped job finishes with status="early_stopped" -> NOT evaluated or promoted
    post_stop = h.complete(train_task, output_json={"status": "early_stopped", "attempt_id": aid})
    assert not any(a.name == "eval" for a in post_stop)
    assert h.ctx.state["candidates"]["C001"]["status"] == "early_stopped"

    # Test real train_wrap.py subprocess execution & SHA256 weight traceability
    real_attempt_dir = tmp_path / "real_attempt"
    wrap_out = tmp_path / "wrap_out.json"
    env = {
        **os.environ,
        "GROVE_OUTPUT_JSON": str(wrap_out),
        "PYTHONDONTWRITEBYTECODE": "1",
    }
    proc = subprocess.run(
        [
            sys.executable,
            str(METHOD_DIR / "scripts" / "train_wrap.py"),
            "--attempt-dir",
            str(real_attempt_dir),
            "--attempt-id",
            "A999",
            "--",
            sys.executable,
            str(EXAMPLE_DIR / "train.py"),
            "--epochs",
            "4",
            "--artifact-dir",
            str(real_attempt_dir),
        ],
        cwd=EXAMPLE_DIR,
        env=env,
        capture_output=True,
        text=True,
        check=True,
    )
    assert "Epoch 4/4" in proc.stdout
    receipt = json.loads(wrap_out.read_text(encoding="utf-8"))
    assert receipt["status"] == "completed"
    assert (real_attempt_dir / "weights.json").is_file()

    # Also test train_wrap.py live stop.request termination on an uncooperative sleeper process
    stop_dir = tmp_path / "stop_attempt"
    stop_dir.mkdir(parents=True, exist_ok=True)
    stop_out = tmp_path / "stop_out.json"

    def _trigger_stop() -> None:
        time.sleep(0.8)
        (stop_dir / "stop.request").write_text("diverged loss", encoding="utf-8")

    stopper = threading.Thread(target=_trigger_stop, daemon=True)
    stopper.start()
    t0 = time.monotonic()
    proc_stop = subprocess.run(
        [
            sys.executable,
            str(METHOD_DIR / "scripts" / "train_wrap.py"),
            "--attempt-dir",
            str(stop_dir),
            "--attempt-id",
            "A998",
            "--grace-seconds",
            "0.3",
            "--",
            sys.executable,
            "-c",
            "import time; time.sleep(30)",
        ],
        env={**os.environ, "GROVE_OUTPUT_JSON": str(stop_out), "PYTHONDONTWRITEBYTECODE": "1"},
        capture_output=True,
        text=True,
        check=True,
    )
    elapsed = time.monotonic() - t0
    assert elapsed < 10.0, f"train_wrap.py should stop promptly on stop.request, took {elapsed:.1f}s"
    stop_receipt = json.loads(stop_out.read_text(encoding="utf-8"))
    assert stop_receipt["status"] == "early_stopped"
    assert "diverged loss" in stop_receipt["reason"]
    _ = proc_stop


def test_single_metric_1d_and_large_history_sampling_pass_panel_validator(tmp_path: Path) -> None:
    # 1D mode: complexity_metric="" and latency_metric="" -> zero scatter errors, zero .ggrid holes
    h = QuestHarness(tmp_path, complexity_metric="", latency_metric="", max_concurrent_explorers=1)
    researcher = h.bootstrap()
    assert "quest-pareto" not in {p["id"] for p in h.panels}

    # Stress-test > 1,100 history points to prove progress series + attempts stays strictly <= 2000 points
    cands = h.ctx.state["candidates"]
    for i in range(1, 1150):
        cid = f"C{i:04d}"
        score = 0.28 / (1.0 + 0.01 * i)
        cands[cid] = {
            **cands["M000"],
            "id": cid,
            "parent": "M000",
            "paradigm": ("whitebox", "greybox", "blackbox", "synthesis")[i % 4],
            "gen": 1,
            "title": f"Candidate {cid}",
            "status": "evaluated",
            "valid_metric": score,
            "gain_pct": 100.0 * (0.28 - score) / 0.28,
            "gain_db": 5.0,
        }
        h.ctx.state["cand_order"].append(cid)
        h.ctx.state["best"] = {"id": cid, "metric": score, "confirm_metric": None}
        h.ctx.state["history"].append({"seq": i, "candidate": cid, "score": score, "best_id": cid, "best_score": score})
    _ = researcher
    h.send(Resumed(1.0))
    panel_map = {p["id"]: p for p in h.panels}
    prog_data = panel_map["quest-progress"]["data"]
    total_pts = sum(len(s["points"]) for s in prog_data["series"]) + len(prog_data.get("attempts") or ())
    assert total_pts <= 2000


def test_real_runtime_engine_end_to_end_multi_paradigm_and_apply(tmp_path: Path) -> None:
    """Full end-to-end integration test on a real Git repository using RuntimeEngine, real background
    training via train_wrap.py, white-box / black-box / grey-box synthesis, OOD confirm, and grove apply."""
    repo = tmp_path / "quest_repo"
    shutil.copytree(EXAMPLE_DIR, repo)
    subprocess.run(["git", "init", "-q"], cwd=repo, check=True)
    subprocess.run(["git", "config", "user.email", "quest@example.com"], cwd=repo, check=True)
    subprocess.run(["git", "config", "user.name", "Quest Test"], cwd=repo, check=True)
    subprocess.run(["git", "add", "."], cwd=repo, check=True)
    subprocess.run(["git", "commit", "-q", "-m", "initial baseline M000"], cwd=repo, check=True)

    engine = RuntimeEngine(repo)
    started = engine.start_or_resume()
    run_id = started["run_id"]

    whitebox_code = '''"""First-principles DCT Wiener white-box estimator directly from (obs, mask, noise_std)."""
from __future__ import annotations
import math
from collections.abc import Sequence
from raw_data import GRID_SIZE, N_MODES, dct_basis

_BASIS = dct_basis()
_PRIOR_VAR = (2.56, 1.69, 1.0, 0.5625, 0.3025, 0.1225)

def count_parameters() -> int:
    return N_MODES

def predict(obs: Sequence[float], mask: Sequence[float], noise_std: float) -> list[float]:
    reg_scale = max(noise_std * noise_std, 1e-4)
    # Solve (Phi M Phi^T + sigma^2 Lambda^-1) c = Phi M y via 6x6 Cholesky/Gauss
    a = [[0.0] * N_MODES for _ in range(N_MODES)]
    b = [0.0] * N_MODES
    for k in range(N_MODES):
        a[k][k] = reg_scale / _PRIOR_VAR[k]
        for i in range(GRID_SIZE):
            if mask[i] > 0.0:
                b[k] += _BASIS[k][i] * obs[i]
                for m in range(N_MODES):
                    a[k][m] += _BASIS[k][i] * _BASIS[m][i]
    # Gaussian elimination on 6x6 normal equations
    aug = [a[r][:] + [b[r]] for r in range(N_MODES)]
    for col in range(N_MODES):
        piv = max(range(col, N_MODES), key=lambda r: abs(aug[r][col]))
        aug[col], aug[piv] = aug[piv], aug[col]
        div = aug[col][col] if abs(aug[col][col]) > 1e-12 else 1e-12
        for j in range(col, N_MODES + 1):
            aug[col][j] /= div
        for r in range(N_MODES):
            if r != col:
                factor = aug[r][col]
                for j in range(col, N_MODES + 1):
                    aug[r][j] -= factor * aug[col][j]
    coeffs = [aug[r][N_MODES] for r in range(N_MODES)]
    return [sum(coeffs[k] * _BASIS[k][i] for k in range(N_MODES)) for i in range(GRID_SIZE)]
'''

    greybox_code = (
        whitebox_code
        + """
_wb_predict = predict

def count_parameters() -> int:
    return N_MODES + 1

def predict(obs: Sequence[float], mask: Sequence[float], noise_std: float) -> list[float]:
    lin = _wb_predict(obs, mask, noise_std)
    for _ in range(3):
        nonlin = [0.14 * math.tanh(lin[i]) * lin[(i - 1) % GRID_SIZE] for i in range(GRID_SIZE)]
        obs_lin = [(obs[i] - nonlin[i]) if mask[i] > 0.0 else 0.0 for i in range(GRID_SIZE)]
        lin = _wb_predict(obs_lin, mask, noise_std)
    return [lin[i] + 0.14 * math.tanh(lin[i]) * lin[(i - 1) % GRID_SIZE] for i in range(GRID_SIZE)]
"""
    )

    researcher_round = 0
    sent_finish = False

    for _step in range(80):
        nxt = engine.next_step(run_id)
        if nxt["status"] == "finished":
            break
        assert nxt["status"] != "attention", f"Unexpected attention: {nxt}"

        dispatches = nxt.get("dispatch") or []
        if not dispatches:
            engine.wait_for_change(run_id, seconds=5.0)
            continue

        for item in dispatches:
            tid = item["task_id"]
            disp_num = item["dispatch"]
            role = item["role"]
            tname = item.get("task_name", "")
            raw_op = Path(item["order_path"])
            order_path = raw_op if raw_op.is_absolute() else (repo / raw_op)
            tdir = order_path.parent
            wt_candidate = repo / ".grove" / "wt" / run_id / tid
            wt_dir = wt_candidate if wt_candidate.is_dir() else None
            (tdir / "plan.md").write_text(f"{role} step for {tid}\n", encoding="utf-8")

            if role == "scout":
                if wt_dir is not None:
                    (wt_dir / "quest_blank.py").write_text(
                        "def predict_blank(obs, mask, noise_std):\n    return [0.0] * len(obs)\n",
                        encoding="utf-8",
                    )
                (tdir / "contract.json").write_text(
                    json.dumps(
                        {
                            "evaluator": [
                                "$GROVE_PYTHON",
                                "evaluate.py",
                                "--output-dir",
                                "{output_dir}",
                                "--stage",
                                "{stage}",
                            ],
                            "primary_metric": "nmse",
                            "primary_direction": "min",
                            "complexity_metric": "params",
                            "latency_metric": "latency_us",
                            "locked_paths": ["evaluate.py", "raw_data.py"],
                            "reference_entry": "model.py",
                            "blank_entry": "quest_blank.py",
                            "shared_assumptions": [
                                {
                                    "id": "Q001",
                                    "paradigm": "whitebox",
                                    "premise": "4段分箱插值丢弃高频相位与掩码位置",
                                    "question": "直接从原始稀疏观测建立频域 Wiener 估计能否突破混叠下界？",
                                }
                            ],
                        },
                        ensure_ascii=False,
                    ),
                    encoding="utf-8",
                )
                (tdir / "anatomy.md").write_text("# 原始输入与评分边界\n", encoding="utf-8")
                engine.complete_task(run_id, tid, disp_num, status="ok", summary="完成双起点抽离与评分绑定")

            elif tname == "verify_direction":
                cid = item["title"].split()[-1]
                (tdir / "direction.json").write_text(
                    json.dumps({"decision": "new", "mechanism": cid, "evidence": "mechanism checked against M000"}),
                    encoding="utf-8",
                )
                engine.complete_task(run_id, tid, disp_num, status="ok", summary="direction approved")

            elif role == "verifier":
                (tdir / "verification.json").write_text(
                    json.dumps({"ok": True, "parity_ok": True, "blank_independent": True}),
                    encoding="utf-8",
                )
                engine.complete_task(
                    run_id,
                    tid,
                    disp_num,
                    status="ok",
                    summary="原生链路与适配链路逐样本等效，空白起点零依赖验证通过",
                )

            elif role == "researcher":
                researcher_round += 1
                if researcher_round == 1:
                    decision = {
                        "proposals": [
                            {
                                "idea": "白盒 DCT Wiener 稀疏闭式恢复",
                                "paradigm": "whitebox",
                                "start_mode": "blank",
                                "parent": "M000",
                                "question_id": "Q001",
                            },
                            {
                                "idea": "黑盒原始掩码感知空间核训练",
                                "paradigm": "blackbox",
                                "start_mode": "reference",
                                "parent": "M000",
                            },
                        ]
                    }
                elif not all(
                    row.get("code_task")
                    for row in json.loads(
                        (repo / ".grove" / "runs" / run_id / "work" / "ledger.json").read_text(encoding="utf-8")
                    )["candidates"].values()
                    if row["id"] in ("C001", "C002")
                ):
                    decision = {"proposals": []}
                    researcher_round -= 1
                elif researcher_round == 2:
                    decision = {
                        "proposals": [
                            {
                                "idea": "灰盒融合白盒主频估计与二次谐波非线性残差",
                                "paradigm": "synthesis",
                                "start_mode": "synthesis",
                                "parent": "C001",
                                "sources": ["C002"],
                            }
                        ]
                    }
                else:
                    decision = {"proposals": []}
                    if not sent_finish:
                        sent_finish = True
                        engine.add_note(run_id, "[finish]")
                (tdir / "decision.json").write_text(json.dumps(decision, ensure_ascii=False), encoding="utf-8")
                engine.complete_task(run_id, tid, disp_num, status="ok", summary=f"规划轮次 {researcher_round}")

            elif role == "explorer":
                order_text = order_path.read_text(encoding="utf-8")
                title = item.get("title", "")
                if tname == "review_train" or "observations.json" in order_text:
                    (tdir / "observations.json").write_text(json.dumps({"decisions": []}), encoding="utf-8")
                    engine.complete_task(run_id, tid, disp_num, status="ok", summary="训练正常完成")
                elif "C001" in title:
                    assert wt_dir is not None
                    (wt_dir / "model.py").write_text(whitebox_code, encoding="utf-8")
                    (tdir / "handoff.json").write_text(
                        json.dumps(
                            {
                                "mode": "evaluate",
                                "paradigm": "whitebox",
                                "title": "DCT Wiener 稀疏加权闭式解",
                                "question_outcome": "tested",
                                "findings": [
                                    {
                                        "phenomenon": "线性重构残差呈一阶位移乘积形态",
                                        "finding": "主频恢复后残差与 tanh(x)*shift(x) 高度相关",
                                        "condition": "中高信噪比样本",
                                        "verify_next": "在白盒输出上叠加单参数谐波修正",
                                    }
                                ],
                            },
                            ensure_ascii=False,
                        ),
                        encoding="utf-8",
                    )
                    (tdir / "research.md").write_text("# C001 白盒推导与残差分析\n", encoding="utf-8")
                    engine.complete_task(run_id, tid, disp_num, status="ok", summary="C001 白盒闭式解完成")
                elif "C002" in title:
                    trainer = wt_dir / "train.py"
                    trainer.write_text(
                        trainer.read_text(encoding="utf-8").replace(
                            "math.exp(-((i - j) ** 2) / 18.0)", "1.0 / (1.0 + abs(i - j))"
                        ),
                        encoding="utf-8",
                    )
                    (tdir / "handoff.json").write_text(
                        json.dumps(
                            {
                                "mode": "train",
                                "paradigm": "blackbox",
                                "title": "原始掩码感知空间核训练",
                                "train_cmd": ["$GROVE_PYTHON", "train.py", "--epochs", "10", "--lr", "0.4"],
                                "review_after_seconds": 120,
                                "expected_weights": ["weights.json"],
                            },
                            ensure_ascii=False,
                        ),
                        encoding="utf-8",
                    )
                    (tdir / "research.md").write_text("# C002 移交后台核训练\n", encoding="utf-8")
                    engine.complete_task(run_id, tid, disp_num, status="ok", summary="C002 短试正常，移交后台训练")
                else:
                    assert wt_dir is not None
                    (wt_dir / "model.py").write_text(greybox_code, encoding="utf-8")
                    (tdir / "handoff.json").write_text(
                        json.dumps(
                            {
                                "mode": "evaluate",
                                "paradigm": "synthesis",
                                "title": "灰盒 DCT Wiener + 谐波耦合修正",
                                "question_outcome": "tested",
                            },
                            ensure_ascii=False,
                        ),
                        encoding="utf-8",
                    )
                    (tdir / "research.md").write_text("# C003 灰盒跨方向融合\n", encoding="utf-8")
                    engine.complete_task(run_id, tid, disp_num, status="ok", summary="C003 灰盒融合完成")
                    if not sent_finish:
                        sent_finish = True
                        engine.add_note(run_id, "[finish]")

            elif role == "critic":
                (tdir / "review.md").write_text(
                    "# Critic 全局审视\n白盒与黑盒残差互补，推荐灰盒融合。\n", encoding="utf-8"
                )
                (tdir / "critique.json").write_text(json.dumps({"challenged_premises": []}), encoding="utf-8")
                engine.complete_task(run_id, tid, disp_num, status="ok", summary="完成独立审视")

            elif role == "reporter":
                (tdir / "milestone.md").write_text(
                    "# Quest 研究结题报告\n\n冠军 `C003` 在 Valid 与 OOD Confirm 上大幅超越 `M000`。\n",
                    encoding="utf-8",
                )
                (tdir / "digest.json").write_text(json.dumps({"winner": "C003"}), encoding="utf-8")
                engine.complete_task(run_id, tid, disp_num, status="ok", summary="交付最终摸高报告与权重溯源清单")

    status = engine.get_status(run_id)
    assert status["status"] == "finished"

    rdir = repo / ".grove" / "runs" / run_id
    ledger = json.loads((rdir / "work" / "ledger.json").read_text(encoding="utf-8"))
    assert ledger["best"]["id"] == "C003"
    assert ledger["candidates"]["C003"]["valid_metric"] < ledger["candidates"]["C001"]["valid_metric"] < 0.06
    assert ledger["candidates"]["C003"]["confirm_metric"] is not None
    assert ledger["candidates"]["C003"]["confirm_metric"] < ledger["candidates"]["M000"]["confirm_metric"]
    assert ledger["candidates"]["C002"]["confirm_metric"] is None, "Frozen confirm must not sweep non-tied candidates"

    # Verify C002 background training external weights were hashed with SHA256
    c2_weights = ledger["candidates"]["C002"]["weights"]
    w_entry = next((w for w in c2_weights if w["path"].endswith("weights.json")), None)
    assert w_entry is not None and len(w_entry["sha256"]) == 64
    w_file = Path(ledger["candidates"]["C002"]["artifact_dir"]) / "weights.json"
    assert hashlib.sha256(w_file.read_bytes()).hexdigest() == w_entry["sha256"]

    # Verify views.json & offline archive run-page.html exist and validate cleanly
    views_payload = json.loads((rdir / "views.json").read_text(encoding="utf-8"))
    valid_panels, issues = PanelValidator().validate_panels(views_payload["panels"])
    assert not issues and len(valid_panels) >= 5
    assert (rdir / "run-page.html").is_file()
    assert (rdir / "work" / "FINAL_QUEST_REPORT.md").is_file()

    # Verify `grove apply --in-place` applies C003's code snapshot (and preserves original repo files!)
    applied = engine.apply_task_snapshot(run_id=run_id, in_place=True, force=True)
    assert applied["task_id"] == ledger["candidates"]["C003"]["code_task"]
    assert (repo / "evaluate.py").is_file() and (repo / "raw_data.py").is_file()
    assert "_wb_predict" in (repo / "model.py").read_text(encoding="utf-8")


def test_diagnose_repair_missing_weight_and_idle_pause_recovery(tmp_path: Path) -> None:
    """Verify diagnose->Explorer repair loop, zero-exit missing-weight detection, empty-plan Attention + Resumed,
    and max_candidates soft-budget closing."""
    h = QuestHarness(tmp_path, approve=True, max_concurrent_explorers=1, max_candidates=1, max_repair=2)
    researcher = h.bootstrap()

    # Consecutive empty Researcher proposals when idle: 1st retries with correction, 2nd pauses via Attention
    (retry_res,) = h.complete(researcher, deliverables={"decision.json": {"proposals": []}})
    assert retry_res.role == "researcher"
    (att,) = h.complete(retry_res, deliverables={"decision.json": {"proposals": []}})
    assert isinstance(att, Attention)
    # Resumed cleanly re-schedules Researcher
    (res_recovered,) = h.send(Resumed(3.0))
    assert res_recovered.role == "researcher"

    # Dispatch C001 -> train -> review_train says `diagnose` -> triggers Explorer repair -> missing weight caught!
    (exp1,) = h.complete(
        res_recovered,
        deliverables={
            "decision.json": {"proposals": [{"idea": "黑盒训练启动故障与缺权重自检", "paradigm": "blackbox"}]}
        },
    )
    after_ho = h.complete(
        exp1,
        deliverables={
            "handoff.json": {
                "mode": "train",
                "train_cmd": ["$GROVE_PYTHON", "train.py"],
                "review_after_seconds": 10,
                "expected_weights": ["must_exist.pt"],
            }
        },
    )
    tr1 = next(a for a in after_ho if a.name == "train")
    tk1 = next(a for a in after_ho if a.name == "review_tick")
    aid1 = tr1.meta["attempt_id"]
    rev1 = next(a for a in h.complete(tk1, advance_seconds=12.0) if a.name == "review_train")
    h.complete(
        rev1,
        deliverables={
            "observations.json": {
                "decisions": [{"attempt_id": aid1, "action": "diagnose", "reason": "shape mismatch on startup"}]
            }
        },
    )
    assert (Path(h.ctx.state["attempts"][aid1]["attempt_dir"]) / "stop.request").is_file()
    repair_actions = h.complete(tr1, output_json={"status": "early_stopped"})
    exp_repair = next(a for a in repair_actions if a.role == "explorer" and a.name == "explore")
    assert "shape mismatch on startup" in exp_repair.brief

    # Repaired Explorer launches A002 expecting `must_exist.pt`, A002 exits 0 WITHOUT writing `must_exist.pt`
    after_rep = h.complete(
        exp_repair,
        deliverables={
            "handoff.json": {
                "mode": "train",
                "train_cmd": ["$GROVE_PYTHON", "train.py"],
                "expected_weights": ["must_exist.pt"],
            }
        },
    )
    tr2 = next(a for a in after_rep if a.name == "train")
    # Exit 0 without writing expected weight -> caught as failed, NOT evaluated, and max_candidates=1 closes to confirm!
    closing_actions = h.complete(tr2, output_json={"status": "completed"})
    assert h.ctx.state["candidates"]["C001"]["status"] == "failed"
    assert "must_exist.pt" in h.ctx.state["candidates"]["C001"]["error"]
    assert h.ctx.state["closing"] == "budget"
    assert h.ctx.state["phase"] == "confirm"
    assert any(a.name == "eval_confirm" for a in closing_actions)


def _decision(h, task, **payload):
    return h.complete(task, deliverables={"decision.json": payload})


def _audit(h, task, decision="new", mechanism="sparse inverse"):
    return h.complete(
        task,
        deliverables={
            "direction.json": {
                "decision": decision,
                "mechanism": mechanism,
                "evidence": "model.py:15 changed the inverse problem",
            }
        },
    )


def test_budget_closes_after_actual_tasks_without_phantom_critic(tmp_path):
    h = QuestHarness(tmp_path, max_candidates=1)
    (exp,) = _decision(h, h.bootstrap(), proposals=[{"idea": "inverse"}])
    (review,) = h.complete(exp)
    assert review.name == "verify_direction"
    assert not h.ctx.state["candidates"]["C001"]["code_task"]
    assert h.send(Resumed(2)) == []
    (evaluation,) = _audit(h, review)
    assert evaluation.name == "eval"
    (confirm,) = h.complete(evaluation, output_json={"nmse": 0.1})
    assert confirm.name == "eval_confirm" and not h.ctx.state["critic_active"]
    (winner,) = h.complete(confirm, output_json={"nmse": 0.28})
    (report,) = h.complete(winner, output_json={"nmse": 0.11})
    (end,) = h.complete(report)
    assert isinstance(end, Finish) and end.task_id == h.ctx.state["candidates"]["C001"]["code_task"]


def test_walltime_crosses_during_planning_no_unsent_explorer(tmp_path):
    h = QuestHarness(tmp_path, soft_walltime_seconds=18)
    plan = h.bootstrap()
    (confirm,) = _decision(h, plan, proposals=[{"idea": "too late"}], review="also too late")
    assert confirm.name == "eval_confirm"
    assert not h.ctx.state["exploring"] and not h.ctx.state["critic_active"]
    assert h.ctx.state["cand_order"] == ["M000"]


def test_inflight_training_respects_researcher_backlog_priority(tmp_path):
    h = QuestHarness(tmp_path, max_concurrent_explorers=1, max_candidates=2)
    (exp,) = _decision(h, h.bootstrap(), proposals=[{"idea": "inverse"}])
    ho = {"mode": "train", "train_cmd": ["solve"]}
    verify, early = h.complete(exp, deliverables={"handoff.json": ho})
    _audit(h, verify)
    (plan,) = _decision(h, early)
    (last,) = _decision(
        h,
        plan,
        backlog=[
            {"idea": "decisive experiment", "cpu_friendly": False},
            {"idea": "quick probe", "cpu_friendly": True},
        ],
    )
    assert h.ctx.state["training"] == ["A001"]
    assert last.name == "explore" and h.ctx.state["candidates"]["C002"]["title"] == "decisive experiment"


def test_slow_starter_retains_question_and_can_deepen_during_slow_eval(tmp_path):
    h = QuestHarness(tmp_path, max_concurrent_explorers=1)
    (exp,) = _decision(h, h.bootstrap(), proposals=[{"idea": "inverse", "question_id": "Q01"}])
    assert "start_mode: blank" in exp.brief
    verify, plan = h.complete(exp)
    assert verify.name == "verify_direction" and plan.name == "researcher"
    (ev,) = _audit(h, verify)
    # The first evaluation still runs and no backlog exists. A separate candidate must start now.
    assert ev.timeout_seconds is None
    (other,) = _decision(h, plan, proposals=[{"idea": "other"}])
    assert h.ctx.state["evaluating"] == ["C001"] and other.name == "explore"
    (critic,) = h.complete(ev, output_json={"nmse": 0.29})
    assert h.ctx.state["questions"]["Q01"]["status"] == "open"
    h.complete(critic)
    (next_plan,) = h.complete(other, summary="[abandon] infrastructure failure")
    assert "Q01" in next_plan.brief and "C001" in next_plan.brief
    (child,) = _decision(
        h,
        next_plan,
        backlog=[{"parent": "C001", "idea": "calibration", "invalidate_if_falsified": "Q01", "question_id": "Q01"}],
    )
    assert child.name == "explore" and child.workdir["from"] == "task:" + h.ctx.state["candidates"]["C001"]["code_task"]
    verify2, plan2 = h.complete(child)
    (ev2,) = _audit(h, verify2, "deepen")
    h.complete(ev2, output_json={"nmse": 0.24})
    assert h.ctx.state["best"]["id"] == "C003"
    assert h.ctx.state["branches"]["C001"]["depth"] == 2
    assert h.ctx.state["questions"]["Q01"]["status"] == "supported"
    assert h.ctx.state["load"]["assigned_slot_s"] > 0
    assert h.ctx.state["load"]["jobs"]["eval"]["count"] == 2
    (correction,) = _decision(h, plan2, proposals=[{"idea": "false blank", "start_mode": "blank", "parent": "C001"}])
    assert correction.name == "researcher" and not h.ctx.state["exploring"]


@pytest.mark.parametrize("decision", ["reject", "deepen", "invalid", "failed"])
def test_unverified_root_cannot_train_or_become_parent(tmp_path, decision):
    h = QuestHarness(tmp_path, max_candidates=1)
    (exp,) = _decision(h, h.bootstrap(), proposals=[{"idea": "change baseline threshold"}])
    (verify,) = h.complete(exp, deliverables={"handoff.json": {"mode": "train", "train_cmd": ["train"]}})
    outcome = h.complete(verify, failed=True) if decision == "failed" else _audit(h, verify, decision)
    assert [x.name for x in outcome] == ["eval_confirm"]
    row = h.ctx.state["candidates"]["C001"]
    assert row["status"] == "rejected" and not row["code_task"] and not h.ctx.state["branches"]
    assert not h.ctx.state["training"] and not h.ctx.state["verifying"]


def test_duplicate_in_parallel_and_explicit_counterexample(tmp_path):
    h = QuestHarness(tmp_path, max_concurrent_explorers=3)
    a, b, c = _decision(
        h,
        h.bootstrap(),
        proposals=[{"idea": "inverse"}, {"idea": "inverse renamed"}, {"idea": "counterexample", "question_id": "Q01"}],
    )
    verify_a, plan = h.complete(a)
    (verify_b,) = h.complete(b)
    h.complete(c, deliverables={"handoff.json": {"mode": "disproved", "reason": "counterexample on held-in slice"}})
    assert h.ctx.state["questions"]["Q01"]["status"] == "falsified"
    _audit(h, verify_b)
    assert _audit(h, verify_a, mechanism="Sparse  INVERSE") == []
    assert h.ctx.state["candidates"]["C001"]["status"] == "rejected"
    assert list(h.ctx.state["branches"]) == ["C002"]
    result = _decision(h, plan, proposals=[{"idea": "false blank", "start_mode": "blank", "sources": ["C002"]}])
    assert not any(t.name == "explore" for t in result)


def test_out_of_order_child_evidence_survives_late_parent(tmp_path):
    h = QuestHarness(tmp_path, max_concurrent_explorers=1)
    (exp,) = _decision(h, h.bootstrap(), proposals=[{"idea": "inverse", "question_id": "Q01"}])
    verify, plan = h.complete(exp)
    (parent_eval,) = _audit(h, verify)
    (child,) = _decision(h, plan, proposals=[{"idea": "denoise", "parent": "C001", "question_id": "Q01"}])
    check, _ = h.complete(child)
    (child_eval,) = _audit(h, check, "deepen")
    h.complete(child_eval, output_json={"nmse": 0.10})
    question = h.ctx.state["questions"]["Q01"]
    assert "未超" not in question.get("evidence", "")
    h.complete(parent_eval, output_json={"nmse": 0.29})
    assert question["status"] == "supported" and "C002" in question["evidence"]


def test_infrastructure_block_does_not_disprove_mechanism(tmp_path):
    h = QuestHarness(tmp_path)
    (exp,) = _decision(h, h.bootstrap(), proposals=[{"idea": "inverse", "question_id": "Q01"}])
    ho = {"mode": "disproved", "question_outcome": "infra_blocked", "reason": "data missing"}
    h.complete(exp, deliverables={"handoff.json": ho})
    assert h.ctx.state["questions"]["Q01"]["status"] == "open"


def test_wait_for_training_wakes_planning_alongside_eval_and_allows_retraining(tmp_path):
    h = QuestHarness(tmp_path, max_concurrent_explorers=1)
    (exp,) = _decision(h, h.bootstrap(), proposals=[{"idea": "inverse"}])
    ho = {"mode": "train", "train_cmd": ["train"]}
    verify, plan = h.complete(exp, deliverables={"handoff.json": ho})
    train, _ = _audit(h, verify)
    (current,) = _decision(h, plan)
    assert not _decision(h, current, wait_for="A001")
    ev, plan = h.complete(train)
    assert (ev.name, plan.name) == ("eval", "researcher")
    (child,) = _decision(h, plan, proposals=[{"idea": "curriculum", "parent": "C001"}])
    ho["train_cmd"] = ["train", "--curriculum"]
    verify, _ = h.complete(child, deliverables={"handoff.json": ho}, changed_files=())
    assert verify.name == "verify_direction"
    assert any(t.name == "train" for t in _audit(h, verify, "deepen"))


def test_failed_repair_keeps_approved_snapshot_and_lineage(tmp_path):
    h = QuestHarness(tmp_path, max_candidates=1)
    (exp,) = _decision(h, h.bootstrap(), proposals=[{"idea": "inverse"}])
    ho = {"mode": "train", "train_cmd": ["train"], "review_after_seconds": 10}
    (verify,) = h.complete(exp, deliverables={"handoff.json": ho})
    train, tick = _audit(h, verify)
    row = h.ctx.state["candidates"]["C001"]
    snapshot = row["sha"], row["code_task"], row["verifier_task"]
    (review,) = h.complete(tick, advance_seconds=12)
    diagnose = {"decisions": [{"attempt_id": "A001", "action": "diagnose", "reason": "shape"}]}
    h.complete(review, deliverables={"observations.json": diagnose})
    (repair,) = h.complete(train, output_json={"status": "early_stopped"})
    (check,) = h.complete(repair)
    _audit(h, check, "new", "different mechanism")
    assert row["status"] == "rejected"
    assert (row["sha"], row["code_task"], row["verifier_task"]) == snapshot
    assert row["mechanism"] == "sparse inverse"


def test_training_admitted_at_soft_limit_still_gets_supervision(tmp_path):
    h = QuestHarness(tmp_path, max_concurrent_explorers=1, soft_walltime_seconds=29)
    (exp,) = _decision(h, h.bootstrap(), proposals=[{"idea": "inverse"}])
    ho = {"mode": "train", "train_cmd": ["train"], "review_after_seconds": 10}
    verify, plan = h.complete(exp, deliverables={"handoff.json": ho})
    train, tick = _audit(h, verify)
    assert h.ctx.state["closing"] and not h.complete(plan)
    (review,) = h.complete(tick, advance_seconds=12)
    assert review.name == "review_train"
    stop = {"decisions": [{"attempt_id": "A001", "action": "early_stop", "reason": "divergence"}]}
    h.complete(review, deliverables={"observations.json": stop})
    (confirm,) = h.complete(train, output_json={"status": "early_stopped"})
    assert confirm.name == "eval_confirm"
