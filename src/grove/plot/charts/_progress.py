"""The progress chart: a line for each series over the steps, with every attempt marked."""


from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from grove.plot.charts._card import render_legend
from grove.plot.charts._frame import CollisionMap, PlotFrame
from grove.plot.charts._numbers import decimals, fmt_axis_number, fmt_sig, nice_ticks, text_px_width
from grove.plot.charts._svg import (
    axis_title_with_direction,
    baseline_name,
    hit_group,
    line_d,
    step_d,
    svg_circle,
    svg_line,
    svg_path,
    svg_pill,
    svg_rect,
    svg_text,
    text_role,
)
from grove.plot.charts._targets import progress_targets
from grove.spec import COMPARISON_SERIES_PALETTE


@dataclass(frozen=True)
class _ProgressData:
    """The panel's arrays and axis configurations, each entry its own dict, ready to be scaled in place."""

    series: list[dict[str, Any]]
    attempts: list[list[Any]]
    xconf: dict[str, Any]
    yconf: dict[str, Any]
    bands: list[dict[str, Any]]
    marks: list[dict[str, Any]]
    stalls: list[dict[str, Any]]
    refs: list[dict[str, Any]]


@dataclass(frozen=True)
class _ProgressDrawing:
    """What every helper of the progress chart hands on: the elements under construction, the collision map, the
    frame, the panel's arrays, and the chart's settings."""

    parts: list[str]
    cmap: CollisionMap
    frame: PlotFrame
    series: list[dict[str, Any]]
    series_roles: list[str]
    xconf: dict[str, Any]
    yconf: dict[str, Any]
    bands: list[dict[str, Any]]
    marks: list[dict[str, Any]]
    stalls: list[dict[str, Any]]
    refs: list[dict[str, Any]]
    scaled_attempts: list[tuple[float, float | None]]
    dec: int
    tail: tuple[float, float] | None
    is_time: bool
    xlabel: str


def _series_roles(series: Sequence[Mapping[str, Any]]) -> list[str]:
    """The colour role of each series of a progress chart, in order.

    The series the method marks ``primary`` is the accent; a series with another role keeps it; the rest take
    turns in the comparison palette, in the order they are drawn. A series without points draws nothing and
    takes no colour, so it cannot shift the colours of the ones after it.
    """
    roles: list[str] = []
    palette_index = 0
    for s in series:
        if s.get("role") == "primary":
            roles.append("primary")
        elif s.get("role"):
            roles.append(str(s["role"]))
        elif s["points"]:
            roles.append(COMPARISON_SERIES_PALETTE[palette_index % len(COMPARISON_SERIES_PALETTE)])
            palette_index += 1
        else:
            roles.append("dim")
    return roles


def _progress_legend(
    data: Mapping[str, Any],
    scaled_attempts: Sequence[tuple[float, float | None]],
    named_series: Sequence[tuple[Mapping[str, Any], str]],
    refs: Sequence[Mapping[str, Any]],
    marks: Sequence[Mapping[str, Any]],
) -> list[tuple[str, str, str, str | None]]:
    """What the lines, rings and dashes of a progress chart mean: an entry for each thing drawn.

    ``named_series`` is each series with the colour role it is drawn in (``_series_roles``).
    """
    items: list[tuple[str, str, str, str | None]] = []
    if scaled_attempts:
        items.append(("ring", "dim", str(data.get("attempts_label") or "每次尝试"), "attempts"))
        if any(ay is None for _, ay in scaled_attempts):
            items.append(("cross", "faint", "失败的尝试", None))
    for s_idx, (series, role) in enumerate(named_series):
        name = str(series.get("name") or series.get("id") or f"系列 {s_idx + 1}")
        items.append(("line", role, name, f"series-{s_idx}"))
    items.extend(_ref_legend_item(r_idx, r) for r_idx, r in enumerate(refs))
    if marks:
        items.append(("dot", "amber", "关键标记", "marks"))
    return items


def _ref_legend_item(r_idx: int, ref: Mapping[str, Any]) -> tuple[str, str, str, str | None]:
    """A reference line's entry in the legend; the baseline's names it as that."""
    if ref.get("role") == "baseline":
        return "dash", "baseline", baseline_name(ref.get("label")), f"ref-{r_idx}"
    return "dash", str(ref.get("role") or "dim"), str(ref.get("label") or "参考线"), f"ref-{r_idx}"


def _panel_arrays(data: Mapping[str, Any]) -> _ProgressData:
    """Everything the panel carries as arrays and axis configurations, each entry its own dict."""
    return _ProgressData(
        series=[dict(s) for s in (data.get("series") or ())],
        attempts=[list(a) for a in (data.get("attempts") or ())],
        xconf={"label": data["x"]} if isinstance(data.get("x"), str) else dict(data.get("x") or {}),
        yconf={"label": data["y"]} if isinstance(data.get("y"), str) else dict(data.get("y") or {}),
        bands=[dict(b) for b in (data.get("bands") or ())],
        marks=[dict(m) for m in (data.get("marks") or ())],
        stalls=[dict(st) for st in (data.get("stalls") or ())],
        refs=[dict(r) for r in (data.get("refs") or ())],
    )


def _raw_points(pd: _ProgressData) -> tuple[list[tuple[float, float]], list[float]]:
    """Every finite point of every series and every succeeded attempt, and the x of every failed attempt."""
    raw_pts = [
        (float(pt[0]), float(pt[1]))
        for s in pd.series
        for pt in (s.get("points") or ())
        if len(pt) >= 2 and pt[1] is not None
    ]
    raw_pts += [(float(a[0]), float(a[1])) for a in pd.attempts if len(a) >= 2 and a[1] is not None]
    failed_xs = [float(a[0]) for a in pd.attempts if len(a) >= 2 and a[1] is None]
    return raw_pts, failed_xs


def _apply_time_scale(pd: _ProgressData, *, raw_pts: list[tuple[float, float]],
                      failed_xs: list[float]) -> tuple[bool, float, list[tuple[float, float | None]],
                                                       list[tuple[float, float]]]:
    """Scale every x to seconds when the axis is a time long enough to read in minutes, in place where the
    entry is a dict.

    Whether it scaled, the divisor, the scaled attempts and the scaled points come back.
    """
    is_time = pd.xconf.get("kind") == "time" or pd.xconf.get("unit") == "s"
    max_raw_x = max([p[0] for p in raw_pts] + failed_xs) if (raw_pts or failed_xs) else 1.0
    xdiv = 60.0 if (is_time and max_raw_x >= 120.0) else 1.0

    for s in pd.series:
        s["points"] = [(float(pt[0]) / xdiv, float(pt[1])) for pt in (s.get("points") or ())]
    scaled_attempts = [(float(a[0]) / xdiv, None if a[1] is None else float(a[1])) for a in pd.attempts if len(a) >= 2]
    pts = [(x / xdiv, y) for x, y in raw_pts]
    for b in pd.bands:
        b["from"], b["to"] = float(b["from"]) / xdiv, float(b["to"]) / xdiv
    for m in pd.marks:
        m["x"], m["y"] = float(m["x"]) / xdiv, float(m["y"])
    for st in pd.stalls:
        st["from"], st["to"], st["at"] = float(st["from"]) / xdiv, float(st["to"]) / xdiv, float(st["at"])
    return is_time, xdiv, scaled_attempts, pts


def _x_axis_label(xconf: dict[str, Any], *, is_time: bool, xdiv: float) -> str:
    """The x axis's label, naming the unit when a time axis scaled to minutes or seconds."""
    xlabel = str(xconf.get("label") or "")
    if is_time and not any(tok in xlabel for tok in ("分钟", "秒", "小时", "min", "sec")):
        xlabel = f"{xlabel}（{'分钟' if xdiv == 60.0 else '秒'}）" if xlabel else ("分钟" if xdiv == 60.0 else "秒")
    return xlabel


def _x_range(xconf: dict[str, Any], *, pts: list[tuple[float, float]],
             scaled_attempts: list[tuple[float, float | None]]) -> tuple[float, float]:
    """The ends of the x axis: the configured range, else the drawn x values with a step of room."""
    all_xs = [p[0] for p in pts] + [ax for ax, _ in scaled_attempts]
    if xconf.get("range") and len(xconf["range"]) == 2:
        return (float(xconf["range"][0]), float(xconf["range"][1]))
    x_lo = min(all_xs) if all_xs else 0.0
    x_hi = max(all_xs) if all_xs else 1.0
    return (x_lo, x_hi if x_hi > x_lo else x_lo + 1.0)


def _y_range(yconf: dict[str, Any], *, pts: list[tuple[float, float]],
             refs: list[dict[str, Any]]) -> tuple[tuple[float, float] | None, tuple[float, float]]:
    """The ends of the y axis and where a broken-axis tail begins, from the config or the drawn values."""
    raw_tail = yconf.get("tail")
    tail = (float(raw_tail[0]), float(raw_tail[1])) if (raw_tail and len(raw_tail) == 2) else None

    all_ys = [p[1] for p in pts] + [float(r["value"]) for r in refs if isinstance(r.get("value"), (int, float))]
    main_ys = [v for v in all_ys if tail is None or v <= tail[0]]
    if not main_ys:
        main_ys = all_ys or [0.0, 1.0]
    y_min, y_max = min(main_ys), max(main_ys)
    y_pad = (y_max - y_min) * 0.10 or abs(y_max) * 0.06 or 1.0

    if yconf.get("range") and len(yconf["range"]) == 2:
        yr = (float(yconf["range"][0]), float(yconf["range"][1]))
    else:
        lo_y = y_min - y_pad
        if y_min >= 0.0 and lo_y < 0.0:
            lo_y = 0.0
        yr = (lo_y, y_max + y_pad)
    return tail, yr


def _register_markers(drw: _ProgressDrawing) -> None:
    """Reserve all series endpoints, attempt rings, and mark dots before any label is placed."""
    frame, cmap = drw.frame, drw.cmap
    for ax, ay in drw.scaled_attempts:
        if ay is not None:
            cmap.add_marker_circle(frame.x(ax), frame.y(ay), 3.6)
    for s in drw.series:
        if s.get("role") == "primary" and s["points"]:
            ep = s["points"][-1]
            cmap.add_marker_circle(frame.x(ep[0]), frame.y(ep[1]), 5.2)
    for m in drw.marks:
        in_main = frame.yr[0] <= m["y"] <= frame.yr[1]
        in_tail = drw.tail is not None and drw.tail[0] < m["y"] <= drw.tail[1]
        if in_main or in_tail:
            cmap.add_marker_circle(frame.x(m["x"]), frame.y(m["y"]), 4.8)


def _draw_bands(drw: _ProgressDrawing) -> None:
    """Each stage band behind the curves (alternating primary and amber when no role is named), labelled above."""
    frame, cmap, parts = drw.frame, drw.cmap, drw.parts
    for b_idx, b in enumerate(drw.bands):
        bx0 = max(frame.x0, min(frame.x1, frame.x(b["from"])))
        bx1 = max(frame.x0, min(frame.x1, frame.x(b["to"])))
        role = str(b.get("role") or ("primary" if b_idx % 2 == 0 else "amber"))
        band_rect = svg_rect(bx0, frame.y1 - 20.0, max(0.0, bx1 - bx0), frame.y0 - frame.y1 + 20.0, role=role, op=0.07)
        parts.append(band_rect)
        parts.append(svg_line(bx0, frame.y1 - 20.0, bx0, frame.y0, "ref", role=role, dash="2 4", sw=1.2, op=0.5))
        if b.get("label"):
            lbl = str(b["label"])
            pw = max(56.0, text_px_width(lbl, font_px=11.0) + 20.0)
            cx = max(frame.x0 + pw / 2.0, min(frame.x1 - pw / 2.0, (bx0 + bx1) / 2.0))
            cy = frame.y1 - 22.0
            if cmap.collision_cost((cx - pw / 2.0, cy - 11.0, cx + pw / 2.0, cy + 11.0)) > 1.0:
                cy = max(13.0, cy - 22.0)
            cmap.add_reserved_box(cx - pw / 2.0, cy - 11.0, cx + pw / 2.0, cy + 11.0, as_label=True)
            parts.append(svg_pill(cx, cy, lbl, role, width=pw))


def _draw_tail_ticks(drw: _ProgressDrawing) -> None:
    """The ticks of the broken-axis tail, each named after the reference line it repeats, then the break marks."""
    frame, cmap, parts, yconf, tail, refs, dec = drw.frame, drw.cmap, drw.parts, drw.yconf, drw.tail, drw.refs, drw.dec
    raw_tail_ticks = yconf.get("tail_ticks") or [tail[1]]
    last_ty = -1e9
    for tv in raw_tail_ticks:
        val_f = float(tv)
        ty = frame.y(val_f)
        if abs(ty - last_ty) < 15.0:
            continue
        last_ty = ty
        parts.append(svg_line(frame.x0, ty, frame.x1, ty, "gl", dash="2 5"))
        named = next(
            (str(r["label"]) for r in refs if abs(float(r["value"]) - val_f) <= max(1e-9, abs(val_f) * 1e-3)),
            "",
        )
        tick_lbl = fmt_axis_number(val_f, dec) + (f" · {named}" if named else "")
        box = cmap.text_box(frame.x0 - 10.0, ty + 4.0, tick_lbl, anchor="end")
        cmap.add_reserved_box(*box, as_label=True)
        parts.append(svg_text(frame.x0 - 10.0, ty + 4.0, tick_lbl, "tk", "end"))
    parts.append(frame.render_break_marks())


def _draw_axes(drw: _ProgressDrawing) -> None:
    """The y grid and baseline, the tail ticks of a broken axis, the x ticks, and both axis titles."""
    frame, cmap, parts, yconf = drw.frame, drw.cmap, drw.parts, drw.yconf
    parts.append(frame.render_ygrid(nice_ticks(frame.yr[0], frame.yr[1], 5), drw.dec, cmap))
    parts.append(frame.render_base())

    if drw.tail is not None:
        _draw_tail_ticks(drw)

    if drw.is_time:
        xt = nice_ticks(frame.xr[0], frame.xr[1], 6)
        x_dec = decimals(frame.xr[0], frame.xr[1]) if frame.xr[1] < 10.0 else 0
        parts.append(frame.render_xticks(xt, x_dec, cmap))
    else:
        cnt = min(10, max(1, round(frame.xr[1] - frame.xr[0])))
        xt = nice_ticks(frame.xr[0], frame.xr[1], cnt, integer=True)
        parts.append(frame.render_xticks(xt, 0, cmap))

    parts.append(
        frame.render_titles(
            cmap,
            y_title=axis_title_with_direction(yconf),
            x_title=drw.xlabel,
            lift=34.0 if drw.bands else 0.0,
        )
    )


def _primary_endpoint(drw: _ProgressDrawing) -> tuple[tuple[float, float] | None, str]:
    """The primary series' last value written large at the right edge, its spot reserved before other labels.

    The value and its markup come back; the markup rides inside the primary series' own layer.
    """
    frame, cmap, series, dec = drw.frame, drw.cmap, drw.series, drw.dec
    primary_end: tuple[float, float] | None = None
    for s in series:
        if s.get("role") == "primary" and s["points"]:
            primary_end = s["points"][-1]

    if primary_end is None:
        return primary_end, ""
    ex, ey = frame.x(primary_end[0]), frame.y(primary_end[1])
    # Written the way the axis writes its ticks, so the two read against each other
    end_txt = fmt_axis_number(primary_end[1], dec)
    end_box = cmap.text_box(frame.x1 + 12.0, ey + 5.0, end_txt, anchor="start", font_px=16.0, mono=False)
    cmap.add_reserved_box(*end_box, as_label=True)
    cmap.add_marker_circle(ex, ey, 5.0)
    # The last value stands in the accent's ink colour, which keeps 4.5:1 on the surface (the accent itself
    # does not)
    endpoint_svg = svg_circle(ex, ey, 5.0, "dot glow", role="primary") + svg_text(
        frame.x1 + 12.0, ey + 5.0, end_txt, "big", "start", role=text_role("primary")
    )
    return primary_end, endpoint_svg


def _draw_refs(drw: _ProgressDrawing) -> None:
    """Each reference line across the frame, its label at the first of three offsets that covers nothing.

    The baseline of the run (``role: "baseline"``) is dashed in its own colour and says so.
    """
    frame, cmap, parts, refs, tail = drw.frame, drw.cmap, drw.parts, drw.refs, drw.tail
    for r_idx, r in enumerate(refs):
        rv = float(r["value"])
        if tail is not None and rv > tail[0]:
            continue
        ry = frame.y(rv)
        role = str(r.get("role") or "dim")
        is_baseline = role == "baseline"
        role_attr = ' data-role="baseline"' if is_baseline else ""
        parts.append(
            f'<g data-layer="ref-{r_idx}"{role_attr}>'
            + svg_line(frame.x0, ry, frame.x1, ry, "ref", role=role, dash=str(r.get("dash") or "6 4"), sw=1.4, op=0.75)
        )
        name = baseline_name(r.get("label")) if is_baseline else str(r.get("label") or "")
        ref_lbl = f"{name} {fmt_sig(rv)}".strip()
        cand_ys = (ry - 10.0, ry + 16.0, ry - 21.0)
        chosen_y = cand_ys[0]
        for cy in cand_ys:
            b = cmap.text_box(frame.x1 - 4.0, cy, ref_lbl, anchor="end")
            if cmap.collision_cost(b) < 1.0:
                chosen_y = cy
                break
        cmap.add_reserved_box(*cmap.text_box(frame.x1 - 4.0, chosen_y, ref_lbl, anchor="end"), as_label=True)
        parts.append(svg_text(frame.x1 - 4.0, chosen_y, ref_lbl, "ann", "end", role=role) + "</g>")


def _draw_attempts(drw: _ProgressDrawing) -> None:
    """Every attempt: a hollow ring when it produced a value, one merged `×` at the base per failed cluster."""
    if not drw.scaled_attempts:
        return
    frame, cmap, parts = drw.frame, drw.cmap, drw.parts
    att_parts: list[str] = ['<g data-layer="attempts">']
    seen_fail_px: list[float] = []
    for ax, ay in drw.scaled_attempts:
        px = frame.x(ax)
        if ay is None:
            if any(abs(px - prev) < 9.0 for prev in seen_fail_px):
                continue
            seen_fail_px.append(px)
            fy = frame.y0 - 6.0
            fbox = cmap.text_box(px, fy, "×", anchor="middle", font_px=12.0)
            if cmap.collision_cost(fbox) < 2.0:
                cmap.add_reserved_box(*fbox, as_label=True)
                att_parts.append(svg_text(px, fy, "×", "val", "middle", role="faint", size=12.0))
        else:
            att_parts.append(svg_circle(px, frame.y(ay), 3.4, "ringdot", stroke="dim", sw=1.6))
    att_parts.append("</g>")
    parts.append("".join(att_parts))


def _draw_series(drw: _ProgressDrawing, *, primary_end: tuple[float, float] | None, endpoint_svg: str) -> None:
    """Each series' curve in its own layer, the primary one ending in the large last value."""
    frame, cmap, parts, series_roles = drw.frame, drw.cmap, drw.parts, drw.series_roles
    for s_idx, s in enumerate(drw.series):
        pts_s = s["points"]
        if not pts_s:
            continue
        role = series_roles[s_idx]
        is_primary = role == "primary"
        is_line = s.get("draw") == "line"

        drawer = line_d if is_line else step_d
        curve = svg_path(
            drawer(pts_s, frame.x, frame.y),
            "ln glow" if is_primary else "ln",
            role=role,
            sw=3.0 if is_primary else 1.7,
            op=None if is_primary else 0.85,
            dash=s.get("dash"),
        )
        has_ep = is_primary and primary_end == pts_s[-1]
        dots_parts: list[str] = []
        if is_primary and is_line and not drw.scaled_attempts and 2 <= len(pts_s) <= 32:
            for pt in pts_s[:-1] if has_ep else pts_s:
                cx, cy = frame.x(pt[0]), frame.y(pt[1])
                cmap.add_marker_circle(cx, cy, 2.5)
                dots_parts.append(svg_circle(cx, cy, 2.5, "dot", role=role))
        dots = "".join(dots_parts)
        ep = endpoint_svg if has_ep else ""
        parts.append(f'<g data-layer="series-{s_idx}">{curve}{dots}{ep}</g>')


def _draw_marks(drw: _ProgressDrawing) -> None:
    """Each event mark as a dot, its label in a pill on the side it prefers, tied on with a hairline."""
    if not drw.marks:
        return
    frame, cmap, parts, marks, tail = drw.frame, drw.cmap, drw.parts, drw.marks, drw.tail
    mk_parts: list[str] = ['<g data-layer="marks">']
    for m in marks:
        in_main = frame.yr[0] <= m["y"] <= frame.yr[1]
        in_tail = tail is not None and tail[0] < m["y"] <= tail[1]
        if not (in_main or in_tail):
            continue
        mx, my = frame.x(m["x"]), frame.y(m["y"])
        role = str(m.get("role") or "amber")
        mk_parts.append(svg_circle(mx, my, 4.5, "dot", role=role, stroke="surface", sw=1.4))
        if m.get("label"):
            lbl = str(m["label"])
            pw = max(32.0, text_px_width(lbl, font_px=11.0) + 18.0)
            px, py = cmap.place_pill(
                mx,
                my,
                pw,
                22.0,
                prefer_up=bool(m.get("up", True)),
                bounds=(frame.x0 + 2.0, frame.x1 - 2.0, 14.0, frame.y0 - 12.0),
            )
            y_start = my - 6.0 if py < my else my + 6.0
            y_end = py + 11.0 if py < my else py - 11.0
            mk_parts.append(svg_line(mx, y_start, px, y_end, "ref", role=role, sw=1.1, op=0.55))
            mk_parts.append(svg_pill(px, py, lbl, role, width=pw))
    mk_parts.append("</g>")
    parts.append("".join(mk_parts))


def _draw_stalls(drw: _ProgressDrawing) -> None:
    """Each stall as a bracket over (or under) its stretch, labelled where the label covers nothing."""
    frame, cmap, parts = drw.frame, drw.cmap, drw.parts
    for st in drw.stalls:
        sy = frame.y(st["at"])
        up = bool(st.get("up", True))
        xa, xb = frame.x(st["from"]), frame.x(st["to"])
        tick = 6.0 if up else -6.0
        parts.append(
            svg_path(f"M{xa:.1f},{sy + tick:.1f} V{sy:.1f} H{xb:.1f} V{sy + tick:.1f}", "ref", role="dim", sw=1.3)
        )
        if st.get("label"):
            lbl = str(st["label"])
            tx = (xa + xb) / 2.0
            ty = sy - 10.0 if up else sy + 18.0
            box = cmap.text_box(tx, ty, lbl, anchor="middle", font_px=11.5)
            if cmap.collision_cost(box) > 1.0:
                ty = sy + 18.0 if up else sy - 10.0
                box = cmap.text_box(tx, ty, lbl, anchor="middle", font_px=11.5)
            cmap.add_reserved_box(*box, as_label=True)
            parts.append(svg_text(tx, ty, lbl, "note", "middle", role="dim"))


def render_progress(data: Mapping[str, Any], width: int = 860, height: int = 320) -> tuple[str, str]:
    pd = _panel_arrays(data)
    raw_pts, failed_xs = _raw_points(pd)

    if not raw_pts and not pd.xconf.get("range"):
        return '<div class="empty">暂无可绘制的评分数据</div>', ""

    is_time, xdiv, scaled_attempts, pts = _apply_time_scale(pd, raw_pts=raw_pts, failed_xs=failed_xs)
    xlabel = _x_axis_label(pd.xconf, is_time=is_time, xdiv=xdiv)
    xr = _x_range(pd.xconf, pts=pts, scaled_attempts=scaled_attempts)
    tail, yr = _y_range(pd.yconf, pts=pts, refs=pd.refs)

    top_margin = 62 if pd.bands else 30
    frame = PlotFrame(width, height, (top_margin, 86, 44, 72), xr, yr, tail=tail)
    cmap = CollisionMap(width, height)
    out: list[str] = [frame.open_svg()]
    drw = _ProgressDrawing(
        parts=out, cmap=cmap, frame=frame, series=pd.series, series_roles=_series_roles(pd.series),
        xconf=pd.xconf, yconf=pd.yconf, bands=pd.bands, marks=pd.marks, stalls=pd.stalls, refs=pd.refs,
        scaled_attempts=scaled_attempts, dec=decimals(frame.yr[0], frame.yr[1]), tail=tail,
        is_time=is_time, xlabel=xlabel,
    )

    _register_markers(drw)
    _draw_bands(drw)
    _draw_axes(drw)

    primary_end, endpoint_svg = _primary_endpoint(drw)
    _draw_refs(drw)
    _draw_attempts(drw)
    _draw_series(drw, primary_end=primary_end, endpoint_svg=endpoint_svg)
    _draw_marks(drw)
    _draw_stalls(drw)

    # Pointer targets for the tooltip of the page: every attempt and every point of every series
    out.append(hit_group(progress_targets(
        frame, scaled_attempts, pd.series,
        axes=(drw.xlabel or "x", str(pd.yconf.get("label") or "y")),
        attempts_label=str(data.get("attempts_label") or "每次尝试"),
    )))

    out.append("</svg>")

    return "".join(out), render_legend(
        _progress_legend(data, scaled_attempts, list(zip(pd.series, drw.series_roles, strict=True)), pd.refs, pd.marks)
    )


__all__ = [
    "_progress_legend",
    "_series_roles",
    "render_progress",
]
