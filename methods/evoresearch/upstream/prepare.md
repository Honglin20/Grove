---
name: prepare-evoresearch
description: Prepare an existing project for pi-evoresearch from the user's request and an optional EvoResearch domain directory with a PREPARE.md entry. Build and verify the evaluation interface, write research.md and research_spec.json, measure the baseline, and commit the prepared project on a dedicated branch.
---

# Prepare a project for research

Make an existing project ready for pi-evoresearch. After preparation, a Researcher Agent proposes changes; each Worker Agent implements one proposal in its own Git worktree of the prepared branch, runs the evaluation command as a formal experiment and records the result; a Reviewer Agent checks implementations. They work from the committed task files, code and baseline, together with the external inputs and environment documented in the task. Deliver, on one committed branch, a working project with a stable evaluation interface, a concrete `research.md` with its `research_spec.json`, and measured baseline results. Preparation ends at that handoff; starting research is a separate request.

## Inputs

- **User request:** target repository, intended improvement, explicit requirements and limits.
- **EvoResearch domain (optional):** a reusable directory for a class of research tasks with `PREPARE.md` as its entry. It covers preparation, search strategy and evaluation and may link to other documents, scripts or templates; names and layout are otherwise unrestricted. Read the entry first, resolve links relative to their containing document, and inspect supporting files as needed. Translate the domain guidance into decisions for this project; do not adopt its illustrative examples as project choices. Without a domain, work from the request and project facts alone.

Use project facts and explicit requirements. Do not invent objectives, permissions, budgets, hardware or metric values. Raise consequential gaps in ordinary conversation while continuing the rest of the work.

## Workflow

### 1. Understand the task

Read the request, the repository and the domain entry if one was provided. Establish the goal, primary objectives and directions, useful auxiliary observations, explicit research boundaries, evaluation conditions for fair comparison, and proposal-development requirements. Do not turn this into a file-by-file permission list or decide candidate implementations in advance.

### 2. Create the baseline branch

Identify the project branch and commit to use as the preparation starting point. Before creating the new branch, check for existing `evo-baseline-*` or `evo-<worker-id>` branches, archived run references under `refs/evoresearch/runs/`, and a `.evoresearch/` directory. If present, handle the previous research first:

- List the baseline branches, up to a few worker branches with a total count, archived research IDs, and whether `.evoresearch/` is present. Use `git for-each-ref --format='%(refname)' refs/evoresearch/runs/` to find archived runs, including those whose branches or database have already been removed.
- Ask whether to delete them and prune the repository's unreachable history and unused LFS data; this pruning also removes recovery data unrelated to research.
- On confirmation, clean in this order:
  1. Switch to the project branch being prepared, remove the old research worktrees, then delete the confirmed research branches. Unmerged research branches may require `git branch -D` after deletion is authorized.
  2. Delete the archived run references belonging to the confirmed old research IDs with `git update-ref -d <ref>`. These references preserve experiment outputs after a Worker resets; leaving them keeps that history reachable even after its branches are deleted. Retain references for any research the user is keeping.
  3. Prune unreachable objects and unused LFS data (`git reflog expire --expire=now --all && git gc --prune=now`, `git lfs prune`). Objects still referenced by retained branches, tags or archived runs remain.
  4. Delete `.evoresearch/` if its contents were included in the confirmed cleanup.

If the user declines, stop and do not proceed with preparation.

Create the branch `evo-baseline-<commit>` from the chosen starting commit, where `<commit>` is that commit's abbreviated ID: its first seven lowercase hexadecimal characters, for example `evo-baseline-3f9c2ab` for `3f9c2ab8…`. The branch and its root-level baseline directory share this name.

Keep this branch and directory name throughout preparation; the suffix identifies the starting commit, not each later measured commit.

### 3. Establish the evaluation interface

#### API and output contract

Reuse what exists; otherwise make the smallest refactor that provides:

- a stable API separating candidate implementation/configuration from fixed scoring, taking an explicit output directory and importable without side effects;
- a shell CLI over that API with an output-directory argument (`--output-dir` or the project's equivalent) that works from a fresh checkout. The command completes all measurement and post-processing before exiting. Every artifact of a run—`metrics.json`, logs, effective configuration, raw samples, checkpoints—goes inside the given directory, created if missing and accepted if it already exists (the runtime pre-creates Worker run directories); nothing is written to fixed paths elsewhere. The caller chooses the directory: preparation passes `--output-dir evo-baseline-<commit>/run-1`, `run-2`, ...; each Worker later passes its own `evo-<worker-id>/run-<n>/`;
- `metrics.json` written into that directory on every successful formal run, with exactly `primary` and `auxiliary`. Primary values and declared numeric auxiliary observations are required finite numbers; other observations retain their original objects, arrays, strings or booleans, with null where the contract permits it. The runtime does not average numbers nested inside them. A failure keeps diagnostics and exits nonzero instead of publishing stale or partial metrics.

Design this output contract together with the schemas in step 4: agree on each field's meaning, type and empty or absent representation, then implement the evaluator to write it consistently for baseline and Worker runs. In `research.md`, distinguish the task's fixed comparison conditions from adjustable runtime options. Have the evaluator record the effective configuration and input identifiers with its outputs so later inspection can establish what was measured.

A Worker can repeat complete evaluations as serial formal runs (`run-1`, `run-2`, ...). The framework combines eligible successful runs of the same approved implementation using the fixed mean/list rules in **Measurement and result schemas** below.

#### Project layout

The prepared branch ends up shaped like this (names other than the task files and `evo-*` directories are the project's own; the split between candidate code and fixed evaluation is what matters):

```text
<repo>/                          branch evo-baseline-3f9c2ab
├── research.md                  task (frontmatter: base_branch, title, limits)
├── research_spec.json           directions, metrics_schema, result_schema
├── .pi/evoresearch/config.jsonc  project config; role overrides stay commented
├── src/…                        candidate code Workers may change (Modification scope)
├── eval/
│   ├── evaluate.py              fixed scoring API: evaluate(config, output_dir)
│   └── cli.py                   python -m eval.cli --output-dir <dir>
├── evo-baseline-3f9c2ab/        baseline records, all committed
│   ├── result.json              aggregate of the selected runs
│   ├── run-1/                   metrics.json, logs, effective config, artifacts
│   └── run-2/
├── .gitattributes               Git LFS patterns for large artifacts (checkpoints, samples)
└── .gitignore                   caches, build output, environments, datasets, /.evoresearch/
```

Each Worker later gets the same layout in its own worktree, adding `evo-<worker-id>/` with `assignment.md`, `run-<n>/`, `result.json` and `report.md`.

Apply the domain's refinements to these interfaces. Copy scripts the domain marks for the project into it as files, run their self-checks there, and list those it declares fixed in the fixed part of the modification scope. Commit the required project scripts and supporting instructions; Worker commands must not depend on the domain directory. External datasets and installed dependencies can remain outside Git, with their locations and setup documented in `research.md`.

#### Git ignore rules and artifact storage

After a Worker experiment finishes, the runtime checks Git for changes outside its assigned `run-<n>/` directory, including newly created untracked files. Any such change makes the run fail validation and prevents automatic output commits, even if the evaluation command succeeded. Prepare `.gitignore` and artifact storage accordingly:

- Plan for disposable files created by the evaluator and its dependencies: caches, compilation output, temporary or lock files, scratch logs, virtual environments, and downloaded datasets. Use appropriate cache/temp locations; for temporary files generated elsewhere in the project, add precise `.gitignore` rules. Measurement logs and other experiment outputs belong in the supplied run directory and must remain tracked.
- During setup and evaluator checks, inspect `git status --short` for unexpected files outside the run directory. Account for files that appear only on first use, repeated runs or failure paths, and commit the needed ignore rules before handing off the prepared branch.
- Leave `evo-*/` and all its contents unignored. Check all applicable ignore rules, including nested `.gitignore` files, and resolve conflicts so every file at every depth can be added to Git and committed.
  - During preparation, commit every file a baseline run writes into `evo-baseline-<commit>/run-<n>/`. During research, the runtime commits each finished Worker's `evo-<worker-id>/run-<n>/` outputs automatically when worktree checks pass, including failed experiments.
- Leave out any path a Worker is expected to edit. Ignoring a tracked file does not hide its modifications from Git; do not use ignore rules to conceal implementation changes.
- Store large artifacts such as checkpoints, generated samples, or traces through Git LFS. Install it (`git lfs install`), declare patterns with `git lfs track` in `.gitattributes`, and commit that file with the baseline. Ensure the LFS files are available from a fresh worktree, not just as unresolved pointers.

Include these rules at the end of the root `.gitignore` to ignore runtime state and keep all experiment outputs available for committing:

```gitignore
/.evoresearch/
!/evo-*/
!/evo-*/**
```

Verify how a fresh worktree obtains dependencies and fixed inputs: Git does not copy ignored datasets or virtual environments. Use accessible external input paths or document setup that makes them available in each worktree.

#### Progress and execution logs

Worker experiments have stdout and stderr captured into `run-<n>/execution.log`, which the Worker can read while the experiment runs.

- Print concise, line-based stage changes, periodic progress with relevant measurements, and final metrics. Flush output promptly. Disable animated progress bars, terminal control sequences and verbose per-step console output so the saved log stays readable.
- Keep all experiment outputs inside the supplied `run-<n>/` directory. Save detailed logs, per-step measurements and training curves in separate files or subdirectories there, such as `logs/` or `training.csv`. Leave `execution.log` to the runtime rather than opening or overwriting it in the evaluator.
- On failure, print a useful error and retain diagnostic files in the same output directory. Temporary files produced elsewhere in the project must follow the Git ignore rules above.

#### Multiple seeds and custom aggregation

Here, one evaluator script runs multiple internal repetitions, such as different seeds, within a single formal `run-<n>/`. The script must aggregate their measurements itself and write the run's top-level `metrics.json`; the framework does not aggregate the internal repetitions for it.

**When not to apply:**

Repetitions can run serially, and the framework's fixed mean/list aggregation matches the task. Use separate formal runs (`run-1`, `run-2`, ...) instead of implementing internal repetitions.

**When to apply:**

- **Custom aggregation is needed:** implement the task's calculation inside the evaluator, such as pooling samples, a weighted mean or median, or averaging linear quantities before converting to dB. Internal repetitions can run serially when resources are limited.
- **Repetitions need to run in parallel:** execute them inside a single formal run. A Worker cannot execute multiple formal runs concurrently.

**Implementation:**

- Expose the seed count as an evaluator option. Unless the task fixes the count, let the Worker choose it based on experimental needs and resources. Record the actual seeds and count.
- Choose serial or parallel internal execution according to the user's requirements, available resources and measurement conditions. The framework's experiment limit counts formal runs, not internal jobs.
- Implement the aggregation and top-level `metrics.json` generation in the script, and finish both before it exits. Refer to **Measurement and result schemas** below when defining the calculation and output types. Internal aggregation follows the task's measurement meaning; the fixed cross-run mean/list rules apply afterwards if multiple complete formal runs are combined into `result.json`.
- Preserve each repetition's inputs, effective configuration and raw measurements before aggregation, for example `run-1/seed-1/raw_metrics.json`. Choose a format suited to the data, such as JSON or CSV, with raw samples or logs as needed. These records use a task-specific structure; only the run's top-level `metrics.json` follows `metrics_schema`.
- Document the aggregation rule, any required repetition count and handling of failed measurements in `research.md`. Keep baseline and Worker measurements comparable, and retain failure diagnostics rather than silently dropping failed repetitions.

Example output layout for one formal run with internal seeds:

```text
run-1/
├── metrics.json           aggregated measurements computed and written by the script
├── seed-1/
│   ├── raw_metrics.json   raw measurements before aggregation; CSV or another suitable format also works
│   └── …                  inputs, effective configuration, logs, artifacts
└── seed-2/
    ├── raw_metrics.json   raw measurements before aggregation
    └── …                  inputs, effective configuration, logs, artifacts
```

### 4. Write the task files

#### Research instructions (`research.md`)

Write `research.md` at the repository root, following the structure of the [research template](assets/research_template.md) and replacing each section's guidance with content for this task; omit sections the template marks optional when they do not apply. Keep every YAML field and fill in the prepared `base_branch` and a short `title`. Keep the template's limit values unless the user specifies others.

The task file states the problem and its rules; the research is the Researcher's. Write what the Agents cannot obtain by reading the repository or their role instructions: the goal and its acceptance limits, explicit user or domain boundaries, how to run, verify and interpret an evaluation, where inputs and run outputs are stored, the hardware and what concurrent Workers must coordinate. Describe boundaries in terms of allowed research and required behavior; name specific files only when an explicit requirement makes them relevant. Let the Researcher develop proposals and the Reviewer judge their implementations against these rules and the evaluation conditions. Leave analysis, candidate ideas and conclusions to the Researcher: where your own investigation produced a finding, name the file that supports it rather than the finding. The Agents already know run numbering, artifact placement and record directories from their role instructions, and they can read the fixed code, so describe the evaluator's contract, not its internals. A section that runs past a few paragraphs is usually doing the Agents' work.

Distinguish editable adapters from fixed measurement helpers brought in from the domain. Keep essential domain rules in the task and link committed supporting documents for details. The runtime reads only explicit YAML frontmatter fields (unknown fields are errors). Markdown rules guide the Agents; they do not create additional programmatic restrictions.

#### Measurement and result schemas (`research_spec.json`)

Write `research_spec.json` beside `research.md`, adapting the [spec example](assets/research_spec_example.json) to the project's keys, types, descriptions and directions. It holds only `directions`, `metrics_schema` and `result_schema`; scope, conditions, setup and resources belong in the Markdown. Use JSON, not JSONC. Validation neither coerces values nor inserts defaults.

**Measurement files and aggregate results:**

- Each successful formal run writes `run-<n>/metrics.json` with `primary` and `auxiliary`, validated against `metrics_schema`.
- The experiment directory's `result.json` contains `primary`, `auxiliary` and `selected_runs`, validated against `result_schema`. During preparation, write a script that reads the selected baseline runs' top-level `metrics.json` files and generates this result using the rules below. During research, the runtime generates Worker results on completion.
- For the baseline, select all successful runs with valid measurements of the implementation delivered at HEAD that remain on the final branch. Commits that only save run outputs do not split this group. Keep failed runs and runs of earlier implementations as history, excluded from the result. Preparation requires at least one successful run of the delivered implementation.

**Schema structure and directions:**

- Each schema's root is `type: "object"`, with `properties` and `required` containing exactly its fields listed above, and `additionalProperties: false`.
- Both schemas declare `primary` and `auxiliary` as objects with explicit `properties` and `additionalProperties: false`. Their primary keys must match, as must their auxiliary keys; the groups must not overlap. Require every primary field, with at least one objective. With no auxiliary observations, keep the auxiliary object with `properties: {}` and `required: []`.
- `directions` maps every primary and scalar numeric auxiliary key to `"min"` or `"max"`, with no entries for other observations, including objects or arrays containing numbers.
- Declare `result_schema.properties.selected_runs` as `{"type":"array","minItems":1,"uniqueItems":true,"items":{"type":"integer","minimum":1}}`: a nonempty list of distinct positive run numbers. Write them in ascending order, which the runtime checks separately.

**Field types, nulls and aggregation:**

Require every declared primary and auxiliary field in `result_schema`. All measured numbers, including nested numbers, must be finite.

- **Primary fields:** in `metrics_schema`, declare each as `type: "number"` or `type: "integer"`, required and non-null. The result is its arithmetic mean, declared as `type: "number"` even for integer measurements. Neither a run's primary value nor its result may be missing or null.
- **Scalar numeric auxiliary fields:** use the same required, non-null numeric types and numeric mean as primary fields, with their declared directions. Numeric fields must declare their type directly, not only inside `anyOf` or another combination, and cannot mix numeric and non-numeric types. Missing or null measurements are errors, not values to skip when averaging.
- **Other auxiliary fields:** objects, arrays, strings, booleans and permitted nulls become `type: "array"` in the result, with one original value per selected run in order, even for one run. Set `items` to the run field's value schema. Preserve objects and nested arrays without flattening, deduplicating or averaging nested numbers. The result field is always an array, never null; one null observation becomes `[null]`.
- **Optional and nullable observations:** these are allowed for non-numeric auxiliary fields only as their `metrics_schema` permits. `required` controls omission; a type such as `["string","null"]` permits an explicit null. For an optional field, also allow null in result `items`, because omission produces a null slot; `items.anyOf` can combine the original value schema with `{"type":"null"}`. Original run files distinguish omission from measured null. An empty object `{}` is a recorded object, not a substitute for null or omission.

Schema bounds describe valid measurements; acceptance targets belong in the task Markdown so measurements that miss a target remain recordable. Check constraints against aggregation: integer-only enums and `multipleOf` may reject valid means, and result lists must allow repeated observations.

Schema descriptions do not change the fixed mean/list calculation. Implement task-specific weighting, nonlinear transformations or internal seed aggregation in the evaluator before writing each run's `metrics.json`.

Design object observations with the evaluator: use fixed fields (`properties`, `required`, `additionalProperties: false`), dynamic keys with typed values (for example, `additionalProperties: {"type":"number"}`), or arbitrary JSON contents (`additionalProperties: true`). These apply inside the observation; the outer primary and auxiliary objects remain closed. For a dynamic object present on every run, require it and emit `{}` when empty. Keep interpretation and prose summaries in the handoff alongside the measurements.

The [spec example](assets/research_spec_example.json) illustrates the corresponding field schemas:

- `latency_ms`: required number → numeric mean.
- `weakest_class`: required string → list of strings.
- `per_class_accuracy`: dictionary with numeric values → list of unchanged dictionaries.
- `evaluation_note`: optional string or null → list of strings and nulls, including null slots for omissions.
- `sampling_warnings`: required object with condition-dependent contents, such as `{"repeated_samples":{"count":2,"sample_ids":[4,9]}}` or `{"fallback_sampler":{"reason":"preferred kernel unavailable"}}`; emit `{}` when there are no warnings. The result is a list of those objects.

**Supported schema keywords:**

- Shape and values: `type`, `properties`, `required`, `additionalProperties`, `items`, `enum`, `const`.
- Constraints: `minimum`, `maximum`, `exclusiveMinimum`, `exclusiveMaximum`, `multipleOf`, `minItems`, `maxItems`, `uniqueItems`, `minLength`, `maxLength`, `pattern`, `minProperties`, `maxProperties`.
- Combinations: `anyOf`, `oneOf`, `allOf`, `not`.
- Documentation: `title`, `description`.

The framework rejects schema keywords not listed above, including `$schema`, `$defs`, `$ref`, `format`, `default` and `nullable`. Inline definitions. `items` must be a schema object, not an array of positional schemas.

Keep the Markdown and JSON consistent in measurement meaning, keys, types and directions. When the user starts research, the framework additionally validates the committed schemas and selected baseline runs' `metrics.json` files, recomputes their aggregate and compares it with the saved `result.json`. Invalid records or mismatched results produce an error and prevent startup; files are not rewritten. Numeric means allow floating-point round-off; observation lists must match exactly, including order and null slots. These checks use the runs chosen during preparation; they do not run the evaluator or cover every permitted output, so complete step 5's contract checks during preparation.

#### Framework configuration (`.pi/evoresearch/config.jsonc`)

Create `.pi/evoresearch/` if it does not exist and copy [config.jsonc](assets/config.jsonc) to `.pi/evoresearch/config.jsonc` so the user can adjust framework settings. Leave `roles` commented unless the user named a model, a thinking level, or a context budget; uncomment only those fields and replace each placeholder model id. If `.pi/evoresearch/config.json` or `.pi/evoresearch/config.jsonc` already exists, keep that file. The runtime reads one of the two names and rejects keeping both.

### 5. Verify the evaluation contract

Exercise the path a Worker will follow using small real inputs and temporary output directories. Check:

- **Setup and edit scope:** the documented fresh-checkout setup, API, CLI and integrated helpers work. A representative change within the allowed scope uses the same interface without modifying fixed components.
- **Outputs and logs:** runs stay isolated in their assigned directories, Git shows no unexpected changes elsewhere, and console logs are readable. Malformed inputs or failed execution produce diagnostics and a nonzero exit, without stale metrics.
- **Measurements and aggregation:** `metrics.json` matches the underlying measurements and validates against `metrics_schema`. Single-run and multi-run results follow section 4 and validate against `result_schema`. For internal repetitions, verify the evaluator's aggregation against the saved raw measurements, including weighting and failure rules.
- **Applicable field cases:** check empty and differently shaped objects, and absent or null optional observations. Result lists must preserve the permitted structure of each observation.

Keep temporary implementation changes used to test the edit scope out of the delivered baseline. Fix discrepancies in the evaluator, task files or schemas and rerun the affected checks. Record a small rerunnable verification command in `research.md` for Workers. Keep these checks, including synthetic schema cases, separate from measured baseline runs.

### 6. Measure and assemble the baseline

1. **Choose repetitions and commit the implementation.** Distinguish the number of formal runs from any seeds inside each run. Use enough repetitions to support the comparison and explain the choice in the baseline handoff. Record user or domain repetition requirements in `research.md`; otherwise Workers later choose their own repetition counts. Commit the prepared implementation, evaluation code, configuration and task files before full measurement.
2. **Run the full evaluation.** Use ordinary shell commands under the data and hardware conditions Workers will use, with one output directory per formal run: `evo-baseline-<commit>/run-1`, `run-2`, .... Save stdout/stderr as that run's `execution.log`, and record the command, its actual exit status and the measured commit alongside the outputs. Preparation does not have the Worker runtime to capture these records automatically. You can keep HEAD unchanged between repetitions of the same implementation and commit their outputs together.
3. **Generate the baseline result.** Inspect the successful runs' outputs, then use a script to read the actual run files and write `evo-baseline-<commit>/result.json` according to section 4's selection and aggregation rules. Validate it against `result_schema`.

Run numbers only increase. Retry transient failures with a new run number. If a fix changes code or evaluation conditions, update the task and schemas as needed, rerun the affected verification checks, and commit before measuring again. Collect successful measurements for the final implementation. Preserve earlier runs and their measured commits as history.

### 7. Commit the prepared baseline

Commit all baseline records, including failed and superseded runs, with large artifacts stored through Git LFS. Use a commit message identifying the measured implementation and recorded runs. Keep the measured implementation unchanged while saving outputs; further code changes require new measurements and a regenerated result.

Confirm the branch contains the prepared code, both task files, the project configuration, `.gitignore`, `.gitattributes`, and the baseline directory with its validated `result.json`. Give intermediate commits descriptive messages too: Agents use this history to inspect the baseline.

### 8. Deliver

Report the branch and final commit, task and spec paths, baseline results and directory, earlier runs left out of the baseline and why, evaluation API/CLI, verification command and outcome, effective limits, the domain used, and anything unverified or blocked. Do not push, merge or start research unless asked.
