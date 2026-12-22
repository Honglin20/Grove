"""Exercise the packaged-style method through actual orders, Git, checks, training and apply."""

import json
import shutil
import subprocess
import time
from pathlib import Path

from grove.runtime.orders import parse_order_header
from grove.runtime.run import RuntimeEngine

EXAMPLE = Path(__file__).resolve().parents[2] / "examples" / "genesis-nas"


def init_repo(tmp_path, research=False):
    project = shutil.copytree(EXAMPLE, tmp_path / "xor", ignore=shutil.ignore_patterns("__pycache__"))
    if research:
        shutil.copyfile(project / "research.yml", project / "grove.yml")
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


def _run(project, agent, resume_phase):
    engine = RuntimeEngine(project)
    rid = engine.start_or_resume()["run_id"]
    deadline = time.monotonic() + 600
    resumed = None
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
            if data["phase"] == resume_phase and data["scope"] == "model" and not resumed:
                engine = RuntimeEngine(project)
                engine.start_or_resume(rid)
                resumed = disp["task_id"]
                break
            if resumed == disp["task_id"]:
                assert header["dispatch"] == 2
            tid = disp["task_id"]
            payload = agent(data, project / ".grove" / "wt" / rid / tid)
            payload["dispatch"] = header["dispatch"]
            (path.parent / "decision.json").write_text(json.dumps(payload), encoding="utf-8")
            assert engine.complete_task(rid, tid, header["dispatch"], status="ok", summary="done")["ok"]
    else:
        raise AssertionError(engine.get_status(rid))
    assert resumed
    return engine, rid


def test_parallel_recursive_integration_training_resume_and_apply(tmp_path):
    project = init_repo(tmp_path)
    engine, rid = _run(project, _agent, "review")
    status = engine.get_status(rid)
    s = status["state"]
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


# Only the agent decisions are scripted. The example trains every version and the
# method selects the winning SHA. The third round checks a short-training false positive.
_HYPOTHESES = {
    1: {"输入中心化": "a-0.5,b-0.5", "加入乘积特征": "a*b,b", "正权重初始化": "[0.5,0.5],-0.2"},
    2: {"差值与和": "abs(a-b),a+b", "加强首项权重": "[0.8,0.0],-0.4", "乘积与和": "a*b,a+b"},
    3: {"去掉求和特征": "abs(a-b),0", "差值与乘积": "abs(a-b),a*b", "减小初始权重": "[0.1,0.0],0.0"},
}


def _research_agent(data, wt):
    phase, round_no = data["phase"], data["round"]
    goals = _HYPOTHESES[round_no]
    if phase == "propose":
        if round_no == 2:
            assert "R1 单项 加入乘积特征" in data["contracts"]["model/CONTEXT.md"]
        if round_no == 3:
            assert "R2 组合" in data["contracts"]["model/CONTEXT.md"]
        return {"action": "propose", "hypotheses": list(goals)}
    if phase == "select":
        a, b, c = data["singles"]
        if round_no == 3:
            return {"action": "skip", "reason": "只对单项做消融"}
        pair = [c, b] if round_no == 1 else [b, a]
        return {"action": "combine", "sources": [x["id"] for x in pair], "reason": "验证特征与初始化的交互"}
    if phase in ("plan", "execute"):
        expr = goals[data["objective"]]
        head = expr.startswith("[")
        scope = "model/head" if head else "model/encoder/features"
        if phase == "plan":
            child = {"role": "executor", "scope": scope, "objective": data["objective"]}
            return {"action": "delegate", "children": [child]}
        assert data["scope"] == scope
        if head:
            (wt / scope / "linear.py").write_text(f"def initial(): return {expr}\n", encoding="utf-8")
        else:
            (wt / scope / "ops.py").write_text(f"def encode(a,b): return {expr}\n", encoding="utf-8")
        return {"action": "submit", "report": data["objective"]}
    assert phase == "review"
    contract = wt / "model/CONTEXT.md"
    original = contract.read_text(encoding="utf-8")
    assert original == data["contracts"]["model/CONTEXT.md"]
    label = "组合" if data.get("combination_sources") else "单项 " + data["objective"]
    contract.write_text(original + f"\nR{round_no} {label}\n", encoding="utf-8")
    return {"action": "accept", "reason": label}


def test_research_three_rounds_resume_promotion_and_apply(tmp_path):
    project = init_repo(tmp_path, research=True)
    engine, rid = _run(project, _research_agent, "select")
    status = engine.get_status(rid)
    s = status["state"]
    base, a, b, c, bc, d, e, f, de, g, h, i = s["history"]
    assert bc["sources"] == [b["id"], c["id"]]
    assert de["sources"] == [d["id"], e["id"]]
    assert bc["probe"]["proxy_score"] < b["probe"]["proxy_score"]
    assert de["probe"]["proxy_score"] > max(x["probe"]["proxy_score"] for x in [d, e, f])
    assert h["probe"]["proxy_score"] > de["probe"]["proxy_score"]
    assert [base["scores"], b["scores"], de["scores"], h["scores"]] == [[0.25, 3], [0.75, 3], [1, 3], [1, 3]]
    assert h["stage"] == "rejected" and s["best"] == de["id"] and status["finish_task_id"] == de["task"]
    directory = project / ".grove" / "runs" / rid
    panels = json.loads((directory / "views.json").read_text(encoding="utf-8"))["panels"]
    tree = next(p["data"] for p in panels if p["id"] == "tree")
    cards = {n["id"]: n for n in tree["nodes"]}
    assert len(cards) == len(s["history"]) and tree["best"] == de["id"]
    assert [lane["id"] for lane in tree["lanes"]] == ["above", "main", "below"]
    assert [key for key, card in cards.items() if card["lane"] == "main"] == [base["id"], b["id"], de["id"]]
    assert cards[bc["id"]]["lane"] == cards[c["id"]]["lane"]
    assert cards[d["id"]]["lane"] == cards[e["id"]]["lane"]
    for main, batch in [(base, [a, b, c, bc]), (b, [d, e, f, de]), (de, [g, h, i])]:
        assert sum(bool(x["train"]) for x in batch) == 1
        for x in batch:
            card = cards[x["id"]]
            assert x["base"] == main["commit"] and card["parent"] == main["id"]
            assert card["insp"] == (x["sources"] or [])
            assert card["ref"]["meta"] == {"experiment": x["id"]}
    assert "比最佳单项 -" in cards[bc["id"]]["summary"]
    assert "比最佳单项 +" in cards[de["id"]]["summary"]
    assert "长训持平" in cards[h["id"]]["badges"]
    assert (directory / "run-page.html").is_file()
    assert "R2 组合" not in (project / "model/CONTEXT.md").read_text(encoding="utf-8")
    engine.apply_task_snapshot(rid, in_place=True)
    assert "abs(a-b),a+b" in (project / "model/encoder/features/ops.py").read_text()
    assert "0.8" in (project / "model/head/linear.py").read_text()
    contract = (project / "model/CONTEXT.md").read_text(encoding="utf-8")
    assert "R1 单项 加入乘积特征" in contract and "R2 组合" in contract and "R3" not in contract
