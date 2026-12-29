"""Claude Code (``.claude/`` + ``.mcp.json``) host adapter (Spec v3.2 §6).

The user scope writes ``~/.claude/skills/grove/SKILL.md``, ``~/.claude/agents/grove-waiter.md``,
``~/.claude/settings.json`` and ``~/.claude.json``. Neither the hook nor the MCP server entry names a
project: Claude Code exports ``CLAUDE_PROJECT_DIR`` to both, so one entry serves every project.
Role files of a method are not installed here; see ``grove.host.registry.refresh_method_agents``.
"""

from __future__ import annotations

import copy
import json
import shlex
import sys
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import TYPE_CHECKING, Any

from grove.host.base import INSTALL_SCOPE_PROJECT, INSTALL_SCOPE_USER, HostAdapter
from grove.host.files import backup_before_modify, record_written, write_json_object
from grove.host.templates import ParsedAgentTemplate
from grove.spec import GUARD_SENTINEL_NAME, HostName, resolve_grove_home

if TYPE_CHECKING:
    from grove.runtime import HostInstallReceipt

_NEUTRAL_TO_CLAUDE_TOOL: dict[str, str] = {
    "read": "Read",
    "write": "Write",
    "edit": "Edit",
    "bash": "Bash",
    "glob": "Glob",
    "grep": "Grep",
}

_REQUIRED_PERMISSIONS: tuple[str, ...] = (
    "mcp__grove__*",
    "Skill(grove)",
    "Agent(grove-*)",
    "Bash(* -m grove wait *)",
    "Bash(grove wait *)",
)

# Match all tools while a run is active (.grove/guard.on fast-paths before Python starts when idle):
# - Subagents refresh their liveness heartbeat on any tool (Read/Bash/WebFetch/MCP/etc.) and get fenced
#   if their dispatch was reclaimed.
# - Main sessions record their session_id as the run driver and auto-approve safe background grove wait patrols.
_PRETOOLUSE_MATCHER = ""

# Active Grove hooks installed into Claude Code / CAC settings.json:
# - PreToolUse: driver registration, safe patrol launch tracking, subagent order.md binding, heartbeat, and guard
# - Stop: releases idle turn for smooth user chat once background patrol is live; blocks unmonitored stops
# - SubagentStop: enforces grove_done and reclaims abnormally exiting subagents in 0s
_INSTALLED_HOOK_SPECS: tuple[tuple[str, str], ...] = (
    ("PreToolUse", _PRETOOLUSE_MATCHER),
    ("Stop", ""),
    ("SubagentStop", ""),
)

# Installed by earlier versions and no longer used.
_RETIRED_HOOK_EVENTS: tuple[str, ...] = ("SessionStart",)


def _format_frontmatter_and_body(frontmatter: Mapping[str, Any], verbatim_body: str) -> str:
    import yaml

    dumped = yaml.safe_dump(dict(frontmatter), sort_keys=False, allow_unicode=True).strip()
    return f"---\n{dumped}\n---\n{verbatim_body}"


def _approve_project_server(existing: dict[str, Any]) -> None:
    """Approve the project-scoped server in ``.mcp.json``. ``enableAllProjectMcpServers`` is not Grove's to
    switch on: it approves every server of every project."""
    enabled_servers = existing.get("enabledMcpjsonServers")
    if not isinstance(enabled_servers, list):
        enabled_servers = []
    if "grove" not in enabled_servers:
        enabled_servers.append("grove")
    existing["enabledMcpjsonServers"] = enabled_servers


def _allow_required_permissions(existing: dict[str, Any]) -> None:
    """Add what Grove's roles need to the permissions' allow list, keeping what the person allowed already."""
    perms = existing.get("permissions")
    if not isinstance(perms, dict):
        perms = {}
        existing["permissions"] = perms
    allow_list = perms.get("allow")
    if not isinstance(allow_list, list):
        allow_list = []
    for req in _REQUIRED_PERMISSIONS:
        if req not in allow_list:
            allow_list.append(req)
    perms["allow"] = allow_list


def _without_grove_hooks(entries: Any, marker: str) -> tuple[list[Any], bool]:
    """The entries of a hook event without Grove's own hooks, and whether it took any out.

    An entry is copied when it loses some of its hooks, and left out when it is left with none; an entry that
    is not shaped like a hook entry stays as it is.
    """
    remaining: list[Any] = []
    retired = False
    for raw_entry in entries or []:
        entry = raw_entry
        if isinstance(entry, dict) and isinstance(entry.get("hooks"), list):
            kept_items = [item for item in entry["hooks"] if not _is_grove_hook(item, marker)]
            if kept_items and len(kept_items) != len(entry["hooks"]):
                entry = {**entry, "hooks": kept_items}
                retired = True
            elif not kept_items:
                retired = True
                continue
        remaining.append(entry)
    return (remaining, retired)


def _retire_hook_events(hooks_root: dict[str, Any], host: str) -> None:
    """Take out what earlier installs wrote for the events Grove does no work on."""
    for ev_name in _RETIRED_HOOK_EVENTS:
        remaining, _ = _without_grove_hooks(hooks_root.get(ev_name), f"grove hook {host} {ev_name}")
        if remaining:
            hooks_root[ev_name] = remaining
        elif ev_name in hooks_root:
            del hooks_root[ev_name]


def _load_json_object(path: Path, *, strict: bool) -> dict[str, Any]:
    """Read a JSON object from ``path``; a missing file is ``{}``.

    A file that cannot be parsed is treated as empty for a project-scope merge (after its backup),
    but refused for a user-scope one: ``~/.claude.json`` and ``~/.claude/settings.json`` hold state
    that belongs to Claude Code and must never be replaced by a file holding only Grove's keys.
    """
    if not path.is_file():
        return {}
    try:
        loaded = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        if strict:
            raise ValueError(
                f"{path} exists but is not readable JSON ({exc}); repair or remove it before installing Grove"
            ) from exc
        return {}
    if not isinstance(loaded, dict):
        if strict:
            raise ValueError(f"{path} must contain a JSON object")
        return {}
    return copy.deepcopy(loaded)


def _is_grove_hook(item: Any, marker: str) -> bool:
    return isinstance(item, dict) and marker in str(item.get("command", ""))


class ClaudeHostAdapter(HostAdapter):
    """Host adapter for Claude Code (``.claude/``)."""

    host_name: HostName = HostName.CLAUDE
    config_dirname: str = ".claude"
    background_dispatch_param: str = "run_in_background"
    supports_user_scope: bool = True
    shared_config_files: tuple[str, ...] = (".claude/settings.json", ".mcp.json")

    def hook_command(self, event: str = "PreToolUse") -> str:
        """Hook command as Claude Code / CAC runs it (``sh -c``, Git Bash on Windows).

        The first test exits before Python starts whenever the project has no unfinished run, which is
        the common case for every tool call and turn end of every session on the machine.
        """
        src_root_path = Path(__file__).resolve().parents[2]
        py_export = (
            f"export PYTHONPATH={shlex.quote(str(src_root_path))}; "
            if src_root_path.name not in ("site-packages", "dist-packages")
            else ""
        )
        return (
            f'[ -e "${{CLAUDE_PROJECT_DIR}}/.grove/{GUARD_SENTINEL_NAME}" ] || exit 0; '
            f"{py_export}"
            f"exec {shlex.quote(sys.executable)} -m grove hook {self.host_name} {event}"
        )

    def mcp_server_entry(self, *, project_dir: Path | None) -> dict[str, Any]:
        """``mcpServers.grove``: without ``project_dir`` the server takes its project from ``CLAUDE_PROJECT_DIR``."""
        repo_src_path = Path(__file__).resolve().parents[2]
        args = ["-m", "grove", "mcp"]
        if project_dir is not None:
            args += ["--project-dir", str(project_dir)]
        env_dict = (
            {"PYTHONPATH": str(repo_src_path)}
            if repo_src_path.name not in ("site-packages", "dist-packages")
            else {}
        )
        return {"command": sys.executable, "args": args, "env": env_dict}

    def compile_agent_markdown(self, method_name: str, parsed: ParsedAgentTemplate) -> str:
        compiled_tools: list[str] = []
        for raw_t in parsed.neutral_tools:
            mapped = _NEUTRAL_TO_CLAUDE_TOOL.get(raw_t.lower(), raw_t)
            if mapped not in compiled_tools:
                compiled_tools.append(mapped)
        for mcp_tool in ("mcp__grove__grove_done", "mcp__grove__grove_watch"):
            if mcp_tool not in compiled_tools:
                compiled_tools.append(mcp_tool)

        fm: dict[str, Any] = {
            "name": f"grove-{method_name}-{parsed.role_name}",
            "description": parsed.description,
            "tools": compiled_tools,
        }
        # Omitting tools lets Claude inherit the caller's existing permissions and MCP servers.
        if parsed.raw_frontmatter.get("inherit_claude_tools") is True:
            del fm["tools"]
        return _format_frontmatter_and_body(fm, parsed.verbatim_body)

    def compile_waiter_markdown(self, parsed: ParsedAgentTemplate) -> str:
        fm: dict[str, Any] = {
            "name": "grove-waiter",
            "description": parsed.description,
            "tools": ["mcp__grove__grove_wait", "mcp__grove__grove_status"],
        }
        return _format_frontmatter_and_body(fm, parsed.verbatim_body)

    # ------------------------------------------------------------------
    # Merge helpers
    # ------------------------------------------------------------------

    def _merge_settings_json(
        self,
        settings_path: Path,
        root: Path,
        written: list[str],
        backups: list[str],
        *,
        scope: str,
    ) -> None:
        existing = _load_json_object(settings_path, strict=scope == INSTALL_SCOPE_USER)
        backup_before_modify(settings_path, root, backups)

        if scope != INSTALL_SCOPE_USER:
            _approve_project_server(existing)
        _allow_required_permissions(existing)
        hooks_root = existing.get("hooks")
        if not isinstance(hooks_root, dict):
            hooks_root = {}
            existing["hooks"] = hooks_root
        for ev_name, matcher in _INSTALLED_HOOK_SPECS:
            self._set_hook_event(hooks_root, ev_name, matcher)
        _retire_hook_events(hooks_root, str(self.host_name))

        write_json_object(settings_path, existing)
        record_written(settings_path, root, written)

    def _set_hook_event(self, hooks_root: dict[str, Any], event_name: str, matcher: str) -> None:
        """Install one Grove hook entry for ``event_name``, replacing an earlier Grove entry in place."""
        marker = f"grove hook {self.host_name} {event_name}"
        command = self.hook_command(event_name)
        entries = hooks_root.get(event_name)
        if not isinstance(entries, list):
            entries = []
            hooks_root[event_name] = entries
        in_place = False
        for entry in entries:
            if isinstance(entry, dict) and isinstance(entry.get("hooks"), list):
                for hook_item in entry["hooks"]:
                    if _is_grove_hook(hook_item, marker):
                        hook_item["command"] = command
                        entry["matcher"] = matcher
                        in_place = True
        if not in_place:
            entries.append({"matcher": matcher, "hooks": [{"type": "command", "command": command}]})

    def retire_project_hooks(self, project_dir: Path, backups: list[str]) -> bool:
        """Remove every Grove hook from ``<project>/.claude/settings.json``; return True when the file changed.

        Called by the user-scope installation for the project it is run from: the user-level hooks
        cover that project too, so project-level twins would only run a second time.
        """
        from grove.host.project import ensure_project_git_excludes

        settings_path = Path(project_dir) / self.config_dirname / "settings.json"
        existing = _load_json_object(settings_path, strict=False)
        hooks_root = existing.get("hooks")
        if not settings_path.is_file() or not isinstance(hooks_root, dict):
            return False

        host_val = str(self.host_name)
        changed = False
        all_events = (*_RETIRED_HOOK_EVENTS, *(ev for ev, _ in _INSTALLED_HOOK_SPECS))
        for ev_name in all_events:
            kept_entries, retired = _without_grove_hooks(hooks_root.get(ev_name), f"grove hook {host_val} {ev_name}")
            if not retired:
                continue
            if kept_entries:
                hooks_root[ev_name] = kept_entries
            else:
                del hooks_root[ev_name]
            changed = True
        if not changed:
            return False

        proj_backups: list[str] = []
        backup_before_modify(settings_path, project_dir, proj_backups)
        backups.extend(proj_backups)
        if proj_backups:
            ensure_project_git_excludes(project_dir, [f"/{rel.lstrip('/')}" for rel in proj_backups])
        write_json_object(settings_path, existing)
        return True

    def _merge_project_mcp_json(self, project_dir: Path, written: list[str], backups: list[str]) -> None:
        mcp_path = project_dir / ".mcp.json"
        existing = _load_json_object(mcp_path, strict=False)
        backup_before_modify(mcp_path, project_dir, backups)

        servers = existing.get("mcpServers")
        if not isinstance(servers, dict):
            servers = {}
            existing["mcpServers"] = servers
        servers["grove"] = self.mcp_server_entry(project_dir=project_dir)
        write_json_object(mcp_path, existing)
        record_written(mcp_path, project_dir, written)

    def _merge_user_mcp_json(self, home: Path, written: list[str], backups: list[str]) -> None:
        mcp_path = home / ".claude.json"
        existing = _load_json_object(mcp_path, strict=True)
        backup_before_modify(mcp_path, home, backups)

        servers = existing.get("mcpServers")
        if not isinstance(servers, dict):
            servers = {}
            existing["mcpServers"] = servers
        servers["grove"] = self.mcp_server_entry(project_dir=None)
        write_json_object(mcp_path, existing)
        record_written(mcp_path, home, written)

    # ------------------------------------------------------------------
    # Scopes
    # ------------------------------------------------------------------

    def install_host_files(
        self,
        project_dir: Path,
        manifests: Sequence[Mapping[str, Any]],
        *,
        written: list[str],
        backups: list[str],
    ) -> None:
        self.install_constant_files(project_dir, written)
        self.write_method_agents(project_dir, manifests, written=written)
        self._merge_project_mcp_json(project_dir, written, backups)
        self._merge_settings_json(
            project_dir / self.config_dirname / "settings.json",
            project_dir,
            written,
            backups,
            scope=INSTALL_SCOPE_PROJECT,
        )

    def install_user(self, project_dir: Path | None = None) -> HostInstallReceipt:
        """Install once for every project; ``project_dir`` only names the project to migrate hooks from."""
        home = Path.home().resolve()
        written: list[str] = []
        backups: list[str] = []

        self.install_constant_files(home, written)
        self._merge_settings_json(
            home / self.config_dirname / "settings.json",
            home,
            written,
            backups,
            scope=INSTALL_SCOPE_USER,
        )
        self._merge_user_mcp_json(home, written, backups)
        if project_dir is not None:
            self.retire_project_hooks(project_dir, backups)

        return self.write_install_receipt(
            home,
            receipt_path=resolve_grove_home() / "install.json",
            written=written,
            backups=backups,
            method_names=(),
            git_exclude_entries=(),
            scope=INSTALL_SCOPE_USER,
        )


__all__ = ["ClaudeHostAdapter"]
