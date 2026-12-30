"""Codex CLI installation. Only Codex reads these MCP, hook and agent definitions."""

from __future__ import annotations

import json
import os
import re
import shlex
import sys
import tomllib
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

import tomlkit

from grove.host.base import HostAdapter
from grove.host.files import backup_before_modify, record_written
from grove.host.project import install_cli_shim
from grove.host.templates import TEMPLATES_DIR, ParsedAgentTemplate, load_prepare_skill_template, load_waiter_template
from grove.runtime import HostInstallReceipt
from grove.runtime.store import write_text_atomic
from grove.spec import INSTALL_SCOPE_USER, MAX_WAIT_SECONDS, HostName, resolve_grove_home

HOOK_EVENTS = ("PreToolUse", "Stop", "SubagentStop")


def codex_home() -> Path:
    return Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex").expanduser().resolve()


def _merge_mcp(path: Path, project: Path | None) -> str:
    """Edit only launch fields, preserving comments, other servers and the user's tool policy."""
    existing = path.read_text(encoding="utf-8") if path.exists() else ""
    try:
        config = tomlkit.parse(existing)
        servers = config.setdefault("mcp_servers", tomlkit.table())
        server = servers.setdefault("grove", tomlkit.table())
        if "url" in server:
            raise ValueError("mcp_servers.grove already names an HTTP server")
        if project is None and server.get("cwd"):
            raise ValueError("remove the fixed mcp_servers.grove.cwd before installing for all projects")
        args = ["-P", "-m", "grove", "mcp"]
        if project is not None:
            args += ["--project-dir", str(project)]
        server["command"] = sys.executable
        server["args"] = args
        server.setdefault("tool_timeout_sec", MAX_WAIT_SECONDS + 60)
        env = server.setdefault("env", tomlkit.table())
        env["GROVE_CODEX_HOST"] = "1"
        src = Path(__file__).resolve().parents[2]
        if src.name not in ("site-packages", "dist-packages"):
            env["PYTHONPATH"] = str(src)
        merged = tomlkit.dumps(config)
        tomllib.loads(merged)
    except (TypeError, ValueError, AttributeError, tomlkit.exceptions.TOMLKitError) as exc:
        raise ValueError(f"Cannot merge {path}: {exc}") from exc
    return merged


def _hook_command(event: str, project: Path | None) -> str:
    # The script pins the same Grove as the installer even for source installs.
    entry = Path(__file__).resolve().parents[1] / "__main__.py"
    argv = [sys.executable, "-I", "-X", "utf8", str(entry), "hook", "codex", event]
    if project is not None:
        argv.extend(["--project-dir", str(project)])
    if os.name == "nt":
        return " ".join(f'"{arg}"' if re.search(r"[\s&()^|<>]", arg) else arg for arg in argv)
    return shlex.join(argv)


def is_codex_hook(item: Any, event: str) -> bool:
    if not isinstance(item, dict) or item.get("type") != "command":
        return False
    cmd = str(item.get("command") or "")
    return "grove/__main__.py" in cmd.replace("\\", "/") and f"hook codex {event}" in cmd


def _merge_hooks(path: Path, project: Path | None) -> dict[str, Any]:
    obj = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
    if not isinstance(obj, dict) or not isinstance(obj.setdefault("hooks", {}), dict):
        raise ValueError(f"{path} must contain a hooks object")
    for event in HOOK_EVENTS:
        groups = obj["hooks"].setdefault(event, [])
        if not isinstance(groups, list):
            raise ValueError(f"{path}: hooks.{event} must be an array")
        remaining = []
        for group in groups:
            if not isinstance(group, dict) or not isinstance(group.get("hooks"), list):
                raise ValueError(f"{path}: invalid hook group for {event}")
            items = [item for item in group["hooks"] if not is_codex_hook(item, event)]
            if items or not group["hooks"]:
                remaining.append({**group, "hooks": items})
        remaining.append({"hooks": [{"type": "command", "command": _hook_command(event, project)}]})
        obj["hooks"][event] = remaining
    return obj


def _agent_toml(name: str, parsed: ParsedAgentTemplate) -> str:
    if not re.fullmatch(r"[\w.-]+", name):
        raise ValueError(f"Invalid Codex agent name {name!r}")
    return tomlkit.dumps(
        {
            "name": name,
            "description": parsed.description,
            "developer_instructions": parsed.verbatim_body,
        }
    )


class CodexHostAdapter(HostAdapter):
    """Keep personal skills inside CODEX_HOME. Projects use the native .agents/skills path."""

    host_name = HostName.CODEX
    config_dirname = ".codex"
    supports_user_scope = True
    install_default_shim = False
    shared_config_files = (".codex/config.toml", ".codex/hooks.json")
    install_receipt_name = "install-codex.json"
    agents_receipt_name = "agents-codex.json"

    @staticmethod
    def agent_file_name(method_name: str, role_name: str) -> str:
        return f"grove-{method_name}-{role_name}.toml"

    def compile_agent_markdown(self, method_name: str, parsed: ParsedAgentTemplate) -> str:
        return _agent_toml(f"grove-{method_name}-{parsed.role_name}", parsed)

    def compile_waiter_markdown(self, parsed: ParsedAgentTemplate) -> str:
        return _agent_toml("grove-waiter", parsed)

    def _install_files(
        self, root: Path, config_dir: Path, project: Path | None, written: list[str], backups: list[str]
    ) -> None:
        config = config_dir / "config.toml"
        hooks = config_dir / "hooks.json"
        # Validate both shared files before changing either one.
        merged = _merge_mcp(config, project)
        handlers = _merge_hooks(hooks, project)
        skills = (config_dir if project is None else root / ".agents") / "skills"
        files = {
            config: merged,
            hooks: json.dumps(handlers, ensure_ascii=False, indent=2) + "\n",
            skills / "grove" / "SKILL.md": (TEMPLATES_DIR / "CODEX_SKILL.md").read_text(encoding="utf-8"),
            skills / "grove-prepare" / "SKILL.md": load_prepare_skill_template().replace("`/grove", "`$grove"),
            config_dir / "agents" / "grove-waiter.toml": self.compile_waiter_markdown(load_waiter_template()),
        }
        for path, content in files.items():
            changed = not path.exists() or path.read_text(encoding="utf-8") != content
            if changed or Path(f"{path}.bak").is_file():
                backup_before_modify(path, root, backups)
            if changed:
                write_text_atomic(path, content)
            record_written(path, root, written)

    def install_host_files(
        self,
        project_dir: Path,
        manifests: Sequence[Mapping[str, Any]],
        *,
        written: list[str],
        backups: list[str],
    ) -> None:
        self._install_files(project_dir, project_dir / self.config_dirname, project_dir, written, backups)
        # Preserve any shared launcher an existing host already uses.
        if not (project_dir / ".grove/bin/grove").is_file():
            install_cli_shim(project_dir, written)
        self.write_method_agents(project_dir, manifests, written=written)

    def install_user(self, project_dir: Path | None = None) -> HostInstallReceipt:
        root = Path.home().resolve()
        written: list[str] = []
        backups: list[str] = []
        self._install_files(root, codex_home(), None, written, backups)
        return self.write_install_receipt(
            root,
            receipt_path=resolve_grove_home() / self.install_receipt_name,
            written=written,
            backups=backups,
            method_names=(),
            git_exclude_entries=(),
            scope=INSTALL_SCOPE_USER,
        )


__all__ = ["CodexHostAdapter"]
