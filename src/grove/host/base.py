"""Abstract base class, frontmatter compiler, backup/merge utilities, and hook executor for Grove hosts.

Enforces ``grove-v3.md`` §6 installation invariants:
- Non-destructive merge-only edits with automatic ``.bak`` backups before modifying existing files.
- 100% byte-for-byte verbatim preservation of ``methods/<name>/agents/<role>.md`` Markdown bodies,
  compiling only YAML frontmatter per host.
- Universal ``.grove/bin/grove`` CLI shim, ``.grove/install.json`` receipt, and ``.git/info/exclude`` registration.
"""

from __future__ import annotations

import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import time
from abc import ABC, abstractmethod
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any, Mapping, Sequence

import yaml

from grove.runtime._contracts import GuardProtocol, HostInstallReceipt
from grove.runtime.loader import (
    discover_available_methods,
    load_project_config,
    parse_method_manifest,
    resolve_method_dir,
)
from grove.runtime.orders import parse_order_header
from grove.runtime.store import SQLiteStore, write_json_atomic, write_text_atomic
from grove.spec import DispatchStatus, HostName, TaskStatus

_FRONTMATTER_SPLIT_RE = re.compile(r"\A---[ \t]*\r?\n(.*?\r?\n)---[ \t]*(?:\r?\n|$)", re.DOTALL)
_TEMPLATES_DIR = Path(__file__).resolve().parent / "templates"
_HOOK_READ_TOOLS: frozenset[str] = frozenset(
    {"read", "read_file", "view", "view_file", "cat", "notebookread", "notebook_read"}
)


@dataclass(frozen=True, slots=True)
class ParsedAgentTemplate:
    """Parsed host-neutral ``agents/<role>.md`` separating frontmatter metadata from verbatim Markdown body."""

    role_name: str
    description: str
    neutral_tools: tuple[str, ...]
    raw_frontmatter: Mapping[str, Any]
    verbatim_body: str


def split_agent_frontmatter(source_text: str, *, fallback_name: str) -> ParsedAgentTemplate:
    """Split leading YAML frontmatter while keeping ``verbatim_body`` 100% byte-for-byte untouched."""
    match = _FRONTMATTER_SPLIT_RE.match(source_text)
    if match is None:
        return ParsedAgentTemplate(
            role_name=fallback_name,
            description=f"Grove subagent role {fallback_name}",
            neutral_tools=("read", "write", "edit", "bash", "glob", "grep"),
            raw_frontmatter={},
            verbatim_body=source_text,
        )

    fm_raw = yaml.safe_load(match.group(1)) or {}
    if not isinstance(fm_raw, Mapping):
        raise ValueError(f"Agent frontmatter for {fallback_name!r} must be a YAML mapping")
    body = source_text[match.end() :]

    role_name = str(fm_raw.get("name") or fallback_name).strip() or fallback_name
    desc = str(fm_raw.get("description") or f"Grove subagent role {role_name}").strip()
    raw_tools = fm_raw.get("tools")
    if isinstance(raw_tools, Sequence) and not isinstance(raw_tools, (str, bytes)):
        tools_tuple = tuple(str(t).strip() for t in raw_tools if str(t).strip())
    else:
        tools_tuple = ("read", "write", "edit", "bash", "glob", "grep")

    return ParsedAgentTemplate(
        role_name=role_name,
        description=desc,
        neutral_tools=tools_tuple,
        raw_frontmatter=dict(fm_raw),
        verbatim_body=body,
    )


def load_skill_template(*, bg_param: str) -> str:
    """Load ``templates/SKILL.md`` and substitute the host's background subagent parameter name."""
    raw = (_TEMPLATES_DIR / "SKILL.md").read_text(encoding="utf-8")
    return raw.replace("{{BG_PARAM}}", bg_param)


def load_waiter_template() -> ParsedAgentTemplate:
    """Load ``templates/grove-waiter.md`` as a ``ParsedAgentTemplate``."""
    raw = (_TEMPLATES_DIR / "grove-waiter.md").read_text(encoding="utf-8")
    return split_agent_frontmatter(raw, fallback_name="grove-waiter")


def rel_posix(path: Path, project_dir: Path) -> str:
    resolved_p = Path(path).resolve()
    resolved_proj = Path(project_dir).resolve()
    if resolved_p.is_relative_to(resolved_proj):
        return resolved_p.relative_to(resolved_proj).as_posix()
    return resolved_p.as_posix()


def backup_before_modify(target: Path, project_dir: Path, backups: list[str]) -> None:
    """Create ``<target>.bak`` once if ``target`` already exists on disk before modification."""
    if not target.is_file():
        return
    bak = Path(f"{target}.bak")
    shutil.copy2(target, bak)
    rel_bak = rel_posix(bak, project_dir)
    if rel_bak not in backups:
        backups.append(rel_bak)


def record_written(target: Path, project_dir: Path, written: list[str]) -> None:
    rel = rel_posix(target, project_dir)
    if rel not in written:
        written.append(rel)


def install_cli_shim(project_dir: Path, written: list[str]) -> Path:
    """Create executable ``.grove/bin/grove`` shim invoking the active Python interpreter."""
    bin_dir = project_dir / ".grove" / "bin"
    bin_dir.mkdir(parents=True, exist_ok=True)
    posix_shim = bin_dir / "grove"
    py_quoted = shlex.quote(sys.executable)
    repo_src = Path(__file__).resolve().parents[2]
    shim_script = (
        "#!/usr/bin/env sh\n"
        f'if [ -n "$PYTHONPATH" ]; then\n'
        f'  export PYTHONPATH={shlex.quote(str(repo_src))}:"$PYTHONPATH"\n'
        f"else\n"
        f"  export PYTHONPATH={shlex.quote(str(repo_src))}\n"
        f"fi\n"
        f"exec {py_quoted} -m grove \"$@\"\n"
    )
    write_text_atomic(posix_shim, shim_script, mode=0o755)
    record_written(posix_shim, project_dir, written)

    if os.name == "nt":
        cmd_shim = bin_dir / "grove.cmd"
        cmd_script = f'@echo off\r\n"{sys.executable}" -m grove %*\r\n'
        write_text_atomic(cmd_shim, cmd_script)
        record_written(cmd_shim, project_dir, written)
    return posix_shim


def _is_git_tracked(project_dir: Path, rel_entry: str) -> bool:
    cleaned = rel_entry.strip("/")
    if not cleaned:
        return False
    try:
        proc = subprocess.run(
            ["git", "ls-files", "--error-unmatch", cleaned],
            cwd=project_dir,
            capture_output=True,
            text=True,
            check=False,
        )
        return proc.returncode == 0
    except OSError:
        return False


def ensure_project_git_excludes(project_dir: Path, candidate_entries: Sequence[str]) -> tuple[str, ...]:
    """Append untracked Grove & host entries to ``<git_common_dir>/info/exclude`` without touching ``.gitignore``."""
    try:
        proc = subprocess.run(
            ["git", "rev-parse", "--git-common-dir"],
            cwd=project_dir,
            capture_output=True,
            text=True,
            check=False,
        )
    except OSError:
        return ()
    if proc.returncode != 0 or not proc.stdout.strip():
        return ()

    raw_git_dir = Path(proc.stdout.strip())
    git_common = raw_git_dir if raw_git_dir.is_absolute() else (project_dir / raw_git_dir).resolve()
    info_dir = git_common / "info"
    info_dir.mkdir(parents=True, exist_ok=True)
    exclude_file = info_dir / "exclude"

    existing_text = exclude_file.read_text(encoding="utf-8") if exclude_file.is_file() else ""
    existing_lines = {line.strip() for line in existing_text.splitlines() if line.strip()}

    to_enforce: list[str] = []
    for entry in candidate_entries:
        if not _is_git_tracked(project_dir, entry):
            to_enforce.append(entry)

    appended: list[str] = []
    new_lines: list[str] = []
    for entry in to_enforce:
        if entry not in existing_lines:
            existing_lines.add(entry)
            new_lines.append(entry)
            appended.append(entry)

    if new_lines:
        prefix = existing_text if (not existing_text or existing_text.endswith("\n")) else f"{existing_text}\n"
        write_text_atomic(exclude_file, prefix + "\n".join(new_lines) + "\n")

    return tuple(to_enforce)


def collect_target_method_manifests(project_dir: Path, method_ref: str | None) -> list[dict[str, Any]]:
    """Collect method manifests to compile during ``grove install``."""
    refs: list[str] = []
    if method_ref:
        refs.append(method_ref)
    elif (project_dir / "grove.yml").is_file():
        try:
            cfg = load_project_config(project_dir)
            refs.append(cfg.method_ref)
        except Exception:
            pass

    manifests: list[dict[str, Any]] = []
    seen_names: set[str] = set()
    for ref in refs:
        mdir = resolve_method_dir(project_dir, ref)
        manifest = parse_method_manifest(mdir)
        if manifest["name"] not in seen_names:
            seen_names.add(manifest["name"])
            manifests.append(manifest)

    if not manifests:
        for mdir in discover_available_methods(project_dir):
            try:
                manifest = parse_method_manifest(mdir)
                if manifest["name"] not in seen_names:
                    seen_names.add(manifest["name"])
                    manifests.append(manifest)
            except Exception:
                continue

    return manifests


class HostAdapter(ABC):
    """Open/Closed base interface for Grove coding-agent host integrations (Spec v3.1 §6)."""

    host_name: HostName
    background_dispatch_param: str = "run_in_background"

    @abstractmethod
    def host_exclude_entries(self) -> tuple[str, ...]:
        """Return ``.git/info/exclude`` patterns owned by this host adapter."""

    @abstractmethod
    def compile_agent_markdown(self, method_name: str, parsed: ParsedAgentTemplate) -> str:
        """Compile YAML frontmatter for ``grove-<method>-<role>.md`` while keeping ``parsed.verbatim_body`` exact."""

    @abstractmethod
    def compile_waiter_markdown(self, parsed: ParsedAgentTemplate) -> str:
        """Compile YAML frontmatter for ``grove-waiter.md``."""

    @abstractmethod
    def install_host_files(
        self,
        project_dir: Path,
        manifests: Sequence[Mapping[str, Any]],
        *,
        written: list[str],
        backups: list[str],
    ) -> None:
        """Write/merge skills, compiled agents, MCP servers, permissions, and hooks for ``project_dir``."""

    def install(self, project_dir: Path, *, method_ref: str | None = None) -> HostInstallReceipt:
        """Execute full non-destructive host installation and persist ``.grove/install.json``."""
        resolved_proj = Path(project_dir).resolve()
        resolved_proj.mkdir(parents=True, exist_ok=True)
        manifests = collect_target_method_manifests(resolved_proj, method_ref)

        written: list[str] = []
        backups: list[str] = []

        install_cli_shim(resolved_proj, written)
        self.install_host_files(
            resolved_proj,
            manifests,
            written=written,
            backups=backups,
        )

        raw_excludes = [
            "/.grove/",
            "/grove.yml",
            "/.grove_pyshim/",
            *self.host_exclude_entries(),
            *(f"/{b.lstrip('/')}" for b in backups),
        ]
        exclude_candidates = tuple(dict.fromkeys(raw_excludes))
        enforced_excludes = ensure_project_git_excludes(resolved_proj, exclude_candidates)

        receipt_path = resolved_proj / ".grove" / "install.json"
        record_written(receipt_path, resolved_proj, written)
        receipt = HostInstallReceipt(
            host=self.host_name,
            project_dir=resolved_proj,
            method_names=tuple(str(m["name"]) for m in manifests),
            written_files=tuple(written),
            backup_files=tuple(backups),
            git_exclude_entries=enforced_excludes,
            installed_at=time.time(),
        )
        write_json_atomic(receipt_path, receipt.to_dict())
        return receipt


# ---------------------------------------------------------------------------
# Layer-1 Hook Binding & PreToolUse Sandbox Enforcement (grove hook <host> <event>)
# ---------------------------------------------------------------------------


def _load_hook_bindings(project_dir: Path) -> dict[str, dict[str, Any]]:
    path = project_dir / ".grove" / "hook_bindings.json"
    if not path.is_file():
        return {}
    try:
        loaded = json.loads(path.read_text(encoding="utf-8"))
        return loaded if isinstance(loaded, dict) else {}
    except (OSError, json.JSONDecodeError):
        return {}


def _save_hook_bindings(project_dir: Path, bindings: Mapping[str, Mapping[str, Any]]) -> None:
    write_json_atomic(project_dir / ".grove" / "hook_bindings.json", dict(bindings))


def _derive_agent_session_key(payload: Mapping[str, Any]) -> str:
    for key in ("agent_id", "subagent_id", "agent_session_id", "transcript_path", "session_id"):
        val = payload.get(key)
        if isinstance(val, str) and val.strip():
            return val.strip()
    return "default"


def _resolve_guard(guard: GuardProtocol | None = None) -> GuardProtocol:
    if guard is not None:
        return guard
    from grove.runtime.guard import WorkspaceGuard

    return WorkspaceGuard()


def execute_hook_event(
    *,
    project_dir: Path,
    host: HostName | str,
    event: str,
    stdin_text: str = "",
    guard: GuardProtocol | None = None,
) -> tuple[int, str, str]:
    """Process ``grove hook <host> <event>`` payload and return ``(exit_code, stdout_str, stderr_str)``."""
    resolved_proj = Path(project_dir).resolve()
    payload: dict[str, Any] = {}
    if stdin_text and stdin_text.strip():
        try:
            parsed = json.loads(stdin_text)
            if isinstance(parsed, dict):
                payload = parsed
        except json.JSONDecodeError:
            payload = {}

    if not (resolved_proj / ".grove").exists() and isinstance(payload.get("cwd"), str):
        cand_cwd = Path(payload["cwd"]).resolve()
        for parent in (cand_cwd, *cand_cwd.parents):
            if (parent / ".grove").is_dir() or (parent / "grove.yml").is_file():
                resolved_proj = parent
                break

    ev_norm = event.strip()
    agent_key = _derive_agent_session_key(payload)

    if ev_norm == "SessionStart":
        (resolved_proj / ".grove").mkdir(parents=True, exist_ok=True)
        return (0, "", "")

    if ev_norm == "Stop":
        bindings = _load_hook_bindings(resolved_proj)
        entry = bindings.get(agent_key)
        if isinstance(entry, dict):
            rid = str(entry.get("run_id") or "")
            tid = str(entry.get("task_id") or "")
            db_file = resolved_proj / ".grove" / "runs" / rid / "grove.db"
            if db_file.is_file():
                with SQLiteStore(db_file) as store:
                    t_row = store.get_task(rid, tid)
                    if t_row is None or t_row.status is not TaskStatus.RUNNING:
                        bindings.pop(agent_key, None)
                        _save_hook_bindings(resolved_proj, bindings)
        return (0, "", "")

    if ev_norm != "PreToolUse":
        return (0, "", "")

    tool_name = str(payload.get("tool_name") or payload.get("tool") or "").strip()
    tool_input = payload.get("tool_input")
    if not isinstance(tool_input, Mapping):
        tool_input = {}

    if not tool_name:
        return (0, "", "")

    norm_tool = tool_name.strip().lower().rsplit("__", 1)[-1]
    bindings = _load_hook_bindings(resolved_proj)
    bound = bindings.get(agent_key)

    active_run_row = None
    active_task_row = None
    active_rid = ""
    active_tid = ""
    if isinstance(bound, Mapping):
        cand_rid = str(bound.get("run_id") or "")
        cand_tid = str(bound.get("task_id") or "")
        cand_db = resolved_proj / ".grove" / "runs" / cand_rid / "grove.db"
        if cand_rid and cand_tid and cand_db.is_file():
            with SQLiteStore(cand_db) as store:
                r_chk = store.get_run(cand_rid)
                t_chk = store.get_task(cand_rid, cand_tid)
            if r_chk is not None and t_chk is not None and t_chk.status is TaskStatus.RUNNING:
                active_run_row = r_chk
                active_task_row = t_chk
                active_rid = cand_rid
                active_tid = cand_tid

    # 1. Automatic race-free agent_id -> task_id binding ONLY when not already bound to an active running task
    raw_file = tool_input.get("file_path") or tool_input.get("path")
    if (
        active_task_row is None
        and norm_tool in _HOOK_READ_TOOLS
        and isinstance(raw_file, str)
        and raw_file.strip()
    ):
        cand_file = Path(raw_file.strip())
        resolved_file = cand_file.resolve() if cand_file.is_absolute() else (resolved_proj / cand_file).resolve()
        if resolved_file.name == "order.md" and resolved_file.is_file():
            try:
                header = parse_order_header(resolved_file.read_text(encoding="utf-8"))
            except OSError:
                header = None
            if header is not None:
                rid = str(header["run_id"])
                tid = str(header["task_id"])
                disp_num = int(header["dispatch"])
                runs_root = (resolved_proj / ".grove" / "runs").resolve()
                canonical_order = (resolved_proj / ".grove" / "runs" / rid / "tasks" / tid / "order.md").resolve()
                db_file = resolved_proj / ".grove" / "runs" / rid / "grove.db"
                if (
                    canonical_order.is_relative_to(runs_root)
                    and resolved_file == canonical_order
                    and db_file.is_file()
                ):
                    with SQLiteStore(db_file) as store:
                        r_row = store.get_run(rid)
                        t_row = store.get_task(rid, tid)
                        d_row = store.get_dispatch(rid, tid, disp_num)
                        if (
                            r_row is not None
                            and t_row is not None
                            and t_row.status is TaskStatus.RUNNING
                            and d_row is not None
                            and d_row.status is DispatchStatus.RUNNING
                        ):
                            bindings[agent_key] = {
                                "run_id": rid,
                                "task_id": tid,
                                "dispatch": disp_num,
                                "host": str(host),
                                "bound_at": time.time(),
                            }
                            _save_hook_bindings(resolved_proj, bindings)
                            if d_row.agent_session_id != agent_key:
                                store.update_dispatch(replace(d_row, agent_session_id=agent_key))
                            return (0, "", "")

    # 2. Enforce Layer-1 GuardProtocol.check_tool_access for bound subagents
    if active_run_row is None or active_task_row is None:
        return (0, "", "")

    rid = active_rid
    tid = active_tid
    rdir = resolved_proj / ".grove" / "runs" / rid
    run_row = active_run_row
    task_row = active_task_row

    cfg = json.loads(run_row.config_json or "{}")
    ws_cfg = ((cfg.get("run") or {}).get("workspace") or {})
    protected_paths = (
        *tuple(ws_cfg.get("protected_paths") or ()),
        f".grove/runs/{rid}/tasks/{tid}/order.md",
        f".grove/runs/{rid}/tasks/{tid}/orders",
        f".grove/runs/{rid}/grove.db",
        f".grove/runs/{rid}/grove.db-wal",
        f".grove/runs/{rid}/grove.db-shm",
        f".grove/runs/{rid}/config.json",
        f".grove/runs/{rid}/views.json",
        ".grove/hook_bindings.json",
    )
    hidden_paths = tuple(ws_cfg.get("hidden_paths") or ())
    mounts = tuple(ws_cfg.get("mounts") or ())

    allowed_write_dirs: list[Path] = [
        (rdir / "tasks" / tid).resolve(),
        (rdir / "work").resolve(),
    ]
    if task_row.worktree_path:
        allowed_write_dirs.append(Path(task_row.worktree_path).resolve())

    active_guard = _resolve_guard(guard)
    allowed, deny_reason = active_guard.check_tool_access(
        tool_name=tool_name,
        tool_input=tool_input,
        allowed_write_dirs=allowed_write_dirs,
        project_dir=resolved_proj,
        protected_paths=protected_paths,
        hidden_paths=hidden_paths,
        mounts=mounts,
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


__all__ = [
    "HostAdapter",
    "ParsedAgentTemplate",
    "backup_before_modify",
    "collect_target_method_manifests",
    "ensure_project_git_excludes",
    "execute_hook_event",
    "install_cli_shim",
    "load_skill_template",
    "load_waiter_template",
    "record_written",
    "rel_posix",
    "split_agent_frontmatter",
]
