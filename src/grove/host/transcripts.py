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
import threading
import time
from collections.abc import Iterator, Mapping, Sequence
from pathlib import Path
from typing import Any, NamedTuple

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

# What was looked for before. Finding a transcript lists every host's directories and reads the head of
# files: in a home that has accumulated thousands of transcripts that is most of what a task's page costs,
# and it was paid again for every dispatch each time the page was read. So
# (``docs/status/2026-12-23-node-page-work-order.md``, WP7) the listing is not made again within
# ``_LISTING_SECONDS``; a transcript that was found is remembered for its dispatch as long as its file is
# there; one that was not found is looked for again no sooner than ``_MISS_SECONDS`` later while the task is
# still going, and once a minute at most once the task is over (``_FINAL_SECONDS``): a transcript can turn up
# after its task ended, since what the host has of a conversation is written as it goes on.
_LISTING_SECONDS: float = 5.0
_MISS_SECONDS: float = 10.0
_FINAL_SECONDS: float = 60.0
_MEMO_ENTRIES: int = 4096

_memo_lock = threading.Lock()
_listings: dict[Any, tuple[float, tuple[list[Any], list[Any]]]] = {}
_found: dict[tuple[Any, ...], TranscriptLocation] = {}
_missed: dict[tuple[Any, ...], tuple[float, bool]] = {}  # when it was looked for, and whether that was final


def forget_transcripts() -> None:
    """Forget what was looked for: for a test that starts over, and for nothing else."""
    with _memo_lock:
        _listings.clear()
        _found.clear()
        _missed.clear()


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
    """Return ``(own_project_files, fallback_other_project_files)`` so ``own`` is searched before fallback."""
    key_dir = projects / project_key(project_dir)
    own = sorted(key_dir.glob("*/subagents/agent-*.jsonl")) if key_dir.is_dir() else []
    own_set = set(own)
    others = [p for p in sorted(projects.glob("*/*/subagents/agent-*.jsonl")) if p not in own_set]
    return own, others


def _collect_host_listings(
    project_dir: Path | str,
    homes: Sequence[tuple[str, Path]] | None,
) -> tuple[list[tuple[str, list[Path]]], ...]:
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
    return (own_listings, other_listings)


def _listed(
    project_dir: Path | str, homes: Sequence[tuple[str, Path]] | None, scope: tuple[Any, ...], now: float
) -> tuple[list[tuple[str, list[Path]]], ...]:
    """The hosts' listings: those made for this ``scope`` within ``_LISTING_SECONDS``, else new ones."""
    with _memo_lock:
        kept = _listings.get(scope)
    if kept is not None and now - kept[0] < _LISTING_SECONDS:
        return kept[1]
    tiers = _collect_host_listings(project_dir, homes)
    with _memo_lock:
        if len(_listings) >= _MEMO_ENTRIES:
            _listings.clear()
        _listings[scope] = (now, tiers)
    return tiers


def _find_by_bound_agent_id(
    listing_tiers: Sequence[Sequence[tuple[str, list[Path]]]],
    safe_agent: str,
    run_id: str,
    task_id: str,
) -> TranscriptLocation | None:
    wanted = f"agent-{safe_agent}.jsonl"
    for listings in listing_tiers:
        for host, files in listings:
            for path in files:
                if path.name == wanted and _points_at(path, run_id, task_id):
                    return TranscriptLocation(host, path, "agent_id")
    return None


def _find_by_order_prompt(
    listing_tiers: Sequence[Sequence[tuple[str, list[Path]]]],
    excluded_names: set[str],
    run_id: str,
    task_id: str,
) -> TranscriptLocation | None:
    for listings in listing_tiers:
        for host, files in listings:
            newest = sorted(files, key=lambda p: p.stat().st_mtime_ns if p.exists() else 0, reverse=True)
            for path in newest[:_SCAN_LIMIT]:
                if path.name not in excluded_names and _points_at(path, run_id, task_id):
                    return TranscriptLocation(host, path, "order_path")
    return None


def find_transcript(
    project_dir: Path | str,
    run_id: str,
    task_id: str,
    *,
    agent_id: str | None = None,
    exclude_agent_ids: Sequence[str] = (),
    homes: Sequence[tuple[str, Path]] | None = None,
    running: bool = True,
) -> TranscriptLocation | None:
    """The transcript of the subagent that worked on ``task_id`` of ``run_id``, or ``None``.

    The agent id the hook bound to the dispatch is tried first; failing that, the transcripts of the
    project are searched, newest first, for one that was started with this task's work order (skipping
    transcripts already bound to sibling dispatches of the same task).

    What was looked for is remembered (the module's note above). ``running`` says whether the task is still
    going: a dispatch without a transcript is looked for again ten seconds later while it is, and at most
    once a minute once it is over (a transcript can turn up after its task ended).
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
    scope = (tuple((host, str(root)) for host, root in config_dirs(homes)), project_key(project_dir))
    key = (scope, run_id, task_id, safe_agent, tuple(sorted(excluded_names)))
    now = time.monotonic()
    with _memo_lock:
        kept = _found.get(key)
        missed = _missed.get(key)
    if kept is not None:
        if kept.path.is_file():
            return kept
        with _memo_lock:
            _found.pop(key, None)  # the file is gone: it is looked for again
    elif missed is not None:
        looked, final = missed
        if now - looked < (_FINAL_SECONDS if final else _MISS_SECONDS):
            return None
    listing_tiers = _listed(project_dir, homes, scope, now)
    found = None
    if safe_agent:
        found = _find_by_bound_agent_id(listing_tiers, safe_agent, run_id, task_id)
    if found is None:
        found = _find_by_order_prompt(listing_tiers, excluded_names, run_id, task_id)
    with _memo_lock:
        if len(_found) + len(_missed) >= _MEMO_ENTRIES:
            _found.clear()
            _missed.clear()
        if found is not None:
            _found[key] = found
            _missed.pop(key, None)
        else:
            _missed[key] = (now, not running)
    return found


def _clamp(text: str, limit: int) -> str:
    return text if len(text) <= limit else f"{text[:limit]}\n…（已截断，共 {len(text)} 字）"


def _brief(name: str, raw_input: Any) -> str:
    """One line naming what a tool call is about: the file, the command, the pattern, else the raw input."""
    del name
    if not isinstance(raw_input, dict):
        return _clamp(json.dumps(raw_input, ensure_ascii=False), 160) if raw_input is not None else ""
    lowered = {str(k).lower(): v for k, v in raw_input.items()}
    for key in ("file_path", "command", "pattern", "query", "prompt", "path", "url", "description"):
        value = lowered.get(key)
        if isinstance(value, str) and value.strip():
            return _clamp(" ".join(value.split()), 160)
    return _clamp(json.dumps(raw_input, ensure_ascii=False), 160)


_USAGE_KEYS: tuple[str, ...] = (
    "input_tokens",
    "output_tokens",
    "cache_read_input_tokens",
    "cache_creation_input_tokens",
)


def _usage_of(raw: Any) -> dict[str, int] | None:
    """Token counts of one model response as the host wrote them; ``None`` when the record has none."""
    if not isinstance(raw, dict):
        return None
    out = {key: int(raw[key]) for key in _USAGE_KEYS if isinstance(raw.get(key), int)}
    return out or None


class _Items:
    """The items of a transcript as they are read: each kept once, and no more than ``limit`` of them."""

    def __init__(self, limit: int) -> None:
        self.limit = limit
        self.messages: list[dict[str, Any]] = []
        self.truncated = False
        self._seen: set[tuple[str, str, str]] = set()

    def add(self, role: str, kind: str, **fields: Any) -> int | None:
        """Append an item unless it repeats one already read; its index, or ``None`` where it was left out."""
        key = (role, kind, str(fields.get("tool_use_id") or fields.get("text") or "")[:300])
        if key in self._seen:
            return None
        self._seen.add(key)
        if len(self.messages) >= self.limit:
            self.truncated = True
            return None
        self.messages.append({"role": role, "kind": kind, **fields})
        return len(self.messages) - 1


def _tool_use_item(block: Mapping[str, Any]) -> dict[str, Any]:
    """A tool call as the reading view prints it: the tool, a one-line brief of what it was asked, and the input."""
    return {
        "tool": str(block.get("name") or ""),
        "tool_use_id": str(block.get("id") or ""),
        "brief": _brief(str(block.get("name") or ""), block.get("input")),
        "input": _clamp(json.dumps(block.get("input"), ensure_ascii=False), _INPUT_CAP),
    }


def _read_response(message: Mapping[str, Any], at: str, items: _Items) -> str:
    """The items of one model response (its text, its tool calls, its thinking); the model's name, if any."""
    usage = _usage_of(message.get("usage"))
    first: int | None = None
    content = message.get("content")
    for block in content if isinstance(content, list) else []:
        if not isinstance(block, dict):
            continue
        btype = str(block.get("type") or "")
        if btype == "text" and isinstance(block.get("text"), str):
            index = items.add("assistant", "text", text=_clamp(block["text"], _TEXT_CAP * 4), at=at)
        elif btype == "tool_use":
            index = items.add("assistant", "tool_use", **_tool_use_item(block), at=at)
        elif btype == "thinking" and isinstance(block.get("thinking"), str):
            index = items.add("assistant", "thinking", text=_clamp(block["thinking"], _TEXT_CAP), at=at)
        else:
            continue
        if first is None:
            first = index
    # The tokens of a model response belong to the response; the reading view shows them on its first item
    if usage is not None and first is not None:
        items.messages[first]["usage"] = usage
    return str(message["model"]) if message.get("model") else ""


def _read_user_turn(message: Mapping[str, Any], at: str, items: _Items) -> None:
    """The items of one user turn: what was said, and what a tool answered."""
    content = message.get("content")
    if isinstance(content, str):
        items.add("user", "text", text=_clamp(content, _TEXT_CAP * 4), at=at)
        return
    if not isinstance(content, list):
        return
    for block in content:
        if not isinstance(block, dict):
            continue
        if block.get("type") == "tool_result":
            items.add(
                "user",
                "tool_result",
                tool_use_id=str(block.get("tool_use_id") or ""),
                text=_clamp(flatten_content(block.get("content")), _TEXT_CAP),
                is_error=bool(block.get("is_error")),
                at=at,
            )
        elif block.get("type") == "text" and isinstance(block.get("text"), str):
            items.add("user", "text", text=_clamp(block["text"], _TEXT_CAP * 4), at=at)


def _conversation_records(path: Path) -> Iterator[tuple[dict[str, Any], dict[str, Any], str]]:
    """``(record, message, timestamp)`` of every line of a transcript file that is a conversation record.

    Lines that are not JSON objects, that carry no message object, or that are too long to be one are skipped.
    """
    with path.open("rb") as handle:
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
            if isinstance(message, dict):
                at = record.get("timestamp")
                yield record, message, at if isinstance(at, str) else ""


def read_transcript(location: TranscriptLocation, *, max_messages: int = _MAX_MESSAGES) -> dict[str, Any]:
    """A subagent transcript as an ordered list of plain items the dashboard can print.

    Records that are not conversation (API request shapes, attachments) are skipped, and a message that the
    host wrote more than once is kept once.
    """
    items = _Items(max_messages)
    model = started_at = ended_at = ""
    size_bytes = 0
    try:
        size_bytes = location.path.stat().st_size
        for record, message, at in _conversation_records(location.path):
            if at:
                # Records can repeat or arrive out of order; the span is the earliest to the latest.
                started_at = min(started_at or at, at)
                ended_at = max(ended_at or at, at)
            kind = str(record.get("type") or "")
            if kind == "assistant":
                model = _read_response(message, at, items) or model

            elif kind == "user":
                _read_user_turn(message, at, items)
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
        "truncated": items.truncated,
        "messages": items.messages,
    }


__all__ = [
    "HOSTS",
    "TranscriptLocation",
    "config_dirs",
    "find_transcript",
    "flatten_content",
    "forget_transcripts",
    "project_key",
    "read_transcript",
]
