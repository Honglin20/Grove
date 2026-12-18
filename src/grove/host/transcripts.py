"""Where a Claude Code family host keeps a subagent's conversation, and how to read one.

Claude Code and CAC are the same program under two names. Each writes its sessions as JSON lines under
``<config dir>/projects/<project key>/``: the main session in ``<session id>.jsonl`` and every subagent in
``<session id>/subagents/agent-<agent id>.jsonl``. The config dir is ``~/.claude`` or ``~/.cac`` unless
``CLAUDE_CONFIG_DIR`` / ``CAC_CONFIG_DIR`` says otherwise. The project key is the project directory with
every character outside ``[A-Za-z0-9]`` replaced by ``-``.

Grove only reads these files, and hands a transcript out only when its first user message points at the
run and task that asked for it, so a wrong agent id can never expose another session.
"""

from __future__ import annotations

import json
import os
import re
from pathlib import Path
from typing import Any, NamedTuple, Sequence

# (host, environment variable that moves the config dir, default config dir under the home directory)
HOSTS: tuple[tuple[str, str, str], ...] = (
    ("claude", "CLAUDE_CONFIG_DIR", ".claude"),
    ("cac", "CAC_CONFIG_DIR", ".cac"),
)

_PROJECT_KEY_RE: re.Pattern[str] = re.compile(r"[^A-Za-z0-9]")
_AGENT_ID_RE: re.Pattern[str] = re.compile(r"[A-Za-z0-9_-]{1,128}")
_ORDER_MENTION_RE: re.Pattern[str] = re.compile(r"[/\\]")

# How many transcripts one lookup may open while searching by work-order path, newest first.
_SCAN_LIMIT: int = 400
_HEAD_BYTES: int = 96 * 1024
_MAX_LINE_BYTES: int = 4 * 1024 * 1024
_TEXT_CAP: int = 4000
_INPUT_CAP: int = 2000
_MAX_MESSAGES: int = 4000

_first_user_cache: dict[tuple[str, int, int], str] = {}
_FIRST_USER_CACHE_SIZE: int = 4096


class TranscriptLocation(NamedTuple):
    host: str  # ``claude`` or ``cac``: which config dir the file was found in
    path: Path
    matched_by: str  # ``agent_id`` (the hook's binding) or ``order_path`` (the work order named in the prompt)


def config_dirs(homes: Sequence[tuple[str, Path]] | None = None) -> list[tuple[str, Path]]:
    """``(host, config dir)`` for every host, honouring the environment variables that move the config dir."""
    if homes is not None:
        return [(str(host), Path(root)) for host, root in homes]
    out: list[tuple[str, Path]] = []
    for host, env_name, dirname in HOSTS:
        override = os.environ.get(env_name)
        root = Path(override).expanduser() if override and override.strip() else Path.home() / dirname
        out.append((host, root))
    return out


def project_key(project_dir: Path | str) -> str:
    """The directory name a host files a project's sessions under."""
    return _PROJECT_KEY_RE.sub("-", str(project_dir))


def flatten_content(content: Any) -> str:
    """A record's ``message.content`` as text: a string, or its text and tool-result blocks joined."""
    if isinstance(content, str):
        return content
    if not isinstance(content, list):
        return ""
    parts: list[str] = []
    for block in content:
        if isinstance(block, str):
            parts.append(block)
        elif isinstance(block, dict):
            if isinstance(block.get("text"), str):
                parts.append(str(block["text"]))
            elif isinstance(block.get("content"), (str, list)):
                parts.append(flatten_content(block["content"]))
    return "\n".join(parts)


def _read_first_user_text(path: Path) -> str:
    """The text of the first ``user`` record: for a subagent, the prompt it was started with.

    Records are read whole, one line at a time up to ``_HEAD_BYTES`` in all: a long ``cwd`` or a prompt of a few
    thousand characters must not push the first record past a byte limit or hide its ``type`` field.
    """
    try:
        stat = path.stat()
        cache_key = (str(path), stat.st_mtime_ns, stat.st_size)
        cached = _first_user_cache.get(cache_key)
        if cached is not None:
            return cached
        found = ""
        with path.open("rb") as handle:
            read_bytes = 0
            while read_bytes < _HEAD_BYTES:
                raw = handle.readline(_MAX_LINE_BYTES + 1)
                if not raw:
                    break
                read_bytes += len(raw)
                if len(raw) > _MAX_LINE_BYTES:
                    break  # one record larger than any prompt: the first user record is not waiting behind it
                line = raw.strip()
                if not line:
                    continue
                try:
                    record = json.loads(line)
                except ValueError:
                    continue  # not JSON
                if isinstance(record, dict) and record.get("type") == "user":
                    message = record.get("message")
                    found = flatten_content(message.get("content")) if isinstance(message, dict) else ""
                    break
    except OSError:
        return ""
    if len(_first_user_cache) >= _FIRST_USER_CACHE_SIZE:
        _first_user_cache.clear()
    _first_user_cache[cache_key] = found
    return found


def _points_at(path: Path, run_id: str, task_id: str) -> bool:
    text = _ORDER_MENTION_RE.sub("/", _read_first_user_text(path))
    return f"tasks/{task_id}/" in text and run_id in text


def _transcript_file_groups(projects: Path, project_dir: Path | str) -> tuple[list[Path], list[Path]]:
    """Return ``(own_project_files, fallback_other_project_files)`` so ``own`` is searched first without blocking fallback."""
    key_dir = projects / project_key(project_dir)
    own = sorted(key_dir.glob("*/subagents/agent-*.jsonl")) if key_dir.is_dir() else []
    own_set = set(own)
    others = [p for p in sorted(projects.glob("*/*/subagents/agent-*.jsonl")) if p not in own_set]
    return own, others


def find_transcript(
    project_dir: Path | str,
    run_id: str,
    task_id: str,
    *,
    agent_id: str | None = None,
    exclude_agent_ids: Sequence[str] = (),
    homes: Sequence[tuple[str, Path]] | None = None,
) -> TranscriptLocation | None:
    """The transcript of the subagent that worked on ``task_id`` of ``run_id``, or ``None``.

    The agent id the hook bound to the dispatch is tried first; failing that, the transcripts of the
    project are searched, newest first, for one that was started with this task's work order (skipping
    transcripts already bound to sibling dispatches of the same task).
    """
    run_id = str(run_id or "").strip()
    task_id = str(task_id or "").strip()
    if not run_id or not task_id:
        return None
    safe_agent = str(agent_id or "").strip()
    if safe_agent and not _AGENT_ID_RE.fullmatch(safe_agent):
        safe_agent = ""

    excluded_names = {
        f"agent-{str(aid).strip()}.jsonl"
        for aid in exclude_agent_ids
        if isinstance(aid, str) and aid.strip() and str(aid).strip() != safe_agent
    }

    own_listings: list[tuple[str, list[Path]]] = []
    other_listings: list[tuple[str, list[Path]]] = []
    for host, root in config_dirs(homes):
        projects = root / "projects"
        if projects.is_dir():
            own, others = _transcript_file_groups(projects, project_dir)
            if own:
                own_listings.append((host, own))
            if others:
                other_listings.append((host, others))

    # The bound agent id is exact, so it is looked for in every host's directory before any search by prompt.
    if safe_agent:
        wanted = f"agent-{safe_agent}.jsonl"
        for listings in (own_listings, other_listings):
            for host, files in listings:
                for path in files:
                    if path.name == wanted and _points_at(path, run_id, task_id):
                        return TranscriptLocation(host, path, "agent_id")

    for listings in (own_listings, other_listings):
        for host, files in listings:
            newest = sorted(files, key=lambda p: p.stat().st_mtime_ns if p.exists() else 0, reverse=True)
            for path in newest[:_SCAN_LIMIT]:
                if path.name in excluded_names:
                    continue
                if _points_at(path, run_id, task_id):
                    return TranscriptLocation(host, path, "order_path")
    return None


def _clamp(text: str, limit: int) -> str:
    return text if len(text) <= limit else f"{text[:limit]}\n…（已截断，共 {len(text)} 字）"


def _brief(name: str, raw_input: Any) -> str:
    """One line naming what a tool call is about: the file, the command, the pattern, else the raw input."""
    if not isinstance(raw_input, dict):
        return _clamp(json.dumps(raw_input, ensure_ascii=False), 160) if raw_input is not None else ""
    lowered = {str(k).lower(): v for k, v in raw_input.items()}
    for key in ("file_path", "command", "pattern", "query", "prompt", "path", "url", "description"):
        value = lowered.get(key)
        if isinstance(value, str) and value.strip():
            return _clamp(" ".join(value.split()), 160)
    return _clamp(json.dumps(raw_input, ensure_ascii=False), 160)


def read_transcript(location: TranscriptLocation, *, max_messages: int = _MAX_MESSAGES) -> dict[str, Any]:
    """A subagent transcript as an ordered list of plain items the dashboard can print.

    Records that are not conversation (API request shapes, attachments) are skipped, and a message that the
    host wrote more than once is kept once.
    """
    messages: list[dict[str, Any]] = []
    seen: set[tuple[str, str, str]] = set()
    model = ""
    started_at = ""
    ended_at = ""
    truncated = False
    size_bytes = 0

    def add(role: str, kind: str, **fields: Any) -> None:
        nonlocal truncated
        key = (role, kind, str(fields.get("tool_use_id") or fields.get("text") or "")[:300])
        if key in seen:
            return
        seen.add(key)
        if len(messages) >= max_messages:
            truncated = True
            return
        messages.append({"role": role, "kind": kind, **fields})

    try:
        size_bytes = location.path.stat().st_size
        with location.path.open("rb") as handle:
            for raw_line in handle:
                if len(raw_line) > _MAX_LINE_BYTES:
                    continue
                try:
                    record = json.loads(raw_line.decode("utf-8", errors="replace"))
                except ValueError:
                    continue
                if not isinstance(record, dict):
                    continue
                message = record.get("message")
                if not isinstance(message, dict):
                    continue
                at = record.get("timestamp")
                at = at if isinstance(at, str) else ""
                if at:
                    # Records can repeat or arrive out of order; the span is the earliest to the latest.
                    started_at = min(started_at or at, at)
                    ended_at = max(ended_at or at, at)
                content = message.get("content")
                rtype = str(record.get("type") or "")
                if rtype == "assistant":
                    model = model or (str(message.get("model")) if message.get("model") else "")
                    for block in content if isinstance(content, list) else []:
                        if not isinstance(block, dict):
                            continue
                        btype = str(block.get("type") or "")
                        if btype == "text" and isinstance(block.get("text"), str):
                            add("assistant", "text", text=_clamp(block["text"], _TEXT_CAP * 4), at=at)
                        elif btype == "tool_use":
                            add(
                                "assistant",
                                "tool_use",
                                tool=str(block.get("name") or ""),
                                tool_use_id=str(block.get("id") or ""),
                                brief=_brief(str(block.get("name") or ""), block.get("input")),
                                input=_clamp(json.dumps(block.get("input"), ensure_ascii=False), _INPUT_CAP),
                                at=at,
                            )
                        elif btype == "thinking" and isinstance(block.get("thinking"), str):
                            add("assistant", "thinking", text=_clamp(block["thinking"], _TEXT_CAP), at=at)
                elif rtype == "user":
                    if isinstance(content, str):
                        add("user", "text", text=_clamp(content, _TEXT_CAP * 4), at=at)
                    elif isinstance(content, list):
                        for block in content:
                            if not isinstance(block, dict):
                                continue
                            if block.get("type") == "tool_result":
                                add(
                                    "user",
                                    "tool_result",
                                    tool_use_id=str(block.get("tool_use_id") or ""),
                                    text=_clamp(flatten_content(block.get("content")), _TEXT_CAP),
                                    is_error=bool(block.get("is_error")),
                                    at=at,
                                )
                            elif block.get("type") == "text" and isinstance(block.get("text"), str):
                                add("user", "text", text=_clamp(block["text"], _TEXT_CAP * 4), at=at)
    except OSError as exc:
        return {"found": False, "error": str(exc), "messages": []}

    return {
        "found": True,
        "host": location.host,
        "path": str(location.path),
        "matched_by": location.matched_by,
        "size_bytes": size_bytes,
        "model": model,
        "started_at": started_at,
        "ended_at": ended_at,
        "truncated": truncated,
        "messages": messages,
    }


__all__ = [
    "HOSTS",
    "TranscriptLocation",
    "config_dirs",
    "find_transcript",
    "flatten_content",
    "project_key",
    "read_transcript",
]
