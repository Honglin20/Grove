"""What the pages are drawn from (``docs/web/pages.md`` §2): one row of the home table
(``build_run_summary``) and the whole run page (``build_run_payload``), read from ``grove.db`` and
``views.json`` and never written."""


from __future__ import annotations

import contextlib
import hashlib
import math
import sqlite3
from collections.abc import Callable, Iterable, Mapping, Sequence
from pathlib import Path
from typing import Any

from grove.plot.charts import extract_pinned_stats, render_stats
from grove.plot.validator import PanelValidator
from grove.runtime.engine_mark import engine_of
from grove.runtime.patterns import OutputPatterns
from grove.runtime.plan import display_title, read_task_plan
from grove.spec import MAX_PANEL_POINTS, PanelType
from grove.web.adaptive import adaptive_panels, base_nodes_table, enrich_table_panel
from grove.web.baseline import enrich_panels_with_baseline, read_baseline
from grove.web.canvas import (
    CANVAS_MIN_UNITS,
    CANVAS_SIDE_UNITS,
    DEFAULT_CHART_UNITS,
    canvas_of_run,
    chart_card,
    half_chart_width,
    place_panels,
)
from grove.web.detail import deliverables_of_task
from grove.web.documents import goal_short, research_goal_text, run_documents
from grove.web.files import is_number, mapping, open_db_readonly, safe_json_loads, seconds_between
from grove.web.joblog import JobOutput, log_path_of, metrics_regex_of, patterns_of_run, read_job_output, task_output
from grove.web.node_panels import node_trial_file, safe_node_panel_file, trial_summary
from grove.web.nodes import enrich_nodes, numeric_items
from grove.web.status import (
    TERMINAL_RUN_STATUSES,
    build_status_sentence,
    count_tasks,
    friendly_error,
    friendly_task_error,
    interrupted_sentence,
    task_status,
)
from grove.web.tradeoff import build_tradeoff, build_tradeoff_views, tradeoff_panel
from grove.web.trend import build_trend, measured_of, readings_of, trend_panel
from grove.web.views import (
    NO_PROGRESS,
    TaskLookup,
    budget_bars,
    home_best,
    home_budget,
    home_progress,
    load_views_and_validate,
    name_nodes_after_their_plans,
    pinned_cards,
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
    """The best-so-far curve of a run's first ``progress`` panel, for the sparkline column of the home table.

    It is the primary series (else the first) of the panel, turned into a running best along the panel's own
    idea of better (``y.direction``), _thinned to ``_SPARK_POINTS`` points. This is for a run recorded before
    its nodes carried ``metrics`` (``trend`` is what a sparkline is made of now): the base layer does not know
    what a score is.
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


def _trend_spark(trend: Mapping[str, Any] | None) -> dict[str, Any]:
    """The sparkline of a run's ``trend``: its best-so-far curve, thinned, named after its metric."""
    if trend is None:
        return {}
    points = _thinned([[float(point[0]), float(point[1])] for point in trend["points"]], _SPARK_POINTS)
    return {"points": points, "label": str(trend.get("label") or trend["metric"]), "last": points[-1][1]}


def _nodes_of_panels(panels: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    """The nodes and steps the panels carry, as the base layer reads results off them without the tasks (a
    home row is read without them), in their panels' order."""
    out: list[dict[str, Any]] = []
    for panel in panels:
        if not isinstance(panel, Mapping) or panel.get("type") not in (
            PanelType.LINEAGE,
            PanelType.STEPS,
            PanelType.GRAPH,
        ):
            continue
        data = mapping(panel.get("data"))
        for key in ("nodes", "steps"):
            out.extend(
                dict(node)
                for node in data.get(key) or ()
                if isinstance(node, Mapping) and node.get("kind") != "summary"
            )
    return out


def _has_progress_panel(method_panels: Sequence[Mapping[str, Any]]) -> bool:
    """Whether the method already published its own ``progress`` convergence chart with plotted points."""
    for panel in method_panels:
        if not isinstance(panel, Mapping) or panel.get("type") != PanelType.PROGRESS:
            continue
        data = mapping(panel.get("data"))
        if any(isinstance(s, Mapping) and (s.get("points") or ()) for s in (data.get("series") or ())):
            return True
        if data.get("attempts"):
            return True
    return False


def base_chart_panels(
    nodes: Sequence[Mapping[str, Any]],
    *,
    best_metric: str | None,
    baseline: Mapping[str, Any] | None,
    method_panels: Sequence[Mapping[str, Any]],
    budget: int = MAX_PANEL_POINTS,
) -> tuple[dict[str, Any] | None, list[dict[str, Any]]]:
    """What the base layer draws from what the nodes measured (``docs/status/2026-12-23-node-page-work-order.md``
    §4.9): ``(trend, panels)``.

    The trend of the best so far is drawn wherever a node reads something with a direction and the method did not
    already publish its own progress chart. A 2D trade-off scatter is drawn wherever two directed metrics
    exist and the method pushed no scatter of its own (with switchable ``views`` when ``D >= 3``). Adaptive
    secondary panels (deltas, ranking, distribution, or non-dominated front knee comparison) are added when enough
    evaluated nodes exist.
    """
    measured = measured_of(nodes)  # each node's metrics, read once for all drawings
    trend = build_trend(nodes, best_metric=best_metric, baseline=baseline, measured=measured)
    primary = trend["metric"] if trend is not None else None
    tradeoff = build_tradeoff(nodes, primary=primary, baseline=baseline, measured=measured)
    made: list[dict[str, Any]] = []
    if trend is not None and not _has_progress_panel(method_panels):
        made.append(trend_panel(trend, readings=readings_of(nodes, trend, measured=measured), budget=budget))
    if tradeoff is not None and not any(
        isinstance(panel, Mapping) and panel.get("type") == PanelType.SCATTER for panel in method_panels
    ):
        views = build_tradeoff_views(nodes, primary=primary, baseline=baseline, measured=measured)
        made.append(tradeoff_panel(tradeoff, views=views))
    made.extend(
        adaptive_panels(
            nodes,
            trend=trend,
            tradeoff=tradeoff,
            baseline=baseline,
            method_panels=method_panels,
            measured=measured,
        )
    )
    valid, _issues = PanelValidator().validate_panels(made)
    return trend, valid


def _finalize_panels_and_place(
    nodes: Sequence[Mapping[str, Any]],
    panels: list[dict[str, Any]],
    *,
    best_metric: str | None,
    baseline: Mapping[str, Any] | None,
    full_units: int,
    half_units: int,
) -> tuple[dict[str, Any] | None, Any, list[dict[str, Any]]]:
    """Attach base-layer charts and fallback nodes table, then place all panels."""
    trend, drawn = base_chart_panels(
        nodes,
        best_metric=best_metric,
        baseline=baseline,
        method_panels=panels,
        budget=max(2, min(MAX_PANEL_POINTS, full_units)),
    )
    has_table = any(isinstance(p, Mapping) and p.get("type") == PanelType.TABLE for p in panels)
    extra_tables: list[dict[str, Any]] = []
    if nodes and not has_table:
        fallback_tbl = base_nodes_table(nodes, baseline)
        if fallback_tbl is not None:
            valid_tbl, _tbl_issues = PanelValidator().validate_panels([fallback_tbl])
            extra_tables.extend(valid_tbl)
    merged = panels
    if drawn or extra_tables:
        merged = [*enrich_panels_with_baseline(drawn, baseline), *panels, *extra_tables]
        placed = place_panels(merged, full_units, half_units)
    else:
        placed = place_panels(merged, full_units, half_units)
    return trend, placed, merged


def _build_overview_split(panels: Sequence[Mapping[str, Any]], half_units: int) -> dict[str, Any] | None:
    """Build half-width paired progress + scatter HTML cards when both exist."""
    prog_panel = next((p for p in panels if isinstance(p, Mapping) and p.get("type") == PanelType.PROGRESS), None)
    scat_panel = next((p for p in panels if isinstance(p, Mapping) and p.get("type") == PanelType.SCATTER), None)
    if prog_panel is None or scat_panel is None:
        return None
    if (
        int(prog_panel.get("span") or 1) >= 2
        and prog_panel.get("id") != "base-trend"
        and scat_panel.get("id") == "base-tradeoff"
    ):
        return None
    return {
        "progress_html": chart_card(prog_panel, half_units),
        "scatter_html": chart_card(scat_panel, half_units),
        "progress_id": str(prog_panel.get("id") or ""),
        "scatter_id": str(scat_panel.get("id") or ""),
    }


def _read_run_row(conn: sqlite3.Connection, db_path: Path) -> dict[str, Any]:
    run_row = conn.execute("SELECT * FROM runs ORDER BY created_at DESC LIMIT 1").fetchone()
    if run_row is None:
        raise KeyError(f"No run row found in {db_path}")
    return dict(run_row)


def _project_dir_of(run: Mapping[str, Any], run_dir: Path) -> Path:
    """The project a run belongs to: what its row says, else the directory three levels above the run's."""
    return Path(run.get("project_dir") or run_dir.parents[2])


def run_config(run_dir: Path) -> Mapping[str, Any]:
    """The configuration a run was started with, as its row keeps it; ``{}`` where it kept none."""
    db_path = run_dir / "grove.db"
    conn = open_db_readonly(db_path)
    try:
        return mapping(safe_json_loads(_read_run_row(conn, db_path).get("config_json"), {}))
    finally:
        conn.close()


def _project_id_of(project_dir: Path) -> str:
    return hashlib.sha1(str(project_dir).encode("utf-8")).hexdigest()[:12]


def _goal_of(config: Mapping[str, Any], project_dir: Path | None = None) -> str:
    """What the run is for: the explicit goal, else the heading and goal statement from ``research.md``."""
    return research_goal_text(config, project_dir)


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


def _last_activity(run: Mapping[str, Any], *times: float | None) -> float | None:
    """When the run last changed: its row's time, and whatever else is named (the end of a task, the last line
    a running job printed). A job that goes on printing changes the run while its row does not move."""
    found = [float(run.get("updated_at") or 0.0), *(float(at) for at in times if at)]
    return max(found) or None


def _newest_output(logs: Sequence[Path]) -> float | None:
    """When the last of these logs was written (a log that is not there yet says nothing)."""
    written: list[float] = []
    for log in logs:
        with contextlib.suppress(OSError):
            written.append(log.stat().st_mtime)
    return max(written, default=None)


def _engine_and_sentence(
    run_dir: Path, status: str, sentence: str, last_activity: float | None
) -> tuple[dict[str, Any], str]:
    """The process that advances the run as far as the page can tell (``runtime/engine_mark.engine_of``), and
    the status sentence: a run that is not over and whose engine is gone says so instead of 运行中
    (``docs/status/2026-12-23-node-page-work-order.md``, WP8)."""
    engine = engine_of(run_dir)
    if engine["alive"] is False and status not in TERMINAL_RUN_STATUSES:
        return engine, interrupted_sentence(last_activity)
    return engine, sentence


def build_run_summary(
    run_dir: Path,
    *,
    project_name: str | None = None,
    project_id: str | None = None,
) -> dict[str, Any]:
    """One row of the home table: what the run is and how far it got, without drawings or task lists.

    How far it is and what its best is come from what the method pinned, in the method's own units
    (``home_progress``, ``home_best``: ``docs/status/2026-12-23-node-page-work-order.md`` §4.9), never from
    task counts.
    """
    db_path = run_dir / "grove.db"
    conn = open_db_readonly(db_path)
    try:
        run = _read_run_row(conn, db_path)
        run_id = str(run["run_id"])
        rows = conn.execute("SELECT status FROM tasks WHERE run_id = ?", (run_id,))
        statuses = [str(r["status"] or "ready") for r in rows]
        # When the run last changed beyond its row: read where the database has what says so (a run from
        # before, or made by hand, may have a task table of fewer columns)
        columns = set(_task_columns(conn))
        ended = (
            conn.execute("SELECT MAX(finished_at) FROM tasks WHERE run_id = ?", (run_id,)).fetchone()
            if "finished_at" in columns
            else None
        )
        printing = (
            conn.execute(
                "SELECT task_id, log_path FROM tasks WHERE run_id = ? AND kind = 'script' AND status = 'running'",
                (run_id,),
            ).fetchall()
            if {"kind", "status", "log_path"} <= columns
            else []
        )
        watch_logs: list[Path] = []
        with contextlib.suppress(sqlite3.OperationalError):
            jrows = conn.execute("SELECT log_path FROM jobs WHERE run_id = ? AND status = 'running'", (run_id,))
            watch_logs.extend(Path(str(jrow["log_path"])) for jrow in jrows if jrow["log_path"])
    finally:
        conn.close()

    proj_dir = _project_dir_of(run, run_dir)
    counts = count_tasks(statuses)
    last_activity = _last_activity(
        run,
        ended[0] if ended else None,
        _newest_output([*(log_path_of(dict(row), run_dir) for row in printing), *watch_logs]),
    )
    engine, sentence = _engine_and_sentence(
        run_dir, str(run.get("status") or "running"), _status_sentence_of(run, counts), last_activity
    )
    config = mapping(safe_json_loads(run.get("config_json"), {}))
    goal = _goal_of(config, proj_dir)
    panels, _issues = load_views_and_validate(run_dir)
    pinned = extract_pinned_stats(panels)
    baseline = read_baseline(run_dir)
    progress = home_progress(pinned, nodes_with_result=_nodes_with_result(panels))
    best = home_best(pinned, baseline)
    # Read off the panels alone, in their order: a home row is read without the tasks
    trend = build_trend(_nodes_of_panels(panels), best_metric=(best or {}).get("metric"), baseline=baseline)
    used = {"wall_seconds": run.get("wall_seconds"), "active_seconds": run.get("active_seconds")}
    budget = home_budget(config, used, counts["total"])
    return {
        "project_id": project_id or _project_id_of(proj_dir),
        "project_name": project_name or proj_dir.name,
        "project_dir": str(proj_dir),
        "run_id": str(run["run_id"]),
        "method_name": run["method_name"],
        "status": str(run.get("status") or "running"),
        "status_sentence": sentence,
        "engine": engine,
        "last_activity": last_activity,
        "headline": run.get("headline") or "",
        "goal": goal,
        "goal_short": goal_short(goal),
        "created_at": run.get("created_at"),
        "updated_at": run.get("updated_at"),
        "finished_at": run.get("finished_at"),
        "finish_reason": run.get("finish_reason"),
        "wall_seconds": float(run.get("wall_seconds") or 0.0),
        "task_counts": counts,
        "progress": progress,
        "progress_text": progress["text"] if progress else NO_PROGRESS,
        "best": best,
        "best_text": best["number"] if best and best["value"] is not None else "",
        "budget": budget,
        "trend": trend,
        "pinned": pinned_cards(pinned),
        "spark": _trend_spark(trend) or _spark_of(panels),
    }


def _nodes_with_result(panels: Sequence[Mapping[str, Any]]) -> int:
    """How many nodes of the run's lineages (or steps of its step panels) carry a result: the base layer's own
    count of how far a run is, for a method that pinned no progress."""
    seen: set[str] = set()
    for panel in panels:
        if not isinstance(panel, Mapping) or panel.get("type") not in (
            PanelType.LINEAGE,
            PanelType.STEPS,
            PanelType.GRAPH,
        ):
            continue
        data = mapping(panel.get("data"))
        for key in ("nodes", "steps"):
            for node in data.get(key) or ():
                if isinstance(node, Mapping) and node.get("kind") != "summary" and node.get("metrics"):
                    seen.add(f"{panel.get('id')}:{node.get('id')}")
    return len(seen)


# The columns of a task's row that the run's page is read from: what ``_task_record`` prints and how far a
# running script is. A big run has many tasks, and reading half of each row's columns is half the work.
_TASK_COLUMNS: tuple[str, ...] = (
    "task_id",
    "name",
    "title",
    "kind",
    "role",
    "status",
    "dispatch_count",
    "summary",
    "error_reason",
    "error_message",
    "matched_line",
    "created_at",
    "started_at",
    "finished_at",
    "deliverables_json",
    "head_commit",
    "diff_stat",
    "patch_path",
    "meta_json",
    "output_json",
    "log_path",
    "watch_json",
)


def _task_columns(conn: sqlite3.Connection) -> tuple[str, ...]:
    """``_TASK_COLUMNS`` as this database has them: a run from before a column was added is read without it."""
    present = {str(row[1]) for row in conn.execute("PRAGMA table_info(tasks)")}
    return tuple(name for name in _TASK_COLUMNS if name in present)


def _changed_files_from_patch(patch_path_raw: Any, task_dir: Path | None) -> list[str]:
    """File paths touched by ``patch.diff`` without spawning git; read once and cached with ``_task_record``."""
    candidates: list[Path] = []
    if isinstance(patch_path_raw, str) and patch_path_raw.strip():
        candidates.append(Path(patch_path_raw.strip()))
    if task_dir is not None:
        candidates.append(task_dir / "patch.diff")
    for path in candidates:
        if not path.is_file():
            continue
        try:
            with path.open("rb") as handle:
                text = handle.read(256 * 1024).decode("utf-8", errors="replace")
        except OSError:
            continue
        seen: list[str] = []
        for line in text.splitlines():
            if line.startswith("+++ b/"):
                rel = line[6:].strip()
                if rel and rel != "/dev/null" and rel not in seen:
                    seen.append(rel)
        return seen
    return []


def _task_record(task: Mapping[str, Any], run_dir: Path | None = None) -> dict[str, Any]:
    """One task as the pages print it: its status in this version's words, and a failure a person can read.

    With ``run_dir`` it is also named by what it is for (``runtime/plan.py``): its agent's own purpose, else
    the method's title, else its role.
    """
    started_at, finished_at = task.get("started_at"), task.get("finished_at")
    task_dir = (run_dir / "tasks" / str(task["task_id"])) if run_dir is not None else None
    delivs = safe_json_loads(task.get("deliverables_json"), [])
    deliverables = deliverables_of_task(task_dir, delivs) if task_dir is not None else []
    changed_files = _changed_files_from_patch(task.get("patch_path"), task_dir)
    head_commit = str(task["head_commit"]) if task.get("head_commit") else None
    has_artifact = (
        bool(head_commit)
        or bool(changed_files)
        or any(d["exists"] for d in deliverables)
        or any(
            isinstance(x, str) and not x.lower().endswith(".json") for x in (delivs if isinstance(delivs, list) else ())
        )
    )
    title = task.get("title")
    plan = read_task_plan(run_dir, str(task["task_id"])) if run_dir is not None else ""
    record = {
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
        "head_commit": head_commit,
        "diff_stat": str(task.get("diff_stat") or ""),
        "changed_files": changed_files,
        "deliverables": deliverables,
        "meta": safe_json_loads(task.get("meta_json"), {}),
    }
    if str(task.get("kind")) == "script":
        # What an evaluation reported: the plain numbers of its output JSON. How far a running script is is
        # read from its log by ``build_run_payload``.
        output = safe_json_loads(task.get("output_json"), {})
        record["result"] = numeric_items(output) if record["status"] == "done" else []
        record["progress"] = None
    return record


# The records of a run's tasks by the row each was read from, for the last few runs read: a run's database
# changes many times a minute while nearly every task's row does not change at all
# (``docs/status/2026-12-23-node-page-work-order.md``, WP7)
_REMEMBERED_RUNS: int = 8
_task_records: dict[str, tuple[tuple[int, int, int], dict[tuple[Any, ...], dict[str, Any]]]] = {}


def _own_copy(record: Mapping[str, Any]) -> dict[str, Any]:
    """A record of the reading: what the reading sets on it (how far a running script is) is not kept. What
    it holds in lists and dicts no reading changes (``tests/test_web_perf.py`` holds the readings to it)."""
    return dict(record)


def _records_of(
    run_dir: Path, task_rows: Sequence[Mapping[str, Any]], plans_stamp: tuple[int, int, int] | None
) -> list[dict[str, Any]]:
    """``_task_record`` of every task, made again only where its row changed since it was made.

    ``plans_stamp`` is what the run's ``plan.md`` files are (``registry.run_stamp``): what a task is called
    comes from its plan, so a run whose plans changed has every record made again. Without a stamp nothing is
    kept from the reading before.
    """
    at = str(run_dir)
    kept = _task_records.get(at) if plans_stamp is not None else None
    rows = [tuple(row.values()) for row in task_rows]  # a row's values, in its columns' order
    if kept is None or kept[0] != plans_stamp:
        made = [_task_record(row, run_dir) for row in task_rows]
        if plans_stamp is None:
            return made
        _remember(at, plans_stamp, dict(zip(rows, made, strict=True)))
        return [_own_copy(record) for record in made]  # what is kept is never the reading's own
    known = kept[1]
    fresh: dict[tuple[Any, ...], dict[str, Any]] = {}
    out: list[dict[str, Any]] = []
    for row, task in zip(rows, task_rows, strict=True):
        record = known.get(row)
        if record is None:
            record = _task_record(task, run_dir)
        fresh[row] = record
        out.append(_own_copy(record))
    _remember(at, plans_stamp, fresh)
    return out


def _remember(at: str, plans_stamp: tuple[int, int, int], records: dict[tuple[Any, ...], dict[str, Any]]) -> None:
    if len(_task_records) >= _REMEMBERED_RUNS and at not in _task_records:
        _task_records.pop(next(iter(_task_records)))
    _task_records[at] = (plans_stamp, records)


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


def _running_progress(
    all_tasks: list[dict[str, Any]],
    task_rows: list[dict[str, Any]],
    run_dir: Path,
    patterns: OutputPatterns,
    job_logs_by_task: Mapping[str, str] | None = None,
) -> tuple[list[str], Callable[[Mapping[str, Any]], JobOutput], float | None]:
    """Say how far each running job (script or watched agent command) is, from its log read with the run's
    ``patterns``; come back as ``(the logs read, a reader of any task's log, when a running job last wrote)``."""
    rows_by_id = {str(t["task_id"]): t for t in task_rows}
    known_logs = job_logs_by_task or {}

    def output_of(record: Mapping[str, Any]) -> JobOutput:
        tid = str(record["task_id"])
        row = rows_by_id.get(tid)
        if row is None:
            return JobOutput("", None, {}, None)
        if tid in known_logs and not row.get("log_path"):
            declared = patterns.with_regexes(metrics_regex_of(row))
            return read_job_output(Path(known_logs[tid]), declared)
        return task_output(row, run_dir, patterns)

    watched: list[str] = []
    printed: list[float] = []
    for record in all_tasks:
        tid = str(record["task_id"])
        row = rows_by_id.get(tid) or {}
        has_log = bool(tid in known_logs or row.get("log_path"))
        record["has_job_log"] = has_log
        if record["status"] == "running" and (record["kind"] == "script" or has_log):
            output = output_of(record)
            record["progress"] = output.progress
            if output.at:
                printed.append(output.at)
            log_target = (
                Path(known_logs[tid]) if (tid in known_logs and not row.get("log_path")) else log_path_of(row, run_dir)
            )
            watched.append(str(log_target))
    return watched, output_of, max(printed, default=None)


def _attach_node_details(run_dir: Path, nodes: list[dict[str, Any]], watched_logs: list[str], over: bool) -> None:
    trials_dir = run_dir / "work" / "trials"
    have_trials = trials_dir.is_dir() and not trials_dir.is_symlink()
    if have_trials and not over:
        watched_logs.append(str(trials_dir))
    for node in nodes:
        node_id = str(node.get("id") or "")
        np_file = safe_node_panel_file(run_dir, node_id)
        node["has_node_panels"] = bool(np_file is not None and np_file.is_file())
        if have_trials:
            path = node_trial_file(run_dir, node_id)
            if path and (summary := trial_summary(path)):
                node["trials"] = summary
                if not over and node.get("state") == "running":
                    watched_logs.append(str(path))


def build_run_payload(
    run_dir: Path,
    *,
    project_name: str | None = None,
    project_id: str | None = None,
    chart_width: int | None = None,
    chart_half_width: int | None = None,
    job_logs: list[str] | None = None,
    plans_stamp: tuple[int, int, int] | None = None,
) -> dict[str, Any]:
    """Read ``grove.db` (`mode=ro`) and ``views.json`` into the complete 5-tab UI payload.

    ``chart_width`` and ``chart_half_width`` are the widths of the content column and of one half of it, inside a
    card, in layout units: a drawing is laid out for that width and shown unscaled, so its text keeps its size
    whatever the window (the page sends the widths it has). The logs of the running jobs are appended to
    ``job_logs``: they change while nothing else does, and what they say is in the payload.
    ``plans_stamp`` (what the run's ``plan.md`` files are, ``registry.run_stamp``) lets the record of a task
    whose row did not change be the one made before (``_records_of``).
    """
    db_path = run_dir / "grove.db"
    conn = open_db_readonly(db_path)
    try:
        run = _read_run_row(conn, db_path)
        run_id = str(run["run_id"])
        columns = _task_columns(conn)
        task_sql = f"SELECT {', '.join(columns)} FROM tasks WHERE run_id = ? ORDER BY created_at ASC, task_id ASC"
        task_rows = [dict(r) for r in conn.execute(task_sql, (run_id,)).fetchall()]
        event_sql = "SELECT * FROM events WHERE run_id = ? ORDER BY seq DESC"
        event_rows = [dict(r) for r in conn.execute(event_sql, (run_id,)).fetchall()]
        job_logs_by_task: dict[str, str] = {}
        with contextlib.suppress(sqlite3.OperationalError):
            for jrow in conn.execute(
                "SELECT task_id, log_path FROM jobs WHERE run_id = ? ORDER BY started_at ASC", (run_id,)
            ):
                if jrow["task_id"] and jrow["log_path"]:
                    job_logs_by_task[str(jrow["task_id"])] = str(jrow["log_path"])
    finally:
        conn.close()

    config = mapping(safe_json_loads(run.get("config_json"), {}))
    status = str(run.get("status") or "running")
    proj_dir = _project_dir_of(run, run_dir)
    all_tasks = _records_of(run_dir, task_rows, plans_stamp)
    # What the jobs of this run print as progress and as readings, as the run declared it (work order WP15)
    patterns = patterns_of_run(run_dir, proj_dir, run=run, config=config)
    watched_logs, output_of, newest_output = _running_progress(
        all_tasks, task_rows, run_dir, patterns, job_logs_by_task
    )
    counts = count_tasks(task_status(t) for t in task_rows)
    last_activity = _last_activity(run, newest_output, *(t.get("finished_at") for t in all_tasks))
    engine, status_sentence = _engine_and_sentence(run_dir, status, _status_sentence_of(run, counts), last_activity)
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
    nodes: list[dict[str, Any]] = []
    # A run that is over has nothing at work: what the method last drew as running is shown as unfinished
    run_is_over = status in TERMINAL_RUN_STATUSES
    if placed.process is not None:
        # The run's tasks by what a node's ``ref`` names: each node's tasks are found without looking at
        # every task of the run
        lookup = TaskLookup(all_tasks)
        name_nodes_after_their_plans(placed.process, run_dir, all_tasks, lookup=lookup)
        # What each node did, is doing and measured, read from its tasks and what they printed
        nodes = enrich_nodes(
            placed.process,
            all_tasks,
            baseline,
            tail_of=output_of,
            lookup=lookup,
            over=run_is_over,
            run_id=run_id,
        )
        _attach_node_details(run_dir, nodes, watched_logs, run_is_over)

    if nodes:
        panels = [
            enrich_table_panel(p, nodes) if isinstance(p, Mapping) and p.get("type") == PanelType.TABLE else p
            for p in panels
        ]

    # What the base layer draws from what the nodes measured comes before the method's own charts (§4.9)
    best = home_best(pinned, baseline)
    trend, placed, panels = _finalize_panels_and_place(
        nodes,
        panels,
        best_metric=(best or {}).get("metric"),
        baseline=baseline,
        full_units=full_units,
        half_units=half_units,
    )
    overview_split = _build_overview_split(panels, half_units)
    process_canvas, process_strip = canvas_of_run(
        placed,
        all_tasks,
        width=max(CANVAS_MIN_UNITS, full_units - CANVAS_SIDE_UNITS),
        status=status,
        status_sentence=status_sentence,
    )

    done_tasks, active_tasks, failed_tasks = _tasks_by_outcome(all_tasks)
    events, unread_notes = _read_events(event_rows)
    progress = home_progress(pinned, nodes_with_result=sum(1 for node in nodes if node.get("metrics")))
    newest_event = str(event_rows[0]["kind"]) if event_rows else ""
    goal = _goal_of(config, proj_dir)
    if job_logs is not None:
        job_logs.extend(watched_logs)
    return {
        "project_id": project_id or _project_id_of(proj_dir),
        "project_name": project_name or proj_dir.name,
        "project_dir": str(proj_dir),
        "run_id": run_id,
        "method_name": run["method_name"],
        "status": status,
        "status_sentence": status_sentence,
        "engine": engine,
        "last_activity": last_activity,
        "headline": run.get("headline") or "",
        "goal": goal,
        "goal_short": goal_short(goal),
        "docs": run_documents(config, proj_dir),
        "nodes": nodes,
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
        "progress": progress,
        "progress_text": progress["text"] if progress else NO_PROGRESS,
        "best": best,
        "best_text": best["number"] if best and best["value"] is not None else "",
        "trend": trend,
        "spark": _trend_spark(trend) or _spark_of(panels),
        "pinned_stats": pinned,
        "pinned_stats_html": render_stats({"items": pinned}, span=2) if pinned else "",
        "overview_markdown": placed.prose,
        "overview_split": overview_split,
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
    "run_config",
]
