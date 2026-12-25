"""The ChartKit panels of a ``nas_agent`` run: the numbers that are pinned, the best-so-far curve, the Pareto
front, the lineage and the table (``docs/web/panel-contract.md`` §2–§7)."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

from grove.api import ContextProtocol

from . import pareto
from .lineage import _INFLIGHT_ARCH_STAGES, _STAGE_DISPLAY_ZH, _TERMINAL_ARCH_STAGES, build_lineage_panel
from .prompts import effective_max_architectures, effective_metrics

__all__ = ["publish_panels"]


def _build_scatter_constraint(inputs: Mapping[str, Any], s_metric: str) -> dict[str, Any] | None:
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


def _best_item(
    p_metric: str, s_metric: str, best_rec: Mapping[str, Any] | None, base_pri: float | None
) -> dict[str, Any]:
    """``最优 …``: the best candidate there is, read against the baseline. Nothing is the best before a candidate
    measures better than the code the run started from."""
    item: dict[str, Any] = {
        "id": "best_primary",
        "metric": p_metric,
        "value": "—",
        "caption": f"最优 {p_metric}",
        "pin": True,
        "best": True,
    }
    if best_rec is None:
        item["compare"] = "尚无方案超过基线" if base_pri is not None else "等待首个完成评估的可行架构"
        return item
    value = float(best_rec["primary_val"])
    named = str(best_rec.get("arch_name") or best_rec["id"])
    if base_pri is not None:
        delta = value - base_pri
        said = "与基线持平" if delta == 0 else f"比基线{'高' if delta > 0 else '低'} {abs(delta):.4g}"
    else:
        secondary = pareto.finite_float(best_rec.get("secondary_val"))
        said = f"{s_metric}={secondary:.4g}" if secondary is not None else ""
    item["value"] = f"{value:.4g}"
    item["compare"] = f"{best_rec['id']}（{named}）" + (f"· {said}" if said else "")
    return item


def _build_stats_panel(
    ctx: ContextProtocol,
    state: Mapping[str, Any],
    archs: Sequence[Mapping[str, Any]],
    front_ids: set[str],
    best_rec: Mapping[str, Any] | None,
) -> dict[str, Any]:
    p_metric, p_dir, s_metric, s_dir = effective_metrics(ctx, state)
    baseline = state.get("baseline") if isinstance(state.get("baseline"), Mapping) else None
    base_pri = pareto.finite_float(baseline.get("primary")) if baseline else None

    total_minted = len(archs)
    # A round is over once its candidate was evaluated (it may still be reflected on) or ended before an evaluation;
    # user notes may add candidates past the plan
    target_total = max(effective_max_architectures(ctx, state), total_minted)
    done_count = sum(1 for a in archs if a.get("eval_index") is not None or a.get("stage") in _TERMINAL_ARCH_STAGES)
    inflight_count = sum(1 for a in archs if a.get("stage") in _INFLIGHT_ARCH_STAGES)
    active_trains = sum(1 for a in archs if a.get("stage") == "training")
    done_trains = int(state.get("trains_completed", 0))

    probes_total = int(state.get("probes_total", 0))
    probes_passed = int(state.get("probes_passed", 0))
    probe_rate = f"{(100.0 * probes_passed / probes_total):.0f}%" if probes_total > 0 else "—"
    progress_compare = f"已完成 {done_count} / {target_total} · 已开始 {total_minted} · 进行中 {inflight_count}"

    return {
        "id": "nas-stats",
        "type": "stats",
        "span": 2,
        "data": {
            "items": [
                _best_item(p_metric, s_metric, best_rec, base_pri),
                {
                    "id": "arch_progress",
                    "value": done_count,
                    "total": target_total,
                    "unit": "个方案",
                    "progress": True,
                    "caption": "架构探索进度",
                    "compare": progress_compare,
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
                    "value": probe_rate,
                    "caption": "评估通过率",
                    "compare": f"{probes_passed} / {probes_total} 次评估通过",
                },
                {
                    "id": "active_trains",
                    "value": active_trains,
                    "caption": "训练中",
                    "compare": f"已完成训练 {done_trains} 项",
                },
            ]
        },
    }


def _build_progress_panel(ctx: ContextProtocol, state: Mapping[str, Any]) -> dict[str, Any]:
    p_metric, p_dir, _, _ = effective_metrics(ctx, state)
    archs = [a for a in state.get("architectures", []) if isinstance(a, Mapping)]
    idx_to_arch: dict[int, Mapping[str, Any]] = {
        int(a["eval_index"]): a
        for a in archs
        if isinstance(a.get("eval_index"), int) and not isinstance(a.get("eval_index"), bool)
    }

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

    best_nodes: list[str | None] = [
        str(idx_to_arch[pt[0]]["id"]) if pt[0] in idx_to_arch else None for pt in best_curve
    ]
    attempt_nodes: list[str | None] = [
        str(idx_to_arch[att[0]]["id"]) if att[0] in idx_to_arch else None for att in attempts_pts
    ]
    milestones: list[dict[str, Any]] = []
    prev_y: float | None = None
    for idx, pt in enumerate(best_curve):
        cur_y = float(pt[1])
        improved = prev_y is None or (cur_y < prev_y if p_dir == "min" else cur_y > prev_y)
        nid = best_nodes[idx]
        if improved and nid:
            arch = idx_to_arch.get(pt[0]) or {}
            gain = abs(cur_y - prev_y) if prev_y is not None else 0.0
            milestones.append(
                {
                    "x": pt[0],
                    "y": cur_y,
                    "node": nid,
                    "gain": round(gain, 6),
                    "label": str(arch.get("arch_name") or nid)[:24],
                    "delta_text": f"{cur_y - prev_y:+.4g}" if prev_y is not None else "起点",
                    "role": "primary",
                }
            )
        prev_y = cur_y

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
        "y": {"label": p_metric, "metric": p_metric, "direction": p_dir},
        "series": [
            {
                "id": "best",
                "name": f"历史最优 {p_metric}",
                "role": "primary",
                "draw": "step",
                "points": best_curve,
                "nodes": best_nodes,
            }
        ],
        "attempts": attempts_pts,
        "attempt_nodes": attempt_nodes,
    }
    if milestones:
        prog_data["milestones"] = milestones[-12:]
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
    state: Mapping[str, Any],
    archs: Sequence[Mapping[str, Any]],
    front_ids: set[str],
) -> dict[str, Any] | None:
    p_metric, p_dir, s_metric, s_dir = effective_metrics(ctx, state)
    if not str(s_metric or "").strip():
        return None

    scatter_points: list[dict[str, Any]] = []
    for a in archs:
        xv = pareto.finite_float(a.get("secondary_val"))
        yv = pareto.finite_float(a.get("primary_val"))
        if xv is None or yv is None:
            continue
        aid = str(a["id"])
        feasible = a.get("feasible") is True
        group_lbl = str(a.get("base_arch_id") or a.get("category") or "root")
        scatter_points.append(
            {
                "id": aid,
                "node": aid,
                "x": xv,
                "y": yv,
                "group": group_lbl,
                "feasible": feasible,
                "front": (aid in front_ids) if feasible else False,
            }
        )
    if not scatter_points or not any(pt["feasible"] for pt in scatter_points):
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
        "x": {"label": s_metric, "metric": s_metric, "direction": s_dir},
        "y": {"label": p_metric, "metric": p_metric, "direction": p_dir},
        "points": scatter_points,
    }
    constraint_cfg = _build_scatter_constraint(ctx.inputs, s_metric)
    if constraint_cfg is not None:
        scatter_data["constraint"] = constraint_cfg
    scatter_caption = "实心高亮节点与阶梯线标示非支配 Pareto 前沿架构；空心圆环为被支配候选，淡色空心环为近界违约点。"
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
    state: Mapping[str, Any],
    archs: Sequence[Mapping[str, Any]],
    front_ids: set[str],
) -> dict[str, Any]:
    p_metric, p_dir, s_metric, s_dir = effective_metrics(ctx, state)
    p_sign = -1.0 if p_dir == "min" else 1.0
    s_sign = -1.0 if s_dir == "min" else 1.0
    has_baseline = isinstance(state.get("baseline"), Mapping)

    table_rows: list[list[Any]] = []
    row_nodes: list[str] = []
    for a in sorted(archs, key=lambda rec: _table_sort_key(rec, p_sign, s_sign)):
        aid = str(a["id"])
        aname = str(a.get("arch_name") or "").strip()
        disp_arch = f"{aid} · {aname}" if aname else aid
        parent_disp = str(a.get("base_arch_id") or ("基线" if has_baseline else "HEAD"))
        sec_cell = pareto.finite_float(a.get("secondary_val"))
        sec_out: int | float | None = (
            int(sec_cell) if (sec_cell is not None and s_metric == "params" and sec_cell.is_integer()) else sec_cell
        )
        stage = str(a.get("stage") or "architect")
        status_lbl = _STAGE_DISPLAY_ZH.get(stage, stage)
        if aid in front_ids and stage in ("completed", "reflecting"):
            status_lbl = f"★ Pareto前沿 ({status_lbl})"

        row_nodes.append(aid)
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
            "row_nodes": row_nodes[:1980],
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
    _, p_dir, _, s_dir = effective_metrics(ctx, state)

    archs: list[dict[str, Any]] = [a for a in state.get("architectures", []) if isinstance(a, dict)]
    front_ids = pareto.pareto_front_ids(archs, x_direction=s_dir, y_direction=p_dir, require_feasible=True)
    best_rec = pareto.select_best_primary(archs, x_direction=s_dir, y_direction=p_dir, require_feasible=True)
    baseline = state.get("baseline") if isinstance(state.get("baseline"), Mapping) else {}
    base_pri = pareto.finite_float(baseline.get("primary"))
    # Nothing is the best until a candidate measures better than the code the run started from
    if (
        best_rec is not None
        and base_pri is not None
        and not pareto.is_better(float(best_rec["primary_val"]), base_pri, p_dir)
    ):
        best_rec = None
    best_id = str(best_rec["id"]) if best_rec is not None else None

    panels: list[dict[str, Any]] = [
        _build_stats_panel(ctx, state, archs, front_ids, best_rec),
        _build_progress_panel(ctx, state),
    ]
    pareto_panel = _build_pareto_panel(ctx, state, archs, front_ids)
    if pareto_panel is not None:
        panels.append(pareto_panel)
    panels.append(build_lineage_panel(ctx, state, archs, front_ids, best_id))
    panels.append(_build_table_panel(ctx, state, archs, front_ids))
    ctx.publish(panels)
