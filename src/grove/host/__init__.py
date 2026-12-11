"""Cross-host adapter registry and installer entry points (Claude Code, CAC, Codex CLI, OpenCode)."""

from __future__ import annotations

import shutil
from pathlib import Path

from grove.host.base import HostAdapter, execute_hook_event, split_agent_frontmatter
from grove.host.cac import CacHostAdapter
from grove.host.claude import ClaudeHostAdapter
from grove.host.codex import CodexHostAdapter
from grove.host.opencode import OpenCodeHostAdapter
from grove.runtime._contracts import HostInstallReceipt
from grove.spec import HostName

_ADAPTER_REGISTRY: dict[HostName, type[HostAdapter]] = {
    HostName.CLAUDE: ClaudeHostAdapter,
    HostName.CAC: CacHostAdapter,
    HostName.CODEX: CodexHostAdapter,
    HostName.OPENCODE: OpenCodeHostAdapter,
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
    adapter_cls = _ADAPTER_REGISTRY[resolved_host]
    return adapter_cls()


def install_host(
    project_dir: Path,
    *,
    host: HostName | str | None = None,
    method_ref: str | None = None,
) -> HostInstallReceipt:
    """Non-destructively install Grove skills, compiled method agents, MCP configuration, and hooks."""
    adapter = get_host_adapter(host, project_dir=project_dir)
    return adapter.install(project_dir, method_ref=method_ref)


__all__ = [
    "CacHostAdapter",
    "ClaudeHostAdapter",
    "CodexHostAdapter",
    "HostAdapter",
    "OpenCodeHostAdapter",
    "detect_host",
    "execute_hook_event",
    "get_host_adapter",
    "install_host",
    "split_agent_frontmatter",
]
