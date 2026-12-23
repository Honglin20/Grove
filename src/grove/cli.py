"""The ``grove`` command and its subcommands, for Grove v0.3.1 (Spec 3.2).

A subcommand is registered with its argument grammar and its handler (``CommandRegistry``); ``cli`` keeps the
registry and builds the parser from it. The grammar of each command is in ``_cli_args`` and what a command does
in ``_cli_handlers``. The commands mirror the MCP tools (``prepare``, ``start``, ``next``, ``done``, ``wait``,
``watch``, ``note``, ``status``, ``control``) plus project lifecycle commands (``install``, ``serve``, ``apply``,
``doctor``).
"""

from __future__ import annotations

import argparse
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path

from grove._cli_args import (
    cfg_apply,
    cfg_control,
    cfg_dataset,
    cfg_doctor,
    cfg_done,
    cfg_hook,
    cfg_install,
    cfg_mcp,
    cfg_next,
    cfg_note,
    cfg_prepare,
    cfg_serve,
    cfg_setup_check,
    cfg_start,
    cfg_status,
    cfg_wait,
    cfg_watch,
)
from grove._cli_handlers import (
    handle_apply,
    handle_control,
    handle_dataset,
    handle_doctor,
    handle_done,
    handle_hook,
    handle_install,
    handle_mcp,
    handle_next,
    handle_note,
    handle_prepare,
    handle_serve,
    handle_setup_check,
    handle_start,
    handle_status,
    handle_wait,
    handle_watch,
)
from grove.spec import PACKAGE_VERSION, SPEC_VERSION

# What a command brings to the parser it is given, and what it answers for the arguments parsed
CommandConfigureFn = Callable[[argparse.ArgumentParser], None]
CommandHandlerFn = Callable[[argparse.Namespace], int]


@dataclass(slots=True)
class CommandEntry:
    """Single registered CLI subcommand specification and bound handler."""

    name: str
    help: str
    configure: CommandConfigureFn
    handler: CommandHandlerFn


class CommandRegistry:
    """Extensible subcommand registry decoupling argument grammar from runtime wiring."""

    def __init__(self) -> None:
        self._entries: dict[str, CommandEntry] = {}

    def register(
        self,
        name: str,
        *,
        help: str,
        configure: CommandConfigureFn,
        handler: CommandHandlerFn,
    ) -> None:
        if not name or not name.strip():
            raise ValueError("Subcommand name cannot be empty")
        self._entries[name] = CommandEntry(name=name, help=help, configure=configure, handler=handler)

    def bind(self, name: str, handler: CommandHandlerFn) -> None:
        """Bind or replace the execution handler for a registered subcommand."""
        if name not in self._entries:
            raise KeyError(f"Unknown Grove CLI subcommand: {name!r}")
        self._entries[name].handler = handler

    def names(self) -> tuple[str, ...]:
        return tuple(self._entries.keys())

    def get(self, name: str) -> CommandEntry:
        return self._entries[name]


def create_default_registry() -> CommandRegistry:
    """Construct the canonical Grove CLI subcommand registry with bound runtime handlers."""
    reg = CommandRegistry()
    reg.register(
        "install",
        help="Install Grove once for every project (user scope) or into one project",
        configure=cfg_install,
        handler=handle_install,
    )
    reg.register(
        "prepare",
        help="Compile method roles and show inputs without writing grove.yml or starting a run",
        configure=cfg_prepare,
        handler=handle_prepare,
    )
    reg.register(
        "start",
        help="Start a new Grove run or resume an existing run_id",
        configure=cfg_start,
        handler=handle_start,
    )
    reg.register(
        "next",
        help="Reconcile, deliver events, launch scripts, and fetch next dispatches",
        configure=cfg_next,
        handler=handle_next,
    )
    reg.register(
        "done",
        help="Verify task deliverables, snapshot worktree, and advance state",
        configure=cfg_done,
        handler=handle_done,
    )
    reg.register(
        "wait",
        help="Block zero-token on background script completion or backoff timer",
        configure=cfg_wait,
        handler=handle_wait,
    )
    reg.register(
        "watch",
        help="Spawn or stream-monitor a detached managed child process",
        configure=cfg_watch,
        handler=handle_watch,
    )
    reg.register(
        "note",
        help="Inject a user Note event into an active run",
        configure=cfg_note,
        handler=handle_note,
    )
    reg.register(
        "status",
        help="Inspect run status, active tasks, 4D telemetry, and dashboard URL",
        configure=cfg_status,
        handler=handle_status,
    )
    reg.register(
        "control",
        help="Explicitly stop an active run",
        configure=cfg_control,
        handler=handle_control,
    )
    reg.register(
        "serve",
        help="Run the detached read-only Web dashboard or stdio MCP server",
        configure=cfg_serve,
        handler=handle_serve,
    )
    reg.register(
        "apply",
        help="Export a task snapshot patch or check out a branch from refs/grove/*",
        configure=cfg_apply,
        handler=handle_apply,
    )
    reg.register(
        "dataset",
        help="Synchronize, verify, or inspect a schema-driven collected dataset directory",
        configure=cfg_dataset,
        handler=handle_dataset,
    )
    reg.register(
        "setup-check",
        help="Verify project contract, dataset pool, and clean detached Git worktree execution",
        configure=cfg_setup_check,
        handler=handle_setup_check,
    )
    reg.register(
        "doctor",
        help="Diagnose Python runtime, host integration, orphan jobs, and worktrees",
        configure=cfg_doctor,
        handler=handle_doctor,
    )
    reg.register(
        "hook",
        help="Internal host hook: PreToolUse guard, Stop no-idle loop, and SubagentStop recovery",
        configure=cfg_hook,
        handler=handle_hook,
    )
    reg.register(
        "mcp",
        help="Run the MCP 2.x stdio server for the session's project directory",
        configure=cfg_mcp,
        handler=handle_mcp,
    )
    return reg


DEFAULT_REGISTRY: CommandRegistry = create_default_registry()


def build_parser(registry: CommandRegistry | None = None) -> argparse.ArgumentParser:
    """Build the top-level ``grove`` ``ArgumentParser`` from ``registry``."""
    active_registry = registry if registry is not None else DEFAULT_REGISTRY
    parser = argparse.ArgumentParser(
        prog="grove",
        description="Grove — first-principles research and deep-learning auto-optimization platform.",
    )
    parser.add_argument(
        "-V",
        "--version",
        action="version",
        version=f"grove {PACKAGE_VERSION} (spec {SPEC_VERSION})",
    )
    subparsers = parser.add_subparsers(dest="command", metavar="<command>")
    for name in active_registry.names():
        entry = active_registry.get(name)
        sub = subparsers.add_parser(entry.name, help=entry.help, description=entry.help)
        entry.configure(sub)
    return parser


def _default_cli_project_dir() -> Path:
    cwd = Path.cwd()
    parts = cwd.parts
    for idx in range(len(parts) - 1):
        if parts[idx] == ".grove" and parts[idx + 1] == "wt" and idx > 0:
            return Path(*parts[:idx])
    return cwd


def main(argv: Sequence[str] | None = None, *, registry: CommandRegistry | None = None) -> int:
    """CLI entry point invoked by ``grove`` and ``python -m grove``."""
    active_registry = registry if registry is not None else DEFAULT_REGISTRY
    parser = build_parser(active_registry)
    args = parser.parse_args(list(argv) if argv is not None else None)
    if not args.command:
        parser.print_help()
        return 0

    if args.command not in ("hook", "mcp") and getattr(args, "project_dir", None) is None:
        args.project_dir = _default_cli_project_dir()

    entry = active_registry.get(args.command)
    return int(entry.handler(args))


__all__ = [
    "DEFAULT_REGISTRY",
    "CommandConfigureFn",
    "CommandEntry",
    "CommandHandlerFn",
    "CommandRegistry",
    "build_parser",
    "create_default_registry",
    "main",
]
