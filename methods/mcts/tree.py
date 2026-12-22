"""Pure MCTS search-tree mathematics: dynamic min-max normalization, Stepping-Stone protection, UCT & Virtual Loss.

Contains zero I/O, zero wall-clock calls, and zero global RNG usage so all tree
operations are 100% deterministic and scale-invariant across arbitrary objective domains.
"""

from __future__ import annotations

import math
from collections.abc import Mapping
from typing import Any

_TIE_EPS = 1e-12


def new_tree() -> dict[str, Any]:
    """Create a fresh JSON-serializable MCTS search tree rooted at virtual ``"root"``."""
    return {
        "next_seq": 1,
        "metric_directions": {},
        "stepping_stone_floor": 0.0,
        "nodes": {
            "root": {
                "id": "root",
                "parent": None,
                "children": [],
                "depth": 0,
                "branch": None,
                "order": 0,
                "tag": "root",
                "focus": "",
                "visits": 0,
                "value_sum": 0.0,
                "virtual_inflight": 0,
                "raw_score": None,
                "self_q": None,
                "is_stepping_stone": False,
                "state": "done",
                "stage": "done",
                "outcome": "root",
                "inflight": False,
                "attempt": 0,
                "max_debug_attempts": 0,
                "code_task_id": None,
                "eval_task_id": None,
                "head_commit": None,
                "artifact_path": None,
                "action_summary": "",
                "hypothesis": "",
                "pre_report": "",
                "last_error": None,
                "metrics": {},
                "primary_metrics": {},
                "auxiliary_metrics": {},
            }
        },
        "rollouts": [],
    }


def ancestor_chain(tree: Mapping[str, Any], node_id: str) -> list[str]:
    """Return ``[node_id, parent_id, ..., "root"]`` up to the tree root."""
    nodes = tree["nodes"]
    chain: list[str] = []
    cur: str | None = node_id
    seen: set[str] = set()
    while cur is not None and cur in nodes and cur not in seen:
        seen.add(cur)
        chain.append(cur)
        cur = nodes[cur].get("parent")
    return chain


def trajectory_from_root(tree: Mapping[str, Any], node_id: str) -> list[dict[str, Any]]:
    """Return non-root ancestor nodes ordered from depth 1 down to ``node_id``."""
    nodes = tree["nodes"]
    chain = ancestor_chain(tree, node_id)
    chain.reverse()
    return [nodes[nid] for nid in chain if nid != "root"]


def in_flight_count(tree: Mapping[str, Any]) -> int:
    """Count currently active (non-terminal) search nodes across the tree."""
    return sum(
        1
        for nid, node in tree["nodes"].items()
        if nid != "root" and bool(node.get("inflight"))
    )


def _direct_inflight_children(tree: Mapping[str, Any], node_id: str) -> int:
    nodes = tree["nodes"]
    node = nodes[node_id]
    return sum(1 for cid in node["children"] if bool(nodes[cid].get("inflight")))


def normalize_score(
    raw_score: float | None,
    s_min: float | None,
    s_max: float | None,
    direction: str,
) -> float:
    """Map raw objective score into scale-invariant ``q in [0, 1]``."""
    if raw_score is None or s_min is None or s_max is None:
        return 0.0
    span = s_max - s_min
    if span <= 0.0 or not math.isfinite(span):
        return 0.5
    q = (s_max - raw_score) / span if direction == "min" else (raw_score - s_min) / span
    return min(1.0, max(0.0, q))


def _extract_signed_vector(node: Mapping[str, Any], dirs: Mapping[str, str]) -> dict[str, float]:
    m_map = node.get("metrics") or {}
    vec: dict[str, float] = {}
    for k, d in dirs.items():
        val = m_map.get(k)
        if not isinstance(val, bool) and isinstance(val, (int, float)) and math.isfinite(float(val)):
            vec[k] = float(val) if d == "max" else -float(val)
    return vec


def _dominates_vector(ovec: Mapping[str, float], vec: Mapping[str, float]) -> bool:
    shared = [k for k in vec if k in ovec]
    if len(shared) < 2:
        return False
    return all(ovec[k] >= vec[k] for k in shared) and any(ovec[k] > vec[k] + _TIE_EPS for k in shared)


def compute_stepping_stone_ids(
    tree: Mapping[str, Any],
    metric_directions: Mapping[str, str] | None = None,
) -> set[str]:
    """Identify multi-objective non-dominated nodes (e.g. latency breakthroughs) across ``metric_directions``."""
    dirs = dict(metric_directions if metric_directions is not None else (tree.get("metric_directions") or {}))
    if len(dirs) < 2:
        return set()
    points: dict[str, dict[str, float]] = {}
    for nid, nd in tree["nodes"].items():
        if (nid == "root" and not nd.get("metrics")) or (nid != "root" and nd.get("raw_score") is None):
            continue
        vec = _extract_signed_vector(nd, dirs)
        if len(vec) >= 2:
            points[nid] = vec
    if len(points) < 2:
        return set()
    return {
        nid
        for nid, vec in points.items()
        if nid != "root" and not any(_dominates_vector(ovec, vec) for oid, ovec in points.items() if oid != nid)
    }


def compute_uct(
    tree: Mapping[str, Any],
    *,
    parent_id: str,
    child_id: str,
    exploration_c: float,
    virtual_loss: float,
) -> float:
    """Compute closed-form UCT score of ``child_id`` under ``parent_id`` with Virtual Loss."""
    nodes = tree["nodes"]
    parent = nodes[parent_id]
    child = nodes[child_id]

    vl = float(virtual_loss)
    v_child = int(child["virtual_inflight"]) if vl > 0.0 else 0
    v_parent = int(parent["virtual_inflight"]) if vl > 0.0 else 0

    n_eff_child = int(child["visits"]) + v_child
    if n_eff_child <= 0:
        return float("inf")

    n_eff_parent = max(1, int(parent["visits"]) + v_parent)
    w_child = float(child["value_sum"])

    q_eff = (w_child - vl * v_child) / float(n_eff_child)
    explore = float(exploration_c) * math.sqrt(math.log(float(n_eff_parent)) / float(n_eff_child))
    return q_eff + explore


def _compute_expansion_uct(
    tree: Mapping[str, Any],
    *,
    node_id: str,
    exploration_c: float,
    virtual_loss: float,
) -> float:
    """Compute progressive-widening UCT of spawning a new sibling directly under scored ``node_id``."""
    if node_id == "root":
        return float("inf")

    nodes = tree["nodes"]
    node = nodes[node_id]
    self_q = node.get("self_q")
    base_q = float(self_q) if isinstance(self_q, (int, float)) else 0.5

    vl = float(virtual_loss)
    v_direct = _direct_inflight_children(tree, node_id) if vl > 0.0 else 0
    v_node = int(node["virtual_inflight"]) if vl > 0.0 else 0
    q_expand = (base_q - vl * v_direct) / float(1 + v_direct)

    n_eff_node = max(1, int(node["visits"]) + v_node)
    denom = float(1 + len(node["children"]))
    explore = float(exploration_c) * math.sqrt(math.log(float(n_eff_node)) / denom)
    return q_expand + explore


def _planned_child_count(tree: Mapping[str, Any], node_id: str) -> int:
    nodes = tree["nodes"]
    return sum(
        1
        for cid in nodes[node_id]["children"]
        if cid in nodes and nodes[cid].get("tag") != "user"
    )


def _is_scored_node(node: Mapping[str, Any]) -> bool:
    if node["id"] == "root":
        return True
    return node.get("state") == "done" and node.get("raw_score") is not None


def _has_expandable_slot(
    tree: Mapping[str, Any],
    node_id: str,
    max_children_per_node: int,
) -> bool:
    """Return True iff ``node_id`` or any scored descendant in its subtree can spawn a child."""
    nodes = tree["nodes"]
    node = nodes[node_id]
    if not _is_scored_node(node):
        return False
    if _planned_child_count(tree, node_id) < max_children_per_node:
        return True
    return any(
        _has_expandable_slot(tree, cid, max_children_per_node)
        for cid in node["children"]
        if _is_scored_node(nodes[cid])
    )


def select_expansion_parent(
    tree: Mapping[str, Any],
    *,
    exploration_c: float,
    virtual_loss: float,
    max_children_per_node: int,
    rng: Any,
) -> str | None:
    """Select an expansion parent by descending from ``"root"`` via UCT + Virtual Loss."""
    max_k = max(1, int(max_children_per_node))
    nodes = tree["nodes"]
    if not _has_expandable_slot(tree, "root", max_k):
        if in_flight_count(tree) == 0:
            scored_survivors = [
                node
                for nid, node in nodes.items()
                if nid != "root" and _is_scored_node(node)
            ]
            if scored_survivors:
                best_survivor = max(
                    scored_survivors,
                    key=lambda nd: (
                        float(nd["self_q"]) if isinstance(nd.get("self_q"), (int, float)) else 0.0,
                        int(nd["depth"]),
                        -int(nd["order"]),
                    ),
                )
                return str(best_survivor["id"])
            if all(nodes[cid].get("state") == "failed" for cid in nodes["root"]["children"]):
                return "root"
        return None

    cur_id = "root"
    while True:
        cur = nodes[cur_id]
        can_widen_here = _planned_child_count(tree, cur_id) < max_k
        if cur_id == "root" and can_widen_here:
            return "root"

        expandable_children = [
            cid
            for cid in cur["children"]
            if _has_expandable_slot(tree, cid, max_k)
        ]
        if not expandable_children:
            return cur_id if can_widen_here else None

        best_uct = -float("inf")
        best_cids: list[str] = []
        for cid in expandable_children:
            uct_val = compute_uct(
                tree,
                parent_id=cur_id,
                child_id=cid,
                exploration_c=exploration_c,
                virtual_loss=virtual_loss,
            )
            if uct_val > best_uct + _TIE_EPS:
                best_uct = uct_val
                best_cids = [cid]
            elif abs(uct_val - best_uct) <= _TIE_EPS:
                best_cids.append(cid)

        if can_widen_here:
            widen_uct = _compute_expansion_uct(
                tree,
                node_id=cur_id,
                exploration_c=exploration_c,
                virtual_loss=virtual_loss,
            )
            if widen_uct >= best_uct - _TIE_EPS:
                return cur_id

        cur_id = best_cids[0] if len(best_cids) == 1 else rng.choice(best_cids)


def expand_node(
    tree: dict[str, Any],
    *,
    parent_id: str,
    tag: str = "planned",
    focus: str = "",
    max_debug_attempts: int = 2,
) -> dict[str, Any]:
    """Mint a new child node under ``parent_id`` and apply Virtual Loss up ``path(child -> root)``."""
    nodes = tree["nodes"]
    if parent_id not in nodes:
        raise KeyError(f"Unknown parent node {parent_id!r}")
    parent = nodes[parent_id]

    seq = int(tree["next_seq"])
    tree["next_seq"] = seq + 1
    nid = f"n{seq:04d}"

    depth = int(parent["depth"]) + 1
    branch = nid if parent_id == "root" else str(parent["branch"] or nid)
    order = len(parent["children"]) + 1

    node: dict[str, Any] = {
        "id": nid,
        "parent": parent_id,
        "children": [],
        "depth": depth,
        "branch": branch,
        "order": order,
        "tag": tag,
        "focus": focus,
        "visits": 0,
        "value_sum": 0.0,
        "virtual_inflight": 0,
        "raw_score": None,
        "self_q": None,
        "is_stepping_stone": False,
        "state": "running",
        "stage": "implement",
        "outcome": None,
        "inflight": True,
        "attempt": 0,
        "max_debug_attempts": max(0, int(max_debug_attempts)),
        "code_task_id": None,
        "eval_task_id": None,
        "head_commit": None,
        "artifact_path": None,
        "action_summary": "",
        "hypothesis": "",
        "pre_report": "",
        "last_error": None,
        "metrics": {},
        "primary_metrics": {},
        "auxiliary_metrics": {},
    }
    nodes[nid] = node
    parent["children"].append(nid)

    for anc_id in ancestor_chain(tree, nid):
        nodes[anc_id]["virtual_inflight"] = int(nodes[anc_id]["virtual_inflight"]) + 1

    return node


def recompute_normalized_values(tree: dict[str, Any], *, direction: str) -> None:
    """Recompute dynamic min-max normalized ``visits`` and ``value_sum`` with Stepping-Stone protection."""
    nodes = tree["nodes"]
    for nd in nodes.values():
        nd["visits"] = 0
        nd["value_sum"] = 0.0
        nd["self_q"] = None
        nd["is_stepping_stone"] = False

    rollouts: list[dict[str, Any]] = tree["rollouts"]
    valid_scores = [
        float(r["raw_score"])
        for r in rollouts
        if r.get("raw_score") is not None and math.isfinite(float(r["raw_score"]))
    ]
    s_min = min(valid_scores) if valid_scores else None
    s_max = max(valid_scores) if valid_scores else None

    ss_floor = min(1.0, max(0.0, float(tree.get("stepping_stone_floor") or 0.0)))
    stepping_ids = compute_stepping_stone_ids(tree) if ss_floor > 0.0 else set()
    for sid in stepping_ids:
        if sid in nodes:
            nodes[sid]["is_stepping_stone"] = True

    for r in rollouts:
        rid = str(r["node_id"])
        raw_sc = float(r["raw_score"]) if r.get("raw_score") is not None else None
        q = normalize_score(raw_sc, s_min, s_max, direction)
        if raw_sc is not None and rid in stepping_ids:
            q = max(q, ss_floor)
        if rid in nodes:
            nodes[rid]["self_q"] = q if raw_sc is not None else None
            for anc_id in ancestor_chain(tree, rid):
                nodes[anc_id]["visits"] = int(nodes[anc_id]["visits"]) + 1
                nodes[anc_id]["value_sum"] = float(nodes[anc_id]["value_sum"]) + q


def backpropagate(
    tree: dict[str, Any],
    node_id: str,
    *,
    raw_score: float | None,
    direction: str = "max",
    outcome_override: str | None = None,
) -> float:
    """Release Virtual Loss on ``path(node_id -> root)`` and backpropagate normalized reward ``q``."""
    nodes = tree["nodes"]
    if node_id not in nodes:
        raise KeyError(f"Unknown node {node_id!r}")
    node = nodes[node_id]

    clean_score: float | None = None
    if raw_score is not None and not isinstance(raw_score, bool):
        val = float(raw_score)
        if math.isfinite(val):
            clean_score = val

    if node.get("inflight"):
        for anc_id in ancestor_chain(tree, node_id):
            nodes[anc_id]["virtual_inflight"] = max(0, int(nodes[anc_id]["virtual_inflight"]) - 1)
        node["inflight"] = False
    else:
        for anc_id in ancestor_chain(tree, node_id):
            if int(nodes[anc_id]["virtual_inflight"]) > 0:
                nodes[anc_id]["virtual_inflight"] = max(0, int(nodes[anc_id]["virtual_inflight"]) - 1)

    node["raw_score"] = clean_score
    if clean_score is not None:
        node["state"] = "done"
        node["stage"] = "done"
        if outcome_override:
            node["outcome"] = outcome_override
        elif not node.get("outcome"):
            node["outcome"] = "repaired" if int(node.get("attempt", 0)) > 0 else "success"
    else:
        node["state"] = "failed"
        node["stage"] = "failed"
        node["outcome"] = outcome_override or "all_failed"

    tree["rollouts"].append({"node_id": node_id, "raw_score": clean_score})
    recompute_normalized_values(tree, direction=direction)
    self_q = node.get("self_q")
    return float(self_q) if isinstance(self_q, (int, float)) else 0.0


__all__ = [
    "ancestor_chain",
    "backpropagate",
    "compute_stepping_stone_ids",
    "compute_uct",
    "expand_node",
    "in_flight_count",
    "new_tree",
    "normalize_score",
    "recompute_normalized_values",
    "select_expansion_parent",
    "trajectory_from_root",
]
