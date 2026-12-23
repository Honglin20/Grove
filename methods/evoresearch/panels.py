"""Grove lineage and primary objective comparison, including non-frontier Workers."""

from grove.api import node_metrics

from .measurements import frontier
from .worker import TERMINAL


def _metrics(s, result):
    """What one proposal measured, each metric the spec gives a direction to, in the base layer's shape;
    ``None`` before anything was measured."""
    if not result:
        return None
    directions = s["spec"]["directions"]
    measured = {**(result.get("primary") or {}), **(result.get("auxiliary") or {})}
    return node_metrics(measured, [(key, directions[key]) for key in measured if key in directions]) or None


def _best(s):
    """What the best proposal measures on the primary metric, where there is one; nobody's while the baseline
    holds the front."""
    (key, base), *rest = s["baseline"]["primary"].items()
    if rest:
        return None
    sign = 1 if s["spec"]["directions"][key] == "max" else -1
    item = {"id": "best", "caption": f"最优 {key}", "metric": key, "best": True, "pin": True}
    ahead = {}
    for worker, w in s["workers"].items():
        reading = (w.get("result") or {}).get("primary") or {}
        if w["stage"] == "completed" and key in reading and sign * (reading[key] - base) > 0:
            ahead[worker] = reading[key]
    if not ahead:
        return {**item, "value": "—", "compare": "尚无提案超过基线"}
    top = max(ahead, key=lambda worker: sign * ahead[worker])
    gain = f"高 {ahead[top] - base:+.4g}" if sign == 1 else f"低 {abs(ahead[top] - base):.4g}"
    return {**item, "value": ahead[top], "compare": f"{top} · 比基线{gain}"}


def _progress(s):
    """How many proposals the research has taken on, out of those it may, and how many are still being worked."""
    limits = s["limits"]
    done = sum(w["stage"] == "completed" for w in s["workers"].values())
    active = sum(w["stage"] not in TERMINAL for w in s["workers"].values())
    item = {
        "id": "proposals",
        "caption": "提案进度",
        "value": len(s["workers"]),
        "unit": "个提案",
        "progress": True,
        "compare": f"已完成 {done} 个 · 在研 {active} 个",
        "pin": True,
    }
    if limits.get("max_proposals") is not None:
        item["total"] = limits["max_proposals"]
    return item


def publish(ctx):
    s = ctx.state
    front = frontier(s)
    keys = list(s["baseline"]["primary"])
    nodes = []
    rows = []
    depths = {}
    points = {"baseline": {"description": "Baseline", "stage": "completed", "result": s["baseline"]}, **s["workers"]}
    for i, (key, w) in enumerate(points.items()):
        if i >= 1800:
            break
        parent = w.get("parent") or ("baseline" if i else None)
        depths[key] = depths.get(parent, -1) + 1
        stage = w["stage"]
        status = {"completed": "done", "abandoned": "failed", "failed": "failed"}.get(stage, "running")
        metrics = (w.get("result") or {}).get("primary", {})
        rows.append([key, parent or "—", stage, *(metrics.get(k) for k in keys), w["description"][:100]])
        node = {
            "id": key,
            "label": key,
            "lane": "population",
            "gen": depths[key],
            "parent": parent,
            "order": i,
            "name": w["description"][:64],
            "state": status,
            "badges": [stage],
            # What it says of itself is text: what went wrong, or what the worker handed on. Its readings are
            # the node's ``metrics``, which the base layer reads out (A10.7 of the node-page work order)
            "summary": str(w.get("error") or w.get("memory") or "")[:100],
            "quality": 1 if key in front else None,
            "insp": [],
            "clickable": bool(i),
            "ref": {"meta": {"worker": key}},
        }
        measured = _metrics(s, w.get("result"))
        if measured:
            node["metrics"] = measured
        nodes.append(node)
    best = _best(s)
    items = [_progress(s), {"id": "frontier", "caption": "主指标前沿", "value": ", ".join(front), "pin": True}]
    if best:
        items.insert(0, best)
    ctx.publish(
        [
            {
                "type": "stats",
                "id": "research",
                "title": "研究进展",
                "data": {"items": items},
            },
            {
                "type": "lineage",
                "id": "population",
                "title": "研究谱系",
                "span": 2,
                "data": {
                    "nodes": nodes,
                    "lanes": [{"id": "population", "label": "Worker", "role": "primary"}],
                    "best": s.get("recommended"),
                    "sampled": len(points) > len(nodes),
                },
            },
            {
                "type": "table",
                "id": "results",
                "title": "正式测量",
                "span": 2,
                "data": {"columns": ["Worker", "父代", "阶段", *keys, "假设"], "rows": rows},
            },
        ]
    )
