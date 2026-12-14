"""CAC (``.cac/`` + ``.mcp.json``) host adapter implementation (Spec v3.2 §6).

Isomorphic to Claude Code while guaranteeing ``mcp__grove__grove_watch`` injection on every
compiled subagent so CAC subagents monitor background subprocesses without native ``Monitor``.
Only the project scope is offered: the layout of CAC's user-level configuration has not been
verified on a real installation.
"""

from __future__ import annotations

from grove.host.claude import ClaudeHostAdapter
from grove.spec import HostName


class CacHostAdapter(ClaudeHostAdapter):
    """Host adapter for CAC (``.cac/``)."""

    host_name: HostName = HostName.CAC
    config_dirname: str = ".cac"
    background_dispatch_param: str = "run_in_background"
    supports_user_scope: bool = False
    shared_config_files: tuple[str, ...] = (".cac/settings.json", ".mcp.json")


__all__ = ["CacHostAdapter"]
