"""End-to-end verification of the Unified 5-Method NAS Contract, Stepping-Stone protection, and shared Dataset Pool."""

from __future__ import annotations

import json
import os
import signal
import subprocess
from pathlib import Path
from typing import Any

import pytest
import yaml

from grove.runtime.dataset import inspect_dataset_stats, verify_dataset_integrity
from grove.runtime.loader import load_method
from grove.runtime.run import RuntimeEngine

REPO_ROOT = Path(__file__).resolve().parents[2]


@pytest.fixture(autouse=True)
def _isolated_grove_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Any:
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


def _git_init_and_commit(repo: Path) -> None:
    subprocess.run(["git", "init"], cwd=repo, check=True, capture_output=True)
    subprocess.run(["git", "config", "user.email", "nas@grove.local"], cwd=repo, check=True, capture_output=True)
    subprocess.run(["git", "config", "user.name", "Grove NAS"], cwd=repo, check=True, capture_output=True)
    subprocess.run(["git", "add", "-f", "-A"], cwd=repo, check=True, capture_output=True)
    subprocess.run(["git", "commit", "-m", "prepared baseline"], cwd=repo, check=True, capture_output=True)


def _create_prepared_nas_project(proj: Path, dataset_dir: Path) -> None:
    """Create ONE prepared project folder conforming to the Unified 6-Method Research Contract."""
    proj.mkdir(parents=True, exist_ok=True)
    (proj / "model").mkdir(parents=True, exist_ok=True)
    (proj / "model" / "CONTEXT.md").write_text(
        "# Model Contract\nExports `WIDTH: int` and `forward(x: float) -> float`.\n",
        encoding="utf-8",
    )
    (proj / "model" / "__init__.py").write_text(
        "WIDTH = 64\n"
        "def forward(x: float) -> float:\n"
        "    return 0.5 * x\n",
        encoding="utf-8",
    )
    (proj / "research.md").write_text(
        "---\n"
        "title: Latency-Constrained Structural Optimization\n"
        "base_branch: baseline\n"
        "max_concurrent_workers: 1\n"
        "max_proposals: 1\n"
        "---\n"
        "Optimize `model/__init__.py` to minimize `mse` while reducing `latency_us` below 30.0 us.\n"
        "Baseline seed noise std: mse ±0.01, latency_us ±0.4.\n",
        encoding="utf-8",
    )
    spec = {
        "directions": {"mse": "min", "latency_us": "min"},
        "metrics_schema": {
            "type": "object",
            "additionalProperties": False,
            "required": ["primary", "auxiliary"],
            "properties": {
                "primary": {
                    "type": "object",
                    "additionalProperties": False,
                    "required": ["mse"],
                    "properties": {"mse": {"type": "number", "minimum": 0.0}},
                },
                "auxiliary": {
                    "type": "object",
                    "additionalProperties": False,
                    "required": ["latency_us"],
                    "properties": {"latency_us": {"type": "number", "minimum": 0.1}},
                },
            },
        },
        "result_schema": {
            "type": "object",
            "additionalProperties": False,
            "required": ["selected_runs", "primary", "auxiliary"],
            "properties": {
                "selected_runs": {
                    "type": "array",
                    "minItems": 1,
                    "uniqueItems": True,
                    "items": {"type": "integer", "minimum": 1},
                },
                "primary": {
                    "type": "object",
                    "additionalProperties": False,
                    "required": ["mse"],
                    "properties": {"mse": {"type": "number"}},
                },
                "auxiliary": {
                    "type": "object",
                    "additionalProperties": False,
                    "required": ["latency_us"],
                    "properties": {"latency_us": {"type": "number"}},
                },
            },
        },
    }
    (proj / "research_spec.json").write_text(json.dumps(spec, indent=2), encoding="utf-8")
    b_run1 = proj / "baseline" / "run-1"
    b_run1.mkdir(parents=True)
    b_metrics = {"primary": {"mse": 4.25}, "auxiliary": {"latency_us": 52.0}}
    (b_run1 / "metrics.json").write_text(json.dumps(b_metrics), encoding="utf-8")
    (proj / "baseline" / "result.json").write_text(
        json.dumps({"selected_runs": [1], **b_metrics}, indent=2),
        encoding="utf-8",
    )
    (proj / "evaluator.py").write_text(
        "import argparse, json, sys\n"
        "from pathlib import Path\n"
        "sys.dont_write_bytecode = True\n"
        "def main():\n"
        "    import model\n"
        "    p = argparse.ArgumentParser()\n"
        "    p.add_argument('--output-dir', type=Path, required=True)\n"
        "    out = p.parse_args().output_dir\n"
        "    out.mkdir(parents=True, exist_ok=True)\n"
        "    errs = [(model.forward(x) - x * x) ** 2 for x in (-2.0, -1.0, 0.0, 1.0, 2.0)]\n"
        "    mse = sum(errs) / len(errs)\n"
        "    lat = float(model.WIDTH) * 0.8125\n"
        "    (out / 'metrics.json').write_text(\n"
        "        json.dumps({'primary': {'mse': mse}, 'auxiliary': {'latency_us': lat}}), encoding='utf-8'\n"
        "    )\n"
        "    (out / 'model.onnx').write_bytes(f'ONNX_GRAPH_WIDTH_{model.WIDTH}'.encode())\n"
        "    (out / 'train_curve.jsonl').write_text(\n"
        "        json.dumps({'step': 1, 'mse': mse, 'latency_us': lat}) + '\\n', encoding='utf-8'\n"
        "    )\n"
        "    (out / 'operator_profile.json').write_text(\n"
        "        json.dumps({'bottleneck_op': 'MatMul', 'latency_us': lat}), encoding='utf-8'\n"
        "    )\n"
        "if __name__ == '__main__':\n"
        "    main()\n",
        encoding="utf-8",
    )
    (proj / "grove.yml").write_text(
        yaml.safe_dump(
            {
                "method": "greedy",
                "run": {
                    "max_parallel": 2,
                    "resources": {"gpu": {"tokens": ["0"]}},
                    "workspace": {
                        "protected_paths": ["research.md", "research_spec.json", "baseline", "evaluator.py"]
                    },
                    "dataset": {
                        "dir": str(dataset_dir),
                        "code": {"mode": "changed_and_patch"},
                        "schema": {
                            "fields": {"primary_metrics": {"type": "object", "required": True}},
                            "artifacts": {
                                "report": {"kind": "text", "target": "report.md", "required": False},
                                "exported_graph": {
                                    "kind": "binary",
                                    "target": "artifacts/model.onnx",
                                    "required": True,
                                },
                                "training_trace": {
                                    "kind": "jsonl",
                                    "target": "artifacts/train_curve.jsonl",
                                    "required": True,
                                },
                                "profile_detail": {
                                    "kind": "json",
                                    "target": "artifacts/operator_profile.json",
                                    "required": True,
                                },
                            },
                        },
                    },
                },
                "inputs": {"eval_resources": {"gpu": 1}},
            }
        ),
        encoding="utf-8",
    )
    _git_init_and_commit(proj)


def _await_agent_or_terminal(eng: RuntimeEngine, run_id: str) -> dict[str, Any]:
    for _ in range(40):
        nxt = eng.next_step(run_id)
        if nxt["dispatch"] or nxt["status"] in ("finished", "attention"):
            return nxt
        eng.wait_for_change(run_id, seconds=5)
    return eng.next_step(run_id)


def _edit_worktree_model(proj: Path, run_id: str, tid: str, width: int) -> str:
    wt = proj / ".grove" / "wt" / run_id / tid
    (wt / "model" / "__init__.py").write_text(
        f"WIDTH = {width}\n"
        "def forward(x: float) -> float:\n"
        "    return x * x\n",
        encoding="utf-8",
    )
    return f"Cut WIDTH to {width} (<30us) and fixed quadratic bottleneck"


def test_one_line_method_switch_across_all_six_methods_populates_unified_dataset(tmp_path: Path) -> None:
    """Prove changing ONLY `method:` on one prepared project runs all 6 methods into the same dataset pool."""
    proj = tmp_path / "nas_repo"
    shared_ds = tmp_path / "shared_nas_dataset"
    _create_prepared_nas_project(proj, shared_ds)

    # Verify all 6 methods accept identical unified inputs without MissingInputError
    shared_inputs = {"eval_resources": {"gpu": 1}}
    for m_name in ("evoresearch", "genesis_nas", "greedy", "mcts", "evotrias", "nas_agent"):
        loaded = load_method(REPO_ROOT, m_name)
        validated = loaded.validate_inputs(shared_inputs)
        assert validated["research"] == "research.md"

    # 1. Run `greedy` on the prepared project
    eng = RuntimeEngine(proj)
    r_greedy = eng.start_or_resume()["run_id"]
    nxt = _await_agent_or_terminal(eng, r_greedy)
    assert nxt["dispatch"][0]["role"] == "mutator"
    tid = nxt["dispatch"][0]["task_id"]
    summary = _edit_worktree_model(proj, r_greedy, tid, width=24)
    (proj / ".grove" / "runs" / r_greedy / "tasks" / tid / "debrief.json").write_text(
        json.dumps(
            {
                "action": "evaluate",
                "bottleneck": "MatMul width=64 took 52us",
                "hypothesis": "Halving width to 24 cuts latency to 19.5us (<30us) while x*x reaches 0 MSE",
                "report": "## Greedy Finding\nCut latency to 19.5us.",
            }
        ),
        encoding="utf-8",
    )
    eng.complete_task(run_id=r_greedy, task_id=tid, dispatch=1, status="ok", summary=summary)
    fin_g = _await_agent_or_terminal(eng, r_greedy)
    assert fin_g["status"] == "finished"

    # 2. Switch ONLY `method: mcts` in grove.yml
    cfg = yaml.safe_load((proj / "grove.yml").read_text(encoding="utf-8"))
    cfg["method"] = "mcts"
    (proj / "grove.yml").write_text(yaml.safe_dump(cfg), encoding="utf-8")
    r_mcts = eng.start_or_resume()["run_id"]
    nxt = _await_agent_or_terminal(eng, r_mcts)
    assert nxt["dispatch"][0]["role"] == "expander"
    tid = nxt["dispatch"][0]["task_id"]
    summary = _edit_worktree_model(proj, r_mcts, tid, width=28)
    (proj / ".grove" / "runs" / r_mcts / "tasks" / tid / "debrief.json").write_text(
        json.dumps({"action": "evaluate", "hypothesis": "MCTS 28-wide low-latency node", "report": "## MCTS Report"}),
        encoding="utf-8",
    )
    eng.complete_task(run_id=r_mcts, task_id=tid, dispatch=1, status="ok", summary=summary)
    fin_m = _await_agent_or_terminal(eng, r_mcts)
    assert fin_m["status"] == "finished"

    # 3. Switch ONLY `method: evotrias` in grove.yml (disable notes/meta optional or drive them cleanly)
    cfg["method"] = "evotrias"
    (proj / "grove.yml").write_text(yaml.safe_dump(cfg), encoding="utf-8")
    r_evo = eng.start_or_resume()["run_id"]
    nxt = _await_agent_or_terminal(eng, r_evo)
    assert nxt["dispatch"][0]["role"] == "explorer"
    exp_tid = nxt["dispatch"][0]["task_id"]
    (proj / ".grove" / "runs" / r_evo / "tasks" / exp_tid / "directions.json").write_text(
        json.dumps({"directions": ["Cut MatMul width below 30us"]}), encoding="utf-8"
    )
    eng.complete_task(run_id=r_evo, task_id=exp_tid, dispatch=1, status="ok", summary="planned 1 lineage")
    nxt = _await_agent_or_terminal(eng, r_evo)
    assert nxt["dispatch"][0]["role"] == "executor"
    ex_tid = nxt["dispatch"][0]["task_id"]
    summary = _edit_worktree_model(proj, r_evo, ex_tid, width=20)
    (proj / ".grove" / "runs" / r_evo / "tasks" / ex_tid / "debrief.json").write_text(
        json.dumps({"action": "evaluate", "hypothesis": "EvoTrias 20-wide", "report": "## EvoTrias Report"}),
        encoding="utf-8",
    )
    eng.complete_task(run_id=r_evo, task_id=ex_tid, dispatch=1, status="ok", summary=summary)
    nxt = _await_agent_or_terminal(eng, r_evo)
    while nxt["dispatch"] and nxt["dispatch"][0]["role"] == "notes_writer":
        n_tid = nxt["dispatch"][0]["task_id"]
        (proj / ".grove" / "runs" / r_evo / "tasks" / n_tid / "notes.json").write_text(
            json.dumps({"note": "Cutting width below 24 hits <20us target"}), encoding="utf-8"
        )
        eng.complete_task(run_id=r_evo, task_id=n_tid, dispatch=1, status="ok", summary="distilled")
        nxt = _await_agent_or_terminal(eng, r_evo)
    assert nxt["status"] == "finished"

    # 4. Switch ONLY `method: nas_agent` in grove.yml
    cfg["method"] = "nas_agent"
    (proj / "grove.yml").write_text(yaml.safe_dump(cfg), encoding="utf-8")
    r_nas = eng.start_or_resume()["run_id"]
    nxt = _await_agent_or_terminal(eng, r_nas)
    assert nxt["dispatch"][0]["role"] == "architect"
    # What the research note measured on the unmodified code is the run's baseline, as if it had been measured
    # here (docs/status/2026-12-23-node-page-work-order.md, A9.9)
    recorded = json.loads((proj / ".grove" / "runs" / r_nas / "baseline.json").read_text(encoding="utf-8"))
    assert recorded["label"] == "基线：起始代码"
    assert recorded["metrics"] == {"mse": {"value": 4.25, "unit": None}, "latency_us": {"value": 52.0, "unit": "us"}}
    a_tid = nxt["dispatch"][0]["task_id"]
    (proj / ".grove" / "runs" / r_nas / "tasks" / a_tid / "proposal.json").write_text(
        json.dumps(
            {
                "arch_name": "SlimQuadratic_w16",
                "base_arch_id": None,
                "structural_changes": ["Reduce WIDTH to 16 and replace linear projection with x*x"],
                "hypothesis": "WIDTH=16 hits 13us (<30us) with exact quadratic target",
                "expected_tradeoff": "mse=0.0, latency_us=13.0",
            }
        ),
        encoding="utf-8",
    )
    eng.complete_task(run_id=r_nas, task_id=a_tid, dispatch=1, status="ok", summary="proposed w16")
    nxt = _await_agent_or_terminal(eng, r_nas)
    assert nxt["dispatch"][0]["role"] == "coder"
    c_tid = nxt["dispatch"][0]["task_id"]
    summary = _edit_worktree_model(proj, r_nas, c_tid, width=16)
    (proj / ".grove" / "runs" / r_nas / "tasks" / c_tid / "impl.json").write_text(
        json.dumps(
            {
                "action": "evaluate",
                "arch_name": "SlimQuadratic_w16",
                "mode": "implement",
                "modified_files": ["model.py"],
                "motif_tags": ["width_reduction"],
                "summary": summary,
            }
        ),
        encoding="utf-8",
    )
    eng.complete_task(run_id=r_nas, task_id=c_tid, dispatch=1, status="ok", summary=summary)
    nxt = _await_agent_or_terminal(eng, r_nas)
    assert nxt["dispatch"][0]["role"] == "reflector"
    ref_tid = nxt["dispatch"][0]["task_id"]
    (proj / ".grove" / "runs" / r_nas / "tasks" / ref_tid / "reflection.json").write_text(
        json.dumps(
            {
                "arch_id": "a0001",
                "outcome": "pareto_advance",
                "motif_tags": ["width_reduction"],
                "structural_attribution": "Cutting WIDTH from 64 to 16 lowered latency from 52us to 13us.",
                "actionable_rule": "Keep WIDTH<=24 for <20us target.",
                "report": "# NAS Agent Report\nLatency reached 13us.",
                "confidence": "high",
            }
        ),
        encoding="utf-8",
    )
    eng.complete_task(run_id=r_nas, task_id=ref_tid, dispatch=1, status="ok", summary="reflected")
    fin_nas = _await_agent_or_terminal(eng, r_nas)
    assert fin_nas["status"] == "finished"

    # 5. Switch ONLY `method: evoresearch` in grove.yml
    cfg["method"] = "evoresearch"
    (proj / "grove.yml").write_text(yaml.safe_dump(cfg), encoding="utf-8")
    r_er = eng.start_or_resume()["run_id"]
    nxt = _await_agent_or_terminal(eng, r_er)
    assert nxt["dispatch"][0]["role"] == "researcher"
    res_tid = nxt["dispatch"][0]["task_id"]
    (proj / ".grove" / "runs" / r_er / "tasks" / res_tid / "decision.json").write_text(
        json.dumps(
            {
                "dispatch": 1,
                "mode": "propose",
                "actions": [
                    {
                        "action": "launch_worker",
                        "parent_worker_id": None,
                        "description": "w12 low latency",
                        "assignment": "Cut WIDTH to 12 and compute x*x",
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    eng.complete_task(run_id=r_er, task_id=res_tid, dispatch=1, status="ok", summary="launched W0001")
    nxt = _await_agent_or_terminal(eng, r_er)
    w_tid = nxt["dispatch"][0]["task_id"]
    _edit_worktree_model(proj, r_er, w_tid, width=12)
    (proj / ".grove" / "runs" / r_er / "tasks" / w_tid / "decision.json").write_text(
        json.dumps({"dispatch": 1, "action": "request_review"}), encoding="utf-8"
    )
    eng.complete_task(run_id=r_er, task_id=w_tid, dispatch=1, status="ok", summary="implemented w12")
    sha = subprocess.check_output(["git", "rev-parse", f"refs/grove/{r_er}/{w_tid}"], cwd=proj, text=True).strip()
    nxt = _await_agent_or_terminal(eng, r_er)
    rev_tid = nxt["dispatch"][0]["task_id"]
    (proj / ".grove" / "runs" / r_er / "tasks" / rev_tid / "review.json").write_text(
        json.dumps({"dispatch": 1, "commit": sha, "decision": "approved", "findings": "clean"}), encoding="utf-8"
    )
    eng.complete_task(run_id=r_er, task_id=rev_tid, dispatch=1, status="ok", summary="approved")
    nxt = _await_agent_or_terminal(eng, r_er)
    ev_dec = nxt["dispatch"][0]["task_id"]
    (proj / ".grove" / "runs" / r_er / "tasks" / ev_dec / "decision.json").write_text(
        json.dumps({"dispatch": 1, "action": "evaluate"}), encoding="utf-8"
    )
    eng.complete_task(run_id=r_er, task_id=ev_dec, dispatch=1, status="ok", summary="eval")
    nxt = _await_agent_or_terminal(eng, r_er)
    cw_tid = nxt["dispatch"][0]["task_id"]
    (proj / ".grove" / "runs" / r_er / "tasks" / cw_tid / "decision.json").write_text(
        json.dumps(
            {
                "dispatch": 1,
                "action": "complete_worker",
                "status": "completed",
                "report": "# EvoResearch Report\nReached 9.75us latency.",
            }
        ),
        encoding="utf-8",
    )
    eng.complete_task(run_id=r_er, task_id=cw_tid, dispatch=1, status="ok", summary="done W0001")
    nxt = _await_agent_or_terminal(eng, r_er)
    fin_res = nxt["dispatch"][0]["task_id"]
    (proj / ".grove" / "runs" / r_er / "tasks" / fin_res / "decision.json").write_text(
        json.dumps({"dispatch": 1, "mode": "finish", "recommend": "W0001", "summary": "W0001 best"}),
        encoding="utf-8",
    )
    eng.complete_task(run_id=r_er, task_id=fin_res, dispatch=1, status="ok", summary="finished research")
    assert _await_agent_or_terminal(eng, r_er)["status"] == "finished"

    # 6. Switch ONLY `method: genesis_nas` in grove.yml
    cfg["method"] = "genesis_nas"
    (proj / "grove.yml").write_text(yaml.safe_dump(cfg), encoding="utf-8")
    r_gen = eng.start_or_resume()["run_id"]
    nxt = _await_agent_or_terminal(eng, r_gen)
    assert nxt["dispatch"][0]["role"] == "manager"
    plan_tid = nxt["dispatch"][0]["task_id"]
    (proj / ".grove" / "runs" / r_gen / "tasks" / plan_tid / "decision.json").write_text(
        json.dumps(
            {
                "dispatch": 1,
                "action": "delegate",
                "children": [{"role": "executor", "scope": "model", "objective": "Cut WIDTH to 18 and return x*x"}],
            }
        ),
        encoding="utf-8",
    )
    eng.complete_task(run_id=r_gen, task_id=plan_tid, dispatch=1, status="ok", summary="delegated model")
    nxt = _await_agent_or_terminal(eng, r_gen)
    assert nxt["dispatch"][0]["role"] == "executor"
    gex_tid = nxt["dispatch"][0]["task_id"]
    g_summary = _edit_worktree_model(proj, r_gen, gex_tid, width=18)
    (proj / ".grove" / "runs" / r_gen / "tasks" / gex_tid / "decision.json").write_text(
        json.dumps({"dispatch": 1, "action": "submit", "report": "Updated model/__init__.py WIDTH=18 (<15us)"}),
        encoding="utf-8",
    )
    eng.complete_task(run_id=r_gen, task_id=gex_tid, dispatch=1, status="ok", summary=g_summary)
    nxt = _await_agent_or_terminal(eng, r_gen)
    assert nxt["dispatch"][0]["role"] == "manager"
    grev_tid = nxt["dispatch"][0]["task_id"]
    (proj / ".grove" / "runs" / r_gen / "tasks" / grev_tid / "decision.json").write_text(
        json.dumps({"dispatch": 1, "action": "accept", "reason": "Verified WIDTH=18 contract and <15us latency"}),
        encoding="utf-8",
    )
    eng.complete_task(run_id=r_gen, task_id=grev_tid, dispatch=1, status="ok", summary="accepted N0002")
    fin_gen = _await_agent_or_terminal(eng, r_gen)
    assert fin_gen["status"] == "finished"

    # Verify ALL 6 methods archived complete records (code + ONNX + train_curve + operator_profile + report.md)
    ver = verify_dataset_integrity(shared_ds)
    assert ver["ok"] is True, ver["errors"]
    assert ver["checked_records"] == 7  # 5 candidate records + genesis_nas baseline (N0001) + candidate (N0002)
    stats = inspect_dataset_stats(shared_ds)
    assert set(stats["by_method"].keys()) == {
        "greedy",
        "mcts",
        "evotrias",
        "nas_agent",
        "evoresearch",
        "genesis_nas",
    }
    for line in (shared_ds / "index.jsonl").read_text(encoding="utf-8").splitlines():
        row = json.loads(line)
        rec_dir = shared_ds / row["record_dir"]
        assert (rec_dir / "report.md").is_file()
        assert (rec_dir / "artifacts" / "model.onnx").is_file()
        assert (rec_dir / "artifacts" / "train_curve.jsonl").is_file()
        assert (rec_dir / "artifacts" / "operator_profile.json").is_file()
        if "baseline" not in row["tags"]:
            assert (rec_dir / "code" / "files" / "model" / "__init__.py").is_file()
            assert (rec_dir / "code" / "patch.diff").is_file()


def test_stepping_stone_protection_in_mcts_and_nas_agent() -> None:
    """Verify MCTS UCT floor and NasAgent Stepping-Stone pool protect latency-breakthrough backbones."""
    import sys

    mcts_loaded = load_method(REPO_ROOT, "mcts")
    mcts_pkg = mcts_loaded.method_cls.__module__.rsplit(".", 1)[0]
    tree_mod = sys.modules[f"{mcts_pkg}.tree"]

    tr = tree_mod.new_tree()
    tr["metric_directions"] = {"accuracy": "max", "latency_us": "min"}
    tr["stepping_stone_floor"] = 0.78

    # n0001: high accuracy (0.90), bad latency (55us)
    n1 = tree_mod.expand_node(tr, parent_id="root", focus="f1")
    n1["metrics"] = {"accuracy": 0.90, "latency_us": 55.0}
    tree_mod.backpropagate(tr, n1["id"], raw_score=0.90, direction="max")

    # n0002: poor accuracy (0.70), bad latency (60us) -> dominated!
    n2 = tree_mod.expand_node(tr, parent_id="root", focus="f2")
    n2["metrics"] = {"accuracy": 0.70, "latency_us": 60.0}
    tree_mod.backpropagate(tr, n2["id"], raw_score=0.70, direction="max")

    # n0003: accuracy dipped slightly (0.74 -> raw q=0.20), BUT broke latency wall down to 22us (<30us)!
    n3 = tree_mod.expand_node(tr, parent_id="root", focus="f3")
    n3["metrics"] = {"accuracy": 0.74, "latency_us": 22.0}
    q3 = tree_mod.backpropagate(tr, n3["id"], raw_score=0.74, direction="max")

    assert tr["nodes"][n3["id"]]["is_stepping_stone"] is True
    assert tr["nodes"][n2["id"]]["is_stepping_stone"] is False
    assert q3 == pytest.approx(0.78)

    nas_loaded = load_method(REPO_ROOT, "nas_agent")
    nas_pkg = nas_loaded.method_cls.__module__.rsplit(".", 1)[0]
    pareto_mod = sys.modules[f"{nas_pkg}.pareto"]
    records = [
        {"id": "a0001", "probe_passed": True, "feasible": True, "primary_val": 0.88, "secondary_val": 48.0},
        {
            "id": "a0002",
            "probe_passed": True,
            "feasible": False,
            "terminal_outcome": "proxy_rejected",
            "proxy_score": 0.79,
            "secondary_val": 21.0,
        },
        {
            "id": "a0003",
            "probe_passed": False,
            "feasible": False,
            "terminal_outcome": "probe_failed",
            "secondary_val": 10.0,
        },
    ]
    stones = pareto_mod.stepping_stone_ids(records, secondary_direction="min", primary_direction="max")
    assert "a0002" in stones  # Hardware-feasible 21us breakthrough retained!
    assert "a0003" not in stones  # Crashed poison-pill excluded!


def test_genesis_nas_native_research_mode_archives_singles_and_combinations_to_dataset(tmp_path: Path) -> None:
    """Verify native genesis_nas research mode archives singles, composed pairs, and screened-out runs into dataset."""
    import shutil

    from grove.runtime.orders import parse_order_header

    proj = shutil.copytree(
        REPO_ROOT / "examples" / "genesis-nas",
        tmp_path / "genesis_xor",
        ignore=shutil.ignore_patterns("__pycache__"),
    )
    ds_dir = tmp_path / "genesis_dataset"
    cfg = yaml.safe_load((proj / "research.yml").read_text(encoding="utf-8"))
    cfg["inputs"]["max_rounds"] = 1
    cfg["run"]["dataset"] = {
        "dir": str(ds_dir),
        "code": {"mode": "changed_and_patch"},
        "schema": {
            "fields": {"objective": {"type": "string", "required": True}},
            "artifacts": {"report": {"kind": "text", "target": "report.md", "required": True}},
        },
    }
    (proj / "grove.yml").write_text(yaml.safe_dump(cfg), encoding="utf-8")
    _git_init_and_commit(proj)

    eng = RuntimeEngine(proj)
    rid = eng.start_or_resume()["run_id"]
    hyp_exprs = {"diff_sum": ("encoder", "abs(a-b),a+b"), "pos_head": ("head", "[0.8,0.0],-0.4")}
    for _ in range(40):
        nxt = _await_agent_or_terminal(eng, rid)
        if nxt["status"] == "finished":
            break
        for disp in nxt["dispatch"]:
            order_file = proj / disp["order_path"]
            order_txt = order_file.read_text(encoding="utf-8")
            hdr = parse_order_header(order_txt)
            data = json.loads(next(ln for ln in order_txt.splitlines() if ln.startswith('{"node":')))
            wt = proj / ".grove" / "wt" / rid / disp["task_id"]
            phase = data["phase"]
            if phase == "propose":
                decision: dict[str, Any] = {"action": "propose", "hypotheses": list(hyp_exprs)}
            elif phase == "select":
                ids = [x["id"] for x in data["singles"]]
                decision = {"action": "combine", "sources": ids[:2], "reason": "combine encoder and head"}
            elif phase == "plan":
                kind, _ = hyp_exprs[data["objective"]]
                scope = "model/encoder/features" if kind == "encoder" else "model/head"
                decision = {
                    "action": "delegate",
                    "children": [{"role": "executor", "scope": scope, "objective": data["objective"]}],
                }
            elif phase == "execute":
                kind, expr = hyp_exprs[data["objective"]]
                if kind == "encoder":
                    (wt / "model/encoder/features/ops.py").write_text(
                        f"def encode(a,b): return {expr}\n", encoding="utf-8"
                    )
                else:
                    (wt / "model/head/linear.py").write_text(
                        f"def initial(): return {expr}\n", encoding="utf-8"
                    )
                decision = {"action": "submit", "report": f"implemented {data['objective']}"}
            else:
                decision = {"action": "accept", "reason": "contract verified"}
            decision["dispatch"] = hdr["dispatch"]
            (order_file.parent / "decision.json").write_text(json.dumps(decision), encoding="utf-8")
            eng.complete_task(rid, disp["task_id"], hdr["dispatch"], status="ok", summary=phase)

    assert eng.get_status(rid)["status"] == "finished"
    ver = verify_dataset_integrity(ds_dir)
    assert ver["ok"] is True, ver["errors"]
    # Baseline + 2 singles + 1 composed combination = 4 records (including screened_out non-finalists!)
    assert ver["checked_records"] == 4
    rows = [json.loads(ln) for ln in (ds_dir / "index.jsonl").read_text(encoding="utf-8").splitlines()]
    combo_rows = [r for r in rows if "combination" in r["tags"]]
    assert len(combo_rows) == 1
    combo_dir = ds_dir / combo_rows[0]["record_dir"]
    # Composed candidate record holds BOTH disjoint module files in code/files/!
    assert (combo_dir / "code" / "files" / "model/encoder/features/ops.py").is_file()
    assert (combo_dir / "code" / "files" / "model/head/linear.py").is_file()
    assert (combo_dir / "report.md").is_file()
    assert any(r["outcome"] == "screened_out" for r in rows)
