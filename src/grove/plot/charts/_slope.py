"""The slope chart: where each row moves from one measure to another."""


from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from grove.plot.charts._card import render_legend
from grove.plot.charts._conf import axis_conf, conf_range, finite
from grove.plot.charts._frame import CollisionMap, PlotFrame
from grove.plot.charts._numbers import decimals, fmt_sig, nice_ticks, text_px_width
from grove.plot.charts._svg import LANE_PALETTE, hit_circle, hit_group, svg_circle, svg_path, svg_text
from grove.plot.charts._text import place_text, reserve_polyline
from grove.plot.tokens import token_color


@dataclass(frozen=True)
class _SlopeDrawing:
    """What every helper of the slope chart hands on: the elements under construction, the collision map, the
    frame, the panel's data, and the rows drawn."""

    parts: list[str]
    cmap: CollisionMap
    frame: PlotFrame
    data: Mapping[str, Any]
    rows: list[tuple[dict[str, Any], tuple[float, float], tuple[float, float]]]


def _pair_values(v: Any) -> tuple[float, float] | None:
    """A from/to cell as two numbers, or None when it does not carry two finite values."""
    if isinstance(v, Sequence) and not isinstance(v, (str, bytes)) and len(v) >= 2:
        a, b = finite(v[0]), finite(v[1])
        if a is not None and b is not None:
            return (a, b)
    return None


def _collect_rows(data: Mapping[str, Any]) -> list[tuple[dict[str, Any], tuple[float, float], tuple[float, float]]]:
    """The rows that have both a from and a to pair of finite numbers."""
    rows: list[tuple[dict[str, Any], tuple[float, float], tuple[float, float]]] = []
    for r in data.get("rows") or ():
        if not isinstance(r, Mapping):
            continue
        a, b = _pair_values(r.get("from")), _pair_values(r.get("to"))
        if a is not None and b is not None:
            rows.append((dict(r), a, b))
    return rows


def _air_padded(lo_v: float, hi_v: float) -> tuple[float, float]:
    """A value range widened a little, so end circles never sit against the frame."""
    if hi_v <= lo_v:
        hi_v = lo_v + (abs(lo_v) * 0.1 or 1.0)
    pad = (hi_v - lo_v) * 0.04
    return (lo_v - pad, hi_v + pad)


def _value_ranges(
    rows: list[tuple[dict[str, Any], tuple[float, float], tuple[float, float]]],
    xconf: Mapping[str, Any],
    yconf: Mapping[str, Any],
    shared: tuple[float, float] | None,
) -> tuple[float, float, float, float]:
    """The ends of both axes: a configured range, else the shared range, else the data with air."""
    xs_v = [v for _, a, b in rows for v in (a[0], b[0])]
    ys_v = [v for _, a, b in rows for v in (a[1], b[1])]
    xlo, xhi = _air_padded(*(conf_range(xconf) or shared or (min(xs_v), max(xs_v))))
    ylo, yhi = _air_padded(*(conf_range(yconf) or shared or (min(ys_v), max(ys_v))))
    return xlo, xhi, ylo, yhi


def _register_geometry(drw: _SlopeDrawing) -> list[tuple[dict[str, Any], float, float, float, float, str]]:
    """Reserve every endpoint and shaft before any free-floating label is placed, and remember where they sit."""
    frame, cmap = drw.frame, drw.cmap
    geo: list[tuple[dict[str, Any], float, float, float, float, str]] = []
    for i, (r, (ax_, ay_), (bx_, by_)) in enumerate(drw.rows):
        role = str(r.get("role") or ("primary" if r.get("primary") else LANE_PALETTE[i % len(LANE_PALETTE)]))
        px, py, ex, ey = frame.x(ax_), frame.y(ay_), frame.x(bx_), frame.y(by_)
        cmap.add_marker_circle(px, py, 8.0, pad=3.0)
        cmap.add_marker_circle(ex, ey, 7.0, pad=3.0)
        reserve_polyline(cmap, [(px, py), (ex, ey)])
        geo.append((r, px, py, ex, ey, role))
    return geo


def _label_along_diagonal(drw: _SlopeDrawing, d_lbl: str, *, d_lo: float, d_hi: float, ang: float) -> None:
    """The diagonal's label laid along the line, at the fraction of it where the text covers least."""
    frame, cmap, parts = drw.frame, drw.cmap, drw.parts
    tw_d = text_px_width(d_lbl, font_px=11.0)
    cos_a, sin_a = math.cos(math.radians(ang)), math.sin(math.radians(ang))
    best_d: tuple[float, float, tuple[float, float, float, float]] | None = None
    best_cost = float("inf")
    for frac in (0.74, 0.62, 0.86, 0.5, 0.38, 0.26):
        dv = d_lo + (d_hi - d_lo) * frac
        tx, ty = frame.x(dv) + 6.0, frame.y(dv) + 16.0
        corners = [(0.0, -10.5), (tw_d, -10.5), (0.0, 3.5), (tw_d, 3.5)]
        rx_ = [tx + cx_ * cos_a - cy_ * sin_a for cx_, cy_ in corners]
        ry_ = [ty + cx_ * sin_a + cy_ * cos_a for cx_, cy_ in corners]
        box = (min(rx_), min(ry_), max(rx_), max(ry_))
        cost = cmap.collision_cost(box)
        if cost < best_cost:
            best_cost, best_d = cost, (tx, ty, box)
        if cost < 0.8:
            break
    if best_d is not None:
        cmap.add_reserved_box(*best_d[2], as_label=True)
        parts.append(svg_text(best_d[0], best_d[1], d_lbl, "lab", "start", rot=ang))


def _draw_region_label(drw: _SlopeDrawing, *, x_a: float, y_b: float) -> None:
    """The `gets better` note in the corner the diagonal opens towards the origin."""
    reg_lbl = str(drw.data.get("region_label") or "变好 ↗")
    tx, ty, anc = place_text(
        drw.cmap,
        x_a + 8.0,
        y_b + 16.0,
        reg_lbl,
        [
            (0.0, 0.0, "start"),
            (0.0, 16.0, "start"),
            (0.0, 32.0, "start"),
            (40.0, 0.0, "start"),
            (80.0, 0.0, "start"),
        ],
    )
    drw.parts.append(svg_text(tx, ty, reg_lbl, "lab", anc, role="good"))


def _draw_diagonal(drw: _SlopeDrawing) -> None:
    """The y = x line tinted on the better side, its label laid along it, and the region note beside it.

    The diagonal runs over the band both axes share, which the frame carries as its value ranges.
    """
    frame, parts, data = drw.frame, drw.parts, drw.data
    d_lo, d_hi = max(frame.xr[0], frame.yr[0]), min(frame.xr[1], frame.yr[1])
    if not (data.get("diagonal", True) and d_hi > d_lo):
        return
    x_a, y_a, x_b, y_b = frame.x(d_lo), frame.y(d_lo), frame.x(d_hi), frame.y(d_hi)
    parts.append(
        f'<polygon points="{x_a:.1f},{y_a:.1f} {x_b:.1f},{y_b:.1f} {x_a:.1f},{y_b:.1f}"'
        f' style="fill:{token_color("good")};fill-opacity:.05"/>'
    )
    parts.append(svg_path(f"M{x_a:.1f},{y_a:.1f} L{x_b:.1f},{y_b:.1f}", "ref", role="dim", dash="5 5", op=0.6))
    ang = -math.degrees(math.atan2(y_a - y_b, x_b - x_a))
    d_lbl = str(data.get("diagonal_label") or "y = x")
    _label_along_diagonal(drw, d_lbl, d_lo=d_lo, d_hi=d_hi, ang=ang)
    _draw_region_label(drw, x_a=x_a, y_b=y_b)


def _draw_shafts(drw: _SlopeDrawing, *, geo: list[tuple[dict[str, Any], float, float, float, float, str]]) -> None:
    """Each row's shortened shaft with its arrowhead, and the two circles that mark its ends."""
    coral = token_color("coral")
    for _r, px, py, ex, ey, role in geo:
        seg_len = math.hypot(ex - px, ey - py) or 1.0
        ux, uy = (ex - px) / seg_len, (ey - py) / seg_len
        if seg_len > 24.0:
            sx_, sy_, tx_, ty_ = px + ux * 11.0, py + uy * 11.0, ex - ux * 11.0, ey - uy * 11.0
            drw.parts.append(
                svg_path(f"M{sx_:.1f},{sy_:.1f} L{tx_:.1f},{ty_:.1f}", "ln", role="coral", sw=1.8, op=0.85)
            )
            a = math.degrees(math.atan2(uy, ux))
            drw.parts.append(
                f'<path d="M-9 -5.2 L1.5 0 L-9 5.2 Z" class="head" style="fill:{coral}"'
                f' transform="translate({tx_:.1f} {ty_:.1f}) rotate({a:.1f})"/>'
            )
        drw.parts.append(svg_circle(px, py, 8.0, "ring2", stroke=role, sw=3.0))
        drw.parts.append(svg_circle(ex, ey, 7.0, "dot", role=role, op=0.85))


def _draw_row_labels(drw: _SlopeDrawing, *, geo: list[tuple[dict[str, Any], float, float, float, float, str]]) -> None:
    """Each row's name beside its start circle, below it when the row says so."""
    cmap = drw.cmap
    for r, px, py, _ex, _ey, role in geo:
        lbl = str(r.get("label") or "")
        if not lbl:
            continue
        below = bool(r.get("label_below"))
        cands = [
            (-14.0, 22.0 if below else -14.0, "end"),
            (-14.0, -14.0 if below else 22.0, "end"),
            (14.0, -14.0, "start"),
            (14.0, 22.0, "start"),
            (0.0, -18.0, "middle"),
            (0.0, 28.0, "middle"),
            (-18.0, 4.0, "end"),
            (-14.0, -30.0, "end"),
        ]
        tx, ty, anc = place_text(cmap, px, py, lbl, cands, font_px=12.0)
        drw.parts.append(svg_text(tx, ty, lbl, "val", anc, role=role, size=12.0))


def render_slope(data: Mapping[str, Any], width: int = 560, height: int = 340) -> tuple[str, str] | None:
    rows = _collect_rows(data)
    if not rows:
        return None

    xconf, yconf = axis_conf(data.get("x")), axis_conf(data.get("y"))
    shared = conf_range({"range": data.get("range")})
    xlo, xhi, ylo, yhi = _value_ranges(rows, xconf, yconf, shared)

    w, h = max(420, int(width)), max(260, int(height))
    frame = PlotFrame(w, h, (30, 22, 48, 56), (xlo, xhi), (ylo, yhi))
    cmap = CollisionMap(w, h)
    out: list[str] = [
        frame.open_svg(),
        frame.render_ygrid(nice_ticks(ylo, yhi, 5), decimals(ylo, yhi), cmap),
        frame.render_xticks(nice_ticks(xlo, xhi, 5), decimals(xlo, xhi), cmap),
        frame.render_base(),
        frame.render_titles(cmap, y_title=str(yconf.get("label") or ""), x_title=str(xconf.get("label") or "")),
    ]
    drw = _SlopeDrawing(parts=out, cmap=cmap, frame=frame, data=data, rows=rows)

    geo = _register_geometry(drw)
    _draw_diagonal(drw)
    _draw_shafts(drw, geo=geo)
    _draw_row_labels(drw, geo=geo)

    hits: list[str] = []
    from_lbl = str(data.get("from_label") or "前")
    to_lbl = str(data.get("to_label") or "后")
    for (r, (ax_, ay_), (bx_, by_)), (_r2, px, py, ex, ey, _role) in zip(rows, geo, strict=True):
        nid_raw = r.get("node") or r.get("id")
        nid = nid_raw.strip() if isinstance(nid_raw, str) and nid_raw.strip() else None
        lbl = str(r.get("label") or "")
        tip = (
            f"{lbl}\n{from_lbl} ({fmt_sig(ax_, 4)}, {fmt_sig(ay_, 4)})"
            f"\n{to_lbl} ({fmt_sig(bx_, 4)}, {fmt_sig(by_, 4)})"
        )
        hits.append(hit_circle(px, py, tip, node=nid))
        hits.append(hit_circle(ex, ey, tip, node=nid))
    out.append(hit_group(hits))
    out.append("</svg>")
    return "".join(out), render_legend(
        [
            ("ring", "ink", from_lbl, None),
            ("dot", "ink3", to_lbl, None),
        ]
    )


__all__ = [
    "render_slope",
]
