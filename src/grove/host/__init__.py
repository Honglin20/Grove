"""Cross-host adapter registry and installer entry points (Claude Code, CAC, Codex CLI, OpenCode).

The adapter modules are imported on first use: ``grove hook`` only needs ``execute_hook_event``, and
on a machine with an unfinished run that import sits in front of every tool call of every session.
"""

from __future__ import annotations

import importlib
from pathlib import Path
from typing import TYPE_CHECKING, Any

from grove.host.base import (
    INSTALL_SCOPE_PROJECT,
    INSTALL_SCOPE_USER,
    HostAdapter,
    execute_hook_event,
    split_agent_frontmatter,
)
from grove.spec import HostName

if TYPE_CHECKING:
    from grove.runtime._contracts import HostInstallReceipt

_ADAPTER_CLASSES: dict[HostName, str] = {
    HostName.CLAUDE: "grove.host.claude:ClaudeHostAdapter",
    HostName.CAC: "grove.host.cac:CacHostAdapter",
    HostName.CODEX: "grove.host.codex:CodexHostAdapter",
    HostName.OPENCODE: "grove.host.opencode:OpenCodeHostAdapter",
}
_EXPORTED_ADAPTERS: dict[str, str] = {
    "CacHostAdapter": "grove.host.cac",
    "ClaudeHostAdapter": "grove.host.claude",
    "CodexHostAdapter": "grove.host.codex",
    "OpenCodeHostAdapter": "grove.host.opencode",
}


def __getattr__(name: str) -> Any:
    # PEP 562: keep the adapter classes importable from this package without importing them up front.
    if name in _EXPORTED_ADAPTERS:
        return getattr(importlib.import_module(_EXPORTED_ADAPTERS[name]), name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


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
    resolved_host = detect_host(project_dir) if host is None else (host if isinstance(host, HostName) else HostName(host))
    module_name, _, class_name = _ADAPTER_CLASSES[resolved_host].partition(":")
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


__all__ = [
    "CacHostAdapter",
    "ClaudeHostAdapter",
    "CodexHostAdapter",
    "HostAdapter",
    "OpenCodeHostAdapter",
    "detect_host",
    "execute_hook_event",
    "get_host_adapter",
    "install_default_scope",
    "install_host",
    "split_agent_frontmatter",
]
