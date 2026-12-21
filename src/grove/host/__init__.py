"""The coding-agent hosts Grove runs on: Claude Code, CAC, Codex CLI and OpenCode.

``registry`` says which host a project is on and gives its adapter; ``HostAdapter`` (``base``) is what the
adapters share, built on ``templates``, ``files`` and ``project``; ``hooks`` is the ``grove hook`` entry a host
calls before its tools run; ``transcripts`` reads what a host recorded of a conversation.

Nothing is imported until one of the names below is asked for: ``grove hook`` only needs
``execute_hook_event``, and on a machine with an unfinished run that import sits in front of every tool
call of every session.
"""

from __future__ import annotations

import importlib
from typing import Any

# each name the package answers for, and the module that holds it
_MODULES: dict[str, str] = {
    "CacHostAdapter": "grove.host.cac",
    "ClaudeHostAdapter": "grove.host.claude",
    "CodexHostAdapter": "grove.host.codex",
    "OpenCodeHostAdapter": "grove.host.opencode",
    "HostAdapter": "grove.host.base",
    "INSTALL_SCOPE_PROJECT": "grove.host.base",
    "INSTALL_SCOPE_USER": "grove.host.base",
    "execute_hook_event": "grove.host.hooks",
    "detect_host": "grove.host.registry",
    "get_host_adapter": "grove.host.registry",
    "install_default_scope": "grove.host.registry",
    "install_host": "grove.host.registry",
    "split_agent_frontmatter": "grove.host.templates",
}


def __getattr__(name: str) -> Any:
    # PEP 562: each part of the package loads when one of its names is first asked for
    module = _MODULES.get(name)
    if module is None:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    value = getattr(importlib.import_module(module), name)
    globals()[name] = value  # found at once from now on
    return value


__all__ = sorted(_MODULES)
