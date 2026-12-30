"""Environment, host integration, orphan process, and orphan worktree diagnostics for Grove v0.3.1.

Checks:
- Python runtime (>= 3.11) and required packages
- SQLite WAL journal and write-transaction capability
- Git CLI availability and repository health
- Host adapter installation receipt (``.grove/install.json``), CLI shim, skill, hooks, and compiled role files
- MCP 2.x server availability and host MCP configuration entry
- Orphan detached jobs (lingering live processes on terminal runs or dead jobs missing ``.exit.json``)
- Orphan worktree checkouts under ``.grove/wt/<run_id>/<task_id>``
"""

from __future__ import annotations

import json
import os
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import tomllib
from collections.abc import Mapping
from importlib import import_module
from pathlib import Path
from typing import Any, Final

from grove.host import detect_host
from grove.runtime import NO_WINDOW, WorkdirSpec, jobs_posix, jobs_windows
from grove.runtime.store import SQLiteStore
from grove.spec import (
    ACTIVE_JOB_STATUSES,
    MCP_TOOL_NAMES,
    PACKAGE_VERSION,
    SPEC_VERSION,
    TERMINAL_RUN_STATUSES,
    HostName,
    TaskStatus,
    resolve_grove_home,
)


def _is_pid_alive(pid: int | None, expected_create_time: float | None = None) -> bool:
    if pid is None or pid <= 0:
        return False
    if os.name == "nt":
        return jobs_windows.is_process_alive(pid, expected_create_time)
    return jobs_posix.is_process_alive(pid, expected_create_time)


# What the package needs besides the standard library, each by the name it is imported under
REQUIRED_PACKAGES: Final = (("PyYAML", "yaml"), ("markdown-it-py", "markdown_it"))


def _check_python() -> dict[str, Any]:
    ver = sys.version_info
    ver_str = f"{ver.major}.{ver.minor}.{ver.micro}"
    if (ver.major, ver.minor) < (3, 11):
        return _result("python", "error", f"Python >= 3.11 required, found {ver_str} ({sys.executable})")
    for package, module in REQUIRED_PACKAGES:
        try:
            import_module(module)
        except ImportError as exc:
            return _result("python", "error", f"{package} dependency missing in {sys.executable}: {exc}")
    return _result("python", "ok", f"Python {ver_str} ({sys.executable})")


def _check_sqlite(project_dir: Path) -> dict[str, Any]:
    probe_parent = project_dir / ".grove" if (project_dir / ".grove").is_dir() else None
    try:
        probe_dir = str(probe_parent) if probe_parent else None
        with tempfile.TemporaryDirectory(prefix="grove-doc-sql-", dir=probe_dir) as td:
            probe_db = Path(td) / "wal_probe.db"
            conn = sqlite3.connect(str(probe_db), isolation_level=None, timeout=5.0)
            try:
                mode_row = conn.execute("PRAGMA journal_mode = WAL").fetchone()
                journal_mode = str(mode_row[0]).lower() if mode_row else "unknown"
                conn.execute("BEGIN IMMEDIATE")
                conn.execute("CREATE TABLE probe (id INTEGER PRIMARY KEY)")
                conn.execute("INSERT INTO probe (id) VALUES (1)")
                conn.execute("COMMIT")
            finally:
                conn.close()
    except sqlite3.Error as exc:
        return _result("sqlite", "error", f"SQLite {sqlite3.sqlite_version} WAL/transaction probe failed: {exc}")

    if journal_mode != "wal":
        return _result(
            "sqlite", "warn", f"SQLite {sqlite3.sqlite_version} opened journal_mode={journal_mode!r} instead of 'wal'"
        )
    return _result("sqlite", "ok", f"SQLite {sqlite3.sqlite_version} (WAL + BEGIN IMMEDIATE verified)")


def _check_git(project_dir: Path) -> dict[str, Any]:
    git_bin = shutil.which("git")
    if git_bin is None:
        return _result("git", "error", "git executable not found on PATH")

    ver_proc = subprocess.run(
        ["git", "--version"],
        creationflags=NO_WINDOW,
        capture_output=True,
        text=True,
        check=False,
    )
    if ver_proc.returncode != 0:
        return _result("git", "error", f"git --version failed: {(ver_proc.stderr or ver_proc.stdout).strip()}")
    git_ver = ver_proc.stdout.strip()

    repo_proc = subprocess.run(
        ["git", "rev-parse", "--git-common-dir"],
        creationflags=NO_WINDOW,
        cwd=project_dir,
        capture_output=True,
        text=True,
        check=False,
    )
    if repo_proc.returncode != 0:
        return _result(
            "git", "warn", f"{git_ver}; {project_dir} is not inside a Git repository (worktree features disabled)"
        )

    raw_common = Path(repo_proc.stdout.strip())
    git_common = raw_common if raw_common.is_absolute() else (project_dir / raw_common).resolve()
    exclude_path = git_common / "info" / "exclude"
    return _result("git", "ok", f"{git_ver} (repository healthy; exclude={exclude_path})")


def _result(name: str, status: str, detail: str) -> dict[str, Any]:
    return {"name": name, "status": status, "ok": status != "error", "detail": detail}


def _read_json_dict(path: Path) -> dict[str, Any]:
    try:
        loaded = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return loaded if isinstance(loaded, dict) else {}


def _is_dynamic_method_role_path(rel_str: str) -> bool:
    norm = rel_str.replace("\\", "/").lstrip("/")
    parts = norm.split("/")
    return (
        len(parts) >= 3
        and parts[-2] == "agents"
        and parts[-1].startswith("grove-")
        and parts[-1].endswith((".md", ".toml"))
        and parts[-1] not in ("grove-waiter.md", "grove-waiter.toml")
    )


def _missing_written_files(root: Path, receipt: Mapping[str, Any]) -> list[str]:
    return [
        rel_str
        for rel_str in receipt.get("written_files") or ()
        if isinstance(rel_str, str)
        and rel_str.strip()
        and not _is_dynamic_method_role_path(rel_str)
        and not (root / rel_str).is_file()
    ]


def _parse_receipt_host(receipt: Mapping[str, Any]) -> HostName | None:
    try:
        return HostName(str(receipt["host"]))
    except (KeyError, ValueError):
        return None


_REQUIRED_CLAUDE_HOOKS: Final[tuple[str, ...]] = ("PreToolUse", "Stop", "SubagentStop")


def _missing_grove_hooks(settings_file: Path, host: HostName) -> list[str]:
    hooks = _read_json_dict(settings_file).get("hooks") or {}
    missing: list[str] = []
    for ev_name in _REQUIRED_CLAUDE_HOOKS:
        marker = f"grove hook {host} {ev_name}"
        found = any(
            isinstance(entry, dict)
            and isinstance(entry.get("hooks"), list)
            and any(isinstance(item, dict) and marker in str(item.get("command", "")) for item in entry["hooks"])
            for entry in (hooks.get(ev_name) or [])
        )
        if not found:
            missing.append(ev_name)
    return missing


def _check_user_install() -> tuple[dict[str, Any] | None, HostName | None, Path | None]:
    """Check the user-level installation recorded in ``$GROVE_HOME/install.json`` (``scope: user``)."""
    receipt_path = resolve_grove_home() / "install.json"
    receipt = _read_json_dict(receipt_path)
    if not receipt or receipt.get("scope") != "user":
        return (None, None, None)

    host_enum = _parse_receipt_host(receipt)
    if host_enum is None:
        return (_result("host", "error", f"Corrupt {receipt_path}: unknown or missing 'host'"), None, None)

    root = Path(str(receipt.get("project_dir") or Path.home()))
    if missing := _missing_written_files(root, receipt):
        return (
            _result("host", "error", f"User-level installation for {host_enum} is missing files: {missing}"),
            host_enum,
            root,
        )
    if host_enum in (HostName.CLAUDE, HostName.CAC):
        settings_file = root / (".claude" if host_enum is HostName.CLAUDE else ".cac") / "settings.json"
        missing_hooks = _missing_grove_hooks(settings_file, host_enum)
        if missing_hooks:
            return (
                _result(
                    "host",
                    "error",
                    f"{settings_file} is missing Grove hook(s) {missing_hooks}; run 'grove install' again "
                    "(an open Claude Code session may have rewritten the file)",
                ),
                host_enum,
                root,
            )
    return (
        _result(
            "host",
            "ok",
            f"Host '{host_enum}' installed at user level for every project "
            f"({len(receipt.get('written_files') or ())} files under {root}, v{receipt.get('version') or '?'})",
        ),
        host_enum,
        root,
    )


def _check_project_host(
    project_dir: Path,
    *,
    user_host: HostName | None = None,
) -> tuple[dict[str, Any] | None, HostName | None]:
    """Check a project-scope installation (``<project>/.grove/install.json`` with ``scope`` unset or ``project``)."""
    receipt_path = project_dir / ".grove" / "install.json"
    receipt = _read_json_dict(receipt_path)
    if not receipt or receipt.get("scope") == "user":
        return (None, None)

    host_enum = _parse_receipt_host(receipt)
    if host_enum is None:
        return (_result("host", "error", "Corrupt .grove/install.json: unknown or missing 'host'"), None)

    missing_files = _missing_written_files(project_dir, receipt)
    shim_path = project_dir / ".grove" / "bin" / "grove"
    if not shim_path.is_file():
        if ".grove/bin/grove" not in missing_files:
            missing_files.append(".grove/bin/grove")
    elif os.name != "nt" and not os.access(shim_path, os.X_OK):
        return (_result("host", "error", f"CLI shim {shim_path} is not executable"), host_enum)

    if host_enum in (HostName.CLAUDE, HostName.CAC):
        cfg_dir = ".claude" if host_enum is HostName.CLAUDE else ".cac"
        settings_file = project_dir / cfg_dir / "settings.json"
        covered_by_user_hook = user_host is not None and user_host == host_enum
        missing_hooks = (
            _missing_grove_hooks(settings_file, host_enum)
            if settings_file.is_file() and not covered_by_user_hook
            else []
        )
        if missing_hooks:
            return (
                _result(
                    "host",
                    "error",
                    f"{cfg_dir}/settings.json is missing required Grove hook(s): {missing_hooks}",
                ),
                host_enum,
            )

    if missing_files:
        return (
            _result("host", "error", f"Host {host_enum} installation is missing files: {missing_files}"),
            host_enum,
        )

    methods = receipt.get("method_names") or []
    return (
        _result(
            "host",
            "ok",
            f"Host '{host_enum}' installed in this project (methods={methods}, "
            f"files={len(receipt.get('written_files') or ())})",
        ),
        host_enum,
    )


def _expected_role_files(project_dir: Path, host: HostName | None = None) -> list[str]:
    """File names of the role files the project's ``grove.yml`` method compiles to (``[]`` when unknown)."""
    from grove.host.templates import split_agent_frontmatter
    from grove.runtime.loader import load_project_config, parse_method_manifest, resolve_method_dir

    try:
        method_ref = load_project_config(project_dir).method_ref
        manifest = parse_method_manifest(resolve_method_dir(project_dir, method_ref))
        names: list[str] = []
        for agent_src in manifest.get("agent_files", ()):
            src_path = Path(agent_src)
            parsed = split_agent_frontmatter(src_path.read_text(encoding="utf-8"), fallback_name=src_path.stem)
            suffix = "toml" if host == HostName.CODEX else "md"
            names.append(f"grove-{manifest['name']}-{parsed.role_name}.{suffix}")
    except Exception:
        return []
    return sorted(names)


def _check_codex_install(receipt_path: Path, project_dir: Path | None, name: str) -> dict[str, Any]:
    from grove.host.codex import HOOK_EVENTS, codex_home, is_codex_hook

    receipt = _read_json_dict(receipt_path)
    scope = "project" if project_dir else "user"
    if _parse_receipt_host(receipt) != HostName.CODEX or receipt.get("scope") != scope:
        return _result(name, "error", f"Invalid Codex receipt {receipt_path}")
    if missing := _missing_written_files(project_dir or Path.home(), receipt):
        return _result(name, "error", f"Codex {scope} installation is missing files: {missing}")
    directory = project_dir / ".codex" if project_dir else codex_home()
    hooks = _read_json_dict(directory / "hooks.json").get("hooks")
    for event in HOOK_EVENTS:
        groups = hooks.get(event) if isinstance(hooks, dict) else None
        if not isinstance(groups, list) or not any(
            is_codex_hook(item, event)
            for group in groups if isinstance(group, dict) and isinstance(group.get("hooks"), list)
            for item in group["hooks"]
        ):
            return _result(name, "error", f"{directory / 'hooks.json'} missing Grove {event}")
    if name != "host" and (problem := _host_mcp_problem(directory, HostName.CODEX, codex_config=True)):
        return _result(name, "error", problem)
    return _result(name, "ok", f"Codex {scope} installation in {directory}. Check trust in /hooks.")


def _check_host(project_dir: Path) -> tuple[list[dict[str, Any]], HostName | None, Path | None]:
    """Host integration checks: the user-level installation, a project-scope one, and the project's role files."""
    checks: list[dict[str, Any]] = []
    host: HostName | None = None
    user_root: Path | None = None

    user_check, user_host, user_root = _check_user_install()
    if user_check is not None:
        checks.append(user_check)
        host = user_host

    project_check, project_host = _check_project_host(
        project_dir,
        user_host=user_host if user_check and user_check["ok"] else None,
    )
    if project_check is not None:
        checks.append(project_check)
        host = project_host or host

    for receipt_path, project in (
        (resolve_grove_home() / "install-codex.json", None),
        (project_dir / ".grove/install-codex.json", project_dir),
    ):
        if receipt_path.is_file():
            name = "host" if host is None else "codex_user" if project is None else "codex_project"
            checks.append(_check_codex_install(receipt_path, project, name))
            host = host or HostName.CODEX

    if not checks:
        checks.append(
            _result(
                "host",
                "warn",
                f"Host not yet installed (detected={detect_host(project_dir)}). "
                "Run 'grove install' once per machine, or 'grove install --scope project' here.",
            )
        )

    if (project_dir / "grove.yml").is_file():
        receipt_name = "agents-codex.json" if host == HostName.CODEX else "agents.json"
        agents_receipt = _read_json_dict(project_dir / ".grove" / receipt_name)
        receipt_host = agents_receipt.get("host")
        cfg_dirname = ""
        if host is None or receipt_host == str(host):
            cfg_dirname = str(agents_receipt.get("agents_dir") or "").replace("\\", "/").removesuffix("/agents")
        if not cfg_dirname:
            cfg_dirname = ".claude" if host in (None, HostName.CLAUDE) else f".{host}"
        expected = _expected_role_files(project_dir, host)
        missing = [name for name in expected if not (project_dir / cfg_dirname / "agents" / name).is_file()]
        if expected and missing:
            checks.append(
                _result(
                    "role_files",
                    "warn",
                    f"Role files of the project's method are not in {cfg_dirname}/agents: {missing}. "
                    "'/grove <method>' or 'grove start' compiles them before every run.",
                )
            )
        elif expected:
            checks.append(
                _result(
                    "role_files",
                    "ok",
                    f"{len(expected)} role file(s) of the project's method present in {cfg_dirname}/agents",
                )
            )

    return (checks, host, user_root)


def _mcp_entry_problem(entry: Any) -> str | None:
    """Describe why a ``grove`` server entry cannot be started, or ``None`` when it can."""
    if not isinstance(entry, Mapping) or not isinstance(entry.get("command"), str) or not entry["command"].strip():
        return "does not define a command"
    if not Path(entry["command"]).is_file():
        return f"points at a missing interpreter {entry['command']!r}; run 'grove install' again"
    return None


# Where a host keeps the MCP servers of a project: the file, the table inside it, and how a message names
# the ``grove`` entry. A host not listed here needs no file.
_HOST_MCP_FILES: dict[HostName, tuple[str, str, str]] = {
    HostName.CLAUDE: (".mcp.json", "mcpServers", "mcpServers.grove"),
    HostName.CAC: (".mcp.json", "mcpServers", "mcpServers.grove"),
    HostName.OPENCODE: ("opencode.json", "mcp", "mcp.grove"),
    HostName.CODEX: (".codex/config.toml", "mcp_servers", "[mcp_servers.grove]"),
}


def _host_mcp_problem(project_dir: Path, host: HostName | None, *, codex_config: bool = False) -> str | None:
    """Why the ``grove`` server entry of the host's MCP file cannot be started, or ``None`` when all is well."""
    if host is None or host not in _HOST_MCP_FILES:
        return None
    rel, table, entry_name = _HOST_MCP_FILES[host]
    if codex_config:
        rel = "config.toml"
    path = project_dir / rel
    if not path.is_file():
        return f"{rel} missing for installed host '{host}'"
    try:
        text = path.read_text(encoding="utf-8")
        parsed = tomllib.loads(text) if rel.endswith(".toml") else json.loads(text)
    except (OSError, json.JSONDecodeError, tomllib.TOMLDecodeError) as exc:
        return f"Invalid {rel}: {exc}"
    # A file that parses but is not an object with the table in it defines no server, as far as the host is concerned
    servers = parsed.get(table) if isinstance(parsed, Mapping) else None
    entry = servers.get("grove") if isinstance(servers, Mapping) else None
    if not isinstance(entry, Mapping) or not entry.get("command"):
        return f"{rel} does not define {entry_name} command"
    if codex_config:
        if problem := _mcp_entry_problem(entry):
            return f"{entry_name} {problem}"
        env = entry.get("env")
        if not isinstance(env, dict) or env.get("GROVE_CODEX_HOST") != "1" or entry.get("enabled") is False:
            return f"{entry_name} is disabled or missing GROVE_CODEX_HOST"
    return None


def _check_mcp(
    project_dir: Path,
    installed_host: HostName | None,
    user_root: Path | None,
    project_scope: bool,
) -> dict[str, Any]:
    try:
        from grove.mcp import MCPServer, create_mcp_server
    except ImportError as exc:
        return _result("mcp", "error", f"MCP 2.x SDK (mcp.server.mcpserver) unavailable: {exc}")

    srv = create_mcp_server(project_dir)
    if not isinstance(srv, MCPServer):
        return _result("mcp", "error", f"Expected MCPServer instance, got {type(srv).__name__}")

    ready = f"MCPServer('grove') ready with {len(MCP_TOOL_NAMES)} canonical tools"
    if installed_host == HostName.CODEX and not project_scope:
        from grove.host.codex import codex_home

        project = (project_dir / ".grove/install-codex.json").is_file()
        directory = project_dir / ".codex" if project else codex_home()
        problem = _host_mcp_problem(directory, HostName.CODEX, codex_config=True)
        return _result("mcp", "error", problem) if problem else _result("mcp", "ok", f"{ready} ({directory})")

    if user_root is not None and (not project_scope) and installed_host in (None, HostName.CLAUDE):
        return _user_level_mcp_result(user_root, ready)

    if not project_scope:
        return _result("mcp", "ok", f"{ready} (no installation recorded)")

    problem = _host_mcp_problem(project_dir, installed_host)
    if problem:
        return _result("mcp", "error", problem)
    return _result("mcp", "ok", ready)


def _user_level_mcp_result(user_root: Path, ready: str) -> dict[str, Any]:
    """The ``grove`` entry of the user-level MCP configuration: present, startable, and for every project."""
    # One user-level entry serves every project, so it must not name one.
    settings = user_root / ".claude.json"
    entry = (_read_json_dict(settings).get("mcpServers") or {}).get("grove")
    if not isinstance(entry, Mapping):
        return _result("mcp", "error", f"{settings} has no mcpServers.grove entry; run 'grove install' again")
    problem = _mcp_entry_problem(entry)
    if problem:
        return _result("mcp", "error", f"User-level mcpServers.grove {problem}")
    if "--project-dir" in (entry.get("args") or []):
        return _result(
            "mcp",
            "warn",
            "User-level mcpServers.grove names one project; run 'grove install' again so it serves every project",
        )
    return _result("mcp", "ok", f"{ready} (user-level entry in {settings})")


def _orphan_reason(job: Any, run_terminal: bool) -> str | None:
    """Why a job the database knows was left behind, or ``None`` when it was not."""
    exit_exists = bool(job.exit_path and Path(job.exit_path).is_file())
    alive = _is_pid_alive(job.pid, job.proc_create_time)
    if run_terminal and alive:
        return "process_still_alive_on_terminal_run"
    if job.status in ACTIVE_JOB_STATUSES and not exit_exists and not alive:
        return "active_job_process_dead_without_exit_receipt"
    return None


def _jobs_of_run(run_dir: Path, run_id: str) -> tuple[list[dict[str, Any]], set[str]]:
    """The jobs of one run that were left behind, and the ids of all the jobs its database knows."""
    orphans: list[dict[str, Any]] = []
    seen_job_ids: set[str] = set()
    db_file = run_dir / "grove.db"
    if not db_file.is_file():
        return (orphans, seen_job_ids)
    try:
        with SQLiteStore(db_file) as store:
            run_row = store.get_run(run_id)
            run_terminal = run_row is not None and run_row.status in TERMINAL_RUN_STATUSES
            for job in store.list_jobs(run_id):
                seen_job_ids.add(job.job_id)
                reason = _orphan_reason(job, run_terminal)
                if reason is not None:
                    orphans.append(
                        {
                            "run_id": run_id,
                            "job_id": job.job_id,
                            "task_id": job.task_id,
                            "pid": job.pid,
                            "alive": reason == "process_still_alive_on_terminal_run",
                            "reason": reason,
                        }
                    )
    except sqlite3.Error:
        pass
    return (orphans, seen_job_ids)


def _heartbeat_identity(hb_file: Path) -> tuple[int | None, float | None]:
    """The process a heartbeat file names: its pid and when it was created, as far as the file says."""
    pid: int | None = None
    create_time: float | None = None
    try:
        hb_data = json.loads(hb_file.read_text(encoding="utf-8"))
        if isinstance(hb_data, Mapping):
            pid = int(hb_data["pid"]) if hb_data.get("pid") is not None else None
            create_time = float(hb_data["create_time"]) if hb_data.get("create_time") is not None else None
    except (OSError, KeyError, ValueError, TypeError, json.JSONDecodeError):
        pass
    return (pid, create_time)


def _untracked_heartbeats(jobs_dir: Path, seen_job_ids: set[str], run_id: str) -> list[dict[str, Any]]:
    """Heartbeat files of jobs the database does not know and that left no exit receipt."""
    untracked: list[dict[str, Any]] = []
    if not jobs_dir.is_dir():
        return untracked
    for hb_file in sorted(jobs_dir.glob("*.hb")):
        jid = hb_file.stem
        if jid in seen_job_ids or (jobs_dir / f"{jid}.exit.json").is_file():
            continue
        pid, create_time = _heartbeat_identity(hb_file)
        untracked.append(
            {
                "run_id": run_id,
                "job_id": jid,
                "task_id": None,
                "pid": pid,
                "alive": _is_pid_alive(pid, create_time),
                "reason": "untracked_heartbeat_without_exit_receipt",
            }
        )
    return untracked


def _scan_orphan_jobs(project_dir: Path) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    runs_root = project_dir / ".grove" / "runs"
    orphans: list[dict[str, Any]] = []
    if not runs_root.is_dir():
        return (_result("orphan_jobs", "ok", "0 orphan jobs found"), orphans)

    for rdir in sorted(runs_root.iterdir()):
        if not rdir.is_dir():
            continue
        run_id = rdir.name
        found, seen_job_ids = _jobs_of_run(rdir, run_id)
        orphans.extend(found)
        # Also inspect raw .hb files on disk that lack a corresponding .exit.json receipt
        orphans.extend(_untracked_heartbeats(rdir / "jobs", seen_job_ids, run_id))

    status = "warn" if orphans else "ok"
    detail = f"{len(orphans)} orphan job(s) detected" if orphans else "0 orphan jobs found"
    return (_result("orphan_jobs", status, detail), orphans)
def _referenced_worktree_tasks_for_run(db_file: Path, run_id: str) -> tuple[bool, set[str]]:
    """Return ``(run_is_active, referenced_task_ids)`` for ``run_id``."""
    if not db_file.is_file():
        return (False, set())
    try:
        with SQLiteStore(db_file) as store:
            run_row = store.get_run(run_id)
            if run_row is None or run_row.status in TERMINAL_RUN_STATUSES:
                return (False, set())
            active_tasks = store.list_tasks(run_id, statuses=(TaskStatus.READY, TaskStatus.RUNNING))
            referenced: set[str] = set()
            for t in active_tasks:
                referenced.add(t.task_id)
                if t.parent_task_id:
                    referenced.add(t.parent_task_id)
                for ref_id in json.loads(t.ref_task_ids_json or "[]"):
                    referenced.add(str(ref_id))
                if t.cwd_spec and t.cwd_spec.startswith("task:"):
                    referenced.add(t.cwd_spec[len("task:") :].strip())
                if t.workdir_json:
                    spec = WorkdirSpec.from_mapping(json.loads(t.workdir_json))
                    if spec.source_task_id:
                        referenced.add(spec.source_task_id)
                    referenced.update(spec.parents)
            return (True, referenced)
    except (sqlite3.Error, ValueError, json.JSONDecodeError):
        return (False, set())


def _scan_orphan_worktrees(project_dir: Path) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    wt_root = project_dir / ".grove" / "wt"
    runs_root = project_dir / ".grove" / "runs"
    orphans: list[dict[str, Any]] = []
    if not wt_root.is_dir():
        return (_result("orphan_worktrees", "ok", "0 orphan worktrees found"), orphans)

    for run_wt_dir in sorted(wt_root.iterdir()):
        if not run_wt_dir.is_dir() or run_wt_dir.name.startswith("."):
            continue
        run_id = run_wt_dir.name
        db_file = runs_root / run_id / "grove.db"
        run_active, referenced_tids = _referenced_worktree_tasks_for_run(db_file, run_id)

        for task_wt_dir in sorted(run_wt_dir.iterdir()):
            if not task_wt_dir.is_dir() or task_wt_dir.name.startswith("."):
                continue
            tid = task_wt_dir.name
            if not db_file.is_file():
                reason = "missing_run_database"
            elif not run_active:
                reason = "run_already_terminal"
            elif tid not in referenced_tids:
                reason = "unreferenced_by_active_tasks"
            else:
                continue

            orphans.append(
                {
                    "run_id": run_id,
                    "task_id": tid,
                    "path": str(task_wt_dir),
                    "reason": reason,
                }
            )

    status = "warn" if orphans else "ok"
    detail = f"{len(orphans)} orphan worktree(s) detected" if orphans else "0 orphan worktrees found"
    return (_result("orphan_worktrees", status, detail), orphans)


def run_doctor(project_dir: Path | None = None) -> dict[str, Any]:
    """Run full environment and project health diagnostics for ``project_dir``."""
    resolved_proj = Path(project_dir).resolve() if project_dir is not None else Path.cwd().resolve()

    py_check = _check_python()
    sql_check = _check_sqlite(resolved_proj)
    git_check = _check_git(resolved_proj)
    host_checks, installed_host, user_root = _check_host(resolved_proj)
    project_receipt = _read_json_dict(resolved_proj / ".grove" / "install.json")
    project_scope = bool(project_receipt) and project_receipt.get("scope", "project") == "project"
    mcp_check = _check_mcp(resolved_proj, installed_host, user_root, project_scope)
    jobs_check, orphan_jobs = _scan_orphan_jobs(resolved_proj)
    wt_check, orphan_worktrees = _scan_orphan_worktrees(resolved_proj)

    checks = [
        py_check,
        sql_check,
        git_check,
        *host_checks,
        mcp_check,
        jobs_check,
        wt_check,
    ]
    overall_ok = all(bool(c.get("ok", False)) and c.get("status") != "error" for c in checks)
    warnings_count = sum(1 for c in checks if c.get("status") == "warn")

    return {
        "ok": overall_ok,
        "version": PACKAGE_VERSION,
        "spec": SPEC_VERSION,
        "project_dir": str(resolved_proj),
        "installed_host": str(installed_host) if installed_host is not None else None,
        "warnings_count": warnings_count,
        "checks": checks,
        "orphan_jobs": orphan_jobs,
        "orphan_worktrees": orphan_worktrees,
    }


def format_doctor_report(report: Mapping[str, Any]) -> str:
    """Format ``run_doctor`` output for human terminal reading."""
    badge_map = {"ok": "[OK]  ", "warn": "[WARN]", "error": "[ERR] "}
    lines = [
        f"Grove Doctor v{report.get('version', PACKAGE_VERSION)} "
        f"(spec {report.get('spec', SPEC_VERSION)}) — {report.get('project_dir', '')}"
    ]
    for chk in report.get("checks") or ():
        st = str(chk.get("status", "ok"))
        prefix = badge_map.get(st, "[INFO]")
        lines.append(f"  {prefix} {chk.get('name', '')}: {chk.get('detail', '')}")
    verdict = "HEALTHY" if report.get("ok") else "ISSUES DETECTED"
    lines.append(f"Overall: {verdict} (warnings={report.get('warnings_count', 0)})")
    return "\n".join(lines)


__all__ = ["format_doctor_report", "run_doctor"]
