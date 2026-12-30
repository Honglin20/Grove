"""Dynamic XAI work orders with role-specific evaluation feedback."""

from __future__ import annotations

import json
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from grove.api import ContextProtocol

from . import charter, scoring
from . import state as st

SELF_AUDIT_CHECKLIST_BLOCK = """## Mandatory Self-Audit Checklist (Verify & Record `checklist` in `proposal.json`!)
Answer these five questions honestly. An incremental experiment may be worthwhile. For a micro-tweak set
`not_micro_tweak=false` and show Train ablations, expected gain, remaining headroom and a stopping condition:
1. `pure_whitebox`: Is 100% of final inference transparent, human-interpretable white-box code (explicit math,
   analytical/signal operators, symbolic formulas, or readable rules/programs — zero black-box neural layers and zero
   loading/calling `M000` neural weights at inference)? (Note: analyzing `M000` weights or distilling/fitting `M000`
   outputs on `train` during development to obtain the interpretable algorithm is fully allowed!)
2. `not_micro_tweak`: Did I introduce a **genuine mathematical/structural change** (new operator, basis, distilled
   symbolic formula/rule, weight-decompiled mechanism, closed-loop feedback, or likelihood) rather than merely nudging
   constants/thresholds/window sizes?
3. `residual_targeted`: Is this structure directly motivated by measured data/model structure on `train` (residuals,
   `M000` weight/activation structure, teacher distillation fidelity, or `Train -> Valid` generalization gap)?
4. `escaped_plateau`: If prior attempts in this direction slowed down, did I boldly jump to a new framework instead of
   piling ad-hoc patches onto a saturated baseline?
5. `train_only_calibrated`: Were all data probes, teacher output fits/distillations, and constants calibrated strictly
   on `train` (never fitted on `valid` or `test`)?"""


def _max_params_text(state: Mapping[str, Any]) -> str:
    limit = int(state["cfg"]["max_whitebox_params"])
    if limit <= 0:
        return "unlimited (explicit interpretable scalars/coefficients/thresholds; no opaque dense weight matrices)"
    return str(limit)


def _allow_references_for(state: Mapping[str, Any], *, epistemology: str, mode: str) -> bool:
    pol = str(state["cfg"].get("references_policy") or "gated")
    if pol == "off":
        return False
    if pol == "always":
        return True
    if mode == "paradigm_leap":
        return True
    return epistemology == "open_literature"


def _contract_scope_block(state: Mapping[str, Any]) -> str:
    contract = state.get("contract") or {}
    cfg = state["cfg"]
    editable = contract.get("editable_paths") or cfg["editable_paths"]
    fixed = contract.get("fixed_paths") or cfg["fixed_paths"]
    hidden = contract.get("hidden_test_paths") or cfg["hidden_test_paths"]
    return (
        "## Repository Scope & `Train / Valid / Test` Rules\n"
        f"- Editable Algorithm Paths (`editable_paths`): `{editable or '(follow repo model implementation files)'}`\n"
        f"- Immutable Evaluation / Data Paths (`fixed_paths`, NEVER edit): `{fixed}`\n"
        f"- Test Data Paths (`hidden_test_paths` — NEVER inspect Test data or run Test): "
        f"`{hidden}`\n"
    )


def scout_brief(ctx: ContextProtocol, error_hint: str = "") -> str:
    """Build Stage-0 ``scout`` brief for autonomous code/data/weight excavation and 3-split wiring."""
    s = ctx.state
    cfg = s["cfg"]
    width = min(cfg["max_concurrent_explorers"], cfg["max_candidates"] or cfg["max_concurrent_explorers"])
    err_sec = f"\n## Previous Contract Validation Error to Fix\n```\n{error_hint}\n```\n" if error_hint else ""
    return (
        f"{charter.render_charter(s)}\n\n"
        f"- Target Project Directory (`project_dir`): `{ctx.paths.project_dir}`\n"
        f"- Shared Run Commons (`<work_dir>/commons/`): `{ctx.paths.work_dir / 'commons'}`\n"
        f"{err_sec}\n"
        "## Stage-0 Goal-Driven Autonomous Scouting Assignment\n"
        "1. **Inspect Code & Wire `Train / Valid / Test` 3-Split Offline Evaluation**:\n"
        "   - Inspect code, data loaders (`train`, `valid`, `test`), reference neural model, and evaluation scripts.\n"
        '   - Wire `eval_cmd` (and optional `split_eval_cmds: {"train": [...], "valid": [...], "test": [...]}` '
        "or `{split}` placeholder, using `<work_dir>/harness/` wrappers if needed without mutating repo evaluators) "
        "so Grove's objective runner measures **`train`, `valid`, AND `test`** primary metric (`nmse`), with `Test` "
        "as the ultimate benchmark!\n"
        "2. **Data, `M000` Weight & Output Excavation (`train` ONLY!)**:\n"
        "   - Run Python probes on `train` data AND inspect `M000`'s architecture, learned weights/kernels/attention, "
        "intermediate activations, outputs, and error slices.\n"
        "   - Write `<work_dir>/commons/problem_anatomy.md` and initialize `<work_dir>/commons/whitebox_ops.py`.\n"
        "3. **Seed Diverse Goal-Driven Interpretable Directions (`seed_directions`)**:\n"
        f"   - Formulate `{cfg['num_directions']}` genuinely orthogonal directions aimed strictly at winning on the "
        "target metric with an interpretable final algorithm — freely spanning **weight/circuit reverse-engineering of "
        "`M000`**, **fitting/imitating/distilling `M000` outputs or sub-modules into symbolic formulas or rules**, "
        "**first-principles data/physics derivations**, and **open-literature analytical/iterative solvers**.\n"
        f"   - Supply at least {width} "
        "distinct experiments in total. Aim for two waves of coding slots. Add subhypotheses (list of strings) "
        "under seed_directions. Each must test a distinct mechanism that can start independently from M000.\n"
        f"Configured hints: eval_cmd={json.dumps(cfg['eval_cmd'])}, primary_metric={json.dumps(cfg['primary_metric'])},"
        f" editable_paths={json.dumps(cfg['editable_paths'])}, fixed_paths={json.dumps(cfg['fixed_paths'])},"
        f" hidden_test_paths={json.dumps(cfg['hidden_test_paths'])}.\n"
        "Include open-ended `mechanisms`. Supply an isolated `trial_cmd` for Valid or a fixed train_holdout "
        "unless split_eval_cmds.valid or {split} is available. Use the original split entrypoint when possible. "
        "If combined, also register a Train-only train_cmd. Never run Test inside a trial.\n"
        "Deliver `contract.json` and `problem_anatomy.md` in your task directory, then call `grove_done`."
    )


def _epistemology_guidance(ctx: ContextProtocol, *, allow_refs: bool, epistemology: str) -> str:
    if not allow_refs:
        return (
            "- **Epistemology Track: `first_principles` (Direct Data, Weight & Teacher Probing Mode)**:\n"
            "  Build your interpretable algorithm directly from repository code, `train` data, `M000` weight or "
            "activation analysis, or `M000` output fitting/distillation — zero textbook template bias!"
        )
    ref_dir = ctx.paths.method_dir / "references"
    return (
        f"- **Epistemology Track: `{epistemology}` (Goal-Driven Open Search + Diagnostic Lenses)**:\n"
        f"  Probe `train` data and `M000` weights/outputs FIRST. You may consult diagnostic lenses in `{ref_dir}`, "
        "**NEVER as a closed menu** — actively use `WebSearch` (mechanistic decompilation, symbolic distillation, rule "
        "extraction, analytical/inverse solvers) to achieve the best possible metric!"
    )


def _mode_directive(state: Mapping[str, Any], cand: Mapping[str, Any], *, allow_refs: bool) -> str:
    mode = str(cand.get("mode") or "genesis")
    cands = state.get("candidates") or {}
    _, _, m_scale = st.resolved_metric_info(state)

    if mode == "genesis":
        return (
            "### Mode: `genesis` (Clean-Slate Orthogonal Direction Root)\n"
            "- Your worktree is checked out directly from clean baseline `HEAD` (`M000`) with ZERO legacy bias.\n"
            "- Build a clean, self-contained **100% Pure White-Box** mathematical algorithm testing this direction."
        )

    if mode == "paradigm_leap":
        avoid_ids = cand.get("avoid_ids") or ()
        avoid_lines = [
            f"  * `{aid}` (`{(cands.get(aid) or {}).get('paradigm_family')}`: "
            f"{str((cands.get(aid) or {}).get('equation_summary') or '')[:80]}) "
            f"plateaued at {charter.fmt_splits_inline(cands.get(aid) or {}, m_scale, include_test=False)}"
            for aid in avoid_ids
        ]
        avoid_txt = "\n".join(avoid_lines) if avoid_lines else "  * (Prior incremental basin hit diminishing returns)"
        search_tip = "use `WebSearch` (and diagnostic lenses if helpful)" if allow_refs else "use `WebSearch`"
        return (
            "### Mode: `paradigm_leap` (CLEAN-SLATE FRAMEWORK JUMP — STEP OUT OF LOCAL OPTIMUM!)\n"
            "- Prior incremental tuning hit diminishing returns. Your worktree is RESET to clean `HEAD` (`M000`)!\n"
            "- Plateaued structures to step away from:\n"
            f"{avoid_txt}\n"
            f"- Re-examine `train` residuals & `Train -> Valid` gap, {search_tip}, and architect a **genuinely new "
            "mathematical framework** (do NOT make minor tweaks to the old approach!)."
        )

    if mode == "synthesis":
        p_id = str(cand.get("parent") or "M000")
        p_c = cands.get(p_id) or {}
        partner_lines = [
            f"  * Partner `{iid}` [dir `{(cands.get(iid) or {}).get('direction_id')}` · "
            f"`{(cands.get(iid) or {}).get('change_tag')}`]: "
            f"{charter.fmt_splits_inline(cands.get(iid) or {}, m_scale, include_test=False)}, "
            f"eq=`{str((cands.get(iid) or {}).get('equation_summary') or '')[:90]}`"
            for iid in (cand.get("inspired_by") or ())
        ]
        return (
            "### Mode: `synthesis` (Cross-Direction Mathematical Mechanism Unification)\n"
            f"- Anchor Parent in worktree: `{p_id}` ({charter.fmt_splits_inline(p_c, m_scale, include_test=False)}).\n"
            "- Orthogonal Foreign Elite(s) to unify with:\n"
            + ("\n".join(partner_lines) or "  * (Use the assigned partners)")
            + "\n- Unify their underlying mathematical stages (avoid naive `w*y1 + (1-w)*y2` output blending)."
        )

    p_id = str(cand.get("parent") or "M000")
    p_c = cands.get(p_id) or {}
    rem = max(0, int(state["cfg"]["max_deepen_streak"]) - int(p_c.get("deepen_children") or 0))
    return (
        f"### Mode: `deepen` (Parent `{p_id}`, routine child slots={rem}, unlimited local trials)\n"
        f"- Parent `{p_id}` (`{p_c.get('change_tag')}`): "
        f"{charter.fmt_splits_inline(p_c, m_scale, include_test=False)}, "
        f"eq=`{str(p_c.get('equation_summary') or '')[:105]}`.\n"
        "- Diagnose the specific error term remaining in Parent's `train` residuals or `Train -> Valid` gap and add a "
        "principled mathematical upgrade (a focused adjustment is welcome with strong Train evidence)."
    )


def _trial_instructions(ctx: ContextProtocol, cid: str) -> str:
    s = ctx.state
    contract = s.get("contract") or {}
    args = ["$GROVE_PYTHON", str(ctx.paths.method_dir / "scripts" / "run_eval.py")]
    trial = json.dumps([*args, "--trial", cid, "--change", "<change>", "--reason", "<evidence>"])
    restore = json.dumps([*args, "--restore-best", cid])
    train = json.dumps([*args, "--trial", cid, "--split", "train", "--change", "<change>"])
    train_hint = f"For Train use argv={train}. " if contract.get("train_cmd") else ""

    return (
        f"## Local trials for {cid} ({contract.get('trial_split', 'valid')})\n"
        f"Open mechanism names: {s.get('mechanisms', [])}. New names welcome.\n"
        f"Holdout contract: {contract.get('trial_notes', 'Use the assigned split only.')}\n"
        "Use grove_watch in the assigned worktree (omit cwd, supply run_id and task_id from this order). "
        f"Pass resources={json.dumps(s['cfg']['eval_resources'])} and argv={trial}. "
        f"{train_hint}Train and validation attempts are unlimited. Only validation selects a checkpoint. "
        "Do not read Test scores in the ledger, bulletin or reviews. Never invoke the full evaluator.\n"
        f"To restore this task's best editable code use argv={restore}. Wait for each job to exit.\n"
        f"Review every {s['cfg'].get('trial_review_every', 6)} validation trials and on diminishing returns. "
        "These are reminders only. Continue whenever justified, as many times as needed. "
        "Finish with a reproducible candidate or a well-supported negative result, even below M000. "
        "Include mechanisms, outcome, evidence, selected trial and leads.\n"
    )


def explorer_brief(ctx: ContextProtocol, cand: Mapping[str, Any], *, repair_error: str = "") -> str:
    """Build a single-assignment brief with Train and validation feedback only."""
    s = ctx.state
    did = str(cand.get("direction_id") or "")
    d_obj = (s.get("directions") or {}).get(did) or {}
    epist = str(d_obj.get("epistemology") or "open_literature")
    mode = str(cand.get("mode") or "genesis")
    allow_refs = _allow_references_for(s, epistemology=epist, mode=mode)
    directive = "Repair this snapshot in place." if repair_error else _mode_directive(s, cand, allow_refs=allow_refs)
    err_block = f"\n## Fix Issue on This Worktree Snapshot\n```\n{repair_error}\n```\n" if repair_error else ""
    sit_txt = charter.render_situation(
        s, method_dir=ctx.paths.method_dir, work_dir=ctx.paths.work_dir, show_references=allow_refs, explorer=True
    )
    return (
        f"{charter.render_charter(s)}\n\n"
        f"{sit_txt}\n\n"
        f"{_contract_scope_block(s)}\n"
        f"{err_block}\n"
        f"## Your Candidate Assignment: `{cand['id']}` · Direction `{did}` ({d_obj.get('title', did)})\n"
        f"- Direction Family: `{d_obj.get('family', 'whitebox')}`\n"
        f"- Fixed code parent: `{cand['git_parent']}`. Assigned partners: {cand['inspired_by']}.\n"
        f"- **Your only hypothesis** ({cand['assigned_by']}): {cand['hypothesis']}\n"
        "Do not select a parent, switch direction, or add another fusion source. Use the supplied worktree. "
        "Extra observations belong in `proposal.json` as `leads` (list of strings) for the next critic.\n"
        f"- Max named scalar constants: {_max_params_text(s)}\n"
        f"- Dispatch Rationale: {cand.get('rationale', '')}\n"
        f"{_epistemology_guidance(ctx, allow_refs=allow_refs, epistemology=epist)}\n\n"
        f"{directive}\n\n"
        f"{_trial_instructions(ctx, cand['id'])}\n"
        f"{SELF_AUDIT_CHECKLIST_BLOCK}\n\n"
        "## Implement and validate the assigned hypothesis on `Train` (Goal-Driven: Any Route to Interpretable Code!)\n"
        "1. Read `<work_dir>/commons/problem_anatomy.md`.\n"
        "2. Freely use ANY discovery path on `train`: inspect/decompose `M000` weights & activations, fit/imitate/"
        "distill `M000` outputs or sub-modules into symbolic formulas/rules, or derive analytical/iterative solvers "
        "against `train` data (GPU/CPU freely; never fit on `test`!).\n"
        "3. Implement clean, self-contained **100% Interpretable White-Box** inference code in `editable_paths`.\n"
        "4. Deliver `proposal.json` (including `change_tag`, `paradigm_family`, `equation_summary`, "
        "`mechanism_rationale`, `physical_constants`, `leads` and five truthful `checklist` booleans) and "
        "`derivation.md`, then call `grove_done`."
    )


def _review_history(state: Mapping[str, Any], cand: Mapping[str, Any]) -> str:
    """Separate inherited code ancestry from inspiration edges and concurrent siblings."""
    nodes = state["candidates"]
    _, _, scale = st.resolved_metric_info(state)
    lineage = []
    parent = cand["git_parent"]
    while parent in nodes and parent != "M000" and parent not in lineage:
        lineage.append(parent)
        parent = nodes[parent]["git_parent"]
    streak = 0
    for cid in lineage:
        if not nodes[cid].get("is_micro_tweak"):
            break
        streak += 1
    refs = {*lineage, cand["parent"], *cand["inspired_by"], *cand["avoid_ids"]}
    history = [
        f"Code ancestry (oldest first): {' -> '.join(['M000', *reversed(lineage), cand['id']])}",
        f"Consecutive prior micro-tweaks on this path: {streak}. Current candidate is unmeasured.",
        f"Reference for meaningful gain: {state['cfg']['min_significant_gain_db']} dB. Positive Δ means improvement.",
    ]
    for cid, other in nodes.items():
        if cid == cand["id"] or (cid not in refs and other["direction_id"] != cand["direction_id"]):
            continue
        if not other.get("equation_summary"):
            continue
        delta = other.get("parent_delta_db") if other.get("stage") == "done" else None
        history.append(
            f"- {cid} ({other['direction_id']}, {other['mode']}, parent={other.get('parent')}, "
            f"code_parent={other.get('git_parent')}, {other['stage']}): "
            f"{charter.fmt_splits_inline(other, scale)}, ΔValid vs parent={charter.fmt_db(delta)}, "
            f"micro={other.get('is_micro_tweak')}, allow_deepen={other.get('allow_deepen')}, "
            f"closed={other.get('basin_exhausted')}. {other['equation_summary']} | "
            f"{other.get('verification_reason', '')[:240]} | {other.get('derivation_path', '')}"
        )
    return "\n".join(history)


def verifier_brief(ctx: ContextProtocol, cand: Mapping[str, Any], error: str = "") -> str:
    """Bind each review to one immutable explorer snapshot, even after worktree pruning."""
    s = ctx.state
    return (
        f"## Independent review of `{cand['id']}` / {cand['direction_id']} / {cand['mode']}\n"
        f"Fixed hypothesis: {cand['hypothesis']}. Check adherence to the assigned parent and sources.\n"
        f"Full node history (read-only): `{ctx.paths.work_dir / 'commons' / 'ledger.json'}`\n"
        f"Logical parent: {cand['parent']}. Inspiration: {cand['inspired_by']}. Avoid: {cand['avoid_ids']}.\n"
        f"Project: `{ctx.paths.project_dir}`. Read the complete snapshot diff from the project root:\n"
        f"`git diff {cand['base_commit']} {cand['head_commit']} --`\n"
        f"Read full files with `git show {cand['head_commit']}:<path>`. Latest patch: `{cand['patch_path']}`.\n"
        f"Mechanism names so far: {s.get('mechanisms', [])}. Identify independently, extend as needed.\n"
        f"Trial summary: {cand.get('trial_summary', {})}. Full log: "
        f"`{ctx.paths.work_dir / 'trials' / (cand['id'] + '.json')}` if present.\n"
        f"Proposal: `{cand['proposal_path']}`\nDerivation: `{cand['derivation_path']}`\n"
        f"{_contract_scope_block(s)}\n"
        f"Maximum named scalar constants: {_max_params_text(s)}.\n"
        "NOTE: Goal-driven derivation via `M000` weight/circuit analysis, `M000` output/sub-module symbolic "
        "distillation or imitation, explicit rule/piecewise extraction, or analytical fitting on `train` is FULLY "
        "ALLOWED, provided the committed inference code itself is transparent, self-contained, human-interpretable "
        "(zero hidden neural layers, zero loading `M000` weights at inference) and never fitted on Valid/Test.\n"
        f"## Parent, sibling and related formulas\n{_review_history(s, cand)}\n"
        "Judge is_micro_tweak and allow_deepen separately. Consider marginal gain from one more experiment. "
        "Repeated small changes need progressively stronger evidence. Return verification.json in your task directory."
        + (f"\nCorrect the previous review format: {error}" if error else "")
    )


def critic_brief(ctx: ContextProtocol, trigger_reason: str) -> str:
    """Build brief for ``critic`` using checklist + 3-split telemetry to spot micro-tweaks and open new directions."""
    s = ctx.state
    cfg = s["cfg"]
    _, m_dir, m_scale = st.resolved_metric_info(s)
    show_refs = cfg.get("references_policy") != "off"
    top_cands = sorted(
        st.evaluated_whitebox_cands(s),
        key=lambda c: scoring.orient(
            float(st.cand_split_raw(c, "test") or c["raw_metric"]),
            m_dir,
        ),
        reverse=True,
    )[:10]
    cand_lines = [
        f"  * `{c['id']}` [{c.get('direction_id')} · mode={c.get('mode')} · `{c.get('change_tag')}`]: "
        f"{charter.fmt_splits_inline(c, m_scale)}, ΔTest={charter.fmt_num(c.get('test_gain_db_vs_m000'), 3)}dB, "
        f"micro_tweak={c.get('is_micro_tweak')}, allow_deepen={c.get('allow_deepen')}, "
        f"checklist={c.get('checklist_passed')}/5, "
        f"eq=`{str(c.get('equation_summary') or '')[:100]}`"
        for c in top_cands
    ]
    sit_txt = charter.render_situation(
        s, method_dir=ctx.paths.method_dir, work_dir=ctx.paths.work_dir, show_references=show_refs
    )
    return (
        f"{charter.render_charter(s)}\n\n"
        f"{sit_txt}\n\n"
        f"## Strategic Reflection & Anti-Micro-Tweak Checklist Audit\n- Trigger: **{trigger_reason}**\n"
        f"- Project Read-Only Root: `{ctx.paths.project_dir}`\n"
        f"- Target Active Orthogonal Directions Quota: `{cfg['num_directions']}`\n\n"
        f"Read `{ctx.paths.work_dir / 'commons' / 'ledger.json'}` for ALL nodes, scores, in-flight work and leads. "
        "For a refill, plan a few independent experiments. For a strategic review, investigate new mechanisms. "
        "Return non-overlapping `recommendations` with direction_id, hypothesis, reason and optional parent_id "
        "and inspired_by. To override a plateau or child limit supply an explicit parent_id and continue_reason "
        "with new evidence. Include independent M000 alternatives. Respect the already assigned work.\n"
        "## Top Evaluated Interpretable White-Box Candidates (`Train / Valid / Test`)\n"
        + ("\n".join(cand_lines) or "  * (None evaluated yet)")
        + "\n\n## Your Critic & Horizon-Excavation Checklist Assignment\n"
        "1. **Micro-Tweak & Local-Optimum Audit**:\n"
        "   - Compare verifier decisions and realized gains. Respect promising micro-tweaks. A closed branch can "
        "coexist with productive siblings. Retire exhausted directions and provide replacements in new_directions.\n"
        "2. **Residual, Weight & Teacher-Gap Diagnosis**:\n"
        "   - Probe `train` residuals vs `M000`, inspect `M000`'s weights/internal circuits/outputs if unexplored, "
        "and analyze why `Test` differs from `Train/Valid`.\n"
        "3. **Excavate Bold Goal-Driven New Directions (`new_directions`)**:\n"
        "   - Propose genuinely distinct interpretable routes (`M000` weight/circuit decompilation, `M000` output or "
        "module symbolic distillation / rule extraction, first-principles mathematical solvers, or open `WebSearch`) "
        "aimed strictly at winning on `Test`!\n"
        "4. Update `<work_dir>/commons/whitebox_ops.py`.\n"
        "Deliver `review_decision.json` and `strategic_review.md` in your task directory, then call `grove_done`."
    )


def reporter_brief(ctx: ContextProtocol, digest_path: Path, *, is_final: bool) -> str:
    """Build brief for ``reporter`` presenting separated Train/Valid/Test results with Test as final authority."""
    s = ctx.state
    mode_lbl = "FINAL AUTHORITATIVE TEST-BENCHMARK WHITE-BOX SYNTHESIS" if is_final else "ACADEMIC MILESTONE"
    return (
        f"{charter.render_charter(s)}\n\n"
        f"## Assignment: {mode_lbl}\n"
        f"- Pre-computed 3-Split (`Train / Valid / Test`) Quantitative Ledger JSON: `{digest_path}`\n"
        "Grove publishes your milestone.md as FINAL_WHITEBOX_ALGORITHM.md.\n"
        "CRITICAL REPORTING REQUIREMENTS:\n"
        "1. **Separate `Train`, `Valid`, and `Test` Clearly — Final Experimental Conclusions Are Judged by `Test`!**\n"
        "   Present a complete 3-split table (`Train NMSE`, `Valid NMSE`, `Test NMSE`, `ΔTest vs M000 (dB)`, and "
        "`Valid -> Test Generalization Gap`) comparing `M000` Neural Baseline, classical baselines, and the winning "
        "Pure White-Box algorithm.\n"
        "Use champion_id (Test), separately identify the Valid winner, and explicitly report any shortfall. "
        "If there is no champion, describe the failed attempts without inventing formulas.\n"
        "2. Write out the winning Pure White-Box algorithm's complete mathematical equations, physical meaning of "
        "every constant, its measured strengths and limitations, and cross-direction ablation insights.\n"
        "Deliver `milestone.md` and `digest.json` in your task directory, then call `grove_done`."
    )
