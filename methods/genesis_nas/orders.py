"""One active order per node, with immutable version, dispatch and ancestry evidence."""

import json

from grove.api import Task

from .contracts import chain


def encode(data):
    return json.dumps(data, allow_nan=False, ensure_ascii=False)


def ticket(node, stage):
    node["stage"] = stage
    node["step"] += 1
    meta = {"node": node["id"], "step": node["step"], "round": node["round"]}
    if node.get("experiment"):
        meta["experiment"] = node["experiment"]
    return meta


def remaining(ctx, n):
    if n.get("experiment"):
        return ctx.state["nodes"][n["experiment"]]["remaining"]
    return ctx.inputs["max_nodes"] - ctx.state["allocated"]


def refs(children):
    return [child["task"] for child in children]


def snapshot(node):
    return {k: node.get(k) for k in ("scope", "commit", "review_base")}


def script(ctx, node, stage, children=()):
    cfg = ctx.inputs
    req = {**snapshot(node), "base": node["base"], "stage": stage, "fixed": list(cfg["fixed_paths"])}
    command = stage if stage != "compose" else "check"
    if stage == "compose":
        req.update(commit=node["base"], review_base=None, children=[snapshot(child) for child in children])
        if node.get("sources"):
            req["combination"] = True
    else:
        req["argv"] = list(cfg[stage + "_cmd"])
    return Task(
        kind="script",
        name=stage,
        meta=ticket(node, stage),
        argv=["$GROVE_PYTHON", "-I", str(ctx.paths.method_dir / "runner.py")],
        env={"GENESIS_REQUEST": encode(req)},
        workdir={"from": req["commit"], "parents": refs(children)},
        resources=(cfg[stage + "_resources"] or None) if stage != "compose" else None,
        timeout=cfg[command + "_timeout"],
    )


def _evidence(ctx, ids):
    return [
        {
            k: ctx.state["nodes"][i].get(k)
            for k in ("id", "objective", "scope", "commit", "files", "report", "check", "error", "task", "probe")
        }
        for i in ids
    ]


def _coordination(ctx, node, stage):
    s = ctx.state
    main = s["nodes"][s["current"]["id"]]
    data = {
        "main": {k: main.get(k) for k in ("id", "commit", "probe", "scores")},
        "frontier": s["front"],
        "max_branches": node["limit"],
        "recent_outcomes": s["history"][-(ctx.inputs["max_branches"] + 2) :],
    }
    if stage == "select":
        data["singles"] = _evidence(ctx, [key for key in s["experiments"] if s["nodes"][key]["stage"] == "screened"])
    return data


def agent(ctx, node, stage):
    cfg = ctx.inputs
    state = ctx.state
    meta = ticket(node, stage)
    scope = node["scope"]
    role = {"execute": "executor", "investigate": "investigator"}.get(stage, "manager")
    child_info = _evidence(ctx, node.get("sources", node["children"]))
    data = {
        **meta,
        "phase": stage,
        "scope": scope,
        "objective": node["objective"],
        "base": node["base"],
        "repository": str(ctx.paths.project_dir),
        "frozen": list(cfg["fixed_paths"]),
        "contracts": {p: state["contexts"][p] for p in chain(scope) if p in state["contexts"]},
        "attempt": node["attempt"],
        "previous_error": node.get("error"),
        "question": node.get("question"),
        "investigation": node.get("findings"),
        "guidance": state["notes"],
        "score_source": state.get("score_source"),
        "metrics": {
            k: cfg[k]
            for k in (
                "primary_metric",
                "primary_direction",
                "secondary_metric",
                "secondary_direction",
                "max_params",
                "max_latency_ms",
                "proxy_threshold",
            )
        },
    }
    workdir = None
    if stage in ("propose", "select"):
        data.update(_coordination(ctx, node, stage))
    if stage == "plan":
        data.update(
            depth=node["depth"],
            max_depth=cfg["max_depth"],
            max_children=cfg["max_children"],
            remaining_nodes=remaining(ctx, node),
            prior_children=child_info,
            frontier=state["front"],
            recent_outcomes=state["history"][-5:],
        )
    if stage == "review":
        data.update(children=child_info, candidate=node["commit"], check=node["check"], changed=node["files"])
        if node.get("sources"):
            data["combination_sources"] = node["sources"]
        workdir = {"from": node["commit"], "parents": refs(child_info)}
    if stage == "execute":
        workdir = {"from": node["base"]}
    return Task(
        kind="agent",
        role=role,
        name=stage,
        brief=encode(data),
        meta=meta,
        deliverables=["decision.json"],
        workdir=workdir,
    )


def node(state, role, scope, objective, parent=None):
    name = f"N{len(state['nodes']) + 1:04d}"
    base = parent["base"] if parent else state["current"]["commit"]
    item = {
        "id": name,
        "scope": scope,
        "objective": objective,
        "role": role,
        "base": base,
        "commit": base,
        "depth": parent["depth"] + 1 if parent else 0,
        "round": state["round"],
        "step": 0,
        "attempt": 1,
        "children": [],
        "parent": parent["id"] if parent else None,
        "ancestor": state["current"].get("id") if not parent else None,
    }
    state["nodes"][name] = item
    if parent and parent.get("experiment"):
        item["experiment"] = parent["experiment"]
        state["nodes"][item["experiment"]]["remaining"] -= 1
    state["allocated"] += 1
    return item
