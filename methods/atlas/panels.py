"""Atlas structured panels (graph canvas + Stage B/C/D/E panels + node-level panels).

Strictly supports elastic Dual-Objective (accuracy + latency Pareto) and Single-Objective
(no fake Pareto scatter; stems + heatmap + view-consistency + category bars) modes.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Mapping
from typing import Any

from grove.api import ContextProtocol, metric_entry

from .scoring import is_finite_num, kendall_tau, pareto_front_ids
from .state import candidate_budget, effective_lineages, effective_rounds


def _safe_num(val: Any) -> float | None:
    return float(val) if is_finite_num(val) else None


def _clip(text: Any, limit: int = 80) -> str:
    clean = " ".join(str(text or "").split())
    return clean if len(clean) <= limit else f"{clean[: limit - 1]}…"


def _cand_metrics(cand: Mapping[str, Any], dual: bool) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    if is_finite_num(cand.get("agg_a")):
        out.append(metric_entry("agg_a", float(cand["agg_a"]), "max", decimals=3))
    if is_finite_num(cand.get("worst_z")):
        out.append(metric_entry("worst_z", float(cand["worst_z"]), "max", decimals=3))
    if dual and is_finite_num(cand.get("latency")):
        out.append(metric_entry("latency", float(cand["latency"]), "min", decimals=3))
    if is_finite_num(cand.get("params")):
        out.append(metric_entry("params", float(cand["params"]), "min", decimals=0))
    for vid, zv in sorted((cand.get("view_z") or {}).items()):
        if is_finite_num(zv):
            out.append(metric_entry(f"z_{vid}", float(zv), "max", decimals=2))
    return out


def _build_prep_group(s: Mapping[str, Any]) -> tuple[dict[str, Any], list[dict[str, Any]], list[dict[str, Any]]]:
    prep_done = s.get("prep_done") or {}
    phase = str(s.get("phase") or "A")
    group = {"id": "prep", "label": "准备阶段 (A–C)", "kind": "phase", "layout": "flow"}

    def st(key: str, active_phase: str) -> str:
        if prep_done.get(key):
            return "done"
        return "running" if phase == active_phase else "pending"

    nodes = [
        {
            "id": "prep_survey",
            "group": "prep",
            "kind": "step",
            "label": "A 工程适配",
            "name": "适配层契约校验 (A1–A10)",
            "state": st("survey", "A"),
            "summary": f"重试 {int(s.get('survey_attempts', 0))} 次",
            "ref": {"meta": {"step": "survey"}},
        },
        {
            "id": "prep_views",
            "group": "prep",
            "kind": "step",
            "label": "B 数据视图",
            "name": "证据驱动视图构建",
            "state": st("views", "B"),
            "summary": f"视图 {len(s.get('views') or ())} 个"
            + ("（单视图）" if s.get("single_view_mode") else ""),
            "ref": {"meta": {"step": "views"}},
        },
        {
            "id": "prep_calib",
            "group": "prep",
            "kind": "step",
            "label": "C 保真标定",
            "name": "长曲线 / 噪声 / 探针剪枝",
            "state": st("calib", "C"),
            "summary": f"B={int(s.get('budget_steps', 0))} 步",
            "ref": {"meta": {"step": "calib"}},
        },
    ]
    report = s.get("contract_report") or {}
    if isinstance(report.get("passed_count"), int):
        nodes[0]["metrics"] = [metric_entry("checks_passed", report["passed_count"], "max", decimals=0)]
    if isinstance(s.get("split_evidence"), Mapping) and is_finite_num(s["split_evidence"].get("r0_auc")):
        nodes[1]["metrics"] = [metric_entry("r0_auc", float(s["split_evidence"]["r0_auc"]), "min", decimals=3)]
    if s.get("protocol_fingerprint"):
        nodes[2]["badges"] = ["已锁定"]
    edges = [
        {"from": "prep_survey", "to": "prep_views", "kind": "flow"},
        {"from": "prep_views", "to": "prep_calib", "kind": "flow"},
    ]
    if int(s.get("survey_attempts", 0)) > 1:
        edges.append({"from": "prep_survey", "to": "prep_survey", "kind": "loop", "label": "重派"})
    return group, nodes, edges


def _build_final_group(s: Mapping[str, Any]) -> tuple[dict[str, Any], list[dict[str, Any]], list[dict[str, Any]]]:
    fdone = s.get("final_done") or {}
    phase = str(s.get("phase") or "A")
    group = {"id": "final", "label": "收尾阶段 (E)", "kind": "phase", "layout": "flow"}

    def st(key: str) -> str:
        if fdone.get(key):
            return "done"
        return "running" if phase == "E" else "pending"

    sel_cnt = len(s.get("final_selection") or ())
    nodes = [
        {
            "id": "final_select",
            "group": "final",
            "kind": "step",
            "label": "E 筛选 Y 个",
            "name": "前沿 / 多样性 / 锚点筛选",
            "state": st("select"),
            "summary": f"入选 {sel_cnt} 个候选" if sel_cnt else "等待搜索结束",
            "ref": {"meta": {"step": "select"}},
        },
        {
            "id": "final_train",
            "group": "final",
            "kind": "step",
            "label": "E 完整训练",
            "name": "原协议完整训练与评测",
            "state": st("full_train"),
            "summary": f"完成 {len(s.get('final_results') or ())} 项",
            "ref": {"meta": {"step": "full_train"}},
        },
        {
            "id": "final_report",
            "group": "final",
            "kind": "step",
            "label": "E 最终报告",
            "name": "排序一致性与降级摘要",
            "state": st("report"),
            "summary": "已生成" if fdone.get("report") else "待生成",
            "ref": {"meta": {"step": "report"}},
        },
    ]
    edges = [
        {"from": "final_select", "to": "final_train", "kind": "flow"},
        {"from": "final_train", "to": "final_report", "kind": "flow"},
    ]
    return group, nodes, edges


def _cand_badges(cand: Mapping[str, Any], front_ids: set[str], selected_ids: set[str]) -> list[str]:
    badges: list[str] = [str(cand.get("direction_type") or "acc")]
    if cand.get("partial"):
        badges.append("partial")
    if cand.get("lowfi_underestimated"):
        badges.append("lowfi_underestimated")
    if str(cand["id"]) in front_ids:
        badges.append("前沿")
    if str(cand["id"]) in selected_ids:
        badges.append("完整训练")
    return badges[:4]


def _graph_cand_nodes_and_edges(
    lin: Mapping[str, Any],
    front_ids: set[str],
    selected_ids: set[str],
    dual: bool,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    cands_map = lin.get("cands") or {}
    order = list(lin.get("order") or ())
    scores = [float(c["agg_a"]) for c in cands_map.values() if isinstance(c, Mapping) and is_finite_num(c.get("agg_a"))]
    lo_s, hi_s = (min(scores), max(scores)) if scores else (0.0, 1.0)
    span_s = max(hi_s - lo_s, 1e-9)

    nodes: list[dict[str, Any]] = []
    edges: list[dict[str, Any]] = []
    lane_roots: set[str] = set()
    for cid in order:
        c = cands_map.get(cid)
        if not isinstance(c, Mapping):
            continue
        lid = str(c.get("lane") or "search")
        outcome = c.get("outcome")
        n_state = "failed" if outcome in ("failed", "violation") else ("done" if outcome is not None else "running")
        qual: float | None = None
        if is_finite_num(c.get("agg_a")):
            norm = max(0.0, min(1.0, (float(c["agg_a"]) - lo_s) / span_s))
            qual = 1.0 if cid == lin.get("best_id") else round(norm, 4)
        node: dict[str, Any] = {
            "id": str(cid),
            "group": lid,
            "kind": "candidate",
            "label": str(cid),
            "name": _clip(c.get("plan_title") or cid, 44),
            "summary": _clip(c.get("last_summary") or c.get("stage") or "", 80),
            "gen": int(c.get("gen", 0)),
            "order": int(c.get("order", 1)),
            "state": n_state,
            "quality": qual,
            "badges": _cand_badges(c, front_ids, selected_ids),
            "ref": {"meta": {"cand": str(cid)}},
        }
        metrics = _cand_metrics(c, dual)
        if metrics:
            node["metrics"] = metrics
        nodes.append(node)
        parent = c.get("parent")
        if parent and str(parent) in cands_map:
            edges.append({"from": str(parent), "to": str(cid), "kind": "parent"})
        elif lid not in lane_roots:
            lane_roots.add(lid)
            edges.append({"from": "prep_calib", "to": str(cid), "kind": "flow"})
        edges.extend(
            {"from": str(ref_id), "to": str(cid), "kind": "ref"}
            for ref_id in (c.get("refs") or ())
            if str(ref_id) in cands_map
        )
    return nodes, edges


def _graph_panel(s: Mapping[str, Any], front_ids: set[str]) -> dict[str, Any]:
    dual = bool(s.get("dual_objective", False))
    prep_g, prep_nodes, prep_edges = _build_prep_group(s)
    fin_g, fin_nodes, fin_edges = _build_final_group(s)

    groups: list[dict[str, Any]] = [prep_g]
    nodes: list[dict[str, Any]] = [*prep_nodes]
    edges: list[dict[str, Any]] = [*prep_edges]

    lin = s.get("lineage") or {}
    lanes = list(lin.get("lanes") or ())
    cands_map = lin.get("cands") or {}
    selected_ids = {str(x.get("id")) for x in (s.get("final_selection") or ()) if isinstance(x, Mapping)}

    if lanes:
        groups.append({"id": "search", "label": "搜索阶段 (D)", "kind": "phase", "layout": "lanes"})
        for ln in lanes:
            lid = str(ln["id"])
            retired = ln.get("status") == "retired"
            label = f"{lid} ({ln.get('type', 'acc')})" + (" [已退休]" if retired else "")
            g_obj: dict[str, Any] = {
                "id": lid,
                "label": label,
                "kind": "lane",
                "layout": "generations",
                "parent": "search",
            }
            if retired:
                g_obj["collapsed"] = True
            groups.append(g_obj)
            if ln.get("spawn_from") and str(ln["spawn_from"]) in cands_map:
                edges.append({"from": str(ln["spawn_from"]), "to": lid, "kind": "spawn", "label": "新立"})

    c_nodes, c_edges = _graph_cand_nodes_and_edges(lin, front_ids, selected_ids, dual)
    nodes.extend(c_nodes)
    edges.extend(c_edges)
    groups.append(fin_g)
    nodes.extend(fin_nodes)
    edges.extend(fin_edges)
    if s.get("phase") == "E" and lanes:
        edges.extend({"from": str(ln["id"]), "to": "final_select", "kind": "flow"} for ln in lanes)

    valid_ep = {str(g["id"]) for g in groups} | {str(n["id"]) for n in nodes}
    edges = [e for e in edges if e["from"] in valid_ep and e["to"] in valid_ep]
    return {
        "id": "atlas-graph",
        "type": "graph",
        "title": "Atlas 全流程拓扑画布",
        "overline": "atlas · 画布",
        "span": 2,
        "height": 420,
        "data": {"groups": groups, "nodes": nodes, "edges": edges},
    }


def _stats_panel(ctx: ContextProtocol, s: Mapping[str, Any], front_ids: set[str]) -> dict[str, Any]:
    dual = bool(s.get("dual_objective", False))
    lin = s.get("lineage") or {}
    m = effective_lineages(s, ctx.inputs)
    x_rounds = effective_rounds(s, ctx.inputs)
    evaluated = int(s.get("evaluated_count", 0))
    done_rounds = evaluated // max(1, m)
    best_a = lin.get("best_agg_a")
    cands = list((lin.get("cands") or {}).values())
    inflight = sum(1 for c in cands if isinstance(c, Mapping) and c.get("outcome") is None)
    failed = sum(1 for c in cands if isinstance(c, Mapping) and c.get("outcome") in ("failed", "violation"))
    fail_rate = f"{(100.0 * failed / len(cands)):.0f}%" if cands else "0%"

    items: list[dict[str, Any]] = [
        {
            "id": "best_agg_a",
            "value": round(float(best_a), 4) if is_finite_num(best_a) else "—",
            "caption": "当前最佳聚合精度 A",
            "compare": f"候选 {lin.get('best_id')}" if lin.get("best_id") else "等待评估",
            "metric": "agg_a",
            "best": True,
            "pin": True,
        },
        {
            "id": "round_progress",
            "value": done_rounds,
            "total": x_rounds,
            "unit": "轮",
            "progress": True,
            "caption": "等效轮次进度",
            "compare": f"已评 {evaluated}/{candidate_budget(s, ctx.inputs)} 候选",
            "pin": True,
        },
        {
            "id": "views_count",
            "value": len(s.get("views") or ()),
            "unit": "个视图",
            "caption": "数据视图数",
            "compare": "单视图模式" if s.get("single_view_mode") else "交叉评估启用",
            "pin": True,
        },
    ]
    if dual:
        best_lat = lin.get("best_latency")
        items.append(
            {
                "id": "best_latency",
                "value": round(float(best_lat), 4) if is_finite_num(best_lat) else "—",
                "caption": "容差内最低时延",
                "compare": f"前沿 {len(front_ids)} 个 · 候选 {lin.get('best_latency_id') or '—'}",
                "pin": True,
            }
        )
    items.append({"id": "inflight", "value": inflight, "caption": "在飞候选", "compare": f"失败率 {fail_rate}"})
    return {
        "id": "atlas-stats",
        "type": "stats",
        "title": "Atlas 核心指标",
        "overline": "atlas · 概览",
        "span": 2,
        "data": {"items": items},
    }


def _progress_panel(s: Mapping[str, Any]) -> dict[str, Any]:
    lin = s.get("lineage") or {}
    history = list(lin.get("history") or ())
    best_pts: list[list[float]] = []
    best_nodes: list[str | None] = []
    attempts: list[list[Any]] = []
    attempt_nodes: list[str | None] = []
    milestones: list[dict[str, Any]] = []

    running_best: float | None = None
    for h in history:
        idx = int(h["idx"])
        cid = str(h.get("cand") or "") or None
        val = _safe_num(h.get("agg_a"))
        attempts.append([idx, round(val, 5) if val is not None else None])
        attempt_nodes.append(cid)
        if val is not None and (running_best is None or val > running_best):
            gain = val - running_best if running_best is not None else 0.0
            running_best = val
            best_pts.append([idx, round(running_best, 5)])
            best_nodes.append(cid)
            if cid:
                milestones.append(
                    {
                        "x": idx,
                        "y": round(running_best, 5),
                        "node": cid,
                        "gain": round(gain, 5),
                        "label": _clip(h.get("title") or cid, 24),
                        "delta_text": f"+{gain:.2f}σ" if gain > 0 else "起点",
                        "role": "primary",
                    }
                )
    if best_pts and history and best_pts[-1][0] < int(history[-1]["idx"]):
        best_pts.append([int(history[-1]["idx"]), best_pts[-1][1]])
        best_nodes.append(best_nodes[-1])

    data: dict[str, Any] = {
        "x": {"label": "评估完成次序", "kind": "index"},
        "y": {"label": "聚合精度 A (σ)", "direction": "max"},
        "series": [
            {
                "id": "best_a",
                "name": "历史最优 A",
                "role": "primary",
                "draw": "step",
                "points": best_pts,
                "nodes": best_nodes,
            }
        ],
        "attempts": attempts,
        "attempt_nodes": attempt_nodes,
    }
    if milestones:
        data["milestones"] = milestones[-10:]
    if not best_pts:
        data["x"]["range"] = [0, 1]
    return {
        "id": "atlas-progress",
        "type": "progress",
        "title": "历史最优聚合精度 A",
        "overline": "atlas · 进程",
        "place": "overview",
        "span": 2,
        "height": 300,
        "data": data,
    }


def _stage_b_panels(s: Mapping[str, Any]) -> list[dict[str, Any]]:
    ev = s.get("split_evidence") or {}
    cands = list(ev.get("candidates") or ())
    if not cands:
        return []
    out: list[dict[str, Any]] = []
    # Table: candidate views
    rows = [
        [
            str(c.get("id")),
            str(c.get("axis")),
            str(c.get("range") or c.get("label") or ""),
            int(c.get("n_train", 0)),
            int(c.get("n_val", 0)),
            int(c.get("n_test", 0)),
            _safe_num(c.get("auc")),
            _safe_num(c.get("ref_gain")),
            _safe_num(c.get("saturation")),
            str(c.get("status") or ""),
        ]
        for c in cands
    ]
    # Table: candidate views
    cols_b = ["视图", "来源轴", "区间", "N_train", "N_val", "N_test", "AUC", "参照提升", "饱和度", "判定"]
    out.append(
        {
            "id": "atlas-cand-views",
            "type": "table",
            "title": "候选视图清单",
            "overline": "阶段 B · 视图",
            "place": "tables",
            "span": 2,
            "data": {"columns": cols_b, "rows": rows},
        }
    )
    # Table: rejected
    rej = list(ev.get("rejected") or ())
    if rej:
        rej_rows = [
            [r.get("id"), r.get("axis"), r.get("rule"), str(r.get("actual")), str(r.get("threshold"))] for r in rej
        ]
        out.append(
            {
                "id": "atlas-rejected-views",
                "type": "table",
                "title": "被淘汰的候选视图",
                "overline": "阶段 B · 淘汰",
                "place": "tables",
                "span": 2,
                "data": {
                    "columns": ["候选", "来源轴", "未通过标准", "实际值", "判定线"],
                    "rows": rej_rows,
                },
            }
        )
    # Bars: AUC (display & pre-sort only)
    auc_rows = [
        {"label": str(c["id"]), "value": float(c["auc"])}
        for c in cands
        if is_finite_num(c.get("auc"))
    ]
    if auc_rows:
        out.append(
            {
                "id": "atlas-view-auc",
                "type": "bars",
                "title": "各候选可区分度 AUC（仅用于排序）",
                "overline": "阶段 B · 证据",
                "place": "charts",
                "data": {"direction": "max", "rows": auc_rows, "baseline": float(ev.get("r0_auc") or 0.5)},
            }
        )
    # Grouped: reference gain vs saturation
    groups = [
        {"label": str(c["id"]), "values": [float(c.get("ref_gain") or 0.0), float(c.get("saturation") or 0.0)]}
        for c in cands
        if is_finite_num(c.get("ref_gain"))
    ]
    if groups:
        out.append(
            {
                "id": "atlas-view-learn",
                "type": "grouped",
                "title": "参照模型相对提升与饱和度",
                "overline": "阶段 B · 可学习性",
                "place": "charts",
                "data": {
                    "series": [{"label": "相对提升"}, {"label": "饱和度"}],
                    "groups": groups,
                },
            }
        )
    # Heatmap: pairwise Jaccard overlap
    presel = list(ev.get("preselected_ids") or ())
    ov = ev.get("overlap_matrix") or []
    if presel and len(ov) == len(presel):
        out.append(
            {
                "id": "atlas-view-overlap",
                "type": "heatmap",
                "title": "视图两两样本重叠 (Jaccard)",
                "overline": "阶段 B · 重叠",
                "place": "charts",
                "data": {"rows": presel, "columns": presel, "values": ov, "vrange": [0.0, 1.0]},
            }
        )
    # Distribution: axis box stats across preselected views
    axis_names = sorted({k for c in cands if isinstance(c.get("axis_stats"), Mapping) for k in c["axis_stats"]})
    for aname in axis_names[:4]:
        dist_groups = []
        for c in cands:
            if c["id"] not in presel:
                continue
            st = (c.get("axis_stats") or {}).get(aname)
            if isinstance(st, Mapping) and all(is_finite_num(st.get(k)) for k in ("min", "q1", "median", "q3", "max")):
                dist_groups.append(
                    {
                        "label": str(c["id"]),
                        "stats": {k: float(st[k]) for k in ("min", "q1", "median", "q3", "max")},
                    }
                )
        if dist_groups:
            out.append(
                {
                    "id": f"atlas-view-dist-{aname}",
                    "type": "distribution",
                    "title": f"各视图轴分布：{aname}",
                    "overline": "阶段 B · 分布",
                    "place": "charts",
                    "data": {"mode": "box", "groups": dist_groups},
                }
            )
    # Markdown: split evidence summary
    md_lines = [f"- **R0 自检 AUC**: `{ev.get('r0_auc', '—')}`（可信：`{ev.get('auc_trusted', True)}`）"]
    md_lines.extend(
        f"- `{c['id']}` ({c.get('axis')} {c.get('range', '')}): N_train={c.get('n_train')}, "
        f"AUC={c.get('auc')}, gain={c.get('ref_gain')}"
        for c in cands
        if c["id"] in presel
    )
    out.append(
        {
            "id": "atlas-split-md",
            "type": "markdown",
            "title": "切分依据摘要",
            "overline": "阶段 B · 依据",
            "place": "overview",
            "data": {"text": "\n".join(md_lines)},
        }
    )
    return out


def _stage_c_panels(s: Mapping[str, Any]) -> list[dict[str, Any]]:
    calib = s.get("calib") or {}
    if not calib:
        return []
    out: list[dict[str, Any]] = []
    # Tradeoff: long curve budget selection
    curve = list(calib.get("budget_curve") or ())
    if curve:
        steps = [str(pt["steps"]) for pt in curve]
        costs = [float(pt.get("cost_s", 0.0)) for pt in curve]
        gains = [float(pt.get("gain_pct", 0.0)) for pt in curve]
        knee = int(calib.get("knee_idx", 0))
        out.append(
            {
                "id": "atlas-calib-tradeoff",
                "type": "tradeoff",
                "title": "低保真预算的选择",
                "overline": "阶段 C · 标定",
                "place": "charts",
                "data": {
                    "x": {"labels": steps},
                    "bars": {"label": "累计耗时 (s)", "values": costs},
                    "line": {"label": "增益 (%)", "values": gains},
                    "select": max(0, min(len(steps) - 1, knee)),
                    "knee": max(0, min(len(steps) - 1, knee)),
                },
            }
        )
    # Deviation: per-view sigma
    sigma = s.get("sigma_by_view") or {}
    if sigma:
        sig_rows = [
            {"label": str(v), "value": float(sig)} for v, sig in sorted(sigma.items()) if is_finite_num(sig)
        ]
        out.append(
            {
                "id": "atlas-view-sigma",
                "type": "deviation",
                "title": "各视图噪声 σ",
                "overline": "阶段 C · 噪声",
                "place": "charts",
                "data": {"direction": "min", "rows": sig_rows},
            }
        )
    # Probe heatmap & tau heatmap & slope
    probe_z = calib.get("probe_z_matrix") or {}
    pv_ids = list(calib.get("preselected_ids") or ())
    if isinstance(probe_z, Mapping) and probe_z and pv_ids:
        p_names = sorted(probe_z.keys())
        mat = [[_safe_num(probe_z[p].get(v)) for v in pv_ids] for p in p_names]
        out.append(
            {
                "id": "atlas-probe-heatmap",
                "type": "heatmap",
                "title": "探针结构 × 视图 (z 分数)",
                "overline": "阶段 C · 探针",
                "place": "charts",
                "data": {"rows": p_names, "columns": pv_ids, "values": mat},
            }
        )
        # Slope R0 vs secondary view
        if len(pv_ids) >= 2:
            v0, v1 = pv_ids[0], pv_ids[1]
            s_rows = [
                {"label": p, "from": [0.0, float(probe_z[p][v0])], "to": [1.0, float(probe_z[p][v1])]}
                for p in p_names
                if is_finite_num(probe_z[p].get(v0)) and is_finite_num(probe_z[p].get(v1))
            ]
            if s_rows:
                out.append(
                    {
                        "id": "atlas-probe-slope",
                        "type": "slope",
                        "title": f"探针排名：{v0} vs {v1}",
                        "overline": "阶段 C · 排名变化",
                        "place": "charts",
                        "data": {"rows": s_rows},
                    }
                )
    tau_mat = calib.get("tau_matrix") or []
    if pv_ids and len(tau_mat) == len(pv_ids):
        out.append(
            {
                "id": "atlas-probe-tau",
                "type": "heatmap",
                "title": "视图排名一致性 τ",
                "overline": "阶段 C · 一致性",
                "place": "charts",
                "data": {"rows": pv_ids, "columns": pv_ids, "values": tau_mat, "vrange": [-1.0, 1.0]},
            }
        )
    prune_rows = list(calib.get("pruning_rows") or ())
    if prune_rows:
        p_table_rows = [
            [
                r.get("view"),
                r.get("compare_to"),
                r.get("tau_cross"),
                r.get("tau_thresh"),
                r.get("action"),
                r.get("reason"),
            ]
            for r in prune_rows
        ]
        out.append(
            {
                "id": "atlas-prune-table",
                "type": "table",
                "title": "视图冗余剪枝",
                "overline": "阶段 C · 定稿",
                "place": "tables",
                "span": 2,
                "data": {
                    "columns": ["视图", "对比视图", "τ_cross", "阈值", "结果", "原因"],
                    "rows": p_table_rows,
                },
            }
        )
    return out


def _stage_d_dual_panels(s: Mapping[str, Any], front_ids: set[str]) -> list[dict[str, Any]]:
    lin = s.get("lineage") or {}
    cands = [c for c in (lin.get("cands") or {}).values() if isinstance(c, Mapping)]
    pts: list[dict[str, Any]] = []
    for c in cands:
        if not is_finite_num(c.get("agg_a")) or not is_finite_num(c.get("latency")):
            continue
        feasible = c.get("latency_feasible", True) is not False and c.get("onnx_ok", True) is not False
        pts.append(
            {
                "id": str(c["id"]),
                "node": str(c["id"]),
                "x": float(c["latency"]),
                "y": float(c["agg_a"]),
                "group": str(c.get("lane") or ""),
                "front": str(c["id"]) in front_ids if feasible else False,
                "feasible": feasible,
            }
        )
    if not pts:
        return []
    out: list[dict[str, Any]] = [
        {
            "id": "atlas-pareto",
            "type": "scatter",
            "title": "取舍前沿 (latency ↓ vs A ↑)",
            "overline": "atlas · 双目标前沿",
            "place": "overview",
            "span": 2,
            "data": {
                "x": {"label": "latency", "direction": "min"},
                "y": {"label": "聚合精度 A (σ)", "direction": "max"},
                "points": pts,
            },
        }
    ]
    front_pts = sorted((p for p in pts if p["front"]), key=lambda p: p["x"])
    if len(front_pts) >= 2:
        out.append(
            {
                "id": "atlas-pareto-tradeoff",
                "type": "tradeoff",
                "title": "前沿精度与时延权衡",
                "overline": "atlas · 权衡",
                "place": "charts",
                "data": {
                    "x": {"labels": [p["id"] for p in front_pts]},
                    "bars": {"label": "latency", "values": [p["x"] for p in front_pts]},
                    "line": {"label": "A (σ)", "values": [p["y"] for p in front_pts]},
                    "select": len(front_pts) // 2,
                },
            }
        )
    return out


def _stage_d_matrix_panels(cands: list[Mapping[str, Any]], views: list[str]) -> list[dict[str, Any]]:
    full_cands = [c for c in cands if isinstance(c.get("view_z"), Mapping) and c.get("view_z")]
    if not full_cands or not views:
        return []
    full_sorted = sorted(full_cands, key=lambda c: float(c.get("agg_a") or -1e9), reverse=True)[:40]
    r_labels = [str(c["id"]) for c in full_sorted]
    vals = [[_safe_num((c.get("view_z") or {}).get(v)) for v in views] for c in full_sorted]
    out: list[dict[str, Any]] = [
        {
            "id": "atlas-matrix",
            "type": "heatmap",
            "title": "结构 × 数据视图矩阵 (z 分数)",
            "overline": "阶段 D · Benchmark",
            "place": "charts",
            "span": 2,
            "data": {"rows": r_labels, "row_nodes": r_labels, "columns": views, "values": vals},
        }
    ]
    if len(views) >= 2 and len(full_cands) >= 2:
        t_mat: list[list[float]] = []
        for u in views:
            t_row: list[float] = []
            for v in views:
                pairs = [
                    (float(c["view_z"][u]), float(c["view_z"][v]))
                    for c in full_cands
                    if is_finite_num((c.get("view_z") or {}).get(u))
                    and is_finite_num((c.get("view_z") or {}).get(v))
                ]
                tau_v = kendall_tau([p[0] for p in pairs], [p[1] for p in pairs]) if len(pairs) >= 2 else 0.0
                t_row.append(round(tau_v, 3))
            t_mat.append(t_row)
        out.append(
            {
                "id": "atlas-view-tau",
                "type": "heatmap",
                "title": "视图排名一致性 τ (搜索中)",
                "overline": "阶段 D · 一致性",
                "place": "charts",
                "data": {"rows": views, "columns": views, "values": t_mat, "vrange": [-1.0, 1.0]},
            }
        )
    out.append(
        {
            "id": "atlas-view-sens",
            "type": "grouped",
            "title": "前沿结构 × 视图敏感度",
            "overline": "阶段 D · 敏感度",
            "place": "charts",
            "data": {
                "series": [{"label": v} for v in views],
                "groups": [
                    {"label": str(c["id"]), "values": [_safe_num((c.get("view_z") or {}).get(v)) for v in views]}
                    for c in full_sorted[:4]
                ],
            },
        }
    )
    return out


def _stage_d_tables(s: Mapping[str, Any], cands: list[Mapping[str, Any]], front_ids: set[str]) -> list[dict[str, Any]]:
    lin = s.get("lineage") or {}
    dual = bool(s.get("dual_objective", False))
    if dual:
        att_cols = ["候选", "谱系", "方向", "父代", "A (σ)", "最差视图", "时延", "状态", "前沿"]
        att_rows = [
            [
                str(c["id"]),
                str(c.get("lane")),
                str(c.get("direction_type")),
                str(c.get("parent") or "baseline"),
                _safe_num(c.get("agg_a")),
                _safe_num(c.get("worst_z")),
                _safe_num(c.get("latency")),
                str(c.get("outcome") or c.get("stage") or ""),
                "前沿" if str(c["id"]) in front_ids else "",
            ]
            for c in cands
        ]
    else:
        att_cols = ["候选", "谱系", "方向", "父代", "A (σ)", "最差视图", "状态"]
        att_rows = [
            [
                str(c["id"]),
                str(c.get("lane")),
                str(c.get("direction_type")),
                str(c.get("parent") or "baseline"),
                _safe_num(c.get("agg_a")),
                _safe_num(c.get("worst_z")),
                str(c.get("outcome") or c.get("stage") or ""),
            ]
            for c in cands
        ]
    out: list[dict[str, Any]] = [
        {
            "id": "atlas-attempts",
            "type": "table",
            "title": "候选尝试与得分总表",
            "overline": "阶段 D · 尝试表",
            "place": "tables",
            "span": 2,
            "data": {
                "columns": att_cols,
                "rows": att_rows,
                "row_nodes": [str(c["id"]) for c in cands],
                "highlight": 4,
                "direction_col": 4,
                "direction": "max",
            },
        }
    ]
    lanes = list(lin.get("lanes") or ())
    if lanes:
        lane_rows = [
            [
                ln.get("id"),
                ln.get("type"),
                ln.get("status"),
                ln.get("best_id"),
                ln.get("best_dir_score"),
                ln.get("retire_reason") or "—",
            ]
            for ln in lanes
        ]
        out.append(
            {
                "id": "atlas-lineages",
                "type": "table",
                "title": "谱系方向与状态",
                "overline": "阶段 D · 谱系",
                "place": "tables",
                "span": 2,
                "data": {"columns": ["谱系", "类型", "状态", "最优候选", "方向得分", "退休原因"], "rows": lane_rows},
            }
        )
    note_items = list((s.get("notes") or {}).get("items") or ())
    if note_items:
        n_rows = [
            [
                n.get("id"),
                n.get("category"),
                n.get("cand_id"),
                n.get("title"),
                n.get("actionable_guidance"),
                n.get("confidence"),
            ]
            for n in note_items
        ]
        out.append(
            {
                "id": "atlas-notes-table",
                "type": "table",
                "title": "经验蒸馏 Notes",
                "overline": "阶段 D · 经验",
                "place": "tables",
                "span": 2,
                "data": {"columns": ["ID", "类别", "候选", "标题", "指导建议", "置信度"], "rows": n_rows},
            }
        )
    meta_items = list((s.get("meta") or {}).get("items") or ())
    if meta_items:
        m_rows = [
            [
                m.get("id"),
                m.get("retired_lane"),
                m.get("new_lane"),
                m.get("type"),
                m.get("diagnosis"),
                m.get("hypothesis"),
            ]
            for m in meta_items
        ]
        out.append(
            {
                "id": "atlas-meta-table",
                "type": "table",
                "title": "停滞元指导记录",
                "overline": "阶段 D · 元指导",
                "place": "tables",
                "span": 2,
                "data": {"columns": ["ID", "退休谱系", "新立谱系", "新类型", "诊断", "假设"], "rows": m_rows},
            }
        )
    return out


def _stage_d_common_panels(s: Mapping[str, Any], front_ids: set[str]) -> list[dict[str, Any]]:
    lin = s.get("lineage") or {}
    cands_map = lin.get("cands") or {}
    order = list(lin.get("order") or ())
    cands = [cands_map[cid] for cid in order if cid in cands_map]
    views = list(s.get("views") or ("R0",))
    out: list[dict[str, Any]] = []

    stem_rows = [
        {
            "x": str(c["id"]),
            "from": round(float(c["parent_agg_a"]), 4),
            "to": round(float(c["agg_a"]), 4),
            "kind": "good" if float(c["agg_a"]) > float(c["parent_agg_a"]) else "bad",
            "node": str(c["id"]),
        }
        for c in cands
        if is_finite_num(c.get("agg_a")) and is_finite_num(c.get("parent_agg_a"))
    ]
    if stem_rows:
        out.append(
            {
                "id": "atlas-stems",
                "type": "stems",
                "title": "父子聚合精度增益",
                "overline": "阶段 D · 增益",
                "place": "charts",
                "data": {"y": {"label": "A (σ)", "direction": "max"}, "rows": stem_rows},
            }
        )

    cat_total: dict[str, int] = defaultdict(int)
    cat_ok: dict[str, int] = defaultdict(int)
    for c in cands:
        if not is_finite_num(c.get("agg_a")):
            continue
        p_a = _safe_num(c.get("parent_agg_a")) or 0.0
        improved = float(c["agg_a"]) > p_a
        for cat in c.get("change_categories") or ("other",):
            cat_total[str(cat)] += 1
            if improved:
                cat_ok[str(cat)] += 1
    if cat_total:
        out.append(
            {
                "id": "atlas-cat-rate",
                "type": "bars",
                "title": "改动类别成功率",
                "overline": "阶段 D · 类别",
                "place": "charts",
                "data": {
                    "direction": "max",
                    "rows": [
                        {"label": k, "value": round(cat_ok[k] / cat_total[k], 3)}
                        for k in sorted(cat_total.keys())
                    ],
                },
            }
        )

    out.extend(_stage_d_matrix_panels(cands, views))
    out.extend(_stage_d_tables(s, cands, front_ids))
    return out


def _norm_quality(val: float, lo: float, hi: float, direction: str) -> float:
    if hi - lo <= 1e-12:
        return 0.5
    frac = (val - lo) / (hi - lo)
    return round(1.0 - frac if direction == "min" else frac, 4)


def _final_front_ids(scat_pts: list[dict[str, Any]], primary_direction: str) -> set[str]:
    front: set[str] = set()
    for a in scat_pts:
        ax, ay = float(a["x"]), float(a["y"])
        dominated = False
        for b in scat_pts:
            if b["id"] == a["id"]:
                continue
            bx, by = float(b["x"]), float(b["y"])
            y_ge = by <= ay if primary_direction == "min" else by >= ay
            y_gt = by < ay if primary_direction == "min" else by > ay
            if (bx <= ax and y_ge) and (bx < ax or y_gt):
                dominated = True
                break
        if not dominated:
            front.add(str(a["id"]))
    return front


def _stage_e_panels(
    s: Mapping[str, Any], *, primary_metric: str = "full_primary", primary_direction: str = "min"
) -> list[dict[str, Any]]:
    sel = list(s.get("final_selection") or ())
    if not sel:
        return []
    dual = bool(s.get("dual_objective", False))
    fin_res = s.get("final_results") or {}
    cands_map = (s.get("lineage") or {}).get("cands") or {}
    out: list[dict[str, Any]] = []
    t_rows = []
    t_nodes = []
    pairs: list[tuple[str, float, float]] = []
    scat_pts: list[dict[str, Any]] = []
    for item in sel:
        cid = str(item["id"])
        t_nodes.append(cid)
        c = cands_map.get(cid) or {}
        fr = fin_res.get(cid) or {}
        low_a = _safe_num(item.get("agg_a") if item.get("agg_a") is not None else c.get("agg_a"))
        full_val = _safe_num(fr.get("primary"))
        t_rows.append([cid, item.get("bucket"), item.get("reason"), low_a, full_val])
        if low_a is not None and full_val is not None:
            pairs.append((cid, low_a, full_val))
        lat_val = _safe_num(fr.get("latency")) if fr.get("latency") is not None else _safe_num(c.get("latency"))
        if dual and full_val is not None and lat_val is not None:
            scat_pts.append(
                {
                    "id": cid,
                    "node": cid,
                    "x": lat_val,
                    "y": full_val,
                    "group": str(item.get("bucket") or "final"),
                    "front": False,
                }
            )
    if scat_pts:
        fids = _final_front_ids(scat_pts, primary_direction)
        for pt in scat_pts:
            pt["front"] = pt["id"] in fids

    out.append(
        {
            "id": "atlas-final-table",
            "type": "table",
            "title": "最终筛选与完整训练结果",
            "overline": "阶段 E · 收尾",
            "place": "tables",
            "span": 2,
            "data": {
                "columns": ["候选", "名额类别", "入选理由", "低保真 A (σ)", f"完整训练 {primary_metric}"],
                "rows": t_rows,
                "row_nodes": t_nodes,
            },
        }
    )
    if pairs:
        low_vals = [p[1] for p in pairs]
        full_vals = [p[2] for p in pairs]
        lo_l, hi_l = min(low_vals), max(low_vals)
        lo_f, hi_f = min(full_vals), max(full_vals)
        slope_rows = []
        for cid, low_a, full_val in pairs:
            ln = _norm_quality(low_a, lo_l, hi_l, "max")
            fn = _norm_quality(full_val, lo_f, hi_f, primary_direction)
            slope_rows.append({"label": cid, "node": cid, "from": [ln, ln], "to": [ln, fn]})
        out.append(
            {
                "id": "atlas-final-slope",
                "type": "slope",
                "title": "低保真 → 完整训练归一化一致性",
                "overline": "阶段 E · 一致性",
                "place": "charts",
                "data": {
                    "x": {"label": "低保真归一化得分 (0–1)", "range": [0.0, 1.0]},
                    "y": {"label": "完整训练归一化得分 (0–1)", "range": [0.0, 1.0]},
                    "from_label": "低保真",
                    "to_label": "完整训练",
                    "rows": slope_rows,
                },
            }
        )
    if dual and scat_pts:
        out.append(
            {
                "id": "atlas-final-scatter",
                "type": "scatter",
                "title": "原数据完整训练取舍",
                "overline": "阶段 E · 取舍",
                "place": "charts",
                "data": {
                    "x": {"label": "latency", "direction": "min"},
                    "y": {"label": primary_metric, "direction": primary_direction},
                    "points": scat_pts,
                },
            }
        )
    return out


def _overview_markdown(s: Mapping[str, Any]) -> dict[str, Any]:
    degs = list(s.get("degradations") or ())
    notes_list = list((s.get("notes") or {}).get("items") or ())[-3:]
    mode_lbl = "双目标（精度+时延）" if s.get("dual_objective") else "单目标（纯主指标）"
    lines = [
        f"- **当前阶段**：`{s.get('phase')}` | **模式**：`{mode_lbl}`",
        f"- **视图**：`{len(s.get('views') or ())}` 个"
        + ("（单视图模式：不产生结构×数据交互）" if s.get("single_view_mode") else ""),
        f"- **协议指纹**：`{s.get('protocol_fingerprint') or '待冻结'}`",
    ]
    if notes_list:
        lines.append("\n**最新经验 Notes**：")
        lines.extend(
            f"- [{n.get('category')}] {n.get('title')}: {n.get('actionable_guidance')}" for n in notes_list
        )
    if degs:
        lines.append(f"\n**自动降级记录 ({len(degs)})**：")
        lines.extend(f"- [{d.get('stage')}/{d.get('code')}] {d.get('message')}" for d in degs[-5:])
    return {
        "id": "atlas-overview-md",
        "type": "markdown",
        "title": "运行说明与降级记录",
        "overline": "atlas · 摘要",
        "place": "overview",
        "span": 2,
        "data": {"text": "\n".join(lines)},
    }


def publish_all(ctx: ContextProtocol) -> None:
    """Publish full Atlas graph canvas and all active stage B/C/D/E panels."""
    s = ctx.state
    dual = bool(s.get("dual_objective", False))
    cands = [c for c in ((s.get("lineage") or {}).get("cands") or {}).values() if isinstance(c, Mapping)]
    front_ids = pareto_front_ids(cands) if dual else set()
    p_metric = str(ctx.inputs.get("primary_metric") or "val_loss")
    p_dir = str(ctx.inputs.get("primary_direction") or "min")

    panels: list[dict[str, Any]] = [
        _stats_panel(ctx, s, front_ids),
        _progress_panel(s),
        _graph_panel(s, front_ids),
        _overview_markdown(s),
    ]
    if dual:
        panels.extend(_stage_d_dual_panels(s, front_ids))
    panels.extend(_stage_b_panels(s))
    panels.extend(_stage_c_panels(s))
    panels.extend(_stage_d_common_panels(s, front_ids))
    panels.extend(_stage_e_panels(s, primary_metric=p_metric, primary_direction=p_dir))
    ctx.publish(panels)


def publish_candidate_node(ctx: ContextProtocol, cand: Mapping[str, Any]) -> None:
    """Push node-scoped panels (per-view z bars, per-view learning curves, parent diff table)."""
    cid = str(cand["id"])
    view_z = cand.get("view_z") or {}
    view_curves = cand.get("view_curves") or {}
    panels: list[dict[str, Any]] = []
    z_rows = [
        {"label": str(v), "value": round(float(z), 4)} for v, z in sorted(view_z.items()) if is_finite_num(z)
    ]
    if z_rows:
        panels.append(
            {
                "id": "node-views-z",
                "type": "bars",
                "title": f"{cid} 各视图 z 分数",
                "data": {"direction": "max", "rows": z_rows, "baseline": 0.0},
            }
        )
    series = []
    for v, curve in sorted(view_curves.items()):
        pts = [
            [int(pt[0]), float(pt[1])]
            for pt in (curve or ())
            if isinstance(pt, (list, tuple)) and len(pt) >= 2 and is_finite_num(pt[1])
        ]
        if pts:
            series.append({"id": str(v), "name": str(v), "draw": "line", "points": pts})
    if series:
        pm_label = str(ctx.inputs.get("primary_metric") or "metric")
        pm_dir = str(ctx.inputs.get("primary_direction") or "min")
        panels.append(
            {
                "id": "node-curves",
                "type": "progress",
                "title": f"{cid} 各视图学习曲线",
                "data": {
                    "x": {"label": "step", "kind": "index"},
                    "y": {"label": pm_label, "direction": pm_dir},
                    "series": series,
                },
            }
        )
    parent_id = cand.get("parent")
    parent_z = {}
    if parent_id:
        pc = ((ctx.state.get("lineage") or {}).get("cands") or {}).get(str(parent_id)) or {}
        parent_z = pc.get("view_z") or {}
    diff_rows = [
        [
            str(v),
            _safe_num(z),
            _safe_num(parent_z.get(v)),
            round(float(z) - float(parent_z[v]), 4) if is_finite_num(parent_z.get(v)) else None,
        ]
        for v, z in sorted(view_z.items())
        if is_finite_num(z)
    ]
    if diff_rows:
        panels.append(
            {
                "id": "node-vs-parent",
                "type": "table",
                "title": f"{cid} 相对父结构变化",
                "data": {"columns": ["视图", "当前 z", "父结构 z", "Δz"], "rows": diff_rows},
            }
        )
    if panels:
        ctx.publish_node(cid, panels)


def publish_prep_survey_node(ctx: ContextProtocol, report: Mapping[str, Any]) -> None:
    orig = list(report.get("parity_orig_curve") or ())
    runner = list(report.get("parity_runner_curve") or ())
    if not orig and not runner:
        return
    series = []
    if orig:
        o_pts = [[i + 1, float(v)] for i, v in enumerate(orig) if is_finite_num(v)]
        series.append({"id": "orig", "name": "原训练", "role": "primary", "draw": "line", "points": o_pts})
    if runner:
        r_pts = [[i + 1, float(v)] for i, v in enumerate(runner) if is_finite_num(v)]
        series.append({"id": "runner", "name": "Runner", "draw": "line", "points": r_pts})
    if series:
        ctx.publish_node(
            "prep_survey",
            [
                {
                    "id": "node-parity",
                    "type": "progress",
                    "title": "A5 一致性对照曲线",
                    "data": {
                        "x": {"label": "step", "kind": "index"},
                        "y": {"label": "loss", "direction": "min"},
                        "series": series,
                    },
                }
            ],
        )


def publish_prep_views_node(ctx: ContextProtocol, evidence: Mapping[str, Any]) -> None:
    cands = list(evidence.get("candidates") or ())
    if not cands:
        return
    rows = [
        [
            c.get("id"),
            c.get("axis"),
            c.get("n_train"),
            _safe_num(c.get("auc")),
            _safe_num(c.get("ref_gain")),
            c.get("status"),
        ]
        for c in cands
    ]
    ctx.publish_node(
        "prep_views",
        [
            {
                "id": "node-views-summary",
                "type": "table",
                "title": "数据视图证据摘要",
                "data": {"columns": ["视图", "轴", "N_train", "AUC", "提升", "判定"], "rows": rows},
            }
        ],
    )
