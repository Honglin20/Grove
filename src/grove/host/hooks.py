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


def derive_agent_session_key(payload: Mapping[str, Any]) -> str:
    for key in ("agent_id", "subagent_id", "agent_session_id", "transcript_path", "session_id"):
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


def _bound_running_task(project_dir: Path, bound: object) -> _BoundTask | None:
    """The task an agent is bound to, when that task is running; ``None`` otherwise.

    The main session is never bound; importing the store only here keeps its cost off its tool calls.
    """
    if not isinstance(bound, Mapping):
        return None
    from grove.runtime.store import SQLiteStore

    run_id = str(bound.get("run_id") or "")
    task_id = str(bound.get("task_id") or "")
    db_file = project_dir / ".grove" / "runs" / run_id / "grove.db"
    if not (run_id and task_id and db_file.is_file()):
        return None
    with SQLiteStore(db_file) as store:
        run_row = store.get_run(run_id)
        task_row = store.get_task(run_id, task_id)
    if run_row is None or task_row is None or task_row.status is not TaskStatus.RUNNING:
        return None
    return _BoundTask(run_row=run_row, task_row=task_row, run_id=run_id, task_id=task_id)


def _bind_to_order_task(project_dir: Path, host: HostName | str, tool_input: Mapping[str, Any], agent_key: str) -> bool:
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
        save_hook_binding(
            project_dir,
            agent_key,
            {
                "agent_key": agent_key,
                "run_id": run_id,
                "task_id": task_id,
                "dispatch": dispatch,
                "host": str(host),
                "bound_at": time.time(),
            },
        )
        if dispatch_row.agent_session_id != agent_key:
            store.update_dispatch(replace(dispatch_row, agent_session_id=agent_key))
    return True


def _guard_verdict(
    project_dir: Path,
    bound: _BoundTask,
    tool_name: str,
    tool_input: Mapping[str, Any],
    guard: GuardProtocol | None,
) -> tuple[int, str, str]:
    """What the guard decides about the call of an agent bound to a task: nothing to say when it is allowed,
    the block a host reads out when it is not."""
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
        HOOK_BINDINGS_DIR,
        LEGACY_HOOK_BINDINGS_FILE,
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


def execute_hook_event(
    *,
    project_dir: Path,
    host: HostName | str,
    event: str,
    stdin_text: str = "",
    guard: GuardProtocol | None = None,
) -> tuple[int, str, str]:
    """Process ``grove hook <host> <event>`` payload and return ``(exit_code, stdout_str, stderr_str)``.

    Only ``PreToolUse`` does any work; the ``SessionStart`` and ``Stop`` entries that earlier installs
    wrote are accepted and ignored. Without an unfinished run in the project (no ``.grove/guard.on``)
    every call is allowed, which keeps the cost of a direct invocation at the import of this module.
    """
    if str(event).strip() != "PreToolUse":
        return (0, "", "")

    resolved_proj = resolve_hook_project_dir(project_dir, parse_hook_stdin(stdin_text))
    if not guard_is_on(resolved_proj):
        return (0, "", "")

    payload = parse_hook_stdin(stdin_text)

    tool_name = str(payload.get("tool_name") or payload.get("tool") or "").strip()
    tool_input = payload.get("tool_input")
    if not isinstance(tool_input, Mapping):
        tool_input = {}
    if not tool_name:
        return (0, "", "")

    norm_tool = tool_name.strip().lower().rsplit("__", 1)[-1]
    agent_key = derive_agent_session_key(payload)
    bound = load_hook_binding(resolved_proj, agent_key)
    task = _bound_running_task(resolved_proj, bound)

    # 1. An agent is bound to the task whose work order it reads, unless it is bound to a running task already
    unbound_read = task is None and norm_tool in HOOK_READ_TOOLS
    if unbound_read and _bind_to_order_task(resolved_proj, host, tool_input, agent_key):
        return (0, "", "")

    # 2. Enforce Layer-1 GuardProtocol.check_tool_access for bound subagents
    if task is None:
        return (0, "", "")
    return _guard_verdict(resolved_proj, task, tool_name, tool_input, guard)


__all__ = [
    "HOOK_BINDINGS_DIR",
    "HOOK_READ_TOOLS",
    "LEGACY_HOOK_BINDINGS_FILE",
    "clear_hook_bindings",
    "derive_agent_session_key",
    "execute_hook_event",
    "hook_binding_path",
    "load_hook_binding",
    "resolve_guard",
    "save_hook_binding",
]
