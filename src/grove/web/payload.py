"""What the pages are drawn from (``docs/web/pages.md`` §2): one row of the home table
(``build_run_summary``) and the whole run page (``build_run_payload``), read from ``grove.db`` and
``views.json`` and never written."""


from __future__ import annotations

import hashlib
import math
import sqlite3
from collections.abc import Iterable, Mapping, Sequence
from pathlib import Path
from typing import Any

from grove.plot.charts import extract_pinned_stats, render_stats
from grove.runtime.plan import display_title, read_task_plan
from grove.spec import PanelType
from grove.web.baseline import enrich_panels_with_baseline, read_baseline
from grove.web.canvas import (
    CANVAS_MIN_UNITS,
    CANVAS_SIDE_UNITS,
    DEFAULT_CHART_UNITS,
    canvas_of_run,
    half_chart_width,
    place_panels,
)
from grove.web.files import is_number, mapping, open_db_readonly, safe_json_loads, seconds_between
from grove.web.status import build_status_sentence, count_tasks, friendly_error, friendly_task_error, task_status
from grove.web.views import (
    budget_bars,
    load_views_and_validate,
    name_nodes_after_their_plans,
    pinned_cards,
    summarize_pinned_for_home,
)

# How many points a sparkline on the home table draws
_SPARK_POINTS: int = 120


def _primary_series(data: Mapping[str, Any]) -> Mapping[str, Any] | None:
    """The series a progress panel calls primary, else its first; ``None`` where the panel has none."""
    series = [s for s in (data.get("series") or ()) if isinstance(s, Mapping)]
    if not series:
        return None
    return next((s for s in series if s.get("role") == "primary"), series[0])


def _xy_points(series: Mapping[str, Any]) -> list[tuple[float, float]]:
    """``(x, y)`` of every point of a series that has numbers for both."""
    return [
        (float(pt[0]), float(pt[1]))
        for pt in (series.get("points") or ())
        if isinstance(pt, Sequence) and len(pt) >= 2 and is_number(pt[0]) and is_number(pt[1])
    ]


def _running_best(points: Sequence[tuple[float, float]], *, lower_is_better: bool) -> list[list[float]]:
    """The best value seen so far, at every point of a curve."""
    best: list[list[float]] = []
    current = math.inf if lower_is_better else -math.inf
    for xv, yv in points:
        current = min(current, yv) if lower_is_better else max(current, yv)
        best.append([xv, current])
    return best


def _thinned(points: list[list[float]], limit: int) -> list[list[float]]:
    """Every n-th point of a curve longer than ``limit``, the last point always kept."""
    stride = -(-len(points) // limit)
    kept = points[::stride]
    return kept if kept[-1] is points[-1] else [*kept, points[-1]]


def _spark_of(panels: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    """The best-so-far curve of a run, for the sparkline column of the home table.

    It is the primary series (else the first) of the first ``progress`` panel, turned into a running best along
    the panel's own idea of better (``y.direction``), _thinned to ``_SPARK_POINTS`` points. A run that pushes no
    progress panel has none: the base layer does not know what a score is.
    """
    for panel in panels:
        if not isinstance(panel, Mapping) or panel.get("type") != PanelType.PROGRESS:
            continue
        data = mapping(panel.get("data"))
        series = _primary_series(data)
        points = _xy_points(series) if series is not None else []
        if not points:
            return {}
        y_axis = mapping(data.get("y"))
        best = _thinned(_running_best(points, lower_is_better=y_axis.get("direction") == "min"), _SPARK_POINTS)
        return {"points": best, "label": str(y_axis.get("label") or ""), "last": best[-1][1]}
    return {}


def _read_run_row(conn: sqlite3.Connection, db_path: Path) -> dict[str, Any]:
    run_row = conn.execute("SELECT * FROM runs ORDER BY created_at DESC LIMIT 1").fetchone()
    if run_row is None:
        raise KeyError(f"No run row found in {db_path}")
    return dict(run_row)


def _project_dir_of(run: Mapping[str, Any], run_dir: Path) -> Path:
    """The project a run belongs to: what its row says, else the directory three levels above the run's."""
    return Path(run.get("project_dir") or run_dir.parents[2])


def _project_id_of(project_dir: Path) -> str:
    return hashlib.sha1(str(project_dir).encode("utf-8")).hexdigest()[:12]


def _fallback_goal_from_inputs(inputs: Mapping[str, Any], *, limit: int = 3) -> str:
    """Concise ``key=value`` summary of scalar, non-path inputs when a run declares no goal."""
    parts: list[str] = []
    for key, val in inputs.items():
        if isinstance(val, bool) or val is None:
            continue
        if isinstance(val, (int, float)):
            txt = f"{val:g}" if isinstance(val, float) else str(val)
        elif isinstance(val, str):
            txt = val.strip()
            if not txt or len(txt) > 32 or "/" in txt or "\\" in txt or "$" in txt:
                continue
        else:
            continue
        parts.append(f"{key}={txt}")
        if len(parts) >= limit:
            break
    return " · ".join(parts)


def _goal_of(config: Mapping[str, Any]) -> str:
    """What the run is for: the goal the person wrote, else what the method's inputs say."""
    inputs = mapping(config.get("inputs"))
    goal = str(inputs.get("goal") or config.get("goal") or "")
    return goal if goal.strip() else _fallback_goal_from_inputs(inputs)


def _status_sentence_of(run: Mapping[str, Any], counts: Mapping[str, int]) -> str:
    """The run's status as a sentence, from its row and its task counts."""
    return build_status_sentence(
        str(run.get("status") or "running"),
        running_tasks=counts["running"],
        ready_tasks=counts["ready"],
        headline=str(run.get("headline") or ""),
        finish_reason=run.get("finish_reason"),
        finish_summary=run.get("finish_summary"),
        attention_message=run.get("attention_message"),
    )


def build_run_summary(
    run_dir: Path,
    *,
    project_name: str | None = None,
    project_id: str | None = None,
) -> dict[str, Any]:
    """One row of the home table: what the run is and how far it got, without drawings or task lists.

    Takes progress and best from what the method pinned (``docs/web/pages.md`` §2.1), as ``build_run_payload`` does.
    """
    db_path = run_dir / "grove.db"
    conn = open_db_readonly(db_path)
    try:
        run = _read_run_row(conn, db_path)
        rows = conn.execute("SELECT status FROM tasks WHERE run_id = ?", (str(run["run_id"]),))
        statuses = [str(r["status"] or "ready") for r in rows]
    finally:
        conn.close()

    proj_dir = _project_dir_of(run, run_dir)
    counts = count_tasks(statuses)
    panels, _issues = load_views_and_validate(run_dir)
    pinned = extract_pinned_stats(panels)
    prog_text, best_text = summarize_pinned_for_home(pinned, done_tasks=counts["done"], total_tasks=counts["total"])
    return {
        "project_id": project_id or _project_id_of(proj_dir),
        "project_name": project_name or proj_dir.name,
        "project_dir": str(proj_dir),
        "run_id": str(run["run_id"]),
        "method_name": run["method_name"],
        "status": str(run.get("status") or "running"),
        "status_sentence": _status_sentence_of(run, counts),
        "headline": run.get("headline") or "",
        "goal": _goal_of(mapping(safe_json_loads(run.get("config_json"), {}))),
        "created_at": run.get("created_at"),
        "updated_at": run.get("updated_at"),
        "finished_at": run.get("finished_at"),
        "finish_reason": run.get("finish_reason"),
        "wall_seconds": float(run.get("wall_seconds") or 0.0),
        "task_counts": counts,
        "progress_text": prog_text,
        "best_text": best_text,
        "pinned": pinned_cards(pinned),
        "spark": _spark_of(panels),
    }


def _task_record(task: Mapping[str, Any], run_dir: Path | None = None) -> dict[str, Any]:
    """One task as the pages print it: its status in this version's words, and a failure a person can read.

    With ``run_dir`` it is also named by what it is for (``runtime/plan.py``): its agent's own purpose, else
    the method's title, else its role.
    """
    started_at, finished_at = task.get("started_at"), task.get("finished_at")
    delivs = safe_json_loads(task.get("deliverables_json"), [])
    has_artifact = bool(task.get("head_commit")) or any(
        isinstance(x, str) and not x.lower().endswith(".json") for x in (delivs if isinstance(delivs, list) else ())
    )
    title = task.get("title")
    plan = read_task_plan(run_dir, str(task["task_id"])) if run_dir is not None else ""
    return {
        "task_id": task["task_id"],
        "name": task["name"],
        "title": title,
        "plan": plan,
        "display_title": display_title(str(task["name"]), title if isinstance(title, str) else None, plan),
        "kind": task["kind"],
        "role": task.get("role"),
        "status": task_status(task),
        "dispatch_count": int(task.get("dispatch_count") or 0),
        "summary": task.get("summary") or "",
        "error_reason": task.get("error_reason"),
        "error_message": task.get("error_message"),
        "error_text": friendly_task_error(task),
        "matched_line": task.get("matched_line"),
        "created_at": task.get("created_at"),
        "started_at": started_at,
        "finished_at": finished_at,
        "duration": seconds_between(started_at, finished_at),
        "has_artifact": has_artifact,
        "meta": safe_json_loads(task.get("meta_json"), {}),
    }


def _newest_first(tasks: Iterable[Mapping[str, Any]]) -> list[dict[str, Any]]:
    """Tasks by when they ended (else began), newest first."""
    return sorted(tasks, key=lambda item: float(item.get("finished_at") or item.get("created_at") or 0.0), reverse=True)


def _tasks_by_outcome(
    tasks: Sequence[Mapping[str, Any]],
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], list[dict[str, Any]]]:
    """Those that ended well (newest first), those in hand or queued, and those that failed (newest first)."""
    done = _newest_first(t for t in tasks if t["status"] == "done")
    active = [t for t in tasks if t["status"] in ("running", "ready")]
    return done, active, _newest_first(t for t in tasks if t["status"] == "failed")


def _event_summary(event: Mapping[str, Any]) -> str:
    """What an event says, in the first of its fields that has text."""
    payload = safe_json_loads(event.get("payload_json"), {})
    if not isinstance(payload, Mapping):
        return ""
    return str(payload.get("summary") or payload.get("text") or payload.get("message") or payload.get("reason") or "")


def _read_events(event_rows: Sequence[Mapping[str, Any]]) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """The run's events newest first, and the notes nobody has read yet, oldest first."""
    events = [
        {
            "seq": ev["seq"],
            "kind": ev["kind"],
            "task_id": ev.get("task_id"),
            "delivered": bool(ev.get("delivered")),
            "created_at": ev.get("created_at"),
            "summary": _event_summary(ev),
        }
        for ev in event_rows
    ]
    unread = [
        {"seq": ev["seq"], "text": ev["summary"], "created_at": ev["created_at"]}
        for ev in reversed(events)
        if ev["kind"] == "note" and not ev["delivered"]
    ]
    return events, unread


def _latest_error(
    failed_tasks: Sequence[Mapping[str, Any]], *, newest_event: str, status: str
) -> dict[str, Any] | None:
    """The last failure, if there is one.

    The newest event says whether it is still the news: after it a task that finished well, or a note, has moved
    the run on, and the overview does not keep the failure on top.
    """
    if not failed_tasks:
        return None
    task = failed_tasks[0]
    message = task.get("error_message") or task.get("matched_line")
    return {
        "task_id": task["task_id"],
        "task_name": str(task.get("name") or ""),
        "reason": task.get("error_reason") or "failed",
        "message": message or "任务失败",
        "text": friendly_error(task.get("error_reason"), message),
        "at": task.get("finished_at") or task.get("created_at"),
        "is_latest": newest_event == "task_failed" or status == "failed",
    }


def build_run_payload(
    run_dir: Path,
    *,
    project_name: str | None = None,
    project_id: str | None = None,
    chart_width: int | None = None,
    chart_half_width: int | None = None,
) -> dict[str, Any]:
    """Read ``grove.db`` (`mode=ro`) and ``views.json`` into the complete 5-tab UI payload.

    ``chart_width`` and ``chart_half_width`` are the widths of the content column and of one half of it, inside a
    card, in layout units: a drawing is laid out for that width and shown unscaled, so its text keeps its size
    whatever the window (the page sends the widths it has).
    """
    db_path = run_dir / "grove.db"
    conn = open_db_readonly(db_path)
    try:
        run = _read_run_row(conn, db_path)
        run_id = str(run["run_id"])
        task_sql = "SELECT * FROM tasks WHERE run_id = ? ORDER BY created_at ASC, task_id ASC"
        task_rows = [dict(r) for r in conn.execute(task_sql, (run_id,)).fetchall()]
        event_sql = "SELECT * FROM events WHERE run_id = ? ORDER BY seq DESC"
        event_rows = [dict(r) for r in conn.execute(event_sql, (run_id,)).fetchall()]
    finally:
        conn.close()

    config = mapping(safe_json_loads(run.get("config_json"), {}))
    status = str(run.get("status") or "running")
    proj_dir = _project_dir_of(run, run_dir)
    all_tasks = [_task_record(t, run_dir) for t in task_rows]
    counts = count_tasks(task_status(t) for t in task_rows)
    status_sentence = _status_sentence_of(run, counts)
    metrics = {
        "wall_seconds": float(run.get("wall_seconds") or 0.0),
        "active_seconds": float(run.get("active_seconds") or 0.0),
        "agent_seconds": float(run.get("agent_seconds") or 0.0),
        "resource_seconds": mapping(safe_json_loads(run.get("resource_seconds_json"), {})),
    }
    budget_items = budget_bars(config, metrics, counts["total"])

    # Panels validation & 2-layer destination routing (`docs/web/pages.md` §3); the run's baseline is added
    # to every chart that names one of its metrics
    panels, dropped_issues = load_views_and_validate(run_dir)
    baseline = read_baseline(run_dir)
    panels = enrich_panels_with_baseline(panels, baseline)
    pinned = extract_pinned_stats(panels)
    full_units = int(chart_width) if chart_width else DEFAULT_CHART_UNITS
    half_units = int(chart_half_width) if chart_half_width else half_chart_width(full_units)
    placed = place_panels(panels, full_units, half_units)
    if placed.process is not None:
        name_nodes_after_their_plans(placed.process, run_dir, all_tasks)
    process_canvas, process_strip = canvas_of_run(
        placed,
        all_tasks,
        width=max(CANVAS_MIN_UNITS, full_units - CANVAS_SIDE_UNITS),
        status=status,
        status_sentence=status_sentence,
    )

    done_tasks, active_tasks, failed_tasks = _tasks_by_outcome(all_tasks)
    events, unread_notes = _read_events(event_rows)
    prog_text, best_text = summarize_pinned_for_home(pinned, done_tasks=counts["done"], total_tasks=counts["total"])
    newest_event = str(event_rows[0]["kind"]) if event_rows else ""
    return {
        "project_id": project_id or _project_id_of(proj_dir),
        "project_name": project_name or proj_dir.name,
        "project_dir": str(proj_dir),
        "run_id": run_id,
        "method_name": run["method_name"],
        "status": status,
        "status_sentence": status_sentence,
        "headline": run.get("headline") or "",
        "goal": _goal_of(config),
        "baseline": baseline,
        "created_at": run.get("created_at"),
        "updated_at": run.get("updated_at"),
        "finished_at": run.get("finished_at"),
        "finish_reason": run.get("finish_reason"),
        "finish_summary": run.get("finish_summary"),
        "finish_task_id": run.get("finish_task_id"),
        "apply_command": (
            f"grove apply {run_id} {str(run['finish_task_id']).strip()} --in-place"
            if run.get("finish_task_id") and str(run.get("finish_task_id")).strip()
            else None
        ),
        "metrics": metrics,
        "budget": {"unset": not budget_items, "items": budget_items},
        "task_counts": counts,
        "progress_text": prog_text,
        "best_text": best_text,
        "spark": _spark_of(panels),
        "pinned_stats": pinned,
        "pinned_stats_html": render_stats({"items": pinned}, span=2) if pinned else "",
        "overview_markdown": placed.prose,
        "process_canvas": process_canvas,
        "process_strip": process_strip,
        "chart_panels": placed.charts,
        "chart_meta": placed.chart_meta,
        "table_panels": placed.tables,
        "dropped_panel_issues": dropped_issues,
        "recent_done_tasks": done_tasks[:8],
        "active_tasks": active_tasks,
        "latest_error": _latest_error(failed_tasks, newest_event=newest_event, status=status),
        "all_tasks": all_tasks,
        "events": events,
        "unused_notes": unread_notes,
        "config_snapshot": config,
    }


__all__ = [
    "build_run_payload",
    "build_run_summary",
]
