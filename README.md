<p align="center">
  <img src="docs/assets/grove-banner.svg" alt="Grove — Autonomous Research & Architecture Optimization for Coding Agents" width="100%">
</p>

<p align="center">
  <a href="pyproject.toml"><img src="https://img.shields.io/badge/version-0.3.1-1d4ed8?style=flat-square" alt="Version 0.3.1"></a>
  <a href="pyproject.toml"><img src="https://img.shields.io/badge/python-%E2%89%A53.11-3776ab?style=flat-square" alt="Python >= 3.11"></a>
  <a href="docs/spec/grove-v3.md"><img src="https://img.shields.io/badge/MCP-2.x-059669?style=flat-square" alt="MCP 2.x"></a>
  <a href="docs/spec/grove-v3.md"><img src="https://img.shields.io/badge/hosts-Claude%20Code%20%7C%20Codex%20%7C%20OpenCode%20%7C%20CAC-4f46e5?style=flat-square" alt="Supported Hosts"></a>
</p>

<p align="center">
  <strong>English</strong> · <a href="README.zh-CN.md">简体中文</a>
</p>

**Grove** turns your coding agent (**Claude Code**, **Codex CLI**, **OpenCode**, or **CAC**) into an autonomous research, code optimization, and Neural Architecture Search (NAS) engine.

Give Grove a repository and an objective—such as cutting model latency by 50% without losing accuracy—and it orchestrates parallel background agents across isolated Git worktrees, runs trusted benchmarks, prunes bad branches early, and archives every evaluated candidate into a reusable dataset.

## Highlights

- ⚡ **Native to your coding agent** — Launch directly inside your chat session with `/grove-prepare` and `/grove`. Steer live runs anytime in plain English without stopping active jobs.
- 🧭 **6 pluggable search methods** — Switch between Evolutionary Research, Modular Multi-Fidelity NAS, Pareto NAS, MCTS, Multi-Lineage Evolution, and Hill Climbing by changing a single line in `grove.yml`.
- 🛡️ **Isolated Git worktrees & anti-tampering** — Every candidate runs in its own Git sandbox without touching your branch, while evaluation scripts and private test sets stay write-protected and hidden.
- 🎯 **Baseline calibration & fail-fast execution** — Probes baseline cost and noise before searching, schedules GPUs without deadlocks, and aborts diverging or OOM runs early.
- 🗄️ **Unified research dataset pool** — Automatically records code diffs, latency/accuracy metrics, ONNX graphs, and training curves into a deduplicated SQLite + CAS store for training performance predictors or zero-cost proxies.
- 📊 **Live Web dashboard** — Inspect lineage trees, 2D Pareto frontiers, and per-candidate diffs in real time, or export a single offline HTML report.

## Quickstart

Install Grove and connect it to your coding agent (requires **Python >= 3.11** and **Git >= 2.25**):

```bash
pip install .
grove install
```

Open **Claude Code** (or your configured coding agent) inside your target Git repository:

1. **`/grove-prepare`** — Interactive onboarding: probes baseline runtime and noise, aligns with you on training budget & latency targets, and generates `grove.yml`.
2. **`/grove`** — Starts autonomous search (optionally run `grove setup-check` first for a quick sandbox dry-run). Drop hints in chat anytime while it runs.

Monitor progress, inspect collected data, and apply the winning candidate:

```bash
grove serve              # Open the live read-only Web dashboard
grove dataset stats      # Summarize archived architectures, metrics & artifacts
grove apply --in-place   # Apply the best candidate (or use --branch feat/best)
```

## Built-in Methods

Switch search strategies anytime via `method: <name>` in `grove.yml`:

| Method | Approach | Best For |
|---|---|---|
| **[`evoresearch`](methods/evoresearch/)** | Hypothesis proposal -> implementation -> independent review -> repeated measurement | Rigorous architecture research & noisy benchmarks |
| **[`genesis_nas`](methods/genesis_nas/)** | Modular decomposition, parallel short-horizon screening & Pareto promotion | Co-designing backbones, necks, and task heads |
| **[`nas_agent`](methods/nas_agent/)** | Architect–coder–reflector loop with fail-fast probing & 2D Pareto frontier | Latency, FLOPs, or parameter-constrained NAS |
| **[`mcts`](methods/mcts/)** | Parallel UCT Monte Carlo Tree Search with virtual loss | Deep multi-step structural rewrites |
| **[`evotrias`](methods/evotrias/)** | Multi-lineage evolution with elite migration & experience distillation | Long-horizon algorithm & heuristic discovery |
| **[`greedy`](methods/greedy/)** | Parallel diversified hill climbing | Fast local tuning & ablation baselines |

## Minimal Configuration

`/grove-prepare` generates `grove.yml` automatically, or you can write one by hand:

```yaml
method: evoresearch

run:
  max_parallel: 4
  resources:
    gpu:
      tokens: ["0", "1"]
      env: { CUDA_VISIBLE_DEVICES: "{token}" }
  workspace:
    mounts: ["data"]
    protected_paths: ["scripts/eval.py"]
  dataset:
    dir: datasets/nas_pool

inputs:
  goal: "Cut inference latency by 40% while keeping validation accuracy within baseline noise"
```

## Examples & Documentation

- **Runnable Examples** — Browse [`examples/`](examples/) for self-contained demos across [`evoresearch`](examples/evoresearch/), [`genesis-nas`](examples/genesis-nas/), [`nas-agent`](examples/nas-agent/), [`mcts`](examples/mcts/), [`greedy`](examples/greedy/), and [`number-guessing-git`](examples/number-guessing-git/).
- **Architecture & Custom Method SDK** — [Grove v3.2 Specification](docs/spec/grove-v3.md) (CLI/MCP reference, Git worktree isolation, dataset schema, and writing custom `grove.api.Method` plugins).
- **Search Methods Reference** — [Built-in Methods Guide](docs/spec/methods.md).
- **Dashboard & Visualization** — [Web UI Guide](docs/web/pages.md) · [Panel Data Contract](docs/web/panel-contract.md).
