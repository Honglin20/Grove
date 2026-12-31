"""The verified record and the full research frontier answer different questions."""

from __future__ import annotations

from grove.api import ContextProtocol, metric_entry

# Grove's rendering limit per panel. Search and the JSON ledger always keep every row.
_LIMIT = 2000
_STATUS = {
    "exploring": "探索中",
    "formal": "待实测",
    "confirm": "待复测",
    "below": "精度下降",
    "measured": "未超当前最优",
    "verified": "已复测",
    "failed": "失败",
    "abandoned": "主动结束",
}


def _panel(key: str, kind: str, title: str, **data: object) -> dict:
    return {"id": f"latency-{key}", "type": kind, "title": title, "span": 2, "data": data}


def _with_speedup(panel: dict, baseline: float) -> dict:
    """The reciprocal view separates fast solutions compressed by a slow baseline."""
    data = panel["data"]
    scaled = {**data, "y": {"label": "相对原始算法的加速比（×）", "direction": "max"}}
    if panel["type"] == "progress":
        series = data["series"][0]
        scaled["series"] = [{**series, "points": [[x, baseline / y] for x, y in series["points"]]}]
        scaled["refs"] = [{**ref, "value": baseline / ref["value"]} for ref in data["refs"]]
    else:
        scaled["points"] = [{**p, "y": baseline / p["y"]} for p in data["points"]]
    panel["views"] = [{"label": "时延", "data": data}, {"label": "加速比", "data": scaled}]
    return panel


def _open(s: dict) -> bool:
    """Work can still move: the run is not closing, or its pipeline has not drained yet."""
    return s["closing"] is None or any((s["exploring"], s["measuring"], s["queue"], s["reviewing"], s["questions"]))


def _stats(ctx: ContextProtocol) -> dict:
    s = ctx.state
    best = s["best"]
    baseline = s["candidates"]["M000"]
    progress = {
        "id": "completed",
        "value": max(0, len(s["history"]) - 1),
        "caption": "已完成候选",
        "pin": True,
        "progress": True,
    }
    if ctx.inputs["max_candidates"]:
        progress["total"] = ctx.inputs["max_candidates"]
    items = [progress]
    if best:
        speedup = baseline["latency"] / best["latency"]
        metric = ctx.inputs["latency_metric"]
        items.extend(
            [
                {
                    "id": "champion",
                    "caption": f"最优 {metric}",
                    "metric": metric,
                    "value": best["latency"],
                    "compare": best["id"],
                    "best": True,
                    "pin": True,
                },
                {"id": "speedup", "caption": "相对原始算法", "value": f"{speedup:.3g}×", "pin": True},
                {"id": "front", "caption": "前沿解", "value": len(s["front"]), "pin": True},
            ]
        )
        if s["target"] is not None:
            items.append({"id": "target", "caption": f"目标 {metric}", "value": s["target"], "pin": True})
        if _open(s):
            # Coding, timing and review run side by side; these show the pipeline while it is alive.
            review = {"id": "review", "caption": "独立复盘", "value": "进行中" if s["reviewing"] else "空闲"}
            if s["questions"]:
                review["compare"] = f"{len(s['questions'])} 个问题排队"
            items.extend(
                [
                    {"id": "exploring", "caption": "编码中", "value": len(s["exploring"])},
                    {"id": "waiting", "caption": "排队待测", "value": len(s["queue"])},
                    {"id": "measuring", "caption": "正在计时", "value": s["measuring"] or "空闲"},
                    review,
                ]
            )
    return _panel("stats", "stats", "优化进度", items=items)


def _history(ctx: ContextProtocol) -> dict:
    s = ctx.state
    history = s["history"]
    refs = [{"value": history[0]["latency"], "label": "原始算法", "role": "baseline"}]
    if s["target"] is not None:
        refs.append({"value": s["target"], "label": "目标", "role": "good"})
    # Omit redundant horizontal points before sampling a long run. Keep both endpoints.
    indices = [i for i, h in enumerate(history) if i == 0 or h["id"] != history[i - 1]["id"]]
    if indices[-1] != len(history) - 1:
        indices.append(len(history) - 1)
    if len(indices) > _LIMIT:
        indices = [indices[i * (len(indices) - 1) // (_LIMIT - 1)] for i in range(_LIMIT)]
    return _panel(
        "history",
        "progress",
        "历史最优解 · 精度合格且通过复测",
        x={"label": "候选完成顺序", "kind": "index"},
        y={"label": ctx.inputs["latency_metric"], "direction": "min"},
        refs=refs,
        series=[
            {
                "id": "best",
                "name": "已确认最优",
                "draw": "step",
                "role": "primary",
                "points": [[i, history[i]["latency"]] for i in indices],
                "nodes": [history[i]["id"] for i in indices],
            }
        ],
    )


def _scatter(ctx: ContextProtocol, visible: list[dict], front: set[str]) -> dict:
    s = ctx.state
    baseline = s["candidates"]["M000"]["formal"]
    points = [
        {
            "id": r["id"],
            "node": r["id"],
            "label": r["id"],
            "front": r["id"] in front,
            "x": r["formal"]["accuracy"],
            "y": r["formal"]["latency"],
        }
        for r in visible
        if "formal" in r
    ]
    return _panel(
        "pareto",
        "scatter",
        "首测帕累托前沿 · 包含精度下降的方案",
        x={"label": ctx.inputs["accuracy_metric"], "direction": s["direction"]},
        y={"label": ctx.inputs["latency_metric"], "direction": "min"},
        constraint={"value": baseline["accuracy"], "at_most": s["direction"] == "min", "label": "原始精度"},
        points=points,
    )


def _node(ctx: ContextProtocol, row: dict, visible: set[str]) -> dict:
    s = ctx.state
    baseline = s["candidates"]["M000"]
    status = row["status"]
    node_state = "failed" if status == "failed" else "done"
    if status in ("exploring", "formal", "confirm"):
        node_state = "running"
    node = {
        "id": row["id"],
        "label": row["id"],
        "name": row["idea"],
        "lane": "research",
        "gen": row["gen"],
        "parent": row["parent"] if row["parent"] in visible else None,
        "insp": [cid for cid in row.get("sources", []) if cid in visible],
        "state": node_state,
        "summary": row.get("error") or row.get("summary") or _STATUS[status],
        "ref": {"meta": {"cand": row["id"]}},
        "badges": [_STATUS[status]],
    }
    metrics = []
    if "latency" in row:
        metrics.append(
            metric_entry(
                ctx.inputs["latency_metric"], row["latency"], "min", baseline=baseline["latency"], target=s["target"]
            )
        )
    if "formal" in row:
        metrics.append(
            metric_entry(
                ctx.inputs["accuracy_metric"],
                row["formal"]["accuracy"],
                s["direction"],
                baseline=baseline["formal"]["accuracy"],
            )
        )
        metrics.append(
            {"id": "formal_" + ctx.inputs["latency_metric"], "label": "首测时延", "value": row["formal"]["latency"]}
        )
    if metrics:
        node["metrics"] = metrics
    return node


def _table(ctx: ContextProtocol, ordered: list[dict], front: set[str], *, pareto: bool) -> dict:
    rows = []
    for r in ordered:
        first, repeat = r.get("formal", {}), r.get("confirm", {})
        rows.append(
            [
                r["id"],
                " · ".join([r["parent"], *r.get("sources", [])]) if r["parent"] else None,
                _STATUS[r["status"]],
                first.get("accuracy"),
                first.get("latency"),
                repeat.get("accuracy"),
                repeat.get("latency"),
                r.get("latency"),
                "是" if r["id"] in front else "否",
                r["idea"],
            ]
        )
    return _panel(
        "solutions" if pareto else "archive",
        "table",
        "帕累托前沿解" if pareto else "全部候选与复测记录",
        columns=[
            "候选",
            "起点与参考",
            "状态",
            ctx.inputs["accuracy_metric"],
            ctx.inputs["latency_metric"],
            "复测精度",
            "复测时延",
            "合格时延",
            "前沿",
            "探索内容",
        ],
        rows=rows,
        row_nodes=[r["id"] for r in ordered],
        direction_col=4,
        direction="min",
    )


def _branches(rows: dict) -> dict:
    """Count each candidate once along its primary ancestry, including pending work."""
    branches: dict[str, list[dict]] = {}
    for row in reversed(rows.values()):
        if row["parent"]:
            branches.setdefault(row.get("branch", row["id"]), []).append(row)
    groups = []
    # The most recently extended branches fit on a single chart.
    for branch, family in list(branches.items())[:8]:
        best = min((r["latency"] for r in family if "latency" in r), default=None)
        groups.append(
            {
                "label": branch,
                "node": branch,
                "values": [len(family), max(r["gen"] for r in family)],
                "caption": f"{rows['M000']['latency'] / best:.3g}×" if best else "—",
            }
        )
    title = f"探索广度与深度 · 共 {len(branches)} 条主分支"
    if len(groups) < len(branches):
        title += f" · 最近扩展的 {len(groups)} 条"
    return _panel(
        "branches",
        "grouped",
        title + " · 标注最佳复测加速比",
        series=[{"label": "候选数"}, {"label": "最深代数"}],
        groups=groups,
    )


def panels(ctx: ContextProtocol) -> list[dict]:
    s = ctx.state
    rows = s["candidates"]
    best = s["best"]["id"] if s["best"] else None
    front = set(s["front"])
    ids = list(dict.fromkeys(["M000", *([best] if best else []), *s["front"], *reversed(rows)]))[:_LIMIT]
    visible = set(ids)
    ordered = sorted((rows[cid] for cid in ids), key=lambda r: (r["gen"], r["id"]))
    lineage = _panel(
        "lineage",
        "lineage",
        "方案谱系",
        lanes=[{"id": "research", "label": "算法", "role": "primary"}],
        best=best,
        nodes=[_node(ctx, r, visible) for r in ordered],
    )
    output = [_stats(ctx), lineage]
    if s["history"]:
        output.append(_with_speedup(_history(ctx), rows["M000"]["latency"]))
    if front:
        output.append(_with_speedup(_scatter(ctx, ordered, front), rows["M000"]["formal"]["latency"]))
        output.append(_table(ctx, [rows[cid] for cid in s["front"] if cid in visible], front, pareto=True))
    if len(rows) > 1:
        output.append(_branches(rows))
    output.append(_table(ctx, ordered, front, pareto=False))
    if s["journal"]:
        output.append(
            _panel(
                "journal",
                "table",
                "研究发现与复盘记录",
                columns=["来源", "类型", "课题或问题", "发现与建议"],
                rows=s["journal"][: -_LIMIT - 1 : -1],
            )
        )
    if len(visible) < len(rows):
        for panel in output[1:]:
            panel["title"] += "（节选）"
    return output
