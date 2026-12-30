"""SimBridge Web Panels: goal-focused best-so-far curves, island comparisons, swimlane flow, and knowledge views."""

from __future__ import annotations

import urllib.parse
from collections.abc import Mapping, Sequence
from pathlib import Path, PurePosixPath
from typing import Any

from grove.api import ContextProtocol

from . import charter, islands, scoring
from . import state as st

# Deterministic semantic color role per island — shared across Gain curves, Process swimlanes, and Scatter groups.
ISLAND_ROLES: dict[str, str] = {
    "block_fit": "blue",
    "arch_nas": "violet",
    "data_feature": "teal",
    "unconstrained": "coral",
    "whitebox_algo": "amber",
    "loss_calib": "indigo",
    "graybox_hybrid": "lilac",
}
_PROXY_SERIES_ROLES: tuple[str, ...] = ("blue", "violet", "teal", "amber", "coral")
_FALLBACK_ISLAND_ROLES: tuple[str, ...] = ("blue", "violet", "teal", "coral", "amber", "indigo", "lilac")
_MAX_DOC_CHARS: int = 24000


def _island_role(island_id: str) -> str:
    if island_id in ISLAND_ROLES:
        return ISLAND_ROLES[island_id]
    idx = sum(ord(ch) for ch in island_id) % len(_FALLBACK_ISLAND_ROLES)
    return _FALLBACK_ISLAND_ROLES[idx]


ISLAND_BADGE: dict[str, str] = {
    "block_fit": "单块",
    "arch_nas": "NAS",
    "data_feature": "特征",
    "unconstrained": "摸高",
    "whitebox_algo": "白盒",
    "loss_calib": "Loss",
    "graybox_hybrid": "灰盒",
}


def _island_short(island_id: str) -> str:
    if not island_id or island_id == "baseline":
        return "起始基线"
    return str(islands.get_island_spec(island_id)["short"])


def _island_badge(island_id: str) -> str:
    if not island_id or island_id == "baseline":
        return "基线"
    return ISLAND_BADGE.get(island_id, _island_short(island_id)[:3])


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
        "training": ("完整训练中", 2, 6),
        "analysis_failed": ("仿真已落盘，复盘失败", 6, 6),
        "early_stopped": ("盘中早停止损", 2, 6),
        "prereg": ("离线Proxy锁分", 3, 6),
        "gating": ("仿真准入审核", 4, 6),
        "ready_fast_sim": ("待哨兵初筛", 4, 6),
        "fast_simulating": ("哨兵初筛中", 5, 6),
        "fast_sim_stopped": ("哨兵初筛止损", 5, 6),
        "ready_sim": ("待全场景终仿", 5, 6),
        "simulating": ("全场景终仿中", 5, 6),
        "monitoring": ("全场景终仿中", 5, 6),
        "analyzing": ("归因复盘中", 6, 6),
        "simulated": ("终仿完成", 6, 6),
        "failed": ("未通过门控", 6, 6),
    }
    lbl, idx, tot = table.get(stage, ("处理中", 1, 6))
    return {"label": lbl, "index": idx, "total": tot}


def _fmt_lat_badge(lat_ms: Any, base_lat: float | None) -> str:
    if not scoring.is_num(lat_ms) or float(lat_ms) <= 0.0:
        return ""
    lv = float(lat_ms)
    if base_lat and base_lat > 0.0:
        pct = 100.0 * (lv - base_lat) / base_lat
        return f"{lv:.3g}ms({pct:+.0f}%)"
    return f"{lv:.3g}ms"


def _run_id_of(ctx: ContextProtocol) -> str:
    run_id = getattr(getattr(ctx, "paths", None), "run_dir", None)
    return run_id.name if isinstance(run_id, Path) and run_id.name else ""


def _work_dl_url(ctx: ContextProtocol, rel_path: str) -> str:
    rid = _run_id_of(ctx)
    if not rid or not rel_path:
        return ""
    qs = urllib.parse.urlencode({"run_id": rid, "source": "work", "path": rel_path, "raw": 1})
    return f"/api/file?{qs}"


def _work_dl_link(ctx: ContextProtocol, rel_path: str, label: str | None = None) -> str:
    work_dir = getattr(getattr(ctx, "paths", None), "work_dir", None)
    if not isinstance(work_dir, Path) or not (work_dir / rel_path).is_file():
        return ""
    disp = label or f"下载 `{PurePosixPath(rel_path).name}`"
    url = _work_dl_url(ctx, rel_path)
    return f"[⬇ {disp}]({url})" if url else ""


def _read_doc_excerpt(path: Path, *, max_chars: int = _MAX_DOC_CHARS, dl_url: str = "") -> str:
    """Safely read a run-local Markdown artifact (trimmed cleanly if very large)."""
    try:
        if not path.is_file():
            return ""
        text = path.read_text(encoding="utf-8", errors="ignore").strip()
    except OSError:
        return ""
    if not text:
        return ""
    if len(text) > max_chars:
        tail = f"[⬇ 下载完整 `{path.name}`]({dl_url})" if dl_url else "完整文件位于上方链接节点产物中"
        return text[:max_chars].rstrip() + f"\n\n> *（文档过长已截断显示，{tail}）*"
    return text


def _has_real_bulletin_entries(text: str) -> bool:
    """Ignore an empty freshly-initialized bulletin header with no empirical entries yet."""
    if not text:
        return False
    body_lines = [
        ln.strip()
        for ln in text.splitlines()
        if ln.strip()
        and not ln.strip().startswith("#")
        and "Voluntary cross-island empirical" not in ln
        and "Append concise" not in ln
    ]
    return bool(body_lines)


def _node_href(ctx: ContextProtocol, node_id: str) -> str:
    rid = _run_id_of(ctx)
    return f"#/run/{rid}/node/{node_id}" if rid else f"#/node/{node_id}"


# ------------------------------------------------------------------
# 1. Full-Width KPI Row (dedicated single row on Charts + pinned Home/Overview KPIs)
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
        champ_cmp = f"{champ['id']} [{cst.get('tier', 'calibrating')}] 盲猜 {pp[0]}/{pp[1]}"

    base_s = f"基线={charter.fmt_num(base.get('sim_gain'))}" if scoring.is_num(base.get("sim_gain")) else "基线待测"
    wb_s = f" · 白盒={charter.fmt_num(wb['sim_gain'])}" if wb else ""
    best_cmp = (
        f"{best_m['id']}({_island_short(str(best_m.get('island') or ''))}) · {base_s}{wb_s}"
        if best_m
        else f"{base_s}{wb_s}"
    )

    lt = st.target_latency_ms(state)
    if best_lat_m:
        lb_txt = _fmt_lat_badge(best_lat_m.get("latency_ms"), base_lat)
        c_chk = st.case_regression_summary(state, best_lat_m)
        c_txt = "全场景达标✓" if c_chk["all_non_regressing"] else f"场景{c_chk['passed_n']}/{c_chk['checked_n']}"
        lat_val: float | str = round(float(best_lat_m["sim_gain"]), 5)
        lat_cmp = f"{best_lat_m['id']} · {lb_txt} · {c_txt}"
    else:
        lat_val = f"≤{lt:.3g}ms" if lt is not None else "未设硬限"
        lat_cmp = f"基线时延 {charter.fmt_num(base_lat)} ms" if base_lat else "等待时延读数"

    return {
        "id": "simbridge-stats",
        "type": "stats",
        "title": "核心目标达成总览",
        "span": 2,
        "order": 1,
        "data": {
            "items": [
                {
                    "id": "sim_benchmark",
                    "caption": "终仿完成数",
                    "value": len(sims),
                    "unit": "个终仿",
                    "pin": True,
                    "progress": True,
                    "compare": f"在训 {n_train} · 在仿 {n_sim} · 哨兵 {n_fast} · 早停 {n_early}",
                },
                {
                    "id": "best_sim_gain",
                    "caption": "全局最优仿真增益",
                    "value": round(float(best_m["sim_gain"]), 5) if best_m else "—",
                    "pin": True,
                    "best": True,
                    "metric": s_met,
                    "compare": best_cmp,
                },
                {
                    "id": "latency_compliant_best",
                    "caption": "时延达标最优增益",
                    "value": lat_val,
                    "pin": True,
                    "compare": lat_cmp,
                },
                {
                    "id": "best_proxy_corr",
                    "caption": "最优 Proxy 排序一致性 (τ)",
                    "value": champ_val,
                    "pin": True,
                    "compare": champ_cmp,
                },
            ]
        },
    }


# ------------------------------------------------------------------
# 2. Hero Chart #1: Global Best-So-Far Gain Curve + Multi-Island Comparison + Turning Points
# ------------------------------------------------------------------


def _island_best_series(
    state: dict[str, Any],
    sims: Sequence[Mapping[str, Any]],
    *,
    s_dir: str,
    s_met: str,
) -> list[dict[str, Any]]:
    """Build one distinct-colored best-so-far step curve per active island along the shared sim index."""
    total_n = len(sims)
    base_first = sims[0] if sims and sims[0].get("id") == "M000" else None
    base_gain = float(base_first["sim_gain"]) if base_first else None

    seen_islands: list[str] = []
    for m in sims:
        isl = str(m.get("island") or "")
        if isl and isl != "baseline" and isl not in seen_islands:
            seen_islands.append(isl)
    ordered = [iid for iid in state["cfg"]["enabled_islands"] if iid in seen_islands] + [
        iid for iid in seen_islands if iid not in state["cfg"]["enabled_islands"]
    ]

    series_out: list[dict[str, Any]] = []
    for iid in ordered:
        pts: list[list[Any]] = []
        if base_gain is not None:
            pts.append([1, round(base_gain, 5), "M000"])
        best_or: float | None = None
        best_raw: float | None = None
        best_mid = ""
        for idx, m in enumerate(sims, start=1):
            if str(m.get("island") or "") != iid:
                continue
            val = float(m["sim_gain"])
            v_or = scoring.orient(val, s_dir)
            if best_or is None or v_or > best_or:
                best_or = v_or
                best_raw = val
                best_mid = str(m["id"])
                pts.append([idx, round(val, 5), best_mid])
        if best_raw is None:
            continue
        if pts and pts[-1][0] < total_n:
            pts.append([total_n, round(best_raw, 5), best_mid])
        series_out.append(
            {
                "id": f"isl_{iid}",
                "name": _island_short(iid),
                "role": _island_role(iid),
                "draw": "step",
                "metric": s_met,
                "points": pts,
            }
        )
    return series_out


def _gain_progress_panel(state: dict[str, Any]) -> dict[str, Any] | None:
    """Global best-so-far gain step curve with per-island colored curves and turning-point annotations."""
    sims = st.simulated_models(state)
    if not sims:
        return None
    plumb = state.get("plumb") or {}
    s_met = str(plumb.get("sim_metric") or state["cfg"]["sim_metric"] or "sim_gain")
    s_dir = str(plumb.get("sim_direction") or state["cfg"]["sim_direction"])

    best_pts: list[list[Any]] = []
    attempts: list[list[Any]] = []
    milestones: list[dict[str, Any]] = []
    cur_best_or: float | None = None
    cur_best_raw = 0.0
    cur_best_mid = ""

    for idx, m in enumerate(sims, start=1):
        val = float(m["sim_gain"])
        mid = str(m["id"])
        isl = str(m.get("island") or "baseline")
        attempts.append([idx, round(val, 5), mid])
        v_or = scoring.orient(val, s_dir)
        if cur_best_or is None or v_or > cur_best_or + 1e-12:
            prev_or = cur_best_or
            cur_best_or = v_or
            cur_best_raw = val
            cur_best_mid = mid
            best_pts.append([idx, round(val, 5), mid])
            if mid != "M000" or len(sims) == 1:
                delta = (v_or - prev_or) if prev_or is not None else 0.0
                c_tag = st.clean_change_tag(
                    m.get("delta_vs_base") or m.get("change_tag") or m.get("title"),
                    fallback=mid,
                    max_len=14,
                )
                lbl = "M000 · 起始基线" if mid == "M000" else f"{mid}[{_island_badge(isl)}] {c_tag}"
                milestones.append(
                    {
                        "x": idx,
                        "y": round(val, 5),
                        "gain": round(abs(delta), 6) if prev_or is not None else 0.01,
                        "node": mid,
                        "label": lbl,
                        "delta_text": f"{delta:+.3g}" if prev_or is not None else "",
                        "role": _island_role(isl) if mid != "M000" else "baseline",
                    }
                )
    if best_pts and best_pts[-1][0] < len(sims):
        best_pts.append([len(sims), round(cur_best_raw, 5), cur_best_mid])
    if milestones:
        milestones[-1]["is_latest"] = True

    refs: list[dict[str, Any]] = []
    base = st.baseline_model(state)
    if base and scoring.is_num(base.get("sim_gain")):
        refs.append({"value": round(float(base["sim_gain"]), 5), "label": "起始基线 M000", "role": "baseline"})
    wb = st.wb_baseline(state)
    if wb:
        refs.append({"value": round(float(wb["sim_gain"]), 5), "label": f"内置白盒 ({wb['name']})", "role": "amber"})
    tgt = float(state["cfg"].get("target_sim_gain") or 0.0)
    if tgt > 0.0:
        refs.append({"value": round(tgt, 5), "label": "目标增益", "role": "good"})

    global_series = {
        "id": "best_sim",
        "name": "全局历史最优",
        "role": "primary",
        "draw": "step",
        "metric": s_met,
        "points": best_pts,
    }
    isl_series = _island_best_series(state, sims, s_dir=s_dir, s_met=s_met)

    base_data: dict[str, Any] = {
        "x": {"label": "全场景终仿完成次序", "kind": "index"},
        "y": {"label": s_met, "direction": s_dir, "metric": s_met},
        "attempts": attempts,
        "attempts_label": "各次终仿实测",
        "refs": refs,
    }
    if milestones:
        base_data["milestones"] = milestones[-12:]

    multi_data = {**base_data, "series": [global_series, *isl_series]}
    solo_data = {**base_data, "series": [global_series]}

    panel: dict[str, Any] = {
        "id": "simbridge-gain-progress",
        "type": "progress",
        "title": f"真实仿真增益历史最优曲线与各岛对比 ({s_met})",
        "span": 2,
        "height": 340,
        "order": 2,
        "data": multi_data,
    }
    if isl_series:
        panel["views"] = [
            {"label": "全局最优 · 分岛对比", "data": multi_data},
            {"label": "仅全局历史最优", "data": solo_data},
        ]
    return panel


# ------------------------------------------------------------------
# 3. Hero Chart #2: Unified Proxy Ranking Alignment (Best-So-Far Curve + Scatter + Bars)
# ------------------------------------------------------------------


def _proxy_scatter_view(
    state: dict[str, Any],
    sims: Sequence[Mapping[str, Any]],
    scores_map: Mapping[str, float],
    *,
    x_label: str,
    x_dir: str,
    s_met: str,
    s_dir: str,
) -> dict[str, Any] | None:
    paired = [m for m in sims if str(m["id"]) in scores_map and scoring.is_num(m.get("sim_gain"))]
    if len(paired) < 2:
        return None
    base = st.baseline_model(state)
    wb = st.wb_baseline(state)
    pts: list[dict[str, Any]] = []
    baseline_obj: dict[str, Any] | None = None
    for m in paired:
        mid = str(m["id"])
        xv = round(float(scores_map[mid]), 5)
        yv = round(float(m["sim_gain"]), 5)
        if mid == "M000" and len(paired) >= 3:
            baseline_obj = {"x": xv, "y": yv, "label": "起始基线 M000"}
            continue
        pts.append(
            {
                "id": mid,
                "node": mid,
                "label": mid if len(paired) <= 18 else "",
                "x": xv,
                "y": yv,
                "group": _island_short(str(m.get("island") or "baseline")),
                "front": False,
            }
        )
    if not pts:
        return None
    data: dict[str, Any] = {
        "x": {"label": x_label, "direction": x_dir},
        "y": {"label": s_met, "direction": s_dir, "metric": s_met},
        "points": pts,
    }
    if baseline_obj is not None:
        data["baseline"] = baseline_obj
    elif base and str(base.get("id")) in scores_map and scoring.is_num(base.get("sim_gain")):
        data["baseline"] = {
            "x": round(float(scores_map[str(base["id"])]), 5),
            "y": round(float(base["sim_gain"]), 5),
            "label": "起始基线 M000",
        }
    if wb:
        data["refs"] = [{"y": round(float(wb["sim_gain"]), 5), "label": f"内置白盒 ({wb['name']})", "role": "amber"}]
    return data


def _proxy_bars_view(state: dict[str, Any]) -> dict[str, Any] | None:
    board = st.refresh_proxy_leaderboard(state)
    gap = st.raw_train_gap_stats(state)
    raw_tau = float(gap["tau"]) if scoring.is_num(gap.get("tau")) else None
    rows: list[dict[str, Any]] = []
    if raw_tau is not None:
        rows.append({"label": "RAW_TRAIN (原训练)", "value": round(raw_tau, 4), "role": "amber"})
    for idx, p in enumerate(board[:10]):
        ps = p.get("stats") or {}
        if not scoring.is_num(ps.get("effective_corr")):
            continue
        pp = ps.get("prospective_pairs") or [0, 0]
        pid = str(p["id"])
        short_pid = pid.split("_", 1)[0] if len(pid) > 10 else pid
        p_name = st.clean_change_tag(p.get("name"), fallback=pid, max_len=9)
        bar_lbl = f"{short_pid} · {p_name}" if p_name and p_name != pid else pid[:16]
        row: dict[str, Any] = {
            "label": bar_lbl,
            "value": round(float(ps["effective_corr"]), 4),
            "node": pid,
        }
        if idx == 0:
            row["role"] = "primary"
        if pp[1] > 0:
            row["delta"] = {"text": f"盲猜 {pp[0]}/{pp[1]}", "role": "good" if pp[0] == pp[1] else "dim"}
        rows.append(row)
    if not rows:
        return None
    data: dict[str, Any] = {
        "direction": "max",
        "sort": True,
        "y": {"label": "综合排序一致性 (Kendall τ)", "direction": "max"},
        "rows": rows,
    }
    if raw_tau is not None and raw_tau >= 0.0:
        data["baseline"] = round(raw_tau, 4)
        data["baseline_label"] = "原训练指标"
    return data


def _proxy_comparison_series(
    proxies: Mapping[str, Any],
    per_proxy_pts: Mapping[str, list[list[Any]]],
    cur_pts: list[list[Any]],
    *,
    any_dip: bool,
) -> list[dict[str, Any]]:
    if len(per_proxy_pts) >= 2:
        ranked_pids = sorted(per_proxy_pts, key=lambda k: per_proxy_pts[k][-1][1], reverse=True)[:4]
        out: list[dict[str, Any]] = []
        for idx, ppid in enumerate(ranked_pids):
            p_obj = proxies.get(ppid) or {}
            pname = st.clean_change_tag(p_obj.get("name"), fallback=ppid, max_len=12)
            out.append(
                {
                    "id": f"proxy_{ppid}",
                    "name": f"{ppid} ({pname})" if pname != ppid else ppid,
                    "role": _PROXY_SERIES_ROLES[idx % len(_PROXY_SERIES_ROLES)],
                    "draw": "line",
                    "points": per_proxy_pts[ppid],
                }
            )
        return out
    if any_dip:
        return [{"id": "proxy_current", "name": "当轮最优实测 τ", "role": "neutral", "draw": "line", "points": cur_pts}]
    return []


def _proxy_best_curve_data(state: dict[str, Any]) -> dict[str, Any] | None:
    """Monotonic historical best-so-far Proxy ranking consistency curve with turning-point pills."""
    hist = [
        h
        for h in (state.get("proxy_history") or ())
        if isinstance(h, Mapping) and scoring.is_num(h.get("best_corr"))
    ]
    if not hist:
        return None
    proxies = state.get("proxies") or {}
    best_pts: list[list[Any]] = []
    cur_pts: list[list[Any]] = []
    attempts: list[list[Any]] = []
    milestones: list[dict[str, Any]] = []
    per_proxy_pts: dict[str, list[list[Any]]] = {}

    run_best: float | None = None
    run_best_pid = ""
    any_dip = False
    for h in hist:
        step = int(h["step"])
        val = round(float(h["best_corr"]), 4)
        pid = str(h.get("proxy_id") or "")
        attempts.append([step, val, pid or None])
        cur_pts.append([step, val, pid or None])
        if run_best is None or val > run_best + 1e-9:
            prev = run_best
            run_best = val
            run_best_pid = pid
            best_pts.append([step, val, pid or None])
            p_obj = proxies.get(pid) if pid in proxies else {}
            pname = str(h.get("proxy_name") or st.clean_change_tag((p_obj or {}).get("name"), fallback=pid, max_len=14))
            lbl = f"{pid} · {pname}" if pname and pname != pid else (pid or f"第{step}轮")
            delta = (val - prev) if prev is not None else None
            milestones.append(
                {
                    "x": step,
                    "y": val,
                    "gain": round(abs(delta), 4) if delta is not None else 0.05,
                    "node": pid or None,
                    "label": lbl,
                    "delta_text": f"{delta:+.2f}" if delta is not None else f"τ={val:.2f}",
                    "role": "primary",
                }
            )
        elif val < run_best - 1e-9:
            any_dip = True
        pp_map = h.get("per_proxy")
        if isinstance(pp_map, Mapping):
            for ppid, pval in pp_map.items():
                if scoring.is_num(pval):
                    per_proxy_pts.setdefault(str(ppid), []).append([step, round(float(pval), 4), str(ppid)])

    last_step = int(hist[-1]["step"])
    if best_pts and best_pts[-1][0] < last_step and run_best is not None:
        best_pts.append([last_step, run_best, run_best_pid or None])
    if milestones:
        milestones[-1]["is_latest"] = True

    series: list[dict[str, Any]] = [
        {
            "id": "proxy_best_so_far",
            "name": "历史最优 Proxy 一致性",
            "role": "primary",
            "draw": "step",
            "points": best_pts,
        },
        *_proxy_comparison_series(proxies, per_proxy_pts, cur_pts, any_dip=any_dip),
    ]

    gap = st.raw_train_gap_stats(state)
    refs: list[dict[str, Any]] = []
    if scoring.is_num(gap.get("tau")):
        refs.append({"value": round(float(gap["tau"]), 4), "label": "原训练指标基线 (RAW_TRAIN)", "role": "amber"})
    tgt_corr = float(state["cfg"].get("target_rank_corr") or 0.0)
    if tgt_corr > 0.0:
        refs.append({"value": round(tgt_corr, 4), "label": "目标一致性", "role": "good"})

    data: dict[str, Any] = {
        "x": {"label": "Proxy 校验与仿真对账轮次", "kind": "index"},
        "y": {"label": "排序一致性 (Kendall τ)", "direction": "max"},
        "series": series,
        "attempts": attempts,
        "attempts_label": "每轮实测一致性",
        "refs": refs,
    }
    if milestones:
        data["milestones"] = milestones[-10:]
    return data


def _proxy_alignment_panel(state: dict[str, Any]) -> dict[str, Any] | None:
    """Unified Proxy alignment center: Best-so-far τ curve + Best Proxy scatter + Proxy bars + Raw GAP scatter."""
    sims = st.simulated_models(state)
    plumb = state.get("plumb") or {}
    s_met = str(plumb.get("sim_metric") or state["cfg"]["sim_metric"] or "sim_gain")
    s_dir = str(plumb.get("sim_direction") or state["cfg"]["sim_direction"])
    t_met = str(plumb.get("train_metric") or state["cfg"]["train_metric"] or "train_metric")
    t_dir = str(plumb.get("train_direction") or state["cfg"]["train_direction"])

    curve_data = _proxy_best_curve_data(state)
    champ = st.best_proxy(state)
    proxy_scatter: dict[str, Any] | None = None
    if champ is not None:
        p_scores = {
            str(m["id"]): float((champ.get("scores") or {}).get(m["id"], (m.get("prereg") or {}).get(champ["id"])))
            for m in sims
            if scoring.is_num((champ.get("scores") or {}).get(m["id"]))
            or scoring.is_num((m.get("prereg") or {}).get(champ["id"]))
        }
        proxy_scatter = _proxy_scatter_view(
            state,
            sims,
            p_scores,
            x_label=f"最优 Proxy ({champ['id']}) 离线打分",
            x_dir=str(champ.get("direction") or "max"),
            s_met=s_met,
            s_dir=s_dir,
        )

    raw_map = {str(m["id"]): float(m["train_val"]) for m in sims if scoring.is_num(m.get("train_val"))}
    raw_scatter = _proxy_scatter_view(
        state,
        sims,
        raw_map,
        x_label=f"原训练指标 ({t_met})",
        x_dir=t_dir,
        s_met=s_met,
        s_dir=s_dir,
    )
    bars_data = _proxy_bars_view(state)

    views: list[dict[str, Any]] = []
    if curve_data is not None:
        views.append({"label": "历史最优一致性曲线", "type": "progress", "data": curve_data})
    if proxy_scatter is not None and champ is not None:
        views.append({"label": f"最优 Proxy 对账 ({champ['id']})", "type": "scatter", "data": proxy_scatter})
    if bars_data is not None and len(bars_data["rows"]) >= 2:
        views.append({"label": "各 Proxy 排行", "type": "bars", "data": bars_data})
    if raw_scatter is not None:
        views.append({"label": f"原训练指标 GAP ({t_met})", "type": "scatter", "data": raw_scatter})

    if not views:
        return None
    primary_view = views[0]
    panel: dict[str, Any] = {
        "id": "simbridge-proxy-progress",
        "type": primary_view["type"],
        "title": "离线 Proxy 与真实仿真排序一致性演进及对账",
        "span": 2,
        "height": 340,
        "order": 3,
        "data": primary_view["data"],
    }
    if len(views) >= 2:
        panel["views"] = views
    return panel


# ------------------------------------------------------------------
# 4. Hero Chart #3: Gain x Latency Pareto Frontier (proper scatter + island groups + Overview split)
# ------------------------------------------------------------------


def _build_pareto_scatter_data(
    state: Mapping[str, Any],
    pool: Sequence[Mapping[str, Any]],
    *,
    gain_key: str,
    y_label: str,
    s_dir: str,
    s_met: str,
) -> dict[str, Any] | None:
    """Build island-colored Pareto scatter with frontier labels, M000 baseline diamond, and latency constraint."""
    valid = [
        dict(m)
        for m in pool
        if scoring.is_num(m.get("latency_ms")) and float(m["latency_ms"]) > 0.0 and scoring.is_num(m.get(gain_key))
    ]
    if not valid:
        return None
    front = st.pareto_frontier_models(valid, sim_direction=s_dir, gain_key=gain_key)
    front_ids = {str(m["id"]) for m in front}
    non_m0 = [m for m in valid if str(m["id"]) != "M000"]

    baseline_obj: dict[str, Any] | None = None
    base = st.baseline_model(state)
    if (
        base
        and scoring.is_num(base.get("latency_ms"))
        and float(base["latency_ms"]) > 0.0
        and scoring.is_num(base.get(gain_key))
    ):
        baseline_obj = {
            "x": round(float(base["latency_ms"]), 5),
            "y": round(float(base[gain_key]), 5),
            "label": "起始基线 M000",
        }

    # Keep M000 purely as the baseline diamond once candidates exist (unless M000 is the sole point or on front)
    pts_source = [m for m in valid if not (str(m["id"]) == "M000" and non_m0 and "M000" not in front_ids)]
    show_non_front_ids = sum(1 for m in pts_source if str(m["id"]) not in front_ids) <= 12
    pts: list[dict[str, Any]] = []
    for m in pts_source:
        mid = str(m["id"])
        is_front = mid in front_ids
        delta_tag = st.clean_change_tag(
            m.get("delta_vs_base") or m.get("change_tag") or m.get("title"),
            fallback="基线" if mid == "M000" else mid,
            max_len=16,
        )
        lbl = f"{mid} · {delta_tag}" if is_front else (mid if show_non_front_ids else "")
        pts.append(
            {
                "id": mid,
                "node": mid,
                "label": lbl,
                "x": round(float(m["latency_ms"]), 5),
                "y": round(float(m[gain_key]), 5),
                "group": _island_short(str(m.get("island") or "baseline")),
                "front": is_front,
            }
        )
    if not pts:
        return None

    data: dict[str, Any] = {
        "x": {"label": "模型推理时延 (ms)", "direction": "min", "unit": "ms"},
        "y": {"label": y_label, "direction": s_dir, "metric": s_met},
        "points": pts,
    }
    if baseline_obj is not None and not any(p["id"] == "M000" for p in pts):
        data["baseline"] = baseline_obj

    lt = st.target_latency_ms(state)
    lat_red = float(state["cfg"].get("latency_reduction") or 0.0)
    if lt is not None and lat_red > 0.0:
        data["constraint"] = {
            "at_most": True,
            "value": round(lt, 5),
            "label": f"≤{lt:.3g}ms (-{lat_red * 100:.0f}%)",
        }

    refs: list[dict[str, Any]] = []
    wb = st.wb_baseline(state)
    if wb and gain_key == "sim_gain":
        refs.append({"y": round(float(wb["sim_gain"]), 5), "label": f"内置白盒 ({wb['name']})", "role": "amber"})
    if refs:
        data["refs"] = refs
    return data


def _pareto_frontier_panel(state: dict[str, Any]) -> dict[str, Any] | None:
    """Gain x Latency Pareto frontier scatter (Full Sim / Fast Sentinel Sim views, pairs in Overview split)."""
    plumb = state.get("plumb") or {}
    s_met = str(plumb.get("sim_metric") or state["cfg"]["sim_metric"] or "sim_gain")
    s_dir = str(plumb.get("sim_direction") or state["cfg"]["sim_direction"])

    full_data = _build_pareto_scatter_data(
        state,
        st.simulated_models(state),
        gain_key="sim_gain",
        y_label=f"全场景真实仿真 {s_met}",
        s_dir=s_dir,
        s_met=s_met,
    )
    fast_data = _build_pareto_scatter_data(
        state,
        st.fast_sim_models(state),
        gain_key="fast_sim_gain",
        y_label=f"哨兵初筛仿真 {s_met}",
        s_dir=s_dir,
        s_met=s_met,
    )
    views: list[dict[str, Any]] = []
    if full_data is not None:
        views.append({"label": "全场景终仿前沿", "data": full_data})
    if fast_data is not None:
        views.append({"label": "哨兵初筛前沿", "data": fast_data})

    primary = full_data or fast_data
    if primary is None:
        return None
    panel: dict[str, Any] = {
        "id": "simbridge-pareto-front",
        "type": "scatter",
        "title": f"增益 × 推理时延 帕累托前沿 ({s_met})",
        "place": "charts",
        "span": 2,
        "height": 340,
        "order": 4,
        "data": primary,
    }
    if len(views) >= 2:
        panel["views"] = views
    return panel


# ------------------------------------------------------------------
# 5. Case Non-Regression Heatmap (Delta vs M000 default + Absolute view)
# ------------------------------------------------------------------


def _case_heatmap_panel(state: dict[str, Any]) -> dict[str, Any] | None:
    sims = st.simulated_models(state)
    s_dir = str((state.get("plumb") or {}).get("sim_direction") or state["cfg"]["sim_direction"])
    case_stats = scoring.case_variance_shares(sims, sim_direction=s_dir)
    if len(sims) < 2 or len(case_stats) < 2:
        return None
    cols = [str(c["case"]) for c in case_stats[:16]]
    rows = [f"{m['id']} · {st.clean_change_tag(m.get('change_tag') or m.get('title'), max_len=10)}" for m in sims]
    row_nodes = [str(m["id"]) for m in sims]
    abs_vals = [
        [
            round(float(m["cases"][c]), 4)
            if isinstance(m.get("cases"), Mapping) and scoring.is_num(m["cases"].get(c))
            else None
            for c in cols
        ]
        for m in sims
    ]
    abs_data: dict[str, Any] = {
        "rows": rows,
        "row_nodes": row_nodes,
        "columns": cols,
        "values": abs_vals,
        "direction": s_dir,
        "annotate": True,
    }

    base = st.baseline_model(state) or {}
    b_cases = base.get("cases") if isinstance(base.get("cases"), Mapping) else {}
    non_m0 = [m for m in sims if m["id"] != "M000"]
    delta_data: dict[str, Any] | None = None
    if b_cases and non_m0:
        d_rows = [
            f"{m['id']} · {st.clean_change_tag(m.get('change_tag') or m.get('title'), max_len=10)}" for m in non_m0
        ]
        d_nodes = [str(m["id"]) for m in non_m0]
        d_vals = [
            [
                round(scoring.orient(float(m["cases"][c]), s_dir) - scoring.orient(float(b_cases[c]), s_dir), 4)
                if isinstance(m.get("cases"), Mapping)
                and scoring.is_num(m["cases"].get(c))
                and scoring.is_num(b_cases.get(c))
                else None
                for c in cols
            ]
            for m in non_m0
        ]
        delta_data = {
            "rows": d_rows,
            "row_nodes": d_nodes,
            "columns": cols,
            "values": d_vals,
            "direction": "max",
            "annotate": True,
        }

    primary = delta_data or abs_data
    panel: dict[str, Any] = {
        "id": "simbridge-case-heatmap",
        "type": "heatmap",
        "title": "全场景不掉点核验矩阵（方案 × 场景）",
        "place": "charts",
        "span": 2,
        "order": 5,
        "data": primary,
    }
    if delta_data is not None:
        panel["views"] = [
            {"label": "相对基线 M000 差值 (≥0 达标)", "data": delta_data},
            {"label": "各场景绝对得分", "data": abs_data},
        ]
    return panel


# ------------------------------------------------------------------
# 6. Overview Panels: Island Summary + Accumulated Knowledge + Domain Background
# ------------------------------------------------------------------


def _islands_overview_panel(state: dict[str, Any]) -> dict[str, Any]:
    """Concise live status & lead-solution table for every enabled island."""
    isl_board = islands.island_leaderboard(state)
    s_dir = str((state.get("plumb") or {}).get("sim_direction") or state["cfg"]["sim_direction"])
    front_ids = {m["id"] for m in st.pareto_frontier_models(st.simulated_models(state), sim_direction=s_dir)}
    rows: list[list[Any]] = []
    row_nodes: list[str | None] = []

    for r in isl_board:
        stopped_n = r["early_stopped_n"] + r["fast_stopped_n"]
        prog = (
            f"终仿{r['simulated_n']}"
            + (f" · 在训{r['training_n']}" if r["training_n"] else "")
            + (f" · 在仿{r['inflight_sim_n']}" if r["inflight_sim_n"] else "")
            + (f" · 提案{r['proposed_n']}" if r["proposed_n"] else "")
            + (f" · 止损{stopped_n}" if stopped_n else "")
        )
        dm0 = f"{r['improvement_vs_m000']:+.4g}" if scoring.is_num(r.get("improvement_vs_m000")) else "—"
        dwb = f" / 白盒 {r['improvement_vs_wb']:+.4g}" if scoring.is_num(r.get("improvement_vs_wb")) else ""
        delta_col = f"基线 {dm0}{dwb}" if dm0 != "—" else "待终仿"

        if scoring.is_num(r.get("best_latency_ms")):
            pct_s = f" ({r['best_lat_delta_pct']:+.0f}%)" if scoring.is_num(r.get("best_lat_delta_pct")) else ""
            lat_col = f"{float(r['best_latency_ms']):.3g} ms{pct_s}"
        else:
            lat_col = "免训直出" if not r["needs_train"] else "—"

        b_id = r.get("best_model_id")
        front_badge = " ★前沿" if (b_id and b_id in front_ids) else ""
        cases_col = "全达标 ✓" if (b_id and r.get("best_all_cases_pass")) else ("局部优化" if b_id else "—")
        rep_id = r.get("rep_model_id")
        rep_col = f"{rep_id}{front_badge} · {r['rep_change_tag']}" if rep_id else "待派单"

        rows.append(
            [
                f"{r['short']}",
                prog,
                round(float(r["best_sim_gain"]), 4) if scoring.is_num(r.get("best_sim_gain")) else None,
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
        "title": "各异构探索岛进展与领跑方案",
        "place": "overview",
        "span": 2,
        "order": 1,
        "data": {
            "columns": [
                "探索岛",
                "流水线状态",
                "岛内最高增益",
                "双基线对比",
                "最优时延",
                "全场景不掉点",
                "领跑方案与核心改动",
            ],
            "rows": rows,
            "row_nodes": row_nodes,
            "highlight": 2,
            "direction_col": 2,
            "direction": s_dir,
        },
    }


def _collect_empirical_lessons(state: dict[str, Any]) -> list[tuple[str, str, str, str]]:
    """Collect distilled lessons as ``(kind_tag, model_id, headline, detail)`` from evaluated/stopped models."""
    base = st.baseline_model(state) or {}
    base_gain = float(base["sim_gain"]) if scoring.is_num(base.get("sim_gain")) else None
    s_dir = str((state.get("plumb") or {}).get("sim_direction") or state["cfg"]["sim_direction"])
    models = state.get("models") or {}
    lessons: list[tuple[str, str, str, str]] = []

    for mid in state.get("model_order") or ():
        if mid == "M000":
            continue
        m = models[mid]
        stage = str(m.get("stage") or "")
        isl = _island_short(str(m.get("island") or ""))
        tag = st.clean_change_tag(m.get("change_tag") or m.get("title"), fallback=mid, max_len=18)
        summary = str(m.get("analysis_summary") or "").strip()
        hint = str(m.get("island_next_hint") or "").strip()

        if stage in ("simulated", "analysis_failed") and scoring.is_num(m.get("sim_gain")):
            gv = float(m["sim_gain"])
            delta = (scoring.orient(gv, s_dir) - scoring.orient(base_gain, s_dir)) if base_gain is not None else None
            verdict = str(m.get("verdict_tag") or "").upper()
            if verdict in ("GAIN", "BREAKTHROUGH", "FRONTIER") or (delta is not None and delta > 1e-4):
                kind = "正向"
            elif verdict in ("DROP", "REGRESS") or (delta is not None and delta < -1e-4):
                kind = "退步"
            else:
                kind = "持平"
            d_txt = f" ({delta:+.4g})" if delta is not None else ""
            body = summary or f"终仿 {charter.fmt_num(gv, 4)}"
            if hint:
                body += f" → 下一步：{hint}"
            lessons.append((kind, str(mid), f"{mid} [{isl}] {tag}{d_txt}", body))
        elif stage == "early_stopped":
            reason = str(m.get("early_stop_reason") or summary or "训练轨迹不佳早停")
            lessons.append(("早停", str(mid), f"{mid} [{isl}] {tag}", reason))
        elif stage == "fast_sim_stopped":
            reason = summary or f"哨兵初筛止损 ({charter.fmt_num(m.get('fast_sim_gain'), 4)})"
            lessons.append(("哨兵止损", str(mid), f"{mid} [{isl}] {tag}", reason))
    return lessons


def _knowledge_summary_markdown(ctx: ContextProtocol, *, has_bulletin: bool, has_report: bool) -> str:
    """Evotrias-style accumulated experience & root-cause hypotheses card rendered directly on Overview."""
    s = ctx.state
    lessons = _collect_empirical_lessons(s)
    hyps = [h for h in (s.get("hypotheses") or ()) if isinstance(h, Mapping) and h.get("claim")]
    proxy_notes = [
        (str(m["id"]), str(m["proxy_feedback"]).strip())
        for m in (s.get("models") or {}).values()
        if str(m.get("proxy_feedback") or "").strip()
    ]
    links: list[str] = []
    if int(s.get("director_turn") or 0) > 0 or s.get("director_busy"):
        links.append(f"[调度中枢与假设全表 ↗]({_node_href(ctx, 'director')})")
    ms_order = list(s.get("milestone_order") or ())
    if ms_order:
        latest_r = str(ms_order[-1])
        links.append(f"[最新阶段汇报 {latest_r} ↗]({_node_href(ctx, latest_r)})")
    bul_dl = _work_dl_link(ctx, "commons/bulletin.md", "下载 `bulletin.md`")
    if bul_dl:
        links.append(bul_dl)
    if has_bulletin:
        links.append("上方标签可直阅 `bulletin.md` 原文")
    if has_report:
        links.append("可切至「最新阶段汇报」")

    lines: list[str] = []
    if links:
        lines.append(" · ".join(links))
        lines.append("")

    if lessons:
        pos_n = sum(1 for k, *_ in lessons if k == "正向")
        neg_n = sum(1 for k, *_ in lessons if k == "退步")
        stop_n = sum(1 for k, *_ in lessons if k in ("早停", "哨兵止损"))
        lines.append(f"共沉淀 **{len(lessons)}** 条实证经验（正向 `{pos_n}` · 退步 `{neg_n}` · 止损 `{stop_n}`）：")
        lines.append("")
        for kind, mid, head, body in lessons[-8:]:
            lines.append(f"- **[{kind}] [{head}]({_node_href(ctx, mid)})**：{body}")
    else:
        lines.append("尚无终仿或止损沉淀经验。随着各岛完成全场景终仿归因或早停止损，规律会自动蒸馏并汇入此处。")

    if hyps:
        lines.append("")
        lines.append(f"#### GAP 根因假设库（共 {len(hyps)} 条）")
        status_zh = {"confirmed": "已证实", "refuted": "已证伪", "testing": "验证中", "proposed": "待验证"}
        for h in hyps[-6:]:
            st_lbl = status_zh.get(str(h.get("status") or "").lower(), str(h.get("status") or "验证中"))
            ev_txt = f" — *{h['evidence']}*" if h.get("evidence") else ""
            lines.append(f"- **[{st_lbl}] `{h.get('id', '')}`**：{h['claim']}{ev_txt}")

    if proxy_notes:
        lines.append("")
        lines.append("#### Proxy 对账反馈")
        for mid, fb in proxy_notes[-4:]:
            lines.append(f"- `{mid}`：{fb}")

    return "\n".join(lines)


def _knowledge_panel(ctx: ContextProtocol) -> dict[str, Any]:
    """Direct Overview experience & lessons panel (like EvoTrias Notes), with switchable bulletin & milestone views."""
    s = ctx.state
    bulletin_rel = "commons/bulletin.md"
    bulletin_path = Path(ctx.paths.work_dir) / bulletin_rel
    raw_bulletin = _read_doc_excerpt(bulletin_path, dl_url=_work_dl_url(ctx, bulletin_rel))
    bulletin_md = raw_bulletin if _has_real_bulletin_entries(raw_bulletin) else ""
    bul_dl = _work_dl_link(ctx, bulletin_rel, "下载 `bulletin.md`")
    if bulletin_md and bul_dl:
        bulletin_md = f"{bul_dl}\n\n{bulletin_md}"
    report_md = str(s.get("latest_report_md") or "").strip()

    summary_md = _knowledge_summary_markdown(ctx, has_bulletin=bool(bulletin_md), has_report=bool(report_md))
    views: list[dict[str, Any]] = [{"label": "沉淀经验与根因", "data": {"text": summary_md}}]
    if bulletin_md:
        views.append({"label": "公共阅览室 (bulletin.md)", "data": {"text": bulletin_md}})
    if report_md:
        views.append({"label": "最新阶段汇报", "data": {"text": report_md}})

    panel: dict[str, Any] = {
        "id": "simbridge-knowledge",
        "type": "markdown",
        "title": "沉淀经验与 GAP 根因知识库",
        "place": "overview",
        "span": 2,
        "order": 2,
        "data": {"text": summary_md},
    }
    if len(views) >= 2:
        panel["views"] = views
    return panel


def _domain_background_summary_markdown(ctx: ContextProtocol, *, has_full_doc: bool) -> str:
    s = ctx.state
    dom = s.get("domain_bg") or {}
    ver = int(dom.get("version") or 0)
    dom_state = str(dom.get("state") or "pending")
    blocks = [b for b in (dom.get("blocks") or ()) if isinstance(b, Mapping) and b.get("name")]
    sents = st.pick_sentinel_cases(s)
    lt = st.target_latency_ms(s)
    cases_n = len(s.get("case_ids") or ())
    dom_path = dom.get("path") or (Path(ctx.paths.work_dir) / "commons" / "domain_background.md")

    head_links = [f"[打开 `domain_bg` 节点与下载文件 ↗]({_node_href(ctx, 'domain_bg')})"]
    for rel, lbl in (
        ("commons/domain_background.md", "下载 `domain_background.md`"),
        ("commons/domain_map.json", "下载 `domain_map.json`"),
    ):
        dl = _work_dl_link(ctx, rel, lbl)
        if dl:
            head_links.append(dl)
    if has_full_doc:
        head_links.append("上方标签可直阅 `domain_background.md` 原文")
    lines: list[str] = [" · ".join(head_links), ""]

    if ver > 0 or dom.get("summary"):
        lines.append(f"- **业务与信号链路摘要 (`v{max(1, ver)}`)**：{dom.get('summary') or '已就绪'}")
    elif dom_state == "running":
        lines.append("- **状态**：正在逆向梳理双库代码、多 Block 信号物理含义与下游仿真场景…")
    else:
        lines.append("- **状态**：等待契约勘察完成后自动梳理共享业务与物理背景 (`domain_background.md`)。")

    meta_parts: list[str] = []
    if sents:
        meta_parts.append(f"哨兵场景 `{', '.join(sents)}`")
    if cases_n:
        meta_parts.append(f"冻结全量场景 `{cases_n}` 个")
    if lt is not None:
        meta_parts.append(f"时延锚点 `≤ {lt:.3g}ms`")
    if meta_parts:
        lines.append(f"- **关键约束与锚点**：{' · '.join(meta_parts)}")
    lines.append(f"- **共享文档路径**：`{dom_path}`")

    if blocks:
        lines.append("")
        lines.append("| Block / 模块 | 代码位置 | 业务与物理职责 | 耗时与精度瓶颈 |")
        lines.append("|---|---|---|---|")
        for b in blocks[:12]:
            name = str(b.get("name") or "").replace("|", "/")
            path = str(b.get("path") or "—").replace("|", "/")
            role = str(b.get("role") or "—").replace("|", "/")
            bneck = str(b.get("bottleneck") or "—").replace("|", "/")
            lines.append(f"| **{name}** | `{path}` | {role} | {bneck} |")
    return "\n".join(lines)


def _domain_background_panel(ctx: ContextProtocol) -> dict[str, Any]:
    """Direct Overview business & physics background panel with switchable full ``domain_background.md`` view."""
    dom = ctx.state.get("domain_bg") or {}
    dom_rel = "commons/domain_background.md"
    raw_path = dom.get("path") or (Path(ctx.paths.work_dir) / dom_rel)
    full_md = _read_doc_excerpt(Path(str(raw_path)), dl_url=_work_dl_url(ctx, dom_rel))
    dom_dl = _work_dl_link(ctx, dom_rel, "下载 `domain_background.md`")
    if full_md and dom_dl:
        full_md = f"{dom_dl}\n\n{full_md}"
    summary_md = _domain_background_summary_markdown(ctx, has_full_doc=bool(full_md))

    panel: dict[str, Any] = {
        "id": "simbridge-domain-bg",
        "type": "markdown",
        "title": "梳理的业务与物理背景 (domain_background.md)",
        "place": "overview",
        "span": 2,
        "order": 3,
        "data": {"text": summary_md},
    }
    if full_md:
        panel["views"] = [
            {"label": "核心摘要与 Block 地图", "data": {"text": summary_md}},
            {"label": "domain_background.md 原文", "data": {"text": full_md}},
        ]
    return panel


# ------------------------------------------------------------------
# 7. Process Canvas: Strict 1-Island-Per-Row Swimlanes (with Generic Lane Switcher!)
# ------------------------------------------------------------------


def _boot_and_milestone_lane(
    state: dict[str, Any], *, best_mid: str
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Clean single-lane orchestration row: plumb -> domain_bg -> M000 -> director -> R01.."""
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
    wb_note = f" · 白盒={charter.fmt_num(wb['sim_gain'])}" if wb else ""
    p_sum = f"已就绪 {t_met}→{s_met}{wb_note}" if p_ready else str(plumb.get("error") or "契约勘察中…")

    nodes: list[dict[str, Any]] = [
        {
            "id": "plumb",
            "group": "grp_boot",
            "kind": "step",
            "state": p_state,
            "label": "契约与基线",
            "name": "契约与双基线定标",
            "summary": p_sum[:96],
            "badges": ["契约"] + ([f"白盒={charter.fmt_num(wb['sim_gain'])}"] if wb else []),
            "ref": {"meta": {"node_id": "plumb"}},
        }
    ]
    edges: list[dict[str, Any]] = []
    chain_tail = "plumb"

    dom_ver = int(dom.get("version") or 0)
    dom_state_raw = str(dom.get("state") or "pending")
    if p_ready or dom_ver > 0 or dom_state_raw in ("running", "done", "failed"):
        d_state = "done" if dom_state_raw == "done" else ("failed" if dom_state_raw == "failed" else "running")
        n_blks = len(dom.get("blocks") or ())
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
                "summary": str(dom.get("summary") or "梳理多Block职责与物理瓶颈…")[:96],
                "badges": d_badges,
                "ref": dom_ref,
            }
        )
        edges.append({"from": chain_tail, "to": "domain_bg", "kind": "flow"})
        chain_tail = "domain_bg"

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
            else "基线训练与仿真中…"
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
                "name": f"七岛并发调度 ({turns}轮)",
                "summary": str(state.get("director_summary") or "持续调度各岛演化")[:96],
                "badges": [f"{turns}轮"],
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
        head = str(ms.get("headline") or ms.get("next_judgment") or "查看阶段进展与下一步判断").strip()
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
        c_str = " · 全场景✓" if c_chk["all_non_regressing"] else ""
        lat_part = f" · {lat_badge}" if lat_badge else ""
        return f"{s_met}={charter.fmt_num(gv, 4)} ({d_str}){lat_part}{c_str}"
    if stage == "early_stopped":
        return f"早停止损 · {str(m.get('early_stop_reason') or '释放算力')[:42]}"
    if stage == "fast_sim_stopped":
        return f"哨兵止损 ({charter.fmt_num(m.get('fast_sim_gain'), 3)})"
    if stage == "failed":
        return "未通过门控或中止"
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
        m_metrics.append({"id": "latency_ms", "label": "时延", "value": float(m["latency_ms"]), "direction": "min"})
    if scoring.is_num(m.get("train_val")):
        m_metrics.append({"id": t_met, "label": t_met, "value": float(m["train_val"]), "direction": t_dir})
    return m_metrics


def _island_lanes_nodes_and_edges(
    state: dict[str, Any],
    *,
    best_mid: str,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], list[str]]:
    """Build strictly intra-island generational trees (zero cross-lane wires)."""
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

        badges = ([lat_badge] if lat_badge else (["免训"] if not needs_tr else [])) + (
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
    """Strictly intra-lane Proxy Lab nodes (E001.. and P01..)."""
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
                "summary": f"{'已停用 · ' if disabled else ''}[{tier}] 盲猜 {pp[0]}/{pp[1]}",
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
    """Full-width 1-island-per-row swimlane topology wrapped in a ``lanes`` phase container."""
    champ = st.best_proxy(state)
    best_m = st.best_sim_model(state)
    champ_id = str(champ["id"]) if champ else ""
    best_mid = str(best_m["id"]) if best_m else ""

    b_nodes, b_edges = _boot_and_milestone_lane(state, best_mid=best_mid)
    m_nodes, m_edges, used_islands = _island_lanes_nodes_and_edges(state, best_mid=best_mid)
    l_nodes, l_edges = _lab_nodes_and_edges(state, champ_id=champ_id)

    # Outer ``layout: "lanes"`` container guarantees EVERY island occupies its own dedicated full-width row!
    groups: list[dict[str, Any]] = [
        {"id": "sb_lanes", "label": "七岛并发演化与协同流水线", "kind": "phase", "layout": "lanes"},
        {
            "id": "grp_boot",
            "parent": "sb_lanes",
            "label": "中枢 · 契约 / 业务背景 / 基线 / 汇报",
            "kind": "lane",
            "layout": "flow",
            "role": "neutral",
        },
    ]
    ordered_isl = [iid for iid in state["cfg"]["enabled_islands"] if iid in used_islands] + [
        iid for iid in used_islands if iid not in state["cfg"]["enabled_islands"]
    ]
    for iid in ordered_isl:
        spec = islands.get_island_spec(iid)
        groups.append(
            {
                "id": f"grp_isl_{iid}",
                "parent": "sb_lanes",
                "label": spec["title"],
                "kind": "lane",
                "layout": "generations",
                "role": _island_role(iid),
            }
        )
    if l_nodes:
        groups.append(
            {
                "id": "grp_lab",
                "parent": "sb_lanes",
                "label": "Proxy 实验室 · 根因与通用 Proxy",
                "kind": "lane",
                "layout": "flow",
                "role": "good",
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
        "title": "七岛分泳道演化拓扑（每岛独立成行 · 支持顶部按泳道聚焦切换）",
        "order": 2,
        "data": data,
    }


# ------------------------------------------------------------------
# 8. Tables Tab: Models, Proxies, Islands & Live Resources / In-Flight Jobs
# ------------------------------------------------------------------


def _resource_panel(s: dict[str, Any]) -> dict[str, Any]:
    cluster = s["cluster"]
    cap = s["capacity"]
    fixed = s["cfg"]["sim_slots"]
    limit = str(fixed) if fixed else f"自动 {cap['window']}"
    free = cluster["observed_free_slots"]
    rows: list[list[Any]] = [
        [
            "计算资源",
            "空闲设备",
            str(free) if free is not None else "未知",
            "等待复查" if cluster.get("saturated") else "提交前复核",
            f"暂缓 {cluster['defer_count']} 次",
        ],
        [
            "仿真窗口",
            "共享配额",
            limit,
            "退避" if s.get("sim_paused") else "正常",
            f"并行峰值 {cap['peak']} · 拥堵 {cap.get('congestion', 0)} 次",
        ],
    ]
    row_nodes: list[str | None] = [None, None]
    for pool, summary in cluster.get("pools", {}).items():
        rows.append([str(pool), "设备池", "—", str(summary), f"第 {int(cluster.get('observed_at', 0))} 秒更新"])
        row_nodes.append(None)
    models = s.get("models") or {}
    for mid, j in s["jobs"].items():
        rows.append(
            [
                str(mid),
                str(j["backend"]),
                str(j.get("device") or j["job_id"] or "待核对"),
                str(j["status"]),
                str(j.get("progress") or j.get("details") or _island_short(str(j.get("island") or ""))),
            ]
        )
        row_nodes.append(str(mid) if mid in models else None)
    return {
        "id": "simbridge-resources",
        "type": "table",
        "title": "资源池与在途作业",
        "place": "tables",
        "span": 2,
        "order": 13,
        "data": {
            "columns": ["对象", "后端", "数量 / 设备 / 作业号", "状态", "最近观测"],
            "rows": rows,
            "row_nodes": row_nodes,
        },
    }


def _table_panels(state: dict[str, Any]) -> list[dict[str, Any]]:
    board = st.refresh_proxy_leaderboard(state)
    champ = board[0] if board else None
    s_dir = str((state.get("plumb") or {}).get("sim_direction") or state["cfg"]["sim_direction"])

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
            round(float(gap["tau"]), 3) if scoring.is_num(gap.get("tau")) else None,
            round(float(gap["spearman"]), 3) if scoring.is_num(gap.get("spearman")) else None,
            "—",
            round(float(gap["top1_regret"]), 4) if scoring.is_num(gap.get("top1_regret")) else None,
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
                round(float(ps["hist_tau"]), 3) if scoring.is_num(ps.get("hist_tau")) else None,
                round(float(ps["hist_spearman"]), 3) if scoring.is_num(ps.get("hist_spearman")) else None,
                f"{p_acc_str} ({pp[0]}/{pp[1]}, N={p_cnt})",
                round(float(ps["top1_regret"]), 4) if scoring.is_num(ps.get("top1_regret")) else None,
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
        c_chk = st.case_regression_summary(state, m)
        case_badge = (
            f"{c_chk['passed_n']}/{c_chk['checked_n']} ✓"
            if c_chk["all_non_regressing"]
            else (f"{c_chk['passed_n']}/{c_chk['checked_n']}" if c_chk["checked_n"] else "—")
        )
        m_rows.append(
            [
                str(mid),
                _island_short(isl_id),
                str(m.get("parent") or "HEAD"),
                _model_stage_info(str(m.get("stage") or ""))["label"],
                _fmt_lat_badge(m.get("latency_ms"), base_lat) or "—",
                round(float(m["train_val"]), 4) if scoring.is_num(m.get("train_val")) else None,
                round(float(prereg_sc), 4) if scoring.is_num(prereg_sc) else None,
                round(float(m["fast_sim_gain"]), 4) if scoring.is_num(m.get("fast_sim_gain")) else None,
                round(float(m["sim_gain"]), 4) if scoring.is_num(m.get("sim_gain")) else None,
                case_badge,
                str(m.get("change_tag") or m.get("title") or mid),
            ]
        )
        m_nodes.append(str(mid))

    isl_copy = dict(_islands_overview_panel(state))
    isl_copy["id"] = "simbridge-islands-table"
    isl_copy["place"] = "tables"
    isl_copy["order"] = 12

    return [
        {
            "id": "simbridge-models-table",
            "type": "table",
            "title": "跨岛候选方案明细表（时延 · 哨兵初筛 · 全场景终仿）",
            "place": "tables",
            "span": 2,
            "order": 10,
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
                "highlight": 8,
                "direction_col": 8,
                "direction": s_dir,
            },
        },
        {
            "id": "simbridge-proxies-table",
            "type": "table",
            "title": "离线 Proxy 赛马与盲猜准确率榜",
            "place": "tables",
            "span": 2,
            "order": 11,
            "data": {
                "columns": [
                    "Proxy ID",
                    "名称",
                    "形态",
                    "可信等级",
                    "评估数",
                    "Kendall τ",
                    "Spearman ρ",
                    "事前盲猜胜率",
                    "Top-1 遗憾值",
                ],
                "rows": p_rows,
                "row_nodes": p_nodes,
                "highlight": 5,
                "direction_col": 5,
                "direction": "max",
            },
        },
        isl_copy,
        _resource_panel(state),
    ]


# ------------------------------------------------------------------
# 9. Node-Scoped Analytical Panels (Click Drawer & Full Node Page)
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
                "title": "多 Block 业务物理职责与耗时瓶颈地图",
                "span": 2,
                "data": {
                    "columns": ["Block / 模块", "代码位置", "业务与信号处理职责", "耗时与精度瓶颈"],
                    "rows": b_rows,
                },
            }
        )
    sents = st.pick_sentinel_cases(ctx.state)
    dom_rel = "commons/domain_background.md"
    dom_path = Path(str(dom.get("path") or (ctx.paths.work_dir / dom_rel)))
    full_md = _read_doc_excerpt(dom_path, dl_url=_work_dl_url(ctx, dom_rel))
    dom_dl = _work_dl_link(ctx, dom_rel, "下载 `domain_background.md`")
    if full_md and dom_dl:
        full_md = f"{dom_dl}\n\n{full_md}"
    summary_lines = [
        f"### 共享业务与物理背景 (`v{max(1, int(dom.get('version') or 1))}`)",
        f"- **共享文件路径**：`{dom_path}`" + (f" · {dom_dl}" if dom_dl else ""),
        f"- **核心摘要**：{dom.get('summary') or '正在梳理双库代码…'}",
        f"- **推荐一级哨兵场景**：`{sents or '待定标'}`",
    ]
    md_panel: dict[str, Any] = {
        "id": "domain-overview-md",
        "type": "markdown",
        "title": "共享业务与物理背景文档 (domain_background.md)",
        "span": 2,
        "data": {"text": full_md or "\n".join(summary_lines)},
    }
    if full_md:
        md_panel["views"] = [
            {"label": "domain_background.md 原文", "data": {"text": full_md}},
            {"label": "结构化摘要", "data": {"text": "\n".join(summary_lines)}},
        ]
    panels_list.append(md_panel)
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
        f"- **推理时延**：`{_fmt_lat_badge(m.get('latency_ms'), base_lat) or '未上报'}`"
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
        job_detail = f"{job['backend']} / {job['job_id']}"
        customs_lines.append(f"- **作业**：`{job_detail}` · `{job['status']}` · {job.get('details', '')}")
    if m.get("island_next_hint"):
        customs_lines.append(f"- **下一步建议**：{m['island_next_hint']}")
    if m.get("early_stop_reason"):
        customs_lines.append(f"- **盘中早停止损原因**：{m['early_stop_reason']}")
    if m.get("borrowed_bundles"):
        customs_lines.append(f"- **跨岛借用产物快照**：`{m['borrowed_bundles']}`")
    if m.get("gate_rejections") or m.get("gate_note"):
        customs_lines.append(
            f"- **仿真准入记录**：`{m.get('gate_note') or '待审'}`（打回修复 `{m.get('gate_rejections', 0)}` 次）"
        )
    if wb and scoring.is_num(m.get("sim_gain")):
        wb_cmp = "已超越内置白盒 ✓" if st.beats_wb_baseline(s, m) else "尚未超越内置白盒"
        customs_lines.append(f"- **对标内置白盒 (`{wb['name']}`={charter.fmt_num(wb['sim_gain'])})**：**{wb_cmp}**")
    if m.get("analysis_summary"):
        customs_lines.append(f"- **复盘归因 (`{m.get('verdict_tag', '')}`)**：{m['analysis_summary']}")
    return {
        "id": f"node-customs-{mid}",
        "type": "markdown",
        "title": f"{mid} 改动摘要 · 时延与归因档案",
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
                    f"{mid} 各场景绝对得分"
                    if (mid == "M000" or not base_cases)
                    else f"{mid} {'哨兵初筛' if is_fast_only else '全场景'}相对基线 M000 差值 (≥0 不掉点)"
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
                    "title": f"{mid} 仿真前锁定的离线 Proxy 盲评分",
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
                pts.append(
                    {
                        "id": mid,
                        "node": mid,
                        "x": float(hist_v),
                        "y": float(m["sim_gain"]),
                        "group": _island_short(str(m.get("island") or "baseline")),
                    }
                )
                t_rows.append(
                    [
                        mid,
                        _island_short(str(m.get("island") or "baseline")),
                        "事前盲评" if scoring.is_num(prereg_v) else "历史回测",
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
                    "title": f"{pid} 离线预测分 vs 真实仿真 {s_met}",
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
                    "title": f"{pid} 盲评与实测对账表",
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
        isl_rows.insert(0, {"label": "起始基线 M000", "value": round(float(base_m["sim_gain"]), 4)})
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
        "title": "各岛最高真实仿真增益对比（对标双基线）",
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
        "title": "离线 Proxy vs 原训练指标排序一致性对比",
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
                "title": f"离线预测分 vs 真实仿真 {s_met} 对账图",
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
        box_lines.append("### 阶段研判与下一步策略")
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
                    _island_short(str(m.get("island") or "baseline")),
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


# ------------------------------------------------------------------
# 10. Top-Level Entrypoint
# ------------------------------------------------------------------


def publish_all(ctx: ContextProtocol) -> None:
    """Publish focused SimBridge charts, per-island swimlane graph, Overview knowledge & node panels."""
    s = ctx.state
    dom_tasks = list(ctx.tasks.list(name="domain_survey"))
    if isinstance(s.get("domain_bg"), dict):
        s["domain_bg"]["has_task"] = bool(dom_tasks)

    panels_out: list[dict[str, Any]] = [
        _stats_panel(s),
        _graph_panel(s),
    ]
    # Ordering matters: simbridge-gain-progress is the FIRST progress panel (drives Overview + sparkline),
    # and simbridge-pareto-front is the FIRST top-level scatter panel (drives Overview split right pane).
    optional_charts = (
        _gain_progress_panel(s),
        _proxy_alignment_panel(s),
        _pareto_frontier_panel(s),
        _case_heatmap_panel(s),
    )
    panels_out.extend(opt for opt in optional_charts if opt is not None)

    panels_out.extend(
        [
            _islands_overview_panel(s),
            _knowledge_panel(ctx),
            _domain_background_panel(ctx),
            *_table_panels(s),
        ]
    )
    ctx.publish(panels_out)

    pub_node = getattr(ctx, "publish_node", None)
    if callable(pub_node):
        _publish_domain_node_panels(ctx, pub_node)
        _publish_model_node_panels(ctx, pub_node)
        _publish_proxy_and_lab_node_panels(ctx, pub_node)
        _publish_milestone_node_panels(ctx, pub_node)


__all__ = ["ISLAND_ROLES", "publish_all"]
