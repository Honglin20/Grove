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
from pathlib import Path
from typing import Any, Mapping

from grove.host import detect_host
from grove.runtime import jobs_posix, jobs_windows
from grove.runtime._contracts import WorkdirSpec
from grove.runtime._proc import NO_WINDOW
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


def _check_python() -> dict[str, Any]:
    ver = sys.version_info
    ver_str = f"{ver.major}.{ver.minor}.{ver.micro}"
    if (ver.major, ver.minor) < (3, 11):
        return {
            "name": "python",
            "status": "error",
            "ok": False,
            "detail": f"Python >= 3.11 required, found {ver_str} ({sys.executable})",
        }
    try:
        import yaml  # noqa: F401
    except ImportError as exc:
        return {
            "name": "python",
            "status": "error",
            "ok": False,
            "detail": f"PyYAML dependency missing in {sys.executable}: {exc}",
        }
    return {
        "name": "python",
        "status": "ok",
        "ok": True,
        "detail": f"Python {ver_str} ({sys.executable})",
    }


def _check_sqlite(project_dir: Path) -> dict[str, Any]:
    probe_parent = project_dir / ".grove" if (project_dir / ".grove").is_dir() else None
    try:
        with tempfile.TemporaryDirectory(prefix="grove-doc-sql-", dir=str(probe_parent) if probe_parent else None) as td:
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
        return {
            "name": "sqlite",
            "status": "error",
            "ok": False,
            "detail": f"SQLite {sqlite3.sqlite_version} WAL/transaction probe failed: {exc}",
        }

    if journal_mode != "wal":
        return {
            "name": "sqlite",
            "status": "warn",
            "ok": True,
            "detail": f"SQLite {sqlite3.sqlite_version} opened journal_mode={journal_mode!r} instead of 'wal'",
        }
    return {
        "name": "sqlite",
        "status": "ok",
        "ok": True,
        "detail": f"SQLite {sqlite3.sqlite_version} (WAL + BEGIN IMMEDIATE verified)",
    }


def _check_git(project_dir: Path) -> dict[str, Any]:
    git_bin = shutil.which("git")
    if git_bin is None:
        return {
            "name": "git",
            "status": "error",
            "ok": False,
            "detail": "git executable not found on PATH",
        }

    ver_proc = subprocess.run(
        ["git", "--version"],
        creationflags=NO_WINDOW,
        capture_output=True,
        text=True,
        check=False,
    )
    if ver_proc.returncode != 0:
        return {
            "name": "git",
            "status": "error",
            "ok": False,
            "detail": f"git --version failed: {(ver_proc.stderr or ver_proc.stdout).strip()}",
        }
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
        return {
            "name": "git",
            "status": "warn",
            "ok": True,
            "detail": f"{git_ver}; {project_dir} is not inside a Git repository (worktree features disabled)",
        }

    raw_common = Path(repo_proc.stdout.strip())
    git_common = raw_common if raw_common.is_absolute() else (project_dir / raw_common).resolve()
    exclude_path = git_common / "info" / "exclude"
    return {
        "name": "git",
        "status": "ok",
        "ok": True,
        "detail": f"{git_ver} (repository healthy; exclude={exclude_path})",
    }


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
        and parts[-1].endswith(".md")
        and parts[-1] != "grove-waiter.md"
    )


def _missing_written_files(root: Path, receipt: Mapping[str, Any]) -> list[str]:
    missing: list[str] = []
    for rel_str in receipt.get("written_files") or ():
        if not isinstance(rel_str, str) or not rel_str.strip():
            continue
        if _is_dynamic_method_role_path(rel_str):
            # Method roles are refreshed per active method by grove_prepare/grove_start and checked under role_files.
            continue
        if not (root / rel_str).is_file():
            missing.append(rel_str)
    return missing


def _parse_receipt_host(receipt: Mapping[str, Any]) -> HostName | None:
    try:
        return HostName(str(receipt["host"]))
    except (KeyError, ValueError):
        return None


def _has_grove_pretooluse_hook(settings_file: Path, host: HostName) -> bool:
    hooks = _read_json_dict(settings_file).get("hooks") or {}
    marker = f"grove hook {host} PreToolUse"
    for entry in hooks.get("PreToolUse") or []:
        if isinstance(entry, dict) and isinstance(entry.get("hooks"), list):
            if any(isinstance(item, dict) and marker in str(item.get("command", "")) for item in entry["hooks"]):
                return True
    return False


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
        if not _has_grove_pretooluse_hook(settings_file, host_enum):
            return (
                _result(
                    "host",
                    "error",
                    f"{settings_file} has no Grove PreToolUse hook; run 'grove install' again "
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
        if settings_file.is_file() and not covered_by_user_hook and not _has_grove_pretooluse_hook(settings_file, host_enum):
            return (
                _result(
                    "host",
                    "error",
                    f"{cfg_dir}/settings.json is missing the required 'PreToolUse' hook entry",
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


def _expected_role_files(project_dir: Path) -> list[str]:
    """File names of the role files the project's ``grove.yml`` method compiles to (``[]`` when unknown)."""
    from grove.host.base import split_agent_frontmatter
    from grove.runtime.loader import load_project_config, parse_method_manifest, resolve_method_dir

    try:
        method_ref = load_project_config(project_dir).method_ref
        manifest = parse_method_manifest(resolve_method_dir(project_dir, method_ref))
        names: list[str] = []
        for agent_src in manifest.get("agent_files", ()):
            src_path = Path(agent_src)
            parsed = split_agent_frontmatter(src_path.read_text(encoding="utf-8"), fallback_name=src_path.stem)
            names.append(f"grove-{manifest['name']}-{parsed.role_name}.md")
    except Exception:
        return []
    return sorted(names)


def _check_host(project_dir: Path) -> tuple[list[dict[str, Any]], HostName | None, Path | None]:
    """Host integration checks: the user-level installation, a project-scope one, and the project's role files."""
    checks: list[dict[str, Any]] = []
    host: HostName | None = None
    user_root: Path | None = None

    user_check, user_host, user_root = _check_user_install()
    if user_check is not None:
        checks.append(user_check)
        host = user_host

    project_check, project_host = _check_project_host(project_dir, user_host=user_host if user_check and user_check["ok"] else None)
    if project_check is not None:
        checks.append(project_check)
        host = project_host or host

    if user_check is None and project_check is None:
        checks.append(
            _result(
                "host",
                "warn",
                f"Host not yet installed (detected={detect_host(project_dir)}). "
                "Run 'grove install' once per machine, or 'grove install --scope project' here.",
            )
        )

    if (project_dir / "grove.yml").is_file():
        agents_receipt = _read_json_dict(project_dir / ".grove" / "agents.json")
        receipt_host = agents_receipt.get("host")
        cfg_dirname = ""
        if host is None or receipt_host == str(host):
            cfg_dirname = str(agents_receipt.get("agents_dir") or "").replace("\\", "/").removesuffix("/agents")
        if not cfg_dirname:
            cfg_dirname = ".claude" if host in (None, HostName.CLAUDE) else f".{host}"
        expected = _expected_role_files(project_dir)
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
                _result("role_files", "ok", f"{len(expected)} role file(s) of the project's method present in {cfg_dirname}/agents")
            )

    return (checks, host, user_root)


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

    def _entry_problem(entry: Any) -> str | None:
        """Describe why a ``grove`` server entry cannot be started, or ``None`` when it can."""
        if not isinstance(entry, Mapping) or not isinstance(entry.get("command"), str) or not entry["command"].strip():
            return "does not define a command"
        if not Path(entry["command"]).is_file():
            return f"points at a missing interpreter {entry['command']!r}; run 'grove install' again"
        return None

    ready = f"MCPServer('grove') ready with {len(MCP_TOOL_NAMES)} canonical tools"

    if user_root is not None and (not project_scope) and installed_host in (None, HostName.CLAUDE):
        # One user-level entry serves every project, so it must not name one.
        entry = (_read_json_dict(user_root / ".claude.json").get("mcpServers") or {}).get("grove")
        if not isinstance(entry, Mapping):
            return _result(
                "mcp", "error", f"{user_root / '.claude.json'} has no mcpServers.grove entry; run 'grove install' again"
            )
        problem = _entry_problem(entry)
        if problem:
            return _result("mcp", "error", f"User-level mcpServers.grove {problem}")
        if "--project-dir" in (entry.get("args") or []):
            return _result(
                "mcp",
                "warn",
                "User-level mcpServers.grove names one project; run 'grove install' again so it serves every project",
            )
        return _result("mcp", "ok", f"{ready} (user-level entry in {user_root / '.claude.json'})")

    if not project_scope:
        return _result("mcp", "ok", f"{ready} (no installation recorded)")

    if installed_host in (HostName.CLAUDE, HostName.CAC):
        mcp_json = project_dir / ".mcp.json"
        if not mcp_json.is_file():
            return {
                "name": "mcp",
                "status": "error",
                "ok": False,
                "detail": f".mcp.json missing for installed host '{installed_host}'",
            }
        try:
            parsed = json.loads(mcp_json.read_text(encoding="utf-8"))
            grove_srv = (parsed.get("mcpServers") or {}).get("grove")
        except (OSError, json.JSONDecodeError) as exc:
            return {
                "name": "mcp",
                "status": "error",
                "ok": False,
                "detail": f"Invalid .mcp.json: {exc}",
            }
        if not isinstance(grove_srv, Mapping) or not grove_srv.get("command"):
            return {
                "name": "mcp",
                "status": "error",
                "ok": False,
                "detail": ".mcp.json does not define mcpServers.grove command",
            }
    elif installed_host is HostName.OPENCODE:
        oc_json = project_dir / "opencode.json"
        if not oc_json.is_file():
            return {
                "name": "mcp",
                "status": "error",
                "ok": False,
                "detail": "opencode.json missing for installed host 'opencode'",
            }
        try:
            parsed_oc = json.loads(oc_json.read_text(encoding="utf-8"))
            grove_oc = (parsed_oc.get("mcp") or {}).get("grove")
        except (OSError, json.JSONDecodeError) as exc:
            return {
                "name": "mcp",
                "status": "error",
                "ok": False,
                "detail": f"Invalid opencode.json: {exc}",
            }
        if not isinstance(grove_oc, Mapping) or not grove_oc.get("command"):
            return {
                "name": "mcp",
                "status": "error",
                "ok": False,
                "detail": "opencode.json does not define mcp.grove command",
            }
    elif installed_host is HostName.CODEX:
        toml_file = project_dir / ".codex" / "config.toml"
        if not toml_file.is_file():
            return {
                "name": "mcp",
                "status": "error",
                "ok": False,
                "detail": ".codex/config.toml missing for installed host 'codex'",
            }
        try:
            parsed_toml = tomllib.loads(toml_file.read_text(encoding="utf-8"))
            grove_cx = (parsed_toml.get("mcp_servers") or {}).get("grove")
        except (OSError, tomllib.TOMLDecodeError) as exc:
            return {
                "name": "mcp",
                "status": "error",
                "ok": False,
                "detail": f"Invalid .codex/config.toml: {exc}",
            }
        if not isinstance(grove_cx, Mapping) or not grove_cx.get("command"):
            return {
                "name": "mcp",
                "status": "error",
                "ok": False,
                "detail": ".codex/config.toml does not define [mcp_servers.grove] command",
            }

    return {
        "name": "mcp",
        "status": "ok",
        "ok": True,
        "detail": f"MCPServer('grove') ready with {len(MCP_TOOL_NAMES)} canonical tools",
    }


def _scan_orphan_jobs(project_dir: Path) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    runs_root = project_dir / ".grove" / "runs"
    orphans: list[dict[str, Any]] = []
    if not runs_root.is_dir():
        return (
            {
                "name": "orphan_jobs",
                "status": "ok",
                "ok": True,
                "detail": "0 orphan jobs found",
            },
            orphans,
        )

    for rdir in sorted(runs_root.iterdir()):
        if not rdir.is_dir():
            continue
        run_id = rdir.name
        db_file = rdir / "grove.db"
        jobs_dir = rdir / "jobs"
        seen_job_ids: set[str] = set()

        run_terminal = False
        if db_file.is_file():
            try:
                with SQLiteStore(db_file) as store:
                    run_row = store.get_run(run_id)
                    if run_row is not None and run_row.status in TERMINAL_RUN_STATUSES:
                        run_terminal = True
                    for job in store.list_jobs(run_id):
                        seen_job_ids.add(job.job_id)
                        exit_exists = bool(job.exit_path and Path(job.exit_path).is_file())
                        alive = _is_pid_alive(job.pid, job.proc_create_time)
                        if run_terminal and alive:
                            orphans.append(
                                {
                                    "run_id": run_id,
                                    "job_id": job.job_id,
                                    "task_id": job.task_id,
                                    "pid": job.pid,
                                    "alive": True,
                                    "reason": "process_still_alive_on_terminal_run",
                                }
                            )
                        elif job.status in ACTIVE_JOB_STATUSES and not exit_exists and not alive:
                            orphans.append(
                                {
                                    "run_id": run_id,
                                    "job_id": job.job_id,
                                    "task_id": job.task_id,
                                    "pid": job.pid,
                                    "alive": False,
                                    "reason": "active_job_process_dead_without_exit_receipt",
                                }
                            )
            except sqlite3.Error:
                pass

        # Also inspect raw .hb files on disk that lack a corresponding .exit.json receipt
        if jobs_dir.is_dir():
            for hb_file in sorted(jobs_dir.glob("*.hb")):
                jid = hb_file.stem
                if jid in seen_job_ids:
                    continue
                exit_file = jobs_dir / f"{jid}.exit.json"
                if exit_file.is_file():
                    continue
                pid_val: int | None = None
                ctime_val: float | None = None
                try:
                    hb_data = json.loads(hb_file.read_text(encoding="utf-8"))
                    if isinstance(hb_data, Mapping):
                        pid_val = int(hb_data["pid"]) if hb_data.get("pid") is not None else None
                        ctime_val = float(hb_data["create_time"]) if hb_data.get("create_time") is not None else None
                except (OSError, KeyError, ValueError, TypeError, json.JSONDecodeError):
                    pass
                alive = _is_pid_alive(pid_val, ctime_val)
                orphans.append(
                    {
                        "run_id": run_id,
                        "job_id": jid,
                        "task_id": None,
                        "pid": pid_val,
                        "alive": alive,
                        "reason": "untracked_heartbeat_without_exit_receipt",
                    }
                )

    status = "warn" if orphans else "ok"
    detail = f"{len(orphans)} orphan job(s) detected" if orphans else "0 orphan jobs found"
    return (
        {
            "name": "orphan_jobs",
            "status": status,
            "ok": True,
            "detail": detail,
        },
        orphans,
    )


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
        return (
            {
                "name": "orphan_worktrees",
                "status": "ok",
                "ok": True,
                "detail": "0 orphan worktrees found",
            },
            orphans,
        )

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
    return (
        {
            "name": "orphan_worktrees",
            "status": status,
            "ok": True,
            "detail": detail,
        },
        orphans,
    )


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
        f"Grove Doctor v{report.get('version', PACKAGE_VERSION)} (spec {report.get('spec', SPEC_VERSION)}) — {report.get('project_dir', '')}"
    ]
    for chk in report.get("checks") or ():
        st = str(chk.get("status", "ok"))
        prefix = badge_map.get(st, "[INFO]")
        lines.append(f"  {prefix} {chk.get('name', '')}: {chk.get('detail', '')}")
    verdict = "HEALTHY" if report.get("ok") else "ISSUES DETECTED"
    lines.append(f"Overall: {verdict} (warnings={report.get('warnings_count', 0)})")
    return "\n".join(lines)


__all__ = ["format_doctor_report", "run_doctor"]
