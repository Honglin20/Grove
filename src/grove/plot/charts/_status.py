"""How the status of a task is written and in which colour."""

from __future__ import annotations

STATUS_TEXT_ZH: dict[str, str] = {
    "done": "完成",
    "running": "进行中",
    "failed": "失败",
    "pending": "未开始",
    # A node the method last drew as running where the run is over (``grove.web.nodes.UNFINISHED``)
    "unfinished": "未完成",
}


STATUS_ROLE: dict[str, str] = {
    "done": "good",
    "running": "running",
    "failed": "bad",
    "pending": "faint",
    "unfinished": "dim",
}


__all__ = [
    "STATUS_ROLE",
    "STATUS_TEXT_ZH",
]
