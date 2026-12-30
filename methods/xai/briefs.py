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
    """Build Stage-0 ``scout`` brief for autonomous code/data/weight excavation and dispersed direction seeding."""
    s = ctx.state
    cfg = s["cfg"]
    width = min(cfg["max_concurrent_explorers"], cfg["max_candidates"] or cfg["max_concurrent_explorers"])
    err_sec = f"\n## Previous Contract Validation Error to Fix\n```\n{error_hint}\n```\n" if error_hint else ""
    ref_cat = "\n".join(charter.reference_catalog_lines(ctx.paths.method_dir))
    ref_block = (
        f"\n## Built-In Diagnostic Lens Catalog (`{ctx.paths.method_dir / 'references'}` — Route Selectively!)\n"
        "Inspect repository code, `train` data, and `M000` weights/outputs FIRST before opening any lens file. "
        "When seeding `open_literature` directions, route ONLY the 1–2 specific `inspired_refs` files (or `WebSearch` "
        "queries) matching each direction's distinct niche so parallel explorers NEVER homogenize:\n"
        f"{ref_cat}\n"
        if ref_cat and cfg.get("references_policy") != "off"
        else ""
    )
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
        "2. **Data, `M000` Weight & Sub-Module Excavation (`train` ONLY — `M000` Is a Springboard!)**:\n"
        "   - Run Python probes on `train` data AND inspect `M000`'s architecture, `state_dict()` weights/kernels/"
        "attention, intermediate module activations, outputs, and worst-15% error slices (`Y_train - Y_hat_M000`).\n"
        "   - Identify both what `M000` learned internally AND where `M000` itself leaves error on `Y_train` so "
        "white-box directions can surpass `M000` toward the higher accuracy goal!\n"
        "   - Write `<work_dir>/commons/problem_anatomy.md` and initialize `<work_dir>/commons/whitebox_ops.py`.\n"
        "3. **Maximally Disperse `seed_directions` Across Orthogonal Archetypes & Route `inspired_refs`**:\n"
        f"   - Formulate `{cfg['num_directions']}` **maximally dispersed, non-overlapping** directions spanning "
        "distinct discovery archetypes:\n"
        "     * **Archetype I (`first_principles`, `inspired_refs: []`)**: Pure zero-prior data/signal physics, exact "
        "linear algebra, covariance/subspace or variational estimators derived directly from `train` tensors;\n"
        "     * **Archetype II (`M000` Weight/Circuit Reverse-Engineering & Progressive Module Stripping)**: "
        "Decompile `M000`'s learned kernels/SVD/piecewise circuits (or peel `M000` sub-modules step-by-step via "
        "`is_stepping_stone`), then re-calibrate directly on `Y_train` to beat `M000`;\n"
        "     * **Archetype III (Symbolic / Spline / Rule Distillation + `Y_train` Residual Boosting)**: Fit explicit "
        "symbolic/rational/GAM-spline/regime-rule operators on `train` and boost residuals beyond `M000`;\n"
        "     * **Archetype IV (Closed-Loop Iterative / Robust / Super-Resolution Solvers via `WebSearch`)**: "
        "Closed-loop uncertainty feedback, off-grid/sparse/non-Gaussian solvers, and structured priors.\n"
        f"   - Supply at least {width} distinct experiments in total across `hypothesis` and `subhypotheses`.\n"
        f"{ref_block}"
        f"Configured hints: eval_cmd={json.dumps(cfg['eval_cmd'])}, primary_metric={json.dumps(cfg['primary_metric'])},"
        f" editable_paths={json.dumps(cfg['editable_paths'])}, fixed_paths={json.dumps(cfg['fixed_paths'])},"
        f" hidden_test_paths={json.dumps(cfg['hidden_test_paths'])}.\n"
        "Include open-ended `mechanisms`. Supply an isolated `trial_cmd` for Valid or a fixed train_holdout "
        "unless split_eval_cmds.valid or {split} is available. Use the original split entrypoint when possible. "
        "If combined, also register a Train-only train_cmd. Never run Test inside a trial.\n"
        "Deliver `contract.json` and `problem_anatomy.md` in your task directory, then call `grove_done`."
    )


def _epistemology_guidance(
    ctx: ContextProtocol,
    *,
    allow_refs: bool,
    epistemology: str,
    targeted_refs: list[str] | None = None,
) -> str:
    if not allow_refs:
        return (
            "- **Epistemology Track: `first_principles` (Zero-Prior Data, Weight & Teacher Probing Mode)**:\n"
            "  Keep maximum portfolio diversity: build your interpretable algorithm directly from repository code, "
            "`train` data, `M000` weight/activation dissection, or `M000` output/residual fitting — zero reference "
            "template anchoring, and always calibrate against true `Y_train` to surpass `M000`!"
        )
    ref_dir = ctx.paths.method_dir / "references"
    if targeted_refs:
        routed = ", ".join(f"`{r}`" for r in targeted_refs)
        return (
            f"- **Epistemology Track: `{epistemology}` (Targeted Niche Lens Routing + Open `WebSearch`)**:\n"
            f"  Probe `train` data and `M000` weights/outputs FIRST. Your direction's routed lenses are {routed} "
            f"(under `{ref_dir}`) — focus on your assigned orthogonal paradigm, pair with `WebSearch`, and "
            "re-calibrate/boost against true `Y_train` to surpass `M000`!"
        )
    return (
        f"- **Epistemology Track: `{epistemology}` (Goal-Driven Open Search + Diagnostic Lenses)**:\n"
        f"  Probe `train` data and `M000` weights/outputs FIRST. You may consult diagnostic lenses in `{ref_dir}`, "
        "**NEVER as a closed menu** — actively use `WebSearch` (mechanistic decompilation, symbolic distillation, rule "
        "extraction, residual boosting, analytical/inverse solvers) to surpass `M000`!"
    )


def _partner_snapshot_line(cands: Mapping[str, Any], iid: str, m_scale: str) -> str:
    ic = cands.get(iid) or {}
    commit_hint = f", git_commit=`{ic['head_commit']}`" if ic.get("head_commit") else ""
    deriv_hint = f", derivation=`{ic['derivation_path']}`" if ic.get("derivation_path") else ""
    return (
        f"  * Partner `{iid}` [dir `{ic.get('direction_id')}` · `{ic.get('change_tag')}`]: "
        f"{charter.fmt_splits_inline(ic, m_scale, include_test=False)}, "
        f"eq=`{str(ic.get('equation_summary') or '')[:90]}`{commit_hint}{deriv_hint}"
    )


def _mode_directive(state: Mapping[str, Any], cand: Mapping[str, Any], *, allow_refs: bool) -> str:
    mode = str(cand.get("mode") or "genesis")
    cands = state.get("candidates") or {}
    _, _, m_scale = st.resolved_metric_info(state)

    if mode == "genesis":
        return (
            "### Mode: `genesis` (Clean-Slate Orthogonal Direction Root)\n"
            "- Your worktree is checked out directly from clean baseline `HEAD` (`M000`) with ZERO legacy bias.\n"
            "- Build a self-contained interpretable white-box algorithm (or an explicit progressive module-replacement "
            "stepping stone if peeling a multi-block `M000` stage-by-stage) testing your assigned direction."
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
            "mathematical/reverse-engineered/distilled framework** (do NOT make minor tweaks to the old approach!)."
        )

    if mode == "synthesis":
        p_id = str(cand.get("parent") or "M000")
        p_c = cands.get(p_id) or {}
        partner_lines = [_partner_snapshot_line(cands, str(iid), m_scale) for iid in (cand.get("inspired_by") or ())]
        return (
            "### Mode: `synthesis` (White-Box Ensembling, Regime-Gated Fusion, Residual Boosting & Stage Unification)\n"
            f"- Anchor Parent in worktree: `{p_id}` ({charter.fmt_splits_inline(p_c, m_scale, include_test=False)}).\n"
            "- Complementary Elite Partner(s) to combine with (inspect their exact code via "
            "`git show <git_commit>:<editable_path>`!):\n"
            + ("\n".join(partner_lines) or "  * (Use the assigned partners)")
            + "\n- **ALL INTERPRETABLE COMBINATION MODES ARE ENCOURAGED**: explicit `Train`-calibrated linear/convex "
            "or per-element precision-weighted white-box ensembling (`sum_k W_k(X) * y_k`), SNR/regime-gated expert "
            "switching, multi-stage residual boosting (`y_A + f_corr(X, y_A, y_B)`), or internal operator unification!"
        )

    p_id = str(cand.get("parent") or "M000")
    p_c = cands.get(p_id) or {}
    rem = max(0, int(state["cfg"]["max_deepen_streak"]) - int(p_c.get("deepen_children") or 0))
    step_note = (
        f"\n- **PROGRESSIVE STEPPING-STONE PARENT**: Strip/replace remaining black-box module(s) "
        f"`{p_c.get('remaining_blackbox')}` with explicit white-box math/distillation toward `100% pure_whitebox`!"
        if p_c.get("is_stepping_stone")
        else ""
    )
    return (
        f"### Mode: `deepen` (Parent `{p_id}`, routine child slots={rem}, unlimited local trials)\n"
        f"- Parent `{p_id}` (`{p_c.get('change_tag')}`): "
        f"{charter.fmt_splits_inline(p_c, m_scale, include_test=False)}, "
        f"eq=`{str(p_c.get('equation_summary') or '')[:105]}`.{step_note}\n"
        "- Diagnose the specific error term remaining in Parent's `train` residuals (`Y_train - Y_hat_parent`) and "
        "upgrade the operator, add an explicit multi-stage white-box residual booster (`f_parent(X) + f_resid(X)`), "
        "or refine structured white-box priors/splines/rules to push past `M000`!"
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
    targeted_refs = [str(r) for r in (d_obj.get("inspired_refs") or ()) if str(r).strip()]
    mode = str(cand.get("mode") or "genesis")
    allow_refs = _allow_references_for(s, epistemology=epist, mode=mode)
    directive = "Repair this snapshot in place." if repair_error else _mode_directive(s, cand, allow_refs=allow_refs)
    err_block = f"\n## Fix Issue on This Worktree Snapshot\n```\n{repair_error}\n```\n" if repair_error else ""
    sit_txt = charter.render_situation(
        s,
        method_dir=ctx.paths.method_dir,
        work_dir=ctx.paths.work_dir,
        show_references=allow_refs,
        explorer=True,
        targeted_refs=targeted_refs if allow_refs else None,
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
        f"- Max white-box degrees of freedom (scalars / structured operator groups): {_max_params_text(s)}\n"
        f"- Dispatch Rationale: {cand.get('rationale', '')}\n"
        f"{_epistemology_guidance(ctx, allow_refs=allow_refs, epistemology=epist, targeted_refs=targeted_refs)}\n\n"
        f"{directive}\n\n"
        f"{_trial_instructions(ctx, cand['id'])}\n"
        f"{SELF_AUDIT_CHECKLIST_BLOCK}\n\n"
        "## Implement and validate the assigned hypothesis on `Train` (`M000` Is a Springboard — Aim Higher!)\n"
        "1. Read `<work_dir>/commons/problem_anatomy.md`.\n"
        "2. Freely use ANY discovery path on `train`: reverse-engineer `M000` weights/activations, progressively "
        "distill `M000` sub-modules, fit structured white-box operators (SVD/KLT/Wiener matrices, GAM splines, "
        "rational/symbolic formulas, decision rules), ensemble/boost complementary white-box estimators, and ALWAYS "
        "re-calibrate/boost against true `Y_train` to surpass `M000` (never fit on `valid` or `test`!).\n"
        "3. Implement clean, self-contained white-box inference code in `editable_paths` (if submitting an intentional "
        'progressive module-replacement stepping stone, declare `"is_stepping_stone": true` and '
        '`"remaining_blackbox": "..."` in `proposal.json` with `pure_whitebox: false`; note only `100% '
        "pure_whitebox` candidates qualify as final champions).\n"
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
        f"Maximum white-box degrees of freedom: {_max_params_text(s)}.\n"
        "NOTE ON EXPRESSIVE WHITE-BOX, ENSEMBLING & PROGRESSIVE STEPPING STONES:\n"
        "- `M000` weight/circuit decompilation, `M000` output/sub-module distillation, **explicit white-box "
        "ensembling / precision-weighted blending / regime-gated switching / multi-stage residual boosting**, and "
        "**structured explicit white-box operators** (`Train`-derived SVD/KLT/PCA/sample-covariance Wiener matrices, "
        "1D/2D splines/GAMs, rational curves, explicit decision trees/rules) are **100% `pure_whitebox=true`** when "
        "calibrated on `Train` only and mathematically documented (structured arrays may be recorded in "
        '`physical_constants` with `{"name", "shape": [...], "count": <dof>, "meaning"}` or `"values": '
        "[...]`).\n"
        "- Reject black-box neural layers (`nn.Linear`, `nn.Conv*`, `nn.Transformer*`), raw verbatim copies of `M000` "
        "multi-layer MLP weights into NumPy without mechanistic reduction, or loading `M000` at inference — **EXCEPT** "
        "when the candidate explicitly declares a progressive module-replacement stepping stone (`is_stepping_stone: "
        'true`, `pure_whitebox: false`, `remaining_blackbox: "..."`) that genuinely replaced at least one black-box '
        "stage with white-box math!\n"
        f"## Parent, sibling and related formulas\n{_review_history(s, cand)}\n"
        "Judge is_micro_tweak and allow_deepen separately. Consider marginal gain from one more experiment. "
        "Repeated small changes need progressively stronger evidence. Return verification.json in your task directory."
        + (f"\nCorrect the previous review format: {error}" if error else "")
    )


def critic_brief(ctx: ContextProtocol, trigger_reason: str) -> str:
    """Build brief for ``critic`` using checklist + 3-split telemetry to disperse directions and dispatch fusion."""
    s = ctx.state
    cfg = s["cfg"]
    _, m_dir, m_scale = st.resolved_metric_info(s)
    show_refs = cfg.get("references_policy") != "off"
    ref_cat = "\n".join(charter.reference_catalog_lines(ctx.paths.method_dir)) if show_refs else ""
    ref_sec = (
        f"\n## Built-In Reference Lens Catalog (Route Specific `inspired_refs` per Direction!)\n{ref_cat}\n"
        if ref_cat
        else ""
    )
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
    step_cands = [c for c in st.evaluated_parentable_cands(s) if c.get("is_stepping_stone")]
    step_lines = [
        f"  * `{c['id']}` [{c.get('direction_id')} · `{c.get('change_tag')}`]: "
        f"{charter.fmt_splits_inline(c, m_scale)}, remaining_blackbox=`{c.get('remaining_blackbox')}`"
        for c in step_cands[-5:]
    ]
    step_sec = (
        "\n## Active Progressive Grey-to-White Stepping Stones (Schedule Child Orders to Finish White-Boxing!)\n"
        + "\n".join(step_lines)
        if step_lines
        else ""
    )
    sit_txt = charter.render_situation(
        s, method_dir=ctx.paths.method_dir, work_dir=ctx.paths.work_dir, show_references=show_refs
    )
    return (
        f"{charter.render_charter(s)}\n\n"
        f"{sit_txt}\n"
        f"{ref_sec}\n"
        f"## Strategic Reflection, Portfolio Dispersion & Surpassing-`M000` Audit\n- Trigger: **{trigger_reason}**\n"
        f"- Project Read-Only Root: `{ctx.paths.project_dir}`\n"
        f"- Target Active Orthogonal Directions Quota: `{cfg['num_directions']}`\n\n"
        f"Read `{ctx.paths.work_dir / 'commons' / 'ledger.json'}` for ALL nodes, scores, in-flight work and leads. "
        "Return non-overlapping `recommendations` with `direction_id`, `hypothesis`, `reason` and optional `parent_id` "
        "(can be same-direction OR a cross-direction global elite!) and `inspired_by` (same- or cross-direction "
        "complementary elites!). To override a plateau or child limit supply `parent_id` and `continue_reason`.\n"
        "## Top Evaluated 100% Pure White-Box Candidates (`Train / Valid / Test`)\n"
        + ("\n".join(cand_lines) or "  * (None evaluated yet)")
        + step_sec
        + "\n\n## Your Critic & Horizon-Excavation Assignment (`M000` Is a Springboard — Target Is Higher!)\n"
        "1. **Enforce Maximum Direction Dispersion & Selective `inspired_refs` Routing**:\n"
        "   - Audit active directions for convergence! Ensure active directions span **distinct archetypes** (Pure "
        "`first_principles` data/physics; `M000` weight/circuit reverse-engineering & progressive module stripping; "
        "symbolic/spline/rule distillation + `Y_train` residual boosting; closed-loop iterative/WebSearch solvers), "
        "routing only 1–2 targeted `inspired_refs` per `open_literature` direction.\n"
        "2. **Surpass `M000` via `Y_train` Residual Forensics, White-Box Ensembling & Residual Boosting**:\n"
        "   - Probe `train` residuals (`Y_train - Y_hat_WB` and `Y_train - Y_hat_M000`). Actively dispatch "
        "**`synthesis` (precision-weighted/regime-gated white-box ensembling)** across complementary top candidates "
        "AND **multi-stage residual boosting (`f_1(X) + f_2(X)`)** on top of the global best white-box candidate!\n"
        "   - If progressive stepping stones exist, dispatch child `deepen` orders to replace their "
        "`remaining_blackbox` with pure white-box math!\n"
        "3. **Retire Exhausted Basins (`retire_directions`) & Mint Fresh Archetypes (`new_directions`)**.\n"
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
