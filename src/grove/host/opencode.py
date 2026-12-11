"""OpenCode (``.opencode/`` + ``opencode.json``) host adapter implementation (Spec v3.1 §6)."""

from __future__ import annotations

import copy
import json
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


def _format_frontmatter_and_body(frontmatter: Mapping[str, Any], verbatim_body: str) -> str:
    dumped = yaml.safe_dump(dict(frontmatter), sort_keys=False, allow_unicode=True).strip()
    return f"---\n{dumped}\n---\n{verbatim_body}"


class OpenCodeHostAdapter(HostAdapter):
    """Host adapter for OpenCode (``.opencode/`` + ``opencode.json``)."""

    host_name: HostName = HostName.OPENCODE
    background_dispatch_param: str = "background"

    def host_exclude_entries(self) -> tuple[str, ...]:
        return ("/.opencode/", "/opencode.json", "/opencode.json.bak")

    def compile_agent_markdown(self, method_name: str, parsed: ParsedAgentTemplate) -> str:
        tools_map: dict[str, bool] = {}
        for raw_t in parsed.neutral_tools:
            tools_map[raw_t.lower()] = True
        tools_map["grove_grove_done"] = True
        tools_map["grove_grove_watch"] = True

        fm: dict[str, Any] = {
            "name": f"grove-{method_name}-{parsed.role_name}",
            "description": parsed.description,
            "mode": "subagent",
            "tools": tools_map,
        }
        return _format_frontmatter_and_body(fm, parsed.verbatim_body)

    def compile_waiter_markdown(self, parsed: ParsedAgentTemplate) -> str:
        fm: dict[str, Any] = {
            "name": "grove-waiter",
            "description": parsed.description,
            "mode": "subagent",
            "tools": {
                "grove_grove_wait": True,
                "grove_grove_status": True,
            },
        }
        return _format_frontmatter_and_body(fm, parsed.verbatim_body)

    def install_host_files(
        self,
        project_dir: Path,
        manifests: Sequence[Mapping[str, Any]],
        *,
        written: list[str],
        backups: list[str],
    ) -> None:
        oc_dir = project_dir / ".opencode"
        skill_dir = oc_dir / "skills" / "grove"
        agents_dir = oc_dir / "agents"
        plugins_dir = oc_dir / "plugins"
        skill_dir.mkdir(parents=True, exist_ok=True)
        agents_dir.mkdir(parents=True, exist_ok=True)
        plugins_dir.mkdir(parents=True, exist_ok=True)

        # 1. SKILL.md & grove-waiter.md
        skill_path = skill_dir / "SKILL.md"
        write_text_atomic(skill_path, load_skill_template(bg_param=self.background_dispatch_param))
        record_written(skill_path, project_dir, written)

        waiter_path = agents_dir / "grove-waiter.md"
        write_text_atomic(waiter_path, self.compile_waiter_markdown(load_waiter_template()))
        record_written(waiter_path, project_dir, written)

        # 2. Method agents with mode: subagent & grove_grove_done / grove_grove_watch
        for manifest in manifests:
            m_name = str(manifest["name"])
            for agent_src in manifest.get("agent_files", ()):
                src_path = Path(agent_src)
                parsed = split_agent_frontmatter(
                    src_path.read_text(encoding="utf-8"),
                    fallback_name=src_path.stem,
                )
                out_agent = agents_dir / f"grove-{m_name}-{parsed.role_name}.md"
                write_text_atomic(out_agent, self.compile_agent_markdown(m_name, parsed))
                record_written(out_agent, project_dir, written)

        # 3. OpenCode PreToolUse bridge plugin
        plugin_path = plugins_dir / "grove-guard.js"
        plugin_code = (
            "// Grove v3.1 OpenCode tool-boundary bridge invoking `grove hook opencode PreToolUse`\n"
            "import { spawnSync } from 'node:child_process';\n"
            "export const GroveGuardPlugin = async ({ project }) => ({\n"
            "  'tool.execute.before': async (input, output) => {\n"
            "    const payload = JSON.stringify({\n"
            "      session_id: input.sessionID || 'opencode',\n"
            "      tool_name: input.tool,\n"
            "      tool_input: output.args || {},\n"
            "      cwd: project?.worktree || process.cwd(),\n"
            "    });\n"
            f"    const res = spawnSync({json.dumps(sys.executable)}, ['-m', 'grove', 'hook', 'opencode', 'PreToolUse'], {{ input: payload, encoding: 'utf-8' }});\n"
            "    if (res.status === 2) {\n"
            "      throw new Error(res.stderr || 'Blocked by Grove workspace guard');\n"
            "    }\n"
            "  }\n"
            "});\n"
        )
        write_text_atomic(plugin_path, plugin_code)
        record_written(plugin_path, project_dir, written)

        # 4. Non-destructive opencode.json merge
        cfg_path = project_dir / "opencode.json"
        existing: dict[str, Any] = {}
        if cfg_path.is_file():
            backup_before_modify(cfg_path, project_dir, backups)
            try:
                loaded = json.loads(cfg_path.read_text(encoding="utf-8"))
                if isinstance(loaded, dict):
                    existing = copy.deepcopy(loaded)
            except (OSError, json.JSONDecodeError):
                existing = {}

        mcp_block = existing.get("mcp")
        if not isinstance(mcp_block, dict):
            mcp_block = {}
            existing["mcp"] = mcp_block

        repo_src = str(Path(__file__).resolve().parents[2])
        mcp_block["grove"] = {
            "type": "local",
            "command": [sys.executable, "-m", "grove", "mcp", "--project-dir", str(project_dir)],
            "enabled": True,
            "environment": {
                "PYTHONPATH": repo_src,
                "OPENCODE_EXPERIMENTAL_BACKGROUND_SUBAGENTS": "true",
            },
        }
        env_block = existing.get("env")
        if not isinstance(env_block, dict):
            env_block = {}
            existing["env"] = env_block
        env_block["OPENCODE_EXPERIMENTAL_BACKGROUND_SUBAGENTS"] = "true"

        write_json_atomic(cfg_path, existing)
        record_written(cfg_path, project_dir, written)


__all__ = ["OpenCodeHostAdapter"]
