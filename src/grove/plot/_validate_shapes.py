"""What each kind of panel's data must look like at the least, per ``docs/web/panel-contract.md`` §7.

One check per panel kind; ``SHAPE_CHECKS`` maps a panel type to its check. A check returns the ``(field,
reason)`` of the first fault it finds, or ``None`` when the panel's shape is acceptable.
"""

from __future__ import annotations

import math
from collections.abc import Callable, Mapping, Sequence
from typing import Any, Final

from grove.plot._validate_comparative import COMPARATIVE_SHAPE_CHECKS
from grove.spec import (
    VALID_AXIS_DIRECTIONS,
    VALID_NODE_STATES,
    VALID_STEP_EDGE_KINDS,
    PanelType,
)


def _is_finite_number(value: Any) -> bool:
    return not isinstance(value, bool) and isinstance(value, (int, float)) and math.isfinite(float(value))


def _is_seq(value: Any) -> bool:
    return isinstance(value, Sequence) and not isinstance(value, (str, bytes, bytearray))


def _progress_axes_error(data: Mapping[str, Any]) -> tuple[str, str] | None:
    """Both axes configured, the y direction named, and a tail, when given, a rising pair of finite numbers."""
    x = data.get("x")
    if x is None or not isinstance(x, (str, Mapping)):
        return ("data.x", "progress requires axis configuration 'x' (mapping or string)")
    y = data.get("y")
    if not isinstance(y, Mapping):
        return ("data.y", "progress requires axis configuration mapping 'y' with 'direction'")
    if y.get("direction") not in VALID_AXIS_DIRECTIONS:
        return ("data.y.direction", f"y.direction must be one of {VALID_AXIS_DIRECTIONS}")
    if y.get("tail") is not None:
        tail = y["tail"]
        if (
            not _is_seq(tail)
            or len(tail) != 2
            or not _is_finite_number(tail[0])
            or not _is_finite_number(tail[1])
            or float(tail[1]) <= float(tail[0])
        ):
            return ("data.y.tail", "y.tail must be [cut_value, upper_bound] with upper_bound > cut_value")
    return None


def _series_nodes_error(idx: int, s: Mapping[str, Any], pt_count: int) -> tuple[str, str] | None:
    nodes = s.get("nodes")
    if nodes is None:
        return None
    if not _is_seq(nodes) or len(nodes) != pt_count:
        return (f"data.series[{idx}].nodes", "series.nodes must match the length of points")
    if any(n is not None and not isinstance(n, str) for n in nodes):
        return (f"data.series[{idx}].nodes", "Each series node id must be a string or null")
    return None


def _progress_series_error(data: Mapping[str, Any]) -> tuple[str, str] | None:
    """At least one series, each with [x, y] or [x, y, node] points and optional parallel ``nodes``."""
    series = data.get("series")
    if not _is_seq(series) or len(series) == 0:
        return ("data.series", "progress requires at least one series")
    for idx, s in enumerate(series):
        if not isinstance(s, Mapping):
            return (f"data.series[{idx}]", "Each series must be a mapping")
        pts = s.get("points")
        if not _is_seq(pts):
            return (f"data.series[{idx}].points", "Each series must provide a 'points' array")
        for p_idx, pt in enumerate(pts):
            if not _is_seq(pt) or len(pt) not in (2, 3) or not _is_finite_number(pt[0]) or not _is_finite_number(pt[1]):
                return (
                    f"data.series[{idx}].points[{p_idx}]",
                    "Each series point must be [x, y] or [x, y, node] with finite numbers",
                )
            if len(pt) == 3 and pt[2] is not None and not isinstance(pt[2], str):
                return (f"data.series[{idx}].points[{p_idx}][2]", "Point node id must be a string or null")
        n_err = _series_nodes_error(idx, s, len(pts))
        if n_err is not None:
            return n_err
        if s.get("draw") is not None and s["draw"] not in ("step", "line"):
            return (f"data.series[{idx}].draw", "series.draw must be 'step' or 'line'")
    return None


def _progress_attempts_error(data: Mapping[str, Any]) -> tuple[str, str] | None:
    """Each attempt starts with a finite x, a finite y or null, and an optional node id."""
    attempts = data.get("attempts")
    if attempts is not None:
        if not _is_seq(attempts):
            return ("data.attempts", "attempts must be an array of [x, y | null] pairs")
        for a_idx, att in enumerate(attempts):
            if not _is_seq(att) or len(att) < 2 or not _is_finite_number(att[0]):
                return (f"data.attempts[{a_idx}]", "Each attempt must start with [x, y | null]")
            if att[1] is not None and not _is_finite_number(att[1]):
                return (f"data.attempts[{a_idx}]", "Attempt y value must be a finite number or null")
            if len(att) >= 3 and att[2] is not None and not isinstance(att[2], str):
                return (f"data.attempts[{a_idx}][2]", "Attempt node id must be a string or null")
    attempt_nodes = data.get("attempt_nodes")
    if attempt_nodes is not None and (
        not _is_seq(attempt_nodes) or any(n is not None and not isinstance(n, str) for n in attempt_nodes)
    ):
        return ("data.attempt_nodes", "attempt_nodes must be an array of strings or null")
    milestones = data.get("milestones")
    if milestones is not None:
        if not _is_seq(milestones):
            return ("data.milestones", "milestones must be an array of {x, y, ...} mappings")
        for m_idx, ms in enumerate(milestones):
            if not isinstance(ms, Mapping) or not _is_finite_number(ms.get("x")) or not _is_finite_number(ms.get("y")):
                return (f"data.milestones[{m_idx}]", "Each milestone requires finite numeric 'x' and 'y'")
    return None


def _progress_refs_error(data: Mapping[str, Any]) -> tuple[str, str] | None:
    """Each reference line carries a finite numeric value."""
    refs = data.get("refs")
    if refs is not None:
        if not _is_seq(refs):
            return ("data.refs", "refs must be an array of {value, label} mappings")
        for r_idx, ref in enumerate(refs):
            if not isinstance(ref, Mapping) or not _is_finite_number(ref.get("value")):
                return (f"data.refs[{r_idx}]", "Each ref requires finite numeric 'value'")
    return None


def _progress_bands_error(data: Mapping[str, Any]) -> tuple[str, str] | None:
    """Each band spans from a finite number to a finite number."""
    bands = data.get("bands")
    if bands is not None:
        if not _is_seq(bands):
            return ("data.bands", "bands must be an array of {from, to} mappings")
        for b_idx, b in enumerate(bands):
            if not isinstance(b, Mapping) or not _is_finite_number(b.get("from")) or not _is_finite_number(b.get("to")):
                return (f"data.bands[{b_idx}]", "Each band requires finite numeric 'from' and 'to'")
    return None


def _progress_marks_error(data: Mapping[str, Any]) -> tuple[str, str] | None:
    """Each mark sits at a finite x and y."""
    marks = data.get("marks")
    if marks is not None:
        if not _is_seq(marks):
            return ("data.marks", "marks must be an array of {x, y, label} mappings")
        for m_idx, mk in enumerate(marks):
            if not isinstance(mk, Mapping) or not _is_finite_number(mk.get("x")) or not _is_finite_number(mk.get("y")):
                return (f"data.marks[{m_idx}]", "Each mark requires finite numeric 'x' and 'y'")
    return None


def _progress_stalls_error(data: Mapping[str, Any]) -> tuple[str, str] | None:
    """Each stall spans a finite from, to and at."""
    stalls = data.get("stalls")
    if stalls is not None:
        if not _is_seq(stalls):
            return ("data.stalls", "stalls must be an array of {from, to, at} mappings")
        for s_idx, st in enumerate(stalls):
            if (
                not isinstance(st, Mapping)
                or not _is_finite_number(st.get("from"))
                or not _is_finite_number(st.get("to"))
                or not _is_finite_number(st.get("at"))
            ):
                return (f"data.stalls[{s_idx}]", "Each stall requires finite numeric 'from', 'to', and 'at'")
    return None


def _check_progress(data: Mapping[str, Any]) -> tuple[str, str] | None:
    """A progress panel: two axes, at least one series of [x, y] points, and well-formed overlays."""
    checks = (
        _progress_axes_error,
        _progress_series_error,
        _progress_attempts_error,
        _progress_refs_error,
        _progress_bands_error,
        _progress_marks_error,
        _progress_stalls_error,
    )
    for check in checks:
        err = check(data)
        if err is not None:
            return err
    return None


def _check_scatter(data: Mapping[str, Any]) -> tuple[str, str] | None:
    """A scatter panel: directed axes, a non-empty points array of mappings with finite x and y, and a well
    formed baseline and constraint when given."""
    for axis_name in ("x", "y"):
        ax = data.get(axis_name)
        if not isinstance(ax, Mapping) or ax.get("direction") not in VALID_AXIS_DIRECTIONS:
            return (
                f"data.{axis_name}.direction",
                f"scatter requires {axis_name}.direction in {VALID_AXIS_DIRECTIONS}",
            )
    points = data.get("points")
    if not _is_seq(points) or len(points) == 0:
        return ("data.points", "scatter requires a non-empty 'points' array")
    for idx, pt in enumerate(points):
        if not isinstance(pt, Mapping):
            return (f"data.points[{idx}]", "Each scatter point must be a mapping")
        if not _is_finite_number(pt.get("x")) or not _is_finite_number(pt.get("y")):
            return (f"data.points[{idx}]", "Each scatter point requires finite numeric 'x' and 'y'")

    baseline = data.get("baseline")
    if baseline is not None and (
        not isinstance(baseline, Mapping)
        or not _is_finite_number(baseline.get("x"))
        or not _is_finite_number(baseline.get("y"))
    ):
        return ("data.baseline", "scatter baseline requires finite numeric 'x' and 'y'")

    constraint = data.get("constraint")
    if constraint is not None and (
        not isinstance(constraint, Mapping) or not _is_finite_number(constraint.get("value"))
    ):
        return ("data.constraint", "scatter constraint requires finite numeric 'value'")
    return None


def _check_bars(data: Mapping[str, Any]) -> tuple[str, str] | None:
    """A bars panel: a direction (its own, or an axis's), rows of a string label and a finite value, and a finite
    baseline when one is given."""
    direction = data.get("direction")
    if direction is None and isinstance(data.get("x"), Mapping):
        direction = data["x"].get("direction")
    if direction is None and isinstance(data.get("y"), Mapping):
        direction = data["y"].get("direction")
    if direction not in VALID_AXIS_DIRECTIONS:
        return ("data.direction", f"bars requires direction in {VALID_AXIS_DIRECTIONS}")

    rows = data.get("rows")
    if not _is_seq(rows) or len(rows) == 0:
        return ("data.rows", "bars requires a non-empty 'rows' array")
    for idx, row in enumerate(rows):
        if not isinstance(row, Mapping):
            return (f"data.rows[{idx}]", "Each bars row must be a mapping")
        if not isinstance(row.get("label"), str) or not _is_finite_number(row.get("value")):
            return (f"data.rows[{idx}]", "Each bars row requires string 'label' and finite numeric 'value'")
    if data.get("baseline") is not None and not _is_finite_number(data.get("baseline")):
        return ("data.baseline", "bars baseline must be a finite number")
    return None


def _stats_extras_error(item: Mapping[str, Any], idx: int) -> tuple[str, str] | None:
    """The flags a stats item may carry beside its value (``pin``, ``progress``, ``best``) and, for one that is
    the run's progress, how much of it is planned (``total``)."""
    for flag in ("pin", "progress", "best"):
        if flag in item and item[flag] is not None and not isinstance(item[flag], bool):
            return (f"data.items[{idx}].{flag}", f"stats item {flag!r} must be a boolean")
    total = item.get("total")
    if total is not None and (isinstance(total, bool) or not _is_finite_number(total)):
        return (f"data.items[{idx}].total", "stats item 'total' must be a finite number")
    return None


def _check_stats(data: Mapping[str, Any]) -> tuple[str, str] | None:
    """A stats panel: items with fresh non-empty ids, a string or finite number value, a boolean pin, and the
    name of the metric an item is a reading of when it says so. An item that says it is the run's progress
    (``progress``) may say how much is planned (``total``, a number); one that says it is the best says so
    (``best``)."""
    items = data.get("items")
    if not _is_seq(items) or len(items) == 0:
        return ("data.items", "stats requires a non-empty 'items' array")
    seen_item_ids: set[str] = set()
    for idx, item in enumerate(items):
        if not isinstance(item, Mapping):
            return (f"data.items[{idx}]", "Each stats item must be a mapping")
        iid = item.get("id")
        if not isinstance(iid, str) or not iid.strip():
            return (f"data.items[{idx}].id", "Each stats item requires a non-empty string 'id'")
        if iid in seen_item_ids:
            return (f"data.items[{idx}].id", f"Duplicate stats item id {iid!r}")
        seen_item_ids.add(iid)
        val = item.get("value")
        if isinstance(val, bool) or not (isinstance(val, str) or _is_finite_number(val)):
            return (f"data.items[{idx}].value", "stats item 'value' must be a string or finite number")
        extras = _stats_extras_error(item, idx)
        if extras is not None:
            return extras
        metric = item.get("metric")
        if metric is not None and (not isinstance(metric, str) or not metric.strip()):
            return (f"data.items[{idx}].metric", "stats item 'metric' must be the name of a metric")
    return None


def _check_table(data: Mapping[str, Any]) -> tuple[str, str] | None:
    """A table panel: string columns, rows of as many scalar cells as there are columns, and sections at row
    indices."""
    cols = data.get("columns")
    if not _is_seq(cols) or len(cols) == 0 or not all(isinstance(c, str) for c in cols):
        return ("data.columns", "table requires 'columns' as a non-empty array of strings")
    rows = data.get("rows")
    if not _is_seq(rows):
        return ("data.rows", "table requires 'rows' as an array of row arrays")
    col_count = len(cols)
    for r_idx, row in enumerate(rows):
        if not _is_seq(row):
            return (f"data.rows[{r_idx}]", "Each table row must be an array of scalar cells")
        if len(row) != col_count:
            return (
                f"data.rows[{r_idx}]",
                f"Row {r_idx} has {len(row)} cells, expected {col_count} matching columns",
            )
        for c_idx, cell in enumerate(row):
            if cell is not None and not isinstance(cell, (bool, int, float, str)):
                return (
                    f"data.rows[{r_idx}][{c_idx}]",
                    "Table cells must be scalars (null, bool, number, or string); objects are forbidden",
                )
    sections = data.get("sections")
    if sections is not None:
        if not _is_seq(sections):
            return ("data.sections", "table 'sections' must be an array of {at, label} mappings")
        for s_idx, sec in enumerate(sections):
            if (
                not isinstance(sec, Mapping)
                or isinstance(sec.get("at"), bool)
                or not isinstance(sec.get("at"), int)
                or sec["at"] < 0
                or not isinstance(sec.get("label"), str)
            ):
                return (
                    f"data.sections[{s_idx}]",
                    "Each section requires non-negative integer 'at' and string 'label'",
                )
    return None


def _check_markdown(data: Mapping[str, Any]) -> tuple[str, str] | None:
    """A markdown panel: the text to render, as a string."""
    if not isinstance(data.get("text"), str):
        return ("data.text", "markdown requires string 'text'")
    return None


def _check_stems(data: Mapping[str, Any]) -> tuple[str, str] | None:
    """A stems panel: rows with a finite `to`, and a finite `from` when one is given."""
    rows = data.get("rows")
    if not _is_seq(rows):
        return ("data.rows", "stems requires 'rows' array")
    for idx, row in enumerate(rows):
        if not isinstance(row, Mapping):
            return (f"data.rows[{idx}]", "Each stems row must be a mapping")
        if not _is_finite_number(row.get("to")):
            return (f"data.rows[{idx}].to", "Each stems row requires finite numeric 'to'")
        if row.get("from") is not None and not _is_finite_number(row.get("from")):
            return (f"data.rows[{idx}].from", "stems row 'from' must be a finite number or null")
    return None


def _check_lineage(data: Mapping[str, Any]) -> tuple[str, str] | None:
    """A lineage panel: nodes with fresh non-empty ids, known states, and a quality within [0, 1]."""
    nodes = data.get("nodes")
    if not _is_seq(nodes):
        return ("data.nodes", "lineage requires 'nodes' array")
    seen_node_ids: set[str] = set()
    for idx, node in enumerate(nodes):
        if not isinstance(node, Mapping):
            return (f"data.nodes[{idx}]", "Each lineage node must be a mapping")
        nid = node.get("id")
        if not isinstance(nid, str) or not nid.strip():
            return (f"data.nodes[{idx}].id", "Each lineage node requires a non-empty string 'id'")
        if nid in seen_node_ids:
            return (f"data.nodes[{idx}].id", f"Duplicate lineage node id {nid!r}")
        seen_node_ids.add(nid)

        state = node.get("state")
        if state not in VALID_NODE_STATES:
            return (
                f"data.nodes[{idx}].state",
                f"lineage node state must be one of {VALID_NODE_STATES}, got {state!r}",
            )

        quality = node.get("quality")
        if quality is not None and (not _is_finite_number(quality) or not (0.0 <= float(quality) <= 1.0)):
            return (
                f"data.nodes[{idx}].quality",
                f"lineage node quality must be null or within [0, 1], got {quality!r}",
            )
        err = _facts_error(node, f"data.nodes[{idx}]")
        if err is not None:
            return err
    return None


_METRIC_DIRECTIONS: Final[tuple[str, ...]] = ("min", "max")


def _metric_error(metric: Any, spot: str) -> tuple[str, str] | None:
    """One metric of a node or a step: a mapping with a name and a finite value, and its direction, baseline,
    target, decimals and unit well formed where given."""
    if not isinstance(metric, Mapping):
        return (spot, "Each metric must be a mapping")
    if not isinstance(metric.get("id"), str) or not metric["id"].strip():
        return (f"{spot}.id", "Each metric requires a non-empty string 'id'")
    if not _is_finite_number(metric.get("value")):
        return (f"{spot}.value", "Each metric requires a finite numeric 'value'")
    if metric.get("direction") is not None and metric["direction"] not in _METRIC_DIRECTIONS:
        return (f"{spot}.direction", f"metric direction must be one of {_METRIC_DIRECTIONS}")
    for key in ("baseline", "target"):
        if metric.get(key) is not None and not _is_finite_number(metric[key]):
            return (f"{spot}.{key}", f"metric '{key}' must be a finite number or null")
    decimals = metric.get("decimals")
    if decimals is not None and (isinstance(decimals, bool) or not isinstance(decimals, int) or decimals < 0):
        return (f"{spot}.decimals", "metric 'decimals' must be a non-negative integer or null")
    unit = metric.get("unit")
    if unit is not None and (not isinstance(unit, str) or not unit.strip()):
        return (f"{spot}.unit", "metric 'unit' must be a non-empty string or null")
    return None


def _metrics_error(metrics: Any, where: str) -> tuple[str, str] | None:
    """A node's or a step's metrics: an array of well-formed metrics."""
    if not _is_seq(metrics):
        return (f"{where}.metrics", "metrics must be an array of {id, value, direction} mappings")
    for idx, metric in enumerate(metrics):
        err = _metric_error(metric, f"{where}.metrics[{idx}]")
        if err is not None:
            return err
    return None


def _stage_error(stage: Any, where: str) -> tuple[str, str] | None:
    """``{label, index, total}``: where a node is in its procedure, ``index`` counted from one."""
    if (
        not isinstance(stage, Mapping)
        or not isinstance(stage.get("label"), str)
        or not stage["label"].strip()
        or isinstance(stage.get("index"), bool)
        or not isinstance(stage.get("index"), int)
        or isinstance(stage.get("total"), bool)
        or not isinstance(stage.get("total"), int)
        or stage["index"] < 1
        or stage["total"] < stage["index"]
    ):
        return (f"{where}.stage", "stage must be {label, index, total} with a string label and 1 <= index <= total")
    return None


def _facts_error(entry: Mapping[str, Any], where: str) -> tuple[str, str] | None:
    """What a node of a tree or a step of a procedure may say about itself: its ``metrics``, its ``stage`` and its
    ``activity``, each checked only where it is given."""
    for key, check in (("metrics", _metrics_error), ("stage", _stage_error)):
        if entry.get(key) is not None:
            err = check(entry[key], where)
            if err is not None:
                return err
    if entry.get("activity") is not None and not isinstance(entry["activity"], str):
        return (f"{where}.activity", "activity must be a string")
    return None


def _check_step_entries(steps: Sequence[Any]) -> tuple[tuple[str, str] | None, set[str]]:
    """Each step entry: a mapping with a fresh non-empty string id, a known status, an optional string title.

    The ids seen so far come back, for checking where the steps' exits point.
    """
    seen_ids: set[str] = set()
    for idx, st in enumerate(steps):
        if not isinstance(st, Mapping):
            return (f"data.steps[{idx}]", "Each step entry must be a mapping"), seen_ids
        sid = st.get("id")
        if not isinstance(sid, str) or not sid.strip():
            return (f"data.steps[{idx}].id", "Each step requires a non-empty string 'id'"), seen_ids
        if sid in seen_ids:
            return (f"data.steps[{idx}].id", f"Duplicate step id {sid!r}"), seen_ids
        seen_ids.add(sid)

        status = st.get("status")
        if status not in VALID_NODE_STATES:
            return (
                f"data.steps[{idx}].status",
                f"step status must be one of {VALID_NODE_STATES}, got {status!r}",
            ), seen_ids
        if "title" in st and st["title"] is not None and not isinstance(st["title"], str):
            return (f"data.steps[{idx}].title", "step 'title' must be a string"), seen_ids
        err = _facts_error(st, f"data.steps[{idx}]")
        if err is not None:
            return err, seen_ids
    return None, seen_ids


def _check_step_edges(steps: Sequence[Any], seen_ids: set[str]) -> tuple[str, str] | None:
    """Where each step's ``next`` points: an existing step's id, or exit edges with known targets and kinds."""
    for idx, st in enumerate(steps):
        nxt = st.get("next")
        if nxt is None:
            continue
        if isinstance(nxt, str):
            if nxt not in seen_ids:
                return (f"data.steps[{idx}].next", f"step next target {nxt!r} does not exist in steps")
        elif _is_seq(nxt):
            for e_idx, edge in enumerate(nxt):
                if not isinstance(edge, Mapping):
                    return (f"data.steps[{idx}].next[{e_idx}]", "Each step exit edge must be a mapping")
                target = edge.get("to")
                kind = edge.get("kind")
                if not isinstance(target, str) or target not in seen_ids:
                    return (
                        f"data.steps[{idx}].next[{e_idx}].to",
                        f"step exit target {target!r} does not exist in steps",
                    )
                if kind not in VALID_STEP_EDGE_KINDS:
                    return (
                        f"data.steps[{idx}].next[{e_idx}].kind",
                        f"step exit kind must be one of {VALID_STEP_EDGE_KINDS}, got {kind!r}",
                    )
        else:
            return (f"data.steps[{idx}].next", "step 'next' must be a step id string or list of exit mappings")
    return None


def _check_steps(data: Mapping[str, Any]) -> tuple[str, str] | None:
    """A steps panel: well-formed step entries, and exits that point at steps that exist."""
    steps = data.get("steps")
    if not _is_seq(steps) or len(steps) == 0:
        return ("data.steps", "steps requires a non-empty 'steps' array")
    err, seen_ids = _check_step_entries(steps)
    if err is not None:
        return err
    return _check_step_edges(steps, seen_ids)


def _check_graph(data: Mapping[str, Any]) -> tuple[str, str] | None:
    """Delegate composable ``graph`` shape checks to ``_validate_graph`` without a top-level cycle."""
    from grove.plot._validate_graph import check_graph

    return check_graph(data)


SHAPE_CHECKS: dict[str, Callable[[Mapping[str, Any]], tuple[str, str] | None]] = {
    PanelType.PROGRESS: _check_progress,
    PanelType.SCATTER: _check_scatter,
    PanelType.BARS: _check_bars,
    PanelType.STATS: _check_stats,
    PanelType.TABLE: _check_table,
    PanelType.MARKDOWN: _check_markdown,
    PanelType.STEMS: _check_stems,
    PanelType.LINEAGE: _check_lineage,
    PanelType.STEPS: _check_steps,
    PanelType.GRAPH: _check_graph,
    **COMPARATIVE_SHAPE_CHECKS,
}


__all__ = ["SHAPE_CHECKS"]
