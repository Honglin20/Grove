"""Reflective Multi-Agent Git-Worktree Neural Architecture Search (``NasAgent``).

Implements ``docs/architecture/master-plan.md`` §5.4 using ONLY Python stdlib and ``grove.api``:
- Stage 1 ``architect`` (``agent`` -> ``proposal.json``)
- Stage 2 ``coder`` (``agent`` in isolated Git worktree -> ``impl.json``)
- Stage 3 ``probe`` (``script`` in coder worktree with mandatory OOM/NaN/NCCL ``watch`` guard
  & targeted ``coder`` ``debug`` repair loop up to ``max_coder_retries``)
- Stage 4 Hardware Constraint & Proxy Gate -> non-blocking detached async ``train`` (``script``)
  + ``reflector`` (``agent`` -> ``reflection.json``) performing commit-diff structural attribution
- Exact 2D non-dominated Pareto frontier, clean drain barrier, and 5 validated Web panels.
"""

from __future__ import annotations

import re
from typing import Any, Mapping

from grove.api import (
    Action,
    CommitInfo,
    ContextProtocol,
    Event,
    Finish,
    Method,
    Note,
    Resumed,
    Started,
    Task,
    TaskDone,
    TaskFailed,
)

from . import memory, pareto

PROBE_ABORT_REGEX: tuple[str, ...] = (
    r"CUDA out of memory",
    r"OutOfMemoryError",
    r"(?:loss|grad)[\s:=]+(?:nan|NaN|inf)",
    r"RuntimeError: NCCL",
)

# Async `"training"` is intentionally excluded from active synthesis pipeline slots so detached
# GPU/CPU training jobs NEVER block the next `architect` round!
_PIPELINE_ACTIVE_STAGES: frozenset[str] = frozenset({"architect", "coder", "probing", "reflecting"})
_TERMINAL_ARCH_STAGES: frozenset[str] = frozenset({"completed", "rejected", "failed"})
_INFLIGHT_ARCH_STAGES: frozenset[str] = frozenset({"architect", "coder", "probing", "training", "reflecting"})

_ARCH_ID_MENTION_RE = re.compile(r"\b(a[0-9]{4})\b", re.IGNORECASE)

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


def _ensure_state(ctx: ContextProtocol) -> dict[str, Any]:
    s = ctx.state
    if not s.get("initialized"):
        s["initialized"] = True
        s["planned_minted"] = 0
        s["total_minted"] = 0
        s["eval_seq"] = 0
        s["probes_total"] = 0
        s["probes_passed"] = 0
        s["trains_completed"] = 0
        s["best_arch_id"] = None
        s["best_primary"] = None
        s["architectures"] = []
        s["pending_notes"] = []
        s["progress_attempts"] = []
        s["best_curve"] = []
        s["progress_marks"] = []
        s["memory"] = memory.init_memory()
    return s


def _arch_map(state: Mapping[str, Any]) -> dict[str, dict[str, Any]]:
    return {str(a["id"]): a for a in state.get("architectures", []) if isinstance(a, dict) and "id" in a}


def _clean_str_list(raw: Any, *, limit: int = 8) -> list[str]:
    if isinstance(raw, str) and raw.strip():
        return [raw.strip()]
    if not isinstance(raw, (list, tuple)):
        return []
    out: list[str] = []
    for item in raw:
        if isinstance(item, str) and item.strip():
            s = item.strip()
            if s not in out:
                out.append(s)
                if len(out) >= limit:
                    break
    return out


def _commit_to_dict(commit: CommitInfo | None) -> dict[str, Any] | None:
    if commit is None:
        return None
    return {
        "base_commit": commit.base_commit,
        "head_commit": commit.head_commit,
        "patch_path": str(commit.patch_path) if commit.patch_path is not None else None,
        "changed_files": list(commit.changed_files),
        "diff_stat": commit.diff_stat,
    }


def _resolve_commit_dict(ctx: ContextProtocol, arch: Mapping[str, Any], event_commit: CommitInfo | None = None) -> dict[str, Any] | None:
    if event_commit is not None:
        return _commit_to_dict(event_commit)
    coder_tid = arch.get("coder_task_id")
    if isinstance(coder_tid, str) and coder_tid:
        queried = ctx.commits.get(coder_tid)
        if queried is not None:
            return _commit_to_dict(queried)
    stored = arch.get("commit")
    return dict(stored) if isinstance(stored, Mapping) else None


def _committed_architectures(state: Mapping[str, Any]) -> list[dict[str, Any]]:
    return [
        a
        for a in state.get("architectures", [])
        if isinstance(a, dict) and isinstance(a.get("coder_task_id"), str) and a["coder_task_id"]
    ]


def _build_architect_brief(ctx: ContextProtocol, state: Mapping[str, Any], arch: Mapping[str, Any]) -> str:
    inp = ctx.inputs
    p_metric = str(inp["primary_metric"])
    p_dir = str(inp["primary_direction"])
    s_metric = str(inp["secondary_metric"])
    s_dir = str(inp["secondary_direction"])
    max_params = float(inp["max_params"])
    max_lat = float(inp["max_latency_ms"])
    proxy_thr = float(inp["proxy_threshold"])

    archs: list[dict[str, Any]] = state.get("architectures", [])
    pareto_txt = pareto.summarize_pareto_for_prompt(
        archs,
        primary_metric=p_metric,
        primary_direction=p_dir,
        secondary_metric=s_metric,
        secondary_direction=s_dir,
    )
    mem_txt = memory.format_memory_for_architect(state.get("memory", {}))

    constraints: list[str] = [f"proxy_score >= {proxy_thr:g}"]
    if max_params > 0:
        constraints.append(f"params <= {max_params:g} (max_params)")
    if max_lat > 0:
        constraints.append(f"latency_ms <= {max_lat:g} (max_latency_ms)")

    history_lines: list[str] = []
    for prev in archs:
        if prev.get("id") == arch.get("id"):
            continue
        pid = prev.get("id")
        pname = prev.get("arch_name") or "pending"
        pbase = prev.get("base_arch_id") or "HEAD"
        pstage = prev.get("stage")
        has_wt = "yes" if prev.get("coder_task_id") else "no"
        pv = pareto.finite_float(prev.get("primary_val"))
        sv = pareto.finite_float(prev.get("secondary_val"))
        prx = pareto.finite_float(prev.get("proxy_score"))
        metrics_str = (
            f"{p_metric}={pv:.4g}" if pv is not None else "unscored"
        ) + (
            f", {s_metric}={sv:.4g}" if sv is not None else ""
        ) + (
            f", proxy={prx:.3g}" if prx is not None else ""
        )
        history_lines.append(
            f"- {pid} ({pname}) | base={pbase} | stage={pstage} | can_branch={has_wt} | {metrics_str}"
        )

    history_block = "\n".join(history_lines[-16:]) if history_lines else "None yet (this is the first architecture)."

    note_section = ""
    user_note = str(arch.get("user_note") or "").strip()
    if user_note:
        hint_base = arch.get("note_base_hint")
        hint_line = f"\nSuggested base_arch_id from user note: `{hint_base}`." if hint_base else ""
        note_section = (
            f"\n## High-Priority User Note Instruction\n"
            f"{user_note}{hint_line}\n"
            f"Prioritize honoring this user instruction in your proposal!\n"
        )

    retry_note = ""
    if arch.get("last_architect_error"):
        retry_note = f"\n## Previous Proposal Attempt Failed\nError: {arch['last_architect_error']}\nFix the deliverable format and call grove_done.\n"

    return (
        f"# Neural Architecture Hypothesis Request — {arch['id']}\n\n"
        f"## Search Goal\n{inp['goal']}\n\n"
        f"## Multi-Objective Targets & Hardware Gates\n"
        f"- Primary Objective: `{p_metric}` (direction: `{p_dir}`)\n"
        f"- Secondary Objective: `{s_metric}` (direction: `{s_dir}`)\n"
        f"- Hardware & Proxy Gates: {', '.join(constraints)}\n"
        f"{note_section}{retry_note}\n"
        f"## 2D Pareto Frontier Summary\n{pareto_txt}\n\n"
        f"## Structural Attribution Memory\n{mem_txt}\n\n"
        f"## Explored Architectures (`can_branch=yes` may be used as `base_arch_id`)\n{history_block}\n\n"
        f"## Deliverable Contract (`proposal.json` in task directory)\n"
        f"Write valid JSON to `proposal.json` with keys:\n"
        f'- `"arch_name"`: concise descriptive motif name\n'
        f'- `"base_arch_id"`: existing `aXXXX` ID with `can_branch=yes`, or `null` to branch from `HEAD`\n'
        f'- `"structural_changes"`: non-empty list of concrete structural code modifications\n'
        f'- `"hypothesis"`: causal architectural rationale\n'
        f'- `"expected_tradeoff"`: expected impact on `{p_metric}`, `{s_metric}`, and latency\n'
    )


def _normalize_proposal(
    ctx: ContextProtocol,
    state: Mapping[str, Any],
    arch: dict[str, Any],
    raw: Any,
    *,
    summary: str = "",
) -> dict[str, Any]:
    """Normalize ``proposal.json`` with graceful deterministic fallback on malformed/partial payloads."""
    inp = ctx.inputs
    committed = _committed_architectures(state)
    committed_by_id = {str(a["id"]): a for a in committed}

    is_valid_dict = isinstance(raw, Mapping)
    if not is_valid_dict:
        arch["proposal_fallback"] = True
        ctx.log(f"[nas_agent] {arch['id']} malformed proposal.json; synthesizing deterministic fallback proposal")

    payload: Mapping[str, Any] = raw if isinstance(raw, Mapping) else {}

    # 1. Resolve base_arch_id safely against actually committed worktrees
    raw_base = payload.get("base_arch_id")
    explicit_null = "base_arch_id" in payload and raw_base is None
    resolved_base_id: str | None = None

    if isinstance(raw_base, str) and raw_base.strip():
        cand_base = raw_base.strip().lower()
        if cand_base not in ("head", "root", "none", "null") and cand_base in committed_by_id:
            resolved_base_id = cand_base
        elif cand_base not in ("head", "root", "none", "null") and committed:
            # Requested base does not have a committed worktree -> fall back to Pareto front member via ctx.rng
            ranked_front = pareto.rank_pareto_front(
                committed,
                x_direction=str(inp["secondary_direction"]),
                y_direction=str(inp["primary_direction"]),
                require_feasible=True,
            )
            pool = ranked_front if ranked_front else committed
            resolved_base_id = str(ctx.rng.choice(pool)["id"])
    elif not explicit_null:
        note_hint = arch.get("note_base_hint")
        if isinstance(note_hint, str) and note_hint in committed_by_id:
            resolved_base_id = note_hint
        elif not is_valid_dict and committed:
            ranked_front = pareto.rank_pareto_front(
                committed,
                x_direction=str(inp["secondary_direction"]),
                y_direction=str(inp["primary_direction"]),
                require_feasible=True,
            )
            pool = ranked_front if ranked_front else committed
            resolved_base_id = str(ctx.rng.choice(pool)["id"])

    # 2. Resolve arch_name
    raw_name = payload.get("arch_name")
    if isinstance(raw_name, str) and raw_name.strip():
        arch_name = raw_name.strip()[:64]
    else:
        arch["proposal_fallback"] = True
        arch_name = f"FallbackMotif_{arch['id']}"

    # 3. Resolve structural_changes
    changes = _clean_str_list(payload.get("structural_changes"), limit=8)
    if not changes:
        note_txt = str(arch.get("user_note") or "").strip()
        if note_txt:
            changes = [f"Implement user-requested structural variation: {note_txt}"]
        elif summary.strip():
            changes = [f"Implement structural variation: {summary.strip()}"]
        else:
            changes = [
                f"Introduce parameter-efficient residual/bottleneck structural variation optimizing "
                f"{inp['primary_metric']} ({inp['primary_direction']}) vs {inp['secondary_metric']} ({inp['secondary_direction']})"
            ]

    raw_hyp = payload.get("hypothesis")
    hypothesis = (
        raw_hyp.strip()
        if isinstance(raw_hyp, str) and raw_hyp.strip()
        else "Explore structural motif improvement along the 2D Pareto frontier."
    )

    raw_trade = payload.get("expected_tradeoff")
    expected_tradeoff = (
        raw_trade.strip()
        if isinstance(raw_trade, str) and raw_trade.strip()
        else f"Improve {inp['primary_metric']} while keeping {inp['secondary_metric']} within constraints."
    )

    # Optional cross-branch inspiration IDs if architect cited another committed Pareto member
    insp_ids: list[str] = []
    for cand_insp in _clean_str_list(payload.get("inspiration_arch_ids"), limit=2):
        cid = cand_insp.lower()
        if cid in committed_by_id and cid != resolved_base_id and cid not in insp_ids:
            insp_ids.append(cid)

    return {
        "arch_name": arch_name,
        "base_arch_id": resolved_base_id,
        "structural_changes": changes,
        "hypothesis": hypothesis,
        "expected_tradeoff": expected_tradeoff,
        "insp_ids": insp_ids,
    }


def _build_coder_task(
    ctx: ContextProtocol,
    state: Mapping[str, Any],
    arch: dict[str, Any],
    *,
    mode: str,
    debug_diagnostics: str = "",
) -> Task:
    inp = ctx.inputs
    by_id = _arch_map(state)

    if mode == "debug" and isinstance(arch.get("coder_task_id"), str) and arch["coder_task_id"]:
        last_coder_tid = str(arch["coder_task_id"])
        workdir: dict[str, Any] = {
            "from": f"task:{last_coder_tid}",
            "parents": [last_coder_tid],
        }
    else:
        base_id = arch.get("base_arch_id")
        base_arch = by_id.get(str(base_id)) if isinstance(base_id, str) else None
        base_coder_tid = str(base_arch["coder_task_id"]) if (base_arch and base_arch.get("coder_task_id")) else None
        if base_coder_tid:
            parents = [base_coder_tid]
            for insp_id in arch.get("insp", ()):
                insp_arch = by_id.get(str(insp_id))
                if insp_arch and insp_arch.get("coder_task_id"):
                    itid = str(insp_arch["coder_task_id"])
                    if itid not in parents:
                        parents.append(itid)
            workdir = {"from": f"task:{base_coder_tid}", "parents": parents}
        else:
            workdir = {"from": "HEAD", "parents": []}

    changes_bullet = "\n".join(f"- {c}" for c in (arch.get("structural_changes") or []))
    constraints: list[str] = [f"proxy_score >= {float(inp['proxy_threshold']):g}"]
    if float(inp["max_params"]) > 0:
        constraints.append(f"params <= {float(inp['max_params']):g}")
    if float(inp["max_latency_ms"]) > 0:
        constraints.append(f"latency_ms <= {float(inp['max_latency_ms']):g} ms")

    debug_block = ""
    if mode == "debug":
        debug_block = (
            f"\n## URGENT DEBUG REPAIR (Retry {arch['retry']} / {inp['max_coder_retries']})\n"
            f"The previous worktree snapshot failed verification:\n"
            f"{debug_diagnostics}\n\n"
            f"Diagnose and repair the root cause inside this branched Git worktree while preserving "
            f"the core architectural hypothesis.\n"
        )

    brief = (
        f"# Architecture Code Synthesis — {arch['id']} (`{arch.get('arch_name')}`) [mode={mode}]\n\n"
        f"## Search Goal\n{inp['goal']}\n\n"
        f"## Architectural Proposal\n"
        f"- Architecture Name: `{arch.get('arch_name')}`\n"
        f"- Base Parent: `{arch.get('base_arch_id') or 'HEAD'}`\n"
        f"- Hypothesis: {arch.get('hypothesis')}\n"
        f"- Expected Trade-off: {arch.get('expected_tradeoff')}\n"
        f"- Hardware & Proxy Constraints: {', '.join(constraints)}\n\n"
        f"## Required Structural Changes\n{changes_bullet}\n"
        f"{debug_block}\n"
        f"## Deliverable Contract\n"
        f"1. Edit architecture code directly inside your isolated Git worktree (never edit protected evaluation scripts).\n"
        f"2. Write `impl.json` in your task directory (`{{arch_name, mode, modified_files, motif_tags, summary}}`).\n"
        f"3. Call `grove_done` before ending your turn.\n"
    )

    return Task(
        kind="agent",
        name="coder",
        role="coder",
        brief=brief,
        deliverables=["impl.json"],
        workdir=workdir,
        meta={
            "arch": arch["id"],
            "stage": "coder",
            "mode": mode,
            "retry": int(arch.get("retry", 0)),
        },
        tag=arch.get("tag"),
    )


def _build_probe_task(ctx: ContextProtocol, arch: Mapping[str, Any]) -> Task:
    inp = ctx.inputs
    coder_tid = str(arch["coder_task_id"])
    probe_res = dict(inp["probe_resources"]) if inp.get("probe_resources") else None
    return Task(
        kind="script",
        name="probe",
        argv=[str(x) for x in inp["probe_cmd"]],
        cwd=f"task:{coder_tid}",
        resources=probe_res if probe_res else None,
        timeout=str(inp["probe_timeout"]),
        watch={
            "abort_regex": list(PROBE_ABORT_REGEX),
            "idle_timeout": str(inp["idle_timeout"]),
        },
        meta={
            "arch": arch["id"],
            "stage": "probe",
            "retry": int(arch.get("retry", 0)),
            "coder_task_id": coder_tid,
        },
        tag=arch.get("tag"),
    )


def _build_train_task(ctx: ContextProtocol, arch: Mapping[str, Any]) -> Task:
    inp = ctx.inputs
    coder_tid = str(arch["coder_task_id"])
    train_res = dict(inp["train_resources"]) if inp.get("train_resources") else None
    watch_cfg: dict[str, Any] = {
        "abort_regex": list(PROBE_ABORT_REGEX),
        "idle_timeout": str(inp["idle_timeout"]),
    }
    out_regex = str(inp.get("train_output_regex") or "").strip()
    if out_regex:
        watch_cfg["output_regex"] = out_regex

    return Task(
        kind="script",
        name="train",
        argv=[str(x) for x in inp["train_cmd"]],
        cwd=f"task:{coder_tid}",
        resources=train_res if train_res else None,
        timeout=str(inp["train_timeout"]),
        watch=watch_cfg,
        meta={
            "arch": arch["id"],
            "stage": "train",
            "coder_task_id": coder_tid,
        },
        tag=arch.get("tag"),
    )


def _build_reflector_task(
    ctx: ContextProtocol,
    state: Mapping[str, Any],
    arch: Mapping[str, Any],
    commit_dict: Mapping[str, Any] | None,
) -> Task:
    inp = ctx.inputs
    p_metric = str(inp["primary_metric"])
    s_metric = str(inp["secondary_metric"])

    changed_files = (commit_dict.get("changed_files") if commit_dict else None) or []
    diff_stat = (commit_dict.get("diff_stat") if commit_dict else None) or "no diff stat recorded"
    patch_path = (commit_dict.get("patch_path") if commit_dict else None) or "n/a"

    changes_txt = "; ".join(str(x) for x in (arch.get("structural_changes") or [])) or "n/a"
    rejections = "; ".join(str(x) for x in (arch.get("rejection_reasons") or []))
    failure_detail = str(arch.get("failure_detail") or "")

    pv = pareto.finite_float(arch.get("primary_val"))
    sv = pareto.finite_float(arch.get("secondary_val"))
    lat = pareto.finite_float(arch.get("latency_ms"))
    prx = pareto.finite_float(arch.get("proxy_score"))
    p_delta = pareto.finite_float(arch.get("primary_delta"))
    s_delta = pareto.finite_float(arch.get("secondary_delta"))

    # Compute parent comparison string if available
    parent_note = "Root architecture (branched from HEAD)"
    base_id = arch.get("base_arch_id")
    if isinstance(base_id, str) and base_id in _arch_map(state):
        base_arch = _arch_map(state)[base_id]
        bpv = pareto.finite_float(base_arch.get("primary_val"))
        bsv = pareto.finite_float(base_arch.get("secondary_val"))
        parent_note = (
            f"Parent `{base_id}` ({base_arch.get('arch_name')}): "
            f"{p_metric}={bpv if bpv is not None else 'n/a'}, {s_metric}={bsv if bsv is not None else 'n/a'}"
        )

    brief = (
        f"# Structural Credit-Assignment Reflection — {arch['id']} (`{arch.get('arch_name')}`)\n\n"
        f"## Architecture Summary\n"
        f"- Architecture ID: `{arch['id']}` (`{arch.get('arch_name')}`)\n"
        f"- Base Lineage: {parent_note}\n"
        f"- Proposed Structural Changes: {changes_txt}\n"
        f"- Original Hypothesis: {arch.get('hypothesis') or 'n/a'}\n\n"
        f"## Git Worktree Commit Diff Attribution\n"
        f"- Changed Files: {', '.join(str(f) for f in changed_files) if changed_files else 'none'}\n"
        f"- Diff Stat: {diff_stat}\n"
        f"- Patch File: {patch_path}\n\n"
        f"## Terminal Evaluation Outcome (`{arch.get('terminal_outcome')}`)\n"
        f"- `{p_metric}`: {f'{pv:.5g}' if pv is not None else 'n/a'}"
        f"{f' (delta vs parent: {p_delta:+.4g})' if p_delta is not None else ''}\n"
        f"- `{s_metric}`: {f'{sv:.5g}' if sv is not None else 'n/a'}"
        f"{f' (delta vs parent: {s_delta:+.4g})' if s_delta is not None else ''}\n"
        f"- `params`: {arch.get('params', 'n/a')}, `latency_ms`: {f'{lat:.4g}' if lat is not None else 'n/a'}, "
        f"`proxy_score`: {f'{prx:.4g}' if prx is not None else 'n/a'}\n"
        f"- On 2D Pareto Frontier: `{bool(arch.get('on_pareto_front', False))}`\n"
        + (f"- Gate Violations: {rejections}\n" if rejections else "")
        + (f"- Failure Diagnostics: {failure_detail}\n" if failure_detail else "")
        + "\n## Deliverable Contract (`reflection.json` in task directory)\n"
        "Write valid JSON `{arch_id, outcome, motif_tags, structural_attribution, actionable_rule, confidence}` "
        "to `reflection.json` and call `grove_done`.\n"
    )

    return Task(
        kind="agent",
        name="reflector",
        role="reflector",
        brief=brief,
        deliverables=["reflection.json"],
        meta={"arch": arch["id"], "stage": "reflector"},
        tag=arch.get("tag"),
    )


def _record_final_evaluation(
    ctx: ContextProtocol,
    state: dict[str, Any],
    arch: dict[str, Any],
    *,
    primary_val: float | None,
) -> None:
    """Update evaluation history, 2D Pareto frontier membership, parent deltas, and throttled headline."""
    inp = ctx.inputs
    p_metric = str(inp["primary_metric"])
    p_dir = str(inp["primary_direction"])
    s_metric = str(inp["secondary_metric"])
    s_dir = str(inp["secondary_direction"])

    state["eval_seq"] = int(state.get("eval_seq", 0)) + 1
    eval_idx = int(state["eval_seq"])
    arch["eval_index"] = eval_idx

    if primary_val is None or not arch.get("feasible", False):
        state["progress_attempts"].append([eval_idx, None])
        return

    arch["primary_val"] = primary_val
    state["progress_attempts"].append([eval_idx, primary_val])

    # Compute metric deltas relative to base_arch_id if scored
    by_id = _arch_map(state)
    base_id = arch.get("base_arch_id")
    base_arch = by_id.get(str(base_id)) if isinstance(base_id, str) else None
    if base_arch is not None:
        bpv = pareto.finite_float(base_arch.get("primary_val"))
        bsv = pareto.finite_float(base_arch.get("secondary_val"))
        sv = pareto.finite_float(arch.get("secondary_val"))
        if bpv is not None:
            arch["primary_delta"] = primary_val - bpv
        if bsv is not None and sv is not None:
            arch["secondary_delta"] = sv - bsv

    # Recompute exact 2D Pareto frontier across all feasible architectures
    archs: list[dict[str, Any]] = state["architectures"]
    front_ids = pareto.pareto_front_ids(
        archs,
        x_direction=s_dir,
        y_direction=p_dir,
        require_feasible=True,
    )
    for item in archs:
        item["on_pareto_front"] = item["id"] in front_ids

    # Update global best primary metric & step curve
    prev_best = pareto.finite_float(state.get("best_primary"))
    is_new_best = prev_best is None or pareto.is_better(primary_val, prev_best, p_dir)
    if is_new_best:
        state["best_primary"] = primary_val
        state["best_arch_id"] = arch["id"]

    cur_best = float(state["best_primary"])
    state["best_curve"].append([eval_idx, cur_best])

    # Classify architectural outcome for credit assignment
    if arch["id"] in front_ids:
        arch["terminal_outcome"] = "pareto_advance"
        if is_new_best:
            state["progress_marks"].append(
                {
                    "x": eval_idx,
                    "y": primary_val,
                    "label": str(arch["id"]),
                    "role": "good",
                }
            )
    elif base_arch is not None and pareto.finite_float(base_arch.get("primary_val")) is not None:
        bpv_val = float(base_arch["primary_val"])
        arch["terminal_outcome"] = "improved" if pareto.is_better(primary_val, bpv_val, p_dir) else "regressed"
    else:
        arch["terminal_outcome"] = "improved" if is_new_best else "regressed"

    notify = is_new_best or (arch["id"] in front_ids) or (eval_idx % 4 == 0)
    ctx.headline(
        f"[nas_agent] {arch['id']} ({arch.get('arch_name')}) {p_metric}={primary_val:.4g} | "
        f"best={cur_best:.4g} ({state.get('best_arch_id')}) | Pareto front={len(front_ids)}",
        notify=notify,
    )


def _mint_architecture(
    ctx: ContextProtocol,
    state: dict[str, Any],
    *,
    user_note: str | None = None,
) -> Task:
    state["total_minted"] = int(state.get("total_minted", 0)) + 1
    idx = int(state["total_minted"])
    arch_id = f"a{idx:04d}"

    note_hint: str | None = None
    badges: list[str] = []
    tag: str | None = "planned"
    if user_note:
        tag = "user"
        badges.append("user")
        m = _ARCH_ID_MENTION_RE.search(user_note)
        if m:
            note_hint = m.group(1).lower()

    arch_record: dict[str, Any] = {
        "id": arch_id,
        "order": idx,
        "arch_name": f"pending_{arch_id}",
        "base_arch_id": note_hint,
        "lane": arch_id,
        "gen": 0,
        "insp": [],
        "badges": badges,
        "tag": tag,
        "user_note": user_note,
        "note_base_hint": note_hint,
        "stage": "architect",
        "retry": 0,
        "architect_retries": 0,
        "structural_changes": [],
        "hypothesis": "",
        "expected_tradeoff": "",
        "motif_tags": [],
        "coder_task_id": None,
        "coder_task_ids": [],
        "commit": None,
        "params": None,
        "latency_ms": None,
        "proxy_score": None,
        "primary_val": None,
        "secondary_val": None,
        "primary_delta": None,
        "secondary_delta": None,
        "probe_passed": None,
        "feasible": None,
        "gate_passed": None,
        "on_pareto_front": False,
        "rejection_reasons": [],
        "failure_detail": "",
        "terminal_outcome": None,
        "eval_index": None,
    }
    state["architectures"].append(arch_record)

    brief = _build_architect_brief(ctx, state, arch_record)
    return Task(
        kind="agent",
        name="architect",
        role="architect",
        brief=brief,
        deliverables=["proposal.json"],
        meta={"arch": arch_id, "stage": "architect"},
        tag=tag,
    )


def _refill(ctx: ContextProtocol, state: dict[str, Any]) -> list[Task]:
    """Maintain up to ``max_concurrent`` synthesis/probe pipelines while async ``train`` runs non-blockingly."""
    max_arch = max(1, int(ctx.inputs["max_architectures"]))
    max_conc = max(1, int(ctx.inputs["max_concurrent"]))

    active_count = sum(
        1
        for a in state.get("architectures", [])
        if isinstance(a, Mapping) and a.get("stage") in _PIPELINE_ACTIVE_STAGES
    )

    spawned: list[Task] = []
    pending_notes: list[str] = state.setdefault("pending_notes", [])

    while active_count < max_conc:
        if pending_notes:
            note_txt = pending_notes.pop(0)
            if int(state["planned_minted"]) < max_arch:
                state["planned_minted"] = int(state["planned_minted"]) + 1
            spawned.append(_mint_architecture(ctx, state, user_note=note_txt))
            active_count += 1
        elif int(state["planned_minted"]) < max_arch:
            state["planned_minted"] = int(state["planned_minted"]) + 1
            spawned.append(_mint_architecture(ctx, state, user_note=None))
            active_count += 1
        else:
            break

    return spawned


def _is_fully_drained(ctx: ContextProtocol, state: Mapping[str, Any]) -> bool:
    """Return ``True`` strictly when budget is minted, notes queue is empty, and ALL pipelines/trains/reflectors finished."""
    max_arch = max(1, int(ctx.inputs["max_architectures"]))
    if int(state.get("planned_minted", 0)) < max_arch:
        return False
    if state.get("pending_notes"):
        return False
    archs = state.get("architectures", [])
    if any(isinstance(a, Mapping) and a.get("stage") not in _TERMINAL_ARCH_STAGES for a in archs):
        return False
    active_runtime_tasks = ctx.tasks.list(status=("ready", "running"))
    if active_runtime_tasks:
        return False
    return True


def _build_scatter_constraint(inputs: Mapping[str, Any]) -> dict[str, Any] | None:
    s_metric = str(inputs["secondary_metric"]).strip()
    max_params = float(inputs["max_params"])
    max_lat = float(inputs["max_latency_ms"])

    if s_metric == "params" and max_params > 0:
        return {"at_most": True, "value": max_params, "label": f"参数上限 {max_params:g}"}
    if s_metric in ("latency_ms", "latency") and max_lat > 0:
        return {"at_most": True, "value": max_lat, "label": f"延迟上限 {max_lat:g}ms"}
    if max_params > 0 and s_metric not in ("latency_ms", "latency"):
        return {"at_most": True, "value": max_params, "label": f"约束上限 {max_params:g}"}
    if max_lat > 0 and s_metric != "params":
        return {"at_most": True, "value": max_lat, "label": f"约束上限 {max_lat:g}ms"}
    return None


def _publish_panels(ctx: ContextProtocol, state: Mapping[str, Any]) -> None:
    """Build and publish the 5 canonical ``nas_agent`` Web panels (`panel-contract.md` §2–§7)."""
    inp = ctx.inputs
    p_metric = str(inp["primary_metric"])
    p_dir = str(inp["primary_direction"])
    s_metric = str(inp["secondary_metric"])
    s_dir = str(inp["secondary_direction"])
    max_arch = max(1, int(inp["max_architectures"]))

    archs: list[dict[str, Any]] = [a for a in state.get("architectures", []) if isinstance(a, dict)]
    total_minted = len(archs)
    target_total = max(max_arch, total_minted)
    terminal_count = sum(1 for a in archs if a.get("stage") in _TERMINAL_ARCH_STAGES)
    inflight_count = sum(1 for a in archs if a.get("stage") in _INFLIGHT_ARCH_STAGES)
    active_trains = sum(1 for a in archs if a.get("stage") == "training")
    done_trains = int(state.get("trains_completed", 0))

    front_ids = pareto.pareto_front_ids(
        archs,
        x_direction=s_dir,
        y_direction=p_dir,
        require_feasible=True,
    )
    best_rec = pareto.select_best_primary(
        archs,
        x_direction=s_dir,
        y_direction=p_dir,
        require_feasible=True,
    )
    if best_rec is not None:
        bp_val = float(best_rec["primary_val"])
        best_disp: str | float = f"{bp_val:.4g}"
        bs_val = pareto.finite_float(best_rec.get("secondary_val"))
        sec_cmp = f" · {s_metric}={bs_val:.4g}" if bs_val is not None else ""
        best_cmp = f"{best_rec['id']} ({best_rec.get('arch_name', '')}){sec_cmp}"
        best_id: str | None = str(best_rec["id"])
    else:
        best_disp = "—"
        best_cmp = "等待首个完成评估的可行架构"
        best_id = None

    probes_total = int(state.get("probes_total", 0))
    probes_passed = int(state.get("probes_passed", 0))
    probe_rate_str = f"{(100.0 * probes_passed / probes_total):.0f}%" if probes_total > 0 else "—"

    panels: list[dict[str, Any]] = []

    # 1. nas-stats (with pin: True on best primary metric & architecture progress)
    panels.append(
        {
            "id": "nas-stats",
            "type": "stats",
            "span": 2,
            "data": {
                "items": [
                    {
                        "id": "best_primary",
                        "value": best_disp,
                        "caption": f"最优 {p_metric}",
                        "compare": best_cmp,
                        "pin": True,
                    },
                    {
                        "id": "arch_progress",
                        "value": f"{terminal_count} / {target_total}",
                        "caption": "架构探索进度",
                        "compare": f"已立项 {total_minted} · 在飞 {inflight_count}",
                        "pin": True,
                    },
                    {
                        "id": "pareto_front",
                        "value": len(front_ids),
                        "caption": "Pareto 前沿规模",
                        "compare": f"{s_metric} ({s_dir}) × {p_metric} ({p_dir})",
                    },
                    {
                        "id": "probe_pass_rate",
                        "value": probe_rate_str,
                        "caption": "Probe 通过率",
                        "compare": f"{probes_passed} / {probes_total} 次验证通过",
                    },
                    {
                        "id": "active_trains",
                        "value": active_trains,
                        "caption": "异步训练作业",
                        "compare": f"已完成训练 {done_trains} 项",
                    },
                ]
            },
        }
    )

    # 2. nas-progress (downsample cleanly ifbest_curve + attempts > 2000 per panel-contract.md §3)
    best_curve = [
        [int(pt[0]), float(pt[1])]
        for pt in state.get("best_curve", [])
        if isinstance(pt, (list, tuple)) and len(pt) == 2 and pareto.finite_float(pt[1]) is not None
    ]
    attempts_pts = [
        [int(att[0]), pareto.finite_float(att[1])]
        for att in state.get("progress_attempts", [])
        if isinstance(att, (list, tuple)) and len(att) == 2
    ]
    prog_sampled = False
    if len(best_curve) + len(attempts_pts) > 1960:
        prog_sampled = True
        if len(best_curve) > 980:
            step_b = max(1, (len(best_curve) - 1) // 979)
            best_curve = best_curve[::step_b][:979] + [best_curve[-1]]
        if len(attempts_pts) > 980:
            step_a = max(1, (len(attempts_pts) - 1) // 979)
            attempts_pts = attempts_pts[::step_a][:979] + [attempts_pts[-1]]
    marks_raw = [
        {
            "x": int(mk["x"]),
            "y": float(mk["y"]),
            "label": str(mk.get("label") or ""),
            "role": str(mk.get("role") or "good"),
        }
        for mk in state.get("progress_marks", [])
        if isinstance(mk, Mapping)
        and pareto.finite_float(mk.get("x")) is not None
        and pareto.finite_float(mk.get("y")) is not None
    ]
    prog_data: dict[str, Any] = {
        "x": {"label": "评估完成次序", "kind": "index"},
        "y": {"label": p_metric, "direction": p_dir},
        "series": [
            {
                "id": "best",
                "name": f"历史最优 {p_metric}",
                "role": "primary",
                "draw": "step",
                "points": best_curve,
            }
        ],
        "attempts": attempts_pts,
    }
    if marks_raw:
        prog_data["marks"] = marks_raw[-12:]
    prog_caption = f"阶梯主线追踪迄今满足硬件约束架构的最优 {p_metric}；圆环为各架构评估值，底端 × 为淘汰或异常尝试。"
    if prog_sampled:
        prog_caption += "（已抽样）"
    panels.append(
        {
            "id": "nas-progress",
            "type": "progress",
            "title": f"最优 {p_metric} 收敛曲线",
            "overline": "nas_agent · 架构进化轨迹",
            "span": 2,
            "caption": prog_caption,
            "data": prog_data,
        }
    )

    # 3. nas-pareto (guarded cleanly when < 1 valid 2D point exists so PanelValidator NEVER drops it!)
    scatter_points: list[dict[str, Any]] = []
    for a in archs:
        xv = pareto.finite_float(a.get("secondary_val"))
        yv = pareto.finite_float(a.get("primary_val"))
        if a.get("feasible") is True and xv is not None and yv is not None:
            scatter_points.append(
                {
                    "id": str(a["id"]),
                    "x": xv,
                    "y": yv,
                    "front": str(a["id"]) in front_ids,
                }
            )

    if len(scatter_points) >= 1:
        scatter_sampled = False
        if len(scatter_points) > 1980:
            scatter_sampled = True
            front_pts = [pt for pt in scatter_points if pt["front"]]
            other_pts = [pt for pt in scatter_points if not pt["front"]]
            keep_other = max(0, 1980 - len(front_pts))
            if keep_other > 0 and other_pts:
                step_o = max(1, len(other_pts) // keep_other)
                other_pts = other_pts[::step_o][:keep_other]
            else:
                other_pts = []
            scatter_points = (front_pts + other_pts)[:1980]
        scatter_data: dict[str, Any] = {
            "x": {"label": s_metric, "direction": s_dir},
            "y": {"label": p_metric, "direction": p_dir},
            "points": scatter_points,
        }
        constraint_cfg = _build_scatter_constraint(inp)
        if constraint_cfg is not None:
            scatter_data["constraint"] = constraint_cfg
        scatter_caption = "实心高亮节点与阶梯线标示非支配 Pareto 前沿架构；空心圆环为满足约束但被支配的候选架构。"
        if scatter_sampled:
            scatter_caption += "（已抽样）"
        panels.append(
            {
                "id": "nas-pareto",
                "type": "scatter",
                "title": f"二维 Pareto 权衡前沿 ({s_metric} vs {p_metric})",
                "overline": "nas_agent · 多目标非支配前沿",
                "span": 2,
                "caption": scatter_caption,
                "data": scatter_data,
            }
        )

    # 4. nas-lineage (worktree architecture DAG with ref={"meta": {"arch": arch_id}})
    qualities = pareto.normalize_qualities(archs, direction=p_dir, require_feasible=True)
    by_id = _arch_map(state)
    lanes: list[dict[str, str]] = []
    seen_lanes: set[str] = set()
    sibling_counters: dict[str, int] = {}
    lineage_nodes: list[dict[str, Any]] = []
    focus_id: str | None = None

    for a in archs:
        aid = str(a["id"])
        parent_id = a.get("base_arch_id") if (isinstance(a.get("base_arch_id"), str) and a.get("base_arch_id") in by_id) else None
        lane_id = str(a.get("lane") or (by_id[parent_id]["lane"] if parent_id else aid))
        if lane_id not in seen_lanes:
            seen_lanes.add(lane_id)
            lanes.append({"id": lane_id, "label": f"谱系 {lane_id}"})

        sib_key = parent_id or "__root__"
        sibling_counters[sib_key] = sibling_counters.get(sib_key, 0) + 1

        stage = str(a.get("stage") or "architect")
        if stage == "completed":
            node_state = "done"
        elif stage in ("failed", "rejected"):
            node_state = "failed"
        else:
            node_state = "running"

        node_badges: list[str] = []
        if "user" in (a.get("badges") or ()):
            node_badges.append("user")
        if aid in front_ids:
            node_badges.append("PF")
        elif stage == "training":
            node_badges.append("train")

        insp_list = [str(x) for x in (a.get("insp") or ()) if str(x) in by_id and str(x) != parent_id]
        if insp_list:
            focus_id = aid

        card_name = str(a.get("arch_name") or "").strip() or f"架构 {aid}"
        raw_card_summary = (
            str(a.get("impl_summary") or "").strip()
            or str(a.get("hypothesis") or "").strip()
            or "; ".join(str(r) for r in (a.get("rejection_reasons") or ()) if str(r).strip())
            or str(a.get("failure_detail") or "").strip()
        )

        lineage_nodes.append(
            {
                "id": aid,
                "label": aid,
                "name": card_name[:48],
                "summary": raw_card_summary[:120],
                "gen": int(a.get("gen") or 0),
                "lane": lane_id,
                "parent": parent_id,
                "order": sibling_counters[sib_key],
                "quality": qualities.get(aid),
                "state": node_state,
                "badges": node_badges,
                "insp": insp_list,
                "ref": {"meta": {"arch": aid}},
            }
        )

    lineage_sampled = False
    if len(lineage_nodes) > 1980:
        lineage_sampled = True
        must_keep = set(front_ids)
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
        lineage_nodes = []
        for n in pinned_nodes + rest_nodes:
            nc = dict(n)
            if nc.get("parent") not in kept_set:
                nc["parent"] = None
            nc["insp"] = [x for x in nc.get("insp", ()) if x in kept_set]
            lineage_nodes.append(nc)
        lineage_nodes = lineage_nodes[:1980]

    lineage_data: dict[str, Any] = {
        "lanes": lanes,
        "best": best_id,
        "nodes": lineage_nodes,
    }
    if focus_id is not None and any(n["id"] == focus_id for n in lineage_nodes):
        lineage_data["focus"] = focus_id
    lineage_caption = "每个节点对应独立 Git Worktree 演化出的架构分支；点击任意节点可在右侧检查器查看其全流程工单与代码 patch.diff。"
    if lineage_sampled:
        lineage_caption += "（已抽样）"
    panels.append(
        {
            "id": "nas-lineage",
            "type": "lineage",
            "title": "Git Worktree 架构演化谱系",
            "overline": "nas_agent · 工作树 DAG",
            "span": 2,
            "caption": lineage_caption,
            "data": lineage_data,
        }
    )

    # 5. nas-table (sorted with feasible scored architectures best-first so top-2 badges match true ranks!)
    p_sign = -1.0 if p_dir == "min" else 1.0
    s_sign = -1.0 if s_dir == "min" else 1.0

    def _table_sort_key(a: Mapping[str, Any]) -> tuple[int, float, float, int]:
        pv = pareto.finite_float(a.get("primary_val"))
        sv = pareto.finite_float(a.get("secondary_val"))
        feasible = a.get("feasible", False) is True
        if feasible and pv is not None:
            return (0, -p_sign * pv, -(s_sign * sv) if sv is not None else 0.0, int(a.get("order", 0)))
        if a.get("stage") in _INFLIGHT_ARCH_STAGES:
            return (1, 0.0, 0.0, int(a.get("order", 0)))
        return (2, -(p_sign * pv) if pv is not None else 0.0, 0.0, int(a.get("order", 0)))

    table_rows: list[list[Any]] = []
    for a in sorted(archs, key=_table_sort_key):
        aid = str(a["id"])
        aname = str(a.get("arch_name") or aid)
        disp_arch = aid if aname == f"pending_{aid}" else f"{aid} · {aname}"
        parent_disp = str(a.get("base_arch_id") or "HEAD")
        sec_cell = pareto.finite_float(a.get("secondary_val"))
        if sec_cell is not None and s_metric == "params" and sec_cell.is_integer():
            sec_out: int | float | None = int(sec_cell)
        else:
            sec_out = sec_cell
        lat_cell = pareto.finite_float(a.get("latency_ms"))
        prx_cell = pareto.finite_float(a.get("proxy_score"))
        pri_cell = pareto.finite_float(a.get("primary_val"))

        stage = str(a.get("stage") or "architect")
        status_lbl = _STAGE_DISPLAY_ZH.get(stage, stage)
        if aid in front_ids and stage in ("completed", "reflecting"):
            status_lbl = f"★ Pareto前沿 ({status_lbl})"

        table_rows.append([disp_arch, parent_disp, sec_out, lat_cell, prx_cell, pri_cell, status_lbl])

    table_panel: dict[str, Any] = {
        "id": "nas-table",
        "type": "table",
        "title": "架构搜索评估总表",
        "overline": "nas_agent · 候选明细",
        "span": 2,
        "data": {
            "columns": ["架构", "基线父代", s_metric, "latency_ms", "proxy_score", p_metric, "状态"],
            "rows": table_rows[:1980],
            "highlight": 5,
            "direction_col": 5,
            "direction": p_dir,
        },
    }
    if len(table_rows) > 1980:
        table_panel["caption"] = f"共 {len(table_rows)} 个架构，表格保留排序前 1,980 项。（已抽样）"
    panels.append(table_panel)

    ctx.publish(panels)


def _best_coder_task_id(ctx: ContextProtocol, state: Mapping[str, Any]) -> str | None:
    inp = ctx.inputs
    archs = [a for a in state.get("architectures", []) if isinstance(a, dict)]
    ranked = pareto.rank_pareto_front(
        archs,
        x_direction=str(inp["secondary_direction"]),
        y_direction=str(inp["primary_direction"]),
        require_feasible=True,
    )
    if not ranked:
        return None
    tid = ranked[0].get("coder_task_id")
    return str(tid) if isinstance(tid, str) and tid.strip() else None


def _format_finish_summary(ctx: ContextProtocol, state: Mapping[str, Any]) -> str:
    inp = ctx.inputs
    p_metric = str(inp["primary_metric"])
    p_dir = str(inp["primary_direction"])
    s_metric = str(inp["secondary_metric"])
    s_dir = str(inp["secondary_direction"])
    archs = [a for a in state.get("architectures", []) if isinstance(a, dict)]

    ranked = pareto.rank_pareto_front(
        archs,
        x_direction=s_dir,
        y_direction=p_dir,
        require_feasible=True,
    )
    if not ranked:
        return f"nas_agent finished exploring {len(archs)} architectures (0 feasible evaluations completed)."

    best = ranked[0]
    coder_tid = best.get("coder_task_id")
    tid_note = f", task={coder_tid}" if coder_tid else ""
    front_summary = ", ".join(
        f"{r['id']}({p_metric}={float(r['primary_val']):.4g}, {s_metric}={float(r['secondary_val']):.4g})"
        for r in ranked[:4]
    )
    return (
        f"nas_agent completed {len(archs)} architectures: best {best['id']} ({best.get('arch_name')}{tid_note}) "
        f"{p_metric}={float(best['primary_val']):.4g}, {s_metric}={float(best['secondary_val']):.4g}; "
        f"2D Pareto frontier ({len(ranked)}): [{front_summary}]"
    )


class NasAgent(Method):
    """Reflective Multi-Agent Git-Worktree Neural Architecture Search state machine."""

    def on_event(self, ctx: ContextProtocol, event: Event) -> list[Action]:
        state = _ensure_state(ctx)
        actions: list[Action] = []

        if isinstance(event, Started):
            actions.extend(_refill(ctx, state))
            if actions:
                ctx.headline(
                    f"[nas_agent] Started search across up to {ctx.inputs['max_architectures']} architectures "
                    f"({ctx.inputs['primary_metric']} {ctx.inputs['primary_direction']} vs "
                    f"{ctx.inputs['secondary_metric']} {ctx.inputs['secondary_direction']})",
                    notify=True,
                )
            _publish_panels(ctx, state)
            return actions

        if isinstance(event, Note):
            txt = event.text.strip()
            if txt:
                state.setdefault("pending_notes", []).append(txt)
                ctx.log(f"[nas_agent] Queued user note: {txt}")
            actions.extend(_refill(ctx, state))
            _publish_panels(ctx, state)
            return actions

        if isinstance(event, Resumed):
            actions.extend(_refill(ctx, state))
            _publish_panels(ctx, state)
            if not actions and _is_fully_drained(ctx, state):
                summary = _format_finish_summary(ctx, state)
                ctx.headline(f"[nas_agent] {summary}", notify=True)
                return [Finish("completed", summary=summary, task_id=_best_coder_task_id(ctx, state))]
            return actions

        if isinstance(event, (TaskDone, TaskFailed)):
            arch_id = str(event.task.meta.get("arch") or "")
            by_id = _arch_map(state)
            arch = by_id.get(arch_id)
            if arch is None:
                ctx.log(f"[nas_agent] Ignoring event for unknown architecture {arch_id!r}")
                _publish_panels(ctx, state)
                return []

            tname = event.task.name
            if tname == "architect":
                actions.extend(self._handle_architect_event(ctx, state, arch, event))
            elif tname == "coder":
                actions.extend(self._handle_coder_event(ctx, state, arch, event))
            elif tname == "probe":
                actions.extend(self._handle_probe_event(ctx, state, arch, event))
            elif tname == "train":
                actions.extend(self._handle_train_event(ctx, state, arch, event))
            elif tname == "reflector":
                actions.extend(self._handle_reflector_event(ctx, state, arch, event))

            # Refill synthesis pipelines whenever a slot freed up (e.g. entering async `train` or terminal state)
            actions.extend(_refill(ctx, state))
            _publish_panels(ctx, state)

            if not actions and _is_fully_drained(ctx, state):
                summary = _format_finish_summary(ctx, state)
                ctx.headline(f"[nas_agent] {summary}", notify=True)
                return [Finish("completed", summary=summary, task_id=_best_coder_task_id(ctx, state))]
            return actions

        _publish_panels(ctx, state)
        return []

    def on_finish(self, ctx: ContextProtocol, reason: str) -> None:
        state = _ensure_state(ctx)
        _publish_panels(ctx, state)

    # ------------------------------------------------------------------
    # Per-Stage Handlers
    # ------------------------------------------------------------------

    def _handle_architect_event(
        self,
        ctx: ContextProtocol,
        state: dict[str, Any],
        arch: dict[str, Any],
        event: TaskDone | TaskFailed,
    ) -> list[Action]:
        if isinstance(event, TaskFailed):
            if int(arch.get("architect_retries", 0)) < 1:
                arch["architect_retries"] = int(arch.get("architect_retries", 0)) + 1
                arch["last_architect_error"] = str(event.error)
                return [
                    Task(
                        kind="agent",
                        name="architect",
                        role="architect",
                        brief=_build_architect_brief(ctx, state, arch),
                        deliverables=["proposal.json"],
                        meta={"arch": arch["id"], "stage": "architect", "retry": arch["architect_retries"]},
                        tag=arch.get("tag"),
                    )
                ]
            # Exhausted architect retry -> fail architecture cleanly without crashing the run
            arch["stage"] = "failed"
            arch["terminal_outcome"] = "architect_failed"
            arch["failure_detail"] = str(event.error)
            return []

        raw_prop = event.json("proposal.json", default=None)
        norm = _normalize_proposal(ctx, state, arch, raw_prop, summary=event.summary)
        by_id = _arch_map(state)

        arch["arch_name"] = norm["arch_name"]
        arch["base_arch_id"] = norm["base_arch_id"]
        arch["structural_changes"] = norm["structural_changes"]
        arch["hypothesis"] = norm["hypothesis"]
        arch["expected_tradeoff"] = norm["expected_tradeoff"]
        arch["insp"] = norm["insp_ids"]

        if norm["base_arch_id"] and norm["base_arch_id"] in by_id:
            parent_arch = by_id[norm["base_arch_id"]]
            arch["gen"] = int(parent_arch.get("gen", 0)) + 1
            arch["lane"] = str(parent_arch.get("lane") or parent_arch["id"])
        else:
            arch["gen"] = 0
            arch["lane"] = arch["id"]

        arch["stage"] = "coder"
        return [_build_coder_task(ctx, state, arch, mode="implement")]

    def _handle_coder_event(
        self,
        ctx: ContextProtocol,
        state: dict[str, Any],
        arch: dict[str, Any],
        event: TaskDone | TaskFailed,
    ) -> list[Action]:
        max_retries = max(0, int(ctx.inputs["max_coder_retries"]))
        if isinstance(event, TaskFailed):
            err_txt = str(event.error)
            if int(arch.get("retry", 0)) < max_retries:
                arch["retry"] = int(arch.get("retry", 0)) + 1
                arch["stage"] = "coder"
                return [_build_coder_task(ctx, state, arch, mode="debug", debug_diagnostics=err_txt)]

            arch["failure_detail"] = f"coder failed after {arch.get('retry', 0)} retries: {err_txt}"
            arch["terminal_outcome"] = "coder_failed"
            commit_dict = _resolve_commit_dict(ctx, arch, event.commit)
            if arch.get("coder_task_id"):
                arch["stage"] = "reflecting"
                return [_build_reflector_task(ctx, state, arch, commit_dict)]
            memory.record_reflection(state["memory"], arch=arch, raw_reflection=None, commit_info=commit_dict)
            arch["stage"] = "failed"
            return []

        arch["coder_task_id"] = event.task.id
        arch.setdefault("coder_task_ids", []).append(event.task.id)
        commit_dict = _resolve_commit_dict(ctx, arch, event.commit)
        if commit_dict is not None:
            arch["commit"] = commit_dict

        impl_raw = event.json("impl.json", default=None)
        if isinstance(impl_raw, Mapping):
            tags = _clean_str_list(impl_raw.get("motif_tags"), limit=6)
            if tags:
                arch["motif_tags"] = tags
            if isinstance(impl_raw.get("summary"), str) and impl_raw["summary"].strip():
                arch["impl_summary"] = impl_raw["summary"].strip()

        arch["stage"] = "probing"
        return [_build_probe_task(ctx, arch)]

    def _handle_probe_event(
        self,
        ctx: ContextProtocol,
        state: dict[str, Any],
        arch: dict[str, Any],
        event: TaskDone | TaskFailed,
    ) -> list[Action]:
        inp = ctx.inputs
        max_retries = max(0, int(inp["max_coder_retries"]))
        p_metric = str(inp["primary_metric"])
        s_metric = str(inp["secondary_metric"])
        train_cmd = list(inp.get("train_cmd") or [])

        state["probes_total"] = int(state.get("probes_total", 0)) + 1

        # 1. Check script failure or invalid output payload
        fail_diag: str | None = None
        if isinstance(event, TaskFailed):
            parts = [f"reason={event.error.reason}"]
            if event.error.matched_line:
                parts.append(f"matched_line={event.error.matched_line!r}")
            if event.error.message:
                parts.append(f"message={event.error.message}")
            if event.exit_code is not None:
                parts.append(f"exit_code={event.exit_code}")
            fail_diag = "; ".join(parts)
        else:
            out = event.output_json
            if event.exit_code != 0:
                fail_diag = f"probe exited with non-zero code {event.exit_code}"
            elif out.get("valid") is False:
                fail_diag = f"probe reported valid=false: {out.get('error') or out}"
            elif pareto.finite_float(out.get("proxy_score")) is None:
                fail_diag = f"probe output missing finite 'proxy_score': got {dict(out)!r}"

        if fail_diag is not None:
            if int(arch.get("retry", 0)) < max_retries:
                arch["retry"] = int(arch.get("retry", 0)) + 1
                arch["stage"] = "coder"
                return [_build_coder_task(ctx, state, arch, mode="debug", debug_diagnostics=fail_diag)]

            arch["probe_passed"] = False
            arch["feasible"] = False
            arch["terminal_outcome"] = "probe_failed"
            arch["failure_detail"] = fail_diag
            _record_final_evaluation(ctx, state, arch, primary_val=None)
            commit_dict = _resolve_commit_dict(ctx, arch)
            arch["stage"] = "reflecting"
            return [_build_reflector_task(ctx, state, arch, commit_dict)]

        # 2. Valid probe output -> extract hardware & proxy metrics
        assert isinstance(event, TaskDone)
        out = event.output_json
        state["probes_passed"] = int(state.get("probes_passed", 0)) + 1
        arch["probe_passed"] = True

        params_v = pareto.finite_float(out.get("params"))
        lat_v = pareto.finite_float(out.get("latency_ms"))
        proxy_v = float(pareto.finite_float(out.get("proxy_score")) or 0.0)
        sec_v = pareto.finite_float(out.get(s_metric))
        if sec_v is None and s_metric == "params":
            sec_v = params_v
        elif sec_v is None and s_metric in ("latency_ms", "latency"):
            sec_v = lat_v

        arch["params"] = int(params_v) if (params_v is not None and params_v.is_integer()) else params_v
        arch["latency_ms"] = lat_v
        arch["proxy_score"] = proxy_v
        if sec_v is not None:
            arch["secondary_val"] = sec_v

        # 3. Check Hardware Constraints & Proxy Gate
        max_params = float(inp["max_params"])
        max_lat = float(inp["max_latency_ms"])
        proxy_thr = float(inp["proxy_threshold"])

        constraint_violations: list[str] = []
        proxy_violations: list[str] = []

        if max_params > 0:
            if params_v is None:
                constraint_violations.append(f"missing 'params' required by max_params={max_params:g}")
            elif params_v > max_params:
                constraint_violations.append(f"params {params_v:g} > max_params {max_params:g}")

        if max_lat > 0:
            if lat_v is None:
                constraint_violations.append(f"missing 'latency_ms' required by max_latency_ms={max_lat:g}")
            elif lat_v > max_lat:
                constraint_violations.append(f"latency_ms {lat_v:g} > max_latency_ms {max_lat:g}")

        if proxy_v < proxy_thr:
            proxy_violations.append(f"proxy_score {proxy_v:g} < proxy_threshold {proxy_thr:g}")

        all_violations = constraint_violations + proxy_violations
        if all_violations:
            arch["feasible"] = False
            arch["gate_passed"] = False
            arch["rejection_reasons"] = all_violations
            arch["terminal_outcome"] = "constraint_rejected" if constraint_violations else "proxy_rejected"
            if not train_cmd:
                maybe_pri = pareto.finite_float(out.get(p_metric))
                if maybe_pri is not None:
                    arch["primary_val"] = maybe_pri
            _record_final_evaluation(ctx, state, arch, primary_val=None)
            commit_dict = _resolve_commit_dict(ctx, arch)
            arch["stage"] = "reflecting"
            return [_build_reflector_task(ctx, state, arch, commit_dict)]

        # 4. Gate passed!
        arch["feasible"] = True
        arch["gate_passed"] = True

        if train_cmd:
            # Launch detached async `train` script task! `_refill` in `on_event` immediately runs next `architect`!
            arch["stage"] = "training"
            return [_build_train_task(ctx, arch)]

        # Probe-only mode (`train_cmd == []`): `probe` serves as terminal evaluation
        pri_v = pareto.finite_float(out.get(p_metric))
        if pri_v is None:
            pri_v = proxy_v
        _record_final_evaluation(ctx, state, arch, primary_val=pri_v)
        commit_dict = _resolve_commit_dict(ctx, arch)
        arch["stage"] = "reflecting"
        return [_build_reflector_task(ctx, state, arch, commit_dict)]

    def _handle_train_event(
        self,
        ctx: ContextProtocol,
        state: dict[str, Any],
        arch: dict[str, Any],
        event: TaskDone | TaskFailed,
    ) -> list[Action]:
        inp = ctx.inputs
        p_metric = str(inp["primary_metric"])
        s_metric = str(inp["secondary_metric"])

        if isinstance(event, TaskFailed):
            parts = [f"reason={event.error.reason}"]
            if event.error.matched_line:
                parts.append(f"matched_line={event.error.matched_line!r}")
            if event.error.message:
                parts.append(f"message={event.error.message}")
            arch["feasible"] = False
            arch["terminal_outcome"] = "train_failed"
            arch["failure_detail"] = "; ".join(parts)
            _record_final_evaluation(ctx, state, arch, primary_val=None)
            commit_dict = _resolve_commit_dict(ctx, arch)
            arch["stage"] = "reflecting"
            return [_build_reflector_task(ctx, state, arch, commit_dict)]

        out = event.output_json
        # Allow train output to refine secondary_metric / params / latency_ms if reported
        t_params = pareto.finite_float(out.get("params"))
        if t_params is not None:
            arch["params"] = int(t_params) if t_params.is_integer() else t_params
        t_lat = pareto.finite_float(out.get("latency_ms"))
        if t_lat is not None:
            arch["latency_ms"] = t_lat
        t_sec = pareto.finite_float(out.get(s_metric))
        if t_sec is not None:
            arch["secondary_val"] = t_sec

        pri_v = pareto.finite_float(out.get(p_metric))
        if pri_v is None:
            arch["feasible"] = False
            arch["terminal_outcome"] = "train_failed"
            arch["failure_detail"] = f"train output missing finite primary_metric {p_metric!r}: got {dict(out)!r}"
            _record_final_evaluation(ctx, state, arch, primary_val=None)
        else:
            state["trains_completed"] = int(state.get("trains_completed", 0)) + 1
            _record_final_evaluation(ctx, state, arch, primary_val=pri_v)

        commit_dict = _resolve_commit_dict(ctx, arch)
        arch["stage"] = "reflecting"
        return [_build_reflector_task(ctx, state, arch, commit_dict)]

    def _handle_reflector_event(
        self,
        ctx: ContextProtocol,
        state: dict[str, Any],
        arch: dict[str, Any],
        event: TaskDone | TaskFailed,
    ) -> list[Action]:
        raw_refl = event.json("reflection.json", default=None) if isinstance(event, TaskDone) else None
        commit_dict = _resolve_commit_dict(ctx, arch)
        memory.record_reflection(
            state["memory"],
            arch=arch,
            raw_reflection=raw_refl,
            commit_info=commit_dict,
        )

        outcome = str(arch.get("terminal_outcome") or "")
        if arch.get("feasible") is True and pareto.finite_float(arch.get("primary_val")) is not None:
            arch["stage"] = "completed"
        elif outcome in ("constraint_rejected", "proxy_rejected"):
            arch["stage"] = "rejected"
        else:
            arch["stage"] = "failed"
        return []


__all__ = ["NasAgent", "PROBE_ABORT_REGEX"]
