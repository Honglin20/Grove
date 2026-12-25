"""Direction-scored intra-lineage softmax annealing selector and cross-lineage migration for Atlas."""

from __future__ import annotations

import math
import random
from collections.abc import Mapping, Sequence
from typing import Any

from . import notes

DEFAULT_P_MIGRATE = 0.15


def _progress_temperature(s: Mapping[str, Any], budget: int) -> float:
    done = max(0, int(s.get("evaluated_count", 0)))
    prog = min(1.0, done / float(max(1, budget)))
    return max(0.08, 0.45 * (1.0 - 0.78 * prog))


def _weighted_pick(items: Sequence[Any], weights: Sequence[float], rng: random.Random) -> Any:
    total = sum(weights)
    if total <= 0.0 or not math.isfinite(total):
        return items[int(rng.random() * len(items)) % len(items)]
    target = rng.random() * total
    acc = 0.0
    for item, w in zip(items, weights, strict=True):
        acc += w
        if target <= acc:
            return item
    return items[-1]


def _lane_scored(s: Mapping[str, Any], lane_id: str) -> list[dict[str, Any]]:
    lin = s.get("lineage") or {}
    cands = lin.get("cands") or {}
    out: list[dict[str, Any]] = []
    for cid in lin.get("order") or ():
        c = cands.get(cid)
        if not isinstance(c, dict) or c.get("lane") != lane_id:
            continue
        if (
            c.get("outcome") in ("ok", "success", "repaired")
            and isinstance(c.get("dir_score"), (int, float))
            and math.isfinite(float(c["dir_score"]))
        ):
            out.append(c)
    return out


def select_parent(
    s: Mapping[str, Any],
    lane_id: str,
    rng: random.Random,
    *,
    budget: int = 16,
    dual_objective: bool = True,
) -> str | None:
    """Select parent inside ``lane_id`` via softmax annealing over ``dir_score`` with stepping-stone protection."""
    pool = _lane_scored(s, lane_id)
    if not pool:
        # Fallback to any scored candidate in global archive if lane is fresh
        lin = s.get("lineage") or {}
        cands = lin.get("cands") or {}
        best_id = lin.get("best_id")
        if isinstance(best_id, str) and best_id in cands:
            return best_id
        return None

    if len(pool) == 1:
        return str(pool[0]["id"])

    # Radical stepping-stone protection: ensure feasible radical candidates get picked as parent at least once
    if dual_objective:
        unvisited_radical = [
            c
            for c in pool
            if c.get("direction_type") == "radical"
            and c.get("latency_feasible", True) is not False
            and int(c.get("children_visits", 0)) == 0
        ]
        if unvisited_radical:
            return str(max(unvisited_radical, key=lambda c: float(c.get("agg_a") or -1e9))["id"])

    tau = _progress_temperature(s, budget)
    scores = [float(c["dir_score"]) for c in pool]
    lo, hi = min(scores), max(scores)
    span = hi - lo
    weights: list[float] = []
    for c in pool:
        u = (float(c["dir_score"]) - lo) / span if span > 1e-12 else 1.0
        weights.append(math.exp((u - 1.0) / max(0.05, tau)))
    picked = _weighted_pick(pool, weights, rng)
    return str(picked["id"])


def select_references(
    s: Mapping[str, Any],
    lane_id: str,
    parent_id: str | None,
    rng: random.Random,
    *,
    p_migrate: float = DEFAULT_P_MIGRATE,
) -> list[str]:
    """Optionally attach a cross-lineage elite / low-latency stepping-stone reference."""
    if rng.random() >= p_migrate:
        return []
    lin = s.get("lineage") or {}
    cands = lin.get("cands") or {}
    ext = [
        c
        for c in cands.values()
        if isinstance(c, Mapping)
        and c.get("lane") != lane_id
        and c.get("id") != parent_id
        and c.get("outcome") in ("ok", "success", "repaired")
        and isinstance(c.get("agg_a"), (int, float))
    ]
    if not ext:
        return []
    # Prefer pairing latency stepping-stone or best accuracy elite from another lane
    lat_cands = [c for c in ext if c.get("direction_type") == "latency" and isinstance(c.get("latency"), (int, float))]
    if lat_cands and rng.random() < 0.5:
        pick = min(lat_cands, key=lambda c: float(c["latency"]))
        return [str(pick["id"])]
    pick = max(ext, key=lambda c: float(c["agg_a"]))
    return [str(pick["id"])]


def propose_brief(
    s: Mapping[str, Any],
    inputs: Mapping[str, Any],
    cand: Mapping[str, Any],
    lane_obj: Mapping[str, Any],
    *,
    error: str | None = None,
) -> str:
    """Build a concise, schema-driven architect work order per Appendix D."""
    cid = str(cand["id"])
    model_paths = list(inputs.get("model_paths") or ["model.py"])
    dual = bool(s.get("dual_objective", False))
    lines = [
        f"任务：在谱系 `{lane_obj['id']}` ({lane_obj.get('type')}) 下实现候选 `{cid}` 的结构改动。",
        f"方向假设：{lane_obj.get('hypothesis') or '探索正交结构改进'}",
        f"允许修改路径：`{model_paths}`（严禁修改 `atlas_harness/` 或锁定的评估脚本）。",
        f"父候选：`{cand.get('parent') or 'baseline'}` | 跨谱系参考：`{cand.get('refs') or []}`",
        "交付物：`plan.md`（第一行即画布节点标题）、`hypothesis.json`。",
        'hypothesis.json 示例：`{"direction":"accuracy","change_categories":["scale"],'
        '"hypothesis":"...","expected_effect":"...","novelty":"medium","modified_files":["model.py"]}`',
    ]
    if dual:
        lines.append(
            f"双目标约束：accuracy_tolerance={inputs.get('accuracy_tolerance', 1.0)}σ, "
            f"latency_cap_ratio={inputs.get('latency_cap_ratio', 3.0)}×, "
            f"latency_step_ratio={inputs.get('latency_step_ratio', 0.9)}×。"
        )
    else:
        lines.append("单目标模式：专注提升主指标聚合得分 A，无需优化或报告时延。")
    if error:
        lines.extend(["", f"上次校验/检查失败（请针对性修复）：\n```text\n{error[:800]}\n```"])
    picked_notes = notes.select_for_brief(s)
    if picked_notes:
        lines.extend(["", "近期蒸馏经验："])
        lines.extend(
            f"- [{n.get('category')}] {n.get('title')}: {n.get('actionable_guidance')}" for n in picked_notes
        )
    return "\n".join(lines)
