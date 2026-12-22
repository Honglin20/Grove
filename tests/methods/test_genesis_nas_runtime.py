"""Exercise the packaged-style method through actual orders, Git, checks, training and apply."""

import json
import shutil
import subprocess
import time
from pathlib import Path

from grove.runtime.orders import parse_order_header
from grove.runtime.run import RuntimeEngine

EXAMPLE = Path(__file__).resolve().parents[2] / "examples" / "genesis-nas"


def init_repo(tmp_path):
    project = shutil.copytree(EXAMPLE, tmp_path / "xor", ignore=shutil.ignore_patterns("__pycache__"))
    for args in (
        ["init", "-q"],
        ["config", "user.name", "Genesis"],
        ["config", "user.email", "test@example.invalid"],
        ["add", "."],
        ["commit", "-qm", "baseline"],
    ):
        subprocess.run(["git", *args], cwd=project, check=True)
    return project


def _agent(data, wt):
    phase = data["phase"]
    scope = data["scope"]
    if data["round"] == 2:
        assert phase == "plan" and "keep width two" in data["contracts"]["model/CONTEXT.md"]
        assert data["frontier"][0]["scores"] == [1.0, 3]
        return {"action": "reject", "reason": "Preserve the measured parent"}
    if phase == "investigate":
        return {"findings": "features are linear"}
    if phase == "plan" and scope == "model":
        if not data["investigation"]:
            return {"action": "investigate", "question": "Find the bottleneck"}
        assert data["investigation"] == "features are linear"
        return {
            "action": "delegate",
            "children": [
                {"role": "manager", "scope": "model/encoder", "objective": "nonlinear feature"},
                {"role": "executor", "scope": "model/head", "objective": "adjust initialization"},
            ],
        }
    if phase == "plan":
        assert scope == "model/encoder"
        return {
            "action": "delegate",
            "children": [
                {"role": "executor", "scope": "model/encoder/features", "objective": "implement nonlinearity"}
            ],
        }
    if phase == "execute":
        if scope == "model/head":
            (wt / scope / "linear.py").write_text("def initial(): return [0.1,0.1],0.0\n", encoding="utf-8")
        else:
            assert "model/encoder/CONTEXT.md" in data["contracts"]
            assert "model/head/CONTEXT.md" not in data["contracts"]
            (wt / scope / "ops.py").write_text("def encode(a,b): return abs(a-b),a+b\n", encoding="utf-8")
        return {"action": "submit", "report": "updated " + scope}
    assert phase == "review" and data["check"]["ok"]
    assert "abs(a-b)" in (wt / "model/encoder/features/ops.py").read_text()
    if scope == "model":
        assert len(data["children"]) == 2
        assert "0.1" in (wt / "model/head/linear.py").read_text()
        contract = wt / scope / "CONTEXT.md"
        contract.write_text(contract.read_text(encoding="utf-8") + "\nkeep width two\n", encoding="utf-8")
    return {"action": "accept", "reason": "contracts compatible"}


def test_parallel_recursive_integration_training_resume_and_apply(tmp_path):
    project = init_repo(tmp_path)
    engine = RuntimeEngine(project)
    rid = engine.start_or_resume()["run_id"]
    deadline = time.monotonic() + 180
    resumed = False
    while time.monotonic() < deadline:
        result = engine.next_step(rid)
        if result["status"] == "finished":
            break
        assert result["status"] == "running", result
        if not result.get("dispatch"):
            engine.wait_for_change(rid, seconds=1)
            continue
        for disp in result["dispatch"]:
            path = project / disp["order_path"]
            order = path.read_text(encoding="utf-8")
            header = parse_order_header(order)
            data = json.loads(next(line for line in order.splitlines() if line.startswith('{"node":')))
            if data["phase"] == "review" and data["scope"] == "model" and not resumed:
                engine = RuntimeEngine(project)
                engine.start_or_resume(rid)
                resumed = True
                break
            if resumed and data["phase"] == "review":
                assert header["dispatch"] == 2
            tid = disp["task_id"]
            payload = _agent(data, project / ".grove" / "wt" / rid / tid)
            payload["dispatch"] = header["dispatch"]
            (path.parent / "decision.json").write_text(json.dumps(payload), encoding="utf-8")
            assert engine.complete_task(rid, tid, header["dispatch"], status="ok", summary="done")["ok"]
    else:
        raise AssertionError(engine.get_status(rid))
    status = engine.get_status(rid)
    s = status["state"]
    assert resumed, s["history"]
    assert [h["stage"] for h in s["history"]] == ["accepted", "accepted", "rejected"]
    assert s["history"][0]["scores"][0] < 1
    assert s["history"][1]["scores"] == [1, 3]
    assert s["history"][2]["base"] == s["history"][1]["commit"]
    assert s["front"][0]["task"] == status["finish_task_id"]
    assert [e["stage"] for e in s["nodes"][s["best"]]["evidence"]].count("compose") == 1
    assert "abs(a-b)" not in (project / "model/encoder/features/ops.py").read_text()
    engine.apply_task_snapshot(rid, in_place=True)
    assert "abs(a-b)" in (project / "model/encoder/features/ops.py").read_text()
    assert "0.1" in (project / "model/head/linear.py").read_text()
    assert "keep width two" in (project / "model/CONTEXT.md").read_text()
