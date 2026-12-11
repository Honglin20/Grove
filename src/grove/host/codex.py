"""Codex CLI (``.codex/`` + ``config.toml`` + ``.grove/bin/grove``) host adapter implementation (Spec v3.1 §6)."""

from __future__ import annotations

import json
import re
import sys
import tomllib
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
from grove.runtime.store import write_text_atomic
from grove.spec import HostName

_GROVE_TOML_SECTION_RE = re.compile(
    r"(?ms)^\[mcp_servers\.grove\][ \t]*\r?\n.*?(?=^\[|\Z)"
)


def _format_frontmatter_and_body(frontmatter: Mapping[str, Any], verbatim_body: str) -> str:
    dumped = yaml.safe_dump(dict(frontmatter), sort_keys=False, allow_unicode=True).strip()
    return f"---\n{dumped}\n---\n{verbatim_body}"


def _build_codex_mcp_toml_section(project_dir: Path) -> str:
    repo_src = str(Path(__file__).resolve().parents[2])
    cmd_lit = json.dumps(sys.executable)
    args_lit = json.dumps(["-m", "grove", "mcp", "--project-dir", str(project_dir)])
    py_lit = json.dumps(repo_src)
    return (
        "[mcp_servers.grove]\n"
        f"command = {cmd_lit}\n"
        f"args = {args_lit}\n"
        f"env = {{ PYTHONPATH = {py_lit} }}\n"
    )


class CodexHostAdapter(HostAdapter):
    """Host adapter for Codex CLI (``.codex/`` + ``.codex/config.toml`` + ``.grove/bin/grove``)."""

    host_name: HostName = HostName.CODEX
    background_dispatch_param: str = "run_in_background"

    def host_exclude_entries(self) -> tuple[str, ...]:
        return ("/.codex/",)

    def compile_agent_markdown(self, method_name: str, parsed: ParsedAgentTemplate) -> str:
        tools_list = [t.lower() for t in parsed.neutral_tools]
        for extra in ("grove_done", "grove_watch"):
            if extra not in tools_list:
                tools_list.append(extra)
        fm: dict[str, Any] = {
            "name": f"grove-{method_name}-{parsed.role_name}",
            "description": parsed.description,
            "tools": tools_list,
            "cli_shim": ".grove/bin/grove",
        }
        return _format_frontmatter_and_body(fm, parsed.verbatim_body)

    def compile_waiter_markdown(self, parsed: ParsedAgentTemplate) -> str:
        fm: dict[str, Any] = {
            "name": "grove-waiter",
            "description": parsed.description,
            "tools": ["grove_wait", "grove_status"],
            "cli_shim": ".grove/bin/grove",
        }
        return _format_frontmatter_and_body(fm, parsed.verbatim_body)

    def _merge_codex_config_toml(
        self,
        codex_dir: Path,
        project_dir: Path,
        written: list[str],
        backups: list[str],
    ) -> None:
        toml_path = codex_dir / "config.toml"
        existing_text = ""
        if toml_path.is_file():
            backup_before_modify(toml_path, project_dir, backups)
            existing_text = toml_path.read_text(encoding="utf-8")

        new_section = _build_codex_mcp_toml_section(project_dir)
        if _GROVE_TOML_SECTION_RE.search(existing_text):
            merged_text = _GROVE_TOML_SECTION_RE.sub(new_section, existing_text)
        else:
            sep = "" if (not existing_text or existing_text.endswith("\n\n")) else ("\n" if existing_text.endswith("\n") else "\n\n")
            merged_text = f"{existing_text}{sep}{new_section}"

        # Validate merged TOML syntax before writing
        tomllib.loads(merged_text)
        write_text_atomic(toml_path, merged_text)
        record_written(toml_path, project_dir, written)

    def install_host_files(
        self,
        project_dir: Path,
        manifests: Sequence[Mapping[str, Any]],
        *,
        written: list[str],
        backups: list[str],
    ) -> None:
        codex_dir = project_dir / ".codex"
        skill_dir = codex_dir / "skills" / "grove"
        agents_dir = codex_dir / "agents"
        skill_dir.mkdir(parents=True, exist_ok=True)
        agents_dir.mkdir(parents=True, exist_ok=True)

        skill_path = skill_dir / "SKILL.md"
        write_text_atomic(skill_path, load_skill_template(bg_param=self.background_dispatch_param))
        record_written(skill_path, project_dir, written)

        waiter_path = agents_dir / "grove-waiter.md"
        write_text_atomic(waiter_path, self.compile_waiter_markdown(load_waiter_template()))
        record_written(waiter_path, project_dir, written)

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

        self._merge_codex_config_toml(codex_dir, project_dir, written, backups)


__all__ = ["CodexHostAdapter"]
