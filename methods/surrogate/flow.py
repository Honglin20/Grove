"""Open search for a fast predictor or offline simulator that ranks like a slow simulator.

Agents make every research decision: which routes to open, deepen, combine or
drop, when to request slow simulations, when to train in the background, when
to review a training and whether to stop it. ``flow.py`` only routes work,
keeps the ledger, runs the protected scorer, and keeps slow work (simulator
runs and long trainings) off the agent slots as managed jobs with timed reviews.
"""

from __future__ import annotations

import json
import math
import re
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
    set_baseline,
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
_TRAIN_JOB = "train_job.json"
_REVIEW = "training_review.json"
_BASELINE = "baseline.json"
_ACTIONS = ("continue", "stop", "stop_and_evaluate")
_UNITS = {"s": 1, "m": 60, "h": 3600, "d": 86400}


# ---------------------------------------------------------------- setup


def _seconds(value: Any, where: str) -> float:
    """A duration such as '90m', '2h', '1d' or a number of seconds."""
    number = None
    if type(value) in (int, float):
        number = float(value)
    elif isinstance(value, str) and value.strip():
        text = value.strip().lower()
        scale = _UNITS.get(text[-1], 0)
        try:
            number = float(text[:-1]) * scale if scale else float(text)
        except ValueError:
            number = None
    if number is None or not math.isfinite(number) or number <= 0:
        raise ValueError(f"{where}: give a positive duration like '90m', '2h' or seconds, got {value!r}")
    return number


def _start(ctx: ContextProtocol) -> None:
    cfg = ctx.inputs
    if cfg["max_concurrent_explorers"] < 1 or cfg["max_candidates"] < 0:
        raise ValueError("Need positive max_concurrent_explorers and nonnegative max_candidates")
    if cfg["max_concurrent_evals"] < 1 or cfg["max_concurrent_sims"] < 0 or cfg["max_concurrent_trainings"] < 0:
        raise ValueError("Need max_concurrent_evals >= 1 and nonnegative simulator and training limits")
    if cfg["review_cadence"] < 0:
        raise ValueError("review_cadence must be nonnegative")
    if not cfg["evaluator"] or not all(isinstance(x, str) and x for x in cfg["evaluator"]):
        raise ValueError("evaluator must be a nonempty argv")
    path = Path(cfg["evaluator_path"])
    if not path.parts or path.anchor or ".." in path.parts:
        raise ValueError("evaluator_path must identify a project-relative file or directory")
    if not cfg["targets"] or not all(isinstance(t, str) and t.strip() for t in cfg["targets"]):
        raise ValueError("targets must list at least one simulator output column")
    _seconds(cfg["review_interval"], "review_interval")
    _seconds(cfg["closing_grace"], "closing_grace")
    weights = cfg["score_weights"] or DEFAULT_WEIGHTS
    if not all(type(v) in (int, float) and math.isfinite(v) for v in weights.values()):
        raise ValueError("score_weights must map metric names to finite numbers")
    (ctx.paths.work_dir / "findings").mkdir(parents=True, exist_ok=True)
    root = {
        "id": "M000",
        "parent": None,
        "branch": "M000",
        "idea": "运行起始快照",
        "family": "baseline",
        "status": "idle",
        "gen": 0,
    }
    ctx.state.clear()
    ctx.state.update(
        candidates={"M000": root},
        best=None,
        history=[],
        portfolio={},
        branches={},
        search_map={},
        contrast={},
        strategy="",
        frontier=[],
        exploring=[],
        verifying={},
        backlog=[],
        last_search_wall=None,
        queue=["M000"] if cfg["measure_baseline"] else [],
        evaluating=[],
        sims={},
        sim_queue=[],
        sim_running=[],
        trainings={},
        train_queue=[],
        train_running=[],
        review_due=[],
        monitoring=False,
        intel={role: {"status": "pending"} for role in INTEL},
        notes=[],
        reviews=[],
        plans=[],
        questions=[],
        journal=[],
        planning=False,
        replan=False,
        reviewing=False,
        review_after=None,
        last_review_at=0,
        measured=0,
        since_best=0,
        closing=None,
        wound_down=False,
        grace_over=False,
        reporting=False,
        report=None,
    )
    if cfg["measure_baseline"]:
        root["status"] = "queued"


# ---------------------------------------------------------------- what agents may see


def _public(ctx: ContextProtocol) -> dict:
    """The ledger agents read: everything except scores on the report split and evaluation task directories."""
    s = json.loads(json.dumps(ctx.state, ensure_ascii=False, allow_nan=False))
    report, select = ctx.inputs["report_split"], ctx.inputs["select_split"]
    for row in s["candidates"].values():
        row.pop("report_score", None)
        row.pop("eval_task", None)
        if report != select:
            (row.get("metrics") or {}).pop(report, None)
    for entry in [s["best"] or {}, *s["history"]]:
        entry.pop("report_score", None)
    return s


def _champion(ctx: ContextProtocol) -> dict | None:
    best = ctx.state["best"]
    return {k: v for k, v in best.items() if k != "report_score"} if best else None


# ---------------------------------------------------------------- briefs


def _objective(ctx: ContextProtocol) -> str:
    cfg = ctx.inputs
    weights = cfg["score_weights"] or DEFAULT_WEIGHTS
    terms = " + ".join(f"{w:g}·{k}" for k, w in weights.items())
    return (
        f"Objective: maximize the official score on split '{cfg['select_split']}'. "
        f"Score per target = {terms}, averaged over targets {list(cfg['targets'])}. "
        "Ranking agreement with the simulator matters most: global rank over all scoring units first, "
        "then rank inside every case, the worst cases and every algorithm. Absolute accuracy is secondary. "
        "Every approach is open — derive mechanisms from first principles, only the measured result counts. "
        f"The '{cfg['report_split']}' split is reserved for the final report and is never shown during research."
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


def _order(
    ctx: ContextProtocol, role: str, title: str, details: str, deliverable: str, *, blind: bool = False, **kwargs: Any
) -> Task:
    cfg = ctx.inputs
    s = ctx.state
    work = ctx.paths.work_dir
    reports = {} if blind else {r: v.get("report") for r, v in s["intel"].items() if v.get("report")}
    references = [] if blind else list(cfg["references"])
    shared = (
        "Independent exploration: the champion and peers' work are withheld on purpose. Derive your approach from "
        "first principles of the raw data, the simulator code and the ranking objective. If the starting repository "
        "(M000) already contains a baseline predictor implementation, keep ONLY the external entry-point signature "
        "required by the evaluator and replace its internal feature pipeline, model and assumptions from scratch. "
        f"Once you have derived your own hypothesis and test you may consult the ledger ({work / 'ledger.json'}) and "
        f"peers' findings ({work / 'findings'}).\n"
        if blind
        else f"Current champion: {_champion(ctx)}.\nLive ledger: {work / 'ledger.json'}. "
        f"Interim findings of peers: {work / 'findings'}.\n"
    )
    return Task(
        kind="agent",
        role=role,
        name=role,
        title=title,
        deliverables=[deliverable],
        brief=(
            f"{cfg['goal']}\n{_objective(ctx)}\n{shared}"
            "Choose the approach and scope that best serve the objective. Challenge inherited assumptions. "
            "Treat preliminary evidence as provisional. Follow through on decisive tests even when they take time. "
            "Parallelize independent work without weakening the experiment.\n"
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
            f"Optional references: {references}. Reports: {reports}.\n"
            f"User notes: {s['notes']}\n{details}\nWrite {deliverable} in the task directory."
        ),
        **kwargs,
    )


# ---------------------------------------------------------------- portfolio, branches and contrast

_LIVE_CAND = ("exploring", "verifying", "training", "queued", "evaluating")


def _family(name: Any) -> str:
    text = " ".join(str(name or "").strip().lower().split())
    return text or "unlabeled"


def _portfolio(s: dict) -> dict:
    out: dict[str, dict] = {}
    for row in s["candidates"].values():
        if row["id"] == "M000" or not row.get("mechanism"):
            continue
        fam = out.setdefault(
            row["family"], {"tried": 0, "measured": 0, "failed": 0, "running": 0, "best": None, "best_id": None}
        )
        fam["tried"] += 1
        if row["status"] in _LIVE_CAND:
            fam["running"] += 1
        elif row["status"] == "measured":
            fam["measured"] += 1
            if fam["best"] is None or row["score"] > fam["best"]:
                fam["best"], fam["best_id"] = row["score"], row["id"]
        elif row["status"] in ("failed", "abandoned", "stopped"):
            fam["failed"] += 1
    return out


def _branches(s: dict) -> dict:
    """Lineage depth, attempt count and score trajectory of each root direction opened from M000."""
    rows = s["candidates"]
    out: dict[str, dict] = {}
    for row in rows.values():
        if row["id"] == "M000" or not row.get("mechanism"):
            continue
        bid = row.get("branch") or (row["id"] if row["parent"] == "M000" else row["parent"])
        root = rows.get(bid, row)
        info = out.setdefault(
            bid,
            {
                "root": bid,
                "mechanism": root.get("mechanism"),
                "family": root["family"],
                "idea": root["idea"][:80],
                "independent": bool(root.get("independent")),
                "depth": 0,
                "attempts": 0,
                "measured": 0,
                "running": 0,
                "best": None,
                "best_id": None,
                "gain_curve": [],
                "latest_status": row["status"],
                "latest_note": "",
            },
        )
        info["depth"] = max(info["depth"], row["gen"])
        info["attempts"] += 1
        info["latest_status"] = row["status"]
        note = row.get("error") or row.get("summary") or ""
        if note:
            info["latest_note"] = str(note)[:120]
        if row["status"] in _LIVE_CAND:
            info["running"] += 1
        elif row["status"] == "measured":
            info["measured"] += 1
            info["gain_curve"].append([row["id"], row["gen"], round(row["score"], 4)])
            if info["best"] is None or row["score"] > info["best"]:
                info["best"], info["best_id"] = row["score"], row["id"]
    return out


def _search_map(s: dict, branches: dict) -> dict:
    """Snapshot of breadth vs. depth across historical and currently active work."""
    rows = s["candidates"]
    best_id = s["best"]["id"] if s["best"] else None
    champ_branch = rows[best_id].get("branch") if best_id and best_id != "M000" else None
    live = [r for r in rows.values() if r["id"] != "M000" and r["status"] in _LIVE_CAND]
    cross = sum(
        any(rows.get(src, {}).get("branch") not in (None, "M000", r.get("branch")) for src in r.get("sources", []))
        for r in live
    )
    return {
        "root_branches": len(branches),
        "pending_review": list(s.get("verifying", {})),
        "families_tried": len(s["portfolio"]),
        "families_measured": sum(f["measured"] > 0 for f in s["portfolio"].values()),
        "champion_branch": champ_branch,
        "live_on_champion_branch": sum(r.get("branch") == champ_branch for r in live) if champ_branch else 0,
        "live_on_challenger_branches": sum(r["gen"] > 1 and r.get("branch") != champ_branch for r in live),
        "live_new_roots": sum(r["gen"] == 1 for r in live),
        "live_cross_branch": cross,
        "unmeasured_branches": [b for b, info in branches.items() if info["measured"] == 0 and info["running"] == 0],
        "shallow_branches": [b for b, info in branches.items() if info["measured"] == 1 and info["running"] == 0],
    }


def _contrast(s: dict) -> dict:
    """Per-case Kendall of every measured candidate against the champion, including the champion's worst cases."""
    best = s["best"]
    base = s["candidates"][best["id"]].get("cases") if best else None
    if not base:
        return {}
    worst = sorted(base, key=base.get)[: max(1, math.ceil(len(base) * 0.1))]
    out = {}
    for cid, row in s["candidates"].items():
        mine = row.get("cases")
        if cid == best["id"] or row["status"] != "measured" or not mine:
            continue
        common = [c for c in base if c in mine]
        out[cid] = {
            "cases": len(common),
            "wins": sum(mine[c] > base[c] + 1e-9 for c in common),
            "losses": sum(mine[c] < base[c] - 1e-9 for c in common),
            "worst_cases": len(worst),
            "worst_wins": sum(c in mine and mine[c] > base[c] + 1e-9 for c in worst),
        }
    return out


def _refresh_maps(s: dict) -> None:
    s["portfolio"] = _portfolio(s)
    s["branches"] = _branches(s)
    s["search_map"] = _search_map(s, s["branches"])
    s["contrast"] = _contrast(s)


# ---------------------------------------------------------------- slots


def _slots(ctx: ContextProtocol) -> int:
    rows = ctx.state["candidates"]
    capacity = ctx.inputs["max_concurrent_explorers"] - len(ctx.state["exploring"])
    limit = ctx.inputs["max_candidates"]
    return max(0, min(capacity, limit - (len(rows) - 1))) if limit else max(0, capacity)


def _busy(s: dict) -> bool:
    return bool(
        s["exploring"]
        or s["verifying"]
        or s["evaluating"]
        or s["queue"]
        or s["reviewing"]
        or s["questions"]
        or s["sim_running"]
        or s["sim_queue"]
        or s["train_running"]
        or s["train_queue"]
        or s["monitoring"]
        or s["review_due"]
    )


# ---------------------------------------------------------------- simulator jobs


def _mentions_case(text: str, case_id: str) -> bool:
    pat = rf"(?<![A-Za-z0-9_-]){re.escape(case_id)}(?![A-Za-z0-9_-])"
    return re.search(pat, text) is not None


def _no_reserved(ctx: ContextProtocol, argv: list[str], cases: list[str], where: str) -> None:
    holdout = set(ctx.inputs["holdout_cases"])
    if leaked := sorted(holdout & set(cases)):
        raise ValueError(f"{where}: cases {leaked} are reserved for official scoring")
    text = " ".join(argv)
    if leaked := sorted(c for c in holdout if c and _mentions_case(text, c)):
        raise ValueError(f"{where}: argv names reserved cases {leaked}")


def _argv(value: Any, where: str) -> list[str]:
    if not isinstance(value, list) or not value or not all(isinstance(a, str) and a for a in value):
        raise ValueError(f"{where}: argv must be a nonempty list of strings")
    return value


def _read_sim_jobs(ctx: ContextProtocol, event: TaskDone, requester: str, snapshot: str) -> list[dict]:
    """Validate a requested batch of slow simulations. Raise with a precise reason."""
    if not (event.task.dir / _SIM_JOBS).is_file():
        return []
    data = event.json(_SIM_JOBS)
    jobs = data.get("jobs") if isinstance(data, dict) else data
    if not isinstance(jobs, list):
        raise ValueError(f"{_SIM_JOBS} must be a JSON list or an object with a jobs list")
    rows = ctx.state["candidates"]
    out = []
    for n, job in enumerate(jobs):
        where = f"{_SIM_JOBS} job {n}"
        if not isinstance(job, dict):
            raise ValueError(f"{where} must be an object")
        argv = _argv(job.get("argv"), where)
        cases = job.get("cases", [])
        if not isinstance(cases, list) or not all(isinstance(c, str) for c in cases):
            raise ValueError(f"{where}: cases must be a list of case IDs")
        _no_reserved(ctx, argv, cases, where)
        base = job.get("snapshot", snapshot)
        if not isinstance(base, str) or (base not in ("M000", snapshot) and not rows.get(base, {}).get("code_task")):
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
        timeout=ctx.inputs["sim_timeout"] or None,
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


# ---------------------------------------------------------------- background training


def _train_spec(ctx: ContextProtocol, rec: dict) -> Task:
    run_dir = rec["run_dir"]
    return Task(
        kind="script",
        name="train",
        title=f"{rec['id']} · {rec['cand']} 后台训练",
        argv=[a.replace("{run_dir}", run_dir) for a in rec["argv"]],
        workdir={"from": f"task:{ctx.state['candidates'][rec['cand']]['code_task']}"},
        resources=rec["resources"] or None,
        timeout=rec["timeout"],
        watch=rec["watch"],
        env={"SURROGATE_RUN_DIR": run_dir, "SURROGATE_STOP_FILE": str(Path(run_dir) / "STOP")},
        meta={"training": rec["id"], "cand": rec["cand"]},
    )


def _read_train_job(ctx: ContextProtocol, job: Any, cid: str) -> dict:
    """Validate an explorer's request to keep training after it hands off. Raise with a precise reason."""
    s = ctx.state
    cfg = ctx.inputs
    if not isinstance(job, dict):
        raise ValueError(f"{_TRAIN_JOB} must be a JSON object")
    argv = _argv(job.get("argv"), _TRAIN_JOB)
    _no_reserved(ctx, argv, [], _TRAIN_JOB)
    resources = job.get("resources", cfg["train_resources"])
    watch = job.get("watch")
    tid = f"T{len(s['trainings']) + 1:03d}"
    rec = {
        "id": tid,
        "cand": cid,
        "status": "queued",
        "argv": argv,
        "resources": dict(resources) if isinstance(resources, Mapping) else resources,
        "timeout": job.get("timeout", cfg["train_timeout"] or None),
        "watch": dict(watch) if isinstance(watch, Mapping) else watch,
        "review_every": _seconds(job.get("review_every", cfg["review_interval"]), f"{_TRAIN_JOB} review_every"),
        "signals": str(job.get("signals", "")).strip(),
        "run_dir": str(ctx.paths.work_dir / "training" / tid),
        "tick": 0,
        "stop": None,
        "reviews": [],
    }
    try:
        _train_spec(ctx, rec)
    except (TypeError, ValueError) as error:
        raise ValueError(f"{_TRAIN_JOB}: {error}") from error
    Path(rec["run_dir"]).mkdir(parents=True, exist_ok=True)
    return rec


def _tick(ctx: ContextProtocol, seconds: float, meta: dict) -> Task:
    """A script that only sleeps: its completion is the timer that brings a training back for review."""
    purpose = "复查" if "training" in meta else "停止等待"
    return Task(
        kind="script",
        name="tick",
        title=f"{meta.get('training', '收尾')} · {seconds / 3600:.2g}h 后{purpose}",
        argv=["$GROVE_PYTHON", "-c", f"import time; time.sleep({math.ceil(seconds)})"],
        timeout=f"{math.ceil(seconds) + 600}s",
        meta=meta,
    )


def _review_tick(ctx: ContextProtocol, rec: dict) -> Task:
    rec["tick"] += 1
    return _tick(ctx, rec["review_every"], {"training": rec["id"], "tick": rec["tick"]})


def _train_task(ctx: ContextProtocol) -> list[Task]:
    s = ctx.state
    tid = s["train_queue"].pop(0)
    s["train_running"].append(tid)
    rec = s["trainings"][tid]
    rec["status"] = "running"
    s["journal"].append([rec["cand"], "开始后台训练", tid, rec["signals"] or rec["run_dir"]])
    return [_train_spec(ctx, rec), _review_tick(ctx, rec)]


def _stop(ctx: ContextProtocol, rec: dict, mode: str, reason: str) -> None:
    """Ask one training to save and exit through its own stop file; nothing else is touched."""
    rec.update(status="stopping", stop=mode)
    Path(rec["run_dir"]).mkdir(parents=True, exist_ok=True)
    (Path(rec["run_dir"]) / "STOP").write_text(reason or mode, encoding="utf-8")
    if rec["id"] in ctx.state["review_due"]:
        ctx.state["review_due"].remove(rec["id"])


def _cancel(ctx: ContextProtocol, rec: dict, reason: str) -> None:
    s = ctx.state
    s["train_queue"].remove(rec["id"])
    rec.update(status="cancelled", stop="discard")
    s["candidates"][rec["cand"]].update(status="stopped", error=reason)


def _training_decisions(ctx: ContextProtocol, items: Any, where: str) -> list[dict]:
    s = ctx.state
    if items is None:
        return []
    if not isinstance(items, list):
        raise ValueError(f"{where}: training decisions must be a list")
    out = []
    for item in items:
        if not isinstance(item, dict) or item.get("training") not in s["trainings"]:
            raise ValueError(f"{where}: each decision names a training from the ledger, e.g. T001")
        action = item.get("action", "continue")
        if action not in _ACTIONS:
            raise ValueError(f"{where}: action must be one of {list(_ACTIONS)}")
        nxt = item.get("next_review")
        out.append(
            {
                "training": item["training"],
                "action": action,
                "next_review": _seconds(nxt, f"{where} next_review") if nxt is not None else None,
                "reason": str(item.get("reason", "")).strip(),
            }
        )
    return out


def _apply(ctx: ContextProtocol, decision: dict, who: str) -> list[Task]:
    s = ctx.state
    rec = s["trainings"][decision["training"]]
    action, reason = decision["action"], decision["reason"]
    if rec["status"] == "queued" and action != "continue":
        _cancel(ctx, rec, f"{who} 取消训练：{reason}")
    if rec["status"] != "running":
        return []
    rec["reviews"].append({"by": who, "action": action, "reason": reason})
    s["journal"].append([rec["cand"], f"训练复查 · {action}", rec["id"], f"{who}：{reason}"])
    if action == "continue":
        if decision["next_review"]:
            rec["review_every"] = decision["next_review"]
        return [_review_tick(ctx, rec)]
    _stop(ctx, rec, "evaluate" if action == "stop_and_evaluate" else "discard", reason)
    s["replan"] = True
    return []


def _training_brief(rec: dict) -> dict:
    keys = ("id", "cand", "status", "run_dir", "signals", "error")
    return {k: rec.get(k) for k in keys} | {
        "review_every_hours": round(rec["review_every"] / 3600, 3),
        "recent_reviews": rec["reviews"][-3:],
    }


def _monitor(ctx: ContextProtocol) -> Task:
    s = ctx.state
    due, s["review_due"] = s["review_due"], []
    s["monitoring"] = True
    rows = s["candidates"]
    items = []
    for tid in due:
        rec = s["trainings"][tid]
        row = rows[rec["cand"]]
        items.append(_training_brief(rec) | {"idea": row["idea"], "explorer_notes": row.get("research")})
    return _order(
        ctx,
        "monitor",
        f"训练复查 · {', '.join(due)}",
        f"Trainings due for review: {json.dumps(items, ensure_ascii=False)}\n"
        f"Write {_REVIEW}: "
        '{"decisions": [{"training": "T001", "action": "continue | stop | stop_and_evaluate", '
        '"next_review": "2h", "reason": "..."}]}. '
        "A training you do not mention continues at its current interval.",
        _REVIEW,
        meta={"trainings": due},
    )


def _monitor_done(ctx: ContextProtocol, event: TaskDone | TaskFailed) -> list[Task]:
    s = ctx.state
    s["monitoring"] = False
    due = list(event.task.meta["trainings"])
    tasks: list[Task] = []
    decided: set[str] = set()
    if isinstance(event, TaskDone) and not s["closing"]:
        try:
            data = event.json(_REVIEW)
            decisions = _training_decisions(ctx, (data or {}).get("decisions", []), _REVIEW)
        except (ValueError, AttributeError) as error:
            s["journal"].append(["Monitor", "复查结果无效", ", ".join(due), str(error)])
            decisions = []
        for d in decisions:
            decided.add(d["training"])
            tasks += _apply(ctx, d, "Monitor")
    elif isinstance(event, TaskFailed):
        s["journal"].append(["Monitor", "复查失败", ", ".join(due), str(event.error)])
    if not s["closing"]:
        for tid in due:
            if tid not in decided and s["trainings"][tid]["status"] == "running":
                tasks.append(_review_tick(ctx, s["trainings"][tid]))
    return tasks


def _tick_done(ctx: ContextProtocol, event: TaskDone | TaskFailed) -> None:
    s = ctx.state
    meta = event.task.meta
    if "training" not in meta:
        s["grace_over"] = True
        return
    rec = s["trainings"].get(meta["training"])
    if rec and rec["status"] == "running" and rec["tick"] == meta["tick"] and rec["id"] not in s["review_due"]:
        s["review_due"].append(rec["id"])


def _train_done(ctx: ContextProtocol, event: TaskDone | TaskFailed) -> None:
    s = ctx.state
    tid = event.task.meta["training"]
    rec = s["trainings"][tid]
    s["train_running"].remove(tid)
    if tid in s["review_due"]:
        s["review_due"].remove(tid)
    row = s["candidates"][rec["cand"]]
    rec["task"] = event.task.id
    if event.log_path:
        rec["log"] = str(event.log_path)
    if isinstance(event, TaskFailed):
        rec.update(status="failed", error=str(event.error))
        row.update(status="failed", error=f"训练失败：{event.error}")
        s["replan"] = True
    elif rec["stop"] == "discard":
        rec["status"] = "stopped"
        row.update(status="stopped", error="训练被提前结束")
        s["replan"] = True
    else:
        rec.update(status="done", hours=round(event.duration / 3600, 3))
        row.update(status="queued", weights=rec["run_dir"])
        s["queue"].append(rec["cand"])
    s["journal"].append([rec["cand"], "训练结束", tid, row.get("error") or f"权重在 {rec['run_dir']}"])


# ---------------------------------------------------------------- explorers and scoring


def _lineage_brief(s: dict, parent_id: str, sources: list[str]) -> str:
    """Compact ancestor trajectory, sibling outcomes and source snapshots for iterative deepening and fusion."""
    rows = s["candidates"]
    ancestors = []
    cur = parent_id
    while cur and cur in rows and len(ancestors) < 4:
        r = rows[cur]
        ancestors.append(
            {
                "id": cur,
                "family": r["family"],
                "score": r.get("score"),
                "weights": r.get("weights") or r.get("inherited_weights"),
                "research": r.get("research"),
                "note": (r.get("error") or r.get("summary") or "")[:120],
            }
        )
        cur = r.get("parent")
    siblings = [
        {
            "id": r["id"],
            "status": r["status"],
            "score": r.get("score"),
            "idea": r["idea"][:60],
            "note": (r.get("error") or r.get("summary") or "")[:100],
        }
        for r in rows.values()
        if r["id"] != "M000" and r.get("parent") == parent_id
    ][-6:]
    src_info = [
        {
            "id": sid,
            "sha": rows[sid].get("sha"),
            "family": rows[sid]["family"],
            "score": rows[sid].get("score"),
            "weights": rows[sid].get("weights") or rows[sid].get("inherited_weights"),
            "research": rows[sid].get("research"),
        }
        for sid in sources
        if sid in rows
    ]
    return (
        f"Ancestor lineage: {ancestors}.\nSibling attempts from {parent_id}: {siblings}.\n"
        f"Source snapshots: {src_info}.\n"
    )


def _explore(ctx: ContextProtocol, proposal: dict) -> Task:
    s = ctx.state
    rows = s["candidates"]
    parent_id = proposal.get("parent") or "M000"
    blind = proposal.get("independent", parent_id == "M000" and not proposal.get("sources"))
    parent = rows[parent_id]
    cid = f"C{len(rows):03d}"
    branch = cid if parent["id"] == "M000" else parent.get("branch", parent["id"])
    idea = proposal["idea"].strip()
    sources = list(dict.fromkeys(p for p in proposal.get("sources", []) if p != parent["id"]))
    inherited = None if blind else (parent.get("weights") or parent.get("inherited_weights"))
    row: dict[str, Any] = {
        "id": cid,
        "parent": parent["id"],
        "branch": branch,
        "sources": sources,
        "family": _family(proposal.get("family")),
        "independent": blind,
        "idea": idea,
        "status": "exploring",
        "gen": parent["gen"] + 1,
    }
    if inherited:
        row["inherited_weights"] = inherited
    rows[cid] = row
    s["exploring"].append(cid)
    code = parent.get("code_task")
    parents = [rows[p]["code_task"] for p in [parent["id"], *sources] if rows[p].get("code_task")]
    lineage = "" if blind else _lineage_brief(s, parent["id"], sources)
    weights_note = (
        f"Inherited trained weights directory (automatically passed as $SURROGATE_WEIGHTS at evaluation unless you "
        f"submit a new {_TRAIN_JOB}): {inherited}.\n"
        if inherited
        else ""
    )
    return _order(
        ctx,
        "explorer",
        f"{cid} · {idea}",
        f"Your candidate is {cid} (family: {rows[cid]['family']}, branch: {branch}), "
        f"starting from {parent['id']}. Suggestion: {idea}\n"
        f"{lineage}{weights_note}"
        f"Optional sources: {sources}. Change course or start over. M000 is a control only. "
        "Describe the mechanism replacing it, or the concrete follow-up to an admitted parent. "
        f"Publish useful interim findings in {ctx.paths.work_dir / 'findings' / (cid + '.md')}. "
        f"Long simulator runs go into an optional {_SIM_JOBS}; long training goes into an optional {_TRAIN_JOB} "
        "(format in your role file). Both run after you hand off, so your slot is free for the next idea.",
        "research.md",
        blind=blind,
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
    weights = row.get("weights") or row.get("inherited_weights")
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
        env={"SURROGATE_WEIGHTS": weights} if weights else None,
        resources=cfg["eval_resources"] or None,
        timeout=cfg["eval_timeout"] or None,
        meta={"cand": cid},
    )


def _queue_baseline_if_idle(s: dict, note: str = "") -> bool:
    root = s["candidates"]["M000"]
    if root["status"] != "idle" or "M000" in s["queue"] or "M000" in s["evaluating"]:
        return False
    root["status"] = "queued"
    if note:
        root["summary"] = note[:160]
    s["queue"].insert(0, "M000")
    return True


def _scored(ctx: ContextProtocol, event: TaskDone | TaskFailed) -> None:
    s = ctx.state
    cid = event.task.meta["cand"]
    s["evaluating"].remove(cid)
    row = s["candidates"][cid]
    row["eval_task"] = event.task.id
    out = thaw_json_value(event.output_json) if isinstance(event.output_json, Mapping) else {}
    score = out.get("score")
    if isinstance(event, TaskFailed) or type(score) not in (int, float) or not math.isfinite(score):
        err = str(out.get("error") or getattr(event, "error", "") or "no finite score")
        if cid == "M000":
            # Starting repositories without a pre-existing baseline predictor stay cleanly idle instead of failed.
            row.update(status="idle", summary="起始快照未含现成可运行基线（将从零构建）")
            row.pop("error", None)
            s["journal"].append(["M000", "基线探测", row["idea"], row["summary"]])
            return
        row.update(status="failed", error=err)
        s["journal"].append([cid, "评测失败", row["idea"], row["error"]])
        return
    splits = out.get("splits") if isinstance(out.get("splits"), dict) else {}
    per_case = {name: split.pop("case_kendall", None) for name, split in splits.items() if isinstance(split, dict)}
    per_algo = {name: split.pop("algo_spearman", None) for name, split in splits.items() if isinstance(split, dict)}
    row.update(status="measured", score=float(score), report_score=out.get("report_score"), metrics=splits)
    sel = out.get("select_split")
    if per_case.get(sel):
        row["cases"] = per_case[sel]
    if per_algo.get(sel):
        row["algos"] = per_algo[sel]
    row.pop("error", None)
    if cid == "M000":
        set_baseline(ctx, "起始快照 M000", {"score": float(score)}, task_id=event.task.id)
    else:
        s["measured"] += 1
    best = s["best"]
    if best is None or score > best["score"]:
        s["best"] = {"id": cid, "score": float(score), "report_score": out.get("report_score")}
        s["since_best"] = 0
        ctx.headline(f"{cid} · score = {score:.4f}", notify=True)
    elif cid != "M000":
        s["since_best"] += 1
    target = ctx.inputs["target_score"]
    if cid != "M000" and target and score >= target and not s["closing"]:
        s["closing"] = "target"
    s["history"].append({"candidate": cid, **s["best"]})


def _explored(ctx: ContextProtocol, event: TaskDone | TaskFailed) -> list[Task]:
    s = ctx.state
    cid = event.task.meta["cand"]
    s["exploring"].remove(cid)
    row = s["candidates"][cid]
    row["explorer_task"] = event.task.id
    if isinstance(event, TaskFailed):
        row.update(status="failed", error=str(event.error))
    else:
        row.update(research=str(event.task.dir / "research.md"), summary=event.summary)
        if "[abandon]" in event.summary.lower():
            row["status"] = "abandoned"
        elif not event.commit or (
            not event.commit.changed_files
            and not (s["candidates"][row["parent"]].get("mechanism") and (event.task.dir / _TRAIN_JOB).is_file())
        ):
            row.update(status="failed", error="Missing code change")
        elif any(Path(f).is_relative_to(ctx.inputs["evaluator_path"]) for f in event.commit.changed_files):
            row.update(status="failed", error="Candidate changed the protected evaluator")
        else:
            row.update(status="verifying")
            pending = {"sha": event.commit.head_commit, "sims": [], "training_only": not event.commit.changed_files}
            try:
                pending["sims"] = _read_sim_jobs(ctx, event, cid, cid)
            except ValueError as error:
                s["journal"].append([cid, "仿真申请被拒", row["idea"], str(error)])
            if (event.task.dir / _TRAIN_JOB).is_file():
                pending["train"] = event.json(_TRAIN_JOB)
            s["verifying"][cid] = pending
    s["journal"].append([cid, "探索", row["idea"], row.get("error") or row.get("summary")])
    if row["status"] != "verifying":
        return []
    return [
        Task(
            kind="agent",
            role="verifier",
            name="verify_direction",
            title=f"核验研究机制 · {cid}",
            deliverables=["direction.json"],
            meta={"cand": cid, "sha": event.commit.head_commit},
            brief=(
                f"Independently review {cid} against M000 in {ctx.paths.project_dir}. "
                f"Inspect git diff {event.commit.base_commit} {event.commit.head_commit}, notes {row['research']}, "
                f"and {ctx.paths.work_dir / 'ledger.json'}. Parent {row['parent']}, "
                f"mechanism {s['candidates'][row['parent']].get('mechanism')}. "
                "For training-only changes check the pending train specification and use deepen or reject. "
                "Do not inspect holdouts or evaluation directories. Reject baseline tweaks and duplicate roots. "
                "Write direction.json with decision (new/deepen/reject), stable mechanism and concrete evidence."
            ),
        )
    ]


def _direction(ctx: ContextProtocol, event: TaskDone | TaskFailed) -> None:
    s, cid = ctx.state, event.task.meta["cand"]
    pending = s["verifying"].get(cid)
    if not pending or pending["sha"] != event.task.meta.get("sha"):
        return
    del s["verifying"][cid]
    row = s["candidates"][cid]
    row["verifier_task"] = event.task.id
    audit = event.json("direction.json") if isinstance(event, TaskDone) else None
    try:
        if isinstance(event, TaskFailed):
            raise ValueError(str(event.error))
        if pending.get("training_only") and isinstance(audit, dict) and audit.get("decision") == "new":
            raise ValueError("Training-only experiments must deepen their approved parent")
        _admit(s["candidates"], row, audit)
    except ValueError as error:
        row.update(status="rejected", error=str(error))
        s["journal"].append([cid, "核验退回", row["idea"], str(error)])
        return
    row.update(code_task=row["explorer_task"], sha=pending["sha"])
    _queue_sims(ctx, pending["sims"])
    if "train" in pending:
        _hand_off_training(ctx, pending["train"], row)
    else:
        row["status"] = "queued"
        s["queue"].append(cid)


def _admit(rows: dict, row: dict, audit: Any) -> None:
    if not isinstance(audit, dict) or not isinstance(audit.get("evidence"), str) or not audit["evidence"].strip():
        raise ValueError("Missing mechanism review evidence")
    decision = audit.get("decision")
    row["review_evidence"] = audit["evidence"].strip()
    if decision == "reject":
        raise ValueError(row["review_evidence"])
    if not isinstance(audit.get("mechanism"), str) or not audit["mechanism"].strip():
        raise ValueError("Missing mechanism name")
    key = " ".join(audit["mechanism"].casefold().split())
    if decision == "deepen":
        if rows[row["parent"]].get("mechanism") != key:
            raise ValueError("Deepen an admitted mechanism, never M000")
    elif decision == "new":
        if duplicate := next((r for r in rows.values() if r.get("mechanism") == key), None):
            raise ValueError(f"Duplicate mechanism. Continue from {duplicate['id']} with a targeted experiment.")
        row.update(branch=row["id"], gen=1)
    else:
        raise ValueError("Unknown mechanism decision")
    row.update(mechanism=key, admission=decision)


def _hand_off_training(ctx: ContextProtocol, job: Any, row: dict) -> None:
    s = ctx.state
    if s["closing"]:
        row.update(status="stopped", error="收尾时不再启动新训练")
        return
    try:
        rec = _read_train_job(ctx, job, row["id"])
    except ValueError as error:
        row.update(status="failed", error=str(error))
        return
    s["trainings"][rec["id"]] = rec
    s["train_queue"].append(rec["id"])
    row.update(status="training", training=rec["id"])


def _validate_proposals(s: dict, proposals: list) -> None:
    for item in proposals:
        if not isinstance(item, dict) or not isinstance(item.get("idea"), str) or not item["idea"].strip():
            raise ValueError("Each proposal requires an idea")
        sources = item.get("sources", [])
        if not isinstance(sources, list):
            raise ValueError("sources must be an array of candidate IDs")
        if "independent" in item and not isinstance(item["independent"], bool):
            raise ValueError("independent must be true or false")
        parent_id = item.get("parent") or "M000"
        if item.get("independent") is True and (parent_id != "M000" or sources):
            raise ValueError("An independent exploration starts from M000 without peer sources")
        for pid in [parent_id, *sources]:
            if pid != "M000" and not (isinstance(pid, str) and s["candidates"].get(pid, {}).get("code_task")):
                raise ValueError(f"No snapshot for {pid!r}. See ledger.json")


def _empty_slots(s: dict, plan: dict, *, background: bool, correcting: bool) -> None:
    active = [*s["sim_running"], *s["train_running"], *s["evaluating"], *s["exploring"], *s["verifying"]]
    if plan.get("wait_for") in active:
        s["waiting_for"] = plan["wait_for"]
    elif background:
        # Preserve useful requests and correct once without a tight planning loop.
        if not correcting:
            s["feedback"] = "Background work accepted. Fill coding slots or specify wait_for."
            s["replan"] = True
    elif not _busy(s):
        raise ValueError("Nothing is running. Propose explorations, simulator jobs or an independent review.")
    else:
        raise ValueError("Propose independent work or name the live dependency in wait_for")


def _plan(ctx: ContextProtocol, event: TaskDone) -> list[Task]:
    s = ctx.state
    plan = event.json("decision.json")
    if not isinstance(plan, dict) or not all(isinstance(plan.get(k, []), list) for k in ("proposals", "backlog")):
        raise ValueError("Expected decision.json with proposals and optional backlog arrays")
    proposals, reserve = plan.get("proposals", []), plan.get("backlog", [])
    if len(proposals) > _slots(ctx):
        raise ValueError(f"{len(proposals)} proposals exceed the {_slots(ctx)} available slots")
    _validate_proposals(s, [*proposals, *reserve])
    decisions = _training_decisions(ctx, plan.get("training"), "decision.json")
    jobs = _read_sim_jobs(ctx, event, "Researcher", "M000")
    question = plan.get("review", "")
    if not isinstance(question, str):
        raise ValueError("review must be a question string")
    measure_m0 = plan.get("measure_baseline") is True and _queue_baseline_if_idle(s)
    if not (proposals or reserve or question.strip() or s["replan"]):
        _empty_slots(
            s,
            plan,
            background=bool(jobs or decisions or measure_m0),
            correcting=bool(event.task.meta.get("correction")),
        )
    s["backlog"].extend(reserve)
    if isinstance(plan.get("strategy"), str) and plan["strategy"].strip():
        s["strategy"] = plan["strategy"].strip()
    if isinstance(plan.get("frontier"), list):
        s["frontier"] = [str(x).strip() for x in plan["frontier"] if str(x).strip()][:12]
    s["plans"].append(str(event.task.dir / "decision.json"))
    _queue_sims(ctx, jobs)
    if question.strip():
        s["questions"].append(question.strip())
    tasks = [task for d in decisions for task in _apply(ctx, d, "Researcher")]
    return tasks + [_explore(ctx, p) for p in proposals]


# ---------------------------------------------------------------- completion routing


def _intel_done(ctx: ContextProtocol, event: TaskDone | TaskFailed) -> None:
    s = ctx.state
    role = event.task.name
    entry = s["intel"][role]
    entry["task"] = event.task.id
    if isinstance(event, TaskFailed):
        entry.update(status="failed", error=str(event.error))
        if role == "scout":
            raise ValueError(f"Scout failed: {event.error}")
    else:
        entry.update(status="done", report=str(event.task.dir / INTEL[role][1]), summary=event.summary)
        if role == "scout":
            s["last_search_wall"] = ctx.wall_seconds
        if role == "scout" and (event.task.dir / _BASELINE).is_file():
            try:
                binfo = event.json(_BASELINE)
                if isinstance(binfo, dict) and binfo.get("runnable") is True:
                    _queue_baseline_if_idle(s, str(binfo.get("summary") or ""))
            except ValueError:
                pass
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


# Completions that only move background bookkeeping forward; they set ``replan`` themselves when it matters.
_QUIET = ("tick", "monitor")


def _completed(ctx: ContextProtocol, event: TaskDone | TaskFailed) -> list[Task]:
    s = ctx.state
    role = event.task.name
    handlers = {
        "evaluate": _scored,
        "sim": _sim_done,
        "verify_direction": _direction,
        "critic": _critic_done,
        "tick": _tick_done,
        "train": _train_done,
    }
    if role == "explorer":
        return _explored(ctx, event)
    if role in handlers:
        handlers[role](ctx, event)
    elif role in INTEL:
        _intel_done(ctx, event)
    elif role == "monitor":
        return _monitor_done(ctx, event)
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
    weights = f" · 权重 {winner['weights']}" if winner.get("weights") else ""
    return Finish(
        "budget_spent" if reason == "budget" else "completed",
        summary=f"{result} · {winner['id']} · score = {best['score']:.4f}{weights}",
        task_id=winner.get("code_task"),
    )


def _review(ctx: ContextProtocol) -> Task | None:
    s = ctx.state
    if s["reviewing"]:
        return None
    seen = s["measured"]
    cadence = ctx.inputs["review_cadence"]
    follow = not s["closing"] and s["review_after"] is not None and seen > s["review_after"]
    pulse = not s["closing"] and cadence > 0 and seen - s["last_review_at"] >= cadence
    if not (s["questions"] or follow or pulse):
        return None
    questions, s["questions"] = s["questions"], []
    if follow:
        questions.append("跟进上次复盘：新的实测是否改变了你的判断？哪些 case/算法仍被排反，哪些方向值得接续。")
        s["review_after"] = None
    if pulse and not questions:
        questions.append(
            "周期性广度与深度复盘：审视当前各根分支的深度与边际收益（gain_curve）、模型族覆盖及逐 Case 短板；"
            "指出是否过度集中在单一分支微调、被既有基线锚定或过早放弃了慢热路线，"
            "从第一性原理提出有潜力的独立方向。结合证据判断哪些路线值得继续深挖或融合。"
        )
    _refresh_maps(s)
    s["last_review_at"] = seen
    s["reviewing"] = True
    return _order(
        ctx,
        "critic",
        "独立复盘",
        f"Search breadth/depth map: {s['search_map']}. Root branches: {s['branches']}.\n" + "\n".join(questions),
        "review.md",
        meta={"questions": questions, "seen": seen},
    )


def _priority_branches(branches: dict) -> dict:
    """Keep active, unmeasured and shallow branches visible alongside top-scoring branches."""
    ordered = sorted(
        branches.items(),
        key=lambda kv: (
            0 if kv[1]["running"] or kv[1]["measured"] <= 1 else 1,
            -(kv[1]["best"] if kv[1]["best"] is not None else -1e9),
        ),
    )
    return dict(ordered[:16])


def _research(ctx: ContextProtocol) -> Task:
    s = ctx.state
    s.pop("waiting_for", None)
    s["planning"] = True
    s["replan"] = False
    _refresh_maps(s)
    feedback = s.pop("feedback", "")
    done_sims = [
        {k: v.get(k) for k in ("id", "requester", "purpose", "data", "error")}
        for v in s["sims"].values()
        if v["status"] in ("done", "failed")
    ][-10:]
    records = list(s["trainings"].values())
    live = [r for r in records if r["status"] in ("queued", "running", "stopping")]
    trainings = [_training_brief(r) for r in live + [r for r in records if r not in live][-5:]]
    complements = sorted(s["contrast"].items(), key=lambda kv: (-kv[1]["worst_wins"], -kv[1]["wins"]))[:8]
    branches = _priority_branches(s["branches"])
    m0 = s["candidates"]["M000"]
    m0_state = {"status": m0["status"], "score": m0.get("score"), "note": m0.get("summary")}
    intel_status = {r: v["status"] for r, v in s["intel"].items()}
    rejected = [(k, r["error"]) for k, r in s["candidates"].items() if r["status"] == "rejected"]
    return _order(
        ctx,
        "researcher",
        "自主选择下一批实验",
        f"Available coding slots: {_slots(ctx)}. Exploring: {s['exploring']}. Evaluating: {s['evaluating']}. "
        f"Waiting for evaluation: {s['queue']}. Starting repository M000: {m0_state}.\n"
        f"Pending verification: {list(s['verifying'])}. Recent rejections: {rejected[-3:]}. "
        "Supply ready backlog proposals for instant refill. If blocked, specify wait_for with the active ID.\n"
        f"Simulator jobs running: {s['sim_running']}, queued: {s['sim_queue']}. "
        f"Recent simulator results: {done_sims}.\n"
        f"Background trainings: {trainings}.\n"
        f"Search breadth/depth map: {s['search_map']}. Measured since the champion last improved: {s['since_best']}.\n"
        f"Root branches (depth, attempts, best, gain curve & latest note): {branches}.\n"
        f"Family portfolio: {s['portfolio']}.\n"
        f"Where others beat the champion case by case (wins on its worst cases first): {dict(complements)}.\n"
        f"Previous strategy: {s['strategy'] or '(none)'}. Frontier backlog of untested directions: {s['frontier']}.\n"
        f"Review in flight: {s['reviewing']}. Latest review: {s['reviews'][-1:]}. "
        f"Intel: {intel_status}. Feedback: {feedback}",
        "decision.json",
        meta={"correction": bool(feedback), "dispatch_priority": 1},
    )


def _wind_down(ctx: ContextProtocol) -> list[Task]:
    """On closing, drop queued trainings and ask running ones to save and exit so their checkpoints get scored."""
    s = ctx.state
    s["wound_down"] = True
    for tid in list(s["train_queue"]):
        _cancel(ctx, s["trainings"][tid], "收尾时尚未开始")
    for tid in s["train_running"]:
        rec = s["trainings"][tid]
        if rec["status"] == "running":
            _stop(ctx, rec, "evaluate", "run closing: save the best checkpoint and exit")
    s["review_due"] = []
    if not s["train_running"]:
        return []
    return [_tick(ctx, _seconds(ctx.inputs["closing_grace"], "closing_grace"), {"grace": True})]


def _fill_background(ctx: ContextProtocol, actions: list[Action]) -> None:
    s = ctx.state
    for name, cap in (("sim", "max_concurrent_sims"), ("train", "max_concurrent_trainings")):
        limit = ctx.inputs[cap]
        while s[name + "_queue"] and (not limit or len(s[name + "_running"]) < limit):
            actions.extend(_train_task(ctx) if name == "train" else [_sim_task(ctx)])
    if s["review_due"] and not s["monitoring"]:
        actions.append(_monitor(ctx))
    while s["backlog"] and _slots(ctx) > 0:
        actions.append(_explore(ctx, s["backlog"].pop(0)))


def _schedule(ctx: ContextProtocol, tasks: list[Task]) -> list[Action]:
    s = ctx.state
    cfg = ctx.inputs
    actions: list[Action] = list(tasks)
    while s["queue"] and len(s["evaluating"]) < cfg["max_concurrent_evals"]:
        actions.append(_evaluate(ctx))
    limit = cfg["max_candidates"]
    # Wait for budgeted candidates to finish exploring and background training before entering closing drain.
    if (
        limit
        and len(s["candidates"]) - 1 >= limit
        and not (s["exploring"] or s["verifying"] or s["train_queue"] or s["train_running"])
        and not s["closing"]
    ):
        s["closing"] = "budget"
    if not s["closing"]:
        _fill_background(ctx, actions)
    if review := _review(ctx):
        actions.append(review)
    intel = s["intel"]
    if s["closing"]:
        if not s["wound_down"]:
            actions.extend(_wind_down(ctx))
        # Simulator jobs are not awaited and Finish stops them; trainings get a grace period to save and exit.
        active = s["exploring"] or s["evaluating"] or s["queue"] or s["reviewing"] or s["planning"] or s["monitoring"]
        active = active or s["verifying"] or (s["train_running"] and not s["grace_over"])
        active = active or any(v["status"] == "running" for v in intel.values())
        if not active and not s["reporting"] and s["report"] is None:
            s["reporting"] = True
            report = {cid: r.get("report_score") for cid, r in s["candidates"].items() if r["status"] == "measured"}
            champion = s["candidates"][s["best"]["id"]] if s["best"] else {}
            champ_code = champion.get("code_task") or ("HEAD (M000)" if champion.get("id") == "M000" else None)
            actions.append(
                _order(
                    ctx,
                    "reporter",
                    "撰写最终报告",
                    f"Closing reason: {s['closing']}. Champion snapshot code task: {champ_code}. "
                    f"Champion trained weights: {champion.get('weights') or champion.get('inherited_weights')}. "
                    f"Scores on the report split '{cfg['report_split']}', disclosed only now: {report}. "
                    f"Champion metrics on that split: {champion.get('metrics', {}).get(cfg['report_split'])}.",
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
    _refresh_maps(ctx.state)
    path = ctx.paths.work_dir / "ledger.json"
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(_public(ctx), ensure_ascii=False, allow_nan=False), encoding="utf-8")
    tmp.replace(path)
    if redraw:
        ctx.publish(panels(ctx))


def _record_load(ctx: ContextProtocol, event: Event) -> None:
    s, now = ctx.state, ctx.wall_seconds
    load = s.setdefault("load", {"idle_slot_s": 0, "assigned_slot_s": 0, "jobs": {}})
    last = s.get("last_search_wall")
    s["last_search_wall"] = now
    if last is not None and not s["closing"] and not isinstance(event, Resumed):
        elapsed = max(0, now - last)
        load["idle_slot_s"] += _slots(ctx) * elapsed
        load["assigned_slot_s"] += len(s["exploring"]) * elapsed
    if isinstance(event, (TaskDone, TaskFailed)) and event.task.name in (
        "sim",
        "train",
        "evaluate",
        "explorer",
        "verify_direction",
    ):
        t = event.task
        job = load["jobs"].setdefault(t.name, {"count": 0, "queued_s": 0, "running_s": 0})
        job["count"] += 1
        job["running_s"] += event.duration
        if t.started_at is not None and t.created_at is not None:
            job["queued_s"] += max(0, t.started_at - t.created_at)


class Surrogate(Method):
    protected_path_inputs = ("evaluator_path",)

    def on_event(self, ctx: ContextProtocol, event: Event) -> list[Action]:
        tasks: list[Task] = []
        s = ctx.state
        if s and not isinstance(event, Started) and s["intel"]["scout"]["status"] == "done":
            _record_load(ctx, event)
        if isinstance(event, Started):
            _start(ctx)
        elif isinstance(event, Resumed):
            s.setdefault("verifying", {})
            s.setdefault("backlog", [])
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
                # One correction/retry order for an unusable or failed plan; if that also fails, surface Attention.
                if planned and not event.task.meta.get("correction"):
                    s["replan"] = True
                elif not planned or not _busy(s):
                    _publish(ctx)
                    return [Attention(str(error))]
            if not planned and event.task.name not in _QUIET:
                s["replan"] = True
        elif not isinstance(event, Resumed):
            return []
        actions = _schedule(ctx, tasks)
        quiet = isinstance(event, TaskDone) and event.task.name in ("researcher", "tick") and not actions
        _publish(ctx, redraw=not quiet)
        return actions
