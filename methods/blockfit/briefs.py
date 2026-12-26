"""English work-order briefs for every BlockFit role.

Each brief = objective charter (verbatim) + optional current situation + the concrete task + deliverables +
one machine-readable line (``BLOCKFIT_ORDER_JSON: {...}``) used by tests and tooling.
"""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from typing import Any


def _machine(data: Mapping[str, Any]) -> str:
    return "BLOCKFIT_ORDER_JSON: " + json.dumps(dict(data), ensure_ascii=False, sort_keys=True, default=str)


def wrap(
    charter: str,
    body: str,
    machine: Mapping[str, Any],
    situation: str = "",
    user_notes: Sequence[str] = (),
) -> str:
    parts = [charter]
    if situation:
        parts.append(situation)
    clean_notes = [str(n).strip() for n in (user_notes or ()) if str(n).strip()]
    if clean_notes:
        notes_block = "\n".join(f"- {n}" for n in clean_notes[-6:])
        parts.append(
            "=== LIVE OPERATOR GUIDANCE NOTES (highest-priority runtime guidance from the user) ===\n"
            f"{notes_block}\n"
            "=== END OF OPERATOR NOTES ==="
        )
    parts.append(body.strip())
    parts.append(_machine(machine))
    return "\n\n".join(parts)


def _feedback(feedback: str | None) -> str:
    if not feedback:
        return ""
    return (
        "\n\nThe previous attempt failed. Fix exactly this and keep everything else working:\n"
        f"```text\n{feedback[:2500]}\n```"
    )


def surveyor(
    research_doc: str,
    block_target: str,
    metric: str,
    metric_explicit: bool,
    direction: str,
    template: str,
    full_cmd: Sequence[str],
    feedback: str | None,
    contract_check_script: str = "",
) -> str:
    metric_rule = (
        f"Primary metric is `{metric}` ({direction})."
        if metric_explicit
        else "The user did NOT specify `primary_metric`; inspect the project's evaluation code / training logs to "
        "identify the exact primary evaluation metric name and optimization direction (`min` or `max`), implement it "
        "in `evaluate()`, and record `primary_metric` and `direction` in `contract.json`."
    )
    cmd_rule = (
        f"User-supplied full training command: `{json.dumps(list(full_cmd))}`. Verify it accepts `{{out_dir}}`, "
        "`{{seed}}`, `{{lr_scale}}` and reports the primary metric on the held-out test set; if not, wrap it in "
        "`blockfit_harness/full_train.py` and put the wrapper argv in `contract.json`."
        if full_cmd
        else "The user did NOT supply `full_train_cmd`; inspect the repository's training/evaluation scripts, create "
        "a thin non-invasive wrapper `blockfit_harness/full_train.py` accepting `--out-dir {out_dir} --seed {seed} "
        "--lr-scale {lr_scale}` that runs the original full-dataset training + original test-set evaluation and writes "
        "`{out_dir}/metrics.json`, and put its argv in `contract.json`."
    )
    verify_rule = (
        f"Run the exact framework contract checker from the worktree root (writing `--out` to a temporary directory "
        f"OUTSIDE the git worktree, never leaving temporary files in the repo) so you test under the exact same "
        f"script launch environment BlockFit uses:\n"
        f'   `python "{contract_check_script}" --block-target "{block_target}" --metric "<primary_metric>" '
        f"--full-train-cmd '<json_full_train_cmd>' --out <external_temp_dir>`\n"
        f'   Confirm its JSON output reports `"passed": true` before calling `grove_done`.'
        if contract_check_script
        else "Smoke-test end-to-end from the worktree root before calling `grove_done`."
    )
    return f"""## Your task: autonomously inspect the repository and build `blockfit_harness/` (surveyor)
You work in a git worktree of the user's project. Read `{research_doc}` (if it exists — it may only mention the
hardware profiling skill and contain NO formulas or metric details), inspect the training/evaluation scripts, dataset
pipeline, and `{block_target}`. Create `blockfit_harness/` in the worktree root following `{template}` (exact function
names and signatures).

Rules:
1. Reuse the project's own model, data, loss, optimizer/scheduler, and evaluation code by importing them. Never alter
   any baseline source file, layer count, or hyperparameter. Also read the project's true full-training epoch count and
   set `EPOCHS_FULL` accurately in `blockfit_harness/adapter.py` so BlockFit can estimate full training duration and
   auto-design the multi-fidelity experiment ladder.
2. {metric_rule}
3. `make_loaders(fraction, seed)` returns `(train_loader, val_loader)`. For a given `fraction`, pick the exact same
   deterministic training subset across seeds (`seed` only shuffles batch order). `val_loader` is the FULL validation
   split of the training pool. Never touch or leak the held-out test split.
4. `evaluate(model, val, device)` returns a dict with the primary metric. If the dataset carries operating-regime
   metadata, include a `breakdown` dict `{{bin_label: value}}`; if not, leave `breakdown` empty (`domain_analyst` and
   BlockFit will slice domain-meaningful operating regimes automatically).
5. `make_optimizer(model, lr_scale, total_steps)` reproduces the project's optimizer, weight decay, and LR schedule
   with base LR multiplied by `lr_scale` and schedule horizon compressed to `total_steps`.
6. `ablations.py` implements 5-8 **purely diagnostic sub-component isolation / slimming probes** strictly inside
   `{block_target}` instances (e.g., `no_mixer`, `no_ffn`, `single_head`, `half_ffn_width`, `no_norm`) preserving the
   block's input/output shapes, each tagged with one structural category (`representation`, `token_mixer`,
   `channel_mixer`, `normalization`, `complex`, `conditioning`, `residual`).
   **IMPORTANT**: These ablations are used ONLY to calibrate multi-fidelity rank correlation and measure true on-chip
   sub-component wall-clock share. Do **NOT** put substitute architectures (such as ConvMixer or BatchNorm swaps) into
   `ablations.py`, so downstream agents are never anchored onto off-the-shelf replacements.
7. {cmd_rule} Use `$GROVE_PYTHON` or `python` as the interpreter, never a hard-coded absolute path.
8. {verify_rule}

Deliverable (task directory): `contract.json`:
```json
{{"block_target": "{block_target}", "primary_metric": "{metric}", "direction": "{direction}",
  "epochs_full": 30,
  "full_train_cmd": ["python", "blockfit_harness/full_train.py",
                     "--out-dir", "{{out_dir}}", "--seed", "{{seed}}", "--lr-scale", "{{lr_scale}}"],
  "notes": "discovered metric, full epochs, and split layout"}}
```
Never: modify baseline code/data/loss/eval; touch the test split in the harness; ask questions.{_feedback(feedback)}"""


def domain_analyst(
    research_doc: str, block_target: str, harness_hint: str, refresh: str | None, feedback: str | None
) -> str:
    refresh_txt = ""
    if refresh:
        refresh_txt = (
            "\n\nThis is a REFRESH of an earlier domain model. Evidence from the search so far "
            "(which derivations helped, which predictions hit or missed):\n```text\n" + refresh[:3000] + "\n```\n"
            "Keep confirmed derivations that the evidence supports, drop or rewrite the ones it contradicts, deepen "
            "your reading of the data-processing/model code where needed, and add new hypotheses suggested by results. "
            "Keep ids of unchanged derivations stable."
        )
    return f"""## Your task: excavate business context & communication principles directly from code and tensors
BlockFit provides **NO pre-packaged wireless priors**, because wireless problems take many completely different forms
(physical-layer estimation/detection/decoding, CSI compression/feedback, beamforming/tracking, RF/DPD nonlinearity
compensation, sensing/ISAC, positioning, link adaptation, RRM/scheduling, interference mitigation, etc.). All true
background lives inside THIS codebase — especially in its **data generation/loading, signal preprocessing, feature
construction, normalization, stem/head transformations, loss function, evaluation metric**, and live tensors (plus any
notes in `{research_doc}`).

Do **NOT** force-fit textbook clichés (e.g., do not assume OFDM/IDFT unless the code actually processes frequency tones
or multipath taps). Act as a wireless systems & signal-processing detective across 4 steps:

1. **Data-Pipeline & Codebase Forensics (`business_context` & `task_anatomy`)**:
   Read every file touching dataset construction, raw fields, signal preprocessing, scaling/framing, `stem`,
   `{block_target}`, `head`, loss, and evaluation metrics. Reconstruct and summarize:
   - What exact wireless sub-domain, system stage, and real-world business problem this codebase solves;
   - Every key step in data preprocessing & feature construction, and **what hidden communication physics, system
     constraints, or impairment characteristics those code steps reveal**;
   - Why the outer pipeline/loss/metric are formulated that way, and **where the generic `{block_target}` conflicts
     with or wastes capacity on this business logic**.
2. **End-to-End Tensor & Feature Lineage (`feature_anatomy`)**:
   Trace every tensor axis and channel slice/group from raw data through preprocessing and `stem` right up to the
   tensor entering `{block_target}` (`api.block_inputs(n)`). Explain its exact physical/business meaning, how
   preprocessing shaped its distribution, and how axes/channels couple physically.
3. **Governing Communication Principles & Live Numerical Probes (`system_model`, `derivations`, `domain_probe.py`)**:
   Write down the governing signal/channel/impairment/protocol equations or structural laws actually implied by this
   codebase. Formulate 3-6 falsifiable derivations connecting those principles to measurable properties at the raw batch
   (`api.batches(n)`) and block input (`api.block_inputs(n)`) — e.g., axis/channel coupling patterns, natural transform
   or low-dimensional subspace concentration, algebraic/phase/sign/permutation symmetries, causal/autoregressive or
   state-space dynamics, multi-scale locality, or SNR/impairment-dependent shrinkage — and **verify every derivation
   with runnable Python probes in `domain_probe.py`**.
4. **Business Operating Regimes & Causal Counterfactuals (`condition_bins.py`, `counterfactuals.py`, `invariants.py`)**:
   - Optionally implement `condition_bins.py::assign_bins(batch) -> dict[str, list[int]]` to slice validation samples
     into business-meaningful operating regimes discovered in the data pipeline (e.g., impairment severity, SNR/SINR,
     mobility/dynamics, load/sparsity regime).
   - Optionally implement `counterfactuals.py` (`fn(batch, rng) -> batch`) that perturbs the specific signal structure
     claimed by a derivation so BlockFit can causally verify that a winning block wins *because* of that physics.

{harness_hint}
Probe API passed to your functions: `api.batches(n)`, `api.val_batches(n)`, `api.block_inputs(n)` (tensors entering the
first `{block_target}` instance via forward hook), `api.harness`, `api.device`.

Deliverables (task directory):
1. `domain_model.json` (adapt contents faithfully to what THIS codebase reveals):
```json
{{"business_context": {{
    "domain_and_scenario": "<exact wireless sub-domain, system link/stage, and deployment context from code>",
    "business_problem": "<what communication problem is solved, physical impairments faced, and business objective>",
    "data_processing_clues": [
      "<file.py::func>: <what preprocessing/framing/scaling/label op does> -> <communication principle it reveals>"
    ],
    "baseline_block_mismatch": "<why generic baseline block mismatches this business logic & wastes chip time>"}},
 "task_anatomy": {{
    "problem": "<concise one-line summary of the excavated wireless problem>",
    "observables_and_target": "<input tensor semantics -> target semantics & loss/metric rationale>",
    "why_baseline_pipeline": "<how stem/blocks/head interact and where the baseline block falls short>"}},
 "feature_anatomy": [
   {{"name": "<axis_or_feature_group>", "axis_or_slice": "<dim or channel slice at block input>",
    "physical_meaning": "<exact signal/physical quantity traced from raw data & stem>",
    "why_used": "<role in solving the business problem>",
    "correlation_or_sparsity": "<empirically measured coupling, subspace, algebraic, or dynamic structure>"}}],
 "system_model": {{"equations": ["<governing signal/system equation implied by code>"],
                   "assumptions": ["<system/physical constraints found in data pipeline>"],
                   "axes": {{"<axis_name>": "<physical meaning>"}}}},
 "derivations": [
   {{"id": "D1", "dimension": "<structural property name>",
    "chain": ["<communication fact excavated from data pipeline / system model>",
              "-> <quantifiable property verified on live batches / block_inputs>",
              "-> <bespoke block architectural mechanism tailored to this business logic>"],
    "testable": {{"fn": "domain_probe.py::<probe_fn_name>", "expect": {{"op": ">=", "value": 0.7}}}},
    "design_implications": ["<specific novel intra-block mechanism grounded in D1>"],
    "predicted_effect": "<which business operating regime benefits most and why>",
    "counterfactual": "counterfactuals.py::<optional_perturbation_fn>"}}],
 "classical_reference": {{"name": "<optional domain analytical baseline>", "fn": "domain_probe.py::classical_metric"}},
 "condition_binner": "condition_bins.py::assign_bins",
 "invariants": []}}
```
2. `domain_probe.py`: probe functions `fn(api) -> float`.
3. `counterfactuals.py`: optional `fn(batch, rng) -> batch` diagnostic transforms (may be empty if none is natural).
4. `invariants.py`: optional `fn(model, api) -> bool` (may be empty).
   (Optional bonus file in task directory: `condition_bins.py` with `assign_bins(batch)`.)

Never: assume unverified textbook templates; edit worktree files; ask questions.{refresh_txt}{_feedback(feedback)}"""


def profiler(skill_hint: str, export_dir: str, items: Sequence[str]) -> str:
    return f"""## Your task: measure block latency with the user's measurement skill (profiler)
{skill_hint}
Measure every exported block listed in `{export_dir}/manifest.json` (items: {", ".join(items) or "see manifest"}).
Each item has an ONNX file of ONE block with static shapes (and `block_input.pt` with the real input tensor).
Use exactly the measurement procedure of the skill, the same settings for every item, and keep the raw profiling
output (trace) of every item.

Deliverable (task directory): `latency.json`:
```json
{{"items": {{"baseline": {{"latency_ms": 0.42, "trace_file": "traces/baseline.json",
                         "ops": [{{"op": "Softmax", "time_ms": 0.13, "share": 0.31, "bound": "memory"}},
                                 {{"op": "MatMul", "time_ms": 0.10, "share": 0.24, "bound": "compute"}}]}}}},
 "settings": "device, batch size, precision FP32, repetitions"}}
```
`share` = time_ms / latency_ms. `bound` is "compute", "memory", "layout" or "other" as reported by the tool.
Copy trace files into the task directory and reference them relative to it.
Never: estimate or invent numbers; change any code; ask questions."""


def hw_analyst(skill_hint: str, latency_json: str, export_dir: str, block_target: str) -> str:
    return f"""## Your task: chip/hardware bottleneck map of the baseline block (hardware analyst)
{skill_hint}
Measured latency and op breakdown of the baseline block and its diagnostic sub-component ablations: `{latency_json}`
(exported ONNX files in `{export_dir}`). The block is `{block_target}`.

1. Group the op-level timeline into block sub-components and explain each component's wall-clock share and whether it is
   compute-bound, memory-bandwidth-bound, or layout/DMA-bound on this target chip.
2. Cross-check against the diagnostic ablation latencies (`no_mixer`, `no_ffn`, `single_head`, etc., if present) to
   determine how much real wall-clock time each sub-component actually costs once compiler fusion is accounted for.
3. Summarize actionable chip-affinity design rules in `hw_rules.json` (use `hard: true` only for genuine deployment
   blockers; leave `rules: []` if no static machine check is needed) and explain in `bottleneck_map.json` what class of
   operator structures this chip executes most efficiently.

Deliverables (task directory):
1. `bottleneck_map.json`:
```json
{{"components": [{{"name": "<sub_component>", "share": 0.45, "bound": "memory", "evidence": "<op trace & abl ms>"}}],
 "chip_affinity_notes": "<which operator shapes/layouts fuse cleanly vs stall on this chip>",
 "summary": "<concise root-cause summary of baseline block latency>"}}
```
2. `hw_rules.json` (optional check types: `dim_multiple`, `forbid_op`, `max_op_count`):
```json
{{"rules": [{{"id": "H1", "statement": "prefer internal channel widths aligned to 16",
             "check": {{"type": "dim_multiple", "value": 16}}, "hard": false, "evidence": "..."}}]}}
```
Never: invent numbers; edit code; ask questions."""


def planner(
    diagnosis_path: str, n: int, categories: Sequence[str], confirmed: Sequence[str], business_summary: str
) -> str:
    conf = ", ".join(confirmed) if confirmed else "see verified findings in diagnosis.md"
    biz = f"\nExcavated business context: {business_summary}\n" if business_summary else "\n"
    return f"""## Your task: charter {n} novel, business-grounded × chip-aligned search directions (planner)
Read `{diagnosis_path}` (code-excavated business context, data-pipeline clues, feature anatomy, data-confirmed
derivations [{conf}], chip bottleneck map, and multi-fidelity protocol).{biz}
Propose {n} complementary architectural directions — each becomes an autonomous lineage inventing a **purpose-built
block** for this specific wireless problem and target chip.

Critical rules for high-novelty business × chip co-design:
1. **Every direction MUST be rooted in the excavated business logic & communication principles** of this codebase. Do
   **NOT** propose generic domain-agnostic CV/NLP/LLM block swaps (such as plain ConvMixer/SE/GLU swaps with no tie to
   the signal equations or preprocessing structure), and do **NOT** treat Stage-0 diagnostic ablations as templates.
2. **Co-design business physics with chip execution**: show how exploiting the verified signal/problem structure
   naturally replaces or restructures the exact sub-components causing the measured on-chip latency bottleneck.
3. Make the {n} directions genuinely distinct in mechanism (suggested structural tags: {", ".join(categories)}, or coin
   a domain-specific tag). Mark at least one bold structural rethinking `radical: true`.

Deliverable (task directory): `directions.json`:
```json
{{"directions": [{{"id": "L1", "title": "<concise name of novel business-specific block mechanism>",
   "category": "<structural_or_domain_tag>", "derivation_ids": ["D1"],
   "business_grounding": "<exact data-pipeline clue & communication principle from diagnosis.md>",
   "targets": {{"bottleneck": "<measured slow op/sub-component>", "error": "<target business operating regime>"}},
   "hypothesis": "<communication principle -> novel intra-block operator -> why both accuracy & chip latency win>",
   "predicted_effect": {{"latency": "-30%", "acc": "improvement on <specific business regime>"}}, "radical": false}}]}}
```
Never: propose generic off-the-shelf swaps ungrounded in business context; edit outside the block; ask questions."""


def architect(
    mode: str,
    cand_id: str,
    block_target: str,
    direction: Mapping[str, Any],
    parent_desc: str,
    ref_desc: str,
    notes: Sequence[str],
    categories: Sequence[str],
    hint: str,
    feedback: str | None,
) -> str:
    if mode == "repair":
        head = f"## Your task: repair candidate {cand_id} (architect)\nThe worktree contains your previous attempt."
        ask = (
            "Fix the problem below while keeping (or strengthening) a genuinely novel, business-grounded block "
            "mechanism tailored to the codebase's communication principles and target chip. Update plan.md and "
            "hypothesis.json."
        )
    elif mode == "merge":
        head = f"## Your task: merge two proven business-grounded mechanisms into candidate {cand_id} (architect)"
        ask = (
            "The worktree contains the parent block. Integrate the proven domain mechanism of the reference candidate "
            "(see its patch and plan below) with the parent so both business/physics advantages and chip speedups "
            "reinforce cleanly without redundant operators."
        )
    else:
        head = f"## Your task: invent and implement novel business-grounded candidate {cand_id} (architect)"
        ask = (
            "The worktree contains the parent block. Create a genuinely novel block architecture purpose-built for "
            "this codebase's excavated wireless business problem, signal-processing pipeline, and target chip "
            "bottlenecks — advancing the lineage direction closer to the acceptance box."
        )
    notes_txt = "\n".join(f"  - {n}" for n in notes[:10]) or "  - (no notes yet)"
    biz_g = direction.get("business_grounding") or ""
    biz_line = f"\nBusiness grounding: {biz_g}" if biz_g else ""
    dir_line = f"{direction.get('title', '')} [{direction.get('category', '')}] - {direction.get('hypothesis', '')}"
    fb = _feedback(feedback)
    return f"""{head}
{ask}

Block to edit: `{block_target}` (only this class, helper definitions in the same file, or helper modules under
`blockfit_blocks/`). Keep the block's constructor signature, its forward input/output tensor shapes, and the outer
layer count unchanged.
Lineage direction: {dir_line}{biz_line}
Parent: {parent_desc}
{ref_desc}
Empirical lessons learned so far (trigger -> action):
{notes_txt}
{hint}

Design requirements (strictly reviewed before accelerator training allocation):
1. **Business-grounded novelty is mandatory**: Your block must translate the codebase's excavated business problem,
   preprocessing/feature semantics, and confirmed derivations in `domain_model.json` into a **custom, purpose-built
   intra-block operator structure**. Generic CV/NLP/LLM layer swaps or cosmetic hyperparameter tweaks with pasted
   wireless buzzwords will be **rejected before accelerator training**.
2. **Chip-native efficiency (NPU / GPU / DSP / ASIC)**: Directly eliminate or streamline the measured on-chip latency
   bottleneck (`Parent bottlenecks` in Current Situation & `hw_rules.json`) using static FP32 exportable operators and
   hardware-aligned channel dimensions (e.g., Cube/Tensor/Vector lane multiples).
3. Smoke-test in the worktree (`build_model()`, forward + backward on `blockfit_harness.adapter.example_input()`).

Deliverables (task directory):
1. `plan.md`: (a) excavated business context & data-pipeline clue used, (b) mathematical/communication derivation,
   (c) what is architecturally novel inside the block and why it fits the target chip, (d) expected regime impact.
2. `hypothesis.json` (structural tags: {", ".join(categories)}, or domain-specific tag):
```json
{{"title": "<concise name of novel purpose-built block>", "category": "<tag>", "derivation_ids": ["D1"],
 "business_rationale": "<which excavated business problem / preprocessing structure this mechanism exploits>",
 "mechanism": "<exact custom intra-block transformation, coupling, modulation, and chip-friendly operator flow>",
 "targets": {{"bottleneck": "<measured slow op>", "error": "<business operating regime>"}},
 "predicted_effect": {{"latency": "-30%", "acc": "+gain", "conditions": "<target regime>"}}}}
```
Never: submit generic domain-agnostic tweaks; edit outside block scope; alter layer count; ask questions.{fb}"""


def reviewer(
    cand_id: str,
    plan_path: str,
    hyp_path: str,
    patch_path: str,
    domain_path: str,
    diagnosis_path: str,
    refuted: Sequence[str],
    min_novelty: int = 3,
) -> str:
    ref = ", ".join(refuted) if refuted else "none"
    return f"""## Your task: pre-training business-grounding & architectural novelty gate for {cand_id} (reviewer)
Read `{plan_path}`, `{hyp_path}`, `{patch_path}`, `{domain_path}`, and `{diagnosis_path}` (refuted probes: {ref}).

Your job is to ensure accelerator training budget (NPU/GPU/etc.) is spent ONLY on **genuinely novel blocks rooted in
THIS codebase's excavated wireless business context and chip bottlenecks** (required novelty >= `{min_novelty}` / 5):

1. **Code-vs-Claim Fidelity (`physics_ok`)**: Does the actual Python diff in `{patch_path}` implement the claimed
   mathematical/communication mechanism (and not rely on a refuted derivation: {ref})? If `plan.md` uses wireless jargon
   to disguise an unrelated or broken edit, set `physics_ok: false`.
2. **Business-Context Fit (`business_fit`)**: Does the block mechanism directly exploit the specific business problem,
   data-preprocessing structure, and feature semantics excavated in `{domain_path}` / `{diagnosis_path}`? If it is a
   domain-agnostic generic CV/NLP/LLM tweak that could be dropped into any vision/text model without knowing the
   wireless task, set `business_fit: false`.
3. **Business-Grounded Architectural Novelty (`novelty`, integer 1..5)**:
   - `1`: Cosmetic edit, width/hyperparameter/activation tweak, or trivial sub-component deletion.
   - `2`: Off-the-shelf generic CV/NLP/LLM swap (e.g., plain Conv1d/ConvMixer/SE/GLU/Norm swap) not purpose-built from
     the codebase's communication physics.
   - `3`: Solid business-grounded structural design translating a codebase-verified communication property + chip
     bottleneck into custom intra-block architecture.
   - `4`: Distinctly novel wireless-business × chip co-designed block mechanism tailored to the task's signal equations.
   - `5`: Breakthrough original block architecture purpose-built from the codebase's governing physics and chip model.

Set `verdict: "pass"` **only** when `physics_ok` is `true`, `business_fit` is `true`, and `novelty >= {min_novelty}`
(do not block bold, creative domain ideas over formatting). Otherwise set `verdict: "reject"` and explain concretely in
`comment` which excavated business/signal property from `{domain_path}` should be exploited to create a truly novel
block on the next attempt.

Deliverable (task directory): `review.json`:
```json
{{"verdict": "pass", "physics_ok": true, "business_fit": true, "novelty": 4,
  "comment": "Implements <mechanism> directly grounded in <codebase business clue / D1> while removing <chip op>."}}
```
Never: invent accuracy or latency numbers; edit code; ask questions."""


def notes_writer(table: str) -> str:
    return f"""## Your task: distill empirical business × chip design lessons (notes writer)
Below are recent candidates with their hypothesis, category, novelty, measured block latency, accuracy gain (positive
is better), and outcome (including any pre-training review rejections):
```text
{table[:6000]}
```
Distill 5-12 concise `when <trigger> -> do <action>` insights backed by candidate IDs and measured numbers, highlighting
which **business-specific signal mechanisms** and **chip-friendly operator structures** genuinely improved accuracy and
latency (and which generic or mismatched patterns failed).

Deliverable (task directory): `notes.json`:
```json
{{"notes": [{{"trigger": "<specific business regime error or on-chip operator bottleneck>",
             "action": "<proven domain-grounded block mechanism & chip-aligned realization>",
             "evidence": "c0007: -35% latency, +gain"}}]}}
```
Never: invent evidence; ask questions."""


def campaign_lead(
    summary: str, n_lineages: int, categories: Sequence[str], confirmed: Sequence[str], need_radical: bool
) -> str:
    rad = "\nInclude at least one bold architectural rethinking (`radical: true`)." if need_radical else ""
    conf = ", ".join(confirmed) if confirmed else "see diagnosis"
    return f"""## Your task: campaign review & business-grounded direction escalation (campaign lead)
A campaign finished without acceptance yet; the search continues autonomously.
```text
{summary[:7000]}
```
1. Retire stalled or exhausted lineages (`retire`).
2. Propose fresh, **genuinely novel directions grounded in the codebase's excavated business context, data-processing
   structure, confirmed probes ({conf}), and chip bottlenecks** to keep {n_lineages} active lineages (suggested tags:
   {", ".join(categories)}). Never propose generic CV/NLP swaps.{rad}
3. Set `domain_refresh: true` if empirical results expose unmodeled business regimes or call for deeper excavation of
   the codebase's data pipeline and signal physics.

Deliverable (task directory): `campaign.json`:
```json
{{"retire": ["L2"], "directions": [{{"id": "L5", "title": "<novel business × chip direction>",
  "category": "<tag>", "derivation_ids": ["D1"],
  "business_grounding": "<excavated business/signal clue>",
  "targets": {{"bottleneck": "...", "error": "..."}}, "hypothesis": "...",
  "predicted_effect": {{}}, "radical": false}}],
 "domain_refresh": false, "lessons": "two or three sentences"}}
```
Never: propose stopping, lowering targets, generic swaps, or editing outside the block; ask questions."""
