"""Tests for Grove's schema-driven extensible dataset collection subsystem (Batch 1)."""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import pytest
import yaml

from grove import cli
from grove.runtime.dataset import DatasetIngestor, inspect_dataset_stats, verify_dataset_integrity
from grove.runtime.run import RuntimeEngine


def _git_init_and_commit(repo: Path) -> None:
    subprocess.run(["git", "init"], cwd=repo, check=True, capture_output=True)
    subprocess.run(["git", "config", "user.email", "test@grove.local"], cwd=repo, check=True, capture_output=True)
    subprocess.run(["git", "config", "user.name", "Grove Test"], cwd=repo, check=True, capture_output=True)
    subprocess.run(["git", "add", "-A"], cwd=repo, check=True, capture_output=True)
    subprocess.run(["git", "commit", "-m", "initial"], cwd=repo, check=True, capture_output=True)


def _write_custom_collect_method(methods_dir: Path) -> None:
    mdir = methods_dir / "collector_demo"
    (mdir / "agents").mkdir(parents=True)
    (mdir / "__init__.py").write_text("", encoding="utf-8")
    (mdir / "agents" / "editor.md").write_text(
        "---\nname: editor\ndescription: edit\ntools: [read, write, edit]\n---\nEdit model.\n",
        encoding="utf-8",
    )
    (mdir / "method.yml").write_text(
        yaml.safe_dump({"name": "collector_demo", "spec": "3.2", "description": "demo", "entry": "flow.py:Demo"}),
        encoding="utf-8",
    )
    (mdir / "flow.py").write_text(
        """
from grove.api import CollectRecord, Finish, Method, Started, Task, TaskDone

class Demo(Method):
    def on_event(self, ctx, event):
        s = ctx.state
        if isinstance(event, Started):
            return [
                Task(
                    kind="agent",
                    name="edit",
                    role="editor",
                    deliverables=["note.json"],
                    workdir={"from": "HEAD"},
                )
            ]
        if isinstance(event, TaskDone) and event.task.name == "edit":
            s["code_tid"] = event.task.id
            return [
                Task(
                    kind="script",
                    name="measure",
                    cwd=f"task:{event.task.id}",
                    argv=[
                        "$GROVE_PYTHON",
                        "measure.py",
                        "--artifacts",
                        "$GROVE_ARTIFACTS_DIR",
                        "--out",
                        "$GROVE_OUTPUT_JSON",
                    ],
                )
            ]
        if isinstance(event, TaskDone) and event.task.name == "measure":
            s["eval_tid"] = event.task.id
            s["metrics"] = dict(event.output_json)
            # Phase 1 of two-phase upsert: lock code, metrics, binary blob, and trace before worktree prunes
            ctx.collect(
                CollectRecord(
                    key="cand-1",
                    source_task_id=s["code_tid"],
                    eval_task_ids=[event.task.id],
                    outcome="evaluated",
                    fidelity={"profile": "quick", "steps": 15},
                    fields={
                        "primary_metrics": {"score": event.output_json["score"]},
                        "latency_us": event.output_json["latency_us"],
                    },
                    artifacts={
                        "exported_graph": "graph.bin",
                        "training_trace": "curve.jsonl",
                    },
                )
            )
            return [Task(kind="script", name="summarize", argv=["$GROVE_PYTHON", "summarize.py", "$GROVE_TASK_DIR"])]
        if isinstance(event, TaskDone) and event.task.name == "summarize":
            # Phase 2 of two-phase upsert: worktree for code_tid has already been pruned, merge report.md
            ctx.collect(
                CollectRecord(
                    key="cand-1",
                    source_task_id=s["code_tid"],
                    outcome="completed",
                    tags=["verified"],
                    artifacts={"report": "report.md"},
                    merge=True,
                )
            )
            return [Finish("completed", summary="done", task_id=s["code_tid"])]
        return []
""",
        encoding="utf-8",
    )


def test_two_phase_ctx_collect_git_snapshot_cas_and_in_project_exclude(tmp_path: Path) -> None:
    proj = tmp_path / "proj"
    proj.mkdir()
    _write_custom_collect_method(proj / "methods")
    (proj / "model.py").write_text("SCALE = 1\n", encoding="utf-8")
    (proj / "measure.py").write_text(
        """
import argparse, json
from pathlib import Path
p = argparse.ArgumentParser()
p.add_argument("--artifacts", type=Path, required=True)
p.add_argument("--out", type=Path, required=True)
a = p.parse_args()
import model
(a.artifacts / "graph.bin").write_bytes(b"ONNX_PAYLOAD_" * 200)
(a.artifacts / "curve.jsonl").write_text('{"step": 1, "val": 0.5}\\n{"step": 2, "val": 0.9}\\n', encoding="utf-8")
a.out.write_text(json.dumps({"score": 0.9 * model.SCALE, "latency_us": 27.5}), encoding="utf-8")
""",
        encoding="utf-8",
    )
    (proj / "summarize.py").write_text(
        """
import sys
from pathlib import Path
(Path(sys.argv[1]) / "report.md").write_text("# Finding\\nBottleneck eliminated.\\n", encoding="utf-8")
""",
        encoding="utf-8",
    )
    # Place dataset INSIDE project_dir to test automatic git exclude & root snapshot isolation
    (proj / "grove.yml").write_text(
        yaml.safe_dump(
            {
                "method": "collector_demo",
                "run": {
                    "dataset": {
                        "dir": "collected_pool",
                        "cas_threshold_bytes": 512,
                        "protocol_fingerprint": {"device": "sim_v1", "precision": "int8"},
                        "code": {"mode": "changed_and_patch", "save_root_patch": True},
                        "schema": {
                            "fields": {
                                "primary_metrics": {"type": "object", "required": True},
                                "latency_us": {"type": "number", "min": 0.0, "required": True},
                            },
                            "artifacts": {
                                "exported_graph": {
                                    "kind": "binary",
                                    "target": "artifacts/model.onnx",
                                    "required": True,
                                    "storage": "cas",
                                },
                                "training_trace": {
                                    "kind": "jsonl",
                                    "target": "artifacts/train_curve.jsonl",
                                    "required": True,
                                    "min_lines": 2,
                                },
                                "report": {
                                    "kind": "text",
                                    "target": "report.md",
                                    "required": False,
                                },
                            },
                        },
                    }
                },
            }
        ),
        encoding="utf-8",
    )
    _git_init_and_commit(proj)

    eng = RuntimeEngine(proj)
    started = eng.start_or_resume()
    run_id = started["run_id"]
    step1 = eng.next_step(run_id)
    assert len(step1["dispatch"]) == 1
    tid = step1["dispatch"][0]["task_id"]

    # Subagent edits worktree and calls complete_task
    wt = proj / ".grove" / "wt" / run_id / tid
    (wt / "model.py").write_text("SCALE = 2\n", encoding="utf-8")
    (proj / ".grove" / "runs" / run_id / "tasks" / tid / "note.json").write_text('{"ok": true}', encoding="utf-8")
    eng.complete_task(run_id, tid, 1, status="ok", summary="doubled scale")

    # Wait for measure + summarize scripts to complete
    for _ in range(30):
        wait_res = eng.wait_for_change(run_id, seconds=5)
        st = eng.get_status(run_id)
        if st["status"] == "finished":
            break
        if not wait_res["changed"]:
            eng.advance(run_id)
    assert eng.get_status(run_id)["status"] == "finished"

    ds_dir = proj / "collected_pool"
    verification = verify_dataset_integrity(ds_dir)
    assert verification["ok"] is True
    assert verification["checked_records"] == 1

    stats = inspect_dataset_stats(ds_dir)
    assert stats["total_records"] == 1
    assert stats["cas_blobs"] == 1
    assert stats["by_outcome"] == {"completed": 1}

    index_rows = [json.loads(ln) for ln in (ds_dir / "index.jsonl").read_text(encoding="utf-8").splitlines() if ln]
    assert len(index_rows) == 1
    rec = index_rows[0]
    assert rec["revision"] == 2
    assert rec["fields"]["latency_us"] == pytest.approx(27.5)
    assert rec["fields"]["primary_metrics"]["score"] == pytest.approx(1.8)
    assert rec["fidelity"] == {"profile": "quick", "steps": 15}
    assert "verified" in rec["tags"]

    rec_dir = ds_dir / rec["record_dir"]
    assert (rec_dir / "report.md").read_text(encoding="utf-8").startswith("# Finding")
    assert (rec_dir / "code" / "files" / "model.py").read_text(encoding="utf-8") == "SCALE = 2\n"
    assert "+SCALE = 2" in (rec_dir / "code" / "patch.diff").read_text(encoding="utf-8")
    assert (rec_dir / "artifacts" / "model.onnx").is_file()

    # Starting a 2nd run must NOT snapshot collected_pool into Git or fail git status
    git_status = subprocess.run(["git", "status", "--porcelain"], cwd=proj, check=True, capture_output=True, text=True)
    assert git_status.stdout.strip() == ""

    # Protocol fingerprint mismatch must be caught before creating an incompatible run
    with pytest.raises(ValueError, match="protocol_fingerprint"):
        bad_ingestor = DatasetIngestor(
            proj,
            {"dir": "collected_pool", "protocol_fingerprint": {"device": "different_card", "precision": "fp16"}},
        )
        bad_ingestor.ensure_ready()

    # CLI stats & verify commands succeed
    assert cli.main(["dataset", "verify", "--project-dir", str(proj)]) == 0
    assert cli.main(["dataset", "stats", "--project-dir", str(proj), "--json"]) == 0


def test_evoresearch_collects_via_unified_ctx_collect(tmp_path: Path) -> None:
    """Verify EvoResearch archives completed candidates directly into run.dataset via unified collect_records."""
    repo_root = Path(__file__).resolve().parents[1]
    src_example = repo_root / "examples" / "evoresearch"
    proj = tmp_path / "evo_proj"
    shutil.copytree(src_example, proj)
    ds_out = tmp_path / "external_evo_dataset"

    # Enrich the example evaluator to also emit model.onnx and train_curve.jsonl inside --output-dir
    (proj / "evaluator.py").write_text(
        """
import argparse, json, sys
from pathlib import Path
sys.dont_write_bytecode = True
def main():
    from solver import predict
    p = argparse.ArgumentParser()
    p.add_argument("--output-dir", type=Path, required=True)
    out = p.parse_args().output_dir
    out.mkdir(parents=True, exist_ok=True)
    errors = [(predict(x) - x**2) ** 2 for x in range(-2, 3)]
    metrics = {"primary": {"mse": sum(errors) / len(errors)}, "auxiliary": {}}
    (out / "metrics.json").write_text(json.dumps(metrics, allow_nan=False), encoding="utf-8")
    (out / "model.onnx").write_bytes(b"FAKE_ONNX_GRAPH_BYTES")
    (out / "train_curve.jsonl").write_text('{"step": 1, "mse": 0.5}\\n', encoding="utf-8")
if __name__ == "__main__":
    main()
""",
        encoding="utf-8",
    )
    (proj / "grove.yml").write_text(
        yaml.safe_dump(
            {
                "method": "evoresearch",
                "run": {
                    "max_parallel": 2,
                    "workspace": {
                        "protected_paths": ["research.md", "research_spec.json", "baseline", "evaluator.py"]
                    },
                    "dataset": {
                        "dir": str(ds_out),
                        "code": {"mode": "changed_and_patch"},
                        "schema": {
                            "fields": {"primary_metrics": {"type": "object", "required": True}},
                            "artifacts": {
                                "report": {"kind": "text", "target": "report.md", "required": True},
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
                            },
                        },
                    },
                },
            }
        ),
        encoding="utf-8",
    )
    _git_init_and_commit(proj)

    eng = RuntimeEngine(proj)
    run_id = eng.start_or_resume()["run_id"]

    def _drive_scripts() -> dict[str, object]:
        for _ in range(30):
            nxt = eng.next_step(run_id)
            if nxt["dispatch"] or nxt["status"] in ("finished", "attention"):
                return nxt
            eng.wait_for_change(run_id, seconds=5)
        return eng.next_step(run_id)

    # 1. Researcher launches W0001
    nxt = _drive_scripts()
    r_tid = nxt["dispatch"][0]["task_id"]
    r_dir = proj / ".grove" / "runs" / run_id / "tasks" / r_tid
    (r_dir / "decision.json").write_text(
        json.dumps(
            {
                "dispatch": 1,
                "mode": "propose",
                "actions": [
                    {
                        "action": "launch_worker",
                        "parent_worker_id": None,
                        "description": "exact square",
                        "assignment": "Try x*x in solver.py",
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    eng.complete_task(run_id, r_tid, 1, status="ok", summary="launched W0001")

    # 2. Worker implements x**2 and requests review
    nxt = _drive_scripts()
    w_tid = nxt["dispatch"][0]["task_id"]
    wt = proj / ".grove" / "wt" / run_id / w_tid
    (wt / "solver.py").write_text("def predict(x):\n    return x * x\n", encoding="utf-8")
    (proj / ".grove" / "runs" / run_id / "tasks" / w_tid / "decision.json").write_text(
        json.dumps({"dispatch": 1, "action": "request_review"}), encoding="utf-8"
    )
    eng.complete_task(run_id, w_tid, 1, status="ok", summary="implemented x*x")
    commit_sha = subprocess.check_output(
        ["git", "rev-parse", f"refs/grove/{run_id}/{w_tid}"], cwd=proj, text=True
    ).strip()

    # 3. Reviewer approves
    nxt = _drive_scripts()
    rev_tid = nxt["dispatch"][0]["task_id"]
    (proj / ".grove" / "runs" / run_id / "tasks" / rev_tid / "review.json").write_text(
        json.dumps({"dispatch": 1, "commit": commit_sha, "decision": "approved", "findings": "clean"}),
        encoding="utf-8",
    )
    eng.complete_task(run_id, rev_tid, 1, status="ok", summary="approved")

    # 4. Worker triggers formal evaluation
    nxt = _drive_scripts()
    dec_tid = nxt["dispatch"][0]["task_id"]
    (proj / ".grove" / "runs" / run_id / "tasks" / dec_tid / "decision.json").write_text(
        json.dumps({"dispatch": 1, "action": "evaluate"}), encoding="utf-8"
    )
    eng.complete_task(run_id, dec_tid, 1, status="ok", summary="evaluating")

    # 5. Worker completes with scientific report -> archive script runs -> declarative rule collects!
    nxt = _drive_scripts()
    comp_tid = nxt["dispatch"][0]["task_id"]
    (proj / ".grove" / "runs" / run_id / "tasks" / comp_tid / "decision.json").write_text(
        json.dumps(
            {
                "dispatch": 1,
                "action": "complete_worker",
                "status": "completed",
                "report": "# W0001 Report\nHypothesis confirmed: MSE reached 0.0.",
            }
        ),
        encoding="utf-8",
    )
    eng.complete_task(run_id, comp_tid, 1, status="ok", summary="completed W0001")

    # Wait for archive script to finish and wake researcher
    nxt = _drive_scripts()
    assert nxt["dispatch"] and nxt["dispatch"][0]["role"] == "researcher"

    # Verify W0001 was automatically collected into external_evo_dataset with zero EvoResearch modifications!
    ver = verify_dataset_integrity(ds_out)
    assert ver["ok"] is True
    assert ver["checked_records"] == 1
    rows = [json.loads(ln) for ln in (ds_out / "index.jsonl").read_text(encoding="utf-8").splitlines() if ln]
    assert rows[0]["key"] == "W0001"
    assert rows[0]["fields"]["primary_metrics"]["mse"] == pytest.approx(0.0)
    rec_dir = ds_out / rows[0]["record_dir"]
    assert "Hypothesis confirmed" in (rec_dir / "report.md").read_text(encoding="utf-8")
    assert (rec_dir / "code" / "files" / "solver.py").read_text(encoding="utf-8").strip().endswith("return x * x")
    assert (rec_dir / "artifacts" / "model.onnx").read_bytes() == b"FAKE_ONNX_GRAPH_BYTES"
