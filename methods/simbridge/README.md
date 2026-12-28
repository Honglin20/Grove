# SimBridge (`methods/simbridge`)

**SimBridge** is an open-ended, result-oriented Spec v3.2 Grove method for **cold-start (`N = 0` pre-existing models) Train-to-Sim GAP root-cause discovery, universal offline Proxy construction (`Script` or `LLM Diagnostic Skill`), and high-concurrency 7-Island Heterogeneous Paradigm Tree-Search** across a **Training / Algorithm Repository** (`project_dir`) and a local or Skill/MCP-backed multi-scenario **Simulation Pipeline** (`sim_dir`, `sim_cmd`, or external simulation skills such as `dl-sim`).

## Key Capabilities

1. **7 Default-Enabled Heterogeneous Paradigm Islands + Speculative Elastic Tree Expansion**
   - **`block_fit` (岛1 · 单Block硬件与时延亲和岛)**: locks outer layers, data, and recipe; targets single-block structural surgery and latency drops (`latency_reduction` or `latency_cap_ratio`).
   - **`arch_nas` (岛2 · 整网架构×时延 Pareto NAS 岛)**: macro topology, multi-scale coupling, and gain-vs-latency Pareto frontier search.
   - **`data_feature` (岛3 · 特征物理表征与数据工程岛)**: delay-Doppler/subband input representations, normalization, resampling, and realistic impairment augmentation.
   - **`unconstrained` (岛4 · 无限制极限冲增益天花板岛)**: unconstrained joint search across features, architecture, and training with **speculative branching on in-flight tree nodes** so abundant GPU/NPU clusters never stall waiting for a single parent run.
   - **`whitebox_algo` (岛5 · 免训练纯白盒物理算法岛)**: zero neural training (`needs_train = False`), packaging pure analytical signal-processing algorithms behind the unified prediction bundle interface (`bundle_export/` or `export_bundle.py`).
   - **`loss_calib` (岛6 · 零推理增量物理 Loss 与校准岛)**: zero inference structural overhead; evolves differentiable physical surrogate losses, quantization/aging-aware training, and LLR temperature calibration.
   - **`graybox_hybrid` (岛7 · 灰盒物理展开与跨岛组合岛)**: combines white-box physical priors with neural residuals/calibration, with voluntary read-only access to completed cross-island snapshots in `<work_dir>/commons/bundles/` (supports `"skip_train": true`).

2. **Skill / MCP Native Execution, Researcher-Style Mid-Train Early-Stop & 2-Stage Simulation Funnel**
   - **One-Time Node-Reported Latency (`mfu-bottlenect` / `proposal.json`)**: `architect` measures `latency_ms` once during design and reports it in `proposal.json`; `cand_check.py` skips redundant re-measurements automatically and badges `1.15ms(-52%)` directly on the node card.
   - **Full-Train Iron Gate + Live Mid-Run Early-Stop (`train_runner`)**: every neural model entering simulation MUST complete the **full training workflow (`full_trained == True`)**. With `agentic_train: true` (or `TRAINMCP` / remote GPU·NPU notes in `execution_notes`), `train_runner` dispatches full training on local/remote/MCP accelerators, monitors live loss/metric curves, and **early-stops (`kill`s) diverging or hopeless runs mid-training** (`stage = "early_stopped"`) to free GPUs/NPUs immediately.
   - **2-Stage Simulation (`Sentinel Case` → `Full All-Cases Run`)**: supports local `sim_fast_cmd`/`sim_cmd` or external skills (`dl-sim`). Stage 1 screens candidates on 1–2 high-variance bottleneck sentinel cases (`fast_sim_stopped` on sharp regressions); Stage 2 runs all scenarios/cases and tracks **all-cases non-regression (`all_non_regressing`)** against `M000` plus total gain vs `M000` and `WB_BASE`.

3. **Shared Evolvable Multi-Block Domain Knowledge (`domain_bg`) & Cross-Run Baseline Reuse (`.grove/simbridge_cache/`)**
   - **`domain_analyst` (`domain_bg` node)**: builds and iteratively refines `<work_dir>/commons/domain_background.md` (`v1 -> v2 -> ...`) across all model blocks, physical channel mechanisms, and latency bottlenecks, surfaced prominently as a clickable deliverable on the `domain_bg` node.
   - **Zero-Wait Baseline Cache**: `M000` (metrics, per-case simulation gains, latency, and exported bundle), `WB_BASE`, and `domain_background.md` are cached under `<project_dir>/.grove/simbridge_cache/` (`reuse_baseline: true`), so subsequent runs reuse dual baselines in 0 seconds without re-training or re-simulating `M000`.

4. **Executive Overviews, Smooth Frontier-Only Pareto Chart & Zero-Spaghetti Process Flowchart**
   - **Overview Panels**: `simbridge-islands-overview` (per-island progress, best gain vs `M000`/`WB_BASE`, latency drop %, all-cases pass status, core change tag) and `simbridge-sim-tiers-overview` (`M000` & `WB_BASE` baselines, L0 full-train/early-stop, L1 sentinel fast-sim, L2 full-sim, plus Latency-Compliant / White-Box / Unconstrained champions).
   - **Smooth Direct-Line Pareto Frontier (`simbridge-pareto-front`)**: connects non-dominated `(latency_ms, sim_gain)` points with smooth direct line segments (`draw: "line"`), rendering dominated points as quiet unlabeled rings and labeling **only** Pareto frontier points with `Mxxx · <delta_vs_base>` (concise change vs baseline).
   - **Clean Zero-Cross-Lane Process Canvas (`simbridge-graph`)**: anti-boilerplate node summaries (`state.clean_change_tag` strips `"复现 W0003"` / `"基于 M001"` noise) + strictly intra-lane edges for crystal-clear tree topologies across all 7 islands.
