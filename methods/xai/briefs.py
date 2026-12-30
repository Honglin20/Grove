"""Dynamic XAI work orders with role-specific evaluation feedback."""

from __future__ import annotations

import json
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from grove.api import ContextProtocol

from . import charter, scoring
from . import state as st

SELF_AUDIT_CHECKLIST_BLOCK = """## Report the five checklist booleans in proposal.json
- pure_whitebox: is final inference fully interpretable?
- train_only_calibrated: were probes and fitting confined to Train, excluding holdouts?
- not_micro_tweak, residual_targeted, escaped_plateau: describe what actually happened.
The last three are diagnostic only. A small change, a new method or a pivot is equally welcome."""


def _max_params_text(state: Mapping[str, Any]) -> str:
    limit = int(state["cfg"]["max_whitebox_params"])
    if limit <= 0:
        return "unlimited (explicit interpretable scalars/coefficients/thresholds; no opaque dense weight matrices)"
    return str(limit)


def show_reading_list(state: Mapping[str, Any], direction: Mapping[str, Any], mode: str) -> bool:
    """Control suggestions only. All Explorers choose their own methods and sources."""
    policy = state["cfg"]["references_policy"]
    return policy == "always" or (
        policy == "gated" and (direction.get("epistemology") == "open_literature" or mode == "paradigm_leap")
    )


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
    """Request an operational contract, bounded observations and independent research questions."""
    s = ctx.state
    cfg = s["cfg"]
    width = min(cfg["max_concurrent_explorers"], cfg["max_candidates"] or cfg["max_concurrent_explorers"])
    err_sec = f"\n## Previous Contract Validation Error to Fix\n```\n{error_hint}\n```\n" if error_hint else ""
    policy = cfg["references_policy"]
    ref_block = ""
    if policy != "off":
        ref_block = (
            f"Optional references: `{ctx.paths.method_dir / 'references'}`. Use any sources or none. "
            "Keep suggestions separate in inspired_refs.\n"
        )
    return (
        f"{charter.render_charter(s)}\n\n"
        f"- Target Project Directory (`project_dir`): `{ctx.paths.project_dir}`\n"
        f"- Shared Run Commons (`<work_dir>/commons/`): `{ctx.paths.work_dir / 'commons'}`\n"
        f"{err_sec}\n"
        "## Stage-0 evaluation contract and independent questions\n"
        "1. Inspect the code. Bind Train, Valid and Test commands, metric, model interface and protected paths. "
        "Never run Test. Keep trial_notes strictly operational (split selection and exclusions).\n"
        "2. Check the interface on a small Train sample excluding holdouts. In problem_anatomy.md separate "
        "Interface, Train observations (scope, size, reproduction, limitations) and Open questions. "
        "Label interpretations as tentative. Leave specialized probes and operators to Explorers.\n"
        f"3. Give {cfg['num_directions']} distinct seed_directions with at least {width} independent questions "
        "across hypothesis and subhypotheses. Each must stand alone without your report. State an observable "
        "comparison, omit findings and prescribed solutions. Include a question that remains useful if your "
        "leading interpretation is false. Vary the assumptions as well as the operators.\n"
        f"{ref_block}"
        f"Configured hints: eval_cmd={json.dumps(cfg['eval_cmd'])}, primary_metric={json.dumps(cfg['primary_metric'])},"
        f" editable_paths={json.dumps(cfg['editable_paths'])}, fixed_paths={json.dumps(cfg['fixed_paths'])},"
        f" hidden_test_paths={json.dumps(cfg['hidden_test_paths'])}.\n"
        "Leave `mechanisms` empty when uncertain. Supply an isolated `trial_cmd` for Valid or a fixed train_holdout "
        "unless split_eval_cmds.valid or {split} is available. Use the original split entrypoint when possible. "
        "If combined, also register a Train-only train_cmd. Never run Test inside a trial.\n"
        "Deliver `contract.json` and `problem_anatomy.md` in your task directory, then call `grove_done`."
    )


def question_path(work_dir: Path, cid: str) -> Path:
    """Legacy hypotheses may contain a diagnosis or a full recipe. Keep them out of initial context."""
    return work_dir / "commons" / "questions" / f"{cid}.json"


def reference_path(work_dir: Path, did: str) -> Path:
    """Give a direction a separate, optional reading list without exposing the full score ledger."""
    return work_dir / "commons" / "refs" / f"{did}.json"


def _partner_snapshot_line(cands: Mapping[str, Any], iid: str, m_scale: str) -> str:
    ic = cands.get(iid) or {}
    commit_hint = f", git_commit=`{ic['head_commit']}`" if ic.get("head_commit") else ""
    deriv_hint = f", derivation=`{ic['derivation_path']}`" if ic.get("derivation_path") else ""
    return (
        f"  * Partner `{iid}` [dir `{ic.get('direction_id')}` · `{ic.get('change_tag')}`]: "
        f"{charter.fmt_splits_inline(ic, m_scale, include_test=False)}, "
        f"eq=`{str(ic.get('equation_summary') or '')[:90]}`{commit_hint}{deriv_hint}"
    )


def _mode_directive(state: Mapping[str, Any], cand: Mapping[str, Any]) -> str:
    mode = str(cand.get("mode") or "genesis")
    cands = state.get("candidates") or {}
    _, _, m_scale = st.resolved_metric_info(state)

    if mode == "genesis":
        return "### Mode: `genesis`\nClean M000 checkout. Choose any starting point."

    if mode == "paradigm_leap":
        comparisons = [
            f"  * `{aid}` ({prior['stage']}): {str(prior.get('equation_summary') or '')[:80]} "
            f"{charter.fmt_splits_inline(prior, m_scale, include_test=False)}"
            for aid in cand.get("avoid_ids") or ()
            if (prior := cands.get(aid)) and prior["stage"] in ("done", "disproved")
        ]
        return (
            "### Mode: `paradigm_leap` (independent restart from M000)\n"
            "A fresh start is available. Prior comparisons in this direction are local evidence. "
            "Check whether they apply to your question on Train.\n" + "\n".join(comparisons)
        )

    parent = str(cand.get("parent") or "M000")
    prior = cands.get(parent) or {}
    lines = [
        f"### Mode: `{mode}` (suggestion only)",
        f"Starting snapshot `{parent}`: {charter.fmt_splits_inline(prior, m_scale, include_test=False)}.",
    ]
    if prior.get("is_stepping_stone"):
        lines.append(f"Opaque components in this snapshot: {prior.get('remaining_blackbox')}.")
    if cand.get("inspired_by"):
        lines.append("Optional sources. Use any, all or none. Other combinations are equally welcome.")
        lines.extend(_partner_snapshot_line(cands, str(iid), m_scale) for iid in cand["inspired_by"])
    return "\n".join(lines)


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
        f"Holdout contract: {contract.get('trial_notes', 'Use the configured validation split.')}\n"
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
    """Give each Explorer independent access to the task and only Train and validation feedback."""
    s = ctx.state
    did = str(cand.get("direction_id") or "")
    d_obj = (s.get("directions") or {}).get(did) or {}
    mode = str(cand.get("mode") or "genesis")
    show_refs = show_reading_list(s, d_obj, mode)
    directive = "Repair this snapshot in place." if repair_error else _mode_directive(s, cand)
    err_block = f"\n## Fix Issue on This Worktree Snapshot\n```\n{repair_error}\n```\n" if repair_error else ""
    sit_txt = charter.render_situation(
        s,
        method_dir=ctx.paths.method_dir,
        work_dir=ctx.paths.work_dir,
        show_references=show_refs,
        explorer=True,
        reading_list=reference_path(ctx.paths.work_dir, did) if show_refs and d_obj.get("inspired_refs") else None,
    )
    return (
        f"{charter.render_charter(s)}\n\n"
        f"{sit_txt}\n\n"
        f"{_contract_scope_block(s)}\n"
        f"{err_block}\n"
        f"## Your Candidate Assignment: `{cand['id']}` · Direction `{did}`\n"
        f"- Starting Git snapshot: `{cand['git_parent']}`. Keep the supplied worktree for reproducibility.\n"
        f"- Optional starting question: `{question_path(ctx.paths.work_dir, cand['id'])}`. "
        "Each parallel worker gets a distinct suggestion. Open only if you want a lead or comparison.\n"
        "You may ignore this question, change direction, start over or combine any approaches. "
        "Treat every premise as unverified. Record the actual approach, sources and any pivot in derivation.md.\n"
        f"- White-box parameter budget: {_max_params_text(s)}\n"
        f"{directive}\n\n"
        f"{_trial_instructions(ctx, cand['id'])}\n"
        f"{SELF_AUDIT_CHECKLIST_BLOCK}\n\n"
        "## Independent experiment\n"
        "1. Start with your own assessment. Consider what evidence could overturn it. "
        "Choose any technical path or references. No prescribed probe, reference, or search sequence.\n"
        "2. You may skip all shared research. Consult it only for a specific question. Verify material "
        "assumptions independently on Train. Record contrary evidence and useful leads. If you disprove "
        "a premise, you may pivot immediately or return disproved with evidence.\n"
        "3. Work in editable_paths. For a non-final opaque intermediate, declare is_stepping_stone=true, "
        "pure_whitebox=false and identify remaining_blackbox. Only pure white-box results qualify for delivery.\n"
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
        step_tag = f", stepping_stone(rem={other.get('remaining_blackbox')})" if other.get("is_stepping_stone") else ""
        history.append(
            f"- {cid} ({other['direction_id']}, {other['mode']}, parent={other.get('parent')}, "
            f"code_parent={other.get('git_parent')}, {other['stage']}{step_tag}): "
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
        "Review the actual submission. Changes of direction, technique and sources are allowed.\n"
        "Judge the evidence independently. Skipping Scout research or contradicting it is allowed.\n"
        f"Full node history (read-only): `{ctx.paths.work_dir / 'commons' / 'ledger.json'}`\n"
        f"Logical parent: {cand['parent']}. Inspiration: {cand['inspired_by']}. Avoid: {cand['avoid_ids']}.\n"
        f"Project: `{ctx.paths.project_dir}`. Read the complete snapshot diff from the project root:\n"
        f"`git diff {cand['base_commit']} {cand['head_commit']} --`\n"
        f"Read full files with `git show {cand['head_commit']}:<path>`. Latest patch: `{cand['patch_path']}`.\n"
        f"Trial summary: {cand.get('trial_summary', {})}. Full log: "
        f"`{ctx.paths.work_dir / 'trials' / (cand['id'] + '.json')}` if present.\n"
        f"Proposal: `{cand['proposal_path']}`\nDerivation: `{cand['derivation_path']}`\n"
        f"{_contract_scope_block(s)}\n"
        f"Maximum white-box degrees of freedom: {_max_params_text(s)}.\n"
        "Assess the actual inference path and the origin of its constants. Any discovery method or reference "
        "is allowed. A declared opaque intermediate (is_stepping_stone=true, pure_whitebox=false, "
        "nonempty remaining_blackbox) may be evaluated but cannot win. Reject hidden opacity, invalid code "
        "or evaluation violations. Only an explicit positive parameter budget imposes a size limit.\n"
        f"## Parent, sibling and related formulas\n{_review_history(s, cand)}\n"
        "Judge is_micro_tweak and allow_deepen separately. Consider marginal gain from one more experiment. "
        "Repeated small changes need progressively stronger evidence. Return verification.json in your task directory."
        + (f"\nCorrect the previous review format: {error}" if error else "")
    )


def critic_brief(ctx: ContextProtocol, trigger_reason: str) -> str:
    """Review actual outcomes and propose optional, distinct leads."""
    s = ctx.state
    cfg = s["cfg"]
    _, m_dir, m_scale = st.resolved_metric_info(s)
    show_refs = cfg.get("references_policy") != "off"
    top_cands = sorted(
        st.evaluated_whitebox_cands(s),
        key=lambda c: scoring.orient(
            float(c["raw_metric"]),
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
    step_cands = [c for c in st.evaluated_parentable_cands(s) if c.get("is_stepping_stone")]
    step_lines = [
        f"  * `{c['id']}` [{c.get('direction_id')} · `{c.get('change_tag')}`]: "
        f"{charter.fmt_splits_inline(c, m_scale)}, remaining_blackbox=`{c.get('remaining_blackbox')}`"
        for c in step_cands[-5:]
    ]
    step_sec = "\n## Optional intermediate snapshots\n" + "\n".join(step_lines) if step_lines else ""
    sit_txt = charter.render_situation(
        s, method_dir=ctx.paths.method_dir, work_dir=ctx.paths.work_dir, show_references=show_refs
    )
    return (
        f"{charter.render_charter(s)}\n\n"
        f"{sit_txt}\n"
        f"## Review progress against the user objective\n- Trigger: **{trigger_reason}**\n"
        f"- Project Read-Only Root: `{ctx.paths.project_dir}`\n"
        f"- Planning directions: `{cfg['num_directions']}`\n\n"
        f"Read `{ctx.paths.work_dir / 'commons' / 'ledger.json'}` for ALL nodes, scores, in-flight work and leads. "
        "Return non-overlapping `recommendations` with `direction_id`, `hypothesis`, `reason` and optional `parent_id` "
        "(can be same-direction OR a cross-direction global elite!) and `inspired_by` (same- or cross-direction "
        "complementary elites!). To override a plateau or child limit supply `parent_id` and `continue_reason`.\n"
        "## Top Evaluated 100% Pure White-Box Candidates (`Train / Valid / Test`)\n"
        + ("\n".join(cand_lines) or "  * (None evaluated yet)")
        + step_sec
        + "\n\n## Plan against the user target\n"
        "Check disproved nodes and contrary leads. Compare actual approaches, including pivots. "
        "If several directions rely on a single uncertain premise, suggest an independent control. "
        "Prioritize measured progress over matching a template. Any search strategy or reference is allowed. "
        "Keep Test scores and unverified conclusions out of suggestions to Explorers. Update shared helpers "
        "only when they are useful.\n"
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
        "   Use the configured metric and primary units. Compare the reference and verified white-box results.\n"
        "Report target_metric, target_met and any explicit baseline condition exactly as recorded. "
        "Null means no numeric threshold. Never claim success based on Valid or an intermediate. "
        "Use champion_id (Test), separately identify the Valid winner, and explicitly report any shortfall. "
        "If there is no champion, describe the failed attempts without inventing formulas.\n"
        "2. Write out the winning Pure White-Box algorithm's complete mathematical equations, physical meaning of "
        "every constant, its measured strengths and limitations, and cross-direction ablation insights.\n"
        "Deliver `milestone.md` and `digest.json` in your task directory, then call `grove_done`."
    )
