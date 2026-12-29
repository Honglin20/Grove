"""Dynamic direction portfolio, anti-stagnation mode dispatcher, and orthogonal synthesis selector for XAI."""

from __future__ import annotations

import math
import random
from collections.abc import Mapping
from typing import Any

from . import scoring
from . import state as st

DEFAULT_SEED_DIRECTIONS: tuple[dict[str, str], ...] = (
    {
        "title": "第一性原理数据协方差与逆问题闭式求解",
        "short": "数据逆问题",
        "family": "first_principles_inverse_solver",
        "epistemology": "first_principles",
        "hypothesis": (
            "Derive the forward signal-generation model directly from repository code and train tensors, "
            "constructing an exact regularized/shrunk statistical inverse estimator without literature bias."
        ),
    },
    {
        "title": "实测谱结构与低秩正交子空间去噪投影",
        "short": "低秩谱子空间",
        "family": "empirical_subspace_projection",
        "epistemology": "open_literature",
        "hypothesis": (
            "Measure empirical singular-value and frequency/correlation decay on train data to project noisy "
            "observations onto an optimal low-dimensional basis without boundary leakage."
        ),
    },
    {
        "title": "多轮闭环残差重估与不确定度传播迭代",
        "short": "闭环残差迭代",
        "family": "closed_loop_iterative_refinement",
        "epistemology": "first_principles",
        "hypothesis": (
            "Surpass one-shot feedforward neural architectures via multi-step fixed-point / alternating estimation "
            "where initial soft estimates refine latent nuisance states and propagate per-element error variance."
        ),
    },
    {
        "title": "参考网络机理特征解耦与非线性鲁棒估计",
        "short": "机理解耦鲁棒",
        "family": "mechanistic_robust_estimator",
        "epistemology": "open_literature",
        "hypothesis": (
            "Probe internal representations and worst-case error slices of M000 on train data to capture non-Gaussian "
            "outliers, adaptive local regime weighting, or analytical nonlinearities."
        ),
    },
)

_ACTIVE_STAGES = frozenset({"proposed", "coding", "gating", "evaluating"})


def active_directions(state: Mapping[str, Any]) -> list[dict[str, Any]]:
    """Return currently active (non-retired) paradigm directions in creation order."""
    dirs = state.get("directions") or {}
    return [
        dirs[did] for did in state.get("direction_order") or () if did in dirs and dirs[did].get("status") == "active"
    ]


def retired_directions(state: Mapping[str, Any]) -> list[dict[str, Any]]:
    """Return retired local-optimum directions."""
    dirs = state.get("directions") or {}
    return [
        dirs[did] for did in state.get("direction_order") or () if did in dirs and dirs[did].get("status") == "retired"
    ]


def direction_candidates(state: Mapping[str, Any], direction_id: str) -> list[dict[str, Any]]:
    """Return all candidates belonging to ``direction_id``."""
    cands = state.get("candidates") or {}
    return [
        cands[cid]
        for cid in state.get("cand_order") or ()
        if cid in cands and cands[cid].get("direction_id") == direction_id
    ]


def direction_inflight_count(state: Mapping[str, Any], direction_id: str) -> int:
    """Count candidates in ``direction_id`` currently coding, gating, or evaluating."""
    return sum(1 for c in direction_candidates(state, direction_id) if c.get("stage") in _ACTIVE_STAGES)


def ensure_direction_quota(state: dict[str, Any]) -> list[dict[str, Any]]:
    """Ensure at least ``cfg['num_directions']`` active directions exist using orthogonal fallback seeds."""
    target = int(state["cfg"]["num_directions"])
    act = active_directions(state)
    created: list[dict[str, Any]] = []
    used_families = {str(d.get("family") or "") for d in (state.get("directions") or {}).values()}
    idx = 0
    while len(act) + len(created) < target:
        tmpl = DEFAULT_SEED_DIRECTIONS[idx % len(DEFAULT_SEED_DIRECTIONS)]
        idx += 1
        fam = tmpl["family"] if tmpl["family"] not in used_families else f"{tmpl['family']}_v{idx}"
        used_families.add(fam)
        entry = st.register_direction(
            state,
            title=tmpl["title"],
            short=tmpl["short"],
            family=fam,
            epistemology=tmpl.get("epistemology", ""),
            hypothesis=tmpl["hypothesis"],
        )
        created.append(entry)
    return created


def needs_critic_intervention(state: Mapping[str, Any]) -> tuple[bool, str]:
    """Check if periodic review or multi-direction stagnation requires Critic strategic intervention."""
    eval_n = int((state.get("seq") or {}).get("eval") or 0)
    if eval_n == 0:
        return False, ""
    last_c = int(state.get("last_critic_eval_seq") or 0)
    every = int(state["cfg"]["critic_every"])
    patience = int(state["cfg"]["stagnation_patience"])

    act = active_directions(state)
    stagnant_dirs = [d["id"] for d in act if int(d.get("stagnant_streak") or 0) >= patience]
    if stagnant_dirs and eval_n > last_c:
        return True, f"方向 {stagnant_dirs} 连续 {patience} 轮无显著突破，触发跳出局部最优审视与新方向挖掘"
    if eval_n - last_c >= every:
        return True, f"累计新增 {eval_n - last_c} 次白盒评测，触发阶段性机理复盘、算子提炼与盲区挖掘"
    if len(act) < int(state["cfg"]["num_directions"]) and eval_n > last_c:
        return True, "活跃方向数不足，触发新数学方向补充"
    return False, ""


def _eligible_deepen_parents(state: Mapping[str, Any], direction_id: str) -> list[dict[str, Any]]:
    """Return evaluated candidates in ``direction_id`` that still have remaining ``deepen`` quota."""
    max_streak = int(state["cfg"]["max_deepen_streak"])
    cands = direction_candidates(state, direction_id)
    return [
        c
        for c in cands
        if c.get("stage") == "done"
        and c.get("is_pure_whitebox", True)
        and scoring.is_num(c.get("raw_metric"))
        and int(c.get("deepen_children") or 0) < max_streak
        and not c.get("basin_exhausted", False)
    ]


def _pick_boltzmann_parent(
    state: Mapping[str, Any],
    pool: list[dict[str, Any]],
    rng: random.Random,
) -> dict[str, Any]:
    """Select an intra-direction parent balancing MDL accuracy, UCB under-exploration, and AST novelty."""
    if len(pool) == 1:
        return pool[0]
    _, m_dir, m_scale = st.resolved_metric_info(state)
    m0 = st.baseline_cand(state) or {}
    base_v = float(m0["raw_metric"]) if scoring.is_num(m0.get("raw_metric")) else None

    raw_u = [
        scoring.mdl_score(
            float(c["raw_metric"]),
            base_val=base_v,
            direction=m_dir,
            scale=m_scale,
            n_white_params=int(c.get("n_white_params") or 0),
            ast_nodes=int(c.get("ast_nodes") or 40),
        )
        for c in pool
    ]
    lo, hi = min(raw_u), max(raw_u)
    span = hi - lo
    total_n = len(pool)
    scores: list[float] = []
    for idx, cand in enumerate(pool):
        norm_q = (raw_u[idx] - lo) / span if span > 1e-12 else 1.0
        visits = int(cand.get("deepen_children") or 0)
        ucb = 0.30 * math.sqrt(math.log(total_n + 1.0) / (visits + 1.0))
        nov_bonus = 0.12 * float(cand.get("ast_novelty") or 0.3)
        scores.append(norm_q + ucb + nov_bonus)

    s_max = max(scores)
    weights = [math.exp((sc - s_max) / 0.25) for sc in scores]
    pick = rng.random() * sum(weights)
    acc = 0.0
    for cand, w in zip(pool, weights, strict=True):
        acc += w
        if pick <= acc:
            return cand
    return pool[-1]


def _pick_orthogonal_synthesis_pair(
    state: Mapping[str, Any],
    target_dir_id: str,
) -> tuple[dict[str, Any], dict[str, Any]] | None:
    """Find a top candidate in ``target_dir_id`` and the most structurally complementary foreign elite."""
    _, m_dir, _ = st.resolved_metric_info(state)
    local_done = [
        c
        for c in direction_candidates(state, target_dir_id)
        if c.get("stage") == "done" and scoring.is_num(c.get("raw_metric"))
    ]
    foreign_done = [
        c
        for c in st.evaluated_whitebox_cands(state)
        if c.get("direction_id") != target_dir_id
    ]
    if not local_done or not foreign_done:
        return None

    anchor = max(local_done, key=lambda c: scoring.orient(float(c["raw_metric"]), m_dir))
    foreign_sorted = sorted(foreign_done, key=lambda c: scoring.orient(float(c["raw_metric"]), m_dir), reverse=True)[:6]
    a_prof = anchor.get("operator_profile") if isinstance(anchor.get("operator_profile"), Mapping) else {}
    partner = max(
        foreign_sorted,
        key=lambda f: (
            1.0
            - scoring.cosine_similarity(
                a_prof,
                f.get("operator_profile") if isinstance(f.get("operator_profile"), Mapping) else {},
                st.OPERATOR_AXES,
            )
        ),
    )
    return anchor, partner


def plan_next_exploration(state: Mapping[str, Any], rng: random.Random) -> dict[str, Any] | None:
    """Plan the next parallel white-box exploration task enforcing anti-stagnation & clean-slate leaps."""
    act = active_directions(state)
    if not act:
        return None

    # 1. Unseeded directions ALWAYS launch a clean-slate Genesis candidate from M000 first!
    for d in act:
        if not direction_candidates(state, d["id"]):
            return {
                "direction_id": d["id"],
                "mode": "genesis",
                "git_parent": "M000",
                "logical_parent": "M000",
                "inspired_by": [],
                "avoid_ids": [],
                "rationale": f"为新方向 {d['id']} ({d['short']}) 从干净基线建立首个纯白盒原型",
            }

    # Pick least-loaded active direction (tie-breaking by fewest total candidates)
    ranked_dirs = sorted(
        act,
        key=lambda d: (direction_inflight_count(state, d["id"]), len(direction_candidates(state, d["id"])), d["index"]),
    )
    chosen = ranked_dirs[0]
    did = str(chosen["id"])
    patience = int(state["cfg"]["stagnation_patience"])
    stagnant = int(chosen.get("stagnant_streak") or 0)
    deepen_pool = _eligible_deepen_parents(state, did)
    dir_done = [
        c for c in direction_candidates(state, did) if c.get("stage") == "done" and scoring.is_num(c.get("raw_metric"))
    ]

    # 2. Mandatory Clean-Slate Paradigm Leap when stagnant or when all existing nodes exhausted deepen quota!
    if (dir_done and not deepen_pool) or stagnant >= max(2, patience - 1):
        avoid = [str(c["id"]) for c in dir_done[-4:]]
        return {
            "direction_id": did,
            "mode": "paradigm_leap",
            "git_parent": "M000",
            "logical_parent": str(chosen.get("best_cand_id") or "M000"),
            "inspired_by": [],
            "avoid_ids": avoid,
            "rationale": (
                f"方向 {did} 局部微调配额已耗尽或连续 {stagnant} 轮停滞："
                "强制回退干净基线快照做跳框重构，严禁复用旧算子结构"
            ),
        }

    # 3. Cross-Direction Orthogonal Mechanism Synthesis (~28% chance when foreign elites exist)
    pair = _pick_orthogonal_synthesis_pair(state, did)
    if pair is not None and rng.random() < 0.28:
        anchor, partner = pair
        return {
            "direction_id": did,
            "mode": "synthesis",
            "git_parent": str(anchor["id"]),
            "logical_parent": str(anchor["id"]),
            "inspired_by": [str(partner["id"])],
            "avoid_ids": [],
            "rationale": f"跨方向机理正交融合：结合 {anchor['id']} ({did}) 与异构方向精英 {partner['id']} 的互补算子",
        }

    # 4. Quota-Capped Deepening on a valid breakthrough/unexhausted parent (else clean-slate leap)
    if deepen_pool:
        parent = _pick_boltzmann_parent(state, deepen_pool, rng)
        return {
            "direction_id": did,
            "mode": "deepen",
            "git_parent": str(parent["id"]),
            "logical_parent": str(parent["id"]),
            "inspired_by": [],
            "avoid_ids": [],
            "rationale": (
                f"在父节点 {parent['id']} 基础上做受配额约束的机理深化 "
                f"(剩余配额 {int(state['cfg']['max_deepen_streak']) - int(parent.get('deepen_children') or 0)})"
            ),
        }

    # Speculative launch when initial genesis is still running: explore a distinct clean-slate variant in parallel!
    in_flight_ids = [str(c["id"]) for c in direction_candidates(state, did)]
    return {
        "direction_id": did,
        "mode": "paradigm_leap" if in_flight_ids else "genesis",
        "git_parent": "M000",
        "logical_parent": "M000",
        "inspired_by": [],
        "avoid_ids": in_flight_ids,
        "rationale": f"高并发投机发散探索：在方向 {did} 从干净基线并行验证另一独立数学构造",
    }


def direction_leaderboard(state: Mapping[str, Any]) -> list[dict[str, Any]]:
    """Summarize live status, best NMSE/dB, gain over M000, and stagnation/leap counts for every direction."""
    _, m_dir, m_scale = st.resolved_metric_info(state)
    m0 = st.baseline_cand(state) or {}
    base_v = float(m0["raw_metric"]) if scoring.is_num(m0.get("raw_metric")) else None

    base_test = st.cand_split_raw(m0, "test")

    rows: list[dict[str, Any]] = []
    dirs = state.get("directions") or {}
    for did in state.get("direction_order") or ():
        d = dirs.get(did)
        if not d:
            continue
        cands = direction_candidates(state, did)
        done = [c for c in cands if c.get("stage") == "done" and scoring.is_num(c.get("raw_metric"))]
        best_c = max(done, key=lambda c: scoring.orient(float(c["raw_metric"]), m_dir)) if done else None
        best_raw = float(best_c["raw_metric"]) if best_c else None
        best_db = scoring.to_db(best_raw, m_scale) if best_raw is not None else None
        g_db = (
            scoring.gain_db(best_raw, base_v, direction=m_dir, scale=m_scale)
            if (best_raw is not None and base_v is not None)
            else None
        )
        t_raw = st.cand_split_raw(best_c, "test") if best_c else None
        t_db = st.cand_split_db(best_c, "test", m_scale) if best_c else None
        t_gain = (
            scoring.gain_db(t_raw, base_test, direction=m_dir, scale=m_scale)
            if (t_raw is not None and base_test is not None)
            else None
        )
        rows.append(
            {
                "id": did,
                "title": d["title"],
                "short": d["short"],
                "family": d["family"],
                "epistemology": d.get("epistemology", "open_literature"),
                "status": d["status"],
                "retire_reason": d.get("retire_reason", ""),
                "proposed_n": len(cands),
                "inflight_n": direction_inflight_count(state, did),
                "evaluated_n": len(done),
                "stagnant_streak": int(d.get("stagnant_streak") or 0),
                "leap_count": int(d.get("leap_count") or 0),
                "best_cand_id": str(best_c["id"]) if best_c else None,
                "best_raw": best_raw,
                "best_db": best_db,
                "gain_db_vs_m000": g_db,
                "best_test_raw": t_raw,
                "best_test_db": t_db,
                "test_gain_db_vs_m000": t_gain,
                "beats_m000": bool(
                    best_raw is not None
                    and base_v is not None
                    and scoring.is_better(best_raw, base_v, direction=m_dir)
                ),
            }
        )
    return rows
