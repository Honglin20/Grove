"""First-principles orthogonal inquiry slots, scoring helpers, and brief builders for Greedy."""

from __future__ import annotations

import json
import math
import re
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any, Final

from grove.api import ContextProtocol

_CAND_MENTION_RE: Final[re.Pattern[str]] = re.compile(r"\b(c\d{4,})\b")
_MAX_RECENT_ANCHOR_FAILURES: Final[int] = 32
_MAX_BRIEF_FAILURES: Final[int] = 6
_NAME_CAP: Final[int] = 40
_SUMMARY_CAP: Final[int] = 120

# Orthogonal inquiry slots (domain-neutral scientific lenses rather than hardcoded operator recipes).
MUTATION_FOCI: Final[tuple[tuple[str, str], ...]] = (
    (
        "primary_bottleneck",
        "Primary Empirical Bottleneck: Diagnose the #1 dominant cost, latency, or quality bottleneck from anchor "
        "evidence/profiling and test a direct structural hypothesis.",
    ),
    (
        "secondary_bottleneck",
        "Orthogonal Secondary Bottleneck: Target an independent secondary bottleneck path so sibling hypotheses "
        "do not collide on the same module.",
    ),
    (
        "structural_topology",
        "Dataflow & Structural Topology: Re-organize stage composition, connectivity, or computation graph "
        "critical path while preserving external I/O contracts.",
    ),
    (
        "capacity_reallocation",
        "Representational Capacity Re-allocation: Shift capacity away from low-sensitivity stages toward "
        "high-sensitivity bottleneck stages.",
    ),
    (
        "critical_path_reduction",
        "Critical-Path & Redundancy Elimination: Remove or fuse non-contributing operations on the critical path "
        "to improve efficiency without degrading task quality.",
    ),
    (
        "causal_ablation",
        "Atomic Causal Isolation: Test a minimal, clean single-mechanism structural change to establish "
        "unambiguous credit assignment above baseline seed noise.",
    ),
)

_FOCUS_DESCRIPTIONS: Final[dict[str, str]] = dict(MUTATION_FOCI)

_FOCUS_LABELS: Final[dict[str, str]] = {
    "primary_bottleneck": "主瓶颈突破",
    "secondary_bottleneck": "次瓶颈正交探索",
    "structural_topology": "拓扑与数据流重构",
    "capacity_reallocation": "容量重分配",
    "critical_path_reduction": "关键路径消减",
    "causal_ablation": "单变量因果验证",
    "user_note": "人工指定",
}

_OUTCOME_LABELS: Final[dict[str, str]] = {
    "accepted": "选中",
    "rejected": "落选",
    "abandoned": "主动止损",
    "failed": "失败",
}


def is_research_contract(inputs: Mapping[str, Any]) -> bool:
    """Return True when ``evaluator`` uses the unified ``{output_dir}`` contract."""
    ev = inputs.get("evaluator") or ()
    return "{output_dir}" in [str(x) for x in ev]


def effective_score_key(ctx: ContextProtocol) -> str:
    return str(ctx.state.get("effective_score_key") or ctx.inputs.get("score_key") or "fitness")


def effective_direction(ctx: ContextProtocol) -> str:
    return str(ctx.state.get("effective_direction") or ctx.inputs.get("direction") or "max")


def effective_use_worktree(ctx: ContextProtocol) -> bool:
    return bool(ctx.state.get("research_mode") or ctx.inputs.get("use_worktree"))


def _extract_score(output_json: Mapping[str, Any], score_key: str) -> float | None:
    """Extract a finite numeric scalar for ``score_key`` from direct or nested ``metrics.primary`` payloads."""
    raw = output_json.get(score_key)
    if raw is None and isinstance(output_json.get("metrics"), Mapping):
        m_obj = output_json["metrics"]
        if isinstance(m_obj.get("primary"), Mapping):
            raw = m_obj["primary"].get(score_key)
        if raw is None:
            raw = m_obj.get(score_key)
    if not isinstance(raw, bool) and isinstance(raw, (int, float)) and math.isfinite(float(raw)):
        return float(raw)
    return None


def _is_strict_improvement(score: float, best_score: float | None, direction: str) -> bool:
    """Strict monotonic Hill-Climbing acceptance: ``>`` for ``max``, ``<`` for ``min``."""
    if best_score is None:
        return True
    if direction == "min":
        return score < best_score
    return score > best_score


def _format_score(value: float | None) -> str:
    if value is None or not math.isfinite(value):
        return "—"
    if value == 0.0:
        return "0"
    return f"{value:.6g}"


def _format_delta(delta: float) -> str:
    """Format signed numerical delta vs anchor with true minus U+2212 and without scientific notation."""
    if abs(delta) < 1e-12:
        return "0"
    sign = "+" if delta > 0 else "\u2212"
    mag = abs(delta)
    if mag >= 100.0:
        body = f"{mag:.2f}"
    elif mag >= 1.0:
        body = f"{mag:.4f}"
    elif mag >= 1e-4:
        body = f"{mag:.6f}"
    elif mag >= 1e-8:
        body = f"{mag:.8f}"
    else:
        body = f"{mag:.10f}"
    trimmed = body.rstrip("0").rstrip(".")
    return "0" if (not trimmed or trimmed == "0") else f"{sign}{trimmed}"


def _clip(text: str, limit: int) -> str:
    clean = " ".join(str(text or "").split())
    return clean if len(clean) <= limit else f"{clean[: limit - 1]}…"


def _start_label(inputs: Mapping[str, Any]) -> str:
    """What the first round starts from, as the lineage's root and the table's parent column name it."""
    if is_research_contract(inputs):
        return str(inputs.get("baseline_dir") or "baseline")
    initial = str(inputs.get("initial_program") or "").strip()
    if initial:
        return Path(initial).name
    return "HEAD" if inputs.get("use_worktree") else str(inputs.get("artifact") or "起点")


def _build_eval_argv(evaluator_template: Sequence[Any], artifact_path: str) -> list[str]:
    """Substitute ``$ARTIFACT`` with the candidate's artifact path (``$OUTPUT_JSON`` is resolved by runtime)."""
    return [str(token).replace("$ARTIFACT", artifact_path) for token in evaluator_template]


def _research_context_lines(ctx: ContextProtocol) -> list[str]:
    rctx = ctx.state.get("research_ctx")
    if not isinstance(rctx, Mapping):
        return []
    lines = ["", "### Empirical Baseline, Noise Floor & Frozen Contract"]
    base = rctx.get("baseline")
    if isinstance(base, Mapping):
        lines.append(f"- **Measured Baseline (`baseline/result.json`)**: `{json.dumps(base, ensure_ascii=False)}`")
    std_map = rctx.get("baseline_std")
    if isinstance(std_map, Mapping) and std_map:
        std_txt = ", ".join(f"{k}: ±{float(v):.4g}" for k, v in std_map.items())
        lines.append(f"- **Baseline Seed Noise Floor ($\\sigma_0$)**: {std_txt} (aim for gains well above noise)")
    fixed = rctx.get("fixed")
    if isinstance(fixed, Sequence) and fixed:
        lines.append(f"- **Frozen Paths (Read-Only)**: `{', '.join(str(x) for x in fixed)}`")
    guidance = str(ctx.inputs.get("guidance") or "").strip()
    if guidance:
        lines.append(f"- **Initial Research Guidance**: {guidance}")
    body = str(rctx.get("research_body") or "").strip()
    if body:
        lines.extend(["", "### Research Problem & Profiling Protocol (`research.md`)", body[:2400]])
    return lines


def _anchor_section_lines(
    ctx: ContextProtocol,
    parent_id: str | None,
    parent_cand: Mapping[str, Any] | None,
    *,
    score_key: str,
    use_wt: bool,
) -> list[str]:
    if parent_cand is not None:
        lines = [
            f"- **Anchor Global Best Parent**: `{parent_id}` "
            f"(`{score_key} = {_format_score(parent_cand['score'])}`)"
        ]
        if parent_cand.get("metrics"):
            m_str = json.dumps(parent_cand["metrics"], ensure_ascii=False)
            lines.append(f"  - Anchor auxiliary/full metrics: `{m_str}`")
        if use_wt:
            lines.append(
                f"  - Your assigned Git worktree is already checked out from `{parent_id}`'s committed snapshot."
            )
        elif parent_cand.get("file"):
            lines.append(f"  - Read anchor code from: `{parent_cand['file']}`")
        if parent_cand.get("last_summary"):
            lines.append(f"  - Anchor causal summary: {parent_cand['last_summary']}")
        return lines

    best_sc = ctx.state.get("best_score")
    if best_sc is not None and ctx.state.get("research_mode"):
        return [
            f"- **Anchor Baseline (`HEAD`)**: Pre-measured baseline `{score_key} = {_format_score(best_sc)}`.",
            "  - Modify the repository inside your assigned Git worktree checked out from `HEAD`.",
        ]

    lines = ["- **Anchor Baseline**: No scored candidate yet; establishing initial hill-climbing baseline."]
    initial_prog = str(ctx.inputs.get("initial_program") or "").strip()
    if use_wt:
        lines.append("  - Modify the repository inside your assigned Git worktree checked out from `HEAD`.")
    elif initial_prog:
        resolved_init = Path(ctx.paths.project_dir) / initial_prog
        lines.append(f"  - Reference starting program `{initial_prog}` at: `{resolved_init}`")
    return lines


def _recent_failure_lines(
    recent_failures: Sequence[Mapping[str, Any]],
    base_anchors: set[str | None],
    score_key: str,
) -> list[str]:
    same_anchor_failures = [
        entry for entry in recent_failures if entry["anchor"] in base_anchors
    ][-_MAX_BRIEF_FAILURES:]
    if not same_anchor_failures:
        return []
    lines = ["", "### Recent Rejected / Abandoned / Failed Hypotheses on This Anchor (Do NOT Repeat)"]
    for entry in same_anchor_failures:
        detail_parts = [f"outcome={entry['outcome']}", f"slot={entry['focus']}"]
        if entry["score"] is not None:
            detail_parts.append(f"{score_key}={_format_score(entry['score'])}")
        if entry["summary"]:
            detail_parts.append(f"hypothesis={entry['summary']}")
        if entry["error"]:
            detail_parts.append(f"reason={entry['error'][:160]}")
        lines.append(f"- `{entry['cand']}` ({'; '.join(detail_parts)})")
    return lines


def build_implement_brief(
    ctx: ContextProtocol,
    cand: Mapping[str, Any],
    in_flight_candidates: Sequence[Mapping[str, Any]],
) -> str:
    s = ctx.state
    inp = ctx.inputs
    score_key = effective_score_key(ctx)
    direction = effective_direction(ctx)
    dir_phrase = (
        "maximize (strictly higher is better)" if direction == "max" else "minimize (strictly lower is better)"
    )
    use_wt = effective_use_worktree(ctx)
    research_mode = bool(s.get("research_mode"))
    artifact = str(inp["artifact"])
    parent_id = cand["parent"]
    parent_cand = s["candidates"].get(parent_id) if parent_id else None
    goal_txt = str(inp.get("goal") or "").strip() or str(
        ((s.get("research_ctx") or {}).get("limits") or {}).get("title") or "See research.md protocol below"
    )

    lines: list[str] = [
        f"## First-Principles Hill-Climbing Hypothesis — Candidate `{cand['id']}`",
        f"- **Optimization Goal**: {goal_txt}",
        f"- **Primary Objective**: `{score_key}` — {dir_phrase}",
    ]
    if not research_mode:
        lines.append(
            f"- **Target Artifact**: `{artifact}`"
            f" ({'Git worktree in-place edit' if use_wt else 'write to current task directory'})"
        )
    if cand.get("round") is not None:
        size = int(cand.get("round_size") or 0) or sum(
            1 for c in s["candidates"].values() if c.get("round") == cand["round"]
        )
        lines.append(
            f"- **This Round**: {cand['round']}, {size} mutations of the same anchor proposed at once; "
            "the best of them, if it strictly beats the anchor, becomes the next anchor."
        )

    lines.extend(_anchor_section_lines(ctx, parent_id, parent_cand, score_key=score_key, use_wt=use_wt))
    lines.extend(_research_context_lines(ctx))

    if cand.get("user_note"):
        lines.extend(
            [
                "",
                "### Priority User Note Instruction",
                f"Execute this user-directed hypothesis on top of the anchor: {cand['user_note']}",
            ]
        )
    else:
        focus_name = str(cand["focus"])
        focus_desc = _FOCUS_DESCRIPTIONS.get(focus_name, focus_name)
        lines.extend(["", f"### Assigned Orthogonal Bottleneck Slot: `{focus_name}`", f"- {focus_desc}"])

    active_siblings = [
        sib for sib in in_flight_candidates if sib["parent"] == parent_id and sib["id"] != cand["id"]
    ]
    if active_siblings:
        sib_desc = ", ".join(f"`{sib['id']}` (`{sib['focus']}`)" for sib in active_siblings)
        lines.append(f"- **Active Parallel Siblings on Same Anchor**: {sib_desc} — keep your hypothesis orthogonal.")

    base_anchors = {parent_id, parent_cand.get("parent") if parent_cand is not None else None}
    lines.extend(_recent_failure_lines(s["recent_failures_on_anchor"], base_anchors, score_key))

    lines.extend(["", "### Delivery Checklist"])
    if research_mode:
        lines.extend(
            [
                "1. Diagnose bottlenecks from baseline/parent evidence, edit source files cleanly in your worktree "
                "(leave zero untracked temporary files in the worktree; never touch frozen `fixed_paths`).",
                "2. Run a cheap smoke/profiling sanity check via `grove_watch` if appropriate. If it proves your "
                "hypothesis is physically unviable (e.g. severe latency regression), set `\"action\": \"abandon\"` "
                "in `debrief.json` with a clear post-mortem report to save formal evaluation budget.",
                "3. Write `<task_dir>/debrief.json` (`{\"action\": \"evaluate\"|\"abandon\", \"bottleneck\": \"...\", "
                "\"hypothesis\": \"...\", \"report\": \"...\"}`) and call `grove_done(status=\"ok\", summary=...)`.",
            ]
        )
    else:
        lines.extend(
            [
                (
                    f"1. Edit the codebase inside your assigned worktree (`{artifact}` entry point)"
                    " without touching protected evaluator files."
                    if use_wt
                    else f"1. Write the complete runnable candidate program to `{artifact}`"
                    " inside your current task directory."
                ),
                "2. Do NOT run or modify protected black-box evaluator files to self-report scores; "
                "Grove launches objective evaluation automatically after sign-off.",
                "3. Call `grove_done` with `status=\"ok\"` and a one-line `summary` (at most 60 characters) "
                "stating the bottleneck targeted and causal change made.",
            ]
        )
    return "\n".join(lines)


def build_debug_brief(
    ctx: ContextProtocol,
    cand: Mapping[str, Any],
    *,
    error_msg: str,
) -> str:
    inp = ctx.inputs
    use_wt = effective_use_worktree(ctx)
    research_mode = bool(ctx.state.get("research_mode"))
    artifact = str(inp["artifact"])
    max_debug = int(inp["max_debug_attempts"])
    goal_txt = str(inp.get("goal") or "").strip() or "Repair candidate under research.md contract"

    lines: list[str] = [
        f"## Targeted Root-Cause Repair — Candidate `{cand['id']}` (Debug Retry {cand['debug_attempts']}/{max_debug})",
        f"- **Optimization Goal**: {goal_txt}",
        f"- **Intended Bottleneck Slot**: `{cand['focus']}`",
    ]
    if not research_mode:
        lines.append(f"- **Target Artifact**: `{artifact}`")
    if cand.get("hypothesis"):
        lines.append(f"- **Original Causal Hypothesis**: {cand['hypothesis']}")
    if cand.get("user_note"):
        lines.append(f"- **User Note Context**: {cand['user_note']}")

    if use_wt:
        if cand.get("last_code_task"):
            lines.append(
                f"- **Previous Snapshot**: Your worktree is checked out directly from failing attempt "
                f"`{cand['last_code_task']}`."
            )
        else:
            lines.append("- **Previous Snapshot**: Worktree is checked out from the anchor baseline.")
    elif cand.get("file"):
        lines.append(f"- **Previous Failing Artifact Path**: `{cand['file']}`")

    lines.extend(
        [
            "",
            "### Failure Diagnostic to Fix",
            "```text",
            error_msg[:2000],
            "```",
            "",
            "### Repair Checklist",
            "1. Fix the exact root cause (and remove any stray untracked files in the worktree if `verify_tree` "
            "complained) while preserving the core causal hypothesis.",
            (
                "2. Write updated `<task_dir>/debrief.json` (`\"action\": \"evaluate\"` or `\"abandon\"`) "
                "and call `grove_done`."
                if research_mode
                else "2. Save the repaired target artifact and call `grove_done` with a concise root-cause summary."
            ),
        ]
    )
    return "\n".join(lines)
