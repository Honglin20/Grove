"""The per-proposal loop. A Worker owns a hypothesis across multiple isolated tasks."""

import hashlib
import json

from grove.api import ArtifactSource, CollectRecord, TaskFailed, collect_records

from . import prompts
from .measurements import aggregate, digest, require, validate

TERMINAL = {"completed", "failed", "abandoned"}


def text(value, field):
    require(isinstance(value, str) and value.strip(), f"Missing {field}")
    return value.strip()


def receipt(event, filename):
    data = event.json(filename)
    require(
        isinstance(data, dict) and type(data.get("dispatch")) is int and data["dispatch"] == event.task.dispatch,
        f"{filename}: missing JSON or stale dispatch",
    )
    return data


def notice(s, **message):
    s["message_seq"] += 1
    s["inbox"].append({"seq": s["message_seq"], **message})


def launch(ctx, proposal, source, background):
    s = ctx.state
    parent = proposal["parent_worker_id"]
    ancestor = s["workers"].get(parent)
    require(parent is None or (ancestor and ancestor["stage"] == "completed"), "Parent must be completed or null")
    wid = f"W{len(s['workers']) + 1:04d}"
    base = ancestor["commit"] if ancestor else s["root"]
    w = {
        "id": wid,
        "parent": parent,
        "assignment": text(proposal["assignment"], "assignment"),
        "description": text(proposal["description"], "description"),
        "assignment_path": source,
        "parent_summary": ancestor["report"] if ancestor else None,
        "base": base,
        "background": text(background, "reviewer background"),
        "parent_evidence": {
            "archive": ancestor["archive"],
            "handoff": ancestor["memory"],
            "runs": prompts.run_history(ancestor),
        }
        if ancestor
        else None,
        "memory": "",
        "commit": base,
        "code_task": ancestor["code_task"] if ancestor else None,
        "turn": 0,
        "runs": [],
        "retained": [],
        "checkpoints": {},
        "reviews": [],
        "approved": None,
    }
    s["workers"][wid] = w
    notice(s, accepted=wid, description=w["description"])
    return prompts.work(ctx, w, "implement")


def _terminate(ctx, w, stage, reason=None):
    w["stage"] = stage
    w["error"] = reason
    notice(ctx.state, worker=w["id"], status=stage, report=w.get("report"), result=w.get("result"), error=reason)
    ctx.headline(f"{w['id']} · {stage} · {w['description']}", notify=True)
    return []


def _queue(ctx, w, d):
    require(w["approved"] == w["commit"], "Request independent review before measuring")
    profile = d.get("profile")
    profiles = ctx.inputs["profiles"]
    require((not profiles and profile is None) or profile in profiles, "Select one of the allowed profiles")
    w["profile"] = profile
    w["stage"] = "queued"
    ctx.state["queue"].append(w["id"])
    return []


def refill(ctx):
    s = ctx.state
    limit = s["limits"]["max_parallel_evaluations"]
    busy = sum(w["stage"] == "evaluate" for w in s["workers"].values())
    tasks = []
    while s["queue"] and (limit is None or busy < limit):
        w = s["workers"][s["queue"].pop(0)]
        tasks.append(prompts.evaluate(ctx, w))
        busy += 1
    return tasks


def _auto_report(w, result):
    lead = w.get("draft_report") or w.get("memory") or w["description"]
    pri = ", ".join(f"{k}={v}" for k, v in (result.get("primary") or {}).items())
    aux = ", ".join(f"{k}={v}" for k, v in (result.get("auxiliary") or {}).items())
    metrics_line = f"Primary metrics: {pri}" + (f" | Auxiliary: {aux}" if aux else "")
    return f"{lead}\n\n{metrics_line}".strip()


def _auto_complete_measured(ctx, w, event):
    result = aggregate(
        ctx.state["spec"],
        [
            r
            for r in w["runs"]
            if r["number"] in w["retained"] and r["commit"] == w["commit"] and r["status"] == "succeeded"
        ],
    )
    report = _auto_report(w, result)
    w["pending"] = {"status": "completed", "report": report, "result": result}
    w["stage"] = "archive"
    w["turn"] += 1
    cfg = {
        "spec": ctx.inputs["spec"],
        "report_text": report,
        "report_digest": hashlib.sha256(report.encode()).hexdigest(),
        "status": "completed",
        "runs": [
            [r["number"], r["dir"], digest(r["metrics"])]
            for r in w["runs"]
            if result and r["number"] in result["selected_runs"]
        ],
        "result_digest": digest(result),
    }
    return [
        prompts.script(
            ctx,
            "archive",
            cfg,
            "HEAD",
            title=f"归档提案 {w['id']}（{prompts._short(w['description'])}）",
            meta={"worker": w["id"], "turn": w["turn"]},
        )
    ]


def _measured(ctx, w, event):
    m = event.task.meta
    require(m["commit"] == w["commit"] == w["approved"] and m["number"] == len(w["runs"]) + 1, "Stale run")
    record = {
        "number": m["number"],
        "commit": w["commit"],
        "task_id": event.task.id,
        "dir": str(event.task.dir),
        "profile": w["profile"],
        "log": str(event.task.dir / f"run-{m['number']}" / "execution.log"),
        "runner_log": str(event.log_path or ""),
        "status": "failed",
    }
    w["runs"].append(record)
    out = event.output_json
    try:
        if isinstance(event, TaskFailed):
            raise ValueError(out.get("error") or str(event.error))
        require(out.get("commit") == w["commit"] and out.get("number") == m["number"], "Missing measurement receipt")
        metrics = json.loads(out["measurement"])
        validate(metrics, ctx.state["spec"]["metrics_schema"])
        record.update(status="succeeded", metrics=metrics)
        w["retained"].append(m["number"])
        w["checkpoints"][str(m["number"])] = {
            "task": w["code_task"],
            "commit": w["commit"],
            "retained": list(w["retained"]),
        }
        w["error"] = None
    except (KeyError, TypeError, ValueError) as exc:
        w["error"] = record["error"] = str(exc)
    if (
        w["error"] is None
        and ctx.inputs.get("auto_complete_evaluation", True)
        and not w.get("follow_up")
        and not ctx.inputs["profiles"]
    ):
        return _auto_complete_measured(ctx, w, event)
    return [prompts.work(ctx, w, "decide")]


def _rollback(ctx, w, n):
    require(type(n) is int, "Expected integer run number")
    point = w["checkpoints"].get(str(n))
    require(point, "Unknown successful checkpoint")
    w.update(
        code_task=point["task"],
        commit=point["commit"],
        approved=point["commit"],
        retained=list(point["retained"]),
        review=w["approvals"][point["commit"]],
    )
    return [prompts.work(ctx, w, "decide")]


def _close(ctx, w, d, event):
    report = text(d.get("report"), "report")
    stage = d["status"]
    require(stage in TERMINAL - {"failed"}, "Expected completed or abandoned")
    result = None
    if stage == "completed":
        require(w["commit"] == w["approved"], "Cannot complete unapproved code")
        result = aggregate(
            ctx.state["spec"],
            [
                r
                for r in w["runs"]
                if r["number"] in w["retained"] and r["commit"] == w["commit"] and r["status"] == "succeeded"
            ],
        )
    w["pending"] = {"status": stage, "report": report, "result": result}
    w["stage"] = "archive"
    w["turn"] += 1
    cfg = {
        "spec": ctx.inputs["spec"],
        "decision": str(event.task.dir / "decision.json"),
        "report_digest": hashlib.sha256(report.encode()).hexdigest(),
        "status": stage,
        "runs": [
            [r["number"], r["dir"], digest(r["metrics"])]
            for r in w["runs"]
            if result and r["number"] in result["selected_runs"]
        ],
        "result_digest": digest(result),
    }
    return [
        prompts.script(
            ctx,
            "archive",
            cfg,
            "HEAD",
            title=f"归档提案 {w['id']}（{prompts._short(w['description'])}）",
            meta={"worker": w["id"], "turn": w["turn"]},
        )
    ]


def _decide(ctx, w, event):
    d = receipt(event, "decision.json")
    w["memory"] = text(event.summary, "Worker handoff in grove_done summary")
    w["error"] = None
    action = d["action"]
    if action == "complete_worker" and d["status"] == "abandoned":
        return _close(ctx, w, d, event)
    if w["stage"] == "implement":
        require(
            action == "request_review" and event.commit and event.commit.base_commit == w["commit"],
            "Expected request_review on the assigned worktree",
        )
        prof = d.get("profile")
        profiles = ctx.inputs["profiles"]
        require(prof is None or prof in profiles, "Select one of the allowed profiles")
        draft = d.get("report").strip() if isinstance(d.get("report"), str) else ""
        w.update(
            code_task=event.task.id,
            commit=event.commit.head_commit,
            approved=None,
            retained=[],
            requested_profile=prof,
            follow_up=bool(d.get("follow_up", False)),
            draft_report=draft,
        )
        return [prompts.work(ctx, w, "review")]
    if action == "request_review":
        require(w["approved"] is None, "Commit is already approved")
        return [prompts.work(ctx, w, "review")]
    if action == "evaluate":
        return _queue(ctx, w, d)
    if action == "revise":
        return [prompts.work(ctx, w, "implement")]
    if action == "rollback":
        return _rollback(ctx, w, d["run"])
    if action == "complete_worker":
        return _close(ctx, w, d, event)
    raise ValueError("Unknown Worker action")


def _review(ctx, w, event):
    d = receipt(event, "review.json")
    require(d["commit"] == event.task.meta["commit"] == w["commit"], "Wrong reviewed commit")
    require(d["decision"] in ("approved", "changes_requested"), "Invalid review decision")
    w["review"] = {
        "decision": d["decision"],
        "commit": w["commit"],
        "findings": text(d["findings"], "findings"),
        "path": str(event.task.dir / "review.json"),
    }
    w["reviews"].append(w["review"])
    w["error"] = None
    if d["decision"] == "approved":
        w["approved"] = w["commit"]
        w.setdefault("approvals", {})[w["commit"]] = w["review"]
        profiles = ctx.inputs["profiles"]
        req_prof = w.get("requested_profile")
        if not profiles or req_prof in profiles:
            return _queue(ctx, w, {"profile": req_prof})
        return [prompts.work(ctx, w, "decide")]
    return [prompts.work(ctx, w, "implement")]


def _archived(ctx, w, event):
    if event.output_json.get("status") != w["pending"]["status"]:
        return _terminate(ctx, w, "failed", "Missing archive receipt")
    pending = w.pop("pending")
    w.update(
        archive=str(event.task.dir),
        report_path=str(event.task.dir / "report.md"),
        report=pending["report"],
        result=pending["result"],
    )
    res = pending["result"]
    sel_runs = set(res["selected_runs"]) if isinstance(res, dict) and "selected_runs" in res else set()
    eval_tids = [r["task_id"] for r in w["runs"] if r.get("task_id") and (not sel_runs or r["number"] in sel_runs)]
    fields = {"description": w["description"], "assignment": w["assignment"]}
    if isinstance(res, dict):
        fields["primary_metrics"] = res["primary"]
        fields["auxiliary_metrics"] = res["auxiliary"]
        fields.update(res["primary"])
    collect_records(
        ctx,
        CollectRecord(
            key=w["id"],
            source_task_id=w["code_task"],
            eval_task_ids=[*eval_tids, event.task.id],
            parent_key=w["parent"] or "baseline",
            outcome=pending["status"],
            fidelity={"profile": w.get("profile") or "default"},
            fields=fields,
            artifacts={"report": ArtifactSource(path="report.md", task_id=event.task.id, optional=True)},
            merge=True,
        ),
    )
    return _terminate(ctx, w, pending["status"])


def advance(ctx, event):
    w = ctx.state["workers"][event.task.meta["worker"]]
    stage = w["stage"]
    if event.task.meta["turn"] != w["turn"] or event.task.name != stage:
        ctx.log(f"Ignored stale event {event.task.id}")
        return []
    if stage == "evaluate":
        return _measured(ctx, w, event)
    if isinstance(event, TaskFailed) and stage != "review":
        return _terminate(ctx, w, "failed", event.output_json.get("error") or str(event.error))
    try:
        if isinstance(event, TaskFailed):
            raise ValueError(str(event.error))
        handler = {"implement": _decide, "decide": _decide, "review": _review, "archive": _archived}[stage]
        tasks = handler(ctx, w, event)
    except (ValueError, KeyError, TypeError) as exc:
        if stage == "review" and w.get("retry"):
            w.update(error=f"Review failed: {exc}", retry=False)
            return [prompts.work(ctx, w, "decide")]
        if w.get("retry"):
            return _terminate(ctx, w, "failed", str(exc))
        w.update(retry=True, error=str(exc))
        ctx.log(f"{w['id']} rejected {stage} receipt: {exc}")
        return [prompts.work(ctx, w, stage)]
    w["retry"] = False
    return tasks
