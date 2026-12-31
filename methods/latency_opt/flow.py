"""Asynchronous open research. Agents choose all proposals, the project measures them."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from grove.api import (
    Action,
    Attention,
    ContextProtocol,
    Event,
    Finish,
    Method,
    Note,
    Resumed,
    Started,
    Task,
    TaskDone,
    TaskFailed,
)

from .objective import checkpoint, read_metrics, record
from .panels import panels


def _start(ctx: ContextProtocol) -> None:
    cfg = ctx.inputs
    if not 0 <= cfg["latency_reduction"] < 1:
        raise ValueError("latency_reduction must be in [0, 1)")
    if cfg["max_concurrent_explorers"] < 1 or cfg["max_candidates"] < 0:
        raise ValueError("Need positive max_concurrent_explorers and nonnegative max_candidates")
    if not cfg["evaluator"] or not all(isinstance(x, str) and x for x in cfg["evaluator"]):
        raise ValueError("evaluator must be a nonempty argv")
    path = Path(cfg["evaluator_path"])
    if not path.parts or path.anchor or ".." in path.parts:
        raise ValueError("evaluator_path must identify a project-relative file or directory")
    if cfg["accuracy_metric"] == cfg["latency_metric"] or not all(
        cfg[k].strip() for k in ("accuracy_metric", "latency_metric")
    ):
        raise ValueError("Choose two distinct nonempty metric keys")
    root = {"id": "M000", "parent": None, "idea": cfg["baseline"] or "原始算法", "status": "formal", "gen": 0}
    ctx.state.clear()
    ctx.state.update(
        candidates={"M000": root},
        direction=cfg["accuracy_direction"],
        best=None,
        target=None,
        history=[],
        front=[],
        notes=[],
        reviews=[],
        plans=[],
        queue=["M000"],
        measuring=None,
        scouting=False,
        scout=None,
        planning=False,
        reviewing=False,
        closing=None,
    )


def _slots(ctx: ContextProtocol) -> int:
    rows = ctx.state["candidates"]
    capacity = ctx.inputs["max_concurrent_explorers"] - sum(
        r["status"] in ("exploring", "formal", "confirm") for r in rows.values()
    )
    limit = ctx.inputs["max_candidates"]
    return min(capacity, limit - (len(rows) - 1)) if limit else capacity


def _order(ctx: ContextProtocol, role: str, title: str, details: str, deliverable: str, **kwargs: Any) -> Task:
    cfg = ctx.inputs
    s = ctx.state
    return Task(
        kind="agent",
        role=role,
        name=role,
        title=title,
        deliverables=[deliverable],
        brief=(
            f"{cfg['goal']}\n"
            f"Minimize end-to-end {cfg['latency_metric']}. {cfg['accuracy_metric']} "
            f"({s['direction']}) must match or beat M000. Current best: {s['best']}. "
            f"User latency target: {s['target']}.\n"
            f"Project: {ctx.paths.project_dir}. Original entry: {cfg['baseline']}. "
            f"Optional references: {list(cfg['references'])}. Evaluator: {list(cfg['evaluator'])}.\n"
            f"Read the live research archive as needed: {ctx.paths.work_dir / 'ledger.json'}. "
            f"User notes: {s['notes']}\n{details}\nWrite {deliverable} in the task directory."
        ),
        **kwargs,
    )


def _explore(ctx: ContextProtocol, proposal: dict) -> Task:
    rows = ctx.state["candidates"]
    parent = rows[proposal.get("parent", "M000")]
    cid = f"C{len(rows):03d}"
    idea = proposal["idea"].strip()
    rows[cid] = {"id": cid, "parent": parent["id"], "idea": idea, "status": "exploring", "gen": parent["gen"] + 1}
    source = parent.get("code_task")
    return _order(
        ctx,
        "explorer",
        f"{cid} · {idea}",
        f"Your candidate is {cid}, starting from {parent['id']}. Suggestion: {idea}\n"
        "You may change course, combine any historical solutions by SHA, or start over.",
        "research.md",
        meta={"cand": cid},
        workdir={"from": f"task:{source}", "parents": [source]} if source else {"from": "HEAD"},
    )


def _plan(ctx: ContextProtocol, event: TaskDone) -> list[Task]:
    s = ctx.state
    plan = event.json("decision.json")
    if not isinstance(plan, dict) or not isinstance(plan.get("proposals", []), list):
        raise ValueError("Expected decision.json with a proposals array")
    proposals = plan.get("proposals", [])
    if len(proposals) > _slots(ctx):
        raise ValueError("More proposals than available slots")
    for item in proposals:
        if not isinstance(item, dict) or not isinstance(item.get("idea"), str) or not item["idea"].strip():
            raise ValueError("Each proposal requires an idea")
        pid = item.get("parent", "M000")
        if pid != "M000" and not (isinstance(pid, str) and s["candidates"].get(pid, {}).get("code_task")):
            raise ValueError(f"No snapshot for {pid!r}. See ledger.json")
    s["plans"].append(str(event.task.dir / "decision.json"))
    tasks = [_explore(ctx, p) for p in proposals]
    question = plan.get("review")
    if isinstance(question, str) and question.strip() and not s["reviewing"]:
        s["reviewing"] = True
        tasks.append(_order(ctx, "critic", "独立复盘", question, "review.md"))
    return tasks


def _measure(ctx: ContextProtocol) -> Task:
    s = ctx.state
    cid = s["queue"].pop(0)
    s["measuring"] = cid
    row = s["candidates"][cid]
    stage = row["status"]
    command = [
        arg.replace("{output_dir}", "$GROVE_TASK_DIR").replace("{stage}", stage) for arg in ctx.inputs["evaluator"]
    ]
    return Task(
        kind="script",
        name=stage,
        title=f"{cid} · " + ("复测" if stage == "confirm" else "正式评测"),
        argv=command,
        workdir={"from": "HEAD" if cid == "M000" else f"task:{row['code_task']}"},
        env={"LATENCY_STAGE": stage},
        resources=ctx.inputs["eval_resources"],
        meta={"cand": cid},
    )


def _measured(ctx: ContextProtocol, event: TaskDone | TaskFailed) -> None:
    s = ctx.state
    cid = event.task.meta["cand"]
    row = s["candidates"][cid]
    stage = event.task.name
    s["measuring"] = None
    row[stage + "_task"] = event.task.id
    try:
        if isinstance(event, TaskFailed):
            raise ValueError(str(event.error))
        reading = read_metrics(ctx.inputs, event.output_json)
    except (ValueError, OverflowError) as error:
        row["error"] = f"{event.task.id}: {error}"
        if cid == "M000":
            s["queue"].insert(0, cid)
            raise ValueError(f"Baseline {stage}: {error}. Check the evaluator and resume to retry.") from error
        row["status"] = "failed"
        checkpoint(s, row)
        return
    row.pop("error", None)
    record(s, row, stage, reading, ctx.inputs["latency_reduction"])
    if s["best"] and s["best"]["id"] == cid:
        ctx.headline(f"{cid} · {ctx.inputs['latency_metric']} = {row['latency']:.8g}", notify=True)


def _explored(ctx: ContextProtocol, event: TaskDone | TaskFailed) -> None:
    s = ctx.state
    cid = event.task.meta["cand"]
    row = s["candidates"][cid]
    row["explorer_task"] = event.task.id
    if isinstance(event, TaskFailed):
        row.update(status="failed", error=str(event.error))
    else:
        row.update(research=str(event.task.dir / "research.md"), summary=event.summary)
        # A fresh script worktree is checked against the *candidate* commit by Grove.
        # Also check its parent diff so the evaluator cannot change across generations.
        if not event.commit:
            row.update(status="failed", error="Missing code snapshot")
        elif any(Path(f).is_relative_to(ctx.inputs["evaluator_path"]) for f in event.commit.changed_files):
            row.update(status="failed", error="Candidate changed the protected evaluator")
        else:
            row.update(code_task=event.task.id, sha=event.commit.head_commit)
            if "[abandon]" in event.summary.lower():
                row["status"] = "abandoned"
            else:
                row["status"] = "formal"
                s["queue"].append(cid)
                return
    checkpoint(s, row)


def _completed(ctx: ContextProtocol, event: TaskDone | TaskFailed) -> list[Task]:
    s = ctx.state
    role = event.task.name
    if role in ("formal", "confirm"):
        _measured(ctx, event)
    elif role == "explorer":
        _explored(ctx, event)
    elif role == "critic":
        s["reviewing"] = False
        if isinstance(event, TaskFailed):
            s["reviews"].append({"error": str(event.error)})
        else:
            s["reviews"].append({"report": str(event.task.dir / "review.md"), "summary": event.summary})
    elif role == "scout":
        s["scouting"] = False
        if isinstance(event, TaskFailed):
            raise ValueError(f"Scout failed: {event.error}")
        s["scout"] = str(event.task.dir / "scout.md")
    elif role == "researcher":
        s["planning"] = False
        if not s["closing"]:
            if isinstance(event, TaskFailed):
                raise ValueError(f"Researcher failed: {event.error}")
            return _plan(ctx, event)
    return []


def _finish(ctx: ContextProtocol) -> Finish:
    s = ctx.state
    best = s["best"]
    winner = s["candidates"][best["id"]]
    reason = s["closing"]
    result = {"target": "目标达成", "budget": "候选预算用尽", "user": "用户收尾"}[reason]
    if reason != "target" and s["target"] is not None:
        result += "，未达目标"
    if winner["id"] == "M000":
        result += "，保留原始算法"
    return Finish(
        "budget_spent" if reason == "budget" else "completed",
        summary=f"{result} · {winner['id']} · {ctx.inputs['latency_metric']} = {best['latency']:.8g}",
        task_id=winner.get("code_task"),
    )


def _schedule(ctx: ContextProtocol, tasks: list[Task], *, planned: bool) -> list[Action]:
    s = ctx.state
    actions: list[Action] = list(tasks)
    if s["queue"] and not s["measuring"]:
        actions.append(_measure(ctx))
    if not s["best"]:
        return actions
    limit = ctx.inputs["max_candidates"]
    if limit and len(s["candidates"]) - 1 >= limit and not s["closing"]:
        s["closing"] = "budget"
    active = any(r["status"] in ("exploring", "formal", "confirm") for r in s["candidates"].values())
    if s["closing"]:
        if not (active or s["scouting"] or s["planning"] or s["reviewing"]):
            return [_finish(ctx)]
    elif not s["scout"]:
        if not s["scouting"]:
            s["scouting"] = True
            actions.append(_order(ctx, "scout", "了解任务、基线与参考资料", "Inspect the project.", "scout.md"))
    elif not s["planning"] and _slots(ctx) > 0:
        if planned and (active or s["reviewing"]):
            return actions
        s["planning"] = True
        actions.append(
            _order(
                ctx,
                "researcher",
                "自主选择下一批实验",
                f"Available candidate slots: {_slots(ctx)}. Review in flight: {s['reviewing']}. "
                f"Scout: {s['scout']}. Latest reviews: {s['reviews'][-1:]}. "
                f"Feedback: {s.pop('feedback', '')}",
                "decision.json",
            )
        )
    return actions


def _publish(ctx: ContextProtocol) -> None:
    path = ctx.paths.work_dir / "ledger.json"
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(ctx.state, ensure_ascii=False, indent=2, allow_nan=False), encoding="utf-8")
    tmp.replace(path)
    ctx.publish(panels(ctx))


class LatencyOpt(Method):
    protected_path_inputs = ("evaluator_path",)

    def on_event(self, ctx: ContextProtocol, event: Event) -> list[Action]:
        tasks = []
        planned = False
        if isinstance(event, Started):
            _start(ctx)
        elif isinstance(event, Note):
            if "[finish]" in event.text.lower():
                ctx.state["closing"] = ctx.state["closing"] or "user"
            else:
                ctx.state["notes"].append(event.text)
        elif isinstance(event, (TaskDone, TaskFailed)):
            planned = event.task.name == "researcher"
            try:
                tasks = _completed(ctx, event)
            except ValueError as error:
                if planned and isinstance(event, TaskDone):
                    ctx.state["feedback"] = str(error)
                    planned = False
                else:
                    _publish(ctx)
                    return [Attention(str(error))]
        elif not isinstance(event, Resumed):
            return []
        actions = _schedule(ctx, tasks, planned=planned)
        _publish(ctx)
        return actions
