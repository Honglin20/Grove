"""Translate Codex tool payloads into Grove's guard and binding conventions."""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

# Codex reads files through the shell. Recognize only the single literal read
# specified by the skill. Never turn a pipeline or a compound command into a Read.
_ORDER_READ = re.compile(
    r"""(?:cat|Get-Content)(?:\s+(?:--|-LiteralPath|-Path|-Raw))*\s+"""
    r"""(?:'((?:[^'\r\n]|''|'"'"')+)'|"([^"$\x60\r\n]+)"|([^\s;&|<>$'"()\x60]+))"""
    r"""(?:\s+-Raw)?""",
    re.IGNORECASE,
)


def normalize_codex_tool(payload: dict[str, Any], project_dir: Path) -> dict[str, Any]:
    raw = payload.get("tool_input")
    if not isinstance(raw, dict):
        return payload
    tool = str(payload.get("tool_name") or "").lower()
    cwd = raw.get("workdir") or raw.get("cwd") or payload.get("cwd") or str(project_dir)
    args = {**raw, "cwd": cwd}
    command = raw.get("command") or raw.get("cmd")
    if tool == "apply_patch" and isinstance(command, str):
        args["patch"] = command
    if tool in ("bash", "exec_command", "shell_command", "shell") and isinstance(command, str):
        match = _ORDER_READ.fullmatch(command.strip())
        if match and payload.get("agent_id"):
            literal = next(group for group in match.groups() if group)
            if match[1]:
                literal = literal.replace("'\"'\"'", "'").replace("''", "'")
            path = Path(literal)
            if path.name == "order.md":
                order = project_dir / cwd / path
                return {**payload, "tool_name": "Read", "tool_input": {"file_path": str(order)}}
        return {**payload, "tool_name": "Bash", "tool_input": {**args, "command": command}}
    return {**payload, "tool_input": args}
