# Grove v0.3.1 (Spec 3.1) — Master Architecture Blueprint & Engineering Plan

**Status**: Frozen at CP0 (2026-12-11)
**Package / Spec Version**: `grove` `0.3.1` / Spec `3.1`
**Authoritative Upstream References**: [`docs/spec/grove-v3.md`](../spec/grove-v3.md), [`docs/spec/methods.md`](../spec/methods.md), [`docs/web/README.md`](../web/README.md), [`docs/web/pages.md`](../web/pages.md), [`docs/web/chart-style.md`](../web/chart-style.md), [`docs/web/panel-contract.md`](../web/panel-contract.md), [`docs/research/2026-12-10-references.md`](../research/2026-12-10-references.md)

---

## 1. Product-Grade Vision & First-Principles Mandate

Grove is a **production-grade, first-principles research and deep-learning auto-optimization platform** — NEVER a toy wrapper, prototype script, or algorithm-coupled framework.

Every subsystem obeys five non-negotiable invariants:

1. **100% Native Main-Session Host Loop**: Grove NEVER shells out to black-box `claude -p` inside the runtime. The foreground host session drives `/grove` via a minimal stateless loop over `grove_next(run_id)`, spawning native background subagents (`dispatch`) and at most one singleton `grove-waiter`, with seamless cross-host adaptation across Claude Code (`.claude`), CAC (`.cac`), Codex CLI (`.codex`), and OpenCode (`.opencode`).
2. **First-Principles OS/Scheduling Atomicity (Zero Domain Leakage)**: The Grove base (`src/grove/`) implements *only* domain-agnostic systems primitives:
   - ACID SQLite WAL state transactions (`BEGIN IMMEDIATE`) with single-copy `runs.state_json` overwrite (10,000+ iteration scale without DB bloat);
   - Work-order generation (`order.md`), claiming, dispatch tracking, and instant `grove_done` verification;
   - Cross-platform detached process-group supervision (`setsid`/`killpg` + `/proc/<pid>/stat` start-time identity check on POSIX; process group + creation-time check + task-tree termination on Windows);
   - Byte-cursor streaming long-poll monitoring (`grove_watch` / `grove_wait`) with 4-layer zero-human-intervention anti-drop guarantees;
   - Deadlock-free lexicographical multi-token resource leasing & dynamic free TCP port probing;
   - Zero-intrusion Git Worktree snapshotting (`GIT_INDEX_FILE` dirty root capture, `refs/grove/<run_id>/*` permanent Commit DAG, read-only `mounts`, PEP 660 editable import redirection, eager worktree disk pruning) and dual-layer physical anti-cheating guards (`PreToolUse` + pre-evaluation Git blob-hash verification/restoration);
   - Detached read-only Web dashboard & Python-native zero-JS-library SVG ChartKit (`13` closed panel types).
3. **Complete Method Autonomy**: Every search or optimization paradigm lives exclusively in a self-contained plugin package `methods/<name>/` (`method.yml`, `flow.py`, optional algorithm helper modules, `agents/*.md`, optional `scripts/`). Methods import **only** Python standard library modules and `grove.api`. Adding or replacing an optimization algorithm requires **zero** edits to `src/grove/`.
4. **Pure Synchronous Event-Driven State Machine**:
   $$(\text{ctx.state},\ \text{event}) \longrightarrow (\text{ctx.state}',\ \text{list}[\text{Task} \mid \text{Finish} \mid \text{Attention}])$$
   `flow.py` performs zero external I/O, spawns zero subprocesses, makes zero network calls, and uses `ctx.rng` (deterministically seeded by `(run_seed, event_seq)`) for 100% idempotent crash replay.
5. **Zero-Intrusion & Full Scientific Reproducibility**: Host repository `HEAD`, `.git/index`, `refs/heads/*`, and `.gitignore` remain untouched (Grove uses `.git/info/exclude` and private `refs/grove/<run_id>/*`). Every run records comparable 4D academic telemetry (`wall_seconds`, union-interval `active_seconds`, `agent_seconds`, and generic `resource_seconds: dict[str, float]`).

---

## 2. SOLID Engineering Standards, Strict Typing & TDD Discipline

### 2.1 Software Architecture & SOLID Principles
- **Single Responsibility (SRP)**: Each module in `src/grove/runtime/` owns one orthogonal systems concern (`store.py` persistence, `loader.py` method discovery/schema validation, `run.py` Reconcile-Deliver-Launch transaction coordinator, `schedule.py` dispatch & waiter leases, `jobs*.py`/`jobrun.py` detached OS supervision, `watch.py` byte-cursor blocking monitor, `resources.py` token/port pools, `budget.py` union-interval 4D accounting, `workspace.py` Git worktree/DAG, `guard.py` dual-layer anti-cheating).
- **Open/Closed (OCP)**: Adding a 6th or 20th optimization method or adding a new host adapter extends `Method` (`grove.api`) or `HostAdapter` (`grove.host.base`) without modifying existing runtime or host logic.
- **Liskov Substitution (LSP) & Interface Segregation (ISP)**: Subsystem boundaries are defined via narrow `@runtime_checkable` `Protocol` interfaces (`TaskQueryProtocol`, `CommitQueryProtocol`, `ContextProtocol` in `grove.api`; `ProcessSupervisorProtocol`, `ResourcePoolProtocol`, `BudgetTrackerProtocol`, `WorkspaceManagerProtocol`, `GuardProtocol`, `PanelValidatorProtocol`, `WebExporterProtocol` in `grove.runtime._contracts`).
- **Dependency Inversion (DIP)**: High-level transaction orchestration (`run.py`) depends on frozen contracts (`_contracts.py`, `api.py`, `spec.py`), never on concrete host or OS internals.

### 2.2 Strict Typing, Validation & Failure Containment
- Python `>=3.11` (runtime target `3.12.16`), `from __future__ import annotations`, PEP 561 `py.typed`, complete type annotations on all public and internal functions/dataclasses.
- Frozen, `slots=True` value dataclasses with defensive copying / immutable containers (`tuple`, `MappingProxyType`) for public SDK records (`Task`, `Finish`, `Attention`, `TaskView`, `CommitInfo`, `TaskDone`, `TaskFailed`, `TaskError`, `Note`, `Resumed`) so method state machines cannot accidentally mutate shared descriptors after construction.
- Fail-fast validation at API boundaries (`Task`, `WatchSpec`, `WorkdirSpec`, `method.yml`, `grove.yml`), paired with **graceful non-fatal containment** on UI rendering (`ctx.publish(panels)` validates panel-by-panel, drops malformed panels with `PanelValidationIssue` warnings, and **never** aborts an active research run).
- **MCP 2.x Standard**: Use `from mcp.server.mcpserver import MCPServer` (installed `mcp 2.3.0`), NEVER deprecated v1 `FastMCP`.

### 2.3 Mandatory Red-Green-Refactor TDD Rules
1. Every worker in every wave writes failing unit/contract/edge-case tests **first** (`Red`), verifies they fail for the right reason, implements the minimal clean production logic (`Green`), and refactors while keeping the full suite 100% green (`Refactor`).
2. Tests must assert concrete behavioral invariants, boundary failures, concurrency races, and filesystem/SQLite/Git side effects — tautological or mock-only smoke tests are rejected at code review.
3. Zero placeholders: `NotImplementedError`, `TODO`, `FIXME`, `pass` stubs, fake `time.sleep` simulations, or synthetic hardcoded benchmark scores are strictly forbidden in deliverables.

### 2.4 AST-Enforced Domain Isolation Rules (`tests/test_architecture_boundaries.py`)
Static AST scanning enforces strict first-principles separation across **all** `src/grove/**/*.py` (`src/grove/{runtime,host,plot,web}` and top-level `src/grove/*.py`):
1. **Zero Method Imports**: No file under `src/grove/` may import `methods` or `methods.*` statically (`import`/`from`) or dynamically (`importlib.import_module` / `__import__` via string constants, f-strings `JoinedStr`, `+` `BinOp`, `%` formatting, or `.format(...)`). `runtime/loader.py` discovers method packages dynamically from filesystem paths configured in `grove.yml` via `importlib.util.spec_from_file_location` without hardcoding any method name.
2. **Zero Hardcoded Method / Framework Names** across all of `src/grove/` (identifiers, keyword args, string literals, f-strings, docstrings, and comments):
   - Forbidden tokens: `evotrias`, `prof_opt`, `profopt`, `nas_agent`, `nasagent`, `mcts`, `greedy`, `fast_evolve`, `fastevolve`, `llmatic`, `rz_nas`, `nader`.
3. **Zero ML / Optimization / Hardware Domain Vocabulary**:
   - Forbidden across **all** `src/grove/` (`runtime`, `host`, `plot`, `web`, and top-level `cli.py`, `api.py`, `spec.py`, `mcp.py`, `doctor.py`, `__init__.py`, `__main__.py`): `fitness`, `epoch`, `epochs`, `train_loss`, `val_loss`, `val_acc`, `learning_rate`, `zero_cost`, `makespan`, `pytorch`, `torchrun`, `cuda`, `nccl`, `nvidia`, `population`, `crossover`, `mutation`, `backprop`, `backpropagation`, `ucb1`, `uct`, `hill_climb`, `resnet`, `cifar`, `imagenet`.
   - Additionally forbidden in `src/grove/{runtime,host}` **and** top-level `src/grove/{mcp,doctor}.py` (where even generic chart types like `lineage` or hardware pool names like `gpu` do not belong): `gpu`, `gpus`, `tpu`, `npu`, `lineage`, `pareto`, `hyperparameter`, `neural`, `chromosome`, `elite`, `offspring`.

---

## 3. CP0 -> CP5 Workflow, File-Ownership Isolation & Fresh-Reviewer Rule

### 3.1 Iron Rule: Fresh Independent Reviewer Per Wave (`refresh` per review)
> [!IMPORTANT]
> **Every completed checkpoint/wave (CP0, CP1, CP2, CP3, CP4, CP5) MUST be audited by a freshly spawned, strictly read-only independent reviewer (`rev-cp0`, `rev-cp1`, `rev-cp2`, `rev-cp3`, `rev-cp4`, `final-arbiter`).**
> - Reviewers NEVER reuse a stale conversation from an earlier wave (`refresh` per review stage ensures zero context fatigue and zero authorship bias).
> - Reviewers NEVER edit production or test files; they independently execute `pytest` / verification scripts, audit line-by-line against `docs/spec/*`, `docs/web/*`, and this Master Plan, and report exact `file:line` findings back to the wave author(s).
> - Closed-loop iteration continues until **0 issues remain** before the reviewer signs off to `@coordinator` and Coordinator commits the checkpoint.

### 3.2 Checkpoint Progression & Wave File-Ownership Matrix

```mermaid
flowchart LR
    CP0["CP0: Master Plan & Frozen Contracts<br/>(cp0-architect -> rev-cp0)"] --> CP1["CP1 / Wave 1: Core Base Parallel Build<br/>(core-engine, proc-watch, wt-guard, web-plot -> rev-cp1)"]
    CP1 --> CP2["CP2 / Wave 2: 5 Preset Methods<br/>(evotrias, greedy, mcts, nas_agent, prof_opt -> rev-cp2)"]
    CP2 --> CP3["CP3 / Wave 3: Web Visual & DOM Audit<br/>(ui-critic <-> web-plot -> rev-cp3)"]
    CP3 --> CP4["CP4 / Wave 4: Claude CLI E2E & 4D Benchmark<br/>(e2e-runner -> rev-cp4)"]
    CP4 --> CP5["CP5: Product-Grade Release Gate<br/>(final-arbiter: 12 Release Gates)"]
```

To eliminate merge conflicts and race conditions, every worker operates within **exclusive file-ownership boundaries**:

| Wave / Checkpoint | Worker Role | Exclusive Owned Paths | Read-Only Dependencies (MUST NOT EDIT) |
|---|---|---|---|
| **CP0** | `cp0-architect` | `docs/architecture/master-plan.md`, `pyproject.toml`, `src/grove/__init__.py`, `src/grove/__main__.py`, `src/grove/py.typed`, `src/grove/spec.py`, `src/grove/api.py`, `src/grove/cli.py`, `src/grove/runtime/__init__.py`, `src/grove/runtime/_contracts.py`, `tests/test_cp0_contracts.py`, `tests/test_architecture_boundaries.py` | `docs/spec/*`, `docs/web/*`, `docs/research/*`, `examples/*`, `methods/*/*.yml` |
| **CP0 Review** | `rev-cp0` *(fresh)* | Read-only audit + `pytest` execution | Entire repository |
| **CP1 (Wave 1)** | `core-engine` | `src/grove/runtime/{store,loader,run,schedule,orders,notes}.py`, `src/grove/mcp.py`, `src/grove/cli.py` *(wiring subcommand handlers)*, `src/grove/doctor.py`, `src/grove/host/{__init__,base,claude,cac,codex,opencode}.py`, `src/grove/host/templates/*`, `tests/test_core_engine.py`, `tests/test_host_mcp_cli.py` | `spec.py`, `api.py`, `runtime/_contracts.py`, `docs/*` |
| **CP1 (Wave 1)** | `proc-watch` | `src/grove/runtime/{jobs,jobs_posix,jobs_windows,jobrun,watch,resources,budget}.py`, `tests/test_proc_watch.py`, `tests/test_resources_budget.py` | `spec.py`, `api.py`, `runtime/_contracts.py`, `docs/*` |
| **CP1 (Wave 1)** | `wt-guard` | `src/grove/runtime/{workspace,guard}.py`, `tests/test_workspace_git.py`, `tests/test_guard_anticheat.py` | `spec.py`, `api.py`, `runtime/_contracts.py`, `docs/*` |
| **CP1 (Wave 1)** | `web-plot` | `src/grove/plot/{__init__,tokens,validator,charts,export}.py`, `src/grove/web/{__init__,server}.py`, `src/grove/web/static/*`, `tests/test_plot_panels.py`, `tests/test_web_server.py` | `spec.py`, `api.py`, `runtime/_contracts.py`, `docs/web/*` |
| **CP1 Review** | `rev-cp1` *(fresh)* | Read-only integration audit across all 4 Wave 1 slices + full `pytest` | Entire repository |
| **CP2 (Wave 2)** | Method Workers (`method-evotrias`, `method-greedy`, `method-mcts`, `method-nas-agent`, `method-prof-opt`) | Each owns **only** its isolated `methods/<name>/**` *(preserving existing `methods/{evotrias,prof_opt}/method.yml`)* + `tests/methods/test_<name>.py` + optional `examples/<name>/**` *(never editing existing `examples/number-guessing/*` or `examples/prof-opt/*`)* | `src/grove/**` *(100% frozen for Wave 2; methods import ONLY stdlib + `grove.api`)* |
| **CP2 Review** | `rev-cp2` *(fresh)* | Read-only audit of all 5 methods against §5 contracts + `pytest` | Entire repository |
| **CP3 (Wave 3)** | `ui-critic` *(+ `web-plot` if fixes needed)* | `tests/test_ui_layout_dom.py`, `docs/status/ui-audit-report.md` + Playwright screenshot artifacts (`web-plot` applies any CSS/SVG fixes in `src/grove/{plot,web}/`) | `src/grove/{runtime,host,api,spec}.py`, `methods/**` |
| **CP3 Review** | `rev-cp3` *(fresh)* | Read-only verification of 0 DOM overlaps/collisions/truncations & visual rubric | Entire repository |
| **CP4 (Wave 4)** | `e2e-runner` | `benchmarks/**` (shared fair benchmark workloads), `tests/e2e/**`, `docs/status/e2e-4d-benchmark.md` | Core & methods (fixes routed to owning module if real E2E uncovers a defect, followed by regression test) |
| **CP4 Review** | `rev-cp4` *(fresh)* | Read-only verification of raw SQLite DBs, Git DAG refs, logs, and 4D metrics | Entire repository |
| **CP5** | `final-arbiter` *(fresh)* | `docs/status/release-signoff.md` (strictly read-only verifier executing all 12 gates) | Entire repository |

---

## 4. Frozen CP0 Contract Architecture & Wave 1 Integration Wiring

1. **`src/grove/spec.py`**: Canonical constants (`PACKAGE_VERSION = "0.3.1"`, `SPEC_VERSION = "3.1"`, `COMPATIBLE_SPEC_VERSIONS`, `GROVE_HOME_ENV = "GROVE_HOME"`, `FORBIDDEN_DELIVERABLE_PREFIXES = ("report", "summary", "findings", "analysis")`, all 13 `PANEL_TYPES` including `"steps"`, all 16 `COLOR_ROLES`, all 4 `VALID_NODE_STATES = ("pending", "running", "done", "failed")`, `MCP_TOOL_NAMES`), `StrEnum`s (`TaskKind`, `TaskStatus`, `RunStatus`, `EventKind`, `FailReason` with all 10 failure reasons, `PanelType`, `ColorRole`, `NodeState`, `JobStatus`, `DispatchStatus`, `WatchEventKind`, `NotesPolicy`, `HostName`), and helpers `parse_duration_seconds`, `is_compatible_spec_version`, and `resolve_grove_home`.
2. **`src/grove/api.py`**: The **sole** module importable by `methods/<name>/*.py`:
   - `Method` (ABC with `@abstractmethod on_event(ctx, event) -> list[Action]` and optional hook `on_finish(ctx, reason) -> None`).
   - `Task` (frozen, strictly validated descriptor supporting `kind="agent"` and `kind="script"`, `workdir` on **both** `agent` and `script`, `cwd` and `watch` (`abort_regex`, `idle_timeout`, named-group `output_regex`) on `script`, positive integer `resources` on `script`, case-insensitive forbidden deliverable prefix blocking `report*`/`summary*`/`findings*`/`analysis*`, segment-whitespace & path-traversal blocking, and JSON-serializable `meta`).
   - `Finish(reason, summary="")` and `Attention(message)`.
   - Events: `Started`, `TaskDone` (with safe `.json(rel_path, default=None, *, strict=False)` & `CommitInfo`), `TaskFailed` (with `TaskError(reason: FailReason, message, matched_line, detail)`), `Note(text)`, `Resumed(after)`.
   - Read-only views & Protocols: `RunPaths`, `TaskView`, `CommitInfo`, `TaskQueryProtocol`, `CommitQueryProtocol`, `ContextProtocol`.
3. **`src/grove/runtime/_contracts.py`**: Shared internal typed rows, wire schemas, specs, and subsystem Protocols:
   - SQLite 6-table row models: `RunRow`, `EventRow`, `TaskRow`, `DispatchRow`, `JobRow`, `LeaseRow`.
   - Subsystem value & wire specs: `WatchSpec`, `WatchOutcome` and `WaitOutcome` (both enforcing `must_continue=True` + in-band `instruction` whenever `terminal=False`), `JobHeartbeat` (`.hb` wire schema), `JobExitReceipt` (`.exit.json` atomic wire schema), `WorkdirSpec`, `CommitSnapshot`, `FourDimMetrics` (with immutable `resource_seconds: Mapping[str, float]`), `PanelValidationIssue`, `HostInstallReceipt`.
   - Subsystem Protocols: `ProcessSupervisorProtocol`, `ResourcePoolProtocol`, `BudgetTrackerProtocol`, `WorkspaceManagerProtocol` (including `apply_snapshot` for `grove apply`), `GuardProtocol` (with explicit `(allowed, deny_reason)` and `(intact, tampered_paths)` boolean polarity + `mounts`), `PanelValidatorProtocol`, `WebExporterProtocol` (writing `run-page.html`, `summary.md`, `summary.json`).

### 4.1 Frozen Canonical Concrete Class & Factory Names Across Wave 1 Slices
To guarantee zero `ImportError` or constructor mismatch when `core-engine` wires default runtime dependencies across the 4 parallel Wave 1 slices, every slice MUST export the exact canonical symbol below:

| Slice | Module | Exported Symbol & Default Constructor Signature | Implemented Protocol |
|---|---|---|---|
| `core-engine` | `grove.runtime.store` | `SQLiteStore(db_path: Path)` | Persistence layer (`BEGIN IMMEDIATE`, WAL) |
| `core-engine` | `grove.runtime.loader` | `LoadedMethod`, `load_method(project_dir: Path, method_ref: str) -> LoadedMethod` | Method discovery & input validation |
| `core-engine` | `grove.runtime.run` | `RuntimeEngine(project_dir: Path, *, supervisor=None, budget=None, workspace=None, guard=None, panel_validator=None, exporter=None)` | 3-phase `Reconcile -> Deliver -> Launch` coordinator (lazily instantiating canonical defaults below when `None`) |
| `proc-watch` | `grove.runtime.jobs` | `ProcessSupervisor()` | `ProcessSupervisorProtocol` |
| `proc-watch` | `grove.runtime.resources` | `ResourcePool(conn_or_store: Any, pool_configs: Mapping[str, Any] = {})` | `ResourcePoolProtocol` |
| `proc-watch` | `grove.runtime.budget` | `BudgetTracker()` | `BudgetTrackerProtocol` |
| `wt-guard` | `grove.runtime.workspace` | `WorkspaceManager()` | `WorkspaceManagerProtocol` |
| `wt-guard` | `grove.runtime.guard` | `WorkspaceGuard()` | `GuardProtocol` |
| `web-plot` | `grove.plot.validator` | `PanelValidator()` | `PanelValidatorProtocol` |
| `web-plot` | `grove.plot.export` | `WebExporter()` | `WebExporterProtocol` |

### 4.2 Global Multi-Project Registry & `GROVE_HOME` Hermetic Test Isolation
- Per `docs/web/pages.md` §2.1, the multi-project Home dashboard reads registered project pointers from `<grove_home>/projects/<project_slug_or_hash>.json` (recording `{project_name, project_dir, updated_at, latest_run_id}`), resolved exclusively via `grove.spec.resolve_grove_home()`.
- When `GROVE_HOME` (`grove.spec.GROVE_HOME_ENV`) is unset in production, `resolve_grove_home()` resolves to `~/.grove` (so registry entries reside at `~/.grove/projects/*.json` and global Web server lock/port metadata resides under `~/.grove/`).
- `core-engine` (`grove_start` and state transitions) atomically updates `<grove_home>/projects/<id>.json` via `os.replace`; `web-plot` (`grove.web.server`) reads `<grove_home>/projects/*.json` plus each project's `.grove/runs/*/grove.db` & `views.json` in strictly read-only mode.
- **Test Hermeticity Rule**: Every `pytest` test or fixture that invokes `RuntimeEngine`, CLI commands, MCP tools, or `grove.web.server` MUST set `GROVE_HOME` to a temporary directory (`monkeypatch.setenv("GROVE_HOME", str(tmp_path / "grove_home"))`) so parallel tests never pollute `~/.grove/projects/`.

---

## 5. Exact Specifications & Contracts for All 5 Built-in Preset Methods

Every built-in method lives strictly under `methods/<name>/`, imports **only** Python stdlib and `grove.api`, uses `ctx.rng` exclusively for randomness, executes zero external I/O inside `flow.py`, and ships complete host-neutral `agents/*.md` files (YAML frontmatter `name`, `description`, `tools: [read, write, edit, bash, glob, grep]` with zero host-specific tool names or template variables in body text).

---

### 5.1 Method 1: `evotrias` (`methods/evotrias/`) — 100% FAST-Evolve Behavioral Parity

- **Declaration**: Existing [`methods/evotrias/method.yml`](../../methods/evotrias/method.yml) (MUST NOT be modified; `notes: accept`, `entry: flow.py:Evotrias`).
- **Package Structure**:
  - `flow.py`: Pure state machine `Evotrias(Method)` matching `docs/spec/methods.md` §3.3.
  - `lineage.py`: Candidate pool, multi-lineage DAG state, attempt history, root barrier accounting, quality normalization, Note distillation trigger generation, and 6-panel publisher.
  - `selection.py`: Lineage-aware parent selector, `p_migrate = 0.1` cross-lineage elite inspiration selector, `Note` candidate mention parser (`c0001` regex), work-order brief builder (injecting parent code/diff, inspiration refs, distilled Notes, assigned meta-guidance, and debug traceback), and `$ARTIFACT` / `$OUTPUT_JSON` argv substitution.
  - `notes.py`: 5-trigger distillation request queue, `notes.json` schema validation & drop/retry handling, retrieval of top-5 relevant positive/negative notes + 10 most recent error notes.
  - `plateau.py`: Rolling plateau detector (`window = 5`, `threshold = 0.0`, `patience = 4`).
  - `meta.py`: Meta-guidance request lifecycle, candidate assignment anchored on global best, and outcome tracking (`improved`, `no_gain`, `failed`).
  - `agents/{explorer.md, executor.md, notes_writer.md, meta_writer.md}`.

#### Mandatory 16-Point FAST-Evolve Behavioral Parity Checklist
1. **Initial Orthogonal Exploration (`explore`)**: `Started` dispatches `explorer` (`directions.json`) generating `lineage_root_number` independent initial directions; gracefully falls back to `["自由探索"] * lineage_root_number` if failed or malformed.
2. **Root Phase Minting**: Mints up to `lineage_root_number` root candidates (`root=True`, `parent=None`, `gen=0`, `lane=cand_id`), referencing `initial_program` when configured, assigned round-robin across `directions`, respecting `max_concurrent_tasks` and `max_total_tasks`.
3. **Root Barrier Synchronization**: Once all `lineage_root_number` root candidates have been minted, if *any* root candidate remains in-flight, `refill()` dispatches **zero** evolutionary tasks (`root_barrier == True`). Both succeeded and failed roots count toward root completion; the barrier is a normal wait state, never a termination signal.
4. **Rolling Asynchronous Evolution Refill**: Once root barrier clears, maintains `in_flight < max_concurrent_tasks` ("finish one, refill one") until `minted >= max_total_tasks` and `inserts` is empty, pausing new evolutionary minting while `meta.pending(s)` awaits `meta_writer`.
5. **Differential Debug Attempt Budgets (`ROOT_ATTEMPTS = 10`, `EVO_ATTEMPTS = 3`)**: Root candidates receive up to 10 attempts; evolutionary and user-inserted candidates receive up to 3 attempts. Attempt 1 runs `implement`; attempts `2..max_attempts` run targeted `debug` against `last_code_task` and the failure message (falling back to `implement` only if attempt 1 failed prior to delivering code).
6. **Lineage-Aware Parent Selection**: Uses deterministic `ctx.rng`. When meta-guidance is assigned to the newly minted candidate, anchors `parent` on the current global best candidate; otherwise selects `parent` via lineage-aware fitness/rank selection across valid scored candidates (`parent=None` if scored archive is empty).
7. **Cross-Lineage Inspiration Migration (`p_migrate = 0.1`)**: With probability `p_migrate = 0.1` drawn from `ctx.rng`, selects inspiration references from foreign lineages' elite pools (top-2 elites per external lineage); with probability `0.9`, draws intra-lineage/archive references excluding `parent`.
8. **5-Trigger Notes Distillation & Validation Retry**: When `notes_enabled=True`, enqueues distillation items for `notes_writer` (`notes.json`) across 5 canonical triggers: (i) new global best breakthrough, (ii) positive improvement over parent, (iii) repaired candidate (`outcome == "repaired"`, succeeded on attempt > 1), (iv) regression relative to parent, and (v) `all_failed` candidate exhaustion. Validates `notes.json` structure; malformed output drops cleanly (`notes.drop(s)`) so pending items retry on subsequent cycle without halting the run. Injects up to 5 anchor-relevant positive/negative notes plus up to 10 recent error notes into briefs.
9. **Plateau Detection (`window = 5`, `threshold = 0`, `patience = 4`)**: Tracks sliding window of 5 completed evaluations; triggers plateau after `patience = 4` non-improving checks (`threshold = 0.0`). Plateau is **never** a stop signal.
10. **Meta-Guidance Lifecycle**: When `meta_evolve_enabled=True` and plateau triggers with no unconsumed guidance queue, enqueues `meta_writer` (`meta.json`), pauses candidate minting while `meta` task is pending/running, assigns committed guidance directions to subsequent candidates anchored on global best, and records each guidance item's final outcome.
11. **Seamless User `Note` Insertion (`notes: accept`)**: Runtime `Note(text)` pushes onto `s["inserts"]` FIFO, dequeued at top priority in `refill()` ahead of planned candidates (`tag="user"`, `"user"` badge in `lineage`), parsing any explicit candidate reference (`c0004`) in `text` as `parent`.
12. **Objective `script` Evaluation & Bare-JSON Circuit Breaker**: `executor` never self-reports fitness; `evaluate` runs as detached `script` checking `type(v) in (int, float) and math.isfinite(v)`. Five consecutive evaluations lacking `"fitness"` in `output_json` (`bare >= 5`) return `[Attention(...)]` and store `reevaluate` so `Resumed` immediately re-evaluates.
13. **Dual Workspace Modes (`use_worktree: false` & `use_worktree: true`)**: Single-file mode passes `[artifact]` in `deliverables` and evaluates `<task_dir>/<artifact>`; `use_worktree: true` sets `deliverables=[]`, checks out `workdir={"from": "task:<parent_code_task>" | "HEAD", "parents": [parent_task, *ref_tasks]}` (and `from_last_attempt=True` on `debug`), and runs `evaluate` with `cwd="task:<last_code_task>"`.
14. **Throttled Terminal Heartbeat**: Calls `ctx.headline(..., notify=True)` **only** on new global best, every 5 completed candidates (`completed % 5 == 0`), or meta-guidance commit.
15. **6 Canonical Web Panels (`panel-contract.md` §8)**: Publishes `evo-stats` (`stats` with `pin: true` on best fitness & candidate progress), `evo-progress` (`progress` best step line + attempts + root-phase band + guidance/user marks), `evo-lineage` (`lineage` multi-lane tree with `best`, `insp` dashed edges, `user` badges, `ref`), `evo-attempts` (`table`), `evo-guidance` (`table`), and `evo-notes` (`markdown`).
16. **Deterministic Idempotent Replay & Clean Termination**: Zero wall-clock or global-RNG branching; returns `[Finish("budget_spent", summary=...)]` strictly when `minted >= max_total_tasks`, `inserts` is empty, `in_flight == 0`, and `aux` is empty.

---

### 5.2 Method 2: `greedy` (`methods/greedy/`) — Hill-Climbing / Greedy Mutation Baseline

- **Purpose**: Clean, zero-overhead Hill-Climbing / Greedy baseline that always mutates from the **single current global best candidate** (or `initial_program` / `"HEAD"` prior to the first valid score), serving as the direct ablation baseline against `evotrias` and `mcts`.
- **`method.yml` Contract**:
  - `name: greedy`, `spec: "3.1"`, `notes: accept`, `entry: flow.py:Greedy`.
  - `inputs`: `goal` (string, `ask`), `evaluator` (array, `ask`), `artifact` (string, default `"solution.py"`), `initial_program` (string, default `""`), `use_worktree` (boolean, default `false`), `eval_resources` (object, default `{}`), `max_total_tasks` (integer, default `30`), `max_concurrent_tasks` (integer, default `2`), `max_debug_attempts` (integer, default `2`), `direction` (string, enum `["max", "min"]`, default `"max"`), `eval_timeout` (string, default `"10m"`), `score_key` (string, default `"fitness"`).
- **State Machine & Algorithm (`flow.py`)**:
  - Tracks `best_cand_id`, `best_score`, `candidates`, `minted`, `completed`, `improvements`, `inserts`, `recent_failures_on_anchor`, and the round bookkeeping `round_no`, `round_members`, `rounds`.
  - **Rounds (best of k)**: A round proposes `max_concurrent_tasks` mutations of the same anchor (`best_cand_id`, or `initial_program` / `"HEAD"` before the first accepted score) at once, waits until every one of them is accepted, rejected or has failed, and only then opens the next round. Nothing is dispatched from an anchor while its round is open. Changed on 2026-12-16: until then a new candidate was minted from whatever was the best the moment a slot freed, so the anchor moved inside a batch and the run grew several chains (the same rolling refill as `evotrias`).
  - **Parallel Greedy Diversification**: When `max_concurrent_tasks > 1`, the members of a round get distinct deterministic mutation focus indices (e.g., algorithmic/structural vs parameterization/edge-case refinement). A member's order names the other members as active siblings, and lists the mutations already rejected or lost from the same starting code: on this anchor, and in the round the anchor itself won.
  - **Debug Retry Loop**: `implement` (`role="mutator"`) -> `evaluate` (`kind="script"`) -> on failure while `attempt < max_debug_attempts`, dispatches `debug` (`role="mutator"`) -> `evaluate`. A member in debug keeps its round open.
  - **Strict Monotonic Acceptance**: When a round closes, the best of its scored members becomes `(best_cand_id, best_score)` iff it is strictly better than the current best (`>` for `direction == "max"`, `<` for `"min"`); every other member is rejected and stays on the panels as a side leaf. A round without an improvement leaves the anchor unchanged. A user Note does not wait for a round: it takes the first free slot, is judged on its own as soon as it is scored, and never spends planned budget; the next round opens only once nothing is in flight. Supports both single-file and `use_worktree: true` modes.
  - **4 Web Panels**: `greedy-stats` (`stats` with `pin: true` on best score & progress, plus improvement count & acceptance rate), `greedy-progress` (`progress` monotonic best step curve + attempt markers), `greedy-lineage` (`lineage` with the code the first round starts from as its root node `start` (`clickable: false`, labelled with the initial program's name or `HEAD`), one column per round after it, the anchor as parent of each member, `name` = the assigned focus, `summary` = the agent's own sign-off line, `ref`; changed on 2026-12-17, until then the first round's candidates were drawn as one root each), `greedy-table` (`table` of round, candidate, purpose, anchor parent, score, delta vs anchor, attempts, outcome, summary). A member's order states the size of its round; a candidate carries `round_size`, because its order is written while the round is still being minted.
- **Agents**: `agents/mutator.md`.

---

### 5.3 Method 3: `mcts` (`methods/mcts/`) — Monte Carlo Tree Search with UCT & Virtual Loss

- **Purpose**: Principled tree search balancing exploitation of high-reward code/architecture branches with UCB1 exploration, equipped with **Virtual Loss** so parallel workers (`max_concurrent_tasks > 1`) automatically spread across distinct subtrees.
- **`method.yml` Contract**:
  - `name: mcts`, `spec: "3.1"`, `notes: accept`, `entry: flow.py:MCTS`.
  - `inputs`: `goal` (string, `ask`), `evaluator` (array, `ask`), `artifact` (string, default `"solution.py"`), `initial_program` (string, default `""`), `use_worktree` (boolean, default `false`), `eval_resources` (object, default `{}`), `max_total_tasks` (integer, default `40`), `max_concurrent_tasks` (integer, default `4`), `exploration_c` (number, default `1.41421356`), `virtual_loss` (number, default `1.0`), `max_children_per_node` (integer, default `4`), `max_debug_attempts` (integer, default `2`), `direction` (string, enum `["max", "min"]`, default `"max"`), `eval_timeout` (string, default `"10m"`), `score_key` (string, default `"fitness"`).
- **Mathematical & State Machine Contract (`flow.py`, `tree.py`)**:
  1. **Search Tree Node State**: Each node $i$ stores `id`, `parent`, `children`, `visits` ($n_i \ge 0$), `value_sum` ($W_i \in \mathbb{R}$), `virtual_inflight` ($v_i \ge 0$), `raw_score`, `state`, `code_task_id`, and `action_summary`. Raw objective scores are dynamically min-max normalized across observed valid scores into $q \in [0, 1]$ (`1.0` = current global best, `0.0` = worst or failed rollout) so exploration constant $c$ remains scale-invariant across arbitrary tasks.
  2. **Selection (`UCT` + Virtual Loss)**:
     For parent node $p$ with effective visits $N_{\text{eff}}(p) = n_p + v_p$ and child $i$ with effective visits $n_{\text{eff}}(i) = n_i + v_i$:
     $$Q_{\text{eff}}(i) = \frac{W_i - \text{virtual\_loss} \cdot v_i}{n_i + v_i}, \qquad \text{UCT}(i) = Q_{\text{eff}}(i) + c \cdot \sqrt{\frac{\ln(\max(1,\ N_{\text{eff}}(p)))}{n_{\text{eff}}(i)}}$$
     (with $\text{UCT}(i) = +\infty$ if $n_{\text{eff}}(i) == 0$). Selection descends from the root: at any scored node $u$, if $|children(u)| < \text{max\_children\_per\_node}$ and $u$'s expansion UCT beats descending into fully-tried children (progressive widening / unexpanded slot priority), $u$ is chosen for expansion; otherwise traversal descends to $\arg\max_{i \in children(u)} \text{UCT}(i)$.
  3. **Parallel Expansion with Virtual Loss**: Immediately upon minting a child expansion under selected parent $p$, increments $v_a \leftarrow v_a + 1$ for every ancestor $a$ on `path(p -> root)`. Consequently, the very next selection call within the same `refill()` loop sees reduced $Q_{\text{eff}}$ and increased $N_{\text{eff}}$, steering concurrent workers onto distinct branches. Brief to `expander` includes ancestor modification path and all existing sibling `action_summary` entries under $p$ to guarantee semantic branch diversity.
  4. **Simulation & Debug Retry**: Runs objective `script` task `evaluate`. If evaluation fails and `attempt < max_debug_attempts`, runs `debug` (`role="expander"`) -> `evaluate`.
  5. **Backpropagation**: When rollout terminates (valid score -> normalized $q \in [0, 1]$, or `all_failed` -> $q = 0.0$), decrements $v_a \leftarrow \max(0, v_a - 1)$ along `path(node -> root)` and updates every node $a \in \text{path}(node \to root)$: $n_a \leftarrow n_a + 1$, $W_a \leftarrow W_a + q$.
  6. **4 Web Panels**: `mcts-stats` (`stats` with `pin: true` on best score & rollout progress, max tree depth, most-visited branch), `mcts-progress` (`progress` best curve + rollout attempts), `mcts-lineage` (`lineage` MCTS tree with the root as its first node (`clickable: false`, its own lane "起点"; since 2026-12-17, until then every depth-1 node was drawn as a root), `visits`/`Q` badges and `ref`), `mcts-table` (`table` ranking nodes by score, $Q$, visits $n$, depth).
- **Agents**: `agents/expander.md`.

---

### 5.4 Method 4: `nas_agent` (`methods/nas_agent/`) — Reflective Multi-Agent Worktree NAS

- **Purpose**: Reflective multi-agent Neural Architecture Search combining architectural hypothesis generation (`architect`), isolated Git-worktree synthesis (`coder`), fast streaming-guarded proxy & hardware-constraint verification (`probe` with `watch`), asynchronous GPU-token full training (`train`), and structural credit-assignment distillation (`reflector`) with 2D Pareto frontier tracking.
- **`method.yml` Contract**:
  - `name: nas_agent`, `spec: "3.1"`, `notes: accept`, `entry: flow.py:NasAgent`.
  - `inputs`:
    - `goal` (string, `ask`): architecture search goal, target dataset/task, and structural search space.
    - `probe_cmd` (array, `ask`): fast proxy verification command checking model validity, forward/backward pass, `params`, `latency_ms`, and `proxy_score` (writes `$OUTPUT_JSON` or stdout JSON).
    - `train_cmd` (array, default `[]`): optional full training command for architectures passing `probe` (writes `$OUTPUT_JSON` or matched via `train_output_regex`). When empty `[]`, `probe` serves as final evaluation.
    - `max_architectures` (integer, default `16`), `max_concurrent` (integer, default `2`), `max_coder_retries` (integer, default `2`).
    - `max_params` (number, default `0`: `0` = unconstrained), `max_latency_ms` (number, default `0`: `0` = unconstrained), `proxy_threshold` (number, default `0.0`).
    - `probe_resources` (object, default `{}`), `train_resources` (object, default `{"gpu": 1}`).
    - `probe_timeout` (string, default `"10m"`), `train_timeout` (string, default `"2h"`), `idle_timeout` (string, default `"20m"`).
    - `primary_metric` (string, default `"accuracy"`), `primary_direction` (string, enum `["max", "min"]`, default `"max"`).
    - `secondary_metric` (string, default `"params"`), `secondary_direction` (string, enum `["min", "max"]`, default `"min"`).
    - `train_output_regex` (string, default `""`).
- **Multi-Agent Pipeline & State Machine (`flow.py`, `pareto.py`, `memory.py`)**:
  1. **`architect` (`kind="agent"`, `role="architect"`, `deliverables=["proposal.json"]`)**: Inspects current 2D Pareto frontier, structural attribution lessons from `memory`, explored motif history, and any queued user `Note`, proposing `{arch_name, base_arch_id, structural_changes, hypothesis, expected_tradeoff}`.
  2. **`coder` (`kind="agent"`, `role="coder"`, `workdir={"from": base_ref, "parents": parent_tasks}`, `deliverables=["impl.json"]`)**: Always executes inside an **isolated Git worktree** branched from `base_arch_id`'s committed worktree (`task:<coder_task_id>`) or `"HEAD"`, implementing the structural motif edits cleanly.
  3. **`probe` (`kind="script"`, `cwd="task:<coder_task_id>"`)**: Executes `probe_cmd` with **mandatory `watch` stream guard**:
     - `abort_regex`: `[r"CUDA out of memory", r"OutOfMemoryError", r"(?:loss|grad)[\s:=]+(?:nan|NaN|inf)", r"RuntimeError: NCCL"]`
     - `idle_timeout`: `ctx.inputs["idle_timeout"]`
     Checks validity (`exit_code == 0` and finite `proxy_score`). On failure (`TaskFailed`, `matched_abort`, shape error) while `retry < max_coder_retries`, dispatches `coder` in `debug` mode (`workdir={"from": "task:<last_coder_task>"}`) to repair the defect.
  4. **Constraint & Proxy Gate -> Async `train` (`script`) + `reflector` (`agent`)**:
     - Checks `max_params` and `max_latency_ms` constraints and `proxy_score >= proxy_threshold`.
     - If qualifying and `train_cmd` is non-empty: immediately spawns detached async `train` `script` task (`cwd="task:<coder_task_id>"`, `resources=ctx.inputs["train_resources"]`, `watch` OOM/NaN/idle guard + optional `output_regex`) **without blocking** the next `architect` proposal round!
     - Once an architecture reaches terminal evaluation (either `train` finishes, `train_cmd` is empty after `probe`, or `probe` fails/violates constraints after retries), dispatches **`reflector` (`kind="agent"`, `role="reflector"`, `deliverables=["reflection.json"]`)** which performs **structural attribution** (mapping exact architectural motif diffs from `ctx.commits.get(coder_task_id)` to metric deltas / failure root causes) and updates `ctx.state["memory"]`.
  5. **2D Pareto Frontier & Drain Barrier**: `pareto.py` computes exact non-dominated Pareto front membership (`front: bool`) over `(secondary_metric, primary_metric)`. Once `minted >= max_architectures`, drains all in-flight pipeline stages, async `train` jobs, and `reflector` tasks before `[Finish("completed", summary=...)]`.
  6. **5 Web Panels**:
     - `nas-stats` (`stats` with `pin: true` on best primary metric & architecture progress, Pareto front count, probe pass rate, active train count);
     - `nas-progress` (`progress` best primary metric step curve + evaluated architecture points);
     - `nas-pareto` (`scatter` 2D Pareto trade-off chart with `x = secondary_metric`, `y = primary_metric`, `front: true` on non-dominated frontier architectures, optional `constraint`);
     - `nas-lineage` (`lineage` worktree architecture evolution DAG with `ref`);
     - `nas-table` (`table` of all architectures with parent, params, latency, proxy score, final metric, Pareto status).
- **Agents**: `agents/{architect.md, coder.md, reflector.md}`.

---

### 5.5 Method 5: `prof_opt` (`methods/prof_opt/`) — 8-Node Profiling-Driven Sequential Loop

- **Declaration**: Existing [`methods/prof_opt/method.yml`](../../methods/prof_opt/method.yml) (MUST NOT be modified; `notes: reject`, `entry: flow.py:ProfOpt`).
- **State Machine & Topology (`flow.py`)**:
  - Exact 8-node state machine defined in `docs/spec/methods.md` §2.1–2.3:
    1. `po_flatten` (`agent`) -> pass: `po_contract` | fail: `po_repair`
    2. `po_contract` (`agent`) -> pass: `po_baseline` | fail: `po_repair`
    3. `po_baseline` (`agent`) -> pass: `po_propose` + async `train` (`script`) | fail: `po_repair`
    4. `po_propose` (`agent`) -> pass: `po_probe` | fail: `po_repair`
    5. `po_probe` (`agent`) -> pass: `po_gate` + async `train` (`script`) | fail: `po_repair`
    6. `po_gate` (`script`, `gate_node.sh`) -> `decision == "loop"`: increment `round`, emit headline, enter `po_propose` | `decision != "loop"` or fail: `close(closing=True)`
    7. `po_repair` (`agent`) -> `action == "rerun"` and `target in PASSED`: enter `target` | otherwise or fail: `close(closing=True)`
    8. `po_report` (`agent`) -> `TaskDone`: `[Finish("completed", summary=...)]` | `TaskFailed`: set `retry=True` and return `[Attention(failure)]` (on `Resumed`, re-enters `po_report`).
  - **Async `train` Jobs & `close()` Drain Barrier**: `jobs(o)` spawns detached `Task(kind="script", name="train", resources=..., watch={"abort_regex": [...], "idle_timeout": "30m"})`. `close(ctx, closing=...)` never kills in-flight `train` tasks; waits until `ctx.tasks.list(name="train", status=("ready", "running"))` is empty and no `po_report` is active before dispatching `po_report` exactly once.
  - **Web Panels**: Publishes `po-flow` (`steps` panel with all 8 nodes `po_flatten`, `po_contract`, `po_baseline`, `po_propose`, `po_probe`, `po_gate`, `po_repair`, `po_report`, live `status` in `VALID_NODE_STATES`, conditional `exit`/`loop`/`on_error` edges matching `panel-contract.md` §4, and `ref` linking each step to its task history) plus `po-stats` (`stats` with `pin: true` on current round & active/completed train count) and `po-trains` (`table` of baseline/variant training jobs).
- **Agents & Scripts**: Host-neutral `agents/{po_flatten,po_contract,po_baseline,po_propose,po_probe,po_repair,po_report}.md` + helper `scripts/gate_node.sh` fallback/template for standalone shadow-workspace initialization.

---

## 6. Dedicated Web Aesthetic & Layout Audit Protocol (`ui-critic`)

In CP3 (Wave 3), `ui-critic` executes a mandatory two-stage machine + human-level visual audit using **Playwright + `/usr/bin/google-chrome`** against both the live detached `grove.web.server` and exported standalone `run-page.html` archives.

### 6.1 Screenshot & Viewport Matrix
Capture and inspect full-page + viewport screenshots across **all combinations**:
- **Themes**: Light (`default`) and Dark (`[data-theme="dark"]`).
- **Viewports**: `1280x800` (compact laptop target) and `1600x1000` (desktop research workstation target).
- **Views**:
  1. Multi-Project **Home** table (`/`);
  2. Run Page **Overview** (`#/overview`) — verifying all required blocks land within the **first 2 screens at `1280x800`**;
  3. Run Page **Process** (`#/process`) — tested on **both** a `lineage` run (`evotrias`/`mcts`/`nas_agent`) and a `steps` run (`prof_opt`) plus fallback task-band view;
  4. Run Page **Charts** (`#/charts`) — covering `stats`, `progress` (including broken-axis `tail` + `tail_ticks`, `bands`, `refs`, `marks`, failed `null` `×` markers), `scatter` Pareto frontier, `bars`, `stems`, and non-fatal dropped-panel warning banner;
  5. Run Page **Tables** (`#/tables`) — public task table with status filters + method `table` panels with top-2 badges & right-aligned tabular numerals;
  6. Run Page **Records** (`#/records`) — filterable event stream, summary, collapsible config snapshot;
  7. **Interactive States**: Slide-out right **Task Inspector** (opened by clicking a `steps`/`lineage` node via `ref` or table row) and full-center **Code Diff** viewer (both Unified and Side-by-Side modes).

### 6.2 Deterministic DOM Bounding-Box Gate (`check_v4.py` Playwright Engine)
Port and run the 3-class DOM geometry verifier (`docs/web/examples/chartkit/check_v4.py`) inside Playwright Chrome waiting for `document.readyState === 'complete' && document.fonts.status === 'loaded'`:
1. **Mandatory Negative Self-Test First**: Render a synthetic defective page containing deliberate HTML text overlap, SVG label-on-marker collision, and untitled `overflow-x: hidden` text clipping, and assert the checker flags `overlap > 0`, `svg > 0`, and `trunc > 0`.
2. **Zero-Defect Product Threshold**: Across every view, theme, and viewport in §6.1:
   - `overlap == 0` (zero intersecting visible HTML leaf text bounding boxes `> 1.5px`);
   - `svg == 0` (zero SVG label-on-label or label-on-marker intersections with `1px` marker halo);
   - `trunc == 0` (zero `scrollWidth > clientWidth + 1` clipped elements lacking a `title` tooltip).

### 6.3 8-Point Visual & Typographic Aesthetic Rubric
`ui-critic` inspects every rendered screenshot against `docs/web/{pages.md,chart-style.md}`:
1. **Information Hierarchy & Five Researcher Questions**: First screen immediately answers *what is running, current best, what changed this round, what is next, any errors*; zero event-stream clutter on Overview; zero decorative landing-page gimmicks; zero replay scrubbers/sliders.
2. **Two-Layer Separation**: Public base chrome (status, budget, 4D timings, task table, inspector, event log) never mixes domain guesses; method metrics appear via `pin: true` and dedicated panels.
3. **Typography & SIL OFL Embedded Fonts**: `Inter` (body), `Space Grotesk` (headings & hero stat counters), `JetBrains Mono` (`tabular-nums` ticks, diffs, numeric table cells); 5-tier type scale (`11, 12, 13, 14, 22 px`), `4px` spacing grid.
4. **Numeric Formatting Discipline**: True minus sign `U+2212` (`−`), unified per-axis decimal places (`span < 0.1 -> 3dp`, `span < 2 -> 2dp`, else `0dp`), right-aligned numeric columns & headers.
5. **Semantic Color Roles Only**: `accent`/`primary` reserved for focal series/best node; `good`/`bad` reserved strictly for evaluative conclusions; `s1..s5` comparison palette; unknown roles degrade gracefully to neutral grey (`--dim-2`), never invisible.
6. **Chart Anatomy**: Borderless plot frames (horizontal gridlines + baseline only), `3px` primary curve with dark-mode `--glow` and terminal callout dot, broken-axis double-slash (`//`) separator with named compressed ticks, best node largest radius in `lineage` (never inverted!).
7. **Inspector & Diff Ergonomics**: Clean readable `order.md`, deliverables list, last-40-line log tail, and crisp syntax-aligned Unified / Side-by-Side `patch.diff` view from `refs/grove/<run_id>/<task_id>`.
8. **Ground-Truth Numerical Recomputation**: Recompute displayed stats/table/chart values directly from `.grove/runs/<run_id>/grove.db` and `views.json` to verify 0 discrepancy.

**Sign-off bar**: `0` DOM flags, `0` High issues, `0` Medium issues, and at most `3` minor Low notes that do not affect any of the 5 researcher questions.

---

## 7. Native Claude Code (`glm-5.3-flash`) E2E & 4D Academic Benchmark (`e2e-runner`)

In CP4 (Wave 4), `e2e-runner` validates Grove under **real, non-mocked LLM execution** using the pre-configured `claude` CLI (`2.1.341` backed by Zhipu `glm-5.3-flash` via `GLM_API_KEY` -> `ANTHROPIC_AUTH_TOKEN`):

1. **Host Adapter & Zero-Intervention Loop Verification**:
   - Run `grove install --host claude` on isolated Git benchmark repositories; verify `.claude/{skills,agents,settings.json}`, `.mcp.json`, `.grove/install.json`, and `.git/info/exclude` (confirming `git status` stays 100% clean).
   - Execute real `claude` sessions driving Grove's `/grove` Skill & `MCPServer` tools (`grove_start` -> `grove_next` -> subagent `order.md` -> `grove_done` -> detached `script` evaluation -> `grove_wait` / `grove_watch` -> `Finish`).
2. **Fair 4D Academic Telemetry Comparison (`evotrias` vs `greedy` vs `mcts` vs `nas_agent`)**:
   - Run all 4 search methods natively via `claude` CLI on a shared, non-trivial multi-file Git-worktree code/model optimization benchmark under identical evaluation scripts and matched task budgets.
   - Verify and tabulate in `docs/status/e2e-4d-benchmark.md`:
     - `wall_seconds` (calendar span),
     - `active_seconds` (exact union-interval active execution time),
     - `agent_seconds` (cumulative LLM subagent work time),
     - `resource_seconds` (`dict[str, float]` token-seconds),
     - Final best objective value, convergence trajectory, Git Commit DAG depth/branching (`refs/grove/<run_id>/*`), and exported `run-page.html` + `summary.json`.
   - Also execute an E2E `prof_opt` run verifying the 8-node pipeline, `po_repair` self-healing transition, async `train` resource leasing, `close()` drain barrier, and `po-flow` `steps` dashboard.
3. **Resilience & Red-Team Drills**:
   - **Crash & Resume Drill**: Kill client mid-run while detached `jobrun.py` scripts are active; resume via `grove_start(run_id)` and verify zero lost jobs, zero duplicate events, and intact state.
   - **Streaming `grove_watch` Drill**: Trigger real `abort_regex` (OOM/NaN log line), `idle_timeout` hang, and multi-window byte-offset continuation (`from_offset=next_offset`).
   - **Anti-Cheating Red-Team Drill**: Attempt both `hidden_paths` read/Bash leak and `protected_paths` (`evaluator.py`) tampering inside a worktree; verify Layer 1 denial and Layer 2 Git blob-hash restoration + `FailReason.GUARD_VIOLATION`.

---

## 8. Product-Grade Release Acceptance Standard (`final-arbiter` — 12 Non-Negotiable Gates)

`final-arbiter` (fresh independent read-only auditor at CP5) MUST verify every gate below from raw command output and repository state before signing off release:

| Gate | Requirement | Verification Command / Proof |
|---|---|---|
| **G1. Zero Toy Code or Stubs** | Zero `TODO`/`FIXME`/`NotImplementedError` stubs, zero fake `time.sleep` simulations, zero mocked benchmark scores across `src/grove/` and `methods/*/` | AST & `rg` audit across `src/` and `methods/` |
| **G2. Architecture Boundary Purity** | `src/grove/{runtime,host,plot,web}` has 0 `methods` imports and 0 hardcoded method/ML/hardware domain terms; negative self-tests pass | `pytest tests/test_architecture_boundaries.py -v` |
| **G3. 100% Contract & Unit Suite** | Full unit, concurrency, edge-case, and schema test suite green with 0 warnings/skips hiding failures | `pytest -v` |
| **G4. CLI & MCP 2.x 1:1 Parity** | All 8 atomic tools on `mcp.server.mcpserver.MCPServer` + all 12 CLI subcommands (`install/start/next/done/wait/watch/note/status/control/serve/apply/doctor`) verified via real stdio MCP & CLI roundtrips | `grove --version`, `grove doctor`, stdio MCP integration tests |
| **G5. Detached Process Tree & 4-Layer `grove_watch`** | Process groups survive client exit; `killpg` cleans entire child tree with 0 orphans; `$GROVE_OUTPUT_JSON > output_regex > stdout JSON` harvesting; `must_continue: true` self-prompting; `grove_done` blocks dangling watched jobs; byte-exact offset recovery on subagent crash | Process-tree & byte-cursor integration tests |
| **G6. Deadlock-Free Resource & Port Leasing** | Multi-pool tokens acquired atomically in lexicographical pool order under `BEGIN IMMEDIATE`; dynamic free TCP ports avoid bound sockets; crashed holders release leases | Concurrency & port-collision tests |
| **G7. Crash/Resume & 10k-Scale SQLite Storage** | Idempotent `Reconcile -> Deliver -> Launch`; `(run_seed, event_seq)` deterministic `ctx.rng` replay; single-copy `runs.state_json` overwrite (no per-event full-state bloat) | Crash-resume & 1,000+-event DB size growth test |
| **G8. Zero-Intrusion Git Worktree & PEP 660 Redirect** | Dirty host repo `HEAD`/index/branches/`.gitignore` untouched; `mounts` read-only & unlinked before commit; `sitecustomize.py` redirects editable imports to worktree; unreferenced worktrees pruned while `refs/grove/*` & `patch.diff` persist; `grove apply` works | Git worktree & editable-package redirect tests |
| **G9. Dual-Layer Physical Anti-Cheating** | Layer 1 `PreToolUse` blocks `hidden_paths` read/grep/bash & out-of-jail writes; Layer 2 pre-eval Git blob-hash check restores tampered `protected_paths` and records `guard_violation`; zero subagent score-reporting channel | Red-team anti-cheating tests |
| **G10. All 5 Preset Methods Complete** | `evotrias` (16/16 FAST-Evolve parity), `greedy`, `mcts` (UCT + virtual loss diversification), `nas_agent` (worktree + `watch` + async `train` + `reflector` + Pareto), `prof_opt` (8-node + `po_repair` + `train` drain) all verified using ONLY `grove.api` | `pytest tests/methods/ -v` |
| **G11. Web UI & ChartKit Deterministic + Visual Sign-Off** | Detached read-only Web server + offline `run-page.html` pass Playwright Chrome `overlap == 0, svg == 0, trunc == 0` across Light/Dark x `1280x800` & `1600x1000` (Home + 5 tabs + Inspector + Diff) and `ui-critic` 8-point rubric | `pytest tests/test_ui_layout_dom.py -v` + `docs/status/ui-audit-report.md` |
| **G12. Native Claude (`glm-5.3-flash`) E2E & 4D Benchmark** | Real `claude` CLI runs completed for `evotrias`, `greedy`, `mcts`, `nas_agent`, and `prof_opt` with verified SQLite DBs, `refs/grove/*` commits, `run-page.html` archives, and 4D telemetry (`wall_seconds`, union `active_seconds`, `agent_seconds`, `resource_seconds`) | Raw run artifacts + `docs/status/e2e-4d-benchmark.md` |
