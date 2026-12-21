"""The dashboard of Grove: the pages a person reads while a run goes on and after it.

The package is read-only towards a run. ``server`` answers the page and its API over HTTP; what it answers is
built by ``payload`` (a run page, a row of the home table), ``detail`` (a task, its log, its conversations) and
``canvas`` (the process drawing), for the projects and runs ``registry`` knows, all reading through ``files``.
``archive`` is the single-file page a run leaves behind; ``export`` holds the ``WebExporter`` that writes it
and brings the daemon up (``daemon``).
"""

from __future__ import annotations

from typing import Any

_EXPORTS = frozenset({"GroveWebServer", "ProjectRegistryReader", "create_server", "run_server"})


def __getattr__(name: str) -> Any:
    # PEP 562: importing the package costs nothing; the server and the registry load on first use
    if name in _EXPORTS:
        if name == "ProjectRegistryReader":
            from grove.web.registry import ProjectRegistryReader

            return ProjectRegistryReader
        from grove.web import server

        return getattr(server, name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


__all__ = [
    "GroveWebServer",
    "ProjectRegistryReader",
    "create_server",
    "run_server",
]
