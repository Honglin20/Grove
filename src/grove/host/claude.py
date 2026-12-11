"""Claude Code (``.claude/`` + ``.mcp.json``) host adapter implementation (Spec v3.1 §6)."""

from __future__ import annotations

import copy
import json
import shlex
import sys
from pathlib import Path
from typing import Any, Mapping, Sequence

import yaml

from grove.host.base import (
    HostAdapter,
    ParsedAgentTemplate,
    backup_before_modify,
    load_skill_template,
    load_waiter_template,
    record_written,
    split_agent_frontmatter,
)
from grove.runtime.store import write_json_atomic, write_text_atomic
from grove.spec import HostName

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
)

_HOOK_EVENTS: tuple[tuple[str, str], ...] = (
    ("SessionStart", ""),
    ("Stop", ""),
    ("PreToolUse", ".*"),
)


def _format_frontmatter_and_body(frontmatter: Mapping[str, Any], verbatim_body: str) -> str:
    dumped = yaml.safe_dump(dict(frontmatter), sort_keys=False, allow_unicode=True).strip()
    return f"---\n{dumped}\n---\n{verbatim_body}"


class ClaudeHostAdapter(HostAdapter):
    """Host adapter for Claude Code (``.claude/``)."""

    host_name: HostName = HostName.CLAUDE
    config_dirname: str = ".claude"
    background_dispatch_param: str = "run_in_background"

    def host_exclude_entries(self) -> tuple[str, ...]:
        return (f"/{self.config_dirname}/", "/.mcp.json", "/.mcp.json.bak")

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
        return _format_frontmatter_and_body(fm, parsed.verbatim_body)

    def compile_waiter_markdown(self, parsed: ParsedAgentTemplate) -> str:
        fm: dict[str, Any] = {
            "name": "grove-waiter",
            "description": parsed.description,
            "tools": ["mcp__grove__grove_wait", "mcp__grove__grove_status"],
        }
        return _format_frontmatter_and_body(fm, parsed.verbatim_body)

    def _merge_mcp_json(self, project_dir: Path, written: list[str], backups: list[str]) -> None:
        mcp_path = project_dir / ".mcp.json"
        existing: dict[str, Any] = {}
        if mcp_path.is_file():
            backup_before_modify(mcp_path, project_dir, backups)
            try:
                loaded = json.loads(mcp_path.read_text(encoding="utf-8"))
                if isinstance(loaded, dict):
                    existing = copy.deepcopy(loaded)
            except (OSError, json.JSONDecodeError):
                existing = {}

        servers = existing.get("mcpServers")
        if not isinstance(servers, dict):
            servers = {}
            existing["mcpServers"] = servers

        repo_src = str(Path(__file__).resolve().parents[2])
        servers["grove"] = {
            "command": sys.executable,
            "args": ["-m", "grove", "mcp", "--project-dir", str(project_dir)],
            "env": {"PYTHONPATH": repo_src},
        }
        write_json_atomic(mcp_path, existing)
        record_written(mcp_path, project_dir, written)

    def _merge_settings_json(
        self,
        host_dir: Path,
        project_dir: Path,
        written: list[str],
        backups: list[str],
    ) -> None:
        settings_path = host_dir / "settings.json"
        existing: dict[str, Any] = {}
        if settings_path.is_file():
            backup_before_modify(settings_path, project_dir, backups)
            try:
                loaded = json.loads(settings_path.read_text(encoding="utf-8"))
                if isinstance(loaded, dict):
                    existing = copy.deepcopy(loaded)
            except (OSError, json.JSONDecodeError):
                existing = {}

        # 1. enabledMcpjsonServers & enableAllProjectMcpServers
        enabled_servers = existing.get("enabledMcpjsonServers")
        if not isinstance(enabled_servers, list):
            enabled_servers = []
        if "grove" not in enabled_servers:
            enabled_servers.append("grove")
        existing["enabledMcpjsonServers"] = enabled_servers
        existing["enableAllProjectMcpServers"] = True

        # 2. permissions.allow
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

        # 3. hooks (SessionStart, Stop, PreToolUse) — idempotent merge
        hooks_root = existing.get("hooks")
        if not isinstance(hooks_root, dict):
            hooks_root = {}
            existing["hooks"] = hooks_root

        host_val = str(self.host_name)
        py_quoted = shlex.quote(sys.executable)
        proj_quoted = shlex.quote(str(project_dir))
        for ev_name, matcher in _HOOK_EVENTS:
            marker = f"grove hook {host_val} {ev_name}"
            cmd_str = f"{py_quoted} -m grove hook {host_val} {ev_name} --project-dir {proj_quoted}"
            ev_list = hooks_root.get(ev_name)
            if not isinstance(ev_list, list):
                ev_list = []
                hooks_root[ev_name] = ev_list

            updated_in_place = False
            for entry in ev_list:
                if not isinstance(entry, dict):
                    continue
                inner_hooks = entry.get("hooks")
                if not isinstance(inner_hooks, list):
                    continue
                for h_item in inner_hooks:
                    if isinstance(h_item, dict) and marker in str(h_item.get("command", "")):
                        h_item["command"] = cmd_str
                        updated_in_place = True
            if not updated_in_place:
                ev_list.append(
                    {
                        "matcher": matcher,
                        "hooks": [{"type": "command", "command": cmd_str}],
                    }
                )

        write_json_atomic(settings_path, existing)
        record_written(settings_path, project_dir, written)

    def install_host_files(
        self,
        project_dir: Path,
        manifests: Sequence[Mapping[str, Any]],
        *,
        written: list[str],
        backups: list[str],
    ) -> None:
        host_dir = project_dir / self.config_dirname
        skill_dir = host_dir / "skills" / "grove"
        agents_dir = host_dir / "agents"
        skill_dir.mkdir(parents=True, exist_ok=True)
        agents_dir.mkdir(parents=True, exist_ok=True)

        # 1. SKILL.md
        skill_path = skill_dir / "SKILL.md"
        write_text_atomic(skill_path, load_skill_template(bg_param=self.background_dispatch_param))
        record_written(skill_path, project_dir, written)

        # 2. Built-in grove-waiter.md
        waiter_path = agents_dir / "grove-waiter.md"
        write_text_atomic(waiter_path, self.compile_waiter_markdown(load_waiter_template()))
        record_written(waiter_path, project_dir, written)

        # 3. Method role agents (100% verbatim Markdown body!)
        for manifest in manifests:
            m_name = str(manifest["name"])
            for agent_src in manifest.get("agent_files", ()):
                src_path = Path(agent_src)
                parsed = split_agent_frontmatter(
                    src_path.read_text(encoding="utf-8"),
                    fallback_name=src_path.stem,
                )
                compiled = self.compile_agent_markdown(m_name, parsed)
                out_agent = agents_dir / f"grove-{m_name}-{parsed.role_name}.md"
                write_text_atomic(out_agent, compiled)
                record_written(out_agent, project_dir, written)

        # 4. Non-destructive .mcp.json & settings.json merge
        self._merge_mcp_json(project_dir, written, backups)
        self._merge_settings_json(host_dir, project_dir, written, backups)


__all__ = ["ClaudeHostAdapter"]
