"""The trade-off a run's nodes show between two of its metrics, drawn by the base layer
(``docs/status/2026-12-23-node-page-work-order.md`` §4.9, WP14).

When the nodes carry two metrics that are better in opposite directions (one to raise, one to lower), every
node is a point of the one against the other, and the points nobody beats on both are the front. Nothing here
knows a method; a method that pushed a scatter panel of its own is not drawn over.
"""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from typing import Any, Final

from grove.spec import MAX_PANEL_POINTS, PanelType
from grove.web.baseline import metric_reading
from grove.web.files import clip
from grove.web.trend import base_name, ends_in_unit, finite, in_unit, measured_of, metrics_of, plain_label, way_of

TRADEOFF_PANEL_ID: Final[str] = "base-tradeoff"

# How long a point's name is on the chart
_LABEL_LIMIT: Final[int] = 40


def _axis_of(rows: Sequence[Sequence[Mapping[str, Any]]], base: str) -> dict[str, Any] | None:
    """How the first node that reads ``base`` with a direction names it: label, direction and unit
    (``rows`` is each node's metrics, ``measured_of``)."""
    for entries in rows:
        for entry in entries:
            if base_name(entry.get("id")) == base and way_of(entry) and finite(entry.get("value")) is not None:
                return {
                    "metric": base,
                    "label": plain_label(entry) or base,
                    "direction": str(entry["direction"]),
                    "unit": str(entry.get("unit") or "").strip() or None,
                }
    return None


def _axes_in_order(
    nodes: Sequence[Mapping[str, Any]], measured: Sequence[Sequence[Mapping[str, Any]]] | None = None
) -> list[dict[str, Any]]:
    rows = measured_of(nodes) if measured is None else measured
    order: list[str] = []
    for entries in rows:
        for entry in entries:
            base = base_name(entry.get("id"))
            if base and base not in order:
                order.append(base)
    return [axis for axis in (_axis_of(rows, base) for base in order) if axis is not None]


def pick_axes(
    nodes: Sequence[Mapping[str, Any]], *, primary: str | None, measured: Sequence | None = None
) -> tuple[dict[str, Any], ...] | None:
    """The two metrics the trade-off is between: ``primary`` (else the first metric a node reads with a
    direction) on the y axis, and the first other metric (preferring one in the opposite direction, else the next
    distinct directed metric) on the x axis; ``None`` where fewer than two directed metrics exist."""
    axes = _axes_in_order(nodes, measured)
    if len(axes) < 2:
        return None
    first = next((axis for axis in axes if axis["metric"] == primary), None) if primary else None
    first = first or axes[0]
    second = next(
        (axis for axis in axes if axis["metric"] != first["metric"] and axis["direction"] != first["direction"]),
        None,
    )
    if second is None:
        second = next((axis for axis in axes if axis["metric"] != first["metric"]), None)
    return (first, second) if second is not None else None


def _reading(node: Mapping[str, Any], axis: Mapping[str, Any], entries: Sequence | None = None) -> float | None:
    """The node's reading of the axis's metric, in the axis's unit."""
    for entry in metrics_of(node) if entries is None else entries:
        if base_name(entry.get("id")) != axis["metric"]:
            continue
        value = finite(entry.get("value"))
        if value is None or way_of(entry) != axis["direction"]:
            return None
        return in_unit(value, entry.get("unit"), axis.get("unit"))
    return None


def _goodness(value: float, direction: str) -> float:
    """A reading as 「how good」: bigger is better for both directions."""
    return -value if direction == "min" else value


def _capped(points: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """A chart takes so many points: every one on the front, and every n-th of the others up to the rest."""
    if len(points) <= MAX_PANEL_POINTS:
        return points
    front = [point for point in points if point.get("front")]
    others = [point for point in points if not point.get("front")]
    room = max(0, MAX_PANEL_POINTS - len(front))
    stride = max(1, -(-len(others) // room)) if room else 0
    return [*front, *(others[::stride][:room] if stride else [])]


def _target_of(
    nodes: Sequence[Mapping[str, Any]],
    axis: Mapping[str, Any],
    measured: Sequence[Sequence[Mapping[str, Any]]] | None = None,
) -> dict[str, Any] | None:
    """The target the axis's metric carries on a node, as the line it draws on the chart."""
    rows = measured_of(nodes) if measured is None else measured
    for entries in rows:
        for entry in entries:
            if base_name(entry.get("id")) != axis["metric"]:
                continue
            target = finite(entry.get("target"))
            if target is None:
                continue
            at_most = axis["direction"] == "min"
            return {
                "value": target,
                "at_most": at_most,
                "label": f"目标：{axis['label']} {'不超过' if at_most else '不低于'} {target:.6g}",
            }
    return None


def _build_tradeoff_for_axes(
    nodes: Sequence[Mapping[str, Any]],
    rows: Sequence[Sequence[Mapping[str, Any]]],
    y_axis: dict[str, Any],
    x_axis: dict[str, Any],
    *,
    baseline: Mapping[str, Any] | None = None,
) -> dict[str, Any] | None:
    out: dict[str, Any] = {"y": y_axis, "x": x_axis, "points": [], "baseline": None, "constraint": None}
    if baseline is not None:
        base_y = metric_reading(baseline, y_axis["metric"], y_axis.get("unit"))
        base_x = metric_reading(baseline, x_axis["metric"], x_axis.get("unit"))
        if base_y is not None and base_x is not None:
            out["baseline"] = {"x": base_x.value, "y": base_y.value, "label": str(baseline.get("label") or "")}
    points: list[dict[str, Any]] = []
    raw_groups: list[str] = []
    for node, entries in zip(nodes, rows, strict=True):
        yv, xv = _reading(node, y_axis, entries), _reading(node, x_axis, entries)
        if yv is None or xv is None:
            continue
        mark = out["baseline"]
        if (
            mark is not None
            and math.isclose(xv, mark["x"], rel_tol=1e-9, abs_tol=0.0)
            and math.isclose(yv, mark["y"], rel_tol=1e-9, abs_tol=0.0)
        ):
            continue
        nid = str(node.get("id") or "")
        name = str(node.get("name") or node.get("title") or node.get("label") or nid).strip()
        grp = str(node.get("lane") or node.get("group") or "").strip()
        raw_groups.append(grp)
        points.append({"id": nid, "node": nid, "label": clip(name, _LABEL_LIMIT), "x": xv, "y": yv})
    if len(points) < 2:
        return None
    if len({g for g in raw_groups if g}) >= 2:
        for pt, grp in zip(points, raw_groups, strict=True):
            if grp:
                pt["group"] = grp
    goods = [(_goodness(p["x"], x_axis["direction"]), _goodness(p["y"], y_axis["direction"])) for p in points]
    for index, (gx, gy) in enumerate(goods):
        beaten = any(
            ox >= gx and oy >= gy and (ox > gx or oy > gy) for other, (ox, oy) in enumerate(goods) if other != index
        )
        points[index]["front"] = not beaten
    out["points"] = _capped(points)
    out["constraint"] = _target_of(nodes, x_axis, rows)
    return out


def build_tradeoff(
    nodes: Sequence[Mapping[str, Any]],
    *,
    primary: str | None = None,
    baseline: Mapping[str, Any] | None = None,
    measured: Sequence[Sequence[Mapping[str, Any]]] | None = None,
) -> dict[str, Any] | None:
    """``{y, x, points, baseline, constraint}`` of the trade-off between two of the metrics the nodes carry, or
    ``None`` where fewer than two nodes read both.

    ``y`` and ``x`` say which metric is on the axis and which way is better; each point is one node
    (``{id, node, label, x, y, front}`` plus optional ``group``), ``front`` for the nodes no other beats on both
    metrics. ``baseline`` is the run's baseline where it measured both — and the node that stands on it, the
    starting point, is that mark rather than a point of its own; ``constraint`` is the target the x axis's metric
    carries, if any. ``measured`` is ``measured_of(nodes)`` where the caller has read it.
    """
    rows = measured_of(nodes) if measured is None else measured
    axes = pick_axes(nodes, primary=primary, measured=rows)
    if axes is None:
        return None
    return _build_tradeoff_for_axes(nodes, rows, axes[0], axes[1], baseline=baseline)


def _axis_conf(axis: Mapping[str, Any]) -> dict[str, Any]:
    conf: dict[str, Any] = {"label": axis["label"], "metric": axis["metric"], "direction": axis["direction"]}
    if axis.get("unit") and not ends_in_unit(str(axis["label"]), axis["unit"]):
        conf["unit"] = axis["unit"]
    return conf


def _tradeoff_panel_data(tradeoff: Mapping[str, Any]) -> dict[str, Any]:
    data: dict[str, Any] = {
        "x": _axis_conf(tradeoff["x"]),
        "y": _axis_conf(tradeoff["y"]),
        "points": tradeoff["points"],
    }
    if tradeoff.get("baseline") is not None:
        data["baseline"] = tradeoff["baseline"]
    if tradeoff.get("constraint") is not None:
        data["constraint"] = tradeoff["constraint"]
    return data


def build_tradeoff_views(
    nodes: Sequence[Mapping[str, Any]],
    *,
    primary: str | None = None,
    baseline: Mapping[str, Any] | None = None,
    measured: Sequence[Sequence[Mapping[str, Any]]] | None = None,
    max_views: int = 4,
) -> list[dict[str, Any]]:
    """Return up to ``max_views`` switchable ``(primary, other)`` scatter views when ``D >= 3`` metrics exist."""
    rows = measured_of(nodes) if measured is None else measured
    axes = _axes_in_order(nodes, rows)
    if len(axes) < 3:
        return []
    first = next((axis for axis in axes if axis["metric"] == primary), None) if primary else None
    first = first or axes[0]
    others = [axis for axis in axes if axis["metric"] != first["metric"]]
    ordered_others = [
        *[axis for axis in others if axis["direction"] != first["direction"]],
        *[axis for axis in others if axis["direction"] == first["direction"]],
    ]
    views: list[dict[str, Any]] = []
    for other in ordered_others:
        built = _build_tradeoff_for_axes(nodes, rows, first, other, baseline=baseline)
        if built is None:
            continue
        views.append(
            {
                "label": f"{first['label']} × {other['label']}",
                "data": _tradeoff_panel_data(built),
            }
        )
        if len(views) >= max_views:
            break
    return views if len(views) >= 2 else []


def tradeoff_panel(
    tradeoff: Mapping[str, Any],
    *,
    views: Sequence[Mapping[str, Any]] | None = None,
) -> dict[str, Any]:
    """The trade-off as a scatter panel: every node a point, the front marked, the baseline and the target
    where there are ones. When ``views`` carries multiple pairs, attaches them for tab switching."""
    y_axis, x_axis = tradeoff["y"], tradeoff["x"]
    on_front = sum(1 for point in tradeoff["points"] if point.get("front"))
    data = _tradeoff_panel_data(tradeoff)
    caption = f"每个点是一个结果，{on_front} 个在前沿上（两个指标都不比别的差、至少一个更好）；空心圆是被支配的结果"
    if tradeoff.get("baseline") is not None:
        caption += "；菱形是基线"
    if tradeoff.get("constraint") is not None:
        caption += "；虚线是目标"
    panel: dict[str, Any] = {
        "id": TRADEOFF_PANEL_ID,
        "type": PanelType.SCATTER,
        "title": f"取舍：{y_axis['label']} 与 {x_axis['label']}",
        "overline": "基座 · 取舍",
        "span": 2,
        "caption": caption + "。",
        "data": data,
    }
    if views and len(views) >= 2:
        panel["views"] = [dict(v) for v in views[:4]]
    return panel


__all__ = ["TRADEOFF_PANEL_ID", "build_tradeoff", "build_tradeoff_views", "pick_axes", "tradeoff_panel"]
