"""One task as its page and the reading views show it: its dispatches, deliverables and log tail, and
the conversation of each of its agent dispatches."""


from __future__ import annotations

import json
import shlex
import sqlite3
from collections.abc import Mapping, Sequence
from datetime import datetime
from pathlib import Path
from typing import Any

from grove.host.transcripts import TranscriptLocation, find_transcript, read_transcript
from grove.runtime.patterns import OutputPatterns
from grove.runtime.plan import display_title, read_task_plan
from grove.web.baseline import read_baseline
from grove.web.canvas import DEFAULT_CHART_UNITS
from grove.web.diffs import parse_unified_diff, read_raw_diff_for_task
from grove.web.files import (
    TERMINAL_CODES_RE,
    line_count,
    open_db_readonly,
    read_first,
    safe_json_loads,
    seconds_between,
)
from grove.web.jobcharts import metrics_charts
from grove.web.joblog import execution_log_fallback, log_path_of, metrics_regex_of, patterns_of_run, read_job_output
from grove.web.media import merge_task_deliverables
from grove.web.nodes import activity_sentence, numeric_items, read_against_baseline
from grove.web.status import friendly_task_error, task_is_over, task_status


def _resolve_task_log_path(
    conn: sqlite3.Connection,
    run_dir: Path,
    task_dict: Mapping[str, Any],
    job_id: str | None = None,
) -> Path | None:
    task_id = str(task_dict["task_id"])
    task_dir = run_dir / "tasks" / task_id
    chosen: Path | None = None
    if job_id:
        j_row = conn.execute("SELECT log_path FROM jobs WHERE job_id = ?", (job_id,)).fetchone()
        if j_row and j_row["log_path"] and Path(j_row["log_path"]).is_file():
            chosen = Path(j_row["log_path"])

    if chosen is None:
        lp = task_dict.get("log_path")
        if isinstance(lp, str) and lp and Path(lp).is_file():
            chosen = Path(lp)

    if chosen is None:
        j_rows = conn.execute(
            "SELECT log_path FROM jobs WHERE task_id = ? ORDER BY started_at DESC",
            (task_id,),
        ).fetchall()
        for jr in j_rows:
            if jr["log_path"] and Path(jr["log_path"]).is_file():
                chosen = Path(jr["log_path"])
                break

    if chosen is None:
        fallback = task_dir / "job.log"
        if fallback.is_file():
            chosen = fallback

    if chosen is not None:
        try:
            if chosen.stat().st_size > 0:
                return chosen
        except OSError:
            pass
    return execution_log_fallback(task_dir) or chosen


def task_log_file(run_dir: Path, task_id: str, *, job_id: str | None = None) -> Path | None:
    """The log file of a task: the job named by ``job_id``, else the latest job of the task that left one."""
    db_path = run_dir / "grove.db"
    if not db_path.is_file():
        raise FileNotFoundError("grove.db not found")
    conn = open_db_readonly(db_path)
    try:
        row = conn.execute("SELECT * FROM tasks WHERE task_id = ?", (task_id,)).fetchone()
        if row is None:
            raise KeyError(f"Unknown task_id {task_id!r}")
        return _resolve_task_log_path(conn, run_dir, dict(row), job_id=job_id)
    finally:
        conn.close()


# A log longer than this is read from its end: the reading view shows the last part and says so
_LOG_MAX_LINES: int = 5000

_LOG_MAX_BYTES: int = 2 * 1024 * 1024


def read_full_task_log(run_dir: Path, task_id: str, *, job_id: str | None = None) -> dict[str, Any]:
    """The text of a task's log. ``start_line`` is the number of the first line in ``log`` in the file."""
    log_file = task_log_file(run_dir, task_id, job_id=job_id)
    if log_file is None or not log_file.is_file():
        return {"task_id": task_id, "log": "", "total_lines": 0, "start_line": 1, "size_bytes": 0}

    size_bytes = log_file.stat().st_size
    with log_file.open("rb") as handle:
        if size_bytes > _LOG_MAX_BYTES:
            handle.seek(max(0, size_bytes - _LOG_MAX_BYTES))
            raw = handle.read(_LOG_MAX_BYTES)
            raw = raw.split(b"\n", 1)[1] if b"\n" in raw else raw
        else:
            raw = handle.read()
    lines = TERMINAL_CODES_RE.sub("", raw.decode("utf-8", errors="replace")).splitlines()
    start_line = 1
    if len(lines) > _LOG_MAX_LINES:
        start_line = len(lines) - _LOG_MAX_LINES + 1
        lines = lines[-_LOG_MAX_LINES:]
    return {
        "task_id": task_id,
        "log": "\n".join(lines),
        "total_lines": len(lines),
        "start_line": start_line,
        "size_bytes": size_bytes,
        "truncated": start_line > 1,
    }


def transcript_summary(
    project_dir: Path,
    run_id: str,
    task_id: str,
    *,
    agent_id: str | None = None,
    exclude_agent_ids: Sequence[str] = (),
    running: bool = True,
) -> dict[str, Any]:
    """Where the conversation of the subagent behind one dispatch is, without reading it. ``running`` says
    whether the task is still going: one that is over is looked for again at most once a minute."""
    location = find_transcript(
        project_dir,
        run_id,
        task_id,
        agent_id=agent_id,
        exclude_agent_ids=exclude_agent_ids,
        running=running,
    )
    if location is None:
        return {"found": False}
    try:
        size_bytes = location.path.stat().st_size
    except OSError:
        size_bytes = 0
    return {
        "found": True,
        "host": location.host,
        "path": str(location.path),
        "matched_by": location.matched_by,
        "size_bytes": size_bytes,
    }


def _seconds_at(at: Any) -> float | None:
    """A host timestamp (ISO 8601) in seconds; ``None`` where there is none or it has another shape."""
    if not isinstance(at, str) or len(at) < 19:
        return None
    tail = at[19:]
    zone = "+00:00" if tail.startswith("Z") else tail[:6] if tail[:1] in "+-" else ""
    try:
        return datetime.fromisoformat(at[:19] + zone).timestamp()
    except ValueError:
        return None


def _set_step_durations(messages: list[dict[str, Any]]) -> None:
    """``dur`` of each item: the seconds from it to the next item that has a time."""
    times = [_seconds_at(item.get("at")) for item in messages]
    following: list[float | None] = [None] * len(times)
    for idx in range(len(times) - 2, -1, -1):
        following[idx] = times[idx + 1] if times[idx + 1] is not None else following[idx + 1]
    for idx, item in enumerate(messages):
        if times[idx] is not None and following[idx] is not None:
            item["dur"] = round(max(0.0, following[idx] - times[idx]), 3)


def _sum_usage(messages: list[dict[str, Any]]) -> dict[str, int]:
    """The tokens of all items added up, by counter; a host that records none gives ``{}``."""
    total: dict[str, int] = {}
    for item in messages:
        usage = item.get("usage")
        if not isinstance(usage, Mapping):
            continue
        for key, value in usage.items():
            if isinstance(value, int):
                total[key] = total.get(key, 0) + value
    return total


def enrich_transcript(payload: dict[str, Any]) -> dict[str, Any]:
    """What the reading view adds to a transcript: the time each step took, and tokens.

    ``dur`` is the seconds from one item to the next: for a tool call that is how long the tool took.
    ``usage`` per step and in total is what the host recorded; a host that records none leaves it out. The prose
    itself is the page's to set (markdown-it): the server hands out the text as the host wrote it.
    """
    messages: list[dict[str, Any]] = payload.get("messages") or []
    _set_step_durations(messages)
    total = _sum_usage(messages)
    if total:
        payload["usage"] = total
    return payload


def locate_agent_transcript(
    run_dir: Path, project_dir: Path, run_id: str, task_id: str, dispatch: int
) -> TranscriptLocation | None:
    """Where the conversation of the subagent that served ``dispatch`` of ``task_id`` is (``docs/web/pages.md`` §5)."""
    db_path = run_dir / "grove.db"
    conn = open_db_readonly(db_path)
    try:
        rows = conn.execute(
            "SELECT dispatch, agent_session_id FROM dispatches WHERE run_id = ? AND task_id = ?",
            (run_id, task_id),
        ).fetchall()
        task_row = conn.execute(
            "SELECT status FROM tasks WHERE run_id = ? AND task_id = ?", (run_id, task_id)
        ).fetchone()
    finally:
        conn.close()
    target_row = next((dict(r) for r in rows if int(r["dispatch"]) == int(dispatch)), None)
    if target_row is None:
        raise KeyError(f"No dispatch {dispatch} for task {task_id!r} in run {run_id!r}")
    sibling_agent_ids = [
        str(r["agent_session_id"])
        for r in rows
        if int(r["dispatch"]) != int(dispatch) and r["agent_session_id"]
    ]
    return find_transcript(
        project_dir,
        run_id,
        task_id,
        agent_id=target_row.get("agent_session_id"),
        exclude_agent_ids=sibling_agent_ids,
        running=task_row is not None and not task_is_over(dict(task_row)),
    )


def read_agent_transcript(run_dir: Path, project_dir: Path, run_id: str, task_id: str, dispatch: int) -> dict[str, Any]:
    """The conversation of the subagent that served ``dispatch`` of ``task_id``."""
    location = locate_agent_transcript(run_dir, project_dir, run_id, task_id, dispatch)
    payload: dict[str, Any] = {"task_id": task_id, "dispatch": int(dispatch), "found": False, "messages": []}
    if location is not None:
        payload = {**enrich_transcript(read_transcript(location)), "task_id": task_id, "dispatch": int(dispatch)}
    return payload


# The last lines of a task's log that the task's page shows
_LOG_TAIL_LINES: int = 40


def _dispatch_history(
    task_dir: Path, project_dir: Path, run_id: str, task: Mapping[str, Any], disp_rows: Sequence[sqlite3.Row]
) -> list[dict[str, Any]]:
    """One entry per dispatch of a task: how it ended, its order and, for an agent's task, where its conversation is."""
    task_id = str(task["task_id"])
    disp_dicts = [dict(row) for row in disp_rows]
    out: list[dict[str, Any]] = []
    for dd in disp_dicts:
        num = int(dd["dispatch"])
        archived = task_dir / "orders" / f"dispatch-{num}.md"
        named = Path(dd["order_path"]) if dd.get("order_path") else archived
        order_txt = read_first(archived, named)
        info: dict[str, Any] = {
            "dispatch": num,
            "status": dd.get("status"),
            "summary": dd.get("summary") or "",
            "error_reason": dd.get("error_reason"),
            "error_message": dd.get("error_message"),
            "error_text": friendly_task_error(dd),
            "started_at": dd.get("started_at"),
            "finished_at": dd.get("finished_at"),
            "duration_seconds": dd.get("duration_seconds"),
            "agent_session_id": dd.get("agent_session_id"),
            "order_md": order_txt,
            "order_lines": line_count(order_txt),
        }
        if str(task.get("kind")) == "agent":
            sib_ids = [
                str(other["agent_session_id"])
                for other in disp_dicts
                if int(other["dispatch"]) != num and other.get("agent_session_id")
            ]
            info["transcript"] = transcript_summary(
                project_dir,
                run_id,
                task_id,
                agent_id=dd.get("agent_session_id"),
                exclude_agent_ids=sib_ids,
                running=not task_is_over(task),
            )
        out.append(info)
    return out


_INTERNAL_TASK_FILES: frozenset[str] = frozenset(
    {
        "order.md",
        "plan.md",
        "job.log",
        "output.json",
        "patch.diff",
        "execution.json",
        "command.json",
        "research.md",
        "research_spec.json",
    }
)


def deliverables_of_task(task_dir: Path, names: Any) -> list[dict[str, Any]]:
    """The files a task promised, plus ``media.json`` entries and non-internal top-level deliverables."""
    return merge_task_deliverables(task_dir, names, internal_files=_INTERNAL_TASK_FILES | {"media.json"})


_OUTPUT_KV_LIMIT: int = 64


def _script_command_text(task_dir: Path, td: Mapping[str, Any]) -> str:
    """Safely format a read-only command summary from ``command.json`` or task metadata."""
    cmd_path = task_dir / "command.json"
    raw: Any = None
    if cmd_path.is_file() and not cmd_path.is_symlink():
        try:
            raw = json.loads(cmd_path.read_text(encoding="utf-8", errors="replace"))
        except (OSError, ValueError):
            raw = None
    if raw is None:
        raw = td.get("command") or td.get("argv")
    if isinstance(raw, Mapping):
        for key in ("argv", "command", "cmd"):
            if raw.get(key):
                raw = raw[key]
                break
    if isinstance(raw, Sequence) and not isinstance(raw, (str, bytes)):
        parts = [str(part) for part in raw if part is not None]
        return shlex.join(parts) if parts else ""
    if isinstance(raw, str):
        return raw.strip()
    return ""


def _fmt_kv_value(value: Any) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, float):
        return f"{value:.6g}"
    if isinstance(value, (int, str)):
        return str(value)
    if value is None:
        return "null"
    return json.dumps(value, ensure_ascii=False)


def _flatten_output_kv(obj: Any, prefix: str = "", *, depth: int = 0, out: list[dict[str, str]]) -> None:
    if len(out) >= _OUTPUT_KV_LIMIT or not isinstance(obj, Mapping):
        return
    for raw_k, val in obj.items():
        if len(out) >= _OUTPUT_KV_LIMIT:
            return
        key = f"{prefix}.{raw_k}" if prefix else str(raw_k)
        if isinstance(val, Mapping) and depth < 3 and val:
            _flatten_output_kv(val, key, depth=depth + 1, out=out)
        else:
            out.append({"key": key, "value": _fmt_kv_value(val)})


def _script_output_kv(task_dir: Path, td: Mapping[str, Any]) -> list[dict[str, str]]:
    """Return up to 64 flattened key-value entries from ``output.json`` (fallback to ``td['output_json']``)."""
    payload: Any = None
    out_path = task_dir / "output.json"
    if out_path.is_file() and not out_path.is_symlink():
        try:
            payload = json.loads(out_path.read_text(encoding="utf-8", errors="replace"))
        except (OSError, ValueError):
            payload = None
    if not isinstance(payload, Mapping):
        parsed = safe_json_loads(td.get("output_json"), None)
        payload = parsed if isinstance(parsed, Mapping) else None
    if payload is None:
        return []
    out: list[dict[str, str]] = []
    _flatten_output_kv(payload, out=out)
    return out


def _tail_of_log(log_file: Path | None) -> tuple[str, int]:
    """The last ``_LOG_TAIL_LINES`` lines of a log, and how many lines the log has."""
    if log_file is None or not log_file.is_file():
        return "", 0
    all_lines = log_file.read_text(encoding="utf-8", errors="replace").splitlines()
    return "\n".join(all_lines[-_LOG_TAIL_LINES:]), len(all_lines)


_JOB_FACTS: dict[str, Any] = {
    "result": [],
    "progress": None,
    "activity": None,
    "metrics_charts": [],
    "warnings": [],
}


def _job_facts(
    td: Mapping[str, Any],
    run_dir: Path,
    title: str,
    *,
    width: int,
    patterns: OutputPatterns,
    log_file: Path | None = None,
) -> dict[str, Any]:
    """What a task's job said (``docs/status/2026-12-23-node-page-work-order.md`` §4.5): the numbers it reported
    when it finished, how far along it is and what it printed last while it runs, and the curves of what it
    printed, read with the run's ``patterns`` and against the run's baseline. ``warnings`` says where one of the
    numbers it reported looks not to be in the unit of the run's baseline (§4.2 of the work order)."""
    is_script = str(td.get("kind")) == "script"
    resolved_log = log_file if log_file is not None else (log_path_of(td, run_dir) if is_script else None)
    if not is_script and (resolved_log is None or not resolved_log.is_file()):
        return dict(_JOB_FACTS)
    running = task_status(td) == "running"
    # A job that is over will print no more: its last line is read as it is, ended or not
    declared = patterns.with_regexes(metrics_regex_of(td))
    output = read_job_output(resolved_log, declared, whole=True, final=not running)
    baseline = read_baseline(run_dir)
    charts = metrics_charts(output.series, baseline, width=width)
    if not running:
        done = str(td.get("status")) == "done"
        result = numeric_items(safe_json_loads(td.get("output_json"), {})) if (is_script and done) else []
        return {
            "result": result,
            "progress": None,
            "activity": None,
            "metrics_charts": charts,
            "warnings": read_against_baseline(result, baseline)[1],
        }
    record = {"display_title": title, "task_id": td["task_id"], "status": "running"}
    text, _ = activity_sentence([record], lambda _: output)
    return {
        "result": [],
        "progress": output.progress,
        "activity": {"text": text, "at": output.at},
        "metrics_charts": charts,
        "warnings": [],
    }


def build_task_detail(
    run_dir: Path, project_dir: Path, run_id: str, task_id: str, *, chart_width: int = DEFAULT_CHART_UNITS
) -> dict[str, Any]:
    """Assemble what the page of one task shows (`docs/web/pages.md` §4). ``chart_width`` is how wide its job's
    curves are laid out, in the layout units ``grove.web.canvas.chart_widths`` speaks of."""
    task_dir = run_dir / "tasks" / task_id
    conn = open_db_readonly(run_dir / "grove.db")
    try:
        row = conn.execute("SELECT * FROM tasks WHERE task_id = ?", (task_id,)).fetchone()
        if row is None:
            raise KeyError(f"Unknown task_id {task_id!r}")
        td = dict(row)
        disp_rows = conn.execute(
            "SELECT * FROM dispatches WHERE run_id = ? AND task_id = ? ORDER BY dispatch ASC",
            (run_id, task_id),
        ).fetchall()
        log_file = _resolve_task_log_path(conn, run_dir, td)
        # What the run's jobs print as progress and as readings is the run's to declare (work order WP15)
        run_row = conn.execute("SELECT * FROM runs ORDER BY created_at DESC LIMIT 1").fetchone()
    finally:
        conn.close()
    run = dict(run_row) if run_row is not None else {}
    patterns = patterns_of_run(run_dir, project_dir, run=run, config=safe_json_loads(run.get("config_json"), {}))

    latest_order_md = read_first(task_dir / "order.md")
    # The diff is already parsed for the file list: the view opens from here without a second request
    parsed_files = parse_unified_diff(
        read_raw_diff_for_task(
            run_dir,
            project_dir,
            run_id,
            task_id,
            patch_path_str=td.get("patch_path"),
            base_commit=td.get("base_commit"),
            head_commit=td.get("head_commit"),
        )
    )
    deliverables = deliverables_of_task(task_dir, safe_json_loads(td.get("deliverables_json"), []))
    changed_files = [
        {"path": f["path"], "additions": f["additions"], "deletions": f["deletions"]} for f in parsed_files
    ]
    has_apply_target = (
        str(td.get("kind")) == "agent"
        and str(td.get("status")) == "done"
        and (
            bool(td.get("head_commit"))
            or bool(changed_files)
            or any(d["exists"] and not str(d["path"]).lower().endswith(".json") for d in deliverables)
        )
    )
    log_tail, log_total = _tail_of_log(log_file)
    started_at, finished_at = td.get("started_at"), td.get("finished_at")
    plan = read_task_plan(run_dir, task_id)
    title = display_title(str(td["name"]), td.get("title"), plan)
    script_fields: dict[str, Any] = {}
    if str(td.get("kind")) == "script":
        output_kv = _script_output_kv(task_dir, td)
        script_fields = {
            "command_text": _script_command_text(task_dir, td),
            "output_kv": output_kv,
            "is_silent_json": (log_tail.strip() == "" and bool(output_kv)),
        }
    return {
        "task_id": td["task_id"],
        "name": td["name"],
        "title": td.get("title"),
        "plan": plan,
        "display_title": title,
        **_job_facts(td, run_dir, title, width=chart_width, patterns=patterns, log_file=log_file),
        "kind": td["kind"],
        "role": td.get("role"),
        "status": td["status"],
        "dispatch_count": td.get("dispatch_count", 0),
        "started_at": started_at,
        "finished_at": finished_at,
        "duration": seconds_between(started_at, finished_at),
        "summary": td.get("summary") or "",
        "error_reason": td.get("error_reason"),
        "error_message": td.get("error_message"),
        "error_text": friendly_task_error(td),
        "matched_line": td.get("matched_line"),
        "meta": safe_json_loads(td.get("meta_json"), {}),
        "order_md": latest_order_md,
        "order_lines": line_count(latest_order_md),
        "dispatches": _dispatch_history(task_dir, project_dir, run_id, td, disp_rows),
        "deliverables": deliverables,
        "changed_files": changed_files,
        "parsed_diff": parsed_files,
        "diff_stat": td.get("diff_stat") or "",
        "apply_command": f"grove apply {run_id} {task_id} --in-place" if has_apply_target else None,
        "log_tail": log_tail,
        "log_total_lines": log_total,
        "has_more_log": log_total > _LOG_TAIL_LINES,
        **script_fields,
    }


__all__ = [
    "build_task_detail",
    "deliverables_of_task",
    "enrich_transcript",
    "locate_agent_transcript",
    "read_agent_transcript",
    "read_full_task_log",
    "task_log_file",
    "transcript_summary",
]
