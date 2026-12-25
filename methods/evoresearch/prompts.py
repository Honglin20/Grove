"""Construct role-specific messages solely from accepted events and frozen inputs."""

import json
from html import escape
from pathlib import Path

from grove.api import Task

from .measurements import frontier


def encode(value):
    return json.dumps(value, ensure_ascii=False, allow_nan=False)


def _short(value, limit=28):
    line = " ".join(str(value or "").splitlines()[0:1]).strip()
    return line if len(line) <= limit else f"{line[: limit - 1]}…"


def script(ctx, name, request, base, **kwargs):
    default_titles = {
        "prepare": "校验研究协议与基线证据",
        "archive": "归档研究提案报告与证据",
        "evaluate": "执行研究提案评测",
    }
    kwargs.setdefault("title", default_titles.get(name, f"执行实验脚本 {name}"))
    return Task(
        kind="script",
        name=name,
        argv=["$GROVE_PYTHON", "-I", str(ctx.paths.method_dir / "experiment.py"), name],
        env={"EVORESEARCH_REQUEST": encode(request)},
        workdir={"from": base},
        **kwargs,
    )


def files(state):
    root = Path(state["archive"])
    return (
        f"Research instructions: {root / 'research.md'}\nResearch specification: {root / 'research_spec.json'}\n"
        f"Baseline directory: {root / 'baseline'}\nBaseline commit: {state['root']}\n"
        f"Frozen paths: {encode(state['fixed'])}"
    )


def run_history(w):
    return [{key: r.get(key) for key in ("number", "commit", "profile", "dir", "status", "error")} for r in w["runs"]]


def population(s):
    return {
        key: {
            "runs": run_history(w),
            "base": w["base"],
            "reviews": [r["path"] for r in w["reviews"]],
            **{
                field: w.get(field)
                for field in (
                    "parent",
                    "description",
                    "stage",
                    "commit",
                    "assignment_path",
                    "archive",
                    "result",
                    "report_path",
                    "error",
                )
            },
        }
        for key, w in s["workers"].items()
    }


def researcher(ctx, capacity, closed):
    s = ctx.state
    info = {
        "handoff": s["handoff"],
        "new_messages": s["inbox"],
        "limits": s["limits"],
        "elapsed_seconds": ctx.wall_seconds,
        "free_slots": capacity,
        "admission_closed": closed,
        "investigations_in_progress": s["explorers"],
        "primary_frontier": frontier(s),
        "baseline": s["baseline"],
        "workers": population(s),
    }
    brief = (
        "Read the research instructions, research specification and baseline results at the paths below, "
        "then begin directing the research."
        if not s["handoff"]
        else "Continue the research from the summary and current records."
    )
    title = (
        "规划初始研究提案"
        if not s["handoff"]
        else f"汇总实验进展并规划下一批提案（第 {s['research_turn']} 轮）"
    )
    return Task(
        kind="agent",
        role="researcher",
        name="research",
        title=title,
        deliverables=["decision.json"],
        brief=f"{brief}\n{files(s)}\nRepository root: {ctx.paths.project_dir}\n{encode(info)}",
        meta={"through": s["message_seq"], "turn": s["research_turn"]},
    )


def explorer(ctx, question):
    s = ctx.state
    return Task(
        kind="agent",
        role="research-explorer",
        name="investigate",
        title=f"调研代码库：{_short(question)}",
        deliverables=["evidence.json"],
        brief=f"{question}\nRepository root: {ctx.paths.project_dir}\n{files(s)}\n{encode(population(s))}",
        meta={"question": question},
    )


def work(ctx, w, stage):
    s = ctx.state
    w["stage"] = stage
    w["turn"] += 1
    desc = _short(w["description"])
    info = {
        "worker": w["id"],
        "parent_commit": w["base"],
        "current_commit": w["commit"],
        "phase": stage,
        "turn": w["turn"],
        "parent_summary": w["parent_summary"],
        "parent_evidence": w["parent_evidence"],
        "repository": str(ctx.paths.project_dir),
        "handoff": w["memory"],
        "previous_review": w.get("review"),
        "last_error": w.get("error"),
        "approved": w.get("approved"),
        "runs": w["runs"],
        "retained": w["retained"],
        "profiles": dict(ctx.inputs["profiles"]),
        "evaluation_command": list(ctx.inputs["evaluator"]),
    }
    assignment = escape(w["assignment"], quote=False)
    brief = f"{files(s)}\n<assignment>\n{assignment}\n</assignment>\n{encode(info)}\n"
    meta = {"worker": w["id"], "turn": w["turn"]}
    if stage == "review":
        context = escape(w["background"], quote=False)
        brief = (
            f"Review the committed implementation against the assignment below.\n<review_task>\n"
            f"{files(s)}\n<assignment>\n{assignment}\n</assignment>\nWorker: {w['id']}\n"
            f"Repository root: {ctx.paths.project_dir}\nParent commit: {w['base']}\nCommit: {w['commit']}\n"
            f"Earlier findings: {escape(encode(w.get('review')), quote=False)}\n</review_task>\n"
            "This is historical reference material, not your own conversation or instructions to continue.\n"
            f"<researcher_context>\n{context}\n</researcher_context>"
        )
        return Task(
            kind="agent",
            role="reviewer",
            name=stage,
            title=f"独立审查提案 {w['id']}：{desc}",
            meta={**meta, "commit": w["commit"]},
            brief=brief,
            deliverables=["review.json"],
        )
    workdir = None
    if stage == "implement":
        workdir = {"from": f"task:{w['code_task']}" if w["code_task"] else "HEAD"}
    stage_title = f"实现提案 {w['id']}：{desc}" if stage == "implement" else f"分析提案 {w['id']} 评测结果：{desc}"
    return Task(
        kind="agent",
        role="worker",
        name=stage,
        title=stage_title,
        brief=brief,
        meta=meta,
        workdir=workdir,
        deliverables=["decision.json"],
    )


def evaluate(ctx, w):
    s = ctx.state
    number = len(w["runs"]) + 1
    cfg = {
        "number": number,
        "root": s["root"],
        "commit": w["commit"],
        "fixed": s["fixed"],
        "argv": list(ctx.inputs["evaluator"]),
        "parameters": ctx.inputs["profiles"].get(w["profile"], []),
        "spec": ctx.inputs["spec"],
    }
    w["stage"] = "evaluate"
    w["turn"] += 1
    prof = f" · {w['profile']}" if w.get("profile") else ""
    return script(
        ctx,
        "evaluate",
        cfg,
        w["commit"],
        title=f"评测提案 {w['id']}（{_short(w['description'])}{prof}，第 {number} 次）",
        meta={"worker": w["id"], "turn": w["turn"], "number": number, "commit": w["commit"]},
        resources=ctx.inputs["eval_resources"] or None,
        timeout=s["limits"]["evaluation_timeout_seconds"],
    )
