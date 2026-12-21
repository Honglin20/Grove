"""Grove lineage and primary objective comparison, including non-frontier Workers."""

from .measurements import frontier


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
        nodes.append(
            {
                "id": key,
                "label": key,
                "lane": "population",
                "gen": depths[key],
                "parent": parent,
                "order": i,
                "name": w["description"][:64],
                "state": status,
                "badges": [stage],
                "summary": str(w.get("error") or metrics or w.get("memory", ""))[:100],
                "quality": 1 if key in front else None,
                "insp": [],
                "clickable": bool(i),
                "ref": {"meta": {"worker": key}},
            }
        )
    ctx.publish(
        [
            {
                "type": "stats",
                "id": "research",
                "title": "研究进展",
                "data": {
                    "items": [
                        {"id": "proposals", "caption": "已接收提案", "value": len(s["workers"]), "pin": True},
                        {"id": "frontier", "caption": "主指标前沿", "value": ", ".join(front), "pin": True},
                    ]
                },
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
