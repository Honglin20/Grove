"""Recursive decomposition within one Grove run. Only measured whole models advance the version."""

import json

from grove.api import Attention, Finish, Method, Note, Resumed, Started, TaskFailed, thaw_json_value

from . import orders, research
from .contracts import admit, children, gate, objective, rank, require, text, validate_config
from .panels import publish


def _outcome(ctx, node, status, reason):
    s = ctx.state
    if node.get("experiment"):
        return research.complete(ctx, node, status, reason)
    node.update(stage=status, outcome=reason)
    research.record(s, node)
    ctx.headline(f"Round {s['round']} · {status} · {reason}", notify=True)
    if ctx.inputs.get("mode") == "research":
        return research.begin(ctx)
    if s["round"] >= ctx.inputs["max_rounds"]:
        if not s["front"]:
            return [Finish("completed", "No feasible measured network. Retain the original model.")]
        best = max(s["front"], key=lambda p: rank(ctx.inputs, p["scores"]))
        s["best"] = best["id"]
        return [
            Finish(
                "completed",
                f"Recommended {best['id']} {best['scores']}. Pareto: " + ", ".join(p["id"] for p in s["front"]),
                task_id=best["task"],
            )
        ]
    s.update(allocated=0, round=s["round"] + 1)
    root = orders.node(s, "manager", ctx.inputs["module_root"], ctx.inputs["goal"])
    return [orders.agent(ctx, root, "plan")]


def _measure(ctx, n, stage, out):
    cfg = ctx.inputs
    s = ctx.state
    if n["round"] == 0 and stage == "probe":
        s["current"] = {"id": n["id"], "commit": out["commit"], "task": None}
        n.update(base=out["commit"], commit=out["commit"])
        s["contexts"] = out["contexts"]
    require(out["commit"] == n["commit"], "Wrong measurement revision")
    metrics = out["metrics"]
    require(isinstance(metrics, dict), "Expected measurement object")
    n[stage] = metrics
    # The control needs a full score even when below the candidate shortlisting threshold.
    screen = n["round"] != 0 or cfg.get("mode") != "research"
    if stage == "probe":
        if "score_source" not in s:
            key = cfg["primary_metric"]
            s["score_source"] = key if cfg["train_cmd"] or key in metrics else "proxy_score"
        n["contexts"] = out["contexts"]
        blocked = gate(cfg, metrics, screen=screen)
        if blocked:
            return _outcome(ctx, n, "rejected", blocked)
        if n.get("experiment"):
            return research.complete(ctx, n, "screened", "Awaiting shortlist")
        if cfg["train_cmd"]:
            return [orders.script(ctx, n, "train")]
    elif gate(cfg, {**n["probe"], **{k: v for k, v in metrics.items() if k in ("params", "latency_ms")}}, screen=False):
        return _outcome(ctx, n, "rejected", "Training measurement violates model limits")
    n["scores"] = objective(cfg, n["probe"], n.get("train", {}), s["score_source"])
    if n.get("experiment"):
        return research.complete(ctx, n, "measured", "Full evaluation completed")
    point = {k: n[k] for k in ("id", "commit", "task", "scores")}
    if not admit(cfg, s, point):
        return _outcome(ctx, n, "rejected", "Dominated or equal to a previous model")
    s["current"] = point
    s["contexts"] = n.pop("contexts")
    return _outcome(ctx, n, "accepted", f"Pareto {point['scores']}")


def _settle(ctx, n, success, reason):
    n["stage"] = "accepted" if success else "rejected"
    if not success:
        n["error"] = reason
    if n["parent"] is None:
        if success:
            return [orders.script(ctx, n, "probe")]
        return _outcome(ctx, n, "rejected", reason)
    nodes = ctx.state["nodes"]
    parent = nodes[n["parent"]]
    batch = [nodes[key] for key in parent["children"]]
    if any(item["stage"] not in ("accepted", "rejected") for item in batch):
        return []
    rejected = [item for item in batch if item["stage"] == "rejected"]
    if rejected:
        return _retry(ctx, parent, "; ".join(f"{x['scope']}: {x['error']}" for x in rejected))
    return [orders.script(ctx, parent, "compose", batch)]


def _retry(ctx, n, reason):
    ctx.log(f"{n['id']} {n['stage']} attempt {n['attempt']}: {reason}")
    n.setdefault("failures", []).append({"stage": n["stage"], "reason": reason, "commit": n["commit"]})
    if n["round"] == 0:
        if n["stage"] == "probe":
            ctx.state.pop("score_source", None)
        ctx.state["baseline_retry"] = n["stage"]
        return [
            Attention(f"Baseline {n['stage']} failed: {reason}. Resume after fixing environment or start a new run.")
        ]
    if n["role"] == "coordinator":
        return research.retry(ctx, n, reason)
    if n.get("sources") or n["stage"] in ("probe", "train") or n["attempt"] > ctx.inputs["max_retries"]:
        n["failed"] = True
        return _settle(ctx, n, False, reason)
    if n["role"] == "manager" and not orders.remaining(ctx, n):
        n["failed"] = True
        return _settle(ctx, n, False, f"Node budget exhausted. {reason}")
    n.update(attempt=n["attempt"] + 1, error=reason, commit=n["base"], review_base=None, question=None, findings=None)
    return [orders.agent(ctx, n, "plan" if n["role"] == "manager" else "execute")]


def _plan(ctx, n, d):
    action = d["action"]
    if action == "reject":
        return _settle(ctx, n, False, text(d.get("reason"), "reason"))
    if action == "investigate":
        require(not n.get("question"), "One investigation per attempt")
        n["question"] = text(d.get("question"), "question")
        return [orders.agent(ctx, n, "investigate")]
    require(action == "delegate", "Expected delegate, investigate or reject")
    s = ctx.state
    plan = children(ctx.inputs, n, d.get("children"), orders.remaining(ctx, n))
    batch = [orders.node(s, parent=n, **item) for item in plan]
    n.update(stage="waiting", children=[item["id"] for item in batch])
    return [orders.agent(ctx, item, "plan" if item["role"] == "manager" else "execute") for item in batch]


def _agent(ctx, n, event):
    d = event.json("decision.json")
    require(
        isinstance(d, dict) and type(d.get("dispatch")) is int and d["dispatch"] == event.task.dispatch,
        "Invalid decision.json or obsolete dispatch",
    )
    if n["role"] == "coordinator":
        return research.coordinate(ctx, n, d)
    if n["stage"] == "plan":
        return _plan(ctx, n, d)
    if n["stage"] == "investigate":
        n["findings"] = text(d.get("findings"), "findings")
        return [orders.agent(ctx, n, "plan")]
    info = event.commit
    if n["stage"] == "execute":
        report = text(d.get("report"), "report")
        if d["action"] == "blocked":
            return _settle(ctx, n, False, report)
        require(
            d["action"] == "submit" and info and info.base_commit == n["base"], "Expected an implementation snapshot"
        )
        n.update(commit=info.head_commit, task=event.task.id, report=report, files=list(info.changed_files))
        return [orders.script(ctx, n, "check")]
    return _review(ctx, n, d, event)


def _review(ctx, n, d, event):
    info = event.commit
    reason = text(d.get("reason"), "reason")
    if d["action"] == "reject":
        return _settle(ctx, n, False, reason)
    if d["action"] == "revise":
        if n.get("sources"):
            return _settle(ctx, n, False, reason)
        return _retry(ctx, n, reason)
    require(
        d["action"] == "accept" and info and info.base_commit == n["commit"],
        "Expected acceptance on integrated revision",
    )
    require(set(info.changed_files) <= {n["scope"] + "/CONTEXT.md"}, "Manager can only update the local contract")
    n.update(task=event.task.id, review_base=n["commit"], commit=info.head_commit, report=reason)
    return _settle(ctx, n, True, reason)


def _task(ctx, n, event):
    if isinstance(event, TaskFailed):
        return _retry(ctx, n, str(event.output_json.get("error") or event.error))
    if event.task.role:
        return _agent(ctx, n, event)
    out = thaw_json_value(event.output_json)
    if n["stage"] == "compose":
        n.update(commit=text(out["commit"], "integration version"), files=out["files"])
        return [orders.script(ctx, n, "check")]
    if n["stage"] == "check":
        require(out["commit"] == n["commit"], "Wrong checked revision")
        n["check"] = out["metrics"]
        require(n["check"].get("ok") is True, "Local check failed: " + json.dumps(n["check"])[:800])
        if n["role"] == "executor":
            return _settle(ctx, n, True, n["report"])
        return [orders.agent(ctx, n, "review")]
    return _measure(ctx, n, n["stage"], out)


def _advance(ctx, event):
    s = ctx.state
    if isinstance(event, Started):
        try:
            validate_config(ctx.inputs)
        except ValueError as exc:
            return [Finish("invalid_config", str(exc))]
        s.update(
            round=0, allocated=0, nodes={}, front=[], history=[], notes=[], contexts={}, current={"commit": "HEAD"}
        )
        baseline = orders.node(s, "baseline", ctx.inputs["module_root"], ctx.inputs["goal"])
        baseline["task"] = None
        s["baseline"] = baseline["id"]
        return [orders.script(ctx, baseline, "probe")]
    if isinstance(event, Note):
        s["notes"].append(event.text)
        return []
    if isinstance(event, Resumed):
        stage = s.pop("baseline_retry", None)
        return [orders.script(ctx, s["nodes"][s["baseline"]], stage)] if stage else []
    meta = event.task.meta
    n = s["nodes"][meta["node"]]
    if n["step"] != meta["step"] or n["stage"] != event.task.name:
        ctx.log(f"Ignored stale task {event.task.id}")
        return []
    n.setdefault("evidence", []).append({"task": event.task.id, "stage": n["stage"], "dir": str(event.task.dir)})
    try:
        return _task(ctx, n, event)
    except (KeyError, ValueError, TypeError) as exc:
        return _retry(ctx, n, str(exc))


class GenesisNAS(Method):
    def on_event(self, ctx, event):
        actions = _advance(ctx, event)
        if "nodes" in ctx.state:
            publish(ctx)
        return actions
