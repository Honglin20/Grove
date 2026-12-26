"""Six canonical ChartKit panel builders and node naming helpers for EvoTrias."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any, NamedTuple

from grove.api import metric_entry, node_metrics

MAX_PLOT_ITEMS = 1800


def _is_number(value: Any) -> bool:
    """A number to compute with. ``bool`` is not one, though Python counts it an ``int``."""
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def _clip_text(text: object, limit: int) -> str:
    clean = " ".join(str(text or "").split())
    return clean if len(clean) <= limit else f"{clean[: limit - 1]}…"


def _node_name(cand: Mapping[str, Any], cands: Mapping[str, Any] | None = None) -> str:
    """What the candidate was minted for, as the panels call it."""
    direction = str(cand.get("direction") or "").strip()
    if cand.get("tag") == "user":
        return _clip_text(f"人工指定：{direction}", 40) if direction else "人工指定"
    guidance = cand.get("guidance")
    if isinstance(guidance, Mapping) and str(guidance.get("title") or "").strip():
        return _clip_text(guidance["title"], 40)
    if not cand.get("parent"):
        return f"起点 · {_clip_text(direction, 30)}" if direction and direction != "自由探索" else "起点候选"
    lane = str(cand.get("lane") or cand.get("id"))
    foreign = isinstance(cands, Mapping) and any(
        isinstance(cands.get(str(ref)), Mapping) and str(cands[str(ref)].get("lane") or ref) != lane
        for ref in (cand.get("refs") or ())
    )
    return f"{'跨谱系借鉴' if foreign else '谱系内变异'} · 第 {int(cand.get('gen', 0)) + 1} 代"


def _node_summary(cand: Mapping[str, Any]) -> str:
    """What came of the candidate in the agent's words; its stage while there is nothing yet."""
    if cand.get("outcome") == "all_failed":
        return _clip_text(cand.get("last_error") or "失败", 120)
    if str(cand.get("last_summary") or "").strip():
        return _clip_text(cand["last_summary"], 120)
    stage = str(cand.get("stage") or "")
    if stage == "debug":
        return f"调试中（第 {int(cand.get('attempt', 1))}/{int(cand.get('max_attempts', 1))} 次）"
    if stage == "evaluate":
        return "评测中"
    return "实现中"


def _stride_sample(items: Sequence[Any], limit: int) -> tuple[list[Any], bool]:
    n = len(items)
    if n <= limit:
        return list(items), False
    if limit <= 2:
        return [items[0], items[-1]][:limit], True
    step = (n - 1) / float(limit - 1)
    indices: list[int] = []
    seen: set[int] = set()
    for i in range(limit - 1):
        idx = round(i * step)
        if idx not in seen:
            seen.add(idx)
            indices.append(idx)
    if (n - 1) not in seen:
        indices.append(n - 1)
    return [items[i] for i in indices], True


def _candidate_outcome(candidate: Mapping[str, Any], state: str) -> str | None:
    """What the method made of a finished candidate: anchor/improvement vs non-improving."""
    if state != "done":
        return None
    if candidate.get("achieved_new_best"):
        return "accepted"
    fitness, parent_fitness = candidate.get("fitness"), candidate.get("parent_fitness")
    if isinstance(fitness, (int, float)) and isinstance(parent_fitness, (int, float)):
        return "accepted" if float(fitness) > float(parent_fitness) else "rejected"
    return None


class _Run(NamedTuple):
    """What the six panels of a run are built from, read once."""

    s: dict[str, Any]
    lineage: Any
    cands: dict[str, dict[str, Any]]
    ordered: list[dict[str, Any]]
    history: list[dict[str, Any]]
    best_id: Any
    best_fit: float | None
    # What the evaluation reported for the best candidate: the method keeps ``best_fit`` with its sign turned
    # for a ``min`` run, so that bigger is always better in its state
    best_raw: float | None
    completed: int
    minted: int
    budget: int
    inflight: int
    barrier: bool
    succeeded: int
    repaired: int
    failed: int
    # The metric the candidates are ranked by, which way is better for it, and what the starting code measured
    score_key: str
    direction: str
    baseline: float | None


def _measured(run: _Run, numbers: Mapping[str, Any]) -> list[dict[str, Any]]:
    """What one evaluation measured, the way the base layer reads it: the score first, then every other
    metric a direction was given to."""
    out = [metric_entry(run.score_key, numbers[run.score_key], run.direction)]
    ways = {k: str(d) for k, d in (run.s.get("secondary_directions") or {}).items() if k != run.score_key}
    return [*out, *node_metrics(numbers, list(ways.items()))]


def _reported(run: _Run, value: float) -> float:
    """A score the way the evaluation reported it: the method keeps a ``min`` run's scores sign-turned."""
    return -value if run.direction == "min" else value


def _read_run(s: dict[str, Any]) -> _Run:
    lin = s.get("lineage", {})
    cands: dict[str, dict[str, Any]] = lin.get("cands", {}) if isinstance(lin, Mapping) else {}
    order_ids: list[str] = list(lin.get("order", [])) if isinstance(lin, Mapping) else list(cands.keys())
    ordered = [cands[cid] for cid in order_ids if cid in cands]

    best_id = lin.get("best_id") if isinstance(lin, Mapping) else None
    raw_best = s.get("best_fitness") if s.get("best_fitness") is not None else lin.get("best_fitness")
    best_fit = float(raw_best) if _is_number(raw_best) else None
    raw_best = s.get("best_raw_score")
    best_raw = float(raw_best) if _is_number(raw_best) else best_fit

    completed = int(s.get("completed", 0))
    minted = int(s.get("minted", 0))
    budget = int(s.get("max_total_tasks", 0))
    root_target = int(s.get("lineage_root_number", 0))
    inflight = sum(1 for c in cands.values() if isinstance(c, Mapping) and c.get("outcome") is None)
    root_cnt = sum(1 for c in cands.values() if isinstance(c, Mapping) and c.get("root") is True)
    barrier = (
        root_target > 0
        and root_cnt >= root_target
        and any(
            isinstance(c, Mapping) and c.get("root") is True and c.get("outcome") is None
            for c in cands.values()
        )
    )

    succeeded = sum(1 for c in ordered if c.get("outcome") in ("success", "repaired"))
    repaired = sum(1 for c in ordered if c.get("outcome") == "repaired")
    failed = sum(1 for c in ordered if c.get("outcome") == "all_failed")
    history: list[dict[str, Any]] = list(lin.get("history", [])) if isinstance(lin, Mapping) else []

    score_key = str(s.get("effective_score_key") or "fitness")
    direction = str(s.get("effective_direction") or "max")
    measured = s.get("baseline") if isinstance(s.get("baseline"), Mapping) else {}
    raw_base = measured.get(score_key)
    baseline = float(raw_base) if _is_number(raw_base) else None

    return _Run(
        s,
        lin,
        cands,
        ordered,
        history,
        best_id,
        best_fit,
        best_raw,
        completed,
        minted,
        budget,
        inflight,
        barrier,
        succeeded,
        repaired,
        failed,
        score_key,
        direction,
        baseline,
    )


def _stat_item(item_id: str, value: Any, caption: str, compare: str, *, pin: bool = False) -> dict[str, Any]:
    return {"id": item_id, "value": value, "caption": caption, "compare": compare, **({"pin": True} if pin else {})}


def _stats_panel(run: _Run) -> dict[str, Any]:
    # Under the research contract the best is the baseline's until a candidate passes it. The method's
    # best is signed (bigger is better), so the baseline is read with the same sign
    base = run.baseline
    signed_base = -base if base is not None and run.direction == "min" else base
    passed = run.best_fit is not None and (signed_base is None or run.best_fit > signed_base)
    best_val = round(run.best_raw, 6) if passed and run.best_raw is not None else "—"
    if passed:
        best_cmp = f"最优候选 {run.best_id}"
    elif run.baseline is not None:
        best_cmp = "尚无候选超过基线"
    else:
        best_cmp = "等待首个有效评分"
    progress = {
        "id": "candidate_progress",
        "value": run.completed,
        "unit": "个候选",
        "progress": True,
        "caption": "候选进度",
        "compare": f"已铸造 {run.minted} 个候选",
        "pin": True,
    }
    if run.budget > 0:
        progress["total"] = run.budget
    fly_cmp = "根屏障同步等待中" if run.barrier else "异步滚动补位中"
    return {
        "id": "evo-stats",
        "type": "stats",
        "title": "演化核心指标",
        "overline": "evotrias · 概览",
        "span": 2,
        "data": {
            "items": [
                {
                    "id": "best_fitness",
                    "value": best_val,
                    "caption": f"当前最优 ({run.score_key})",
                    "compare": best_cmp,
                    "metric": run.score_key,
                    "best": True,
                    "pin": True,
                },
                progress,
                _stat_item("in_flight", run.inflight, "在飞候选", fly_cmp),
                _stat_item("succeeded", run.succeeded, "成功候选", f"含调试修复 {run.repaired} 个"),
                _stat_item("all_failed", run.failed, "全败候选", f"累计评测 {len(run.history)} 次"),
            ]
        },
    }


def _best_points_with_nodes(run: _Run) -> tuple[list[list[float | int]], list[str | None], list[dict[str, Any]]]:
    best_pts: list[list[float | int]] = []
    best_nodes: list[str | None] = []
    milestones: list[dict[str, Any]] = []
    running_best: float | None = None
    last_valid_idx: int | None = None
    for h in run.history:
        h_idx = int(h["idx"])
        h_fit = h.get("fitness")
        cid = str(h.get("cand") or "") or None
        if _is_number(h_fit):
            fv = float(h_fit)
            last_valid_idx = h_idx
            if running_best is None or fv > running_best:
                prev_rep = _reported(run, running_best) if running_best is not None else None
                running_best = fv
                cur_rep = round(_reported(run, running_best), 6)
                best_pts.append([h_idx, cur_rep])
                best_nodes.append(cid)
                if cid and cid in run.cands:
                    gain = (cur_rep - prev_rep) if prev_rep is not None else 0.0
                    lbl = _clip_text(_node_name(run.cands[cid], run.cands), 24)
                    milestones.append(
                        {
                            "x": h_idx,
                            "y": cur_rep,
                            "node": cid,
                            "gain": round(abs(gain), 6),
                            "label": lbl,
                            "delta_text": f"{gain:+.4g}" if prev_rep is not None else "起点",
                            "role": "primary",
                        }
                    )
    if running_best is not None and last_valid_idx is not None and best_pts and best_pts[-1][0] < last_valid_idx:
        best_pts.append([last_valid_idx, round(_reported(run, running_best), 6)])
        best_nodes.append(best_nodes[-1])
    return best_pts, best_nodes, milestones


def _attempt_points_with_nodes(run: _Run) -> tuple[list[list[float | int | None]], list[str | None]]:
    points: list[list[float | int | None]] = []
    nodes: list[str | None] = []
    for h in run.history:
        h_fit = h.get("fitness")
        read = round(_reported(run, float(h_fit)), 6) if _is_number(h_fit) else None
        points.append([int(h["idx"]), read])
        nodes.append(str(h.get("cand") or "") or None)
    return points, nodes


def _root_band(history: list[dict[str, Any]]) -> list[dict[str, Any]]:
    root_eval_xs = [int(h["idx"]) for h in history if h.get("root")]
    if not root_eval_xs:
        return []
    return [{"from": 0.5, "to": float(max(root_eval_xs)) + 0.5, "label": "根阶段", "role": "lilac"}]


def _guidance_marks(run: _Run) -> list[dict[str, Any]]:
    marks: list[dict[str, Any]] = []
    for h in run.history:
        h_fit = h.get("fitness")
        if not _is_number(h_fit):
            continue
        y = round(_reported(run, float(h_fit)), 6)
        if h.get("tag") == "user":
            marks.append({"x": int(h["idx"]), "y": y, "label": "人工", "role": "amber"})
        elif h.get("guidance_id"):
            marks.append({"x": int(h["idx"]), "y": y, "label": str(h["guidance_id"]), "role": "good"})
    return marks[-24:] if len(marks) > 24 else marks


def _progress_panel(run: _Run) -> dict[str, Any]:
    raw_best, raw_best_nodes, milestones = _best_points_with_nodes(run)
    raw_att, raw_att_nodes = _attempt_points_with_nodes(run)
    best_pairs, best_cut = _stride_sample(list(zip(raw_best, raw_best_nodes, strict=True)), 800)
    att_pairs, attempts_cut = _stride_sample(list(zip(raw_att, raw_att_nodes, strict=True)), 1000)
    sampled_best = [p[0] for p in best_pairs]
    sampled_best_nodes = [p[1] for p in best_pairs]
    sampled_att = [p[0] for p in att_pairs]
    sampled_att_nodes = [p[1] for p in att_pairs]

    prog_caption = "空心圆为每次有效评分，底部 × 为失败尝试，主阶梯线为迄今历史最优。"
    if best_cut or attempts_cut:
        prog_caption += "（已抽样）"

    bands = _root_band(run.history)
    marks = _guidance_marks(run)
    x_axis_cfg: dict[str, Any] = {"label": "评测次数", "kind": "index"}
    if not sampled_best and not any(a[1] is not None for a in sampled_att):
        x_axis_cfg["range"] = [0, 1]

    progress_data: dict[str, Any] = {
        "x": x_axis_cfg,
        "y": {"label": run.score_key, "direction": run.direction},
        "series": [
            {
                "id": "best",
                "name": "历史最优",
                "role": "primary",
                "draw": "step",
                "points": sampled_best,
                "nodes": sampled_best_nodes,
            }
        ],
        "attempts": sampled_att,
        "attempt_nodes": sampled_att_nodes,
    }
    if milestones:
        progress_data["milestones"] = milestones[-12:]
    if bands:
        progress_data["bands"] = bands
    if marks:
        progress_data["marks"] = marks
    if best_cut or attempts_cut:
        progress_data["sampled"] = True
    return {
        "id": "evo-progress",
        "type": "progress",
        "title": "历史最优演进曲线",
        "overline": "evotrias · 进程",
        "span": 2,
        "height": 320,
        "caption": prog_caption,
        "data": progress_data,
    }


class _Span(NamedTuple):
    min: float
    max: float


def _node_badges(candidate: Mapping[str, Any], run: _Run, outcome: Any) -> list[str]:
    badges: list[str] = []
    if candidate.get("tag") == "user":
        badges.append("user")
    if outcome == "repaired":
        badges.append("修复")
    raw_fit = candidate.get("fitness")
    if _is_number(raw_fit):
        badges.append(f"{_reported(run, float(raw_fit)):.6g}")
    g_info = candidate.get("guidance")
    if isinstance(g_info, Mapping) and g_info.get("id"):
        badges.append(str(g_info["id"]))
    return badges


def _tree_node(candidate: Mapping[str, Any], run: _Run, kept_ids: set[str], span: _Span) -> tuple[dict[str, Any], bool]:
    cid = str(candidate["id"])
    outcome = candidate.get("outcome")
    if outcome in ("success", "repaired"):
        n_state = "done"
    elif outcome == "all_failed":
        n_state = "failed"
    else:
        n_state = "running"

    raw_cf = candidate.get("fitness")
    quality: float | None = None
    if _is_number(raw_cf):
        cf = float(raw_cf)
        if cid == run.best_id:
            quality = 1.0
        elif span.max > span.min:
            quality = round(min(1.0, max(0.0, (cf - span.min) / (span.max - span.min))), 4)
        else:
            quality = 0.85

    insp = [
        str(r)
        for r in candidate.get("refs", [])
        if str(r) in kept_ids and str(r) != candidate.get("parent")
    ]
    parent_ref = candidate.get("parent")
    if parent_ref not in kept_ids:
        parent_ref = None

    node = {
        "id": cid,
        "label": cid,
        "name": _node_name(candidate, run.cands),
        "summary": _node_summary(candidate),
        "gen": int(candidate.get("gen", 0)),
        "lane": str(candidate.get("lane") or cid),
        "parent": parent_ref,
        "order": int(candidate.get("order", 1)),
        "quality": quality,
        "state": n_state,
        "outcome": _candidate_outcome(candidate, n_state),
        "badges": _node_badges(candidate, run, outcome),
        "insp": insp,
        "ref": {"meta": {"cand": cid}},
    }
    if _is_number(raw_cf):
        # What the evaluation reported, not the signed number the method keeps
        reported = candidate.get("raw_score", raw_cf)
        read = float(reported) if _is_number(reported) else float(raw_cf)
        node["metrics"] = _measured(run, {**(candidate.get("metrics") or {}), run.score_key: read})
    return node, bool(insp)


def _lineage_panel(run: _Run) -> dict[str, Any]:
    valid_scores = [float(c["fitness"]) for c in run.ordered if _is_number(c.get("fitness"))]
    span = _Span(min(valid_scores) if valid_scores else 0.0, max(valid_scores) if valid_scores else 1.0)

    cands_for_tree, tree_sampled = _stride_sample(run.ordered, MAX_PLOT_ITEMS)
    kept_ids = {str(c["id"]) for c in cands_for_tree}
    if run.best_id and run.best_id in run.cands and run.best_id not in kept_ids:
        cands_for_tree.append(run.cands[run.best_id])
        kept_ids.add(run.best_id)

    nodes_out: list[dict[str, Any]] = []
    focus_cand_id: str | None = None
    for candidate in cands_for_tree:
        node, has_refs = _tree_node(candidate, run, kept_ids, span)
        nodes_out.append(node)
        if has_refs:
            focus_cand_id = str(node["id"])

    lanes_out = [
        {"id": str(ln["id"]), "label": str(ln.get("label") or ln["id"])}
        for ln in (run.lineage.get("lanes", []) if isinstance(run.lineage, Mapping) else [])
        if isinstance(ln, Mapping) and ln.get("id")
    ]
    lin_caption = "实线为父子演化边，虚线为跨谱系参考；圆半径随质量单调增大，★ 为当前全局最优。"
    if tree_sampled:
        lin_caption += "（已抽样）"
    return {
        "id": "evo-lineage",
        "type": "lineage",
        "title": "多谱系候选演化树",
        "overline": "evotrias · 谱系",
        "span": 2,
        "height": 420,
        "caption": lin_caption,
        "data": {
            "lanes": lanes_out,
            "best": run.best_id if (run.best_id and run.best_id in kept_ids) else None,
            "focus": focus_cand_id,
            "nodes": nodes_out,
            "col_label": "第 {n} 代",
            "sampled": True if tree_sampled else None,
        },
    }


def _guidance_panel(run: _Run) -> dict[str, Any]:
    meta_items: list[dict[str, Any]] = list(run.s.get("meta", {}).get("items", []))
    guidance_rows: list[list[Any]] = []
    for it in meta_items[:MAX_PLOT_ITEMS]:
        if not isinstance(it, Mapping):
            continue
        af = it.get("anchor_fitness")
        bcf = it.get("best_child_fitness")
        guidance_rows.append(
            [
                str(it.get("id") or ""),
                str(it.get("title") or ""),
                str(it.get("strategy_type") or ""),
                f"{int(it.get('used', 0))}/{int(it.get('max_uses', 1))}",
                round(_reported(run, float(af)), 6) if _is_number(af) else None,
                round(_reported(run, float(bcf)), 6) if _is_number(bcf) else None,
                str(it.get("outcome") or "pending"),
            ]
        )
    return {
        "id": "evo-guidance",
        "type": "table",
        "title": "平台期元指导追踪",
        "overline": "evotrias · 元指导",
        "span": 1,
        "data": {
            "columns": ["编号", "策略标题", "维度", "使用", "锚点分", "子代最优", "结局"],
            "rows": guidance_rows,
        },
    }


def _notes_panel(run: _Run) -> dict[str, Any]:
    note_items: list[dict[str, Any]] = list(run.s.get("notes", {}).get("items", []))
    if not note_items:
        notes_md = "暂无已沉淀的经验 Notes。当候选产生新最优、显著增益、显著退步、调试修复或耗尽失败时将自动触发蒸馏。"
    else:
        pos_n = sum(1 for n in note_items if n.get("category") == "positive")
        neg_n = sum(1 for n in note_items if n.get("category") == "negative")
        err_n = sum(1 for n in note_items if n.get("category") == "error")
        md_lines = [
            f"共沉淀 **{len(note_items)}** 条经验（正向增益 `{pos_n}` · 退步警示 `{neg_n}` · 故障防呆 `{err_n}`）：",
            "",
        ]
        for n in note_items[-6:]:
            cat_tag = {"positive": "正向", "negative": "退步", "error": "防呆"}.get(
                str(n.get("category")), "经验"
            )
            md_lines.append(
                f"- **[{cat_tag}] {n.get('title', '')}** (`{n.get('cand_id', '')}`): {n.get('actionable_guidance', '')}"
            )
        notes_md = "\n".join(md_lines)
    return {
        "id": "evo-notes",
        "type": "markdown",
        "title": "经验蒸馏知识库",
        "overline": "evotrias · Notes",
        "span": 1,
        "data": {"text": notes_md},
    }


def _attempts_panel(run: _Run) -> dict[str, Any]:
    scored_cands = [c for c in run.ordered if _is_number(c.get("fitness"))]
    unscored_cands = [c for c in run.ordered if not _is_number(c.get("fitness"))]
    scored_cands.sort(key=lambda c: float(c["fitness"]), reverse=True)
    ranked_cands, att_sampled = _stride_sample(scored_cands + unscored_cands, MAX_PLOT_ITEMS)

    attempt_rows: list[list[Any]] = []
    attempt_row_nodes: list[str] = []
    for c in ranked_cands:
        cf = c.get("fitness")
        pf = c.get("parent_fitness")
        cf_num = round(_reported(run, float(cf)), 6) if _is_number(cf) else None
        delta_str = f"{(cf_num - _reported(run, float(pf))):+.4f}" if (cf_num is not None and _is_number(pf)) else None
        status_label = str(c.get("outcome") or c.get("stage") or "running")
        if c.get("tag") == "user":
            status_label = f"{status_label} (user)"
        attempt_row_nodes.append(str(c["id"]))
        attempt_rows.append(
            [
                str(c["id"]),
                str(c.get("lane") or c["id"]),
                str(c["parent"]) if c.get("parent") else "—",
                int(c.get("gen", 0)),
                f"{int(c.get('attempt', 1))}/{int(c.get('max_attempts', 1))}",
                cf_num,
                delta_str,
                status_label,
            ]
        )

    att_caption = "按有效评分降序排列；前两名自动标记优胜徽标。"
    if att_sampled:
        att_caption += "（已抽样）"
    return {
        "id": "evo-attempts",
        "type": "table",
        "title": "候选尝试与评分榜",
        "overline": "evotrias · 尝试表",
        "span": 2,
        "caption": att_caption,
        "data": {
            "columns": ["候选", "谱系", "父代", "代数", "尝试", "评分", "较父代增量", "状态"],
            "rows": attempt_rows,
            "row_nodes": attempt_row_nodes,
            "highlight": 5,
            "delta": 6,
            "direction_col": 5,
            "direction": run.direction,
        },
    }


def panels(s: dict[str, Any]) -> list[dict[str, Any]]:
    """Build all 6 canonical EvoTrias Web panels conforming strictly to ``panel-contract.md`` §8."""
    run = _read_run(s)
    return [
        _stats_panel(run),
        _progress_panel(run),
        _lineage_panel(run),
        _guidance_panel(run),
        _notes_panel(run),
        _attempts_panel(run),
    ]
