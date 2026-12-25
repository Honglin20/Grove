"""The concrete classes the engine's optional collaborators stand for.

``RuntimeEngine`` talks to its collaborators through the contracts of ``grove.runtime`` and names no concrete
class from the layers above it (``grove.plot``, ``grove.web``, ``grove.host``). This is the one module of the
package that does: the panel validator and the exporter a run gets when none is given, and the three operations
on the host layer that a run needs (the roles of a method compiled into the project; the bindings of agent
sessions cleared; the session transcript of an active dispatch located). Each is imported when first used, so a
process that never starts a run never loads those layers.
"""

from __future__ import annotations

from collections.abc import Sequence
from pathlib import Path

from grove.runtime import AgentRefreshResult, PanelValidatorProtocol, WebExporterProtocol


def default_panel_validator() -> PanelValidatorProtocol:
    """The validator of ``grove.plot``: every kind of panel the dashboard knows."""
    from grove.plot.validator import PanelValidator

    return PanelValidator()


def default_exporter() -> WebExporterProtocol:
    """The exporter of ``grove.web``: the archive a run leaves behind, and its dashboard."""
    from grove.web.export import WebExporter

    return WebExporter()


def refresh_method_agents(project_dir: Path, method_name: str, agent_files: Sequence[Path]) -> AgentRefreshResult:
    """Compile the role files of ``method_name`` into ``project_dir`` (``grove.host.registry``)."""
    from grove.host.registry import refresh_method_agents as compile_roles

    return compile_roles(project_dir, method_name, agent_files)


def clear_hook_bindings(project_dir: Path, **scope: str) -> None:
    """Tell the host that the agent sessions named by ``scope`` are over (``grove.host.hooks``)."""
    from grove.host.hooks import clear_hook_bindings as forget_sessions

    forget_sessions(project_dir, **scope)


def locate_dispatch_transcript(
    project_dir: Path,
    run_id: str,
    task_id: str,
    *,
    agent_id: str | None = None,
    exclude_agent_ids: Sequence[str] = (),
) -> Path | None:
    """Discover the host session transcript file of an active subagent dispatch (``grove.host.hooks``)."""
    from grove.host.hooks import locate_dispatch_transcript as find_session_transcript

    return find_session_transcript(
        project_dir,
        run_id,
        task_id,
        agent_id=agent_id,
        exclude_agent_ids=tuple(exclude_agent_ids),
    )


__all__ = [
    "clear_hook_bindings",
    "default_exporter",
    "default_panel_validator",
    "locate_dispatch_transcript",
    "refresh_method_agents",
]
