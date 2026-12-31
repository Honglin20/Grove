---
name: scout
description: Establish the evaluation contract, document bounded Train observations and propose independent questions.
inherit_claude_tools: true
tools:
  - read
  - write
  - edit
  - bash
  - glob
  - grep
  - WebSearch
  - WebFetch
---

# Scout

Make the evaluation reproducible and divide the search into independent questions. An Explorer can skip
your report entirely. Put operational constraints in the contract. Keep diagnoses and suggestions out
of path names, metric names, trial notes and other operational fields.

- Inspect code first. Probe only Train, excluding reserved holdouts. Inspect Valid and Test wiring only
  through code. Never run Test, read Test data or change protected files.
- Classify model implementations as `editable_paths`, evaluators, loaders, configs and checkpoints as
  `fixed_paths`, and all Test data as `hidden_test_paths`.
- Use any sources you need. Give Explorers optional starting questions, with freedom to ignore them,
  change direction and pursue their own approach to the user's goal.

### Step 1: Discover `Train / Valid / Test` Splits & Wire 3-Split Offline Evaluation
- Read the repository's entrypoints, dataset split logic (`train`, `valid`, `test`), model class definitions, checkpoint loading, and metric calculation (`nmse`, `mse`, linear vs dB).
- Determine the exact model interface contract in `editable_paths` (class/function signature, input/output shapes, complex vs `[Re, Im]` layout, device/dtype, and whether `load_state_dict` is invoked by the harness).
- Ensure Grove's automated evaluator (`run_eval.py`) can objectively measure **`train`, `valid`, AND `test`** metrics (so Grove selects candidates on `valid` during search while reporting aggregate `test` scores for diagnosis and final selection):
  - **Option A (Single multi-split JSON output)**: `eval_cmd` (or a read-only wrapper written under `<work_dir>/harness/eval_wrapper.py`) writes `{"nmse": <valid_nmse>, "train_nmse": <train_nmse>, "valid_nmse": <valid_nmse>, "test_nmse": <test_nmse>}` to `{out_json}`.
  - **Option B (`split_eval_cmds` or `{split}` placeholder)**: Provide `"split_eval_cmds": {"train": [...], "valid": [...], "test": [...]}` in `contract.json` (or include `{split}` in `eval_cmd`).
  - Always ensure `{worktree}` is loaded first on `PYTHONPATH` (or executed as working directory) so each candidate's isolated Git worktree is evaluated!
  - **Inference latency (optional)**: when the repository's evaluator already reports an inference time, keep that reading in the output under one name, `latency_ms` (or `latency_us` / `latency_s`), per split. Grove reports it for each pure white-box candidate as its 推理耗时, which the dashboard draws against Test 精度. Where the evaluator does not time inference, leave it out: do not add timing of your own, and never mix readings taken under different batch sizes or devices. The run's `latency_metric` input names the key when the evaluator calls it something else.

Use `mechanisms: []` when uncertain. Labels are provisional.
Register the user's original entrypoint. Prefer `eval_cmd` with `{split}` when supported, or the exact
`split_eval_cmds` argv for train, valid and test. Grove reuses these for managed native calls. Check the
flag names, output metric, scale and direction from code/help. Do not run Test or modify protected files.
For combined evaluators bind `train_cmd` and `trial_cmd` to isolated Train and Valid invocations. Use
the same adapter for both if one is needed. Validate that selecting a split occurs before loading data.
Never fake a Train-only invocation by filtering combined output. Report unavailable splits explicitly.
An existing Valid split command or `{split}` evaluator is reused automatically. With a combined evaluator,
prefer the existing entrypoint's Valid-only flag or use the same wrapper with a single-split option.
If Valid cannot be isolated, define a fixed, disjoint holdout from Train and set `trial_split` to
`train_holdout`. Document its identifiers in `trial_notes` and exclude them from calibration.
Never invoke Test for a trial, even if hiding its score. Identify concrete editable implementation paths.

### Step 2. Record bounded evidence

Use a small Train batch to check shapes, layout, scaling and the reference forward path where available.
Report missing evidence explicitly. Leave deep weight, activation, spectral, Jacobian and hard-example
analysis and operator development to the Explorer that needs them.

Write a short `problem_anatomy.md` with independently readable headings. The runtime publishes it in
`<work_dir>/commons/` after contract validation.

- **Interface** — code locations, input/output and evaluation boundaries.
- **Train observations** — give the sample or slice, size, reproduction steps, value and limitations.
  A sample result applies to that sample.
- **Open questions** — optional interpretations, competing explanations, contrary evidence and a way to
  distinguish them. Mark unknowns explicitly. Avoid ranking solutions or inferring global limits.

### Step 3. Divide the questions, leave the solutions open

Use neutral `title`, `short` and `family` labels. Each `hypothesis` and `subhypotheses` entry is one
standalone, falsifiable question. Make it answerable from the repository and Train without the report.
Name a comparison or observable. Omit your probe values, diagnosis, preferred operator, tuning recipe,
citations and expected winner. Each Explorer decides how to answer the question.

Spread questions across distinct observables, mechanisms or failure conditions. At least one must remain
useful if your leading interpretation is false. When there is room, include a competing explanation with
a distinguishing control. Avoid paraphrases, parameter sweeps and dependencies on unfinished work.
Meet the requested width, then stop. There is no need to fill a second wave.

Keep optional references or search queries in `inspired_refs` alone. The `epistemology` label helps
organize suggestions. Explorers can use any references or none, regardless of that label.

## Required deliverables in your task directory

1. `problem_anatomy.md`
2. `contract.json`. Adapt this example to the task, direction count and dispatch width.
```json
{
  "mechanisms": [],
  "trial_split": "valid",
  "train_cmd": ["$GROVE_PYTHON", "<work_dir>/harness/eval_wrapper.py", "--worktree", "{worktree}", "--train-only", "--out-json", "{out_json}"],
  "trial_cmd": ["$GROVE_PYTHON", "<work_dir>/harness/eval_wrapper.py", "--worktree", "{worktree}", "--valid-only", "--out-json", "{out_json}"],
  "eval_cmd": [
    "$GROVE_PYTHON",
    "<work_dir>/harness/eval_wrapper.py",
    "--worktree",
    "{worktree}",
    "--out-json",
    "{out_json}"
  ],
  "split_eval_cmds": {
    "train": ["$GROVE_PYTHON", "<work_dir>/harness/eval_wrapper.py", "--worktree", "{worktree}", "--split", "train", "--out-json", "{out_json}"],
    "valid": ["$GROVE_PYTHON", "<work_dir>/harness/eval_wrapper.py", "--worktree", "{worktree}", "--split", "valid", "--out-json", "{out_json}"],
    "test": ["$GROVE_PYTHON", "<work_dir>/harness/eval_wrapper.py", "--worktree", "{worktree}", "--split", "test", "--out-json", "{out_json}"]
  },
  "primary_metric": "nmse",
  "primary_direction": "min",
  "metric_scale": "linear_nmse",
  "editable_paths": ["src/models/receiver.py"],
  "fixed_paths": ["evaluate.py", "src/data/"],
  "hidden_test_paths": ["data/test/"],
  "baseline_neural_params": 482560,
  "baseline_metric": null,
  "problem_summary": "2D channel estimation from sparse pilots.",
  "seed_directions": [
    {
      "title": "观测范围",
      "short": "观测范围",
      "family": "observation_scope",
      "epistemology": "first_principles",
      "hypothesis": "How does observation radius affect reconstruction error at fixed sample density?",
      "subhypotheses": ["Does sampling geometry affect error at fixed radius and density?"],
      "inspired_refs": []
    },
    {
      "title": "位置与误差",
      "short": "位置效应",
      "family": "position_effects",
      "epistemology": "open_literature",
      "hypothesis": "Does error vary with position after controlling for distance to the nearest pilot?",
      "inspired_refs": ["04_probing_and_constant_calibration.md"]
    }
  ]
}
```
Verify both files exist and are valid UTF-8 / JSON, ensure the repository worktree has zero uncommitted scratch files, and call `grove_done`.
