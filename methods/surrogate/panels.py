"""Academic Web UI dashboard for surrogate search.

Highlights:
- Overview hero split: multi-view Evolution Curve (with clickable scatter anchors
  for every measured/failed candidate, running champion step frontier, M000 &
  target reference lines, and breakthrough milestones) paired side-by-side with
  a 2D Pareto & Generalization Trade-off Scatter, plus an academic synthesis brief.
- Process genealogy: multi-lane root-branch lineage clustered by G1 paradigm
  with G0..Gk generation headers, cross-branch fusion edges, node quality sizing,
  deltas against M000, and orchestration milestones.
- Charts & Diagnostics: 2-column paired Paradigm/Branch bars and Breadth×Depth
  (grouped / parent→child ΔS stems / score spread distribution), plus a
  Candidate × Hardest-Case τ / Per-Algorithm ρ / Metric-Decomposition heatmap.
- Tables: score-sorted Candidate Leaderboard with top-rank highlighting and
  Δ vs M000, paired Background Training & Slow Simulation job ledgers, and
  clickable Research Journal.
"""

from __future__ import annotations

import math
from pathlib import Path
from typing import Any

from grove.api import ContextProtocol, metric_entry

_LIMIT = 600
_PALETTE = ("blue", "violet", "teal", "coral", "amber", "indigo", "lilac")
_STATUS = {
    "idle": "未实测",
    "exploring": "探索中",
    "verifying": "机制核验",
    "rejected": "核验退回",
    "training": "后台训练",
    "queued": "待评测",
    "evaluating": "评测中",
    "measured": "已实测",
    "failed": "失败",
    "abandoned": "已放弃",
    "stopped": "提前停止",
}
_RUNNING = ("exploring", "verifying", "training", "queued", "evaluating")
_SIM_STATUS = {"queued": "排队", "running": "运行中", "done": "完成", "failed": "失败"}
_TRAIN_STATUS = {
    "queued": "排队",
    "running": "训练中",
    "stopping": "停止中",
    "done": "完成",
    "stopped": "提前停止",
    "cancelled": "已取消",
    "failed": "失败",
}
_SUB_SPECS = (
    ("global_spearman", "全局 Spearman ρ", "primary"),
    ("case_kendall_mean", "Case 内 Kendall τ̄", "blue"),
    ("case_kendall_p10", "尾部 10% Case τ_P10", "coral"),
    ("algo_spearman_min", "最差算法 ρ_min", "violet"),
    ("top1_hit", "Top-1 命中率", "teal"),
)


def _num(val: Any, ndigits: int = 4) -> float | None:
    if type(val) in (int, float) and math.isfinite(val):
        return round(float(val), ndigits)
    return None


def _clip(text: Any, limit: int = 56) -> str:
    clean = " ".join(str(text or "").split())
    return clean if len(clean) <= limit else clean[: limit - 1] + "…"


def _rel_path(ctx: ContextProtocol, raw: Any) -> str | None:
    if not raw:
        return None
    text = str(raw)
    for base in (ctx.paths.work_dir, ctx.paths.project_dir):
        try:
            return str(Path(text).relative_to(base))
        except ValueError:
            continue
    parts = Path(text).parts
    return "/".join(parts[-3:]) if len(parts) > 3 else text


def _card(
    key: str,
    kind: str,
    title: str,
    data: dict[str, Any],
    *,
    order: int,
    span: int = 2,
    place: str | None = None,
    height: int | None = None,
    views: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    panel: dict[str, Any] = {
        "id": f"surrogate-{key}",
        "type": kind,
        "title": title,
        "span": span,
        "order": order,
        "data": data,
    }
    if place:
        panel["place"] = place
    if height:
        panel["height"] = height
    if views and 2 <= len(views) <= 6:
        panel["views"] = views
    return panel


def _target_mean(ctx: ContextProtocol, row: dict, metric: str, split_name: str | None = None) -> float | None:
    """Mean of ``metric`` across all configured targets on ``split_name`` (default ``select_split``)."""
    metrics_map = row.get("metrics") or {}
    sname = split_name or ctx.inputs["select_split"]
    split = metrics_map.get(sname) or (next(iter(metrics_map.values()), {}) if split_name is None else {})
    targets = split.get("targets") or {}
    vals = [
        float(targets[t][metric])
        for t in ctx.inputs["targets"]
        if isinstance(targets.get(t), dict) and _num(targets[t].get(metric)) is not None
    ]
    return sum(vals) / len(vals) if vals else None


def _m0_score(s: dict, key: str = "score") -> float | None:
    m0 = s["candidates"].get("M000") or {}
    return _num(m0.get(key)) if m0.get("status") == "measured" else None


def _pareto_2d(pts: list[dict[str, Any]]) -> None:
    """Mark non-dominated (max x, max y) points with ``front=True`` in place."""
    ordered = sorted(pts, key=lambda p: (-p["x"], -p["y"]))
    best_y = -math.inf
    for pt in ordered:
        if pt["y"] >= best_y - 1e-12:
            pt["front"] = True
            best_y = max(best_y, pt["y"])


# ---------------------------------------------------------------- KPI stats


def _champion_stats(ctx: ContextProtocol, best: dict, m0_val: float | None, m0_rep: float | None) -> list[dict]:
    s = ctx.state
    cfg = ctx.inputs
    champ = s["candidates"][best["id"]]
    sub_parts = [f"{best['id']} [{champ['family']}]"]
    if m0_val is not None and best["id"] != "M000":
        sub_parts.append(f"ΔM000 {best['score'] - m0_val:+.4f}")
    rho = _target_mean(ctx, champ, "global_spearman")
    tau = _target_mean(ctx, champ, "case_kendall_mean")
    if rho is not None and tau is not None:
        sub_parts.append(f"ρ={rho:.3f} / τ̄={tau:.3f}")
    out = [
        {
            "id": "champion",
            "caption": f"最优综合分 S ({cfg['select_split']})",
            "metric": "score",
            "value": round(float(best["score"]), 4),
            "compare": " · ".join(sub_parts),
            "best": True,
            "pin": True,
        }
    ]
    rep_val = _num(best.get("report_score"))
    if rep_val is not None:
        rep_cmp = f"泛化差 {rep_val - float(best['score']):+.4f}"
        if m0_rep is not None and best["id"] != "M000":
            rep_cmp += f" · ΔM000 {rep_val - m0_rep:+.4f}"
        out.append(
            {
                "id": "report",
                "caption": f"保留集泛化分 ({cfg['report_split']})",
                "value": rep_val,
                "compare": rep_cmp,
                "pin": True,
            }
        )
        return out
    p10 = _target_mean(ctx, champ, "case_kendall_p10")
    top1 = _target_mean(ctx, champ, "top1_hit")
    if p10 is not None:
        cmp_txt = f"最差10% Case · Top-1={top1:.1%}" if top1 is not None else "最差10% Case Kendall τ"
        out.append(
            {"id": "robustness", "caption": "尾部鲁棒性 τ_P10", "value": round(p10, 4), "compare": cmp_txt, "pin": True}
        )
    return out


def _stats(ctx: ContextProtocol) -> dict[str, Any]:
    s = ctx.state
    cfg = ctx.inputs
    best = s["best"]
    live_parts = [
        *([f"编码 {len(s['exploring'])}"] if s["exploring"] else []),
        *(
            [f"后台训练 {len(s['train_running'])}+{len(s['train_queue'])}"]
            if (s["train_running"] or s["train_queue"])
            else []
        ),
        *([f"评测 {len(s['evaluating'])}+{len(s['queue'])}"] if (s["evaluating"] or s["queue"]) else []),
        *(["M000 已测"] if s["candidates"]["M000"]["status"] == "measured" else []),
    ]
    progress: dict[str, Any] = {
        "id": "completed",
        "caption": "已实测候选",
        "value": s["measured"],
        "unit": "个候选",
        "compare": " · ".join(live_parts) if live_parts else ("搜索已收尾" if s["closing"] else "等待首批结果"),
        "pin": True,
        "progress": True,
    }
    if cfg["max_candidates"]:
        progress["total"] = cfg["max_candidates"]
    items = [progress]
    if best and _num(best.get("score")) is not None:
        items.extend(_champion_stats(ctx, best, _m0_score(s, "score"), _m0_score(s, "report_score")))
    elif cfg["target_score"]:
        items.append(
            {"id": "target", "caption": "目标综合分", "value": round(float(cfg["target_score"]), 4), "pin": True}
        )

    max_depth = max((b["depth"] for b in s["branches"].values()), default=0)
    meas_fams = sum(f["measured"] > 0 for f in s["portfolio"].values())
    fusions = sum(bool(r.get("sources")) for r in s["candidates"].values() if r["id"] != "M000")
    items.append(
        {
            "id": "breadth_depth",
            "caption": "根方向广度 × 迭代深度",
            "value": f"{len(s['branches'])} 路 / G{max_depth}",
            "compare": f"模型族 {meas_fams}/{len(s['portfolio'])} · 融合 {fusions} · 未刷新 {s['since_best']} 轮",
            "pin": True,
        }
    )
    if s["trainings"] or s["sims"] or s["reviews"] or cfg["target_score"]:
        train_done = sum(v["status"] == "done" for v in s["trainings"].values())
        sim_done = sum(v["status"] == "done" for v in s["sims"].values())
        extra = [
            *([f"目标 {float(cfg['target_score']):.4f}"] if cfg["target_score"] else []),
            f"复盘 {len(s['reviews'])} 次",
            *(["Critic 进行中"] if s["reviewing"] else []),
        ]
        items.append(
            {
                "id": "jobs",
                "caption": "托管长训 · 慢仿真 · 复盘",
                "value": f"训练 {train_done}/{len(s['trainings'])} · 仿真 {sim_done}/{len(s['sims'])}",
                "compare": " · ".join(extra),
            }
        )
    return _card("stats", "stats", "研究与拟合总览", {"items": items}, order=10, span=2)


# ---------------------------------------------------------------- Overview markdown synthesis


def _brief_markdown(ctx: ContextProtocol) -> dict[str, Any] | None:
    s = ctx.state
    smap = s.get("search_map") or {}
    lines = []
    if s.get("strategy"):
        lines.append(f"**当前搜索策略**：{s['strategy']}")
    if load := s.get("load"):
        queued = sum(job["queued_s"] for job in load["jobs"].values())
        lines.append(
            f"- 编码槽位空闲 {load['idle_slot_s']:.1f} 槽秒，已分配 {load['assigned_slot_s']:.1f} 槽秒，"
            f"已结束实验与核验任务累计排队 {queued:.1f} 秒。"
        )
    if smap:
        lines.append(
            f"- **广度与在途分布**：已核验 **{smap.get('root_branches', 0)}** 条根方向、"
            f"**{smap.get('families_tried', 0)}** 个模型族（已实测 {smap.get('families_measured', 0)} 族）；"
            f"在途：冠军深挖 `{smap.get('live_on_champion_branch', 0)}` · "
            f"挑战者培育 `{smap.get('live_on_challenger_branches', 0)}` · "
            f"新根拓荒 `{smap.get('live_new_roots', 0)}` · "
            f"跨分支融合 `{smap.get('live_cross_branch', 0)}`。"
        )
        if smap.get("unmeasured_branches") or smap.get("shallow_branches"):
            lines.append(
                f"- **待深挖/待首测根分支**：未首测 `{smap.get('unmeasured_branches', [])}` · "
                f"仅一次实测 `{smap.get('shallow_branches', [])}`。"
            )
    if s.get("frontier"):
        items = "；".join(f"`{x}`" for x in s["frontier"][:6])
        lines.append(f"- **待探新机理储备池 (Frontier)**：{items}")
    if s.get("contrast") and s.get("best"):
        top_comp = sorted(s["contrast"].items(), key=lambda kv: (-kv[1]["worst_wins"], -kv[1]["wins"]))[:4]
        comp_txt = [
            f"**{cid}** [{s['candidates'][cid]['family']}]"
            f"（最差10% Case 胜 `{c['worst_wins']}/{c['worst_cases']}`，总胜 `{c['wins']}/{c['cases']}`）"
            for cid, c in top_comp
            if c["worst_wins"] > 0 or c["wins"] > 0
        ]
        if comp_txt:
            lines.append(f"- **与冠军 {s['best']['id']} 互补的候选**：" + "；".join(comp_txt))

    views: list[dict[str, Any]] = []
    if lines:
        views.append({"label": "搜索策略与互补前沿", "data": {"text": "\n\n".join(lines)}})

    intel_lines = [
        f"- **{role}** (`{info.get('status', 'pending')}`)："
        f"{_clip(info.get('summary') or info.get('error') or info.get('status', 'pending'), 180)}"
        for role, info in s["intel"].items()
    ]
    if any(v.get("summary") or v.get("error") for v in s["intel"].values()):
        views.append({"label": "开局三路勘察", "data": {"text": "\n".join(intel_lines)}})

    if s["reviews"]:
        rev_lines = [
            f"- **复盘 #{i + 1}**（提问：`{_clip(' / '.join(r.get('questions', [])), 80)}`）："
            f"{_clip(r.get('summary') or r.get('error') or '已完成', 220)}"
            for i, r in enumerate(reversed(s["reviews"][-4:]))
        ]
        views.append({"label": "独立 Critic 复盘", "data": {"text": "\n".join(rev_lines)}})

    if not views:
        return None
    return _card(
        "brief",
        "markdown",
        "科学搜索态势与阶段结论",
        views[0]["data"],
        order=18,
        span=2,
        place="overview",
        views=views if len(views) >= 2 else None,
    )


# ---------------------------------------------------------------- Evolution curve (progress)


def _branch_frontiers(s: dict, history: list[dict]) -> list[dict[str, Any]]:
    rows = s["candidates"]
    measured_branches = sorted(
        ((bid, b) for bid, b in s["branches"].items() if b["measured"] > 0 and b.get("best") is not None),
        key=lambda kv: -(kv[1]["best"] or -1e9),
    )
    if len(measured_branches) < 2:
        return []
    out: list[dict[str, Any]] = []
    for k, (bid, b) in enumerate(measured_branches[:4]):
        b_pts: list[list[Any]] = []
        running_b: float | None = None
        running_id: str | None = None
        for idx, h in enumerate(history):
            cid = h["candidate"]
            cand = rows.get(cid, {})
            if cand.get("branch") == bid and _num(cand.get("score")) is not None:
                val = round(float(cand["score"]), 4)
                if running_b is None or val > running_b:
                    running_b, running_id = val, cid
            if running_b is not None:
                b_pts.append([idx, running_b, running_id])
        if b_pts:
            out.append(
                {
                    "id": f"branch-{bid}",
                    "name": f"{bid} ({b['family']})",
                    "draw": "step",
                    "dash": "4 3",
                    "role": _PALETTE[k % len(_PALETTE)],
                    "points": b_pts,
                    "nodes": [p[2] for p in b_pts],
                }
            )
    return out


def _submetric_history_view(ctx: ContextProtocol, history: list[dict], x_axis: dict) -> dict[str, Any] | None:
    rows = ctx.state["candidates"]
    sub_series: list[dict[str, Any]] = []
    for key, label, role in _SUB_SPECS:
        pts = [
            [idx, val, h["id"]]
            for idx, h in enumerate(history)
            if (val := _num(_target_mean(ctx, rows.get(h["id"], {}), key))) is not None
        ]
        if pts:
            sub_series.append(
                {"id": key, "name": label, "draw": "step", "role": role, "points": pts, "nodes": [p[2] for p in pts]}
            )
    if len(sub_series) < 2:
        return None
    return {
        "label": "五维排序子指标轨迹",
        "data": {
            "x": x_axis,
            "y": {"label": f"冠军排序一致性子指标 ({ctx.inputs['select_split']})", "direction": "max"},
            "series": sub_series,
        },
    }


def _generalization_history_view(
    ctx: ContextProtocol, history: list[dict], champ_pts: list[list[Any]], refs: list[dict], x_axis: dict
) -> dict[str, Any] | None:
    cfg = ctx.inputs
    if cfg["report_split"] == cfg["select_split"]:
        return None
    rows = ctx.state["candidates"]
    rep_pts, rep_attempts, rep_nodes = [], [], []
    for idx, h in enumerate(history):
        if (c_rep := _num(rows.get(h["id"], {}).get("report_score"))) is not None:
            rep_pts.append([idx, c_rep, h["id"]])
        if (a_rep := _num(rows.get(h["candidate"], {}).get("report_score"))) is not None:
            rep_attempts.append([idx, a_rep, h["candidate"]])
            rep_nodes.append(h["candidate"])
    if not rep_pts:
        return None
    gen_refs = list(refs)
    if (m0_rep := _m0_score(ctx.state, "report_score")) is not None:
        gen_refs.append(
            {"value": m0_rep, "label": f"M000 {cfg['report_split']} ({m0_rep:.4f})", "role": "teal", "dash": "3 3"}
        )
    return {
        "label": f"泛化验证 ({cfg['select_split']} vs {cfg['report_split']})",
        "data": {
            "x": x_axis,
            "y": {"label": "综合排序得分 S", "direction": "max"},
            "refs": gen_refs,
            "attempts": rep_attempts,
            "attempt_nodes": rep_nodes,
            "attempts_label": f"各候选 {cfg['report_split']} 得分",
            "series": [
                {
                    "id": "sel",
                    "name": f"选优集最优 ({cfg['select_split']})",
                    "draw": "step",
                    "role": "primary",
                    "points": champ_pts,
                    "nodes": [p[2] for p in champ_pts],
                },
                {
                    "id": "rep",
                    "name": f"对应冠军保留集 ({cfg['report_split']})",
                    "draw": "line",
                    "role": "good",
                    "points": rep_pts,
                    "nodes": [p[2] for p in rep_pts],
                },
            ],
        },
    }


def _history(ctx: ContextProtocol) -> dict[str, Any]:
    s = ctx.state
    cfg = ctx.inputs
    history = s["history"][-_LIMIT:]
    rows = s["candidates"]
    m0_val = _m0_score(s, "score")
    refs: list[dict[str, Any]] = []
    if m0_val is not None:
        refs.append({"value": m0_val, "label": f"起始基线 M000 ({m0_val:.4f})", "role": "baseline", "dash": "5 4"})
    if cfg["target_score"]:
        tval = round(float(cfg["target_score"]), 4)
        refs.append({"value": tval, "label": f"目标 ({tval:.4f})", "role": "good"})

    attempts: list[list[Any]] = []
    attempt_nodes: list[str | None] = []
    champ_pts: list[list[Any]] = []
    milestones: list[dict[str, Any]] = []
    prev_best: float | None = None

    for idx, h in enumerate(history):
        cid = h["candidate"]
        if (c_score := _num(rows.get(cid, {}).get("score"))) is not None:
            attempts.append([idx, c_score, cid])
            attempt_nodes.append(cid)
        if (b_score := _num(h.get("score"))) is None:
            continue
        anchor = cid if h["id"] == cid else h["id"]
        champ_pts.append([idx, b_score, anchor])
        if idx == 0 or h["id"] != history[idx - 1]["id"]:
            fam = rows.get(h["id"], {}).get("family", "")
            delta_txt = (
                "起始基线"
                if prev_best is None and h["id"] == "M000"
                else (f"{b_score - prev_best:+.3f}" if prev_best is not None else f"{b_score:.3f}")
            )
            milestones.append(
                {
                    "x": idx,
                    "y": b_score,
                    "node": h["id"],
                    "label": f"{h['id']} [{fam}]",
                    "delta_text": delta_txt,
                    "role": "baseline" if h["id"] == "M000" else "primary",
                }
            )
            prev_best = b_score

    failed_evals = [r for r in rows.values() if r["status"] == "failed" and r.get("eval_task")][:80]
    for offset, r in enumerate(failed_evals, start=len(history)):
        attempts.append([offset, None, r["id"]])
        attempt_nodes.append(r["id"])

    series: list[dict[str, Any]] = [
        {
            "id": "best",
            "name": "全局最优前沿",
            "draw": "step",
            "role": "primary",
            "metric": "score",
            "points": champ_pts,
            "nodes": [p[2] for p in champ_pts],
        },
        *_branch_frontiers(s, history),
    ]
    x_axis = {"label": "正式评测步序 (Evaluation Step)", "kind": "index"}
    main_data: dict[str, Any] = {
        "x": x_axis,
        "y": {"label": f"综合排序得分 S ({cfg['select_split']})", "direction": "max", "metric": "score"},
        "refs": refs,
        "series": series,
        "attempts": attempts,
        "attempt_nodes": attempt_nodes,
        "attempts_label": "各候选实测锚点",
        "milestones": milestones[-12:],
    }
    views: list[dict[str, Any]] = [{"label": "综合分与分支演进", "data": main_data}]
    if sub_view := _submetric_history_view(ctx, history, x_axis):
        views.append(sub_view)
    if gen_view := _generalization_history_view(ctx, history, champ_pts, refs, x_axis):
        views.append(gen_view)

    return _card(
        "history",
        "progress",
        f"代理模型排序一致性演进曲线 · {cfg['select_split']}",
        main_data,
        order=20,
        span=2,
        place="charts",
        height=330,
        views=views if len(views) >= 2 else None,
    )


# ---------------------------------------------------------------- 2D Pareto & Generalization Scatter


def _scatter_view(
    ctx: ContextProtocol,
    measured: list[dict],
    x_get,
    y_get,
    x_label: str,
    y_label: str,
    *,
    extra_refs: list[dict[str, Any]] | None = None,
) -> dict[str, Any] | None:
    pts: list[dict[str, Any]] = []
    baseline_pt: dict[str, Any] | None = None
    for r in measured:
        xv, yv = _num(x_get(r)), _num(y_get(r))
        if xv is None or yv is None:
            continue
        if r["id"] == "M000":
            baseline_pt = {"x": xv, "y": yv, "label": "起始基线 M000"}
        pt: dict[str, Any] = {
            "x": xv,
            "y": yv,
            "id": r["id"],
            "node": r["id"],
            "label": f"{r['id']} [{r['family']}]",
            "group": r["family"],
        }
        top1 = _num(_target_mean(ctx, r, "top1_hit"))
        if top1 is not None:
            pt["size"] = max(0.05, top1)
        pts.append(pt)
    if not pts:
        return None
    _pareto_2d(pts)
    data: dict[str, Any] = {
        "x": {"label": x_label, "direction": "max"},
        "y": {"label": y_label, "direction": "max"},
        "points": pts[:_LIMIT],
    }
    if baseline_pt:
        data["baseline"] = baseline_pt
    refs = list(extra_refs or [])
    if baseline_pt:
        refs.append({"x": baseline_pt["x"], "label": "M000 x", "role": "baseline", "dash": "4 4"})
        refs.append({"y": baseline_pt["y"], "label": "M000 y", "role": "baseline", "dash": "4 4"})
    if refs:
        data["refs"] = refs
    return data


def _tradeoff(ctx: ContextProtocol) -> dict[str, Any] | None:
    s = ctx.state
    cfg = ctx.inputs
    measured = [r for r in s["candidates"].values() if r["status"] == "measured"]
    if not measured:
        return None

    views: list[dict[str, Any]] = []
    v1 = _scatter_view(
        ctx,
        measured,
        lambda r: _target_mean(ctx, r, "global_spearman"),
        lambda r: _target_mean(ctx, r, "case_kendall_mean"),
        "全局跨场景一致性 Spearman ρ",
        "Case 内排序一致性 Kendall τ̄",
    )
    if v1:
        views.append({"label": "全局排序 ρ × Case 内 τ̄", "data": v1})

    v2 = _scatter_view(
        ctx,
        measured,
        lambda r: _target_mean(ctx, r, "case_kendall_p10"),
        lambda r: r.get("score"),
        "最差 10% 场景排序一致性 τ_P10",
        f"综合排序得分 S ({cfg['select_split']})",
    )
    if v2:
        views.append({"label": "综合分 S × 尾部鲁棒性 τ_P10", "data": v2})

    if cfg["report_split"] != cfg["select_split"]:
        v3 = _scatter_view(
            ctx,
            measured,
            lambda r: r.get("score"),
            lambda r: r.get("report_score"),
            f"选优集综合分 ({cfg['select_split']})",
            f"保留集综合分 ({cfg['report_split']})",
            extra_refs=[{"slope": 1.0, "intercept": 0.0, "label": "零泛化差 (y = x)", "role": "dim", "dash": "4 4"}],
        )
        if v3:
            views.append({"label": f"泛化一致性 ({cfg['select_split']} × {cfg['report_split']})", "data": v3})

    if not views:
        return None
    return _card(
        "tradeoff",
        "scatter",
        "多维排序帕累托前沿与泛化分布",
        views[0]["data"],
        order=25,
        span=2,
        place="charts",
        height=340,
        views=views if len(views) >= 2 else None,
    )


# ---------------------------------------------------------------- Families & Breadth/Depth (2-col pair)


def _families(ctx: ContextProtocol, *, span: int) -> dict[str, Any] | None:
    s = ctx.state
    cfg = ctx.inputs
    m0_val = _m0_score(s, "score")
    fam_rows: list[dict[str, Any]] = []
    ranked_fams = sorted(
        ((name, fam) for name, fam in s["portfolio"].items() if _num(fam.get("best")) is not None),
        key=lambda kv: -float(kv[1]["best"]),
    )
    if not ranked_fams:
        return None

    for idx, (name, fam) in enumerate(ranked_fams[:40]):
        val = round(float(fam["best"]), 4)
        if m0_val is not None:
            diff = val - m0_val
            d_role = "good" if diff > 1e-6 else ("bad" if diff < -1e-6 else "dim")
            delta = {"text": f"{diff:+.3f} ({fam['measured']}/{fam['tried']})", "role": d_role}
        else:
            delta = {"text": f"{fam['measured']}/{fam['tried']} 实测", "role": "dim"}
        fam_rows.append(
            {
                "label": name,
                "value": val,
                "node": fam["best_id"],
                "primary": idx == 0,
                "role": "primary" if idx == 0 else _PALETTE[(idx - 1) % len(_PALETTE)],
                "delta": delta,
            }
        )
    if m0_val is not None:
        fam_rows.append(
            {
                "label": "baseline (M000)",
                "value": m0_val,
                "node": "M000",
                "role": "baseline",
                "delta": {"text": "起始基线", "role": "dim"},
            }
        )
        fam_rows.sort(key=lambda r: -r["value"])

    def _bars_payload(items: list[dict[str, Any]]) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "direction": "max",
            "dec": 4,
            "x": {"label": f"最佳综合分 S ({cfg['select_split']})"},
            "rows": items,
        }
        if m0_val is not None and m0_val >= 0:
            payload["baseline"] = m0_val
            payload["baseline_label"] = "M000"
        return payload

    main_data = _bars_payload(fam_rows)
    views = [{"label": "按机理模型族", "data": main_data}]

    branch_items: list[dict[str, Any]] = []
    ranked_branches = sorted(
        ((bid, b) for bid, b in s["branches"].items() if _num(b.get("best")) is not None),
        key=lambda kv: -float(kv[1]["best"]),
    )
    if len(ranked_branches) >= 2:
        for idx, (bid, b) in enumerate(ranked_branches[:30]):
            val = round(float(b["best"]), 4)
            diff_txt = f"{val - m0_val:+.3f} · " if m0_val is not None else ""
            branch_items.append(
                {
                    "label": f"{bid} · {b['family']} (G{b['depth']})",
                    "value": val,
                    "node": b["best_id"],
                    "role": "primary" if idx == 0 else _PALETTE[(idx - 1) % len(_PALETTE)],
                    "delta": {
                        "text": f"{diff_txt}{b['measured']}/{b['attempts']}测",
                        "role": "good" if m0_val is not None and val > m0_val + 1e-6 else "dim",
                    },
                }
            )
        views.append({"label": "按根方向分支", "data": _bars_payload(branch_items)})

    return _card(
        "families",
        "bars",
        "各机理模型族与根分支最佳综合分",
        main_data,
        order=30,
        span=span,
        place="charts",
        views=views if len(views) >= 2 else None,
    )


def _breadth_depth(ctx: ContextProtocol, *, span: int) -> dict[str, Any] | None:
    s = ctx.state
    cfg = ctx.inputs
    if not s["branches"]:
        return None
    best_id = s["best"]["id"] if s["best"] else None
    groups = []
    for bid, info in list(s["branches"].items())[:30]:
        b_best = _num(info.get("best"), 3)
        cap_txt = f"S={b_best:.3f}" if b_best is not None else ("在途" if info["running"] else "待首测")
        groups.append(
            {
                "label": f"{bid} [{info['family'][:12]}]",
                "values": [info["attempts"], info["measured"], info["depth"]],
                "node": info.get("best_id") or bid,
                "caption": {"text": cap_txt, "role": "good" if info.get("best_id") == best_id else "dim"},
            }
        )
    grouped_data: dict[str, Any] = {
        "y": {"label": "候选尝试数 / 迭代深度 G", "direction": "max"},
        "series": [
            {"label": "总尝试数", "role": "neutral"},
            {"label": "已实测数", "role": "blue"},
            {"label": "最大深度 G", "role": "violet"},
        ],
        "groups": groups,
    }
    views: list[dict[str, Any]] = [{"label": "根分支广度×深度", "type": "grouped", "data": grouped_data}]

    # View 2: Parent -> Child single-step score delta stems (diminishing returns vs breakthroughs).
    measured_cands = [
        r for r in s["candidates"].values() if r["status"] == "measured" and _num(r.get("score")) is not None
    ]
    if len(measured_cands) >= 2:
        stem_rows: list[dict[str, Any]] = []
        for r in measured_cands[:40]:
            val = round(float(r["score"]), 4)
            p_row = s["candidates"].get(r["parent"]) if r.get("parent") else None
            p_val = _num(p_row.get("score")) if p_row and p_row.get("status") == "measured" else None
            kind = (
                "root"
                if r["id"] == "M000"
                else (
                    "good" if p_val is not None and val >= p_val - 1e-9 else ("bad" if p_val is not None else "plain")
                )
            )
            stem_rows.append(
                {
                    "x": f"{r['id']}(G{r['gen']})",
                    "from": p_val,
                    "to": val,
                    "kind": kind,
                    "node": r["id"],
                    "label": f"{val - p_val:+.3f}" if p_val is not None else f"{val:.3f}",
                }
            )
        views.append(
            {
                "label": "父子迭代跃迁 ΔS",
                "type": "stems",
                "data": {
                    "x": {"label": "候选节点 (代数)"},
                    "y": {"label": f"父代 → 子代综合分跃迁 ({cfg['select_split']})", "direction": "max"},
                    "rows": stem_rows,
                },
            }
        )

    # View 3: Score spread across families.
    by_fam: dict[str, list[tuple[float, str]]] = {}
    for r in measured_cands:
        if r["id"] != "M000":
            by_fam.setdefault(r["family"], []).append((round(float(r["score"]), 4), r["id"]))
    if len(by_fam) >= 2:
        dist_groups = []
        max_n = 0
        for idx, (fam, pairs) in enumerate(sorted(by_fam.items(), key=lambda kv: -max(p[0] for p in kv[1]))[:16]):
            max_n = max(max_n, len(pairs))
            best_cid = max(pairs)[1]
            dist_groups.append(
                {
                    "label": fam,
                    "values": [p[0] for p in pairs],
                    "node": best_cid,
                    "role": "primary" if idx == 0 else _PALETTE[(idx - 1) % len(_PALETTE)],
                }
            )
        views.append(
            {
                "label": "模型族得分分布",
                "type": "distribution",
                "data": {
                    "mode": "box" if max_n >= 4 else "strip",
                    "y": {"label": f"综合排序得分 S ({cfg['select_split']})", "direction": "max"},
                    "groups": dist_groups,
                },
            }
        )

    return _card(
        "breadth-depth",
        "grouped",
        "搜索广度、迭代深度与单步跃迁收益",
        grouped_data,
        order=31,
        span=span,
        place="charts",
        views=views if len(views) >= 2 else None,
    )


# ---------------------------------------------------------------- Diagnostics heatmap


def _diagnostics(ctx: ContextProtocol) -> dict[str, Any] | None:
    s = ctx.state
    cfg = ctx.inputs
    measured = [r for r in s["candidates"].values() if r["status"] == "measured" and _num(r.get("score")) is not None]
    if len(measured) < 2:
        return None
    ranked = sorted((r for r in measured if r["id"] != "M000"), key=lambda r: -float(r["score"]))[:10]
    m0 = s["candidates"]["M000"]
    diag_rows = ([m0] if m0.get("status") == "measured" else []) + ranked
    row_labels = [f"{r['id']} [{r['family'][:12]}]" for r in diag_rows]
    row_nodes = [r["id"] for r in diag_rows]
    champ = s["candidates"][s["best"]["id"]] if s["best"] else diag_rows[0]

    views: list[dict[str, Any]] = []
    # View 1: Candidate × Hardest Cases (Kendall tau)
    all_cases = sorted({c for r in diag_rows for c in (r.get("cases") or {})})
    if all_cases:
        champ_cases = champ.get("cases") or {}
        hardest = sorted(all_cases, key=lambda c: (champ_cases.get(c, 1e9), c))[:16]
        vals = [[_num((r.get("cases") or {}).get(c), 3) for c in hardest] for r in diag_rows]
        if any(cell is not None for row in vals for cell in row):
            views.append(
                {
                    "label": "候选 × 关键/最难 Case (Kendall τ)",
                    "data": {
                        "rows": row_labels,
                        "columns": hardest,
                        "values": vals,
                        "row_nodes": row_nodes,
                        "direction": "max",
                        "annotate": len(diag_rows) * len(hardest) <= 160,
                        "color_label": "Case 内 Kendall τ",
                    },
                }
            )

    # View 2: Candidate × Per-Algorithm Spearman rho
    all_algos = sorted({a for r in diag_rows for a in (r.get("algos") or {})})
    if all_algos:
        champ_algos = champ.get("algos") or {}
        ordered_algos = sorted(all_algos, key=lambda a: (champ_algos.get(a, 1e9), a))[:16]
        vals = [[_num((r.get("algos") or {}).get(a), 3) for a in ordered_algos] for r in diag_rows]
        if any(cell is not None for row in vals for cell in row):
            views.append(
                {
                    "label": "候选 × 各算法跨场景一致性 (Spearman ρ)",
                    "data": {
                        "rows": row_labels,
                        "columns": ordered_algos,
                        "values": vals,
                        "row_nodes": row_nodes,
                        "direction": "max",
                        "annotate": True,
                        "color_label": "算法跨场景 Spearman ρ",
                    },
                }
            )

    # View 3: Candidate × Core Ranking & Accuracy Metric Matrix
    metric_cols = [
        ("综合分 S", lambda r: r.get("score")),
        ("全局 ρ", lambda r: _target_mean(ctx, r, "global_spearman")),
        ("Case τ̄", lambda r: _target_mean(ctx, r, "case_kendall_mean")),
        ("尾部 τ_P10", lambda r: _target_mean(ctx, r, "case_kendall_p10")),
        ("算法 ρ_min", lambda r: _target_mean(ctx, r, "algo_spearman_min")),
        ("Top-1", lambda r: _target_mean(ctx, r, "top1_hit")),
        ("PairAcc", lambda r: _target_mean(ctx, r, "pair_acc")),
        ("R²", lambda r: _target_mean(ctx, r, "r2")),
    ]
    m_vals = [[_num(getter(r), 3) for _, getter in metric_cols] for r in diag_rows]
    views.append(
        {
            "label": f"候选 × 核心排序指标矩阵 ({cfg['select_split']})",
            "data": {
                "rows": row_labels,
                "columns": [c[0] for c in metric_cols],
                "values": m_vals,
                "row_nodes": row_nodes,
                "direction": "max",
                "annotate": True,
                "color_label": "指标值",
            },
        }
    )

    return _card(
        "diagnostics",
        "heatmap",
        "细粒度诊断矩阵：最难场景、各算法与多维指标分解",
        views[0]["data"],
        order=40,
        span=2,
        place="charts",
        views=views if len(views) >= 2 else None,
    )


# ---------------------------------------------------------------- Lineage genealogy (Process tab)


def _lineage_milestones(s: dict) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    intel_labels = {"scout": "Scout 数据勘察", "sim_analyst": "Sim 机理剖析", "surveyor": "Survey 文献调研"}
    for role, label in intel_labels.items():
        info = s["intel"].get(role) or {}
        st = info.get("status", "pending")
        state = st if st in ("pending", "running", "done", "failed") else "pending"
        item: dict[str, Any] = {
            "id": f"intel-{role}",
            "label": label,
            "state": state,
            "detail": _clip(info.get("summary") or info.get("error") or state, 48),
        }
        if info.get("task"):
            item["ref"] = {"meta": {"task": info["task"]}}
        out.append(item)
    for idx, rev in enumerate(s["reviews"][-4:], 1):
        out.append(
            {
                "id": f"review-{idx}",
                "label": f"Critic 复盘 #{idx}",
                "state": "failed" if rev.get("error") else "done",
                "detail": _clip(rev.get("summary") or rev.get("error") or "独立复盘", 48),
                "ref": {"meta": {"task": rev["task"]}} if rev.get("task") else {},
            }
        )
    if s["reporting"] or s["report"]:
        rep_failed = isinstance(s["report"], str) and s["report"].startswith("失败：")
        out.append(
            {
                "id": "reporter",
                "label": "最终学术报告",
                "state": "running" if s["reporting"] else ("failed" if rep_failed else "done"),
                "detail": "撰写 FINAL_REPORT.md" if s["reporting"] else _clip(s["report"], 48),
            }
        )
    return out


def _node(
    ctx: ContextProtocol,
    row: dict,
    visible: set[str],
    *,
    lo_score: float | None,
    hi_score: float | None,
    m0_metrics: dict[str, float | None],
) -> dict[str, Any]:
    s = ctx.state
    status = row["status"]
    state = (
        "failed"
        if status == "failed"
        else "running"
        if status in _RUNNING
        else "pending"
        if status == "idle"
        else "done"
    )
    best_id = s["best"]["id"] if s["best"] else None
    bid = row.get("branch") or "M000"
    lane = "origin" if row["id"] == "M000" or not s["branches"] else (bid if bid in s["branches"] else "origin")

    parent_id = row.get("parent")
    p_row = s["candidates"].get(parent_id) if parent_id else None
    p_score = _num(p_row.get("score")) if p_row and p_row.get("status") == "measured" else None
    c_score = _num(row.get("score"))

    outcome = ""
    if status in ("failed", "abandoned", "stopped"):
        outcome = "rejected"
    elif status == "measured" and c_score is not None:
        branch_best_id = (s["branches"].get(bid) or {}).get("best_id")
        if row["id"] in (best_id, branch_best_id, "M000") or p_score is None or c_score >= p_score - 1e-6:
            outcome = "accepted"
        else:
            outcome = "rejected"

    quality: float | None = None
    if status == "measured" and c_score is not None and lo_score is not None and hi_score is not None:
        raw_q = 1.0 if hi_score <= lo_score + 1e-9 else (c_score - lo_score) / (hi_score - lo_score)
        quality = round(max(0.15, min(1.0, 0.15 + 0.85 * raw_q)), 4)

    badges = [
        row["family"],
        _STATUS[status],
        *(["独立开题"] if row.get("independent") else []),
        *(["跨路融合"] if row.get("sources") else []),
        *([row["training"]] if row.get("training") else []),
    ]
    task_ref = row.get("eval_task") or row.get("explorer_task") or row.get("code_task")
    node: dict[str, Any] = {
        "id": row["id"],
        "label": row["id"],
        "name": _clip(row["idea"], 72),
        "lane": lane,
        "gen": row["gen"],
        "parent": parent_id if parent_id in visible else None,
        "insp": [cid for cid in row.get("sources", []) if cid in visible],
        "state": state,
        "summary": _clip(row.get("error") or row.get("summary") or _STATUS[status], 140),
        "ref": {"meta": {"cand": row["id"], **({"task": task_ref} if task_ref else {})}},
        "badges": badges,
    }
    if outcome:
        node["outcome"] = outcome
    if quality is not None:
        node["quality"] = quality

    stage_map = {
        "exploring": ("探索编码", 1),
        "training": ("后台训练", 2),
        "queued": ("待正式评测", 2),
        "evaluating": ("正式评测", 3),
        "measured": ("评测完成", 3),
    }
    if status in stage_map:
        st_label, st_idx = stage_map[status]
        node["stage"] = {"label": st_label, "index": st_idx, "total": 3}

    if c_score is not None:
        target_goal = float(ctx.inputs["target_score"]) if ctx.inputs["target_score"] else None
        base_s = m0_metrics.get("score") if row["id"] != "M000" else None
        entries = [
            metric_entry(
                "score",
                c_score,
                "max",
                label=f"综合分 S ({ctx.inputs['select_split']})",
                baseline=base_s,
                target=target_goal,
                decimals=4,
            )
        ]
        for key, label, _ in _SUB_SPECS:
            val = _num(_target_mean(ctx, row, key))
            if val is not None:
                b_sub = m0_metrics.get(key) if row["id"] != "M000" else None
                entries.append(metric_entry(key, val, "max", label=label, baseline=b_sub, decimals=4))
        if len(ctx.inputs["targets"]) > 1:
            split_t = (row.get("metrics") or {}).get(ctx.inputs["select_split"], {}).get("targets") or {}
            for t in ctx.inputs["targets"]:
                t_val = _num((split_t.get(t) or {}).get("score"))
                if t_val is not None:
                    entries.append(metric_entry(f"score_{t}", t_val, "max", label=f"目标 {t} 得分", decimals=4))
        node["metrics"] = entries
    return node


def _lineage(ctx: ContextProtocol, ordered: list[dict], visible: set[str]) -> dict[str, Any]:
    s = ctx.state
    best = s["best"]["id"] if s["best"] else None
    m0 = s["candidates"]["M000"]
    m0_meta = (
        f"实测 S={m0['score']:.4f}"
        if m0.get("status") == "measured" and _num(m0.get("score")) is not None
        else _clip(m0.get("summary") or "未含现成基线或待探测", 36)
    )
    lanes: list[dict[str, Any]] = [
        {"id": "origin", "label": "M000 基线", "header": "M000 · 起始仓库快照", "meta": m0_meta, "role": "baseline"}
    ]
    for idx, (bid, b) in enumerate(s["branches"].items()):
        b_score = f" · 最优 {b['best']:.4f}" if _num(b.get("best")) is not None else ""
        blind_tag = " · 独立盲开题" if b.get("independent") else ""
        meta_txt = f"{b['family']} · 深度 G{b['depth']} · 实测 {b['measured']}/{b['attempts']}{b_score}{blind_tag}"
        lanes.append(
            {
                "id": bid,
                "label": f"{bid} · {b['family'][:12]}",
                "header": f"{bid} · {_clip(b['idea'], 28)}",
                "meta": meta_txt,
                "role": _PALETTE[idx % len(_PALETTE)],
            }
        )

    scores = [float(r["score"]) for r in ordered if r["status"] == "measured" and _num(r.get("score")) is not None]
    lo_s = min(scores) if scores else None
    hi_s = max(scores) if scores else None
    m0_metrics: dict[str, float | None] = {"score": _m0_score(s, "score")}
    if m0.get("status") == "measured":
        for key, _, _ in _SUB_SPECS:
            m0_metrics[key] = _num(_target_mean(ctx, m0, key))

    max_gen = max((r["gen"] for r in ordered), default=0)
    base_headers = ["G0 起始快照", "G1 根方向开题", "G2 一阶迭代/融合", "G3 二阶深化", "G4 三阶深化"]
    col_labels = [base_headers[g] if g < len(base_headers) else f"G{g} 高阶演化" for g in range(max_gen + 1)]
    focus = (s["evaluating"] or s["exploring"] or s["train_running"] or [best])[-1]

    data: dict[str, Any] = {
        "lanes": lanes,
        "cluster_lanes": bool(s["branches"]),
        "all_lanes_label": "全部根方向",
        "col_label": col_labels,
        "best": best,
        "nodes": [_node(ctx, r, visible, lo_score=lo_s, hi_score=hi_s, m0_metrics=m0_metrics) for r in ordered],
        "milestones": _lineage_milestones(s),
    }
    if focus:
        data["focus"] = focus
    return _card("lineage", "lineage", "候选机理谱系与跨分支融合图", data, order=15, span=2, height=420)


# ---------------------------------------------------------------- Academic tables (Tables tab)


def _candidates_table(ctx: ContextProtocol, ordered: list[dict]) -> dict[str, Any]:
    s = ctx.state
    cfg = ctx.inputs
    m0_val = _m0_score(s, "score")
    has_rep = cfg["report_split"] != cfg["select_split"] and any(
        _num(r.get("report_score")) is not None for r in ordered
    )

    def _rank_key(r: dict) -> tuple[int, float, int, str]:
        sc = _num(r.get("score"))
        if r["status"] == "measured" and sc is not None:
            return (0, -sc, r["gen"], r["id"])
        if r["status"] in _RUNNING:
            return (1, 0.0, r["gen"], r["id"])
        return (2, 0.0, r["gen"], r["id"])

    ranked = sorted(ordered, key=_rank_key)
    n_measured = sum(r["status"] == "measured" and _num(r.get("score")) is not None for r in ranked)

    def _sub_val(r: dict, target_name: str | None, key: str) -> float | None:
        if target_name is None:
            return _num(_target_mean(ctx, r, key))
        t_dict = ((r.get("metrics") or {}).get(cfg["select_split"], {}).get("targets") or {}).get(target_name) or {}
        return _num(t_dict.get(key))

    def _build_rows(target_name: str | None) -> tuple[list[str], list[list[Any]]]:
        cols = [
            "候选",
            "分支 / 谱系",
            "模型族",
            "状态",
            f"综合分 S ({cfg['select_split']})" if target_name is None else f"{target_name} 得分",
            "Δ vs M000",
            *([f"保留集 ({cfg['report_split']})"] if has_rep and target_name is None else []),
            "全局 ρ",
            "Case τ̄",
            "尾部 τ_P10",
            "算法 ρ_min",
            "Top-1",
            "互补胜场",
            "核心机理摘要",
        ]
        table_rows: list[list[Any]] = []
        for r in ranked:
            lineage_txt = (
                f"{r.get('branch', 'M000')} · G{r['gen']} ← " + "+".join([r["parent"], *r.get("sources", [])])
                if r["parent"]
                else "G0 起点"
            )
            if target_name is None:
                sc = _num(r.get("score"))
                base_cmp = m0_val
            else:
                t_dict = ((r.get("metrics") or {}).get(cfg["select_split"], {}).get("targets") or {}).get(
                    target_name
                ) or {}
                sc = _num(t_dict.get("score"))
                m0_t = (
                    ((s["candidates"]["M000"].get("metrics") or {}).get(cfg["select_split"], {}).get("targets") or {})
                    .get(target_name, {})
                    .get("score")
                    if s["candidates"]["M000"].get("status") == "measured"
                    else None
                )
                base_cmp = _num(m0_t)

            delta_cell = (
                f"{sc - base_cmp:+.4f}"
                if sc is not None and base_cmp is not None and r["id"] != "M000"
                else ("基线" if r["id"] == "M000" and sc is not None else "—")
            )
            c_info = s["contrast"].get(r["id"])
            comp_cell = (
                f"尾+{c_info['worst_wins']}/{c_info['worst_cases']} · 总+{c_info['wins']}"
                if c_info
                else ("冠军" if s["best"] and r["id"] == s["best"]["id"] else "—")
            )
            row_cells: list[Any] = [
                r["id"],
                lineage_txt,
                r["family"],
                _STATUS[r["status"]],
                sc,
                delta_cell,
                *([_num(r.get("report_score"))] if has_rep and target_name is None else []),
                _sub_val(r, target_name, "global_spearman"),
                _sub_val(r, target_name, "case_kendall_mean"),
                _sub_val(r, target_name, "case_kendall_p10"),
                _sub_val(r, target_name, "algo_spearman_min"),
                _sub_val(r, target_name, "top1_hit"),
                comp_cell,
                _clip(r["idea"], 54),
            ]
            table_rows.append(row_cells)
        return cols, table_rows

    sections = (
        [
            {"at": 0, "label": f"已实测排行榜（共 {n_measured} 项，按选优集综合分降序）"},
            {"at": n_measured, "label": "在途探索、训练与未实测记录"},
        ]
        if 0 < n_measured < len(ranked)
        else []
    )
    row_nodes = [r["id"] for r in ranked]

    def _table_payload(target_name: str | None) -> dict[str, Any]:
        cols, t_rows = _build_rows(target_name)
        payload: dict[str, Any] = {
            "columns": cols,
            "rows": t_rows,
            "row_nodes": row_nodes,
            "highlight": 4,
            "direction_col": 4,
            "direction": "max",
            "delta": 5,
            "shade_cols": [4, 6] if has_rep and target_name is None else [4],
            "badges": True,
        }
        if sections:
            payload["sections"] = sections
        return payload

    main_data = _table_payload(None)
    views: list[dict[str, Any]] = []
    if len(cfg["targets"]) > 1:
        views = [
            {"label": "全目标平均", "data": main_data},
            *({"label": f"目标: {t}", "data": _table_payload(t)} for t in cfg["targets"][:5]),
        ]

    return _card(
        "archive",
        "table",
        f"候选排行榜与排序指标台账 · {cfg['select_split']}",
        main_data,
        order=60,
        span=2,
        place="tables",
        views=views if len(views) >= 2 else None,
    )


def _trainings(ctx: ContextProtocol, *, span: int) -> dict[str, Any]:
    s = ctx.state
    ordered = list(reversed(s["trainings"].values()))[:_LIMIT]
    rows = []
    for rec in ordered:
        last = rec["reviews"][-1] if rec["reviews"] else {}
        decision_txt = _clip(f"{last.get('action', '')} {last.get('reason', '')}".strip(), 46) or "待首次复查"
        rows.append(
            [
                rec["id"],
                rec["cand"],
                _TRAIN_STATUS[rec["status"]],
                len(rec["reviews"]),
                decision_txt,
                _num(rec.get("hours"), 2),
                _clip(rec.get("error") or _rel_path(ctx, rec["run_dir"]), 42),
            ]
        )
    return _card(
        "trainings",
        "table",
        "后台托管训练与定时复查作业",
        {
            "columns": ["训练ID", "候选", "状态", "复查数", "最近复查结论", "耗时(h)", "产物目录 / 错误"],
            "rows": rows,
            "row_nodes": [rec["cand"] for rec in ordered],
            "badges": True,
        },
        order=65,
        span=span,
        place="tables",
    )


def _sims(ctx: ContextProtocol, *, span: int) -> dict[str, Any]:
    s = ctx.state
    cands = s["candidates"]
    ordered = list(reversed(s["sims"].values()))[:_LIMIT]
    rows = []
    row_nodes: list[str | None] = []
    for v in ordered:
        cases = v.get("cases") or []
        case_txt = ", ".join(cases[:3]) + (f" (+{len(cases) - 3})" if len(cases) > 3 else "")
        rows.append(
            [
                v["id"],
                v["requester"],
                v.get("snapshot", "M000"),
                _SIM_STATUS[v["status"]],
                case_txt or "—",
                _clip(v["purpose"], 44),
                _num(v.get("hours"), 2),
                _clip(_rel_path(ctx, v.get("data")) or v.get("error") or "运行中", 38),
            ]
        )
        req, snap = v.get("requester"), v.get("snapshot")
        row_nodes.append(req if req in cands else (snap if snap in cands else None))
    return _card(
        "sims",
        "table",
        "慢仿真补数据与验证作业",
        {
            "columns": ["仿真ID", "申请方", "代码快照", "状态", "覆盖 Case", "实验目的", "耗时(h)", "数据目录 / 状态"],
            "rows": rows,
            "row_nodes": row_nodes,
            "badges": True,
        },
        order=66,
        span=span,
        place="tables",
    )


def _journal(s: dict) -> dict[str, Any]:
    cands = s["candidates"]
    entries = s["journal"][: -_LIMIT - 1 : -1]
    rows = [[e[0], e[1], _clip(e[2], 44), _clip(e[3], 76)] for e in entries]
    row_nodes = [e[0] if e and e[0] in cands else None for e in entries]
    return _card(
        "journal",
        "table",
        "研究发现、仿真与独立复盘日志",
        {
            "columns": ["来源", "事件类型", "研究课题", "关键发现与决策依据"],
            "rows": rows,
            "row_nodes": row_nodes,
            "badges": True,
        },
        order=70,
        span=2,
        place="tables",
    )


def panels(ctx: ContextProtocol) -> list[dict[str, Any]]:
    s = ctx.state
    rows = s["candidates"]
    best = s["best"]["id"] if s["best"] else None
    ids = list(dict.fromkeys(["M000", *([best] if best else []), *reversed(rows)]))[:_LIMIT]
    visible = set(ids)
    ordered = sorted((rows[cid] for cid in ids), key=lambda r: (r["gen"], r["id"]))

    output: list[dict[str, Any]] = [_stats(ctx), _lineage(ctx, ordered, visible)]
    if brief := _brief_markdown(ctx):
        output.append(brief)
    if s["history"]:
        output.append(_history(ctx))
    if tradeoff := _tradeoff(ctx):
        output.append(tradeoff)

    has_fams = any(_num(f.get("best")) is not None for f in s["portfolio"].values()) or _m0_score(s) is not None
    has_bd = bool(s["branches"])
    pair_span = 1 if (has_fams and has_bd) else 2
    if has_fams and (fam_panel := _families(ctx, span=pair_span)):
        output.append(fam_panel)
    if has_bd and (bd_panel := _breadth_depth(ctx, span=pair_span)):
        output.append(bd_panel)

    if diag := _diagnostics(ctx):
        output.append(diag)

    output.append(_candidates_table(ctx, ordered))
    job_span = 1 if (s["trainings"] and s["sims"]) else 2
    if s["trainings"]:
        output.append(_trainings(ctx, span=job_span))
    if s["sims"]:
        output.append(_sims(ctx, span=job_span))
    if s["journal"]:
        output.append(_journal(s))
    return output
