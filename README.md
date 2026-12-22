<p align="center">
  <img src="docs/assets/grove-banner.svg" alt="Grove — First-Principles Autonomous Research & Architecture Optimization Runtime" width="100%">
</p>

<p align="center">
  <a href="docs/spec/grove-v3.md"><img src="https://img.shields.io/badge/Spec-v3.2-0f766e?style=flat-square" alt="Spec v3.2"></a>
  <a href="pyproject.toml"><img src="https://img.shields.io/badge/Version-0.3.1-1d4ed8?style=flat-square" alt="Version 0.3.1"></a>
  <a href="pyproject.toml"><img src="https://img.shields.io/badge/Python-%E2%89%A53.11-3776ab?style=flat-square" alt="Python >= 3.11"></a>
  <a href="src/grove/mcp.py"><img src="https://img.shields.io/badge/MCP-2.x-059669?style=flat-square" alt="MCP 2.x"></a>
  <a href="#host-integration"><img src="https://img.shields.io/badge/Hosts-Claude%20Code%20%7C%20CAC%20%7C%20Codex%20%7C%20OpenCode-4f46e5?style=flat-square" alt="Supported Hosts"></a>
</p>

<p align="center">
  <strong>English</strong> · <a href="README.zh-CN.md">简体中文</a>
</p>

<p align="center">
  <a href="#key-capabilities">Capabilities</a> ·
  <a href="#quickstart">Quickstart</a> ·
  <a href="#built-in-methods">Built-in Methods</a> ·
  <a href="#unified-dataset-pool">Dataset Pool</a> ·
  <a href="#architecture">Architecture</a> ·
  <a href="#configuration">Configuration</a> ·
  <a href="#cli--mcp-reference">CLI &amp; MCP</a> ·
  <a href="#writing-a-custom-method">Custom Methods</a>
</p>

---

**Grove** is an autonomous research, code optimization, and Neural Architecture Search (NAS) runtime built for modern coding agents (**Claude Code**, **CAC**, **Codex CLI**, and **OpenCode**).

Built from first principles, Grove strictly decouples **search strategy** from **execution infrastructure**: optimization algorithms live as pure, deterministic Python state machines (`methods/<name>/`), while Grove provides the domain-neutral atomic runtime—isolated Git worktree sandboxes, dual-layer anti-tampering evaluation, streaming process supervision, deadlock-free GPU/port leases, a content-addressable research dataset pool, and a live read-only telemetry dashboard.

---

## Key Capabilities

- **Pure State-Machine Search Methods** — Every search paradigm implements `(state, event) -> (state', actions)` using only the Python standard library, [`grove.api`](src/grove/api.py), and a seeded `ctx.rng` for **100% deterministic replay**.
- **Host-Native Subagent Execution** — Runs directly inside your active coding-agent session via `/grove` with background subagents—no nested black-box CLI wrappers. Steer active runs anytime in plain language (`grove_note`) without interrupting running jobs.
- **Zero-Pollution Git Worktrees & Anti-Tampering** — Every candidate executes in an isolated `.grove/wt/<run>/<task>/` worktree and snapshots to private `refs/grove/<run>/<task>` Commit DAGs without touching your branch or staging area. Host `PreToolUse` hooks block `hidden_paths`, and Git blob verification restores tampered `protected_paths` before evaluation.
- **Interactive Calibration & Sandbox Rehearsal** — `/grove-prepare` empirically probes baseline runtime and measurement noise ($\sigma_0$), calibrates training fidelity and latency/accuracy targets with you, generates `research.md` + `grove.yml`, and rehearses end-to-end execution in a detached worktree via `grove setup-check`.
- **Schema-Driven Research Dataset Pool** — `run.dataset` + `ctx.collect` archive every candidate's source snapshot, root patch, metrics, and typed artifacts (e.g., `model.onnx`, profiling reports, training curves) into SHA-256 content-addressable storage (`blobs/sha256/`) + SQLite (`dataset.db`) + `index.jsonl` across runs and methods.
- **Process Supervision, GPU Leases & Telemetry UI** — OS process-group isolation with regex early-stop and OOM/NaN fail-fast streaming (`grove_watch`), deadlock-free GPU/port token pools, 4D telemetry (`wall`, `active`, `agent`, and `resource` seconds), and a zero-dependency SVG Web Dashboard exportable to a single offline `run-page.html`.

---

## Quickstart

### 1. Install

Requires **Python >= 3.11** and **Git >= 2.25** (Linux, macOS, or Windows).

```bash
pip install .          # Use `pip install -e .` if developing Grove itself
grove install          # Auto-detects host (claude | cac | codex | opencode)
grove doctor           # Verify Git worktrees, SQLite WAL, ports, and host hooks
```

### 2. Model & Architecture Optimization Workflow (Recommended)

Open **Claude Code** (or your target host) inside your Git repository:

1. **Calibrate baseline & contract** — Run `/grove-prepare` in chat. The onboarding agent inspects your repository, runs micro-probes to measure baseline runtime and noise floor, proposes training fidelity & latency targets for your confirmation, and writes `research.md`, `research_spec.json`, and `grove.yml`.
2. **Rehearse detached sandbox** — Verify worktree isolation, directory mounts, evaluator outputs, and dataset schema before spending GPU hours:
   ```bash
   grove setup-check
   ```
3. **Launch autonomous search** — Run `/grove` in chat (or ask `/grove Which method fits my task?`). Switch between any of the 6 built-in methods anytime by changing a single `method:` line in `grove.yml`.
4. **Monitor, inspect dataset & apply winner**:
   ```bash
   grove serve                                       # Open read-only live Web dashboard
   grove dataset stats                               # Inspect archived records & CAS blobs
   grove apply                                       # Preview unified diff of the winning candidate
   grove apply --in-place                            # Apply to working tree (or --branch feat/best)
   ```

### 3. Runnable Examples

Explore self-contained example projects under [`examples/`](examples/):

| Example | Method | What It Demonstrates |
|---|---|---|
| [`examples/evoresearch/`](examples/evoresearch/) | `evoresearch` | Concurrent hypothesis proposals, independent code review, and repeated measurements |
| [`examples/genesis-nas/`](examples/genesis-nas/) | `genesis_nas` | Modular decomposition (`architect` -> `builder`s -> `integrator`) and multi-fidelity Pareto search |
| [`examples/nas-agent/`](examples/nas-agent/) | `nas_agent` | Multi-agent differentiable architecture search with fail-fast probing and 2D Pareto frontier |
| [`examples/mcts/`](examples/mcts/) | `mcts` | Parallel UCT + Virtual Loss Monte Carlo Tree Search over non-convex code edits |
| [`examples/greedy/`](examples/greedy/) | `greedy` | Diversified parallel hill-climbing baseline |
| [`examples/number-guessing-git/`](examples/number-guessing-git/) | `greedy` | Multi-file Git worktree lineage with full per-node diffs in the Web dashboard |
| [`examples/number-guessing/`](examples/number-guessing/) | `evotrias` | Minimal single-file multi-lineage asynchronous evolution |

---

## Built-in Methods

All **6 built-in methods** are pure `grove.api` state machines and share the unified research contract (`research_spec.json`) and dataset pool (`run.dataset`):

| Method | Paradigm | Core Mechanism | Best For |
|---|---|---|---|
| **[`evoresearch`](methods/evoresearch/)** | Hypothesis-driven evolutionary research | Researcher selects parents & falsifiable hypotheses -> Worker implements -> Reviewer gates quality -> Trusted repeated measurements & evidence aggregation | Rigorous architecture research, ablations, noisy benchmarks, multi-objective comparisons |
| **[`genesis_nas`](methods/genesis_nas/)** | Modular decomposition & multi-fidelity NAS | Recursive module split & integration; parallel short-horizon screening from trunk, combinatorial re-testing, long-horizon promotion & 2D Pareto archive | Jointly evolving backbones, feature extractors, necks, and task heads |
| **[`nas_agent`](methods/nas_agent/)** | Hardware-aware multi-agent Pareto NAS | `architect` -> isolated `coder` -> streaming `probe` with auto-debug -> async GPU `train` + diff-attributed `reflector` memory -> 2D Pareto frontier | Latency / FLOPs / parameter-constrained neural architecture optimization |
| **[`mcts`](methods/mcts/)** | Parallel UCT Monte Carlo Tree Search | Dynamic `[0, 1]` reward normalization, closed-form UCT + **Virtual Loss** subtree dispersion, progressive widening, and ancestor backpropagation | Deep multi-step structural rewrites and non-convex search spaces prone to local optima |
| **[`evotrias`](methods/evotrias/)** | Multi-lineage asynchronous evolution | Directional exploration, Root Barrier, annealed UCB + cross-lineage elite migration (`p=0.1`), experience distillation, and stagnation meta-guidance | Long-horizon algorithm discovery and complex heuristic optimization |
| **[`greedy`](methods/greedy/)** | Parallel diversified hill climbing | Monotonic global-best anchoring (`max`/`min`), diversified slot perspectives, failure deduplication, and `implement -> evaluate -> debug` loop | Fast local structural tuning and controlled ablation baselines |

---

## Unified Dataset Pool

Configure `run.dataset` in `grove.yml` once to continuously accumulate structured experimental records across runs and methods—powering downstream **Performance Predictors**, **Zero-Cost NAS proxies**, and offline meta-analysis:

```text
<dataset_dir>/
├── dataset.json                 # Immutable dataset manifest & protocol fingerprint
├── dataset.db                   # SQLite WAL relational index for fast SQL filtering
├── index.jsonl                  # Append-only streaming JSONL manifest
├── blobs/sha256/<ab>/<sha256>   # Read-only Content-Addressable Storage (deduplicates ONNX/weights)
└── records/<record_id>/         # Per-candidate code snapshot, root.patch, metrics & artifact links
```

```bash
grove dataset stats              # Record counts, status breakdown, fidelity tiers & CAS deduplication
grove dataset verify             # Cryptographic SHA-256 verification of all indexed blobs & records
grove dataset sync               # Backfill or synchronize records from completed runs
```

---

## Architecture

```mermaid
flowchart TB
    subgraph Host["Coding-Agent Host (Claude Code / CAC / Codex / OpenCode)"]
        PREP["/grove-prepare<br/>Empirical probing · Noise calibration · grove.yml"]
        FG["/grove Controller<br/>Stateless loop: grove_prepare -> grove_start -> grove_next"]
        BG["Background Role Subagents<br/>Read order.md -> Edit / grove_watch -> grove_done"]
        WT["grove-waiter<br/>Blocking long-poll via grove_wait"]
        HOOK["PreToolUse Guard<br/>Worktree boundary & hidden_paths enforcement"]
    end

    subgraph Core["Grove Atomic Runtime (src/grove/) — Domain-Neutral"]
        MCP["MCP 2.x Server & CLI (1:1 Atomic Parity)"]
        ENG["RuntimeEngine<br/>Reconcile -> Deliver -> Launch"]
        GIT["WorkspaceManager & Guard<br/>Git Worktrees · refs/grove/* DAG · protected_paths"]
        SUP["ProcessSupervisor & ResourcePool<br/>Process groups · grove_watch · GPU/Port leases · 4D telemetry"]
        DATA["DatasetIngestor<br/>Schema validation · CAS blobs/sha256 · dataset.db"]
        WEB["Read-Only Web Dashboard & ChartKit<br/>5-tab UI · 13 collision-free SVG panel types · run-page.html"]
    end

    subgraph Methods["Pluggable Method State Machines (methods/&lt;name&gt;/)"]
        METH["Method.on_event(ctx, event) -> list[Action]<br/>Python stdlib + grove.api only"]
    end

    PREP --> MCP
    FG <--> MCP
    BG <--> MCP
    WT <--> MCP
    HOOK --> GIT
    MCP <--> ENG
    ENG <--> METH
    ENG <--> GIT
    ENG <--> SUP
    ENG <--> DATA
    ENG --> WEB
```

---

## Configuration

Minimal-to-production `grove.yml` reference:

```yaml
method: evoresearch                   # Built-in method name or path to custom method directory

run:
  max_parallel: 4                     # Max concurrent tasks (agent + script)
  seed: 2026                          # Deterministic seed driving ctx.rng
  resources:                          # Deadlock-free exclusive token & port pools
    gpu:
      tokens: ["0", "1"]
      env:
        CUDA_VISIBLE_DEVICES: "{token}"
    port:
      port_range: [29500, 29599]
      env:
        MASTER_PORT: "{token}"
  workspace:                          # Worktree sandbox & dual-layer anti-tampering
    mounts: ["data"]                  # Untracked/gitignored directories symlinked into worktrees
    protected_paths: ["scripts/eval.py", "research_spec.json"]
    hidden_paths: ["data/private_test"]
    python_editable_redirect: true    # Redirect editable installs to active worktree
  budget:
    walltime: 6h
    tasks: 120
  dataset:                            # Optional cross-run unified research dataset pool
    dir: datasets/arch_pool
    name: my_nas_pool
    code:
      mode: changed_and_patch
      include: ["src/**/*.py", "models/**/*.py"]
    schema:
      fields:
        primary_metric: { type: number, required: true }
        latency_us:     { type: number, required: false, min: 0 }
      artifacts:
        onnx_model:     { kind: file, target: artifacts/model.onnx, required: false, storage: cas }
        eval_report:    { kind: json, target: artifacts/result.json, required: false }

inputs:                               # Validated against the selected method's method.yml
  goal: "Reduce inference latency by 40% without degrading validation metric beyond noise floor"
```

---

## CLI & MCP Reference

### 9 Canonical MCP 2.x Tools (1:1 CLI Parity)

| MCP Tool | CLI Equivalent | Caller | Purpose |
|---|---|---|---|
| `grove_prepare` | `grove prepare [method]` | Host / User | List available methods & guidance, or compile method roles and inspect required inputs |
| `grove_start` | `grove start [run_id]` | Host / User | Create a confirmed run or resume an interrupted run; auto-starts the read-only Web UI |
| `grove_next` | `grove next [--run-id ID]` | Host `/grove` | Execute atomic `Reconcile -> Deliver -> Launch` step and emit next dispatches |
| `grove_done` | `grove done --run-id ID --task-id T --dispatch N` | Role Subagent | Validate deliverables, active jobs, and worktree snapshot before atomic task completion |
| `grove_wait` | `grove wait --run-id ID` | `grove-waiter` | Long-poll until any background script finishes or subagent delivers |
| `grove_watch` | `grove watch --run-id ID --task-id T -- <cmd>` | Role Subagent | Spawn or resume a managed process group with `--until-regex`, `--fail-regex`, and `--idle-timeout` |
| `grove_note` | `grove note --run-id ID "<text>"` | Host / User | Inject non-blocking natural-language steering into a live run |
| `grove_status` | `grove status [run_id]` | Any | Query progress, active leases, 4D telemetry, and winning `apply_command` |
| `grove_control` | `grove control --run-id ID --action stop` | User | Safely stop a run (`--jobs kill` terminates process groups; `--jobs wait` drains in-flight jobs) |

### Lifecycle, Sandbox & Dataset Commands

| Command | Purpose |
|---|---|
| `grove install [--host HOST] [--scope user\|project]` | Install `/grove` & `/grove-prepare` skills, `grove-waiter`, MCP entry, and `PreToolUse` hooks (`claude`, `cac`, `codex`, `opencode`) |
| `grove setup-check [--no-smoke] [-- <cmd>]` | Validate `grove.yml`, mounts, dataset schema, and rehearse execution inside a temporary detached Git worktree |
| `grove dataset {stats\|verify\|sync} [--dir PATH]` | Inspect statistics, verify SHA-256 integrity, or backfill records in the unified dataset pool |
| `grove serve [--host 127.0.0.1] [--port PORT]` | Launch the standalone multi-project read-only Web dashboard (`--mcp` runs stdio MCP server) |
| `grove apply [run_id] [task_id] [--in-place] [--branch B]` | Preview unified diff, apply winning code in-place, create a Git branch, or write `--patch-out` |
| `grove doctor [--json]` | Diagnose Python, Git worktrees, SQLite WAL, loopback ports, host installation, and method manifests |

---

## Host Integration

`grove install` non-destructively merges host configuration (creating `.bak` backups before edits) and registers generated runtime paths in `.git/info/exclude` so `git status` stays clean:

| Host (`--host`) | Default Scope | Installed Skills | Compiled Agents & Hooks |
|---|---|---|---|
| `claude` (Claude Code) | `user` (`~/.claude`) | `/grove`, `/grove-prepare` | `~/.claude/agents/grove-waiter.md`, project `.claude/agents/grove-<method>-<role>.md`, `PreToolUse` guard |
| `cac` (CAC) | `project` (`.cac`) | `/grove`, `/grove-prepare` | `.cac/agents/*`, `.mcp.json`, `PreToolUse` guard + automatic `grove_watch` injection |
| `codex` (Codex CLI) | `project` (`.codex`) | `/grove`, `/grove-prepare` | `.codex/agents/*`, `.codex/config.toml` (`[mcp_servers.grove]`) |
| `opencode` (OpenCode) | `project` (`.opencode`) | `/grove`, `/grove-prepare` | `.opencode/agents/*`, `opencode.json`, `.opencode/plugins/grove-guard.js` |

---

## Writing a Custom Method

Create a new search algorithm without touching Grove core—place a package under `<project>/methods/<name>/` or `methods/<name>/`:

```text
methods/my_method/
├── method.yml          # Metadata, typed input schema & ask prompts
├── flow.py             # Pure state machine subclassing grove.api.Method
└── agents/
    └── solver.md       # Host-neutral role prompt (YAML frontmatter + Markdown body)
```

```python
from grove.api import Action, ContextProtocol, Finish, Method, Started, Task, TaskDone

class MyMethod(Method):
    def on_event(self, ctx: ContextProtocol, event: object) -> list[Action]:
        if isinstance(event, Started):
            ctx.state["round"] = 0
            return [Task(kind="agent", name="edit", role="solver", workdir={"from": "HEAD"}, brief=ctx.inputs["goal"])]

        if isinstance(event, TaskDone) and event.task.name == "edit":
            return [Task(kind="script", name="eval", argv=list(ctx.inputs["evaluator"]), workdir={"from": f"task:{event.task.id}"})]

        if isinstance(event, TaskDone) and event.task.name == "eval":
            return [Finish("completed", summary=f"Score: {event.output_json.get('score')}", task_id=event.task.id)]
        return []
```

**Method Contract Rules**:
1. Import only the Python standard library and [`grove.api`](src/grove/api.py) (`grove.runtime` and `grove.plot` imports are forbidden and enforced by boundary tests).
2. Keep `on_event` pure—no disk I/O, subprocesses, wall-clock calls, or global `random` (always use `ctx.rng`).
3. Emit visualization panels matching [`docs/web/panel-contract.md`](docs/web/panel-contract.md) via `ctx.publish(...)` and dataset records via `collect_records(ctx, ...)`.

---

## Documentation & Verification

- **Core Specifications**: [Grove v3.2 Architecture Spec](docs/spec/grove-v3.md) · [Built-in Methods Spec](docs/spec/methods.md)
- **Web & Visualization**: [Web Dashboard Spec](docs/web/pages.md) · [13-Panel Data Contract](docs/web/panel-contract.md) · [ChartKit Visual Style](docs/web/chart-style.md)

Run the full test suite in an isolated `GROVE_HOME`:

```bash
GROVE_HOME=/tmp/grove-test python3 -m pytest -q
```
