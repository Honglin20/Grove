"""Connect each candidate to its accepted base, then show its delegated subtrees."""


def publish(ctx):
    s = ctx.state
    front = {p["id"] for p in s["front"]}
    nodes = []
    depths = {}
    for index, n in enumerate(s["nodes"].values()):
        if index >= 1500:
            break
        stage = n["stage"]
        parent = n["parent"] or n["ancestor"]
        depths[n["id"]] = depths.get(parent, -1) + 1
        status = {"accepted": "done", "rejected": "failed"}.get(stage, "running")
        nodes.append(
            {
                "id": n["id"],
                "label": n["id"],
                "lane": "modules",
                "gen": depths[n["id"]],
                "order": index,
                "name": n["scope"][:60],
                "parent": parent,
                "state": status,
                "badges": [n["role"], stage],
                "summary": str(n.get("outcome") or n.get("report") or n.get("error") or n["objective"])[:100],
                "quality": 1 if n["id"] in front else None,
                "insp": [],
                "clickable": True,
                "ref": {"meta": {"node": n["id"]}},
            }
        )
    rows = [
        [h["round"], h["id"], h["stage"], *(h.get("scores") or [None, None]), h["outcome"][:90]] for h in s["history"]
    ]
    ctx.publish(
        [
            {
                "type": "stats",
                "id": "status",
                "title": "架构搜索",
                "data": {
                    "items": [
                        {"id": "round", "caption": "当前轮次", "value": s["round"], "pin": True},
                        {"id": "frontier", "caption": "Pareto", "value": ", ".join(sorted(front)) or "—", "pin": True},
                    ]
                },
            },
            {
                "type": "lineage",
                "id": "tree",
                "title": "模块分工",
                "span": 2,
                "data": {
                    "nodes": nodes,
                    "lanes": [{"id": "modules", "label": "NAS", "role": "primary"}],
                    "best": s.get("best"),
                    "sampled": len(s["nodes"]) > len(nodes),
                },
            },
            {
                "type": "table",
                "id": "models",
                "title": "整网验收",
                "span": 2,
                "data": {
                    "columns": [
                        "轮次",
                        "节点",
                        "状态",
                        s.get("score_source", ctx.inputs["primary_metric"]),
                        ctx.inputs["secondary_metric"],
                        "依据",
                    ],
                    "rows": rows,
                },
            },
        ]
    )
