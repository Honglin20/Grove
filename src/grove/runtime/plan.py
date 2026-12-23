"""What a task is called: on the page, in the status an agent reads, on its work order.

A task has a role (``name``) and may have a title the method gave it (``Task.title``). An agent dispatched
for it wrote down what it set out to do before starting, in ``tasks/<task id>/plan.md``. That sentence
outranks the method's title, which outranks the role: the person reading the dashboard and the host agent
narrating the run get to name a task by what it is for, not by its number
(``docs/status/2026-12-23-node-page-work-order.md`` WP2).
"""

from __future__ import annotations

import re
from pathlib import Path

TITLE_LIMIT: int = 80

_PLAN_MARKUP_RE: re.Pattern[str] = re.compile(r"[`*_]{1,3}")


def _clip(text: str, limit: int) -> str:
    return text if len(text) <= limit else f"{text[: limit - 1]}…"


def read_task_plan(run_dir: Path, task_id: str, *, limit: int = TITLE_LIMIT) -> str:
    """The sentence an agent wrote to ``tasks/<task_id>/plan.md`` before starting, or ``""``.

    Agents write Markdown: a heading such as ``## 目的`` on the first line and the sentence under it. The first
    line that is not a heading is the plan; a file of headings only gives its first heading.
    """
    path = run_dir / "tasks" / task_id / "plan.md"
    try:
        if not path.is_file():
            return ""
        headings: list[str] = []
        for raw_line in path.read_text(encoding="utf-8", errors="replace").splitlines():
            stripped = raw_line.strip()
            text = _PLAN_MARKUP_RE.sub("", stripped.lstrip("#>*+- ").strip())
            text = " ".join(text.split())
            if not text:
                continue
            if stripped.startswith("#"):
                headings.append(text)
                continue
            return _clip(text, limit)
        return _clip(headings[0], limit) if headings else ""
    except OSError:
        return ""


def display_title(name: str, title: str | None, plan: str, *, limit: int = TITLE_LIMIT) -> str:
    """What a task is called: its agent's own purpose, else the method's title, else its role."""
    for candidate in (plan, title):
        text = " ".join(str(candidate or "").split())
        if text:
            return _clip(text, limit)
    return name


def task_display_title(run_dir: Path, task_id: str, name: str, title: str | None, *, limit: int = TITLE_LIMIT) -> str:
    """``display_title`` with the agent's purpose read from the run directory."""
    return display_title(name, title, read_task_plan(run_dir, task_id, limit=limit), limit=limit)


__all__ = ["TITLE_LIMIT", "display_title", "read_task_plan", "task_display_title"]
