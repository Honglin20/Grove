---
name: grove-prepare
description: Pre-method interactive onboarding and empirical baseline calibration for Grove model optimization and research projects.
---

# Grove Project Preparation & Baseline Calibration (`/grove-prepare`)

Prepare an unconfigured repository **once** so that **every** Grove method (`evoresearch`, `genesis_nas`, `nas_agent`, `mcts`, `evotrias`, `greedy`) can run immediately by changing only `method:` in `grove.yml`, while streaming clean structured records (`code/`, `patch.diff`, `metrics`, `report.md`, `model.onnx`, `train_curve.jsonl`, `operator_profile.json`, etc.) into a shared Grove dataset pool.

Do **not** edit project files until the user confirms your quantitative proposal in Step 3.

---

## Step 1 — Codebase & Bottleneck Reconnaissance (Read-Only)

Inspect the repository before running anything:
1. **Model & Package Layout**: Locate the target model definition(s) (noting whether editable modules live under a dedicated subdirectory such as `model/` for `genesis_nas` recursive module decomposition, and whether concise `CONTEXT.md` interface notes exist or should be initialized), and check whether the repository is installed in editable mode (`pip show <pkg>` or `*.egg-info` / `pyproject.toml`) so `run.workspace.python_editable_redirect: true` can be enabled when needed.
2. **Training, Validation & Scheduler**: Locate dataset paths (distinguishing external read-only data directories for `run.workspace.mounts` — directories only, never single files), default epoch/step count, batch size, and LR scheduler parameters (`T_max`, `total_steps`, warmup).
3. **Profiling & Hardware Constraint**: Identify the user's profiling tool / benchmark script, target hardware device(s), primary quality metric(s), and target latency or cost objective (e.g. `50%` of baseline latency or `< 30 us`). If any goal or profiling command is unclear, ask concisely.

---

## Step 2 — 30–90s Empirical Micro-Probe (Read-Only on Target Hardware)

Measure rather than guess:
1. Run one baseline profiling pass (with proper warmup iterations) on the target device to measure **true baseline latency**, operator breakdown, and peak memory.
2. Run a trial graph export (e.g. ONNX export) if the user wants structural graph artifacts collected, noting file size (and whether weightless/topology-only ONNX or full-weight ONNX is preferable).
3. Run a short 30–50 step training + validation micro-probe (ignoring step-1 JIT/dataloader cold-start) to measure steady-state throughput (`steps/sec`) and **extrapolate full training wall-time** (e.g. `~72 hours` for 300 epochs).

---

## Step 3 — Quantitative Consultation & User Sign-Off (Stop and Ask)

Present a concise, data-backed onboarding proposal in the user's language and **wait for explicit user confirmation**:
1. **Empirical Baseline Numbers**: Measured baseline latency, operator bottleneck summary, peak memory, and extrapolated full-training duration.
2. **Evaluation Fidelity Strategy** (recommend concrete options based on extrapolated wall-time):
   - *Option A — Calibrated Single-Fidelity Proxy*: Fixed-seed stratified training subset (e.g. 10–25% frozen in a static manifest) + **100% full validation set** (never subsample validation, or seed noise $\sigma_0$ explodes) + shortened epochs/steps with **LR scheduler `T_max` and warmup rescaled proportionally** to the proxy budget + pre-training `<5s` profiling hard-gate when a strict latency bound applies.
   - *Option B — Two-Speed Multi-Fidelity (`profiles: {quick, full}`)*: `quick` profile (e.g. profiling + short proxy training) for rapid falsification/screening, and `full` profile for high-confidence verification (`evoresearch` and `nas_agent` exploit both profiles automatically).
   - *Option C — Full Training*: When full training already completes quickly (e.g. `< 5–10 min`).
3. **Unified Dataset Pool (`run.dataset`)**: Confirm target `<dataset_dir>` path, `protocol_fingerprint` identifier, `fidelity` tags, and artifact slots to collect (e.g. `report.md`, `artifacts/model.onnx`, `artifacts/train_curve.jsonl`, `artifacts/operator_profile.json`, or any task-specific outputs).

**End your turn here and wait for the user's reply before modifying files.**

---

## Step 4 — Minimal-Invasion Unified Contract Adaptation

Once the user approves:
1. Create or switch to a clean preparation branch (e.g. `git checkout -b grove-ready-<short_sha>`) so the original branch stays untouched.
2. If using a training subset, materialize a deterministic, seed-locked index manifest (e.g. `baseline/subset_manifest.json`) so every candidate sees identical samples.
3. Create or wrap a thin, deterministic **`evaluator.py`** accepting `--output-dir <DIR>` (and `--profile <name>` when `profiles` is used):
   - Write `sys.dont_write_bytecode = True` (or honor `PYTHONDONTWRITEBYTECODE=1`) and write **all** outputs (`metrics.json`, `model.onnx`, `train_curve.jsonl`, `operator_profile.json`, checkpoints, logs) **strictly inside `--output-dir`** — never pollute the Git worktree!
   - Write regular files only (no symlinks inside `--output-dir`).
   - Emit `{output_dir}/metrics.json` conforming to `{"primary": {...}, "auxiliary": {...}}`.
4. Write **`research_spec.json`**:
   - Closed JSON schemas (`"additionalProperties": false`) for `metrics_schema` (`primary` and `auxiliary`) and `result_schema` (`selected_runs`, `primary`, `auxiliary`), plus `"directions"` (`"min"` or `"max"` for every numeric metric).
   - Add an `"output"` object when the scripts print progress or readings in any other form than `name=value`: what they print, as templates the base compiles. Read the training and evaluation scripts' `print`/logging lines first and copy their wording, e.g. `"progress": ["Epoch {done-1}/{total}", "step {done}/{total}", "{percent}|{*}| {done}/{total} [{*}"] and "metrics": ["] {name} {value}"]` (the second reads `[train] loss 0.5112` as the curve `loss`; a template is written with the signs its line carries, never so loose that it reads a progress line as a reading); an item may add `"metric"` to say which baseline metric a curve is a reading of (`val_acc` → `accuracy`). Placeholders are `{done}`, `{total}`, `{percent}`, `{value}`, `{step}`, `{name}`, `{unit}`, `{label}` and `{*}` (`{done-1}` for a line that counts the stage that is running). Write each of them once in a template (a template is read wherever it fits in a line, so one template serves every reading of its kind) and do not start one with `{*}`. The base knows no field's words: without a declaration it reads only `name=value` lines, a line that is only a percentage and a line that is only `done/total`, so a project whose scripts print nothing of the kind shows no progress bar. The same declarations may go in `grove.yml` under `output:` instead (`docs/web/panel-contract.md` §9).
5. Write **`research.md`**:
   - YAML frontmatter containing **only** valid keys from the closed 7-key set: `title`, `base_branch`, `max_concurrent_workers`, `max_proposals`, `max_parallel_evaluations`, `max_walltime`, `evaluation_timeout_seconds`.
   - First-principles Markdown body documenting: optimization goal & target latency/quality constraints, exact profiling CLI command agents can run via `grove_watch` during implementation to diagnose bottlenecks and falsify bad hypotheses early, editable vs frozen files, and measured baseline metrics + seed noise floor $\sigma_0$. Do **not** prescribe hardcoded neural operator recipes.
6. Write **`grove.yml`** with:
   - Selected `method`, `run.max_parallel`, `run.resources` (e.g. GPU token IDs), `run.workspace` (`mounts`, `protected_paths` covering `research.md`, `research_spec.json`, `baseline`, and `evaluator.py`, plus `python_editable_redirect: true` if editable package),
   - `run.dataset` (`dir`, `protocol_fingerprint`, `fidelity`, `code.mode: changed_and_patch`, and `schema` declaring `fields` and `artifacts`),
   - Unified `inputs` (`evaluator: ["$GROVE_PYTHON", "evaluator.py", "--output-dir", "{output_dir}"]` — plus `"{profile}"` & `profiles` if multi-fidelity — `fixed_paths: ["evaluator.py"]`, `eval_resources`).

---

## Step 5 — Multi-Seed Baseline (`Record #0`) & Worktree Sandbox Self-Test

1. Run `evaluator.py` across 2–3 seeds into `baseline/run-1/`, `baseline/run-2/`, ... under the exact agreed protocol.
2. Compute the median across runs to write `baseline/result.json` (`{"selected_runs": [1, 2, ...], "primary": {...}, "auxiliary": {...}}`) and record the empirical seed standard deviation $\sigma_0$ in `research.md`.
3. Stage and commit the prepared contract files on the preparation branch (`git add` contract files + `git add -f grove.yml` if desired, ensuring `git status --porcelain` is clean).
4. Run the deterministic sandbox verifier:
   ```bash
   grove setup-check --json
   ```
   Every check (`git_repository`, `project_config`, `dataset_pool`, `experiment_contract`, `worktree_sandbox`) **must** report `ok: true`. If `worktree_sandbox` reports untracked worktree pollution, schema mismatch, or import issues, fix `evaluator.py` / `grove.yml`, re-commit, and re-run `grove setup-check --json` until `ok: true`.

---

## Step 6 — Handoff to `/grove`

Report a concise readiness summary:
- Preparation branch name & clean commit SHA;
- Baseline metrics (`baseline/result.json`) and empirical noise floor $\sigma_0$;
- What the scripts print as progress and readings, and the `output` declarations written for it (none when the scripts print `name=value` only);
- Dataset pool path (`grove dataset stats`);
- Tell the user they can now launch `/grove` (or switch `method:` between `evoresearch`, `nas_agent`, `mcts`, `evotrias`, and `greedy` at any time with zero re-adaptation).
