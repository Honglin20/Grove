"""Heterogeneous Paradigm Islands, speculative UCB/Boltzmann tree search, and fair cross-island sim scheduling."""

from __future__ import annotations

import math
import random
from collections.abc import Mapping, Sequence
from typing import Any

from . import scoring

DEFAULT_ISLAND_ORDER: tuple[str, ...] = (
    "block_fit",
    "arch_nas",
    "data_feature",
    "unconstrained",
    "whitebox_algo",
    "loss_calib",
    "graybox_hybrid",
)

ISLAND_SPECS: dict[str, dict[str, Any]] = {
    "block_fit": {
        "id": "block_fit",
        "index": 1,
        "title": "岛1 · 单Block硬件与时延亲和岛",
        "short": "单Block时延岛",
        "needs_train": True,
        "latency_sensitive": True,
        "allow_cross_bundles": False,
        "paradigm": (
            "Lock outer network depth, data pipeline, and training recipe; focus strictly on redesigning the target "
            "core operator/block for wireless physics alignment while meeting the block/model latency target."
        ),
    },
    "arch_nas": {
        "id": "arch_nas",
        "index": 2,
        "title": "岛2 · 整网架构×时延Pareto岛",
        "short": "整网NAS岛",
        "needs_train": True,
        "latency_sensitive": True,
        "allow_cross_bundles": False,
        "paradigm": (
            "Explore macro topology, multi-scale/frequency-time coupling, width/depth allocation, and lightweight "
            "operators to advance the Pareto frontier between real wireless simulation gain and inference latency."
        ),
    },
    "data_feature": {
        "id": "data_feature",
        "index": 3,
        "title": "岛3 · 特征物理表征与数据工程岛",
        "short": "特征数据岛",
        "needs_train": True,
        "latency_sensitive": False,
        "allow_cross_bundles": False,
        "paradigm": (
            "Prioritize input domain representations (delay-Doppler, subband correlation, power/AGC normalization), "
            "scenario-balanced resampling, and realistic impairment augmentation; keep backbone edits minimal."
        ),
    },
    "unconstrained": {
        "id": "unconstrained",
        "index": 4,
        "title": "岛4 · 无限制极限冲增益天花板岛",
        "short": "极限冲增益岛",
        "needs_train": True,
        "latency_sensitive": False,
        "allow_cross_bundles": False,
        "paradigm": (
            "Remove local scope and latency constraints: continuously expand the search tree across data, features, "
            "architecture, and training strategy in parallel to push the absolute real simulation gain ceiling."
        ),
    },
    "whitebox_algo": {
        "id": "whitebox_algo",
        "index": 5,
        "title": "岛5 · 免训练纯白盒物理算法岛",
        "short": "纯白盒算法岛",
        "needs_train": False,
        "latency_sensitive": False,
        "allow_cross_bundles": False,
        "paradigm": (
            "NO neural network training: author interpretable mathematical / statistical signal-processing algorithms "
            "packaged behind the universal prediction bundle interface to beat both M000 and built-in WB_BASE."
        ),
    },
    "loss_calib": {
        "id": "loss_calib",
        "index": 6,
        "title": "岛6 · 零推理增量物理Loss与校准岛",
        "short": "物理Loss校准岛",
        "needs_train": True,
        "latency_sensitive": True,
        "allow_cross_bundles": False,
        "paradigm": (
            "Zero inference architecture overhead: keep deployed model inference structure & latency unchanged while "
            "evolving differentiable physical/proxy surrogate losses, LLR temperature calibration, and quantization/"
            "aging-aware training objectives."
        ),
    },
    "graybox_hybrid": {
        "id": "graybox_hybrid",
        "index": 7,
        "title": "岛7 · 灰盒物理展开与跨岛组合岛",
        "short": "灰盒跨岛融合岛",
        "needs_train": True,
        "allow_skip_train": True,
        "latency_sensitive": False,
        "allow_cross_bundles": True,
        "paradigm": (
            "Combine white-box physical priors with lightweight neural residual/unfolding or post-processing "
            "calibration. You may VOLUNTARILY inspect and compose any completed snapshot in `work/commons/bundles/` "
            "(copying borrowed code/weights self-contained into your exported bundle)."
        ),
    },
}

_SPECULATIVE_PARENT_STAGES = frozenset(
    {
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
    }
)


def resolve_enabled_islands(raw: Any) -> list[str]:
    """Validate enabled island IDs, defaulting to all 7 heterogeneous islands when empty or omitted."""
    if not isinstance(raw, (list, tuple)) or not raw:
        return list(DEFAULT_ISLAND_ORDER)
    out: list[str] = []
    for item in raw:
        iid = str(item or "").strip()
        if iid and iid not in out:
            out.append(iid)
    return out or list(DEFAULT_ISLAND_ORDER)


def get_island_spec(island_id: str) -> dict[str, Any]:
    """Return built-in island metadata or a sensible custom island spec if user-defined."""
    if island_id in ISLAND_SPECS:
        return ISLAND_SPECS[island_id]
    return {
        "id": island_id,
        "index": 99,
        "title": f"自定义探索岛 · {island_id}",
        "short": island_id,
        "needs_train": True,
        "latency_sensitive": False,
        "allow_cross_bundles": False,
        "paradigm": f"Custom evolutionary search island `{island_id}`.",
    }


def island_editable_scope(cfg: Mapping[str, Any], island_id: str) -> list[str]:
    """Return static path allowlist for ``island_id`` (honoring ``block_paths`` on ``block_fit``)."""
    if island_id == "block_fit" and cfg.get("block_paths"):
        return [str(p) for p in cfg["block_paths"] if str(p).strip()]
    return [str(p) for p in (cfg.get("editable_paths") or ()) if str(p).strip()]


def island_models(state: Mapping[str, Any], island_id: str) -> list[dict[str, Any]]:
    """Return all candidate models belonging to ``island_id`` in creation order."""
    models = state.get("models") or {}
    return [
        models[mid]
        for mid in state.get("model_order") or ()
        if mid in models and models[mid].get("island") == island_id
    ]


def island_sim_inflight_count(state: Mapping[str, Any], island_id: str) -> int:
    """Count candidates of ``island_id`` currently waiting for or undergoing gate/simulation/analysis."""
    busy_stages = {
        "gating",
        "ready_fast_sim",
        "fast_simulating",
        "ready_sim",
        "simulating",
        "monitoring",
        "analyzing",
    }
    return sum(1 for m in island_models(state, island_id) if m.get("stage") in busy_stages)


def _candidate_local_utility(
    cand: Mapping[str, Any],
    *,
    spec: Mapping[str, Any],
    sim_dir: str,
    base_lat: float | None,
    lat_cap_ratio: float,
) -> float | None:
    if scoring.is_num(cand.get("sim_gain")):
        val = scoring.orient(float(cand["sim_gain"]), sim_dir)
    elif scoring.is_num(cand.get("fast_sim_gain")):
        val = scoring.orient(float(cand["fast_sim_gain"]), sim_dir) - 0.15
    else:
        return None
    if spec.get("latency_sensitive") and base_lat and base_lat > 0 and scoring.is_num(cand.get("latency_ms")):
        ratio = float(cand["latency_ms"]) / base_lat
        if ratio > lat_cap_ratio:
            val -= 0.6 * (ratio - lat_cap_ratio)
    return val


def select_island_parent(
    state: Mapping[str, Any],
    island_id: str,
    rng: random.Random | None = None,
) -> str | None:
    """Select an intra-island parent via Boltzmann + UCB, supporting speculative branching on in-flight nodes."""
    spec = get_island_spec(island_id)
    sim_dir = str((state.get("plumb") or {}).get("sim_direction") or state["cfg"]["sim_direction"])
    base_m = (state.get("models") or {}).get("M000") or {}
    base_lat = float(base_m["latency_ms"]) if scoring.is_num(base_m.get("latency_ms")) else None
    lat_cap = float(state["cfg"].get("latency_cap_ratio") or 1.25)

    all_in_island = island_models(state, island_id)
    measured_cands = [
        m
        for m in all_in_island
        if (m.get("stage") == "simulated" and scoring.is_num(m.get("sim_gain")))
        or (
            scoring.is_num(m.get("fast_sim_gain"))
            and m.get("stage") not in ("failed", "early_stopped", "fast_sim_stopped")
        )
    ]
    speculative_cands = [
        m
        for m in all_in_island
        if m not in measured_cands and m.get("stage") in _SPECULATIVE_PARENT_STAGES and m.get("code_task")
    ]

    if not measured_cands:
        # Speculative tree expansion: when all nodes in this island are still training, allow either widening from M000
        # or deepening off an already-checked in-flight branch so high-resource clusters never stall at depth 0!
        if speculative_cands and (rng is None or rng.random() < 0.55):
            return str(speculative_cands[-1]["id"])
        return "M000" if "M000" in (state.get("models") or {}) else None

    pool = list(measured_cands) + speculative_cands[-2:]
    child_counts: dict[str, int] = {str(m["id"]): 0 for m in pool}
    for m in all_in_island:
        p = str(m.get("parent") or "")
        if p in child_counts:
            child_counts[p] += 1

    meas_utils = [
        float(_candidate_local_utility(m, spec=spec, sim_dir=sim_dir, base_lat=base_lat, lat_cap_ratio=lat_cap) or 0.0)
        for m in measured_cands
    ]
    med_u = sorted(meas_utils)[len(meas_utils) // 2]
    utils: list[float] = []
    for m in pool:
        u = _candidate_local_utility(m, spec=spec, sim_dir=sim_dir, base_lat=base_lat, lat_cap_ratio=lat_cap)
        utils.append(float(u) if u is not None else med_u - 0.05)

    lo, hi = min(utils), max(utils)
    span = hi - lo
    total_n = len(pool)
    scores: list[float] = []
    for idx, m in enumerate(pool):
        norm_q = (utils[idx] - lo) / span if span > 1e-12 else 1.0
        if m in speculative_cands:
            norm_q *= 0.65
        visits = child_counts.get(str(m["id"]), 0)
        ucb = 0.35 * math.sqrt(math.log(total_n + 1.0) / (visits + 1.0))
        scores.append(norm_q + ucb)

    if rng is None or len(pool) == 1:
        best_idx = max(range(len(pool)), key=lambda i: scores[i])
        return str(pool[best_idx]["id"])

    s_max = max(scores)
    weights = [math.exp((sc - s_max) / 0.25) for sc in scores]
    tot_w = sum(weights)
    pick = rng.random() * tot_w
    acc = 0.0
    for m, w in zip(pool, weights, strict=True):
        acc += w
        if pick <= acc:
            return str(m["id"])
    return str(pool[-1]["id"])


def pick_least_explored_island(state: Mapping[str, Any]) -> str:
    """Pick the enabled island with fewest total proposals (weighted by ``island_weights``) for balanced seeding."""
    enabled = state["cfg"]["enabled_islands"]
    weights = state.get("island_weights") or {}
    cap = int(state["cfg"].get("per_island_sim_queue_cap") or 0)

    best_iid = str(enabled[0])
    best_key: tuple[int, float, int] | None = None
    for idx, iid in enumerate(enabled):
        over_cap = 1 if (cap > 0 and island_sim_inflight_count(state, iid) >= cap) else 0
        cnt = len(island_models(state, iid))
        w = max(0.2, float(weights.get(iid, 1.0)))
        key = (over_cap, cnt / w, idx)
        if best_key is None or key < best_key:
            best_key = key
            best_iid = str(iid)
    return best_iid


def fair_sim_schedule_order(
    state: dict[str, Any],
    ready_models: Sequence[dict[str, Any]],
    *,
    best_proxy_obj: Mapping[str, Any] | None,
) -> list[dict[str, Any]]:
    """Order ready simulation models preventing fast white-box islands from starving slow GPU-trained islands."""
    if len(ready_models) <= 1:
        return list(ready_models)

    weights = state.get("island_weights") or {}
    sim_counts: dict[str, int] = {}
    falsify_done = 0
    total_done = 0
    for m in (state.get("models") or {}).values():
        if m.get("stage") in ("simulated", "fast_simulating", "simulating", "monitoring", "analyzing"):
            isl = str(m.get("island") or "")
            if isl:
                sim_counts[isl] = sim_counts.get(isl, 0) + 1
            total_done += 1
            if m.get("intent") == "falsify":
                falsify_done += 1

    allow_falsify_boost = (falsify_done / float(max(1, total_done))) < 0.25
    t_dir = str(state["cfg"]["train_direction"])

    def sort_key(m: Mapping[str, Any]) -> tuple[int, int, float, int, float, int]:
        if m.get("id") == "M000":
            return (1, 1, 0.0, 1, 0.0, 0)
        # Promote candidates that already passed Stage-1 Sentinel Fast Sim ahead of new Stage-1 probes
        passed_s1 = 1 if m.get("stage") == "ready_sim" and scoring.is_num(m.get("fast_sim_gain")) else 0
        isl = str(m.get("island") or "")
        w = max(0.2, float(weights.get(isl, 1.0)))
        fairness = -(sim_counts.get(isl, 0) / w)
        f_boost = 1 if (allow_falsify_boost and m.get("intent") == "falsify") else 0
        pred = 0.0
        if best_proxy_obj is not None:
            raw_p = (m.get("prereg") or {}).get(best_proxy_obj["id"])
            if scoring.is_num(raw_p):
                pred = scoring.orient(float(raw_p), str(best_proxy_obj.get("direction") or "max"))
        elif scoring.is_num(m.get("train_val")):
            pred = scoring.orient(float(m["train_val"]), t_dir)
        return (0, passed_s1, fairness, f_boost, pred, -int(m.get("seq") or 0))

    ranked = list(ready_models)
    ranked.sort(key=sort_key, reverse=True)
    return ranked


def _all_cases_pass_vs_m0(m: Mapping[str, Any], m0: Mapping[str, Any], sim_dir: str) -> bool:
    b_cases = m0.get("cases") if isinstance(m0.get("cases"), Mapping) else {}
    m_cases = m.get("cases") if isinstance(m.get("cases"), Mapping) else {}
    if not b_cases or set(b_cases) != set(m_cases):
        return False
    compared = 0
    for k, bv in b_cases.items():
        if scoring.is_num(bv) and scoring.is_num(m_cases.get(k)):
            compared += 1
            if scoring.orient(float(m_cases[k]), sim_dir) < scoring.orient(float(bv), sim_dir) - 1e-6:
                return False
    return compared == len(b_cases)


def island_leaderboard(state: Mapping[str, Any]) -> list[dict[str, Any]]:
    """Summarize each enabled island's live pipeline progress, latency reduction, Pareto membership, and best gain."""
    sim_dir = str((state.get("plumb") or {}).get("sim_direction") or state["cfg"]["sim_direction"])
    m0 = (state.get("models") or {}).get("M000") or {}
    m0_gain = float(m0["sim_gain"]) if scoring.is_num(m0.get("sim_gain")) else None
    m0_lat = float(m0["latency_ms"]) if scoring.is_num(m0.get("latency_ms")) and float(m0["latency_ms"]) > 0 else None
    wb = state.get("wb_baseline") or {}
    wb_gain = float(wb["sim_gain"]) if scoring.is_num(wb.get("sim_gain")) else None

    rows: list[dict[str, Any]] = []
    for iid in state["cfg"]["enabled_islands"]:
        spec = get_island_spec(iid)
        cands = island_models(state, iid)
        training_n = sum(
            1 for m in cands if m.get("stage") in ("need_code", "proposed", "checking", "ready_train", "training")
        )
        early_stopped_n = sum(1 for m in cands if m.get("stage") == "early_stopped")
        fast_stopped_n = sum(1 for m in cands if m.get("stage") == "fast_sim_stopped")
        sims = [m for m in cands if m.get("stage") == "simulated" and scoring.is_num(m.get("sim_gain"))]
        rejected = sum(int(m.get("gate_rejections") or 0) for m in cands)
        best_m = max(sims, key=lambda m: scoring.orient(float(m["sim_gain"]), sim_dir)) if sims else None
        best_g = float(best_m["sim_gain"]) if best_m else None

        d_m0 = (
            round(scoring.orient(best_g, sim_dir) - scoring.orient(m0_gain, sim_dir), 5)
            if (best_g is not None and m0_gain is not None)
            else None
        )
        d_wb = (
            round(scoring.orient(best_g, sim_dir) - scoring.orient(wb_gain, sim_dir), 5)
            if (best_g is not None and wb_gain is not None)
            else None
        )
        best_lat = float(best_m["latency_ms"]) if (best_m and scoring.is_num(best_m.get("latency_ms"))) else None
        lat_pct = round(100.0 * (best_lat - m0_lat) / m0_lat, 1) if (best_lat is not None and m0_lat) else None

        rep_m = best_m or (cands[-1] if cands else None)
        rep_tag = str((rep_m or {}).get("change_tag") or (rep_m or {}).get("title") or "尚未派单")[:26]
        rows.append(
            {
                "id": iid,
                "title": spec["title"],
                "short": spec["short"],
                "needs_train": bool(spec.get("needs_train", True)),
                "latency_sensitive": bool(spec.get("latency_sensitive", False)),
                "proposed_n": len(cands),
                "training_n": training_n,
                "early_stopped_n": early_stopped_n,
                "fast_stopped_n": fast_stopped_n,
                "fast_sim_n": sum(scoring.is_num(m.get("fast_sim_gain")) for m in cands),
                "simulated_n": len(sims),
                "inflight_sim_n": island_sim_inflight_count(state, iid),
                "gate_rejections": rejected,
                "best_model_id": str(best_m["id"]) if best_m else None,
                "best_sim_gain": best_g,
                "best_latency_ms": best_lat,
                "best_lat_delta_pct": lat_pct,
                "best_all_cases_pass": _all_cases_pass_vs_m0(best_m, m0, sim_dir) if best_m else False,
                "rep_model_id": str(rep_m["id"]) if rep_m else None,
                "rep_change_tag": rep_tag,
                "improvement_vs_m000": d_m0,
                "improvement_vs_wb": d_wb,
                "beats_wb": bool(d_wb is not None and d_wb > 0.0),
            }
        )
    return rows


__all__ = [
    "DEFAULT_ISLAND_ORDER",
    "ISLAND_SPECS",
    "fair_sim_schedule_order",
    "get_island_spec",
    "island_editable_scope",
    "island_leaderboard",
    "island_models",
    "island_sim_inflight_count",
    "pick_least_explored_island",
    "resolve_enabled_islands",
    "select_island_parent",
]
