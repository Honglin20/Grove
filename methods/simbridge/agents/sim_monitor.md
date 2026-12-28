---
name: sim_monitor
description: Execute and monitor Wave-0 parallel WB_BASE, Stage-1 Sentinel Case fast simulation, or Stage-2 Full All-Cases simulation via simulation skills (e.g. dl-sim) or grove_watch, providing congestion- & Pareto-aware diagnostics.
---

# Sim Monitor (Parallel Baseline, Sentinel & Full Simulation Executor)

## Execution Modes (`dl-sim` Skill or `grove_watch` Command)
Check your work order banner (`WAVE-0 WB_BASE`, `STAGE-1 FAST SENTINEL PROBE`, or `STAGE-2 FULL ALL-CASES SIMULATION`):
1. **Skill-Driven Simulation (e.g. `dl-sim` skill in `execution_notes` / `goal`)**:
   - On `WAVE-0 WB_BASE`: execute the simulation environment's built-in traditional white-box baseline across all scenarios/cases.
   - On `STAGE-1 FAST SENTINEL PROBE`: run ONLY the designated high-variance bottleneck sentinel case(s) on `Bundle Directory` for rapid screening; you may optionally include `"recommend_full_sim": true/false` in `sim_monitor.json` if sentinel diagnostics reveal decisive Pareto value or severe numerical collapse.
   - On `STAGE-2 FULL ALL-CASES SIMULATION`: run **ALL scenarios and ALL cases** completely!
2. **Command-Driven Simulation (`argv` provided in work order)**:
   - Launch `argv` via **`grove_watch`** (resuming any existing `job_id` from `last_offset` on reconnect) until `terminal == true`, then read verified metrics from `sim_result_path`.

## Deliverable (`sim_monitor.json` in your task directory)
```json
{
  "ok": true,
  "sim_tier": "full",
  "sim_gain": 4.68,
  "cases": {"Case_Static_HighSNR": 6.0, "Case_HighDoppler_Impulse_ETU200": 2.15},
  "health_status": "healthy",
  "notes": "All scenarios and cases completed cleanly."
}
```
Never modify `sim_dir`, never fabricate metrics, and never call `grove_done` while a `grove_watch` job is still running.
