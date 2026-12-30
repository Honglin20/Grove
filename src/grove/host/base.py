"""What every host adapter shares (``HostAdapter``), and the two scopes an installation has (Spec v3.2 §6):

- ``user`` (Claude Code and Codex): the parts that never change between runs — the skill, the waiter
  agent, the MCP server entry, permissions and the ``PreToolUse`` hook — are installed once under the
  home directory and serve every project. Nothing in them names a project; the hook and the MCP
  server locate the project through the session's working directory or ``CLAUDE_PROJECT_DIR``.
- ``project``: the same parts are written into one project.

Role files of a method belong to neither: ``grove.host.registry.refresh_method_agents`` compiles them into the
project's agents directory on every ``grove_start``, so a project carries exactly the roles of the method it is
running and nothing from earlier methods.

Shared configuration edits are merge-only with a one-time ``.bak``. Adapters preserve each role's
Markdown body when translating metadata into the host format."""

from __future__ import annotations

import hashlib
import time
from abc import ABC, abstractmethod
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from grove.host.files import read_json_object, record_written, write_json_object
from grove.host.project import collect_target_method_manifests, ensure_project_git_excludes, install_cli_shim
from grove.host.templates import ParsedAgentTemplate, load_skill_template, load_waiter_template, split_agent_frontmatter
from grove.runtime import AgentRefreshResult, HostInstallReceipt
from grove.spec import (
    INSTALL_SCOPE_PROJECT,
    INSTALL_SCOPE_USER,
    PACKAGE_VERSION,
    HostName,
)


class HostAdapter(ABC):
    """Open/Closed base interface for Grove coding-agent host integrations (Spec v3.2 §6)."""

    host_name: HostName
    config_dirname: str = ".claude"
    background_dispatch_param: str = "run_in_background"
    supports_user_scope: bool = False
    install_default_shim: bool = True
    install_receipt_name: str = "install.json"
    agents_receipt_name: str = "agents.json"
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
            compiled.append(
                (self.agent_file_name(method_name, parsed.role_name), self.compile_agent_markdown(method_name, parsed))
            )
        return compiled

    def refresh_method_agents(
        self,
        project_dir: Path,
        method_name: str,
        agent_files: Sequence[Path],
    ) -> AgentRefreshResult:
        """Make the project's agents directory hold exactly the roles of ``method_name``.

        A role file is rewritten only when its compiled content differs, and the role files recorded by
        the previous refresh (``.grove/agents.json``) that this method does not define are removed. Files
        that Grove never wrote in that directory are left alone.
        """
        from grove.runtime.store import write_text_atomic

        resolved_proj = Path(project_dir).resolve()
        compiled = self.compile_method_agents(method_name, agent_files)

        agents_dir = resolved_proj / self.config_dirname / "agents"
        agents_rel = agents_dir.relative_to(resolved_proj).as_posix()
        receipt_path = resolved_proj / ".grove" / self.agents_receipt_name
        previous = read_json_object(receipt_path)
        previous_files = previous.get("files")
        previous_files = previous_files if isinstance(previous_files, Mapping) else {}
        if previous.get("agents_dir") != agents_rel:
            previous_files = {}

        changed = False
        keep = {name for name, _ in compiled}
        for stale_name in sorted(set(previous_files) - keep):
            # The receipt is Grove's own record, yet never let an edited entry point outside the agents directory.
            if "/" in stale_name or "\\" in stale_name or stale_name in (".", ".."):
                continue
            stale_path = agents_dir / stale_name
            if stale_path.is_file():
                stale_path.unlink()
                changed = True

        agents_dir.mkdir(parents=True, exist_ok=True)
        for name, text in compiled:
            target = agents_dir / name
            if not target.is_file() or target.read_text(encoding="utf-8") != text:
                write_text_atomic(target, text)
                changed = True

        receipt = {
            "host": str(self.host_name),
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
            host=self.host_name,
            agents_dir=agents_dir,
            files=tuple(sorted(keep)),
            agents=tuple(Path(name).stem for name, _ in compiled),
            changed=changed,
        )

    def install_constant_files(self, root: Path, written: list[str]) -> None:
        """Write the skills and the waiter agent under ``root`` (the project, or the home directory)."""
        from grove.host.templates import load_prepare_skill_template
        from grove.runtime.store import write_text_atomic

        host_dir = Path(root) / self.config_dirname
        skill_dir = host_dir / "skills" / "grove"
        prep_skill_dir = host_dir / "skills" / "grove-prepare"
        agents_dir = host_dir / "agents"
        skill_dir.mkdir(parents=True, exist_ok=True)
        prep_skill_dir.mkdir(parents=True, exist_ok=True)
        agents_dir.mkdir(parents=True, exist_ok=True)

        skill_path = skill_dir / "SKILL.md"
        write_text_atomic(skill_path, load_skill_template(bg_param=self.background_dispatch_param))
        record_written(skill_path, root, written)

        prep_skill_path = prep_skill_dir / "SKILL.md"
        write_text_atomic(prep_skill_path, load_prepare_skill_template())
        record_written(prep_skill_path, root, written)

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
        """Compile the role files of ``manifests`` into the project, each through ``refresh_method_agents``."""
        for manifest in manifests:
            result = self.refresh_method_agents(
                project_dir,
                str(manifest["name"]),
                [Path(agent_src) for agent_src in manifest.get("agent_files", ())],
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
                    "--method applies to --scope project only: role files are refreshed "
                    "into each project by grove_start"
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

        if self.install_default_shim:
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
            receipt_path=resolved_proj / ".grove" / self.install_receipt_name,
            written=written,
            backups=backups,
            method_names=[str(m["name"]) for m in manifests],
            git_exclude_entries=enforced_excludes,
            scope=INSTALL_SCOPE_PROJECT,
        )


__all__ = [
    "HostAdapter",
]
