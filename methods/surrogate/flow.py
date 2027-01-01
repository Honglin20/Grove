"""Open search for a fast predictor or offline simulator that ranks like a slow simulator.

Agents choose every technical route. ``flow.py`` only routes work, keeps the
ledger, runs the protected scorer and the slow simulator as managed jobs, and
keeps the search divergent: a portfolio of model families, a share of work off
the champion's branch, and an independent review when the champion stalls.
"""

from __future__ import annotations

import json
import math
import sys
from collections.abc import Mapping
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
    thaw_json_value,
)

from .metrics import DEFAULT_WEIGHTS
from .panels import panels

INTEL = {
    "scout": ("了解数据、标签与评测契约", "scout.md"),
    "sim_analyst": ("解剖慢仿真器并规划高效补仿真", "sim_anatomy.md"),
    "surveyor": ("调研代理模型与离线仿真的公开方法", "survey.md"),
}
_SIM_JOBS = "sim_jobs.json"


# ---------------------------------------------------------------- setup


def _start(ctx: ContextProtocol) -> None:
    cfg = ctx.inputs
    if cfg["max_concurrent_explorers"] < 1 or cfg["max_candidates"] < 0:
        raise ValueError("Need positive max_concurrent_explorers and nonnegative max_candidates")
    if cfg["max_concurrent_evals"] < 1 or cfg["max_concurrent_sims"] < 0:
        raise ValueError("Need max_concurrent_evals >= 1 and max_concurrent_sims >= 0")
    if not cfg["evaluator"] or not all(isinstance(x, str) and x for x in cfg["evaluator"]):
        raise ValueError("evaluator must be a nonempty argv")
    path = Path(cfg["evaluator_path"])
    if not path.parts or path.anchor or ".." in path.parts:
        raise ValueError("evaluator_path must identify a project-relative file or directory")
    if not cfg["targets"] or not all(isinstance(t, str) and t.strip() for t in cfg["targets"]):
        raise ValueError("targets must list at least one simulator output column")
    if not 0 <= cfg["min_divergent_share"] <= 1:
        raise ValueError("min_divergent_share must be in [0, 1]")
    if cfg["stagnation_window"] < 1 or cfg["min_families"] < 1:
        raise ValueError("stagnation_window and min_families must be positive")
    weights = cfg["score_weights"] or DEFAULT_WEIGHTS
    if not all(type(v) in (int, float) and math.isfinite(v) for v in weights.values()):
        raise ValueError("score_weights must map metric names to finite numbers")
    (ctx.paths.work_dir / "findings").mkdir(exist_ok=True)
    root = {"id": "M000", "parent": None, "idea": "运行起始快照", "family": "baseline", "status": "idle", "gen": 0}
    ctx.state.clear()
    ctx.state.update(
        candidates={"M000": root},
        best=None,
        history=[],
        portfolio={},
        exploring=[],
        queue=["M000"] if cfg["measure_baseline"] else [],
        evaluating=[],
        sims={},
        sim_queue=[],
        sim_running=[],
        intel={role: {"status": "pending"} for role in INTEL},
        notes=[],
        reviews=[],
        plans=[],
        questions=[],
        journal=[],
        planning=False,
        replan=False,
        reviewing=False,
        review_after=0,
        measured=0,
        since_best=0,
        stalled=False,
        closing=None,
        reporting=False,
        report=None,
    )
    if cfg["measure_baseline"]:
        root["status"] = "queued"


# ---------------------------------------------------------------- briefs


def _objective(ctx: ContextProtocol) -> str:
    cfg = ctx.inputs
    weights = cfg["score_weights"] or DEFAULT_WEIGHTS
    terms = " + ".join(f"{w:g}·{k}" for k, w in weights.items())
    return (
        f"Objective: maximize the official score on split '{cfg['select_split']}' "
        f"(reported on '{cfg['report_split']}'). Score per target = {terms}, "
        f"averaged over targets {list(cfg['targets'])}. "
        "Ranking agreement with the simulator matters most: global rank over all scoring units first, "
        "then rank inside every case, the worst cases and every algorithm. Absolute accuracy is secondary. "
        "Any technique is welcome: white-box rules, reduced-fidelity simulation, learned world models, "
        "tabular learners, ranking losses, hybrids, ensembles."
    )


def _trial_command(ctx: ContextProtocol) -> str:
    cfg = ctx.inputs
    parts = [sys.executable, str(ctx.paths.method_dir / "scripts" / "score.py"), "--predictions", "<csv>"]
    parts += ["--targets", ",".join(cfg["targets"])]
    if cfg["unit_keys"]:
        parts += ["--unit-keys", ",".join(cfg["unit_keys"])]
    if cfg["score_weights"]:
        parts += ["--weights", "'" + json.dumps(cfg["score_weights"]) + "'"]
    if cfg["target_better"]:
        parts += ["--target-better", "'" + json.dumps(cfg["target_better"]) + "'"]
    return " ".join(parts)


def _order(ctx: ContextProtocol, role: str, title: str, details: str, deliverable: str, **kwargs: Any) -> Task:
    cfg = ctx.inputs
    s = ctx.state
    work = ctx.paths.work_dir
    reports = {r: v.get("report") for r, v in s["intel"].items() if v.get("report")}
    return Task(
        kind="agent",
        role=role,
        name=role,
        title=title,
        deliverables=[deliverable],
        brief=(
            f"{cfg['goal']}\n{_objective(ctx)}\n"
            f"Current champion: {s['best']}.\n"
            f"Project: {ctx.paths.project_dir}. Data notes: {cfg['data_notes'] or '(none, see project)'}.\n"
            f"Slow simulator: {cfg['sim_dir'] or '(see project)'}. Simulator notes: {cfg['sim_notes'] or '(none)'}. "
            f"Cases reserved for official scoring, never simulate or inspect them: {list(cfg['holdout_cases'])}.\n"
            f"Slow simulator jobs (unlimited but slow, run detached after you hand off): optional {_SIM_JOBS} in your "
            'task directory, {"jobs": [{"argv": [...], "cases": [...], "purpose": "...", '
            '"snapshot": "M000 or a candidate"}]}. '
            "Each job runs in a fresh checkout of the snapshot; {out_dir} in argv becomes a persistent data directory "
            "listed under 'sims' in the ledger when done.\n"
            f"Official evaluator (protected, runs in a candidate snapshot): {list(cfg['evaluator'])}.\n"
            f"Private trial scoring with the exact official metrics: {_trial_command(ctx)}. "
            "The CSV needs columns case, algorithm, true_<target>, pred_<target> and optional split.\n"
            f"Optional references: {list(cfg['references'])}.\n"
            f"Live ledger: {work / 'ledger.json'}. Interim findings of peers: {work / 'findings'}. "
            f"Reports: {reports}. Finished simulator data: see 'sims' in the ledger.\n"
            f"User notes: {s['notes']}\n{details}\nWrite {deliverable} in the task directory."
        ),
        **kwargs,
    )


# ---------------------------------------------------------------- portfolio


def _family(name: Any) -> str:
    return " ".join(str(name).strip().lower().split())


def _portfolio(s: dict) -> dict:
    out: dict[str, dict] = {}
    for row in s["candidates"].values():
        if row["id"] == "M000":
            continue
        fam = out.setdefault(
            row["family"], {"tried": 0, "measured": 0, "failed": 0, "running": 0, "best": None, "best_id": None}
        )
        fam["tried"] += 1
        if row["status"] in ("exploring", "queued", "evaluating"):
            fam["running"] += 1
        elif row["status"] == "measured":
            fam["measured"] += 1
            if fam["best"] is None or row["score"] > fam["best"]:
                fam["best"], fam["best_id"] = row["score"], row["id"]
        elif row["status"] in ("failed", "abandoned"):
            fam["failed"] += 1
    return out


def _off_champion(s: dict, parent: str) -> bool:
    best = s["best"]
    if not best or best["id"] == "M000" or parent == "M000":
        return True
    rows = s["candidates"]
    return rows[parent].get("branch") != rows[best["id"]].get("branch")


def _share(ctx: ContextProtocol) -> float:
    share = ctx.inputs["min_divergent_share"]
    return max(share, 0.5) if ctx.state["stalled"] else share


def _check_diversity(ctx: ContextProtocol, proposals: list[dict]) -> None:
    s = ctx.state
    if not proposals:
        return
    families = {_family(p["family"]) for p in proposals}
    tried = {r["family"] for cid, r in s["candidates"].items() if cid != "M000"}
    floor = ctx.inputs["min_families"]
    if not tried and len(families) < min(len(proposals), floor):
        raise ValueError(
            f"The opening batch of {len(proposals)} proposals needs {min(len(proposals), floor)} distinct families; "
            f"got {sorted(families)}"
        )
    if tried and len(tried) < floor and not families - tried:
        raise ValueError(
            f"Only {len(tried)} of {floor} required families tried so far ({sorted(tried)}). "
            "Include at least one untried family in this batch."
        )
    inflight = [s["candidates"][cid]["parent"] for cid in s["exploring"]]
    parents = inflight + [p.get("parent", "M000") for p in proposals]
    have = sum(_off_champion(s, p) for p in parents)
    need = math.floor(_share(ctx) * len(parents) + 0.5)
    need = min(need, sum(_off_champion(s, p) for p in inflight) + len(proposals))
    if have < need:
        champ = s["best"]["id"]
        raise ValueError(
            f"Keep the search divergent: {need} of {len(parents)} in-flight and new explorations must start off the "
            f"champion branch of {champ} (from M000 or another branch); got {have}."
            + (" The champion has stalled." if s["stalled"] else "")
        )


# ---------------------------------------------------------------- slots


def _slots(ctx: ContextProtocol) -> int:
    rows = ctx.state["candidates"]
    capacity = ctx.inputs["max_concurrent_explorers"] - len(ctx.state["exploring"])
    limit = ctx.inputs["max_candidates"]
    return max(0, min(capacity, limit - (len(rows) - 1))) if limit else max(0, capacity)


def _busy(s: dict) -> bool:
    return bool(
        s["exploring"]
        or s["evaluating"]
        or s["queue"]
        or s["reviewing"]
        or s["questions"]
        or s["sim_running"]
        or s["sim_queue"]
    )


# ---------------------------------------------------------------- simulator jobs


def _read_sim_jobs(ctx: ContextProtocol, event: TaskDone, requester: str, snapshot: str) -> list[dict]:
    """Validate a requested batch of slow simulations. Raise with a precise reason."""
    if not (event.task.dir / _SIM_JOBS).is_file():
        return []
    data = event.json(_SIM_JOBS)
    jobs = data.get("jobs") if isinstance(data, dict) else data
    if not isinstance(jobs, list):
        raise ValueError(f"{_SIM_JOBS} must be a JSON list or an object with a jobs list")
    holdout = set(ctx.inputs["holdout_cases"])
    rows = ctx.state["candidates"]
    out = []
    for n, job in enumerate(jobs):
        where = f"{_SIM_JOBS} job {n}"
        if not isinstance(job, dict):
            raise ValueError(f"{where} must be an object")
        argv = job.get("argv")
        if not isinstance(argv, list) or not argv or not all(isinstance(a, str) and a for a in argv):
            raise ValueError(f"{where}: argv must be a nonempty list of strings")
        cases = job.get("cases", [])
        if not isinstance(cases, list) or not all(isinstance(c, str) for c in cases):
            raise ValueError(f"{where}: cases must be a list of case IDs")
        if leaked := sorted(holdout & set(cases)):
            raise ValueError(f"{where}: cases {leaked} are reserved for official scoring")
        text = " ".join(argv)
        if leaked := sorted(c for c in holdout if c and c in text):
            raise ValueError(f"{where}: argv names reserved cases {leaked}")
        base = job.get("snapshot", snapshot)
        if base != "M000" and not rows.get(base, {}).get("code_task"):
            raise ValueError(f"{where}: no code snapshot for {base!r}")
        purpose = job.get("purpose")
        if not isinstance(purpose, str) or not purpose.strip():
            raise ValueError(f"{where}: state the purpose")
        out.append({"argv": argv, "cases": cases, "snapshot": base, "purpose": purpose.strip(), "requester": requester})
    return out


def _queue_sims(ctx: ContextProtocol, jobs: list[dict]) -> None:
    s = ctx.state
    for job in jobs:
        sid = f"S{len(s['sims']) + 1:03d}"
        s["sims"][sid] = {"id": sid, "status": "queued", **job}
        s["sim_queue"].append(sid)
        s["journal"].append([job["requester"], "申请仿真", sid, job["purpose"]])


def _sim_task(ctx: ContextProtocol) -> Task:
    s = ctx.state
    sid = s["sim_queue"].pop(0)
    s["sim_running"].append(sid)
    row = s["sims"][sid]
    row["status"] = "running"
    base = row["snapshot"]
    code = s["candidates"].get(base, {}).get("code_task")
    return Task(
        kind="script",
        name="sim",
        title=f"{sid} · {row['purpose'][:60]}",
        argv=[a.replace("{out_dir}", "$GROVE_ARTIFACTS_DIR") for a in row["argv"]],
        workdir={"from": f"task:{code}" if code else "HEAD"},
        resources=ctx.inputs["sim_resources"] or None,
        timeout=ctx.inputs["sim_timeout"],
        meta={"sim": sid},
    )


def _sim_done(ctx: ContextProtocol, event: TaskDone | TaskFailed) -> None:
    s = ctx.state
    sid = event.task.meta["sim"]
    s["sim_running"].remove(sid)
    row = s["sims"][sid]
    row["task"] = event.task.id
    if isinstance(event, TaskFailed):
        row.update(status="failed", error=str(event.error))
        note = row["error"]
    else:
        row.update(status="done", data=str(event.task.dir / "artifacts"), hours=round(event.duration / 3600, 3))
        note = f"数据在 {row['data']}"
    if event.log_path:
        row["log"] = str(event.log_path)
    s["journal"].append([sid, "仿真完成" if row["status"] == "done" else "仿真失败", row["purpose"], note])


# ---------------------------------------------------------------- explorers and scoring


def _explore(ctx: ContextProtocol, proposal: dict) -> Task:
    s = ctx.state
    rows = s["candidates"]
    parent = rows[proposal.get("parent", "M000")]
    cid = f"C{len(rows):03d}"
    idea = proposal["idea"].strip()
    sources = list(dict.fromkeys(p for p in proposal.get("sources", []) if p != parent["id"]))
    rows[cid] = {
        "id": cid,
        "parent": parent["id"],
        "sources": sources,
        "branch": parent.get("branch") or cid,
        "family": _family(proposal["family"]),
        "idea": idea,
        "status": "exploring",
        "gen": parent["gen"] + 1,
    }
    s["exploring"].append(cid)
    code = parent.get("code_task")
    parents = [rows[p]["code_task"] for p in [parent["id"], *sources] if rows[p].get("code_task")]
    return _order(
        ctx,
        "explorer",
        f"{cid} · {idea}",
        f"Your candidate is {cid} (family: {rows[cid]['family']}), starting from {parent['id']}. Suggestion: {idea}\n"
        f"Optional sources: {sources}. Combine snapshots by SHA, change course or start over. "
        f"Publish useful interim findings in {ctx.paths.work_dir / 'findings' / (cid + '.md')}. "
        f"Long simulator runs go into an optional {_SIM_JOBS}; they run after you hand off.",
        "research.md",
        meta={"cand": cid},
        workdir={"from": f"task:{code}" if code else "HEAD", "parents": parents},
    )


def _evaluate(ctx: ContextProtocol) -> Task:
    s = ctx.state
    cfg = ctx.inputs
    cid = s["queue"].pop(0)
    s["evaluating"].append(cid)
    row = s["candidates"][cid]
    row["status"] = "evaluating"
    config = {
        "targets": list(cfg["targets"]),
        "target_better": dict(cfg["target_better"]),
        "unit_keys": list(cfg["unit_keys"]),
        "weights": dict(cfg["score_weights"] or DEFAULT_WEIGHTS),
        "tie_rel": cfg["tie_rel"],
        "select_split": cfg["select_split"],
        "report_split": cfg["report_split"],
    }
    code = row.get("code_task")
    return Task(
        kind="script",
        name="evaluate",
        title=f"{cid} · 正式评测",
        argv=[
            "$GROVE_PYTHON",
            str(ctx.paths.method_dir / "scripts" / "score.py"),
            "--config",
            json.dumps(config, ensure_ascii=False),
            "--",
            *cfg["evaluator"],
        ],
        workdir={"from": f"task:{code}" if code else "HEAD"},
        resources=cfg["eval_resources"] or None,
        timeout=cfg["eval_timeout"],
        meta={"cand": cid},
    )


def _scored(ctx: ContextProtocol, event: TaskDone | TaskFailed) -> None:
    s = ctx.state
    cid = event.task.meta["cand"]
    s["evaluating"].remove(cid)
    row = s["candidates"][cid]
    row["eval_task"] = event.task.id
    out = thaw_json_value(event.output_json) if isinstance(event.output_json, Mapping) else {}
    score = out.get("score")
    if isinstance(event, TaskFailed) or type(score) not in (int, float) or not math.isfinite(score):
        row.update(status="failed", error=str(out.get("error") or getattr(event, "error", "") or "no finite score"))
        s["journal"].append([cid, "评测失败", row["idea"], row["error"]])
        return
    row.update(
        status="measured", score=float(score), report_score=out.get("report_score"), metrics=out.get("splits", {})
    )
    row.pop("error", None)
    if cid != "M000":
        s["measured"] += 1
    best = s["best"]
    if best is None or score > best["score"]:
        s["best"] = {"id": cid, "score": float(score), "report_score": out.get("report_score")}
        s["since_best"], s["stalled"] = 0, False
        ctx.headline(f"{cid} · score = {score:.4f}", notify=True)
        target = ctx.inputs["target_score"]
        if target and score >= target and not s["closing"]:
            s["closing"] = "target"
    elif cid != "M000":
        s["since_best"] += 1
        if s["since_best"] >= ctx.inputs["stagnation_window"] and not s["stalled"]:
            s["stalled"] = True
            s["questions"].append(
                f"冠军 {best['id']} 已连续 {s['since_best']} 个实测候选未被超越。找出各路线共享的未验证前提、"
                "被忽略的模型族和数据/仿真杠杆，给出能跳出当前局部最优的全新方向。"
            )
    s["history"].append({"candidate": cid, **s["best"]})


def _explored(ctx: ContextProtocol, event: TaskDone | TaskFailed) -> None:
    s = ctx.state
    cid = event.task.meta["cand"]
    s["exploring"].remove(cid)
    row = s["candidates"][cid]
    row["explorer_task"] = event.task.id
    if isinstance(event, TaskFailed):
        row.update(status="failed", error=str(event.error))
    else:
        row.update(research=str(event.task.dir / "research.md"), summary=event.summary)
        if not event.commit:
            row.update(status="failed", error="Missing code snapshot")
        elif any(Path(f).is_relative_to(ctx.inputs["evaluator_path"]) for f in event.commit.changed_files):
            row.update(status="failed", error="Candidate changed the protected evaluator")
        else:
            row.update(code_task=event.task.id, sha=event.commit.head_commit)
            try:
                _queue_sims(ctx, _read_sim_jobs(ctx, event, cid, cid))
            except ValueError as error:
                s["journal"].append([cid, "仿真申请被拒", row["idea"], str(error)])
            if "[abandon]" in event.summary.lower():
                row["status"] = "abandoned"
            else:
                row["status"] = "queued"
                s["queue"].append(cid)
    s["journal"].append([cid, "探索", row["idea"], row.get("error") or row.get("summary")])


def _plan(ctx: ContextProtocol, event: TaskDone) -> list[Task]:
    s = ctx.state
    plan = event.json("decision.json")
    if not isinstance(plan, dict) or not isinstance(plan.get("proposals", []), list):
        raise ValueError("Expected decision.json with a proposals array")
    proposals = plan.get("proposals", [])
    if len(proposals) > _slots(ctx):
        raise ValueError(f"{len(proposals)} proposals exceed the {_slots(ctx)} available slots")
    for item in proposals:
        if not isinstance(item, dict) or not isinstance(item.get("idea"), str) or not item["idea"].strip():
            raise ValueError("Each proposal requires an idea")
        if not isinstance(item.get("family"), str) or not item["family"].strip():
            raise ValueError("Each proposal requires a family label, e.g. 'gbdt-features' or 'reduced-fidelity-sim'")
        sources = item.get("sources", [])
        if not isinstance(sources, list):
            raise ValueError("sources must be an array of candidate IDs")
        for pid in [item.get("parent", "M000"), *sources]:
            if pid != "M000" and not (isinstance(pid, str) and s["candidates"].get(pid, {}).get("code_task")):
                raise ValueError(f"No snapshot for {pid!r}. See ledger.json")
    _check_diversity(ctx, proposals)
    jobs = _read_sim_jobs(ctx, event, "Researcher", "M000")
    question = plan.get("review", "")
    if not isinstance(question, str):
        raise ValueError("review must be a question string")
    if not proposals and not jobs and not question.strip() and not (_busy(s) or s["replan"]):
        raise ValueError("Nothing is running. Propose explorations, simulator jobs or an independent review.")
    s["plans"].append(str(event.task.dir / "decision.json"))
    _queue_sims(ctx, jobs)
    if question.strip():
        s["questions"].append(question.strip())
    return [_explore(ctx, p) for p in proposals]


# ---------------------------------------------------------------- completion routing


def _intel_done(ctx: ContextProtocol, event: TaskDone | TaskFailed) -> None:
    s = ctx.state
    role = event.task.name
    entry = s["intel"][role]
    if isinstance(event, TaskFailed):
        entry.update(status="failed", error=str(event.error))
        if role == "scout":
            raise ValueError(f"Scout failed: {event.error}")
    else:
        entry.update(status="done", report=str(event.task.dir / INTEL[role][1]), summary=event.summary)
        try:
            _queue_sims(ctx, _read_sim_jobs(ctx, event, role, "M000"))
        except ValueError as error:
            s["journal"].append([role, "仿真申请被拒", INTEL[role][0], str(error)])
    s["journal"].append([role, "勘察", INTEL[role][0], entry.get("error") or entry.get("summary")])


def _critic_done(ctx: ContextProtocol, event: TaskDone | TaskFailed) -> None:
    s = ctx.state
    review = {"questions": list(event.task.meta["questions"]), "task": event.task.id}
    s["reviewing"] = False
    if isinstance(event, TaskFailed):
        review["error"] = str(event.error)
    else:
        review.update(report=str(event.task.dir / "review.md"), summary=event.summary)
        if "[follow-up]" in event.summary.lower():
            s["review_after"] = event.task.meta["seen"]
    s["reviews"].append(review)
    s["journal"].append(
        ["Critic", "复盘", " · ".join(review["questions"]), review.get("error") or review.get("summary")]
    )


def _completed(ctx: ContextProtocol, event: TaskDone | TaskFailed) -> list[Task]:
    s = ctx.state
    role = event.task.name
    if role == "evaluate":
        _scored(ctx, event)
    elif role == "sim":
        _sim_done(ctx, event)
    elif role == "explorer":
        _explored(ctx, event)
    elif role in INTEL:
        _intel_done(ctx, event)
    elif role == "critic":
        _critic_done(ctx, event)
    elif role == "reporter":
        s["reporting"] = False
        s["report"] = str(event.task.dir / "FINAL_REPORT.md") if isinstance(event, TaskDone) else f"失败：{event.error}"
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
    reason = s["closing"]
    result = {"target": "达到目标分数", "budget": "候选预算用尽", "user": "用户收尾"}[reason]
    if not best:
        return Finish("budget_spent" if reason == "budget" else "completed", summary=f"{result} · 没有可用候选")
    winner = s["candidates"][best["id"]]
    return Finish(
        "budget_spent" if reason == "budget" else "completed",
        summary=f"{result} · {winner['id']} · score = {best['score']:.4f}",
        task_id=winner.get("code_task"),
    )


def _review(ctx: ContextProtocol) -> Task | None:
    s = ctx.state
    if s["reviewing"]:
        return None
    seen = s["measured"]
    due = not s["closing"] and s["review_after"] is not None and seen > s["review_after"]
    if not (s["questions"] or due):
        return None
    questions, s["questions"] = s["questions"], []
    if due:
        questions.append("独立审视当前搜索：哪些 case/算法被排反及其原因，哪些模型族和数据杠杆被忽略，证据是否可靠。")
        s["review_after"] = None
    s["reviewing"] = True
    return _order(
        ctx, "critic", "独立复盘", "\n".join(questions), "review.md", meta={"questions": questions, "seen": seen}
    )


def _research(ctx: ContextProtocol) -> Task:
    s = ctx.state
    s["planning"] = True
    s["replan"] = False
    s["portfolio"] = _portfolio(s)
    feedback = s.pop("feedback", "")
    done_sims = [
        {k: v.get(k) for k in ("id", "requester", "purpose", "data", "error")}
        for v in s["sims"].values()
        if v["status"] in ("done", "failed")
    ][-10:]
    return _order(
        ctx,
        "researcher",
        "自主选择下一批实验",
        f"Available coding slots: {_slots(ctx)}. Exploring: {s['exploring']}. Evaluating: {s['evaluating']}. "
        f"Waiting for evaluation: {s['queue']}. Simulator jobs running: {s['sim_running']}, queued: {s['sim_queue']}. "
        f"Recent simulator results: {done_sims}.\n"
        f"Family portfolio: {s['portfolio']}. Families required before deepening: {ctx.inputs['min_families']}. "
        f"Measured since the champion last improved: {s['since_best']} (stall at {ctx.inputs['stagnation_window']}). "
        f"Share of in-flight work that must start off the champion branch: {_share(ctx):.2f}.\n"
        f"Review in flight: {s['reviewing']}. Latest review: {s['reviews'][-1:]}. "
        f"Intel: { {r: v['status'] for r, v in s['intel'].items()} }. Feedback: {feedback}",
        "decision.json",
        meta={"correction": bool(feedback), "dispatch_priority": 1},
    )


def _schedule(ctx: ContextProtocol, tasks: list[Task]) -> list[Action]:
    s = ctx.state
    cfg = ctx.inputs
    actions: list[Action] = list(tasks)
    while s["queue"] and len(s["evaluating"]) < cfg["max_concurrent_evals"]:
        actions.append(_evaluate(ctx))
    limit = cfg["max_candidates"]
    if limit and len(s["candidates"]) - 1 >= limit and not s["closing"]:
        s["closing"] = "budget"
    if not s["closing"]:
        cap = cfg["max_concurrent_sims"]
        while s["sim_queue"] and (not cap or len(s["sim_running"]) < cap):
            actions.append(_sim_task(ctx))
    if review := _review(ctx):
        actions.append(review)
    intel = s["intel"]
    if s["closing"]:
        # Running simulator jobs are not awaited: Finish stops them. Everything else drains first.
        active = s["exploring"] or s["evaluating"] or s["queue"] or s["reviewing"] or s["planning"]
        active = active or any(v["status"] == "running" for v in intel.values())
        if not active and not s["reporting"] and s["report"] is None:
            s["reporting"] = True
            actions.append(
                _order(
                    ctx,
                    "reporter",
                    "撰写最终报告",
                    f"Closing reason: {s['closing']}. Champion snapshot code task: "
                    f"{s['candidates'][s['best']['id']].get('code_task') if s['best'] else None}.",
                    "FINAL_REPORT.md",
                )
            )
        elif not active and not s["reporting"]:
            return [_finish(ctx)]
        return actions
    if intel["scout"]["status"] == "pending":
        for role, (title, deliverable) in INTEL.items():
            intel[role]["status"] = "running"
            actions.append(
                _order(ctx, role, title, "Investigate now; peers start as soon as the scout reports.", deliverable)
            )
    elif intel["scout"]["status"] == "done" and not s["planning"] and _slots(ctx) > 0 and (s["replan"] or not _busy(s)):
        actions.append(_research(ctx))
    return actions


def _publish(ctx: ContextProtocol, *, redraw: bool = True) -> None:
    ctx.state["portfolio"] = _portfolio(ctx.state)
    path = ctx.paths.work_dir / "ledger.json"
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(ctx.state, ensure_ascii=False, allow_nan=False), encoding="utf-8")
    tmp.replace(path)
    if redraw:
        ctx.publish(panels(ctx))


class Surrogate(Method):
    protected_path_inputs = ("evaluator_path",)

    def on_event(self, ctx: ContextProtocol, event: Event) -> list[Action]:
        tasks: list[Task] = []
        s = ctx.state
        if isinstance(event, Started):
            _start(ctx)
        elif isinstance(event, Note):
            if "[finish]" in event.text.lower():
                s["closing"] = s["closing"] or "user"
            else:
                s["notes"].append(event.text)
                s["replan"] = True
        elif isinstance(event, (TaskDone, TaskFailed)):
            planned = event.task.name == "researcher"
            try:
                tasks = _completed(ctx, event)
            except ValueError as error:
                if planned:
                    s["feedback"] = str(error)
                # One correction order for an unusable plan; if that also fails, wait for evidence or a human.
                if planned and isinstance(event, TaskDone) and not event.task.meta.get("correction"):
                    s["replan"] = True
                elif not planned or not _busy(s):
                    _publish(ctx)
                    return [Attention(str(error))]
            if not planned:
                s["replan"] = True
        elif not isinstance(event, Resumed):
            return []
        actions = _schedule(ctx, tasks)
        _publish(ctx, redraw=not (isinstance(event, TaskDone) and event.task.name == "researcher" and not actions))
        return actions
