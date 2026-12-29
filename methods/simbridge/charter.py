"""SimBridge Multi-Island Objective Charter and live measured situation digest (Skills/MCP + 7 Islands + Staged Sim)."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from . import islands, scoring
from . import state as st

CHARTER_TEMPLATE = """=== SIMBRIDGE RESEARCH CHARTER ===
User goal — {goal}
Execution, skills and MCP — {exec_notes}
The simulation at {sim_dir}, its scenarios and all cases are read-only. Analyze code, data and results freely.
Use authorized tools. Never modify Grove state, spawn subagents, touch unrelated jobs or power off machines.

Research goals
- Pursue the highest measured {sim_metric}{case_rule}. White-box algorithms and unconstrained models can
  independently set the record. Map the gain–latency Pareto frontier{lat_rule}. Latency guides exploration
  and never vetoes a high-gain design. Use the user's measurement procedure and report latency_ms once.
- Develop any offline proxy that can shortlist high-gain candidates. Use {train_metric}, data, model behavior
  or other available offline evidence. Freeze predictions before any simulation, including sentinels.
  Prioritize prospective top-K recall. Top-1 regret and global rank agreement are diagnostics.
- Each island advances its own tree. Compare the closest previous or pending idea before every design.
  Start with a distinct mechanism. When evidence refutes it or progress stalls without a discriminating
  next test, change the mechanism. Continue a promising line with a reason. No cosmetic parameter sweeps.
  Refinement requires an unlocked parent. A repair preserves the original experiment.

Execution
- Return promptly after a submission. While work runs, design independent branches, inspect jobs, repair
  failures or plan the next useful test. Never wait for another island, M000 or a proxy to finish.
- Use any compatible authorized GPU, NPU or remote training MCP. Check {work_dir}/commons/cluster_status.json
  and claim devices without double-booking. Defer cleanly when none are available. Only fully trained neural
  candidates enter simulation. Consider stage, loss changes and evidence of train-to-sim inversions before
  early stopping. Confirm a requested cancellation before treating the resource as free.
- Spend scarce simulation slots on credible gain, frontier coverage or decisive evidence. Record every result.
  Read {work_dir}/commons/domain_background.md, bulletin.md and the simulation archive at your discretion.
  Transfer successes or failures across islands only when useful. Keep tags concise and call `grove_done`.
=== END OF CHARTER ==="""


def fmt_num(val: Any, digits: int = 4) -> str:
    """Format finite float nicely or return 'n/a'."""
    if not scoring.is_num(val):
        return "n/a"
    return f"{float(val):.{digits}g}"


def charter_text(state: Mapping[str, Any], work_dir: str) -> str:
    """Render the shared research goals and execution boundaries for this run."""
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
        lat_rule = f" with a {lat_red * 100:.0f}% latency reduction guide{lt_s}"
    case_rule = (
        " with no case regression against M000" if cfg.get("require_all_cases_non_regression") else ""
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
    lines = [f"Active offline proxies ({len(board)} registered, prospective high-gain recall first):"]
    for p in board[:6]:
        ps = p.get("stats") or {}
        p_acc = fmt_num(ps.get("prospective_pair_acc"), 3)
        p_pairs = ps.get("prospective_pairs") or [0, 0]
        lines.append(
            f"  * {p['id']} [{p.get('kind', 'script')} · tier={ps.get('tier', 'calibrating')}] {p.get('name', '')}: "
            f"prospective_n={ps.get('prospective_n', 0)}, top3_recall={fmt_num(ps.get('top3_recall'), 3)}, "
            f"top1_regret={fmt_num(ps.get('top1_regret'))}, mixed_pair_acc={p_acc} ({p_pairs[0]}/{p_pairs[1]}), "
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
        "last placement deferred, continue independent work while probing other compatible resources"
        if clus.get("saturated")
        else (
            f"~{obs_free} free accelerator devices observed"
            if obs_free is not None
            else "elastic multi-server pool (probe commons/cluster_status.json)"
        )
    )
    sim_state_txt = (
        "IDLE (consider the most informative ready experiment)"
        if not in_sim and not state.get("wb_sim_busy")
        else f"ACTIVE ({len(in_sim)} in gate/sim/analysis: {in_sim})"
    )
    bt_models = [m["id"] for m in st.breakthrough_models(state)]
    nov_txt = f"Parents eligible for refinement by evidence: {bt_models or 'none'}. Check whether refinement is useful."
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
