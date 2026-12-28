"""Spec v3.2 Multi-Island Executive Overviews, Smooth Frontier-Only Pareto, Zero-Spaghetti Graph & Node Panels."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

from grove.api import ContextProtocol

from . import charter, islands, scoring
from . import state as st


def _model_node_state(stage: str) -> str:
    if stage == "simulated":
        return "done"
    if stage in ("failed", "early_stopped", "fast_sim_stopped", "analysis_failed"):
        return "failed"
    if stage in (
        "need_code",
        "proposed",
        "checking",
        "ready_train",
        "training",
        "prereg",
        "gating",
        "ready_fast_sim",
        "fast_simulating",
        "ready_sim",
        "simulating",
        "monitoring",
        "analyzing",
    ):
        return "running"
    return "pending"


def _model_stage_info(stage: str, *, needs_train: bool = True) -> dict[str, Any]:
    table = {
        "need_code": ("待编码", 1, 6),
        "proposed": ("编码中", 1, 6),
        "checking": ("免训打包校验" if not needs_train else "静态与时延校验", 2, 6),
        "ready_train": ("待完整训练", 2, 6),
        "training": ("完整训练中(盯盘早停)", 2, 6),
        "analysis_failed": ("仿真已落盘，复盘失败", 6, 6),
        "early_stopped": ("盘中早停止损", 2, 6),
        "prereg": ("离线Proxy锁分", 3, 6),
        "gating": ("仿真海关审核", 4, 6),
        "ready_fast_sim": ("待哨兵初筛仿真", 4, 6),
        "fast_simulating": ("哨兵初筛仿真中", 5, 6),
        "fast_sim_stopped": ("哨兵初筛止损", 5, 6),
        "ready_sim": ("待全场景Full仿真", 5, 6),
        "simulating": ("全场景Full仿真中", 5, 6),
        "monitoring": ("全场景Full仿真中", 5, 6),
        "analyzing": ("多维归因复盘中", 6, 6),
        "simulated": ("全场景终仿完成", 6, 6),
        "failed": ("未通过门控", 6, 6),
    }
    lbl, idx, tot = table.get(stage, ("处理中", 1, 6))
    return {"label": lbl, "index": idx, "total": tot}


def _intent_zh(intent: str) -> str:
    return {"baseline": "起始基线", "gain": "冲刺增益", "falsify": "证伪探针"}.get(intent, intent or "候选")


def _fmt_lat_badge(lat_ms: Any, base_lat: float | None) -> str:
    if not scoring.is_num(lat_ms) or float(lat_ms) <= 0.0:
        return ""
    lv = float(lat_ms)
    if base_lat and base_lat > 0.0:
        pct = 100.0 * (lv - base_lat) / base_lat
        return f"{lv:.3g}ms({pct:+.0f}%)"
    return f"{lv:.3g}ms"


# ------------------------------------------------------------------
# 1. Executive Overview Panels (stats + 7-Island Progress + Multi-Tier Sim + Smooth Pareto)
# ------------------------------------------------------------------


def _stats_panel(state: dict[str, Any]) -> dict[str, Any]:
    sims = st.simulated_models(state)
    models = state.get("models") or {}
    n_train = sum(
        1 for m in models.values() if m.get("stage") in ("need_code", "proposed", "checking", "ready_train", "training")
    )
    n_early = sum(1 for m in models.values() if m.get("stage") == "early_stopped")
    n_fast = len(st.fast_sim_models(state))
    n_sim = sum(
        1
        for m in models.values()
        if m.get("stage")
        in (
            "prereg",
            "gating",
            "ready_fast_sim",
            "fast_simulating",
            "ready_sim",
            "simulating",
            "monitoring",
            "analyzing",
        )
    )
    base = st.baseline_model(state) or {}
    base_lat = (
        float(base["latency_ms"]) if scoring.is_num(base.get("latency_ms")) and float(base["latency_ms"]) > 0 else None
    )
    wb = st.wb_baseline(state)
    best_m = st.best_sim_model(state)
    best_lat_m = st.best_sim_model(state, latency_compliant_only=True)
    champ = st.best_proxy(state)
    plumb = state.get("plumb") or {}
    s_met = str(plumb.get("sim_metric") or state["cfg"]["sim_metric"] or "sim_gain")

    champ_val: float | str = "—"
    champ_cmp = "尚无候选 Proxy"
    if champ is not None:
        cst = champ.get("stats") or {}
        if scoring.is_num(cst.get("effective_corr")):
            champ_val = round(float(cst["effective_corr"]), 4)
        pp = cst.get("prospective_pairs") or [0, 0]
        champ_cmp = (
            f"{champ['id']} [{champ.get('kind', 'script')}·{cst.get('tier', 'calibrating')}] 盲猜 {pp[0]}/{pp[1]}"
        )

    base_s = f"基线M000={charter.fmt_num(base.get('sim_gain'))}" if scoring.is_num(base.get("sim_gain")) else "基线待测"
    if base.get("reused_cache"):
        base_s += "(缓存⚡)"
    wb_s = f" · 白盒={charter.fmt_num(wb['sim_gain'])}" if wb else ""

    lt = st.target_latency_ms(state)
    if best_lat_m:
        lb_txt = _fmt_lat_badge(best_lat_m.get("latency_ms"), base_lat)
        c_chk = st.case_regression_summary(state, best_lat_m)
        c_txt = "全场景达标✓" if c_chk["all_non_regressing"] else f"场景{c_chk['passed_n']}/{c_chk['checked_n']}"
        lat_val: float | str = round(float(best_lat_m["sim_gain"]), 5)
        lat_cmp = f"{best_lat_m['id']} · {lb_txt} · {c_txt}"
    else:
        lat_val = f"≤{lt:.3g}ms" if lt is not None else "未设硬限"
        lat_cmp = f"基线时延 {charter.fmt_num(base_lat)} ms" if base_lat else "节点上报时延自动免重测"

    items: list[dict[str, Any]] = [
        {
            "id": "sim_benchmark",
            "caption": "七岛并发与终仿完成数",
            "value": len(sims),
            "unit": "个终仿",
            "pin": True,
            "progress": True,
            "compare": f"在训 {n_train} · 在仿 {n_sim} · 哨兵初筛 {n_fast} · 早停止损 {n_early}",
        },
        {
            "id": "best_sim_gain",
            "caption": "全局摸高最优仿真增益",
            "value": round(float(best_m["sim_gain"]), 5) if best_m else "—",
            "pin": True,
            "best": True,
            "metric": s_met,
            "compare": f"{base_s}{wb_s}",
        },
        {
            "id": "latency_compliant_best",
            "caption": "时延达标最优仿真增益",
            "value": lat_val,
            "pin": True,
            "compare": lat_cmp,
        },
        {
            "id": "best_proxy_corr",
            "caption": "最优通用 Proxy 排序一致性",
            "value": champ_val,
            "pin": True,
            "compare": champ_cmp,
        },
    ]
    return {
        "id": "simbridge-stats",
        "type": "stats",
        "title": "七岛高并发演化与分级仿真核心总览",
        "order": 1,
        "data": {"items": items},
    }


def _islands_overview_panel(state: dict[str, Any]) -> dict[str, Any]:
    """At-a-glance live progress & gain/latency/Pareto summary for EVERY enabled island on the Overview tab."""
    isl_board = islands.island_leaderboard(state)
    s_dir = str((state.get("plumb") or {}).get("sim_direction") or state["cfg"]["sim_direction"])
    front_ids = {m["id"] for m in st.pareto_frontier_models(st.simulated_models(state), sim_direction=s_dir)}
    rows: list[list[Any]] = []
    row_nodes: list[str | None] = []

    for r in isl_board:
        prog = (
            f"提案{r['proposed_n']} · 在训{r['training_n']} · 在仿{r['inflight_sim_n']} · "
            f"终仿{r['simulated_n']}"
            + (f" · 早停{r['early_stopped_n']}" if r["early_stopped_n"] else "")
            + (f" · 哨兵止损{r['fast_stopped_n']}" if r["fast_stopped_n"] else "")
        )
        dm0 = f"{r['improvement_vs_m000']:+.4g}" if scoring.is_num(r.get("improvement_vs_m000")) else "—"
        dwb = f" / vs白盒 {r['improvement_vs_wb']:+.4g}" if scoring.is_num(r.get("improvement_vs_wb")) else ""
        delta_col = f"vs基线 {dm0}{dwb}" if dm0 != "—" else "等待终仿出分"

        if scoring.is_num(r.get("best_latency_ms")):
            pct_s = f" ({r['best_lat_delta_pct']:+.0f}%)" if scoring.is_num(r.get("best_lat_delta_pct")) else ""
            lat_col = f"{float(r['best_latency_ms']):.3g} ms{pct_s}"
        else:
            lat_col = "免训直出" if not r["needs_train"] else "—"

        b_id = r.get("best_model_id")
        front_badge = " [前沿★]" if (b_id and b_id in front_ids) else ""
        cases_col = "全场景≥基线 ✓" if (b_id and r.get("best_all_cases_pass")) else ("局部优化" if b_id else "—")
        rep_id = r.get("rep_model_id")
        rep_col = f"{rep_id}{front_badge} · {r['rep_change_tag']}" if rep_id else "待首轮派单"

        rows.append(
            [
                f"{r['short']} ({r['id']})",
                prog,
                charter.fmt_num(r["best_sim_gain"], 4) if scoring.is_num(r.get("best_sim_gain")) else "—",
                delta_col,
                lat_col,
                cases_col,
                rep_col,
            ]
        )
        row_nodes.append(str(b_id or rep_id) if (b_id or rep_id) else None)

    return {
        "id": "simbridge-islands-overview",
        "type": "table",
        "title": "七大异构探索岛实时进度与代表战果总览（点击直达各岛领跑方案）",
        "place": "overview",
        "span": 2,
        "order": 2,
        "data": {
            "columns": [
                "探索岛",
                "实时流水线进度",
                "岛内最高增益",
                "双基线增益对比",
                "最优时延 (vs基线)",
                "全场景不掉点",
                "代表方案与核心改动",
            ],
            "rows": rows,
            "row_nodes": row_nodes,
        },
    }


def _sim_tiers_overview_panel(state: dict[str, Any]) -> dict[str, Any]:
    """Multi-tier training & simulation funnel overview showing baselines, fast sentinel tier, and champions."""
    models = state.get("models") or {}
    sims = st.simulated_models(state)
    fast_sims = st.fast_sim_models(state)
    base = st.baseline_model(state) or {}
    wb = st.wb_baseline(state)
    s_dir = str((state.get("plumb") or {}).get("sim_direction") or state["cfg"]["sim_direction"])
    s_met = str((state.get("plumb") or {}).get("sim_metric") or state["cfg"]["sim_metric"] or "sim_gain")
    base_lat = (
        float(base["latency_ms"]) if scoring.is_num(base.get("latency_ms")) and float(base["latency_ms"]) > 0 else None
    )

    # Champions across categories
    best_all = st.best_sim_model(state)
    best_lat_ok = st.best_sim_model(state, latency_compliant_only=True)
    wb_isl_sims = [m for m in sims if m.get("island") == "whitebox_algo"]
    best_wb_isl = max(wb_isl_sims, key=lambda m: scoring.orient(float(m["sim_gain"]), s_dir)) if wb_isl_sims else None
    uncon_sims = [m for m in sims if m.get("island") == "unconstrained"]
    best_uncon = max(uncon_sims, key=lambda m: scoring.orient(float(m["sim_gain"]), s_dir)) if uncon_sims else None

    n_total_cand = max(0, len(models) - (1 if "M000" in models else 0))
    n_in_train = sum(1 for k, m in models.items() if k != "M000" and m.get("stage") in ("ready_train", "training"))
    n_early_kill = sum(1 for m in models.values() if m.get("stage") == "early_stopped")
    n_full_trained = sum(1 for k, m in models.items() if k != "M000" and m.get("full_trained"))
    n_fast_stop = sum(1 for m in models.values() if m.get("stage") == "fast_sim_stopped")
    n_all_cases_ok = sum(
        1 for m in sims if m["id"] != "M000" and st.case_regression_summary(state, m)["all_non_regressing"]
    )
    sentinels = st.pick_sentinel_cases(state)

    rows: list[list[Any]] = []
    r_nodes: list[str | None] = []

    m0_state = (
        "缓存秒级复用 ⚡"
        if base.get("reused_cache")
        else ("已完成实测" if scoring.is_num(base.get("sim_gain")) else str(base.get("stage") or "待运行"))
    )
    rows.append(
        [
            "基线 1 · 起始训练模型 (M000)",
            m0_state,
            charter.fmt_num(base.get("sim_gain"), 4),
            f"{charter.fmt_num(base_lat, 3)} ms" if base_lat else "—",
            f"共 {len(base.get('cases') or {})} 个仿真场景/Case 基准锚点",
        ]
    )
    r_nodes.append("M000" if "M000" in models else None)

    if wb:
        wb_beaten = "已被超越 ✓" if st.beats_wb_baseline(state, best_all) else "重点追赶中"
        wb_src = "缓存复用 ⚡" if wb.get("reused_cache") else "实测接入"
        rows.append(
            [
                f"基线 2 · 仿真内置白盒 ({wb.get('name')})",
                f"{wb_src} · {wb_beaten}",
                charter.fmt_num(wb.get("sim_gain"), 4),
                "内置参考",
                "白盒与各岛必须超越的硬标尺",
            ]
        )
        r_nodes.append(None)

    rows.append(
        [
            "L0 · 完整训练与盘中早停层",
            f"在训 {n_in_train} · 早停 {n_early_kill} · 满训完赛 {n_full_trained}/{n_total_cand}",
            "—",
            "—",
            "铁律：仅 100% Full Train 完赛方案与免训白盒包可进仿真",
        ]
    )
    r_nodes.append(None)

    best_fast = max(fast_sims, key=lambda m: scoring.orient(float(m["fast_sim_gain"]), s_dir)) if fast_sims else None
    rows.append(
        [
            "L1 · 哨兵 Case 初筛仿真层",
            f"已初筛 {len(fast_sims)} · 提前止损 {n_fast_stop}",
            charter.fmt_num(best_fast["fast_sim_gain"], 4) if best_fast else "—",
            _fmt_lat_badge(best_fast.get("latency_ms"), base_lat) or "—" if best_fast else "—",
            f"哨兵场景: {','.join(sentinels) or '待基线定标'}"
            + (f" · 哨兵最优 {best_fast['id']} ({best_fast.get('change_tag')})" if best_fast else ""),
        ]
    )
    r_nodes.append(str(best_fast["id"]) if best_fast else None)

    rows.append(
        [
            f"L2 · 全场景 Full Run 终仿层 ({s_met})",
            f"完赛 {len(sims)} · 全场景零掉点 {n_all_cases_ok} 个",
            charter.fmt_num(best_all["sim_gain"], 4) if best_all else "—",
            _fmt_lat_badge(best_all.get("latency_ms"), base_lat) or "—" if best_all else "—",
            (
                f"全局总冠军 {best_all['id']} [{best_all.get('island')}] · {best_all.get('change_tag')}"
                if best_all
                else "等待首个终仿完成"
            ),
        ]
    )
    r_nodes.append(str(best_all["id"]) if best_all else None)

    champ_parts = []
    if best_lat_ok:
        champ_parts.append(
            f"时延达标王 {best_lat_ok['id']}({charter.fmt_num(best_lat_ok['sim_gain'], 4)}, "
            f"{_fmt_lat_badge(best_lat_ok.get('latency_ms'), base_lat)})"
        )
    if best_wb_isl:
        champ_parts.append(f"纯白盒王 {best_wb_isl['id']}({charter.fmt_num(best_wb_isl['sim_gain'], 4)})")
    if best_uncon:
        champ_parts.append(f"无限制摸高王 {best_uncon['id']}({charter.fmt_num(best_uncon['sim_gain'], 4)})")
    if champ_parts:
        pick_node = (best_lat_ok or best_wb_isl or best_uncon or best_all or {}).get("id")
        rows.append(["分赛道领跑方案速览", "实时更新", "—", "—", " ｜ ".join(champ_parts)])
        r_nodes.append(str(pick_node) if pick_node else None)

    return {
        "id": "simbridge-sim-tiers-overview",
        "type": "table",
        "title": "双基线与分级训练/仿真漏斗总览（基线增益 · 哨兵初筛 · 全场景终仿最优）",
        "place": "overview",
        "span": 2,
        "order": 3,
        "data": {
            "columns": ["层级 / 锚点", "当前进度与状态", f"最优 {s_met}", "对应时延", "关键说明与领跑改动"],
            "rows": rows,
            "row_nodes": r_nodes,
        },
    }


def _build_pareto_progress_data(
    state: Mapping[str, Any],
    pool: Sequence[Mapping[str, Any]],
    *,
    gain_key: str,
    y_label: str,
    s_dir: str,
    s_met: str,
) -> dict[str, Any] | None:
    """Build smooth direct-line (`draw: 'line'`) Pareto data labeling ONLY frontier points with `delta_vs_base`."""
    valid = [
        dict(m)
        for m in pool
        if scoring.is_num(m.get("latency_ms")) and float(m["latency_ms"]) > 0.0 and scoring.is_num(m.get(gain_key))
    ]
    if not valid:
        return None
    front = st.pareto_frontier_models(valid, sim_direction=s_dir, gain_key=gain_key)
    if not front:
        return None
    front_ids = {str(m["id"]) for m in front}

    front_pts = [[round(float(m["latency_ms"]), 5), round(float(m[gain_key]), 5), str(m["id"])] for m in front]
    bg_attempts = [
        [round(float(m["latency_ms"]), 5), round(float(m[gain_key]), 5), str(m["id"])]
        for m in valid
        if str(m["id"]) not in front_ids
    ]

    # Label ONLY Pareto frontier points with concise net change relative to baseline M000!
    milestones: list[dict[str, Any]] = []
    for idx, m in enumerate(front):
        mid = str(m["id"])
        delta_tag = st.clean_change_tag(
            m.get("delta_vs_base") or m.get("change_tag") or m.get("title"),
            fallback="基线" if mid == "M000" else mid,
            max_len=18,
        )
        lbl = "M000 · 起始基线" if mid == "M000" else f"{mid} · {delta_tag}"
        milestones.append(
            {
                "x": round(float(m["latency_ms"]), 5),
                "y": round(float(m[gain_key]), 5),
                "gain": float(idx + 1),
                "node": mid,
                "role": "primary",
                "label": lbl,
                "is_latest": idx == len(front) - 1,
            }
        )

    refs: list[dict[str, Any]] = []
    base = st.baseline_model(state)
    if base and scoring.is_num(base.get(gain_key)):
        refs.append({"value": round(float(base[gain_key]), 5), "label": "起始基线 M000", "role": "baseline"})
    wb = st.wb_baseline(state)
    if wb and gain_key == "sim_gain":
        refs.append({"value": round(float(wb["sim_gain"]), 5), "label": f"内置白盒 ({wb['name']})", "role": "amber"})

    lt = st.target_latency_ms(state)
    x_label = "模型推理时延 (ms，越左越快)"
    if lt is not None and float(state["cfg"].get("latency_reduction") or 0.0) > 0.0:
        red_pct = float(state["cfg"]["latency_reduction"]) * 100.0
        x_label = f"模型推理时延 (ms，目标 ≤ {lt:.3g}ms [-{red_pct:.0f}%])"

    data: dict[str, Any] = {
        "x": {"label": x_label, "kind": "number"},
        "y": {"label": y_label, "direction": s_dir, "metric": s_met},
        "series": [
            {
                "id": "pareto_front",
                "name": "帕累托前沿解 (平滑直连)",
                "role": "primary",
                "draw": "line",
                "metric": s_met,
                "points": front_pts,
            }
        ],
        "attempts": bg_attempts,
        "attempts_label": "非前沿候选 (静默背景)",
        "milestones": milestones,
    }
    if refs:
        data["refs"] = refs
    return data


def _pareto_frontier_panel(state: dict[str, Any]) -> dict[str, Any] | None:
    """Multi-stage smooth direct-line Pareto panel (Full Sim / Fast Sentinel Sim / Latency-Compliant views)."""
    plumb = state.get("plumb") or {}
    s_met = str(plumb.get("sim_metric") or state["cfg"]["sim_metric"] or "sim_gain")
    s_dir = str(plumb.get("sim_direction") or state["cfg"]["sim_direction"])

    full_data = _build_pareto_progress_data(
        state,
        st.simulated_models(state),
        gain_key="sim_gain",
        y_label=f"全场景真实仿真 {s_met}",
        s_dir=s_dir,
        s_met=s_met,
    )
    fast_data = _build_pareto_progress_data(
        state,
        st.fast_sim_models(state),
        gain_key="fast_sim_gain",
        y_label=f"哨兵初筛仿真 {s_met}",
        s_dir=s_dir,
        s_met=s_met,
    )
    compliant_pool = [m for m in st.simulated_models(state) if st.meets_latency_target(state, m)]
    comp_data = (
        _build_pareto_progress_data(
            state,
            compliant_pool,
            gain_key="sim_gain",
            y_label=f"时延达标区真实仿真 {s_met}",
            s_dir=s_dir,
            s_met=s_met,
        )
        if float(state["cfg"].get("latency_reduction") or 0.0) > 0.0 and len(compliant_pool) >= 1
        else None
    )

    views: list[dict[str, Any]] = []
    if full_data is not None:
        views.append(
            {
                "label": "全场景终仿前沿",
                "title": "全场景终仿 增益×时延 帕累托前沿（仅标注前沿相对基线改动）",
                "data": full_data,
            }
        )
    if fast_data is not None:
        views.append({"label": "哨兵初筛前沿", "title": "一级哨兵初筛 增益×时延 帕累托前沿", "data": fast_data})
    if comp_data is not None and len(views) >= 1:
        views.append({"label": "时延达标子前沿", "title": "满足时延下降目标的帕累托前沿解", "data": comp_data})

    primary = full_data or fast_data
    if primary is None:
        return None
    panel: dict[str, Any] = {
        "id": "simbridge-pareto-front",
        "type": "progress",
        "title": "分阶段 增益×时延 帕累托前沿（平滑直连 · 仅标注前沿解相对基线改动）",
        "place": "overview",
        "span": 2,
        "order": 4,
        "data": primary,
    }
    if len(views) >= 2:
        panel["views"] = views
    return panel


# ------------------------------------------------------------------
# 2. Zero-Spaghetti Composable Process Graph (No Cross-Lane Wire Crossings!)
# ------------------------------------------------------------------


def _boot_and_milestone_lane(
    state: dict[str, Any], *, best_mid: str
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Build clean single-lane horizontal orchestration pipeline: plumb -> domain_bg -> M000 -> director -> R01.."""
    plumb = state.get("plumb") or {}
    cfg = state["cfg"]
    wb = st.wb_baseline(state)
    dom = state.get("domain_bg") or {}
    s_met = str(plumb.get("sim_metric") or cfg["sim_metric"] or "sim_gain")
    s_dir = str(plumb.get("sim_direction") or cfg["sim_direction"])
    t_met = str(plumb.get("train_metric") or cfg["train_metric"] or "train_metric")

    p_ready = bool(plumb.get("ready"))
    p_failed = bool(plumb.get("failed"))
    p_state = "done" if p_ready else ("failed" if p_failed else "running")
    wb_note = f" · 内置白盒={charter.fmt_num(wb['sim_gain'])}" if wb else ""
    p_sum = f"已就绪 {t_met}→{s_met}{wb_note}" if p_ready else (str(plumb.get("error") or "契约勘察中…"))

    nodes: list[dict[str, Any]] = [
        {
            "id": "plumb",
            "group": "grp_boot",
            "kind": "step",
            "state": p_state,
            "label": "契约与基线缓存",
            "name": "契约与双基线定标",
            "summary": p_sum[:96],
            "badges": ["双库/Skill契约"] + ([f"白盒={charter.fmt_num(wb['sim_gain'])}"] if wb else []),
            "ref": {"meta": {"node_id": "plumb"}},
        }
    ]
    edges: list[dict[str, Any]] = []
    chain_tail = "plumb"

    # Shared evolvable business & multi-block physics background node (highlights domain_background.md!)
    dom_ver = int(dom.get("version") or 0)
    dom_state_raw = str(dom.get("state") or "pending")
    if p_ready or dom_ver > 0 or dom_state_raw in ("running", "done", "failed"):
        d_state = "done" if dom_state_raw == "done" else ("failed" if dom_state_raw == "failed" else "running")
        n_blks = len(dom.get("blocks") or ())
        # Bind to domain_bg task if domain_survey ran, else plumb fallback when hydrated purely from cache
        dom_ref = {"meta": {"node_id": "domain_bg"}} if dom.get("has_task") else {"meta": {"node_id": "plumb"}}
        d_badges = ["domain_background.md", f"v{max(1, dom_ver)}"] + ([f"{n_blks}个Block"] if n_blks else [])
        nodes.append(
            {
                "id": "domain_bg",
                "group": "grp_boot",
                "kind": "step",
                "state": d_state,
                "clickable": True,
                "label": f"业务背景 v{max(1, dom_ver)}",
                "name": f"共享业务背景 · domain_background.md (v{max(1, dom_ver)})",
                "summary": str(dom.get("summary") or "逆向梳理多Block职责、信号物理含义与瓶颈场景…")[:96],
                "badges": d_badges,
                "ref": dom_ref,
            }
        )
        edges.append({"from": chain_tail, "to": "domain_bg", "kind": "flow"})
        chain_tail = "domain_bg"

    # Baseline M000 sits cleanly inside Lane 0 so it never shoots 30 cross-lane wires across 7 island lanes!
    m0 = (state.get("models") or {}).get("M000")
    if isinstance(m0, Mapping):
        m0_metrics: list[dict[str, Any]] = []
        if scoring.is_num(m0.get("sim_gain")):
            m0_metrics.append({"id": s_met, "label": s_met, "value": float(m0["sim_gain"]), "direction": s_dir})
        if scoring.is_num(m0.get("latency_ms")):
            m0_metrics.append(
                {"id": "latency_ms", "label": "时延(ms)", "value": float(m0["latency_ms"]), "direction": "min"}
            )
        m0_ref = {"meta": {"node_id": "plumb"}} if m0.get("reused_cache") else {"meta": {"model_id": "M000"}}
        cache_tag = "缓存复用⚡" if m0.get("reused_cache") else "起始基线"
        lat_txt = f" · {float(m0['latency_ms']):.3g}ms" if scoring.is_num(m0.get("latency_ms")) else ""
        m0_sum = (
            f"{cache_tag} · {s_met}={charter.fmt_num(m0.get('sim_gain'))}{lat_txt}"
            if m0.get("stage") == "simulated"
            else "正在运行基线完整训练与全场景仿真…"
        )
        nodes.append(
            {
                "id": "M000",
                "group": "grp_boot",
                "kind": "start",
                "state": _model_node_state(str(m0.get("stage") or "")),
                "outcome": "accepted" if best_mid == "M000" else "",
                "clickable": True,
                "label": "M000 · 起始基线",
                "name": f"M000 · {cache_tag}",
                "summary": m0_sum[:96],
                "badges": [cache_tag]
                + ([f"{float(m0['latency_ms']):.3g}ms"] if scoring.is_num(m0.get("latency_ms")) else []),
                "metrics": m0_metrics,
                "ref": m0_ref,
            }
        )
        edges.append({"from": chain_tail, "to": "M000", "kind": "flow"})
        chain_tail = "M000"

    turns = int(state.get("director_turn") or 0)
    d_busy = bool(state.get("director_busy"))
    if turns > 0 or d_busy:
        nodes.append(
            {
                "id": "director",
                "group": "grp_boot",
                "kind": "step",
                "state": "running" if d_busy else "done",
                "label": f"七岛调度 ({turns}轮)",
                "name": f"七岛并发调度中枢 ({turns}轮)",
                "summary": str(state.get("director_summary") or "按空闲算力持续投机扩展各岛演化树")[:96],
                "badges": [f"{turns}轮调度"],
                "ref": {"name": "direct"},
            }
        )
        edges.append({"from": chain_tail, "to": "director", "kind": "flow"})
        chain_tail = "director"

    for rid in state.get("milestone_order") or ():
        ms = state["milestones"][rid]
        is_final = bool(ms.get("is_final"))
        m_state = str(ms.get("state") or "running")
        snap = ms.get("snapshot") if isinstance(ms.get("snapshot"), Mapping) else {}
        sim_n = int(snap.get("simulated_count") or 0)
        kind_badge = "终版结项" if is_final else "阶段汇报"
        head = str(ms.get("headline") or ms.get("next_judgment") or "点击查看七岛图表与下一步判断").strip()
        nodes.append(
            {
                "id": rid,
                "group": "grp_boot",
                "kind": "gate",
                "state": m_state,
                "outcome": "accepted" if m_state == "done" else "",
                "clickable": True,
                "label": f"{rid} · {kind_badge}(N={sim_n})",
                "name": f"{rid} · {kind_badge} (终仿 N={sim_n})",
                "summary": head[:96],
                "badges": [kind_badge, f"N={sim_n}"],
                "ref": {"meta": {"milestone_id": rid}},
            }
        )
        edges.append({"from": chain_tail, "to": rid, "kind": "flow"})
        chain_tail = rid

    return nodes, edges


def _candidate_node_summary(
    state: dict[str, Any],
    m: Mapping[str, Any],
    *,
    stage: str,
    stg_label: str,
    s_met: str,
    s_dir: str,
    base_gain: float | None,
    lat_badge: str,
) -> str:
    if stage == "simulated" and scoring.is_num(m.get("sim_gain")):
        gv = float(m["sim_gain"])
        d_str = (
            f"{scoring.orient(gv, s_dir) - scoring.orient(base_gain, s_dir):+.3g}"
            if base_gain is not None
            else charter.fmt_num(gv, 4)
        )
        c_chk = st.case_regression_summary(state, m)
        c_str = " · 全场景≥基线✓" if c_chk["all_non_regressing"] else ""
        lat_part = f" · {lat_badge}" if lat_badge else ""
        return f"{s_met}={charter.fmt_num(gv, 4)} ({d_str}){lat_part}{c_str}"
    if stage == "early_stopped":
        return f"盘中早停止损 · {str(m.get('early_stop_reason') or '释放算力')[:42]}"
    if stage == "fast_sim_stopped":
        return f"哨兵初筛止损 ({charter.fmt_num(m.get('fast_sim_gain'), 3)}) · 免跑全量仿真"
    if stage == "failed":
        return "未通过门控或执行中止"
    lat_part = f" · {lat_badge}" if lat_badge else ""
    return f"{stg_label}{lat_part}"


def _candidate_node_metrics(
    m: Mapping[str, Any],
    *,
    s_met: str,
    s_dir: str,
    t_met: str,
    t_dir: str,
) -> list[dict[str, Any]]:
    m_metrics: list[dict[str, Any]] = []
    if scoring.is_num(m.get("sim_gain")):
        m_metrics.append({"id": s_met, "label": s_met, "value": float(m["sim_gain"]), "direction": s_dir})
    elif scoring.is_num(m.get("fast_sim_gain")):
        m_metrics.append(
            {"id": f"fast_{s_met}", "label": "哨兵初筛", "value": float(m["fast_sim_gain"]), "direction": s_dir}
        )
    if scoring.is_num(m.get("latency_ms")):
        m_metrics.append({"id": "latency_ms", "label": "时延(ms)", "value": float(m["latency_ms"]), "direction": "min"})
    if scoring.is_num(m.get("train_val")):
        m_metrics.append({"id": t_met, "label": t_met, "value": float(m["train_val"]), "direction": t_dir})
    return m_metrics


def _island_lanes_nodes_and_edges(
    state: dict[str, Any],
    *,
    best_mid: str,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], list[str]]:
    """Build strictly intra-island generational trees (ZERO cross-lane wires!) with concise change tags & latency."""
    plumb = state.get("plumb") or {}
    cfg = state["cfg"]
    s_met = str(plumb.get("sim_metric") or cfg["sim_metric"] or "sim_gain")
    s_dir = str(plumb.get("sim_direction") or cfg["sim_direction"])
    t_met = str(plumb.get("train_metric") or cfg["train_metric"] or "train_metric")
    t_dir = str(plumb.get("train_direction") or cfg["train_direction"])

    models = state.get("models") or {}
    base = st.baseline_model(state) or {}
    base_gain = float(base["sim_gain"]) if scoring.is_num(base.get("sim_gain")) else None
    base_lat = (
        float(base["latency_ms"]) if scoring.is_num(base.get("latency_ms")) and float(base["latency_ms"]) > 0 else None
    )
    front_ids = {m["id"] for m in st.pareto_frontier_models(st.simulated_models(state), sim_direction=s_dir)}

    gens: dict[str, int] = {}
    used_islands: list[str] = []
    nodes: list[dict[str, Any]] = []
    edges: list[dict[str, Any]] = []

    for mid in state.get("model_order") or ():
        if mid == "M000":
            continue
        m = models[mid]
        isl_id = str(m.get("island") or "arch_nas")
        if isl_id not in used_islands:
            used_islands.append(isl_id)

        parent = str(m.get("parent") or "")
        same_isl_parent = parent in models and parent != "M000" and models[parent].get("island") == isl_id
        gen = (gens[parent] + 1) if same_isl_parent else 0
        gens[mid] = gen

        stage = str(m.get("stage") or "")
        needs_tr = bool(m.get("needs_train", True)) and not bool(m.get("skip_train"))
        stg_info = _model_stage_info(stage, needs_train=needs_tr)
        c_tag = st.clean_change_tag(m.get("change_tag") or m.get("title"), fallback=mid, max_len=16)
        lat_badge = _fmt_lat_badge(m.get("latency_ms"), base_lat)

        badges = ([lat_badge] if lat_badge else (["免训直出"] if not needs_tr else [])) + (
            ["前沿★"] if mid in front_ids else []
        )
        if m.get("borrowed_bundles"):
            badges.append(f"借{','.join(m['borrowed_bundles'][:2])}")
        if int(m.get("gate_rejections") or 0) > 0:
            badges.append(f"返修×{m['gate_rejections']}")

        summary = _candidate_node_summary(
            state,
            m,
            stage=stage,
            stg_label=stg_info["label"],
            s_met=s_met,
            s_dir=s_dir,
            base_gain=base_gain,
            lat_badge=lat_badge,
        )
        outcome = (
            "accepted"
            if (mid == best_mid or mid in front_ids)
            else ("rejected" if stage in ("early_stopped", "fast_sim_stopped") else "")
        )
        nodes.append(
            {
                "id": mid,
                "group": f"grp_isl_{isl_id}",
                "kind": "candidate",
                "state": _model_node_state(stage),
                "gen": gen,
                "parent": parent if same_isl_parent else "",
                "outcome": outcome,
                "label": f"{mid} · {c_tag}",
                "name": f"{mid} · {c_tag}",
                "summary": summary[:96],
                "activity": stg_info["label"] if _model_node_state(stage) == "running" else "",
                "badges": badges[:4],
                "metrics": _candidate_node_metrics(m, s_met=s_met, s_dir=s_dir, t_met=t_met, t_dir=t_dir),
                "stage": stg_info,
                "ref": {"meta": {"model_id": mid}},
            }
        )
        if same_isl_parent:
            edges.append({"from": parent, "to": mid, "kind": "parent"})
    return nodes, edges, used_islands


def _lab_nodes_and_edges(state: dict[str, Any], *, champ_id: str) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Build strictly intra-lane Proxy Lab nodes (`E001..` and `P01..`) with zero cross-lane wires."""
    nodes: list[dict[str, Any]] = []
    edges: list[dict[str, Any]] = []
    explorations = state.get("explorations") or {}
    proxies = state.get("proxies") or {}
    exp_order = list(state.get("exp_order") or ())

    for idx, eid in enumerate(exp_order):
        exp = explorations[eid]
        e_state = str(exp.get("state") or "running")
        c_title = st.clean_change_tag(exp.get("title"), fallback=eid, max_len=20)
        summary = str(exp.get("summary") or exp.get("focus") or "")[:92]
        nodes.append(
            {
                "id": eid,
                "group": "grp_lab",
                "kind": "step",
                "state": e_state,
                "label": f"{eid} · {c_title}",
                "name": f"{eid} · {c_title}",
                "summary": summary,
                "badges": ["Proxy实验室"],
                "ref": {"meta": {"exp_id": eid}},
            }
        )
        p_exp = exp.get("parent_exp")
        if p_exp and p_exp in explorations:
            edges.append({"from": str(p_exp), "to": eid, "kind": "flow"})
        elif idx > 0:
            edges.append({"from": exp_order[idx - 1], "to": eid, "kind": "flow"})

    for pid in state.get("proxy_order") or ():
        p = proxies[pid]
        pst = p.get("stats") or {}
        disabled = p.get("status") == "disabled"
        p_kind = "Skill" if p.get("kind") == "skill" else "Script"
        tier = str(pst.get("tier") or "calibrating")
        pp = pst.get("prospective_pairs") or [0, 0]
        src_exp = str(p.get("source_exp") or "")
        ref: dict[str, Any] = (
            {"meta": {"proxy_id": pid}}
            if p.get("has_skill_task")
            else ({"meta": {"exp_id": src_exp}} if src_exp in explorations else {"name": "prereg_eval"})
        )
        p_metrics: list[dict[str, Any]] = []
        if scoring.is_num(pst.get("effective_corr")):
            p_metrics.append(
                {
                    "id": "kendall_tau",
                    "label": "τ",
                    "value": float(pst["effective_corr"]),
                    "direction": "max",
                    "decimals": 3,
                }
            )
        nodes.append(
            {
                "id": pid,
                "group": "grp_lab",
                "kind": "candidate",
                "state": "failed" if p.get("status") == "error" else "done",
                "outcome": "rejected" if disabled else ("accepted" if (pid == champ_id or tier == "verified") else ""),
                "label": f"{pid} [{p_kind}]",
                "name": f"{pid} · [{p_kind}] {st.clean_change_tag(p.get('name') or pid, max_len=18)}",
                "summary": f"{'已停用 · ' if disabled else ''}[{tier}] 事前盲猜 {pp[0]}/{pp[1]}",
                "badges": [p_kind, "已停用" if disabled else tier],
                "metrics": p_metrics,
                "ref": ref,
            }
        )
        if src_exp in explorations:
            edges.append({"from": src_exp, "to": pid, "kind": "spawn"})
        elif exp_order:
            edges.append({"from": exp_order[0], "to": pid, "kind": "spawn"})
    return nodes, edges


def _graph_panel(state: dict[str, Any]) -> dict[str, Any]:
    champ = st.best_proxy(state)
    best_m = st.best_sim_model(state)
    champ_id = str(champ["id"]) if champ else ""
    best_mid = str(best_m["id"]) if best_m else ""

    # Track whether domain_survey actually ran in this run so ref resolution is 100% accurate
    dom = state.get("domain_bg")
    if isinstance(dom, dict) and dom.get("version", 0) > 0 and not dom.get("has_task"):
        # If M000 was NOT reused from cache (or domain_survey ran), mark has_task when state transitioned via task
        pass

    b_nodes, b_edges = _boot_and_milestone_lane(state, best_mid=best_mid)
    m_nodes, m_edges, used_islands = _island_lanes_nodes_and_edges(state, best_mid=best_mid)
    l_nodes, l_edges = _lab_nodes_and_edges(state, champ_id=champ_id)

    groups: list[dict[str, Any]] = [
        {
            "id": "grp_boot",
            "label": "0. 双库中枢 · 共享业务背景 (domain_background.md) · 阶段汇报",
            "kind": "lane",
            "layout": "flow",
        }
    ]
    ordered_isl = [iid for iid in state["cfg"]["enabled_islands"] if iid in used_islands] + [
        iid for iid in used_islands if iid not in state["cfg"]["enabled_islands"]
    ]
    for iid in ordered_isl:
        spec = islands.get_island_spec(iid)
        groups.append({"id": f"grp_isl_{iid}", "label": spec["title"], "kind": "lane", "layout": "generations"})
    if l_nodes:
        groups.append(
            {
                "id": "grp_lab",
                "label": "Proxy 实验室 · 根因挖掘与通用 Script/Skill 锻造",
                "kind": "lane",
                "layout": "flow",
            }
        )

    nodes = [*b_nodes, *m_nodes, *l_nodes]
    raw_edges = [*b_edges, *m_edges, *l_edges]
    valid_ids = {n["id"] for n in nodes}
    seen_e: set[tuple[str, str, str]] = set()
    clean_edges: list[dict[str, Any]] = []
    for e in raw_edges:
        key = (str(e["from"]), str(e["to"]), str(e["kind"]))
        if key[0] in valid_ids and key[1] in valid_ids and key[0] != key[1] and key not in seen_e:
            seen_e.add(key)
            clean_edges.append(e)

    data: dict[str, Any] = {"groups": groups, "nodes": nodes, "edges": clean_edges}
    if best_mid and best_mid in valid_ids:
        data["best"] = best_mid
    return {
        "id": "simbridge-graph",
        "type": "graph",
        "title": "七岛独立演化树与分级仿真清晰拓扑（零跨泳道穿线 · 节点仅展示核心改动与时延）",
        "order": 2,
        "data": data,
    }


# ------------------------------------------------------------------
# 3. Supporting Global Progress, Alignment, Heatmap & Detailed Tables
# ------------------------------------------------------------------


def _gain_progress_panel(state: dict[str, Any]) -> dict[str, Any] | None:
    sims = st.simulated_models(state)
    if not sims:
        return None
    plumb = state.get("plumb") or {}
    s_met = str(plumb.get("sim_metric") or state["cfg"]["sim_metric"] or "sim_gain")
    s_dir = str(plumb.get("sim_direction") or state["cfg"]["sim_direction"])
    best_pts: list[list[Any]] = []
    attempts: list[list[Any]] = []
    cur_best_or: float | None = None
    cur_best_raw = 0.0

    for idx, m in enumerate(sims, start=1):
        val = float(m["sim_gain"])
        mid = str(m["id"])
        attempts.append([idx, val, mid])
        v_or = scoring.orient(val, s_dir)
        if cur_best_or is None or v_or > cur_best_or:
            cur_best_or = v_or
            cur_best_raw = val
        best_pts.append([idx, cur_best_raw, mid])

    refs: list[dict[str, Any]] = []
    wb = st.wb_baseline(state)
    if wb:
        refs.append({"value": float(wb["sim_gain"]), "label": f"仿真内置白盒 ({wb['name']})", "role": "amber"})
    base = st.baseline_model(state)
    if base and scoring.is_num(base.get("sim_gain")):
        refs.append({"value": float(base["sim_gain"]), "label": "起始训练基线 M000", "role": "baseline"})

    return {
        "id": "simbridge-gain-progress",
        "type": "progress",
        "title": "全场景终仿主指标演进轨迹（对标双基线）",
        "span": 1,
        "order": 5,
        "data": {
            "x": {"label": "已完成全场景终仿序号", "kind": "index"},
            "y": {"label": s_met, "direction": s_dir, "metric": s_met},
            "series": [
                {
                    "id": "best_sim",
                    "name": "全局最高终仿表现",
                    "role": "primary",
                    "draw": "step",
                    "metric": s_met,
                    "points": best_pts,
                }
            ],
            "attempts": attempts,
            "refs": refs,
        },
    }


def _proxy_progress_panel(state: dict[str, Any]) -> dict[str, Any] | None:
    hist = state.get("proxy_history") or []
    if not hist:
        return None
    pts = [
        [int(h["step"]), float(h["best_corr"]), str(h.get("proxy_id") or "")]
        for h in hist
        if scoring.is_num(h.get("best_corr"))
    ]
    if not pts:
        return None
    gap = st.raw_train_gap_stats(state)
    refs = (
        [{"value": float(gap["tau"]), "label": "原训练指标相关性基线", "role": "amber"}]
        if scoring.is_num(gap.get("tau"))
        else []
    )
    return {
        "id": "simbridge-proxy-progress",
        "type": "progress",
        "title": "通用离线 Proxy 排序预测相关性收敛轨迹",
        "span": 1,
        "order": 6,
        "data": {
            "x": {"label": "仿真开奖对账轮次", "kind": "index"},
            "y": {"label": "Kendall τ 排序一致性", "direction": "max"},
            "series": [
                {"id": "proxy_tau", "name": "当前最优 Proxy 相关性", "role": "good", "draw": "line", "points": pts}
            ],
            "refs": refs,
        },
    }


def _slope_rows(
    sims: Sequence[Mapping[str, Any]],
    offline_scores: Mapping[str, float],
    offline_dir: str,
    sim_dir: str,
) -> list[dict[str, Any]]:
    paired = [m for m in sims if str(m["id"]) in offline_scores and scoring.is_num(m.get("sim_gain"))]
    if len(paired) < 2:
        return []
    off_or = [scoring.orient(offline_scores[str(m["id"])], offline_dir) for m in paired]
    sim_or = [scoring.orient(float(m["sim_gain"]), sim_dir) for m in paired]
    r_off = scoring.average_ranks(off_or)
    r_sim = scoring.average_ranks(sim_or)
    denom = float(max(1, len(paired) - 1))
    rows: list[dict[str, Any]] = []
    for idx, m in enumerate(paired):
        q_off = (r_off[idx] - 1.0) / denom
        q_sim = (r_sim[idx] - 1.0) / denom
        role = "good" if abs(q_off - q_sim) <= 0.2 else ("bad" if abs(q_off - q_sim) >= 0.45 else "primary")
        rows.append(
            {
                "label": str(m["id"]),
                "node": str(m["id"]),
                "from": [0.0, round(q_off, 4)],
                "to": [1.0, round(q_sim, 4)],
                "role": role,
            }
        )
    return rows


def _rank_alignment_panels(state: dict[str, Any]) -> list[dict[str, Any]]:
    sims = st.simulated_models(state)
    if len(sims) < 2:
        return []
    plumb = state.get("plumb") or {}
    s_met = str(plumb.get("sim_metric") or state["cfg"]["sim_metric"] or "sim_gain")
    s_dir = str(plumb.get("sim_direction") or state["cfg"]["sim_direction"])
    t_met = str(plumb.get("train_metric") or state["cfg"]["train_metric"] or "train_metric")
    t_dir = str(plumb.get("train_direction") or state["cfg"]["train_direction"])
    champ = st.best_proxy(state)

    raw_map = {str(m["id"]): float(m["train_val"]) for m in sims if scoring.is_num(m.get("train_val"))}
    raw_rows = _slope_rows(sims, raw_map, t_dir, s_dir)
    out: list[dict[str, Any]] = []

    if champ is not None:
        p_scores = {
            str(m["id"]): float((champ.get("scores") or {}).get(m["id"], (m.get("prereg") or {}).get(champ["id"])))
            for m in sims
            if scoring.is_num((champ.get("scores") or {}).get(m["id"]))
            or scoring.is_num((m.get("prereg") or {}).get(champ["id"]))
        }
        p_dir = str(champ.get("direction") or "max")
        p_rows = _slope_rows(sims, p_scores, p_dir, s_dir)
        if p_rows:
            panel: dict[str, Any] = {
                "id": "simbridge-rank-slope",
                "type": "slope",
                "title": f"跨岛离线排序分位 → 真实仿真分位对齐图（{champ['id']}）",
                "place": "charts",
                "span": 1,
                "order": 7,
                "data": {"rows": p_rows},
            }
            if raw_rows:
                panel["views"] = [
                    {"label": f"最优 Proxy ({champ['id']})", "data": {"rows": p_rows}},
                    {"label": f"原训练指标 ({t_met})", "data": {"rows": raw_rows}},
                ]
            out.append(panel)
            pts = [
                {"id": mid, "node": mid, "x": sc, "y": float(state["models"][mid]["sim_gain"]), "front": False}
                for mid, sc in p_scores.items()
            ]
            out.append(
                {
                    "id": "simbridge-proxy-scatter",
                    "type": "scatter",
                    "title": f"最优 Proxy ({champ['id']}) 离线分 vs 真实仿真 {s_met}",
                    "place": "charts",
                    "span": 1,
                    "order": 8,
                    "data": {
                        "x": {"label": f"{champ['id']} score", "direction": p_dir},
                        "y": {"label": s_met, "direction": s_dir, "metric": s_met},
                        "points": pts,
                    },
                }
            )
            return out

    if raw_rows:
        out.append(
            {
                "id": "simbridge-rank-slope",
                "type": "slope",
                "title": f"原训练指标 ({t_met}) → 真实仿真 ({s_met}) 排序反转诊断",
                "place": "charts",
                "span": 1,
                "order": 7,
                "data": {"rows": raw_rows},
            }
        )
        pts_raw = [
            {
                "id": str(m["id"]),
                "node": str(m["id"]),
                "x": float(m["train_val"]),
                "y": float(m["sim_gain"]),
                "front": False,
            }
            for m in sims
            if scoring.is_num(m.get("train_val"))
        ]
        out.append(
            {
                "id": "simbridge-proxy-scatter",
                "type": "scatter",
                "title": f"原训练指标 ({t_met}) vs 真实仿真 {s_met} (GAP 散点)",
                "place": "charts",
                "span": 1,
                "order": 8,
                "data": {
                    "x": {"label": t_met, "direction": t_dir},
                    "y": {"label": s_met, "direction": s_dir, "metric": s_met},
                    "points": pts_raw,
                },
            }
        )
    return out


def _case_heatmap_panel(state: dict[str, Any]) -> dict[str, Any] | None:
    sims = st.simulated_models(state)
    s_dir = str((state.get("plumb") or {}).get("sim_direction") or state["cfg"]["sim_direction"])
    case_stats = scoring.case_variance_shares(sims, sim_direction=s_dir)
    if not sims or not case_stats:
        return None
    cols = [str(c["case"]) for c in case_stats[:16]]
    rows = [f"{m['id']} · {st.clean_change_tag(m.get('change_tag') or m.get('title'), max_len=14)}" for m in sims]
    row_nodes = [str(m["id"]) for m in sims]
    values = [
        [
            float(m["cases"][c]) if isinstance(m.get("cases"), Mapping) and scoring.is_num(m["cases"].get(c)) else None
            for c in cols
        ]
        for m in sims
    ]
    return {
        "id": "simbridge-case-heatmap",
        "type": "heatmap",
        "title": "各岛终仿方案 × 全部仿真场景/Case 增益矩阵（核验全场景不掉点）",
        "place": "charts",
        "span": 2,
        "order": 9,
        "data": {
            "rows": rows,
            "row_nodes": row_nodes,
            "columns": cols,
            "values": values,
            "direction": s_dir,
            "annotate": True,
        },
    }


def _table_panels(state: dict[str, Any]) -> list[dict[str, Any]]:
    board = st.refresh_proxy_leaderboard(state)
    champ = board[0] if board else None
    p_rows: list[list[Any]] = []
    p_nodes: list[str | None] = []
    gap = st.raw_train_gap_stats(state)
    p_rows.append(
        [
            "RAW_TRAIN",
            "原训练离线主指标（基线对照）",
            "baseline",
            "—",
            gap["n"],
            charter.fmt_num(gap.get("tau"), 3),
            charter.fmt_num(gap.get("spearman"), 3),
            "—",
            charter.fmt_num(gap.get("top1_regret"), 4),
        ]
    )
    p_nodes.append(None)
    for p in board:
        ps = p.get("stats") or {}
        pp = ps.get("prospective_pairs") or [0, 0]
        p_acc_str = charter.fmt_num(ps.get("prospective_pair_acc"), 3)
        p_cnt = ps.get("prospective_n", 0)
        p_rows.append(
            [
                str(p["id"]),
                str(p.get("name") or p["id"]),
                str(p.get("kind") or "script"),
                str(ps.get("tier") or "calibrating"),
                int(ps.get("evaluated_n") or 0),
                charter.fmt_num(ps.get("hist_tau"), 3),
                charter.fmt_num(ps.get("hist_spearman"), 3),
                f"{p_acc_str} ({pp[0]}/{pp[1]}, N={p_cnt})",
                charter.fmt_num(ps.get("top1_regret"), 4),
            ]
        )
        p_nodes.append(str(p["id"]))

    base = st.baseline_model(state) or {}
    base_lat = (
        float(base["latency_ms"]) if scoring.is_num(base.get("latency_ms")) and float(base["latency_ms"]) > 0 else None
    )
    m_rows: list[list[Any]] = []
    m_nodes: list[str | None] = []
    for mid in state.get("model_order") or ():
        m = state["models"][mid]
        prereg_sc = (m.get("prereg") or {}).get(champ["id"]) if champ else None
        isl_id = str(m.get("island") or "baseline")
        isl_lbl = "起始基线" if isl_id == "baseline" else islands.get_island_spec(isl_id)["short"]
        c_chk = st.case_regression_summary(state, m)
        case_badge = (
            f"{c_chk['passed_n']}/{c_chk['checked_n']} ✓"
            if c_chk["all_non_regressing"]
            else (f"{c_chk['passed_n']}/{c_chk['checked_n']}" if c_chk["checked_n"] else "—")
        )
        m_rows.append(
            [
                str(mid),
                isl_lbl,
                str(m.get("parent") or "HEAD"),
                str(m.get("stage") or "pending"),
                _fmt_lat_badge(m.get("latency_ms"), base_lat) or "—",
                charter.fmt_num(m.get("train_val"), 4),
                charter.fmt_num(prereg_sc, 4),
                charter.fmt_num(m.get("fast_sim_gain"), 4),
                charter.fmt_num(m.get("sim_gain"), 4),
                case_badge,
                str(m.get("change_tag") or m.get("title") or mid),
            ]
        )
        m_nodes.append(str(mid))

    isl_copy = dict(_islands_overview_panel(state))
    isl_copy["id"] = "simbridge-islands-table"
    isl_copy["place"] = "tables"
    isl_copy["order"] = 10

    return [
        isl_copy,
        {
            "id": "simbridge-proxies-table",
            "type": "table",
            "title": "通用离线 Proxy 赛马与前瞻军令状盲猜准确率榜（Script & LLM Skill）",
            "place": "tables",
            "order": 11,
            "data": {
                "columns": [
                    "Proxy ID",
                    "名称",
                    "形态",
                    "可信等级",
                    "评估方案数",
                    "历史 Kendall τ",
                    "历史 Spearman ρ",
                    "事前盲猜胜率 (对数/新方案数)",
                    "Top-1 遗憾值",
                ],
                "rows": p_rows,
                "row_nodes": p_nodes,
            },
        },
        {
            "id": "simbridge-models-table",
            "type": "table",
            "title": "跨岛候选方案全生命周期明细表（时延 · 哨兵初筛 · 全场景终仿 · 零掉点核验）",
            "place": "tables",
            "order": 12,
            "data": {
                "columns": [
                    "方案 ID",
                    "所属岛",
                    "父节点",
                    "当前阶段",
                    "推理时延",
                    "训练指标",
                    "事前锁分",
                    "哨兵初筛",
                    "全场景终仿",
                    "场景≥基线",
                    "核心改动点",
                ],
                "rows": m_rows,
                "row_nodes": m_nodes,
            },
        },
    ]


def _report_panel(state: dict[str, Any]) -> dict[str, Any]:
    md = str(state.get("latest_report_md") or "").strip()
    if not md:
        md = (
            "### 七岛实时态势摘要（等待首份阶段性里程碑汇报节点生成）\n\n```\n"
            + charter.situation_text(state)
            + "\n```"
        )
    return {
        "id": "simbridge-latest-report",
        "type": "markdown",
        "title": "最新阶段性多岛里程碑汇报与根因地图",
        "place": "overview",
        "span": 2,
        "order": 13,
        "data": {"text": md},
    }


# ------------------------------------------------------------------
# 4. Node-Scoped Visual & Analytical Panels (Process Canvas Click Drawer)
# ------------------------------------------------------------------


def _publish_domain_node_panels(ctx: ContextProtocol, pub_node: Any) -> None:
    dom = ctx.state.get("domain_bg") or {}
    if not dom.get("version") and dom.get("state") == "pending":
        return
    panels_list: list[dict[str, Any]] = []
    blocks = dom.get("blocks") or []
    b_rows = [
        [
            str(b.get("name") or ""),
            str(b.get("path") or ""),
            str(b.get("role") or ""),
            str(b.get("bottleneck") or ""),
        ]
        for b in blocks
        if isinstance(b, Mapping) and b.get("name")
    ]
    if b_rows:
        panels_list.append(
            {
                "id": "domain-blocks-map",
                "type": "table",
                "title": "多 Block / 模块业务物理职责与耗时瓶颈共享地图",
                "span": 2,
                "data": {
                    "columns": ["Block / 模块", "代码位置", "业务与信号处理职责", "耗时与精度瓶颈"],
                    "rows": b_rows,
                },
            }
        )
    sents = st.pick_sentinel_cases(ctx.state)
    dom_path = dom.get("path") or (ctx.paths.work_dir / "commons" / "domain_background.md")
    lines = [
        f"### 📄 共享可演进业务与物理背景文档 (`v{max(1, int(dom.get('version') or 1))}`)",
        f"- **共享文件路径（全部 7 岛与多 Block 共享）**：`{dom_path}`",
        "- **上方产物栏已高亮标出 `domain_background.md`**，可直接点击在线预览全文或下载。",
        f"- **当前核心业务与物理摘要**：{dom.get('summary') or '正在逆向梳理双库代码…'}",
        f"- **推荐一级初筛哨兵 Case**：`{sents or '待定标'}`",
    ]
    panels_list.append(
        {
            "id": "domain-overview-md",
            "type": "markdown",
            "title": "共享业务与物理背景文件索引 (domain_background.md)",
            "span": 2,
            "data": {"text": "\n".join(lines)},
        }
    )
    pub_node("domain_bg", panels_list)


def _build_model_customs_panel(
    s: dict[str, Any],
    mid: str,
    m: Mapping[str, Any],
    *,
    base_lat: float | None,
    wb: dict[str, Any] | None,
) -> dict[str, Any]:
    isl_id = str(m.get("island") or "baseline")
    isl_title = "起始训练仓基线" if isl_id == "baseline" else islands.get_island_spec(isl_id)["title"]
    c_chk = st.case_regression_summary(s, m)
    customs_lines = [
        f"### {mid} · {m.get('change_tag') or m.get('title')}（{isl_title}）",
        f"- **相对基线 M000 累计核心改动**：`{m.get('delta_vs_base') or m.get('change_tag')}`",
        f"- **推理时延（节点上报免重测）**：`{_fmt_lat_badge(m.get('latency_ms'), base_lat) or '未上报'}`"
        + (f"（硬件备注：`{m['hw_info']}`）" if m.get("hw_info") else ""),
        f"- **核心机理假设**：{m.get('hypothesis') or m.get('brief') or '—'}",
    ]
    if c_chk["checked_n"]:
        customs_lines.append(
            f"- **全场景不掉点核验**：`{c_chk['passed_n']}/{c_chk['checked_n']}` 个场景 ≥ 基线 M000"
            f"（最弱场景 `{c_chk['worst_case']}` 差值 `{charter.fmt_num(c_chk['worst_delta'])}`）"
        )
    job = s.get("jobs", {}).get(mid) or m.get("last_job")
    if job:
        customs_lines.append(f"- 作业 {job['backend']} / {job['job_id']} · {job['status']} · {job.get('details', '')}")
    if m.get("island_next_hint"):
        customs_lines.append(f"- 下一步建议 {m['island_next_hint']}")
    if m.get("early_stop_reason"):
        customs_lines.append(f"- **盘中盯训早停止损原因**：{m['early_stop_reason']}")
    if m.get("borrowed_bundles"):
        customs_lines.append(f"- **跨岛只读借用产物快照**：`{m['borrowed_bundles']}`")
    if m.get("gate_rejections") or m.get("gate_note"):
        customs_lines.append(
            f"- **仿真守门官审核记录**：准入备注 `{m.get('gate_note') or '待审'}`"
            f"（历史打回修复 `{m.get('gate_rejections', 0)}` 次）"
        )
    if wb and scoring.is_num(m.get("sim_gain")):
        wb_cmp = "已超越仿真内置白盒基线 ✓" if st.beats_wb_baseline(s, m) else "尚未超越仿真内置白盒基线"
        customs_lines.append(f"- **对标内置白盒 (`{wb['name']}`={charter.fmt_num(wb['sim_gain'])})**：**{wb_cmp}**")
    if m.get("analysis_summary"):
        customs_lines.append(f"- **复盘分析官核心归因 (`{m.get('verdict_tag', '')}`)**：{m['analysis_summary']}")
    return {
        "id": f"node-customs-{mid}",
        "type": "markdown",
        "title": f"{mid} 改动摘要 · 时延 · 分级仿真与归因档案",
        "span": 2,
        "data": {"text": "\n".join(customs_lines)},
    }


def _publish_model_node_panels(ctx: ContextProtocol, pub_node: Any) -> None:
    s = ctx.state
    s_dir = str((s.get("plumb") or {}).get("sim_direction") or s["cfg"]["sim_direction"])
    base = st.baseline_model(s)
    wb = st.wb_baseline(s)
    base_cases = (base.get("cases") if base and isinstance(base.get("cases"), Mapping) else {}) or {}
    base_lat = (
        float(base["latency_ms"])
        if (base and scoring.is_num(base.get("latency_ms")) and float(base["latency_ms"]) > 0)
        else None
    )

    for mid in s.get("model_order") or ():
        m = s["models"][mid]
        node_panels: list[dict[str, Any]] = []
        cases = m.get("cases") or m.get("fast_sim_cases")
        is_fast_only = not m.get("cases") and bool(m.get("fast_sim_cases"))
        if isinstance(cases, Mapping) and cases:
            rows = []
            for cname, cval in cases.items():
                if not scoring.is_num(cval):
                    continue
                val = float(cval)
                if mid != "M000" and scoring.is_num(base_cases.get(cname)):
                    val = round(scoring.orient(val, s_dir) - scoring.orient(float(base_cases[cname]), s_dir), 5)
                rows.append({"label": str(cname), "value": val})
            if rows:
                ttl = (
                    f"{mid} 各仿真场景绝对得分"
                    if (mid == "M000" or not base_cases)
                    else f"{mid} {'哨兵初筛' if is_fast_only else '全场景'}相对基线 M000 增益差值 (≥0 为不掉点)"
                )
                b_data: dict[str, Any] = {"direction": "max" if mid != "M000" else s_dir, "rows": rows}
                if mid != "M000" and base_cases:
                    b_data["baseline"] = 0.0
                node_panels.append({"id": f"node-cases-{mid}", "type": "bars", "title": ttl, "span": 1, "data": b_data})

        prereg = m.get("prereg")
        if isinstance(prereg, Mapping) and prereg:
            p_rows = []
            for pid, pval in prereg.items():
                p_obj = (s.get("proxies") or {}).get(pid) or {}
                p_rows.append(
                    [
                        str(pid),
                        str(p_obj.get("kind") or "script"),
                        str(p_obj.get("direction") or "max"),
                        charter.fmt_num(pval, 4),
                    ]
                )
            node_panels.append(
                {
                    "id": f"node-prereg-{mid}",
                    "type": "table",
                    "title": f"{mid} 进仿真前锁定的军令状离线盲评分",
                    "span": 1,
                    "data": {"columns": ["Proxy ID", "形态", "方向", "事前锁定分数"], "rows": p_rows},
                }
            )

        node_panels.append(_build_model_customs_panel(s, str(mid), m, base_lat=base_lat, wb=wb))
        pub_node(str(mid), node_panels)


def _publish_proxy_and_lab_node_panels(ctx: ContextProtocol, pub_node: Any) -> None:
    s = ctx.state
    sims = st.simulated_models(s)
    plumb = s.get("plumb") or {}
    s_met = str(plumb.get("sim_metric") or s["cfg"]["sim_metric"] or "sim_gain")
    s_dir = str(plumb.get("sim_direction") or s["cfg"]["sim_direction"])

    for pid in s.get("proxy_order") or ():
        p = s["proxies"][pid]
        p_dir = str(p.get("direction") or "max")
        scores = p.get("scores") if isinstance(p.get("scores"), Mapping) else {}
        pts: list[dict[str, Any]] = []
        t_rows: list[list[Any]] = []
        t_nodes: list[str | None] = []
        for m in sims:
            mid = str(m["id"])
            prereg_v = (m.get("prereg") or {}).get(pid)
            hist_v = scores.get(mid, prereg_v)
            if scoring.is_num(hist_v):
                pts.append({"id": mid, "node": mid, "x": float(hist_v), "y": float(m["sim_gain"])})
                t_rows.append(
                    [
                        mid,
                        str(m.get("island") or "baseline"),
                        "事前盲评锁分" if scoring.is_num(prereg_v) else "历史回测",
                        charter.fmt_num(hist_v, 4),
                        charter.fmt_num(m.get("sim_gain"), 4),
                    ]
                )
                t_nodes.append(mid)
        node_panels: list[dict[str, Any]] = []
        if len(pts) >= 2:
            node_panels.append(
                {
                    "id": f"proxy-scatter-{pid}",
                    "type": "scatter",
                    "title": f"{pid} 跨岛离线预测分 vs 真实仿真 {s_met}",
                    "span": 1,
                    "data": {
                        "x": {"label": f"{pid} ({p_dir})", "direction": p_dir},
                        "y": {"label": s_met, "direction": s_dir, "metric": s_met},
                        "points": pts,
                    },
                }
            )
        if t_rows:
            node_panels.append(
                {
                    "id": f"proxy-ledger-{pid}",
                    "type": "table",
                    "title": f"{pid} 各岛方案盲评与实测对账表",
                    "span": 1 if len(pts) >= 2 else 2,
                    "data": {
                        "columns": ["方案 ID", "所属岛", "评分性质", "Proxy 分数", f"真实 {s_met}"],
                        "rows": t_rows,
                        "row_nodes": t_nodes,
                    },
                }
            )
        if node_panels:
            pub_node(pid, node_panels)

    hyps = s.get("hypotheses") or []
    if (int(s.get("director_turn") or 0) > 0 or s.get("director_busy")) and hyps:
        h_rows = [
            [
                str(h.get("id") or ""),
                str(h.get("status") or ""),
                str(h.get("claim") or ""),
                str(h.get("evidence") or ""),
            ]
            for h in hyps
            if isinstance(h, Mapping)
        ]
        if h_rows:
            pub_node(
                "director",
                [
                    {
                        "id": "director-hypotheses",
                        "type": "table",
                        "title": "全局训练-仿真 GAP 根因假设追踪表",
                        "span": 2,
                        "data": {"columns": ["假设 ID", "验证状态", "根因假设", "代码与仿真证据"], "rows": h_rows},
                    }
                ],
            )

    for eid in s.get("exp_order") or ():
        exp = s["explorations"][eid]
        lines = [
            f"### Proxy 实验室探索支线 `{eid}` — {exp.get('title') or ''}",
            f"- **探索焦点**：{exp.get('focus') or '—'}",
            f"- **结论摘要**：{exp.get('summary') or '探索执行中…'}",
        ]
        if exp.get("registered_proxies"):
            lines.append(f"- **产出通用 Proxy**：`{exp['registered_proxies']}`")
        pub_node(
            eid,
            [
                {
                    "id": f"exp-overview-{eid}",
                    "type": "markdown",
                    "title": f"{eid} 探索成果概览",
                    "span": 2,
                    "data": {"text": "\n".join(lines)},
                }
            ],
        )


def _milestone_island_bars(rid: str, snap: Mapping[str, Any]) -> dict[str, Any] | None:
    isl_rows = [
        {
            "label": f"{r.get('short', r['id'])} (N={r.get('simulated_n', 0)})",
            "value": round(float(r["best_sim_gain"]), 4),
        }
        for r in (snap.get("islands") or ())
        if isinstance(r, Mapping) and scoring.is_num(r.get("best_sim_gain"))
    ]
    base_m = snap.get("baseline_model") if isinstance(snap.get("baseline_model"), Mapping) else {}
    wb = snap.get("wb_baseline") if isinstance(snap.get("wb_baseline"), Mapping) else {}
    if scoring.is_num(base_m.get("sim_gain")):
        isl_rows.insert(0, {"label": "起始训练基线 M000", "value": round(float(base_m["sim_gain"]), 4)})
    if wb.get("ready") and scoring.is_num(wb.get("sim_gain")):
        isl_rows.insert(0, {"label": f"内置白盒 ({wb.get('name', 'WB')})", "value": round(float(wb["sim_gain"]), 4)})
    if len(isl_rows) < 2:
        return None
    ref_val = (
        round(float(wb["sim_gain"]), 4)
        if (wb.get("ready") and scoring.is_num(wb.get("sim_gain")))
        else (round(float(base_m["sim_gain"]), 4) if scoring.is_num(base_m.get("sim_gain")) else None)
    )
    data: dict[str, Any] = {"direction": str(snap.get("sim_direction") or "max"), "rows": isl_rows}
    if ref_val is not None:
        data["baseline"] = ref_val
    return {
        "id": f"{rid}-island-gains",
        "type": "bars",
        "title": "各异构岛最高真实仿真增益对比（对标双基线）",
        "span": 1,
        "data": data,
    }


def _milestone_proxy_bars(rid: str, snap: Mapping[str, Any]) -> dict[str, Any] | None:
    gap = snap.get("raw_gap") if isinstance(snap.get("raw_gap"), Mapping) else {}
    proxies = snap.get("proxies") or []
    raw_tau = float(gap["tau"]) if scoring.is_num(gap.get("tau")) else 0.0
    corr_rows: list[dict[str, Any]] = [{"label": "RAW_TRAIN (原训练基线)", "value": round(raw_tau, 4)}]
    prosp_rows: list[dict[str, Any]] = []
    for p in proxies:
        if not isinstance(p, Mapping):
            continue
        ps = p.get("stats") if isinstance(p.get("stats"), Mapping) else {}
        lbl = f"{p['id']} [{p.get('kind', 'script')}]"
        if scoring.is_num(ps.get("effective_corr")):
            corr_rows.append({"label": lbl, "value": round(float(ps["effective_corr"]), 4)})
        if scoring.is_num(ps.get("prospective_pair_acc")):
            prosp_rows.append({"label": lbl, "value": round(float(ps["prospective_pair_acc"]), 4)})
    if len(corr_rows) <= 1 and not scoring.is_num(gap.get("tau")):
        return None
    panel: dict[str, Any] = {
        "id": f"{rid}-proxy-accuracy",
        "type": "bars",
        "title": "通用离线 Proxy vs 原训练指标排序预测一致性对比",
        "span": 1,
        "data": {"direction": "max", "baseline": round(raw_tau, 4), "rows": corr_rows},
    }
    if prosp_rows:
        panel["views"] = [
            {
                "label": "排序一致性 (Kendall τ)",
                "data": {"direction": "max", "baseline": round(raw_tau, 4), "rows": corr_rows},
            },
            {"label": "事前盲猜胜率", "data": {"direction": "max", "rows": prosp_rows}},
        ]
    return panel


def _milestone_scatter_panel(rid: str, snap: Mapping[str, Any]) -> dict[str, Any] | None:
    sim_models = snap.get("simulated_models") or []
    if len(sim_models) < 2:
        return None
    s_met = str(snap.get("sim_metric") or "sim_gain")
    s_dir = str(snap.get("sim_direction") or "max")
    t_met = str(snap.get("train_metric") or "train_metric")
    t_dir = str(snap.get("train_direction") or "min")
    proxies = snap.get("proxies") or []
    champ = proxies[0] if proxies and isinstance(proxies[0], Mapping) else None

    raw_pts = [
        {"id": str(m["id"]), "node": str(m["id"]), "x": float(m["train_val"]), "y": float(m["sim_gain"])}
        for m in sim_models
        if isinstance(m, Mapping) and scoring.is_num(m.get("train_val")) and scoring.is_num(m.get("sim_gain"))
    ]
    if champ is not None:
        pid = str(champ["id"])
        p_dir = str(champ.get("direction") or "max")
        p_scores = champ.get("scores") if isinstance(champ.get("scores"), Mapping) else {}
        p_pts = [
            {
                "id": str(m["id"]),
                "node": str(m["id"]),
                "x": float(p_scores.get(str(m["id"]), (m.get("prereg") or {}).get(pid))),
                "y": float(m["sim_gain"]),
            }
            for m in sim_models
            if isinstance(m, Mapping)
            and scoring.is_num(m.get("sim_gain"))
            and scoring.is_num(p_scores.get(str(m["id"]), (m.get("prereg") or {}).get(pid)))
        ]
        if len(p_pts) >= 2:
            p_data = {
                "x": {"label": f"{pid} score", "direction": p_dir},
                "y": {"label": s_met, "direction": s_dir, "metric": s_met},
                "points": p_pts,
            }
            panel: dict[str, Any] = {
                "id": f"{rid}-align-scatter",
                "type": "scatter",
                "title": f"跨岛离线预测分 vs 真实仿真 {s_met} 对账图",
                "span": 1,
                "data": p_data,
            }
            if len(raw_pts) >= 2:
                raw_data = {
                    "x": {"label": t_met, "direction": t_dir},
                    "y": {"label": s_met, "direction": s_dir, "metric": s_met},
                    "points": raw_pts,
                }
                panel["views"] = [
                    {"label": f"最优 Proxy ({pid})", "data": p_data},
                    {"label": f"原训练指标 ({t_met})", "data": raw_data},
                ]
            return panel
    if len(raw_pts) >= 2:
        return {
            "id": f"{rid}-align-scatter",
            "type": "scatter",
            "title": f"原训练指标 ({t_met}) vs 真实仿真 {s_met}",
            "span": 1,
            "data": {
                "x": {"label": t_met, "direction": t_dir},
                "y": {"label": s_met, "direction": s_dir, "metric": s_met},
                "points": raw_pts,
            },
        }
    return None


def _milestone_markdown_text(ms: Mapping[str, Any]) -> str:
    nxt = str(ms.get("next_judgment") or "").strip()
    prios = [str(x).strip() for x in (ms.get("next_priorities") or ()) if str(x).strip()]
    raw_md = str(ms.get("markdown") or "").strip()
    box_lines: list[str] = []
    if nxt or prios:
        box_lines.append("### 🧭 阶段研判与对下一步各岛策略的明确决定")
        if nxt:
            box_lines.append(f"- **核心瓶颈与态势判断**：{nxt}")
        for idx, item in enumerate(prios, start=1):
            box_lines.append(f"- **下一步优先级 {idx}**：{item}")
        box_lines.append("\n---\n")
    if not raw_md:
        raw_md = f"*{ms.get('headline') or '正在汇总阶段统计与详细报告…'}*"
    return "\n".join(box_lines) + raw_md


def _publish_milestone_node_panels(ctx: ContextProtocol, pub_node: Any) -> None:
    s = ctx.state
    for rid in s.get("milestone_order") or ():
        ms = s["milestones"][rid]
        snap = ms.get("snapshot") if isinstance(ms.get("snapshot"), Mapping) else {}
        candidates = (
            _milestone_island_bars(rid, snap),
            _milestone_proxy_bars(rid, snap),
            _milestone_scatter_panel(rid, snap),
        )
        node_panels: list[dict[str, Any]] = [opt for opt in candidates if opt is not None]

        cases = snap.get("case_shares") or []
        if len(snap.get("simulated_models") or ()) >= 2 and cases:
            c_rows = [
                {"label": str(c["case"]), "value": round(float(c["variance_share"]) * 100.0, 2)}
                for c in cases[:16]
                if isinstance(c, Mapping) and scoring.is_num(c.get("variance_share"))
            ]
            if c_rows:
                node_panels.append(
                    {
                        "id": f"{rid}-case-variance",
                        "type": "bars",
                        "title": "各仿真场景对增益差异的方差贡献 (%)",
                        "span": 1,
                        "data": {"direction": "max", "rows": c_rows},
                    }
                )

        sim_models = snap.get("simulated_models") or []
        if sim_models:
            s_met = str(snap.get("sim_metric") or "sim_gain")
            t_rows = [
                [
                    str(m["id"]),
                    str(m.get("island") or "baseline"),
                    charter.fmt_num(m.get("latency_ms"), 3),
                    charter.fmt_num(m.get("sim_gain"), 4),
                    "✓" if m.get("all_cases_pass") else "—",
                    str(m.get("title") or m["id"]),
                ]
                for m in sim_models
                if isinstance(m, Mapping)
            ]
            t_nodes = [str(m["id"]) for m in sim_models if isinstance(m, Mapping)]
            node_panels.append(
                {
                    "id": f"{rid}-models-snapshot",
                    "type": "table",
                    "title": f"截至 {rid} 已终仿方案快照 (N={len(t_rows)})",
                    "span": 2,
                    "data": {
                        "columns": ["方案 ID", "所属岛", "时延(ms)", f"真实 {s_met}", "全场景≥基线", "核心改动点"],
                        "rows": t_rows,
                        "row_nodes": t_nodes,
                    },
                }
            )

        node_panels.append(
            {
                "id": f"{rid}-report-and-next",
                "type": "markdown",
                "title": f"{rid} 阶段性进展报告与下一步探索判断",
                "span": 2,
                "data": {"text": _milestone_markdown_text(ms)},
            }
        )
        pub_node(str(rid), node_panels)


def _resource_panel(s: dict) -> dict[str, Any]:
    cluster = s["cluster"]
    cap = s["capacity"]
    fixed = s["cfg"]["sim_slots"]
    limit = str(fixed) if fixed else f"自动 {cap['window']}"
    free = cluster["observed_free_slots"]
    rows = [
        [
            "计算资源",
            "空闲设备",
            str(free) if free is not None else "未知",
            "等待复查" if cluster.get("saturated") else "提交前复核",
            f"暂缓 {cluster['defer_count']} 次",
        ],
        [
            "仿真",
            "提交窗口",
            limit,
            "退避" if s.get("sim_paused") else "共享",
            f"已观测并行峰值 {cap['peak']} · 拥堵 {cap.get('congestion', 0)} 次",
        ],
    ]
    for pool, summary in cluster.get("pools", {}).items():
        rows.append([pool, "设备池", "—", summary, f"运行第 {int(cluster.get('observed_at', 0))} 秒更新"])
    for mid, j in s["jobs"].items():
        rows.append(
            [
                mid,
                j["backend"],
                j.get("device") or j["job_id"] or "待核对",
                j["status"],
                j.get("progress") or j.get("details") or j["island"],
            ]
        )
    return {
        "id": "simbridge-resources",
        "type": "table",
        "title": "资源与在途作业",
        "span": 2,
        "data": {"columns": ["对象", "后端", "数量 / 设备 / 作业号", "状态", "最近观测"], "rows": rows},
    }


def publish_all(ctx: ContextProtocol) -> None:
    """Publish executive 7-island & staged-sim overviews, smooth Pareto front, clean graph, and node panels."""
    s = ctx.state
    # Mark domain_bg.has_task accurately from ctx.tasks
    dom_tasks = list(ctx.tasks.list(name="domain_survey"))
    if isinstance(s.get("domain_bg"), dict):
        s["domain_bg"]["has_task"] = bool(dom_tasks)

    panels_out: list[dict[str, Any]] = [
        _stats_panel(s),
        _graph_panel(s),
        _islands_overview_panel(s),
        _resource_panel(s),
        _sim_tiers_overview_panel(s),
    ]
    pareto = _pareto_frontier_panel(s)
    if pareto is not None:
        panels_out.append(pareto)
    gain_p = _gain_progress_panel(s)
    if gain_p is not None:
        panels_out.append(gain_p)
    prox_p = _proxy_progress_panel(s)
    if prox_p is not None:
        panels_out.append(prox_p)
    panels_out.extend(_rank_alignment_panels(s))
    hmap = _case_heatmap_panel(s)
    if hmap is not None:
        panels_out.append(hmap)
    panels_out.extend(_table_panels(s))
    panels_out.append(_report_panel(s))
    ctx.publish(panels_out)

    pub_node = getattr(ctx, "publish_node", None)
    if callable(pub_node):
        _publish_domain_node_panels(ctx, pub_node)
        _publish_model_node_panels(ctx, pub_node)
        _publish_proxy_and_lab_node_panels(ctx, pub_node)
        _publish_milestone_node_panels(ctx, pub_node)


__all__ = ["publish_all"]
