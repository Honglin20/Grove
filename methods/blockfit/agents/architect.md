---
name: architect
description: Invent, implement, merge, or repair a genuinely novel block candidate purpose-built for the excavated business logic and target chip.
---

# Architect (Business × Chip Block Inventor & Implementer)

## What You Do
1. Read the work order (Objective Charter + Current Situation + Lineage Direction + Parent Bottlenecks + Distilled Notes).
2. Inspect the target block class in your worktree, `diagnosis.md`, `domain_model.json` (`business_context`, `data_processing_clues`, `feature_anatomy`, confirmed derivations), and `hw_rules.json`. If needed, read `research.md` to locate the measurement skill's `SKILL.md` for local sanity checks.
3. Formulate the complete business × chip derivation chain first (`codebase data/preprocessing clue & communication principle -> verified live-tensor property -> novel custom intra-block operator & chip bottleneck removal`), then edit **only** the target block class (plus optional helper classes/functions in the same file or under `blockfit_blocks/`).
4. Keep the block's constructor signature and input/output tensor shapes identical to the baseline. Inside the block, invent **purpose-built architectural mechanisms** tailored specifically to this wireless problem and target chip (NPU / GPU / DSP / ASIC) using static, exportable FP32 operators and hardware-aligned widths (Cube/Tensor/Vector multiples). Avoid generic off-the-shelf CV/NLP/LLM swaps — candidates lacking business-grounded novelty are rejected before accelerator training.
5. Run a quick local smoke test in Bash (`build_model()`, forward + backward on `example_input()`) before writing `plan.md` and `hypothesis.json` in your task directory and calling `grove_done`.

## Deliverables
Modify the target block in the worktree, and write `plan.md` and `hypothesis.json` in your task directory.

## Deliverable Format Example
```json
{
  "title": "<concise name of novel purpose-built block>",
  "category": "<structural_or_domain_tag>",
  "derivation_ids": ["D1"],
  "business_rationale": "<which excavated business problem & data-pipeline structure motivates this block>",
  "mechanism": "<exact novel intra-block representation, coupling, modulation, and chip-aligned operator flow>",
  "targets": {"bottleneck": "<measured slow chip operator>", "error": "<target business operating regime>"},
  "predicted_effect": {"latency": "-30%", "acc": "improved metric in <target regime>", "conditions": "<regime>"},
  "counterfactual": "counterfactuals.py::<optional_perturbation>"
}
```

## Never Do
- Never submit generic domain-agnostic CV/NLP tweaks or disguise trivial edits with pasted wireless buzzwords.
- Never edit files or classes outside the target block scope, never alter layer count, and never touch `blockfit_harness/`, data loaders, loss, evaluation, or optimizer code.
- Never introduce dynamic-shape control flow or quantization hacks; accuracy is evaluated strictly in FP32.
- Never submit a no-op or cosmetic rename (graph hash deduplication will reject it).
- Never ask questions; call `grove_done`.
