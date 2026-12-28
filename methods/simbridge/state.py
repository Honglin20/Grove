"""JSON-serializable multi-island, multi-tier state helpers, sanitized tags, Pareto & case checks for SimBridge."""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from typing import Any

from . import islands, scoring

_NOISE_PREFIX_RE = re.compile(
    r"^(?:复现|基于|参考|继承|延续|借鉴|针对|验证假设\s*H[\s\-]?\d+|验证|尝试|拟采用|旨在|修改|调整|优化|实现|"
    r"在\s*[MWER][\s\-]?\d+\s*基础上|from\s+[MWER][\s\-]?\d+|based\s+on\s+[MWER][\s\-]?\d+|reproduce\s+[MWER][\s\-]?\d+)"
    r"[\s:：,，、\-·]*([MWER][\s\-]?\d{2,4}[\s:：,，、\-·]*)?",
    re.IGNORECASE,
)
_INLINE_WORK_ID_RE = re.compile(r"\b[MWER][\s\-]?\d{3,4}\b")


def clean_change_tag(raw: Any, fallback: str = "", *, max_len: int = 20) -> str:
    """Strip meta/lineage boilerplate (e.g. '复现 W0003', '基于 M002') leaving only the concise core change."""
    txt = " ".join(str(raw or "").split()).strip()
    for _ in range(3):
        cleaned = _NOISE_PREFIX_RE.sub("", txt).strip(" :：,，、-·")
        if cleaned == txt:
            break
        txt = cleaned
    txt = _INLINE_WORK_ID_RE.sub("", txt)
    txt = re.sub(r"\s{2,}", " ", txt).strip(" :：,，、-·")
    if not txt:
        txt = " ".join(str(fallback or "").split()).strip()
    if len(txt) > max_len:
        return txt[: max_len - 1].rstrip() + "…"
    return txt


def _init_wb_baseline(raw: Any) -> dict[str, Any]:
    if not isinstance(raw, Mapping):
        return {"ready": False, "name": "仿真内置白盒基线", "sim_gain": None, "cases": {}, "reused_cache": False}
    gain = raw.get("sim_gain")
    cases = {str(k): float(v) for k, v in (raw.get("cases") or {}).items() if scoring.is_num(v)}
    if scoring.is_num(gain):
        return {
            "ready": True,
            "name": str(raw.get("name") or "仿真内置白盒基线"),
            "sim_gain": float(gain),
            "cases": cases,
            "reused_cache": bool(raw.get("reused_cache", False)),
        }
    return {"ready": False, "name": "仿真内置白盒基线", "sim_gain": None, "cases": {}, "reused_cache": False}


def _auto_agentic_train(inputs: Mapping[str, Any]) -> bool:
    if bool(inputs.get("agentic_train")):
        return True
    notes = str(inputs.get("execution_notes") or inputs.get("goal") or "").lower()
    remote_tokens = ("trainmcp", "训练mcp", "训练 mcp", "npu", "服务器", "remote", "ssh")
    return any(tok in notes for tok in remote_tokens)


def new_state(inputs: Mapping[str, Any]) -> dict[str, Any]:
    """Build initial JSON-pure ``ctx.state`` dictionary from validated ``method.yml`` inputs."""
    enabled_isl = islands.resolve_enabled_islands(inputs.get("enabled_islands"))
    raw_wb = inputs.get("sim_wb_baseline") or {}
    lat_red = max(0.0, min(0.95, float(inputs.get("latency_reduction") or 0.0)))
    raw_cap = float(inputs.get("latency_cap_ratio") or 1.25)
    eff_cap_ratio = (1.0 - lat_red) if lat_red > 0.0 else max(0.05, raw_cap)

    cfg: dict[str, Any] = {
        "sim_dir": str(inputs.get("sim_dir") or "").strip(),
        "execution_notes": str(inputs.get("execution_notes") or "").strip(),
        "goal": str(inputs.get("goal") or "").strip(),
        "latency_reduction": lat_red,
        "require_all_cases_non_regression": bool(inputs.get("require_all_cases_non_regression", False)),
        "reuse_baseline": bool(inputs.get("reuse_baseline", True)),
        "enabled_islands": enabled_isl,
        "agentic_train": _auto_agentic_train(inputs),
        "enable_staged_sim": bool(inputs.get("enable_staged_sim", True)),
        "sentinel_cases": [str(x).strip() for x in (inputs.get("sentinel_cases") or ()) if str(x).strip()],
        "sim_wb_cmd": [str(x) for x in (inputs.get("sim_wb_cmd") or ())],
        "sim_wb_baseline": dict(raw_wb) if isinstance(raw_wb, Mapping) else {},
        "sim_wb_hint": str(inputs.get("sim_wb_hint") or "").strip(),
        "train_cmd": [str(x) for x in (inputs.get("train_cmd") or ())],
        "sim_cmd": [str(x) for x in (inputs.get("sim_cmd") or ())],
        "sim_fast_cmd": [str(x) for x in (inputs.get("sim_fast_cmd") or ())],
        "block_paths": [str(x) for x in (inputs.get("block_paths") or ())],
        "latency_cmd": [str(x) for x in (inputs.get("latency_cmd") or ())],
        "latency_cap_ratio": eff_cap_ratio,
        "train_metric": str(inputs.get("train_metric") or "").strip(),
        "train_direction": str(inputs.get("train_direction") or "min"),
        "sim_metric": str(inputs.get("sim_metric") or "").strip(),
        "sim_direction": str(inputs.get("sim_direction") or "max"),
        "editable_paths": [str(x) for x in (inputs.get("editable_paths") or ())],
        "parallel_scientists": max(1, int(inputs.get("parallel_scientists") or 2)),
        "train_slots": max(0, int(inputs.get("train_slots") or 0)),
        "poll_seconds": max(1, int(inputs.get("poll_seconds") or 60)),
        "case_ids": [str(k) for k in inputs.get("case_ids") or ()],
        "simulation_version": str(inputs.get("simulation_version") or ""),
        "sim_slots": max(0, int(inputs.get("sim_slots") or 0)),
        "per_island_sim_queue_cap": max(0, int(inputs.get("per_island_sim_queue_cap") or 0)),
        "max_gate_rejections": max(0, int(inputs.get("max_gate_rejections") or 2)),
        "train_resources": dict(inputs.get("train_resources") or {}),
        "sim_resources": dict(inputs.get("sim_resources") or {}),
        "report_every_sims": max(1, int(inputs.get("report_every_sims") or 3)),
        "report_every_hours": max(0.25, float(inputs.get("report_every_hours") or 4.0)),
        "min_prospective_trials": max(2, int(inputs.get("min_prospective_trials") or 4)),
        "target_rank_corr": float(inputs.get("target_rank_corr") or 0.0),
        "target_sim_gain": float(inputs.get("target_sim_gain") or 0.0),
        "min_verified_models": max(3, int(inputs.get("min_verified_models") or 8)),
        "train_timeout": str(inputs.get("train_timeout") or "8h"),
        "sim_timeout": str(inputs.get("sim_timeout") or "8h"),
        "proxy_timeout": str(inputs.get("proxy_timeout") or "15m"),
        "max_repair": max(1, int(inputs.get("max_repair") or 3)),
    }
    return {
        "cfg": cfg,
        "phase": "plumbing",
        "plumb": {"ready": False, "attempts": 0, "error": ""},
        "wb_baseline": _init_wb_baseline(raw_wb),
        "wb_sim_busy": False,
        "jobs": {},
        "case_ids": cfg["case_ids"],
        "capacity": {"window": 1, "peak": 0, "stable": 1},
        "cluster": {
            "observed_free_slots": None,
            "saturated": False,
            "pools_summary": "",
            "defer_count": 0,
        },
        "domain_bg": {
            "state": "pending",
            "version": 0,
            "summary": "",
            "path": "",
            "blocks": [],
            "sentinel_cases": list(cfg["sentinel_cases"]),
            "busy": False,
        },
        "island_weights": dict.fromkeys(enabled_isl, 1.0),
        "seq": {"M": 0, "E": 0, "P": 0, "R": 0, "msg": 0},
        "models": {},
        "model_order": [],
        "proxies": {},
        "proxy_order": [],
        "explorations": {},
        "exp_order": [],
        "milestones": {},
        "milestone_order": [],
        "hypotheses": [],
        "notes": [],
        "inbox": [],
        "director_busy": False,
        "director_turn": 0,
        "director_summary": "",
        "wake_director": False,
        "report_busy": False,
        "force_report": False,
        "last_report_sims": 0,
        "last_report_wall": 0.0,
        "dirty_since_report": False,
        "latest_report_md": "",
        "proxy_history": [],
        "closing": False,
        "finish_reason": "",
    }


def next_id(state: dict[str, Any], prefix: str, width: int = 3) -> str:
    """Mint a deterministic sequential identifier such as ``M001``, ``E001``, ``P01``, ``R01``."""
    cur = int(state["seq"].get(prefix, 0)) + 1
    state["seq"][prefix] = cur
    return f"{prefix}{cur:0{width}d}"


def push_notice(state: dict[str, Any], kind: str, summary: str, **extra: Any) -> None:
    """Enqueue an asynchronous event notice for the next ``director`` planning turn."""
    seq = int(state["seq"].get("msg", 0)) + 1
    state["seq"]["msg"] = seq
    state["inbox"].append({"seq": seq, "kind": kind, "summary": summary[:450], **extra})
    del state["inbox"][:-48]
    state["wake_director"] = True
    state["dirty_since_report"] = True


def simulated_models(state: Mapping[str, Any]) -> list[dict[str, Any]]:
    """Return full-run simulated candidates with measured ``sim_gain`` (analyzing/simulated) in sim order."""
    models = state.get("models") or {}
    out = [
        models[mid]
        for mid in state.get("model_order") or ()
        if mid in models
        and models[mid].get("stage") in ("analyzing", "analysis_failed", "simulated")
        and scoring.is_num(models[mid].get("sim_gain"))
    ]
    out.sort(key=lambda m: int(m.get("sim_seq") or 0))
    return out


def fast_sim_models(state: Mapping[str, Any]) -> list[dict[str, Any]]:
    """Return candidates that have measured Stage-1 Sentinel Case simulation results (including promoted ones)."""
    models = state.get("models") or {}
    return [
        models[mid]
        for mid in state.get("model_order") or ()
        if mid in models and scoring.is_num(models[mid].get("fast_sim_gain"))
    ]


def fully_closed_sim_models(state: Mapping[str, Any]) -> list[dict[str, Any]]:
    """Return candidates that finished full multi-scenario simulation AND attribution analysis."""
    return [m for m in simulated_models(state) if m.get("stage") == "simulated"]


def baseline_model(state: Mapping[str, Any]) -> dict[str, Any] | None:
    """Return Training Repo Baseline ``M000`` if registered."""
    return (state.get("models") or {}).get("M000")


def wb_baseline(state: Mapping[str, Any]) -> dict[str, Any] | None:
    """Return Simulation Built-in White-Box Baseline record if measured/configured."""
    wb = state.get("wb_baseline")
    if isinstance(wb, Mapping) and wb.get("ready") and scoring.is_num(wb.get("sim_gain")):
        return dict(wb)
    return None


def target_latency_ms(state: Mapping[str, Any]) -> float | None:
    """Return target latency (ms) for model islands when baseline M000 latency is known, else None."""
    base = baseline_model(state) or {}
    if not scoring.is_num(base.get("latency_ms")) or float(base["latency_ms"]) <= 0.0:
        return None
    l0 = float(base["latency_ms"])
    red = float(state["cfg"].get("latency_reduction") or 0.0)
    if red > 0.0:
        return round(l0 * (1.0 - red), 5)
    return round(l0 * float(state["cfg"].get("latency_cap_ratio") or 1.25), 5)


def meets_latency_target(state: Mapping[str, Any], model: Mapping[str, Any] | None) -> bool:
    """Return True if ``model`` satisfies the latency target (or if no baseline latency / unconstrained)."""
    if model is None:
        return False
    lt = target_latency_ms(state)
    if lt is None:
        return True
    if not scoring.is_num(model.get("latency_ms")):
        return False
    return float(model["latency_ms"]) <= lt + 1e-6


def case_regression_summary(state: Mapping[str, Any], model: Mapping[str, Any] | None) -> dict[str, Any]:
    """Compare per-case scores of ``model`` against ``M000`` to verify 'all scenarios/cases >= baseline'."""
    base = baseline_model(state) or {}
    b_cases = base.get("cases") if isinstance(base.get("cases"), Mapping) else {}
    m_cases = (model.get("cases") if model and isinstance(model.get("cases"), Mapping) else {}) or {}
    sim_dir = str((state.get("plumb") or {}).get("sim_direction") or state["cfg"]["sim_direction"])
    if not b_cases or not m_cases:
        return {
            "checked_n": 0,
            "passed_n": 0,
            "all_non_regressing": False,
            "worst_case": "",
            "worst_delta": None,
        }

    checked = 0
    passed = 0
    worst_case = ""
    worst_delta: float | None = None
    for cname, bval in b_cases.items():
        if not scoring.is_num(bval) or not scoring.is_num(m_cases.get(cname)):
            continue
        checked += 1
        delta = scoring.orient(float(m_cases[cname]), sim_dir) - scoring.orient(float(bval), sim_dir)
        if delta >= -1e-6:
            passed += 1
        if worst_delta is None or delta < worst_delta:
            worst_delta = round(delta, 5)
            worst_case = str(cname)
    return {
        "checked_n": checked,
        "passed_n": passed,
        "all_non_regressing": set(b_cases) == set(m_cases) and passed == checked == len(b_cases),
        "worst_case": worst_case,
        "worst_delta": worst_delta,
    }


def beats_m000_baseline(state: Mapping[str, Any], model: Mapping[str, Any] | None) -> bool:
    """Return True if ``model`` exceeds initial model baseline ``M000`` on total ``sim_gain``."""
    base = baseline_model(state)
    if base is None or not scoring.is_num(base.get("sim_gain")):
        return True
    if model is None or not scoring.is_num(model.get("sim_gain")):
        return False
    sim_dir = str((state.get("plumb") or {}).get("sim_direction") or state["cfg"]["sim_direction"])
    return scoring.orient(float(model["sim_gain"]), sim_dir) > scoring.orient(float(base["sim_gain"]), sim_dir)


def beats_wb_baseline(state: Mapping[str, Any], model: Mapping[str, Any] | None) -> bool:
    """Return True if ``model`` beats the built-in simulation white-box baseline (or True if no WB baseline set)."""
    wb = wb_baseline(state)
    if wb is None:
        return True
    if model is None or not scoring.is_num(model.get("sim_gain")):
        return False
    sim_dir = str((state.get("plumb") or {}).get("sim_direction") or state["cfg"]["sim_direction"])
    return scoring.orient(float(model["sim_gain"]), sim_dir) > scoring.orient(float(wb["sim_gain"]), sim_dir)


def best_sim_model(state: Mapping[str, Any], *, latency_compliant_only: bool = False) -> dict[str, Any] | None:
    """Return the simulated candidate with highest real simulation gain (optionally restricted to latency-compliant)."""
    sims = simulated_models(state)
    if latency_compliant_only:
        sims = [m for m in sims if m["id"] != "M000" and meets_latency_target(state, m)]
    if not sims:
        return None
    sim_dir = str((state.get("plumb") or {}).get("sim_direction") or state["cfg"]["sim_direction"])
    req_all = bool(state["cfg"].get("require_all_cases_non_regression"))
    return max(
        sims,
        key=lambda m: (
            1 if (not req_all or case_regression_summary(state, m)["all_non_regressing"]) else 0,
            scoring.orient(float(m["sim_gain"]), sim_dir),
        ),
    )


def pareto_frontier_models(
    models_seq: Sequence[Mapping[str, Any]],
    *,
    sim_direction: str,
    gain_key: str = "sim_gain",
) -> list[dict[str, Any]]:
    """Compute non-dominated (min latency_ms, best gain_key) Pareto frontier sorted monotonically by latency_ms."""
    valid = [
        dict(m)
        for m in models_seq
        if scoring.is_num(m.get("latency_ms")) and float(m["latency_ms"]) > 0.0 and scoring.is_num(m.get(gain_key))
    ]
    if not valid:
        return []
    valid.sort(key=lambda m: (float(m["latency_ms"]), -scoring.orient(float(m[gain_key]), sim_direction)))
    front: list[dict[str, Any]] = []
    best_or_gain: float | None = None
    for m in valid:
        g_or = scoring.orient(float(m[gain_key]), sim_direction)
        if best_or_gain is None or g_or > best_or_gain + 1e-9:
            front.append(m)
            best_or_gain = g_or
    return front


def pick_sentinel_cases(state: Mapping[str, Any], max_cases: int = 1) -> list[str]:
    """Select the most informative high-variance / bottleneck sentinel case(s) for Stage-1 Fast Simulation."""
    dom_cases = [str(c).strip() for c in ((state.get("domain_bg") or {}).get("sentinel_cases") or ()) if str(c).strip()]
    frozen = state.get("case_ids") or []
    dom_cases = [case for case in dom_cases if not frozen or case in frozen]
    if dom_cases:
        return dom_cases[:max_cases]
    cfg_cases = [str(c).strip() for c in (state["cfg"].get("sentinel_cases") or ()) if str(c).strip()]
    cfg_cases = [case for case in cfg_cases if not frozen or case in frozen]
    if cfg_cases:
        return cfg_cases[:max_cases]

    sims = simulated_models(state)
    sim_dir = str((state.get("plumb") or {}).get("sim_direction") or state["cfg"]["sim_direction"])
    if len(sims) >= 2:
        shares = scoring.case_variance_shares(sims, sim_direction=sim_dir)
        if shares:
            return [str(s["case"]) for s in shares[:max_cases]]

    base = baseline_model(state) or {}
    b_cases = base.get("cases") if isinstance(base.get("cases"), Mapping) else {}
    wb = wb_baseline(state) or {}
    w_cases = wb.get("cases") if isinstance(wb.get("cases"), Mapping) else {}
    first_cases = (sims[0].get("cases") if sims and isinstance(sims[0].get("cases"), Mapping) else {}) or {}

    if len(b_cases) >= 2 and w_cases:
        ranked_gap = sorted(
            (c for c in b_cases if scoring.is_num(b_cases.get(c)) and scoring.is_num(w_cases.get(c))),
            key=lambda c: scoring.orient(float(w_cases[c]), sim_dir) - scoring.orient(float(b_cases[c]), sim_dir),
            reverse=True,
        )
        if ranked_gap:
            return [str(c) for c in ranked_gap[:max_cases]]

    # Unlock sentinel case even before M000 finishes training by using WB_BASE or first completed white-box sim!
    ref_cases = b_cases if len(b_cases) >= 2 else (w_cases if len(w_cases) >= 2 else first_cases)
    if len(ref_cases) < 2:
        return []
    ranked_worst = sorted(
        (c for c in ref_cases if scoring.is_num(ref_cases.get(c))),
        key=lambda c: scoring.orient(float(ref_cases[c]), sim_dir),
    )
    return [str(c) for c in ranked_worst[:max_cases]]


def breakthrough_models(state: Mapping[str, Any], island_id: str | None = None) -> list[dict[str, Any]]:
    """Return verified full-sim candidates that unlocked breakthrough status (eligible for micro-refinement)."""
    sims = [m for m in simulated_models(state) if m["id"] != "M000"]
    if island_id:
        sims = [m for m in sims if m.get("island") == island_id]
    if not sims:
        return []
    sim_dir = str((state.get("plumb") or {}).get("sim_direction") or state["cfg"]["sim_direction"])
    front_ids = {m["id"] for m in pareto_frontier_models(simulated_models(state), sim_direction=sim_dir)}
    out: list[dict[str, Any]] = []
    for m in sims:
        beats_base = beats_m000_baseline(state, m) and (not wb_baseline(state) or beats_wb_baseline(state, m))
        pareto_leap = m["id"] in front_ids and beats_m000_baseline(state, m)
        if beats_base or pareto_leap:
            out.append(m)
    return out


def should_promote_fast_sim(
    state: Mapping[str, Any],
    model: Mapping[str, Any],
    *,
    fast_gain: float,
    fast_cases: Mapping[str, float],
    recommend_override: bool | None = None,
) -> tuple[bool, str]:
    """Opportunity-cost & Pareto-frontier adaptive decision for Stage-1 Sentinel -> Stage-2 Full Simulation."""
    if recommend_override is False:
        return False, "sim_monitor flagged sentinel anomaly/degradation"
    if model.get("intent") == "falsify" or recommend_override is True:
        return True, "falsify probe or explicit monitor promotion"

    s_dir = str((state.get("plumb") or {}).get("sim_direction") or state["cfg"]["sim_direction"])
    base = baseline_model(state) or {}
    wb = wb_baseline(state) or {}
    b_cases = base.get("cases") if isinstance(base.get("cases"), Mapping) else {}
    w_cases = wb.get("cases") if isinstance(wb.get("cases"), Mapping) else {}
    ref_map = b_cases if any(scoring.is_num(b_cases.get(k)) for k in fast_cases) else w_cases
    matched_ref = [float(ref_map[k]) for k in fast_cases if scoring.is_num(ref_map.get(k))]
    if not matched_ref:
        return True, "no baseline sentinel anchor yet"

    ref_mean = sum(matched_ref) / len(matched_ref)
    cand_or = scoring.orient(fast_gain, s_dir)
    ref_or = scoring.orient(ref_mean, s_dir)

    # Check whether candidate pioneers a strictly faster latency region on the Pareto curve
    cand_lat = (
        float(model["latency_ms"])
        if scoring.is_num(model.get("latency_ms")) and float(model["latency_ms"]) > 0
        else None
    )
    sims = simulated_models(state)
    same_or_faster_sent: list[float] = []
    for sm in sims:
        sm_cases = sm.get("cases") if isinstance(sm.get("cases"), Mapping) else {}
        sm_vals = [float(sm_cases[k]) for k in fast_cases if scoring.is_num(sm_cases.get(k))]
        if not sm_vals:
            continue
        sm_lat = (
            float(sm["latency_ms"]) if scoring.is_num(sm.get("latency_ms")) and float(sm["latency_ms"]) > 0 else None
        )
        if cand_lat is None or (sm_lat is not None and sm_lat <= cand_lat * 1.03):
            same_or_faster_sent.append(scoring.orient(sum(sm_vals) / len(sm_vals), s_dir))
    is_latency_pioneer = cand_lat is not None and not same_or_faster_sent

    # Live simulation queue congestion (opportunity cost of Full Run!)
    all_models = state.get("models") or {}
    full_sim_backlog = sum(
        1
        for mid, m in all_models.items()
        if mid != model.get("id") and m.get("stage") in ("ready_sim", "simulating", "monitoring")
    )

    # Severe sentinel drop is always stopped early to protect precious simulation slots
    severe_drop_margin = 0.12 * max(0.5, abs(ref_or))
    if cand_or < ref_or - severe_drop_margin:
        return False, f"sentinel {fast_gain:.4g} regressed below baseline anchor {ref_mean:.4g}"

    # 1. Idle Simulation Pipe (opportunity cost ~ 0): keep precious simulation fed if close to baseline or faster!
    if full_sim_backlog == 0 and (cand_or >= ref_or - 1e-6 or is_latency_pioneer):
        return True, "simulation pipe idle & candidate competitive/Pareto-pioneering"

    # 2. Congested Simulation Queue (opportunity cost HIGH): require challenging the live Pareto bracket frontier!
    if full_sim_backlog >= 2 and same_or_faster_sent:
        bracket_best = max(same_or_faster_sent)
        if bracket_best > ref_or + 1e-6:
            # Must close at least 45% of the gap toward current bracket frontier (not merely +0.01 over stale M000!)
            req_or = ref_or + 0.45 * (bracket_best - ref_or)
            if cand_or < req_or - 1e-6:
                return (
                    False,
                    f"sim queue congested (backlog={full_sim_backlog}) & sentinel {fast_gain:.4g} "
                    "dominated in its latency bracket",
                )

    if cand_or >= ref_or - 1e-6 or (is_latency_pioneer and cand_or >= ref_or - 0.04 * max(0.5, abs(ref_or))):
        return True, "passed Pareto/sentinel gate"
    return False, f"sentinel {fast_gain:.4g} < baseline {ref_mean:.4g}"


def raw_train_gap_stats(state: Mapping[str, Any]) -> dict[str, Any]:
    """Quantify baseline rank correlation between raw training metric and real simulation gain (neural models)."""
    sims = [m for m in simulated_models(state) if scoring.is_num(m.get("train_val"))]
    t_dir = str((state.get("plumb") or {}).get("train_direction") or state["cfg"]["train_direction"])
    s_dir = str((state.get("plumb") or {}).get("sim_direction") or state["cfg"]["sim_direction"])
    tx = [scoring.orient(float(m["train_val"]), t_dir) for m in sims]
    sy_raw = [float(m["sim_gain"]) for m in sims]
    sy = [scoring.orient(v, s_dir) for v in sy_raw]
    pair_acc, conc, tot = scoring.pairwise_concordance(tx, sy)
    return {
        "n": len(sims),
        "tau": scoring.kendall_tau(tx, sy),
        "spearman": scoring.spearman_rho(tx, sy),
        "pair_acc": pair_acc,
        "pairs": [conc, tot],
        "top3_recall": scoring.top_k_recall(tx, sy, k=3),
        "top1_regret": scoring.top_1_regret(tx, sy_raw, sim_direction=s_dir),
    }


def refresh_proxy_leaderboard(state: dict[str, Any]) -> list[dict[str, Any]]:
    """Recompute stats for every registered proxy against all full-run simulated candidates best-first."""
    sims = simulated_models(state)
    s_dir = str((state.get("plumb") or {}).get("sim_direction") or state["cfg"]["sim_direction"])
    min_prosp = int(state["cfg"]["min_prospective_trials"])
    ranked: list[dict[str, Any]] = []
    for pid in state.get("proxy_order") or ():
        p = state["proxies"].get(pid)
        if not isinstance(p, dict) or p.get("status") == "disabled":
            continue
        stats = scoring.evaluate_proxy_stats(p, sims, sim_direction=s_dir, min_prospective=min_prosp)
        p["stats"] = stats
        ranked.append(p)

    tier_rank = {"verified": 2, "promising": 1, "calibrating": 0}
    ranked.sort(
        key=lambda p: (
            tier_rank.get(str(p["stats"]["tier"]), 0),
            float(p["stats"]["prospective_pair_acc"]) if p["stats"]["prospective_pair_acc"] is not None else -2.0,
            float(p["stats"]["effective_corr"]) if p["stats"]["effective_corr"] is not None else -2.0,
            1 if p.get("kind") == "script" else 0,
        ),
        reverse=True,
    )
    return ranked


def best_proxy(state: dict[str, Any]) -> dict[str, Any] | None:
    """Return highest-ranked active proxy, preferring verified prospective performance and script speed on ties."""
    board = refresh_proxy_leaderboard(state)
    return board[0] if board else None


def schedule_ready_sims(state: dict[str, Any], ready_models: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Return ready simulation candidates ordered by Cross-Island Fair Round-Robin + Falsify + Top Proxy."""
    champ = best_proxy(state)
    return islands.fair_sim_schedule_order(state, ready_models, best_proxy_obj=champ)


def should_trigger_milestone(state: Mapping[str, Any], wall_seconds: float) -> bool:
    """Check whether periodic milestone report conditions are met without interrupting running jobs."""
    if state.get("report_busy") or state.get("closing") or not state["plumb"].get("ready"):
        return False
    if state.get("force_report"):
        return True
    sims_n = len(fully_closed_sim_models(state))
    if sims_n - int(state.get("last_report_sims") or 0) >= int(state["cfg"]["report_every_sims"]):
        return True
    elapsed_h = (float(wall_seconds) - float(state.get("last_report_wall") or 0.0)) / 3600.0
    return bool(state.get("dirty_since_report")) and elapsed_h >= float(state["cfg"]["report_every_hours"])


def convergence_reached(state: dict[str, Any]) -> bool:
    """Return True when optional ``target_rank_corr > 0``, proxy & gain/case targets hold, and WB_BASE is beaten."""
    target_corr = float(state["cfg"]["target_rank_corr"])
    sims = fully_closed_sim_models(state)
    if target_corr <= 0.0 or len(sims) < int(state["cfg"]["min_verified_models"]):
        return False
    champ = best_proxy(state)
    if champ is None or champ["stats"].get("tier") != "verified":
        return False
    pst = champ["stats"]
    corr_ok = (pst.get("prospective_tau") is not None and float(pst["prospective_tau"]) >= target_corr) or (
        pst.get("hist_tau") is not None
        and float(pst["hist_tau"]) >= target_corr
        and pst.get("prospective_pair_acc") is not None
        and float(pst["prospective_pair_acc"]) >= target_corr
    )
    best_m = best_sim_model(state)
    if not corr_ok or not beats_wb_baseline(state, best_m):
        return False
    if (
        state["cfg"].get("require_all_cases_non_regression")
        and not case_regression_summary(state, best_m)["all_non_regressing"]
    ):
        return False
    target_gain = float(state["cfg"]["target_sim_gain"])
    if target_gain <= 0.0:
        return True
    if best_m is None:
        return False
    s_dir = str((state.get("plumb") or {}).get("sim_direction") or state["cfg"]["sim_direction"])
    return scoring.orient(float(best_m["sim_gain"]), s_dir) >= scoring.orient(target_gain, s_dir)


__all__ = [
    "baseline_model",
    "beats_m000_baseline",
    "beats_wb_baseline",
    "best_proxy",
    "best_sim_model",
    "case_regression_summary",
    "clean_change_tag",
    "convergence_reached",
    "fast_sim_models",
    "fully_closed_sim_models",
    "meets_latency_target",
    "new_state",
    "next_id",
    "pareto_frontier_models",
    "pick_sentinel_cases",
    "push_notice",
    "raw_train_gap_stats",
    "refresh_proxy_leaderboard",
    "schedule_ready_sims",
    "should_trigger_milestone",
    "simulated_models",
    "target_latency_ms",
    "wb_baseline",
]
