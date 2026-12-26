"""Where the pointer can rest on each kind of plot, and what the tooltip says there."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

from grove.plot.charts._frame import PlotFrame
from grove.plot.charts._numbers import fmt_sig
from grove.plot.charts._svg import hit_circle, hit_rect, point_tip


def _opt_node_id(raw: Any) -> str | None:
    if isinstance(raw, str):
        text = raw.strip()
        return text or None
    return None


def _seq_node(nodes: Sequence[Any] | None, idx: int) -> str | None:
    if nodes is None or idx >= len(nodes):
        return None
    return _opt_node_id(nodes[idx])


def progress_targets(
    frame: PlotFrame,
    scaled_attempts: Sequence[tuple[float, float | None]],
    series: Sequence[Mapping[str, Any]],
    *,
    axes: tuple[str, str],
    attempts_label: str,
    attempt_nodes: Sequence[str | None] | None = None,
    milestone_keys: set[tuple[int, int]] | None = None,
    extra_milestones: Sequence[Mapping[str, Any]] | None = None,
) -> list[str]:
    """A target for every attempt, every point of every series, and any standalone milestones."""
    x_name, y_name = axes
    targets: list[str] = []
    for a_idx, (ax, ay) in enumerate(scaled_attempts):
        if ay is None:
            continue
        nid = _seq_node(attempt_nodes, a_idx)
        targets.append(
            hit_circle(
                frame.x(ax), frame.y(ay), point_tip(attempts_label, x_name, ax, y_name, ay), layer="attempts", node=nid
            )
        )
    ms_set = milestone_keys or set()
    for s_idx, s in enumerate(series):
        name = str(s.get("name") or s.get("id") or "系列")
        raw_nodes = s.get("nodes")
        nodes = raw_nodes if isinstance(raw_nodes, Sequence) and not isinstance(raw_nodes, str) else None
        for p_idx, pt in enumerate(s["points"]):
            xv, yv = pt[0], pt[1]
            nid = _seq_node(nodes, p_idx) or (
                _opt_node_id(pt[2]) if isinstance(pt, Sequence) and len(pt) >= 3 else None
            )
            is_ms = (s_idx, p_idx) in ms_set
            targets.append(
                hit_circle(
                    frame.x(xv),
                    frame.y(yv),
                    point_tip(name, x_name, xv, y_name, yv),
                    layer=f"series-{s_idx}",
                    node=nid,
                    milestone=is_ms,
                )
            )
    for m in extra_milestones or ():
        mx, my = float(m["x"]), float(m["y"])
        head = str(m.get("label") or "里程碑")
        if m.get("delta_text"):
            head = f"{head} {m['delta_text']}"
        targets.append(
            hit_circle(
                frame.x(mx),
                frame.y(my),
                point_tip(head, x_name, mx, y_name, my),
                layer="milestones",
                node=_opt_node_id(m.get("node")),
                milestone=True,
            )
        )
    return targets


def scatter_targets(
    frame: PlotFrame,
    pts: Sequence[Mapping[str, Any]],
    *,
    x_name: str,
    y_name: str,
    point_layers: Sequence[str] | None = None,
) -> list[str]:
    """A target for every point of a scatter chart, in the layer the point is drawn in."""
    targets: list[str] = []
    for idx, q in enumerate(pts):
        x, y = float(q["x"]), float(q["y"])
        if q.get("feasible") is False:
            suffix = " · 超出约束"
            default_layer = "out-pts"
        elif q.get("front"):
            suffix = " · 前沿"
            default_layer = "front-pts"
        else:
            suffix = ""
            default_layer = "other-pts"
        head = str(q.get("label") or q.get("id") or "候选") + suffix
        if q.get("group"):
            head = f"{head}\n分组 {q['group']}"
        layer = point_layers[idx] if (point_layers is not None and idx < len(point_layers)) else default_layer
        nid = _opt_node_id(q.get("node") or q.get("id"))
        targets.append(hit_circle(frame.x(x), frame.y(y), point_tip(head, x_name, x, y_name, y), layer=layer, node=nid))
    return targets


def bar_targets(
    frame: PlotFrame, rows: Sequence[Mapping[str, Any]], bar_h: float, left_m: float, *, value_name: str
) -> list[str]:
    """A target across the whole row of each bar: its label and its value, and its change where it has one."""
    x, w = frame.x0 - left_m + 8.0, frame.x1 - frame.x0 + left_m - 8.0
    targets: list[str] = []
    for idx, row in enumerate(rows):
        lines = [str(row.get("label", "")), f"{value_name} {fmt_sig(float(row['value']))}"]
        delta = row.get("delta")
        if isinstance(delta, Mapping) and delta.get("text"):
            lines.append(str(delta["text"]))
        nid = _opt_node_id(row.get("node") or row.get("id"))
        targets.append(hit_rect(x, frame.y1 + idx * bar_h, w, bar_h, "\n".join(lines), node=nid))
    return targets


def stem_targets(
    frame: PlotFrame, rows: Sequence[Mapping[str, Any]], step: float, *, y_name: str, named_x: bool
) -> list[str]:
    """A target at the far end of each stem, naming both of its ends."""
    targets: list[str] = []
    for idx, row in enumerate(rows):
        head = str(row.get("x") if named_x else idx + 1)
        if row.get("label"):
            head = f"{head} · {row['label']}"
        lines = [head]
        if isinstance(row.get("from"), (int, float)):
            lines.append(f"前 {y_name} {fmt_sig(float(row['from']))}")
        lines.append(f"后 {y_name} {fmt_sig(float(row['to']))}")
        nid = _opt_node_id(row.get("node") or row.get("id"))
        targets.append(hit_circle(frame.x0 + (idx + 0.5) * step, frame.y(float(row["to"])), "\n".join(lines), node=nid))
    return targets


__all__ = [
    "bar_targets",
    "progress_targets",
    "scatter_targets",
    "stem_targets",
]
