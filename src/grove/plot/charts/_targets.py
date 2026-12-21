"""Where the pointer can rest on each kind of plot, and what the tooltip says there."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

from grove.plot.charts._frame import PlotFrame
from grove.plot.charts._numbers import fmt_sig
from grove.plot.charts._svg import hit_circle, hit_rect, point_tip


def progress_targets(
    frame: PlotFrame,
    scaled_attempts: Sequence[tuple[float, float | None]],
    series: Sequence[Mapping[str, Any]],
    *,
    axes: tuple[str, str],
    attempts_label: str,
) -> list[str]:
    """A target for every attempt, and for every point of every series, of a progress chart."""
    x_name, y_name = axes
    targets = [
        hit_circle(frame.x(ax), frame.y(ay), point_tip(attempts_label, x_name, ax, y_name, ay), layer="attempts")
        for ax, ay in scaled_attempts
        if ay is not None
    ]
    for s_idx, s in enumerate(series):
        name = str(s.get("name") or s.get("id") or "系列")
        targets.extend(
            hit_circle(frame.x(xv), frame.y(yv), point_tip(name, x_name, xv, y_name, yv), layer=f"series-{s_idx}")
            for xv, yv in s["points"]
        )
    return targets


def scatter_targets(frame: PlotFrame, pts: Sequence[Mapping[str, Any]], *, x_name: str, y_name: str) -> list[str]:
    """A target for every point of a scatter chart, in the layer the point is drawn in."""
    targets = []
    for q in pts:
        x, y = float(q["x"]), float(q["y"])
        head = str(q.get("label") or q.get("id") or "候选") + (" · 前沿" if q.get("front") else "")
        layer = "front-pts" if q.get("front") else "other-pts"
        targets.append(hit_circle(frame.x(x), frame.y(y), point_tip(head, x_name, x, y_name, y), layer=layer))
    return targets


def bar_targets(
    frame: PlotFrame, rows: Sequence[Mapping[str, Any]], bar_h: float, left_m: float, *, value_name: str
) -> list[str]:
    """A target across the whole row of each bar: its label and its value, and its change where it has one."""
    x, w = frame.x0 - left_m + 8.0, frame.x1 - frame.x0 + left_m - 8.0
    targets = []
    for idx, row in enumerate(rows):
        lines = [str(row.get("label", "")), f"{value_name} {fmt_sig(float(row['value']))}"]
        delta = row.get("delta")
        if isinstance(delta, Mapping) and delta.get("text"):
            lines.append(str(delta["text"]))
        targets.append(hit_rect(x, frame.y1 + idx * bar_h, w, bar_h, "\n".join(lines)))
    return targets


def stem_targets(
    frame: PlotFrame, rows: Sequence[Mapping[str, Any]], step: float, *, y_name: str, named_x: bool
) -> list[str]:
    """A target at the far end of each stem, naming both of its ends."""
    targets = []
    for idx, row in enumerate(rows):
        head = str(row.get("x") if named_x else idx + 1)
        if row.get("label"):
            head = f"{head} · {row['label']}"
        lines = [head]
        if isinstance(row.get("from"), (int, float)):
            lines.append(f"前 {y_name} {fmt_sig(float(row['from']))}")
        lines.append(f"后 {y_name} {fmt_sig(float(row['to']))}")
        targets.append(hit_circle(frame.x0 + (idx + 0.5) * step, frame.y(float(row["to"])), "\n".join(lines)))
    return targets


__all__ = [
    "bar_targets",
    "progress_targets",
    "scatter_targets",
    "stem_targets",
]
