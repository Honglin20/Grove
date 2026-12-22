"""Round state bookkeeping, focus diversification, and headline helpers for Greedy."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from grove.api import ContextProtocol

from .prompts import (
    _CAND_MENTION_RE,
    _MAX_RECENT_ANCHOR_FAILURES,
    MUTATION_FOCI,
    _format_score,
    effective_score_key,
)


def initial_greedy_state(*, research_mode: bool = False) -> dict[str, Any]:
    return {
        "research_mode": research_mode,
        "research_ctx": None,
        "effective_score_key": None,
        "effective_direction": None,
        "best_cand_id": None,
        "best_score": None,
        "first_score": None,
        "candidates": {},
        "cand_order": [],
        "next_cand_seq": 0,
        "minted": 0,
        "completed": 0,
        "improvements": 0,
        "inserts": [],
        "recent_failures_on_anchor": [],
        "anchor_focus_order": {},
        "anchor_spawn_count": {},
        "eval_history": [],
        "eval_seq": 0,
        "bare": 0,
        "reevaluate": None,
        "round_no": 0,
        "round_members": [],
        "rounds": [],
    }


def effective_max_total(ctx: ContextProtocol) -> int:
    rctx = ctx.state.get("research_ctx")
    if isinstance(rctx, Mapping):
        lim = (rctx.get("limits") or {}).get("max_proposals")
        if isinstance(lim, int) and lim > 0:
            return lim
    return max(1, int(ctx.inputs["max_total_tasks"]))


def effective_max_concurrent(ctx: ContextProtocol) -> int:
    rctx = ctx.state.get("research_ctx")
    if isinstance(rctx, Mapping) and "max_concurrent_tasks" not in ctx.inputs:
        lim = (rctx.get("limits") or {}).get("max_concurrent_workers")
        if isinstance(lim, int) and lim > 0:
            return lim
    return max(1, int(ctx.inputs["max_concurrent_tasks"]))


def in_flight_candidates(state: Mapping[str, Any]) -> list[dict[str, Any]]:
    cands = state["candidates"]
    return [cands[cid] for cid in state["cand_order"] if cands[cid]["status"] == "running"]


def is_round_open(state: Mapping[str, Any]) -> bool:
    cands = state["candidates"]
    return any(cid in cands and cands[cid]["status"] == "running" for cid in state["round_members"])


def record_eval_point(
    state: dict[str, Any],
    *,
    cand: Mapping[str, Any],
    score: float | None,
    improved: bool,
    best: float | None = None,
) -> None:
    state["eval_seq"] = int(state["eval_seq"]) + 1
    state["eval_history"].append(
        {
            "idx": state["eval_seq"],
            "cand": cand["id"],
            "score": score,
            "best": state["best_score"] if best is None else best,
            "improved": improved,
            "tag": cand["tag"],
        }
    )


def record_anchor_non_improvement(
    state: dict[str, Any],
    cand: Mapping[str, Any],
    *,
    outcome: str,
) -> None:
    entry = {
        "cand": cand["id"],
        "anchor": cand["parent"],
        "outcome": outcome,
        "score": cand["score"],
        "focus": cand["focus"],
        "summary": cand.get("hypothesis") or cand.get("last_summary") or "",
        "error": cand.get("last_error") or "",
    }
    history: list[dict[str, Any]] = state["recent_failures_on_anchor"]
    history.append(entry)
    if len(history) > _MAX_RECENT_ANCHOR_FAILURES:
        del history[: len(history) - _MAX_RECENT_ANCHOR_FAILURES]


def resolve_anchor_parent(state: Mapping[str, Any], user_note: str | None) -> str | None:
    if user_note:
        for mentioned in _CAND_MENTION_RE.findall(user_note):
            target = state["candidates"].get(mentioned)
            if target is not None and (target.get("last_code_task") or target.get("score") is not None):
                return mentioned
    best_cid = state.get("best_cand_id")
    return str(best_cid) if best_cid is not None else None


def assign_diversified_focus(
    ctx: ContextProtocol,
    *,
    parent_id: str | None,
    tag: str,
) -> str:
    if tag == "user":
        return "user_note"

    s = ctx.state
    anchor_key = parent_id or "__root__"
    order_map: dict[str, list[int]] = s["anchor_focus_order"]
    count_map: dict[str, int] = s["anchor_spawn_count"]

    if anchor_key not in order_map:
        indices = list(range(len(MUTATION_FOCI)))
        ctx.rng.shuffle(indices)
        order_map[anchor_key] = indices
        count_map[anchor_key] = 0

    perm = order_map[anchor_key]
    offset = int(count_map.get(anchor_key, 0))
    active_sibling_foci = {c["focus"] for c in in_flight_candidates(s) if c["parent"] == parent_id}

    chosen_name = MUTATION_FOCI[perm[offset % len(perm)]][0]
    for shift in range(len(perm)):
        idx = perm[(offset + shift) % len(perm)]
        cand_focus = MUTATION_FOCI[idx][0]
        if cand_focus not in active_sibling_foci:
            chosen_name = cand_focus
            break

    count_map[anchor_key] = offset + 1
    return chosen_name


def emit_throttled_headline(ctx: ContextProtocol, *, improved: bool) -> None:
    s = ctx.state
    completed = int(s["completed"])
    max_total = effective_max_total(ctx)
    anchor_label = s["best_cand_id"] or ("baseline" if s.get("research_mode") else None)
    best_disp = f"{_format_score(s['best_score'])} ({anchor_label})" if s["best_score"] is not None else "—"
    if improved:
        text = f"Greedy {completed}/{max_total} · new best {best_disp} · improvements {s['improvements']}"
        ctx.headline(text, notify=True)
    elif completed > 0 and completed % 5 == 0:
        ctx.headline(
            f"Greedy {completed}/{max_total} · best {best_disp} · improvements {s['improvements']}", notify=True
        )
    else:
        ctx.headline(f"Greedy {completed}/{max_total} · best {best_disp}", notify=False)


def emit_round_headline(ctx: ContextProtocol, *, winner: dict[str, Any] | None, size: int) -> None:
    s = ctx.state
    completed = int(s["completed"])
    max_total = effective_max_total(ctx)
    round_no = int(s["round_no"])
    if winner is not None:
        text = (
            f"Greedy {completed}/{max_total} · round {round_no}: best of {size} is {winner['id']} "
            f"({_format_score(winner['score'])}), now the anchor · improvements {s['improvements']}"
        )
        ctx.headline(text, notify=True)
        return
    anchor_label = s["best_cand_id"] or ("baseline" if s.get("research_mode") else None)
    best_disp = f"{_format_score(s['best_score'])} ({anchor_label})" if s["best_score"] is not None else "—"
    text = f"Greedy {completed}/{max_total} · round {round_no}: none of {size} beat {best_disp}"
    ctx.headline(text, notify=completed > 0 and completed % 5 == 0)


def best_code_task_id(state: Mapping[str, Any]) -> str | None:
    best_cid = state.get("best_cand_id")
    cands = state.get("candidates", {})
    if not isinstance(best_cid, str) or not isinstance(cands, Mapping):
        return None
    best_cand = cands.get(best_cid)
    if not isinstance(best_cand, Mapping):
        return None
    tid = best_cand.get("last_code_task")
    return str(tid) if isinstance(tid, str) and tid.strip() else None


def build_finish_summary(ctx: ContextProtocol) -> str:
    s = ctx.state
    score_key = effective_score_key(ctx)
    completed = int(s["completed"])
    improvements = int(s["improvements"])
    rounds = len(s["rounds"])
    if s["best_cand_id"] is not None and s["best_score"] is not None:
        best_tid = best_code_task_id(s)
        tid_note = f" (task={best_tid})" if best_tid else ""
        return (
            f"Greedy hill-climbing finished {rounds} rounds ({completed} candidates, "
            f"{improvements} accepted improvements): "
            f"best {s['best_cand_id']}{tid_note} with {score_key}={_format_score(s['best_score'])}."
        )
    if s.get("research_mode") and s.get("best_score") is not None:
        return (
            f"Greedy hill-climbing finished {rounds} rounds ({completed} candidates, 0 improvements over baseline): "
            f"retained baseline with {score_key}={_format_score(s['best_score'])}."
        )
    return (
        f"Greedy hill-climbing finished {rounds} rounds ({completed} candidates) "
        "without a valid scored candidate."
    )
