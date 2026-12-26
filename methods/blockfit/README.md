# BlockFit (`methods/blockfit`)

**BlockFit** is a lightweight, high-agency Spec v3.2 Grove harness for **wireless-communication block architecture optimization**. You specify **which block class** to optimize (`block_target`) and **your target improvement** (`acc_gain`, `latency_reduction`, plus where your hardware profiling skill lives in `research.md`), and BlockFit handles the rest autonomously.

## Core Design Philosophy: Lightweight Guidance + Key Guardrails

1. **Zero Boilerplate from the User — Autonomous Task, Feature & Physics Discovery**
   - You do **not** need to write system equations, explain feature channels, define operating-condition bins, or tune low-fidelity data fractions/epochs.
   - `surveyor` inspects the repository to discover evaluation metrics, full-training entry points, and epochs, and measures steady-state step throughput to **automatically estimate full training duration and partition the multi-fidelity ladder** (`rung1`, `rung2`, full).
   - `domain_analyst` digs into the dataset, preprocessing, model code, and live tensors (both raw batches and tensors captured at the block input) across **6 guiding research lenses** (task background, per-axis/per-feature physical meaning, local correlation, transform-domain sparsity, complex algebra, and operating regimes), while `train.py` automatically slices physical power/coherence regimes whenever no explicit condition breakdown exists.

2. **Single-Block Scope & Single-Block Latency (Everything Outside Fixed)**
   - Layer count, outer modules, data pipeline, loss, evaluation, and training recipe (except a fair `{0.5, 1.0, 2.0}` LR sweep at `rung2` applied equally to baseline and candidates) stay frozen.
   - BlockFit captures the real input entering the first block instance via forward hook, exports **only that block** to static FP32 ONNX, and measures only the modified block's latency and operator timeline via your profiling skill (`profiler` role) or optional `latency_cmd`.

3. **Key-Checkpoint Verification Only (No Bureaucratic Schema Nitpicking)**
   - Agent workflows (`domain_analyst`, `hw_analyst`, `planner`, `architect`, `reviewer`, `campaign_lead`) are guided by an injected English **Objective Charter** and live **Current Situation** (latency tier `A..D`, distance-to-acceptance $d$, parent bottlenecks) without rigid JSON-enum or format retry loops.
   - Hard script checks focus strictly on what matters: scope & external fingerprint lock (`cand_check.py`), FP32 numerical stability, measured single-block latency, and **final acceptance on the full original dataset (2 seeds)** beating baseline by `acc_gain` and meeting `latency <= L_target`. The run never stops before acceptance (do **not** set `run.budget` in `grove.yml`).

## Web Dashboard Visualization Suite (`panels.py`)

- **Overview (`place: "overview"`)**: Pinned KPI strip (`blockfit-stats`), Stage-0 + multi-lineage async topology canvas (`blockfit-graph` with `parent` / `ref` / `merge` edges), side-by-side **Single-Block Latency Pursuit Trajectory** (`blockfit-latency-progress` vs `L_base` & `L_target`) and **Acceptance Distance $d$ Convergence** (`blockfit-progress`), active highest-rung Pareto front (`scatter` with 3-rung `views` switcher), and autonomous domain brief (`blockfit-brief`).
- **Charts (`place: "charts"`)**: Independent multi-fidelity Pareto fronts (`Full 2-seed`, `Rung 2`, `Rung 1`), **Single-Block Operator Latency Breakdown** (`blockfit-op-breakdown` grouped bars + `候选×算子热力图` heatmap view), **Parent → Child Latency Steps** (`blockfit-latency-stems`), **Fastest Viable Blocks Leaderboard** (`blockfit-fastest-bars`), and **Per-Regime Physical Condition Comparison** (`blockfit-regime-grouped`).
- **Tables & Node Drawer (`place: "tables"`, `publish_node`)**: Full 3-rung candidate & intra-lineage async tables (`row_nodes` click-through) plus per-candidate operator bar chart (`node-ops`) and mechanism/bottleneck summary (`node-summary`).
