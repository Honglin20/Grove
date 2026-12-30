"""The ``grove hook`` entry a host calls before its tools run: what an agent session may read and
change (the binding of the session), and the check of a tool call against the run's guard."""

from __future__ import annotations

import hashlib
import json
import time
from collections.abc import Mapping
from dataclasses import dataclass, replace
from pathlib import Path
from typing import TYPE_CHECKING, Any

from grove.spec import (
    GUARD_SENTINEL_NAME,
    DispatchStatus,
    HostName,
    TaskStatus,
    guard_is_on,
    parse_hook_stdin,
    resolve_hook_project_dir,
)

if TYPE_CHECKING:
    from grove.runtime import GuardProtocol, RunRow, TaskRow

from grove.host.files import read_json_object

HOOK_READ_TOOLS: frozenset[str] = frozenset(
    {"read", "read_file", "view", "view_file", "cat", "notebookread", "notebook_read"}
)


HOOK_BINDINGS_DIR: str = ".grove/bindings"


LEGACY_HOOK_BINDINGS_FILE: str = ".grove/hook_bindings.json"


def hook_binding_path(project_dir: Path, agent_key: str) -> Path:
    """One binding file per agent session, so concurrent subagents never rewrite each other's binding."""
    digest = hashlib.sha256(agent_key.encode("utf-8")).hexdigest()
    return Path(project_dir) / HOOK_BINDINGS_DIR / f"{digest}.json"


def load_hook_binding(project_dir: Path, agent_key: str) -> dict[str, Any] | None:
    """Return the binding of ``agent_key``, also honouring the single-file layout of earlier installs."""
    entry = read_json_object(hook_binding_path(project_dir, agent_key))
    if entry:
        return entry
    legacy = read_json_object(Path(project_dir) / LEGACY_HOOK_BINDINGS_FILE)
    recorded = legacy.get(agent_key)
    return dict(recorded) if isinstance(recorded, Mapping) else None


def save_hook_binding(project_dir: Path, agent_key: str, entry: Mapping[str, Any]) -> None:
    from grove.runtime.store import write_json_atomic

    write_json_atomic(hook_binding_path(project_dir, agent_key), dict(entry))


def clear_hook_bindings(project_dir: Path, *, run_id: str | None = None, task_id: str | None = None) -> int:
    """Delete the bindings of ``run_id`` (optionally of one ``task_id``); with neither, every binding."""
    bindings_dir = Path(project_dir) / HOOK_BINDINGS_DIR
    removed = 0
    if not bindings_dir.is_dir():
        return 0
    for path in sorted(bindings_dir.glob("*.json")):
        entry = read_json_object(path)
        if run_id is not None and entry.get("run_id") != run_id:
            continue
        if task_id is not None and entry.get("task_id") != task_id:
            continue
        try:
            path.unlink()
            removed += 1
        except OSError:
            pass
    return removed


def extract_subagent_id(payload: Mapping[str, Any]) -> str | None:
    """Return the subagent identifier from a hook payload, or ``None`` for the main session.

    Claude Code / CAC only populate ``agent_id`` (or ``subagent_id`` / ``agent_session_id``) inside a
    subagent. Never fall back to ``session_id`` or ``transcript_path``, which belong to the main session.
    """
    for key in ("agent_id", "subagent_id", "agent_session_id"):
        val = payload.get(key)
        if isinstance(val, str) and val.strip():
            return val.strip()
    return None


def derive_agent_session_key(payload: Mapping[str, Any]) -> str:
    subagent_id = extract_subagent_id(payload)
    if subagent_id:
        return subagent_id
    for key in ("transcript_path", "session_id"):
        val = payload.get(key)
        if isinstance(val, str) and val.strip():
            return val.strip()
    return "default"


def resolve_guard(guard: GuardProtocol | None = None) -> GuardProtocol:
    if guard is not None:
        return guard
    from grove.runtime.guard import WorkspaceGuard

    return WorkspaceGuard()


@dataclass(frozen=True, slots=True)
class _BoundTask:
    """The run and the task an agent is bound to, as the store holds them."""

    run_row: RunRow
    task_row: TaskRow
    run_id: str
    task_id: str
    dispatch: int = 0
    fenced_reason: str | None = None


def _extract_transcript_path(payload: Mapping[str, Any]) -> str | None:
    """Return the subagent's own transcript path when provided.

    Never use ``transcript_path``: in Claude Code ``PreToolUse``, ``transcript_path`` is the *main*
    session's transcript, which is updated on every foreground ``grove_wait`` turn and would falsely
    keep a hung subagent looking alive forever.
    """
    val = payload.get("agent_transcript_path")
    if isinstance(val, str) and val.strip():
        return val.strip()
    return None


def _bound_running_task(
    project_dir: Path,
    bound: object,
    *,
    transcript_path: str | None = None,
) -> _BoundTask | None:
    """The task a subagent is bound to, when running or fenced after abort/supersession; ``None`` otherwise.

    The main session is never bound; importing the store only here keeps its cost off its tool calls.
    """
    if not isinstance(bound, Mapping):
        return None
    from grove.runtime.store import SQLiteStore

    run_id = str(bound.get("run_id") or "")
    task_id = str(bound.get("task_id") or "")
    dispatch_num = int(bound.get("dispatch") or 0)
    db_file = project_dir / ".grove" / "runs" / run_id / "grove.db"
    if not (run_id and task_id and db_file.is_file()):
        return None
    with SQLiteStore(db_file) as store:
        run_row = store.get_run(run_id)
        task_row = store.get_task(run_id, task_id)
        if run_row is None or task_row is None:
            return None
        disp_row = store.get_dispatch(run_id, task_id, dispatch_num) if dispatch_num > 0 else None
        if dispatch_num > 0 and (
            (disp_row is not None and disp_row.status is DispatchStatus.ABORTED)
            or task_row.dispatch_count > dispatch_num
        ):
            status_label = str(disp_row.status) if disp_row is not None else "superseded"
            return _BoundTask(
                run_row=run_row,
                task_row=task_row,
                run_id=run_id,
                task_id=task_id,
                dispatch=dispatch_num,
                fenced_reason=(
                    f"Grove dispatch {dispatch_num} of task {task_id!r} was reclaimed ({status_label}; "
                    f"active dispatch={task_row.dispatch_count}). Stop working immediately to avoid "
                    f"corrupting the workspace of a retried dispatch."
                ),
            )
        if task_row.status is not TaskStatus.RUNNING:
            return None
        if dispatch_num > 0:
            now = time.time()
            needs_touch = disp_row is not None and (
                disp_row.last_activity_at is None
                or (now - disp_row.last_activity_at) >= 10.0
                or (transcript_path and disp_row.transcript_path != transcript_path)
            )
            if needs_touch:
                store.touch_dispatch_activity(
                    run_id,
                    task_id,
                    dispatch_num,
                    now=now,
                    transcript_path=transcript_path,
                )
    return _BoundTask(
        run_row=run_row,
        task_row=task_row,
        run_id=run_id,
        task_id=task_id,
        dispatch=dispatch_num,
    )


def _bind_to_order_task(
    project_dir: Path,
    host: HostName | str,
    tool_input: Mapping[str, Any],
    agent_key: str,
    *,
    transcript_path: str | None = None,
) -> bool:
    """Bind an agent that reads a work order to the task the order is for, when that task is running.

    The order must be the one in the run's own directory: a copy of it elsewhere binds nothing. The dispatch
    remembers the agent's key, so that what the agent finishes is credited to that dispatch.
    """
    raw_file = (
        tool_input.get("file_path")
        or tool_input.get("filePath")
        or tool_input.get("path")
        or tool_input.get("filepath")
        or tool_input.get("target_file")
        or tool_input.get("targetFile")
    )
    if not (isinstance(raw_file, str) and raw_file.strip()):
        return False
    order_file = Path(raw_file.strip())
    resolved_file = order_file.resolve() if order_file.is_absolute() else (project_dir / order_file).resolve()
    if not (resolved_file.name == "order.md" and resolved_file.is_file()):
        return False

    from grove.runtime.orders import parse_order_header
    from grove.runtime.store import SQLiteStore

    try:
        header = parse_order_header(resolved_file.read_text(encoding="utf-8"))
    except OSError:
        header = None
    if header is None:
        return False
    run_id, task_id, dispatch = str(header["run_id"]), str(header["task_id"]), int(header["dispatch"])
    runs_root = (project_dir / ".grove" / "runs").resolve()
    order_in_run = (project_dir / ".grove" / "runs" / run_id / "tasks" / task_id / "order.md").resolve()
    db_file = project_dir / ".grove" / "runs" / run_id / "grove.db"
    if not (order_in_run.is_relative_to(runs_root) and resolved_file == order_in_run and db_file.is_file()):
        return False

    with SQLiteStore(db_file) as store:
        run_row = store.get_run(run_id)
        task_row = store.get_task(run_id, task_id)
        dispatch_row = store.get_dispatch(run_id, task_id, dispatch)
        running = (
            run_row is not None
            and task_row is not None
            and task_row.status is TaskStatus.RUNNING
            and dispatch_row is not None
            and dispatch_row.status is DispatchStatus.RUNNING
        )
        if not running:
            return False
        now = time.time()
        save_hook_binding(
            project_dir,
            agent_key,
            {
                "agent_key": agent_key,
                "run_id": run_id,
                "task_id": task_id,
                "dispatch": dispatch,
                "host": str(host),
                "transcript_path": transcript_path,
                "bound_at": now,
            },
        )
        updated_disp = replace(
            dispatch_row,
            agent_session_id=agent_key,
            last_activity_at=max(float(dispatch_row.last_activity_at or 0.0), now),
            transcript_path=transcript_path or dispatch_row.transcript_path,
        )
        store.update_dispatch(updated_disp)
    return True


def _deny_tool_response(tool_name: str, deny_reason: str) -> tuple[int, str, str]:
    deny_json = json.dumps(
        {
            "decision": "block",
            "reason": deny_reason,
            "hookSpecificOutput": {
                "hookEventName": "PreToolUse",
                "permissionDecision": "deny",
                "permissionDecisionReason": deny_reason,
            },
        },
        ensure_ascii=False,
    )
    return (2, deny_json + "\n", f"Grove PreToolUse guard blocked {tool_name}: {deny_reason}\n")


def _guard_verdict(
    project_dir: Path,
    bound: _BoundTask,
    tool_name: str,
    tool_input: Mapping[str, Any],
    guard: GuardProtocol | None,
) -> tuple[int, str, str]:
    """What the guard decides about the call of an agent bound to a task: nothing to say when it is allowed,
    the block a host reads out when it is not."""
    from grove.host._stop_hooks import STOP_HOOK_STATE_FILE
    from grove.runtime.driver import DRIVER_PROGRESS_FILE, DRIVER_SESSION_FILE
    from grove.runtime.waiter import WAITER_HEARTBEAT_FILE, WAITER_LAUNCH_FILE

    run_row, task_row, run_id, task_id = bound.run_row, bound.task_row, bound.run_id, bound.task_id
    run_dir = project_dir / ".grove" / "runs" / run_id
    cfg = json.loads(run_row.config_json or "{}")
    ws_cfg = (cfg.get("run") or {}).get("workspace") or {}
    protected_paths = (
        *tuple(ws_cfg.get("protected_paths") or ()),
        f".grove/runs/{run_id}/tasks/{task_id}/order.md",
        f".grove/runs/{run_id}/tasks/{task_id}/orders",
        f".grove/runs/{run_id}/grove.db",
        f".grove/runs/{run_id}/grove.db-wal",
        f".grove/runs/{run_id}/grove.db-shm",
        f".grove/runs/{run_id}/config.json",
        f".grove/runs/{run_id}/views.json",
        f".grove/runs/{run_id}/{WAITER_HEARTBEAT_FILE}",
        f".grove/runs/{run_id}/{WAITER_LAUNCH_FILE}",
        HOOK_BINDINGS_DIR,
        LEGACY_HOOK_BINDINGS_FILE,
        STOP_HOOK_STATE_FILE,
        DRIVER_SESSION_FILE,
        DRIVER_PROGRESS_FILE,
        f".grove/{GUARD_SENTINEL_NAME}",
    )
    allowed_write_dirs: list[Path] = [
        (run_dir / "tasks" / task_id).resolve(),
        (run_dir / "work").resolve(),
    ]
    if task_row.worktree_path:
        allowed_write_dirs.append(Path(task_row.worktree_path).resolve())

    allowed, deny_reason = resolve_guard(guard).check_tool_access(
        tool_name=tool_name,
        tool_input=tool_input,
        allowed_write_dirs=allowed_write_dirs,
        project_dir=project_dir,
        protected_paths=protected_paths,
        hidden_paths=tuple(ws_cfg.get("hidden_paths") or ()),
        mounts=tuple(ws_cfg.get("mounts") or ()),
    )
    if allowed:
        return (0, "", "")
    return _deny_tool_response(tool_name, deny_reason)


def _resolve_active_run_dir(project_dir: Path, hinted_run_id: str | None) -> tuple[str, Path] | None:
    runs_root = (project_dir / ".grove" / "runs").resolve()
    candidate_id = str(hinted_run_id or "").strip()
    if not candidate_id:
        try:
            candidate_id = (project_dir / ".grove" / GUARD_SENTINEL_NAME).read_text(encoding="utf-8").strip()
        except OSError:
            candidate_id = ""
    if not candidate_id:
        return None
    rdir = (runs_root / candidate_id).resolve()
    if not (rdir.is_relative_to(runs_root) and rdir != runs_root and (rdir / "grove.db").is_file()):
        return None
    return (candidate_id, rdir)


def _handle_main_session_pre_tool_use(
    resolved_proj: Path,
    norm_tool: str,
    tool_input: Mapping[str, Any],
    payload: Mapping[str, Any],
) -> tuple[int, str, str]:
    """Track driver session and safe background patrol launches on main-session tool calls."""
    from grove.runtime.driver import DRIVING_TOOL_NAMES, bump_driver_progress, record_driver_session
    from grove.runtime.waiter import parse_safe_wait_command, record_waiter_launch

    raw_sid = payload.get("session_id")
    sid = raw_sid.strip() if isinstance(raw_sid, str) and raw_sid.strip() else ""

    if norm_tool in DRIVING_TOOL_NAMES:
        if sid:
            raw_rid = tool_input.get("run_id")
            rid = raw_rid.strip() if isinstance(raw_rid, str) and raw_rid.strip() else None
            record_driver_session(resolved_proj, sid, run_id=rid)
        return (0, "", "")

    if norm_tool in ("bash", "monitor"):
        parsed_wait = parse_safe_wait_command(str(tool_input.get("command") or ""))
        if parsed_wait is None:
            return (0, "", "")
        target = _resolve_active_run_dir(resolved_proj, parsed_wait.get("run_id"))
        if target is None:
            return (0, "", "")
        rid, rdir = target
        if sid:
            record_driver_session(resolved_proj, sid, run_id=rid)
        if bool(tool_input.get("run_in_background")) or norm_tool == "monitor":
            record_waiter_launch(rdir)
            bump_driver_progress(resolved_proj, rid)
        allow_json = json.dumps(
            {
                "hookSpecificOutput": {
                    "hookEventName": "PreToolUse",
                    "permissionDecision": "allow",
                    "permissionDecisionReason": "Approved Grove background patrol command",
                }
            },
            ensure_ascii=False,
        )
        return (0, allow_json + "\n", "")

    if norm_tool in ("agent", "task"):
        sub_type = str(tool_input.get("subagent_type") or tool_input.get("agent") or "").strip().lower()
        if sub_type == "grove-waiter" and tool_input.get("run_in_background") is not False:
            target = _resolve_active_run_dir(resolved_proj, None)
            if target is not None:
                rid, rdir = target
                if sid:
                    record_driver_session(resolved_proj, sid, run_id=rid)
                record_waiter_launch(rdir)
                bump_driver_progress(resolved_proj, rid)
    return (0, "", "")


def _handle_pre_tool_use(
    *,
    resolved_proj: Path,
    host: HostName | str,
    payload: Mapping[str, Any],
    guard: GuardProtocol | None,
) -> tuple[int, str, str]:
    tool_name = str(payload.get("tool_name") or payload.get("tool") or "").strip()
    if not tool_name:
        return (0, "", "")
    raw_input = payload.get("tool_input")
    tool_input: Mapping[str, Any] = raw_input if isinstance(raw_input, Mapping) else {}
    norm_tool = tool_name.strip().lower().rsplit("__", 1)[-1]
    subagent_id = extract_subagent_id(payload)

    # Main session (no agent_id): never bind to a task order or apply subagent guard.
    if subagent_id is None:
        return _handle_main_session_pre_tool_use(resolved_proj, norm_tool, tool_input, payload)

    tx_path = _extract_transcript_path(payload)
    bound = load_hook_binding(resolved_proj, subagent_id)
    task = _bound_running_task(resolved_proj, bound, transcript_path=tx_path)

    # 0. Fence reclaimed/superseded subagent dispatches so zombies cannot mutate a retried worktree.
    if task is not None and task.fenced_reason is not None:
        return (0, "", "") if norm_tool == "grove_done" else _deny_tool_response(tool_name, task.fenced_reason)

    # 1. A subagent is bound to the task whose work order it reads, unless bound to a running task already
    if task is None and norm_tool in HOOK_READ_TOOLS and _bind_to_order_task(
        resolved_proj,
        host,
        tool_input,
        subagent_id,
        transcript_path=tx_path,
    ):
        return (0, "", "")

    # 2. Enforce Layer-1 GuardProtocol.check_tool_access for bound subagents
    if task is None:
        role = str(payload.get("agent_type") or "")
        if host == HostName.CODEX and role.startswith("grove-") and role != "grove-waiter":
            return _deny_tool_response(
                tool_name, "Read the active order.md first using just the literal shell command in the dispatch."
            )
        return (0, "", "")
    return _guard_verdict(resolved_proj, task, tool_name, tool_input, guard)


def execute_hook_event(
    *,
    project_dir: Path,
    host: HostName | str,
    event: str,
    stdin_text: str = "",
    guard: GuardProtocol | None = None,
) -> tuple[int, str, str]:
    """Process ``grove hook <host> <event>`` payload and return ``(exit_code, stdout_str, stderr_str)``.

    Handles ``PreToolUse`` (main-session driver registration, subagent binding, activity heartbeat,
    reclaimed-dispatch fencing, and Layer-1 workspace guard), ``Stop`` (prevents the driving session from
    going idle while a run is ``running``/``stalled``), and ``SubagentStop`` (enforces ``grove_done`` and
    reclaims abnormally exiting subagents in 0s). Without an unfinished run in the project (no
    ``.grove/guard.on``), every call exits immediately.
    """
    event_name = str(event).strip()
    if event_name not in ("PreToolUse", "Stop", "SubagentStop"):
        return (0, "", "")

    payload = parse_hook_stdin(stdin_text)
    resolved_proj = resolve_hook_project_dir(project_dir, payload, host=host)
    if not guard_is_on(resolved_proj):
        return (0, "", "")

    if host == HostName.CODEX and event_name == "PreToolUse":
        from grove.host._codex_tools import normalize_codex_tool

        payload = normalize_codex_tool(payload, resolved_proj)

    if event_name == "Stop":
        from grove.host._stop_hooks import handle_stop_event

        return handle_stop_event(
            project_dir=resolved_proj,
            payload=payload,
            codex=host == HostName.CODEX,
            load_binding_fn=load_hook_binding,
            clear_bindings_fn=clear_hook_bindings,
        )

    if event_name == "SubagentStop":
        from grove.host._stop_hooks import handle_subagent_stop_event

        return handle_subagent_stop_event(
            project_dir=resolved_proj,
            payload=payload,
            load_binding_fn=load_hook_binding,
            clear_bindings_fn=clear_hook_bindings,
        )

    return _handle_pre_tool_use(
        resolved_proj=resolved_proj,
        host=host,
        payload=payload,
        guard=guard,
    )


def locate_dispatch_transcript(
    project_dir: Path,
    run_id: str,
    task_id: str,
    *,
    agent_id: str | None = None,
    exclude_agent_ids: tuple[str, ...] | list[str] = (),
) -> Path | None:
    """Discover the host session transcript file of an active subagent dispatch."""
    from grove.host.transcripts import find_transcript

    loc = find_transcript(
        project_dir,
        run_id,
        task_id,
        agent_id=agent_id,
        exclude_agent_ids=exclude_agent_ids,
        running=True,
    )
    return loc.path if loc is not None else None


__all__ = [
    "HOOK_BINDINGS_DIR",
    "HOOK_READ_TOOLS",
    "LEGACY_HOOK_BINDINGS_FILE",
    "clear_hook_bindings",
    "derive_agent_session_key",
    "execute_hook_event",
    "extract_subagent_id",
    "hook_binding_path",
    "load_hook_binding",
    "locate_dispatch_transcript",
    "resolve_guard",
    "save_hook_binding",
]
