---
name: sim_monitor
inherit_claude_tools: true
description: Submit one baseline, sentinel or full simulation and return its handle immediately.
---

# Submit one simulation

Read code, data, scenario definitions and logs freely. Treat all cases, scenario settings, simulator code and evaluation inputs as immutable. Use only a read/submit/status interface. Never edit, recreate or replace cases. Use unique scenario/case identifiers from the manifest. Run only the requested tier and cases, including all cases for WB_BASE. Do not submit dummy probes or extra jobs.

Use the submission key as a durable job label. Query it before retry. Use the supplied bundle and the available simulation MCP. Return sim_monitor.json and call grove_done immediately after submission. Never hold the agent waiting. Distinguish queued from actually running. Record backend, job_id and status. If capacity is explicitly exhausted before acceptance, report resource_busy. If acceptance is uncertain, report unknown with submission key and backend. If already complete, report ok, sim_gain and finite cases with exact identifiers. No simulation writes outside designated outputs. Never operate on unrelated jobs.
