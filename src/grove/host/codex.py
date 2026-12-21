"""Codex CLI (``.codex/`` + ``config.toml`` + ``.grove/bin/grove``) host adapter implementation (Spec v3.2 §6)."""

from __future__ import annotations

import json
import re
import sys
import tomllib
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

import yaml

from grove.host.base import HostAdapter
from grove.host.files import backup_before_modify, record_written
from grove.host.templates import ParsedAgentTemplate
from grove.runtime.store import write_text_atomic
from grove.spec import HostName

_GROVE_TOML_SECTION_RE = re.compile(
    r"(?ms)^\[mcp_servers\.grove\][ \t]*\r?\n.*?(?=^\[|\Z)"
)


def _format_frontmatter_and_body(frontmatter: Mapping[str, Any], verbatim_body: str) -> str:
    dumped = yaml.safe_dump(dict(frontmatter), sort_keys=False, allow_unicode=True).strip()
    return f"---\n{dumped}\n---\n{verbatim_body}"


def _build_codex_mcp_toml_section(project_dir: Path) -> str:
    repo_src_path = Path(__file__).resolve().parents[2]
    cmd_lit = json.dumps(sys.executable)
    args_lit = json.dumps(["-m", "grove", "mcp", "--project-dir", str(project_dir)])
    lines = [
        "[mcp_servers.grove]",
        f"command = {cmd_lit}",
        f"args = {args_lit}",
    ]
    if repo_src_path.name not in ("site-packages", "dist-packages"):
        lines.append(f"env = {{ PYTHONPATH = {json.dumps(str(repo_src_path))} }}")
    return "\n".join(lines) + "\n"


class CodexHostAdapter(HostAdapter):
    """Host adapter for Codex CLI (``.codex/`` + ``.codex/config.toml`` + ``.grove/bin/grove``)."""

    host_name: HostName = HostName.CODEX
    background_dispatch_param: str = "run_in_background"
    config_dirname: str = ".codex"
    shared_config_files: tuple[str, ...] = (".codex/config.toml",)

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
            if not existing_text or existing_text.endswith("\n\n"):
                sep = ""
            elif existing_text.endswith("\n"):
                sep = "\n"
            else:
                sep = "\n\n"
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
        self.install_constant_files(project_dir, written)
        self.write_method_agents(project_dir, manifests, written=written)

        self._merge_codex_config_toml(project_dir / self.config_dirname, project_dir, written, backups)


__all__ = ["CodexHostAdapter"]
