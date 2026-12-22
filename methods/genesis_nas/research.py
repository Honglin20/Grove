"""Round barriers for independent hypotheses. Only measured finalists may advance the main model."""

from grove.api import Finish

from . import orders
from .contracts import admit, rank, require, text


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
    s, cfg = ctx.state, ctx.inputs
    if s["round"] >= cfg["max_rounds"]:
        return _finish(ctx, "Round limit.")
    s.update(round=s["round"] + 1, allocated=0, experiments=[], finalists=[])
    planner = orders.node(s, "coordinator", cfg["module_root"], cfg["goal"])
    # Each independent experiment needs a manager and at least one executor.
    planner["limit"] = min(cfg["max_branches"], (cfg["max_nodes"] - 1) // 2)
    s["coordinator"] = planner["id"]
    return [orders.agent(ctx, planner, "propose")]


def _model(ctx, objective):
    s = ctx.state
    n = orders.node(s, "manager", ctx.inputs["module_root"], objective)
    n["experiment"] = n["id"]
    s["experiments"].append(n["id"])
    return n


def _propose(ctx, planner, decision):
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
    budget = ctx.inputs["max_nodes"] - 1
    if ctx.inputs["try_combination"] and len(goals) > 1 and budget > 2 * len(goals):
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
    if planner["attempt"] <= ctx.inputs["max_retries"]:
        planner.update(attempt=planner["attempt"] + 1, error=reason)
        return [orders.agent(ctx, planner, planner["stage"])]
    selecting = planner["stage"] == "select"
    planner.update(stage="rejected", outcome=reason, failed=True)
    return _train(ctx) if selecting else [Finish("planning_failed", reason)]


def _train(ctx):
    s = ctx.state
    planner = s["nodes"][s["coordinator"]]
    if not planner.get("failed"):
        planner["stage"] = "accepted"
    # Stable sort keeps the simpler single ahead of an equal combination.
    ranked = sorted(_screened(s), key=lambda n: -n["probe"]["proxy_score"])
    cutoff = ctx.inputs["train_top_k"]
    for n in ranked[cutoff:]:
        n.update(stage="screened_out", outcome="Outside the full-training budget")
    s["finalists"] = [n["id"] for n in ranked[:cutoff]]
    if not s["finalists"]:
        return _resolve(ctx)
    return [orders.script(ctx, n, "train") for n in ranked[:cutoff]]


def complete(ctx, node, stage, reason):
    """Wait for every sibling, including rejections, before moving to the next phase."""
    s = ctx.state
    node.update(stage=stage, outcome=reason)
    if s["finalists"]:
        if any(s["nodes"][key]["stage"] == "train" for key in s["finalists"]):
            return []
        return _resolve(ctx)
    if any(n["stage"] not in ("screened", "rejected") for n in _experiments(s)):
        return []
    if not node.get("sources") and ctx.inputs["try_combination"] and len(_screened(s)) >= 2:
        planner = s["nodes"][s["coordinator"]]
        if s["allocated"] < ctx.inputs["max_nodes"]:
            return [orders.agent(ctx, planner, "select")]
        planner["outcome"] = "No node budget for combination"
    return _train(ctx)


def _resolve(ctx):
    s, cfg = ctx.state, ctx.inputs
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
        record(s, n)
    ctx.headline(f"Round {s['round']} · main {s['current']['id']} · Pareto {len(front)}", notify=True)
    return begin(ctx)


def record(state, node):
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
