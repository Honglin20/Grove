"""Shared state schema, metric comparisons, Pareto fronts, and domain mutators for Quest."""

from __future__ import annotations

import math
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import Any

from grove.api import resolve_metric, thaw_json_value, unpack_evaluation_output

PARADIGMS: frozenset[str] = frozenset({"baseline", "whitebox", "greybox", "blackbox", "synthesis"})
START_MODES: frozenset[str] = frozenset({"reference", "blank", "deepen", "synthesis"})
QUESTION_OUTCOMES: frozenset[str] = frozenset({"pending", "tested", "pivoted_before_test", "infra_blocked"})


def is_finite_num(val: Any) -> bool:
    return not isinstance(val, bool) and isinstance(val, (int, float)) and math.isfinite(float(val))


def norm_paradigm(raw: Any, *, default: str = "whitebox") -> str:
    val = str(raw or "").strip().lower()
    return val if val in PARADIGMS and val != "baseline" else default


def norm_start_mode(raw: Any, *, default: str = "reference") -> str:
    val = str(raw or "").strip().lower()
    return val if val in START_MODES else default


def _target_from_inputs(inputs: Mapping[str, Any]) -> float | None:
    raw = inputs.get("target_metric")
    return float(raw) if is_finite_num(raw) and float(raw) != 0.0 else None


def is_better(val: float | None, ref: float | None, direction: str) -> bool:
    if not is_finite_num(val) or not is_finite_num(ref):
        return False
    return float(val) > float(ref) if direction == "max" else float(val) < float(ref)  # type: ignore[arg-type]


def is_better_or_eq(val: float | None, ref: float | None, direction: str) -> bool:
    if not is_finite_num(val) or not is_finite_num(ref):
        return False
    return float(val) >= float(ref) if direction == "max" else float(val) <= float(ref)  # type: ignore[arg-type]


def target_reached(val: float | None, target: float | None, direction: str) -> bool:
    return is_better_or_eq(val, target, direction) if (is_finite_num(val) and is_finite_num(target)) else False


def compute_gains(val: float | None, base: float | None, direction: str) -> tuple[float | None, float | None]:
    if not is_finite_num(val) or not is_finite_num(base):
        return None, None
    v, b = float(val), float(base)  # type: ignore[arg-type]
    if v == b:
        return 0.0, 0.0
    gain_pct = round(((v - b) if direction == "max" else (b - v)) / abs(b) * 100.0, 4) if abs(b) > 1e-12 else None
    if v > 0.0 and b > 0.0:
        return gain_pct, round(10.0 * math.log10((v / b) if direction == "max" else (b / v)), 4)
    if v < 0.0 and b < 0.0:
        return gain_pct, round((v - b) if direction == "max" else (b - v), 4)
    return gain_pct, None


def make_candidate(
    cid: str,
    *,
    parent: str | None = None,
    sources: Sequence[str] = (),
    paradigm: str = "whitebox",
    start_mode: str = "reference",
    branch: str = "main",
    gen: int = 0,
    title: str = "",
    assigned_question: str = "",
    assigned_question_id: str = "",
    hypothesis: str = "",
    status: str = "pending",
) -> dict[str, Any]:
    return {
        "id": cid,
        "parent": parent,
        "sources": [str(s) for s in sources if str(s).strip()],
        "paradigm": paradigm,
        "start_mode": start_mode,
        "branch": branch,
        "gen": int(gen),
        "title": title,
        "assigned_question": assigned_question,
        "assigned_question_id": assigned_question_id,
        "question_outcome": "pending",
        "pivoted": False,
        "pivot_reason": "",
        "hypothesis": hypothesis,
        "status": status,
        "code_task": None,
        "explorer_task": None,
        "eval_task": None,
        "confirm_task": None,
        "sha": None,
        "valid_metric": None,
        "confirm_metric": None,
        "complexity": None,
        "latency": None,
        "aux_metrics": {},
        "gain_pct": None,
        "gain_db": None,
        "attempt_id": None,
        "artifact_dir": "",
        "weights": [],
        "repro_cmd": "",
        "summary": "",
        "error": "",
        "repairs": 0,
    }


def new_state(inputs: Mapping[str, Any]) -> dict[str, Any]:
    ev_path = str(inputs.get("evaluator_path") or "").strip().replace("\\", "/").strip("/")
    p_dir = "max" if str(inputs.get("primary_direction") or "min").strip() == "max" else "min"
    c_key, l_key = inputs.get("complexity_metric"), inputs.get("latency_metric")
    m0 = make_candidate("M000", paradigm="baseline", branch="baseline", gen=0, title="原始项目基线 M000")
    return {
        "phase": "bootstrap",
        "closing": None,
        "contract": {
            "adapted": False,
            "scout_task": None,
            "verifier_task": None,
            "base_ref": "HEAD",
            "evaluator": [str(x) for x in (inputs.get("evaluator") or []) if str(x).strip()],
            "confirm_evaluator": [str(x) for x in (inputs.get("confirm_evaluator") or []) if str(x).strip()],
            "primary_metric": str(inputs.get("primary_metric") or "nmse").strip(),
            "primary_direction": p_dir,
            "complexity_metric": "params" if c_key is None else str(c_key).strip(),
            "latency_metric": "latency_ms" if l_key is None else str(l_key).strip(),
            "target": _target_from_inputs(inputs),
            "locked_paths": [ev_path] if ev_path else [],
            "hidden_test_paths": [],
            "reference_entry": "",
            "blank_entry": "",
            "split_note": "",
            "repairs": 0,
        },
        "m000_eval_done": False,
        "bootstrap_verified": False,
        "candidates": {"M000": m0},
        "cand_order": ["M000"],
        "best": None,
        "history": [],
        "front_complexity": [],
        "front_latency": [],
        "deployment_candidates": [],
        "questions": {},
        "question_order": [],
        "knowledge": [],
        "attempts": {},
        "attempt_order": [],
        "backlog": [],
        "exploring": [],
        "verifying": {},
        "training": [],
        "eval_queue": [],
        "evaluating": [],
        "confirm_queue": [],
        "confirming": None,
        "planning": False,
        "replan_needed": False,
        "empty_plan_streak": 0,
        "reviewing_train": False,
        "tick_active": False,
        "critic_active": False,
        "critic_requests": [],
        "critic_last_eval_count": 0,
        "reviews": [],
        "notes": [],
        "journal": [],
        "final_report_task": None,
    }


def _clean_rel_paths(raw: Any, project_dir: Path) -> list[str]:
    if not isinstance(raw, Sequence) or isinstance(raw, (str, bytes)):
        return []
    proj, out = project_dir.resolve(), []
    for item in raw:
        if not isinstance(item, str) or not item.strip():
            continue
        cleaned = item.strip().replace("\\", "/")
        cand = (proj / cleaned).resolve() if not Path(cleaned).is_absolute() else Path(cleaned).resolve()
        rel = cand.relative_to(proj).as_posix() if (cand != proj and cand.is_relative_to(proj)) else cleaned.strip("/")
        if rel and not rel.startswith("..") and rel not in out:
            out.append(rel)
    return out


def _clean_argv(raw: Any) -> list[str]:
    if not isinstance(raw, Sequence) or isinstance(raw, (str, bytes)):
        return []
    return [str(tok).strip() for tok in raw if isinstance(tok, str) and tok.strip()]


def validate_contract(
    raw: Any, inputs: Mapping[str, Any], project_dir: Path, *, prev: Mapping[str, Any]
) -> dict[str, Any]:
    cfg_eval = _clean_argv(inputs.get("evaluator"))
    if raw is None:
        if not cfg_eval:
            raise ValueError("缺少 contract.json 且未配置 inputs.evaluator")
        raw_map: Mapping[str, Any] = {}
    elif isinstance(raw, Mapping):
        raw_map = raw
    else:
        raise ValueError("contract.json 必须是 JSON 对象")
    evaluator = _clean_argv(raw_map.get("evaluator")) or cfg_eval
    if not evaluator:
        raise ValueError("contract.json 缺少非空 evaluator 命令列表")
    confirm_eval = _clean_argv(raw_map.get("confirm_evaluator")) or _clean_argv(inputs.get("confirm_evaluator"))
    p_metric = str(raw_map.get("primary_metric") or inputs.get("primary_metric") or "nmse").strip()
    p_dir = str(raw_map.get("primary_direction") or inputs.get("primary_direction") or "min").strip().lower()
    if p_dir not in ("min", "max"):
        raise ValueError(f"非法的 primary_direction: {p_dir!r}")
    c_inp, l_inp = inputs.get("complexity_metric"), inputs.get("latency_metric")
    c_def = "params" if c_inp is None else str(c_inp).strip()
    l_def = "latency_ms" if l_inp is None else str(l_inp).strip()
    c_metric = str(raw_map["complexity_metric"]).strip() if "complexity_metric" in raw_map and c_def else c_def
    l_metric = str(raw_map["latency_metric"]).strip() if "latency_metric" in raw_map and l_def else l_def
    target = _target_from_inputs(inputs)
    if target is None and is_finite_num(raw_map.get("target")):
        target = float(raw_map["target"])
    ev_path = str(inputs.get("evaluator_path") or "").strip()
    locked = _clean_rel_paths(([ev_path] if ev_path else []) + list(raw_map.get("locked_paths") or []), project_dir)
    hidden = _clean_rel_paths(raw_map.get("hidden_test_paths") or [], project_dir)
    return {
        "adapted": bool(raw_map.get("adapted", False)),
        "scout_task": prev.get("scout_task"),
        "verifier_task": prev.get("verifier_task"),
        "base_ref": str(prev.get("base_ref") or "HEAD"),
        "evaluator": evaluator,
        "confirm_evaluator": confirm_eval,
        "primary_metric": p_metric,
        "primary_direction": p_dir,
        "complexity_metric": c_metric,
        "latency_metric": l_metric,
        "target": target,
        "locked_paths": locked,
        "hidden_test_paths": hidden,
        "reference_entry": str(raw_map.get("reference_entry") or "").strip(),
        "blank_entry": str(raw_map.get("blank_entry") or "").strip(),
        "split_note": str(raw_map.get("split_note") or "").strip(),
        "repairs": int(prev.get("repairs") or 0),
    }


def extract_eval_metrics(
    payload: Mapping[str, Any], contract: Mapping[str, Any]
) -> tuple[float | None, float | None, float | None, str | None, dict[str, float]]:
    plain = thaw_json_value(payload) if isinstance(payload, Mapping) else {}
    plain_map = plain if isinstance(plain, Mapping) else {}
    flat, _pri, aux = unpack_evaluation_output(plain_map)
    merged: dict[str, Any] = {**plain_map, **flat}
    p_key = str(contract.get("primary_metric") or "nmse")
    c_key, l_key = str(contract.get("complexity_metric") or ""), str(contract.get("latency_metric") or "")
    p_res = resolve_metric(merged, p_key)
    c_res = resolve_metric(merged, c_key) if c_key else None
    l_res = resolve_metric(merged, l_key) if l_key else None
    comp_val = c_res.value if (c_res is not None and c_res.value >= 0.0) else None
    lat_ok = l_res is not None and l_res.value > 0.0
    skip = {p_key, c_key, l_key, *(r.key for r in (p_res, c_res, l_res) if r is not None)}
    aux_out = {str(k): float(v) for src in (aux, flat) for k, v in src.items() if k not in skip and is_finite_num(v)}
    return (
        (p_res.value if p_res else None),
        comp_val,
        (l_res.value if lat_ok else None),
        (l_res.unit if lat_ok else None),
        aux_out,
    )  # type: ignore[union-attr]


def register_question(state: dict[str, Any], spec: Any) -> str:
    if isinstance(spec, str) and spec.strip():
        premise, question, paradigm = "", spec.strip(), "whitebox"
    elif isinstance(spec, Mapping):
        premise = str(spec.get("premise") or spec.get("assumption") or "").strip()
        question = str(spec.get("question") or spec.get("hypothesis") or premise).strip()
        paradigm = norm_paradigm(spec.get("paradigm"), default="whitebox")
    else:
        return ""
    if not (question := question or premise):
        return ""
    norm_key = (premise.lower(), question.lower())
    for qid in state["question_order"]:
        if (state["questions"][qid]["premise"].lower(), state["questions"][qid]["question"].lower()) == norm_key:
            return qid
    qid = f"Q{len(state['question_order']) + 1:02d}"
    state["questions"][qid] = {
        "id": qid,
        "paradigm": paradigm,
        "premise": premise or question,
        "question": question,
        "status": "open",
        "candidates": [],
        "evidence": "",
    }
    state["question_order"].append(qid)
    return qid


def reopen_question_if_unanswered(state: dict[str, Any], qid: str) -> None:
    q = state["questions"].get(qid)
    if not q or q["status"] in ("supported", "falsified"):
        return
    busy = ("exploring", "verifying", "training", "evaluating")
    if not any(
        state["candidates"].get(c, {}).get("status") in busy and not state["candidates"].get(c, {}).get("pivoted")
        for c in q["candidates"]
    ):
        q["status"] = "open"


def compare_question(state: dict, cid: str) -> None:
    """A child's score may arrive first. Only compare completed pairs, in lineage order."""
    rows = state["candidates"]
    for c in rows.values():
        if c["id"] != cid and c["parent"] != cid:
            continue
        q = state["questions"].get(c["assigned_question_id"])
        if not q or c["question_outcome"] != "tested" or c["pivoted"]:
            continue
        value = c["valid_metric"]
        parent_value = rows[c["parent"]]["valid_metric"]
        if not is_finite_num(value) or not is_finite_num(parent_value):
            continue
        if is_better(value, parent_value, state["contract"]["primary_direction"]):
            q.update(status="supported", evidence=f"{c['id']}: valid={value:.6g}")
        elif q["status"] not in ("supported", "falsified"):
            q.update(status="open", evidence=f"{c['id']}: valid={value:.6g}，本版未超父代，机制待验证")


def validate_proposal(state: dict[str, Any], raw: Any) -> dict[str, Any] | None:
    if not isinstance(raw, Mapping) or not (
        idea := str(raw.get("idea") or raw.get("hypothesis") or raw.get("title") or "").strip()
    ):
        return None
    raw_parent = str(raw.get("parent") or "M000").strip() or "M000"
    default_mode = "deepen" if raw_parent != "M000" else ("synthesis" if raw.get("sources") else "blank")
    start_mode = norm_start_mode(raw.get("start_mode"), default=default_mode)
    if start_mode == "blank" and (raw_parent != "M000" or raw.get("sources")):
        return None
    if start_mode == "deepen" and raw_parent == "M000":
        return None
    if raw_parent != "M000" and not (state["candidates"].get(raw_parent) or {}).get("code_task"):
        return None
    valid_sources: list[str] = []
    if not isinstance(raw.get("sources", []), list):
        return None
    for src in raw.get("sources") or ():
        sid = str(src or "").strip()
        is_valid_src = sid == "M000" or bool((state["candidates"].get(sid) or {}).get("code_task"))
        if not is_valid_src:
            return None
        if sid and sid != raw_parent and sid not in valid_sources:
            valid_sources.append(sid)
    par_def = "synthesis" if (start_mode == "synthesis" or valid_sources) else "whitebox"
    paradigm = norm_paradigm(raw.get("paradigm"), default=par_def)
    return {
        "idea": idea,
        "paradigm": paradigm,
        "start_mode": start_mode,
        "parent": raw_parent,
        "sources": valid_sources,
        "question_id": str(raw.get("question_id") or "").strip(),
        "premise": str(raw.get("premise") or "").strip(),
        "invalidate_if_falsified": str(raw.get("invalidate_if_falsified") or "").strip(),
    }


def pop_next_backlog(state: dict[str, Any]) -> dict[str, Any] | None:
    cleaned = [
        vp
        for item in state["backlog"]
        if not (
            (inv := str(item.get("invalidate_if_falsified") or "").strip())
            and (state["questions"].get(inv) or {}).get("status") == "falsified"
        )
        and (vp := validate_proposal(state, item)) is not None
    ]
    state["backlog"] = cleaned
    return cleaned.pop(0) if cleaned else None


def mint_candidate(state: dict[str, Any], proposal: Mapping[str, Any]) -> dict[str, Any]:
    cid = f"C{sum(1 for k in state['cand_order'] if k != 'M000') + 1:03d}"
    parent_id = str(proposal.get("parent") or "M000")
    p_cand = state["candidates"].get(parent_id) or state["candidates"]["M000"]
    start_mode = norm_start_mode(proposal.get("start_mode"), default="reference")
    is_root = parent_id == "M000" or start_mode == "blank"
    gen, branch = (1, cid) if is_root else (int(p_cand["gen"]) + 1, str(p_cand.get("branch") or cid))
    qid = str(proposal.get("question_id") or "").strip()
    premise, idea = str(proposal.get("premise") or "").strip(), str(proposal.get("idea") or "").strip()
    if qid not in state["questions"] and premise:
        qid = register_question(state, {"paradigm": proposal.get("paradigm"), "premise": premise, "question": idea})
    if q_obj := state["questions"].get(qid):
        if cid not in q_obj["candidates"]:
            q_obj["candidates"].append(cid)
        if q_obj["status"] == "open":
            q_obj["status"] = "active"
    cand = make_candidate(
        cid,
        parent=parent_id,
        sources=proposal.get("sources") or (),
        paradigm=norm_paradigm(proposal.get("paradigm"), default="whitebox"),
        start_mode=start_mode,
        branch=branch,
        gen=gen,
        title=idea[:100],
        assigned_question=q_obj["question"] if q_obj else (premise or idea),
        assigned_question_id=qid,
        hypothesis=idea,
        status="exploring",
    )
    state["candidates"][cid] = cand
    cand["parent_task"] = p_cand.get("code_task")
    state["cand_order"].append(cid)
    return cand


def mint_attempt(
    state: dict[str, Any],
    cid: str,
    *,
    attempt_dir: str,
    train_cmd: Sequence[str],
    resources: Mapping[str, int],
    started_wall: float,
    review_after: float,
    expected_signal: str,
    expected_weights: Sequence[str] = (),
) -> dict[str, Any]:
    aid = f"A{len(state['attempt_order']) + 1:03d}"
    att: dict[str, Any] = {
        "id": aid,
        "cand": cid,
        "task_id": None,
        "status": "running",
        "startup_verified": False,
        "resources": {str(k): int(v) for k, v in resources.items()},
        "attempt_dir": attempt_dir,
        "train_cmd": [str(x) for x in train_cmd],
        "started_wall": float(started_wall),
        "next_review_wall": float(started_wall) + max(1.0, float(review_after)),
        "expected_signal": expected_signal,
        "last_reading": "",
        "decision": "continue",
        "reason": "",
        "weights": [],
        "expected_weights": [str(w) for w in expected_weights if str(w).strip()],
        "needs_repair": False,
    }
    state["attempts"][aid] = att
    state["attempt_order"].append(aid)
    return att


def apply_handoff_meta(
    state: dict[str, Any],
    cand: dict[str, Any],
    handoff: Mapping[str, Any],
    summary: str,
    *,
    on_knowledge: Callable[..., None],
) -> str:
    for key, lim in (("title", 120), ("hypothesis", 1000), ("repro_cmd", 500)):
        if handoff.get(key):
            cand[key] = str(handoff[key]).strip()[:lim]
    if handoff.get("paradigm"):
        cand["paradigm"] = norm_paradigm(handoff["paradigm"], default=cand["paradigm"])
    cand["summary"] = str(handoff.get("summary") or summary or cand["summary"]).strip()[:500]
    q_out = str(
        handoff.get("question_outcome") or ("pivoted_before_test" if handoff.get("pivoted") else "tested")
    ).strip()
    cand["question_outcome"] = q_out if q_out in QUESTION_OUTCOMES else "tested"
    cand["pivoted"] = bool(handoff.get("pivoted")) or cand["question_outcome"] == "pivoted_before_test"
    cand["pivot_reason"] = str(handoff.get("pivot_reason") or "").strip()
    if cand["pivoted"] and cand["assigned_question_id"]:
        reopen_question_if_unanswered(state, cand["assigned_question_id"])
    on_knowledge(
        state,
        handoff.get("findings") or handoff.get("knowledge"),
        from_cand=cand["id"],
        default_paradigm=cand["paradigm"],
    )
    for nq in handoff.get("new_questions") or ():
        register_question(state, nq)
    mode = str(handoff.get("mode") or "evaluate").strip().lower()
    return "disproved" if "[abandon]" in (summary or "").lower() else mode


def _non_dominated(cands: Sequence[Mapping[str, Any]], cost_key: str, direction: str, *, pos_only: bool) -> list[str]:
    eligible = [
        c
        for c in cands
        if is_finite_num(c.get("valid_metric"))
        and is_finite_num(c.get(cost_key))
        and (float(c[cost_key]) > 0.0 if pos_only else float(c[cost_key]) >= 0.0)
    ]
    front = [
        cand
        for cand in eligible
        if not any(
            o["id"] != cand["id"]
            and is_better_or_eq(float(o["valid_metric"]), float(cand["valid_metric"]), direction)
            and float(o[cost_key]) <= float(cand[cost_key])
            and (
                is_better(float(o["valid_metric"]), float(cand["valid_metric"]), direction)
                or float(o[cost_key]) < float(cand[cost_key])
            )
            for o in eligible
        )
    ]
    sign = 1.0 if direction == "min" else -1.0
    front.sort(key=lambda c: (float(c[cost_key]), sign * float(c["valid_metric"])))
    return [str(c["id"]) for c in front]


def recompute_pareto_fronts(state: dict[str, Any]) -> None:
    direction = str(state["contract"].get("primary_direction") or "min")
    ordered = [state["candidates"][cid] for cid in state["cand_order"] if cid in state["candidates"]]
    state["front_complexity"] = _non_dominated(ordered, "complexity", direction, pos_only=False)
    state["front_latency"] = _non_dominated(ordered, "latency", direction, pos_only=True)


def update_after_eval(
    state: dict[str, Any],
    cid: str,
    valid_metric: float,
    complexity: float | None,
    latency: float | None,
    aux_metrics: Mapping[str, float],
) -> bool:
    direction = str(state["contract"].get("primary_direction") or "min")
    cand = state["candidates"][cid]
    cand["valid_metric"] = float(valid_metric)
    if complexity is not None:
        cand["complexity"] = float(complexity)
    if latency is not None:
        cand["latency"] = float(latency)
    cand["aux_metrics"] = {str(k): float(v) for k, v in aux_metrics.items() if is_finite_num(v)}
    m0_val = state["candidates"]["M000"].get("valid_metric")
    cand["gain_pct"], cand["gain_db"] = (0.0, 0.0) if cid == "M000" else compute_gains(valid_metric, m0_val, direction)
    if cid == "M000":
        for oid in state["cand_order"]:
            oc = state["candidates"].get(oid)
            if oid != "M000" and oc and is_finite_num(oc.get("valid_metric")):
                oc["gain_pct"], oc["gain_db"] = compute_gains(float(oc["valid_metric"]), valid_metric, direction)
    prev_best = state.get("best")
    is_new_best = prev_best is None or is_better(valid_metric, prev_best.get("metric"), direction)
    if is_new_best:
        state["best"] = {"id": cid, "metric": float(valid_metric), "confirm_metric": cand.get("confirm_metric")}
    best_now = state["best"]
    state["history"].append(
        {
            "seq": len(state["history"]) + 1,
            "candidate": cid,
            "score": float(valid_metric),
            "best_id": str(best_now["id"]),
            "best_score": float(best_now["metric"]),
        }
    )
    recompute_pareto_fronts(state)
    if cid != "M000" and is_finite_num(m0_val) and is_better(valid_metric, float(m0_val), direction):
        entry = {
            "id": cid,
            "code_task": cand.get("code_task"),
            "paradigm": cand.get("paradigm") or "whitebox",
            "valid_metric": float(valid_metric),
            "confirm_metric": cand.get("confirm_metric"),
            "artifact_dir": str(cand.get("artifact_dir") or ""),
            "note": str(cand.get("title") or cand.get("summary") or "")[:160],
        }
        if (existing := next((d for d in state["deployment_candidates"] if d["id"] == cid), None)) is not None:
            existing.update(entry)
        else:
            state["deployment_candidates"].append(entry)
    return is_new_best


def select_confirm_queue(state: dict[str, Any]) -> list[str]:
    direction = str(state["contract"].get("primary_direction") or "min")
    m0 = state["candidates"].get("M000")
    queue = ["M000"] if (m0 and is_finite_num(m0.get("valid_metric")) and m0.get("confirm_metric") is None) else []
    best = state.get("best")
    best_id = str(best.get("id") or "") if isinstance(best, Mapping) else ""
    best_cand = state["candidates"].get(best_id)
    if not best_cand or not is_finite_num(best_cand.get("valid_metric")):
        return queue
    if best_id != "M000" and best_cand.get("code_task") and best_cand.get("confirm_metric") is None:
        queue.append(best_id)
    best_val, best_par = float(best_cand["valid_metric"]), str(best_cand.get("paradigm") or "")
    pool = [
        c
        for cid, c in state["candidates"].items()
        if cid not in ("M000", best_id)
        and c.get("code_task")
        and is_finite_num(c.get("valid_metric"))
        and c.get("confirm_metric") is None
        and str(c.get("paradigm") or "") != best_par
    ]
    pool.sort(key=lambda c: float(c["valid_metric"]) if direction == "min" else -float(c["valid_metric"]))
    if pool and abs(float(pool[0]["valid_metric"]) - best_val) / max(abs(best_val), 1e-12) <= 0.01:
        queue.append(str(pool[0]["id"]))
    return queue
