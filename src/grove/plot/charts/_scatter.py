"""The scatter chart: each candidate at its place on two measures, with the best ones marked out."""


from __future__ import annotations

import itertools
import math
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from grove.plot.charts._card import render_legend
from grove.plot.charts._frame import CollisionMap, PlotFrame
from grove.plot.charts._numbers import decimals, fmt_sig, nice_ticks, text_px_width
from grove.plot.charts._svg import (
    axis_title_with_direction,
    baseline_name,
    hit_group,
    step_d,
    svg_circle,
    svg_line,
    svg_path,
    svg_rect,
    svg_text,
    text_role,
)
from grove.plot.charts._targets import scatter_targets


@dataclass(frozen=True)
class _ScatterDrawing:
    """What every helper of the scatter chart hands on: the elements under construction, the collision map, the
    frame, the panel's data, and the constraint's reading."""

    parts: list[str]
    cmap: CollisionMap
    frame: PlotFrame
    pts: list[dict[str, Any]]
    base: Mapping[str, Any] | None
    cons: Mapping[str, Any] | None
    at_most: bool
    xconf: dict[str, Any]
    yconf: dict[str, Any]


def _scatter_legend(
    has_recorded_front: bool,
    has_multi_dimensional_front: bool,
    baseline_label: str | None,
    constraint_drawn: bool,
) -> list[tuple[str, str, str, str | None]]:
    """What the dots and rings of a scatter chart mean: an entry for each thing drawn."""
    items: list[tuple[str, str, str, str | None]] = []
    if has_recorded_front:
        items.append(("dot", "primary", "非支配前沿", "front-pts"))
        if has_multi_dimensional_front:
            items.append(("ring", "primary", "多维前沿成员", "front-pts"))
        items.append(("ring", "dim", "其他候选", "other-pts"))
    else:
        items.append(("ring", "dim", "候选点", "other-pts"))
    if baseline_label is not None:
        items.append(("diam", "baseline", baseline_label, "baseline"))
    if constraint_drawn:
        items.append(("band", "bad", "超出约束", "constraint"))
    return items


def _take_in(rng: list[float], value: Any, near: tuple[float, float], pad: float) -> None:
    """Widen one end of a range, in place, to take in ``value`` when it lies not far beyond the points."""
    if isinstance(value, (int, float)) and near[0] <= float(value) <= near[1]:
        v = float(value)
        rng[0], rng[1] = min(rng[0], v - pad * 0.6), max(rng[1], v + pad * 0.6)


def _plot_ranges(
    pts: list[dict[str, Any]], cons: Mapping[str, Any] | None, base: Mapping[str, Any] | None = None
) -> tuple[list[float], list[float], bool]:
    """The ends of both axes with air around the points, widened to take in a nearby constraint line and a
    nearby baseline.

    ``at_most`` says which side of the constraint line lies out of bounds. Something nearby lies within 2.5
    air-widths of the points; a baseline farther out is called out from the edge of the frame instead.
    """
    xs = [float(q["x"]) for q in pts]
    ys = [float(q["y"]) for q in pts]
    px_pad = (max(xs) - min(xs)) * 0.18 or abs(min(xs)) * 0.08 or 1.0
    py_pad = (max(ys) - min(ys)) * 0.16 or abs(min(ys)) * 0.08 or 1.0
    xr = [min(xs) - px_pad, max(xs) + px_pad]
    yr = [min(ys) - py_pad, max(ys) + py_pad]
    near_x = (min(xs) - 2.5 * px_pad, max(xs) + 2.5 * px_pad)
    near_y = (min(ys) - 2.5 * py_pad, max(ys) + 2.5 * py_pad)

    at_most = bool(cons.get("at_most", True)) if cons else True
    _take_in(xr, cons.get("value") if cons else None, near_x, px_pad)
    if base is not None:
        _take_in(xr, base.get("x"), near_x, px_pad)
        _take_in(yr, base.get("y"), near_y, py_pad)
    return xr, yr, at_most


def _draw_constraint(drw: _ScatterDrawing, *, at_most: bool) -> tuple[bool, float | None]:
    """The constraint line with the out-of-bounds side tinted, and its label placed inside the frame.

    Whether the line was drawn, and where it sits, come back so the callout and the legend can mind them.
    """
    frame, cmap, parts, cons = drw.frame, drw.cmap, drw.parts, drw.cons
    if not (cons and isinstance(cons.get("value"), (int, float))):
        return False, None
    cv = float(cons["value"])
    if not (frame.xr[0] <= cv <= frame.xr[1]):
        return False, None
    bx = frame.x(cv)
    a, b = (bx, frame.x1) if at_most else (frame.x0, bx)
    parts.append('<g data-layer="constraint">')
    parts.append(svg_rect(a, frame.y1, b - a, frame.y0 - frame.y1, role="bad", op=0.055))
    parts.append(svg_line(bx, frame.y1, bx, frame.y0, "ref", role="bad", dash="6 4", sw=1.3, op=0.75))
    clabel = str(cons.get("label") or f"约束{'上限' if at_most else '下限'} {fmt_sig(cv)}")
    anc = "end" if at_most else "start"
    lx = bx - 8.0 if at_most else bx + 8.0
    ly = frame.y1 + 15.0
    cmap.add_reserved_box(*cmap.text_box(lx, ly, clabel, anchor=anc), as_label=True)
    parts.append(svg_text(lx, ly, clabel, "ann", anc, role="bad") + "</g>")
    return True, bx


def _dominates(sx: float, sy: float, b: Mapping[str, Any], a: Mapping[str, Any]) -> bool:
    """Whether ``b`` is at least as good as ``a`` on both axes and better on one, better being the direction
    each axis names."""
    bx_, by_ = float(b["x"]), float(b["y"])
    ax_, ay_ = float(a["x"]), float(a["y"])
    return (sx * bx_ >= sx * ax_ and sy * by_ >= sy * ay_) and (sx * bx_ > sx * ax_ or sy * by_ > sy * ay_)


def _frontier(
    pts: list[dict[str, Any]], frame: PlotFrame, *, xconf: Mapping[str, Any], yconf: Mapping[str, Any]
) -> tuple[set[int], list[tuple[float, float]], list[tuple[float, float, float, float]], bool]:
    """The non-dominated frontier of the points as an ordered staircase, and the boxes its steps cover.

    Also whether any point is a recorded front member, which decides how the points are drawn.
    """
    sx = -1.0 if xconf.get("direction", "min") == "min" else 1.0
    sy = -1.0 if yconf.get("direction", "max") == "min" else 1.0
    has_recorded_front = any(bool(q.get("front")) for q in pts)

    nd_indices = {
        idx
        for idx, q in enumerate(pts)
        if not any(j != idx and _dominates(sx, sy, other, q) for j, other in enumerate(pts))
    }
    ordered_nd = sorted(nd_indices, key=lambda idx: (-sx * float(pts[idx]["x"]), -sy * float(pts[idx]["y"])))
    edge_pts: list[tuple[float, float]] = []
    last_best_y: float | None = None
    for idx in ordered_nd:
        qx, qy = float(pts[idx]["x"]), float(pts[idx]["y"])
        if last_best_y is None or sy * qy > sy * last_best_y:
            edge_pts.append((qx, qy))
            last_best_y = qy

    stair_segs: list[tuple[float, float, float, float]] = []
    for (ax_v, ay_v), (bx_v, by_v) in itertools.pairwise(edge_pts):
        sx0, sy0 = frame.x(ax_v), frame.y(ay_v)
        sx1, sy1 = frame.x(bx_v), frame.y(by_v)
        stair_segs.append((min(sx0, sx1), sy0 - 2.0, max(sx0, sx1), sy0 + 2.0))
        stair_segs.append((sx1 - 2.0, min(sy0, sy1), sx1 + 2.0, max(sy0, sy1)))
    return nd_indices, edge_pts, stair_segs, has_recorded_front


def _callout_box_candidates(frame: PlotFrame, *, tw: float, box_h: float) -> list[tuple[float, float, int, int]]:
    """Every place an out-of-range callout box could sit, hugging the edges of the frame."""
    lx0 = frame.x0 + 8.0
    rx0 = max(lx0, frame.x1 - tw - 8.0)
    mx0 = (lx0 + rx0) / 2.0
    by0 = frame.y0 - box_h - 8.0
    ty0 = frame.y1 + 8.0
    by1 = max(ty0, by0 - 34.0)
    ty1 = min(by0, ty0 + 30.0)
    my0 = (ty0 + by0) / 2.0
    return [
        (rx0, by0, 1, 1),
        (lx0, by0, -1, 1),
        (lx0, ty0, -1, -1),
        (rx0, ty0, 1, -1),
        (mx0, by0, 0, 1),
        (mx0, ty0, 0, -1),
        (rx0, by1, 1, 1),
        (lx0, by1, -1, 1),
        (lx0, ty1, -1, -1),
        (rx0, ty1, 1, -1),
        (rx0, my0, 1, 0),
        (lx0, my0, -1, 0),
    ]


def _outside_callout(drw: _ScatterDrawing, btxt: str, *, dx_dir: int, dy_dir: int,
                     stair_segs: list[tuple[float, float, float, float]], cons_x: float | None) -> None:
    """A pill naming a baseline that lies outside the frame, in the corner it points in from."""
    frame, cmap, parts = drw.frame, drw.cmap, drw.parts
    box_h = 26.0
    tw = max(
        156.0,
        min(
            max(156.0, frame.x1 - frame.x0 - 16.0),
            text_px_width(btxt, font_px=12.6, mono=True) + 48.0,
        ),
    )
    lx0 = frame.x0 + 8.0
    best_xy = (max(lx0, frame.x1 - tw - 8.0), frame.y0 - box_h - 8.0)
    best_cost = float("inf")
    for cx0, cy0, cdx, cdy in _callout_box_candidates(frame, tw=tw, box_h=box_h):
        pad_box = (cx0 - 4.0, cy0 - 4.0, cx0 + tw + 4.0, cy0 + box_h + 4.0)
        cost = cmap.collision_cost(pad_box)
        for seg in stair_segs:
            if cmap._overlap_area(pad_box, seg) > 0.0:
                cost += 120.0
        if cons_x is not None and cx0 - 2.0 <= cons_x <= cx0 + tw + 2.0:
            cost += 6.0
        if cdx != dx_dir or cdy != dy_dir:
            cost += 0.6
        if cost < best_cost:
            best_cost = cost
            best_xy = (cx0, cy0)

    tx, ty = best_xy
    cmap.add_reserved_box(tx, ty, tx + tw, ty + box_h, as_label=False, pad=5.0)
    icx, icy = tx + 16.0, ty + box_h / 2.0
    parts.append(
        f'<rect x="{tx:.1f}" y="{ty:.1f}" width="{tw:.1f}" height="{box_h:.1f}" rx="13.0"'
        f' style="fill:var(--surface);stroke:var(--line-2)"/>'
        + svg_path(_diamond_d(icx, icy, 5.6), "ring2", role="baseline", sw=1.4, fill="surface")
        + svg_text(tx + 30.0, ty + 17.0, btxt, "lab", "start", role="baseline")
    )


# Half the diagonal of the baseline's diamond: above the 14 px up to which the page counts a mark as something
# a label must keep clear of, and unlike every candidate's circle
_BASELINE_MARK_UNITS: float = 7.0


def _diamond_d(cx: float, cy: float, r: float) -> str:
    """The outline of a diamond centred at ``(cx, cy)``."""
    return f"M{cx:.1f},{cy - r:.1f} L{cx + r:.1f},{cy:.1f} L{cx:.1f},{cy + r:.1f} L{cx - r:.1f},{cy:.1f} Z"


def _draw_baseline(drw: _ScatterDrawing, *, stair_segs: list[tuple[float, float, float, float]],
                   cons_x: float | None) -> bool:
    """The baseline marked inside the frame, or called out from the edge when it lies outside.

    Inside, it is a hollow diamond with dashed guides to both axes: no candidate is drawn that way. Whether it
    was inside comes back: the legend then says `（在图外）`.
    """
    frame, cmap, parts, base = drw.frame, drw.cmap, drw.parts, drw.base
    if not (base and isinstance(base.get("x"), (int, float)) and isinstance(base.get("y"), (int, float))):
        return True
    bx_v, by_v = float(base["x"]), float(base["y"])
    b_name = baseline_name(base.get("label"))
    base_inside = frame.xr[0] <= bx_v <= frame.xr[1] and frame.yr[0] <= by_v <= frame.yr[1]
    parts.append('<g data-layer="baseline" data-role="baseline">')
    if base_inside:
        bcx, bcy = frame.x(bx_v), frame.y(by_v)
        r = _BASELINE_MARK_UNITS
        cmap.add_marker_circle(bcx, bcy, r + 3.0)
        parts.append(svg_line(bcx, bcy + r, bcx, frame.y0, "ref", role="baseline", dash="4 3", sw=1.1, op=0.45))
        parts.append(svg_line(bcx - r, bcy, frame.x0, bcy, "ref", role="baseline", dash="4 3", sw=1.1, op=0.45))
        parts.append(svg_path(_diamond_d(bcx, bcy, r), "ring2", role="baseline", sw=1.8, fill="surface"))
        btxt = f"{b_name} ({fmt_sig(bx_v)}, {fmt_sig(by_v)})"
        tx, ty, anc = cmap.place_point_label(bcx, bcy, btxt, radius=r + 3.0)
        parts.append(svg_text(tx, ty, btxt, "lab", anc, role="baseline"))
    else:
        dx_dir = -1 if bx_v < frame.xr[0] else (1 if bx_v > frame.xr[1] else 0)
        dy_dir = 1 if by_v < frame.yr[0] else (-1 if by_v > frame.yr[1] else 0)
        arrow = {
            (0, 1): "↓",
            (0, -1): "↑",
            (-1, 0): "←",
            (1, 0): "→",
            (-1, 1): "↙",
            (1, 1): "↘",
            (-1, -1): "↖",
            (1, -1): "↗",
        }.get((dx_dir, dy_dir), "↙")
        btxt = f"{b_name} ({fmt_sig(bx_v)}, {fmt_sig(by_v)}) {arrow} 在图外"
        _outside_callout(drw, btxt, dx_dir=dx_dir, dy_dir=dy_dir, stair_segs=stair_segs, cons_x=cons_x)
    parts.append("</g>")
    return base_inside


def _draw_points(drw: _ScatterDrawing, *, nd_indices: set[int],
                 has_recorded_front: bool) -> tuple[list[dict[str, Any]], str, str]:
    """Every point drawn into its layer, and their labels gathered into clusters of near-coincident candidates.

    The two finished layers come back to be appended with the other points under the front points.
    """
    frame, pts = drw.frame, drw.pts
    clusters: list[dict[str, Any]] = []
    front_svg: list[str] = ['<g data-layer="front-pts">']
    other_svg: list[str] = ['<g data-layer="other-pts">']

    for idx, q in enumerate(pts):
        cx, cy = frame.x(float(q["x"])), frame.y(float(q["y"]))
        is_front = bool(q.get("front"))
        if not has_recorded_front:
            other_svg.append(svg_circle(cx, cy, 4.4, "ringdot", stroke=str(q.get("role") or "dim"), sw=1.8))
        elif is_front and idx in nd_indices:
            front_svg.append(svg_circle(cx, cy, 4.6, "dot", role="primary", stroke="surface", sw=1.3))
        elif is_front:
            front_svg.append(svg_circle(cx, cy, 4.6, "ringdot", stroke="primary", sw=2.0))
        else:
            other_svg.append(svg_circle(cx, cy, 4.0, "ringdot", stroke="dim", sw=1.6))

        lbl_str = str(q.get("label") or q.get("id") or "")
        if not lbl_str:
            continue
        merged = False
        if not is_front:
            for cl in clusters:
                if not cl["key"] and math.hypot(cl["cx"] - cx, cl["cy"] - cy) < 10.0 and len(cl["ids"]) < 3:
                    cl["ids"].append(lbl_str)
                    merged = True
                    break
        if not merged:
            clusters.append({"cx": cx, "cy": cy, "ids": [lbl_str], "key": is_front})

    front_svg.append("</g>")
    other_svg.append("</g>")
    return clusters, "".join(other_svg), "".join(front_svg)


def _place_point_labels(drw: _ScatterDrawing, *, clusters: list[dict[str, Any]]) -> None:
    """Place each cluster's label, front clusters first; a label far from its point gets a hairline to it."""
    for cl in sorted(clusters, key=lambda c: (0 if c["key"] else 1, c["cy"])):
        txt = " ".join(cl["ids"])
        tx, ty, anc = drw.cmap.place_point_label(cl["cx"], cl["cy"], txt, radius=5.2)
        if math.hypot(tx - cl["cx"], (ty - 4.0) - cl["cy"]) > 17.0:
            lx_end = tx + 2.0 if anc == "end" else (tx - 2.0 if anc == "start" else tx)
            drw.parts.append(svg_line(cl["cx"], cl["cy"], lx_end, ty - 3.5, "ref", role="dim", sw=0.9, op=0.55))
        drw.parts.append(svg_text(tx, ty, txt, "lab", anc, role=text_role("primary") if cl["key"] else "dim"))


def render_scatter(data: Mapping[str, Any], width: int = 860, height: int = 360) -> tuple[str, str]:
    pts = [dict(q) for q in (data.get("points") or ())]
    if not pts:
        return '<div class="empty">暂无散点数据</div>', ""

    base = data.get("baseline") if isinstance(data.get("baseline"), Mapping) else None
    cons = data.get("constraint") if isinstance(data.get("constraint"), Mapping) else None
    xconf = {"label": data["x"]} if isinstance(data.get("x"), str) else dict(data.get("x") or {})
    yconf = {"label": data["y"]} if isinstance(data.get("y"), str) else dict(data.get("y") or {})

    xr, yr, at_most = _plot_ranges(pts, cons, base)
    xt = nice_ticks(xr[0], xr[1], 5)
    yt = nice_ticks(yr[0], yr[1], 5)
    frame = PlotFrame(
        width,
        height,
        (28, 32, 46, 72),
        (min(xr[0], xt[0]), max(xr[1], xt[-1])),
        (min(yr[0], yt[0]), max(yr[1], yt[-1])),
    )
    cmap = CollisionMap(width, height)
    dx_dec = decimals(frame.xr[0], frame.xr[1])
    dy_dec = decimals(frame.yr[0], frame.yr[1])

    out: list[str] = [
        frame.open_svg(),
        frame.render_ygrid(yt, dy_dec, cmap),
        frame.render_xticks(xt, dx_dec, cmap, grid=True),
        frame.render_base(),
        frame.render_titles(
            cmap,
            y_title=axis_title_with_direction(yconf),
            x_title=axis_title_with_direction(xconf),
        ),
    ]
    drw = _ScatterDrawing(
        parts=out, cmap=cmap, frame=frame, pts=pts, base=base, cons=cons, at_most=at_most, xconf=xconf, yconf=yconf,
    )

    # Register all point markers first
    for q in pts:
        cmap.add_marker_circle(frame.x(float(q["x"])), frame.y(float(q["y"])), 5.0)

    cons_drawn, cons_x = _draw_constraint(drw, at_most=at_most)

    # Frontier staircase (computed before the baseline callout so the callout avoids the staircase)
    nd_indices, edge_pts, stair_segs, has_recorded_front = _frontier(pts, frame, xconf=xconf, yconf=yconf)

    base_inside = _draw_baseline(drw, stair_segs=stair_segs, cons_x=cons_x)

    if len(edge_pts) >= 2:
        out.append(
            '<g data-layer="front">'
            + svg_path(step_d(edge_pts, frame.x, frame.y), "ln glow", role="primary", sw=2.4)
            + "</g>"
        )

    # Points, then their clustered non-overlapping labels
    clusters, other_html, front_html = _draw_points(drw, nd_indices=nd_indices, has_recorded_front=has_recorded_front)
    out.append(other_html)
    out.append(front_html)
    _place_point_labels(drw, clusters=clusters)

    # Pointer targets for the tooltip of the page: one per point, named by the two axes
    out.append(hit_group(scatter_targets(
        frame, pts, x_name=str(xconf.get("label") or "x"), y_name=str(yconf.get("label") or "y")
    )))

    out.append("</svg>")

    on_front_only = any(bool(q.get("front")) and idx not in nd_indices for idx, q in enumerate(pts))
    baseline_label = None if not base else baseline_name(base.get("label")) + ("" if base_inside else "（在图外）")
    return "".join(out), render_legend(_scatter_legend(has_recorded_front, on_front_only, baseline_label, cons_drawn))


__all__ = [
    "_scatter_legend",
    "render_scatter",
]
