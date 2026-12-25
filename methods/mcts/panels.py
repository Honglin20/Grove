"""Four canonical ChartKit panels and deterministic downsampling for Parallel MCTS."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

from grove.api import ContextProtocol, metric_entry, node_metrics, prepare_baseline

from . import tree
from .prompts import (
    _fmt_score,
    _focus_title,
    _is_better,
    _node_name,
    _node_summary,
    _start_label,
    effective_direction,
    effective_max_total,
    effective_score_key,
)

_PROGRESS_SAMPLE_CAP = 950
_NODE_SAMPLE_CAP = 1950


def _directions(ctx: ContextProtocol) -> dict[str, str]:
    """Which way is better for every metric a direction was given to; the score's way always is."""
    given = dict(ctx.state["tree"].get("metric_directions") or {})
    return {effective_score_key(ctx): effective_direction(ctx), **given}


def _measured(ctx: ContextProtocol, numbers: Mapping[str, Any]) -> list[dict[str, Any]]:
    """What one evaluation measured, the way the base layer reads it: the score first, then every other
    metric a direction was given to."""
    score_key = effective_score_key(ctx)
    out = [metric_entry(score_key, numbers[score_key], effective_direction(ctx))]
    wanted = [(key, way) for key, way in _directions(ctx).items() if key != score_key]
    return [*out, *node_metrics(numbers, wanted)]


def _node_metrics(ctx: ContextProtocol, nd: Mapping[str, Any]) -> list[dict[str, Any]] | None:
    """A node's metrics once it has a score; nothing before."""
    score = nd.get("raw_score")
    if isinstance(score, bool) or not isinstance(score, (int, float)):
        return None
    return _measured(ctx, {**(nd.get("metrics") or {}), effective_score_key(ctx): score})


def _root_metrics(ctx: ContextProtocol) -> list[dict[str, Any]] | None:
    """The starting code's metrics for the lineage's root, where the run is under the research contract."""
    reported = ctx.state["tree"]["nodes"]["root"].get("metrics")
    numbers = prepare_baseline({"baseline": {"primary": reported}}) if isinstance(reported, Mapping) else {}
    return _measured(ctx, numbers) if effective_score_key(ctx) in numbers else None


def _downsample_indices(total: int, cap: int, must_keep: set[int]) -> list[int]:
    """Deterministically select at most ``cap`` sorted indices in ``[0, total - 1]``."""
    if total <= cap:
        return list(range(total))
    chosen: set[int] = {0, total - 1}
    for idx in must_keep:
        if 0 <= idx < total and len(chosen) < cap:
            chosen.add(idx)
    remaining = cap - len(chosen)
    if remaining > 0:
        step = (total - 1) / float(remaining + 1)
        for k in range(1, remaining + 1):
            chosen.add(min(total - 1, max(0, round(k * step))))
        if len(chosen) < cap:
            for idx in range(total):
                if idx not in chosen:
                    chosen.add(idx)
                    if len(chosen) >= cap:
                        break
    return sorted(chosen)[:cap]


def _top_branch_summary(root_branches: Sequence[Mapping[str, Any]]) -> tuple[str, str]:
    if not root_branches:
        return "—", "尚无完成模拟"
    top_b = max(
        root_branches,
        key=lambda b: (
            int(b["visits"]),
            (float(b["value_sum"]) / int(b["visits"])) if int(b["visits"]) > 0 else -1.0,
        ),
    )
    tb_visits = int(top_b["visits"])
    if tb_visits > 0:
        tb_q = float(top_b["value_sum"]) / tb_visits
        return f"{top_b['id']} (n={tb_visits})", f"子树均值 Q={tb_q:.2f}"
    return f"{top_b['id']} (在途)", f"虚拟在途 v={top_b['virtual_inflight']}"


def _build_stats_panel(
    ctx: ContextProtocol,
    search_nodes: Sequence[Mapping[str, Any]],
    root_branches: Sequence[Mapping[str, Any]],
) -> dict[str, Any]:
    s = ctx.state
    score_key = effective_score_key(ctx)
    direction = effective_direction(ctx)
    max_total = effective_max_total(ctx)
    completed = int(s.get("completed", 0))
    minted = int(s.get("minted", 0))
    best_score = s.get("best_score")
    best_node_id = s.get("best_node_id")

    inflight_cnt = sum(1 for n in search_nodes if bool(n.get("inflight")))
    done_cnt = sum(1 for n in search_nodes if n.get("state") == "done")
    failed_cnt = sum(1 for n in search_nodes if n.get("state") == "failed")
    max_depth = max((int(n["depth"]) for n in search_nodes), default=0)
    top_branch_val, top_branch_cmp = _top_branch_summary(root_branches)
    # Under the research contract the best is the baseline's until a node passes it
    awaiting_baseline = best_node_id is None and s.get("research_mode") is True
    scored = isinstance(best_score, (int, float)) and best_node_id is not None
    best_stat_val: float | str = round(float(best_score), 6) if scored else "—"
    if best_node_id:
        best_cmp = f"节点 {best_node_id} · 方向 {direction}"
    elif awaiting_baseline:
        best_cmp = "尚无候选超过基线"
    else:
        best_cmp = f"方向 {direction} · 等待首个评分"

    return {
        "id": "mcts-stats",
        "type": "stats",
        "title": "搜索树核心指标",
        "overline": "mcts · 概览",
        "span": 2,
        "data": {
            "items": [
                {
                    "id": "best_score",
                    "value": best_stat_val,
                    "unit": "",
                    "caption": f"当前最优 ({score_key})",
                    "compare": best_cmp,
                    "metric": score_key,
                    "best": True,
                    "pin": True,
                },
                {
                    "id": "rollout_progress",
                    "value": completed,
                    "total": max_total,
                    "unit": "次模拟",
                    "progress": True,
                    "caption": "模拟进度",
                    "compare": f"计划已铸 {minted} · 在途 {inflight_cnt}",
                    "pin": True,
                },
                {
                    "id": "max_tree_depth",
                    "value": max_depth,
                    "unit": "层",
                    "caption": "最大搜索树深",
                    "compare": f"成功 {done_cnt} · 失败 {failed_cnt}",
                    "pin": False,
                },
                {
                    "id": "top_visited_branch",
                    "value": top_branch_val,
                    "unit": "",
                    "caption": "最高访问主分支",
                    "compare": top_branch_cmp,
                    "pin": False,
                },
            ]
        },
    }


def _build_progress_panel(ctx: ContextProtocol) -> dict[str, Any]:
    s = ctx.state
    score_key = effective_score_key(ctx)
    direction = effective_direction(ctx)
    max_total = effective_max_total(ctx)

    attempts_log: list[dict[str, Any]] = list(s.get("attempts_log") or [])
    must_keep_idx = {
        idx for idx, entry in enumerate(attempts_log) if entry.get("is_best") or entry.get("tag") == "user"
    }
    sampled_indices = _downsample_indices(len(attempts_log), _PROGRESS_SAMPLE_CAP, must_keep_idx)
    progress_sampled = len(sampled_indices) < len(attempts_log)

    running_best: float | None = None
    full_best_by_idx: dict[int, float] = {}
    full_best_node_by_idx: dict[int, str | None] = {}
    running_best_node: str | None = None
    milestones: list[dict[str, Any]] = []
    nodes_map = s.get("tree", {}).get("nodes", {})
    for idx, entry in enumerate(attempts_log):
        sc = entry.get("score")
        nid = str(entry.get("node") or "") or None
        if isinstance(sc, (int, float)) and not isinstance(sc, bool):
            sc_f = float(sc)
            if _is_better(sc_f, running_best, direction):
                prev_best = running_best
                running_best = sc_f
                running_best_node = nid
                if nid:
                    nd_obj = nodes_map.get(nid) or {}
                    lbl = _node_name(nd_obj) if nd_obj else nid
                    milestones.append(
                        {
                            "x": int(entry["seq"]),
                            "y": sc_f,
                            "node": nid,
                            "gain": round(abs(sc_f - prev_best), 6) if prev_best is not None else 0.0,
                            "label": str(lbl)[:24],
                            "delta_text": f"{sc_f - prev_best:+.4g}" if prev_best is not None else "起点",
                            "role": "primary",
                        }
                    )
        if running_best is not None:
            full_best_by_idx[idx] = running_best
            full_best_node_by_idx[idx] = running_best_node

    best_points: list[list[float]] = []
    best_nodes: list[str | None] = []
    attempt_points: list[list[float | None]] = []
    attempt_nodes: list[str | None] = []
    user_marks: list[dict[str, Any]] = []
    for idx in sampled_indices:
        entry = attempts_log[idx]
        x_seq = int(entry["seq"])
        sc = entry.get("score")
        sc_clean = float(sc) if (isinstance(sc, (int, float)) and not isinstance(sc, bool)) else None
        nid = str(entry.get("node") or "") or None
        attempt_points.append([x_seq, sc_clean])
        attempt_nodes.append(nid)
        if idx in full_best_by_idx:
            best_points.append([x_seq, full_best_by_idx[idx]])
            best_nodes.append(full_best_node_by_idx.get(idx))
        if entry.get("tag") == "user" and sc_clean is not None and len(user_marks) < 8:
            user_marks.append({"x": x_seq, "y": sc_clean, "label": str(entry["node"]), "role": "amber"})

    x_axis: dict[str, Any] = {"label": "模拟完成次序", "kind": "index"}
    if not best_points:
        x_axis["range"] = [0, max(1, max_total)]

    progress_data: dict[str, Any] = {
        "x": x_axis,
        "y": {"label": score_key, "direction": direction},
        "series": [
            {
                "id": "best",
                "name": "历史最优",
                "role": "primary",
                "draw": "step",
                "points": best_points,
                "nodes": best_nodes,
            }
        ],
        "attempts": attempt_points,
        "attempt_nodes": attempt_nodes,
    }
    if milestones:
        progress_data["milestones"] = milestones[-12:]
    baseline_sc = s.get("baseline_score")
    if isinstance(baseline_sc, (int, float)) and not isinstance(baseline_sc, bool):
        progress_data["refs"] = [{"value": float(baseline_sc), "label": "首轮基线"}]
    if user_marks:
        progress_data["marks"] = user_marks

    progress_caption = "阶梯主线为截至该次模拟的全局最优值；空心圆为各节点单次客观得分，底部 × 为失败尝试。"
    if progress_sampled:
        progress_caption += "（已抽样）"

    return {
        "id": "mcts-progress",
        "type": "progress",
        "title": "最优目标收敛曲线",
        "overline": "mcts · 进程",
        "span": 2,
        "height": 320,
        "caption": progress_caption,
        "data": progress_data,
    }


def _to_lineage_node(ctx: ContextProtocol, nd: Mapping[str, Any], kept_ids: set[str]) -> dict[str, Any]:
    nid = str(nd["id"])
    raw_parent = nd.get("parent")
    lin_parent = (
        str(raw_parent)
        if (isinstance(raw_parent, str) and raw_parent != "root" and raw_parent in kept_ids)
        else "root"
    )
    n_vis = int(nd["visits"])
    q_badge = f"Q={float(nd['value_sum']) / n_vis:.2f}" if n_vis > 0 else "Q=—"
    raw_sc = nd.get("raw_score")
    badges = [f"深{int(nd['depth'])}", f"n={n_vis}", q_badge]
    if isinstance(raw_sc, (int, float)) and not isinstance(raw_sc, bool):
        badges.append(_fmt_score(raw_sc))
    if nd.get("tag") == "user":
        badges.append("user")

    self_q = nd.get("self_q")
    quality = (
        min(1.0, max(0.0, float(self_q)))
        if (nd.get("state") == "done" and isinstance(self_q, (int, float)))
        else None
    )
    node = {
        "id": nid,
        "label": nid,
        "name": _node_name(nd),
        "summary": _node_summary(nd),
        "gen": int(nd["depth"]),
        "lane": str(nd.get("branch") or nid),
        "parent": lin_parent,
        "order": int(nd.get("order", 1)),
        "quality": quality,
        "state": str(nd.get("state") or "running"),
        "badges": badges,
        "insp": [],
        "ref": {"meta": {"node": nid}},
    }
    metrics = _node_metrics(ctx, nd)
    if metrics:
        node["metrics"] = metrics
    return node


def _build_lineage_panel(
    ctx: ContextProtocol,
    search_nodes: Sequence[Mapping[str, Any]],
    root_branches: Sequence[Mapping[str, Any]],
) -> dict[str, Any]:
    s, inp = ctx.state, ctx.inputs
    tr = s["tree"]
    best_node_id = s.get("best_node_id")

    must_keep_nodes: set[int] = set()
    if best_node_id:
        best_ancestors = set(tree.ancestor_chain(tr, str(best_node_id)))
        for idx, nd in enumerate(search_nodes):
            if nd["id"] in best_ancestors or nd.get("tag") == "user":
                must_keep_nodes.add(idx)
    kept_node_indices = _downsample_indices(len(search_nodes), _NODE_SAMPLE_CAP - 1, must_keep_nodes)
    lineage_sampled = len(kept_node_indices) < len(search_nodes)
    kept_nodes = [search_nodes[i] for i in kept_node_indices]
    kept_ids = {str(nd["id"]) for nd in kept_nodes}

    start_lbl = _start_label(inp)
    start_name = (
        "起点：还没改过的初始代码"
        if (str(inp.get("initial_program") or "").strip() or inp.get("use_worktree"))
        else "起点：没有起始程序，各分支直接构建实现"
    )
    lanes = [{"id": "root", "label": "起点", "role": "dim"}]
    lanes.extend(
        {"id": str(b["id"]), "label": f"分支 {b['id']} · {_focus_title(b.get('focus'))}"}
        for b in root_branches
        if str(b["id"]) in kept_ids
    )
    root: dict[str, Any] = {
        "id": "root",
        "label": start_lbl,
        "name": start_name,
        "summary": f"{len(lanes) - 1} 条主分支从这里展开 · 未评分",
        "gen": 0,
        "lane": "root",
        "parent": None,
        "order": 0,
        "quality": None,
        "state": "done",
        "badges": [],
        "insp": [],
        "clickable": False,
    }
    root_metrics = _root_metrics(ctx)
    if root_metrics:
        root["metrics"] = root_metrics
        root["summary"] = f"{len(lanes) - 1} 条主分支从这里展开"
    lineage_nodes: list[dict[str, Any]] = [root, *(_to_lineage_node(ctx, nd, kept_ids) for nd in kept_nodes)]

    lineage_caption = (
        "按顶层主分支与树深度展开 MCTS 搜索树；徽标展示子树访问次数 n 与归一化价值均值 Q，点击节点可检视关联工单。"
    )
    if lineage_sampled:
        lineage_caption += "（已抽样）"

    return {
        "id": "mcts-lineage",
        "type": "lineage",
        "title": "MCTS 搜索树拓扑与价值分布",
        "overline": "mcts · 谱系树",
        "span": 2,
        "height": 420,
        "caption": lineage_caption,
        "data": {
            "lanes": lanes,
            "best": best_node_id if (best_node_id in kept_ids) else None,
            "nodes": lineage_nodes,
        },
    }


def _table_sort_key(nd: Mapping[str, Any], direction: str) -> tuple[int, float, float, int, str]:
    sc = nd.get("raw_score")
    n_vis = int(nd["visits"])
    mean_q = (float(nd["value_sum"]) / n_vis) if n_vis > 0 else -1.0
    if isinstance(sc, (int, float)) and not isinstance(sc, bool):
        primary = float(sc) if direction == "min" else -float(sc)
        return (0, primary, -mean_q, -n_vis, str(nd["id"]))
    if nd.get("state") in ("running", "pending"):
        return (1, 0.0, -mean_q, -n_vis, str(nd["id"]))
    return (2, 0.0, -mean_q, -n_vis, str(nd["id"]))


def _build_table_panel(
    ctx: ContextProtocol,
    search_nodes: Sequence[Mapping[str, Any]],
) -> dict[str, Any]:
    inp = ctx.inputs
    score_key = effective_score_key(ctx)
    direction = effective_direction(ctx)

    ranked_nodes = sorted(search_nodes, key=lambda nd: _table_sort_key(nd, direction))
    table_sampled = len(ranked_nodes) > _NODE_SAMPLE_CAP
    if table_sampled:
        ranked_nodes = ranked_nodes[:_NODE_SAMPLE_CAP]

    table_rows: list[list[Any]] = []
    row_nodes: list[str] = []
    default_parent = _start_label(inp)
    for nd in ranked_nodes:
        n_vis = int(nd["visits"])
        mean_q_cell: float | None = round(float(nd["value_sum"]) / n_vis, 4) if n_vis > 0 else None
        raw_sc = nd.get("raw_score")
        sc_cell: float | None = (
            float(raw_sc) if (isinstance(raw_sc, (int, float)) and not isinstance(raw_sc, bool)) else None
        )
        summary_cell = str(nd.get("action_summary") or nd.get("focus") or "—")
        if len(summary_cell) > 96:
            summary_cell = summary_cell[:93] + "..."
        row_nodes.append(str(nd["id"]))
        table_rows.append(
            [
                str(nd["id"]),
                str(nd.get("parent") or default_parent),
                str(nd.get("branch") or nd["id"]),
                int(nd["depth"]),
                sc_cell,
                mean_q_cell,
                n_vis,
                str(nd.get("state") or "running"),
                summary_cell,
            ]
        )

    table_caption = "按客观指标、子树归一化均值 Q、访问次数 n 与树深综合排序。"
    if table_sampled:
        table_caption += "（已抽样）"

    return {
        "id": "mcts-table",
        "type": "table",
        "title": "搜索节点价值与访问排行榜",
        "overline": "mcts · 排行表",
        "span": 2,
        "caption": table_caption,
        "data": {
            "columns": ["节点", "父节点", "主分支", "深度", score_key, "均值 Q", "访问 n", "状态", "策略摘要"],
            "rows": table_rows,
            "row_nodes": row_nodes,
            "highlight": 4,
            "direction_col": 4,
            "direction": direction,
        },
    }


def build_panels(ctx: ContextProtocol) -> list[dict[str, Any]]:
    nodes: Mapping[str, dict[str, Any]] = ctx.state["tree"]["nodes"]
    search_nodes = [nodes[nid] for nid in sorted(nodes.keys()) if nid != "root"]
    root_branches = [nodes[cid] for cid in nodes["root"]["children"] if cid in nodes]
    return [
        _build_stats_panel(ctx, search_nodes, root_branches),
        _build_progress_panel(ctx),
        _build_lineage_panel(ctx, search_nodes, root_branches),
        _build_table_panel(ctx, search_nodes),
    ]
