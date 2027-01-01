"""Dashboard: champion trajectory, family portfolio, lineage, candidates, trainings, simulator jobs and journal."""

from __future__ import annotations

from grove.api import ContextProtocol, metric_entry

_LIMIT = 2000
_STATUS = {
    "idle": "未评测",
    "exploring": "探索中",
    "training": "后台训练",
    "queued": "待评测",
    "evaluating": "评测中",
    "measured": "已评测",
    "failed": "失败",
    "abandoned": "主动结束",
    "stopped": "提前停止",
}
_RUNNING = ("exploring", "training", "queued", "evaluating")
_SIM_STATUS = {"queued": "排队", "running": "运行中", "done": "完成", "failed": "失败"}
_TRAIN_STATUS = {
    "queued": "排队",
    "running": "训练中",
    "stopping": "停止中",
    "done": "完成",
    "stopped": "已提前停止",
    "cancelled": "已取消",
    "failed": "失败",
}
_COLUMNS = ("global_spearman", "case_kendall_mean", "case_kendall_p10", "algo_spearman_min", "top1_hit", "mape")


def _panel(key: str, kind: str, title: str, **data: object) -> dict:
    return {"id": f"surrogate-{key}", "type": kind, "title": title, "span": 2, "data": data}


def _first_target(ctx: ContextProtocol, row: dict) -> dict:
    split = row.get("metrics", {}).get(ctx.inputs["select_split"]) or next(iter(row.get("metrics", {}).values()), {})
    return split.get("targets", {}).get(ctx.inputs["targets"][0], {})


def _open(s: dict) -> bool:
    return s["closing"] is None or bool(
        s["exploring"] or s["evaluating"] or s["queue"] or s["reviewing"] or s["train_running"]
    )


def _stats(ctx: ContextProtocol) -> dict:
    s = ctx.state
    best = s["best"]
    progress = {"id": "completed", "value": s["measured"], "caption": "已评测候选", "pin": True, "progress": True}
    if ctx.inputs["max_candidates"]:
        progress["total"] = ctx.inputs["max_candidates"]
    items = [progress]
    if best:
        items.append(
            {
                "id": "champion",
                "caption": "冠军分数",
                "metric": "score",
                "value": best["score"],
                "compare": best["id"],
                "best": True,
                "pin": True,
            }
        )
        if best.get("report_score") is not None:
            items.append(
                {
                    "id": "report",
                    "caption": f"冠军 {ctx.inputs['report_split']} 分数",
                    "value": best["report_score"],
                    "pin": True,
                }
            )
    if ctx.inputs["target_score"]:
        items.append({"id": "target", "caption": "目标分数", "value": ctx.inputs["target_score"], "pin": True})
    items.append({"id": "branches", "caption": "已开辟根方向", "value": len(s["branches"]), "pin": True})
    items.append({"id": "families", "caption": "已尝试模型族", "value": len(s["portfolio"]), "pin": True})
    done = sum(v["status"] == "done" for v in s["sims"].values())
    items.append(
        {
            "id": "sims",
            "caption": "仿真 完成/运行/排队",
            "value": f"{done}/{len(s['sim_running'])}/{len(s['sim_queue'])}",
        }
    )
    if _open(s):
        items.extend(
            [
                {"id": "exploring", "caption": "编码中", "value": len(s["exploring"])},
                {
                    "id": "training",
                    "caption": "后台训练 运行/排队",
                    "value": f"{len(s['train_running'])}/{len(s['train_queue'])}",
                },
                {"id": "evaluating", "caption": "评测中/排队", "value": f"{len(s['evaluating'])}/{len(s['queue'])}"},
                {"id": "stall", "caption": "冠军未刷新的实测数", "value": s["since_best"]},
                {"id": "review", "caption": "独立复盘", "value": "进行中" if s["reviewing"] else "空闲"},
            ]
        )
    return _panel("stats", "stats", "拟合进度", items=items)


def _history(ctx: ContextProtocol) -> dict:
    s = ctx.state
    history = s["history"]
    indices = [i for i, h in enumerate(history) if i == 0 or h["id"] != history[i - 1]["id"]]
    if indices[-1] != len(history) - 1:
        indices.append(len(history) - 1)
    indices = indices[-_LIMIT:]
    refs = (
        [{"value": ctx.inputs["target_score"], "label": "目标", "role": "good"}] if ctx.inputs["target_score"] else []
    )
    return _panel(
        "history",
        "progress",
        f"冠军综合分 · {ctx.inputs['select_split']}",
        x={"label": "候选评测顺序", "kind": "index"},
        y={"label": "综合分", "direction": "max"},
        refs=refs,
        series=[
            {
                "id": "best",
                "name": "当前冠军",
                "draw": "step",
                "role": "primary",
                "points": [[i, history[i]["score"]] for i in indices],
                "nodes": [history[i]["id"] for i in indices],
            }
        ],
    )


def _families(s: dict) -> dict:
    rows = [
        {"label": name, "value": fam["best"], "node": fam["best_id"], "caption": f"{fam['tried']} 次尝试"}
        for name, fam in s["portfolio"].items()
        if fam["best"] is not None
    ]
    rows.sort(key=lambda r: -r["value"])
    return _panel("families", "bars", "各模型族最佳综合分", direction="max", rows=rows[:40])


def _node(ctx: ContextProtocol, row: dict, visible: set[str]) -> dict:
    status = row["status"]
    state = "failed" if status == "failed" else "running" if status in _RUNNING else "done"
    node = {
        "id": row["id"],
        "label": row["id"],
        "name": row["idea"],
        "lane": "research",
        "gen": row["gen"],
        "parent": row["parent"] if row["parent"] in visible else None,
        "insp": [cid for cid in row.get("sources", []) if cid in visible],
        "state": state,
        "summary": row.get("error") or row.get("summary") or _STATUS[status],
        "ref": {"meta": {"cand": row["id"]}},
        "badges": [row["family"], _STATUS[status], *(["独立开题"] if row.get("independent") else [])],
    }
    if "score" in row:
        node["metrics"] = [metric_entry("score", row["score"], "max", target=ctx.inputs["target_score"] or None)]
        first = _first_target(ctx, row)
        for key in ("global_spearman", "case_kendall_mean"):
            if first.get(key) is not None:
                node["metrics"].append(metric_entry(key, first[key], "max"))
    return node


def _candidates(ctx: ContextProtocol, ordered: list[dict]) -> dict:
    rows = []
    for r in ordered:
        first = _first_target(ctx, r)
        rows.append(
            [
                r["id"],
                " · ".join([r["parent"], *r.get("sources", [])]) if r["parent"] else None,
                r["family"],
                _STATUS[r["status"]],
                r.get("score"),
                r.get("report_score"),
                *(first.get(k) for k in _COLUMNS),
                r["idea"],
            ]
        )
    target = ctx.inputs["targets"][0]
    return _panel(
        "archive",
        "table",
        f"全部候选 · 指标为 {ctx.inputs['select_split']} / {target}",
        columns=[
            "候选",
            "起点与参考",
            "模型族",
            "状态",
            "综合分",
            f"{ctx.inputs['report_split']} 分",
            *_COLUMNS,
            "探索内容",
        ],
        rows=rows,
        row_nodes=[r["id"] for r in ordered],
        direction_col=4,
        direction="max",
    )


def _sims(s: dict) -> dict:
    rows = [
        [
            v["id"],
            v["requester"],
            _SIM_STATUS[v["status"]],
            ", ".join(v["cases"]),
            v["purpose"],
            v.get("hours"),
            v.get("data") or v.get("error"),
        ]
        for v in reversed(s["sims"].values())
    ][:_LIMIT]
    return _panel(
        "sims",
        "table",
        "慢仿真作业",
        columns=["作业", "申请者", "状态", "Case", "目的", "耗时(h)", "数据或错误"],
        rows=rows,
    )


def _trainings(s: dict) -> dict:
    rows = []
    for rec in reversed(s["trainings"].values()):
        last = rec["reviews"][-1] if rec["reviews"] else {}
        rows.append(
            [
                rec["id"],
                rec["cand"],
                _TRAIN_STATUS[rec["status"]],
                len(rec["reviews"]),
                f"{last.get('action', '')} {last.get('reason', '')}".strip() or None,
                rec.get("hours"),
                rec.get("error") or rec["run_dir"],
            ]
        )
    return _panel(
        "trainings",
        "table",
        "后台训练与定时复查",
        columns=["训练", "候选", "状态", "复查次数", "最近决定", "耗时(h)", "目录或错误"],
        rows=rows[:_LIMIT],
        row_nodes=[rec["cand"] for rec in reversed(s["trainings"].values())][:_LIMIT],
    )


def panels(ctx: ContextProtocol) -> list[dict]:
    s = ctx.state
    rows = s["candidates"]
    best = s["best"]["id"] if s["best"] else None
    ids = list(dict.fromkeys(["M000", *([best] if best else []), *reversed(rows)]))[:_LIMIT]
    visible = set(ids)
    ordered = sorted((rows[cid] for cid in ids), key=lambda r: (r["gen"], r["id"]))
    output = [
        _stats(ctx),
        _panel(
            "lineage",
            "lineage",
            "候选谱系",
            lanes=[{"id": "research", "label": "代理器", "role": "primary"}],
            best=best,
            nodes=[_node(ctx, r, visible) for r in ordered],
        ),
    ]
    if s["history"]:
        output.append(_history(ctx))
    if any(f["best"] is not None for f in s["portfolio"].values()):
        output.append(_families(s))
    output.append(_candidates(ctx, ordered))
    if s["trainings"]:
        output.append(_trainings(s))
    if s["sims"]:
        output.append(_sims(s))
    if s["journal"]:
        output.append(
            _panel(
                "journal",
                "table",
                "研究发现、仿真与复盘记录",
                columns=["来源", "类型", "课题", "发现与建议"],
                rows=s["journal"][: -_LIMIT - 1 : -1],
            )
        )
    return output
