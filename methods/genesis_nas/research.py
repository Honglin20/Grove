"""Round barriers for independent hypotheses. Only measured finalists may advance the main model."""

from grove.api import ArtifactSource, CollectRecord, Finish, collect_records

from . import orders
from .contracts import admit, effective_cfg, rank, require, text


def _finish(ctx, reason):
    s = ctx.state
    if not s["front"]:
        return [Finish("completed", f"{reason} No feasible measured network. Retain the original model.")]
    main = s["current"]
    s["best"] = main["id"]
    archive = ", ".join(p["id"] for p in s["front"])
    return [
        Finish(
            "completed", f"{reason} Recommended {s['best']} {main['scores']}. Pareto: {archive}", task_id=main["task"]
        )
    ]


def begin(ctx):
    s, cfg = ctx.state, effective_cfg(ctx)
    if s["round"] >= cfg["max_rounds"]:
        return _finish(ctx, "Round limit.")
    s.update(round=s["round"] + 1, allocated=0, experiments=[], finalists=[])
    planner = orders.node(s, "coordinator", cfg["module_root"], cfg["goal"])
    # Each independent experiment needs a manager and at least one executor.
    planner["limit"] = min(cfg["max_branches"], (cfg["max_nodes"] - 1) // 2)
    s["coordinator"] = planner["id"]
    return [orders.agent(ctx, planner, "propose")]


def _model(ctx, objective):
    s, cfg = ctx.state, effective_cfg(ctx)
    n = orders.node(s, "manager", cfg["module_root"], objective)
    n["experiment"] = n["id"]
    s["experiments"].append(n["id"])
    return n


def _propose(ctx, planner, decision):
    cfg = effective_cfg(ctx)
    if decision["action"] == "stop":
        reason = text(decision.get("reason"), "reason")
        planner.update(stage="accepted", outcome=reason)
        return _finish(ctx, reason)
    items = decision.get("hypotheses")
    require(decision["action"] == "propose" and isinstance(items, list), "Expected a list of hypotheses")
    require(0 < len(items) <= planner["limit"], "Hypothesis count exceeds branch or node budget")
    goals = [text(item, "hypothesis") for item in items]
    require(len(set(goals)) == len(goals), "Duplicate hypotheses")
    # Fixed quotas prevent the fastest agent from exhausting a slower experiment's nodes.
    budget = cfg["max_nodes"] - 1
    if cfg["try_combination"] and len(goals) > 1 and budget > 2 * len(goals):
        budget -= 1
    quota, extras = divmod(budget, len(goals))
    planner.update(stage="waiting", attempt=1, error=None)
    batch = []
    for i, goal in enumerate(goals):
        n = _model(ctx, goal)
        n["remaining"] = quota + int(i < extras) - 1
        batch.append(orders.agent(ctx, n, "plan"))
    return batch


def _experiments(s):
    return [s["nodes"][key] for key in s["experiments"]]


def _screened(s):
    return [n for n in _experiments(s) if n["stage"] == "screened"]


def _select(ctx, planner, decision):
    reason = text(decision.get("reason"), "reason")
    if decision["action"] == "skip":
        planner["outcome"] = reason
        return _train(ctx)
    ids = decision.get("sources")
    require(decision["action"] == "combine" and isinstance(ids, list) and len(ids) == 2, "Expected a pair or skip")
    # Use proposal order, independent of completion order or which ID the manager wrote first.
    singles = _screened(ctx.state)
    sources = [n for n in singles if n["id"] in ids and n["base"] == planner["base"]]
    require(len(sources) == 2, "Choose two distinct eligible singles on this base")
    contract = planner["scope"] + "/CONTEXT.md"
    files = [{f.casefold() for f in n["files"] if f != contract} for n in sources]
    require(files[0].isdisjoint(files[1]), "Conflicting files. Choose a different pair or skip")
    combo = _model(ctx, reason)
    combo["sources"] = [n["id"] for n in sources]
    combo["best_single"] = max(singles, key=lambda n: n["probe"]["proxy_score"])["id"]
    planner.update(stage="waiting", outcome=reason)
    return [orders.script(ctx, combo, "compose", sources)]


def coordinate(ctx, planner, decision):
    if planner["stage"] == "propose":
        return _propose(ctx, planner, decision)
    return _select(ctx, planner, decision)


def retry(ctx, planner, reason):
    cfg = effective_cfg(ctx)
    if planner["attempt"] <= cfg["max_retries"]:
        planner.update(attempt=planner["attempt"] + 1, error=reason)
        return [orders.agent(ctx, planner, planner["stage"])]
    selecting = planner["stage"] == "select"
    planner.update(stage="rejected", outcome=reason, failed=True)
    return _train(ctx) if selecting else [Finish("planning_failed", reason)]


def _train(ctx):
    s, cfg = ctx.state, effective_cfg(ctx)
    planner = s["nodes"][s["coordinator"]]
    if not planner.get("failed"):
        planner["stage"] = "accepted"
    # Stable sort keeps the simpler single ahead of an equal combination.
    ranked = sorted(_screened(s), key=lambda n: -n["probe"]["proxy_score"])
    cutoff = cfg["train_top_k"]
    for n in ranked[cutoff:]:
        n.update(stage="screened_out", outcome="Outside the full-training budget")
    s["finalists"] = [n["id"] for n in ranked[:cutoff]]
    if not s["finalists"]:
        return _resolve(ctx)
    return [orders.script(ctx, n, "train") for n in ranked[:cutoff]]


def complete(ctx, node, stage, reason):
    """Wait for every sibling, including rejections, before moving to the next phase."""
    s, cfg = ctx.state, effective_cfg(ctx)
    node.update(stage=stage, outcome=reason)
    if s["finalists"]:
        if any(s["nodes"][key]["stage"] == "train" for key in s["finalists"]):
            return []
        return _resolve(ctx)
    if any(n["stage"] not in ("screened", "rejected") for n in _experiments(s)):
        return []
    if not node.get("sources") and cfg["try_combination"] and len(_screened(s)) >= 2:
        planner = s["nodes"][s["coordinator"]]
        if s["allocated"] < cfg["max_nodes"]:
            return [orders.agent(ctx, planner, "select")]
        planner["outcome"] = "No node budget for combination"
    return _train(ctx)


def _resolve(ctx):
    s, cfg = ctx.state, effective_cfg(ctx)
    for key in s["finalists"]:
        n = s["nodes"][key]
        if n["stage"] == "measured":
            admit(cfg, s, {k: n[k] for k in ("id", "commit", "task", "scores")})
    if s["front"]:
        main = max(s["front"], key=lambda p: rank(cfg, p["scores"]))
        if main["id"] != s["current"]["id"]:
            s["current"] = main
            s["contexts"] = s["nodes"][main["id"]]["contexts"]
    front = {p["id"] for p in s["front"]}
    for n in _experiments(s):
        if n["stage"] == "measured":
            if n["id"] == s["current"]["id"]:
                n.update(stage="accepted", outcome="Promoted after full training")
            elif n["id"] in front:
                n.update(stage="archived", outcome="Pareto trade-off, main retained")
            else:
                n.update(stage="rejected", outcome="Dominated or equal after full training")
        record(ctx, n)
    ctx.headline(f"Round {s['round']} · main {s['current']['id']} · Pareto {len(front)}", notify=True)
    return begin(ctx)


def _collect_node_dataset(ctx, node):
    probe_m = dict(node.get("probe") or {})
    train_m = dict(node.get("train") or {})
    if not probe_m and not train_m:
        return
    s, cfg = ctx.state, effective_cfg(ctx)
    eval_ids = [
        str(e["task"])
        for e in (node.get("evidence") or ())
        if e.get("stage") in ("probe", "train") and e.get("task")
    ]
    merged_m = {**probe_m, **train_m}
    p_key = str(s.get("score_source") or cfg["primary_metric"])
    s_key = str(cfg["secondary_metric"])
    pri_map = {p_key: merged_m[p_key]} if p_key in merged_m else {}
    aux_map = {k: v for k, v in merged_m.items() if k != p_key}
    fields = {
        "primary_metrics": pri_map,
        "auxiliary_metrics": aux_map,
        "probe_metrics": probe_m,
        "train_metrics": train_m,
        "objective": str(node.get("objective") or ""),
        "scope": str(node.get("scope") or ""),
        "outcome_reason": str(node.get("outcome") or ""),
    }
    if node.get("scores"):
        fields["scores"] = list(node["scores"])
    if node.get("sources"):
        fields["sources"] = list(node["sources"])
    if p_key in merged_m:
        fields[p_key] = merged_m[p_key]
    if s_key in merged_m:
        fields[s_key] = merged_m[s_key]

    front_ids = {p["id"] for p in s["front"]}
    tags = []
    if node["round"] == 0:
        tags.append("baseline")
    if node["id"] in front_ids:
        tags.append("pareto_front")
    if node.get("sources"):
        tags.append("combination")

    parent_key = node.get("ancestor") or (s.get("baseline") if node["round"] > 0 else None)
    arts = (
        {"report": ArtifactSource(path="report.md", task_id=eval_ids[-1], optional=True)}
        if eval_ids
        else {}
    )
    collect_records(
        ctx,
        CollectRecord(
            key=str(node["id"]),
            source_task_id=node.get("task"),
            eval_task_ids=eval_ids,
            parent_key=parent_key,
            outcome=str(node.get("stage") or "completed"),
            tags=tags,
            fidelity={
                "stage": "train" if train_m else "probe",
                "mode": str(cfg.get("mode") or "modules"),
                "round": int(node.get("round", 0)),
            },
            fields=fields,
            artifacts=arts,
            merge=True,
        ),
    )


def record(ctx, node):
    state = ctx.state
    node.pop("contexts", None)
    keys = (
        "round",
        "id",
        "base",
        "commit",
        "stage",
        "report",
        "outcome",
        "probe",
        "train",
        "scores",
        "task",
        "objective",
        "ancestor",
        "sources",
        "best_single",
        "failed",
    )
    state["history"].append({k: node.get(k) for k in keys})
    _collect_node_dataset(ctx, node)
