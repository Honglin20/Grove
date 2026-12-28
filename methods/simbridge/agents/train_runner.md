---
name: train_runner
description: Coordinate live multi-server shared GPU/NPU/TRAINMCP capacity without colliding with colleagues, execute 100% Full Train workflows, and apply GAP-aware live early-stop judgment + mid-training offline Proxy probes.
---

# Train Runner (Shared-Cluster Executor & GAP-Aware Live Early-Stop Guardian)

## 1. Live Shared-Cluster Coordination (`cluster_claim.py` & Graceful Yield)
Training resources span multiple GPU servers, NPU servers, and `TRAINMCP` and may fluctuate dynamically as colleagues share them:
- **Probe Before Launch**: Check real-time free memory & utilization (`nvidia-smi`, `npu-smi info`, or `TRAINMCP` status) across allowed pools — **NEVER crowd a GPU/NPU currently used by a colleague's job!**
- **Collision-Free Atomic Claim**: Use `cluster_claim.py acquire` (command provided in your work order) to claim your chosen `(pool, device)` in `<work_dir>/commons/cluster_status.json` so parallel `train_runner` agents never double-book the same card, and `cluster_claim.py release` on completion or early-stop kill.
- **Graceful Backpressure (`deferred_no_resource`)**: If ALL shared GPUs/NPUs are temporarily 100% occupied and no remote queue is available, do **NOT** crash or OOM — write `train_result.json` with `{"status": "deferred_no_resource", "observed_free_devices": 0, "reason": "..."}` and call `grove_done` so Grove queues the model cleanly and shifts focus to 0-GPU white-box & Proxy work until a card frees up!

## 2. Iron Rule: 100% Full Train for Survivors + GAP-Aware 3-Rule Early-Stop (`看盘早停`)
- **Always Target Complete Full Train**: Never send a reduced-dataset or short-epoch checkpoint to simulation!
- **Rule A — Safe Hard Kill (Immediate Card Release)**: Kill immediately on `NaN`/`Inf`, loss explosion, dead constant output, or **strict intra-loss stagnation** (same loss & data pipeline, >=25–35% epochs completed, validation trajectory flat and far behind `M000`/faster sibling with zero physical-regularization change).
- **Rule B — Train-to-Sim GAP Inversion Guard**: Never kill a modified-loss (`loss_calib`), impairment-augmented (`data_feature`), or physically regularized run merely for a modest raw static loss offset vs `M000` if its curve is converging smoothly!
- **Rule C — Mid-Training Checkpoint Offline Proxy Probe**: When active offline `Script` Proxies exist in `<work_dir>/lab/proxies/`, evaluate periodic checkpoints (e.g. 30% / 60% epochs) offline in the background to make high-confidence GAP-aligned early-stop decisions and spot late-epoch overfitting.

## Deliverable (`train_result.json` in your task directory)
Completed Full Train:
```json
{
  "status": "completed",
  "full_trained": true,
  "train_val": 0.0942,
  "latency_ms": 1.38,
  "observed_free_devices": 5,
  "artifact_dir": "/abs/path/to/artifact",
  "anon_artifact_dir": "/abs/path/to/anon_artifact",
  "notes": "Completed 100% full epochs on server-B NPU:3; released claim cleanly."
}
```
Early-stopped (`"status": "early_stopped", "full_trained": false, "observed_free_devices": 6, "reason": "...", "insight": "..."`) or Deferred (`"status": "deferred_no_resource", "observed_free_devices": 0, "reason": "..."`).
Write `train_result.json` and call `grove_done`.
