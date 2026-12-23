"""What a task is called: on the page, in the status an agent reads, on its work order.

A task has a role (``name``) and may have a title the method gave it (``Task.title``). An agent dispatched
for it wrote down what it set out to do before starting, in ``tasks/<task id>/plan.md``. That sentence
outranks the method's title, which outranks the role: the person reading the dashboard and the host agent
narrating the run get to name a task by what it is for, not by its number
(``docs/status/2026-12-23-node-page-work-order.md`` WP2).
"""

from __future__ import annotations

import os
import re
from pathlib import Path

TITLE_LIMIT: int = 80

_PLAN_MARKUP_RE: re.Pattern[str] = re.compile(r"[`*_]{1,3}")

# What each ``plan.md`` said, by ``(path, modified, size, limit)``; kept to the most recent few thousand
_plan_cache: dict[tuple[str, int, int, int], str] = {}
_PLAN_CACHE_SIZE: int = 4096


def _clip(text: str, limit: int) -> str:
    return text if len(text) <= limit else f"{text[: limit - 1]}…"


def read_task_plan(run_dir: Path, task_id: str, *, limit: int = TITLE_LIMIT) -> str:
    """The sentence an agent wrote to ``tasks/<task_id>/plan.md`` before starting, or ``""``.

    Agents write Markdown: a heading such as ``## 目的`` on the first line and the sentence under it. The first
    line that is not a heading is the plan; a file of headings only gives its first heading.

    A file is read once per stamp: the dashboard reads the plan of every task each time it reads a run
    (``docs/status/2026-12-23-node-page-work-order.md``, WP7), and one that did not change is not read again.
    """
    path = os.path.join(os.fspath(run_dir), "tasks", task_id, "plan.md")
    try:
        try:
            stat = os.stat(path)
        except OSError:
            return ""
        key = (path, stat.st_mtime_ns, stat.st_size, limit)
        cached = _plan_cache.get(key)
        if cached is not None:
            return cached
        with open(path, encoding="utf-8", errors="replace") as handle:
            lines = handle.read().splitlines()
        headings: list[str] = []
        found = ""
        for raw_line in lines:
            stripped = raw_line.strip()
            text = _PLAN_MARKUP_RE.sub("", stripped.lstrip("#>*+- ").strip())
            text = " ".join(text.split())
            if not text:
                continue
            if stripped.startswith("#"):
                headings.append(text)
                continue
            found = _clip(text, limit)
            break
        else:
            found = _clip(headings[0], limit) if headings else ""
    except OSError:
        return ""
    if len(_plan_cache) >= _PLAN_CACHE_SIZE:
        _plan_cache.clear()
    _plan_cache[key] = found
    return found


def display_title(name: str, title: str | None, plan: str, *, limit: int = TITLE_LIMIT) -> str:
    """What a task is called: its agent's own purpose, else the method's title, else its role."""
    for candidate in (plan, title):
        text = " ".join(str(candidate or "").split())
        if text:
            return _clip(text, limit)
    return name


def is_placeholder_name(name: object, node_id: object) -> bool:
    """Whether the name a node of a tree carries is one the method put only so that there is one: empty,
    ``pending_…``, or the node's own id. Such a name gives way to what the node's agent set out to do."""
    text = " ".join(str(name or "").split()).lower()
    return not text or text.startswith("pending_") or text == str(node_id or "").strip().lower()


def task_display_title(run_dir: Path, task_id: str, name: str, title: str | None, *, limit: int = TITLE_LIMIT) -> str:
    """``display_title`` with the agent's purpose read from the run directory."""
    return display_title(name, title, read_task_plan(run_dir, task_id, limit=limit), limit=limit)


__all__ = ["TITLE_LIMIT", "display_title", "is_placeholder_name", "read_task_plan", "task_display_title"]
