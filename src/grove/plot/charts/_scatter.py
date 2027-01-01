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
from grove.spec import COMPARISON_SERIES_PALETTE

# How many points a scatter names with a label drawn beside them. A label for every point piled forty
# candidates into a smear of text (2027-01-02); the front is always named, the others nearest the top of the
# plot up to this many in all, and the legend counts the rest, which the tooltip names.
LABEL_CAP = 14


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
    refs: list[dict[str, Any]]
    at_most: bool
    xconf: dict[str, Any]
    yconf: dict[str, Any]
    radii: list[float]
    group_map: dict[str, tuple[int, str]]


def _is_finite_num(raw: Any) -> bool:
    return not isinstance(raw, bool) and isinstance(raw, (int, float)) and math.isfinite(float(raw))


def _resolve_groups(pts: list[dict[str, Any]]) -> dict[str, tuple[int, str]]:
    """Assign each distinct point group name a stable layer index and palette color role."""
    groups: dict[str, tuple[int, str]] = {}
    for q in pts:
        if q.get("feasible") is False:
            continue
        raw_g = q.get("group")
        if isinstance(raw_g, str) and raw_g.strip():
            gname = raw_g.strip()
            if gname not in groups:
                idx = len(groups)
                groups[gname] = (idx, COMPARISON_SERIES_PALETTE[idx % len(COMPARISON_SERIES_PALETTE)])
    return groups


def _resolve_radii(pts: list[dict[str, Any]]) -> list[float]:
    """Normalize optional ``size`` values into circle radii in ``[3.6, 8.2]``."""
    sizes = [float(q["size"]) for q in pts if _is_finite_num(q.get("size"))]
    if not sizes:
        return [4.6 if q.get("front") else (4.0 if q.get("feasible") is False else 4.2) for q in pts]
    s_lo, s_hi = min(sizes), max(sizes)
    out: list[float] = []
    for q in pts:
        if _is_finite_num(q.get("size")):
            if s_hi <= s_lo:
                out.append(5.2)
            else:
                norm = (float(q["size"]) - s_lo) / (s_hi - s_lo)
                out.append(3.6 + norm * (8.2 - 3.6))
        else:
            out.append(4.4)
    return out


def _scatter_legend(
    has_recorded_front: bool,
    has_multi_dimensional_front: bool,
    has_out_pts: bool,
    group_map: dict[str, tuple[int, str]],
    baseline_label: str | None,
    constraint_drawn: bool,
) -> list[tuple[str, str, str, str | None]]:
    """What the dots and rings of a scatter chart mean: an entry for each thing drawn."""
    items: list[tuple[str, str, str, str | None]] = []
    if group_map:
        for gname, (g_idx, role) in group_map.items():
            items.append(("dot", role, gname, f"group-{g_idx}"))
        if has_recorded_front:
            items.append(("dot", "primary", "非支配前沿", "front-pts"))
    elif has_recorded_front:
        items.append(("dot", "primary", "非支配前沿", "front-pts"))
        if has_multi_dimensional_front:
            items.append(("ring", "primary", "多维前沿成员", "front-pts"))
        items.append(("ring", "dim", "其他候选", "other-pts"))
    else:
        items.append(("ring", "dim", "候选点", "other-pts"))
    if has_out_pts:
        items.append(("ring", "faint", "超出约束候选", "out-pts"))
    if baseline_label is not None:
        items.append(("diam", "baseline", baseline_label, "baseline"))
    if constraint_drawn:
        items.append(("band", "bad", "超出约束", "constraint"))
    return items


def _take_in(rng: list[float], value: Any, near: tuple[float, float], pad: float) -> None:
    """Widen one end of a range, in place, to take in ``value`` when it lies not far beyond the points."""
    if _is_finite_num(value) and near[0] <= float(value) <= near[1]:
        v = float(value)
        rng[0], rng[1] = min(rng[0], v - pad * 0.6), max(rng[1], v + pad * 0.6)


def _plot_ranges(
    pts: list[dict[str, Any]],
    cons: Mapping[str, Any] | None,
    base: Mapping[str, Any] | None = None,
    refs: list[dict[str, Any]] | None = None,
) -> tuple[list[float], list[float], bool]:
    """Axis ranges with air around all points, widened for nearby constraint, baseline, and ref lines."""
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
    for ref in refs or ():
        _take_in(xr, ref.get("x"), near_x, px_pad)
        _take_in(yr, ref.get("y"), near_y, py_pad)
    return xr, yr, at_most


def _draw_constraint(drw: _ScatterDrawing, *, at_most: bool) -> tuple[bool, float | None]:
    """The constraint line with the out-of-bounds side tinted, and its label placed inside the frame."""
    frame, cmap, parts, cons = drw.frame, drw.cmap, drw.parts, drw.cons
    if not (cons and _is_finite_num(cons.get("value"))):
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


def _clip_linear_segment(
    frame: PlotFrame, slope: float, intercept: float
) -> tuple[tuple[float, float], tuple[float, float]] | None:
    """Clip ``y = slope * x + intercept`` to the plot frame's data rectangle."""
    x_lo, x_hi = frame.xr
    y_lo, y_hi = frame.yr
    pts: list[tuple[float, float]] = []
    for xv in (x_lo, x_hi):
        yv = slope * xv + intercept
        if y_lo - 1e-9 <= yv <= y_hi + 1e-9:
            pts.append((xv, max(y_lo, min(y_hi, yv))))
    if abs(slope) > 1e-12:
        for yv in (y_lo, y_hi):
            xv = (yv - intercept) / slope
            if x_lo - 1e-9 <= xv <= x_hi + 1e-9:
                pts.append((max(x_lo, min(x_hi, xv)), yv))
    uniq: list[tuple[float, float]] = []
    for p in pts:
        if all(math.hypot(p[0] - q[0], p[1] - q[1]) > 1e-9 for q in uniq):
            uniq.append(p)
    if len(uniq) < 2:
        return None
    uniq.sort()
    return uniq[0], uniq[-1]


def _draw_ref_label(drw: _ScatterDrawing, lx: float, ly: float, label: str, anchor: str, role: str) -> None:
    if not label:
        return
    box = drw.cmap.text_box(lx, ly, label, anchor=anchor)
    if drw.cmap.collision_cost(box) < 1.5:
        drw.cmap.add_reserved_box(*box, as_label=True)
        drw.parts.append(svg_text(lx, ly, label, "ann", anchor, role=role))


def _draw_refs(drw: _ScatterDrawing) -> None:
    """Draw horizontal, vertical, and linear reference lines from ``data.refs``."""
    if not drw.refs:
        return
    frame, parts = drw.frame, drw.parts
    parts.append('<g data-layer="refs">')
    for ref in drw.refs:
        role = str(ref.get("role") or "dim")
        dash = str(ref.get("dash") or "5 4")
        label = str(ref.get("label") or "")
        if _is_finite_num(ref.get("y")):
            rv = float(ref["y"])
            if frame.yr[0] <= rv <= frame.yr[1]:
                ry = frame.y(rv)
                parts.append(svg_line(frame.x0, ry, frame.x1, ry, "ref", role=role, dash=dash, sw=1.2, op=0.72))
                _draw_ref_label(drw, frame.x1 - 4.0, ry - 6.0, label, "end", role)
        elif _is_finite_num(ref.get("x")):
            rv = float(ref["x"])
            if frame.xr[0] <= rv <= frame.xr[1]:
                rx = frame.x(rv)
                parts.append(svg_line(rx, frame.y1, rx, frame.y0, "ref", role=role, dash=dash, sw=1.2, op=0.72))
                _draw_ref_label(drw, rx + 5.0, frame.y1 + 14.0, label, "start", role)
        elif _is_finite_num(ref.get("slope")) and _is_finite_num(ref.get("intercept")):
            seg = _clip_linear_segment(frame, float(ref["slope"]), float(ref["intercept"]))
            if seg is not None:
                (x1, y1), (x2, y2) = seg
                px1, py1, px2, py2 = frame.x(x1), frame.y(y1), frame.x(x2), frame.y(y2)
                parts.append(svg_line(px1, py1, px2, py2, "ref", role=role, dash=dash, sw=1.2, op=0.68))
                _draw_ref_label(drw, px2 - 6.0, py2 + 14.0, label, "end", role)
    parts.append("</g>")


def _dominates(sx: float, sy: float, b: Mapping[str, Any], a: Mapping[str, Any]) -> bool:
    """Whether ``b`` is at least as good as ``a`` on both axes and better on one, better being the direction
    each axis names."""
    bx_, by_ = float(b["x"]), float(b["y"])
    ax_, ay_ = float(a["x"]), float(a["y"])
    return (sx * bx_ >= sx * ax_ and sy * by_ >= sy * ay_) and (sx * bx_ > sx * ax_ or sy * by_ > sy * ay_)


def _frontier(
    pts: list[dict[str, Any]], frame: PlotFrame, *, xconf: Mapping[str, Any], yconf: Mapping[str, Any]
) -> tuple[set[int], list[tuple[float, float]], list[tuple[float, float, float, float]], bool]:
    """The non-dominated frontier across feasible points as an ordered staircase."""
    sx = -1.0 if xconf.get("direction", "min") == "min" else 1.0
    sy = -1.0 if yconf.get("direction", "max") == "min" else 1.0
    feasible_idxs = [idx for idx, q in enumerate(pts) if q.get("feasible") is not False]
    has_recorded_front = any(bool(pts[idx].get("front")) for idx in feasible_idxs)

    nd_indices = {
        idx
        for idx in feasible_idxs
        if not any(j != idx and _dominates(sx, sy, pts[j], pts[idx]) for j in feasible_idxs)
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


def _outside_callout(
    drw: _ScatterDrawing,
    btxt: str,
    *,
    dx_dir: int,
    dy_dir: int,
    stair_segs: list[tuple[float, float, float, float]],
    cons_x: float | None,
) -> None:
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


_BASELINE_MARK_UNITS: float = 7.0


def _diamond_d(cx: float, cy: float, r: float) -> str:
    """The outline of a diamond centred at ``(cx, cy)``."""
    return f"M{cx:.1f},{cy - r:.1f} L{cx + r:.1f},{cy:.1f} L{cx:.1f},{cy + r:.1f} L{cx - r:.1f},{cy:.1f} Z"


def _draw_baseline(
    drw: _ScatterDrawing,
    *,
    stair_segs: list[tuple[float, float, float, float]],
    cons_x: float | None,
) -> bool:
    """The baseline marked inside the frame, or called out from the edge when it lies outside."""
    frame, cmap, parts, base = drw.frame, drw.cmap, drw.parts, drw.base
    if not (base and _is_finite_num(base.get("x")) and _is_finite_num(base.get("y"))):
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


def _render_one_point(
    q: Mapping[str, Any],
    *,
    cx: float,
    cy: float,
    r: float,
    idx: int,
    nd_indices: set[int],
    has_recorded_front: bool,
    group_map: Mapping[str, tuple[int, str]],
) -> tuple[str, str, bool]:
    """Return ``(layer_key, circle_svg, is_front)`` for one scatter point."""
    if q.get("feasible") is False:
        return "out-pts", svg_circle(cx, cy, r, "ringdot out-pt", stroke="faint", sw=1.4, op=0.65), False
    is_front = bool(q.get("front"))
    raw_g = q.get("group")
    g_info = group_map.get(raw_g.strip()) if (isinstance(raw_g, str) and raw_g.strip()) else None
    if g_info is not None:
        g_idx, g_role = g_info
        stroke = "primary" if is_front else "surface"
        sw = 2.0 if is_front else 1.0
        return f"group-{g_idx}", svg_circle(cx, cy, r, "dot", role=g_role, stroke=stroke, sw=sw, op=0.88), is_front
    if is_front and idx in nd_indices:
        return "front-pts", svg_circle(cx, cy, r, "dot", role="primary", stroke="surface", sw=1.3), True
    if is_front:
        return "front-pts", svg_circle(cx, cy, r, "ringdot", stroke="primary", sw=2.0), True
    stroke = str(q.get("role") or "dim") if not has_recorded_front else "dim"
    sw = 1.8 if not has_recorded_front else 1.6
    return "other-pts", svg_circle(cx, cy, r, "ringdot", stroke=stroke, sw=sw), False


def _draw_points(
    drw: _ScatterDrawing,
    *,
    nd_indices: set[int],
    has_recorded_front: bool,
) -> tuple[list[dict[str, Any]], list[str], list[str], int]:
    """Draw points into their layers (out-pts, group-N / other-pts, front-pts) and cluster labels.

    Returns the clusters to name (the front, then others up to ``LABEL_CAP``), the layers, each point's layer,
    and how many points are not named: the legend says so.
    """
    frame, pts, radii, group_map = drw.frame, drw.pts, drw.radii, drw.group_map
    clusters: list[dict[str, Any]] = []
    buckets: dict[str, list[str]] = {"out-pts": [], "other-pts": [], "front-pts": []}
    for g_idx, _ in group_map.values():
        buckets[f"group-{g_idx}"] = []
    point_layers: list[str] = []

    for idx, q in enumerate(pts):
        cx, cy = frame.x(float(q["x"])), frame.y(float(q["y"]))
        layer, markup, is_front = _render_one_point(
            q,
            cx=cx,
            cy=cy,
            r=radii[idx],
            idx=idx,
            nd_indices=nd_indices,
            has_recorded_front=has_recorded_front,
            group_map=group_map,
        )
        buckets[layer].append(markup)
        point_layers.append(layer)

        lbl_str = str(q.get("label") or q.get("id") or "")
        if not lbl_str or layer == "out-pts":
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

    front = sorted((cl for cl in clusters if cl["key"]), key=lambda c: c["cy"])[:LABEL_CAP]
    others = sorted((cl for cl in clusters if not cl["key"]), key=lambda c: c["cy"])[: max(0, LABEL_CAP - len(front))]
    named = {id(cl) for cl in front} | {id(cl) for cl in others}
    unlabelled = sum(len(cl["ids"]) for cl in clusters if id(cl) not in named)
    clusters = [cl for cl in clusters if id(cl) in named]

    order = ["out-pts", "other-pts", *(f"group-{g_idx}" for g_idx, _ in group_map.values()), "front-pts"]
    layers_html = [f'<g data-layer="{key}">{"".join(buckets[key])}</g>' for key in order if buckets[key]]
    return clusters, layers_html, point_layers, unlabelled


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
    refs = [dict(r) for r in (data.get("refs") or ()) if isinstance(r, Mapping)]
    xconf = {"label": data["x"]} if isinstance(data.get("x"), str) else dict(data.get("x") or {})
    yconf = {"label": data["y"]} if isinstance(data.get("y"), str) else dict(data.get("y") or {})

    xr, yr, at_most = _plot_ranges(pts, cons, base, refs)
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
    radii = _resolve_radii(pts)
    group_map = _resolve_groups(pts)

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
        parts=out,
        cmap=cmap,
        frame=frame,
        pts=pts,
        base=base,
        cons=cons,
        refs=refs,
        at_most=at_most,
        xconf=xconf,
        yconf=yconf,
        radii=radii,
        group_map=group_map,
    )

    for idx, q in enumerate(pts):
        cmap.add_marker_circle(frame.x(float(q["x"])), frame.y(float(q["y"])), radii[idx] + 1.0)

    cons_drawn, cons_x = _draw_constraint(drw, at_most=at_most)
    _draw_refs(drw)

    nd_indices, edge_pts, stair_segs, has_recorded_front = _frontier(pts, frame, xconf=xconf, yconf=yconf)
    base_inside = _draw_baseline(drw, stair_segs=stair_segs, cons_x=cons_x)

    if len(edge_pts) >= 2:
        out.append(
            '<g data-layer="front">'
            + svg_path(step_d(edge_pts, frame.x, frame.y), "ln glow", role="primary", sw=2.4)
            + "</g>"
        )

    clusters, layers_html, point_layers, unlabelled = _draw_points(
        drw, nd_indices=nd_indices, has_recorded_front=has_recorded_front
    )
    out.extend(layers_html)
    _place_point_labels(drw, clusters=clusters)

    out.append(
        hit_group(
            scatter_targets(
                frame,
                pts,
                x_name=str(xconf.get("label") or "x"),
                y_name=str(yconf.get("label") or "y"),
                point_layers=point_layers,
            )
        )
    )
    out.append("</svg>")

    has_ungrouped_front = any(
        q.get("feasible") is not False
        and bool(q.get("front"))
        and not (isinstance(q.get("group"), str) and q["group"].strip())
        for q in pts
    )
    has_out_pts = any(q.get("feasible") is False for q in pts)
    on_front_only = any(
        q.get("feasible") is not False and bool(q.get("front")) and idx not in nd_indices for idx, q in enumerate(pts)
    )
    baseline_label = None if not base else baseline_name(base.get("label")) + ("" if base_inside else "（在图外）")
    legend = _scatter_legend(
        has_recorded_front and (has_ungrouped_front or not group_map),
        on_front_only,
        has_out_pts,
        group_map,
        baseline_label,
        cons_drawn,
    )
    if unlabelled:
        legend.append(("dot" if group_map else "ring", "dim", f"另有 {unlabelled} 个候选，悬停看名称", None))
    return "".join(out), render_legend(legend)


__all__ = [
    "_scatter_legend",
    "render_scatter",
]
