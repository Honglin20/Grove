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
    eval_n = state["seq"]["eval"]
    last_c = state["last_critic_eval_seq"]
    if eval_n == 0:
        return False, ""
    flagged = state.get("pending_branch_reviews")
    if flagged:
        details = [f"{cid}: {state['candidates'][cid]['verification_reason']}" for cid in flagged]
        return True, "\n".join(["分支已完成正式评测，请复盘剩余潜力并给出替代机理。", *details])
    if last_c == 0:
        return True, "首个白盒候选已完成实测，请根据结果规划下一步。"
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
    if not state["seq"]["eval"] or issued == state.get("last_planning_cand"):
        return False, ""
    coding = sum(c["stage"] == "coding" for c in state["candidates"].values())
    if coding < width or len(state["recommendations"]) < min(remaining, width):
        return True, "请根据完整节点账本与提交线索，提前补充下一批互不重叠的单项实验。"
    return False, ""


def _busy_git_parents(state: Mapping[str, Any]) -> set[str]:
    return {
        str(c.get("git_parent"))
        for c in state["candidates"].values()
        if c.get("stage") in _ACTIVE_STAGES and c.get("git_parent")
    }


def _eligible_deepen_parents(
    state: Mapping[str, Any], direction_id: str, *, reconsider: bool = False
) -> list[dict[str, Any]]:
    """Only an explicit critic argument can reopen a low-priority or exhausted parent."""
    max_streak = int(state["cfg"]["max_deepen_streak"])
    cands = direction_candidates(state, direction_id)
    busy = _busy_git_parents(state)
    return [
        c
        for c in cands
        if c.get("stage") == "done"
        and (c.get("is_pure_whitebox") is True or c.get("is_stepping_stone") is True)
        and scoring.is_num(c.get("raw_metric"))
        and c["id"] not in busy
        and (
            reconsider
            or (
                int(c.get("deepen_children") or 0) < max_streak
                and c.get("allow_deepen") is True
                and not c.get("basin_exhausted", False)
            )
        )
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


def hypothesis_key(text: str) -> str:
    """Mechanical duplicate check. Scout and critic judge mathematical overlap."""
    return " ".join(text.casefold().split())


def enqueue(state: dict[str, Any], recommendations: list[Any], *, source: str) -> int:
    """Admit one-shot hypotheses across pure white-box nodes, stepping stones, and cross-direction fusion."""
    known = {
        hypothesis_key(item.get("hypothesis", ""))
        for item in [*state["recommendations"], *state["candidates"].values()]
    }
    active = {d["id"] for d in active_directions(state)}
    parentable = {c["id"]: c for c in st.evaluated_parentable_cands(state)}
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
        if parent and parent != "M000" and parent not in parentable:
            continue
        if not isinstance(partners, list) or any(
            not isinstance(pid, str) or pid not in parentable or pid == parent for pid in partners
        ):
            continue
        if partners and parent not in parentable:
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
                "continue_reason": (
                    item["continue_reason"].strip()
                    if source == "critic" and isinstance(item.get("continue_reason"), str)
                    else ""
                ),
            }
        )
    if source == "critic":
        state["recommendations"][:0] = additions
    else:
        state["recommendations"].extend(additions)
    return len(additions)


def _order_parent_ready(
    item: Mapping[str, Any],
    *,
    forced: bool,
    eligible: set[str],
    reconsider: set[str],
    cross_eligible: set[str],
) -> bool:
    pid = item["parent_id"]
    if pid in ("", "M000") or pid in eligible:
        return True
    if item.get("continue_reason") and (pid in reconsider or pid in cross_eligible):
        return True
    return not forced and pid in cross_eligible


def _direction_plan(
    state: Mapping[str, Any], direction: Mapping[str, Any], rng: random.Random
) -> dict[str, Any] | None:
    did = direction["id"]
    # Parallel siblings have no result yet. They cannot justify a framework jump or opening references.
    history = [c for c in direction_candidates(state, did) if c["stage"] in ("done", "disproved")]
    flagged = direction["force_leap_ids"]
    forced = bool(flagged) or direction["stagnant_streak"] >= state["cfg"]["stagnation_patience"]
    pool = [] if forced else _eligible_deepen_parents(state, did)
    eligible = {c["id"] for c in pool}
    reconsider = {c["id"] for c in _eligible_deepen_parents(state, did, reconsider=True)}
    busy = _busy_git_parents(state)
    cross_eligible = {
        c["id"] for c in st.evaluated_parentable_cands(state) if c.get("direction_id") != did and c["id"] not in busy
    }
    order = next(
        (
            item
            for item in state["recommendations"]
            if item["direction_id"] == did
            and _order_parent_ready(
                item,
                forced=forced,
                eligible=eligible,
                reconsider=reconsider,
                cross_eligible=cross_eligible,
            )
        ),
        None,
    )
    if order is None:
        return None
    parent = order["parent_id"]
    partners = order["inspired_by"]
    if not parent and pool:
        stepping = [c for c in pool if c.get("is_stepping_stone") and not c.get("deepen_children")]
        promising = [c for c in pool if c.get("is_micro_tweak") and not c.get("deepen_children")]
        parent = _pick_boltzmann_parent(state, stepping or promising or pool, rng)["id"]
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
    if order.get("continue_reason") and parent != "M000":
        reason = f"Critic 继续投入依据：{order['continue_reason']}。{reason}"
    elif forced:
        reason = "分支潜力不足或方向停滞，从 M000 重新探索。" + reason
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
        done = [
            c
            for c in cands
            if c.get("stage") == "done" and c.get("is_pure_whitebox") is True and scoring.is_num(c.get("raw_metric"))
        ]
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
                "inspired_refs": list(d.get("inspired_refs") or ()),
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
