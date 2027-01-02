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
- 🧭 **Pluggable search strategies** — Strictly decouples search logic from execution primitives; swap built-in or custom state-machine methods with a single line in `grove.yml`.
- 🛡️ **Isolated Git worktrees & anti-tampering** — Every candidate runs in its own Git sandbox without touching your branch, while evaluation scripts and private test sets stay write-protected and hidden.
- 🎯 **Baseline calibration & fail-fast execution** — Probes baseline cost and noise before searching, schedules GPUs without deadlocks, and aborts diverging or OOM runs early.
- 🗄️ **Unified research dataset pool** — Automatically records code diffs, latency/accuracy metrics, ONNX graphs, and training curves into a deduplicated SQLite + CAS store for training performance predictors or zero-cost proxies.
- 📊 **Live Web dashboard** — Every project and run on one home page (progress in the method's own units, the best-so-far trend, the best against the baseline); click any candidate for its own page with metrics against the baseline and target, live job progress, logs, agent transcripts and diffs; or export a single offline HTML report.

## Quickstart

Install Grove and connect it to your coding agent (requires **Python >= 3.11** and **Git >= 2.25**):

```bash
pip install .
grove install
```

**For Codex**, explicitly select the host after `pip install .`. Choose one scope.

```bash
grove install --host codex
grove install --host codex --scope project --project-dir <project>
```

The first command installs once in `CODEX_HOME` (default `~/.codex`). The second configures one project
and accepts `--method greedy` to preload roles. Reopen Codex in the trusted project, review Grove's
three commands in `/hooks`, and check `grove` in `/mcp`. Use `$grove-prepare` to calibrate a baseline
and `$grove` to choose or resume a method. Run `grove doctor` to verify the files. Codex has separate
installation and role records. A project still has one active run across all hosts.

Open **Claude Code** (or your configured coding agent) inside your target Git repository:

1. **`/grove-prepare`** — Interactive onboarding: probes baseline runtime and noise, aligns with you on training budget & latency targets, and generates `grove.yml`.
2. **`/grove`** — Starts autonomous search (optionally run `grove setup-check` first for a quick sandbox dry-run). Drop hints in chat anytime while it runs.

Monitor progress, inspect collected data, and apply the winning candidate:

```bash
grove serve              # Open the live read-only Web dashboard
grove dataset stats      # Summarize archived architectures, metrics & artifacts
grove apply --in-place   # Apply the best candidate (or use --branch feat/best)
```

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

## Documentation

- [Quest](methods/quest/README.md) searches for algorithms from first principles across white-box, grey-box, black-box, and cross-paradigm synthesis with async background training. Try the [synthetic example](examples/quest-synthetic/).
- [Latency optimization](methods/latency_opt/README.md) lets agents explore any implementation while holding baseline quality fixed. Try the [NumPy example](examples/latency-opt/).
- [Surrogate search](methods/surrogate/README.md) lets divergent agents build any fast predictor for a slow simulator, scored by global and per-case ranking consistency. Try the [scheduler example](examples/surrogate-synthetic/).
- **Runnable Examples** — Self-contained demo projects in [`examples/`](examples/).
- **Architecture & Custom Method SDK** — [Grove v3.2 Specification](docs/spec/grove-v3.md).
- **Method Design Principles** — [Minimal Scripts, Agent Autonomy & Agent-Loop Construction](docs/spec/method-design-principles.md).
- **Search Methods Guide** — [Built-in Methods](docs/spec/methods.md) ([`methods/`](methods/)).
- **Web Dashboard & Visualization** — [Web UI Guide](docs/web/pages.md) · [Panel Data Contract](docs/web/panel-contract.md).
