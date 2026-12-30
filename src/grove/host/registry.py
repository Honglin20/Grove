"""Which host a project is on and which adapter serves it: detection from project markers and installed
binaries, the adapter of each host, the installer entry points, and the role files of a method compiled
into a project."""


from __future__ import annotations

import importlib
import os
from collections.abc import Sequence
from pathlib import Path
from typing import TYPE_CHECKING

from grove.host.files import read_json_object
from grove.runtime import AgentRefreshResult
from grove.spec import (
    INSTALL_SCOPE_PROJECT,
    INSTALL_SCOPE_USER,
    HostName,
    resolve_grove_home,
)

if TYPE_CHECKING:
    from grove.host.base import HostAdapter
    from grove.runtime import HostInstallReceipt

ADAPTER_CLASSES: dict[HostName, str] = {
    HostName.CLAUDE: "grove.host.claude:ClaudeHostAdapter",
    HostName.CAC: "grove.host.cac:CacHostAdapter",
    HostName.CODEX: "grove.host.codex:CodexHostAdapter",
    HostName.OPENCODE: "grove.host.opencode:OpenCodeHostAdapter",
}


def detect_host(project_dir: Path | None = None) -> HostName:
    """Auto-detect the active coding-agent host from project markers or installed CLI binaries."""
    if project_dir is not None:
        resolved = Path(project_dir).resolve()
        if (resolved / ".cac").is_dir():
            return HostName.CAC
        if (resolved / ".claude").is_dir():
            return HostName.CLAUDE
        if (resolved / ".opencode").is_dir() or (resolved / "opencode.json").is_file():
            return HostName.OPENCODE
        if (resolved / ".codex").is_dir():
            return HostName.CODEX

    import shutil

    for binary, host_enum in (
        ("claude", HostName.CLAUDE),
        ("cac", HostName.CAC),
        ("opencode", HostName.OPENCODE),
        ("codex", HostName.CODEX),
    ):
        if shutil.which(binary) is not None:
            return host_enum
    return HostName.CLAUDE


def get_host_adapter(
    host: HostName | str | None = None,
    *,
    project_dir: Path | None = None,
) -> HostAdapter:
    """Instantiate the ``HostAdapter`` for ``host`` (auto-detecting when ``None``)."""
    resolved_host = (
        detect_host(project_dir) if host is None else (host if isinstance(host, HostName) else HostName(host))
    )
    module_name, _, class_name = ADAPTER_CLASSES[resolved_host].partition(":")
    return getattr(importlib.import_module(module_name), class_name)()


def install_host(
    project_dir: Path,
    *,
    host: HostName | str | None = None,
    method_ref: str | None = None,
    scope: str = INSTALL_SCOPE_PROJECT,
) -> HostInstallReceipt:
    """Non-destructively install Grove skills, MCP configuration, permissions, and hooks.

    The scope defaults to ``project`` here so that existing callers are unaffected; the
    ``grove install`` command goes through ``install_default_scope`` instead.
    """
    adapter = get_host_adapter(host, project_dir=project_dir)
    return adapter.install(project_dir, method_ref=method_ref, scope=scope)


def install_default_scope(
    project_dir: Path,
    *,
    host: HostName | str | None = None,
    method_ref: str | None = None,
    scope: str | None = None,
) -> tuple[HostInstallReceipt, HostAdapter]:
    """Install the way ``grove install`` does: ``user`` where the host supports it, ``project`` otherwise."""
    adapter = get_host_adapter(host, project_dir=project_dir)
    resolved_scope = scope
    if resolved_scope is None:
        resolved_scope = INSTALL_SCOPE_USER if adapter.supports_user_scope else INSTALL_SCOPE_PROJECT
    return adapter.install(project_dir, method_ref=method_ref, scope=resolved_scope), adapter


def resolve_project_host(project_dir: Path, host: HostName | str | None = None) -> HostName:
    """Pick the host for a project.

    The caller's choice wins, followed by a host-specific MCP launch. Outside
    Codex, preserve the original receipt precedence when several hosts coexist.
    """
    if host is not None:
        return host if isinstance(host, HostName) else HostName(str(host))
    # Only the Codex MCP registration sets this. An ambient CODEX_HOME or an
    # installed CLI must never take over a Claude/CAC session.
    if os.environ.get("GROVE_CODEX_HOST") == "1":
        return HostName.CODEX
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
    if not os.environ.get("CLAUDE_PROJECT_DIR"):
        for root in (Path(project_dir) / ".grove", resolve_grove_home()):
            if read_json_object(root / "install-codex.json").get("host") == HostName.CODEX:
                return HostName.CODEX
    return detect_host(project_dir)


def refresh_method_agents(
    project_dir: Path,
    method_name: str,
    agent_files: Sequence[Path],
    *,
    host: HostName | str | None = None,
) -> AgentRefreshResult:
    """Make the project's agents directory hold exactly the roles of ``method_name``.

    The adapter of ``host`` does it (of the host the project is on where ``host`` is ``None``):
    ``HostAdapter.refresh_method_agents``.
    """
    resolved_proj = Path(project_dir).resolve()
    adapter = get_host_adapter(resolve_project_host(resolved_proj, host))
    return adapter.refresh_method_agents(resolved_proj, method_name, agent_files)


__all__ = [
    "ADAPTER_CLASSES",
    "detect_host",
    "get_host_adapter",
    "install_default_scope",
    "install_host",
    "refresh_method_agents",
    "resolve_project_host",
]
