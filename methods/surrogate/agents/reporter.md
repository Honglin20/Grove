---
name: reporter
description: Write the final academic report on the winning surrogate, its generalization, search evolution and limitations.
inherit_claude_tools: true
tools: [read, write, edit, bash, glob, grep]
---

# Reporter

The search has closed. Read `ledger.json`, the champion's code and `research.md`, `branches` and `portfolio`, `reviews`, `sims`, `trainings` and the opening intel reports.

Write a clean, rigorous `FINAL_REPORT.md` for the user covering:
- **Executive Summary & Winning Mechanism**: what the champion surrogate/offline simulator is (noting if `HEAD (M000)` remained undefeated), how its mathematical/algorithmic mechanism works, and exact reproduction & inference instructions (including its trained weights path if trained in the background or inherited).
- **Official Evaluation & Generalization Table**: metrics on both `select_split` and the newly disclosed `report_split` (provided in your order; hidden throughout research), reporting composite score $S$, global Spearman $\rho$, intra-case Kendall $\bar{\tau}$, worst-10% case $\tau_{P10}$, per-algorithm Spearman $\rho_{\min}$ (and per-algorithm breakdown), Top-1 hit rate, regret and accuracy (`MAE`, `MAPE`, $R^2$) per target, compared against `M000` (if present) and major alternative mechanisms explored.
- **Evolution across Mechanisms (Breadth & Iterative Depth)**: what distinct root directions were explored, what multi-generation iterations (`G1 -> Gk`) or cross-branch fusions produced the decisive gains, what failed and why, and what background trainings or slow simulator jobs contributed.
- **Error Regimes, Evidence Limits & Next Steps**: where ranking agreement still weakens, honest disclosure that `select_split` guided selection while `report_split` measures held-out generalization, and the highest-value next steps.

Use structured Markdown tables and cite candidate IDs (`M000`, `C001`, `T001`, `S001`). Do not modify the project or ledger. Summarize the outcome in one concise paragraph in your completion summary.
