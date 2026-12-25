"""One active order per node, with immutable version, dispatch and ancestry evidence."""

import json

from grove.api import Task, thaw_json_value

from .contracts import chain, effective_cfg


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
    cfg = effective_cfg(ctx)
    if n.get("experiment"):
        return ctx.state["nodes"][n["experiment"]]["remaining"]
    return cfg["max_nodes"] - ctx.state["allocated"]


def refs(children):
    return [child["task"] for child in children]


def snapshot(node):
    return {k: node.get(k) for k in ("scope", "commit", "review_base")}


def _unified_request(ctx, cfg, stage):
    profiles = thaw_json_value(cfg.get("profiles") or {})
    prof_name = None
    if profiles:
        if stage == "probe":
            prof_name = "quick" if "quick" in profiles else next(iter(profiles))
        elif stage == "train":
            prof_name = "full" if "full" in profiles else list(profiles)[-1]
    params = list(profiles.get(prof_name, ())) if prof_name else []
    rctx = ctx.state.get("research_ctx") or {}
    return {
        "evaluator": list(thaw_json_value(cfg["evaluator"])),
        "parameters": params,
        "profile": prof_name,
        "spec": cfg["spec"],
        "primary_metric": cfg["primary_metric"],
        "primary_direction": cfg["primary_direction"],
        "secondary_metric": cfg["secondary_metric"],
        "global_fixed": list(rctx.get("fixed") or ()),
    }


def _short(value, limit=26):
    line = " ".join(str(value or "").splitlines()[0:1]).strip()
    return line if len(line) <= limit else f"{line[: limit - 1]}…"


def _script_title(node, stage):
    rnd = int(node.get("round") or 0)
    if rnd == 0:
        return "基线完整训练（未改动模型）" if stage == "train" else "基线快速评测（未改动模型）"
    obj = _short(node.get("objective") or node["scope"])
    labels = {
        "check": f"检查模块 {node['scope']}（第 {rnd} 轮）",
        "compose": f"集成子模块至 {node['scope']}（第 {rnd} 轮）",
        "probe": f"快速评测第 {rnd} 轮模型（{obj}）",
        "train": f"完整训练第 {rnd} 轮候选模型（{obj}）",
    }
    return labels.get(stage, f"执行 {stage}（第 {rnd} 轮）")


def _agent_title(node, stage):
    rnd = int(node.get("round") or 0)
    scope = node["scope"]
    obj = _short(node.get("objective") or scope)
    labels = {
        "propose": f"提出第 {rnd} 轮并行研究假设",
        "select": f"筛选第 {rnd} 轮组合复测与长训候选",
        "plan": f"拆解模块 {scope} 改造方案（第 {rnd} 轮）",
        "investigate": f"调研模块 {scope} 接口与约束",
        "execute": f"改造模块 {scope}：{obj}",
        "review": f"审查模块 {scope} 集成改动",
    }
    return labels.get(stage, f"执行模块 {scope} 阶段 {stage}")


def script(ctx, node, stage, children=()):
    cfg = effective_cfg(ctx)
    req = {**snapshot(node), "base": node["base"], "stage": stage, "fixed": list(cfg["fixed_paths"])}
    command = stage if stage != "compose" else "check"
    if stage == "compose":
        req.update(commit=node["base"], review_base=None, children=[snapshot(child) for child in children])
        if node.get("sources"):
            req["combination"] = True
    else:
        req.update(
            id=node["id"],
            objective=node["objective"],
            report=node.get("report"),
            sources=node.get("sources"),
        )
        raw_argv = list(cfg[stage + "_cmd"])
        if ctx.state.get("research_mode") and (not raw_argv or raw_argv == ["__unified_train__"]):
            req["argv"] = []
            req["unified"] = _unified_request(ctx, cfg, stage)
        else:
            req["argv"] = raw_argv
    res = None
    if stage != "compose":
        res = thaw_json_value(cfg[stage + "_resources"]) or None
    return Task(
        kind="script",
        name=stage,
        title=_script_title(node, stage),
        meta=ticket(node, stage),
        argv=["$GROVE_PYTHON", "-I", str(ctx.paths.method_dir / "runner.py")],
        env={"GENESIS_REQUEST": encode(req)},
        workdir={"from": req["commit"], "parents": refs(children)},
        resources=res,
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
    cfg = effective_cfg(ctx)
    main = s["nodes"][s["current"]["id"]]
    data = {
        "main": {k: main.get(k) for k in ("id", "commit", "probe", "scores")},
        "frontier": s["front"],
        "max_branches": node["limit"],
        "recent_outcomes": s["history"][-(cfg["max_branches"] + 2) :],
    }
    if stage == "select":
        data["singles"] = _evidence(ctx, [key for key in s["experiments"] if s["nodes"][key]["stage"] == "screened"])
    return data


def agent(ctx, node, stage):
    cfg = effective_cfg(ctx)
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
    rctx = state.get("research_ctx")
    if isinstance(rctx, dict):
        data["baseline_evidence"] = rctx.get("baseline")
        data["baseline_noise_std"] = rctx.get("baseline_std")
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
        title=_agent_title(node, stage),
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
