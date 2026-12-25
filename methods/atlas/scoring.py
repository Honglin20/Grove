"""Atlas scoring: z-scores, direction scores (single & dual objective), Pareto front, Kendall tau, final Y selection."""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from typing import Any

VALID_DIRECTION_TYPES = ("accuracy", "latency", "radical")
VALID_SINGLE_TYPES = ("accuracy", "radical", "capacity", "routing")

CHANGE_CATEGORIES = (
    "scale",
    "inductive_bias",
    "decomposition",
    "deploy_refactor",
    "representation",
    "routing_attention",
    "normalization",
    "skip_topology",
)


def is_finite_num(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(float(value))


def z_score(value: float, baseline: float, sigma: float, direction: str) -> float:
    """Compute direction-adjusted z-score where positive always means better than baseline."""
    safe_sigma = max(abs(float(sigma)), 1e-9)
    diff = float(value) - float(baseline)
    signed = -diff if direction == "min" else diff
    return signed / safe_sigma


def aggregate_accuracy(view_z: Mapping[str, float]) -> tuple[float | None, float | None]:
    """Return ``(mean_z, worst_z)`` over finite view z-scores."""
    vals = [float(v) for v in view_z.values() if is_finite_num(v)]
    if not vals:
        return None, None
    return sum(vals) / len(vals), min(vals)


def direction_score(
    dir_type: str,
    agg_a: float | None,
    latency: float | None,
    base_latency: float | None,
    *,
    accuracy_tolerance: float = 1.0,
    dual_objective: bool = True,
) -> float:
    """Compute lineage-specific selection score.

    In dual-objective mode:
    - ``accuracy`` / ``radical``: ``A``
    - ``latency``: ``-log(latency / base_latency)`` when ``A >= -tolerance``, else ``-inf``
    In single-objective mode, all directions rank by ``A``.
    """
    if agg_a is None or not math.isfinite(agg_a):
        return float("-inf")
    if dual_objective and dir_type == "latency":
        if agg_a < -abs(float(accuracy_tolerance)):
            return float("-inf")
        if is_finite_num(latency) and is_finite_num(base_latency) and float(latency) > 0 and float(base_latency) > 0:
            return -math.log(float(latency) / float(base_latency))
        return agg_a
    return float(agg_a)


def passes_screen_gate(
    dir_type: str,
    screen_a: float | None,
    *,
    accuracy_tolerance: float = 1.0,
    screen_a_min: float = -2.0,
    dual_objective: bool = True,
) -> bool:
    """Return True if candidate passes initial 2-view screening gate."""
    if screen_a is None or not math.isfinite(screen_a):
        return False
    if dual_objective and dir_type == "latency":
        return screen_a >= -(abs(float(accuracy_tolerance)) + 1.0)
    return screen_a >= float(screen_a_min)


def is_eligible_for_front(cand: Mapping[str, Any], *, dual_objective: bool = True) -> bool:
    """Whether a candidate qualifies for the Pareto archive."""
    if cand.get("outcome") not in ("ok", "success", "repaired"):
        return False
    if cand.get("partial") is True:
        return False
    if not is_finite_num(cand.get("agg_a")):
        return False
    if int(cand.get("fail_ratio_blocked", 0)):
        return False
    if dual_objective:
        if not is_finite_num(cand.get("latency")) or float(cand["latency"]) <= 0:
            return False
        if cand.get("onnx_ok") is False:
            return False
        if cand.get("latency_feasible") is False:
            return False
    return True


def pareto_front_ids(cands: Sequence[Mapping[str, Any]]) -> set[str]:
    """Compute non-dominated front IDs for ``(agg_a ↑, latency ↓)``."""
    eligible = [c for c in cands if is_eligible_for_front(c, dual_objective=True)]
    front: set[str] = set()
    for a in eligible:
        ax, ay = float(a["latency"]), float(a["agg_a"])
        dominated = False
        for b in eligible:
            if b["id"] == a["id"]:
                continue
            bx, by = float(b["latency"]), float(b["agg_a"])
            if (bx <= ax and by >= ay) and (bx < ax or by > ay):
                dominated = True
                break
        if not dominated:
            front.add(str(a["id"]))
    return front


def kendall_tau(xs: Sequence[float], ys: Sequence[float]) -> float:
    """Compute Kendall rank correlation tau-b in ``[-1, 1]`` using only stdlib."""
    n = min(len(xs), len(ys))
    if n < 2:
        return 0.0
    concordant = 0
    discordant = 0
    ties_x = 0
    ties_y = 0
    for i in range(n):
        for j in range(i + 1, n):
            dx = float(xs[i]) - float(xs[j])
            dy = float(ys[i]) - float(ys[j])
            if abs(dx) <= 1e-12 and abs(dy) <= 1e-12:
                continue
            if abs(dx) <= 1e-12:
                ties_x += 1
            elif abs(dy) <= 1e-12:
                ties_y += 1
            elif dx * dy > 0:
                concordant += 1
            else:
                discordant += 1
    denom = math.sqrt((concordant + discordant + ties_x) * (concordant + discordant + ties_y))
    if denom <= 0.0:
        return 0.0
    return (concordant - discordant) / denom


def fallback_directions(count: int, *, dual_objective: bool) -> list[dict[str, Any]]:
    """Deterministic fallback orthogonal directions when planner fails R times."""
    n = max(1, int(count))
    if dual_objective:
        base = [
            {
                "id": "L1",
                "type": "accuracy",
                "hypothesis": "通过尺度调整与归纳偏置注入提升跨视图聚合精度",
                "evidence": "fallback_default",
                "change_categories": ["scale", "inductive_bias"],
            },
            {
                "id": "L2",
                "type": "latency",
                "hypothesis": "通过低秩分解与部署友好重构降低推理时延",
                "evidence": "fallback_default",
                "change_categories": ["decomposition", "deploy_refactor"],
            },
            {
                "id": "L3",
                "type": "radical",
                "hypothesis": "通过表示域变换打破现有基线的表征瓶颈",
                "evidence": "fallback_default",
                "change_categories": ["representation"],
            },
            {
                "id": "L4",
                "type": "accuracy",
                "hypothesis": "通过信息路由与注意力机制改善跨分布泛化",
                "evidence": "fallback_default",
                "change_categories": ["routing_attention"],
            },
        ]
    else:
        base = [
            {
                "id": "L1",
                "type": "accuracy",
                "hypothesis": "通过尺度调整与容量重配提升主指标表现",
                "evidence": "fallback_default",
                "change_categories": ["scale", "inductive_bias"],
            },
            {
                "id": "L2",
                "type": "accuracy",
                "hypothesis": "通过表示域变换改善特征解耦与泛化",
                "evidence": "fallback_default",
                "change_categories": ["representation"],
            },
            {
                "id": "L3",
                "type": "radical",
                "hypothesis": "通过跳跃拓扑与残差路由探索根本性结构改动",
                "evidence": "fallback_default",
                "change_categories": ["skip_topology", "routing_attention"],
            },
            {
                "id": "L4",
                "type": "accuracy",
                "hypothesis": "通过归一化与结构化正则提升跨视图稳定性",
                "evidence": "fallback_default",
                "change_categories": ["normalization", "decomposition"],
            },
        ]
    out: list[dict[str, Any]] = []
    for idx in range(n):
        tpl = dict(base[idx % len(base)])
        tpl["id"] = f"L{idx + 1}"
        tpl["change_categories"] = list(tpl["change_categories"])
        if idx >= len(base):
            tpl["change_categories"] = [CHANGE_CATEGORIES[idx % len(CHANGE_CATEGORIES)]]
        out.append(tpl)
    return out


def _validate_one_direction(
    idx: int,
    item: Any,
    *,
    dual_objective: bool,
    seen_cats: set[tuple[str, ...]],
    types_seen: set[str],
    errors: list[str],
) -> dict[str, Any] | None:
    if not isinstance(item, Mapping):
        errors.append(f"directions[{idx}] 必须是对象")
        return None
    dtype = str(item.get("type") or "").strip().lower()
    allowed = VALID_DIRECTION_TYPES if dual_objective else VALID_SINGLE_TYPES
    if dtype not in allowed:
        errors.append(f"directions[{idx}].type={dtype!r} 不合法，需为 {allowed}")
        return None
    if not dual_objective and dtype == "latency":
        errors.append(f"directions[{idx}] 在单目标模式下不允许 latency 方向")
        return None
    hyp = str(item.get("hypothesis") or "").strip()
    ev = str(item.get("evidence") or "").strip()
    cats = tuple(sorted({str(c).strip() for c in (item.get("change_categories") or []) if str(c).strip()}))
    if len(hyp) < 6:
        errors.append(f"directions[{idx}].hypothesis 过短")
    if not ev:
        errors.append(f"directions[{idx}].evidence 不能为空")
    if not cats:
        errors.append(f"directions[{idx}].change_categories 不能为空")
    elif cats in seen_cats:
        errors.append(f"directions[{idx}].change_categories 与其他谱系完全相同")
    seen_cats.add(cats)
    types_seen.add(dtype)
    resolved_type = "accuracy" if (not dual_objective and dtype not in ("accuracy", "radical")) else dtype
    return {
        "id": str(item.get("id") or f"L{idx + 1}").strip(),
        "type": resolved_type,
        "hypothesis": hyp,
        "evidence": ev,
        "change_categories": list(cats),
    }


def _verify_evidence_numbers(cleaned: list[dict[str, Any]], evidence_text: str, errors: list[str]) -> None:
    import re

    ref_vals: list[float] = []
    for raw in re.findall(r"(?<![A-Za-z0-9_])[-+]?\d*\.?\d+(?:[eE][-+]?\d+)?", evidence_text):
        try:
            v = float(raw)
        except ValueError:
            continue
        if math.isfinite(v):
            ref_vals.append(v)
    if not ref_vals:
        return
    for idx, rec in enumerate(cleaned):
        ev = str(rec.get("evidence") or "")
        stripped = re.sub(r"\b(?:[RVL]\d+|c\d+)\b", " ", ev)
        for raw_tok in re.findall(r"(?<![A-Za-z0-9_])[-+]?\d*\.?\d+(?:[eE][-+]?\d+)?", stripped):
            try:
                val = float(raw_tok)
            except ValueError:
                continue
            if not math.isfinite(val):
                continue
            if not any(abs(val - r) <= max(1e-2, 0.05 * abs(r)) for r in ref_vals):
                errors.append(f"directions[{idx}].evidence 含未证实数值: {raw_tok}")


def validate_directions(
    payload: Any,
    expected_count: int,
    *,
    dual_objective: bool,
    evidence_text: str = "",
) -> tuple[list[dict[str, Any]], list[str]]:
    """Validate planner's ``directions.json`` output."""
    if not isinstance(payload, Mapping):
        return [], ["directions.json 顶层必须是 JSON 对象"]
    raw_dirs = payload.get("directions")
    if not isinstance(raw_dirs, list) or len(raw_dirs) != expected_count:
        return [], [f"directions 数组长度必须等于 {expected_count}"]

    errors: list[str] = []
    cleaned: list[dict[str, Any]] = []
    seen_cats: set[tuple[str, ...]] = set()
    types_seen: set[str] = set()
    for idx, item in enumerate(raw_dirs):
        rec = _validate_one_direction(
            idx, item, dual_objective=dual_objective, seen_cats=seen_cats, types_seen=types_seen, errors=errors
        )
        if rec is not None:
            cleaned.append(rec)

    if dual_objective and expected_count >= 3:
        errors.extend(
            f"双目标模式下必须至少包含 1 条 {req_t!r} 方向"
            for req_t in VALID_DIRECTION_TYPES
            if req_t not in types_seen
        )
    if evidence_text.strip():
        _verify_evidence_numbers(cleaned, evidence_text, errors)
    return cleaned, errors


def _pick_ideal_front(
    front_cands: Sequence[Mapping[str, Any]],
    *,
    dual_objective: bool,
) -> Mapping[str, Any]:
    if not dual_objective or len(front_cands) == 1:
        return max(front_cands, key=lambda c: float(c["agg_a"]))
    a_vals = [float(c["agg_a"]) for c in front_cands]
    l_vals = [float(c["latency"]) for c in front_cands]
    a_lo, a_hi = min(a_vals), max(a_vals)
    l_lo, l_hi = min(l_vals), max(l_vals)
    a_span = max(a_hi - a_lo, 1e-9)
    l_span = max(l_hi - l_lo, 1e-9)
    return min(
        front_cands,
        key=lambda c: math.hypot((a_hi - float(c["agg_a"])) / a_span, (float(c["latency"]) - l_lo) / l_span),
    )


def _pick_small_y(
    pool: Sequence[Mapping[str, Any]],
    front_cands: Sequence[Mapping[str, Any]],
    y: int,
    *,
    dual_objective: bool,
    final_priority: str,
    accuracy_tolerance: float,
) -> list[dict[str, Any]]:
    chosen: list[dict[str, Any]] = []
    seen: set[str] = set()

    def add(cand: Mapping[str, Any], bucket: str, reason: str) -> None:
        cid = str(cand["id"])
        if cid in seen or len(chosen) >= y:
            return
        seen.add(cid)
        chosen.append({"id": cid, "bucket": bucket, "reason": reason, "agg_a": cand.get("agg_a")})

    best_acc = max(pool, key=lambda c: float(c["agg_a"]))
    tol_cands = [
        c
        for c in pool
        if dual_objective
        and float(c["agg_a"]) >= -abs(accuracy_tolerance)
        and is_finite_num(c.get("latency"))
    ]
    best_lat = min(tol_cands, key=lambda c: float(c["latency"])) if tol_cands else best_acc

    if y == 1:
        if dual_objective and final_priority == "latency" and tol_cands:
            add(best_lat, "front", "满足容差的最低时延候选")
        elif dual_objective and final_priority == "balanced" and front_cands:
            add(_pick_ideal_front(front_cands, dual_objective=True), "front", "前沿上距理想点最近的平衡候选")
        else:
            add(best_acc, "front", "聚合精度最高候选")
        return chosen

    add(best_acc, "front", "聚合精度最高候选")
    if dual_objective and best_lat["id"] != best_acc["id"]:
        add(best_lat, "front", "满足容差的最低时延候选")
    if y == 2:
        for c in sorted(pool, key=lambda x: float(x["agg_a"]), reverse=True):
            add(c, "front", "次优高精度候选")
        return chosen

    # Y = 3..4: fill remaining with diversity (distinct categories / lowfi_underestimated)
    _fill_diverse(pool, chosen, seen, y)
    return chosen


def _fill_diverse(
    pool: Sequence[Mapping[str, Any]],
    chosen: list[dict[str, Any]],
    seen: set[str],
    limit: int,
) -> None:
    used_cats = set()
    for c in pool:
        if str(c["id"]) in seen:
            used_cats.update(str(x) for x in (c.get("change_categories") or []))
    ordered = sorted(
        pool,
        key=lambda c: (
            0 if c.get("lowfi_underestimated") else 1,
            0 if any(str(x) not in used_cats for x in (c.get("change_categories") or [])) else 1,
            -float(c["agg_a"]),
        ),
    )
    for c in ordered:
        if len(chosen) >= limit:
            break
        cid = str(c["id"])
        if cid in seen:
            continue
        seen.add(cid)
        reason = "低保真可能低估的大结构" if c.get("lowfi_underestimated") else "覆盖新改动类别的多样性候选"
        chosen.append({"id": cid, "bucket": "diverse", "reason": reason, "agg_a": c.get("agg_a")})
        used_cats.update(str(x) for x in (c.get("change_categories") or []))


def _fill_anchors(
    pool: Sequence[Mapping[str, Any]],
    chosen: list[dict[str, Any]],
    seen: set[str],
    limit: int,
) -> None:
    if len(chosen) >= limit:
        return
    ordered = sorted(pool, key=lambda c: float(c["agg_a"]))
    targets = [ordered[len(ordered) // 2], ordered[len(ordered) // 4]]
    large_cands = sorted(pool, key=lambda c: float(c.get("params") or 0.0), reverse=True)
    if large_cands:
        targets.insert(0, large_cands[0])
    for c in targets:
        if len(chosen) >= limit:
            break
        cid = str(c["id"])
        if cid in seen:
            continue
        seen.add(cid)
        chosen.append({"id": cid, "bucket": "anchor", "reason": "排序一致性校验锚点", "agg_a": c.get("agg_a")})
    for c in ordered:
        if len(chosen) >= limit:
            break
        cid = str(c["id"])
        if cid in seen:
            continue
        seen.add(cid)
        chosen.append({"id": cid, "bucket": "anchor", "reason": "补充锚点候选", "agg_a": c.get("agg_a")})


def select_final_candidates(
    cands: Sequence[Mapping[str, Any]],
    final_top: int,
    *,
    dual_objective: bool = True,
    final_priority: str = "balanced",
    accuracy_tolerance: float = 1.0,
    selection_ratios: Mapping[str, float] | None = None,
    lowfi_unreliable: bool = False,
) -> list[dict[str, Any]]:
    """Select ``Y`` candidates for full training in stage E (including Appendix B rules)."""
    y = max(1, int(final_top))
    pool = [c for c in cands if c.get("outcome") in ("ok", "success", "repaired") and is_finite_num(c.get("agg_a"))]
    if not pool:
        return []

    front_ids = pareto_front_ids(pool) if dual_objective else {str(max(pool, key=lambda c: float(c["agg_a"]))["id"])}
    front_cands = [c for c in pool if str(c["id"]) in front_ids] or sorted(
        pool, key=lambda c: float(c["agg_a"]), reverse=True
    )[:1]

    if y <= 4:
        return _pick_small_y(
            pool,
            front_cands,
            y,
            dual_objective=dual_objective,
            final_priority=final_priority,
            accuracy_tolerance=accuracy_tolerance,
        )

    ratios = dict(selection_ratios or {"front": 0.5, "diverse": 0.25, "anchor": 0.25})
    if lowfi_unreliable:
        ratios["anchor"] = max(float(ratios.get("anchor", 0.25)), 0.35)
    total_r = sum(max(0.0, float(v)) for v in ratios.values()) or 1.0
    n_front = max(1, round(y * float(ratios.get("front", 0.5)) / total_r))
    n_div = max(1, round(y * float(ratios.get("diverse", 0.25)) / total_r))
    n_anchor = max(1, y - n_front - n_div)

    chosen: list[dict[str, Any]] = []
    seen: set[str] = set()
    best_acc = max(pool, key=lambda c: float(c["agg_a"]))
    seen.add(str(best_acc["id"]))
    chosen.append(
        {"id": str(best_acc["id"]), "bucket": "front", "reason": "聚合精度最高候选", "agg_a": best_acc.get("agg_a")}
    )

    if dual_objective:
        tol_cands = [
            c for c in pool if float(c["agg_a"]) >= -abs(accuracy_tolerance) and is_finite_num(c.get("latency"))
        ]
        if tol_cands:
            best_lat = min(tol_cands, key=lambda c: float(c["latency"]))
            if str(best_lat["id"]) not in seen and len(chosen) < n_front:
                seen.add(str(best_lat["id"]))
                chosen.append(
                    {
                        "id": str(best_lat["id"]),
                        "bucket": "front",
                        "reason": "满足容差的最低时延候选",
                        "agg_a": best_lat.get("agg_a"),
                    }
                )

    for c in sorted(front_cands, key=lambda x: float(x["agg_a"]), reverse=True):
        if len(chosen) >= n_front:
            break
        cid = str(c["id"])
        if cid not in seen:
            seen.add(cid)
            chosen.append({"id": cid, "bucket": "front", "reason": "前沿非支配候选", "agg_a": c.get("agg_a")})

    _fill_diverse(pool, chosen, seen, min(y, len(chosen) + n_div))
    _fill_anchors(pool, chosen, seen, min(y, len(chosen) + n_anchor))
    for c in sorted(pool, key=lambda x: float(x["agg_a"]), reverse=True):
        if len(chosen) >= y:
            break
        cid = str(c["id"])
        if cid not in seen:
            seen.add(cid)
            chosen.append({"id": cid, "bucket": "front", "reason": "补足名额", "agg_a": c.get("agg_a")})
    return chosen
