"""Extensible CLI entry point and subcommand registry for Grove v0.3.1 (Spec 3.2).

Mirrors the MCP tools (``prepare``, ``start``, ``next``, ``done``, ``wait``, ``watch``,
``note``, ``status``, ``control``) plus project lifecycle commands
(``install``, ``serve``, ``apply``, ``doctor``).
"""

from __future__ import annotations

import argparse
import json
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Sequence

from grove.spec import (
    DEFAULT_WAIT_SECONDS,
    DEFAULT_WATCH_TIMEOUT_SECONDS,
    INSTALL_SCOPE_PROJECT,
    INSTALL_SCOPE_USER,
    HostName,
    PACKAGE_VERSION,
    SPEC_VERSION,
    guard_is_on,
    parse_hook_stdin,
    resolve_hook_project_dir,
    resolve_session_project_dir,
)

CommandConfigureFn = Callable[[argparse.ArgumentParser], None]
CommandHandlerFn = Callable[[argparse.Namespace], int]


@dataclass(slots=True)
class CommandEntry:
    """Single registered CLI subcommand specification and bound handler."""

    name: str
    help: str
    configure: CommandConfigureFn
    handler: CommandHandlerFn | None = None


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
        handler: CommandHandlerFn | None = None,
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


def _default_cli_project_dir() -> Path:
    cwd = Path.cwd()
    parts = cwd.parts
    for idx in range(len(parts) - 1):
        if parts[idx] == ".grove" and parts[idx + 1] == "wt" and idx > 0:
            return Path(*parts[:idx])
    return cwd


def _add_common_project_args(parser: argparse.ArgumentParser, *, with_json: bool = True) -> None:
    parser.add_argument(
        "--project-dir",
        type=Path,
        default=None,
        help="Target project directory containing grove.yml (default: current project directory)",
    )
    if with_json:
        parser.add_argument("--json", action="store_true", help="Emit machine-readable JSON output")


def _add_session_project_arg(parser: argparse.ArgumentParser, *, help_tail: str) -> None:
    """``--project-dir`` for commands a host spawns for a session: the host names the project itself."""
    parser.add_argument(
        "--project-dir",
        type=Path,
        default=None,
        help=f"Project directory containing grove.yml (default: $CLAUDE_PROJECT_DIR, else {help_tail})",
    )


def _cfg_install(p: argparse.ArgumentParser) -> None:
    _add_common_project_args(p)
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
            "user: install once for every project (the default for Claude Code); "
            "project: install into --project-dir (the default for the other hosts)"
        ),
    )
    p.add_argument(
        "--method",
        default=None,
        help="Method name or path whose role files to install into the project (project scope only)",
    )


def _cfg_prepare(p: argparse.ArgumentParser) -> None:
    _add_common_project_args(p)
    p.add_argument(
        "method",
        nargs="?",
        default=None,
        help="Method name or path to prepare (omit to list all available methods and recommended scenarios)",
    )


def _cfg_start(p: argparse.ArgumentParser) -> None:
    _add_common_project_args(p)
    p.add_argument("run_id", nargs="?", default=None, help="Existing run_id to resume (omit to create new run)")


def _cfg_next(p: argparse.ArgumentParser) -> None:
    _add_common_project_args(p)
    p.add_argument("--run-id", default=None, help="Target run_id (optional when single active run exists)")
    p.add_argument(
        "--exited",
        nargs="*",
        default=[],
        help="Task IDs of subagents that exited since the previous poll",
    )


def _cfg_done(p: argparse.ArgumentParser) -> None:
    _add_common_project_args(p)
    p.add_argument("--run-id", required=True, help="Run identifier from order.md")
    p.add_argument("--task-id", required=True, help="Task identifier from order.md")
    p.add_argument("--dispatch", required=True, type=int, help="Dispatch sequence number from order.md")
    p.add_argument("--status", choices=["ok", "failed"], default="ok", help="Completion status")
    p.add_argument("--summary", default="", help="Concise one-line summary of work or failure reason")


def _cfg_wait(p: argparse.ArgumentParser) -> None:
    _add_common_project_args(p)
    p.add_argument("--run-id", required=True, help="Run identifier to monitor")
    p.add_argument(
        "--seconds",
        type=int,
        default=DEFAULT_WAIT_SECONDS,
        help=f"Blocking window in seconds (default: {DEFAULT_WAIT_SECONDS}, max: 1200)",
    )


class _EnvMapAction(argparse.Action):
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


class _ResourcesMapAction(argparse.Action):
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


class _RemainderStripDoubleDashAction(argparse.Action):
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


def _cfg_watch(p: argparse.ArgumentParser) -> None:
    _add_common_project_args(p)
    p.add_argument("--run-id", required=True, help="Run identifier")
    p.add_argument("--task-id", required=True, help="Owning task identifier")
    p.add_argument("--job-id", default=None, help="Existing managed job_id for continuation or termination")
    p.add_argument("--cwd", default=None, help="Working directory for newly spawned process")
    p.add_argument(
        "--env",
        action=_EnvMapAction,
        default=None,
        metavar="KEY=VALUE|JSON",
        help="Environment variable override (repeatable KEY=VALUE or JSON object)",
    )
    p.add_argument(
        "--resources",
        action=_ResourcesMapAction,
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
        action=_RemainderStripDoubleDashAction,
        default=[],
        help="Command argv when spawning a new watched job (optional leading '--' is stripped)",
    )


def _cfg_note(p: argparse.ArgumentParser) -> None:
    _add_common_project_args(p)
    p.add_argument("--run-id", required=True, help="Target run identifier")
    p.add_argument("text", help="Natural-language note injected into the running method")


def _cfg_status(p: argparse.ArgumentParser) -> None:
    _add_common_project_args(p)
    p.add_argument("run_id", nargs="?", default=None, help="Optional run identifier")


def _cfg_control(p: argparse.ArgumentParser) -> None:
    _add_common_project_args(p)
    p.add_argument("--run-id", required=True, help="Target run identifier")
    p.add_argument("--action", choices=["stop"], default="stop", help="Control action")
    p.add_argument(
        "--jobs",
        choices=["wait", "kill"],
        default="kill",
        help="How to handle active background jobs when stopping (default: kill)",
    )


def _cfg_serve(p: argparse.ArgumentParser) -> None:
    _add_common_project_args(p, with_json=False)
    p.add_argument("--host", default="127.0.0.1", help="Bind address for local read-only Web dashboard")
    p.add_argument("--port", type=int, default=0, help="Bind TCP port (0 selects an available ephemeral port)")
    p.add_argument("--mcp", action="store_true", help="Run stdio MCP 2.x server instead of HTTP Web server")


def _cfg_apply(p: argparse.ArgumentParser) -> None:
    _add_common_project_args(p)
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


def _cfg_doctor(p: argparse.ArgumentParser) -> None:
    _add_common_project_args(p)


def _cfg_hook(p: argparse.ArgumentParser) -> None:
    _add_session_project_arg(p, help_tail="the working directory")
    p.add_argument(
        "host",
        choices=[h.value for h in HostName],
        help="Host environment adapter invoking the hook",
    )
    p.add_argument(
        "event",
        help="Hook lifecycle event name (PreToolUse; SessionStart and Stop are accepted and ignored)",
    )


def _cfg_mcp(p: argparse.ArgumentParser) -> None:
    _add_session_project_arg(p, help_tail="the working directory")


# ---------------------------------------------------------------------------
# Subcommand Execution Handlers
# ---------------------------------------------------------------------------


def _emit_result(
    args: argparse.Namespace,
    payload: Any,
    human_fn: Callable[[Any], str],
) -> int:
    if getattr(args, "json", False):
        print(json.dumps(payload, ensure_ascii=False))
    else:
        rendered = human_fn(payload)
        if rendered:
            print(rendered)
    return 0


def _run_guarded(
    args: argparse.Namespace,
    command_name: str,
    action: Callable[[], int],
) -> int:
    from grove.runtime.loader import MissingInputError
    from grove.runtime.notes import NoteRejectedError
    from grove.runtime.run import start_error_payload
    from grove.runtime.schedule import GroveDoneValidationError

    try:
        return action()
    except GroveDoneValidationError as exc:
        if getattr(args, "json", False):
            err_payload = {"ok": False, "code": exc.code, "error": str(exc), **exc.details}
            print(json.dumps(err_payload, ensure_ascii=False))
        else:
            print(f"grove {command_name}: [{exc.code}] {exc}", file=sys.stderr)
        return 1
    except (
        MissingInputError,
        NoteRejectedError,
        FileNotFoundError,
        ValueError,
        TypeError,
        RuntimeError,
    ) as exc:
        # The two grove_start refusals a session has to act on keep their structure (same shape as the MCP tool).
        structured = start_error_payload(exc)
        if getattr(args, "json", False):
            if structured is not None:
                print(json.dumps({"ok": False, "command": command_name, **structured}, ensure_ascii=False))
            else:
                print(json.dumps({"ok": False, "command": command_name, "error": str(exc)}, ensure_ascii=False))
        else:
            print(f"grove {command_name}: {exc}", file=sys.stderr)
            for name, question in (structured or {}).get("missing_inputs", {}).items():
                print(f"  - {name}: {question}", file=sys.stderr)
        return 1


def _handle_install(args: argparse.Namespace) -> int:
    def _do() -> int:
        from grove.host import install_default_scope

        receipt, adapter = install_default_scope(
            args.project_dir,
            host=args.host,
            method_ref=args.method,
            scope=args.scope,
        )
        payload = receipt.to_dict()
        if args.scope is None and not adapter.supports_user_scope:
            payload["notice"] = f"Host {adapter.host_name} has no user-level installation; installed for this project"

        def _format(d: dict[str, Any]) -> str:
            if d["scope"] == INSTALL_SCOPE_USER:
                target = f"for every project (files under {d['project_dir']})"
            else:
                target = f"in {d['project_dir']} (methods={d['method_names']})"
            line = f"Installed Grove for host={d['host']} {target}, files={len(d['written_files'])}"
            if d.get("notice"):
                line += f"\n{d['notice']}"
            return line

        return _emit_result(args, payload, _format)

    return _run_guarded(args, "install", _do)


def _format_prepare_human(d: dict[str, Any]) -> str:
    if "methods" in d and isinstance(d["methods"], list):
        lines: list[str] = ["Available Grove methods:"]
        for item in d["methods"]:
            src = item.get("source", "builtin")
            lines.append(f"\n  {item['name']} [{src}]")
            lines.append(f"    {item.get('description', '')}")
            for use in item.get("when_to_use") or ():
                lines.append(f"    + {use}")
            for cons in item.get("constraints") or ():
                lines.append(f"    ! {cons}")
            if item.get("recommended_max_parallel"):
                lines.append(f"    * {item['recommended_max_parallel']}")
        if d.get("active_run"):
            ar = d["active_run"]
            lines.append(f"\nActive run: {ar['run_id']} (method={ar['method']}, status={ar['status']})")
        return "\n".join(lines)

    lines = [
        f"Method: {d['method']} (notes={d.get('notes_policy', 'accept')})",
    ]
    if d.get("description"):
        lines.append(f"  {d['description']}")
    for use in d.get("when_to_use") or ():
        lines.append(f"  + {use}")
    for cons in d.get("constraints") or ():
        lines.append(f"  ! {cons}")
    if d.get("recommended_max_parallel"):
        lines.append(f"  * {d['recommended_max_parallel']}")
    if d.get("concurrency_hint"):
        lines.append(f"  Warning: {d['concurrency_hint']}")
    if d.get("existing_config_error"):
        lines.append(f"  Existing grove.yml error: {d['existing_config_error']}")
    lines.append(f"Agents ({'refreshed' if d.get('agents_refreshed') else 'up-to-date'}): {', '.join(d.get('agents') or ()) or 'none'}")
    schema = d.get("inputs_schema") or {}
    if schema:
        lines.append("Inputs:")
        for k, spec in schema.items():
            req = f"required ({spec['ask']})" if "ask" in spec and "default" not in spec else f"default={spec.get('default')!r}"
            desc = spec.get("description") or spec.get("ask") or ""
            lines.append(f"  - {k} ({spec.get('type', 'string')}, {req}){': ' + desc if desc else ''}")
    return "\n".join(lines)


def _handle_prepare(args: argparse.Namespace) -> int:
    def _do() -> int:
        from grove.runtime.run import RuntimeEngine

        res = RuntimeEngine(args.project_dir).prepare(args.method)
        return _emit_result(args, res, _format_prepare_human)

    return _run_guarded(args, "prepare", _do)


def _handle_start(args: argparse.Namespace) -> int:
    def _do() -> int:
        from grove.runtime.run import RuntimeEngine

        res = RuntimeEngine(args.project_dir).start_or_resume(args.run_id)

        def _fmt(d: dict[str, Any]) -> str:
            head = (
                f"run_id={d['run_id']} method={d['method']} status={d['status']}"
                + (f" dashboard={d['dashboard_url']}" if d.get("dashboard_url") else "")
            )
            extra = [f"note: {n}" for n in (d.get("notes") or ())]
            return "\n".join([head, *extra])

        return _emit_result(args, res, _fmt)

    return _run_guarded(args, "start", _do)


def _handle_next(args: argparse.Namespace) -> int:
    def _do() -> int:
        from grove.runtime.run import RuntimeEngine

        res = RuntimeEngine(args.project_dir).next_step(
            args.run_id,
            exited=tuple(args.exited or ()),
        )

        def _fmt(d: dict[str, Any]) -> str:
            lines: list[str] = []
            if d.get("headline"):
                lines.append(str(d["headline"]))
            lines.append(
                f"run_id={d['run_id']} status={d['status']} "
                f"dispatches={len(d['dispatch'])} spawn_waiter={d['spawn_waiter']}"
            )
            return "\n".join(lines)

        return _emit_result(args, res, _fmt)

    return _run_guarded(args, "next", _do)


def _handle_done(args: argparse.Namespace) -> int:
    def _do() -> int:
        from grove.runtime.run import RuntimeEngine

        res = RuntimeEngine(args.project_dir).complete_task(
            args.run_id,
            args.task_id,
            args.dispatch,
            status=args.status,
            summary=args.summary,
        )
        return _emit_result(
            args,
            res,
            lambda d: (
                f"Completed task={d['task_id']} dispatch={d['dispatch']} "
                f"(task_status={d['task_status']}, run_status={d['run_status']})"
            ),
        )

    return _run_guarded(args, "done", _do)


def _handle_wait(args: argparse.Namespace) -> int:
    def _do() -> int:
        from grove.runtime.run import RuntimeEngine

        res = RuntimeEngine(args.project_dir).wait_for_change(
            args.run_id,
            seconds=args.seconds,
        )
        return _emit_result(
            args,
            res,
            lambda d: json.dumps(d, ensure_ascii=False),
        )

    return _run_guarded(args, "wait", _do)


def _handle_watch(args: argparse.Namespace) -> int:
    def _do() -> int:
        from grove.runtime.run import RuntimeEngine

        res = RuntimeEngine(args.project_dir).watch_subprocess(
            args.run_id,
            args.task_id,
            job_id=args.job_id,
            argv=args.argv if args.argv else None,
            cwd=args.cwd,
            env=args.env,
            resources=args.resources,
            from_offset=args.from_offset,
            until_regex=args.until_regex,
            fail_regex=args.fail_regex,
            idle_timeout=args.idle_timeout,
            timeout=args.timeout,
            kill=args.kill,
        )
        return _emit_result(
            args,
            res,
            lambda d: json.dumps(d, ensure_ascii=False),
        )

    return _run_guarded(args, "watch", _do)


def _handle_note(args: argparse.Namespace) -> int:
    def _do() -> int:
        from grove.runtime.run import RuntimeEngine

        res = RuntimeEngine(args.project_dir).add_note(args.run_id, args.text)
        return _emit_result(
            args,
            res,
            lambda d: f"Recorded note seq={d['event_seq']} for run_id={d['run_id']} (status={d['status']})",
        )

    return _run_guarded(args, "note", _do)


def _handle_status(args: argparse.Namespace) -> int:
    def _do() -> int:
        from grove.runtime.run import RuntimeEngine

        res = RuntimeEngine(args.project_dir).get_status(args.run_id)

        def _fmt(d: dict[str, Any]) -> str:
            m = d.get("metrics") or {}
            counts = d.get("task_counts") or {}
            lines = [
                f"run_id={d['run_id']} method={d['method']} status={d['status']} "
                f"wall={m.get('wall_seconds', 0.0):.2f}s active={m.get('active_seconds', 0.0):.2f}s "
                f"agent={m.get('agent_seconds', 0.0):.2f}s"
                + (f" tasks={counts.get('done', 0)}/{counts.get('total', 0)}" if counts else "")
                + (f" dashboard={d['dashboard_url']}" if d.get("dashboard_url") else "")
            ]
            if d.get("headline"):
                lines.append(f"headline: {d['headline']}")
            if d.get("attention_message"):
                lines.append(f"attention: {d['attention_message']}")
            if d.get("finish_task_id"):
                lines.append(f"selected_task={d['finish_task_id']} ({d.get('apply_command', '')})")
            return "\n".join(lines)

        return _emit_result(args, res, _fmt)

    return _run_guarded(args, "status", _do)


def _handle_control(args: argparse.Namespace) -> int:
    def _do() -> int:
        from grove.runtime.run import RuntimeEngine

        res = RuntimeEngine(args.project_dir).control_run(
            args.run_id,
            action=args.action,
            jobs=args.jobs,
        )
        return _emit_result(
            args,
            res,
            lambda d: f"Run {d['run_id']} -> {d['status']} (jobs={d['jobs_policy']})",
        )

    return _run_guarded(args, "control", _do)


def _handle_serve(args: argparse.Namespace) -> int:
    if getattr(args, "mcp", False):
        from grove.mcp import run_stdio_server

        return run_stdio_server(args.project_dir)

    from grove.web.server import run_server

    return run_server(
        project_dir=args.project_dir,
        host=args.host,
        port=args.port,
    )


def _handle_apply(args: argparse.Namespace) -> int:
    def _do() -> int:
        from grove.runtime.run import RuntimeEngine

        res = RuntimeEngine(args.project_dir).apply_task_snapshot(
            args.run_id,
            args.task_id,
            branch=args.branch,
            patch_out=args.patch_out,
            in_place=bool(getattr(args, "in_place", False)),
            force=bool(getattr(args, "force", False)),
            checkout=bool(getattr(args, "checkout", False)),
        )
        return _emit_result(
            args,
            res,
            lambda d: str(d["result"]),
        )

    return _run_guarded(args, "apply", _do)


def _handle_doctor(args: argparse.Namespace) -> int:
    from grove.doctor import format_doctor_report, run_doctor

    report = run_doctor(args.project_dir)
    _emit_result(args, report, format_doctor_report)
    return 0 if report.get("ok") else 1


def _handle_hook(args: argparse.Namespace) -> int:
    try:
        is_tty = sys.stdin.isatty()
    except Exception:
        is_tty = False
    stdin_text = "" if is_tty else sys.stdin.read()

    if str(args.event).strip() == "PreToolUse":
        payload = parse_hook_stdin(stdin_text)
        if not guard_is_on(resolve_hook_project_dir(args.project_dir, payload)):
            # The host runs this on every tool call while a run is active: with no unfinished run in
            # the project there is nothing to guard, so allow without importing the rest of Grove.
            return 0
    else:
        payload = {}

    from grove.host import execute_hook_event

    rc, out_str, err_str = execute_hook_event(
        project_dir=resolve_hook_project_dir(args.project_dir, payload),
        host=args.host,
        event=args.event,
        stdin_text=stdin_text,
    )
    if out_str:
        sys.stdout.write(out_str)
    if err_str:
        sys.stderr.write(err_str)
    return int(rc)


def _handle_mcp(args: argparse.Namespace) -> int:
    from grove.mcp import run_stdio_server

    return run_stdio_server(args.project_dir)


def create_default_registry() -> CommandRegistry:
    """Construct the canonical Grove CLI subcommand registry with bound runtime handlers."""
    reg = CommandRegistry()
    reg.register(
        "install",
        help="Install Grove once for every project (user scope) or into one project",
        configure=_cfg_install,
        handler=_handle_install,
    )
    reg.register(
        "prepare",
        help="Compile method roles and show inputs without writing grove.yml or starting a run",
        configure=_cfg_prepare,
        handler=_handle_prepare,
    )
    reg.register(
        "start",
        help="Start a new Grove run or resume an existing run_id",
        configure=_cfg_start,
        handler=_handle_start,
    )
    reg.register(
        "next",
        help="Reconcile, deliver events, launch scripts, and fetch next dispatches",
        configure=_cfg_next,
        handler=_handle_next,
    )
    reg.register(
        "done",
        help="Verify task deliverables, snapshot worktree, and advance state",
        configure=_cfg_done,
        handler=_handle_done,
    )
    reg.register(
        "wait",
        help="Block zero-token on background script completion or backoff timer",
        configure=_cfg_wait,
        handler=_handle_wait,
    )
    reg.register(
        "watch",
        help="Spawn or stream-monitor a detached managed child process",
        configure=_cfg_watch,
        handler=_handle_watch,
    )
    reg.register(
        "note",
        help="Inject a user Note event into an active run",
        configure=_cfg_note,
        handler=_handle_note,
    )
    reg.register(
        "status",
        help="Inspect run status, active tasks, 4D telemetry, and dashboard URL",
        configure=_cfg_status,
        handler=_handle_status,
    )
    reg.register(
        "control",
        help="Explicitly stop an active run",
        configure=_cfg_control,
        handler=_handle_control,
    )
    reg.register(
        "serve",
        help="Run the detached read-only Web dashboard or stdio MCP server",
        configure=_cfg_serve,
        handler=_handle_serve,
    )
    reg.register(
        "apply",
        help="Export a task snapshot patch or check out a branch from refs/grove/*",
        configure=_cfg_apply,
        handler=_handle_apply,
    )
    reg.register(
        "doctor",
        help="Diagnose Python runtime, host integration, orphan jobs, and worktrees",
        configure=_cfg_doctor,
        handler=_handle_doctor,
    )
    reg.register(
        "hook",
        help="Internal host hook: PreToolUse sandbox check for Grove subagents",
        configure=_cfg_hook,
        handler=_handle_hook,
    )
    reg.register(
        "mcp",
        help="Run the MCP 2.x stdio server for the session's project directory",
        configure=_cfg_mcp,
        handler=_handle_mcp,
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
    if entry.handler is None:
        print(
            f"grove {args.command}: runtime handler not yet bound (scheduled for Wave 1 integration).",
            file=sys.stderr,
        )
        return 2
    return int(entry.handler(args))


__all__ = [
    "CommandConfigureFn",
    "CommandEntry",
    "CommandHandlerFn",
    "CommandRegistry",
    "DEFAULT_REGISTRY",
    "build_parser",
    "create_default_registry",
    "main",
]
