"""Dynamic direction portfolio, anti-stagnation mode dispatcher, and orthogonal synthesis selector for XAI."""

from __future__ import annotations

import math
import random
from collections.abc import Mapping
from typing import Any

from . import scoring
from . import state as st

_ACTIVE_STAGES = frozenset({"coding", "repair_pending", "verifying", "ready_eval", "evaluating"})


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
    """Count candidates in ``direction_id`` currently coding, under review, queued, or evaluating."""
    return sum(1 for c in direction_candidates(state, direction_id) if c.get("stage") in _ACTIVE_STAGES)


def needs_critic_intervention(state: Mapping[str, Any]) -> tuple[bool, str]:
    """Check if periodic review or multi-direction stagnation requires Critic strategic intervention."""
    flagged = state.get("pending_branch_reviews")
    if flagged:
        details = [
            f"{cid} ({state['candidates'][cid]['direction_id']}): {state['candidates'][cid]['verification_reason']}"
            for cid in flagged
        ]
        reason = "verifier 判定分支剩余潜力低，已封锁深化并要求从 M000 跳框。请复盘并提出替代机理。"
        return True, "\n".join([reason, *details])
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


def needs_assignment_refill(state: Mapping[str, Any]) -> tuple[bool, str]:
    """Ask for a new batch before coding slots drain, without a planning loop on empty reviews."""
    cfg = state["cfg"]
    issued = state["seq"]["cand"]
    width = cfg["max_concurrent_explorers"]
    remaining = cfg["max_candidates"] - issued if cfg["max_candidates"] else width
    if issued == state.get("last_planning_cand"):
        return False, ""
    coding = sum(c["stage"] == "coding" for c in state["candidates"].values())
    if coding < width or len(state["recommendations"]) < min(remaining, width):
        return True, "请根据完整节点账本与提交线索，提前补充下一批互不重叠的单项实验。"
    return False, ""


def _eligible_deepen_parents(state: Mapping[str, Any], direction_id: str) -> list[dict[str, Any]]:
    """Return evaluated candidates in ``direction_id`` that still have remaining ``deepen`` quota."""
    max_streak = int(state["cfg"]["max_deepen_streak"])
    cands = direction_candidates(state, direction_id)
    busy = {c.get("git_parent") for c in state["candidates"].values() if c.get("stage") in _ACTIVE_STAGES}
    return [
        c
        for c in cands
        if c.get("stage") == "done"
        and c.get("is_pure_whitebox") is True
        and scoring.is_num(c.get("raw_metric"))
        and int(c.get("deepen_children") or 0) < max_streak
        and c.get("allow_deepen") is True
        and c["id"] not in busy
        and not c.get("basin_exhausted", False)
    ]


def _pick_boltzmann_parent(
    state: Mapping[str, Any],
    pool: list[dict[str, Any]],
    rng: random.Random,
) -> dict[str, Any]:
    """Select an intra-direction parent balancing accuracy, verified constant count, and UCB exploration."""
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
        scores.append(norm_q + ucb)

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
    local_done: list[dict[str, Any]],
) -> tuple[dict[str, Any], dict[str, Any]] | None:
    """Find a top candidate in ``target_dir_id`` and the most structurally complementary foreign elite."""
    _, m_dir, _ = st.resolved_metric_info(state)
    foreign_done = [c for c in st.evaluated_whitebox_cands(state) if c.get("direction_id") != target_dir_id]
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


def hypothesis_key(text: str) -> str:
    """Mechanical duplicate check. Scout and critic judge mathematical overlap."""
    return " ".join(text.casefold().split())


def enqueue(state: dict[str, Any], recommendations: list[Any], *, source: str) -> int:
    """Admit one-shot hypotheses. A named parent or partner is never silently substituted."""
    known = {
        hypothesis_key(item.get("hypothesis", ""))
        for item in [*state["recommendations"], *state["candidates"].values()]
    }
    active = {d["id"] for d in active_directions(state)}
    done = {c["id"]: c for c in st.evaluated_whitebox_cands(state)}
    additions = []
    for item in recommendations:
        if not isinstance(item, Mapping):
            continue
        did = str(item.get("direction_id") or "")
        text = item.get("hypothesis")
        if did not in active or not isinstance(text, str) or not text.strip() or hypothesis_key(text) in known:
            continue
        parent = str(item.get("parent_id") or "")
        partners = item.get("inspired_by", [])
        if parent and parent != "M000" and (parent not in done or done[parent]["direction_id"] != did):
            continue
        if not isinstance(partners, list) or any(
            not isinstance(pid, str) or pid not in done or done[pid]["direction_id"] == did for pid in partners
        ):
            continue
        if partners and parent not in done:
            continue
        known.add(hypothesis_key(text))
        additions.append(
            {
                "direction_id": did,
                "hypothesis": text.strip(),
                "parent_id": parent,
                "inspired_by": list(dict.fromkeys(partners)),
                "source": source,
                "reason": str(item.get("reason") or ""),
            }
        )
    if source == "critic":
        state["recommendations"][:0] = additions
    else:
        state["recommendations"].extend(additions)
    return len(additions)


def _direction_plan(
    state: Mapping[str, Any], direction: Mapping[str, Any], rng: random.Random
) -> dict[str, Any] | None:
    did = direction["id"]
    history = direction_candidates(state, did)
    flagged = direction["force_leap_ids"]
    forced = bool(flagged) or direction["stagnant_streak"] >= state["cfg"]["stagnation_patience"]
    pool = [] if forced else _eligible_deepen_parents(state, did)
    eligible = {c["id"] for c in pool}
    order = next(
        (
            item
            for item in state["recommendations"]
            if item["direction_id"] == did and (item["parent_id"] in ("", "M000") or item["parent_id"] in eligible)
        ),
        None,
    )
    if order is None:
        return None
    parent = order["parent_id"]
    partners = order["inspired_by"]
    if not parent and pool:
        promising = [c for c in pool if c.get("is_micro_tweak") and not c.get("deepen_children")]
        pair = None if promising else _pick_orthogonal_synthesis_pair(state, did, pool)
        if pair and rng.random() < 0.28:
            parent, partners = pair[0]["id"], [pair[1]["id"]]
        else:
            parent = _pick_boltzmann_parent(state, promising or pool, rng)["id"]
    parent = parent or "M000"
    avoid = []
    if parent == "M000":
        mode = "paradigm_leap" if history else "genesis"
        if history:
            avoid = [*flagged, *(c["id"] for c in history[-4:])]
            avoid.extend(state["candidates"][cid]["git_parent"] for cid in flagged)
    else:
        mode = "synthesis" if partners else "deepen"
    reason = order["reason"] or f"{order['source']} 分配的独立假设，代码父节点 {parent}"
    if forced:
        reason = "分支潜力不足或方向停滞，强制从 M000 跳框。" + reason
    elif parent != "M000":
        reason += " " + state["candidates"][parent].get("verification_reason", "")
    return {
        "direction_id": did,
        "mode": mode,
        "git_parent": parent,
        "logical_parent": parent,
        "inspired_by": partners,
        "avoid_ids": list(dict.fromkeys(cid for cid in avoid if cid != "M000")),
        "rationale": reason,
        "order": order,
    }


def plan_next_exploration(state: Mapping[str, Any], rng: random.Random) -> dict[str, Any] | None:
    """Prefer idle directions, then distinct experiments on another free parent."""
    ranked = sorted(
        active_directions(state),
        key=lambda d: (direction_inflight_count(state, d["id"]), len(direction_candidates(state, d["id"])), d["index"]),
    )
    for direction in ranked:
        plan = _direction_plan(state, direction, rng)
        if plan:
            return plan
    return None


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
                    best_raw is not None and base_v is not None and scoring.is_better(best_raw, base_v, direction=m_dir)
                ),
            }
        )
    return rows
