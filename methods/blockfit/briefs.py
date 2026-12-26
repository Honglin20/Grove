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


def wrap(charter: str, body: str, machine: Mapping[str, Any], situation: str = "") -> str:
    parts = [charter]
    if situation:
        parts.append(situation)
    parts.append(body.strip())
    parts.append(_machine(machine))
    return "\n\n".join(parts)


def _feedback(feedback: str | None) -> str:
    if not feedback:
        return ""
    return (
        "\n\nThe previous attempt failed. Fix exactly this and keep everything else working:\n"
        f"```text\n{feedback[:1500]}\n```"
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
4. `evaluate(model, val, device)` returns a dict with the primary metric. If the dataset carries metadata (SNR, speed,
   delay spread, scenario), include a `breakdown` dict `{{bin_label: value}}`; if not, leave `breakdown` empty (BlockFit
   and `domain_analyst` automatically construct physical regime bins from the tensors).
5. `make_optimizer(model, lr_scale, total_steps)` reproduces the project's optimizer, weight decay, and LR schedule
   with base LR multiplied by `lr_scale` and schedule horizon compressed to `total_steps`.
6. `ablations.py` implements 5-8 runtime block ablations strictly inside `{block_target}` instances (e.g. `no_mixer`,
   `no_ffn`, `single_head`, `conv_mixer`, `bn_norm`) preserving the block's input/output shapes, each tagged with one
   category from: `representation`, `token_mixer`, `channel_mixer`, `normalization`, `complex`, `conditioning`,
   `residual`.
7. {cmd_rule} Use `$GROVE_PYTHON` or `python` as the interpreter, never a hard-coded absolute path.
8. Smoke-test end-to-end from the worktree root before calling `grove_done`.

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
    research_doc: str, block_target: str, harness_hint: str, priors: str, refresh: str | None, feedback: str | None
) -> str:
    refresh_txt = ""
    if refresh:
        refresh_txt = (
            "\n\nThis is a REFRESH of an earlier domain model. Evidence from the search so far "
            "(which derivations helped, which predictions hit or missed):\n```text\n" + refresh[:3000] + "\n```\n"
            "Keep confirmed derivations that the evidence supports, drop or rewrite the ones it contradicts, and add "
            "new ones the evidence suggests. Keep ids of unchanged derivations stable."
        )
    return f"""## Your task: reverse-engineer task background, per-feature meaning & wireless first principles
Do NOT expect `{research_doc}` or the user to explain the problem, formulas, feature meanings, or operating-condition
bins. Dig into the codebase (dataset loader, raw data fields, preprocessing, stem, `{block_target}`, head, loss, and
metric) and probe real tensors via `blockfit_harness`. Use these **6 guiding research lenses** to uncover how the task
works and what block structure fits it best:

1. **Task & Problem Background (`task_anatomy`)**: What wireless/signal-processing problem is this model solving? What
   are the physical observables vs. the target quantity, why does the baseline pipeline do what it does, and where does
   the generic baseline block mismatch the physics?
2. **Per-Axis & Per-Feature Physical Meaning (`feature_anatomy`)**: Trace each tensor axis and feature channel/group
   from raw data through `stem` into `{block_target}`. What does each feature physically represent, why was it built
   that way, and how does it behave statistically?
3. **Local vs. Global Correlation**: Probe autocorrelation / coherence length along token and feature axes (e.g.,
   adjacent subcarriers within coherence bandwidth, adjacent symbols, adjacent antennas) on raw batches
   (`api.batches(n)`) and at the block input (`api.block_inputs(n)`), and connect it to the physical equation.
4. **Transform-Domain Sparsity & Low-Rank / Separable Structure**: Check whether orthogonal transforms (IDFT/DFT delay
   or beamspace projection, SVD rank, 2D Kronecker separability) concentrate energy into a smaller subspace at the
   block input.
5. **Complex Baseband & Algebraic Symmetries**: Check I/Q channel pairing, phase-rotation equivariance, causality, or
   AGC power stationarity.
6. **Governing Equations, Classical Reference & Operating Regimes**: Write down the governing signal/channel/noise
   equations, optionally implement a classical estimator probe (LS/LMMSE/ZF), and optionally provide
   `condition_bins.py::assign_bins(batch) -> dict[str, list[int]]` to slice validation batches into meaningful physical
   regimes (if omitted, BlockFit slices power and coherence regimes automatically).

{harness_hint}
Probe API passed to your functions: `api.batches(n)`, `api.val_batches(n)`, `api.block_inputs(n)` (tensors entering the
first `{block_target}` instance via forward hook), `api.harness`, `api.device`.
Reference wireless patterns (for inspiration only; follow what the code and data actually show): `{priors}`.

Deliverables (task directory):
1. `domain_model.json` (flexible summary of `task_anatomy`, `feature_anatomy`, `system_model`, and `derivations` with
   runnable `testable` probes where helpful):
```json
{{"task_anatomy": {{
    "problem": "OFDM pilot-based multipath channel estimation from noisy LS observations",
    "observables_and_target": "Input (B, 32, 2) noisy complex response Y -> Target (B, 32, 2) clean channel H",
    "why_baseline_pipeline": "Stem lifts I/Q to d_model; global Softmax attention overfits out-of-spread noise"}},
 "feature_anatomy": [
   {{"name": "token_axis", "axis_or_slice": "dim=1 (len 32)", "physical_meaning": "Uniformly spaced OFDM subcarriers",
    "why_used": "Samples H(f_k)", "correlation_or_sparsity": "Locally correlated in coherence BW; sparse after IDFT"}}],
 "system_model": {{"equations": ["Y[k] = H[k] + N[k]", "H[k] = sum_{{l=1}}^L alpha_l exp(-j 2 pi k tau_l / N_f)"],
                   "assumptions": ["Multipath L << N_f"], "axes": {{"token": "subcarrier", "channel": "I/Q->d"}}}},
 "derivations": [
   {{"id": "D1", "dimension": "sparsity",
    "chain": ["H[k] is a sum of L << N_f complex exponentials",
              "-> IDFT along dim=1 concentrates >85% energy in first K taps at block input",
              "-> project tokens via constant IDFT to K taps inside block, mix, and project back via constant DFT"],
    "testable": {{"fn": "domain_probe.py::delay_energy_topk", "expect": {{"op": ">=", "value": 0.85}}}},
    "design_implications": ["Constant-matrix IDFT/DFT tap bottleneck inside the block"],
    "predicted_effect": "Largest gain in low-SNR and coherent/low-delay-spread regimes",
    "counterfactual": "counterfactuals.py::scramble_subcarrier_order"}}],
 "classical_reference": {{"name": "Windowed DFT / LMMSE", "fn": "domain_probe.py::classical_metric"}},
 "condition_binner": "condition_bins.py::assign_bins",
 "invariants": []}}
```
2. `domain_probe.py`: probe functions `fn(api) -> float`.
3. `counterfactuals.py`: optional `fn(batch, rng) -> batch` diagnostic transforms (may be empty if none is natural).
4. `invariants.py`: optional `fn(model, api) -> bool` (may be empty).
   (Optional bonus file in task directory: `condition_bins.py` with `assign_bins(batch)`.)

Never: edit worktree files; ask questions.{refresh_txt}{_feedback(feedback)}"""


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
    return f"""## Your task: hardware bottleneck map of the baseline block (hardware analyst)
{skill_hint}
Measured latency and op breakdown of the baseline block and its ablations: `{latency_json}`
(exported ONNX files in `{export_dir}`). The block is `{block_target}`.

1. Group the op-level timeline into block sub-components (QKV projection, attention scores, softmax,
   transpose/reshape, normalization, FFN, residual, ...) and explain each component's latency share and whether it is
   compute-bound, memory-bound or layout-bound.
2. Compare against ablation latencies (if present) to see which sub-component actually drives wall-clock latency.
3. Optionally run micro-benchmarks with the skill and summarize practical hardware rules in `hw_rules.json` (use
   `hard: true` only for genuine deployment blockers; leave `rules: []` if no machine check is needed).

Deliverables (task directory):
1. `bottleneck_map.json`:
```json
{{"components": [{{"name": "softmax", "share": 0.31, "bound": "memory", "evidence": "Softmax 0.13 ms of 0.42 ms"}}],
 "summary": "attention softmax and transposes dominate; FFN is compute-bound at 41% utilization"}}
```
2. `hw_rules.json` (optional check types: `dim_multiple`, `forbid_op`, `max_op_count`):
```json
{{"rules": [{{"id": "H1", "statement": "prefer linear/conv widths aligned to 16",
             "check": {{"type": "dim_multiple", "value": 16}}, "hard": false, "evidence": "..."}}]}}
```
Never: invent numbers; edit code; ask questions."""


def planner(
    diagnosis_path: str, n: int, categories: Sequence[str], confirmed: Sequence[str], fallback_hint: str
) -> str:
    conf = ", ".join(confirmed) if confirmed else "use the physical analysis in diagnosis.md"
    return f"""## Your task: charter {n} complementary search directions (planner)
Read `{diagnosis_path}` (reverse-engineered task/feature anatomy, data-tested derivations [{conf}], hardware bottleneck
map, ablation sensitivity, and multi-fidelity protocol). Propose {n} distinct directions — each becomes an autonomous
lineage evolving `{diagnosis_path}`'s target block over many generations.

Aim for directions where **communication physics and hardware efficiency reinforce each other** (for example, exploiting
local correlation, delay/angle sparsity, complex I/Q structure, or regime conditioning in a way that also removes the
measured latency bottleneck). Suggested category tags (you may also coin a descriptive tag if needed):
{", ".join(categories)}. Optionally mark one bold restructuring `radical: true`.
{fallback_hint}

Deliverable (task directory): `directions.json`:
```json
{{"directions": [{{"id": "L1", "title": "Delay-domain tokens", "category": "representation", "derivation_ids": ["D1"],
   "targets": {{"bottleneck": "softmax 31%", "error": "low SNR"}},
   "hypothesis": "D1 delay sparsity -> fixed IDFT + crop 64->16 taps inside the block -> softmax cost /16",
   "predicted_effect": {{"latency": "-35%", "acc": "+0.2 dB mostly at small delay spread"}}, "radical": false}}]}}
```
Never: propose changes outside the block or to layer count, data, loss, evaluation or recipe; ask questions."""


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
            "Fix the problem below with the smallest change that preserves your design idea. "
            "Update plan.md and hypothesis.json."
        )
    elif mode == "merge":
        head = f"## Your task: merge two proven changes into candidate {cand_id} (architect)"
        ask = (
            "The worktree contains the parent block. Port the key mechanism of the reference candidate (see its patch "
            "and plan below) onto it so both gains combine cleanly. Favour the faster option on conflicts."
        )
    else:
        head = f"## Your task: design and implement candidate {cand_id} (architect)"
        ask = (
            "The worktree contains the parent block. Explore and implement a physics-grounded, hardware-friendly "
            "improvement to the block that advances the lineage direction, attacks the measured bottleneck or error "
            "regime, and moves closer to the acceptance box."
        )
    notes_txt = "\n".join(f"  - {n}" for n in notes[:10]) or "  - (no notes yet)"
    fb = _feedback(feedback)
    return f"""{head}
{ask}

Block to edit: `{block_target}` (only this class, helper definitions in the same file, or helper modules under
`blockfit_blocks/`). Keep the block's constructor signature, its forward input/output tensor shapes, and the outer
layer count unchanged. Inside the block you have full creative freedom (internal token re-representation, constant
transform matrices, local/axial/attention/conv mixers, complex algebra, regime conditioning, hardware-friendly norms).
Lineage direction: {direction.get("title", "")} [{direction.get("category", "")}] - {direction.get("hypothesis", "")}
Parent: {parent_desc}
{ref_desc}
Lessons learned so far (trigger -> action):
{notes_txt}
{hint}

Guidelines:
1. Ground your design in the task's physical feature structure (write your reasoning clearly in `plan.md`).
2. Keep shapes static and ONNX-exportable in FP32; prefer hardware-aligned widths (multiples of 16).
3. Smoke-test in the worktree (`build_model()`, forward + backward on `blockfit_harness.adapter.example_input()`).

Deliverables (task directory):
1. `plan.md`: physical rationale, structural change, targeted bottleneck, expected impact.
2. `hypothesis.json` (suggested category tags: {", ".join(categories)}):
```json
{{"title": "delay-domain attention on 16 taps", "category": "representation", "derivation_ids": ["D1"],
 "mechanism": "fixed IDFT + crop to 16 taps, attention on 16 tokens, DFT back",
 "targets": {{"bottleneck": "Softmax", "error": "low SNR"}},
 "predicted_effect": {{"latency": "-35%", "acc": "+0.2 dB", "conditions": "small delay spread, low SNR"}}}}
```
Never: edit files outside block scope, harness, data, loss, eval or recipe; change layer count; ask questions.{fb}"""


def reviewer(
    cand_id: str, plan_path: str, hyp_path: str, patch_path: str, domain_path: str, refuted: Sequence[str]
) -> str:
    ref = ", ".join(refuted) if refuted else "none"
    return f"""## Your task: lightweight pre-GPU design review of candidate {cand_id} (reviewer)
Read `{plan_path}`, `{hyp_path}`, `{patch_path}` and `{domain_path}` (refuted probes so far: {ref}).

Pass (`verdict: "pass"`) any coherent, plausible block experiment — do NOT nitpick formatting or block bold ideas.
Reject (`verdict: "reject"`) only if the diff is clearly broken/empty, completely unrelated to its stated mechanism, or
an exact repeat of an already-refuted dead end. Also rate wireless-domain architectural novelty (1 to 5).

Deliverable (task directory): `review.json`:
```json
{{"verdict": "pass", "physics_ok": true, "novelty": 4, "comment": "one or two sentences"}}
```
Never: invent accuracy or latency numbers; edit code; ask questions."""


def notes_writer(table: str) -> str:
    return f"""## Your task: distill empirical lessons (notes writer)
Below are recent candidates with their hypothesis, category, measured block latency, accuracy gain (positive is better),
and outcome:
```text
{table[:6000]}
```
Distill 5-12 concise `when <trigger> -> do <action>` design insights backed by candidate IDs and measured numbers.

Deliverable (task directory): `notes.json`:
```json
{{"notes": [{{"trigger": "attention on all 64 subcarrier tokens dominates latency",
             "action": "move mixing to delay domain with <= 16 taps", "evidence": "c0007: -38% latency, +0.1 dB"}}]}}
```
Never: invent evidence; ask questions."""


def campaign_lead(
    summary: str, n_lineages: int, categories: Sequence[str], confirmed: Sequence[str], need_radical: bool
) -> str:
    rad = "\nInclude at least one bold restructuring (`radical: true`)." if need_radical else ""
    conf = ", ".join(confirmed) if confirmed else "see diagnosis"
    return f"""## Your task: campaign review & direction refresh (campaign lead)
A campaign finished without acceptance yet; the search continues autonomously.
```text
{summary[:7000]}
```
Retire stalled or exhausted lineages, propose fresh physics + hardware directions to keep {n_lineages} active lineages
(confirmed probes: {conf}; suggested tags: {", ".join(categories)}), and set `domain_refresh: true` if empirical
results suggest deeper domain re-analysis.{rad}

Deliverable (task directory): `campaign.json`:
```json
{{"retire": ["L2"], "directions": [{{"id": "L5", "title": "...", "category": "token_mixer", "derivation_ids": ["D1"],
  "targets": {{"bottleneck": "...", "error": "..."}}, "hypothesis": "...",
  "predicted_effect": {{}}, "radical": false}}],
 "domain_refresh": false, "lessons": "two or three sentences"}}
```
Never: propose stopping, lowering targets, or editing outside the block; ask questions."""
