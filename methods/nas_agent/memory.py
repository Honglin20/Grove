"""Structural credit-assignment memory & motif tracking for ``nas_agent``.

Records architectural motif diffs from ``CommitInfo`` alongside metric deltas or hardware/probe
failure root causes distilled by ``reflector``, with deterministic fallback synthesis when
``reflection.json`` is missing or malformed.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from .pareto import finite_float

_VALID_CONFIDENCES: frozenset[str] = frozenset({"high", "medium", "low"})
_POSITIVE_OUTCOMES: frozenset[str] = frozenset({"pareto_advance", "improved"})
_FAILURE_OUTCOMES: frozenset[str] = frozenset(
    {"regressed", "constraint_rejected", "proxy_rejected", "probe_failed", "train_failed", "coder_failed"}
)


def init_memory() -> dict[str, Any]:
    """Create a fresh JSON-serializable structural attribution memory dictionary."""
    return {
        "lessons": [],
        "motif_stats": {},
    }


def _clean_str_list(raw: Any, *, limit: int = 8) -> list[str]:
    if not isinstance(raw, (list, tuple)):
        return []
    out: list[str] = []
    for item in raw:
        if isinstance(item, str):
            cleaned = item.strip()
            if cleaned and cleaned not in out:
                out.append(cleaned)
                if len(out) >= limit:
                    break
    return out


def _synthesize_fallback_attribution(
    arch: Mapping[str, Any],
    commit_files: list[str],
    diff_stat: str,
) -> tuple[str, str]:
    arch_name = str(arch.get("arch_name") or arch.get("id") or "architecture")
    outcome = str(arch.get("terminal_outcome") or "evaluated")
    changes = _clean_str_list(arch.get("structural_changes"), limit=3)
    change_summary = "; ".join(changes) if changes else "proposed structural edits"
    files_txt = f" in {', '.join(commit_files[:3])}" if commit_files else ""
    diff_txt = f" ({diff_stat})" if diff_stat else ""

    rejections = _clean_str_list(arch.get("rejection_reasons"), limit=3)
    fail_detail = str(arch.get("failure_detail") or "").strip()
    pv = finite_float(arch.get("primary_val"))
    sv = finite_float(arch.get("secondary_val"))
    p_delta = finite_float(arch.get("primary_delta"))

    if rejections:
        reason_str = "; ".join(rejections)
        attr = f"{arch_name} ({change_summary}){files_txt}{diff_txt} violated gate constraints: {reason_str}."
        rule = f"Avoid parameter/latency inflation from {change_summary}; tighten bottleneck or channel width."
    elif fail_detail:
        attr = (
            f"{arch_name} ({change_summary}){files_txt}{diff_txt} "
            f"failed during verification/training: {fail_detail}."
        )
        rule = f"Do not repeat unstable motif ({change_summary}) without shape/norm safeguards."
    elif outcome in _POSITIVE_OUTCOMES:
        delta_txt = f" (delta {p_delta:+.4g})" if p_delta is not None else ""
        val_txt = f"primary={pv:.4g}" if pv is not None else "improved score"
        sec_txt = f", secondary={sv:.4g}" if sv is not None else ""
        attr = f"{arch_name} ({change_summary}){files_txt}{diff_txt} achieved {val_txt}{delta_txt}{sec_txt}."
        rule = f"Build upon {arch_name}'s motif ({change_summary}) for further Pareto refinement."
    else:
        val_txt = f"primary={pv:.4g}" if pv is not None else outcome
        attr = f"{arch_name} ({change_summary}){files_txt}{diff_txt} completed with {val_txt}."
        rule = f"Explore orthogonal structural motifs beyond {change_summary}."
    return attr, rule


def record_reflection(
    mem: dict[str, Any],
    *,
    arch: Mapping[str, Any],
    raw_reflection: Any,
    commit_info: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Validate & record a ``reflector`` attribution entry into ``mem`` (with safe fallback)."""
    lessons: list[dict[str, Any]] = mem.setdefault("lessons", [])
    motif_stats: dict[str, dict[str, Any]] = mem.setdefault("motif_stats", {})

    arch_id = str(arch.get("id") or "unknown")
    arch_name = str(arch.get("arch_name") or arch_id)
    base_arch_id = arch.get("base_arch_id") if isinstance(arch.get("base_arch_id"), str) else None
    default_outcome = str(arch.get("terminal_outcome") or "evaluated")

    commit_files: list[str] = []
    diff_stat = ""
    if isinstance(commit_info, Mapping):
        commit_files = _clean_str_list(commit_info.get("changed_files"), limit=12)
        diff_stat = str(commit_info.get("diff_stat") or "").strip()

    parsed = raw_reflection if isinstance(raw_reflection, Mapping) else {}

    outcome_raw = parsed.get("outcome")
    outcome = str(outcome_raw).strip() if isinstance(outcome_raw, str) and outcome_raw.strip() else default_outcome
    # Keep factual hardware/failure outcomes authoritative if reflector mislabeled a failed/rejected arch
    if default_outcome in ("constraint_rejected", "proxy_rejected", "probe_failed", "train_failed", "coder_failed"):
        outcome = default_outcome

    motif_tags = _clean_str_list(parsed.get("motif_tags"), limit=6)
    if not motif_tags:
        motif_tags = _clean_str_list(arch.get("motif_tags"), limit=6)
    if not motif_tags:
        motif_tags = [arch_name.lower().replace(" ", "_")[:32]]

    fallback_attr, fallback_rule = _synthesize_fallback_attribution(arch, commit_files, diff_stat)

    raw_attr = parsed.get("structural_attribution")
    attribution = (
        raw_attr.strip()
        if isinstance(raw_attr, str) and len(raw_attr.strip()) >= 8
        else fallback_attr
    )

    raw_rule = parsed.get("actionable_rule")
    actionable_rule = (
        raw_rule.strip()
        if isinstance(raw_rule, str) and len(raw_rule.strip()) >= 8
        else fallback_rule
    )

    raw_conf = str(parsed.get("confidence") or "").strip().lower()
    confidence = raw_conf if raw_conf in _VALID_CONFIDENCES else ("medium" if parsed else "low")

    p_delta = finite_float(arch.get("primary_delta"))
    s_delta = finite_float(arch.get("secondary_delta"))

    entry: dict[str, Any] = {
        "arch_id": arch_id,
        "arch_name": arch_name,
        "base_arch_id": base_arch_id,
        "outcome": outcome,
        "motif_tags": motif_tags,
        "structural_attribution": attribution,
        "actionable_rule": actionable_rule,
        "confidence": confidence,
        "primary_val": finite_float(arch.get("primary_val")),
        "secondary_val": finite_float(arch.get("secondary_val")),
        "primary_delta": p_delta,
        "secondary_delta": s_delta,
        "changed_files": commit_files,
        "diff_stat": diff_stat,
    }
    lessons.append(entry)

    # Update aggregated motif scoreboard
    is_pareto = outcome == "pareto_advance" or bool(arch.get("on_pareto_front"))
    is_success = outcome in _POSITIVE_OUTCOMES or is_pareto
    is_failure = outcome in _FAILURE_OUTCOMES and not is_success

    for tag in motif_tags:
        stat = motif_stats.setdefault(
            tag,
            {
                "trials": 0,
                "successes": 0,
                "pareto_hits": 0,
                "failures": 0,
                "delta_sum": 0.0,
                "delta_count": 0,
            },
        )
        stat["trials"] = int(stat.get("trials", 0)) + 1
        if is_success:
            stat["successes"] = int(stat.get("successes", 0)) + 1
        if is_pareto:
            stat["pareto_hits"] = int(stat.get("pareto_hits", 0)) + 1
        if is_failure:
            stat["failures"] = int(stat.get("failures", 0)) + 1
        if p_delta is not None:
            stat["delta_sum"] = float(stat.get("delta_sum", 0.0)) + p_delta
            stat["delta_count"] = int(stat.get("delta_count", 0)) + 1

    return entry


def format_memory_for_architect(mem: Mapping[str, Any], *, max_lessons: int = 8) -> str:
    """Format distilled structural attributions and motif statistics for ``architect`` briefs."""
    raw_lessons = mem.get("lessons")
    lessons = [dict(x) for x in raw_lessons if isinstance(x, Mapping)] if isinstance(raw_lessons, list) else []
    if not lessons:
        return "No structural attribution lessons distilled yet."

    wins = [x for x in lessons if x.get("outcome") in _POSITIVE_OUTCOMES]
    cautions = [x for x in lessons if x.get("outcome") not in _POSITIVE_OUTCOMES]

    half = max(2, max_lessons // 2)
    selected_wins = wins[-half:]
    selected_cautions = cautions[-(max_lessons - len(selected_wins)) :]

    sections: list[str] = []
    if selected_wins:
        sections.append("### Positive Structural Attributions (Replicate / Compose)")
        for item in reversed(selected_wins):
            tags = ", ".join(item.get("motif_tags") or [])
            files = ", ".join(item.get("changed_files") or [])
            file_note = f" [files: {files}]" if files else ""
            sections.append(
                f"- **{item.get('arch_id')} ({item.get('arch_name')})** "
                f"[{item.get('outcome')}; motifs: {tags}]{file_note}: "
                f"{item.get('structural_attribution')} -> *Rule*: {item.get('actionable_rule')}"
            )

    if selected_cautions:
        sections.append("### Negative / Constraint / Failure Attributions (Do NOT Repeat)")
        for item in reversed(selected_cautions):
            tags = ", ".join(item.get("motif_tags") or [])
            sections.append(
                f"- **{item.get('arch_id')} ({item.get('arch_name')})** [{item.get('outcome')}; motifs: {tags}]: "
                f"{item.get('structural_attribution')} -> *Avoid*: {item.get('actionable_rule')}"
            )

    raw_stats = mem.get("motif_stats")
    if isinstance(raw_stats, Mapping) and raw_stats:
        sections.append("### Explored Motif Scoreboard")
        ranked_tags = sorted(
            raw_stats.items(),
            key=lambda kv: (
                -int(kv[1].get("pareto_hits", 0)) if isinstance(kv[1], Mapping) else 0,
                -int(kv[1].get("trials", 0)) if isinstance(kv[1], Mapping) else 0,
                str(kv[0]),
            ),
        )
        for tag, st in ranked_tags[:10]:
            if not isinstance(st, Mapping):
                continue
            d_cnt = int(st.get("delta_count", 0))
            avg_txt = f", avg_delta={float(st.get('delta_sum', 0.0)) / d_cnt:+.4g}" if d_cnt > 0 else ""
            sections.append(
                f"- `{tag}`: trials={st.get('trials', 0)}, pareto_hits={st.get('pareto_hits', 0)}, "
                f"successes={st.get('successes', 0)}, failures={st.get('failures', 0)}{avg_txt}"
            )

    return "\n".join(sections)


__all__ = [
    "format_memory_for_architect",
    "init_memory",
    "record_reflection",
]
