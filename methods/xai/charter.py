"""First-principles Pure White-Box Charter with 3-split (Train/Valid/Test) telemetry and self-audit checklist."""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path
from typing import Any

from . import islands, scoring
from . import state as st

CHARTER_HEADER = """=== XAI GOAL-DRIVEN INTERPRETABLE ALGORITHM DISCOVERY CHARTER ===
1. Ultimate Scientific & Engineering Objective (Result-Oriented, Method-Agnostic):
   Deliver a **100% Interpretable White-Box Algorithm** that maximizes performance on `{metric_spec}` — using the
   reference neural network `M000` as a **springboard (NOT an upper ceiling)** to **SURPASS `M000` and hit the target
   accuracy**, with **final conclusions judged authoritatively on `Test`**!
   - User Mission: {goal}
   - Environment & Compute Notes: {exec_notes}

2. Five Core Operating Principles (All Routes Allowed — Final Delivered Algorithm Must Be Pure White-Box):
   - **Principle 1 · Goal-Driven Discovery, Expressive White-Box Operators & Progressive Module Replacement**:
     ANY discovery route is welcome — **`M000` weight & activation reverse-engineering** (SVD/Fourier weight
     dissection, kernel/attention/ReLU circuit decompilation), **`M000` output/sub-module symbolic distillation & rule
     extraction**, **progressive module-by-module white-boxing** (declaring intermediate grey-to-white stepping stones
     via `is_stepping_stone=true` while stripping remaining black-box modules in child steps), **structured explicit
     white-box operators** (Train-derived SVD/KLT/Wiener matrices, 1D/2D splines/GAMs, rational functions, decision
     trees), **white-box ensembling / regime-gated fusion / multi-stage residual boosting ($f_1(X)+f_2(X)$)**, and
     **first-principles analytical/iterative solvers**! Only `100% pure_whitebox` candidates (zero black-box neural
     layers, zero loading/calling `M000` weights at inference) qualify for the final leaderboard and champion delivery.
   - **Principle 2 · `M000` Is a Reference Springboard, Not the Ceiling**:
     Imitating `M000` outputs alone caps out at `M000`'s errors! Always follow up weight reverse-engineering or teacher
     distillation by **re-calibrating and boosting directly against true `Train` targets ($Y_{{\\text{{train}}}}$)** to
     eliminate `M000`'s approximation bias and surpass `M000`!
   - **Principle 3 · Maximally Dispersed Orthogonal Portfolio & Targeted Reference Routing**:
     `Scout` and `Critic` partition active directions across genuinely distinct methodological archetypes and route
     targeted diagnostic lenses (`inspired_refs`) + `WebSearch` so parallel explorers never converge to one template.
   - **Principle 4 · `Train / Valid / Test` Transparency & Calibration Discipline**:
     Explorers use only Train and validation feedback. Formal evaluation handles Test after verification.
     Inspecting pretrained `M000` weights is allowed; all data probing, output imitation/distillation, subspace/spline
     estimation, ensemble weighting, and constant fitting must use Train only, excluding reserved holdouts.
   - **Principle 5 · Compounding Verified Interpretable Primitives**:
     Reuse and contribute clean, tested white-box operators in `<work_dir>/commons/whitebox_ops.py`.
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


def reference_catalog_lines(method_dir: Path) -> list[str]:
    """List built-in reference lens filenames and titles so Scout/Critic can route them selectively."""
    ref_dir = method_dir / "references"
    if not ref_dir.is_dir():
        return []
    out: list[str] = []
    for rf in sorted(ref_dir.glob("*.md")):
        title = rf.stem
        try:
            for raw_ln in rf.read_text(encoding="utf-8", errors="ignore").splitlines():
                ln = raw_ln.strip()
                if ln.startswith("# "):
                    title = ln[2:].strip()
                    break
        except OSError:
            pass
        out.append(f"  * `{rf.name}` — {title}")
    return out


def render_charter(state: Mapping[str, Any]) -> str:
    """Render top-of-brief charter with live metric specification."""
    cfg = state["cfg"]
    m_name, m_dir, m_scale = st.resolved_metric_info(state)
    return CHARTER_HEADER.format(
        metric_spec=f"{m_name} ({m_dir}, scale={m_scale}, judged on Test)",
        goal=cfg["goal"] or "Find a pure white-box interpretable algorithm surpassing the neural network baseline.",
        exec_notes=cfg["execution_notes"] or "Abundant CPU & GPU available — maximize parallel divergent exploration.",
    )


def _baseline_lines(state: Mapping[str, Any]) -> list[str]:
    """Summarize Train / Valid / Test metrics across M000, target metric, and current best white-box champion."""
    lines: list[str] = []
    _, m_dir, m_scale = st.resolved_metric_info(state)
    m0 = st.baseline_cand(state)
    if m0 and scoring.is_num(m0.get("raw_metric")):
        nn_p = f", neural_params={m0['n_neural_params']}" if m0.get("n_neural_params") else ""
        lines.append(f"- Reference Neural Springboard `M000`: {fmt_splits_inline(m0, m_scale)}{nn_p}")
    else:
        lines.append("- Reference Neural Springboard `M000`: measuring asynchronously (do NOT wait to design!)")

    tgt = float(state["cfg"].get("target_metric") or 0.0)
    if tgt != 0.0:
        tgt_db = scoring.to_db(tgt, m_scale)
        t_disp = f"{fmt_num(tgt)} ({fmt_db(tgt_db)})" if tgt_db is not None else fmt_num(tgt)
        lines.append(f"- Configured Target Accuracy Threshold (`{m_dir}`): {t_disp} (higher goal beyond `M000`!)")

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
        surpassed = scoring.is_num(g_val) and float(g_val) > 0.0
        verdict = (
            " [SURPASSED M000 — PUSH FURTHER!]" if surpassed else " [STILL CHASING M000 — BOOST / ENSEMBLE / LEAP!]"
        )
        c_hdr = f"`{best['id']}` [{best.get('direction_id')} · `{best.get('change_tag')}`]"
        lines.append(
            f"- Current Champion Pure White-Box {c_hdr}: "
            f"{fmt_splits_inline(best, m_scale)}{g_txt}, constants={best.get('n_white_params', 0)}{verdict}"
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
    lines = ["Exhausted Local-Optima / Plateaued Frameworks (Step Out of These via New Paradigms!):"]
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
    targeted_refs: list[str] | None = None,
) -> str:
    """Render live Train / Valid / Test empirical digest, direction portfolio, and knowledge pointers."""
    done_n = len(st.evaluated_whitebox_cands(state))
    total_n = len([cid for cid in (state.get("cand_order") or ()) if cid != "M000"])
    if explorer:
        _, _, scale = st.resolved_metric_info(state)
        lines = ["## Explorer feedback (Train and validation only)"]
        lines.extend(
            f"- {cand['id']} ({'Reference NN Springboard' if cand['id'] == 'M000' else 'Best Pure White-Box'}): "
            f"{fmt_splits_inline(cand, scale, include_test=False)}"
            for cand in (st.baseline_cand(state), st.best_whitebox_cand(state, by_split="valid"))
            if cand
        )
        tgt = float(state["cfg"].get("target_metric") or 0.0)
        if tgt != 0.0:
            t_db = scoring.to_db(tgt, scale)
            lines.append(f"- Target Metric Goal: {fmt_db(t_db) if t_db is not None else fmt_num(tgt)}")
    else:
        lines = [
            "## Live Empirical Situation (`Train / Valid / Test` — Final Verdict by `Test`)",
            f"- Progress: {done_n} pure white-box algorithms evaluated ({total_n} proposed total).",
            *_baseline_lines(state),
            "",
            *_direction_lines(state),
        ]
    t_lines = _taboo_lines(state)
    if t_lines:
        lines.extend(["", *t_lines])
    notes = state.get("notes") or ()
    if notes:
        lines.extend(["", "User Runtime Notes (`grove_note`):", *[f"  * {n}" for n in notes[-4:]]])

    lines.extend(
        [
            "",
            "## Shared Run Commons",
            f"- Problem & Reference Model Anatomy: `{work_dir / 'commons' / 'problem_anatomy.md'}`",
            f"- Verified Shared White-Box Operators: `{work_dir / 'commons' / 'whitebox_ops.py'}`",
        ]
    )
    if not explorer:
        lines.append(f"- Critic review and bulletin: `{work_dir / 'commons'}`")
    if show_references and state["cfg"].get("references_policy") != "off":
        ref_dir = method_dir / "references"
        if targeted_refs:
            routed = ", ".join(f"`{r}`" for r in targeted_refs)
            lines.append(
                f"- Targeted Diagnostic Methodology Lenses (`references/`, routed to this niche: {routed} under "
                f"`{ref_dir}`; pair with `WebSearch`, do NOT converge to other directions' templates!)"
            )
        else:
            lines.append(
                "- Optional Diagnostic Methodology Lenses (`references/`, NOT a closed menu — pair with "
                f"`WebSearch`!): `{ref_dir}`"
            )
    return "\n".join(lines)
