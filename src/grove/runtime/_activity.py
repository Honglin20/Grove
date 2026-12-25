"""Live task activity and progress summarization for ``grove_status``, ``grove_next``, and ``grove_wait``."""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any, Final

from grove.runtime._contracts import JobRow, RunRow, TaskRow
from grove.runtime.loader import parse_method_manifest, resolve_method_dir
from grove.runtime.patterns import OutputPatterns, compile_output, merge_output, read_patterns
from grove.runtime.plan import task_display_title
from grove.runtime.progress import parse_progress
from grove.runtime.store import SQLiteStore
from grove.spec import TaskKind, TaskStatus

_LOG_TAIL_BYTES: Final[int] = 32768
_MAX_RUNNING_SUMMARY_ITEMS: Final[int] = 6


def _format_elapsed(seconds: float | None) -> str:
    if seconds is None or seconds < 0.0:
        return ""
    whole = round(seconds)
    if whole < 60:
        return f"{whole}s"
    mins, secs = divmod(whole, 60)
    if mins < 60:
        return f"{mins}m{secs:02d}s" if secs else f"{mins}m"
    hours, rem_mins = divmod(mins, 60)
    return f"{hours}h{rem_mins:02d}m"


def _read_log_tail(log_path: str | None) -> str:
    if not log_path:
        return ""
    path = Path(log_path)
    try:
        if not path.is_file():
            return ""
        size = path.stat().st_size
        if size <= 0:
            return ""
        with path.open("rb") as handle:
            if size > _LOG_TAIL_BYTES:
                handle.seek(size - _LOG_TAIL_BYTES)
                raw = handle.read()
                if b"\n" in raw:
                    raw = raw.split(b"\n", 1)[1]
            else:
                raw = handle.read()
        return raw.decode("utf-8", errors="replace")
    except OSError:
        return ""


def _resolve_run_patterns(project_dir: Path, rdir: Path, run: RunRow, cfg: Mapping[str, Any]) -> OutputPatterns:
    method_out: Mapping[str, Any] | None = None
    try:
        mdir = (
            Path(run.method_dir)
            if run.method_dir and (Path(run.method_dir) / "method.yml").is_file()
            else resolve_method_dir(project_dir, run.method_name)
        )
        raw_out = parse_method_manifest(mdir).get("output")
        if isinstance(raw_out, Mapping):
            method_out = raw_out
    except Exception:
        method_out = None
    cfg_out = cfg.get("output") if isinstance(cfg.get("output"), Mapping) else None
    prep_out = read_patterns(rdir)
    try:
        return compile_output(merge_output(method_out, cfg_out, prep_out))
    except ValueError:
        return OutputPatterns()


def _task_patterns(base_patterns: OutputPatterns, task: TaskRow) -> OutputPatterns:
    if not task.watch_json:
        return base_patterns
    try:
        watch = json.loads(task.watch_json)
        regexes = watch.get("metrics_regex") if isinstance(watch, Mapping) else None
        if isinstance(regexes, Sequence) and not isinstance(regexes, (str, bytes)) and regexes:
            return base_patterns.with_regexes([str(x) for x in regexes])
    except (ValueError, TypeError):
        return base_patterns
    return base_patterns


def _latest_readings(series: Mapping[str, Any], *, limit: int = 2) -> list[str]:
    out: list[str] = []
    for name, entry in series.items():
        pts = entry.get("points") if isinstance(entry, Mapping) else None
        if not pts:
            continue
        val = pts[-1][1]
        unit = entry.get("unit")
        suffix = "%" if unit == "pct" else (str(unit) if unit else "")
        out.append(f"{name}={float(val):.4g}{suffix}")
        if len(out) >= limit:
            break
    return out


def _fallback_exec_log(task_dir: Path) -> str | None:
    if not task_dir.is_dir():
        return None
    newest: tuple[float, Path] | None = None
    for cand in task_dir.glob("run-*/execution.log"):
        try:
            st = cand.stat()
        except OSError:
            continue
        if st.st_size > 0 and (newest is None or st.st_mtime >= newest[0]):
            newest = (st.st_mtime, cand)
    return str(newest[1]) if newest is not None else None


def _inspect_task_job_progress(
    task: TaskRow,
    rdir: Path,
    jobs_for_task: Sequence[JobRow],
    base_patterns: OutputPatterns,
) -> tuple[dict[str, Any] | None, list[str], bool]:
    log_path = jobs_for_task[-1].log_path if jobs_for_task else task.log_path
    has_child = bool(jobs_for_task) and task.kind is TaskKind.AGENT
    tail = _read_log_tail(log_path)
    if not tail.strip():
        tail = _read_log_tail(_fallback_exec_log(rdir / "tasks" / task.task_id))
    if not tail.strip():
        return None, [], has_child
    parsed = parse_progress(tail, _task_patterns(base_patterns, task))
    prog = parsed.get("progress")
    readings = _latest_readings(parsed.get("series") or {})
    return (dict(prog) if isinstance(prog, Mapping) else None), readings, has_child


def _format_running_line(
    display_title: str,
    progress: Mapping[str, Any] | None,
    readings: Sequence[str],
    *,
    has_watched_child: bool,
    elapsed_seconds: float | None,
) -> str:
    pct = progress.get("percent") if isinstance(progress, Mapping) else None
    label = str(progress.get("label") or "").strip() if isinstance(progress, Mapping) else ""
    if pct is not None and label and f"{pct}%" not in label:
        clause = f"进度 {pct}%（{label}）"
    elif label:
        clause = f"进度 {label}"
    elif pct is not None:
        clause = f"进度 {pct}%"
    elif has_watched_child:
        clause = "子进程运行中"
    else:
        clause = "运行中"

    parts = [clause]
    if readings:
        parts.append("，".join(readings))
    elapsed_txt = _format_elapsed(elapsed_seconds)
    if elapsed_txt:
        parts.append(f"已耗时 {elapsed_txt}")
    return f"正在执行「{display_title}」：{'，'.join(parts)}"


def _active_task_entry(
    task: TaskRow,
    rdir: Path,
    jobs_for_task: Sequence[JobRow],
    base_patterns: OutputPatterns,
    now: float,
) -> tuple[dict[str, Any], str | None, str | None]:
    disp_title = task_display_title(rdir, task.task_id, task.name, task.title)
    item: dict[str, Any] = {
        "task_id": task.task_id,
        "name": task.name,
        "title": task.title,
        "display_title": disp_title,
        "kind": str(task.kind),
        "status": str(task.status),
        "role": task.role,
        "dispatch": task.dispatch_count,
    }
    if task.status is not TaskStatus.RUNNING:
        return item, None, f"「{disp_title}」"
    elapsed = round(max(0.0, now - float(task.started_at)), 1) if task.started_at is not None else None
    item["elapsed_seconds"] = elapsed
    prog, readings, has_child = _inspect_task_job_progress(task, rdir, jobs_for_task, base_patterns)
    if prog is not None:
        item["progress"] = prog
    if readings:
        item["latest_readings"] = readings
    line = _format_running_line(disp_title, prog, readings, has_watched_child=has_child, elapsed_seconds=elapsed)
    return item, line, None


def build_active_tasks_and_summary(
    *,
    store: SQLiteStore,
    project_dir: Path,
    rdir: Path,
    run: RunRow,
    tasks: Sequence[TaskRow],
    now: float,
) -> tuple[list[dict[str, Any]], list[str]]:
    """Return ``(active_tasks_payload, active_summary_lines)`` using semantic titles and live job progress."""
    cfg = json.loads(run.config_json or "{}")
    base_patterns = _resolve_run_patterns(project_dir, rdir, run, cfg)
    jobs_by_task: dict[str, list[JobRow]] = {}
    for job in store.list_jobs(run.run_id, active_only=True):
        jobs_by_task.setdefault(job.task_id, []).append(job)

    active_payload: list[dict[str, Any]] = []
    running_lines: list[str] = []
    ready_titles: list[str] = []
    for task in tasks:
        if task.status not in (TaskStatus.READY, TaskStatus.RUNNING):
            continue
        item, run_line, ready_title = _active_task_entry(
            task, rdir, jobs_by_task.get(task.task_id, ()), base_patterns, now
        )
        active_payload.append(item)
        if run_line is not None:
            running_lines.append(run_line)
        if ready_title is not None:
            ready_titles.append(ready_title)

    summary_lines = running_lines[:_MAX_RUNNING_SUMMARY_ITEMS]
    extra_running = len(running_lines) - len(summary_lines)
    if extra_running > 0:
        summary_lines.append(f"另有 {extra_running} 项任务正在并行运行")
    if ready_titles:
        sample = "、".join(ready_titles[:2])
        more = " 等" if len(ready_titles) > 2 else ""
        summary_lines.append(f"另有 {len(ready_titles)} 项排队等待调度（{sample}{more}）")
    return active_payload, summary_lines


__all__ = ["build_active_tasks_and_summary"]
