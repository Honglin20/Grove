"""Detached read-only Web dashboard package for Grove v0.3.1."""

from __future__ import annotations

from typing import Any

_EXPORTS = frozenset(
    {
        "GroveWebServer",
        "ProjectRegistryReader",
        "create_server",
        "open_db_readonly",
        "run_server",
        "serve",
    }
)


def __getattr__(name: str) -> Any:
    if name in _EXPORTS:
        from grove.web import server as _srv

        return getattr(_srv, name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


__all__ = [
    "GroveWebServer",
    "ProjectRegistryReader",
    "create_server",
    "open_db_readonly",
    "run_server",
    "serve",
]
