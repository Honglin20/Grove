"""How a run and its tasks are said to be: the status sentence of the home table, how many tasks are in
each status, a failure worded for a person, and durations."""


from __future__ import annotations

import re
import time
from collections.abc import Iterable, Mapping
from typing import Any

ACTIVE_STATUS_ORDER: dict[str, int] = {
    "running": 0,
    "attention": 1,
    "stalled": 2,
    "finished": 3,
    "stopped": 4,
    "failed": 5,
}

TERMINAL_RUN_STATUSES: frozenset[str] = frozenset({"finished", "stopped", "failed"})


def short_duration(seconds: float) -> str:
    s = max(0, round(seconds))
    if s < 60:
        return f"{s}s"
    if s < 3600:
        return f"{s // 60}m{s % 60:02d}s"
    return f"{s // 3600}h{(s % 3600) // 60:02d}m"


def build_status_sentence(
    status: str,
    *,
    running_tasks: int,
    ready_tasks: int,
    headline: str = "",
    finish_reason: str | None = None,
    finish_summary: str | None = None,
    attention_message: str | None = None,
) -> str:
    """Assemble natural-language run status sentence per ``docs/web/pages.md`` §4.

    The sentence names the status and then says what happened (``summary.md`` and the home row print it on
    its own). The page shows it next to a chip that already names the status and leaves the label out there.
    """
    if status == "running":
        parts: list[str] = []
        if running_tasks > 0:
            parts.append(f"{running_tasks} 个任务在跑")
        if ready_tasks > 0:
            parts.append(f"{ready_tasks} 个排队中")
        if parts:
            return "运行中：" + "，".join(parts)
        return f"运行中：{headline}" if headline else "运行中：等待下一步调度"
    if status == "attention":
        detail = attention_message or headline or "需要人工确认"
        return f"等人确认：{detail}"
    if status == "stalled":
        detail = headline or "暂无可推进任务，等待退避重试"
        return f"停滞：{detail}"
    if status == "finished":
        reason_map = {"completed": "已完成", "budget_spent": "预算用尽"}
        detail = finish_summary or reason_map.get(finish_reason or "", finish_reason or "已完成")
        return f"已结束：{detail}"
    if status == "stopped":
        detail = finish_summary or finish_reason or "人工停止"
        return f"已叫停：{detail}"
    if status == "failed":
        detail = finish_summary or attention_message or "执行出错"
        return f"已失败：{detail}"
    return status


# What a run that is not over and whose engine is gone is called (``runtime/engine_mark.py``): a run
# that says ``running`` with nothing to push it is not running
INTERRUPTED: str = "运行已中断"


def interrupted_sentence(last_activity: float | None) -> str:
    """The status sentence of a run whose engine is gone: said with when the run last changed."""
    when = time.strftime("%m-%d %H:%M:%S", time.localtime(last_activity)) if last_activity else "未知"
    return f"{INTERRUPTED}：推进它的引擎进程已不在（最后活动 {when}）"


# What a failure is, in words (``grove.spec.FailReason``); the record keeps the engine's own message
_FAIL_WORDS: dict[str, str] = {
    "exit": "脚本异常退出",
    "timeout": "脚本运行超时",
    "idle_timeout": "脚本长时间没有输出",
    "matched_abort": "输出命中了中止规则",
    "killed": "脚本被终止",
    "lost": "作业进程丢失",
    "agent_failed": "子代理未能完成任务",
    "agent_aborted": "子代理被中断",
    "deliverable_missing": "没有产出约定的交付文件",
    "guard_violation": "改动了受保护的文件",
}

_JOB_MESSAGE_RE = re.compile(
    r"^Script job \S+ terminated with reason=(?P<reason>[a-z_:]+)(?: \(exit_code=(?P<code>-?\d+)\))?"
)
# What the engine adds when a job is declared lost (``runtime/_engine_reconcile.py``)
_LOST_DETAIL_RE = re.compile(
    r"; wrapper not seen for (?P<secs>[\d.]+)s on end; "
    r"last heartbeat (?P<heartbeat>[^;]*); last output (?P<output>[^;]*);"
)


def _lost_text(secs: str, heartbeat: str, output: str) -> str:
    said = f"作业进程丢失（{float(secs):g} 秒内持续不可见"
    if heartbeat != "—":
        said += f"；最后心跳 {heartbeat}"
    if output != "—":
        said += f"；最后输出 {output}"
    return f"{said}）"


def friendly_error(reason: str | None, message: str | None) -> str:
    """A failure a person can read: what went wrong, without the engine's identifiers.

    An exit code is kept when there is one (it is what the log is looked up by); a job id, a ``reason=`` key
    and an English template are not. A lost job says how long it went unseen and when it was last heard from.
    A message that is none of the known shapes is shown as it is.
    """
    msg = str(message or "").strip()
    job = _JOB_MESSAGE_RE.match(msg)
    if job:
        lost = _LOST_DETAIL_RE.search(msg) if job.group("reason") == "lost" else None
        if lost:
            return _lost_text(lost.group("secs"), lost.group("heartbeat"), lost.group("output"))
        code = job.group("code")
        words = _FAIL_WORDS.get(job.group("reason") or "", "脚本终止")
        return f"{words}（退出码 {code}）" if code not in (None, "0") else words
    if "grove_done" in msg:
        return "子代理结束时没有交差（没有调用 grove_done）"
    if msg:
        return msg
    return _FAIL_WORDS.get(str(reason or ""), str(reason or "任务失败"))


def friendly_task_error(task: Mapping[str, Any]) -> str:
    return friendly_error(task.get("error_reason"), task.get("error_message") or task.get("matched_line"))


COUNTED_STATUSES: tuple[str, ...] = ("done", "running", "ready", "failed", "cancelled")


def task_status(task: Mapping[str, Any]) -> str:
    """A task's status as this version words it (a task with none recorded counts as queued)."""
    return str(task.get("status") or "ready")


# The statuses in which a task is over: nothing more is done or written for it
TASK_OVER_STATUSES: frozenset[str] = frozenset({"done", "failed", "cancelled"})


def task_is_over(task: Mapping[str, Any]) -> bool:
    """Whether a task is over (it ended well or badly, or was cancelled): nothing more is written for it."""
    return task_status(task) in TASK_OVER_STATUSES


def count_tasks(statuses: Iterable[str]) -> dict[str, int]:
    """How many tasks are in each status, with ``total`` and ``in_flight``.

    A status this version does not know is in the total and in no count of its own.
    """
    counts = dict.fromkeys(("total", *COUNTED_STATUSES, "in_flight"), 0)
    for status in statuses:
        if status in counts:
            counts[status] += 1
        counts["total"] += 1
    counts["in_flight"] = counts["running"] + counts["ready"]
    return counts


__all__ = [
    "ACTIVE_STATUS_ORDER",
    "COUNTED_STATUSES",
    "INTERRUPTED",
    "TERMINAL_RUN_STATUSES",
    "build_status_sentence",
    "count_tasks",
    "friendly_error",
    "friendly_task_error",
    "interrupted_sentence",
    "short_duration",
    "task_status",
]
