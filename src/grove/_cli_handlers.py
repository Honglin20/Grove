"""What each command does once its arguments are read, and how its result or its failure is reported."""

from __future__ import annotations

import argparse
import json
import sys
from collections.abc import Callable
from pathlib import Path
from typing import Any

from grove.spec import (
    INSTALL_SCOPE_USER,
    HostName,
    guard_is_on,
    parse_hook_stdin,
    resolve_hook_project_dir,
)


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


def handle_install(args: argparse.Namespace) -> int:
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
        if adapter.host_name == HostName.CODEX:
            payload["notice"] = (
                "Reopen Codex in the trusted project. Review Grove commands in /hooks before using $grove."
            )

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


def _format_method_catalog(d: dict[str, Any]) -> str:
    lines: list[str] = ["Available Grove methods:"]
    for item in d["methods"]:
        src = item.get("source", "builtin")
        lines.append(f"\n  {item['name']} [{src}]")
        lines.append(f"    {item.get('description', '')}")
        lines.extend(f"    + {use}" for use in (item.get("when_to_use") or ()))
        lines.extend(f"    ! {cons}" for cons in (item.get("constraints") or ()))
        if item.get("recommended_max_parallel"):
            lines.append(f"    * {item['recommended_max_parallel']}")
    if ar := d.get("active_run"):
        lines.append(f"\nActive run: {ar['run_id']} (method={ar['method']}, status={ar['status']})")
    return "\n".join(lines)


def _format_prepare_human(d: dict[str, Any]) -> str:
    if isinstance(d.get("methods"), list):
        return _format_method_catalog(d)
    lines = [f"Method: {d['method']} (notes={d.get('notes_policy', 'accept')})"]
    if d.get("description"):
        lines.append(f"  {d['description']}")
    lines.extend(f"  + {use}" for use in (d.get("when_to_use") or ()))
    lines.extend(f"  ! {cons}" for cons in (d.get("constraints") or ()))
    if d.get("recommended_max_parallel"):
        lines.append(f"  * {d['recommended_max_parallel']}")
    if d.get("concurrency_hint"):
        lines.append(f"  Warning: {d['concurrency_hint']}")
    if d.get("existing_config_error"):
        lines.append(f"  Existing grove.yml error: {d['existing_config_error']}")
    agent_state = "refreshed" if d.get("agents_refreshed") else "up-to-date"
    lines.append(f"Agents ({agent_state}): {', '.join(d.get('agents') or ()) or 'none'}")
    if schema := (d.get("inputs_schema") or {}):
        lines.append("Inputs:")
        for k, spec in schema.items():
            has_ask = "ask" in spec and "default" not in spec
            req = f"required ({spec['ask']})" if has_ask else f"default={spec.get('default')!r}"
            desc = spec.get("description") or spec.get("ask") or ""
            lines.append(f"  - {k} ({spec.get('type', 'string')}, {req}){': ' + desc if desc else ''}")
    return "\n".join(lines)


def handle_prepare(args: argparse.Namespace) -> int:
    def _do() -> int:
        from grove.runtime.run import RuntimeEngine

        res = RuntimeEngine(args.project_dir).prepare(args.method)
        return _emit_result(args, res, _format_prepare_human)

    return _run_guarded(args, "prepare", _do)


def handle_start(args: argparse.Namespace) -> int:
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


def handle_next(args: argparse.Namespace) -> int:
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


def handle_done(args: argparse.Namespace) -> int:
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


def handle_wait(args: argparse.Namespace) -> int:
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


def handle_watch(args: argparse.Namespace) -> int:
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


def handle_note(args: argparse.Namespace) -> int:
    def _do() -> int:
        from grove.runtime.run import RuntimeEngine

        res = RuntimeEngine(args.project_dir).add_note(args.run_id, args.text)
        return _emit_result(
            args,
            res,
            lambda d: f"Recorded note seq={d['event_seq']} for run_id={d['run_id']} (status={d['status']})",
        )

    return _run_guarded(args, "note", _do)


def handle_status(args: argparse.Namespace) -> int:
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


def handle_control(args: argparse.Namespace) -> int:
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


def handle_serve(args: argparse.Namespace) -> int:
    if getattr(args, "mcp", False):
        from grove.mcp import run_stdio_server

        return run_stdio_server(args.project_dir)

    from grove.web.server import run_server

    return run_server(
        project_dir=args.project_dir,
        host=args.host,
        port=args.port,
    )


def handle_apply(args: argparse.Namespace) -> int:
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


def handle_doctor(args: argparse.Namespace) -> int:
    from grove.doctor import format_doctor_report, run_doctor

    report = run_doctor(args.project_dir)
    _emit_result(args, report, format_doctor_report)
    return 0 if report.get("ok") else 1


def handle_hook(args: argparse.Namespace) -> int:
    try:
        is_tty = sys.stdin.isatty()
    except Exception:
        is_tty = False
    stdin_text = "" if is_tty else sys.stdin.read()

    event_name = str(args.event).strip()
    if event_name in ("PreToolUse", "Stop", "SubagentStop"):
        payload = parse_hook_stdin(stdin_text)
        if not guard_is_on(resolve_hook_project_dir(args.project_dir, payload, host=args.host)):
            # With no unfinished run in the project there is nothing to guard or keep alive,
            # so exit 0 before importing the rest of Grove.
            return 0
    else:
        payload = {}

    from grove.host import execute_hook_event

    rc, out_str, err_str = execute_hook_event(
        project_dir=resolve_hook_project_dir(args.project_dir, payload, host=args.host),
        host=args.host,
        event=args.event,
        stdin_text=stdin_text,
    )
    if out_str:
        sys.stdout.write(out_str)
    if err_str:
        sys.stderr.write(err_str)
    return int(rc)


def handle_mcp(args: argparse.Namespace) -> int:
    from grove.mcp import run_stdio_server

    return run_stdio_server(args.project_dir)


def _resolve_cli_dataset_dir(project_dir: Path, explicit_dir: Path | None) -> Path:
    if explicit_dir is not None:
        return Path(explicit_dir).expanduser().resolve()
    from grove.runtime.dataset import resolve_project_dataset_dir

    return resolve_project_dataset_dir(project_dir)


def handle_dataset(args: argparse.Namespace) -> int:
    def _do() -> int:
        from grove.runtime.dataset import inspect_dataset_stats, sync_run_to_dataset, verify_dataset_integrity

        if args.action == "sync":
            payload = sync_run_to_dataset(args.project_dir, run_id=args.run_id)
            return _emit_result(
                args,
                payload,
                lambda d: f"Synchronized index.jsonl ({d['synced_records']} records) in {d['dataset_dir']}",
            )
        ds_dir = _resolve_cli_dataset_dir(args.project_dir, args.dataset_dir)
        if args.action == "stats":
            payload = inspect_dataset_stats(ds_dir)
            return _emit_result(
                args,
                payload,
                lambda d: (
                    f"Dataset {d['dataset_dir']}: records={d['total_records']} "
                    f"unique_code={d['unique_code_trees']} blobs={d['cas_blobs']}"
                ),
            )
        payload = verify_dataset_integrity(ds_dir)
        _emit_result(
            args,
            payload,
            lambda d: f"Verified {d['checked_records']} records (ok={d['ok']}, errors={len(d['errors'])})",
        )
        return 0 if payload.get("ok") else 1

    return _run_guarded(args, "dataset", _do)


def handle_setup_check(args: argparse.Namespace) -> int:
    from grove.runtime.setup_check import format_setup_check_report, run_setup_check

    smoke_argv = list(args.smoke_argv) if getattr(args, "smoke_argv", None) else None
    report = run_setup_check(
        args.project_dir,
        smoke=not bool(getattr(args, "no_smoke", False)),
        smoke_argv=smoke_argv,
        timeout_seconds=float(getattr(args, "timeout", 300.0)),
    )
    _emit_result(args, report, format_setup_check_report)
    return 0 if report.get("ok") else 1


__all__ = [
    "_emit_result",
    "_run_guarded",
    "handle_apply",
    "handle_control",
    "handle_dataset",
    "handle_doctor",
    "handle_done",
    "handle_hook",
    "handle_install",
    "handle_mcp",
    "handle_next",
    "handle_note",
    "handle_prepare",
    "handle_serve",
    "handle_setup_check",
    "handle_start",
    "handle_status",
    "handle_wait",
    "handle_watch",
]
