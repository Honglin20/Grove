# BlockFit (`methods/blockfit`)

**BlockFit** is a zero-prior, high-agency Spec v3.2 Grove harness for **wireless-communication block architecture invention**. You specify **which block class** to optimize (`block_target`), **your target improvement** (`acc_gain`, `latency_reduction`, `min_novelty`), and where your target-chip profiling skill lives in `research.md`, and BlockFit handles the rest autonomously.

## Core Design Philosophy: Codebase-Excavated Business Logic + Business-Grounded Novelty

1. **Zero Canned Priors — Excavating Business Context & Communication Principles from Code**
   - Wireless tasks vary enormously (estimation, detection, decoding, CSI compression, beamforming/tracking, RF/DPD linearization, sensing/ISAC, positioning, link adaptation, scheduling, etc.). BlockFit ships **zero hardcoded textbook recipes**.
   - `surveyor` wraps the untouched repository, discovers evaluation metrics/epochs, implements **purely diagnostic sub-component isolation probes** (never substitute architectures) to calibrate multi-fidelity rank correlation and on-chip sub-component wall-clock share.
   - `domain_analyst` inspects the full data-processing pipeline, feature construction, `stem`, target block, `head`, loss, evaluation code, and live tensors (raw batches + block-entry hooks) to summarize the **real business context (`business_context`)**, trace **data-processing clues to underlying communication principles**, and verify derivations with runnable numerical probes.

2. **Hardware- & Accelerator-Agnostic (NPU / GPU / XPU / MLU / DSP / ASIC)**
   - **Training accelerators**: BlockFit is never locked to CUDA GPUs. Scripts auto-detect `BLOCKFIT_DEVICE` / Ascend NPU (`torch_npu`) / MLU (`torch_mlu`) / MUSA (`torch_musa`) / Intel XPU / CUDA / MPS / CPU, seed and synchronize the active backend properly, and request configurable Grove resource pools via `train_resources` (e.g. `{"npu": 1}`, `{"gpu": 1}`, or `{}`) and `train_slots`.
   - **Target deployment chip**: Layer count, outer modules, data pipeline, loss, evaluation, and training recipe stay frozen. BlockFit captures the real input entering the first block instance via forward hook, exports **only that block** (`block.onnx` + `block_input.pt`), and measures only the modified block's latency and operator timeline on your target NPU/DSP/ASIC/GPU via your profiling skill (`profiler` role) or `latency_cmd` (with optional `latency_resources`).

3. **Business-Grounded Novelty Gate & Full-Data Hard Acceptance**
   - Before spending accelerator training budget, `reviewer` and `_gate` enforce **code-vs-claim fidelity (`physics_ok`), genuine grounding in the excavated business context (`business_fit`), and architectural novelty (`novelty >= min_novelty`, default `3/5`)** — rejecting domain-agnostic generic CV/NLP/LLM swaps and feeding actionable critique back to the lineage.
   - Final acceptance requires **both** passing the business-grounded novelty gate **and** beating the strongest baseline on the **full original dataset (2 seeds, FP32)** by `acc_gain` while meeting `latency <= L_target`. The run never stops before acceptance (do **not** set `run.budget` in `grove.yml`).

## Web Dashboard Visualization Suite (`panels.py`)

- **Overview (`place: "overview"`)**: Pinned KPI strip (`blockfit-stats`), Stage-0 + multi-lineage async topology canvas (`blockfit-graph` with `parent` / `ref` / `merge` edges), side-by-side **Single-Block Latency Pursuit Trajectory** (`blockfit-latency-progress` vs `L_base` & `L_target`) and **Acceptance Distance $d$ Convergence** (`blockfit-progress`), active highest-rung Pareto front (`scatter` with 3-rung `views` switcher), and code-excavated business & domain brief (`blockfit-brief`).
- **Charts (`place: "charts"`)**: Independent multi-fidelity Pareto fronts (`Full 2-seed`, `Rung 2`, `Rung 1`), **Single-Block Operator Latency Breakdown** (`blockfit-op-breakdown` grouped bars + `候选×算子热力图` heatmap view), **Parent → Child Latency Steps** (`blockfit-latency-stems`), **Fastest Viable Blocks Leaderboard** (`blockfit-fastest-bars`), and **Per-Regime Physical Condition Comparison** (`blockfit-regime-grouped`).
- **Tables & Node Drawer (`place: "tables"`, `publish_node`)**: Full 3-rung candidate & intra-lineage async tables (`row_nodes` click-through, novelty & business-fit columns) plus per-candidate operator bar chart (`node-ops`) and mechanism/bottleneck summary (`node-summary`).
