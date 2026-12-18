"""Host adapters: installation scopes, frontmatter compiler, project role-file refresh, hook executor.

Installation (Spec v3.2 §6) has two scopes:

- ``user`` (Claude Code and CAC): the parts that never change between runs — the skill, the waiter
  agent, the MCP server entry, permissions and the ``PreToolUse`` hook — are installed once under the
  home directory and serve every project. Nothing in them names a project; the hook and the MCP
  server locate the project through ``CLAUDE_PROJECT_DIR``.
- ``project``: the same parts are written into one project.

Role files of a method belong to neither. ``refresh_method_agents`` compiles them into the project's
agents directory on every ``grove_start``, so a project carries exactly the roles of the method it is
running and nothing from earlier methods.

Edits are merge-only, every file Grove modifies gets a one-time ``.bak``, and the Markdown body of
``methods/<name>/agents/<role>.md`` is kept byte for byte; only the YAML frontmatter is compiled.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shlex
import sys
import time
from abc import ABC, abstractmethod
from dataclasses import dataclass, replace
from pathlib import Path
from typing import TYPE_CHECKING, Any, Mapping, Sequence

from grove.spec import (
    GUARD_SENTINEL_NAME,
    INSTALL_SCOPE_PROJECT,
    INSTALL_SCOPE_USER,
    PACKAGE_VERSION,
    DispatchStatus,
    HostName,
    TaskStatus,
    guard_is_on,
    parse_hook_stdin,
    resolve_grove_home,
    resolve_hook_project_dir,
)

if TYPE_CHECKING:
    from grove.runtime._contracts import GuardProtocol, HostInstallReceipt

_FRONTMATTER_SPLIT_RE = re.compile(r"\A---[ \t]*\r?\n(.*?\r?\n)---[ \t]*(?:\r?\n|$)", re.DOTALL)
_TEMPLATES_DIR = Path(__file__).resolve().parent / "templates"
_HOOK_READ_TOOLS: frozenset[str] = frozenset(
    {"read", "read_file", "view", "view_file", "cat", "notebookread", "notebook_read"}
)
_HOOK_BINDINGS_DIR: str = ".grove/bindings"
_LEGACY_HOOK_BINDINGS_FILE: str = ".grove/hook_bindings.json"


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

    import yaml

    try:
        fm_raw = yaml.safe_load(match.group(1)) or {}
    except yaml.YAMLError as exc:
        raise ValueError(f"Invalid YAML frontmatter in role {fallback_name!r}: {exc}") from exc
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
    """Create ``<target>.bak`` once, before the first modification, and never overwrite it afterwards.

    The backup is the user's last state before Grove touched the file; re-installing must not replace
    it with a version that already contains Grove's own edits.
    """
    import shutil

    if not target.is_file():
        return
    bak = Path(f"{target}.bak")
    if not bak.exists():
        shutil.copy2(target, bak)
    rel_bak = rel_posix(bak, project_dir)
    if rel_bak not in backups:
        backups.append(rel_bak)


def record_written(target: Path, project_dir: Path, written: list[str]) -> None:
    rel = rel_posix(target, project_dir)
    if rel not in written:
        written.append(rel)


def read_json_object(path: Path) -> dict[str, Any]:
    """Return the JSON object stored in ``path``, or ``{}`` when it is missing, unreadable, or not an object."""
    if not path.is_file():
        return {}
    try:
        loaded = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return loaded if isinstance(loaded, dict) else {}


def write_json_object(path: Path, payload: Mapping[str, Any]) -> None:
    """Write ``payload`` and read it back: a file another program keeps in memory must never be left invalid."""
    from grove.runtime.store import write_json_atomic

    write_json_atomic(path, dict(payload))
    if not isinstance(json.loads(path.read_text(encoding="utf-8")), dict):
        raise ValueError(f"{path} was not written as a JSON object")


def install_cli_shim(project_dir: Path, written: list[str]) -> Path:
    """Create executable ``.grove/bin/grove`` shim invoking the active Python interpreter."""
    from grove.runtime.store import write_text_atomic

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
    from grove.runtime._proc import NO_WINDOW
    import subprocess

    cleaned = rel_entry.strip("/")
    if not cleaned:
        return False
    try:
        proc = subprocess.run(
            ["git", "ls-files", "--error-unmatch", cleaned],
            creationflags=NO_WINDOW,
            cwd=project_dir,
            capture_output=True,
            text=True,
            errors="replace",
            check=False,
        )
        return proc.returncode == 0
    except OSError:
        return False


def ensure_project_git_excludes(project_dir: Path, candidate_entries: Sequence[str]) -> tuple[str, ...]:
    """Append untracked Grove & host entries to ``<git_common_dir>/info/exclude`` without touching ``.gitignore``."""
    from grove.runtime._proc import NO_WINDOW
    import subprocess

    try:
        proc = subprocess.run(
            ["git", "rev-parse", "--git-common-dir"],
            creationflags=NO_WINDOW,
            cwd=project_dir,
            capture_output=True,
            text=True,
            errors="replace",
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
        from grove.runtime.store import write_text_atomic

        write_text_atomic(exclude_file, prefix + "\n".join(new_lines) + "\n")

    return tuple(to_enforce)


def collect_target_method_manifests(project_dir: Path, method_ref: str | None) -> list[dict[str, Any]]:
    """Collect the method manifests to compile during a project-scope ``grove install``.

    Only the method named by ``method_ref`` or by the project's ``grove.yml``: role files of every
    other method are none of this project's business and are refreshed by ``grove_start`` anyway.
    """
    from grove.runtime.loader import load_project_config, parse_method_manifest, resolve_method_dir

    ref: str | None = method_ref
    if ref is None and (project_dir / "grove.yml").is_file():
        try:
            ref = load_project_config(project_dir).method_ref
        except Exception:
            ref = None
    if ref is None:
        return []
    return [parse_method_manifest(resolve_method_dir(project_dir, ref))]


@dataclass(frozen=True, slots=True)
class AgentRefreshResult:
    """Outcome of compiling one method's role files into a project."""

    method_name: str
    host: HostName
    agents_dir: Path
    files: tuple[str, ...]
    agents: tuple[str, ...]
    changed: bool


class HostAdapter(ABC):
    """Open/Closed base interface for Grove coding-agent host integrations (Spec v3.2 §6)."""

    host_name: HostName
    config_dirname: str = ".claude"
    background_dispatch_param: str = "run_in_background"
    supports_user_scope: bool = False
    # Files Grove merges into but leaves visible to ``git status``: they belong to the project.
    shared_config_files: tuple[str, ...] = ()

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

    @staticmethod
    def agent_file_name(method_name: str, role_name: str) -> str:
        return f"grove-{method_name}-{role_name}.md"

    def compile_method_agents(self, method_name: str, agent_files: Sequence[Path]) -> list[tuple[str, str]]:
        """Compile each role file of ``method_name`` into ``(file name, compiled markdown)``."""
        compiled: list[tuple[str, str]] = []
        for agent_src in agent_files:
            src_path = Path(agent_src)
            parsed = split_agent_frontmatter(
                src_path.read_text(encoding="utf-8"),
                fallback_name=src_path.stem,
            )
            compiled.append((self.agent_file_name(method_name, parsed.role_name), self.compile_agent_markdown(method_name, parsed)))
        return compiled

    def install_constant_files(self, root: Path, written: list[str]) -> None:
        """Write the skill and the waiter agent under ``root`` (the project, or the home directory)."""
        from grove.runtime.store import write_text_atomic

        host_dir = Path(root) / self.config_dirname
        skill_dir = host_dir / "skills" / "grove"
        agents_dir = host_dir / "agents"
        skill_dir.mkdir(parents=True, exist_ok=True)
        agents_dir.mkdir(parents=True, exist_ok=True)

        skill_path = skill_dir / "SKILL.md"
        write_text_atomic(skill_path, load_skill_template(bg_param=self.background_dispatch_param))
        record_written(skill_path, root, written)

        waiter_path = agents_dir / "grove-waiter.md"
        write_text_atomic(waiter_path, self.compile_waiter_markdown(load_waiter_template()))
        record_written(waiter_path, root, written)

    def write_method_agents(
        self,
        project_dir: Path,
        manifests: Sequence[Mapping[str, Any]],
        *,
        written: list[str],
    ) -> None:
        """Compile the role files of ``manifests`` into the project through ``refresh_method_agents``."""
        for manifest in manifests:
            result = refresh_method_agents(
                project_dir,
                str(manifest["name"]),
                [Path(agent_src) for agent_src in manifest.get("agent_files", ())],
                host=self.host_name,
            )
            for name in result.files:
                record_written(result.agents_dir / name, project_dir, written)

    def write_install_receipt(
        self,
        root: Path,
        *,
        receipt_path: Path,
        written: list[str],
        backups: Sequence[str],
        method_names: Sequence[str],
        git_exclude_entries: Sequence[str],
        scope: str,
    ) -> HostInstallReceipt:
        from grove.runtime._contracts import HostInstallReceipt
        from grove.runtime.store import write_json_atomic

        record_written(receipt_path, root, written)
        receipt = HostInstallReceipt(
            host=self.host_name,
            project_dir=Path(root),
            method_names=tuple(method_names),
            written_files=tuple(written),
            backup_files=tuple(backups),
            git_exclude_entries=tuple(git_exclude_entries),
            installed_at=time.time(),
            scope=scope,
            version=PACKAGE_VERSION,
        )
        write_json_atomic(receipt_path, receipt.to_dict())
        return receipt

    def install(
        self,
        project_dir: Path,
        *,
        method_ref: str | None = None,
        scope: str = INSTALL_SCOPE_PROJECT,
    ) -> HostInstallReceipt:
        """Install for ``project_dir``.

        This function keeps ``project`` as its default so that existing callers are unaffected; the
        ``grove install`` command defaults to the user scope for hosts that support it.
        """
        if scope == INSTALL_SCOPE_USER:
            if not self.supports_user_scope:
                raise ValueError(f"Host {self.host_name} has no user-level installation; use --scope project")
            if method_ref:
                raise ValueError(
                    "--method applies to --scope project only: role files are refreshed into each project by grove_start"
                )
            return self.install_user(project_dir)
        if scope != INSTALL_SCOPE_PROJECT:
            raise ValueError(f"Unknown install scope {scope!r}; expected 'user' or 'project'")
        return self.install_project(project_dir, method_ref=method_ref)

    def install_user(self, project_dir: Path | None = None) -> HostInstallReceipt:
        """Install once for every project on this machine; ``project_dir`` is the project the command was run from."""
        raise NotImplementedError(f"Host {self.host_name} has no user-level installation")

    def install_project(self, project_dir: Path, *, method_ref: str | None = None) -> HostInstallReceipt:
        """Execute full project-scoped installation and persist ``.grove/install.json``."""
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

        # Hide from `git status` only what Grove owns outright. The files it merges into are the
        # project's own configuration and stay visible, so a team can still commit them.
        shared = {entry.strip("/") for entry in self.shared_config_files}
        raw_excludes = [
            "/.grove/",
            "/grove.yml",
            "/.grove_pyshim/",
            *(f"/{rel.lstrip('/')}" for rel in written if rel.lstrip("/") not in shared),
            *(f"/{rel.lstrip('/')}" for rel in backups),
        ]
        exclude_candidates = tuple(dict.fromkeys(raw_excludes))
        enforced_excludes = ensure_project_git_excludes(resolved_proj, exclude_candidates)

        return self.write_install_receipt(
            resolved_proj,
            receipt_path=resolved_proj / ".grove" / "install.json",
            written=written,
            backups=backups,
            method_names=[str(m["name"]) for m in manifests],
            git_exclude_entries=enforced_excludes,
            scope=INSTALL_SCOPE_PROJECT,
        )


def resolve_project_host(project_dir: Path, host: HostName | str | None = None) -> HostName:
    """Pick the host for a project.

    The caller's choice wins, then a project-scope install receipt, then the user-level one (the host
    the developer installed Grove for), and only then markers and installed binaries.
    """
    from grove.host import detect_host

    if host is not None:
        return host if isinstance(host, HostName) else HostName(str(host))
    for receipt_path in (
        Path(project_dir) / ".grove" / "install.json",
        resolve_grove_home() / "install.json",
    ):
        recorded = read_json_object(receipt_path).get("host")
        if isinstance(recorded, str):
            try:
                return HostName(recorded)
            except ValueError:
                continue
    return detect_host(project_dir)


def refresh_method_agents(
    project_dir: Path,
    method_name: str,
    agent_files: Sequence[Path],
    *,
    host: HostName | str | None = None,
) -> AgentRefreshResult:
    """Make the project's agents directory hold exactly the roles of ``method_name``.

    A role file is rewritten only when its compiled content differs, and the role files recorded by
    the previous refresh (``.grove/agents.json``) that this method does not define are removed. Files
    that Grove never wrote in that directory are left alone.
    """
    from grove.host import get_host_adapter

    resolved_proj = Path(project_dir).resolve()
    resolved_host = resolve_project_host(resolved_proj, host)
    adapter = get_host_adapter(resolved_host)
    compiled = adapter.compile_method_agents(method_name, agent_files)

    agents_dir = resolved_proj / adapter.config_dirname / "agents"
    agents_rel = agents_dir.relative_to(resolved_proj).as_posix()
    receipt_path = resolved_proj / ".grove" / "agents.json"
    previous = read_json_object(receipt_path)
    previous_files = previous.get("files")
    previous_files = previous_files if isinstance(previous_files, Mapping) else {}
    previous_dir = previous.get("agents_dir")
    previous_agents_dir = resolved_proj / str(previous_dir) if isinstance(previous_dir, str) and previous_dir else agents_dir

    changed = False
    keep = {name for name, _ in compiled}
    for stale_name in sorted(set(previous_files) - keep):
        # The receipt is Grove's own record, yet never let an edited entry point outside the agents directory.
        if "/" in stale_name or "\\" in stale_name or stale_name in (".", ".."):
            continue
        stale_path = previous_agents_dir / stale_name
        if stale_path.is_file():
            stale_path.unlink()
            changed = True

    agents_dir.mkdir(parents=True, exist_ok=True)
    for name, text in compiled:
        target = agents_dir / name
        if not target.is_file() or target.read_text(encoding="utf-8") != text:
            from grove.runtime.store import write_text_atomic

            write_text_atomic(target, text)
            changed = True

    receipt = {
        "host": str(resolved_host),
        "method": method_name,
        "agents_dir": agents_rel,
        "files": {name: hashlib.sha256(text.encode("utf-8")).hexdigest() for name, text in compiled},
        "updated_at": time.time(),
    }
    if changed or {k: v for k, v in receipt.items() if k != "updated_at"} != {
        k: v for k, v in previous.items() if k != "updated_at"
    }:
        write_json_object(receipt_path, receipt)
    # The runtime data and the role files are Grove's own, so keep them out of `git status`. This runs
    # on every start: with a user-level installation nothing has written the entries into the project,
    # and a repository created after an earlier start has a fresh info/exclude.
    ensure_project_git_excludes(
        resolved_proj,
        ("/.grove/", *(f"/{agents_rel}/{name}" for name in sorted(keep))),
    )

    return AgentRefreshResult(
        method_name=method_name,
        host=resolved_host,
        agents_dir=agents_dir,
        files=tuple(sorted(keep)),
        agents=tuple(name.removesuffix(".md") for name, _ in compiled),
        changed=changed,
    )


# ---------------------------------------------------------------------------
# Layer-1 Hook Binding & PreToolUse Sandbox Enforcement (grove hook <host> <event>)
# ---------------------------------------------------------------------------


def hook_binding_path(project_dir: Path, agent_key: str) -> Path:
    """One binding file per agent session, so concurrent subagents never rewrite each other's binding."""
    digest = hashlib.sha256(agent_key.encode("utf-8")).hexdigest()
    return Path(project_dir) / _HOOK_BINDINGS_DIR / f"{digest}.json"


def load_hook_binding(project_dir: Path, agent_key: str) -> dict[str, Any] | None:
    """Return the binding of ``agent_key``, also honouring the single-file layout of earlier installs."""
    entry = read_json_object(hook_binding_path(project_dir, agent_key))
    if entry:
        return entry
    legacy = read_json_object(Path(project_dir) / _LEGACY_HOOK_BINDINGS_FILE)
    recorded = legacy.get(agent_key)
    return dict(recorded) if isinstance(recorded, Mapping) else None


def save_hook_binding(project_dir: Path, agent_key: str, entry: Mapping[str, Any]) -> None:
    from grove.runtime.store import write_json_atomic

    write_json_atomic(hook_binding_path(project_dir, agent_key), dict(entry))


def clear_hook_bindings(project_dir: Path, *, run_id: str | None = None, task_id: str | None = None) -> int:
    """Delete the bindings of ``run_id`` (optionally of one ``task_id``); with neither, every binding."""
    bindings_dir = Path(project_dir) / _HOOK_BINDINGS_DIR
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
    agent_key = _derive_agent_session_key(payload)
    bound = load_hook_binding(resolved_proj, agent_key)

    active_run_row = None
    active_task_row = None
    active_rid = ""
    active_tid = ""
    if isinstance(bound, Mapping):
        # The main session is never bound; importing the store only here keeps its cost off its tool calls.
        from grove.runtime.store import SQLiteStore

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
    raw_file = (
        tool_input.get("file_path")
        or tool_input.get("filePath")
        or tool_input.get("path")
        or tool_input.get("filepath")
        or tool_input.get("target_file")
        or tool_input.get("targetFile")
    )
    if (
        active_task_row is None
        and norm_tool in _HOOK_READ_TOOLS
        and isinstance(raw_file, str)
        and raw_file.strip()
    ):
        cand_file = Path(raw_file.strip())
        resolved_file = cand_file.resolve() if cand_file.is_absolute() else (resolved_proj / cand_file).resolve()
        if resolved_file.name == "order.md" and resolved_file.is_file():
            from grove.runtime.orders import parse_order_header
            from grove.runtime.store import SQLiteStore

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
                            save_hook_binding(
                                resolved_proj,
                                agent_key,
                                {
                                    "agent_key": agent_key,
                                    "run_id": rid,
                                    "task_id": tid,
                                    "dispatch": disp_num,
                                    "host": str(host),
                                    "bound_at": time.time(),
                                },
                            )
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
        _HOOK_BINDINGS_DIR,
        _LEGACY_HOOK_BINDINGS_FILE,
        f".grove/{GUARD_SENTINEL_NAME}",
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
    "AgentRefreshResult",
    "HostAdapter",
    "INSTALL_SCOPE_PROJECT",
    "INSTALL_SCOPE_USER",
    "ParsedAgentTemplate",
    "backup_before_modify",
    "clear_hook_bindings",
    "collect_target_method_manifests",
    "ensure_project_git_excludes",
    "execute_hook_event",
    "hook_binding_path",
    "install_cli_shim",
    "load_hook_binding",
    "load_skill_template",
    "load_waiter_template",
    "read_json_object",
    "record_written",
    "refresh_method_agents",
    "rel_posix",
    "resolve_project_host",
    "save_hook_binding",
    "split_agent_frontmatter",
    "write_json_object",
]
