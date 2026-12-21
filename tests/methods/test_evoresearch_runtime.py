"""Exercise real worktrees, orders, snapshots, subprocesses and delivery with scripted agent replies."""

import hashlib
import importlib
import json
import re
import shutil
import subprocess
import time
from pathlib import Path

import pytest

from grove.runtime.loader import load_method
from grove.runtime.orders import parse_order_header
from grove.runtime.run import RuntimeEngine

EXAMPLE = Path(__file__).resolve().parents[2] / "examples" / "evoresearch"


def _initialize(tmp_path):
    project = shutil.copytree(EXAMPLE, tmp_path / "research")
    for args in (
        ["init", "-q"],
        ["config", "user.name", "Research"],
        ["config", "user.email", "test@example.invalid"],
        ["add", "."],
        ["commit", "-qm", "baseline"],
    ):
        subprocess.run(["git", *args], cwd=project, check=True)
    return project


def _reply(name, step, order, wt):
    if name == "research":
        if not step:
            return "decision", {
                "actions": [
                    {
                        "action": "launch_worker",
                        "parent_worker_id": None,
                        "description": "offset",
                        "assignment": "Use an offset",
                    }
                ]
            }
        assert "Mean error" in order
        return "decision", {"mode": "finish", "recommend": "W0001", "summary": "Better than baseline"}
    if name == "implement":
        if step == 4:
            assert "needs work" in order
            assert "return 1" in (wt / "solver.py").read_text()
        (wt / "solver.py").write_text("def predict(x): return " + ("1" if step == 1 else "2") + "\n")
        return "decision", {"action": "request_review"}
    if name == "review":
        commit = re.search(r"Commit: ([a-f0-9]{40})", order)[1]
        return "review", {
            "commit": commit,
            "decision": "changes_requested" if step == 2 else "approved",
            "findings": "needs work" if step == 2 else "good",
        }
    assert name == "decide"
    if step == 3:
        return "decision", {"action": "revise"}
    if step in (6, 7):
        return "decision", {"action": "evaluate"}
    if step == 8:
        return "decision", {"action": "rollback", "run": 1}
    assert step == 9
    return "decision", {"action": "complete_worker", "status": "completed", "report": "Mean error 2.8"}


def test_review_revision_measure_repeat_rollback_apply(tmp_path):
    project = _initialize(tmp_path)
    engine = RuntimeEngine(project)
    rid = engine.start_or_resume()["run_id"]
    steps = []
    interrupted = None
    deadline = time.monotonic() + 90
    while time.monotonic() < deadline:
        nxt = engine.next_step(rid)
        if nxt.get("finished") or nxt["status"] == "finished":
            break
        assert "attention" not in nxt["status"].lower(), (nxt, engine.get_status(rid))
        if not nxt.get("dispatch"):
            engine.wait_for_change(rid, seconds=1.0)
            continue
        for disp in nxt["dispatch"]:
            tid = disp["task_id"]
            order_path = project / disp["order_path"]
            order = order_path.read_text(encoding="utf-8")
            header = parse_order_header(order)
            name = header["task_name"]
            if len(steps) == 7 and header["dispatch"] == 1:
                # Simulate a host reconnect between measurement and the next Worker decision.
                interrupted = tid
                engine = RuntimeEngine(project)
                engine.start_or_resume(rid)
                continue
            if len(steps) == 7:
                assert tid == interrupted and header["dispatch"] == 2
                assert "handoff 7" in order and "2.8" in order
            wt = project / ".grove" / "wt" / rid / tid
            key, reply = _reply(name, len(steps), order, wt)
            steps.append(name)
            dispatch = header["dispatch"]
            (order_path.parent / f"{key}.json").write_text(
                json.dumps({"dispatch": dispatch, **reply}), encoding="utf-8"
            )
            assert engine.complete_task(rid, tid, dispatch, status="ok", summary=f"handoff {len(steps)}")["ok"]
    else:
        raise AssertionError((steps, nxt, engine.get_status(rid)))
    status = engine.get_status(rid)
    assert len(steps) == 11 and interrupted
    panels = json.loads((engine.run_dir(rid) / "views.json").read_text(encoding="utf-8"))["panels"]
    assert {p["type"] for p in panels} == {"stats", "lineage", "table"}
    state = status["state"]
    w = state["workers"]["W0001"]
    assert state["recommended"] == "W0001"
    assert len(w["reviews"]) == len(w["runs"]) == 2
    result = json.loads((Path(w["archive"]) / "result.json").read_text())
    assert result == {"primary": {"mse": 2.8}, "auxiliary": {}, "selected_runs": [1]}
    assert "return 0" in (project / "solver.py").read_text()
    engine.apply_task_snapshot(rid, in_place=True)
    assert "return 2" in (project / "solver.py").read_text()


def test_baseline_frozen_paths_and_reopen_evidence(tmp_path, monkeypatch):
    project = _initialize(tmp_path)
    loaded = load_method(project, "evoresearch")
    runner = importlib.import_module(loaded.method_cls.__module__.rsplit(".", 1)[0] + ".experiment")
    config = loaded.validate_inputs({})
    monkeypatch.chdir(project)
    baseline = project / "baseline" / "result.json"
    original = baseline.read_bytes()
    baseline.write_bytes(original.replace(b"6.8", b"6.9"))
    with pytest.raises(ValueError, match="Baseline does not match"):
        runner.prepare(config, tmp_path)
    baseline.write_bytes(original)
    ready = runner.prepare(config, tmp_path)
    root = ready["root"]
    task = tmp_path / "evaluation"
    task.mkdir()
    opts = {
        "commit": root,
        "root": root,
        "number": 1,
        "argv": config["evaluator"],
        "spec": config["spec"],
        "fixed": ready["fixed"],
    }
    measurement = runner.evaluate(opts, task)
    metrics = json.loads(measurement["measurement"])
    assert metrics == json.loads((project / "baseline" / "run-1" / "metrics.json").read_text(encoding="utf-8"))
    (task / "run-1" / "metrics.json").write_text('{"primary":{"mse":0},"auxiliary":{}}')
    decision = tmp_path / "decision.json"
    decision.write_text('{"report":"ok"}')
    with pytest.raises(ValueError, match="Evidence changed"):
        runner.archive(
            {
                "decision": str(decision),
                "status": "completed",
                "report_digest": hashlib.sha256(b"ok").hexdigest(),
                "runs": [[1, str(task), runner.digest(metrics)]],
            },
            tmp_path,
        )
    (project / "evaluator.py").write_text("raise RuntimeError")
    subprocess.run(["git", "commit", "-qam", "change scoring"], cwd=project, check=True)
    head = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=project, text=True).strip()
    with pytest.raises(ValueError, match="Frozen files"):
        runner.evaluate({**opts, "number": 2, "commit": head}, task)


def _propose(*directions, parent=None):
    return {
        "actions": [
            {"action": "launch_worker", "description": desc, "assignment": "test " + desc, "parent_worker_id": parent}
            for desc in directions
        ]
    }


def _deliver(engine, rid, path, reply, summary):
    header = parse_order_header(path.read_text(encoding="utf-8"))
    name = "review.json" if header["role"] == "reviewer" else "decision.json"
    payload = {"dispatch": header["dispatch"], **reply}
    (path.parent / name).write_text(json.dumps(payload), encoding="utf-8")
    assert engine.complete_task(rid, header["task_id"], header["dispatch"], status="ok", summary=summary)["ok"]


def test_completed_parent_survives_worktree_cleanup_while_sibling_remains_busy(tmp_path):
    project = _initialize(tmp_path)
    engine = RuntimeEngine(project)
    rid = engine.start_or_resume()["run_id"]
    parked = None
    original = None
    inherited = False
    deadline = time.monotonic() + 100
    while time.monotonic() < deadline:
        nxt = engine.next_step(rid)
        if nxt["status"] == "finished":
            break
        assert nxt["status"] == "running", nxt
        if not nxt.get("dispatch"):
            engine.wait_for_change(rid, seconds=1)
            continue
        for disp in nxt["dispatch"]:
            path = project / disp["order_path"]
            order = path.read_text(encoding="utf-8")
            task = parse_order_header(order)["task_name"]
            worktree = project / ".grove" / "wt" / rid / disp["task_id"]
            if task == "research":
                if not original:
                    reply = _propose("offset", "parallel")
                elif not inherited:
                    assert parked and "measured offset" in order
                    if original.exists():
                        assert original.resolve().is_relative_to(project.resolve() / ".grove" / "wt" / rid)
                        subprocess.run(["git", "worktree", "remove", str(original)], cwd=project, check=True)
                    reply = _propose("ablation", parent="W0001")
                elif order.count('"stage": "abandoned"') == 2:
                    reply = {"mode": "finish", "recommend": "W0001", "summary": "offset"}
                else:
                    reply = {"mode": "wait"}
            elif task == "implement":
                if "test parallel" in order:
                    parked = path
                    continue
                if "test ablation" in order:
                    assert parked and not original.exists()
                    assert "measured offset" in order and "return 2" in (worktree / "solver.py").read_text()
                    inherited = True
                    reply = {"action": "complete_worker", "status": "abandoned", "report": "out of scope"}
                    _deliver(engine, rid, parked, reply, "parked worker ends")
                else:
                    original = worktree
                    (worktree / "solver.py").write_text("def predict(x): return 2\n", encoding="utf-8")
                    reply = {"action": "request_review"}
            elif task == "review":
                reply = {
                    "commit": re.search(r"Commit: ([a-f0-9]{40})", order)[1],
                    "decision": "approved",
                    "findings": "valid",
                }
            else:
                assert task == "decide"
                reply = (
                    {"action": "complete_worker", "status": "completed", "report": "measured offset"}
                    if '"status": "succeeded"' in order
                    else {"action": "evaluate"}
                )
            _deliver(engine, rid, path, reply, "test handoff")
    else:
        raise AssertionError(engine.get_status(rid))
    assert inherited
    assert engine.get_status(rid)["state"]["recommended"] == "W0001"
