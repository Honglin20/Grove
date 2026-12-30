"""First-principles Pure White-Box Charter with 3-split (Train/Valid/Test) telemetry and self-audit checklist."""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path
from typing import Any

from . import islands, scoring
from . import state as st

CHARTER_HEADER = """=== XAI · User objective ===
Goal: {goal}
Metric: {metric_spec}
Acceptance: {target}
Execution notes: {exec_notes}

Deliver a reproducible, fully interpretable inference algorithm. Only a verified pure white-box
candidate with a formal Test result qualifies. Its inference must be explicit and explainable end
to end, with no opaque neural layers, disguised neural weights or calls to M000 checkpoints.

Discovery is open. Use any method, search strategy, combination, pivots or references, including
none. Black-box tools and models are welcome during development. Declare any opaque intermediate
as a stepping stone. Direction labels, earlier solutions, reading lists and examples are optional
leads. They do not define the space of acceptable solutions. A single observation can be wrong.

Preserve evaluation integrity. Use Train for probing and fitting, excluding reserved holdouts.
Explorer feedback is limited to Train and validation. The formal evaluator handles Test.
=== END OF CHARTER ==="""


def fmt_num(val: Any, digits: int = 4) -> str:
    """Format finite numeric value concisely."""
    if not scoring.is_num(val):
        return "n/a"
    return f"{float(val):.{digits}g}"


def fmt_db(val: Any) -> str:
    """Format dB value with unit."""
    if not scoring.is_num(val):
        return "n/a"
    return f"{float(val):.2f} dB"


def fmt_splits_inline(cand: Mapping[str, Any], m_scale: str, *, include_test: bool = True) -> str:
    """Format separated Train / Valid / Test scores concisely on one line."""
    parts: list[str] = []
    for sp, lbl in (("train", "Train"), ("valid", "Valid"), ("test", "Test")):
        if sp == "test" and not include_test:
            continue
        raw = st.cand_split_raw(cand, sp)
        if raw is None:
            continue
        db_v = st.cand_split_db(cand, sp, m_scale)
        parts.append(f"{lbl}={fmt_db(db_v)}" if db_v is not None else f"{lbl}={fmt_num(raw)}")
    if not parts and scoring.is_num(cand.get("raw_metric")):
        db_v = cand.get("nmse_db")
        return f"score={fmt_num(cand['raw_metric'])} ({fmt_db(db_v)})"
    return ", ".join(parts) if parts else "pending"


def render_charter(state: Mapping[str, Any]) -> str:
    """Render top-of-brief charter with live metric specification."""
    cfg = state["cfg"]
    m_name, m_dir, m_scale = st.resolved_metric_info(state)
    target = "No numeric threshold set. Optimize the user metric."
    if cfg["target_metric"]:
        op = "<=" if m_dir == "min" else ">="
        target = f"Pure white-box Test {m_name} {op} {cfg['target_metric']} (raw units)."
        if cfg["require_beat_baseline"]:
            target += " Also strictly beat M000 on Test."
    return CHARTER_HEADER.format(
        target=target,
        metric_spec=f"{m_name} ({m_dir}, scale={m_scale}, judged on Test)",
        goal=cfg["goal"] or "Optimize the requested metric with a fully interpretable final algorithm.",
        exec_notes=cfg["execution_notes"] or "Use available resources within the run budget.",
    )


def _baseline_lines(state: Mapping[str, Any]) -> list[str]:
    """Summarize Train / Valid / Test metrics across M000, target metric, and current best white-box champion."""
    lines: list[str] = []
    _, _, m_scale = st.resolved_metric_info(state)
    m0 = st.baseline_cand(state)
    if m0 and scoring.is_num(m0.get("raw_metric")):
        nn_p = f", neural_params={m0['n_neural_params']}" if m0.get("n_neural_params") else ""
        lines.append(f"- Reference model `M000`: {fmt_splits_inline(m0, m_scale)}{nn_p}")
    else:
        lines.append("- Reference model `M000`: measuring asynchronously (do NOT wait to design!)")

    hit = st.target_met(state)
    if hit is not None:
        lines.append(f"- User target met on Test by a verified pure white-box candidate: {hit}")

    wb0 = state.get("wb_baseline") or {}
    if scoring.is_num(wb0.get("raw_metric")):
        w_db = f" ({fmt_db(wb0.get('nmse_db'))})" if scoring.is_num(wb0.get("nmse_db")) else ""
        lines.append(
            f"- Classical Built-in Baseline `{wb0.get('name', 'WB0')}`: score={fmt_num(wb0['raw_metric'])}{w_db}"
        )

    best = st.authoritative_champion_cand(state)
    if best:
        t_gain = best.get("test_gain_db_vs_m000")
        g_val = t_gain if scoring.is_num(t_gain) else best.get("gain_db_vs_m000")
        g_lbl = "ΔTest_vs_M000" if scoring.is_num(t_gain) else "Δ_vs_M000"
        g_txt = f", {g_lbl}={float(g_val):+.2f} dB" if scoring.is_num(g_val) else ""
        c_hdr = f"`{best['id']}` [{best.get('direction_id')} · `{best.get('change_tag')}`]"
        lines.append(
            f"- Current Champion Pure White-Box {c_hdr}: "
            f"{fmt_splits_inline(best, m_scale)}{g_txt}, constants={best.get('n_white_params', 0)}"
        )
    return lines


def _direction_lines(state: Mapping[str, Any]) -> list[str]:
    board = islands.direction_leaderboard(state)
    if not board:
        return ["- Directions: awaiting Stage-0 `scout` initialization."]
    lines = [f"Paradigm Directions Portfolio ({len(board)} total, Test-authoritative):"]
    for row in board:
        status_tag = "ACTIVE" if row["status"] == "active" else f"RETIRED ({row['retire_reason'][:36]})"
        ep_tag = "First-Principles" if row["epistemology"] == "first_principles" else "Open-Lit+WebSearch"
        v_str = fmt_db(row["best_db"]) if scoring.is_num(row["best_db"]) else fmt_num(row["best_raw"])
        t_str = f", Test={fmt_db(row['best_test_db'])}" if scoring.is_num(row.get("best_test_db")) else ""
        tg = row.get("test_gain_db_vs_m000")
        g_val = tg if scoring.is_num(tg) else row["gain_db_vs_m000"]
        g_str = f", vs_M000={float(g_val):+.2f}dB" if scoring.is_num(g_val) else ""
        refs = row.get("inspired_refs") or ()
        r_str = f", lenses={list(refs)[:2]}" if refs else ""
        lines.append(
            f"  * [{row['id']} · {status_tag} · {ep_tag}] {row['title']} (`{row['family']}`): "
            f"eval={row['evaluated_n']}, inflight={row['inflight_n']}, stagnant={row['stagnant_streak']}, "
            f"leaps={row['leap_count']}, best={row['best_cand_id'] or '—'} (Valid={v_str}{t_str}{g_str}){r_str}"
        )
    return lines


def _taboo_lines(state: Mapping[str, Any]) -> list[str]:
    taboos = state.get("taboo_approaches") or ()
    if not taboos:
        return []
    lines = ["Prior limits observed in specific experiments. Revisit when warranted:"]
    for item in taboos[-6:]:
        c_str = (
            fmt_db(item.get("ceiling_db"))
            if scoring.is_num(item.get("ceiling_db"))
            else fmt_num(item.get("ceiling_metric"))
        )
        lines.append(
            f"  * `{item.get('family', 'unknown')}` (from {item.get('cand_id') or item.get('direction_id')}, "
            f"ceiling={c_str}): {item.get('reason', 'diminishing returns / local optimum')}"
        )
    return lines


def render_situation(
    state: Mapping[str, Any],
    *,
    method_dir: Path,
    work_dir: Path,
    show_references: bool = True,
    explorer: bool = False,
    reading_list: Path | None = None,
) -> str:
    """Render live Train / Valid / Test empirical digest, direction portfolio, and knowledge pointers."""
    done_n = len(st.evaluated_whitebox_cands(state))
    total_n = len([cid for cid in (state.get("cand_order") or ()) if cid != "M000"])
    if explorer:
        _, _, scale = st.resolved_metric_info(state)
        lines = ["## Explorer feedback (Train and validation only)"]
        lines.extend(
            f"- {cand['id']} ({'Reference NN' if cand['id'] == 'M000' else 'Best Pure White-Box'}): "
            f"{fmt_splits_inline(cand, scale, include_test=False)}"
            for cand in (st.baseline_cand(state), st.best_whitebox_cand(state, by_split="valid"))
            if cand
        )
    else:
        lines = [
            "## Live Empirical Situation (`Train / Valid / Test` — Final Verdict by `Test`)",
            f"- Progress: {done_n} pure white-box algorithms evaluated ({total_n} proposed total).",
            *_baseline_lines(state),
            "",
            *_direction_lines(state),
        ]
    t_lines = [] if explorer else _taboo_lines(state)
    if t_lines:
        lines.extend(["", *t_lines])
    notes = state.get("notes") or ()
    if notes:
        lines.extend(["", "User Runtime Notes (`grove_note`):", *[f"  * {n}" for n in notes[-4:]]])

    lines.extend(
        [
            "",
            "## Optional shared research (consult only for a specific question)",
            f"- Scout notes (limited observations and hypotheses): `{work_dir / 'commons' / 'problem_anatomy.md'}`",
            f"- Shared helpers (verify before use): `{work_dir / 'commons' / 'whitebox_ops.py'}`",
        ]
    )
    if not explorer:
        lines.append(f"- Critic review and bulletin: `{work_dir / 'commons'}`")
    if show_references and state["cfg"].get("references_policy") != "off":
        ref_dir = method_dir / "references"
        lines.append(f"- Optional references: `{ref_dir}`")
        if reading_list:
            lines.append(f"- Optional reading list for your direction: `{reading_list}`")
    return "\n".join(lines)
