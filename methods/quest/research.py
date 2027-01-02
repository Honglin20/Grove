"""Candidate admission and evidence summaries for Quest's decision makers."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from grove.api import ContextProtocol, Event, Resumed, Task, TaskDone, TaskFailed


def has_experiment(s: dict, cand: dict, event: TaskDone, handoff: Mapping) -> bool:
    if event.commit and event.commit.changed_files:
        return True
    # Identical code can still run a different training experiment on an admitted mechanism.
    base = cand if cand.get("mechanism") else s["candidates"][cand["parent"]]
    return bool(base.get("mechanism") and handoff.get("mode") == "train" and handoff.get("train_cmd"))


def review(ctx: ContextProtocol, cand: dict, event: TaskDone, handoff: dict) -> Task:
    s, cid, commit = ctx.state, cand["id"], event.commit
    assert commit is not None
    s["verifying"][cid] = {
        "sha": commit.head_commit,
        "task": event.task.id,
        "handoff": handoff,
        "training_only": not commit.changed_files,
    }
    cand["status"] = "verifying"
    parent = s["candidates"][cand["parent"]]
    return Task(
        kind="agent",
        role="verifier",
        name="verify_direction",
        title=f"核验研究机制 · {cid}",
        deliverables=["direction.json"],
        meta={"cand": cid, "sha": commit.head_commit, "hidden_test_paths": s["contract"]["hidden_test_paths"]},
        brief=(
            f"核验 {cid} 的实际解法。项目 {ctx.paths.project_dir}，"
            f"比对 git diff {commit.base_commit} {commit.head_commit} "
            f"和 M000 ({s['candidates']['M000']['sha'] or 'HEAD'})。"
            f"父代 {parent['id']}，机制 {parent.get('mechanism')}。研究依据 {event.task.dir / 'research.md'}。"
            f"若为返修，须维持原机制 {cand.get('mechanism')} 与原结论 {cand.get('admission')}。"
            f"在 {ctx.paths.work_dir / 'ledger.json'} 核对已有机制与在审提案，核实核心计算路径。"
            "若只有训练命令变化，核对在审 handoff 的实验差异，只允许沿用已核验机制。"
            f"严禁访问隐藏数据 {s['contract']['hidden_test_paths']}。"
            "只认可替代原解法的新机制，或已核验路线上的实质迭代。基线调参、换名、注释及重复提交均退回。"
            "写 direction.json，decision 为 new、deepen 或 reject，mechanism 为稳定机制名，"
            "evidence 写具体代码位置、依据与可区分的实验。待启动的实验可用推导和检验设计说明依据，"
            "不得因耗时、尚无实测分或分数落后而退回。"
        ),
    )


def verdict(s: dict, cand: dict, event: TaskDone | TaskFailed, *, training_only: bool) -> str:
    """Return a rejection reason or attach the independently reviewed mechanism."""
    if isinstance(event, TaskFailed):
        return f"核验失败 {event.error}"
    data = event.json("direction.json")
    if not isinstance(data, dict) or not all(
        isinstance(data.get(k), str) and data[k].strip() for k in ("decision", "evidence")
    ):
        return "缺少有效的核验结论或证据"
    decision, evidence = data["decision"], data["evidence"].strip()
    if decision == "reject":
        return evidence
    key = data.get("mechanism")
    if not isinstance(key, str) or not key.strip():
        return "核验未指定机制"
    return _admit(s, cand, decision, " ".join(key.casefold().split()), evidence, training_only=training_only)


def _admit(s: dict, cand: dict, decision: str, key: str, evidence: str, *, training_only: bool) -> str:
    if cand.get("mechanism"):
        if (key, decision) != (cand["mechanism"], cand["admission"]):
            return "返修不得改变已核验机制或谱系，请另开候选"
        cand["review_evidence"] = evidence
        return ""
    if decision == "deepen":
        parent = s["candidates"][cand["parent"]]
        if not parent.get("mechanism") or parent["mechanism"] != key:
            return "只能深化已核验父代的机制，禁止直接微调 M000"
    elif decision == "new" and not training_only:
        match = next((c for c in s["candidates"].values() if c.get("mechanism") == key and c is not cand), None)
        if match:
            return f"机制重复，若需继续请从 {match['id']} 提出验证实验"
        cand.update(branch=cand["id"], gen=1)
    else:
        return "未知核验结论"
    cand.update(mechanism=key, admission=decision, review_evidence=evidence)
    return ""


def branches(s: dict) -> dict:
    out: dict[str, Any] = {}
    for c in s["candidates"].values():
        if not c.get("mechanism"):
            continue
        b = out.setdefault(c["branch"], {"mechanism": c["mechanism"], "depth": 0, "measurements": [], "active": []})
        b["depth"] = max(b["depth"], c["gen"])
        if c["valid_metric"] is not None:
            b["measurements"].append([c["id"], c["gen"], c["valid_metric"]])
        if c["status"] in ("training", "evaluating"):
            b["active"].append(c["id"])
        b["latest"] = c["error"] or c["summary"]
    return out


def planning_context(s: dict) -> str:
    routes = branches(s)
    shallow = [k for k, b in routes.items() if not b["active"] and len(b["measurements"]) <= 1]
    rejected = [(k, c["error"]) for k, c in s["candidates"].items() if c["status"] == "rejected"]
    return (
        f"已核验机制 {len(routes)} 条，在审 {list(s['verifying'])}，尚未充分迭代 {shallow[-12:]}。"
        f"最近退回 {rejected[-3:]}。查 ledger.json 的 branches 查看实测轨迹和失败线索。"
        "同时考虑未尝试的独立机制、慢热路线的下一次可证伪实验和优势路线的深化。"
        "按证据分配资源，禁止仅在 M000 上调参。单次落后不能判定机制无效。"
    )


def record_load(ctx: ContextProtocol, event: Event, free: int) -> None:
    """Integrate assigned and available slot-seconds over the search window only."""
    s, now = ctx.state, ctx.wall_seconds
    elapsed = max(0, now - s.get("last_search_wall", now))
    s["last_search_wall"] = now
    load = s.setdefault("load", {"idle_slot_s": 0, "assigned_slot_s": 0, "jobs": {}})
    if not s["closing"] and not isinstance(event, Resumed):
        load["idle_slot_s"] += free * elapsed
        load["assigned_slot_s"] += len(s["exploring"]) * elapsed
    if isinstance(event, (TaskDone, TaskFailed)) and event.task.name in (
        "train",
        "eval",
        "explore",
        "verify_direction",
    ):
        t = event.task
        job = load["jobs"].setdefault(t.name, {"count": 0, "queued_s": 0, "running_s": 0})
        job["count"] += 1
        job["running_s"] += event.duration
        if t.started_at is not None and t.created_at is not None:
            job["queued_s"] += max(0, t.started_at - t.created_at)
