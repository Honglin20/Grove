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

TREND_PANEL_ID: Final[str] = "base-trend"

WAYS: Final[tuple[str, ...]] = ("min", "max")

# The unit a metric's name ends in, when it does (``latency_ms``)
_NAME_UNIT_RE: Final[re.Pattern[str]] = re.compile(r"(?:^|_)(?P<unit>[a-z%µ]+)$", re.IGNORECASE)

_UNIT_TEXT: Final[dict[str, str]] = {"usec": "µs"}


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
                found.append(_Reading(finite(node.get("evaluated_at")), value, order))
            break
    return sorted(found, key=lambda r: (r.at is not None, r.at if r.at is not None else 0.0, r.order))


def build_trend(
    nodes: Sequence[Mapping[str, Any]],
    *,
    best_metric: str | None = None,
    baseline: Mapping[str, Any] | None = None,
    measured: Sequence[Sequence[Mapping[str, Any]]] | None = None,
) -> dict[str, Any] | None:
    """``{metric, label, direction, unit, points, baseline, source}``: the best so far of the primary metric at
    every result, as ``[[1, best], [2, best], …]``; ``None`` where no node reads anything with a direction.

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
    points: list[list[float]] = []
    for index, reading in enumerate(readings, 1):
        best = min(best, reading.value) if lower_is_better else max(best, reading.value)
        points.append([float(index), best])
    found = metric_reading(baseline, metric["metric"], metric["unit"]) if baseline is not None else None
    trend: dict[str, Any] = {
        "metric": metric["metric"],
        "label": metric["label"],
        "direction": metric["direction"],
        "points": points,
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
    series: dict[str, Any] = {
        "id": "best",
        "name": "历史最优",
        "role": "primary",
        "draw": "step",
        "points": thin,
        "metric": trend["metric"],
    }
    if trend.get("unit"):
        y["unit"] = trend["unit"]
        series["unit"] = trend["unit"]
    data: dict[str, Any] = {"x": {"label": "第几个结果", "kind": "index"}, "y": y, "series": [series]}
    caption = "阶梯线是到每个结果为止最好的读数"
    if readings and len(readings) == len(points):
        data["attempts"] = [[points[index][0], float(readings[index])] for index in kept]
        caption = "空心圆是每个结果的读数，阶梯线是到那时为止最好的读数"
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
