"""The argument grammar of every command: the flags it takes, and how a value that is given several
times, or as JSON, is read."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any

from grove.spec import (
    DEFAULT_WAIT_SECONDS,
    DEFAULT_WATCH_TIMEOUT_SECONDS,
    INSTALL_SCOPE_PROJECT,
    INSTALL_SCOPE_USER,
    HostName,
)


def add_common_project_args(parser: argparse.ArgumentParser, *, with_json: bool = True) -> None:
    parser.add_argument(
        "--project-dir",
        type=Path,
        default=None,
        help="Target project directory containing grove.yml (default: current project directory)",
    )
    if with_json:
        parser.add_argument("--json", action="store_true", help="Emit machine-readable JSON output")


def add_session_project_arg(parser: argparse.ArgumentParser, *, help_tail: str) -> None:
    """``--project-dir`` for commands a host spawns for a session: the host names the project itself."""
    parser.add_argument(
        "--project-dir",
        type=Path,
        default=None,
        help=f"Project directory containing grove.yml (default: $CLAUDE_PROJECT_DIR, else {help_tail})",
    )


class EnvMapAction(argparse.Action):
    """Parse repeatable ``KEY=VALUE`` items or JSON object strings into ``dict[str, str]``."""

    def __call__(
        self,
        parser: argparse.ArgumentParser,
        namespace: argparse.Namespace,
        values: Any,
        option_string: str | None = None,
    ) -> None:
        raw = str(values)
        current: dict[str, str] = dict(getattr(namespace, self.dest, None) or {})
        stripped = raw.strip()
        if stripped.startswith("{"):
            try:
                loaded = json.loads(stripped)
            except json.JSONDecodeError as exc:
                raise argparse.ArgumentError(self, f"invalid JSON mapping: {exc}") from exc
            if not isinstance(loaded, dict):
                raise argparse.ArgumentError(self, "JSON value for --env must be an object")
            for k, v in loaded.items():
                if not isinstance(k, str) or not k.strip() or "=" in k or "\x00" in k:
                    raise argparse.ArgumentError(self, f"invalid env key {k!r}")
                if not isinstance(v, str) or "\x00" in v:
                    raise argparse.ArgumentError(self, f"env value for {k!r} must be a string")
                current[k.strip()] = v
        else:
            if "=" not in raw:
                raise argparse.ArgumentError(self, f"expected KEY=VALUE or JSON object, got {raw!r}")
            key, val = raw.split("=", 1)
            key = key.strip()
            if not key or "\x00" in key or "\x00" in val:
                raise argparse.ArgumentError(self, f"invalid KEY=VALUE pair {raw!r}")
            current[key] = val
        setattr(namespace, self.dest, current)


class ResourcesMapAction(argparse.Action):
    """Parse repeatable ``POOL=COUNT`` items or JSON object strings into ``dict[str, int]``."""

    def __call__(
        self,
        parser: argparse.ArgumentParser,
        namespace: argparse.Namespace,
        values: Any,
        option_string: str | None = None,
    ) -> None:
        raw = str(values).strip()
        current: dict[str, int] = dict(getattr(namespace, self.dest, None) or {})
        if raw.startswith("{"):
            try:
                loaded = json.loads(raw)
            except json.JSONDecodeError as exc:
                raise argparse.ArgumentError(self, f"invalid JSON mapping: {exc}") from exc
            if not isinstance(loaded, dict):
                raise argparse.ArgumentError(self, "JSON value for --resources must be an object")
            for pool, count in loaded.items():
                if not isinstance(pool, str) or not pool.strip():
                    raise argparse.ArgumentError(self, f"invalid pool name {pool!r}")
                if isinstance(count, bool) or not isinstance(count, int) or count < 1:
                    raise argparse.ArgumentError(self, f"resource count for {pool!r} must be integer >= 1")
                current[pool.strip()] = count
        else:
            if "=" not in raw:
                raise argparse.ArgumentError(self, f"expected POOL=COUNT or JSON object, got {raw!r}")
            pool, count_str = raw.split("=", 1)
            pool = pool.strip()
            if not pool:
                raise argparse.ArgumentError(self, f"invalid POOL=COUNT pair {raw!r}")
            try:
                count_val = int(count_str.strip())
            except ValueError as exc:
                raise argparse.ArgumentError(self, f"resource count for {pool!r} must be an integer") from exc
            if count_val < 1:
                raise argparse.ArgumentError(self, f"resource count for {pool!r} must be >= 1")
            current[pool] = count_val
        setattr(namespace, self.dest, current)


class RemainderStripDoubleDashAction(argparse.Action):
    """Capture ``argparse.REMAINDER`` tokens while stripping a single leading ``'--'`` separator."""

    def __call__(
        self,
        parser: argparse.ArgumentParser,
        namespace: argparse.Namespace,
        values: Any,
        option_string: str | None = None,
    ) -> None:
        tokens = list(values) if values is not None else []
        if tokens and tokens[0] == "--":
            tokens = tokens[1:]
        setattr(namespace, self.dest, tokens)


def cfg_install(p: argparse.ArgumentParser) -> None:
    add_common_project_args(p)
    p.add_argument(
        "--host",
        choices=[h.value for h in HostName],
        default=None,
        help="Host environment adapter (auto-detected when omitted)",
    )
    p.add_argument(
        "--scope",
        choices=[INSTALL_SCOPE_USER, INSTALL_SCOPE_PROJECT],
        default=None,
        help=(
            "user: install once for every project (the default for Claude Code and Codex); "
            "project: install into --project-dir (the default for the other hosts)"
        ),
    )
    p.add_argument(
        "--method",
        default=None,
        help="Method name or path whose role files to install into the project (project scope only)",
    )


def cfg_prepare(p: argparse.ArgumentParser) -> None:
    add_common_project_args(p)
    p.add_argument(
        "method",
        nargs="?",
        default=None,
        help="Method name or path to prepare (omit to list all available methods and recommended scenarios)",
    )


def cfg_start(p: argparse.ArgumentParser) -> None:
    add_common_project_args(p)
    p.add_argument("run_id", nargs="?", default=None, help="Existing run_id to resume (omit to create new run)")


def cfg_next(p: argparse.ArgumentParser) -> None:
    add_common_project_args(p)
    p.add_argument("--run-id", default=None, help="Target run_id (optional when single active run exists)")
    p.add_argument(
        "--exited",
        nargs="*",
        default=[],
        help="Task IDs of subagents that exited since the previous poll",
    )


def cfg_done(p: argparse.ArgumentParser) -> None:
    add_common_project_args(p)
    p.add_argument("--run-id", required=True, help="Run identifier from order.md")
    p.add_argument("--task-id", required=True, help="Task identifier from order.md")
    p.add_argument("--dispatch", required=True, type=int, help="Dispatch sequence number from order.md")
    p.add_argument("--status", choices=["ok", "failed"], default="ok", help="Completion status")
    p.add_argument("--summary", default="", help="Concise one-line summary of work or failure reason")


def cfg_wait(p: argparse.ArgumentParser) -> None:
    add_common_project_args(p)
    p.add_argument("--run-id", required=True, help="Run identifier to monitor")
    p.add_argument(
        "--seconds",
        type=int,
        default=None,
        help=(
            f"Patrol / blocking window in seconds "
            f"(default: run.patrol_interval from grove.yml or {DEFAULT_WAIT_SECONDS}, max: 1200)"
        ),
    )


def cfg_watch(p: argparse.ArgumentParser) -> None:
    add_common_project_args(p)
    p.add_argument("--run-id", required=True, help="Run identifier")
    p.add_argument("--task-id", required=True, help="Owning task identifier")
    p.add_argument("--job-id", default=None, help="Existing managed job_id for continuation or termination")
    p.add_argument("--cwd", default=None, help="Working directory for newly spawned process")
    p.add_argument(
        "--env",
        action=EnvMapAction,
        default=None,
        metavar="KEY=VALUE|JSON",
        help="Environment variable override (repeatable KEY=VALUE or JSON object)",
    )
    p.add_argument(
        "--resources",
        action=ResourcesMapAction,
        default=None,
        metavar="POOL=COUNT|JSON",
        help="Resource token lease request (repeatable POOL=COUNT or JSON object)",
    )
    p.add_argument("--from-offset", type=int, default=0, help="Byte cursor offset for log continuation")
    p.add_argument("--until-regex", action="append", default=None, help="Return early when stdout/stderr matches")
    p.add_argument("--fail-regex", action="append", default=None, help="Abort process group when output matches")
    p.add_argument("--idle-timeout", default=None, help="Abort process group on output silence (e.g. 20m)")
    p.add_argument(
        "--timeout",
        type=int,
        default=DEFAULT_WATCH_TIMEOUT_SECONDS,
        help=f"Long-poll window seconds (default: {DEFAULT_WATCH_TIMEOUT_SECONDS})",
    )
    p.add_argument("--kill", action="store_true", help="Terminate the watched managed job")
    p.add_argument(
        "argv",
        nargs=argparse.REMAINDER,
        action=RemainderStripDoubleDashAction,
        default=[],
        help="Command argv when spawning a new watched job (optional leading '--' is stripped)",
    )


def cfg_note(p: argparse.ArgumentParser) -> None:
    add_common_project_args(p)
    p.add_argument("--run-id", required=True, help="Target run identifier")
    p.add_argument("text", help="Natural-language note injected into the running method")


def cfg_status(p: argparse.ArgumentParser) -> None:
    add_common_project_args(p)
    p.add_argument("run_id", nargs="?", default=None, help="Optional run identifier")


def cfg_control(p: argparse.ArgumentParser) -> None:
    add_common_project_args(p)
    p.add_argument("--run-id", required=True, help="Target run identifier")
    p.add_argument("--action", choices=["stop", "yield"], default="stop", help="Control action")
    p.add_argument(
        "--jobs",
        choices=["wait", "kill"],
        default="kill",
        help="How to handle active background jobs when stopping (default: kill)",
    )


def cfg_serve(p: argparse.ArgumentParser) -> None:
    add_common_project_args(p, with_json=False)
    p.add_argument("--host", default="127.0.0.1", help="Bind address for local read-only Web dashboard")
    p.add_argument("--port", type=int, default=0, help="Bind TCP port (0 selects an available ephemeral port)")
    p.add_argument("--mcp", action="store_true", help="Run stdio MCP 2.x server instead of HTTP Web server")


def cfg_apply(p: argparse.ArgumentParser) -> None:
    add_common_project_args(p)
    p.add_argument("run_id", nargs="?", default=None, help="Run identifier (default: latest run)")
    p.add_argument(
        "task_id",
        nargs="?",
        default=None,
        help="Task identifier or metadata alias (default: run's selected output task)",
    )
    p.add_argument(
        "--in-place",
        action="store_true",
        help="Apply the task's output files directly into the project working tree",
    )
    p.add_argument(
        "--force",
        action="store_true",
        help="Allow --in-place overwrite when target files have uncommitted local changes",
    )
    p.add_argument("--branch", default=None, help="Optional git branch name to create from the snapshot")
    p.add_argument("--checkout", action="store_true", help="Switch working tree to --branch after creating it")
    p.add_argument("--patch-out", type=Path, default=None, help="Optional file path to write unified diff patch")


def cfg_doctor(p: argparse.ArgumentParser) -> None:
    add_common_project_args(p)


def cfg_hook(p: argparse.ArgumentParser) -> None:
    add_session_project_arg(p, help_tail="the working directory")
    p.add_argument(
        "host",
        choices=[h.value for h in HostName],
        help="Host environment adapter invoking the hook",
    )
    p.add_argument(
        "event",
        help="Hook lifecycle event name (PreToolUse, Stop, SubagentStop; SessionStart is accepted and ignored)",
    )


def cfg_mcp(p: argparse.ArgumentParser) -> None:
    add_session_project_arg(p, help_tail="the working directory")


def cfg_dataset(p: argparse.ArgumentParser) -> None:
    add_common_project_args(p)
    p.add_argument(
        "action",
        choices=["sync", "verify", "stats"],
        help="Dataset operation: sync (backfill from runs), verify (check hashes), or stats (summary)",
    )
    p.add_argument("--dir", dest="dataset_dir", type=Path, default=None, help="Explicit dataset directory path")
    p.add_argument("--run-id", default=None, help="Specific run_id to synchronize (for 'sync')")


def cfg_setup_check(p: argparse.ArgumentParser) -> None:
    add_common_project_args(p)
    p.add_argument(
        "--no-smoke",
        action="store_true",
        help="Skip temporary detached worktree sandbox rehearsal",
    )
    p.add_argument(
        "--timeout",
        type=float,
        default=300.0,
        help="Timeout in seconds for the detached worktree smoke execution (default: 300)",
    )
    p.add_argument(
        "smoke_argv",
        nargs=argparse.REMAINDER,
        action=RemainderStripDoubleDashAction,
        default=[],
        help="Optional custom smoke command argv (default: evaluator dry-run when {output_dir} contract is active)",
    )


__all__ = [
    "EnvMapAction",
    "RemainderStripDoubleDashAction",
    "ResourcesMapAction",
    "add_common_project_args",
    "add_session_project_arg",
    "cfg_apply",
    "cfg_control",
    "cfg_dataset",
    "cfg_doctor",
    "cfg_done",
    "cfg_hook",
    "cfg_install",
    "cfg_mcp",
    "cfg_next",
    "cfg_note",
    "cfg_prepare",
    "cfg_serve",
    "cfg_setup_check",
    "cfg_start",
    "cfg_status",
    "cfg_wait",
    "cfg_watch",
]
