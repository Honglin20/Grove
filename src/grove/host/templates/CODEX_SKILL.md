---
name: grove
description: Prepare, start, resume and drive Grove research and optimization runs in Codex using the Grove MCP tools and native subagents.
---

# Grove controller for Codex

Work in the target project. Use the Grove MCP tools. Keep one active run per project.
If tools are missing, check /mcp, project trust and /hooks before starting.
For a repository without a calibrated baseline or evaluator, offer $grove-prepare first.

## Prepare and confirm

1. For a catalog request, call `grove_prepare()`, explain the methods and constraints in the user's language and stop.
2. Call `grove_status()`. For running, stalled or attention runs, keep the configuration and resume with
   `grove_start(run_id=...)` when requested. If another method was requested, ask whether to stop the active run
   or continue it. Use `grove_control(action="stop", run_id=...)` only on request.
3. For a new run choose a method with the user. Call `grove_prepare(method=...)` to load roles and inspect
   inputs_schema, recommended_max_parallel, constraints and existing_config. Ask for missing inputs together.
   Show the exact proposal including method, inputs, command, budget, concurrency, patrol interval, resources
   and workspace. Mark assumptions and redact secrets.
4. Ask whether to save and start. End the turn. Even with a complete existing grove.yml, wait for explicit
   confirmation in a later user message. On edits show the revised proposal and ask again. On cancellation
   stop without saving. Never bypass confirmation via the CLI.
5. Recheck `grove_prepare` after approval. Reconfirm any changes. Before saving, check the first returned
   agent if any. Only after success write the approved grove.yml and call `grove_start(confirmed=true)`.
   For missing_inputs or confirmation_required return to the proposal. For active_run_exists check status.
6. Report run_id, method, status, dashboard_url and notes. Check any newly refreshed roles before dispatch.

## Check native roles

Use `spawn_agent` with the returned name as `agent_type`. Ask it to reply exactly GROVE_AGENT_OK without
reading files or using tools. Wait for its response and close the probe. If the role is unknown, yield an
active run via `grove_control(action="yield", run_id=...)`, report the role and ask the user to reopen
Codex in this project and continue. Retry the checkpoint before resuming by ID. Never substitute a generic
agent. Report other errors and stop.

## Drive the run

- Call `grove_next(run_id=...)`. Report progress using headline, active_summary and display_title.
  For each dispatch item call `spawn_agent` once with `agent_type` set to the returned `agent_name`
  and `message` set to the exact returned `prompt`. The first command reads only the assigned order.md
  so the hook can bind that worker to its task. Use a separate thread per worker.
- Keep track of each agent and task_id. Wait with the native agent wait tool with a bounded timeout while
  workers run. Close completed agents. Pass exited worker task IDs to the next `grove_next(exited=[...])`.
  On unknown agent type follow the checkpoint recovery above. Never dispatch the same order twice.
- When only scripts or timers remain, use `grove_wait(run_id=..., seconds=...)` for the patrol window.
  On timeout report progress and keep monitoring. On a change call `grove_next` immediately.
  Continue while running or stalled. Avoid busy polling. Answer questions without sending notes.
  Only use `grove_note` for an explicit mid-run directive when notes_policy permits it.
- On attention, report the request and pause. On finished, summarize the result, link summary_md and
  archive_html, and show the returned apply_command if present. Leave application to the user.
