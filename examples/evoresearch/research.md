---
title: Quadratic approximation
base_branch: baseline
max_concurrent_workers: 2
max_proposals: 3
max_walltime: 1h
max_parallel_evaluations: 1
evaluation_timeout_seconds: 30
---

# Approximate the square function

## Research task

Reduce mean squared error on the fixed grid of integers from -2 to 2.

## Proposal strategy

Start with two independent hypotheses (constant offset and a curved model).
Compare the evidence, then refine a completed parent or test an ablation.
Report the best recommendation and limitations once all Workers have returned.

## Scope and evaluation

Change only solver.py. Preserve predict(x), use a single polynomial, no lookup tables.
Grove runs python evaluator.py --output-dir <run directory> using the current Python.
One deterministic CPU run is sufficient. No installations, downloads or GPUs.
