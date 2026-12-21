---
title: "Short research name for display"
base_branch: "evo-baseline- followed by the original project HEAD's first seven hexadecimal characters"
max_concurrent_workers: 8 # Accepted, unfinished Workers at once; keep unless the user specifies another limit.
max_proposals: null # Total Workers the Researcher may launch.
max_walltime: null # Time for launching Workers since the research first started, e.g. 12h or 1h30min.
max_parallel_evaluations: null # Maximum experiments that can run in parallel; null means the same as max_concurrent_workers.
evaluation_timeout_seconds: null # Execution time limit for one experiment; null means no limit.
# Keep every field. Use null for unspecified budgets and timeouts.
---

# Short title describing the concrete research task

This file is the research Agents' description of the task: the Researcher reads it to develop proposals, Workers to implement and evaluate them, the Reviewer to check them. It states the problem, the rules and the interface; the analysis and the ideas are theirs. Write facts the Agents cannot read from the repository, and rules.

## Research task

Describe the concrete problem and the project context needed to understand it. Include the user's own initial ideas when given, marked as hypotheses.

### Goal

State what this research should improve or achieve in the target project.

## Proposal strategy

Core principle: Describe how the Researcher should develop and evaluate proposals—the meta-level strategy—not what specific changes to try.

- the investigation expected before a proposal: analyze the project and relevant work, use quantitative evidence to form and verify hypotheses;
- what a proposal must convey: starting point, intended change, hypothesis, what could falsify it, and how the experiment tests it;
- when the effect direction of a parameter is uncertain, explore both directions deliberately rather than guessing;
- the balance between exploring different ideas and deepening promising ones, and when to refine, compare or drop a direction.

Carry the domain's proposal-development guidance here, adapting it to the current project. Without a domain or a stated preference, default to broad exploration and let results guide whether to invest deeper or try new directions.

### Guarding against Goodhart's Law

Make clear that the metrics serve the goal: a better score does not necessarily mean a better solution, and the research should not chase metric gains for their own sake. When judging completed Workers and deciding what to build on, the Researcher should ask whether a gain is reliable rather than run-to-run variation or chance, and whether it advances the goal rather than only what the metric rewards. Express this in terms of this task's goal and metrics, without adding objectives or constraints.

## Objectives and observations

### Primary objectives

Describe each objective in a bullet, including its output key in backticks, its optimization direction and how it is measured. The Research spec declares the same key in `directions` and in both schemas.

### Auxiliary observables

Write one bullet per additional measurement or observation with its output key in backticks and what it tells the reader; for numeric observations, say whether lower or higher is preferable and record the same in the spec's `directions`. Omit this subsection when none are needed.

## Modification scope

State the research boundaries explicitly required by the user or domain, at the level of capabilities and behavior. Do not invent a file-by-file allowlist or implementation plan; name a specific path only when an explicit requirement applies to it. The Researcher develops proposals within these boundaries, and the Reviewer judges actual changes against the task and evaluation conditions. Omit this section if there are no additional task-specific boundaries.

## Evaluation

### Method

Name the prepared evaluation API, where it lives and how to call it, the fixed comparison conditions (data, splits, seed policy), any explicit repetition requirements, and how raw measurements within one run become metric values. Leave the run count to the Worker when no requirement applies; the baseline's run count alone is not a requirement. The Agents can read the code: describe the contract, not the internals.

Give the full-evaluation command with its output-directory argument shown as the Worker's run directory (for example `--output-dir evo-<worker-id>/run-<n>/`), and the cheaper verification command Workers may use to check the interface before a formal run.

### Inputs and environment

Record the fixed inputs (paths and how a fresh worktree obtains them), dependency setup, activation commands and environment variables the experiment needs, as ordinary shell instructions the Worker runs before implementation. Omit this subsection when nothing is needed.

### Outputs

Name the other files the command writes beside `metrics.json` (logs, checkpoints, raw samples) and anything Workers should inspect after a run.

### Resources and coordination

Describe the available hardware, how a Worker chooses and exposes a device before a formal run (commands and environment variables), and what the Researcher must coordinate or assign across concurrent Workers. Omit when irrelevant.
