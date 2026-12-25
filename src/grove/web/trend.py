"""The optimization trend of a run, drawn by the base layer from what its nodes measured
(``docs/status/2026-12-23-node-page-work-order.md`` §4.9, WP14).

Any method whose nodes carry ``metrics`` gets the same chart: the best reading so far of the primary metric, in
the order the results came out. Nothing here knows a method. The sparkline of the home table is the same data.
"""

from __future__ import annotations

import math
import re
from collections.abc import Mapping, Sequence
from typing import Any, Final, NamedTuple

from grove.spec import MAX_PANEL_POINTS, PanelType, convert_metric_value, split_metric_key
from grove.web.baseline import metric_reading
from grove.web.files import clip

TREND_PANEL_ID: Final[str] = "base-trend"

WAYS: Final[tuple[str, ...]] = ("min", "max")

# The unit a metric's name ends in, when it does (``latency_ms``)
_NAME_UNIT_RE: Final[re.Pattern[str]] = re.compile(r"(?:^|_)(?P<unit>[a-z%µ]+)$", re.IGNORECASE)

_UNIT_TEXT: Final[dict[str, str]] = {"usec": "µs"}

_MILESTONE_LABEL_CAP: Final[int] = 5
_MILESTONE_TEXT_LIMIT: Final[int] = 24
_STALL_MIN_STEPS: Final[int] = 6
_Y_TAIL_IQR_MULT: Final[float] = 8.0
_Y_TAIL_CUT_MULT: Final[float] = 3.0


def finite(value: Any) -> float | None:
    """``value`` as a finite number; ``None`` for anything else (``True`` is not a reading)."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    number = float(value)
    return number if math.isfinite(number) else None


def metrics_of(node: Mapping[str, Any]) -> list[dict[str, Any]]:
    """The metrics a node carries, as mappings, each with the unit it is read in: the one it says, else the one
    its name ends in (``latency_ms`` is in ``ms``)."""
    out: list[dict[str, Any]] = []
    for metric in node.get("metrics") or ():
        if not isinstance(metric, Mapping):
            continue
        entry = dict(metric)
        if not _unit_of(entry):
            entry["unit"] = split_metric_key(str(entry.get("id") or ""))[1]
        out.append(entry)
    return out


def base_name(name: Any) -> str:
    """A metric's name without the unit it ends in (``latency_ms`` is ``latency``)."""
    return split_metric_key(str(name or ""))[0]


def way_of(metric: Mapping[str, Any]) -> str | None:
    """``"min"`` or ``"max"`` where the metric says which way is better, else ``None``."""
    way = str(metric.get("direction") or "")
    return way if way in WAYS else None


def plain_label(metric: Mapping[str, Any]) -> str:
    """What a chart calls the metric: the method's own name for it where it is a plain one, else the name the
    node writes it by (a converted metric's label says what it was converted from)."""
    label = str(metric.get("label") or "").strip()
    plain = bool(label) and not re.search(r"[()（）]", label)
    return label if plain else str(metric.get("id") or "").strip()


def in_unit(value: float, unit: Any, wanted: Any) -> float | None:
    """``value`` reported in ``unit``, in ``wanted`` where both are units of one dimension; ``None`` when it is
    reported in a unit the trend is not in and cannot be converted (``wanted`` unset takes it as it is)."""
    source = str(unit or "").strip()
    target = str(wanted or "").strip()
    if not target or not source or source.lower() == target.lower():
        return value
    return convert_metric_value(value, source, target)


def shown_unit(unit: Any) -> str | None:
    """A unit as a page writes it (``usec`` is ``µs``)."""
    text = str(unit or "").strip()
    return _UNIT_TEXT.get(text.lower(), text) or None


def ends_in_unit(label: str, unit: Any) -> bool:
    """Whether the metric's name already carries the unit (``latency_ms`` in ``ms``)."""
    found = _NAME_UNIT_RE.search(label)
    return bool(found and unit and found.group("unit").lower() == str(unit).strip().lower())


def _unit_of(metric: Mapping[str, Any]) -> str | None:
    text = str(metric.get("unit") or "").strip()
    return text or None


class _Reading(NamedTuple):
    at: float | None  # when the result came out, if that is known
    value: float
    order: int  # the node's place in its panel
    node_id: str = ""
    label: str = ""
    brief: str = ""


def measured_of(nodes: Sequence[Mapping[str, Any]]) -> list[list[dict[str, Any]]]:
    """``metrics_of`` of every node, read once: the trend and the trade-off go through the nodes several
    times, and reading them again each time was a sixth of what reading a big run cost."""
    return [metrics_of(node) for node in nodes]


def pick_metric(
    nodes: Sequence[Mapping[str, Any]], best_metric: str | None, *, measured: Sequence | None = None
) -> dict[str, Any] | None:
    """The metric the trend is of: the first of the candidates that a node reads with a direction.

    The candidates are, in order: the metric of the best the method pinned, then the metrics the nodes carry
    (by node, then by their order on the node). ``source`` says which of the two it is. ``measured`` is
    ``measured_of(nodes)`` where the caller has read it.
    """
    rows = measured_of(nodes) if measured is None else measured
    order: list[str] = []
    source_of: dict[str, str] = {}

    def consider(name: Any, source: str) -> None:
        base = base_name(name)
        if base and base not in source_of:
            source_of[base] = source
            order.append(base)

    if best_metric:
        consider(best_metric, "best")
    for entries in rows:
        for metric in entries:
            consider(metric.get("id"), "metrics")
    named = [[(base_name(metric.get("id")), metric) for metric in entries] for entries in rows]
    for base in order:
        for entries in named:
            for name, metric in entries:
                if name == base and way_of(metric) and finite(metric.get("value")) is not None:
                    return {
                        "metric": base,
                        "label": plain_label(metric) or base,
                        "direction": str(metric["direction"]),
                        "unit": _unit_of(metric),
                        "source": source_of[base],
                    }
    return None


def _readings(
    nodes: Sequence[Mapping[str, Any]], metric: Mapping[str, Any], *, measured: Sequence | None = None
) -> list[_Reading]:
    """Each node's reading of ``metric``, in the unit the trend is in, in the order the results came out. A
    node whose result time is not known comes first, in its panel's order: a node that reads without an
    evaluation task of its own is a starting point, measured before the candidates were."""
    found: list[_Reading] = []
    pairs = zip(nodes, measured, strict=True) if measured is not None else ((node, metrics_of(node)) for node in nodes)
    for order, (node, entries) in enumerate(pairs):
        for entry in entries:
            if base_name(entry.get("id")) != metric["metric"]:
                continue
            value = finite(entry.get("value"))
            if value is None or way_of(entry) != metric["direction"]:
                continue
            value = in_unit(value, entry.get("unit"), metric.get("unit"))
            if value is not None:
                nid = str(node.get("id") or "")
                lbl = str(node.get("name") or node.get("label") or nid).strip()
                brief = str(node.get("brief") or "").strip()
                found.append(_Reading(finite(node.get("evaluated_at")), value, order, nid, lbl, brief))
            break
    return sorted(found, key=lambda r: (r.at is not None, r.at if r.at is not None else 0.0, r.order))


def _percentile(sorted_vals: Sequence[float], q: float) -> float:
    if len(sorted_vals) == 1:
        return sorted_vals[0]
    pos = max(0.0, min(1.0, q)) * (len(sorted_vals) - 1)
    lo = math.floor(pos)
    hi = min(len(sorted_vals) - 1, lo + 1)
    frac = pos - lo
    return sorted_vals[lo] * (1.0 - frac) + sorted_vals[hi] * frac


def _compute_y_tail(values: Sequence[float], direction: str) -> list[float] | None:
    """Compute an automatic ``[cut, upper]`` broken-axis range for ``min`` curves with an extreme upper tail."""
    if direction != "min" or len(values) < 4:
        return None
    sv = sorted(float(v) for v in values)
    q1 = _percentile(sv, 0.25)
    q3 = _percentile(sv, 0.75)
    iqr = q3 - q1
    upper = sv[-1]
    if iqr <= 0.0 or (upper - q3) <= _Y_TAIL_IQR_MULT * iqr:
        return None
    cut = q3 + _Y_TAIL_CUT_MULT * iqr
    if cut >= upper:
        return None
    return [round(cut, 6), round(upper, 6)]


def _compact_milestone_label(reading: _Reading) -> str:
    raw = reading.label or reading.brief or reading.node_id
    return clip(raw.strip(), _MILESTONE_TEXT_LIMIT) if raw else ""


def _build_milestones(
    readings: Sequence[_Reading],
    points: Sequence[Sequence[float]],
    direction: str,
) -> list[dict[str, Any]]:
    """Collect best-so-far improvement jumps; trim labels to top-5 by gain plus the latest jump."""
    lower_is_better = direction == "min"
    raw: list[tuple[float, dict[str, Any]]] = []
    best: float | None = None
    for idx, (reading, pt) in enumerate(zip(readings, points, strict=True)):
        val = reading.value
        improved = best is not None and ((val < best) if lower_is_better else (val > best))
        if best is None:
            best = val
            continue
        if not improved:
            continue
        gain = abs(val - best)
        diff = val - best
        delta_str = f"{diff:+.4g}" if abs(diff) >= 1e-4 else f"{diff:+.2e}"
        best = val
        raw.append(
            (
                gain,
                {
                    "x": float(pt[0]),
                    "y": float(val),
                    "node": reading.node_id,
                    "label": _compact_milestone_label(reading),
                    "delta_text": delta_str,
                    "gain": round(gain, 6),
                    "_idx": idx,
                },
            )
        )
    if len(raw) > _MILESTONE_LABEL_CAP:
        ranked = sorted(range(len(raw)), key=lambda i: (-raw[i][0], i))
        keep_labels = set(ranked[:_MILESTONE_LABEL_CAP]) | {len(raw) - 1}
        for i, (_g, ms) in enumerate(raw):
            if i not in keep_labels:
                ms["label"] = ""
    out: list[dict[str, Any]] = []
    for _g, ms in raw:
        ms.pop("_idx", None)
        out.append(ms)
    return out


def _build_stalls(points: Sequence[Sequence[float]]) -> list[dict[str, Any]]:
    """Report plateau stretches where ``>= 6`` consecutive results failed to improve the running best."""
    if len(points) < _STALL_MIN_STEPS + 1:
        return []
    stalls: list[dict[str, Any]] = []
    run_start_x = float(points[0][0])
    run_val = float(points[0][1])
    run_start_idx = 0
    for idx in range(1, len(points)):
        px = float(points[idx][0])
        py = float(points[idx][1])
        if math.isclose(py, run_val, rel_tol=1e-12, abs_tol=1e-12):
            continue
        non_improving = idx - 1 - run_start_idx
        if non_improving >= _STALL_MIN_STEPS:
            stalls.append(
                {
                    "from": run_start_x,
                    "to": float(points[idx - 1][0]),
                    "at": run_val,
                    "label": f"平台期 {non_improving} 次",
                }
            )
        run_start_x = px
        run_val = py
        run_start_idx = idx
    tail_non_improving = len(points) - 1 - run_start_idx
    if tail_non_improving >= _STALL_MIN_STEPS:
        stalls.append(
            {
                "from": run_start_x,
                "to": float(points[-1][0]),
                "at": run_val,
                "label": f"平台期 {tail_non_improving} 次",
            }
        )
    return stalls


def build_trend(
    nodes: Sequence[Mapping[str, Any]],
    *,
    best_metric: str | None = None,
    baseline: Mapping[str, Any] | None = None,
    measured: Sequence[Sequence[Mapping[str, Any]]] | None = None,
) -> dict[str, Any] | None:
    """``{metric, label, direction, unit, points, baseline, source, nodes, attempt_nodes, milestones, y_tail, stalls}``:
    the best so far of the primary metric at every result, as ``[[1, best], [2, best], …]``; ``None`` where no node
    reads anything with a direction.

    ``baseline`` is the run's baseline for the metric, in the trend's unit, or ``None``. ``measured`` is
    ``measured_of(nodes)`` where the caller has read it.
    """
    measured = measured_of(nodes) if measured is None else measured
    metric = pick_metric(nodes, best_metric, measured=measured)
    if metric is None:
        return None
    readings = _readings(nodes, metric, measured=measured)
    if not readings:
        return None
    lower_is_better = metric["direction"] == "min"
    best = math.inf if lower_is_better else -math.inf
    best_node = ""
    points: list[list[float]] = []
    best_nodes: list[str] = []
    attempt_nodes: list[str] = []
    for index, reading in enumerate(readings, 1):
        improved = (reading.value < best) if lower_is_better else (reading.value > best)
        if not math.isfinite(best) or improved:
            best = reading.value
            best_node = reading.node_id
        points.append([float(index), best])
        best_nodes.append(best_node)
        attempt_nodes.append(reading.node_id)
    found = metric_reading(baseline, metric["metric"], metric["unit"]) if baseline is not None else None
    y_tail = _compute_y_tail([r.value for r in readings], metric["direction"])
    trend: dict[str, Any] = {
        "metric": metric["metric"],
        "label": metric["label"],
        "direction": metric["direction"],
        "points": points,
        "nodes": best_nodes,
        "attempt_nodes": attempt_nodes,
        "milestones": _build_milestones(readings, points, metric["direction"]),
        "y_tail": y_tail,
        "stalls": _build_stalls(points),
        "baseline": found.value if found is not None else None,
        "source": metric["source"],
    }
    if metric["unit"]:
        trend["unit"] = metric["unit"]
    return trend


def readings_of(
    nodes: Sequence[Mapping[str, Any]], trend: Mapping[str, Any], *, measured: Sequence | None = None
) -> list[float]:
    """The reading behind every point of ``trend``, in the points' order."""
    return [reading.value for reading in _readings(nodes, trend, measured=measured)]


def _keep(count: int, limit: int) -> list[int]:
    """The places of a curve of ``count`` points to keep: every n-th, the last one always, ``limit`` at most."""
    if count <= limit:
        return list(range(count))
    stride = -(-count // limit)
    kept = list(range(0, count, stride))
    if kept[-1] != count - 1:
        if len(kept) >= limit:
            kept.pop()
        kept.append(count - 1)
    return kept


def trend_title(trend: Mapping[str, Any]) -> str:
    """``历史最优 accuracy``; the unit too where the metric's name does not end in it."""
    label = str(trend.get("label") or trend["metric"])
    unit = shown_unit(trend.get("unit"))
    if unit and not ends_in_unit(label, unit):
        return f"历史最优 {label}（{unit}）"
    return f"历史最优 {label}"


def trend_panel(
    trend: Mapping[str, Any], *, readings: Sequence[float] | None = None, budget: int = MAX_PANEL_POINTS
) -> dict[str, Any]:
    """The trend as a progress panel: a step line of the best so far and, with ``readings``
    (``readings_of``), a hollow point for every result; the axes say which metric it is and which way is
    better. A chart takes ``budget`` points in all, so each of the two curves gets half of them."""
    points = [[float(point[0]), float(point[1])] for point in trend["points"]]
    per_curve = max(2, budget // 2) if readings and len(readings) == len(points) else budget
    kept = _keep(len(points), per_curve)
    thin = [points[index] for index in kept]
    name = str(trend.get("label") or trend["metric"])
    y: dict[str, Any] = {"label": name, "direction": trend["direction"], "metric": trend["metric"]}
    if trend.get("y_tail"):
        y["tail"] = list(trend["y_tail"])
    series: dict[str, Any] = {
        "id": "best",
        "name": "历史最优",
        "role": "primary",
        "draw": "step",
        "points": thin,
        "metric": trend["metric"],
    }
    raw_nodes = trend.get("nodes")
    if isinstance(raw_nodes, Sequence) and not isinstance(raw_nodes, (str, bytes)) and len(raw_nodes) == len(points):
        series["nodes"] = [str(raw_nodes[index]) for index in kept]
    if trend.get("unit"):
        y["unit"] = trend["unit"]
        series["unit"] = trend["unit"]
    data: dict[str, Any] = {"x": {"label": "第几个结果", "kind": "index"}, "y": y, "series": [series]}
    caption = "阶梯线是到每个结果为止最好的读数"
    if readings and len(readings) == len(points):
        data["attempts"] = [[points[index][0], float(readings[index])] for index in kept]
        raw_att_nodes = trend.get("attempt_nodes")
        if (
            isinstance(raw_att_nodes, Sequence)
            and not isinstance(raw_att_nodes, (str, bytes))
            and len(raw_att_nodes) == len(points)
        ):
            data["attempt_nodes"] = [str(raw_att_nodes[index]) for index in kept]
        caption = "空心圆是每个结果的读数，阶梯线是到那时为止最好的读数"
    if trend.get("milestones"):
        data["milestones"] = [dict(m) for m in trend["milestones"] if isinstance(m, Mapping)]
    if trend.get("stalls"):
        data["stalls"] = [dict(s) for s in trend["stalls"] if isinstance(s, Mapping)]
    if trend.get("baseline") is not None:
        caption += "；虚线是基线"
    return {
        "id": TREND_PANEL_ID,
        "type": PanelType.PROGRESS,
        "title": trend_title(trend),
        "overline": "基座 · 趋势",
        "span": 2,
        "caption": caption + "。",
        "data": data,
    }


__all__ = [
    "TREND_PANEL_ID",
    "WAYS",
    "base_name",
    "build_trend",
    "ends_in_unit",
    "finite",
    "in_unit",
    "metrics_of",
    "pick_metric",
    "plain_label",
    "readings_of",
    "shown_unit",
    "trend_panel",
    "trend_title",
    "way_of",
]
