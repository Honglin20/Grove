"""MCP 2.x stdio server exposing Grove scheduling primitives.

Built strictly on ``mcp.server.mcpserver.MCPServer`` and ``ToolError`` (MCP 2.x standard),
sharing the exact ``RuntimeEngine`` kernel with ``grove.cli``.

One user-level entry serves every project via the Codex session cwd or Claude's
``CLAUDE_PROJECT_DIR``. A project-level entry pins the project with ``--project-dir``.
"""

from __future__ import annotations

import argparse
import asyncio
import os
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any, TypeVar

from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError

from grove.runtime.loader import MissingInputError
from grove.runtime.notes import NoteRejectedError
from grove.runtime.run import ActiveRunExistsError, RuntimeEngine, start_error_payload
from grove.runtime.schedule import GroveDoneValidationError
from grove.spec import (
    DEFAULT_WAIT_SECONDS,
    DEFAULT_WATCH_TIMEOUT_SECONDS,
    MAX_WAIT_SECONDS,
    MCP_TOOL_NAMES,
    PACKAGE_VERSION,
    SPEC_VERSION,
    resolve_session_project_dir,
)

_T = TypeVar("_T")

_SERVER_PREAMBLE = (
    "Grove Spec 3.2 atomic scheduling server. "
    "Before every new run call grove_prepare, show the full proposed configuration and end the turn "
    "for explicit user confirmation before writing grove.yml or calling grove_start. "
    "Resume an existing run with grove_start(run_id). "
)
_CODEX_NEXT = (
    "Use spawn_agent for each dispatch with agent_type=agent_name and message=prompt. "
    "Wait for workers with the native agent wait tool. Pass exited task IDs to grove_next. "
    "When only scripts or timers remain call grove_wait, then grove_next. Continue until finished or attention."
)
_BACKGROUND_NEXT = (
    "Drive runs via grove_next + background CLI patrol: "
    "launch dispatched subagents in the background, arm the returned wait_command via Bash with "
    f"run_in_background=true (default patrol window {DEFAULT_WAIT_SECONDS}s, configurable via run.patrol_interval "
    "in grove.yml), and end your turn immediately so the main session stays idle for smooth user chat "
    "(never block the main session on foreground grove_wait). "
)
_WORKER_INSTRUCTIONS = (
    "Background worker subagents execute order.md, optionally monitor child processes via grove_watch, "
    "and MUST call grove_done before ending their turn. "
    "Whenever grove_watch returns terminal == false (must_continue == true), "
    "the subagent MUST NOT end its turn and MUST immediately re-invoke grove_watch."
)


async def _run_engine_call(fn: Callable[[], _T]) -> _T:
    """Execute a synchronous ``RuntimeEngine`` operation on a worker thread and map errors to ``ToolError``."""

    def _guarded() -> _T:
        try:
            return fn()
        except ToolError:
            raise
        except (
            GroveDoneValidationError,
            MissingInputError,
            NoteRejectedError,
            FileNotFoundError,
            ValueError,
            TypeError,
            RuntimeError,
        ) as exc:
            raise ToolError(str(exc)) from exc

    return await asyncio.to_thread(_guarded)


async def _run_start(fn: Callable[[], dict[str, Any]]) -> dict[str, Any]:
    """Like ``_run_engine_call``, but the two refusals a session must act on come back as data, not text."""

    def _guarded() -> dict[str, Any]:
        try:
            return fn()
        except ToolError:
            raise
        except (MissingInputError, ActiveRunExistsError) as exc:
            payload = start_error_payload(exc)
            assert payload is not None
            return {"ok": False, **payload}
        except (
            GroveDoneValidationError,
            NoteRejectedError,
            FileNotFoundError,
            ValueError,
            TypeError,
            RuntimeError,
            LookupError,
            OSError,
        ) as exc:
            raise ToolError(str(exc)) from exc

    return await asyncio.to_thread(_guarded)


def create_mcp_server(
    project_dir: Path | None = None,
    *,
    engine: RuntimeEngine | None = None,
) -> MCPServer:
    """Construct the ``MCPServer("grove")`` instance with all Grove tools."""
    resolved_dir = resolve_session_project_dir(project_dir)
    active_engine = engine if engine is not None else RuntimeEngine(resolved_dir)
    codex = os.environ.get("GROVE_CODEX_HOST") == "1"

    server = MCPServer(
        "grove",
        version=PACKAGE_VERSION,
        description=f"Grove v{PACKAGE_VERSION} (Spec {SPEC_VERSION}) domain-agnostic scheduling server",
        instructions=_SERVER_PREAMBLE + (_CODEX_NEXT + " " if codex else _BACKGROUND_NEXT) + _WORKER_INSTRUCTIONS,
    )

    @server.tool(
        name="grove_prepare",
        description=(
            "Omit method (or pass empty string) for a read-only catalog of all available built-in and "
            "project-local methods with their description, when_to_use scenarios, constraints, and "
            "recommended_max_parallel. Pass a method name or path to compile its native roles into this "
            "project and return inputs_schema, description, when_to_use, constraints, recommended_max_parallel, "
            "notes_policy, existing_config, agents, and agents_refreshed without writing grove.yml or "
            "starting a run. Always show the proposal and wait for explicit confirmation before grove_start."
        ),
    )
    async def grove_prepare(method: str | None = None) -> dict[str, Any]:
        return await _run_start(lambda: active_engine.prepare(method))

    @server.tool(
        name="grove_start",
        description=(
            "For a new run, pass confirmed=true ONLY after the user explicitly approved the final proposal "
            "in a later turn and the skill's agent checkpoint passed. Otherwise returns confirmation_required. "
            "Resuming with run_id needs no confirmation. "
            "Validate grove.yml and method inputs, compile the method's role files into this project, "
            "initialize a new run (or resume an existing non-terminal run_id; a project holds one active "
            "run, so starting while one exists is refused), ensure the read-only Web dashboard is online, "
            "and return {run_id, status, method, dashboard_url, headline, agents, agents_refreshed, notes?}. "
            "agents_refreshed is true when role files were just (re)written: run the agent checkpoint "
            "from the skill before the first dispatch. Refusals come back as data: "
            "{ok: false, error: 'missing_inputs', missing_inputs: {name: question}} asks the user, and "
            "{ok: false, error: 'active_run_exists', run_id, status} names the run to resume or stop."
        ),
    )
    async def grove_start(run_id: str | None = None, confirmed: bool = False) -> dict[str, Any]:
        if not (run_id or "").strip() and not confirmed:
            return {
                "ok": False,
                "error": "confirmation_required",
                "instruction": "Call grove_prepare, show the full configuration and wait for explicit user approval.",
            }
        return await _run_start(lambda: active_engine.start_or_resume(run_id))

    @server.tool(
        name="grove_next",
        description=(
            "Reconcile finished background jobs and stale subagents, reclaim any subagents in exited that "
            "terminated without calling grove_done, deliver pending events synchronously to the method state "
            "machine, launch ready script tasks, claim up to max_parallel agent work orders, and return "
            "{run_id, status, dispatch, spawn_waiter, wait_needed, waiter_alive, patrol_seconds, wait_command?, "
            "headline?, active_summary?, attention?, finished?, instruction}. "
            + (_CODEX_NEXT if codex else (
                "Always follow the returned instruction: launch dispatched tasks in the background, arm wait_command "
                "via Bash with run_in_background=true when wait_needed and not waiter_alive, and end your turn "
                "immediately so the main session stays idle for user chat."
            ))
        ),
    )
    async def grove_next(
        run_id: str | None = None,
        exited: list[str] | None = None,
    ) -> dict[str, Any]:
        result = await _run_engine_call(
            lambda: active_engine.next_step(run_id, exited=tuple(exited or ()))
        )
        if codex and result.get("status") in ("running", "stalled") and not result.get("attention"):
            result["instruction"] = _CODEX_NEXT
            for item in result["dispatch"]:
                order = (resolved_dir / item["order_path"]).as_posix()
                reader = "Get-Content -LiteralPath" if os.name == "nt" else "cat"
                quoted = order.replace("'", "''" if os.name == "nt" else "'\"'\"'")
                item["prompt"] = (
                    f"grove-work-order: {order}\nFirst run only: {reader} '{quoted}'\n"
                    "Execute this order and call grove_done before ending your response."
                )
        return result

    @server.tool(
        name="grove_done",
        description=(
            "Verify non-empty task deliverables and confirm zero active grove_watch child processes remain, "
            "commit an isolated Git worktree snapshot and unified patch if workdir is enabled, and advance "
            "the run state machine immediately. If grove_done raises an error for missing/empty deliverables "
            "or still-running watched child processes, fix the issue in the same turn and call grove_done again."
        ),
    )
    async def grove_done(
        run_id: str,
        task_id: str,
        dispatch: int,
        status: str = "ok",
        summary: str = "",
    ) -> dict[str, Any]:
        return await _run_engine_call(
            lambda: active_engine.complete_task(
                run_id,
                task_id,
                dispatch,
                status=status,
                summary=summary,
            )
        )

    @server.tool(
        name="grove_wait",
        description="Wait for a run change. On timeout continue monitoring. On change call grove_next." if codex else (
            "Block zero-token on background script completion, running subagent progress, failure, or stall "
            f"backoff wakeup for run_id (default: run.patrol_interval or {DEFAULT_WAIT_SECONDS}s, up to "
            f"{MAX_WAIT_SECONDS}s per window). Intended for dedicated grove-waiter subagents or fallback hosts "
            "without background shell commands (foreground main sessions should launch wait_command via Bash "
            "with run_in_background=true instead so user chat stays unblocked). Inspect the returned JSON payload: "
            "when terminal == false (must_continue == true), summarize semantic progress from active_summary / "
            "headline (never raw task IDs like t-0001) and continue monitoring until terminal == true."
        ),
    )
    async def grove_wait(
        run_id: str,
        seconds: int | None = None,
    ) -> dict[str, Any]:
        result = await _run_engine_call(
            lambda: active_engine.wait_for_change(run_id, seconds=seconds)
        )
        if codex and not result["terminal"]:
            result["instruction"] = "Check progress and call grove_wait again until the run changes."
        return result

    @server.tool(
        name="grove_watch",
        description=(
            "Spawn a detached managed child process (pass argv on first call) or continue streaming real-time "
            "output from byte cursor from_offset (pass job_id and from_offset=next_offset), returning early on "
            "until_regex, fail_regex, idle_timeout, process exit, or window timeout. Pass kill=True with job_id "
            "to terminate the process group cleanly. MANDATORY ANTI-DROP CONTINUATION CONTRACT: Whenever the "
            "returned payload has terminal == false (must_continue == true, e.g. event == 'window_timeout' or "
            "event == 'until_matched' when continuing execution), you MUST NOT end your response turn; you MUST "
            "immediately invoke grove_watch again with job_id and from_offset=next_offset, or pass kill=True "
            "to terminate the child process before calling grove_done."
        ),
    )
    async def grove_watch(
        run_id: str,
        task_id: str,
        job_id: str | None = None,
        argv: list[str] | None = None,
        cwd: str | None = None,
        env: dict[str, str] | None = None,
        resources: dict[str, int] | None = None,
        from_offset: int = 0,
        until_regex: list[str] | str | None = None,
        fail_regex: list[str] | str | None = None,
        idle_timeout: str | float | None = None,
        timeout: int = DEFAULT_WATCH_TIMEOUT_SECONDS,
        kill: bool = False,
    ) -> dict[str, Any]:
        return await _run_engine_call(
            lambda: active_engine.watch_subprocess(
                run_id,
                task_id,
                job_id=job_id,
                argv=argv,
                cwd=cwd,
                env=env,
                resources=resources,
                from_offset=from_offset,
                until_regex=until_regex,
                fail_regex=fail_regex,
                idle_timeout=idle_timeout,
                timeout=timeout,
                kill=kill,
            )
        )

    @server.tool(
        name="grove_note",
        description=(
            "Inject a runtime user Note event into an active run (when the method manifest specifies "
            "notes: accept) and immediately advance the state machine."
        ),
    )
    async def grove_note(run_id: str, text: str) -> dict[str, Any]:
        return await _run_engine_call(lambda: active_engine.add_note(run_id, text))

    @server.tool(
        name="grove_status",
        description=(
            "Inspect run lifecycle status, four-dimensional runtime accounting metrics "
            "(wall_seconds, active_seconds, agent_seconds, resource_seconds), task counts, "
            "in-flight tasks, and Web dashboard URL."
        ),
    )
    async def grove_status(run_id: str | None = None) -> dict[str, Any]:
        return await _run_engine_call(lambda: active_engine.get_status(run_id))

    @server.tool(
        name="grove_control",
        description=(
            "Control an active run. action='stop' (default) permanently stops the run (terminal transition; "
            "cannot be resumed) and defaults to jobs='kill' to terminate active background processes cleanly "
            "and release leased resources (pass jobs='wait' only to let active processes finish on their own). "
            "action='yield' keeps the run active and releases the Stop hook for this turn so the session can "
            "hand control back to the user (e.g. during an agent checkpoint) until the next grove_start/next/wait."
        ),
    )
    async def grove_control(
        run_id: str,
        action: str = "stop",
        jobs: str = "kill",
    ) -> dict[str, Any]:
        return await _run_engine_call(
            lambda: active_engine.control_run(run_id, action=action, jobs=jobs)
        )

    return server


def run_stdio_server(project_dir: Path | None = None) -> int:
    """Launch the blocking MCP 2.x stdio server for ``project_dir``."""
    server = create_mcp_server(project_dir)
    server.run(transport="stdio")
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m grove.mcp")
    parser.add_argument(
        "--project-dir",
        type=Path,
        default=None,
        help="Project directory containing grove.yml (default: $CLAUDE_PROJECT_DIR, else the working directory)",
    )
    args = parser.parse_args(list(argv) if argv is not None else None)
    return run_stdio_server(args.project_dir)


if __name__ == "__main__":
    raise SystemExit(main())


__all__ = [
    "MCP_TOOL_NAMES",
    "MCPServer",
    "ToolError",
    "create_mcp_server",
    "main",
    "run_stdio_server",
]
