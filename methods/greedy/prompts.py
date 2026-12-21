"""Mutation focus definitions, scoring formatters, and work-order brief builders for Greedy."""

from __future__ import annotations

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

MUTATION_FOCI: Final[tuple[tuple[str, str], ...]] = (
    (
        "algorithmic_structure",
        "Core algorithmic or structural redesign: alter the primary strategy, representation, or control flow.",
    ),
    (
        "parameter_calibration",
        "Numerical constants, thresholds, weights, or step-size calibration around the current best logic.",
    ),
    (
        "local_refinement",
        "Targeted fine-grained perturbation around the highest-sensitivity bottleneck or decision boundary.",
    ),
    (
        "boundary_and_stability",
        "Edge-case guards, numerical precision, clamping, and invariant stabilization.",
    ),
    (
        "heuristic_scoring",
        "Alternative heuristic approximation, candidate ranking, pruning, or tie-breaking rule.",
    ),
    (
        "simplification_fusion",
        "Streamline redundant branches, fuse intermediate computations, and unlock cleaner local optima.",
    ),
)

_FOCUS_DESCRIPTIONS: Final[dict[str, str]] = dict(MUTATION_FOCI)

_FOCUS_LABELS: Final[dict[str, str]] = {
    "algorithmic_structure": "算法结构重构",
    "parameter_calibration": "参数校准",
    "local_refinement": "局部精修",
    "boundary_and_stability": "边界与稳定性",
    "heuristic_scoring": "启发式打分",
    "simplification_fusion": "简化融合",
    "user_note": "人工指定",
}

_OUTCOME_LABELS: Final[dict[str, str]] = {
    "accepted": "选中",
    "rejected": "落选",
    "failed": "失败",
}


def _extract_score(output_json: Mapping[str, Any], score_key: str) -> float | None:
    """Extract a finite numeric scalar for ``score_key`` (rejecting booleans, None, NaN, Inf)."""
    raw = output_json.get(score_key)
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
    initial = str(inputs.get("initial_program") or "").strip()
    if initial:
        return Path(initial).name
    return "HEAD" if inputs.get("use_worktree") else str(inputs.get("artifact") or "起点")


def _build_eval_argv(evaluator_template: Sequence[Any], artifact_path: str) -> list[str]:
    """Substitute ``$ARTIFACT`` with the candidate's artifact path (``$OUTPUT_JSON`` is resolved by runtime)."""
    return [str(token).replace("$ARTIFACT", artifact_path) for token in evaluator_template]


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
        if use_wt:
            lines.append(
                f"  - Your assigned Git worktree is already checked out from `{parent_id}`'s committed snapshot."
            )
        elif parent_cand.get("file"):
            lines.append(f"  - Read anchor code from: `{parent_cand['file']}`")
        if parent_cand.get("last_summary"):
            lines.append(f"  - Anchor change summary: {parent_cand['last_summary']}")
        return lines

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
    lines = ["", "### Recent Rejected / Failed Mutations on This Anchor (Do NOT Repeat)"]
    for entry in same_anchor_failures:
        detail_parts = [f"outcome={entry['outcome']}", f"focus={entry['focus']}"]
        if entry["score"] is not None:
            detail_parts.append(f"{score_key}={_format_score(entry['score'])}")
        if entry["summary"]:
            detail_parts.append(f"change={entry['summary']}")
        if entry["error"]:
            detail_parts.append(f"error={entry['error'][:160]}")
        lines.append(f"- `{entry['cand']}` ({'; '.join(detail_parts)})")
    return lines


def build_implement_brief(
    ctx: ContextProtocol,
    cand: Mapping[str, Any],
    in_flight_candidates: Sequence[Mapping[str, Any]],
) -> str:
    s = ctx.state
    inp = ctx.inputs
    score_key = str(inp["score_key"])
    direction = str(inp["direction"])
    dir_phrase = (
        "maximize (strictly higher is better)" if direction == "max" else "minimize (strictly lower is better)"
    )
    use_wt = bool(inp.get("use_worktree"))
    artifact = str(inp["artifact"])
    parent_id = cand["parent"]
    parent_cand = s["candidates"].get(parent_id) if parent_id else None

    lines: list[str] = [
        f"## Greedy Hill-Climbing Mutation — Candidate `{cand['id']}`",
        f"- **Optimization Goal**: {inp['goal']}",
        f"- **Objective Metric**: `{score_key}` — {dir_phrase}",
        f"- **Target Artifact**: `{artifact}`"
        f" ({'Git worktree in-place edit' if use_wt else 'write to current task directory'})",
    ]
    if cand.get("round") is not None:
        size = int(cand.get("round_size") or 0) or sum(
            1 for c in s["candidates"].values() if c.get("round") == cand["round"]
        )
        lines.append(
            f"- **This Round**: {cand['round']}, {size} mutations of the same anchor proposed at once; "
            "the best of them, if it beats the anchor, becomes the next anchor."
        )

    lines.extend(_anchor_section_lines(ctx, parent_id, parent_cand, score_key=score_key, use_wt=use_wt))

    if cand.get("user_note"):
        lines.extend(
            [
                "",
                "### Priority User Note Instruction",
                f"Execute this user-directed mutation hypothesis on top of the anchor: {cand['user_note']}",
            ]
        )
    else:
        focus_name = str(cand["focus"])
        focus_desc = _FOCUS_DESCRIPTIONS.get(focus_name, focus_name)
        lines.extend(["", f"### Assigned Mutation Focus Angle: `{focus_name}`", f"- {focus_desc}"])

    active_siblings = [
        sib for sib in in_flight_candidates if sib["parent"] == parent_id and sib["id"] != cand["id"]
    ]
    if active_siblings:
        sib_desc = ", ".join(f"`{sib['id']}` (`{sib['focus']}`)" for sib in active_siblings)
        lines.append(f"- **Active Parallel Siblings on Same Anchor**: {sib_desc} — keep your mutation orthogonal.")

    base_anchors = {parent_id, parent_cand.get("parent") if parent_cand is not None else None}
    lines.extend(_recent_failure_lines(s["recent_failures_on_anchor"], base_anchors, score_key))

    lines.extend(
        [
            "",
            "### Delivery Checklist",
            (
                f"1. Edit the codebase inside your assigned worktree (`{artifact}` entry point)"
                " without touching protected evaluator files."
                if use_wt
                else f"1. Write the complete runnable candidate program to `{artifact}`"
                " inside your current task directory."
            ),
            "2. Do NOT run or modify protected black-box evaluator files to self-report scores; "
            "Grove launches objective evaluation automatically after sign-off.",
            "3. Call `grove_done` with `status=\"ok\"` and a one-line `summary` (at most 40 characters) "
            "that says what you changed and what it is meant to improve.",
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
    use_wt = bool(inp.get("use_worktree"))
    artifact = str(inp["artifact"])
    max_debug = int(inp["max_debug_attempts"])

    lines: list[str] = [
        f"## Targeted Debug Repair — Candidate `{cand['id']}` (Debug Retry {cand['debug_attempts']}/{max_debug})",
        f"- **Optimization Goal**: {inp['goal']}",
        f"- **Target Artifact**: `{artifact}`",
        f"- **Intended Mutation Focus**: `{cand['focus']}`",
    ]
    if cand.get("user_note"):
        lines.append(f"- **User Note Context**: {cand['user_note']}")

    if use_wt:
        if cand.get("last_code_task"):
            lines.append(
                f"- **Previous Snapshot**: Your worktree is checked out directly from broken attempt "
                f"`{cand['last_code_task']}`."
            )
        else:
            lines.append(
                "- **Previous Snapshot**: Prior attempt exited before committing code; "
                "worktree is checked out from the anchor baseline."
            )
    elif cand.get("file"):
        lines.append(f"- **Previous Failing Artifact Path**: `{cand['file']}`")
    else:
        parent_id = cand.get("parent")
        parent_cand = ctx.state["candidates"].get(parent_id) if parent_id else None
        if parent_cand and parent_cand.get("file"):
            lines.append(f"- **Anchor Parent Artifact Path**: `{parent_cand['file']}`")
        elif inp.get("initial_program"):
            lines.append(
                f"- **Starting Reference Program**: `{Path(ctx.paths.project_dir) / str(inp['initial_program'])}`"
            )

    lines.extend(
        [
            "",
            "### Failure Diagnostic to Fix",
            f"```text\n{error_msg}\n```",
            "",
            "### Repair Instructions",
            "1. Inspect the failing candidate code and fix the exact defect above "
            "while preserving the intended mutation direction.",
            (
                "2. Save your repaired edits inside the assigned Git worktree."
                if use_wt
                else f"2. Write the complete repaired file to `{artifact}` inside your current task directory."
            ),
            "3. Call `grove_done` with `status=\"ok\"` and a one-line `summary` of the root cause and the fix.",
        ]
    )
    return "\n".join(lines)
