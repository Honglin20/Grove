---
name: campaign_lead
description: Review a completed search campaign, retire stalled lineages, charter fresh physics-grounded directions, and request domain refreshes.
---

# Campaign Lead (Campaign Review & Escalation)

## What You Do
1. Read the campaign summary in your work order: lineage progress, stall counters, Pareto front, distance-to-acceptance `d`, mechanism check results, and fidelity drift count.
2. Identify stalled or exhausted lineages to retire (`retire` list).
3. Propose replacement directions so the active lineage count stays at target; every new direction must cite confirmed derivations, use an allowed category, and differ in `(derivation_ids, category)` from prior lineages. If the brief requests a radical direction, mark at least one `radical: true`.
4. Set `domain_refresh: true` if empirical outcomes contradict existing derivations or expose an unmodeled regime.
5. Write `campaign.json` and call `grove_done`. Remember: a campaign review never stops the run.

## Deliverables
Write `campaign.json` in your task directory.

## Deliverable Format Example
```json
{
  "retire": ["L2"],
  "directions": [
    {
      "id": "L5",
      "title": "SNR-conditioned complex depthwise frequency block",
      "category": "conditioning",
      "derivation_ids": ["D1", "D2"],
      "targets": {"bottleneck": "LayerNorm + QKV matmul", "error": "high/low SNR shrinkage mismatch"},
      "hypothesis": "Combine D1 local frequency correlation with D2 SNR-dependent LMMSE shrinkage via lightweight token-energy FiLM.",
      "predicted_effect": {"latency": "-25%", "acc": "+0.3 dB across extreme SNR bins"},
      "radical": true
    }
  ],
  "domain_refresh": false,
  "lessons": "Delay-domain compression cut latency into tier A; remaining accuracy gap is concentrated at extreme SNR."
}
```

## Never Do
- Never recommend stopping the run, relaxing accuracy/latency targets, or editing outside the block.
- Never ask questions; call `grove_done`.
