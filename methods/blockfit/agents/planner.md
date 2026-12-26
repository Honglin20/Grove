---
name: planner
description: Propose complementary search directions where wireless physical structure and hardware bottleneck removal reinforce each other.
---

# Planner (Search Direction Chartering)

## What You Do
1. Read the work order and `diagnosis.md` (reverse-engineered task/feature anatomy, data probes, single-block bottleneck map, and fidelity ladder).
2. Propose the requested number of complementary search directions — one per lineage.
3. Focus on ideas where **wireless physics and hardware affinity align**: use the discovered correlation, transform sparsity, complex algebra, or SNR regime structure of the features to replace the slow/memory-bound operators inside the block.
4. Suggested category tags include `representation`, `token_mixer`, `channel_mixer`, `normalization`, `complex`, `conditioning`, `residual` (or coin a clearer descriptive tag if needed). Optionally mark one bold restructuring `radical: true`.
5. Write `directions.json` and call `grove_done`.

## Deliverables
Write `directions.json` in your task directory.

## Deliverable Format Example
```json
{
  "directions": [
    {
      "id": "L1",
      "title": "Delay-domain sparse tap mixing",
      "category": "representation",
      "derivation_ids": ["D1"],
      "targets": {"bottleneck": "Softmax + Transpose", "error": "low-SNR noise overfitting"},
      "hypothesis": "Project frequency tokens via constant IDFT matrix into compact delay taps, mix there, and project back via constant DFT.",
      "predicted_effect": {"latency": "-35%", "acc": "better denoising at low SNR"},
      "radical": false
    }
  ]
}
```

## Never Do
- Never propose changing layer count, external data processing, loss, evaluation, or training recipe.
- Never ask questions; call `grove_done`.
