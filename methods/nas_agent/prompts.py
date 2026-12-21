"""Proposal normalization, commit helpers, and task/brief builders for ``nas_agent``."""

from __future__ import annotations

import re
from collections.abc import Mapping
from typing import Any

from grove.api import CommitInfo, ContextProtocol, Task

from . import memory, pareto

PROBE_ABORT_REGEX: tuple[str, ...] = (
    r"CUDA out of memory",
    r"OutOfMemoryError",
    r"(?:loss|grad)[\s:=]+(?:nan|NaN|inf)",
    r"RuntimeError: NCCL",
)

_ARCH_ID_MENTION_RE = re.compile(r"\b(a[0-9]{4})\b", re.IGNORECASE)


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


def _resolve_commit_dict(
    ctx: ContextProtocol,
    arch: Mapping[str, Any],
    event_commit: CommitInfo | None = None,
) -> dict[str, Any] | None:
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


def _format_explored_history_block(
    archs: list[dict[str, Any]],
    current_id: Any,
    p_metric: str,
    s_metric: str,
) -> str:
    history_lines: list[str] = []
    for prev in archs:
        if prev.get("id") == current_id:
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
            (f"{p_metric}={pv:.4g}" if pv is not None else "unscored")
            + (f", {s_metric}={sv:.4g}" if sv is not None else "")
            + (f", proxy={prx:.3g}" if prx is not None else "")
        )
        history_lines.append(
            f"- {pid} ({pname}) | base={pbase} | stage={pstage} | can_branch={has_wt} | {metrics_str}"
        )
    return "\n".join(history_lines[-16:]) if history_lines else "None yet (this is the first architecture)."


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

    history_block = _format_explored_history_block(archs, arch.get("id"), p_metric, s_metric)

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
        retry_note = (
            f"\n## Previous Proposal Attempt Failed\nError: {arch['last_architect_error']}\n"
            "Fix the deliverable format and call grove_done.\n"
        )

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


def _pick_pareto_fallback_base(ctx: ContextProtocol, committed: list[dict[str, Any]]) -> str:
    ranked_front = pareto.rank_pareto_front(
        committed,
        x_direction=str(ctx.inputs["secondary_direction"]),
        y_direction=str(ctx.inputs["primary_direction"]),
        require_feasible=True,
    )
    pool = ranked_front if ranked_front else committed
    return str(ctx.rng.choice(pool)["id"])


def _resolve_proposal_base_id(
    ctx: ContextProtocol,
    committed: list[dict[str, Any]],
    arch: Mapping[str, Any],
    payload: Mapping[str, Any],
    *,
    is_valid_dict: bool,
) -> str | None:
    committed_by_id = {str(a["id"]): a for a in committed}
    raw_base = payload.get("base_arch_id")
    explicit_null = "base_arch_id" in payload and raw_base is None

    if isinstance(raw_base, str) and raw_base.strip():
        cand_base = raw_base.strip().lower()
        if cand_base in ("head", "root", "none", "null"):
            return None
        if cand_base in committed_by_id:
            return cand_base
        if committed:
            return _pick_pareto_fallback_base(ctx, committed)
        return None

    if explicit_null:
        return None
    note_hint = arch.get("note_base_hint")
    if isinstance(note_hint, str) and note_hint in committed_by_id:
        return note_hint
    if not is_valid_dict and committed:
        return _pick_pareto_fallback_base(ctx, committed)
    return None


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
    resolved_base_id = _resolve_proposal_base_id(
        ctx, committed, arch, payload, is_valid_dict=is_valid_dict
    )

    raw_name = payload.get("arch_name")
    if isinstance(raw_name, str) and raw_name.strip():
        arch_name = raw_name.strip()[:64]
    else:
        arch["proposal_fallback"] = True
        arch_name = f"FallbackMotif_{arch['id']}"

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
                f"{inp['primary_metric']} ({inp['primary_direction']}) "
                f"vs {inp['secondary_metric']} ({inp['secondary_direction']})"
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


def _resolve_coder_workdir(state: Mapping[str, Any], arch: Mapping[str, Any], mode: str) -> dict[str, Any]:
    if mode == "debug" and isinstance(arch.get("coder_task_id"), str) and arch["coder_task_id"]:
        last_coder_tid = str(arch["coder_task_id"])
        return {"from": f"task:{last_coder_tid}", "parents": [last_coder_tid]}

    by_id = _arch_map(state)
    base_id = arch.get("base_arch_id")
    base_arch = by_id.get(str(base_id)) if isinstance(base_id, str) else None
    base_coder_tid = str(base_arch["coder_task_id"]) if (base_arch and base_arch.get("coder_task_id")) else None
    if not base_coder_tid:
        return {"from": "HEAD", "parents": []}

    parents = [base_coder_tid]
    for insp_id in arch.get("insp", ()):
        insp_arch = by_id.get(str(insp_id))
        if insp_arch and insp_arch.get("coder_task_id"):
            itid = str(insp_arch["coder_task_id"])
            if itid not in parents:
                parents.append(itid)
    return {"from": f"task:{base_coder_tid}", "parents": parents}


def _build_coder_task(
    ctx: ContextProtocol,
    state: Mapping[str, Any],
    arch: dict[str, Any],
    *,
    mode: str,
    debug_diagnostics: str = "",
) -> Task:
    inp = ctx.inputs
    workdir = _resolve_coder_workdir(state, arch, mode)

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
        f"1. Edit architecture code directly inside your isolated Git worktree "
        f"(never edit protected evaluation scripts).\n"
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
        meta={"arch": arch["id"], "stage": "coder", "mode": mode, "retry": int(arch.get("retry", 0))},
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
        watch={"abort_regex": list(PROBE_ABORT_REGEX), "idle_timeout": str(inp["idle_timeout"])},
        meta={"arch": arch["id"], "stage": "probe", "retry": int(arch.get("retry", 0)), "coder_task_id": coder_tid},
        tag=arch.get("tag"),
    )


def _build_train_task(ctx: ContextProtocol, arch: Mapping[str, Any]) -> Task:
    inp = ctx.inputs
    coder_tid = str(arch["coder_task_id"])
    train_res = dict(inp["train_resources"]) if inp.get("train_resources") else None
    watch_cfg: dict[str, Any] = {"abort_regex": list(PROBE_ABORT_REGEX), "idle_timeout": str(inp["idle_timeout"])}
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
        meta={"arch": arch["id"], "stage": "train", "coder_task_id": coder_tid},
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

    parent_note = "Root architecture (branched from HEAD)"
    base_id = arch.get("base_arch_id")
    by_id = _arch_map(state)
    if isinstance(base_id, str) and base_id in by_id:
        base_arch = by_id[base_id]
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
