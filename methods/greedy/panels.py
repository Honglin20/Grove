"""Four canonical ChartKit panels and sampling helpers for the Greedy Hill-Climbing method."""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from typing import Any, Final

from grove.api import ContextProtocol, metric_entry, node_metrics, prepare_baseline

from .prompts import (
    _FOCUS_LABELS,
    _NAME_CAP,
    _OUTCOME_LABELS,
    _SUMMARY_CAP,
    _clip,
    _format_delta,
    _format_score,
    _is_strict_improvement,
    _start_label,
    effective_direction,
    effective_score_key,
)
from .state import effective_max_total

_PANEL_SAMPLE_CAP: Final[int] = 900
_NODE_SAMPLE_CAP: Final[int] = 1800
_START_ID: Final[str] = "start"


def _baseline(ctx: ContextProtocol) -> Mapping[str, Any] | None:
    """What the ``prepare`` task reported of the starting code, under the research contract; nothing without."""
    research = ctx.state.get("research_ctx")
    reported = research.get("baseline") if isinstance(research, Mapping) else None
    return reported if isinstance(reported, Mapping) else None


def _directions(ctx: ContextProtocol) -> dict[str, str]:
    """Which way is better for every metric the research spec gives a direction to."""
    research = ctx.state.get("research_ctx")
    spec = research.get("spec") if isinstance(research, Mapping) else None
    found = spec.get("directions") if isinstance(spec, Mapping) else None
    return {str(k): str(v) for k, v in found.items()} if isinstance(found, Mapping) else {}


def _measured(ctx: ContextProtocol, numbers: Mapping[str, Any]) -> list[dict[str, Any]]:
    """What one evaluation measured, the way the base layer reads it: the score first, then every other
    metric the research spec gives a direction to."""
    out = [metric_entry(effective_score_key(ctx), numbers[effective_score_key(ctx)], effective_direction(ctx))]
    wanted = [(key, way) for key, way in _directions(ctx).items() if key != out[0]["id"]]
    return [*out, *node_metrics(numbers, wanted)]


def _baseline_metrics(ctx: ContextProtocol) -> list[dict[str, Any]] | None:
    """The starting code's metrics for the lineage's start node, where the run has a baseline."""
    reported = _baseline(ctx)
    numbers = prepare_baseline({"baseline": reported}) if reported is not None else {}
    return _measured(ctx, numbers) if effective_score_key(ctx) in numbers else None


def _candidate_metrics(ctx: ContextProtocol, cand: Mapping[str, Any]) -> list[dict[str, Any]] | None:
    """A candidate's metrics once it has a score; nothing before."""
    if cand.get("score") is None:
        return None
    numbers = {**(cand.get("metrics") or {}), effective_score_key(ctx): cand["score"]}
    return _measured(ctx, numbers)


def _spine_of(cands_map: Mapping[str, Mapping[str, Any]], best_id: str | None) -> list[str]:
    """The candidates behind the best one, from the first to the best itself."""
    chain: list[str] = []
    seen: set[str] = set()
    cursor = best_id
    while cursor and cursor in cands_map and cursor not in seen:
        chain.append(cursor)
        seen.add(cursor)
        cursor = cands_map[cursor].get("parent")
    chain.reverse()
    return chain


def _spread_over(items: Sequence[Any], count: int) -> list[Any]:
    """``count`` of ``items`` taken evenly over them, the last of them always among those taken."""
    if len(items) <= count:
        return list(items)
    if count <= 1:
        return [items[-1]]
    step = (len(items) - 1) / float(count - 1)
    return [items[round(i * step)] for i in range(count - 1)] + [items[-1]]


def _kept_under_cap(
    cands_map: Mapping[str, Mapping[str, Any]],
    cand_ids: Sequence[str],
    best_id: str | None,
) -> list[str]:
    """The candidates the tree keeps once there are more than the cap."""
    cap = _NODE_SAMPLE_CAP - 1
    running = [cid for cid in cand_ids if cands_map[cid]["status"] == "running"]
    if len(running) >= cap:
        kept = set(running[-cap:])
    else:
        spine = _spread_over(_spine_of(cands_map, best_id), max(1, cap - len(running)))
        must_keep = set(spine) | set(running)
        recent = [cid for cid in reversed(cand_ids) if cid not in must_keep][: max(0, cap - len(must_keep))]
        kept = must_keep | set(recent)
    return [cid for cid in cand_ids if cid in kept]


def _sampled_history(history: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], bool]:
    """The evaluations to draw once there are more than the cap."""
    stride = max(1, math.ceil(len(history) / _PANEL_SAMPLE_CAP))
    keep = {
        0,
        len(history) - 1,
        *(idx for idx in range(0, len(history), stride)),
        *(idx for idx, item in enumerate(history) if item.get("improved")),
    }
    ordered = sorted(keep)
    if len(ordered) > _PANEL_SAMPLE_CAP:
        step = max(1, math.ceil(len(ordered) / _PANEL_SAMPLE_CAP))
        ordered = ordered[::step]
        if (len(history) - 1) not in ordered:
            ordered[-1] = len(history) - 1
    return [history[i] for i in ordered], True


def focus_label(cand: Mapping[str, Any]) -> str:
    if cand["tag"] == "user":
        note = str(cand.get("user_note") or "").strip()
        return _clip(f"人工指定：{note}", _NAME_CAP) if note else "人工指定"
    return _FOCUS_LABELS.get(str(cand["focus"]), str(cand["focus"]))


def stage_text(ctx: ContextProtocol, cand: Mapping[str, Any]) -> str:
    stage = str(cand.get("stage") or "")
    if stage == "debug":
        return f"调试中（第 {int(cand['debug_attempts'])}/{int(ctx.inputs['max_debug_attempts'])} 次）"
    if stage == "evaluate":
        return "评测中"
    if stage == "wait_round":
        return f"已评分 {_format_score(cand['score'])}，等本轮其他候选评完"
    return "实现中"


def node_summary(ctx: ContextProtocol, cand: Mapping[str, Any]) -> str:
    """What came of the candidate in the agent's own words; its stage while there is nothing yet."""
    if cand["status"] == "failed":
        return _clip(cand.get("last_error") or "失败", _SUMMARY_CAP)
    if cand["status"] == "abandoned":
        return _clip(cand.get("last_summary") or cand.get("last_error") or "主动止损", _SUMMARY_CAP)
    if cand.get("last_summary"):
        return _clip(cand["last_summary"], _SUMMARY_CAP)
    return stage_text(ctx, cand)


def node_badges(cand: Mapping[str, Any]) -> list[str]:
    badges: list[str] = []
    if cand.get("round") is not None:
        badges.append(f"第{int(cand['round'])}轮")
    score = cand.get("score")
    if score is not None:
        badges.append(_format_score(float(score)))
        anchor_score = cand.get("anchor_score")
        if anchor_score is not None:
            badges.append(_format_delta(float(score) - float(anchor_score)))
    if cand["status"] in ("done", "failed", "abandoned"):
        badges.append(_OUTCOME_LABELS.get(str(cand.get("outcome")), str(cand.get("outcome"))))
    elif cand["status"] == "scored":
        badges.append("等本轮评完")
    if cand["tag"] == "user":
        badges.append("user")
    return badges


def panel_stats(ctx: ContextProtocol, *, in_flight: int, round_open: bool) -> dict[str, Any]:
    s = ctx.state
    score_key = effective_score_key(ctx)
    direction = effective_direction(ctx)
    max_total = effective_max_total(ctx)
    size = max(1, int(ctx.inputs["max_concurrent_tasks"]))
    completed = int(s["completed"])
    improvements = int(s["improvements"])
    failed_cnt = sum(1 for cid in s["cand_order"] if s["candidates"][cid]["outcome"] in ("failed", "abandoned"))
    round_no = int(s["round_no"])

    # Under the research contract the best is the baseline's until a candidate passes it
    awaiting_baseline = s["best_cand_id"] is None and _baseline(ctx) is not None
    if s["best_score"] is None or awaiting_baseline:
        best_val: float | str = "—"
    else:
        rounded_best = round(float(s["best_score"]), 6)
        best_val = str(rounded_best).replace("-", "\u2212") if rounded_best < 0 else rounded_best
    if s["best_cand_id"] is not None:
        best_cmp = f"根 {s['best_cand_id']} · 方向 {direction}"
    elif awaiting_baseline:
        best_cmp = "尚无候选超过基线"
    else:
        best_cmp = f"等待首个有效评分 · 方向 {direction}"
    acc_rate = f"{(100.0 * improvements / completed):.1f}%" if completed > 0 else "—"

    return {
        "id": "greedy-stats",
        "type": "stats",
        "title": "贪心爬山核心指标",
        "overline": "greedy · 概览",
        "span": 2,
        "data": {
            "items": [
                {
                    "id": "best_score",
                    "value": best_val,
                    "caption": f"当前最优 ({score_key})",
                    "compare": best_cmp,
                    "metric": score_key,
                    "best": True,
                    "pin": True,
                },
                {
                    "id": "candidate_progress",
                    "value": completed,
                    "total": max_total,
                    "unit": "个候选",
                    "progress": True,
                    "caption": "候选进度",
                    "compare": (
                        f"第 {round_no} 轮进行中 · 每轮 {size} 个 · 在途 {in_flight}"
                        if round_open
                        else f"已完成 {round_no} 轮 · 每轮 {size} 个"
                    ),
                    "pin": True,
                },
                {
                    "id": "improvements",
                    "value": improvements,
                    "caption": "单调提升次数",
                    "compare": f"失败候选 {failed_cnt}",
                    "pin": False,
                },
                {
                    "id": "acceptance_rate",
                    "value": acc_rate,
                    "caption": "严格接受率",
                    "compare": f"接受 {improvements} / 完成 {completed}",
                    "pin": False,
                },
            ]
        },
    }


def panel_progress(ctx: ContextProtocol) -> dict[str, Any]:
    s = ctx.state
    score_key = effective_score_key(ctx)
    direction = effective_direction(ctx)
    history: list[dict[str, Any]] = list(s["eval_history"])

    sampled = False
    if len(history) > _PANEL_SAMPLE_CAP:
        history, sampled = _sampled_history(history)

    attempts: list[list[float | int | None]] = [[int(item["idx"]), item["score"]] for item in history]
    attempt_nodes: list[str | None] = [str(item.get("cand") or "") or None for item in history]
    best_points: list[list[float | int]] = []
    best_nodes: list[str | None] = []
    milestones: list[dict[str, Any]] = []
    running_best: float | None = None
    for item in s["eval_history"]:
        sc = item["score"]
        cid = str(item.get("cand") or "") or None
        if sc is not None and _is_strict_improvement(float(sc), running_best, direction):
            prev_best = running_best
            running_best = float(sc)
            best_points.append([int(item["idx"]), running_best])
            best_nodes.append(cid)
            if cid:
                c_obj = s["candidates"].get(cid) or {}
                lbl = focus_label(c_obj) if c_obj else cid
                milestones.append(
                    {
                        "x": int(item["idx"]),
                        "y": running_best,
                        "node": cid,
                        "gain": round(abs(running_best - prev_best), 6) if prev_best is not None else 0.0,
                        "label": _clip(lbl, 24),
                        "delta_text": _format_delta(running_best - prev_best) if prev_best is not None else "起点",
                        "role": "primary",
                    }
                )
    if best_points and s["eval_history"]:
        last_idx = int(s["eval_history"][-1]["idx"])
        if best_points[-1][0] < last_idx and running_best is not None:
            best_points.append([last_idx, running_best])
            best_nodes.append(best_nodes[-1])

    if len(best_points) > _PANEL_SAMPLE_CAP:
        sampled = True
        b_stride = max(1, math.ceil(len(best_points) / _PANEL_SAMPLE_CAP))
        trimmed_p = best_points[::b_stride]
        trimmed_n = best_nodes[::b_stride]
        if trimmed_p[-1] != best_points[-1]:
            trimmed_p.append(best_points[-1])
            trimmed_n.append(best_nodes[-1])
        best_points = trimmed_p
        best_nodes = trimmed_n

    x_axis: dict[str, Any] = {"label": "评测次数", "kind": "index"}
    if not best_points and attempts:
        x_axis["range"] = [0, max(2, int(attempts[-1][0]) + 1)]

    data: dict[str, Any] = {
        "x": x_axis,
        "y": {"label": score_key, "direction": direction},
        "series": [
            {
                "id": "best",
                "name": "当前最优阶梯",
                "role": "primary",
                "draw": "step",
                "points": best_points,
                "nodes": best_nodes,
            }
        ],
        "attempts": attempts,
        "attempt_nodes": attempt_nodes,
    }
    if milestones:
        data["milestones"] = milestones[-12:]
    if s["first_score"] is not None:
        data["refs"] = [{"value": float(s["first_score"]), "label": "首轮基线", "role": "dim"}]

    user_marks = [
        {
            "x": int(item["idx"]),
            "y": float(item["score"]),
            "label": f"{item['cand']}",
            "role": "good" if item.get("improved") else "amber",
        }
        for item in history
        if item.get("tag") == "user" and item.get("score") is not None
    ]
    if user_marks:
        data["marks"] = user_marks[-6:]

    caption = "阶梯主线为严格单调接受的全局最优；空心圆为单次尝试得分，底部 × 为失败尝试。"
    if sampled:
        caption += "（已抽样）"
        data["sampled"] = True

    return {
        "id": "greedy-progress",
        "type": "progress",
        "title": "单调最优推进曲线",
        "overline": "greedy · 进程",
        "span": 2,
        "height": 320,
        "caption": caption,
        "data": data,
    }


def _nearest_kept_ancestor(
    cid: str,
    cands_map: Mapping[str, Mapping[str, Any]],
    kept_lookup: set[str],
) -> str:
    anc = cands_map[cid]["parent"]
    visited_anc: set[str] = {cid}
    while anc is not None and anc not in kept_lookup and anc in cands_map and anc not in visited_anc:
        visited_anc.add(anc)
        anc = cands_map[anc]["parent"]
    return anc if (anc is not None and anc in kept_lookup) else _START_ID


def panel_lineage(ctx: ContextProtocol) -> dict[str, Any]:
    s = ctx.state
    direction = effective_direction(ctx)
    cands_map: dict[str, dict[str, Any]] = s["candidates"]
    cand_ids: list[str] = list(s["cand_order"])
    best_id: str | None = s["best_cand_id"]

    sampled = len(cand_ids) > _NODE_SAMPLE_CAP
    if sampled:
        cand_ids = _kept_under_cap(cands_map, cand_ids, best_id)

    kept_lookup = set(cand_ids)
    valid_scores = [float(cands_map[cid]["score"]) for cid in cand_ids if cands_map[cid]["score"] is not None]
    lo_s = min(valid_scores) if valid_scores else 0.0
    hi_s = max(valid_scores) if valid_scores else 1.0
    span_s = hi_s - lo_s

    nodes: list[dict[str, Any]] = []
    for cid in cand_ids:
        c = cands_map[cid]
        parent_ref = _nearest_kept_ancestor(cid, cands_map, kept_lookup)
        st = "failed" if str(c["status"]) == "abandoned" else str(c["status"])
        node_state = st if st in ("pending", "running", "done", "failed") else "running"
        outcome = str(c.get("outcome") or "")

        sc = c["score"]
        if sc is None:
            quality: float | None = None
        elif cid == best_id:
            quality = 1.0
        elif span_s > 0.0:
            norm = ((float(sc) - lo_s) / span_s) if direction == "max" else ((hi_s - float(sc)) / span_s)
            quality = round(min(0.98, max(0.0, norm)), 4)
        else:
            quality = 0.5

        node = {
            "id": cid,
            "label": cid,
            "name": focus_label(c),
            "summary": node_summary(ctx, c),
            "gen": int(c.get("col", c["gen"])) + 1,
            "lane": "greedy",
            "parent": parent_ref,
            "order": int(c["order"]),
            "quality": quality,
            "state": node_state,
            "outcome": outcome if outcome in ("accepted", "rejected") else None,
            "badges": node_badges(c),
            "insp": [],
            "ref": {"meta": {"cand": cid}},
        }
        metrics = _candidate_metrics(ctx, c)
        if metrics:
            node["metrics"] = metrics
        nodes.append(node)

    start_lbl = _start_label(ctx.inputs)
    start = {
        "id": _START_ID,
        "label": start_lbl,
        "name": "起点：还没改过的初始代码",
        "summary": f"{sum(1 for n in nodes if n['parent'] == _START_ID)} 个候选从这里出发 · 未评分",
        "gen": 0,
        "lane": "greedy",
        "parent": None,
        "order": 0,
        "quality": None,
        "state": "done",
        "badges": [],
        "insp": [],
        "clickable": False,
    }
    metrics = _baseline_metrics(ctx)
    if metrics:
        start["metrics"] = metrics
        start["summary"] = f"{sum(1 for n in nodes if n['parent'] == _START_ID)} 个候选从这里出发"
    nodes.insert(0, start)

    caption = (
        "最左边是起点（第一轮出发时的代码）；每一列是一轮：从当时的最优同时派生几个不同角度的变异，"
        "全部评完后最优者成为下一轮的锚点（★），其余留作侧叶。"
    )
    if sampled:
        caption += "（已抽样）"

    lineage_data: dict[str, Any] = {
        "lanes": [{"id": "greedy", "label": "贪心爬山主干", "role": "primary"}],
        "best": best_id if (best_id and best_id in kept_lookup) else None,
        "nodes": nodes,
        "col_label": ["起点"]
        + [f"第 {g} 轮" for g in range(1, max((int(n["gen"]) for n in nodes), default=0) + 1)],
    }
    if sampled:
        lineage_data["sampled"] = True
    return {
        "id": "greedy-lineage",
        "type": "lineage",
        "title": "贪心爬山谱系树",
        "overline": "greedy · 谱系",
        "span": 2,
        "height": 420,
        "caption": caption,
        "data": lineage_data,
    }


def panel_table(ctx: ContextProtocol) -> dict[str, Any]:
    s = ctx.state
    score_key = effective_score_key(ctx)
    direction = effective_direction(ctx)
    cands_map: dict[str, dict[str, Any]] = s["candidates"]
    all_cands = [cands_map[cid] for cid in s["cand_order"]]

    scored = [c for c in all_cands if c["score"] is not None]
    running = [c for c in all_cands if c["score"] is None and c["status"] == "running"]
    unscored_failed = [c for c in all_cands if c["score"] is None and c["status"] != "running"]
    scored.sort(
        key=lambda c: (
            float(c["score"]) if direction == "min" else -float(c["score"]),
            0 if c["id"] == s["best_cand_id"] else 1,
            c["id"],
        )
    )
    ordered = [*scored, *running, *unscored_failed]

    sampled = len(ordered) > _NODE_SAMPLE_CAP
    if sampled:
        ordered = ordered[:_NODE_SAMPLE_CAP]

    rows: list[list[str | int | float | None]] = []
    row_nodes: list[str] = []
    parent_of_start = _start_label(ctx.inputs)
    for c in ordered:
        parent_label = str(c["parent"]) if c["parent"] is not None else parent_of_start
        sc = c["score"]
        anc_sc = c["anchor_score"]
        delta_cell: str | None = (
            _format_delta(float(sc) - float(anc_sc)) if (sc is not None and anc_sc is not None) else None
        )
        if c["status"] in ("done", "failed", "abandoned"):
            outcome_cell = _OUTCOME_LABELS.get(str(c["outcome"]), str(c["outcome"]))
            note_cell = c.get("last_summary") or c.get("last_error") or ""
        else:
            outcome_cell = stage_text(ctx, c)
            note_cell = c.get("last_summary") or ""
        row_nodes.append(str(c["id"]))
        rows.append(
            [
                int(c["round"]) if c.get("round") is not None else "人工",
                str(c["id"]),
                focus_label(c),
                parent_label,
                float(sc) if sc is not None else None,
                delta_cell,
                int(c["attempt"]),
                outcome_cell,
                _clip(note_cell, 60) if note_cell else "—",
            ]
        )

    caption = "按目标指标优劣排序；相对锚点 Δ 为当前候选得分减去其变异所锚定父代的得分。"
    if sampled:
        caption += "（已抽样）"

    table_data: dict[str, Any] = {
        "columns": ["轮次", "候选", "目的", "锚点父代", score_key, "相对锚点 Δ", "尝试", "结果", "摘要"],
        "rows": rows,
        "row_nodes": row_nodes,
        "highlight": 4,
        "direction_col": 4,
        "direction": direction,
    }
    if direction == "max":
        table_data["delta"] = 5

    return {
        "id": "greedy-table",
        "type": "table",
        "title": "贪心变异候选明细",
        "overline": "greedy · 候选表",
        "span": 2,
        "caption": caption,
        "data": table_data,
    }


def build_panels(ctx: ContextProtocol, *, in_flight: int, round_open: bool) -> list[dict[str, Any]]:
    return [
        panel_stats(ctx, in_flight=in_flight, round_open=round_open),
        panel_progress(ctx),
        panel_lineage(ctx),
        panel_table(ctx),
    ]
