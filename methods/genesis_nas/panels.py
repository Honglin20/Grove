"""Publish ordinary Grove panels. Research topology contains only whole networks."""

from grove.api import metric_entry, node_metrics

from .contracts import effective_cfg, rank


def _metrics(cfg, s, n):
    """What the model of ``n`` measured, the way the base layer reads it: the two numbers it is ranked by
    first (the primary metric, then the secondary), else its short-probe readings when screened out."""
    scores = n.get("scores")
    measured = {**n.get("probe", {}), **n.get("train", {})}
    if not scores:
        if not measured:
            return None
        source = s.get("score_source", cfg["primary_metric"])
        candidates = [
            (source, cfg["primary_direction"]),
            (cfg["primary_metric"], cfg["primary_direction"]),
            ("proxy_score", "max"),
            (cfg["secondary_metric"], cfg["secondary_direction"]),
            ("params", "min"),
            ("latency_ms", "min"),
        ]
        seen = set()
        specs = []
        for key, direction in candidates:
            if key and key not in seen:
                seen.add(key)
                specs.append((key, direction))
        return node_metrics(measured, specs) or None
    out = [
        metric_entry(s.get("score_source", cfg["primary_metric"]), scores[0], cfg["primary_direction"]),
        metric_entry(cfg["secondary_metric"], scores[1], cfg["secondary_direction"]),
    ]
    named = {entry["id"] for entry in out}
    limits = node_metrics(measured, [("params", "min"), ("latency_ms", "min")])
    out.extend(entry for entry in limits if entry["id"] not in named)
    return out


def _best(cfg, s):
    """The item that says what the best measured model scores on the primary metric. Until a model passes the
    baseline, the best there is is the baseline."""
    source = s.get("score_source", cfg["primary_metric"])
    item = {"id": "best", "caption": f"最优 {source}", "metric": source, "best": True, "pin": True}
    top = max(s["front"], key=lambda p: rank(cfg, p["scores"])) if s["front"] else None
    if top is None or top["id"] == s["baseline"]:
        return {**item, "value": "—", "compare": "尚无模型超过基线"}
    scores = s["nodes"][s["baseline"]].get("scores")
    ahead = top["scores"][0] - scores[0] if scores else None
    compare = top["id"]
    if ahead is not None:
        gain = f"高 {ahead:+.4g}" if cfg["primary_direction"] == "max" else f"低 {abs(ahead):.4g}"
        compare = f"{top['id']} · 比基线{gain}"
    return {**item, "value": top["scores"][0], "compare": compare}


def _progress(cfg, s):
    """How far the search is, in its own units: the round it is on out of those planned, and the models it may
    still measure this round."""
    return [
        {
            "id": "round",
            "caption": "轮次进度",
            "value": s["round"],
            "total": cfg["max_rounds"],
            "unit": "轮",
            "progress": True,
            "compare": f"第 {s['round']} 轮，共 {cfg['max_rounds']} 轮",
            "pin": True,
        },
        {
            "id": "nodes",
            "caption": "本轮节点预算",
            "value": s["allocated"],
            "total": cfg["max_nodes"],
            "unit": "个节点",
            "progress": True,
            "compare": f"本轮已分配 {s['allocated']} 个，共 {cfg['max_nodes']} 个",
            "pin": True,
        },
    ]


def _status(n):
    if n.get("failed"):
        return "failed", ""
    if n["stage"] in ("rejected", "screened_out"):
        return "done", "rejected"
    if n["stage"] in ("accepted", "archived"):
        return "done", "accepted" if n["stage"] == "accepted" else ""
    return "running", ""


def _proxy(n):
    value = n.get("probe", {}).get("proxy_score")
    return value if type(value) in (float, int) else None


def _label(s, n):
    if n.get("failed"):
        return "执行失败"
    if n["id"] == s["current"].get("id") and s["front"]:
        return "当前主干"
    if n["stage"] == "rejected" and n.get("scores") and n["scores"] == s["nodes"][n["ancestor"]].get("scores"):
        return "长训持平"
    return {
        "screened_out": "未进长训",
        "screened": "等待筛选",
        "archived": "保留备选",
        "accepted": "曾任主干",
        "rejected": "未采纳",
        "train": "长训中",
        "probe": "短训中",
        "measured": "等待比较",
    }.get(n["stage"], n["stage"])


def _comparison(s, n):
    """Show the effect of combining edits separately from progress relative to the base."""
    parent = n["ancestor"]
    score = _proxy(n)
    if not parent or score is None:
        return None, None
    base = _proxy(s["nodes"][parent])
    single = _proxy(s["nodes"][n["best_single"]]) if n.get("best_single") else None
    return (score - base if base is not None else None, score - single if single is not None else None)


def _research_node(cfg, s, n, gen, index, deltas):
    key = n["id"]
    parent = n["ancestor"]
    state, outcome = _status(n)
    sources = n.get("sources", [])
    title = " + ".join(sources) if sources else n["objective"][:60]
    proxy = _proxy(n)
    ref = {"experiment": key} if n.get("experiment") else {"node": key}
    detail = []
    if proxy is not None:
        detail.append(f"短训 {proxy:.5g}")
        vs_base, vs_single = deltas
        if vs_single is not None:
            detail.append(f"比最佳单项 {vs_single:+.4g}")
        elif vs_base is not None:
            detail.append(f"比主干 {vs_base:+.4g}")
    if n.get("scores"):
        detail.append(f"长训 {n['scores'][0]:.5g}")
    node = {
        "id": key,
        "label": key,
        "gen": gen,
        "order": index,
        "name": "基线" if not parent else title,
        "parent": parent,
        "state": state,
        "outcome": outcome,
        "badges": [f"R{n['round']}", _label(s, n)],
        "summary": " · ".join(detail) or str(n.get("outcome") or n["objective"])[:100],
        "insp": sources,
        "clickable": True,
        "ref": {"meta": ref},
    }
    metrics = _metrics(cfg, s, n)
    if metrics:
        node["metrics"] = metrics
    return node


def _research_layout(s, nodes):
    """The card renderer stacks lane roots in list order. Keep the accepted path in one lane."""
    path = set()
    key = s["current"].get("id") or s["baseline"]
    while key:
        path.add(key)
        key = s["nodes"][key]["ancestor"]

    main, upper, lower = [], [], []
    rounds = {}
    for card in nodes:
        if card["id"] in path:
            main.append(card)
        rounds.setdefault(s["nodes"][card["id"]]["round"], []).append(card)

    for batch in rounds.values():
        # Even when the combination wins, its two inputs stay together on the side.
        sources = {key for card in batch for key in card["insp"]}
        group, singles = [], []
        for card in batch:
            if card["id"] not in path:
                target = group if card["insp"] or card["id"] in sources else singles
                target.append(card)
        min(upper, lower, key=len).extend(group)
        for card in singles:
            min(upper, lower, key=len).append(card)

    lanes = []
    for lane, label, cards in (("above", "上方候选", upper), ("main", "主干", main), ("below", "下方候选", lower)):
        if cards:
            lanes.append({"id": lane, "label": label, "role": "primary"})
            for card in cards:
                card["lane"] = lane
    return upper + main + lower[::-1], lanes


def _research_panels(ctx):
    s = ctx.state
    cfg = effective_cfg(ctx)
    nodes, rows, work = [], [], []
    row_nodes, work_nodes = [], []
    columns = {}
    for n in s["nodes"].values():
        if n["parent"] or n["role"] == "coordinator":
            work_nodes.append(n["id"])
            work.append(
                [
                    n["round"],
                    n.get("experiment"),
                    n["id"],
                    n["parent"],
                    n["role"],
                    n["scope"],
                    n["stage"],
                    (n.get("outcome") or n.get("error") or n["objective"])[:100],
                ]
            )
            continue
        gen = columns.setdefault((n["round"], bool(n.get("sources"))), len(columns))
        deltas = _comparison(s, n)
        nodes.append(_research_node(cfg, s, n, gen, len(nodes), deltas))
        row_nodes.append(n["id"])
        rows.append(
            [
                n["round"],
                n["id"],
                n["ancestor"],
                " + ".join(n.get("sources", [])),
                n["objective"][:100],
                _label(s, n),
                _proxy(n),
                *deltas,
                *(n.get("scores") or [None, None]),
                n.get("outcome", "")[:100],
            ]
        )
    main = s["current"].get("id")
    visible, lanes = _research_layout(s, nodes[-1500:])
    return [
        {
            "type": "stats",
            "id": "status",
            "title": "研究进展",
            "data": {
                "items": [
                    _best(cfg, s),
                    *_progress(cfg, s),
                    {
                        "id": "main",
                        "caption": "主干",
                        "value": main or "—",
                        "pin": True,
                    },
                    {
                        "id": "front",
                        "caption": "Pareto",
                        "value": ", ".join(p["id"] for p in s["front"]) or "—",
                        "pin": True,
                    },
                ]
            },
        },
        {
            "type": "lineage",
            "id": "tree",
            "title": "模型演进",
            "span": 2,
            "data": {
                "nodes": visible,
                "col_label": ["基线" if not i else f"第 {i} 轮 · {'组合' if pair else '单项'}" for i, pair in columns],
                "lanes": lanes,
                "best": main if s["front"] else None,
                "sampled": len(nodes) > 1500,
            },
        },
        _table(
            "models",
            "整网实验",
            [
                "轮次",
                "节点",
                "基于",
                "组合来源",
                "假设",
                "状态",
                "短训",
                "短训相对主干",
                "组合相对最佳单项",
                effective_cfg(ctx)["primary_metric"],
                effective_cfg(ctx)["secondary_metric"],
                "依据",
            ],
            rows,
            row_nodes=row_nodes,
        ),
        _table(
            "work",
            "研究调度与模块分工",
            ["轮次", "实验", "节点", "上级", "角色", "目录", "状态", "说明"],
            work,
            row_nodes=work_nodes,
        ),
    ]


def _table(key, title, columns, rows, row_nodes=None):
    if len(rows) > 1500:
        title += "（最近 1500 条）"
    data = {"columns": columns, "rows": rows[-1500:]}
    if row_nodes is not None:
        data["row_nodes"] = list(row_nodes[-1500:])
    return {"type": "table", "id": key, "title": title, "span": 2, "data": data}


def publish(ctx):
    cfg = effective_cfg(ctx)
    if cfg.get("mode") == "research":
        ctx.publish(_research_panels(ctx))
        return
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
        status, outcome = _status(n)
        node = {
            "id": n["id"],
            "label": n["id"],
            "lane": "modules",
            "gen": depths[n["id"]],
            "order": index,
            "name": n["scope"][:60],
            "parent": parent,
            "state": status,
            "outcome": outcome if not n["parent"] else "",
            "badges": [n["role"], stage],
            "summary": str(n.get("outcome") or n.get("report") or n.get("error") or n["objective"])[:100],
            "quality": 1 if n["id"] in front else None,
            "insp": [],
            "clickable": True,
            "ref": {"meta": {"node": n["id"]}},
        }
        metrics = _metrics(cfg, s, n)
        if metrics:
            node["metrics"] = metrics
        nodes.append(node)
    rows = [
        [h["round"], h["id"], h["stage"], *(h.get("scores") or [None, None]), h["outcome"][:90]] for h in s["history"]
    ]
    row_nodes = [h["id"] for h in s["history"]]
    ctx.publish(
        [
            {
                "type": "stats",
                "id": "status",
                "title": "架构搜索",
                "data": {
                    "items": [
                        _best(cfg, s),
                        *_progress(cfg, s),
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
                        s.get("score_source", cfg["primary_metric"]),
                        cfg["secondary_metric"],
                        "依据",
                    ],
                    "rows": rows,
                    "row_nodes": row_nodes,
                },
            },
        ]
    )
