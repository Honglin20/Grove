"""Dynamic work-order brief builders for SimBridge's 11 specialized multi-island, early-stop & staged-sim roles."""

from __future__ import annotations

import json
import sys
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from grove.api import ContextProtocol

from . import charter, islands
from . import state as st


def _paths_header(ctx: ContextProtocol) -> str:
    s = ctx.state
    plumb = s.get("plumb") or {}
    sim_dir = plumb.get("sim_dir") or s["cfg"].get("sim_dir") or "(via simulation skill / execution_notes)"
    dom_path = Path(ctx.paths.work_dir) / "commons" / "domain_background.md"
    lines = [
        f"- Training / Algorithm Repository (`project_dir`): `{ctx.paths.project_dir}`",
        f"- Downstream Simulation (`sim_dir`, READ-ONLY if local): `{sim_dir}`",
        f"- Shared Multi-Block Business & Physics Background: `{dom_path}`",
        f"- Shared Proxy & Diagnostic Lab (`<work_dir>/lab/`): `{ctx.paths.work_dir / 'lab'}`",
        f"- Voluntary Empirical Reading Room: `{ctx.paths.work_dir / 'commons' / 'bulletin.md'}`",
        f"- Read-Only Cross-Island Bundle Library: `{ctx.paths.work_dir / 'commons' / 'bundles'}`",
    ]
    if s["cfg"].get("execution_notes"):
        lines.append(f"- Skills / Servers / MCP Directives (`execution_notes`): {s['cfg']['execution_notes']}")
    return "\n".join(lines)


def plumber_brief(ctx: ContextProtocol, error_hint: str = "") -> str:
    """Build brief for Stage-0 ``plumber`` wiring dual-repo or Skill/MCP execution contracts."""
    cfg = ctx.state["cfg"]
    err_block = f"\n## Previous Plumbing Failure to Fix\n```\n{error_hint}\n```\n" if error_hint else ""
    wb_hint = f"\nBuilt-in Sim White-Box Baseline Hint: {cfg['sim_wb_hint']}\n" if cfg.get("sim_wb_hint") else ""
    return (
        f"{charter.charter_text(ctx.state, str(ctx.paths.work_dir))}\n\n"
        "## Workspace Paths\n"
        f"{_paths_header(ctx)}\n"
        f"{err_block}{wb_hint}\n"
        "## Your Plumbing Assignment\n"
        "Inspect the Training Repository, `execution_notes`, and `sim_dir` (when configured), and deliver "
        "`contract.json` in your task directory:\n"
        "1. Local Script Mode: provide `train_cmd` (`{out_dir}`, `{seed}`), `sim_cmd` (`{model_dir}`, `{sim_dir}`, "
        "`{out_dir}`), optional `sim_fast_cmd` (`{model_dir}`, `{sim_dir}`, `{out_dir}`, `{cases}`), and optional "
        "`sim_wb_cmd` (`{sim_dir}`, `{out_dir}`) via wrappers in `<work_dir>/harness/` (never modify `sim_dir`).\n"
        "2. Progressive Fast Startup (ONLY baseline structure & latency needed at T=0 — NEVER wait on train/sim!):\n"
        '   - If remote GPUs/NPUs or `TRAINMCP` are used, set `"use_agent_train": true`, optionally probe currently '
        'free accelerator count into `"observed_free_devices": <int>` and `"cluster_pools": {...}`.\n'
        '   - If simulation uses a skill such as `dl-sim`, set `"use_sim_skill": true` (and `"run_wb_async": true` '
        "if built-in white-box baseline should run asynchronously via skill at Wave 0).\n"
        '   - Measure baseline model structure latency ONCE (e.g. via `mfu-bottlenect`) into `"base_latency_ms"`.\n'
        f"Configured hints: train_cmd={json.dumps(cfg['train_cmd'])}, sim_cmd={json.dumps(cfg['sim_cmd'])}, "
        f"sim_wb_cmd={json.dumps(cfg['sim_wb_cmd'])}, execution_notes={json.dumps(cfg['execution_notes'])}.\n"
        "List immutable case_ids, simulation_version and backend submission/query/cancel instructions in "
        "execution_notes. Do not place secrets in any report. Deliver `contract.json` and call `grove_done`."
    )


def domain_analyst_brief(ctx: ContextProtocol, focus: str = "") -> str:
    """Build brief for ``domain_analyst`` curating the shared evolvable ``domain_background.md``."""
    s = ctx.state
    dom = s.get("domain_bg") or {}
    ver = int(dom.get("version") or 0) + 1
    dom_path = Path(ctx.paths.work_dir) / "commons" / "domain_background.md"
    map_path = Path(ctx.paths.work_dir) / "commons" / "domain_map.json"
    mode_txt = f"Iterative Refinement -> v{ver}" if ver > 1 else "Initial Multi-Block Reverse-Engineering -> v1"
    focus_txt = f"\nSpecific Refinement Focus:\n{focus}\n" if focus else ""
    return (
        f"{charter.charter_text(s, str(ctx.paths.work_dir))}\n\n"
        f"{charter.situation_text(s)}\n\n"
        "## Workspace Paths\n"
        f"{_paths_header(ctx)}\n\n"
        f"## Shared Business & Multi-Block Physics Background ({mode_txt})\n"
        f"{focus_txt}"
        "Analyze the end-to-end business problem, input/output tensor physical meanings, **ALL major model blocks/"
        "operators & latency shares** (so multiple blocks and all 7 islands share one authoritative map), and "
        "downstream simulation scenarios / high-variance bottleneck sentinel cases.\n"
        f"Save `{dom_path}` and `{map_path}`, AND deliver `domain_background.md` + `domain_map.json` in your task "
        "directory, then call `grove_done`."
    )


def _recent_directions(state: Mapping[str, Any], island: str, exclude: str = "") -> str:
    """Show recent branches plus the last measured result even during a burst of parallel designs."""
    attempts = [m for m in reversed(islands.island_models(state, island)) if m["id"] != exclude]
    recent = attempts[:3]
    latest = next((m for m in attempts if m.get("sim_gain") is not None), None)
    if latest and latest not in recent:
        recent.append(latest)
    lines = []
    for m in recent:
        idea = m.get("hypothesis") or m.get("brief") or m.get("change_tag") or ""
        evidence = m.get("analysis_summary") or m.get("early_stop_reason") or m.get("last_gate_rejection") or ""
        lines.append(
            f"- {m['id']} [{island}, {m['stage']}, {m.get('novelty_axis') or 'unspecified'}] "
            f"{idea[:120]} | gain={charter.fmt_num(m.get('sim_gain'))} {evidence[:120]}"
        )
    return "\n".join(lines)


def director_brief(
    ctx: ContextProtocol,
    *,
    free_scientists: int,
    free_train_slots: int,
    unlimited_train: bool,
    sim_hungry: bool,
    active_explorations: list[str],
) -> str:
    """Show the director the ready queue and evidence for independent proposals."""
    s = ctx.state
    inbox_lines = [f"  - [{m['kind']}] {m['summary']}" for m in s.get("inbox") or ()]
    notes_lines = [f"  - {n}" for n in (s.get("notes") or ())[-5:]]
    enabled = s["cfg"]["enabled_islands"]
    unseeded = [iid for iid in enabled if not islands.island_models(s, iid)]
    clus = s.get("cluster") or {}
    bt_ids = [m["id"] for m in st.breakthrough_models(s)]
    history = "\n".join(filter(None, (_recent_directions(s, iid) for iid in enabled)))
    ready = [f"{m['id']} ({m['island']})" for m in st.schedule_ready_sims(
        s, [m for m in s["models"].values() if m["stage"] in ("ready_sim", "ready_fast_sim")]
    )]
    if clus.get("saturated"):
        cap_txt = "last placement deferred, keep inspecting live work and prepare independent tests"
    elif unlimited_train:
        cap_txt = (
            f"ELASTIC MULTI-SERVER (recommended wave: up to {free_train_slots} parallel neural proposals; "
            "check commons/cluster_status.json)"
        )
    else:
        cap_txt = str(free_train_slots)
    sim_alert = (
        "\n- Simulation is idle. Consider a useful ready candidate or a meaningful no-train experiment. "
        "Do not fill a slot with a duplicate.\n"
        if sim_hungry
        else "\n"
    )
    return (
        f"{charter.charter_text(s, str(ctx.paths.work_dir))}\n\n"
        f"{charter.situation_text(s)}\n\n"
        "## Workspace Paths\n"
        f"{_paths_header(ctx)} · Cluster Board: `{ctx.paths.work_dir / 'commons' / 'cluster_status.json'}`\n\n"
        "## Live Resource Capacity & Novelty Status\n"
        f"- Enabled Islands ({len(enabled)}): `{enabled}` · Unseeded: `{unseeded or 'all seeded'}`\n"
        f"- Open Proxy-Lab Scientist Slots (`explore`): **{free_scientists}** "
        f"(active: {active_explorations or 'none'})\n"
        f"- Open Neural Training Capacity (`propose_model`): **{cap_txt}**\n"
        f"- Eligible refinement parents: `{bt_ids or 'none'}`\n"
        f"- Current island_weights: {s['island_weights']}\n"
        f"- Ready simulation queue: {ready or 'empty'}"
        f"{sim_alert}\n"
        f"## Recent attempts and pending branches\n{history or 'No prior island attempts.'}\n\n"
        "## New Events Since Last Director Turn\n"
        + (
            "\n".join(inbox_lines)
            if inbox_lines
            else "  - (Progressive parallel T=0 turn — launch immediately without waiting on M000 train/sim!)"
        )
        + ("\n\n## User Runtime Guidance (`grove_note`)\n" + "\n".join(notes_lines) if notes_lines else "")
        + "\n\n## Your Decision Task (`decision.json`)\n"
        "1. Advance independent branches without waiting. Review live work, failures and resource compatibility. "
        "Start with genuinely different mechanisms. On each propose_model, write the nearest prior attempt, "
        "its limitation, the mechanism change and a falsifiable prediction in brief. State novelty_tier and "
        "novelty_axis. Pivot when stalled unless a decisive test or an implementation repair remains.\n"
        "2. Choose priorities using likely gain, information value, missing frontier points, cost and neglected "
        "directions. Update island_weights (0.2 to 5, larger first, persistent until changed). Equal weights use "
        "proposal order, so list high-priority actions first. No fixed shares or automatic proxy veto.\n"
        "3. Use explore or refine_domain when useful. Keep change_tag and delta_vs_base descriptive and concise."
    )


def scientist_brief(ctx: ContextProtocol, exp: Mapping[str, Any]) -> str:
    """Build brief for ``scientist`` executing an open-ended root-cause or universal Script/Skill proxy branch."""
    parent_note = f"\nFollow-up chain from exploration `{exp['parent_exp']}`." if exp.get("parent_exp") else ""
    return (
        f"{charter.charter_text(ctx.state, str(ctx.paths.work_dir))}\n\n"
        f"{charter.situation_text(ctx.state)}\n\n"
        "## Workspace Paths\n"
        f"{_paths_header(ctx)}\n\n"
        f"## Exploration Branch `{exp['id']}` — {exp.get('title', 'Universal Proxy & Root-Cause Lab')}"
        f"{parent_note}\n"
        f"Focus / Assignment:\n{exp.get('focus', '')}\n\n"
        "## Open Research Freedom & Universal Proxy Packaging\n"
        "Optionally consult the domain background, bulletin or archived results. Find high-gain candidates "
        "with a short offline list. Audit missed winners, ties, sample coverage and contradictions between islands. "
        "Never simulate a candidate to score it. Package any approach under `<work_dir>/lab/proxies/<proxy_id>/`.\n"
        '1. **Script Proxy (`kind: "script"`)**: `entry: ["$GROVE_PYTHON", "run_proxy.py", "--model-dir", '
        '"{model_dir}", "--out", "{out_json}"]` writing `{"proxy_score": <float>, "diagnostics": {...}}`.\n'
        '2. **LLM Diagnostic Skill Proxy (`kind: "skill"`)**: `skill_file: "SKILL.md"` (+ optional probe tools).\n\n'
        "Deliver `outcome.json` and `lab_note.md`, then call `grove_done`."
    )


def architect_brief(
    ctx: ContextProtocol,
    model: Mapping[str, Any],
    *,
    error_hint: str = "",
    gate_rejection_hint: str = "",
) -> str:
    """Build island-specialized brief for ``architect`` implementing or repairing a candidate in its Git worktree."""
    s = ctx.state
    cfg = s["cfg"]
    isl_id = str(model.get("island") or "arch_nas")
    spec = islands.get_island_spec(isl_id)
    allowed = islands.island_editable_scope(cfg, isl_id)
    scope_txt = (
        f"Allowed editable paths for `{isl_id}`: `{allowed}`"
        if allowed
        else (
            f"Editable scope: follow `{isl_id}` paradigm rules within this worktree "
            "(never touch `.grove/` or `sim_dir`)."
        )
    )
    lt = st.target_latency_ms(s)
    base_m = st.baseline_model(s) or {}
    lat_note = ""
    if spec.get("latency_sensitive"):
        red = float(cfg.get("latency_reduction") or 0.0)
        if red > 0.0:
            lt_s = (
                f" (<= `{charter.fmt_num(lt)} ms` vs M000 `{charter.fmt_num(base_m.get('latency_ms'))} ms`)"
                if lt
                else ""
            )
            lat_note = f"- Latency guide of {red * 100:.0f}% reduction{lt_s}. Higher-gain points remain welcome.\n"
    parent_id = model.get("parent")
    parent_m = (s["models"].get(parent_id) if parent_id else None) or {}
    parent_note = (
        f"- Parent `{parent_id}` (`{parent_m.get('change_tag') or 'base'}`): "
        f"sim_gain={charter.fmt_num(parent_m.get('sim_gain'))}, "
        f"latency_ms={charter.fmt_num(parent_m.get('latency_ms'))}, "
        f"hint={parent_m.get('island_next_hint') or parent_m.get('analysis_summary') or 'in-flight/base'}\n"
        if parent_id
        else ""
    )
    cross_bundle_note = (
        "\n### Optional Cross-Island Bundle Access (Island 7 `graybox_hybrid`)\n"
        f"You may VOLUNTARILY inspect `{ctx.paths.work_dir / 'commons' / 'bundles' / 'index.json'}` and copy any "
        'completed island\'s bundle self-contained into your solution (set `"skip_train": true` if no GPU retrain).\n'
        if spec.get("allow_cross_bundles")
        else ""
    )
    no_train_note = (
        "\n### Direct No-Train Bundle Export (`whitebox_algo`)\n"
        "Export your pure white-box algorithm via `bundle_export/` or `export_bundle.py --out-dir <dir>`.\n"
        if not spec.get("needs_train", True)
        else ""
    )
    unlocked = any(p["id"] == parent_id for p in st.breakthrough_models(s))
    recent = _recent_directions(s, isl_id, str(model["id"]))
    if model.get("repair_of"):
        review = (
            f"Repair {model['repair_of']} only. Preserve its declared tier and hypothesis "
            f"({model.get('hypothesis') or 'see prior proposal'}). Fix the fault without redesigning the experiment."
        )
    else:
        review = (
            "Compare the closest existing attempt. What failed, or is still uncertain? What mechanism changes? "
            "Which case or offline observation distinguishes it, and what outcome would falsify it? "
            "If the mechanism is exhausted, change it substantially. If continuing, justify the decisive new test."
        )
        if not unlocked:
            review += " Refinement is locked. Redesign a requested micro-tweak before coding. Never just relabel it."
    fix_err = f"\n## Required revision\n```\n{error_hint}\n```\n" if error_hint else ""
    fix_gate = (
        f"\n## SIMULATION GATEKEEPER REJECTION — FIX REQUIRED\n```\n{gate_rejection_hint}\n```\n"
        if gate_rejection_hint
        else ""
    )
    return (
        f"{charter.charter_text(s, str(ctx.paths.work_dir))}\n\n"
        f"{charter.situation_text(s)}\n"
        f"{fix_err}{fix_gate}\n"
        f"## Candidate `{model['id']}` — **{spec['title']}** "
        f"(`{isl_id}` · planned tier={model.get('novelty_tier') or 'judge independently'})\n"
        f"- Paradigm: {spec['paradigm']}\n"
        f"- {scope_txt}\n"
        f"{lat_note}{parent_note}"
        f"- Assignment: {model.get('brief', '')}\n"
        f"- Review before submission. {review}\n"
        f"## Recent same-island attempts\n{recent or 'First branch. Identify a baseline limitation.'}\n"
        f"- Shared Business & Multi-Block Background: `{ctx.paths.work_dir / 'commons' / 'domain_background.md'}`\n"
        f"- Voluntary Empirical Bulletin: `{ctx.paths.work_dir / 'commons' / 'bulletin.md'}`\n"
        f"{cross_bundle_note}{no_train_note}\n"
        "## Deliverables (`proposal.json`)\n"
        "1. Report latency_ms once using the user's measurement procedure where provided.\n"
        "2. Give concise change_tag and delta_vs_base. Independently judge the implemented change. "
        "Write novelty_tier (novel or refinement), a descriptive novelty_axis and a nonempty hypothesis "
        "summarizing your review in at most 240 characters. Missing judgments or locked refinements are "
        "returned before training. A new label alone is insufficient.\n"
        "Write `proposal.json` and call `grove_done`."
    )


def train_runner_brief(
    ctx: ContextProtocol,
    model: Mapping[str, Any],
    *,
    artifact_dir: str,
    anon_artifact_dir: str,
    commons_bundle_dir: str,
    local_train_argv: list[str],
    cluster_claim_script: str = "",
) -> str:
    """Build brief for ``train_runner`` with shared-cluster coordination, deferred yield, and GAP-aware early-stop."""
    s = ctx.state
    base = st.baseline_model(s) or {}
    work_str = str(ctx.paths.work_dir)
    claim_hint = (
        f"- Shared Multi-Server Cluster Coordinator (`commons/cluster_status.json`):\n"
        f"  Before launching on a shared GPU/NPU server, probe free cards (`nvidia-smi` / `npu-smi` / `TRAINMCP`) — "
        f"NEVER crowd colleagues' occupied devices! Atomically claim your device via:\n"
        f'  `"{sys.executable}" "{cluster_claim_script}" acquire --work-dir "{work_str}" '
        f'--model-id "{model["id"]}" --pool <server_or_mcp> --device <dev_id> --free-total <remaining_free_int>`\n'
        f'  (Release on finish/kill with `release --work-dir "{work_str}" --model-id "{model["id"]}" '
        "--free-total <free_int>`).\n"
        if cluster_claim_script
        else ""
    )
    exec_notes = s["plumb"].get("execution_notes") or s["cfg"].get("execution_notes") or s["cfg"].get("goal") or "local"
    cmd_hint = (
        "To select an idle LOCAL GPU/NPU, atomically claim its numeric device then return train_result.json "
        '{"status":"local","backend":"local-gpu","device":"0","accelerator":"gpu"} and grove_done. '
        "Use local-npu and npu for NPU. Grove launches the local script itself. Never launch it manually. "
        f"Training command reference: "
        f"`{json.dumps(local_train_argv, ensure_ascii=False)}`\n"
        if local_train_argv
        else "- Execute full training via the healthiest currently-free GPU/NPU server or `TRAINMCP` tool described "
        "in `execution_notes` / `goal`!\n"
    )
    return (
        f"{charter.charter_text(s, work_str)}\n\n"
        f"## Full-Training, Live Cluster Claim & GAP-Aware Early-Stop for `{model['id']}` (`{model.get('island')}`)\n"
        f"- Change Tag: `{model.get('change_tag') or model.get('title')}` "
        f"(`novelty_axis={model.get('novelty_axis') or 'unspecified'}`)\n"
        f"- Reported Latency (ms): `{charter.fmt_num(model.get('latency_ms'))}`\n"
        f"- Baseline M000 Train Metric: `{charter.fmt_num(base.get('train_val'))}`\n"
        f"- Execution / Hardware / MCP Notes: {exec_notes}\n"
        f"{claim_hint}{cmd_hint}"
        f"- Target Exported Bundle Directory (`artifact_dir`): `{artifact_dir}`\n"
        f"- Anonymized Blind Bundle Copy (`anon_artifact_dir`): `{anon_artifact_dir}`\n"
        f"- Commons Read-Only Snapshot (`commons_bundle_dir`): `{commons_bundle_dir}`\n\n"
        "## Instructions\n"
        "1. Probe free capacity across allowed GPU/NPU servers & `TRAINMCP`. If ALL shared devices are temporarily "
        "100% occupied by colleagues and no remote queue is available, do NOT crash — write `train_result.json` with "
        '`{"status": "deferred_no_resource", "observed_free_devices": 0, "reason": "..."}` and call `grove_done`.\n'
        f"2. Submit full training asynchronously with key {model['submission_key']}. Check key before any retry. "
        'Return train_result.json immediately: {"status":"submitted","backend":"...","job_id":"...",'
        '"device":"...","notes":"log location","cluster_pools":{},"observed_free_devices":0}. '
        "Use running or queued only if confirmed. Never block on grove_watch. Do not release the claim until "
        "the job ends. Report status unknown on uncertain submission and failed only on definite failure. "
        "Call grove_done. Subsequent batch inspections handle monitoring, cancellation and fetching artifacts."
    )


def blind_assessor_brief(
    ctx: ContextProtocol,
    *,
    model: Mapping[str, Any],
    proxy: Mapping[str, Any],
    anon_artifact_dir: str,
    blind_pack_path: str,
) -> str:
    """Build strictly isolated brief for ``blind_assessor`` executing an LLM ``Skill Proxy`` pre-registration."""
    del model
    proxy_dir = Path(ctx.paths.work_dir) / "lab" / "proxies" / str(proxy["id"])
    skill_path = proxy_dir / str(proxy.get("skill_file") or "SKILL.md")
    dir_way = proxy.get("direction", "max")
    return (
        "=== BLIND PROSPECTIVE SKILL ASSESSMENT (Pre-Simulation Lock) ===\n"
        f"You are executing candidate LLM Diagnostic Skill Proxy `{proxy['id']}` ({proxy.get('name', '')}).\n\n"
        f"1. Follow `{skill_path}` (helper offline probe tools live in `{proxy_dir}`).\n"
        f"2. Target prediction bundle directory to evaluate offline: `{anon_artifact_dir}`.\n"
        f"3. Reference anchor pack for calibration / pairwise comparison: `{blind_pack_path}`.\n"
        f"4. Score direction: `{dir_way}`.\n\n"
        "Never invoke simulation, including sentinels, or read results for this candidate. Write `prediction.json` "
        '(`{"proxy_score": <finite float>, "confidence": <0..1>, "rationale": "..."}`) and call `grove_done`.'
    )


def sim_gatekeeper_brief(ctx: ContextProtocol, model: Mapping[str, Any]) -> str:
    """Build brief for ``sim_gatekeeper`` enforcing full-train, bundle & novelty gates while welcoming Pareto points."""
    s = ctx.state
    base = st.baseline_model(s) or {}
    wb = st.wb_baseline(s)
    isl_id = str(model.get("island") or "arch_nas")
    spec = islands.get_island_spec(isl_id)
    lt = st.target_latency_ms(s)
    bt_ids = {m["id"] for m in st.breakthrough_models(s)}
    parent_id = str(model.get("parent") or "")
    refinement_allowed = parent_id in bt_ids or bool(model.get("repair_of") and model.get("novelty_tier") == "refinement")
    return (
        f"{charter.charter_text(s, str(ctx.paths.work_dir))}\n\n"
        f"## Simulation Admission Review for `{model['id']}` ({spec['title']})\n"
        f"- Change Tag: `{model.get('change_tag') or model.get('title')}` "
        f"· Delta vs M000: `{model.get('delta_vs_base')}`\n"
        f"- Novelty declaration: {model.get('novelty_tier') or 'undeclared'} / {model.get('novelty_axis') or 'n/a'} "
        f"(parent {parent_id or 'M000'}, breakthrough_refinement_unlocked={refinement_allowed})\n"
        f"- Hypothesis: {model.get('hypothesis') or 'missing'}\n"
        f"{_recent_directions(s, isl_id, str(model['id']))}\n"
        f"- Island: `{isl_id}` (`needs_train={spec.get('needs_train')}`, `full_trained={model.get('full_trained')}`)\n"
        f"- Intent: `{model.get('intent', 'gain')}` · Prior Gate Rejections: `{model.get('gate_rejections', 0)}`\n"
        f"- Offline Training Metric: `{charter.fmt_num(model.get('train_val'))}` "
        f"(M000: `{charter.fmt_num(base.get('train_val'))}`)\n"
        f"- Reported Latency (ms): `{charter.fmt_num(model.get('latency_ms'))}` "
        f"(M000: `{charter.fmt_num(base.get('latency_ms'))}`, Pareto Target Anchor: `<= {charter.fmt_num(lt)}`)\n"
        f"- Pre-Registered Offline Proxy Scores: `{json.dumps(model.get('prereg') or {}, ensure_ascii=False)}`\n"
        f"- Dual Simulation Targets: M000=`{charter.fmt_num(base.get('sim_gain'))}`, "
        f"WB_BASE=`{charter.fmt_num(wb.get('sim_gain') if wb else None)}`\n"
        f"- Exported Universal Prediction Bundle Directory: `{model.get('artifact_dir')}`\n\n"
        "## Review Instructions\n"
        "Check full training when required, bundle integrity and causality. Independently compare the claimed "
        "mechanism to the actual change and recent attempts. Reject disguised knob sweeps on any island. "
        "Check that a control tests a specific competing explanation. A repair inherits its experiment. "
        "Never veto high gain for missing a latency guide or a weak proxy alone. "
        "Return approve or reject with evidence and actionable fix_instructions.\n"
        "Write `gate_decision.json` and call `grove_done`."
    )


def wb_sim_brief(ctx: ContextProtocol) -> str:
    """Build brief for ``sim_monitor`` measuring built-in white-box baseline ``WB_BASE`` asynchronously at Wave 0."""
    s = ctx.state
    plumb = s.get("plumb") or {}
    cfg = s["cfg"]
    hint = plumb.get("sim_wb_hint") or cfg.get("sim_wb_hint") or "simulation built-in traditional white-box baseline"
    exec_notes = plumb.get("execution_notes") or cfg.get("execution_notes") or cfg.get("goal") or ""
    return (
        "=== WAVE-0 PARALLEL BUILT-IN WHITE-BOX BASELINE (`WB_BASE`) MEASUREMENT ===\n"
        f"Built-in White-Box Baseline Hint: {hint}\n"
        f"Simulation Environment / Skill Directives: {exec_notes}\n\n"
        f"Submission key {ctx.paths.run_dir.name}/WB_BASE/wb_sim. Cases: {s['case_ids']}. "
        "Submit once. Immediately return sim_monitor.json with status submitted/running/queued, backend and job_id "
        "and call grove_done. Only if already completed use the following result format. "
        "1. Run the simulation environment's built-in traditional white-box baseline across all scenarios/cases "
        "(using `dl-sim` or the simulation entrypoint).\n"
        '2. Write `sim_monitor.json` (`{"ok": true, "name": "WB_BASE", "sim_gain": <float>, "cases": {...}, '
        '"health_status": "healthy"}`) in your task directory and call `grove_done`.'
    )


def sim_monitor_brief(
    ctx: ContextProtocol,
    model: Mapping[str, Any],
    *,
    sim_tier: str,
    sentinel_cases: list[str],
) -> str:
    """Build brief for ``sim_monitor`` executing Stage-1 Sentinel Fast Sim or Stage-2 Full Sim (CLI or Skill)."""
    s = ctx.state
    backlog = sum(
        1
        for mid, m in (s.get("models") or {}).items()
        if mid != model.get("id") and m.get("stage") in ("ready_sim", "simulating", "monitoring")
    )
    tier_banner = (
        f"STAGE-1 FAST SENTINEL PROBE (Run ONLY sentinel cases: {sentinel_cases})"
        if sim_tier == "fast"
        else "STAGE-2 FULL ALL-SCENARIOS / ALL-CASES SIMULATION"
    )
    exec_notes = s["plumb"].get("execution_notes") or s["cfg"].get("execution_notes") or s["cfg"].get("goal") or ""
    cmd_block = f"Use simulation Skill/MCP per these instructions: {exec_notes}.\n"
    fast_note = (
        f'   (Live Full-Sim Queue Backlog = `{backlog}`. You may optionally include `"recommend_full_sim": true/false` '
        "in `sim_monitor.json` if sentinel diagnostics reveal decisive Pareto value or severe numerical collapse.)\n"
        if sim_tier == "fast"
        else ""
    )
    return (
        f"=== REAL SIMULATION EXECUTION & HEALTH MONITOR — {tier_banner} ===\n"
        f"Candidate: `{model['id']}` (`{model.get('island')}` · `{model.get('change_tag') or model.get('title')}` · "
        f"latency_ms=`{charter.fmt_num(model.get('latency_ms'))}`)\n"
        f"Bundle Directory: `{model.get('artifact_dir')}`\n"
        f"Simulation Tier: `{sim_tier}`\n\n"
        f"Submission key {model['submission_key']}. Frozen case IDs: {model['expected_cases']}. "
        "Submit only once, immediately return sim_monitor.json with status submitted/running/queued, backend and "
        "job_id and call grove_done. Only provide final scores if already completed.\n"
        f"{cmd_block}"
        "2. Verify clean execution (no NaN/Inf/hangs) and write `sim_monitor.json` "
        f'(`{{"ok": true, "sim_tier": "{sim_tier}", "sim_gain": <float>, "cases": {{...}}, '
        '"health_status": "healthy", "notes": "..."}`) in your task directory, then call `grove_done`.\n'
        f"{fast_note}"
    )


def sim_analyst_brief(ctx: ContextProtocol, model: Mapping[str, Any]) -> str:
    """Build brief for ``sim_analyst`` performing 6-dimension post-simulation attribution & commons archival."""
    s = ctx.state
    mid = str(model["id"])
    base = st.baseline_model(s) or {}
    wb = st.wb_baseline(s)
    c_chk = st.case_regression_summary(s, model)
    arch_dir = Path(ctx.paths.work_dir) / "benchmark" / "sim_archive" / mid
    bulletin_path = Path(ctx.paths.work_dir) / "commons" / "bulletin.md"
    return (
        f"{charter.charter_text(s, str(ctx.paths.work_dir))}\n\n"
        f"{charter.situation_text(s)}\n\n"
        f"## Post-Simulation Deep Attribution for `{mid}` (Island: `{model.get('island') or 'baseline'}`)\n"
        f"- Change Tag: `{model.get('change_tag')}` · Delta vs M000: `{model.get('delta_vs_base')}`\n"
        f"- Prediction to test: {model.get('hypothesis') or model.get('brief') or 'baseline reference'}\n"
        f"- Offline Train Metric: `{charter.fmt_num(model.get('train_val'))}` · "
        f"Latency (ms): `{charter.fmt_num(model.get('latency_ms'))}`\n"
        f"- Locked Pre-Sim Proxy Scores: `{json.dumps(model.get('prereg') or {}, ensure_ascii=False)}`\n"
        f"- **Measured Full Simulation Gain**: **`{charter.fmt_num(model.get('sim_gain'))}`** "
        f"(vs M000=`{charter.fmt_num(base.get('sim_gain'))}`, "
        f"vs WB_BASE=`{charter.fmt_num(wb.get('sim_gain') if wb else None)}`)\n"
        f"- **All-Cases Non-Regression vs M000**: `{c_chk['passed_n']}/{c_chk['checked_n']}` cases >= M000 "
        f"(worst case: `{c_chk['worst_case']}` `{charter.fmt_num(c_chk['worst_delta'])}`)\n"
        f"- **Per-Scenario Breakdown**: `{json.dumps(model.get('cases') or {}, ensure_ascii=False)}`\n"
        f"- Candidate Prediction Bundle: `{model.get('artifact_dir')}`\n"
        f"- Permanent Archive Directory: `{arch_dir}`\n"
        f"- Public Voluntary Reading Room: `{bulletin_path}`\n\n"
        "## Archive every result\n"
        "In summary, compare the prediction to measured gains, affected cases and baselines. Separate evidence "
        "from speculation. In island_next_hint, explain whether to continue, run a decisive control, fix a defect "
        "or switch mechanisms. In proxy_feedback, identify missed winners and false alarms where observable.\n"
        "Deliver attribution.md and attribution.json in your task directory for permanent archival. "
        "Append to the voluntary bulletin only for an important gain, transferable failure, contradiction "
        "or other reusable finding. Cite the candidate and cases. Then call `grove_done`."
    )


def reporter_brief(
    ctx: ContextProtocol,
    *,
    milestone: Mapping[str, Any],
    stats_json_path: str,
    is_final: bool = False,
) -> str:
    """Build brief for ``reporter`` producing a periodic multi-island milestone report or final campaign report."""
    kind_title = "FINAL MULTI-ISLAND CAMPAIGN REPORT" if is_final else f"PERIODIC MILESTONE REPORT `{milestone['id']}`"
    reports_dir = Path(ctx.paths.work_dir) / "reports"
    ms_file = reports_dir / ("FINAL_REPORT.md" if is_final else f"milestone-{milestone['id']}.md")
    latest_file = reports_dir / "LATEST_REPORT.md"
    return (
        f"{charter.charter_text(ctx.state, str(ctx.paths.work_dir))}\n\n"
        f"## {kind_title}\n"
        f"Objective statistical ledger (use exact script numbers!): `{stats_json_path}`\n"
        f"Shared business & physics background: `{ctx.paths.work_dir / 'commons' / 'domain_background.md'}`\n"
        f"Shared empirical bulletin: `{ctx.paths.work_dir / 'commons' / 'bulletin.md'}`\n\n"
        "Write a clear, decision-ready report covering FIVE mandatory sections:\n"
        "1. **Dual-Baseline, Multi-Tier Simulation Funnel & Per-Case Non-Regression Status**;\n"
        "2. **7-Island Progress, Latency-Reduction Pareto Frontier & Unconstrained/White-Box Ceiling**;\n"
        "3. **Prospective high-gain recall, coverage and top-1 regret, with rank diagnostics**\n"
        "4. **Root-Cause Map & Shared Business Background Evolution**;\n"
        "5. **Explicit Judgment on Next Steps (对下一步方向的判断)**.\n\n"
        f"Save Markdown to `{ms_file}` and `{latest_file}`, and in your task directory deliver `milestone.md` plus "
        '`digest.json` (`{"headline": "...", "next_judgment": "...", "next_priorities": ["..."], "markdown": "..."}`), '
        "then call `grove_done`."
    )


__all__ = [
    "architect_brief",
    "blind_assessor_brief",
    "director_brief",
    "domain_analyst_brief",
    "plumber_brief",
    "reporter_brief",
    "scientist_brief",
    "sim_analyst_brief",
    "sim_gatekeeper_brief",
    "sim_monitor_brief",
    "train_runner_brief",
]
