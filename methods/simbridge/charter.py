"""SimBridge Multi-Island Objective Charter and live measured situation digest (Skills/MCP + 7 Islands + Staged Sim)."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from . import islands, scoring
from . import state as st

CHARTER_TEMPLATE = """=== SIMBRIDGE FIRST-PRINCIPLES CHARTER (Resource Maximization · Novelty First) ===
1. Ultimate Mission (Results Only):
   Co-evolve **7 Heterogeneous Paradigm Islands** + **Shared Proxy Lab** across `project_dir` and downstream simulation
   (`sim_dir`: `{sim_dir}` or external simulation Skill):
   (a) **Pareto Frontier & Unbounded Gain Ceiling**:
       - Build a rich **Gain-vs-Latency Pareto Frontier** moving toward `{sim_metric}` superiority{case_rule}{lat_rule}.
         Intermediate latency points are valuable Pareto stepping stones — NEVER block novel structures for not hitting
         the final latency target in a single step!
       - `whitebox_algo` & `unconstrained` push the absolute simulation gain ceiling with NO artificial cap!
   (b) **Trusted Universal Offline Proxy**: Build an offline `Script` or `LLM Skill` Proxy ranking any candidate bundle.
   (c) **Shared Domain Map & Empirical Archive**: Evolve `{work_dir}/commons/domain_background.md` and `bulletin.md`.
   Cases and simulation definitions are immutable. Analyze code, data and scenarios freely. Use authorized tools.
   Do not change Grove state, launch subagents, edit cases, stop unrelated jobs or power off machines.
   User Goal: {goal}
   Execution / Skills / Cluster / MCP Directives: {exec_notes}

2. Five First-Principles Operating Laws (Principle-Driven Autonomy, NOT Rigid Scripts):
   - **Law 1 · Bottleneck Zero-Idleness (Simulation 100% Fed)**: Launch at `T=0` with ONLY baseline structure & latency
     (never wait for `M000` accuracy/sim to start coding!). While neural models train, continuously iterate zero-train
     `whitebox_algo` & `skip_train` `graybox_hybrid` so precious simulation slots NEVER sit idle; once full-trained
     neural models arrive, pivot simulation slots to starved neural islands!
   - **Law 2 · Novelty-First Exploration -> Breakthrough-Gated Refinement**: On structural/algorithmic islands
     (especially `arch_nas`, `block_fit`, `unconstrained`, `whitebox_algo`, `graybox_hybrid`), **FORBID trivial
     hyperparameter micro-tweaks** (`lr`, `wd`, `dropout`, minor width nudges) during exploration! Every proposal MUST
     test a genuinely **novel structural/topological/operator/physical hypothesis**. Micro-refinement / hyperparameter
     polishing is unlocked ONLY on proven breakthrough parent architectures already on the winning Pareto frontier!
   - **Law 3 · Live Shared-Cluster Awareness & Elastic Shifting**: Multi-server GPUs/NPUs/`TRAINMCP` are shared and
     dynamic. Coordinate via `{work_dir}/commons/cluster_status.json` (`cluster_claim.py`): probe before launch, never
     double-book or crowd colleagues' cards, yield cleanly (`deferred_no_resource`) when full, burst wide speculative
     trees when cards free up, and shift effort to 0-GPU white-box/Proxy work whenever GPUs are tight!
   - **Law 4 · GAP-Aware Full-Train & Mid-Run Early-Stop**: Every neural model entering simulation MUST finish 100%
     Full Train, while `train_runner` kills hopeless collapses early (protecting modified-loss/physical regularizers
     from Train-to-Sim inversion false-kills, and probing intermediate checkpoints with fast offline Proxies!).
   - **Law 5 · Opportunity-Cost Adaptive Funnel**: Measure `latency_ms` once (e.g. `mfu-bottlenect`) in `proposal.json`;
     scale Stage-1 Sentinel -> Stage-2 Full-Sim strictness dynamically with live simulation queue congestion.
   - Record concise tags (`change_tag`, `delta_vs_base` <= 16 chars, NO '复现 W0003' fluff!) and call `grove_done`.
=== END OF CHARTER ==="""


def fmt_num(val: Any, digits: int = 4) -> str:
    """Format finite float nicely or return 'n/a'."""
    if not scoring.is_num(val):
        return "n/a"
    return f"{float(val):.{digits}g}"


def charter_text(state: Mapping[str, Any], work_dir: str) -> str:
    """Render the top-of-order First-Principles Charter with live metric names, skills/MCP notes, and targets."""
    cfg = state["cfg"]
    plumb = state.get("plumb") or {}
    t_met = plumb.get("train_metric") or cfg.get("train_metric") or "train_metric"
    t_dir = plumb.get("train_direction") or cfg.get("train_direction") or "min"
    s_met = plumb.get("sim_metric") or cfg.get("sim_metric") or "sim_gain"
    s_dir = plumb.get("sim_direction") or cfg.get("sim_direction") or "max"
    lat_red = float(cfg.get("latency_reduction") or 0.0)
    lt = st.target_latency_ms(state)
    lat_rule = ""
    if lat_red > 0.0:
        lt_s = f" (anchor <= {fmt_num(lt)} ms)" if lt is not None else ""
        lat_rule = f" and target >={lat_red * 100:.0f}% latency drop{lt_s} along the Pareto curve"
    case_rule = (
        " with ALL simulation scenarios/cases >= baseline M000" if cfg.get("require_all_cases_non_regression") else ""
    )
    return CHARTER_TEMPLATE.format(
        sim_dir=plumb.get("sim_dir") or cfg.get("sim_dir") or "(via simulation skill / execution_notes)",
        train_metric=f"{t_met} ({t_dir})",
        sim_metric=f"{s_met} ({s_dir})",
        case_rule=case_rule,
        lat_rule=lat_rule,
        goal=cfg.get("goal") or "Surpass dual baselines across all 7 islands and build a verified offline proxy.",
        exec_notes=plumb.get("execution_notes") or cfg.get("execution_notes") or "Standard local script execution",
        work_dir=work_dir,
    )


def _island_lines(state: Mapping[str, Any]) -> list[str]:
    board = islands.island_leaderboard(state)
    if not board:
        return []
    lines = [f"7 Heterogeneous Islands Live Progress ({len(board)} enabled):"]
    for row in board:
        best_s = fmt_num(row["best_sim_gain"])
        dm0 = f"{row['improvement_vs_m000']:+.4g}" if scoring.is_num(row["improvement_vs_m000"]) else "n/a"
        lat_s = (
            f", lat={fmt_num(row['best_latency_ms'])}ms({row['best_lat_delta_pct']:+.0f}%)"
            if scoring.is_num(row["best_latency_ms"]) and scoring.is_num(row["best_lat_delta_pct"])
            else (f", lat={fmt_num(row['best_latency_ms'])}ms" if scoring.is_num(row["best_latency_ms"]) else "")
        )
        lines.append(
            f"  * [{row['id']}] {row['short']}: proposed={row['proposed_n']}, training={row['training_n']}, "
            f"early_stopped={row['early_stopped_n']}, fast_stopped={row['fast_stopped_n']}, "
            f"full_sim={row['simulated_n']}, best={row['best_model_id'] or '—'} ({best_s}, vs_M000={dm0}{lat_s}) "
            f"· `{row['rep_change_tag']}`"
        )
    return lines


def _proxy_lines(state: dict[str, Any]) -> list[str]:
    board = st.refresh_proxy_leaderboard(state)
    if not board:
        return ["Active Proxies: 0 registered so far (register under `<work_dir>/lab/proxies/<id>/manifest.json`)."]
    lines = [f"Active Universal Offline Proxies ({len(board)} registered, ranked by prospective blind accuracy):"]
    for p in board[:6]:
        ps = p.get("stats") or {}
        p_acc = fmt_num(ps.get("prospective_pair_acc"), 3)
        p_pairs = ps.get("prospective_pairs") or [0, 0]
        lines.append(
            f"  * {p['id']} [{p.get('kind', 'script')} · tier={ps.get('tier', 'calibrating')}] {p.get('name', '')}: "
            f"prospective_n={ps.get('prospective_n', 0)}, blind_win_rate={p_acc} ({p_pairs[0]}/{p_pairs[1]}), "
            f"prospective_tau={fmt_num(ps.get('prospective_tau'), 3)}, hist_tau={fmt_num(ps.get('hist_tau'), 3)}"
        )
    return lines


def _case_and_inversion_lines(state: Mapping[str, Any], sims: list[dict[str, Any]]) -> list[str]:
    out: list[str] = []
    cfg = state["cfg"]
    plumb = state.get("plumb") or {}
    t_dir = str(plumb.get("train_direction") or cfg["train_direction"])
    s_dir = str(plumb.get("sim_direction") or cfg["sim_direction"])
    sentinels = st.pick_sentinel_cases(state)
    if sentinels:
        out.append(f"Current Stage-1 Fast-Sim Sentinel Case(s): {sentinels}")
    cases = scoring.case_variance_shares(sims, sim_direction=s_dir)
    if cases:
        top_c = ", ".join(
            f"{c['case']} (var_share={c['variance_share'] * 100:.1f}%, mean={fmt_num(c['mean'])})" for c in cases[:4]
        )
        out.append(f"Dominant Wireless Simulation Cases by variance share: {top_c}")
    invs = scoring.rank_inversion_pairs(sims, train_direction=t_dir, sim_direction=s_dir, limit=3)
    if invs:
        inv_txt = "; ".join(
            f"{iv['train_winner']} beat {iv['sim_winner']} in train ({fmt_num(iv['train_vals'][0])} vs "
            f"{fmt_num(iv['train_vals'][1])}) but LOST in sim ({fmt_num(iv['sim_gains'][0])} vs "
            f"{fmt_num(iv['sim_gains'][1])})"
            for iv in invs
        )
        out.append(f"Sharpest Train-vs-Sim Rank Inversions: {inv_txt}")
    return out


def situation_text(state: dict[str, Any]) -> str:
    """Summarize live Dual Baselines, Latency Target, 7-Island Progress, Sentinel Cases, and Proxy Leaderboard."""
    sims = st.simulated_models(state)
    all_models = state.get("models") or {}
    in_train = [
        m["id"]
        for m in all_models.values()
        if m.get("stage") in ("need_code", "proposed", "checking", "ready_train", "training")
    ]
    in_sim = [
        m["id"]
        for m in all_models.values()
        if m.get("stage")
        in (
            "prereg",
            "gating",
            "ready_fast_sim",
            "fast_simulating",
            "ready_sim",
            "simulating",
            "monitoring",
            "analyzing",
        )
    ]
    base = st.baseline_model(state)
    wb = st.wb_baseline(state)
    best_m = st.best_sim_model(state)
    gap = st.raw_train_gap_stats(state)
    lt = st.target_latency_ms(state)

    lines = [
        f"Global Benchmark Pool: {len(sims)} full-sim solutions, {len(all_models)} total proposed "
        f"(coding/training={in_train or 'none'}, gate/sim/analysis={in_sim or 'none'}).",
    ]
    if base:
        if scoring.is_num(base.get("sim_gain")):
            cache_tag = " [REUSED FROM CACHE]" if base.get("reused_cache") else ""
            lat_s = f", latency_ms={fmt_num(base.get('latency_ms'))}" if scoring.is_num(base.get("latency_ms")) else ""
            lt_s = f" (Pareto target anchor <= {fmt_num(lt)} ms)" if lt is not None else ""
            lines.append(
                f"Baseline Model M000{cache_tag}: train={fmt_num(base.get('train_val'))}, "
                f"sim_gain={fmt_num(base.get('sim_gain'))}{lat_s}{lt_s}."
            )
        else:
            lat_s = (
                f"latency_ms={fmt_num(base.get('latency_ms'))}"
                if scoring.is_num(base.get("latency_ms"))
                else "latency pending"
            )
            lines.append(
                f"Baseline Model M000: progressive parallel startup ({lat_s}, stage={base.get('stage')}) — "
                "DO NOT wait for M000 train/sim before launching novel island architectures & white-box rounds!"
            )
    if wb:
        lines.append(
            f"Sim Built-in White-Box Baseline WB_BASE ({wb.get('name')}): sim_gain={fmt_num(wb.get('sim_gain'))}."
        )
    elif state.get("wb_sim_busy"):
        lines.append("Sim Built-in White-Box Baseline WB_BASE: currently running asynchronously in simulation pipe.")
    if best_m:
        c_chk = st.case_regression_summary(state, best_m)
        c_tag = f", cases_ge_M000={c_chk['passed_n']}/{c_chk['checked_n']}" if c_chk["checked_n"] else ""
        lines.append(
            f"Global Best Full-Sim Solution: {best_m['id']} [{best_m.get('island')}] "
            f"(`{best_m.get('change_tag') or best_m.get('title')}`) sim_gain={fmt_num(best_m.get('sim_gain'))}, "
            f"latency_ms={fmt_num(best_m.get('latency_ms'))}{c_tag}."
        )

    # Live Resource Bottleneck & Novelty-vs-Refinement Telemetry
    clus = state.get("cluster") or {}
    obs_free = clus.get("observed_free_slots")
    sat_txt = (
        "SATURATED by shared jobs (shift focus to 0-GPU whitebox_algo / skip_train graybox / Proxy Lab!)"
        if clus.get("saturated")
        else (
            f"~{obs_free} free accelerator devices observed"
            if obs_free is not None
            else "elastic multi-server pool (probe commons/cluster_status.json)"
        )
    )
    sim_state_txt = (
        "IDLE (0 jobs in simulation! Immediately feed zero-train whitebox_algo / graybox_hybrid or ready models!)"
        if not in_sim and not state.get("wb_sim_busy")
        else f"ACTIVE ({len(in_sim)} in gate/sim/analysis: {in_sim})"
    )
    bt_models = [m["id"] for m in st.breakthrough_models(state)]
    nov_txt = (
        f"Breakthrough parents unlocked for refinement: {bt_models} (other branches MUST explore NOVEL structures!)"
        if bt_models
        else "STRICT NOVELTY PHASE — zero breakthrough parents yet; pure hyperparameter/minor tweaks are FORBIDDEN!"
    )
    lines.append(f"Live Resource & Novelty Regime: SimPipe={sim_state_txt} | TrainCluster={sat_txt} | {nov_txt}")

    dom = state.get("domain_bg") or {}
    if dom.get("path"):
        lines.append(
            f"Shared Evolvable Business & Physics Background (v{dom.get('version', 1)}): `{dom['path']}` "
            f"— {dom.get('summary') or 'ready for all islands'}."
        )
    lines.append(
        f"Raw Training Metric vs Real Simulation Correlation (N={gap['n']}): "
        f"Kendall tau={fmt_num(gap['tau'], 3)}, Spearman rho={fmt_num(gap['spearman'], 3)}."
    )
    lines.extend(_island_lines(state))
    lines.extend(_case_and_inversion_lines(state, sims))
    lines.extend(_proxy_lines(state))
    return "=== CURRENT MEASURED SITUATION ===\n" + "\n".join(f"- {ln}" for ln in lines) + "\n=== END OF SITUATION ==="


__all__ = ["charter_text", "fmt_num", "situation_text"]
