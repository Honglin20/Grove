"""Multi-lineage candidate DAG, root barrier accounting, 5-trigger Note requests, and 6-panel publisher."""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from typing import Any, NamedTuple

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
        if _is_number(raw_pf):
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
                "detail": (
                    f"候选 {cid} 在第 {cand.get('attempt')} 次尝试成功修复故障（原错误：{err_trace}）"
                    f"，最终评分 {fit}。"
                ),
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

    if _is_number(parent_fit):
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


def summary(s: dict[str, Any]) -> str:
    """Produce deterministic one-line run completion summary."""
    lin = s.get("lineage", {})
    cands = list(lin.get("cands", {}).values()) if isinstance(lin, Mapping) else []
    succ = sum(1 for c in cands if isinstance(c, Mapping) and c.get("outcome") in ("success", "repaired"))
    repaired = sum(1 for c in cands if isinstance(c, Mapping) and c.get("outcome") == "repaired")
    failed = sum(1 for c in cands if isinstance(c, Mapping) and c.get("outcome") == "all_failed")
    best_id = lin.get("best_id") if isinstance(lin, Mapping) else None
    best_fit = s.get("best_fitness")
    best_str = f"{float(best_fit):.6g} ({best_id})" if isinstance(best_fit, (int, float)) else "无有效候选"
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
        idx = round(i * step)
        if idx not in seen:
            seen.add(idx)
            indices.append(idx)
    if (n - 1) not in seen:
        indices.append(n - 1)
    return [items[i] for i in indices], True


def _candidate_outcome(candidate: Mapping[str, Any], state: str) -> str | None:
    """What the method made of a finished candidate: it became the anchor, it improved on its parent, or it did not.

    The tree colours a node by it (``docs/web/panel-contract.md`` §4, ``outcome``). ``None`` for a candidate that
    is not finished, or that recorded no fitness to compare.
    """
    if state != "done":
        return None
    if candidate.get("achieved_new_best"):
        return "accepted"
    fitness, parent_fitness = candidate.get("fitness"), candidate.get("parent_fitness")
    if isinstance(fitness, (int, float)) and isinstance(parent_fitness, (int, float)):
        return "accepted" if float(fitness) > float(parent_fitness) else "rejected"
    return None


def _is_number(value: Any) -> bool:
    """A number to compute with. ``bool`` is not one, though Python counts it an ``int``."""
    return isinstance(value, (int, float)) and not isinstance(value, bool)


class _Run(NamedTuple):
    """What the six panels of a run are built from, read once."""

    s: dict[str, Any]
    lineage: Any
    cands: dict[str, dict[str, Any]]
    ordered: list[dict[str, Any]]
    history: list[dict[str, Any]]
    best_id: Any
    best_fit: float | None
    completed: int
    minted: int
    budget: int
    inflight: int
    barrier: bool
    succeeded: int
    repaired: int
    failed: int


def _read_run(s: dict[str, Any]) -> _Run:
    """The candidates in the order the method recorded them, the best so far, and the counts of the stats panel."""
    lin = s.get("lineage", {})
    cands: dict[str, dict[str, Any]] = lin.get("cands", {}) if isinstance(lin, Mapping) else {}
    order_ids: list[str] = list(lin.get("order", [])) if isinstance(lin, Mapping) else list(cands.keys())
    ordered = [cands[cid] for cid in order_ids if cid in cands]

    best_id = lin.get("best_id") if isinstance(lin, Mapping) else None
    raw_best = s.get("best_fitness") if s.get("best_fitness") is not None else lin.get("best_fitness")
    best_fit = float(raw_best) if _is_number(raw_best) else None

    completed = int(s.get("completed", 0))
    minted = int(s.get("minted", 0))
    budget = int(s.get("max_total_tasks", 0))
    root_target = int(s.get("lineage_root_number", 0))
    inflight = in_flight(s)
    barrier = root_barrier(s, root_target) if root_target > 0 else False

    succeeded = sum(1 for c in ordered if c.get("outcome") in ("success", "repaired"))
    repaired = sum(1 for c in ordered if c.get("outcome") == "repaired")
    failed = sum(1 for c in ordered if c.get("outcome") == "all_failed")
    history: list[dict[str, Any]] = list(lin.get("history", [])) if isinstance(lin, Mapping) else []

    return _Run(
        s=s,
        lineage=lin,
        cands=cands,
        ordered=ordered,
        history=history,
        best_id=best_id,
        best_fit=best_fit,
        completed=completed,
        minted=minted,
        budget=budget,
        inflight=inflight,
        barrier=barrier,
        succeeded=succeeded,
        repaired=repaired,
        failed=failed,
    )


def _stats_panel(run: _Run) -> dict[str, Any]:
    # 1. evo-stats (with pin: True on current best and candidate progress)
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
                    "value": round(run.best_fit, 6) if run.best_fit is not None else "—",
                    "caption": "当前最优",
                    "compare": f"最优候选 {run.best_id}" if run.best_id else "等待首个有效评分",
                    "pin": True,
                },
                {
                    "id": "candidate_progress",
                    "value": f"{run.completed}/{run.budget}" if run.budget > 0 else str(run.completed),
                    "caption": "候选进度",
                    "compare": f"已铸造 {run.minted} 个候选",
                    "pin": True,
                },
                {
                    "id": "in_flight",
                    "value": run.inflight,
                    "caption": "在飞候选",
                    "compare": "根屏障同步等待中" if run.barrier else "异步滚动补位中",
                },
                {
                    "id": "succeeded",
                    "value": run.succeeded,
                    "caption": "成功候选",
                    "compare": f"含调试修复 {run.repaired} 个",
                },
                {
                    "id": "all_failed",
                    "value": run.failed,
                    "caption": "全败候选",
                    "compare": f"累计评测 {len(run.history)} 次",
                },
            ]
        },
    }


def _best_points(history: list[dict[str, Any]]) -> list[list[float | int]]:
    """The best score so far at every evaluation that had one: the steps of the curve."""
    best_pts: list[list[float | int]] = []
    running_best: float | None = None
    last_valid_idx: int | None = None
    for h in history:
        h_idx = int(h["idx"])
        h_fit = h.get("fitness")
        if _is_number(h_fit):
            fv = float(h_fit)
            last_valid_idx = h_idx
            if running_best is None or fv > running_best:
                running_best = fv
                best_pts.append([h_idx, round(running_best, 6)])

    if running_best is not None and last_valid_idx is not None and best_pts and best_pts[-1][0] < last_valid_idx:
        best_pts.append([last_valid_idx, round(running_best, 6)])

    return best_pts


def _attempt_points(history: list[dict[str, Any]]) -> list[list[float | int | None]]:
    """Every evaluation as it scored, ``None`` for a failed one: the hollow circles and the crosses."""
    return [
        [
            int(h["idx"]),
            round(float(h["fitness"]), 6)
            if _is_number(h.get("fitness"))
            else None,
        ]
        for h in history
    ]


def _root_band(history: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The shaded span of the evaluations that belonged to the root phase."""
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
    return bands


def _guidance_marks(history: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Where a person stepped in and where a guidance was used, keeping the last 24."""
    marks: list[dict[str, Any]] = []
    for h in history:
        h_fit = h.get("fitness")
        if not _is_number(h_fit):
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
    return marks


def _progress_panel(run: _Run) -> dict[str, Any]:
    # 2. evo-progress (running best step curve + attempt rings / null fail markers + root band + marks)
    sampled_best, best_cut = _stride_sample(_best_points(run.history), 800)
    sampled_att, attempts_cut = _stride_sample(_attempt_points(run.history), 1000)
    prog_caption = "空心圆为每次有效评分，底部 × 为失败尝试，主阶梯线为迄今历史最优。"
    if best_cut or attempts_cut:
        prog_caption += "（已抽样）"

    bands = _root_band(run.history)
    marks = _guidance_marks(run.history)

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
    if best_cut or attempts_cut:
        progress_data["sampled"] = True  # the page says it in the legend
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
    """The lowest and the highest score among the candidates; a node's quality is measured between them."""

    min: float
    max: float


def _node_badges(candidate: Mapping[str, Any], outcome: Any) -> list[str]:
    """What the node shows next to its name: set by a person, repaired, its score, the guidance it followed."""
    badges: list[str] = []
    if candidate.get("tag") == "user":
        badges.append("user")
    if outcome == "repaired":
        badges.append("修复")
    raw_fit = candidate.get("fitness")
    if _is_number(raw_fit):
        badges.append(f"{float(raw_fit):.6g}")
    g_info = candidate.get("guidance")
    if isinstance(g_info, Mapping) and g_info.get("id"):
        badges.append(str(g_info["id"]))
    return badges


def _tree_node(candidate: Mapping[str, Any], run: _Run, kept_ids: set[str], span: _Span) -> tuple[dict[str, Any], bool]:
    """One node of the tree, and whether it refers to other nodes that the tree keeps (the last such is the focus)."""
    cid = str(candidate["id"])
    outcome = candidate.get("outcome")
    if outcome in ("success", "repaired"):
        n_state = "done"
    elif outcome == "all_failed":
        n_state = "failed"
    else:
        n_state = "running"

    n_outcome = _candidate_outcome(candidate, n_state)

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
        "outcome": n_outcome,
        "badges": _node_badges(candidate, outcome),
        "insp": insp,
        "ref": {"meta": {"cand": cid}},
    }
    return node, bool(insp)


def _lineage_panel(run: _Run) -> dict[str, Any]:
    # 3. evo-lineage (multi-lane DAG with normalized quality in [0, 1], user badges, insp, ref)
    valid_scores = [
        float(c["fitness"])
        for c in run.ordered
        if _is_number(c.get("fitness"))
    ]
    min_sc = min(valid_scores) if valid_scores else 0.0
    max_sc = max(valid_scores) if valid_scores else 1.0
    span = _Span(min_sc, max_sc)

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
            "col_label": "第 {n} 代",  # a column is a generation
            "sampled": True if tree_sampled else None,
        },
    }


def _guidance_panel(run: _Run) -> dict[str, Any]:
    # 4. evo-guidance (table tracking meta-guidance usage and outcomes)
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
                round(float(af), 6) if _is_number(af) else None,
                round(float(bcf), 6) if _is_number(bcf) else None,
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
    # 5. evo-notes (markdown overview of distilled knowledge)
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
    # 6. evo-attempts (candidate leaderboard & attempt table)
    scored_cands = [c for c in run.ordered if _is_number(c.get("fitness"))]
    unscored_cands = [c for c in run.ordered if not _is_number(c.get("fitness"))]
    scored_cands.sort(key=lambda c: float(c["fitness"]), reverse=True)
    ranked_cands, att_sampled = _stride_sample(scored_cands + unscored_cands, MAX_PLOT_ITEMS)

    attempt_rows: list[list[Any]] = []
    for c in ranked_cands:
        cf = c.get("fitness")
        pf = c.get("parent_fitness")
        cf_num = round(float(cf), 6) if _is_number(cf) else None
        delta_str: str | None = None
        if cf_num is not None and _is_number(pf):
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
            "highlight": 5,
            "delta": 6,
            "direction_col": 5,
            "direction": "max",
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
