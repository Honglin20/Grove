"""The lineage of a ``nas_agent`` search: one node for each candidate and one for the baseline they are all
measured against (``docs/status/2026-12-23-node-page-work-order.md`` §4.3, WP9).

A node carries what the base layer needs to say what its candidate did and what it measured: its stage, its
metrics read against the baseline, and, where it failed without a result, why. Its name is the architect's
proposal; until there is one the node has none, and the base layer names it by what its agent set out to do.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

from grove.api import ContextProtocol, metric_entry

from . import pareto
from .metrics import Rule, target_rules
from .prompts import BASELINE_LABELS, _arch_map, effective_metrics, has_two_stage_train

BASELINE_ID: str = "baseline"

_TERMINAL_ARCH_STAGES: frozenset[str] = frozenset({"completed", "rejected", "failed"})
_INFLIGHT_ARCH_STAGES: frozenset[str] = frozenset({"architect", "coder", "probing", "training", "reflecting"})
_REJECTED_OUTCOMES: frozenset[str] = frozenset({"constraint_rejected", "proxy_rejected", "abandoned"})

_STAGE_DISPLAY_ZH: dict[str, str] = {
    "architect": "设计提案中",
    "coder": "代码实现中",
    "probing": "快速验证中",
    "training": "异步训练中",
    "reflecting": "结构归因中",
    "completed": "已完成",
    "rejected": "约束/门槛淘汰",
    "failed": "失败",
}

# The steps a candidate goes through, in order
_STEP_LABELS: dict[str, str] = {
    "architect": "提案",
    "coder": "实现",
    "probing": "评估",
    "training": "训练",
    "reflecting": "复盘",
}

# How long a node's name and its summary are
_NAME_LIMIT: int = 48
_SUMMARY_LIMIT: int = 120


def steps_of(ctx: ContextProtocol, state: Mapping[str, Any]) -> list[str]:
    """The steps of a candidate in this run: training is a step only where a run trains in a second stage."""
    return [step for step in _STEP_LABELS if step != "training" or has_two_stage_train(ctx, state)]


def stage_of(stage: str, steps: Sequence[str]) -> dict[str, Any] | None:
    """``{label, index, total}`` of a candidate that is at ``step``; ``None`` once its round is over."""
    if stage not in steps:
        return None
    return {"label": _STEP_LABELS[stage], "index": steps.index(stage) + 1, "total": len(steps)}


def _metric_entry(
    metric: str,
    value: float,
    direction: str,
    base_value: float | None,
    rule: Rule | None,
    read_as: str | None,
) -> dict[str, Any]:
    """One metric of a candidate through ``grove.api.metric_entry``, with its baseline and what it had to reach."""
    return metric_entry(
        metric,
        value,
        direction,
        label=f"{metric}（由 {read_as} 换算）" if read_as else None,
        baseline=base_value,
        target=rule[1] if rule is not None else None,
    )


def _read_as(converted: Mapping[str, Any], role: str) -> str | None:
    """The key a number was converted from, where it was; ``None`` where it was read as written."""
    key = converted.get(role)
    return str(key) if key else None


def node_metrics(
    arch: Mapping[str, Any],
    baseline: Mapping[str, Any] | None,
    rules: Mapping[str, Rule],
    p_metric: str,
    p_dir: str,
    s_metric: str,
    s_dir: str,
) -> list[dict[str, Any]]:
    """What a candidate measured, in the shape the base layer reads (§4.3): its primary and secondary metric,
    each with its direction, the baseline and what it had to reach; the latency when it is neither of them."""
    converted: Mapping[str, Any] = arch.get("converted_from") or {}
    out: list[dict[str, Any]] = []
    for role, metric, direction in (("primary", p_metric, p_dir), ("secondary", s_metric, s_dir)):
        value = pareto.finite_float(arch.get(f"{role}_val"))
        if value is None or (role == "secondary" and metric == p_metric):
            continue
        base_value = pareto.finite_float((baseline or {}).get(role))
        out.append(_metric_entry(metric, value, direction, base_value, rules.get(role), _read_as(converted, role)))
    latency = pareto.finite_float(arch.get("latency_ms"))
    if latency is not None and "latency_ms" not in (p_metric, s_metric):
        out.append(_metric_entry("latency_ms", latency, "min", None, None, _read_as(converted, "latency")))
    return out


def _failure_summary(arch: Mapping[str, Any]) -> str:
    detail = str(arch.get("failure_detail") or arch.get("last_architect_error") or "").strip()
    return f"没有结果：{detail}"[:_SUMMARY_LIMIT] if detail else "没有结果"


def build_node(
    arch: Mapping[str, Any],
    ctx: ContextProtocol,
    state: Mapping[str, Any],
    *,
    front_ids: set[str],
    qualities: Mapping[str, float],
    sibling_counters: dict[str, int],
) -> tuple[dict[str, Any], str]:
    """One candidate as a node of the lineage, and the lane it is in."""
    aid = str(arch["id"])
    by_id = _arch_map(state)
    baseline = state.get("baseline") if isinstance(state.get("baseline"), Mapping) else None
    p_metric, p_dir, s_metric, s_dir = effective_metrics(ctx, state)
    rules = target_rules(baseline, ctx.inputs, p_metric, p_dir, s_metric, s_dir)

    raw_base = arch.get("base_arch_id")
    parent_id = str(raw_base) if (isinstance(raw_base, str) and raw_base in by_id) else None
    if parent_id is None and baseline is not None:
        # A candidate that branches from nobody still comes from the code the run started from
        parent_id = BASELINE_ID
    lane_id = str(arch.get("lane") or (by_id[parent_id]["lane"] if parent_id in by_id else aid))
    sib_key = parent_id or "__root__"
    sibling_counters[sib_key] = sibling_counters.get(sib_key, 0) + 1

    stage = str(arch.get("stage") or "architect")
    node_state = "done" if stage == "completed" else "failed" if stage in ("failed", "rejected") else "running"
    badges: list[str] = []
    if "user" in (arch.get("badges") or ()):
        badges.append("user")
    if aid in front_ids:
        badges.append("PF")
    elif stage == "training":
        badges.append("train")

    node: dict[str, Any] = {
        "id": aid,
        "label": aid,
        # Nameless until the architect proposes one: the base layer names it by what its agent set out to do
        "name": str(arch.get("arch_name") or "").strip()[:_NAME_LIMIT],
        "gen": int(arch.get("gen") or 0),
        "lane": lane_id,
        "parent": parent_id,
        "order": sibling_counters[sib_key],
        "quality": qualities.get(aid),
        "state": node_state,
        "badges": badges,
        "insp": [str(x) for x in (arch.get("insp") or ()) if str(x) in by_id and str(x) != parent_id],
        "ref": {"meta": {"arch": aid}},
    }
    if not node["name"]:
        del node["name"]
    step = stage_of(stage, steps_of(ctx, state))
    if step is not None:
        node["stage"] = step
    # A candidate says what it measured once its evaluation is over; until then the base layer says what it is doing
    if arch.get("eval_index") is not None:
        metrics = node_metrics(arch, baseline, rules, p_metric, p_dir, s_metric, s_dir)
        if metrics:
            node["metrics"] = metrics
            if stage == "completed":
                node["outcome"] = "accepted"
            elif str(arch.get("terminal_outcome") or "") in _REJECTED_OUTCOMES:
                node["outcome"] = "rejected"
    if "metrics" not in node and node_state == "failed":
        # Only a candidate that ended without a result says why itself
        node["summary"] = _failure_summary(arch)
    return node, lane_id


def baseline_node(ctx: ContextProtocol, state: Mapping[str, Any]) -> dict[str, Any] | None:
    """The code the run started from, as the root every candidate hangs off; ``None`` for a run without a baseline."""
    baseline = state.get("baseline")
    if not isinstance(baseline, Mapping):
        return None
    p_metric, p_dir, s_metric, s_dir = effective_metrics(ctx, state)
    converted: Mapping[str, Any] = baseline.get("converted_from") or {}
    metrics: list[dict[str, Any]] = []
    for role, metric, direction in (("primary", p_metric, p_dir), ("secondary", s_metric, s_dir)):
        value = pareto.finite_float(baseline.get(role))
        if value is not None and metric not in {entry["id"] for entry in metrics}:
            read_as = _read_as(converted, role)
            metrics.append(
                {
                    "id": metric,
                    "label": f"{metric}（由 {read_as} 换算）" if read_as else metric,
                    "value": value,
                    "direction": direction,
                }
            )
    return {
        "id": BASELINE_ID,
        "label": "基线",
        "name": BASELINE_LABELS.get(str(baseline.get("source") or ""), BASELINE_LABELS["probe"]),
        "gen": 0,
        "lane": BASELINE_ID,
        "parent": None,
        "order": 0,
        "state": "done",
        "badges": ["baseline"],
        "insp": [],
        "metrics": metrics,
        "ref": {"meta": {"arch": BASELINE_ID}},
    }


def _downsample_lineage_nodes(
    lineage_nodes: list[dict[str, Any]],
    front_ids: set[str],
    best_id: str | None,
    focus_id: str | None,
) -> list[dict[str, Any]]:
    must_keep = {*front_ids, BASELINE_ID}
    if best_id:
        must_keep.add(best_id)
    if focus_id:
        must_keep.add(focus_id)
    pinned_nodes = [n for n in lineage_nodes if n["id"] in must_keep]
    rest_nodes = [n for n in lineage_nodes if n["id"] not in must_keep]
    budget_rest = max(0, 1980 - len(pinned_nodes))
    if budget_rest > 0 and rest_nodes:
        step_n = max(1, len(rest_nodes) // budget_rest)
        rest_nodes = rest_nodes[::step_n][:budget_rest]
    else:
        rest_nodes = []
    kept_set = {n["id"] for n in pinned_nodes} | {n["id"] for n in rest_nodes}
    trimmed: list[dict[str, Any]] = []
    for n in pinned_nodes + rest_nodes:
        nc = dict(n)
        if nc.get("parent") not in kept_set:
            nc["parent"] = None
        nc["insp"] = [x for x in nc.get("insp", ()) if x in kept_set]
        trimmed.append(nc)
    return trimmed[:1980]


def build_lineage_panel(
    ctx: ContextProtocol,
    state: Mapping[str, Any],
    archs: Sequence[Mapping[str, Any]],
    front_ids: set[str],
    best_id: str | None,
) -> dict[str, Any]:
    """The lineage panel: the baseline at the root, a node per candidate, the Pareto front and the best marked."""
    p_dir = str(effective_metrics(ctx, state)[1])
    qualities = pareto.normalize_qualities(archs, direction=p_dir, require_feasible=True)
    lanes: list[dict[str, str]] = []
    seen_lanes: set[str] = set()
    sibling_counters: dict[str, int] = {}
    lineage_nodes: list[dict[str, Any]] = []
    focus_id: str | None = None

    root = baseline_node(ctx, state)
    if root is not None:
        lineage_nodes.append(root)
        seen_lanes.add(BASELINE_ID)
        lanes.append({"id": BASELINE_ID, "label": "基线"})
    for arch in archs:
        node, lane_id = build_node(
            arch, ctx, state, front_ids=front_ids, qualities=qualities, sibling_counters=sibling_counters
        )
        if lane_id not in seen_lanes:
            seen_lanes.add(lane_id)
            lanes.append({"id": lane_id, "label": f"谱系 {lane_id}"})
        if node["insp"]:
            focus_id = str(node["id"])
        lineage_nodes.append(node)

    lineage_sampled = len(lineage_nodes) > 1980
    if lineage_sampled:
        lineage_nodes = _downsample_lineage_nodes(lineage_nodes, front_ids, best_id, focus_id)

    lineage_data: dict[str, Any] = {"lanes": lanes, "best": best_id, "nodes": lineage_nodes}
    if focus_id is not None and any(n["id"] == focus_id for n in lineage_nodes):
        lineage_data["focus"] = focus_id
    lineage_caption = (
        "每个节点对应独立 Git Worktree 演化出的架构分支，都挂在基线下面；点开一个节点看它的工单、代码差异和评估结果。"
    )
    if lineage_sampled:
        lineage_caption += "（已抽样）"
    return {
        "id": "nas-lineage",
        "type": "lineage",
        "title": "Git Worktree 架构演化谱系",
        "overline": "nas_agent · 工作树 DAG",
        "span": 2,
        "caption": lineage_caption,
        "data": lineage_data,
    }


__all__ = [
    "BASELINE_ID",
    "_INFLIGHT_ARCH_STAGES",
    "_STAGE_DISPLAY_ZH",
    "_TERMINAL_ARCH_STAGES",
    "baseline_node",
    "build_lineage_panel",
    "build_node",
    "node_metrics",
    "stage_of",
    "steps_of",
]
