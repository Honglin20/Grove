"""Proposal normalization, commit helpers, and task/brief builders for ``nas_agent``."""

from __future__ import annotations

import json
import re
from collections.abc import Mapping
from typing import Any

from grove.api import EXPERIMENT_RUNNER_ARGV, CommitInfo, ContextProtocol, Task, thaw_json_value

from . import memory, pareto
from .metrics import target_rules, targets_text

PROBE_ABORT_REGEX: tuple[str, ...] = (
    r"CUDA out of memory",
    r"OutOfMemoryError",
    r"(?:loss|grad)[\s:=]+(?:nan|NaN|inf)",
    r"RuntimeError: NCCL",
)

_ARCH_ID_MENTION_RE = re.compile(r"\b(a[0-9]{4})\b", re.IGNORECASE)
_RUNNER_ARGV = EXPERIMENT_RUNNER_ARGV
_POISON_OUTCOMES = frozenset({"probe_failed", "coder_failed", "train_failed", "abandoned", "architect_failed"})

# How the run's baseline is named by where it was measured
BASELINE_LABELS: dict[str, str] = {
    "probe": "基线：未改动的代码",
    "prepare": "基线：起始代码",
    "configured": "基线：已配置",
}


def _watch_of(ctx: ContextProtocol, patterns_key: str) -> dict[str, Any]:
    """What every evaluation job is watched for: the aborts that end it, when it has gone quiet, and the metric
    patterns the run declared for what it prints."""
    watch: dict[str, Any] = {"abort_regex": list(PROBE_ABORT_REGEX), "idle_timeout": str(ctx.inputs["idle_timeout"])}
    patterns = [str(item) for item in thaw_json_value(ctx.inputs.get(patterns_key) or ())]
    if patterns:
        watch["metrics_regex"] = patterns
    return watch


def _targets_section(ctx: ContextProtocol, state: Mapping[str, Any]) -> str:
    """What a candidate has to reach beyond the fixed limits: the baseline's line and the two rules, as written
    for the agents who propose and implement one."""
    baseline = state.get("baseline")
    lines: list[str] = []
    said = targets_text(baseline)
    if said:
        lines.append(f"- Baseline (the code the run started from): {said}")
    p_metric, p_dir, s_metric, s_dir = effective_metrics(ctx, state)
    rules = target_rules(baseline, ctx.inputs, p_metric, p_dir, s_metric, s_dir)
    for metric, target, direction, why in rules.values():
        sign = ">=" if direction == "max" else "<="
        lines.append(f"- {metric} {sign} {target:.6g} (must reach; {why})")
    return "\n".join(lines) + "\n" if lines else ""


def is_research_contract(inputs: Mapping[str, Any]) -> bool:
    has_probe = bool(list(inputs.get("probe_cmd") or []))
    ev = [str(x) for x in (inputs.get("evaluator") or ())]
    return (not has_probe) and ("{output_dir}" in ev)


def effective_metrics(ctx: ContextProtocol, state: Mapping[str, Any]) -> tuple[str, str, str, str]:
    inp = ctx.inputs
    p_m = str(state.get("effective_primary_metric") or inp["primary_metric"])
    p_d = str(state.get("effective_primary_direction") or inp["primary_direction"])
    s_m = str(state.get("effective_secondary_metric") or inp["secondary_metric"])
    s_d = str(state.get("effective_secondary_direction") or inp["secondary_direction"])
    return p_m, p_d, s_m, s_d


def effective_max_architectures(ctx: ContextProtocol, state: Mapping[str, Any]) -> int:
    rctx = state.get("research_ctx")
    if isinstance(rctx, Mapping):
        lim = (rctx.get("limits") or {}).get("max_proposals")
        if isinstance(lim, int) and lim > 0:
            return lim
    return max(1, int(ctx.inputs["max_architectures"]))


def has_two_stage_train(ctx: ContextProtocol, state: Mapping[str, Any]) -> bool:
    if list(ctx.inputs.get("train_cmd") or []):
        return True
    if state.get("research_mode"):
        profiles = ctx.inputs.get("profiles") or {}
        return isinstance(profiles, Mapping) and len(profiles) >= 2
    return False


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


def _is_branchable_arch(arch: Mapping[str, Any]) -> bool:
    """Exclude poison-pill crashed/unverified snapshots while retaining Pareto and Stepping-Stone parents."""
    if not isinstance(arch.get("coder_task_id"), str) or not arch["coder_task_id"]:
        return False
    if arch.get("probe_passed") is False:
        return False
    return str(arch.get("terminal_outcome") or "") not in _POISON_OUTCOMES


def _committed_architectures(state: Mapping[str, Any]) -> list[dict[str, Any]]:
    return [a for a in state.get("architectures", []) if isinstance(a, dict) and _is_branchable_arch(a)]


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
        pname = prev.get("arch_name") or "unnamed"
        pbase = prev.get("base_arch_id") or "HEAD"
        pstage = prev.get("stage")
        has_wt = "yes" if _is_branchable_arch(prev) else "no"
        ss_flag = " [STEPPING-STONE]" if prev.get("is_stepping_stone") else ""
        pv = pareto.finite_float(prev.get("primary_val"))
        sv = pareto.finite_float(prev.get("secondary_val"))
        prx = pareto.finite_float(prev.get("proxy_score"))
        metrics_str = (
            (f"{p_metric}={pv:.4g}" if pv is not None else "unscored")
            + (f", {s_metric}={sv:.4g}" if sv is not None else "")
            + (f", proxy={prx:.3g}" if prx is not None else "")
        )
        history_lines.append(
            f"- {pid} ({pname}){ss_flag} | base={pbase} | stage={pstage} | can_branch={has_wt} | {metrics_str}"
        )
    return "\n".join(history_lines[-16:]) if history_lines else "None yet (this is the first architecture)."


def _research_context_section(ctx: ContextProtocol, state: Mapping[str, Any]) -> str:
    rctx = state.get("research_ctx")
    if not isinstance(rctx, Mapping):
        return ""
    lines = ["\n## Empirical Baseline, Seed Noise Floor & Research Protocol"]
    if rctx.get("baseline"):
        b_str = json.dumps(rctx["baseline"], ensure_ascii=False)
        lines.append(f"- Measured Baseline (`baseline/result.json`): `{b_str}`")
    if rctx.get("baseline_std"):
        s_str = json.dumps(rctx["baseline_std"], ensure_ascii=False)
        lines.append(f"- Baseline Seed Noise Floor ($\\sigma_0$): `{s_str}`")
    if rctx.get("fixed"):
        lines.append(f"- Frozen Read-Only Paths: `{rctx['fixed']}`")
    guidance = str(ctx.inputs.get("guidance") or "").strip()
    if guidance:
        lines.append(f"- Initial Guidance: {guidance}")
    body = str(rctx.get("research_body") or "").strip()
    if body:
        lines.append(f"\n### `research.md` Specification\n{body[:2400]}")
    return "\n".join(lines) + "\n"


def _build_architect_brief(ctx: ContextProtocol, state: Mapping[str, Any], arch: Mapping[str, Any]) -> str:
    inp = ctx.inputs
    p_metric, p_dir, s_metric, s_dir = effective_metrics(ctx, state)
    max_params = float(inp["max_params"])
    max_lat = float(inp["max_latency_ms"])
    proxy_thr = float(inp["proxy_threshold"])
    goal_txt = str(inp.get("goal") or "").strip() or str(
        ((state.get("research_ctx") or {}).get("limits") or {}).get("title") or "See research.md protocol below"
    )

    archs: list[dict[str, Any]] = state.get("architectures", [])
    pareto_txt = pareto.summarize_pareto_for_prompt(
        archs,
        primary_metric=p_metric,
        primary_direction=p_dir,
        secondary_metric=s_metric,
        secondary_direction=s_dir,
    )
    stones_txt = pareto.summarize_stepping_stones_for_prompt(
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
        f"# First-Principles Structural Hypothesis Request — {arch['id']}\n\n"
        f"## Search Goal\n{goal_txt}\n\n"
        f"## Multi-Objective Targets & Hardware Gates\n"
        f"- Primary Objective: `{p_metric}` (direction: `{p_dir}`)\n"
        f"- Secondary Objective: `{s_metric}` (direction: `{s_dir}`)\n"
        f"- Hardware & Proxy Gates: {', '.join(constraints)}\n"
        f"{_targets_section(ctx, state)}"
        f"{_research_context_section(ctx, state)}{note_section}{retry_note}\n"
        f"## 2D Pareto Frontier Summary\n{pareto_txt}\n\n"
        f"## Stepping-Stone Breakthrough Pool\n{stones_txt}\n\n"
        f"## Structural Attribution Memory\n{mem_txt}\n\n"
        f"## Explored Architectures (`can_branch=yes` may be used as `base_arch_id`)\n{history_block}\n\n"
        f"## Deliverable Contract (`proposal.json` in task directory)\n"
        f"Write valid JSON to `proposal.json` with keys:\n"
        f'- `"arch_name"`: concise descriptive mechanism name\n'
        f'- `"base_arch_id"`: existing `aXXXX` ID with `can_branch=yes`, or `null` to branch from `HEAD`\n'
        f'- `"inspiration_arch_ids"`: optional list (up to 2) of `can_branch=yes` IDs to hybridize\n'
        f'- `"structural_changes"`: non-empty list of concrete structural code modifications\n'
        f'- `"hypothesis"`: falsifiable causal explanation targeting an empirical bottleneck\n'
        f'- `"expected_tradeoff"`: expected impact on `{p_metric}`, `{s_metric}`, and latency\n'
    )


def _pick_pareto_fallback_base(
    ctx: ContextProtocol,
    state: Mapping[str, Any],
    committed: list[dict[str, Any]],
) -> str:
    _, p_dir, _, s_dir = effective_metrics(ctx, state)
    ranked_front = pareto.rank_pareto_front(
        committed,
        x_direction=s_dir,
        y_direction=p_dir,
        require_feasible=True,
    )
    stone_ids = pareto.stepping_stone_ids(committed, secondary_direction=s_dir, primary_direction=p_dir)
    front_ids = {str(r["id"]) for r in ranked_front}
    stones = [c for c in committed if str(c["id"]) in (stone_ids - front_ids)]
    pool = [*ranked_front, *stones] if (ranked_front or stones) else committed
    return str(ctx.rng.choice(pool)["id"])


def _resolve_proposal_base_id(
    ctx: ContextProtocol,
    state: Mapping[str, Any],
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
            return _pick_pareto_fallback_base(ctx, state, committed)
        return None

    if explicit_null:
        return None
    note_hint = arch.get("note_base_hint")
    if isinstance(note_hint, str) and note_hint in committed_by_id:
        return note_hint
    if not is_valid_dict and committed:
        return _pick_pareto_fallback_base(ctx, state, committed)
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
    p_metric, p_dir, s_metric, s_dir = effective_metrics(ctx, state)
    committed = _committed_architectures(state)
    committed_by_id = {str(a["id"]): a for a in committed}

    is_valid_dict = isinstance(raw, Mapping)
    if not is_valid_dict:
        arch["proposal_fallback"] = True
        ctx.log(f"[nas_agent] {arch['id']} malformed proposal.json; synthesizing deterministic fallback proposal")

    payload: Mapping[str, Any] = raw if isinstance(raw, Mapping) else {}
    resolved_base_id = _resolve_proposal_base_id(
        ctx, state, committed, arch, payload, is_valid_dict=is_valid_dict
    )

    raw_name = payload.get("arch_name")
    if isinstance(raw_name, str) and raw_name.strip():
        arch_name = raw_name.strip()[:64]
    else:
        arch["proposal_fallback"] = True
        arch_name = f"FallbackHypothesis_{arch['id']}"

    changes = _clean_str_list(payload.get("structural_changes"), limit=8)
    if not changes:
        note_txt = str(arch.get("user_note") or "").strip()
        if note_txt:
            changes = [f"Implement user-requested structural hypothesis: {note_txt}"]
        elif summary.strip():
            changes = [f"Implement structural hypothesis: {summary.strip()}"]
        else:
            changes = [
                f"Diagnose dominant critical-path bottleneck and apply targeted structural change optimizing "
                f"{p_metric} ({p_dir}) vs {s_metric} ({s_dir})"
            ]

    raw_hyp = payload.get("hypothesis")
    hypothesis = (
        raw_hyp.strip()
        if isinstance(raw_hyp, str) and raw_hyp.strip()
        else "Test targeted critical-path structural hypothesis along the 2D trade-off frontier."
    )

    raw_trade = payload.get("expected_tradeoff")
    expected_tradeoff = (
        raw_trade.strip()
        if isinstance(raw_trade, str) and raw_trade.strip()
        else f"Improve {p_metric} while optimizing {s_metric} within hardware constraints."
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


def _inspiration_section(state: Mapping[str, Any], arch: Mapping[str, Any]) -> str:
    insp_ids = list(arch.get("insp") or ())
    if not insp_ids:
        return ""
    by_id = _arch_map(state)
    lines = ["\n## Cross-Branch Inspiration References"]
    for iid in insp_ids:
        iarch = by_id.get(str(iid))
        if not iarch:
            continue
        ichanges = "; ".join(str(x) for x in (iarch.get("structural_changes") or ())[:3]) or "n/a"
        ipatch = ((iarch.get("commit") or {}).get("patch_path")) or "n/a"
        lines.append(f"- `{iid}` (`{iarch.get('arch_name')}`): changes={ichanges} | patch=`{ipatch}`")
    return "\n".join(lines) + "\n"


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
    goal_txt = str(inp.get("goal") or "").strip() or str(
        ((state.get("research_ctx") or {}).get("limits") or {}).get("title") or "See research.md protocol"
    )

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
            f"Diagnose and repair the root cause inside this branched Git worktree (removing any stray untracked "
            f"files) while preserving the core structural hypothesis.\n"
        )

    brief = (
        f"# Architecture Code Synthesis — {arch['id']} (`{arch.get('arch_name')}`) [mode={mode}]\n\n"
        f"## Search Goal\n{goal_txt}\n\n"
        f"## Architectural Proposal\n"
        f"- Architecture Name: `{arch.get('arch_name')}`\n"
        f"- Base Parent: `{arch.get('base_arch_id') or 'HEAD'}`\n"
        f"- Hypothesis: {arch.get('hypothesis')}\n"
        f"- Expected Trade-off: {arch.get('expected_tradeoff')}\n"
        f"- Hardware & Proxy Constraints: {', '.join(constraints)}\n"
        f"{_inspiration_section(state, arch)}"
        f"{_targets_section(ctx, state).rstrip()}"
        f"\n## Required Structural Changes\n{changes_bullet}\n"
        f"{debug_block}"
        f"## Deliverable Contract\n"
        f"1. Edit source code cleanly inside your isolated Git worktree "
        f"(leave zero untracked temporary files; never edit frozen evaluation files).\n"
        f"2. Do **NOT** run the full `probe_cmd`, `train_cmd`, or multi-epoch `evaluator` inside this turn — "
        f"Grove schedules formal evaluation immediately after check-in. Run only sub-second import / 1-batch "
        f"forward & shape sanity checks.\n"
        f"3. Write `impl.json` in your task directory (`{{action: \"evaluate\"|\"abandon\", arch_name, mode, "
        f"modified_files, motif_tags, summary, report}}`).\n"
        f"4. Call `grove_done` before ending your turn.\n"
    )

    return Task(
        kind="agent",
        name="coder",
        role="coder",
        title=_coder_title(arch, mode),
        brief=brief,
        deliverables=["impl.json"],
        workdir=workdir,
        meta={"arch": arch["id"], "stage": "coder", "mode": mode, "retry": int(arch.get("retry", 0))},
        tag=arch.get("tag"),
    )


def _coder_title(arch: Mapping[str, Any], mode: str) -> str:
    if mode == "debug":
        return f"修复方案 {arch.get('order', 0)} 的实现（第 {int(arch.get('retry', 0))} 次）"
    return f"实现方案 {arch.get('order', 0)}（{arch.get('arch_name')}）"


def _runner_eval_task(
    ctx: ContextProtocol,
    state: Mapping[str, Any],
    arch: Mapping[str, Any],
    *,
    task_name: str,
    profile_name: str | None,
    resources: dict[str, Any] | None,
    timeout: Any,
) -> Task:
    rctx = state["research_ctx"]
    profiles = thaw_json_value(ctx.inputs.get("profiles") or {})
    params = list(profiles[profile_name]) if (profile_name and profile_name in profiles) else []
    commit_sha = ((arch.get("commit") or {}).get("head_commit")) if isinstance(arch.get("commit"), Mapping) else None
    req = {
        "number": 1,
        "argv": thaw_json_value(ctx.inputs["evaluator"]),
        "parameters": params,
        "root": rctx["root"],
        "commit": commit_sha,
        "fixed": rctx["fixed"],
        "spec": ctx.inputs["spec"],
    }
    coder_tid = str(arch["coder_task_id"])
    return Task(
        kind="script",
        name=task_name,
        title=_evaluation_title(arch, task_name),
        argv=[*_RUNNER_ARGV, "evaluate"],
        workdir={"from": f"task:{coder_tid}", "parents": [coder_tid]},
        resources=resources if resources else None,
        timeout=timeout,
        watch=_watch_of(ctx, "probe_metrics_regex" if task_name == "probe" else "train_metrics_regex"),
        env={"GROVE_EXPERIMENT_REQUEST": json.dumps(req, ensure_ascii=False)},
        meta={"arch": arch["id"], "stage": task_name, "retry": int(arch.get("retry", 0)), "coder_task_id": coder_tid},
        tag=arch.get("tag"),
    )


def _evaluation_title(arch: Mapping[str, Any], task_name: str) -> str:
    """``评估方案 3（第 2 次）`` or ``训练方案 3（name）``: what this evaluation of a candidate is."""
    order = int(arch.get("order") or 0)
    if task_name == "train":
        return f"训练方案 {order}（{arch.get('arch_name')}）"
    started = int(arch.get("probes_started") or 0) + 1
    if isinstance(arch, dict):
        arch["probes_started"] = started
    return f"评估方案 {order}（第 {started} 次）"


def _build_probe_task(ctx: ContextProtocol, arch: Mapping[str, Any]) -> Task:
    inp = ctx.inputs
    state = ctx.state
    probe_res = dict(inp["probe_resources"] or inp.get("eval_resources") or {})
    if state.get("research_mode"):
        profiles = inp.get("profiles") or {}
        prof_name: str | None = None
        if isinstance(profiles, Mapping) and profiles:
            prof_name = "quick" if "quick" in profiles else next(iter(profiles))
        return _runner_eval_task(
            ctx,
            state,
            arch,
            task_name="probe",
            profile_name=prof_name,
            resources=probe_res or None,
            timeout=str(inp["probe_timeout"]),
        )
    coder_tid = str(arch["coder_task_id"])
    legacy_res = dict(inp["probe_resources"]) if inp.get("probe_resources") else None
    return Task(
        kind="script",
        name="probe",
        title=_evaluation_title(arch, "probe"),
        argv=[str(x) for x in inp["probe_cmd"]],
        cwd=f"task:{coder_tid}",
        resources=legacy_res,
        timeout=str(inp["probe_timeout"]),
        watch=_watch_of(ctx, "probe_metrics_regex"),
        meta={"arch": arch["id"], "stage": "probe", "retry": int(arch.get("retry", 0)), "coder_task_id": coder_tid},
        tag=arch.get("tag"),
    )


def _build_train_task(ctx: ContextProtocol, arch: Mapping[str, Any]) -> Task:
    inp = ctx.inputs
    state = ctx.state
    if state.get("research_mode") and not list(inp.get("train_cmd") or []):
        profiles = inp.get("profiles") or {}
        prof_keys = list(profiles.keys())
        prof_name = "full" if "full" in profiles else (prof_keys[-1] if prof_keys else None)
        train_res = dict(inp.get("eval_resources") or inp.get("train_resources") or {})
        lim_to = ((state.get("research_ctx") or {}).get("limits") or {}).get("evaluation_timeout_seconds")
        timeout_val: Any = float(lim_to) if isinstance(lim_to, (int, float)) else str(inp["train_timeout"])
        return _runner_eval_task(
            ctx,
            state,
            arch,
            task_name="train",
            profile_name=prof_name,
            resources=train_res or None,
            timeout=timeout_val,
        )
    coder_tid = str(arch["coder_task_id"])
    train_res_leg = dict(inp["train_resources"]) if inp.get("train_resources") else None
    watch_cfg = _watch_of(ctx, "train_metrics_regex")
    out_regex = str(inp.get("train_output_regex") or "").strip()
    if out_regex:
        watch_cfg["output_regex"] = out_regex

    return Task(
        kind="script",
        name="train",
        title=_evaluation_title(arch, "train"),
        argv=[str(x) for x in inp["train_cmd"]],
        cwd=f"task:{coder_tid}",
        resources=train_res_leg,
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
    p_metric, _, s_metric, _ = effective_metrics(ctx, state)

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
        f"- On 2D Pareto Frontier: `{bool(arch.get('on_pareto_front', False))}` | "
        f"Stepping-Stone: `{bool(arch.get('is_stepping_stone', False))}`\n"
        + (f"- Gate Violations: {rejections}\n" if rejections else "")
        + (f"- Failure Diagnostics: {failure_detail}\n" if failure_detail else "")
        + "\n## Deliverable Contract (`reflection.json` in task directory)\n"
        "Write valid JSON `{arch_id, outcome, motif_tags, structural_attribution, "
        "actionable_rule, report, confidence}` to `reflection.json` and call `grove_done`.\n"
    )

    return Task(
        kind="agent",
        name="reflector",
        role="reflector",
        title=f"复盘方案 {int(arch.get('order') or 0)}",
        brief=brief,
        deliverables=["reflection.json"],
        meta={"arch": arch["id"], "stage": "reflector"},
        tag=arch.get("tag"),
    )
