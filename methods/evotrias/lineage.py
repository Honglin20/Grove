"""Multi-lineage candidate DAG, root barrier accounting, 5-trigger Note requests, and 6-panel facade."""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from typing import Any

from .panels import (
    MAX_PLOT_ITEMS,
    _clip_text,
    _is_number,
    _node_name,
    _node_summary,
    panels,
)

WARMUP_DELTA_COUNT = 4
MAX_DELTA_HISTORY = 64


def empty() -> dict[str, Any]:
    """Initialize pure JSON-serializable lineage state."""
    return {
        "seq": 0,
        "eval_seq": 0,
        "order_seq": {},
        "cands": {},
        "order": [],
        "lanes": [],
        "best_id": None,
        "best_fitness": None,
        "history": [],
        "pos_deltas": [],
        "neg_deltas": [],
    }


def get(s: dict[str, Any], cand_id: str) -> dict[str, Any]:
    """Look up a candidate record by ``cand_id``."""
    return s["lineage"]["cands"][cand_id]


def open(
    s: dict[str, Any],
    tag: str,
    *,
    root: bool = False,
    parent: str | None = None,
    refs: Sequence[str] = (),
    direction: str | None = None,
    attempts: int = 3,
    guidance: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Mint a new candidate node into ``s['lineage']``."""
    lin = s.setdefault("lineage", empty())
    lin["seq"] = int(lin.get("seq", 0)) + 1
    cid = f"c{lin['seq']:04d}"

    cands: dict[str, dict[str, Any]] = lin["cands"]
    parent_cand = cands.get(parent) if (isinstance(parent, str) and parent in cands) else None
    resolved_parent = parent if parent_cand is not None else None

    if root:
        gen = 0
        lane = cid
        lane_num = len(lin["lanes"]) + 1
        lin["lanes"].append({"id": cid, "label": f"谱系 {lane_num}", "direction": direction or "自由探索"})
    elif parent_cand is not None:
        gen = int(parent_cand.get("gen", 0)) + 1
        lane = str(parent_cand.get("lane") or parent_cand["id"])
        parent_cand["children_visits"] = int(parent_cand.get("children_visits", 0)) + 1
    else:
        gen = 0
        if lin["lanes"]:
            lane = str(lin["lanes"][0]["id"])
        else:
            lane = cid
            lin["lanes"].append({"id": cid, "label": "谱系 1", "direction": direction or "自由探索"})

    order_key = resolved_parent or "__root__"
    order_seq: dict[str, int] = lin.setdefault("order_seq", {})
    order_seq[order_key] = int(order_seq.get(order_key, 0)) + 1
    sib_order = order_seq[order_key]

    parent_fitness = parent_cand.get("fitness") if parent_cand is not None else None
    cur_best = s.get("best_fitness") if s.get("best_fitness") is not None else lin.get("best_fitness")

    cand: dict[str, Any] = {
        "id": cid,
        "tag": str(tag),
        "root": bool(root),
        "parent": resolved_parent,
        "parent_fitness": float(parent_fitness) if isinstance(parent_fitness, (int, float)) else None,
        "best_before": float(cur_best) if isinstance(cur_best, (int, float)) else None,
        "gen": gen,
        "lane": lane,
        "order": sib_order,
        "refs": [str(r) for r in refs if str(r).strip()],
        "direction": direction,
        "guidance": dict(guidance) if isinstance(guidance, Mapping) else None,
        "attempt": 1,
        "max_attempts": max(1, int(attempts)),
        "stage": "implement",
        "status": "running",
        "outcome": None,
        "fitness": None,
        "achieved_new_best": False,
        "metrics": {},
        "last_error": None,
        "last_summary": "",
        "last_code_task": None,
        "commit_summary": "",
        "file": None,
        "attempts_log": [],
        "children_visits": 0,
        "deltas_recorded": False,
    }
    cands[cid] = cand
    lin["order"].append(cid)
    return cand


def roots(s: dict[str, Any]) -> int:
    """Return total number of minted root candidates."""
    cands = s.get("lineage", {}).get("cands", {})
    return sum(1 for c in cands.values() if isinstance(c, Mapping) and c.get("root") is True)


def in_root_phase(s: dict[str, Any], lineage_root_number: int) -> bool:
    """Return True while fewer than ``lineage_root_number`` root candidates have been minted."""
    return roots(s) < int(lineage_root_number)


def root_barrier(s: dict[str, Any], lineage_root_number: int) -> bool:
    """Return True once all root candidates are minted and at least one root is still in-flight."""
    target_roots = int(lineage_root_number)
    if target_roots <= 0 or roots(s) < target_roots:
        return False
    cands = s.get("lineage", {}).get("cands", {})
    return any(
        isinstance(c, Mapping) and c.get("root") is True and c.get("outcome") is None
        for c in cands.values()
    )


def in_flight(s: dict[str, Any]) -> int:
    """Return count of currently active (non-terminal) candidates."""
    cands = s.get("lineage", {}).get("cands", {})
    return sum(1 for c in cands.values() if isinstance(c, Mapping) and c.get("outcome") is None)


def code_task_of(s: dict[str, Any], cand_id: str | None) -> str | None:
    """Return ``last_code_task`` task ID for ``cand_id`` if it is a candidate with delivered code."""
    if not cand_id or not isinstance(cand_id, str):
        return None
    cand = s.get("lineage", {}).get("cands", {}).get(cand_id)
    if not isinstance(cand, Mapping):
        return None
    tid = cand.get("last_code_task")
    return str(tid) if isinstance(tid, str) and tid.strip() else None


def _clean_json_tree(val: Any) -> Any:
    if val is None or isinstance(val, (bool, int, str)):
        return val
    if isinstance(val, float):
        return val if math.isfinite(val) else None
    if isinstance(val, Mapping):
        return {
            str(k): _clean_json_tree(sub)
            for k, sub in val.items()
            if not (isinstance(sub, float) and not math.isfinite(sub))
        }
    if isinstance(val, (list, tuple)):
        return [_clean_json_tree(x) for x in val if not (isinstance(x, float) and not math.isfinite(x))]
    return str(val)


def attempt(
    s: dict[str, Any],
    cand: dict[str, Any],
    *,
    fitness: float | None,
    metrics: Mapping[str, Any] | None = None,
    error: str | None = None,
) -> None:
    """Record a single evaluation attempt (valid score or failure) on ``cand``."""
    lin = s.setdefault("lineage", empty())
    lin["eval_seq"] = int(lin.get("eval_seq", 0)) + 1
    ev_idx = int(lin["eval_seq"])

    clean_metrics: dict[str, Any] = _clean_json_tree(metrics) if isinstance(metrics, Mapping) else {}

    prev_best = lin.get("best_fitness")
    state_best = s.get("best_fitness")
    if _is_number(state_best) and (prev_best is None or float(state_best) > float(prev_best)):
        prev_best = float(state_best)

    valid_fit: float | None = None
    if fitness is not None and not isinstance(fitness, bool) and math.isfinite(float(fitness)):
        valid_fit = float(fitness)

    if valid_fit is not None:
        is_new_best = prev_best is None or valid_fit > float(prev_best)
        cand["fitness"] = valid_fit
        cand["metrics"] = clean_metrics
        cand["last_error"] = None
        cand["achieved_new_best"] = is_new_best
        if is_new_best:
            lin["best_fitness"] = valid_fit
            lin["best_id"] = cand["id"]
    else:
        cand["last_error"] = str(error or "候选程序无效")

    att_num = int(cand.get("attempt", 1))
    cand.setdefault("attempts_log", []).append(
        {
            "attempt": att_num,
            "fitness": valid_fit,
            "metrics": clean_metrics,
            "error": str(error) if error else None,
            "eval_idx": ev_idx,
        }
    )

    guidance_obj = cand.get("guidance")
    gid = guidance_obj.get("id") if isinstance(guidance_obj, Mapping) else None
    lin.setdefault("history", []).append(
        {
            "idx": ev_idx,
            "cand": cand["id"],
            "attempt": att_num,
            "fitness": valid_fit,
            "best": lin.get("best_fitness"),
            "root": bool(cand.get("root")),
            "tag": str(cand.get("tag", "planned")),
            "guidance_id": str(gid) if gid else None,
            "error": str(error) if error else None,
        }
    )


def finish(s: dict[str, Any], cand: dict[str, Any], *, outcome: str) -> None:
    """Transition ``cand`` into its terminal outcome (``success``, ``repaired``, or ``all_failed``)."""
    cand["outcome"] = str(outcome)
    cand["stage"] = "done"
    cand["status"] = "failed" if outcome == "all_failed" else "done"


def _median_threshold(values: Sequence[float]) -> float:
    if not values:
        return 0.0
    ordered = sorted(float(v) for v in values)
    mid = len(ordered) // 2
    return ordered[mid] if len(ordered) % 2 == 1 else 0.5 * (ordered[mid - 1] + ordered[mid])


def _append_delta_sample(hist: list[float], cand: dict[str, Any], sample: float) -> None:
    if cand.get("deltas_recorded", False):
        return
    hist.append(sample)
    if len(hist) > MAX_DELTA_HISTORY:
        del hist[: len(hist) - MAX_DELTA_HISTORY]
    cand["deltas_recorded"] = True


def _delta_note_request(
    lin: dict[str, Any],
    cand: dict[str, Any],
    fval: float,
    pf_val: float,
    *,
    hit_new_best: bool,
) -> dict[str, Any] | None:
    cid = str(cand["id"])
    lane = str(cand.get("lane") or cid)
    parent_id = cand.get("parent")
    delta = fval - pf_val
    if delta > 1e-12:
        pos_hist: list[float] = lin.setdefault("pos_deltas", [])
        qualifies = len(pos_hist) < WARMUP_DELTA_COUNT or delta >= _median_threshold(pos_hist)
        _append_delta_sample(pos_hist, cand, delta)
        if qualifies and not hit_new_best:
            return {
                "cand_id": cid,
                "lane": lane,
                "parent": parent_id,
                "trigger": "improvement",
                "category": "positive",
                "fitness": fval,
                "parent_fitness": pf_val,
                "detail": f"候选 {cid} 较父代 {parent_id} ({pf_val:.6g}) 提升 +{delta:.6g} 至 {fval:.6g}。",
            }
    elif delta < -1e-12:
        neg_hist: list[float] = lin.setdefault("neg_deltas", [])
        drop_mag = -delta
        qualifies = len(neg_hist) < WARMUP_DELTA_COUNT or drop_mag >= _median_threshold(neg_hist)
        _append_delta_sample(neg_hist, cand, drop_mag)
        if qualifies:
            return {
                "cand_id": cid,
                "lane": lane,
                "parent": parent_id,
                "trigger": "regression",
                "category": "negative",
                "fitness": fval,
                "parent_fitness": pf_val,
                "detail": f"候选 {cid} 较父代 {parent_id} ({pf_val:.6g}) 退步 -{drop_mag:.6g} 至 {fval:.6g}。",
            }
    return None


def note_requests(s: dict[str, Any], cand: dict[str, Any]) -> list[dict[str, Any]]:
    """Generate canonical 5-trigger distillation requests with post-warmup quantile gating."""
    lin = s.setdefault("lineage", empty())
    cid = str(cand["id"])
    lane = str(cand.get("lane") or cid)
    parent_id = cand.get("parent")
    outcome = cand.get("outcome")
    fit = cand.get("fitness")

    parent_fit = cand.get("parent_fitness")
    if parent_fit is None and isinstance(parent_id, str) and parent_id in lin.get("cands", {}):
        raw_pf = lin["cands"][parent_id].get("fitness")
        if _is_number(raw_pf):
            parent_fit = float(raw_pf)

    if outcome == "all_failed":
        errs = [
            f"#{a.get('attempt')}: {a.get('error')}"
            for a in cand.get("attempts_log", [])
            if isinstance(a, Mapping) and a.get("error")
        ]
        return [
            {
                "cand_id": cid,
                "lane": lane,
                "parent": parent_id,
                "trigger": "all_failed",
                "category": "error",
                "fitness": None,
                "parent_fitness": parent_fit,
                "detail": f"候选 {cid} 耗尽 {cand.get('max_attempts')} 次尝试均失败（{'；'.join(errs[-3:])}）。",
            }
        ]

    reqs: list[dict[str, Any]] = []
    if outcome == "repaired" or (fit is not None and int(cand.get("attempt", 1)) > 1):
        prior_errs = [
            str(a.get("error"))
            for a in cand.get("attempts_log", [])[:-1]
            if isinstance(a, Mapping) and a.get("error")
        ]
        err_trace = prior_errs[-1] if prior_errs else "早期尝试出错"
        reqs.append(
            {
                "cand_id": cid,
                "lane": lane,
                "parent": parent_id,
                "trigger": "repaired",
                "category": "error",
                "fitness": fit,
                "parent_fitness": parent_fit,
                "detail": (
                    f"候选 {cid} 在第 {cand.get('attempt')} 次尝试成功修复故障"
                    f"（原错误：{err_trace}），最终评分 {fit}。"
                ),
            }
        )

    if fit is None:
        return reqs

    fval = float(fit)
    hit_new_best = bool(cand.get("achieved_new_best"))
    if hit_new_best:
        reqs.append(
            {
                "cand_id": cid,
                "lane": lane,
                "parent": parent_id,
                "trigger": "new_best",
                "category": "positive",
                "fitness": fval,
                "parent_fitness": parent_fit,
                "detail": f"候选 {cid} 刷新全局历史最优评分至 {fval:.6g}。",
            }
        )

    if _is_number(parent_fit):
        delta_req = _delta_note_request(lin, cand, fval, float(parent_fit), hit_new_best=hit_new_best)
        if delta_req is not None:
            reqs.append(delta_req)
    return reqs


def best_task_id(s: Mapping[str, Any]) -> str | None:
    """Return ``last_code_task`` of the highest-scoring candidate, or ``None`` if none succeeded."""
    lin = s.get("lineage", {})
    if not isinstance(lin, Mapping):
        return None
    best_id = lin.get("best_id")
    cands = lin.get("cands", {})
    if not isinstance(best_id, str) or not isinstance(cands, Mapping):
        return None
    best_cand = cands.get(best_id)
    if not isinstance(best_cand, Mapping):
        return None
    tid = best_cand.get("last_code_task")
    return str(tid) if isinstance(tid, str) and tid.strip() else None


def summary(s: dict[str, Any]) -> str:
    """Produce deterministic one-line run completion summary."""
    lin = s.get("lineage", {})
    cands = list(lin.get("cands", {}).values()) if isinstance(lin, Mapping) else []
    succ = sum(1 for c in cands if isinstance(c, Mapping) and c.get("outcome") in ("success", "repaired"))
    repaired = sum(1 for c in cands if isinstance(c, Mapping) and c.get("outcome") == "repaired")
    failed = sum(1 for c in cands if isinstance(c, Mapping) and c.get("outcome") == "all_failed")
    best_id = lin.get("best_id") if isinstance(lin, Mapping) else None
    # The score the evaluation reported: the method keeps a ``min`` run's best sign-turned
    best_fit = s.get("best_raw_score") if s.get("best_raw_score") is not None else s.get("best_fitness")
    best_tid = best_task_id(s)
    tid_suffix = f", task={best_tid}" if best_tid else ""
    best_str = f"{float(best_fit):.6g} ({best_id}{tid_suffix})" if isinstance(best_fit, (int, float)) else "无有效候选"
    notes_cnt = len(s.get("notes", {}).get("items", []))
    meta_cnt = len(s.get("meta", {}).get("items", []))
    return (
        f"EvoTrias 完成 {s.get('completed', 0)} 个候选（有效 {succ}，含修复 {repaired}，全败 {failed}）；"
        f"历史最优 {best_str}；沉淀 Notes {notes_cnt} 条，元指导 {meta_cnt} 条。"
    )


__all__ = [
    "MAX_DELTA_HISTORY",
    "MAX_PLOT_ITEMS",
    "WARMUP_DELTA_COUNT",
    "_clip_text",
    "_is_number",
    "_node_name",
    "_node_summary",
    "attempt",
    "best_task_id",
    "code_task_of",
    "empty",
    "finish",
    "get",
    "in_flight",
    "in_root_phase",
    "note_requests",
    "open",
    "panels",
    "root_barrier",
    "roots",
    "summary",
]
