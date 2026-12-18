"""Multi-lineage candidate DAG, root barrier accounting, 5-trigger Note requests, and 6-panel publisher."""

from __future__ import annotations

import math
from typing import Any, Mapping, Sequence

WARMUP_DELTA_COUNT = 4
MAX_DELTA_HISTORY = 64
MAX_PLOT_ITEMS = 1800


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
        lin["lanes"].append(
            {
                "id": cid,
                "label": f"谱系 {lane_num}",
                "direction": direction or "自由探索",
            }
        )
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
            lin["lanes"].append(
                {
                    "id": cid,
                    "label": "谱系 1",
                    "direction": direction or "自由探索",
                }
            )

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


def _clip_text(text: object, limit: int) -> str:
    clean = " ".join(str(text or "").split())
    return clean if len(clean) <= limit else f"{clean[: limit - 1]}…"


def _node_name(cand: Mapping[str, Any], cands: Mapping[str, Any] | None = None) -> str:
    """What the candidate was minted for, as the panels call it.

    In order: the user's note it answers; the meta-guidance it carries out; the direction a root opens a lineage
    on; and for a variant of a parent, whether it borrows from other lineages, and which generation it is.
    """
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


def roots(s: dict[str, Any]) -> int:
    """Return total number of minted root candidates."""
    cands = s.get("lineage", {}).get("cands", {})
    return sum(1 for c in cands.values() if isinstance(c, Mapping) and c.get("root") is True)


def in_root_phase(s: dict[str, Any], lineage_root_number: int) -> bool:
    """Return True while fewer than ``lineage_root_number`` root candidates have been minted."""
    return roots(s) < int(lineage_root_number)


def root_barrier(s: dict[str, Any], lineage_root_number: int) -> bool:
    """Return True once all root candidates are minted and at least one root is still in-flight.

    While ``root_barrier`` is True, ``refill()`` MUST NOT mint evolutionary candidates.
    Both succeeded and failed (``all_failed``) roots count toward clearing the barrier.
    """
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
    cands = s.get("lineage", {}).get("cands", {})
    cand = cands.get(cand_id)
    if not isinstance(cand, Mapping):
        return None
    tid = cand.get("last_code_task")
    return str(tid) if isinstance(tid, str) and tid.strip() else None


def _clean_json_tree(val: Any) -> Any:
    """Recursively convert frozen Mapping / Sequence trees to plain JSON dicts/lists, dropping non-finite floats."""
    if val is None or isinstance(val, (bool, int, str)):
        return val
    if isinstance(val, float):
        return val if math.isfinite(val) else None
    if isinstance(val, Mapping):
        out: dict[str, Any] = {}
        for k, sub in val.items():
            if isinstance(sub, float) and not math.isfinite(sub):
                continue
            out[str(k)] = _clean_json_tree(sub)
        return out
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
    if isinstance(state_best, (int, float)) and not isinstance(state_best, bool):
        if prev_best is None or float(state_best) > float(prev_best):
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
    if len(ordered) % 2 == 1:
        return ordered[mid]
    return 0.5 * (ordered[mid - 1] + ordered[mid])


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
        if isinstance(raw_pf, (int, float)) and not isinstance(raw_pf, bool):
            parent_fit = float(raw_pf)

    reqs: list[dict[str, Any]] = []

    # Trigger (v): all_failed exhaustion
    if outcome == "all_failed":
        errs = [
            f"#{a.get('attempt')}: {a.get('error')}"
            for a in cand.get("attempts_log", [])
            if isinstance(a, Mapping) and a.get("error")
        ]
        detail = f"候选 {cid} 耗尽 {cand.get('max_attempts')} 次尝试均失败（{'；'.join(errs[-3:])}）。"
        reqs.append(
            {
                "cand_id": cid,
                "lane": lane,
                "parent": parent_id,
                "trigger": "all_failed",
                "category": "error",
                "fitness": None,
                "parent_fitness": parent_fit,
                "detail": detail,
            }
        )
        return reqs

    # Trigger (iii): repaired candidate (succeeded on attempt > 1)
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
                "detail": f"候选 {cid} 在第 {cand.get('attempt')} 次尝试成功修复故障（原错误：{err_trace}），最终评分 {fit}。",
            }
        )

    if fit is None:
        return reqs

    fval = float(fit)
    pos_hist: list[float] = lin.setdefault("pos_deltas", [])
    neg_hist: list[float] = lin.setdefault("neg_deltas", [])
    already_recorded = bool(cand.get("deltas_recorded", False))

    # Trigger (i): new_best global breakthrough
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

    if isinstance(parent_fit, (int, float)) and not isinstance(parent_fit, bool):
        pf_val = float(parent_fit)
        delta = fval - pf_val

        # Trigger (ii): positive improvement over parent (warmup or >= median positive delta)
        if delta > 1e-12:
            qualifies_pos = len(pos_hist) < WARMUP_DELTA_COUNT or delta >= _median_threshold(pos_hist)
            if not already_recorded:
                pos_hist.append(delta)
                if len(pos_hist) > MAX_DELTA_HISTORY:
                    del pos_hist[: len(pos_hist) - MAX_DELTA_HISTORY]
                cand["deltas_recorded"] = True
            if qualifies_pos and not hit_new_best:
                reqs.append(
                    {
                        "cand_id": cid,
                        "lane": lane,
                        "parent": parent_id,
                        "trigger": "improvement",
                        "category": "positive",
                        "fitness": fval,
                        "parent_fitness": pf_val,
                        "detail": f"候选 {cid} 较父代 {parent_id} ({pf_val:.6g}) 提升 +{delta:.6g} 至 {fval:.6g}。",
                    }
                )

        # Trigger (iv): significant regression vs parent (warmup or >= median negative drop)
        elif delta < -1e-12:
            drop_mag = -delta
            qualifies_neg = len(neg_hist) < WARMUP_DELTA_COUNT or drop_mag >= _median_threshold(neg_hist)
            if not already_recorded:
                neg_hist.append(drop_mag)
                if len(neg_hist) > MAX_DELTA_HISTORY:
                    del neg_hist[: len(neg_hist) - MAX_DELTA_HISTORY]
                cand["deltas_recorded"] = True
            if qualifies_neg:
                reqs.append(
                    {
                        "cand_id": cid,
                        "lane": lane,
                        "parent": parent_id,
                        "trigger": "regression",
                        "category": "negative",
                        "fitness": fval,
                        "parent_fitness": pf_val,
                        "detail": f"候选 {cid} 较父代 {parent_id} ({pf_val:.6g}) 退步 -{drop_mag:.6g} 至 {fval:.6g}。",
                    }
                )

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
    best_fit = s.get("best_fitness")
    best_tid = best_task_id(s)
    tid_suffix = f", task={best_tid}" if best_tid else ""
    best_str = f"{float(best_fit):.6g} ({best_id}{tid_suffix})" if isinstance(best_fit, (int, float)) else "无有效候选"
    notes_cnt = len(s.get("notes", {}).get("items", []))
    meta_cnt = len(s.get("meta", {}).get("items", []))
    return (
        f"EvoTrias 完成 {s.get('completed', 0)} 个候选（有效 {succ}，含修复 {repaired}，全败 {failed}）；"
        f"历史最优 {best_str}；沉淀 Notes {notes_cnt} 条，元指导 {meta_cnt} 条。"
    )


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
        idx = int(round(i * step))
        if idx not in seen:
            seen.add(idx)
            indices.append(idx)
    if (n - 1) not in seen:
        indices.append(n - 1)
    return [items[i] for i in indices], True


def panels(s: dict[str, Any]) -> list[dict[str, Any]]:
    """Build all 6 canonical EvoTrias Web panels conforming strictly to ``panel-contract.md`` §8."""
    lin = s.get("lineage", {})
    cands_map: dict[str, dict[str, Any]] = lin.get("cands", {}) if isinstance(lin, Mapping) else {}
    order_ids: list[str] = list(lin.get("order", [])) if isinstance(lin, Mapping) else list(cands_map.keys())
    ordered_cands = [cands_map[cid] for cid in order_ids if cid in cands_map]

    best_id = lin.get("best_id") if isinstance(lin, Mapping) else None
    raw_best = s.get("best_fitness") if s.get("best_fitness") is not None else lin.get("best_fitness")
    best_fit = float(raw_best) if isinstance(raw_best, (int, float)) and not isinstance(raw_best, bool) else None

    completed = int(s.get("completed", 0))
    minted = int(s.get("minted", 0))
    budget = int(s.get("max_total_tasks", 0))
    root_target = int(s.get("lineage_root_number", 0))
    inflight_cnt = in_flight(s)
    barrier_on = root_barrier(s, root_target) if root_target > 0 else False

    succ_cnt = sum(1 for c in ordered_cands if c.get("outcome") in ("success", "repaired"))
    rep_cnt = sum(1 for c in ordered_cands if c.get("outcome") == "repaired")
    fail_cnt = sum(1 for c in ordered_cands if c.get("outcome") == "all_failed")
    history: list[dict[str, Any]] = list(lin.get("history", [])) if isinstance(lin, Mapping) else []

    # 1. evo-stats (with pin: True on current best and candidate progress)
    stats_panel: dict[str, Any] = {
        "id": "evo-stats",
        "type": "stats",
        "title": "演化核心指标",
        "overline": "evotrias · 概览",
        "span": 2,
        "data": {
            "items": [
                {
                    "id": "best_fitness",
                    "value": round(best_fit, 6) if best_fit is not None else "—",
                    "caption": "当前最优",
                    "compare": f"最优候选 {best_id}" if best_id else "等待首个有效评分",
                    "pin": True,
                },
                {
                    "id": "candidate_progress",
                    "value": f"{completed}/{budget}" if budget > 0 else str(completed),
                    "caption": "候选进度",
                    "compare": f"已铸造 {minted} 个候选",
                    "pin": True,
                },
                {
                    "id": "in_flight",
                    "value": inflight_cnt,
                    "caption": "在飞候选",
                    "compare": "根屏障同步等待中" if barrier_on else "异步滚动补位中",
                },
                {
                    "id": "succeeded",
                    "value": succ_cnt,
                    "caption": "成功候选",
                    "compare": f"含调试修复 {rep_cnt} 个",
                },
                {
                    "id": "all_failed",
                    "value": fail_cnt,
                    "caption": "全败候选",
                    "compare": f"累计评测 {len(history)} 次",
                },
            ]
        },
    }

    # 2. evo-progress (running best step curve + attempt rings / null fail markers + root band + marks)
    best_pts: list[list[float | int]] = []
    running_best: float | None = None
    last_valid_idx: int | None = None
    for h in history:
        h_idx = int(h["idx"])
        h_fit = h.get("fitness")
        if isinstance(h_fit, (int, float)) and not isinstance(h_fit, bool):
            fv = float(h_fit)
            last_valid_idx = h_idx
            if running_best is None or fv > running_best:
                running_best = fv
                best_pts.append([h_idx, round(running_best, 6)])

    if running_best is not None and last_valid_idx is not None and best_pts and best_pts[-1][0] < last_valid_idx:
        best_pts.append([last_valid_idx, round(running_best, 6)])

    raw_attempts: list[list[float | int | None]] = [
        [
            int(h["idx"]),
            round(float(h["fitness"]), 6)
            if isinstance(h.get("fitness"), (int, float)) and not isinstance(h.get("fitness"), bool)
            else None,
        ]
        for h in history
    ]

    sampled_best, s_b = _stride_sample(best_pts, 800)
    sampled_att, s_a = _stride_sample(raw_attempts, 1000)
    prog_caption = "空心圆为每次有效评分，底部 × 为失败尝试，主阶梯线为迄今历史最优。"
    if s_b or s_a:
        prog_caption += "（已抽样）"

    root_eval_xs = [int(h["idx"]) for h in history if h.get("root")]
    bands: list[dict[str, Any]] = []
    if root_eval_xs:
        bands.append(
            {
                "from": 0.5,
                "to": float(max(root_eval_xs)) + 0.5,
                "label": "根阶段",
                "role": "lilac",
            }
        )

    marks: list[dict[str, Any]] = []
    for h in history:
        h_fit = h.get("fitness")
        if not isinstance(h_fit, (int, float)) or isinstance(h_fit, bool):
            continue
        if h.get("tag") == "user":
            marks.append(
                {
                    "x": int(h["idx"]),
                    "y": round(float(h_fit), 6),
                    "label": "人工",
                    "role": "amber",
                }
            )
        elif h.get("guidance_id"):
            marks.append(
                {
                    "x": int(h["idx"]),
                    "y": round(float(h_fit), 6),
                    "label": str(h["guidance_id"]),
                    "role": "good",
                }
            )
    if len(marks) > 24:
        marks = marks[-24:]

    x_axis_cfg: dict[str, Any] = {"label": "评测次数", "kind": "index"}
    if not sampled_best and not any(a[1] is not None for a in sampled_att):
        x_axis_cfg["range"] = [0, 1]

    progress_data: dict[str, Any] = {
        "x": x_axis_cfg,
        "y": {"label": "fitness", "direction": "max"},
        "series": [
            {
                "id": "best",
                "name": "历史最优",
                "role": "primary",
                "draw": "step",
                "points": sampled_best,
            }
        ],
        "attempts": sampled_att,
    }
    if bands:
        progress_data["bands"] = bands
    if marks:
        progress_data["marks"] = marks

    progress_panel: dict[str, Any] = {
        "id": "evo-progress",
        "type": "progress",
        "title": "历史最优演进曲线",
        "overline": "evotrias · 进程",
        "span": 2,
        "height": 320,
        "caption": prog_caption,
        "data": progress_data,
    }

    # 3. evo-lineage (multi-lane DAG with normalized quality in [0, 1], user badges, insp, ref)
    valid_scores = [
        float(c["fitness"])
        for c in ordered_cands
        if isinstance(c.get("fitness"), (int, float)) and not isinstance(c.get("fitness"), bool)
    ]
    min_sc = min(valid_scores) if valid_scores else 0.0
    max_sc = max(valid_scores) if valid_scores else 1.0

    cands_for_tree, tree_sampled = _stride_sample(ordered_cands, MAX_PLOT_ITEMS)
    kept_ids = {str(c["id"]) for c in cands_for_tree}
    if best_id and best_id in cands_map and best_id not in kept_ids:
        cands_for_tree.append(cands_map[best_id])
        kept_ids.add(best_id)

    nodes_out: list[dict[str, Any]] = []
    focus_cand_id: str | None = None
    for c in cands_for_tree:
        cid = str(c["id"])
        outcome = c.get("outcome")
        if outcome in ("success", "repaired"):
            n_state = "done"
        elif outcome == "all_failed":
            n_state = "failed"
        else:
            n_state = "running"

        raw_cf = c.get("fitness")
        quality: float | None = None
        if isinstance(raw_cf, (int, float)) and not isinstance(raw_cf, bool):
            cf = float(raw_cf)
            if cid == best_id:
                quality = 1.0
            elif max_sc > min_sc:
                quality = round(min(1.0, max(0.0, (cf - min_sc) / (max_sc - min_sc))), 4)
            else:
                quality = 0.85

        badges: list[str] = []
        if c.get("tag") == "user":
            badges.append("user")
        if outcome == "repaired":
            badges.append("修复")
        raw_fit = c.get("fitness")
        if isinstance(raw_fit, (int, float)) and not isinstance(raw_fit, bool):
            badges.append(f"{float(raw_fit):.6g}")
        g_info = c.get("guidance")
        if isinstance(g_info, Mapping) and g_info.get("id"):
            badges.append(str(g_info["id"]))

        insp = [
            str(r)
            for r in c.get("refs", [])
            if str(r) in kept_ids and str(r) != c.get("parent")
        ]
        if insp:
            focus_cand_id = cid

        parent_ref = c.get("parent")
        if parent_ref not in kept_ids:
            parent_ref = None

        nodes_out.append(
            {
                "id": cid,
                "label": cid,
                "name": _node_name(c, cands_map),
                "summary": _node_summary(c),
                "gen": int(c.get("gen", 0)),
                "lane": str(c.get("lane") or cid),
                "parent": parent_ref,
                "order": int(c.get("order", 1)),
                "quality": quality,
                "state": n_state,
                "badges": badges,
                "insp": insp,
                "ref": {"meta": {"cand": cid}},
            }
        )

    lanes_out = [
        {"id": str(ln["id"]), "label": str(ln.get("label") or ln["id"])}
        for ln in (lin.get("lanes", []) if isinstance(lin, Mapping) else [])
        if isinstance(ln, Mapping) and ln.get("id")
    ]
    lin_caption = "实线为父子演化边，虚线为跨谱系参考；圆半径随质量单调增大，★ 为当前全局最优。"
    if tree_sampled:
        lin_caption += "（已抽样）"

    lineage_panel: dict[str, Any] = {
        "id": "evo-lineage",
        "type": "lineage",
        "title": "多谱系候选演化树",
        "overline": "evotrias · 谱系",
        "span": 2,
        "height": 420,
        "caption": lin_caption,
        "data": {
            "lanes": lanes_out,
            "best": best_id if (best_id and best_id in kept_ids) else None,
            "focus": focus_cand_id,
            "nodes": nodes_out,
        },
    }

    # 4. evo-guidance (table tracking meta-guidance usage and outcomes)
    meta_items: list[dict[str, Any]] = list(s.get("meta", {}).get("items", []))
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
                round(float(af), 6) if isinstance(af, (int, float)) and not isinstance(af, bool) else None,
                round(float(bcf), 6) if isinstance(bcf, (int, float)) and not isinstance(bcf, bool) else None,
                str(it.get("outcome") or "pending"),
            ]
        )

    guidance_panel: dict[str, Any] = {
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

    # 5. evo-notes (markdown overview of distilled knowledge)
    note_items: list[dict[str, Any]] = list(s.get("notes", {}).get("items", []))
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

    notes_panel: dict[str, Any] = {
        "id": "evo-notes",
        "type": "markdown",
        "title": "经验蒸馏知识库",
        "overline": "evotrias · Notes",
        "span": 1,
        "data": {"text": notes_md},
    }

    # 6. evo-attempts (candidate leaderboard & attempt table)
    scored_cands = [
        c for c in ordered_cands if isinstance(c.get("fitness"), (int, float)) and not isinstance(c.get("fitness"), bool)
    ]
    unscored_cands = [
        c for c in ordered_cands if not (isinstance(c.get("fitness"), (int, float)) and not isinstance(c.get("fitness"), bool))
    ]
    scored_cands.sort(key=lambda c: float(c["fitness"]), reverse=True)
    ranked_cands, att_sampled = _stride_sample(scored_cands + unscored_cands, MAX_PLOT_ITEMS)

    attempt_rows: list[list[Any]] = []
    for c in ranked_cands:
        cf = c.get("fitness")
        pf = c.get("parent_fitness")
        cf_num = round(float(cf), 6) if isinstance(cf, (int, float)) and not isinstance(cf, bool) else None
        delta_str: str | None = None
        if cf_num is not None and isinstance(pf, (int, float)) and not isinstance(pf, bool):
            diff = float(cf) - float(pf)
            delta_str = f"{diff:+.4f}"

        status_label = str(c.get("outcome") or c.get("stage") or "running")
        if c.get("tag") == "user":
            status_label = f"{status_label} (user)"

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

    attempts_panel: dict[str, Any] = {
        "id": "evo-attempts",
        "type": "table",
        "title": "候选尝试与评分榜",
        "overline": "evotrias · 尝试表",
        "span": 2,
        "caption": att_caption,
        "data": {
            "columns": ["候选", "谱系", "父代", "代数", "尝试", "评分", "较父代增量", "状态"],
            "rows": attempt_rows,
            "highlight": 5,
            "delta": 6,
            "direction_col": 5,
            "direction": "max",
        },
    }

    return [
        stats_panel,
        progress_panel,
        lineage_panel,
        guidance_panel,
        notes_panel,
        attempts_panel,
    ]
