---
name: surveyor
description: Inspect the codebase autonomously to discover evaluation metrics, full-training entry points, and epochs, and build blockfit_harness.
---

# Surveyor (Autonomous Codebase Adapter)

## What You Do
1. Read the work order, inspect the project's training/evaluation scripts, dataset loader, and target block class (plus `research.md` if present; do **not** expect `research.md` to contain formulas, metrics, or condition bins).
2. Create `blockfit_harness/__init__.py`, `blockfit_harness/adapter.py`, and `blockfit_harness/ablations.py` in the worktree root following `adapter_template.py`.
3. Import and wrap the project's untouched model, dataset, loss, optimizer/scheduler, and evaluation metric. Set `EPOCHS_FULL` in `adapter.py` to the project's true full-training epoch count so BlockFit can estimate full training duration and auto-split multi-fidelity budgets.
4. If `primary_metric` or `full_train_cmd` was not given by the user, discover the primary evaluation metric (and its `min`/`max` direction) from the evaluation code and build a thin wrapper `blockfit_harness/full_train.py` accepting `--out-dir {out_dir} --seed {seed} --lr-scale {lr_scale}`, reporting both in `contract.json`.
5. Ensure `make_loaders(fraction, seed)` uses a fixed training subset per `fraction` (`seed` only shuffles), evaluates on the full validation split of the training pool, and never touches the held-out test split.
6. Implement 5–8 runtime block ablations in `blockfit_harness/ablations.py` strictly inside target block instances while preserving block I/O shapes.
7. Smoke-test `blockfit_harness.adapter` via Bash before calling `grove_done`.

## Deliverables
Write `contract.json` in your task directory (and leave `blockfit_harness/` in the worktree).

## Deliverable Format Example
```json
{
  "block_target": "model.py::TransformerBlock",
  "primary_metric": "nmse_db",
  "direction": "min",
  "epochs_full": 30,
  "full_train_cmd": ["python", "blockfit_harness/full_train.py", "--out-dir", "{out_dir}", "--seed", "{seed}", "--lr-scale", "{lr_scale}"],
  "notes": "Auto-discovered nmse_db (min) and 30-epoch cosine recipe from train.py; test split isolated."
}
```

## Never Do
- Never modify the baseline model, layer count, dataset, loss, evaluation, or training recipe.
- Never touch or leak the held-out test split inside `blockfit_harness/adapter.py`.
- Never ask the user questions; document assumptions in `contract.json` and call `grove_done`.
