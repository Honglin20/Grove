"""Five canonical ChartKit panel builders for ``nas_agent``."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

from grove.api import ContextProtocol

from . import pareto
from .prompts import _arch_map

_TERMINAL_ARCH_STAGES: frozenset[str] = frozenset({"completed", "rejected", "failed"})
_INFLIGHT_ARCH_STAGES: frozenset[str] = frozenset({"architect", "coder", "probing", "training", "reflecting"})

_STAGE_DISPLAY_ZH: dict[str, str] = {
    "architect": "设计提案中",
    "coder": "代码实现中",
    "probing": "快速验证中",
    "training": "异步训练中",
    "reflecting": "结构归因中",
    "completed": "已完成",
    "rejected": "约束/门槛淘汰",
    "failed": "失败",
}


def _build_scatter_constraint(inputs: Mapping[str, Any]) -> dict[str, Any] | None:
    s_metric = str(inputs["secondary_metric"]).strip()
    max_params = float(inputs["max_params"])
    max_lat = float(inputs["max_latency_ms"])

    if s_metric == "params" and max_params > 0:
        return {"at_most": True, "value": max_params, "label": f"参数上限 {max_params:g}"}
    if s_metric in ("latency_ms", "latency") and max_lat > 0:
        return {"at_most": True, "value": max_lat, "label": f"延迟上限 {max_lat:g}ms"}
    if max_params > 0 and s_metric not in ("latency_ms", "latency"):
        return {"at_most": True, "value": max_params, "label": f"约束上限 {max_params:g}"}
    if max_lat > 0 and s_metric != "params":
        return {"at_most": True, "value": max_lat, "label": f"约束上限 {max_lat:g}ms"}
    return None


def _build_stats_panel(
    ctx: ContextProtocol,
    state: Mapping[str, Any],
    archs: Sequence[Mapping[str, Any]],
    front_ids: set[str],
    best_rec: Mapping[str, Any] | None,
) -> dict[str, Any]:
    inp = ctx.inputs
    p_metric = str(inp["primary_metric"])
    p_dir = str(inp["primary_direction"])
    s_metric = str(inp["secondary_metric"])
    s_dir = str(inp["secondary_direction"])
    max_arch = max(1, int(inp["max_architectures"]))

    total_minted = len(archs)
    target_total = max(max_arch, total_minted)
    terminal_count = sum(1 for a in archs if a.get("stage") in _TERMINAL_ARCH_STAGES)
    inflight_count = sum(1 for a in archs if a.get("stage") in _INFLIGHT_ARCH_STAGES)
    active_trains = sum(1 for a in archs if a.get("stage") == "training")
    done_trains = int(state.get("trains_completed", 0))

    if best_rec is not None:
        bp_val = float(best_rec["primary_val"])
        best_disp: str | float = f"{bp_val:.4g}"
        bs_val = pareto.finite_float(best_rec.get("secondary_val"))
        sec_cmp = f" · {s_metric}={bs_val:.4g}" if bs_val is not None else ""
        best_cmp = f"{best_rec['id']} ({best_rec.get('arch_name', '')}){sec_cmp}"
    else:
        best_disp = "—"
        best_cmp = "等待首个完成评估的可行架构"

    probes_total = int(state.get("probes_total", 0))
    probes_passed = int(state.get("probes_passed", 0))
    probe_rate_str = f"{(100.0 * probes_passed / probes_total):.0f}%" if probes_total > 0 else "—"

    return {
        "id": "nas-stats",
        "type": "stats",
        "span": 2,
        "data": {
            "items": [
                {
                    "id": "best_primary",
                    "value": best_disp,
                    "caption": f"最优 {p_metric}",
                    "compare": best_cmp,
                    "pin": True,
                },
                {
                    "id": "arch_progress",
                    "value": f"{terminal_count} / {target_total}",
                    "caption": "架构探索进度",
                    "compare": f"已立项 {total_minted} · 在飞 {inflight_count}",
                    "pin": True,
                },
                {
                    "id": "pareto_front",
                    "value": len(front_ids),
                    "caption": "Pareto 前沿规模",
                    "compare": f"{s_metric} ({s_dir}) × {p_metric} ({p_dir})",
                },
                {
                    "id": "probe_pass_rate",
                    "value": probe_rate_str,
                    "caption": "Probe 通过率",
                    "compare": f"{probes_passed} / {probes_total} 次验证通过",
                },
                {
                    "id": "active_trains",
                    "value": active_trains,
                    "caption": "异步训练作业",
                    "compare": f"已完成训练 {done_trains} 项",
                },
            ]
        },
    }


def _build_progress_panel(ctx: ContextProtocol, state: Mapping[str, Any]) -> dict[str, Any]:
    p_metric = str(ctx.inputs["primary_metric"])
    p_dir = str(ctx.inputs["primary_direction"])

    best_curve = [
        [int(pt[0]), float(pt[1])]
        for pt in state.get("best_curve", [])
        if isinstance(pt, (list, tuple)) and len(pt) == 2 and pareto.finite_float(pt[1]) is not None
    ]
    attempts_pts = [
        [int(att[0]), pareto.finite_float(att[1])]
        for att in state.get("progress_attempts", [])
        if isinstance(att, (list, tuple)) and len(att) == 2
    ]
    prog_sampled = False
    if len(best_curve) + len(attempts_pts) > 1960:
        prog_sampled = True
        if len(best_curve) > 980:
            step_b = max(1, (len(best_curve) - 1) // 979)
            best_curve = [*best_curve[::step_b][:979], best_curve[-1]]
        if len(attempts_pts) > 980:
            step_a = max(1, (len(attempts_pts) - 1) // 979)
            attempts_pts = [*attempts_pts[::step_a][:979], attempts_pts[-1]]

    marks_raw = [
        {
            "x": int(mk["x"]),
            "y": float(mk["y"]),
            "label": str(mk.get("label") or ""),
            "role": str(mk.get("role") or "good"),
        }
        for mk in state.get("progress_marks", [])
        if isinstance(mk, Mapping)
        and pareto.finite_float(mk.get("x")) is not None
        and pareto.finite_float(mk.get("y")) is not None
    ]
    prog_data: dict[str, Any] = {
        "x": {"label": "评估完成次序", "kind": "index"},
        "y": {"label": p_metric, "direction": p_dir},
        "series": [
            {
                "id": "best",
                "name": f"历史最优 {p_metric}",
                "role": "primary",
                "draw": "step",
                "points": best_curve,
            }
        ],
        "attempts": attempts_pts,
    }
    if marks_raw:
        prog_data["marks"] = marks_raw[-12:]
    prog_caption = f"阶梯主线追踪迄今满足硬件约束架构的最优 {p_metric}；圆环为各架构评估值，底端 × 为淘汰或异常尝试。"
    if prog_sampled:
        prog_caption += "（已抽样）"
    return {
        "id": "nas-progress",
        "type": "progress",
        "title": f"最优 {p_metric} 收敛曲线",
        "overline": "nas_agent · 架构进化轨迹",
        "span": 2,
        "caption": prog_caption,
        "data": prog_data,
    }


def _build_pareto_panel(
    ctx: ContextProtocol,
    archs: Sequence[Mapping[str, Any]],
    front_ids: set[str],
) -> dict[str, Any] | None:
    inp = ctx.inputs
    p_metric = str(inp["primary_metric"])
    p_dir = str(inp["primary_direction"])
    s_metric = str(inp["secondary_metric"])
    s_dir = str(inp["secondary_direction"])

    scatter_points = [
        {
            "id": str(a["id"]),
            "x": xv,
            "y": yv,
            "front": str(a["id"]) in front_ids,
        }
        for a in archs
        if a.get("feasible") is True
        and (xv := pareto.finite_float(a.get("secondary_val"))) is not None
        and (yv := pareto.finite_float(a.get("primary_val"))) is not None
    ]
    if not scatter_points:
        return None

    scatter_sampled = False
    if len(scatter_points) > 1980:
        scatter_sampled = True
        front_pts = [pt for pt in scatter_points if pt["front"]]
        other_pts = [pt for pt in scatter_points if not pt["front"]]
        keep_other = max(0, 1980 - len(front_pts))
        if keep_other > 0 and other_pts:
            step_o = max(1, len(other_pts) // keep_other)
            other_pts = other_pts[::step_o][:keep_other]
        else:
            other_pts = []
        scatter_points = (front_pts + other_pts)[:1980]

    scatter_data: dict[str, Any] = {
        "x": {"label": s_metric, "direction": s_dir},
        "y": {"label": p_metric, "direction": p_dir},
        "points": scatter_points,
    }
    constraint_cfg = _build_scatter_constraint(inp)
    if constraint_cfg is not None:
        scatter_data["constraint"] = constraint_cfg
    scatter_caption = "实心高亮节点与阶梯线标示非支配 Pareto 前沿架构；空心圆环为满足约束但被支配的候选架构。"
    if scatter_sampled:
        scatter_caption += "（已抽样）"
    return {
        "id": "nas-pareto",
        "type": "scatter",
        "title": f"二维 Pareto 权衡前沿 ({s_metric} vs {p_metric})",
        "overline": "nas_agent · 多目标非支配前沿",
        "span": 2,
        "caption": scatter_caption,
        "data": scatter_data,
    }


def _downsample_lineage_nodes(
    lineage_nodes: list[dict[str, Any]],
    front_ids: set[str],
    best_id: str | None,
    focus_id: str | None,
) -> list[dict[str, Any]]:
    must_keep = set(front_ids)
    if best_id:
        must_keep.add(best_id)
    if focus_id:
        must_keep.add(focus_id)
    pinned_nodes = [n for n in lineage_nodes if n["id"] in must_keep]
    rest_nodes = [n for n in lineage_nodes if n["id"] not in must_keep]
    budget_rest = max(0, 1980 - len(pinned_nodes))
    if budget_rest > 0 and rest_nodes:
        step_n = max(1, len(rest_nodes) // budget_rest)
        rest_nodes = rest_nodes[::step_n][:budget_rest]
    else:
        rest_nodes = []
    kept_set = {n["id"] for n in pinned_nodes} | {n["id"] for n in rest_nodes}
    trimmed: list[dict[str, Any]] = []
    for n in pinned_nodes + rest_nodes:
        nc = dict(n)
        if nc.get("parent") not in kept_set:
            nc["parent"] = None
        nc["insp"] = [x for x in nc.get("insp", ()) if x in kept_set]
        trimmed.append(nc)
    return trimmed[:1980]


def _build_single_lineage_node(
    a: Mapping[str, Any],
    by_id: Mapping[str, Mapping[str, Any]],
    front_ids: set[str],
    qualities: Mapping[str, float],
    sibling_counters: dict[str, int],
) -> tuple[dict[str, Any], str]:
    aid = str(a["id"])
    raw_base = a.get("base_arch_id")
    parent_id = str(raw_base) if (isinstance(raw_base, str) and raw_base in by_id) else None
    lane_id = str(a.get("lane") or (by_id[parent_id]["lane"] if parent_id else aid))

    sib_key = parent_id or "__root__"
    sibling_counters[sib_key] = sibling_counters.get(sib_key, 0) + 1

    stage = str(a.get("stage") or "architect")
    if stage == "completed":
        node_state = "done"
    elif stage in ("failed", "rejected"):
        node_state = "failed"
    else:
        node_state = "running"

    node_badges: list[str] = []
    if "user" in (a.get("badges") or ()):
        node_badges.append("user")
    if aid in front_ids:
        node_badges.append("PF")
    elif stage == "training":
        node_badges.append("train")

    insp_list = [str(x) for x in (a.get("insp") or ()) if str(x) in by_id and str(x) != parent_id]
    card_name = str(a.get("arch_name") or "").strip() or f"架构 {aid}"
    raw_card_summary = (
        str(a.get("impl_summary") or "").strip()
        or str(a.get("hypothesis") or "").strip()
        or "; ".join(str(r) for r in (a.get("rejection_reasons") or ()) if str(r).strip())
        or str(a.get("failure_detail") or "").strip()
    )

    node = {
        "id": aid,
        "label": aid,
        "name": card_name[:48],
        "summary": raw_card_summary[:120],
        "gen": int(a.get("gen") or 0),
        "lane": lane_id,
        "parent": parent_id,
        "order": sibling_counters[sib_key],
        "quality": qualities.get(aid),
        "state": node_state,
        "badges": node_badges,
        "insp": insp_list,
        "ref": {"meta": {"arch": aid}},
    }
    return node, lane_id


def _build_lineage_panel(
    ctx: ContextProtocol,
    state: Mapping[str, Any],
    archs: list[dict[str, Any]],
    front_ids: set[str],
    best_id: str | None,
) -> dict[str, Any]:
    p_dir = str(ctx.inputs["primary_direction"])
    qualities = pareto.normalize_qualities(archs, direction=p_dir, require_feasible=True)
    by_id = _arch_map(state)
    lanes: list[dict[str, str]] = []
    seen_lanes: set[str] = set()
    sibling_counters: dict[str, int] = {}
    lineage_nodes: list[dict[str, Any]] = []
    focus_id: str | None = None

    for a in archs:
        node, lane_id = _build_single_lineage_node(a, by_id, front_ids, qualities, sibling_counters)
        if lane_id not in seen_lanes:
            seen_lanes.add(lane_id)
            lanes.append({"id": lane_id, "label": f"谱系 {lane_id}"})
        if node["insp"]:
            focus_id = str(node["id"])
        lineage_nodes.append(node)

    lineage_sampled = len(lineage_nodes) > 1980
    if lineage_sampled:
        lineage_nodes = _downsample_lineage_nodes(lineage_nodes, front_ids, best_id, focus_id)

    lineage_data: dict[str, Any] = {
        "lanes": lanes,
        "best": best_id,
        "nodes": lineage_nodes,
    }
    if focus_id is not None and any(n["id"] == focus_id for n in lineage_nodes):
        lineage_data["focus"] = focus_id
    lineage_caption = (
        "每个节点对应独立 Git Worktree 演化出的架构分支；"
        "点击任意节点可在右侧检查器查看其全流程工单与代码 patch.diff。"
    )
    if lineage_sampled:
        lineage_caption += "（已抽样）"
    return {
        "id": "nas-lineage",
        "type": "lineage",
        "title": "Git Worktree 架构演化谱系",
        "overline": "nas_agent · 工作树 DAG",
        "span": 2,
        "caption": lineage_caption,
        "data": lineage_data,
    }


def _table_sort_key(a: Mapping[str, Any], p_sign: float, s_sign: float) -> tuple[int, float, float, int]:
    pv = pareto.finite_float(a.get("primary_val"))
    sv = pareto.finite_float(a.get("secondary_val"))
    if a.get("feasible", False) is True and pv is not None:
        return (0, -p_sign * pv, -(s_sign * sv) if sv is not None else 0.0, int(a.get("order", 0)))
    if a.get("stage") in _INFLIGHT_ARCH_STAGES:
        return (1, 0.0, 0.0, int(a.get("order", 0)))
    return (2, -(p_sign * pv) if pv is not None else 0.0, 0.0, int(a.get("order", 0)))


def _build_table_panel(
    ctx: ContextProtocol,
    archs: Sequence[Mapping[str, Any]],
    front_ids: set[str],
) -> dict[str, Any]:
    inp = ctx.inputs
    p_metric = str(inp["primary_metric"])
    p_dir = str(inp["primary_direction"])
    s_metric = str(inp["secondary_metric"])
    s_dir = str(inp["secondary_direction"])
    p_sign = -1.0 if p_dir == "min" else 1.0
    s_sign = -1.0 if s_dir == "min" else 1.0

    table_rows: list[list[Any]] = []
    for a in sorted(archs, key=lambda rec: _table_sort_key(rec, p_sign, s_sign)):
        aid = str(a["id"])
        aname = str(a.get("arch_name") or aid)
        disp_arch = aid if aname == f"pending_{aid}" else f"{aid} · {aname}"
        parent_disp = str(a.get("base_arch_id") or "HEAD")
        sec_cell = pareto.finite_float(a.get("secondary_val"))
        sec_out: int | float | None = (
            int(sec_cell) if (sec_cell is not None and s_metric == "params" and sec_cell.is_integer()) else sec_cell
        )
        stage = str(a.get("stage") or "architect")
        status_lbl = _STAGE_DISPLAY_ZH.get(stage, stage)
        if aid in front_ids and stage in ("completed", "reflecting"):
            status_lbl = f"★ Pareto前沿 ({status_lbl})"

        table_rows.append(
            [
                disp_arch,
                parent_disp,
                sec_out,
                pareto.finite_float(a.get("latency_ms")),
                pareto.finite_float(a.get("proxy_score")),
                pareto.finite_float(a.get("primary_val")),
                status_lbl,
            ]
        )

    table_panel: dict[str, Any] = {
        "id": "nas-table",
        "type": "table",
        "title": "架构搜索评估总表",
        "overline": "nas_agent · 候选明细",
        "span": 2,
        "data": {
            "columns": ["架构", "基线父代", s_metric, "latency_ms", "proxy_score", p_metric, "状态"],
            "rows": table_rows[:1980],
            "highlight": 5,
            "direction_col": 5,
            "direction": p_dir,
        },
    }
    if len(table_rows) > 1980:
        table_panel["caption"] = f"共 {len(table_rows)} 个架构，表格保留排序前 1,980 项。（已抽样）"
    return table_panel


def publish_panels(ctx: ContextProtocol, state: Mapping[str, Any]) -> None:
    """Build and publish the 5 canonical ``nas_agent`` Web panels (`panel-contract.md` §2–§7)."""
    inp = ctx.inputs
    p_dir = str(inp["primary_direction"])
    s_dir = str(inp["secondary_direction"])

    archs: list[dict[str, Any]] = [a for a in state.get("architectures", []) if isinstance(a, dict)]
    front_ids = pareto.pareto_front_ids(archs, x_direction=s_dir, y_direction=p_dir, require_feasible=True)
    best_rec = pareto.select_best_primary(archs, x_direction=s_dir, y_direction=p_dir, require_feasible=True)
    best_id = str(best_rec["id"]) if best_rec is not None else None

    panels: list[dict[str, Any]] = [
        _build_stats_panel(ctx, state, archs, front_ids, best_rec),
        _build_progress_panel(ctx, state),
    ]
    pareto_panel = _build_pareto_panel(ctx, archs, front_ids)
    if pareto_panel is not None:
        panels.append(pareto_panel)
    panels.append(_build_lineage_panel(ctx, state, archs, front_ids, best_id))
    panels.append(_build_table_panel(ctx, archs, front_ids))
    ctx.publish(panels)
