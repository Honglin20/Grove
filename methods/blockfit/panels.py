"""BlockFit panels (topology, latency trajectory, multi-rung Pareto, operator & regime diagnostics) and summaries."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

from grove.api import ContextProtocol

from . import scoring
from .selection import BAD_OUTCOMES
from .state import latency_target, needed_gain

PHASE_ZH = {
    "survey": "阶段 0 · 工程适配",
    "understand": "阶段 0 · 并行理解",
    "plan": "立项",
    "search": "搜索",
    "drain": "验收通过 · 收尾",
    "done": "完成",
}

_STAGE_INDEX: dict[str, tuple[str, int]] = {
    "propose": ("结构提案", 1),
    "check": ("契约与导出检查", 1),
    "lat": ("单 Block 测时", 2),
    "gate": ("算力前门控", 2),
    "r1": ("Rung 1 初筛", 3),
    "r2": ("Rung 2 确认", 4),
    "r2_wait": ("等待基线 R2", 4),
    "full_backlog": ("终训排队", 5),
    "full": ("全量双 seed 终训", 5),
    "closed": ("已完成", 5),
}

_RUNG_SPECS = (
    (
        "full",
        "gain_full",
        "blockfit-pareto-full",
        "终训真值帕累托前沿 (Full 2-seed)",
        "blockfit · 终训前沿",
        "终训 Full",
    ),
    (
        "r2",
        "gain2",
        "blockfit-pareto-r2",
        "二级确认帕累托前沿 (Rung 2 扫LR+双seed)",
        "blockfit · Rung2前沿",
        "二级 Rung2",
    ),
    ("r1", "gain1", "blockfit-pareto-r1", "一级初筛帕累托前沿 (Rung 1 快速短训)", "blockfit · Rung1前沿", "一级 Rung1"),
)


def _num(x: Any, digits: int = 4) -> float | None:
    return round(float(x), digits) if scoring.is_num(x) else None


def _clip(text: Any, n: int = 60) -> str:
    t = " ".join(str(text or "").split())
    return t if len(t) <= n else t[: n - 1] + "…"


def _kappa(s: Mapping[str, Any]) -> float:
    return scoring.kappa_value((s.get("calib") or {}).get("protocol") or {}, s.get("kappa_obs") or [])


def _sigma1(s: Mapping[str, Any]) -> float:
    proto = (s.get("calib") or {}).get("protocol") or {}
    return scoring.sigma_for("r1", proto)


def _points(s: Mapping[str, Any]) -> dict[str, tuple[float, float]]:
    k = _kappa(s)
    pts: dict[str, tuple[float, float]] = {}
    for cid, c in (s.get("cands") or {}).items():
        if c.get("outcome") in BAD_OUTCOMES or not scoring.is_num(c.get("latency")):
            continue
        g, _ = scoring.gain_estimate(c, k)
        if g is None:
            continue
        pts[cid] = (float(c["latency"]), float(g))
    return pts


def _rung_points(s: Mapping[str, Any], gain_field: str) -> dict[str, tuple[float, float]]:
    pts: dict[str, tuple[float, float]] = {}
    for cid, c in (s.get("cands") or {}).items():
        if c.get("outcome") in BAD_OUTCOMES or not scoring.is_num(c.get("latency")):
            continue
        gv = c.get(gain_field)
        if scoring.is_num(gv):
            pts[cid] = (float(c["latency"]), float(gv))
    return pts


def front_ids(ctx: ContextProtocol) -> list[str]:
    return scoring.pareto_ids(_points(ctx.state))


def rung_fronts(ctx: ContextProtocol) -> dict[str, list[str]]:
    return {rung_key: scoring.pareto_ids(_rung_points(ctx.state, g_field)) for rung_key, g_field, *_ in _RUNG_SPECS}


def _is_viable_cand(c: Mapping[str, Any], k: float, sig1: float) -> bool:
    """Whether a measured candidate has non-catastrophic accuracy (or is not yet accuracy-rejected)."""
    if c.get("outcome") in BAD_OUTCOMES | {"too_slow"}:
        return False
    g, _ = scoring.gain_estimate(c, k)
    return g is not None and g >= -max(sig1, 1e-6)


def best_latency_candidate(ctx: ContextProtocol) -> dict[str, Any] | None:
    """Fastest viable block (or fastest Tier A/B/C measured block before any R1 training finishes)."""
    s = ctx.state
    k, sig1 = _kappa(s), _sigma1(s)
    viable: list[Mapping[str, Any]] = []
    probed: list[Mapping[str, Any]] = []
    for c in (s.get("cands") or {}).values():
        lat = c.get("latency")
        if not scoring.is_num(lat) or float(lat) <= 0 or c.get("outcome") in BAD_OUTCOMES:
            continue
        if _is_viable_cand(c, k, sig1):
            viable.append(c)
        elif c.get("tier") in ("A", "B", "C") and c.get("outcome") is None:
            probed.append(c)
    pool = viable or probed
    if not pool:
        return None
    pick = min(pool, key=lambda c: float(c["latency"]))
    return {"id": str(pick["id"]), "latency": float(pick["latency"]), "tier": pick.get("tier"), "viable": bool(viable)}


def best_candidate(ctx: ContextProtocol) -> dict[str, Any] | None:
    s = ctx.state
    k = _kappa(s)
    best = None
    for c in (s.get("cands") or {}).values():
        if c.get("outcome") in BAD_OUTCOMES or not scoring.is_num(c.get("d")) or not scoring.is_num(c.get("latency")):
            continue
        if best is None or float(c["d"]) < float(best["d"]):
            best = c
    if best is None:
        return None
    g, src = scoring.gain_estimate(best, k)
    return {
        "id": best["id"],
        "d": best["d"],
        "latency": float(best["latency"]),
        "gain": g,
        "gain_txt": f"{g:.4g} ({src})" if g is not None else "n/a",
        "title": best.get("title"),
    }


def _gain_txt(c: Mapping[str, Any], k: float) -> str:
    g, src = scoring.gain_estimate(c, k)
    return f"{g:.4g}@{src}" if g is not None else "-"


def candidate_table_text(ctx: ContextProtocol, n: int = 30) -> str:
    s = ctx.state
    k = _kappa(s)
    header = (
        "id | lineage | parent | category | nov | biz | title | latency_ms | "
        "tier | gain | rung | step | outcome | mech | pred"
    )
    rows = [header]
    for cid in list(s.get("cand_order") or [])[-n:]:
        c = s["cands"][cid]
        rv = c.get("review") or {}
        nov = rv.get("novelty") if rv.get("novelty") is not None else "-"
        biz = "ok" if rv.get("business_fit", True) else "no"
        pred = (c.get("hyp") or {}).get("predicted_effect")
        cols = (
            cid,
            c.get("lineage"),
            c.get("parent"),
            c.get("category"),
            nov,
            biz if c.get("review") else "-",
            _clip(c.get("title"), 40),
            _num(c.get("latency")),
            c.get("tier"),
            _gain_txt(c, k),
            c.get("stage"),
            c.get("step") or "-",
            c.get("outcome") or "-",
            c.get("mech_status"),
            _clip(pred, 60),
        )
        rows.append(" | ".join(str(x) for x in cols))
    return "\n".join(rows)


def campaign_summary_text(ctx: ContextProtocol) -> str:
    s = ctx.state
    cfg = s["cfg"]
    lb = s["baseline"].get("latency_ms")
    lt = latency_target(cfg, lb)
    acc_txt = s.get("accepted") or "none"
    lines = [
        f"Campaign {s['campaign']['index']}; evaluated candidates {s['evaluated']}; accepted {acc_txt}.",
        f"Baseline block latency {lb} ms; target {lt} ms; kappa {_kappa(s):.2f}; drift events {s.get('drift', 0)}.",
        "Lineages:",
    ]
    for lid in s.get("lineage_order") or []:
        lin = s["lineages"][lid]
        ds = [s["cands"][c].get("d") for c in lin["cands"] if scoring.is_num(s["cands"][c].get("d"))]
        lines.append(
            f"  {lid} [{lin['status']}] {lin['direction'].get('title')} ({lin['direction'].get('category')}): "
            f"{lin['n_eval']} evaluated, best d {min(ds) if ds else '-'}, stall {lin.get('stall', 0)}"
        )
    r_fronts = rung_fronts(ctx)
    lines.append(
        f"Pareto fronts — full: {', '.join(r_fronts['full']) or 'empty'}; "
        f"r2: {', '.join(r_fronts['r2']) or 'empty'}; r1: {', '.join(r_fronts['r1']) or 'empty'}"
    )
    dom = s.get("domain") or {}
    chk = dom.get("check") or {}
    lines.append(f"Derivations confirmed: {chk.get('confirmed') or []}; refuted: {chk.get('refuted') or []}")
    mech = [f"{c['id']}:{c.get('mech_status')}" for c in s["cands"].values() if c.get("mech_status") != "pending"]
    lines.append(f"Mechanism checks: {', '.join(mech) or 'none yet'}")
    lines.append("Recent candidates:")
    lines.append(candidate_table_text(ctx, 25))
    if s.get("fail_log"):
        lines.append("Recent failures: " + " | ".join(s["fail_log"][-8:]))
    return "\n".join(lines)


def _cand_summary_row(
    cid: str,
    c: Mapping[str, Any],
    k: float,
    front: set[str],
    r_fronts: Mapping[str, Sequence[str]],
    accepted: set[str],
) -> dict[str, Any]:
    g, src = scoring.gain_estimate(c, k)
    return {
        "id": cid,
        "lineage": c.get("lineage"),
        "parent": c.get("parent"),
        "title": c.get("title"),
        "category": c.get("category"),
        "latency_ms": c.get("latency"),
        "tier": c.get("tier"),
        "gain": g,
        "gain_source": src,
        "gain1": c.get("gain1"),
        "gain2": c.get("gain2"),
        "gain_full": c.get("gain_full"),
        "full": c.get("full"),
        "best_lr": c.get("best_lr"),
        "mech_status": c.get("mech_status"),
        "mech": c.get("mech"),
        "params": c.get("params"),
        "macs": c.get("macs"),
        "d": c.get("d"),
        "novelty": (c.get("review") or {}).get("novelty"),
        "business_fit": (c.get("review") or {}).get("business_fit"),
        "derivation_ids": (c.get("hyp") or {}).get("derivation_ids"),
        "business_rationale": _clip((c.get("hyp") or {}).get("business_rationale"), 300),
        "mechanism": _clip((c.get("hyp") or {}).get("mechanism"), 300),
        "bneck_diff": c.get("bneck_diff"),
        "accept": c.get("accept_result"),
        "plan_path": c.get("plan_path"),
        "patch": c.get("patch"),
        "front": cid in front,
        "front_full": cid in r_fronts["full"],
        "front_r2": cid in r_fronts["r2"],
        "front_r1": cid in r_fronts["r1"],
        "accepted": cid in accepted,
    }


def final_summary(ctx: ContextProtocol) -> dict[str, Any]:
    s = ctx.state
    cfg = s["cfg"]
    k = _kappa(s)
    lb = s["baseline"].get("latency_ms")
    base_mean, base_lr = scoring.best_baseline_full(s["baseline"].get("full") or {}, cfg["direction"])
    front = front_ids(ctx)
    r_fronts = rung_fronts(ctx)
    accepted = set(s.get("accepted") or [])
    keep = set(front) | set(r_fronts["full"]) | set(r_fronts["r2"]) | set(r_fronts["r1"]) | accepted
    ranked = sorted((c for c in s["cands"].values() if scoring.is_num(c.get("d"))), key=lambda c: float(c["d"]))[:40]
    keep |= {c["id"] for c in ranked}
    front_set = set(front)
    cands = [
        _cand_summary_row(cid, s["cands"][cid], k, front_set, r_fronts, accepted)
        for cid in (s.get("cand_order") or [])
        if cid in keep
    ]
    return {
        "block_target": ctx.inputs.get("block_target"),
        "metric": cfg["metric"],
        "direction": cfg["direction"],
        "baseline": {
            "latency_ms": lb,
            "full_mean": base_mean,
            "full_best_lr": base_lr,
            "full": s["baseline"].get("full"),
        },
        "latency_target_ms": latency_target(cfg, lb),
        "need": needed_gain(cfg, base_mean),
        "accepted": s.get("accepted") or [],
        "front": front,
        "rung_fronts": r_fronts,
        "kappa": k,
        "campaigns": s["campaign"]["index"],
        "evaluated": s["evaluated"],
        "lineages": [
            {"id": lid, "status": s["lineages"][lid]["status"], "title": s["lineages"][lid]["direction"].get("title")}
            for lid in s.get("lineage_order") or []
        ],
        "notes": s.get("notes") or [],
        "diagnosis": (s.get("diagnosis") or {}).get("path"),
        "candidates": cands,
    }


# ---------------------------------------------------------------------------
# Overview panels: KPI stats + Multi-lineage Topology Graph + Dual Progress
# ---------------------------------------------------------------------------


def _tier_counts(s: Mapping[str, Any]) -> dict[str, int]:
    counts = {"A": 0, "B": 0, "C": 0, "D": 0}
    for c in (s.get("cands") or {}).values():
        t = c.get("tier")
        if t in counts:
            counts[str(t)] += 1
    return counts


def _stats_panel(ctx: ContextProtocol) -> dict[str, Any]:
    s = ctx.state
    cfg = s["cfg"]
    lb = s["baseline"].get("latency_ms")
    lt = latency_target(cfg, lb)
    best = best_candidate(ctx)
    fastest = best_latency_candidate(ctx)
    inflight = len(s.get("inflight") or {})
    r_fronts = rung_fronts(ctx)
    tiers = _tier_counts(s)

    lat_val: float | str = _num(fastest["latency"]) if fastest else (_num(lb) if scoring.is_num(lb) else "—")
    if fastest and scoring.is_num(lb) and float(lb) > 0:
        pct = 100.0 * (float(fastest["latency"]) - float(lb)) / float(lb)
        tgt_s = f"目标 ≤ {float(lt):.3g}ms" if scoring.is_num(lt) else "待定"
        lat_cmp = f"{fastest['id']} ({pct:+.0f}% vs 基线 {float(lb):.3g}ms) · {tgt_s}"
    else:
        lat_cmp = f"目标 ≤ {float(lt):.4g} ms" if scoring.is_num(lt) else "等待基线测时"

    best_cmp = f"候选 {best['id']} · Δ{best['gain_txt']} · {best['latency']:.3g}ms" if best else "等待首个候选评估"
    tier_cmp = f"A达标 {tiers['A']} / B前进 {tiers['B']} / C踏脚石 {tiers['C']} / D过慢 {tiers['D']} · 在飞 {inflight}"
    front_cmp = (
        f"前沿 R1:{len(r_fronts['r1'])} / R2:{len(r_fronts['r2'])} / 终训:{len(r_fronts['full'])} · "
        f"达标: {', '.join(s.get('accepted') or []) or '尚无'}"
    )
    items: list[dict[str, Any]] = [
        {
            "id": "phase",
            "value": PHASE_ZH.get(str(s.get("phase")), str(s.get("phase"))),
            "caption": "当前阶段",
            "compare": f"战役 {s['campaign']['index']}",
            "pin": True,
        },
        {
            "id": "best_latency",
            "value": lat_val if lat_val is not None else "—",
            "unit": "ms",
            "caption": "最低有效单 Block 时延" if (fastest and fastest["viable"]) else "单 Block 时延",
            "compare": lat_cmp,
            "pin": True,
        },
        {
            "id": "best_d",
            "value": best["d"] if best else "—",
            "caption": "离验收框最近的距离 d",
            "compare": best_cmp,
            "best": True,
            "pin": True,
        },
        {
            "id": "evaluated",
            "value": int(s.get("evaluated", 0)),
            "unit": "个候选",
            "caption": "已评估候选与时延分档",
            "compare": tier_cmp,
            "progress": True,
            "pin": True,
        },
        {
            "id": "accepted",
            "value": len(s.get("accepted") or []),
            "caption": "三级前沿与终训达标",
            "compare": front_cmp,
        },
    ]
    return {
        "id": "blockfit-stats",
        "type": "stats",
        "title": "BlockFit 概览",
        "overline": "blockfit · 概览",
        "order": 1,
        "span": 2,
        "data": {"items": items},
    }


def _prep_step_state(done: bool, started: bool, degraded: bool = False) -> str:
    if done:
        return "done"
    if degraded:
        return "failed"
    return "running" if started else "pending"


def _build_prep_graph(s: Mapping[str, Any]) -> tuple[dict[str, Any], list[dict[str, Any]], list[dict[str, Any]]]:
    phase = str(s.get("phase") or "survey")
    past_survey = phase != "survey"
    surv = s.get("survey") or {}
    dom = s.get("domain") or {}
    hw = s.get("hw") or {}
    cal = s.get("calib") or {}
    diag = s.get("diagnosis") or {}
    b_state = s.get("baseline") or {}
    lb = b_state.get("latency_ms")
    lt = latency_target(s["cfg"], lb)
    base_full, _ = scoring.best_baseline_full(b_state.get("full") or {}, s["cfg"]["direction"])

    surv_attempts = int(surv.get("attempts") or 0)
    surv_rep = surv.get("report") or {}
    t_est = (cal.get("auto_plan") or {}).get("t_full_est_s") or surv_rep.get("t_full_est_s")
    surv_sum = f"预估终训 {t_est}s" if t_est else (f"尝试 {surv_attempts + 1} 次" if surv_attempts else "构建适配契约")

    chk = dom.get("check") or {}
    conf_n = len(chk.get("confirmed") or ())
    dom_sum = f"已验证 {conf_n} 条物理探针" if conf_n else ("挖掘数据处理与业务背景" if past_survey else "待启动")

    hw_sum = (
        f"基线 {round(float(lb), 4)} ms"
        if scoring.is_num(lb)
        else ("导出单 Block 实测瓶颈" if past_survey else "待启动")
    )
    hw_node: dict[str, Any] = {
        "id": "prep_hw",
        "group": "prep",
        "kind": "step",
        "label": "B2 芯片测时",
        "name": "单 Block 测时与瓶颈图谱",
        "summary": hw_sum,
        "parent": "prep_survey",
        "state": _prep_step_state(bool(hw.get("done")), past_survey),
        "ref": {"meta": {"node": "prep_hw"}},
    }
    if scoring.is_num(lb):
        m_hw: dict[str, Any] = {"id": "latency_ms", "value": round(float(lb), 4), "unit": "ms", "direction": "min"}
        if scoring.is_num(lt):
            m_hw["target"] = round(float(lt), 4)
        hw_node["metrics"] = [m_hw]

    proto = cal.get("protocol") or {}
    r1_p = proto.get("rung1") or {}
    cal_sum = (
        f"R1={r1_p.get('fraction')}×{r1_p.get('epochs')}ep · κ={_kappa(s):.2f}"
        if r1_p
        else (f"标定网格 {len(cal.get('grid') or ())} 组" if past_survey else "待启动")
    )

    bf_sum = (
        f"均值 {round(float(base_full), 4)}"
        if base_full is not None
        else ("双 Seed 全量基准" if past_survey else "待启动")
    )
    bf_node: dict[str, Any] = {
        "id": "prep_base_full",
        "group": "prep",
        "kind": "step",
        "label": "B4 基线终训",
        "name": "基线全量双 Seed 训练",
        "summary": bf_sum,
        "parent": "prep_survey",
        "state": _prep_step_state(base_full is not None, past_survey),
        "ref": {"meta": {"node": "prep_base_full"}},
    }
    if base_full is not None:
        bf_node["metrics"] = [
            {
                "id": str(s["cfg"]["metric"]),
                "value": round(float(base_full), 4),
                "direction": str(s["cfg"]["direction"]),
            }
        ]

    n_lins = len(s.get("lineage_order") or ())
    diag_done = bool(diag.get("done")) and phase not in ("survey", "understand", "plan")
    diag_started = bool(dom.get("done") and hw.get("done") and cal.get("done"))
    diag_sum = (
        f"已立项 {n_lins} 条原创谱系"
        if n_lins
        else ("汇总业务背景与芯片瓶颈" if diag_started else "等待三路理解汇聚")
    )

    nodes: list[dict[str, Any]] = [
        {
            "id": "prep_survey",
            "group": "prep",
            "kind": "step",
            "label": "A 工程适配",
            "name": "工程契约与耗时预估",
            "summary": surv_sum,
            "state": _prep_step_state(past_survey, True),
            "ref": {"meta": {"node": "prep_survey"}},
        },
        {
            "id": "prep_domain",
            "group": "prep",
            "kind": "step",
            "label": "B1 业务挖掘",
            "name": "代码逆向业务与物理探针",
            "summary": dom_sum,
            "parent": "prep_survey",
            "state": _prep_step_state(bool(dom.get("done")), past_survey),
            "ref": {"meta": {"node": "prep_domain"}},
        },
        hw_node,
        {
            "id": "prep_calib",
            "group": "prep",
            "kind": "step",
            "label": "B3 保真标定",
            "name": "自适应多保真阶梯标定",
            "summary": cal_sum,
            "parent": "prep_survey",
            "state": _prep_step_state(bool(cal.get("done")), past_survey),
            "ref": {"meta": {"node": "prep_calib"}},
        },
        bf_node,
        {
            "id": "prep_diag",
            "group": "prep",
            "kind": "step",
            "label": "C 联合诊断",
            "name": "联合诊断与多谱系立项",
            "summary": diag_sum,
            "parent": "prep_calib",
            "state": _prep_step_state(diag_done, diag_started),
            "ref": {"meta": {"node": "prep_diag"}},
        },
    ]
    edges: list[dict[str, Any]] = [
        {"from": "prep_survey", "to": "prep_domain", "kind": "flow"},
        {"from": "prep_survey", "to": "prep_hw", "kind": "flow"},
        {"from": "prep_survey", "to": "prep_calib", "kind": "flow"},
        {"from": "prep_survey", "to": "prep_base_full", "kind": "flow"},
        {"from": "prep_domain", "to": "prep_diag", "kind": "flow"},
        {"from": "prep_hw", "to": "prep_diag", "kind": "flow"},
        {"from": "prep_calib", "to": "prep_diag", "kind": "flow"},
    ]
    if surv_attempts > 0 and not past_survey:
        edges.append({"from": "prep_survey", "to": "prep_survey", "kind": "loop", "label": "契约修复"})
    return {"id": "prep", "label": "阶段 0 · 并行自发现与标定", "kind": "phase", "layout": "flow"}, nodes, edges


def _cand_badges(c: Mapping[str, Any], front_set: set[str], accepted_set: set[str]) -> list[str]:
    badges: list[str] = []
    if c.get("tier"):
        badges.append(f"Tier {c['tier']}")
    if scoring.is_num(c.get("gain_full")):
        badges.append("Full")
    elif scoring.is_num(c.get("gain2")):
        badges.append("R2")
    elif scoring.is_num(c.get("gain1")):
        badges.append("R1")
    if str(c.get("id")) in front_set:
        badges.append("前沿")
    if str(c.get("id")) in accepted_set:
        badges.append("达标")
    return badges


def _cand_node_metrics(
    c: Mapping[str, Any],
    *,
    k: float,
    lb: Any,
    lt: Any,
    need: float,
    metric_name: str,
) -> list[dict[str, Any]]:
    metrics: list[dict[str, Any]] = []
    if scoring.is_num(c.get("latency")):
        m_lat: dict[str, Any] = {
            "id": "latency_ms",
            "value": round(float(c["latency"]), 4),
            "unit": "ms",
            "direction": "min",
        }
        if scoring.is_num(lb):
            m_lat["baseline"] = round(float(lb), 4)
        if scoring.is_num(lt):
            m_lat["target"] = round(float(lt), 4)
        metrics.append(m_lat)
    g, _ = scoring.gain_estimate(c, k)
    if g is not None:
        m_g: dict[str, Any] = {"id": f"Δ{metric_name}", "value": round(float(g), 4), "direction": "max"}
        if need > 0:
            m_g["target"] = round(float(need), 4)
        metrics.append(m_g)
    return metrics


def _build_cand_graph(
    s: Mapping[str, Any],
    front_set: set[str],
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    cands = s.get("cands") or {}
    order = list(s.get("cand_order") or [])
    if not order:
        return [], []
    cfg = s["cfg"]
    k = _kappa(s)
    lb = s["baseline"].get("latency_ms")
    lt = latency_target(cfg, lb)
    base_full, _ = scoring.best_baseline_full(s["baseline"].get("full") or {}, cfg["direction"])
    base_ref = base_full if base_full is not None else s["baseline"].get("r1")
    need = needed_gain(cfg, float(base_ref) if scoring.is_num(base_ref) else None)
    accepted_set = {str(x) for x in (s.get("accepted") or [])}

    ds = [float(c["d"]) for c in cands.values() if scoring.is_num(c.get("d")) and c.get("outcome") not in BAD_OUTCOMES]
    hi_d = max(ds) if ds else 1.0
    lo_d = min(ds) if ds else 0.0
    span_d = max(1e-6, hi_d - lo_d)

    gens: dict[str, int] = {}
    nodes: list[dict[str, Any]] = []
    edges: list[dict[str, Any]] = []

    for idx, cid in enumerate(order, start=1):
        c = cands.get(cid)
        if not isinstance(c, Mapping):
            continue
        lid = str(c.get("lineage") or "L1")
        parent = str(c.get("parent") or "base")
        has_cand_parent = parent != "base" and parent in cands
        parent_node_id = parent if has_cand_parent else "prep_diag"
        gen = (gens[parent] + 1) if parent in gens else 0
        gens[cid] = gen
        outcome = c.get("outcome")
        n_state = "failed" if outcome in BAD_OUTCOMES else ("done" if outcome is not None else "running")
        qual: float | None = None
        if scoring.is_num(c.get("d")) and outcome not in BAD_OUTCOMES:
            qual = 1.0 if float(c["d"]) <= 0.0 else round(max(0.05, min(1.0, 1.0 - (float(c["d"]) - lo_d) / span_d)), 4)

        stg_key = str(c.get("stage") or "propose")
        stg_lbl, stg_idx = _STAGE_INDEX.get(stg_key, (stg_key, 1))
        node: dict[str, Any] = {
            "id": str(cid),
            "group": lid,
            "kind": "candidate",
            "label": str(cid),
            "name": _clip(c.get("title") or cid, 42),
            "summary": _clip(c.get("bneck_diff") or outcome or stg_lbl, 76),
            "parent": parent_node_id,
            "outcome": str(outcome or ""),
            "gen": gen,
            "order": idx,
            "state": n_state,
            "quality": qual,
            "badges": _cand_badges(c, front_set, accepted_set),
            "stage": {"label": stg_lbl, "index": stg_idx, "total": 5},
            "ref": {"meta": {"cand": str(cid)}},
        }
        metrics = _cand_node_metrics(c, k=k, lb=lb, lt=lt, need=need, metric_name=str(cfg["metric"]))
        if metrics:
            node["metrics"] = metrics
        nodes.append(node)

        if has_cand_parent:
            edges.append({"from": parent, "to": str(cid), "kind": "parent"})
        else:
            edges.append({"from": "prep_diag", "to": str(cid), "kind": "flow"})
        ref_id = c.get("ref")
        if ref_id and str(ref_id) in cands and str(ref_id) != parent:
            e_kind = "merge" if c.get("mode") == "merge" else "ref"
            edges.append({"from": str(ref_id), "to": str(cid), "kind": e_kind})
    return nodes, edges


def _graph_panel(ctx: ContextProtocol) -> dict[str, Any]:
    s = ctx.state
    prep_g, prep_nodes, prep_edges = _build_prep_graph(s)
    groups: list[dict[str, Any]] = [prep_g]
    nodes: list[dict[str, Any]] = [*prep_nodes]
    edges: list[dict[str, Any]] = [*prep_edges]

    lineage_order = list(s.get("lineage_order") or [])
    if lineage_order:
        groups.append({"id": "search", "label": "多谱系异步演化搜索", "kind": "phase", "layout": "lanes"})
        for lid in lineage_order:
            lin = s["lineages"][lid]
            retired = lin.get("status") != "active"
            title = _clip(lin["direction"].get("title") or lin["direction"].get("category") or lid, 26)
            lbl = f"{lid} · {title}" + (" [已归档]" if retired else "")
            g_obj: dict[str, Any] = {
                "id": str(lid),
                "label": lbl,
                "kind": "lane",
                "layout": "generations",
                "parent": "search",
            }
            if retired:
                g_obj["collapsed"] = True
            groups.append(g_obj)

    c_nodes, c_edges = _build_cand_graph(s, set(front_ids(ctx)))
    nodes.extend(c_nodes)
    edges.extend(c_edges)

    accepted_ids = [str(x) for x in (s.get("accepted") or []) if str(x) in (s.get("cands") or {})]
    phase = str(s.get("phase") or "survey")
    if accepted_ids or phase in ("drain", "done"):
        fin_done = bool((s.get("final") or {}).get("report_path")) or phase == "done"
        groups.append({"id": "final", "label": "验收通过 · 终训收尾", "kind": "phase", "layout": "flow"})
        nodes.append(
            {
                "id": "final_report",
                "group": "final",
                "kind": "end",
                "label": "终训验收报告",
                "name": "帕累托前沿与验收报告",
                "summary": f"达标候选 {', '.join(accepted_ids)}" if accepted_ids else "生成最终验收报告",
                "parent": accepted_ids[0] if accepted_ids else "prep_base_full",
                "state": "done" if fin_done else "running",
                "ref": {"meta": {"node": "final_report"}},
            }
        )
        edges.append({"from": "prep_base_full", "to": "final_report", "kind": "flow"})
        edges.extend({"from": acc_id, "to": "final_report", "kind": "flow"} for acc_id in accepted_ids)

    valid_ep = {str(g["id"]) for g in groups} | {str(n["id"]) for n in nodes}
    clean_edges = [e for e in edges if e["from"] in valid_ep and e["to"] in valid_ep]
    graph_data: dict[str, Any] = {"groups": groups, "nodes": nodes, "edges": clean_edges}
    best = best_candidate(ctx)
    if best and str(best.get("id") or "") in {str(n["id"]) for n in nodes}:
        graph_data["best"] = str(best["id"])
    return {
        "id": "blockfit-graph",
        "type": "graph",
        "title": "BlockFit 全流程与多谱系异步拓扑",
        "overline": "blockfit · 拓扑画布",
        "order": 2,
        "span": 2,
        "height": 420,
        "data": graph_data,
    }


def _campaign_bands(cands_seq: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    """Build vertical campaign bands along a 1-indexed sequence when >= 2 campaigns appear."""
    spans: dict[int, list[int]] = {}
    for idx, c in enumerate(cands_seq, start=1):
        camp = int(c.get("campaign") or 1)
        if camp not in spans:
            spans[camp] = [idx, idx]
        else:
            spans[camp][1] = idx
    if len(spans) < 2:
        return []
    return [{"from": lo - 0.4, "to": hi + 0.4, "label": f"战役 {camp}"} for camp, (lo, hi) in sorted(spans.items())]


def _latency_progress_panel(ctx: ContextProtocol) -> dict[str, Any]:
    """Single-block latency trajectory over measured candidates vs L_base and L_target."""
    s = ctx.state
    cfg = s["cfg"]
    lb = s["baseline"].get("latency_ms")
    lt = latency_target(cfg, lb)
    k, sig1 = _kappa(s), _sigma1(s)

    measured = [
        s["cands"][cid]
        for cid in (s.get("cand_order") or [])
        if scoring.is_num(s["cands"][cid].get("latency")) and float(s["cands"][cid]["latency"]) > 0
    ]
    attempts: list[list[Any]] = []
    attempt_nodes: list[str | None] = []
    viable_pts: list[list[float]] = []
    viable_nodes: list[str | None] = []
    probed_pts: list[list[float]] = []
    probed_nodes: list[str | None] = []
    run_viable: float | None = None
    run_probed: float | None = None

    for idx, c in enumerate(measured, start=1):
        cid = str(c["id"])
        lat = round(float(c["latency"]), 5)
        attempts.append([idx, lat])
        attempt_nodes.append(cid)
        if c.get("outcome") not in BAD_OUTCOMES and (run_probed is None or lat < run_probed):
            run_probed = lat
            probed_pts.append([idx, lat])
            probed_nodes.append(cid)
        if _is_viable_cand(c, k, sig1) and (run_viable is None or lat < run_viable):
            run_viable = lat
            viable_pts.append([idx, lat])
            viable_nodes.append(cid)

    if viable_pts and measured and viable_pts[-1][0] < len(measured):
        viable_pts.append([len(measured), viable_pts[-1][1]])
        viable_nodes.append(viable_nodes[-1])
    if probed_pts and measured and probed_pts[-1][0] < len(measured):
        probed_pts.append([len(measured), probed_pts[-1][1]])
        probed_nodes.append(probed_nodes[-1])

    use_viable = bool(viable_pts)
    primary_pts = viable_pts if use_viable else probed_pts
    primary_nodes = viable_nodes if use_viable else probed_nodes
    primary_name = "有效候选最低时延" if use_viable else "实测最低时延"
    series: list[dict[str, Any]] = [
        {
            "id": "best_lat",
            "name": primary_name,
            "role": "primary",
            "draw": "step",
            "points": primary_pts,
            "nodes": primary_nodes,
        }
    ]
    if use_viable and probed_pts and (run_probed is not None and run_viable is not None and run_probed < run_viable):
        series.append(
            {
                "id": "probed_lat",
                "name": "硬件实测下界（含待训/降精度）",
                "draw": "step",
                "points": probed_pts,
                "nodes": probed_nodes,
            }
        )

    refs: list[dict[str, Any]] = []
    if scoring.is_num(lb):
        refs.append({"value": round(float(lb), 5), "label": "基线时延", "role": "baseline"})
    if scoring.is_num(lt):
        refs.append({"value": round(float(lt), 5), "label": "引导目标", "role": "good"})
    if scoring.is_num(lb) and any(a[1] > float(lb) * 1.05 for a in attempts if a[1] is not None):
        refs.append({"value": round(1.3 * float(lb), 5), "label": "Tier D 红线 (1.3×)", "role": "amber"})

    data: dict[str, Any] = {
        "x": {"label": "单 Block 硬件测时次序", "kind": "index"},
        "y": {"label": "单 Block 时延 (ms)", "direction": "min"},
        "series": series,
        "attempts": attempts,
        "attempt_nodes": attempt_nodes,
        "attempts_label": "候选实测时延",
    }
    if refs:
        data["refs"] = refs
    bands = _campaign_bands(measured)
    if bands:
        data["bands"] = bands
    if not primary_pts:
        data["x"]["range"] = [0, 1]
    return {
        "id": "blockfit-latency-progress",
        "type": "progress",
        "title": "单 Block 时延追赶轨迹",
        "overline": "blockfit · 时延进程",
        "place": "charts",
        "order": 3,
        "span": 2,
        "height": 280,
        "data": data,
    }


def _progress_panel(ctx: ContextProtocol) -> dict[str, Any]:
    s = ctx.state
    hist = list(s.get("history") or [])
    best_pts: list[list[float]] = []
    best_nodes: list[str | None] = []
    attempts: list[list[Any]] = []
    attempt_nodes: list[str | None] = []
    running: float | None = None
    hist_cands: list[Mapping[str, Any]] = []
    for h in hist:
        d = h.get("d")
        cid = h.get("cand")
        attempts.append([int(h["idx"]), _num(d)])
        attempt_nodes.append(cid)
        if cid and cid in (s.get("cands") or {}):
            hist_cands.append(s["cands"][cid])
        if scoring.is_num(d) and (running is None or float(d) < running):
            running = float(d)
            best_pts.append([int(h["idx"]), round(running, 4)])
            best_nodes.append(cid)
    if best_pts and hist and best_pts[-1][0] < int(hist[-1]["idx"]):
        best_pts.append([int(hist[-1]["idx"]), best_pts[-1][1]])
        best_nodes.append(best_nodes[-1])
    data: dict[str, Any] = {
        "x": {"label": "Rung 1 训练评估次序", "kind": "index"},
        "y": {"label": "离验收框距离 d（0 = 达标）", "direction": "min"},
        "series": [
            {
                "id": "best_d",
                "name": "历史最小距离 d",
                "role": "primary",
                "draw": "step",
                "points": best_pts,
                "nodes": best_nodes,
            }
        ],
        "attempts": attempts,
        "attempt_nodes": attempt_nodes,
        "refs": [{"value": 0.0, "label": "终训验收达标 (d=0)", "role": "good"}],
    }
    bands = _campaign_bands(hist_cands)
    if bands and len(hist_cands) == len(hist):
        data["bands"] = bands
    if not best_pts:
        data["x"]["range"] = [0, 1]
    return {
        "id": "blockfit-progress",
        "type": "progress",
        "title": "离验收框的距离 d 收敛曲线",
        "overline": "blockfit · 验收进程",
        "place": "charts",
        "order": 4,
        "span": 2,
        "height": 280,
        "data": data,
    }


# ---------------------------------------------------------------------------
# Multi-rung Pareto fronts + Operator profiling + Stems + Physical regimes
# ---------------------------------------------------------------------------


def _build_scatter_data(
    s: Mapping[str, Any],
    pts_map: Mapping[str, tuple[float, float]],
    rung_key: str,
    lb: Any,
    refs: list[dict[str, Any]],
) -> dict[str, Any]:
    front = set(scoring.pareto_ids(pts_map))
    pts = [
        {
            "id": cid,
            "node": cid,
            "x": round(lat, 5),
            "y": round(g, 5),
            "group": str(s["cands"][cid].get("lineage") or ""),
            "front": cid in front,
            "feasible": True,
        }
        for cid, (lat, g) in pts_map.items()
    ]
    data: dict[str, Any] = {
        "x": {"label": "单 block 时延 (ms)", "direction": "min"},
        "y": {"label": f"相对基线精度增益 ({rung_key})", "direction": "max"},
        "points": pts,
    }
    if scoring.is_num(lb):
        data["baseline"] = {"x": round(float(lb), 5), "y": 0.0, "label": "基线"}
    if refs:
        data["refs"] = refs
    return data


def _pareto_panels_by_rung(ctx: ContextProtocol) -> list[dict[str, Any]]:
    """Build dedicated Pareto front scatter plots for Full, Rung 2, and Rung 1 (with overview switcher)."""
    s = ctx.state
    cfg = s["cfg"]
    lb = s["baseline"].get("latency_ms")
    lt = latency_target(cfg, lb)
    base_full, _ = scoring.best_baseline_full(s["baseline"].get("full") or {}, cfg["direction"])
    base_ref = base_full if base_full is not None else s["baseline"].get("r1")
    need = needed_gain(cfg, float(base_ref) if scoring.is_num(base_ref) else None)

    refs: list[dict[str, Any]] = []
    if scoring.is_num(lt):
        refs.append({"x": round(float(lt), 5), "label": f"时延目标 ≤ {float(lt):.3g}ms", "role": "primary"})
    if need > 0:
        refs.append({"y": round(float(need), 5), "label": f"精度目标 +{need:.3g}", "role": "primary"})

    built: list[tuple[str, str, str, str, int, dict[str, Any]]] = []
    for rung_key, gain_field, panel_id, title, overline, short_lbl in _RUNG_SPECS:
        pts_map = _rung_points(s, gain_field)
        if not pts_map:
            continue
        built.append(
            (panel_id, title, overline, short_lbl, len(pts_map), _build_scatter_data(s, pts_map, rung_key, lb, refs))
        )

    panels_out: list[dict[str, Any]] = []
    views = (
        [
            {"label": f"{short_lbl} ({cnt})", "title": title, "data": data}
            for _pid, title, _ov, short_lbl, cnt, data in built
        ]
        if len(built) >= 2
        else None
    )
    for idx, (panel_id, title, overline, _short, _cnt, data) in enumerate(built):
        is_top = idx == 0
        panel: dict[str, Any] = {
            "id": panel_id,
            "type": "scatter",
            "title": title,
            "overline": overline,
            "place": "charts",
            "order": 5 if is_top else (10 + idx),
            "span": 2,
            "data": data,
        }
        if is_top and views is not None:
            panel["views"] = views
        panels_out.append(panel)
    return panels_out


def _ops_dict(ops: Any, total_lat: Any = None) -> dict[str, float]:
    out: dict[str, float] = {}
    if not isinstance(ops, Sequence) or isinstance(ops, (str, bytes)):
        return out
    for item in ops:
        if not isinstance(item, Mapping):
            continue
        name = str(item.get("op") or item.get("name") or item.get("op_type") or "").strip()
        t = item.get("time_ms")
        if not scoring.is_num(t) and scoring.is_num(item.get("share")) and scoring.is_num(total_lat):
            t = float(item["share"]) * float(total_lat)
        if name and scoring.is_num(t) and float(t) >= 0:
            out[name] = out.get(name, 0.0) + float(t)
    return out


def _ranked_op_candidates(s: Mapping[str, Any], limit: int = 8) -> list[Mapping[str, Any]]:
    pool = [
        c
        for c in (s.get("cands") or {}).values()
        if c.get("outcome") not in BAD_OUTCOMES and _ops_dict(c.get("ops"), c.get("latency"))
    ]
    pool.sort(
        key=lambda c: (
            0 if scoring.is_num(c.get("d")) else 1,
            float(c["d"]) if scoring.is_num(c.get("d")) else 1e9,
            float(c["latency"]) if scoring.is_num(c.get("latency")) else 1e9,
        )
    )
    return pool[:limit]


def _select_top_op_names(maps: Sequence[Mapping[str, float]], max_ops: int = 6) -> list[str]:
    peak: dict[str, float] = {}
    for mp in maps:
        for k, v in mp.items():
            peak[k] = max(peak.get(k, 0.0), v)
    ranked = sorted(peak, key=lambda k: peak[k], reverse=True)
    return ranked[:max_ops]


def _op_breakdown_panel(ctx: ContextProtocol) -> dict[str, Any] | None:
    """Compare per-operator latency (ms) between Baseline and top frontier candidates (+ candidate×op heatmap)."""
    s = ctx.state
    base_d = s.get("baseline") or {}
    base_ops = _ops_dict(base_d.get("ops"), base_d.get("latency_ms"))
    top_cands = _ranked_op_candidates(s, limit=8)
    bar_cands = top_cands[:3]
    all_maps = ([base_ops] if base_ops else []) + [_ops_dict(c.get("ops"), c.get("latency")) for c in top_cands]
    op_names = _select_top_op_names(all_maps, max_ops=6)
    if not op_names:
        return None

    systems: list[tuple[str, str | None, dict[str, float], str | None]] = []
    if base_ops:
        systems.append(("基线", None, base_ops, None))
    for idx, c in enumerate(bar_cands):
        cid = str(c["id"])
        lbl = f"{cid} (最优)" if idx == 0 else cid
        systems.append((lbl, cid, _ops_dict(c.get("ops"), c.get("latency")), "primary" if idx == 0 else None))
    if not systems:
        return None

    groups: list[dict[str, Any]] = []
    for op in op_names:
        vals = [round(mp.get(op, 0.0), 5) for _lbl, _nid, mp, _role in systems]
        g_entry: dict[str, Any] = {"label": op, "values": vals}
        if base_ops and len(systems) >= 2 and base_ops.get(op, 0.0) > 1e-6:
            b_val = base_ops[op]
            best_c_val = vals[1]
            pct = 100.0 * (best_c_val - b_val) / b_val
            g_entry["caption"] = {
                "text": f"{pct:+.0f}%",
                "role": "good" if pct <= -5.0 else ("amber" if pct >= 10.0 else "dim"),
            }
        groups.append(g_entry)

    series = [{"label": lbl, **({"role": role} if role else {})} for lbl, _nid, _mp, role in systems]
    grouped_data: dict[str, Any] = {
        "y": {"label": "单 Block 算子耗时 (ms)", "direction": "min"},
        "series": series,
        "groups": groups,
    }
    panel: dict[str, Any] = {
        "id": "blockfit-op-breakdown",
        "type": "grouped",
        "title": "单 Block 算子时延瓶颈拆解对比",
        "overline": "blockfit · 硬件算子剖析",
        "place": "charts",
        "order": 13,
        "span": 2,
        "height": 300,
        "data": grouped_data,
    }

    heat_rows: list[str] = []
    heat_nodes: list[str | None] = []
    heat_vals: list[list[float]] = []
    if base_ops:
        heat_rows.append("基线")
        heat_nodes.append(None)
        heat_vals.append([round(base_ops.get(op, 0.0), 5) for op in op_names])
    for c in top_cands:
        cid = str(c["id"])
        mp = _ops_dict(c.get("ops"), c.get("latency"))
        tier_s = f"[{c['tier']}]" if c.get("tier") else ""
        heat_rows.append(f"{cid} {tier_s}".strip())
        heat_nodes.append(cid)
        heat_vals.append([round(mp.get(op, 0.0), 5) for op in op_names])

    if len(heat_rows) >= 2:
        heatmap_data: dict[str, Any] = {
            "rows": heat_rows,
            "columns": op_names,
            "values": heat_vals,
            "row_nodes": heat_nodes,
            "direction": "min",
            "annotate": True,
            "color_label": "耗时 (ms)",
        }
        panel["views"] = [
            {
                "label": "算子对比柱图",
                "type": "grouped",
                "title": "单 Block 算子时延瓶颈拆解对比",
                "data": grouped_data,
            },
            {
                "label": "候选×算子热力图",
                "type": "heatmap",
                "title": "候选 × 算子单 Block 耗时矩阵 (ms)",
                "data": heatmap_data,
            },
        ]
    return panel


def _latency_stems_panel(ctx: ContextProtocol) -> dict[str, Any] | None:
    """Parent -> Child single-block latency step chart showing which edits shave vs trade latency."""
    s = ctx.state
    cands = s.get("cands") or {}
    lb = (s.get("baseline") or {}).get("latency_ms")
    lt = latency_target(s["cfg"], lb)
    measured_ids = [
        cid
        for cid in (s.get("cand_order") or [])
        if scoring.is_num(cands[cid].get("latency")) and float(cands[cid]["latency"]) > 0
    ][-40:]
    if not measured_ids:
        return None

    rows: list[dict[str, Any]] = []
    best_so_far: float | None = float(lb) if scoring.is_num(lb) else None
    for cid in measured_ids:
        c = cands[cid]
        to_lat = round(float(c["latency"]), 5)
        p_id = str(c.get("parent") or "base")
        p_lat_raw = cands[p_id].get("latency") if (p_id != "base" and p_id in cands) else lb
        from_lat = round(float(p_lat_raw), 5) if scoring.is_num(p_lat_raw) else None

        kind = "plain"
        if from_lat is not None:
            if to_lat < from_lat - 1e-6:
                kind = "good"
            elif to_lat > from_lat + 1e-6:
                kind = "bad"
        row: dict[str, Any] = {"x": str(cid), "to": to_lat, "kind": kind, "node": str(cid)}
        if from_lat is not None:
            row["from"] = from_lat
        is_new_best = best_so_far is None or to_lat < best_so_far - 1e-6
        if is_new_best:
            best_so_far = to_lat
        if is_new_best or (scoring.is_num(lt) and to_lat <= float(lt)):
            row["label"] = f"{cid} ({c.get('tier') or '-'})"
            row["up"] = False
        rows.append(row)

    return {
        "id": "blockfit-latency-stems",
        "type": "stems",
        "title": "父代 → 子代单 Block 时延步进图",
        "overline": "blockfit · 谱系时延演化",
        "place": "charts",
        "order": 14,
        "span": 2,
        "height": 280,
        "data": {
            "y": {"label": "单 Block 时延 (ms)", "direction": "min"},
            "rows": rows,
        },
    }


def _fastest_bars_panel(ctx: ContextProtocol, *, span: int = 1) -> dict[str, Any] | None:
    """Leaderboard of fastest viable blocks vs baseline single-block latency."""
    s = ctx.state
    k, sig1 = _kappa(s), _sigma1(s)
    lb = (s.get("baseline") or {}).get("latency_ms")
    viable = [
        c
        for c in (s.get("cands") or {}).values()
        if scoring.is_num(c.get("latency")) and float(c["latency"]) > 0 and _is_viable_cand(c, k, sig1)
    ]
    if not viable:
        return None
    viable.sort(key=lambda c: float(c["latency"]))
    rows: list[dict[str, Any]] = []
    for c in viable[:10]:
        cid = str(c["id"])
        lat = round(float(c["latency"]), 5)
        g, src = scoring.gain_estimate(c, k)
        g_s = f"Δ{g:+.3g}@{src}" if g is not None else ""
        row: dict[str, Any] = {
            "label": f"{cid} [{c.get('tier') or '-'}] {_clip(c.get('title') or cid, 20)}",
            "value": lat,
            "node": cid,
        }
        if scoring.is_num(lb) and float(lb) > 0:
            pct = 100.0 * (lat - float(lb)) / float(lb)
            row["delta"] = {"text": f"{pct:+.0f}% {g_s}".strip()}
        rows.append(row)
    data: dict[str, Any] = {"direction": "min", "y": {"label": "单 Block 时延 (ms)", "direction": "min"}, "rows": rows}
    if scoring.is_num(lb):
        data["baseline"] = round(float(lb), 5)
    return {
        "id": "blockfit-fastest-bars",
        "type": "bars",
        "title": "有效候选最低时延排行",
        "overline": "blockfit · 时延榜",
        "place": "charts",
        "order": 15,
        "span": span,
        "data": data,
    }


def _clean_breakdown(raw: Any) -> dict[str, float]:
    if not isinstance(raw, Mapping):
        return {}
    return {str(k): float(v) for k, v in raw.items() if scoring.is_num(v)}


def _baseline_breakdown(s: Mapping[str, Any]) -> dict[str, float]:
    b = s.get("baseline") or {}
    bd_by_lr = b.get("breakdown2")
    if isinstance(bd_by_lr, Mapping) and bd_by_lr:
        ver = str(s.get("proto_ver") or 1)
        best_lr = (b.get("r2_best_lr") or {}).get(ver)
        if best_lr and isinstance(bd_by_lr.get(best_lr), Mapping):
            return _clean_breakdown(bd_by_lr[best_lr])
        first_map = next(iter(bd_by_lr.values()))
        return _clean_breakdown(first_map)
    return {}


def _regime_grouped_panel(ctx: ContextProtocol, *, span: int = 1) -> dict[str, Any] | None:
    """Compare Baseline vs top candidates across physical channel/SNR/coherence regimes."""
    s = ctx.state
    cfg = s["cfg"]
    base_bd = _baseline_breakdown(s)
    cands_with_bd = [
        c
        for c in (s.get("cands") or {}).values()
        if c.get("outcome") not in BAD_OUTCOMES
        and (_clean_breakdown(c.get("breakdown2")) or _clean_breakdown(c.get("breakdown1")))
    ]
    if not cands_with_bd:
        return None
    cands_with_bd.sort(
        key=lambda c: (
            0 if _clean_breakdown(c.get("breakdown2")) else 1,
            float(c["d"]) if scoring.is_num(c.get("d")) else 1e9,
        )
    )
    picked = cands_with_bd[:3]
    cand_bds = [
        (str(c["id"]), _clean_breakdown(c.get("breakdown2")) or _clean_breakdown(c.get("breakdown1"))) for c in picked
    ]

    regimes: list[str] = []
    for k_name in list(base_bd) + [k for _cid, mp in cand_bds for k in mp]:
        if k_name not in regimes:
            regimes.append(k_name)
    regimes = regimes[:6]
    if not regimes:
        return None

    systems: list[tuple[str, dict[str, float], str | None]] = []
    if base_bd and any(r in base_bd for r in regimes):
        systems.append(("基线", base_bd, None))
    for idx, (cid, mp) in enumerate(cand_bds):
        systems.append((f"{cid} (最优)" if idx == 0 else cid, mp, "primary" if idx == 0 else None))
    if len(systems) < 2 and len(cand_bds) == 1 and not base_bd:
        pass
    groups: list[dict[str, Any]] = []
    for reg in regimes:
        vals = [round(mp[reg], 5) if reg in mp else None for _lbl, mp, _role in systems]
        if any(v is not None for v in vals):
            groups.append({"label": reg, "values": vals})
    if not groups:
        return None
    series = [{"label": lbl, **({"role": role} if role else {})} for lbl, _mp, role in systems]
    return {
        "id": "blockfit-regime-grouped",
        "type": "grouped",
        "title": f"分物理工况 {cfg['metric']} 对比",
        "overline": "blockfit · 业务工况验证",
        "place": "charts",
        "order": 16,
        "span": span,
        "height": 280,
        "data": {
            "y": {"label": str(cfg["metric"]), "direction": str(cfg["direction"])},
            "series": series,
            "groups": groups,
        },
    }


# ---------------------------------------------------------------------------
# Tables, Brief Markdown, and Per-Node Drawer
# ---------------------------------------------------------------------------


def _cand_table(ctx: ContextProtocol) -> dict[str, Any] | None:
    s = ctx.state
    order = list(s.get("cand_order") or [])
    if not order:
        return None
    rows = []
    row_nodes: list[str | None] = []
    for cid in order[-80:][::-1]:
        c = s["cands"][cid]
        rv = c.get("review") or {}
        nov_txt = f"{rv['novelty']}/5" if scoring.is_num(rv.get("novelty")) else "-"
        row_nodes.append(str(cid))
        rows.append(
            [
                cid,
                c.get("lineage"),
                c.get("parent"),
                c.get("category"),
                nov_txt,
                _clip(c.get("title"), 38),
                _num(c.get("latency")),
                c.get("tier"),
                _num(c.get("gain1")),
                _num(c.get("gain2")),
                _num(c.get("gain_full")),
                _num(c.get("d"), 3),
                c.get("stage"),
                c.get("outcome") or "",
            ]
        )
    cols = [
        "候选",
        "谱系",
        "父代",
        "类别",
        "创新度",
        "标题",
        "时延 ms",
        "档",
        "ΔR1",
        "ΔR2",
        "Δ终训",
        "d",
        "阶段",
        "结果",
    ]
    return {
        "id": "blockfit-candidates",
        "type": "table",
        "title": "候选结构（业务创新度、三级指标与单 Block 时延明细）",
        "overline": "blockfit · 候选",
        "place": "tables",
        "order": 20,
        "span": 2,
        "data": {"columns": cols, "rows": rows, "row_nodes": row_nodes},
    }


def _lineage_table(ctx: ContextProtocol) -> dict[str, Any] | None:
    s = ctx.state
    if not s.get("lineage_order"):
        return None
    rows = []
    for lid in s["lineage_order"]:
        lin = s["lineages"][lid]
        ds = [
            float(s["cands"][c]["d"])
            for c in lin["cands"]
            if scoring.is_num(s["cands"][c].get("d")) and s["cands"][c].get("outcome") not in BAD_OUTCOMES
        ]
        lats = [
            float(s["cands"][c]["latency"])
            for c in lin["cands"]
            if scoring.is_num(s["cands"][c].get("latency")) and s["cands"][c].get("outcome") not in BAD_OUTCOMES
        ]
        inflight_in_lin = sum(
            1 for c in lin["cands"] if s["cands"][c].get("outcome") is None and s["cands"][c].get("stage") != "closed"
        )
        rows.append(
            [
                lid,
                lin["status"],
                _clip(lin["direction"].get("title"), 38),
                lin["direction"].get("category"),
                lin["n_eval"],
                inflight_in_lin,
                _num(min(lats), 4) if lats else None,
                _num(min(ds), 3) if ds else None,
                lin.get("stall", 0),
            ]
        )
    return {
        "id": "blockfit-lineages",
        "type": "table",
        "title": "搜索谱系（谱系内异步并发与最低时延）",
        "overline": "blockfit · 谱系",
        "place": "tables",
        "order": 21,
        "span": 2,
        "data": {
            "columns": ["谱系", "状态", "方向", "类别", "已评估", "谱系内在飞", "最低时延 ms", "最小 d", "停滞"],
            "rows": rows,
        },
    }


def _markdown_panel(ctx: ContextProtocol) -> dict[str, Any]:
    s = ctx.state
    cfg = s["cfg"]
    lb = s["baseline"].get("latency_ms")
    lt = latency_target(cfg, lb)
    proto = (s.get("calib") or {}).get("protocol") or {}
    auto_p = (s.get("calib") or {}).get("auto_plan") or {}
    lt_txt = f"{lt:.4g}" if scoring.is_num(lt) else "待定"
    lines = [
        (
            f"- **block**: `{ctx.inputs.get('block_target')}`（只测该单 block 时延，外部固定；"
            f"业务创新硬门槛 `novelty >= {cfg['min_novelty']}/5`）"
        ),
        (
            f"- **主指标**: `{cfg['metric']}`（{cfg['direction']}），终训验收需好于基线 "
            f"{cfg['acc_gain']:g}（{cfg['acc_gain_mode']}），2 seeds"
        ),
        f"- **单 block 时延**: 基线 {lb if lb is not None else '待测'} ms → 目标 {lt_txt} ms（引导目标）",
    ]
    if auto_p.get("t_full_est_s"):
        lines.append(f"- **自动耗时预估**: 完整训练约 `{auto_p['t_full_est_s']}s`（规模档 `{auto_p.get('regime')}`）")
    if proto.get("rung1"):
        r1, r2 = proto["rung1"], proto.get("rung2") or {}
        r1_txt = f"{r1.get('fraction')} 数据 × {r1.get('epochs')} ep（σ={_num(r1.get('sigma'), 4)}）"
        r2_txt = f"{r2.get('fraction')} × {r2.get('epochs')} ep（σ={_num(r2.get('sigma'), 4)}）"
        lines.append(f"- **多保真阶梯**: Rung1 = {r1_txt}；Rung2 = {r2_txt}；κ={_kappa(s):.2f}")
    dm = (s.get("domain") or {}).get("model") or {}
    bc = dm.get("business_context") if isinstance(dm, Mapping) else None
    ta = dm.get("task_anatomy") if isinstance(dm, Mapping) else None
    if isinstance(bc, Mapping) and bc.get("domain_and_scenario"):
        lines.append(f"- **代码挖掘业务场景**: {_clip(bc['domain_and_scenario'], 120)}")
    if isinstance(bc, Mapping) and bc.get("business_problem"):
        lines.append(f"- **代码挖掘核心问题**: {_clip(bc['business_problem'], 120)}")
    elif isinstance(ta, Mapping) and ta.get("problem"):
        lines.append(f"- **代码挖掘核心问题**: {_clip(ta['problem'], 100)}")
    chk = (s.get("domain") or {}).get("check") or {}
    if chk:
        lines.append(f"- **数据探针**: confirmed {chk.get('confirmed') or []}，refuted {chk.get('refuted') or []}")
    if s.get("diagnosis", {}).get("path"):
        lines.append(f"- **诊断书**: `{s['diagnosis']['path']}`")
    if s.get("notes"):
        lines.append("- **经验规则**:")
        lines.extend(f"  - 当 {n['trigger']} → {n['action']}" for n in s["notes"][:8])
    return {
        "id": "blockfit-brief",
        "type": "markdown",
        "title": "目标与代码逆向业务认识",
        "overline": "blockfit · 业务认识",
        "place": "overview",
        "order": 6,
        "span": 2,
        "data": {"text": "\n".join(lines)},
    }


def _publish_candidate_nodes(ctx: ContextProtocol) -> None:
    publish_node = getattr(ctx, "publish_node", None)
    if not callable(publish_node):
        return
    s = ctx.state
    k = _kappa(s)
    base_d = s.get("baseline") or {}
    base_ops = _ops_dict(base_d.get("ops"), base_d.get("latency_ms"))
    for cid in list(s.get("cand_order") or [])[-24:]:
        c = s["cands"][cid]
        g, src = scoring.gain_estimate(c, k)
        if g is None and not scoring.is_num(c.get("latency")):
            continue
        node_panels: list[dict[str, Any]] = []
        c_ops = _ops_dict(c.get("ops"), c.get("latency"))
        if c_ops:
            op_rows: list[dict[str, Any]] = []
            for op_name, val in sorted(c_ops.items(), key=lambda kv: kv[1], reverse=True)[:8]:
                r_item: dict[str, Any] = {"label": op_name, "value": round(val, 5)}
                if op_name in base_ops and base_ops[op_name] > 1e-6:
                    pct = 100.0 * (val - base_ops[op_name]) / base_ops[op_name]
                    r_item["delta"] = {"text": f"{pct:+.0f}% vs 基线"}
                op_rows.append(r_item)
            node_panels.append(
                {
                    "id": "node-ops",
                    "type": "bars",
                    "title": f"{cid} 单 Block 算子耗时分布 (ms)",
                    "data": {"direction": "min", "rows": op_rows},
                }
            )
        rv = c.get("review") or {}
        nov_val = f"{rv.get('novelty')}/5 (business_fit={rv.get('business_fit', True)})" if rv else "-"
        rows = [
            ["标题", _clip(c.get("title"), 60)],
            ["谱系 / 父代 / 参考", f"{c.get('lineage')} / {c.get('parent')} / {c.get('ref') or '-'}"],
            ["类别", c.get("category")],
            ["业务贴合与创新度", nov_val],
            ["业务依据", _clip((c.get("hyp") or {}).get("business_rationale") or rv.get("comment"), 80)],
            ["单 Block 时延 (ms)", _num(c.get("latency"))],
            ["时延分档", c.get("tier")],
            ["ΔR1 / ΔR2 / Δ终训", f"{_num(c.get('gain1'))} / {_num(c.get('gain2'))} / {_num(c.get('gain_full'))}"],
            ["综合增益", f"{g:.4g} ({src})" if g is not None else "-"],
            ["离验收框距离 d", _num(c.get("d"), 3)],
            ["算子瓶颈变化", _clip(c.get("bneck_diff"), 80)],
            ["物理机理诊断", c.get("mech_status")],
            ["晋级理由", _clip(c.get("promote_reason"), 60)],
        ]
        node_panels.append(
            {
                "id": "node-summary",
                "type": "table",
                "title": f"{cid} 候选详情",
                "data": {"columns": ["项", "值"], "rows": [[str(a), str(b)] for a, b in rows]},
            }
        )
        publish_node(cid, node_panels)


def publish_all(ctx: ContextProtocol) -> None:
    out: list[dict[str, Any]] = [
        _stats_panel(ctx),
        _graph_panel(ctx),
        _latency_progress_panel(ctx),
        _progress_panel(ctx),
        *_pareto_panels_by_rung(ctx),
        _markdown_panel(ctx),
    ]

    has_fast = best_latency_candidate(ctx) is not None and any(
        _is_viable_cand(c, _kappa(ctx.state), _sigma1(ctx.state)) for c in (ctx.state.get("cands") or {}).values()
    )
    has_regime = any(
        c.get("outcome") not in BAD_OUTCOMES
        and (_clean_breakdown(c.get("breakdown2")) or _clean_breakdown(c.get("breakdown1")))
        for c in (ctx.state.get("cands") or {}).values()
    )
    pair_span = 1 if (has_fast and has_regime) else 2
    optional_panels = (
        _op_breakdown_panel(ctx),
        _latency_stems_panel(ctx),
        _fastest_bars_panel(ctx, span=pair_span),
        _regime_grouped_panel(ctx, span=pair_span),
        _cand_table(ctx),
        _lineage_table(ctx),
    )
    out.extend(p for p in optional_panels if p is not None)

    ctx.publish(out)
    _publish_candidate_nodes(ctx)
