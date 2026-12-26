"""Multi-direction lineage DAG for Atlas (adapted from EvoTrias, supports retirement and spawning)."""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from typing import Any


def empty() -> dict[str, Any]:
    """Initialize pure JSON-serializable multi-lineage state."""
    return {
        "seq": 0,
        "lane_seq": 0,
        "eval_seq": 0,
        "order_seq": {},
        "cands": {},
        "order": [],
        "lanes": [],
        "best_id": None,
        "best_agg_a": None,
        "best_latency_id": None,
        "best_latency": None,
        "history": [],
        "pareto_front": [],
    }


def active_lanes(s: Mapping[str, Any]) -> list[dict[str, Any]]:
    lin = s.get("lineage") or {}
    return [ln for ln in lin.get("lanes", []) if isinstance(ln, Mapping) and ln.get("status", "active") == "active"]


def get_lane(s: Mapping[str, Any], lane_id: str) -> dict[str, Any] | None:
    lin = s.get("lineage") or {}
    for ln in lin.get("lanes", []):
        if isinstance(ln, dict) and ln.get("id") == lane_id:
            return ln
    return None


def add_lane(
    s: dict[str, Any],
    direction: Mapping[str, Any],
    *,
    spawn_from: str | None = None,
) -> dict[str, Any]:
    """Register a new active lineage lane with direction metadata."""
    lin = s.setdefault("lineage", empty())
    lin["lane_seq"] = int(lin.get("lane_seq", 0)) + 1
    lid = str(direction.get("id") or f"L{lin['lane_seq']}")
    # Ensure uniqueness
    existing = {str(x.get("id")) for x in lin.get("lanes", [])}
    if lid in existing:
        lid = f"L{lin['lane_seq']}"
    lane_obj: dict[str, Any] = {
        "id": lid,
        "label": f"{lid} · {direction.get('type', 'accuracy')}",
        "type": str(direction.get("type") or "accuracy"),
        "hypothesis": str(direction.get("hypothesis") or ""),
        "evidence": str(direction.get("evidence") or ""),
        "change_categories": list(direction.get("change_categories") or []),
        "status": "active",
        "retire_reason": None,
        "spawn_from": spawn_from,
        "best_id": None,
        "best_dir_score": None,
    }
    lin.setdefault("lanes", []).append(lane_obj)
    return lane_obj


def retire_lane(
    s: dict[str, Any],
    lane_id: str,
    reason: str,
    *,
    trigger_cand: str | None = None,
) -> dict[str, Any] | None:
    """Retire a stagnant lineage while keeping it visible (``collapsed: true``) on the canvas."""
    lane_obj = get_lane(s, lane_id)
    if lane_obj is None:
        return None
    lane_obj["status"] = "retired"
    lane_obj["retire_reason"] = str(reason)
    lane_obj["retired_at_cand"] = trigger_cand
    return lane_obj


def get(s: Mapping[str, Any], cand_id: str) -> dict[str, Any]:
    return s["lineage"]["cands"][cand_id]


def open_cand(
    s: dict[str, Any],
    *,
    lane: str,
    parent: str | None = None,
    refs: Sequence[str] = (),
    root: bool = False,
    direction_type: str = "accuracy",
    change_categories: Sequence[str] = (),
    max_attempts: int = 3,
    tag: str = "planned",
) -> dict[str, Any]:
    """Mint a new Atlas candidate record inside ``lane``."""
    lin = s.setdefault("lineage", empty())
    lin["seq"] = int(lin.get("seq", 0)) + 1
    cid = f"c{lin['seq']:04d}"

    cands: dict[str, dict[str, Any]] = lin["cands"]
    parent_cand = cands.get(parent) if (isinstance(parent, str) and parent in cands) else None
    resolved_parent = str(parent) if parent_cand is not None else None
    gen = 0 if (root or parent_cand is None) else int(parent_cand.get("gen", 0)) + 1
    if parent_cand is not None:
        parent_cand["children_visits"] = int(parent_cand.get("children_visits", 0)) + 1

    order_key = resolved_parent or lane
    order_seq: dict[str, int] = lin.setdefault("order_seq", {})
    order_seq[order_key] = int(order_seq.get(order_key, 0)) + 1
    sib_order = order_seq[order_key]

    cand: dict[str, Any] = {
        "id": cid,
        "lane": str(lane),
        "direction_type": str(direction_type),
        "change_categories": list(change_categories),
        "tag": str(tag),
        "root": bool(root),
        "parent": resolved_parent,
        "parent_agg_a": parent_cand.get("agg_a") if parent_cand is not None else None,
        "parent_latency": parent_cand.get("latency") if parent_cand is not None else None,
        "gen": gen,
        "order": sib_order,
        "refs": [str(r) for r in refs if str(r).strip()],
        "stage": "propose",
        "status": "running",
        "outcome": None,
        "repair_count": 0,
        "max_attempts": max(1, int(max_attempts)),
        "hypothesis": {},
        "plan_title": "",
        "modified_files": [],
        "graph_hash": None,
        "params": None,
        "flops": None,
        "latency": None,
        "latency_source": "none",
        "latency_feasible": True,
        "onnx_ok": True,
        "view_results": {},
        "view_z": {},
        "view_curves": {},
        "agg_a": None,
        "worst_z": None,
        "dir_score": None,
        "partial": False,
        "lowfi_underestimated": False,
        "fail_ratio_blocked": False,
        "screen_views": [],
        "remaining_views": [],
        "eval_done_keys": [],
        "eval_fail_count": 0,
        "eval_total_count": 0,
        "children_visits": 0,
        "last_error": None,
        "last_summary": "",
        "propose_task_id": None,
        "cand_dir": None,
        "full_metrics": None,
    }
    cands[cid] = cand
    lin["order"].append(cid)
    return cand


def in_flight(s: Mapping[str, Any]) -> list[dict[str, Any]]:
    cands = s.get("lineage", {}).get("cands", {})
    return [c for c in cands.values() if isinstance(c, dict) and c.get("outcome") is None]


def lane_inflight_count(s: Mapping[str, Any], lane_id: str) -> int:
    return sum(1 for c in in_flight(s) if c.get("lane") == lane_id)


def record_scored(
    s: dict[str, Any],
    cand: dict[str, Any],
    *,
    agg_a: float | None,
    worst_z: float | None,
    dir_score: float,
    outcome: str,
    partial: bool = False,
    accuracy_tolerance: float = 1.0,
    dual_objective: bool = True,
) -> None:
    """Finalize candidate scoring and update lineage & global archives."""
    lin = s.setdefault("lineage", empty())
    cand["agg_a"] = round(float(agg_a), 6) if (agg_a is not None and math.isfinite(agg_a)) else None
    cand["worst_z"] = round(float(worst_z), 6) if (worst_z is not None and math.isfinite(worst_z)) else None
    cand["dir_score"] = round(float(dir_score), 6) if math.isfinite(dir_score) else None
    cand["outcome"] = str(outcome)
    cand["partial"] = bool(partial)
    cand["stage"] = "done"
    cand["status"] = "failed" if outcome in ("failed", "violation") else "done"

    lin["eval_seq"] = int(lin.get("eval_seq", 0)) + 1
    ev_idx = int(lin["eval_seq"])

    prev_best = lin.get("best_agg_a")
    is_new_best = False
    if outcome in ("ok", "success", "repaired") and cand["agg_a"] is not None:
        if prev_best is None or float(cand["agg_a"]) > float(prev_best):
            lin["best_agg_a"] = cand["agg_a"]
            lin["best_id"] = cand["id"]
            is_new_best = True
        lane_obj = get_lane(s, str(cand["lane"]))
        if lane_obj is not None and math.isfinite(dir_score):
            prev_ld = lane_obj.get("best_dir_score")
            if prev_ld is None or float(dir_score) > float(prev_ld):
                lane_obj["best_dir_score"] = round(float(dir_score), 6)
                lane_obj["best_id"] = cand["id"]

        if (
            dual_objective
            and cand["agg_a"] >= -abs(float(accuracy_tolerance))
            and isinstance(cand.get("latency"), (int, float))
            and float(cand["latency"]) > 0
        ):
            prev_lat = lin.get("best_latency")
            if prev_lat is None or float(cand["latency"]) < float(prev_lat):
                lin["best_latency"] = float(cand["latency"])
                lin["best_latency_id"] = cand["id"]

    lin.setdefault("history", []).append(
        {
            "idx": ev_idx,
            "cand": cand["id"],
            "lane": cand["lane"],
            "agg_a": cand["agg_a"],
            "best_a": lin.get("best_agg_a"),
            "latency": cand.get("latency"),
            "best_lat": lin.get("best_latency"),
            "outcome": outcome,
            "partial": partial,
            "new_best": is_new_best,
            "categories": list(cand.get("change_categories") or []),
            "title": cand.get("plan_title") or cand["id"],
        }
    )


def record_terminal_no_eval(s: dict[str, Any], cand: dict[str, Any], *, outcome: str, reason: str) -> None:
    """Close a candidate that failed, violated constraints, or duplicated without scoring."""
    cand["outcome"] = str(outcome)
    cand["stage"] = "done"
    cand["status"] = "failed"
    cand["last_error"] = str(reason)
    cand["last_summary"] = str(reason)[:120]
    lin = s.setdefault("lineage", empty())
    lin["eval_seq"] = int(lin.get("eval_seq", 0)) + 1
    lin.setdefault("history", []).append(
        {
            "idx": int(lin["eval_seq"]),
            "cand": cand["id"],
            "lane": cand["lane"],
            "agg_a": None,
            "best_a": lin.get("best_agg_a"),
            "latency": cand.get("latency"),
            "best_lat": lin.get("best_latency"),
            "outcome": outcome,
            "partial": False,
            "new_best": False,
            "categories": list(cand.get("change_categories") or []),
            "title": cand.get("plan_title") or cand["id"],
        }
    )


def digest_lines(s: Mapping[str, Any], limit: int = 12) -> list[str]:
    """Produce concise textual digest of recent candidates for notes/meta agents."""
    lin = s.get("lineage") or {}
    cands = lin.get("cands") or {}
    order = list(lin.get("order") or [])[-limit:]
    lines: list[str] = []
    for cid in order:
        c = cands.get(cid)
        if not isinstance(c, Mapping):
            continue
        lines.append(
            f"- {cid} (lane={c.get('lane')}, dir={c.get('direction_type')}, "
            f"cats={c.get('change_categories')}, A={c.get('agg_a')}, "
            f"lat={c.get('latency')}, outcome={c.get('outcome')}, partial={c.get('partial')})"
        )
    return lines
