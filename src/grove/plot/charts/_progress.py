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
    esc,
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
from grove.plot.charts._text import fit_text
from grove.spec import COMPARISON_SERIES_PALETTE


def _clean_node(raw: Any) -> str | None:
    if isinstance(raw, str):
        text = raw.strip()
        return text or None
    return None


@dataclass(frozen=True)
class _Milestone:
    """Resolved milestone marker in scaled coordinates."""

    x: float
    y: float
    gain: float
    node: str | None
    label: str
    delta_text: str
    role: str
    series_key: tuple[int, int] | None
    is_latest: bool = False


@dataclass(frozen=True)
class _ProgressData:
    """The panel's arrays and axis configurations, each entry its own dict, ready to be scaled in place."""

    series: list[dict[str, Any]]
    attempts: list[list[Any]]
    attempt_nodes: list[str | None]
    milestones: list[dict[str, Any]]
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
    attempt_nodes: list[str | None]
    milestones: list[_Milestone]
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
    raw_att_nodes = data.get("attempt_nodes")
    explicit_att_nodes = (
        [_clean_node(n) for n in raw_att_nodes]
        if isinstance(raw_att_nodes, Sequence) and not isinstance(raw_att_nodes, (str, bytes))
        else []
    )
    attempts = [list(a) for a in (data.get("attempts") or ())]
    att_nodes: list[str | None] = []
    for idx, att in enumerate(attempts):
        nid = explicit_att_nodes[idx] if idx < len(explicit_att_nodes) else None
        if nid is None and len(att) >= 3:
            nid = _clean_node(att[2])
        att_nodes.append(nid)

    return _ProgressData(
        series=[dict(s) for s in (data.get("series") or ())],
        attempts=attempts,
        attempt_nodes=att_nodes,
        milestones=[dict(m) for m in (data.get("milestones") or ()) if isinstance(m, Mapping)],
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
    raw_pts += [
        (float(m["x"]), float(m["y"]))
        for m in pd.milestones
        if isinstance(m.get("x"), (int, float)) and isinstance(m.get("y"), (int, float))
    ]
    failed_xs = [float(a[0]) for a in pd.attempts if len(a) >= 2 and a[1] is None]
    return raw_pts, failed_xs


def _apply_time_scale(
    pd: _ProgressData,
    *,
    raw_pts: list[tuple[float, float]],
    failed_xs: list[float],
) -> tuple[bool, float, list[tuple[float, float | None]], list[tuple[float, float]]]:
    """Scale every x to minutes when the axis is a long time span, preserving per-point node ids."""
    is_time = pd.xconf.get("kind") == "time" or pd.xconf.get("unit") == "s"
    max_raw_x = max([p[0] for p in raw_pts] + failed_xs) if (raw_pts or failed_xs) else 1.0
    xdiv = 60.0 if (is_time and max_raw_x >= 120.0) else 1.0

    for s in pd.series:
        raw_nodes = s.get("nodes")
        explicit_nodes = (
            [_clean_node(n) for n in raw_nodes]
            if isinstance(raw_nodes, Sequence) and not isinstance(raw_nodes, (str, bytes))
            else []
        )
        new_pts: list[tuple[float, float]] = []
        new_nodes: list[str | None] = []
        for idx, pt in enumerate(s.get("points") or ()):
            new_pts.append((float(pt[0]) / xdiv, float(pt[1])))
            nid = explicit_nodes[idx] if idx < len(explicit_nodes) else None
            if nid is None and len(pt) >= 3:
                nid = _clean_node(pt[2])
            new_nodes.append(nid)
        s["points"] = new_pts
        s["nodes"] = new_nodes

    scaled_attempts = [(float(a[0]) / xdiv, None if a[1] is None else float(a[1])) for a in pd.attempts if len(a) >= 2]
    pts = [(x / xdiv, y) for x, y in raw_pts]
    for b in pd.bands:
        b["from"], b["to"] = float(b["from"]) / xdiv, float(b["to"]) / xdiv
    for m in pd.marks:
        m["x"], m["y"] = float(m["x"]) / xdiv, float(m["y"])
    for ms in pd.milestones:
        ms["x"], ms["y"] = float(ms["x"]) / xdiv, float(ms["y"])
    for st in pd.stalls:
        st["from"], st["to"], st["at"] = float(st["from"]) / xdiv, float(st["to"]) / xdiv, float(st["at"])
    return is_time, xdiv, scaled_attempts, pts


def _resolve_milestones(
    pd: _ProgressData,
    series_roles: Sequence[str],
) -> list[_Milestone]:
    """Build milestone markers from explicit ``data.milestones`` or primary step-series jumps."""
    out: list[_Milestone] = []
    if pd.milestones:
        for m_idx, m in enumerate(pd.milestones):
            mx, my = float(m["x"]), float(m["y"])
            nid = _clean_node(m.get("node"))
            matched_key: tuple[int, int] | None = None
            for s_idx, s in enumerate(pd.series):
                if series_roles[s_idx] != "primary":
                    continue
                for p_idx, (px, py) in enumerate(s["points"]):
                    if abs(px - mx) <= 1e-9 and abs(py - my) <= max(1e-9, abs(my) * 1e-6):
                        matched_key = (s_idx, p_idx)
                        if nid is None:
                            nid = s["nodes"][p_idx]
                        break
                if matched_key is not None:
                    break
            gain = abs(float(m["gain"])) if isinstance(m.get("gain"), (int, float)) else 0.0
            out.append(
                _Milestone(
                    x=mx,
                    y=my,
                    gain=gain,
                    node=nid,
                    label=str(m.get("label") or ""),
                    delta_text=str(m.get("delta_text") or ""),
                    role=str(m.get("role") or "primary"),
                    series_key=matched_key,
                    is_latest=(m_idx == len(pd.milestones) - 1),
                )
            )
        return out

    direction = pd.yconf.get("direction")
    for s_idx, s in enumerate(pd.series):
        if series_roles[s_idx] != "primary" or s.get("draw") == "line":
            continue
        pts_s = s["points"]
        nodes_s = s["nodes"]
        if len(pts_s) < 2:
            continue
        prev_y = pts_s[0][1]
        for p_idx in range(1, len(pts_s)):
            px, py = pts_s[p_idx]
            improved = (
                (py < prev_y) if direction == "min" else ((py > prev_y) if direction == "max" else (py != prev_y))
            )
            if improved:
                out.append(
                    _Milestone(
                        x=px,
                        y=py,
                        gain=abs(py - prev_y),
                        node=nodes_s[p_idx],
                        label="",
                        delta_text="",
                        role="primary",
                        series_key=(s_idx, p_idx),
                        is_latest=(p_idx == len(pts_s) - 1),
                    )
                )
            prev_y = py
    return out


def _x_axis_label(xconf: dict[str, Any], *, is_time: bool, xdiv: float) -> str:
    """The x axis's label, naming the unit when a time axis scaled to minutes or seconds."""
    xlabel = str(xconf.get("label") or "")
    if is_time and not any(tok in xlabel for tok in ("分钟", "秒", "小时", "min", "sec")):
        xlabel = f"{xlabel}（{'分钟' if xdiv == 60.0 else '秒'}）" if xlabel else ("分钟" if xdiv == 60.0 else "秒")
    return xlabel


def _x_range(
    xconf: dict[str, Any],
    *,
    pts: list[tuple[float, float]],
    scaled_attempts: list[tuple[float, float | None]],
) -> tuple[float, float]:
    """The ends of the x axis: the configured range, else the drawn x values with a step of room."""
    all_xs = [p[0] for p in pts] + [ax for ax, _ in scaled_attempts]
    if xconf.get("range") and len(xconf["range"]) == 2:
        return (float(xconf["range"][0]), float(xconf["range"][1]))
    x_lo = min(all_xs) if all_xs else 0.0
    x_hi = max(all_xs) if all_xs else 1.0
    return (x_lo, x_hi if x_hi > x_lo else x_lo + 1.0)


def _y_range(
    yconf: dict[str, Any],
    *,
    pts: list[tuple[float, float]],
    refs: list[dict[str, Any]],
) -> tuple[tuple[float, float] | None, tuple[float, float]]:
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


def _in_y_domain(drw: _ProgressDrawing, y_val: float) -> bool:
    in_main = drw.frame.yr[0] <= y_val <= drw.frame.yr[1]
    in_tail = drw.tail is not None and drw.tail[0] < y_val <= drw.tail[1]
    return in_main or in_tail


def _register_markers(drw: _ProgressDrawing) -> None:
    """Reserve all series endpoints, attempt rings, milestones, and mark dots before any label is placed."""
    frame, cmap = drw.frame, drw.cmap
    for ax, ay in drw.scaled_attempts:
        if ay is not None:
            cmap.add_marker_circle(frame.x(ax), frame.y(ay), 3.6)
    for s in drw.series:
        if s.get("role") == "primary" and s["points"]:
            ep = s["points"][-1]
            cmap.add_marker_circle(frame.x(ep[0]), frame.y(ep[1]), 5.2)
    for ms in drw.milestones:
        if _in_y_domain(drw, ms.y):
            cmap.add_marker_circle(frame.x(ms.x), frame.y(ms.y), 5.2)
    for m in drw.marks:
        if _in_y_domain(drw, m["y"]):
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
    assert tail is not None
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
    """The primary series' last value written large at the right edge, its spot reserved before other labels."""
    frame, cmap, series, dec = drw.frame, drw.cmap, drw.series, drw.dec
    primary_end: tuple[float, float] | None = None
    for s in series:
        if s.get("role") == "primary" and s["points"]:
            primary_end = s["points"][-1]

    if primary_end is None:
        return primary_end, ""
    ex, ey = frame.x(primary_end[0]), frame.y(primary_end[1])
    end_txt = fmt_axis_number(primary_end[1], dec)
    end_box = cmap.text_box(frame.x1 + 12.0, ey + 5.0, end_txt, anchor="start", font_px=16.0, mono=False)
    cmap.add_reserved_box(*end_box, as_label=True)
    cmap.add_marker_circle(ex, ey, 5.0)
    endpoint_svg = svg_circle(ex, ey, 5.0, "dot glow", role="primary") + svg_text(
        frame.x1 + 12.0, ey + 5.0, end_txt, "big", "start", role=text_role("primary")
    )
    return primary_end, endpoint_svg


def _draw_refs(drw: _ProgressDrawing) -> None:
    """Each reference line across the frame, its label at the first of three offsets that covers nothing."""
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


def _try_place_pill(
    cmap: CollisionMap,
    frame: PlotFrame,
    mx: float,
    my: float,
    pw: float,
    ph: float = 22.0,
    *,
    prefer_up: bool = True,
) -> tuple[float, float] | None:
    """Attempt ``cmap.place_pill``; keep the reservation only when collision-free and inside plot bounds."""
    bounds = (frame.x0 + 2.0, frame.x1 - 2.0, 14.0, frame.y0 - 12.0)
    saved_len = len(cmap.labels)
    px, py = cmap.place_pill(mx, my, pw, ph, prefer_up=prefer_up, bounds=bounds)
    added = cmap.labels.pop() if len(cmap.labels) > saved_len else None
    box = (px - pw / 2.0 - 2.0, py - ph / 2.0 - 2.0, px + pw / 2.0 + 2.0, py + ph / 2.0 + 2.0)
    in_bounds = (
        px - pw / 2.0 >= bounds[0] - 0.5
        and px + pw / 2.0 <= bounds[1] + 0.5
        and py - ph / 2.0 >= bounds[2] - 0.5
        and py + ph / 2.0 <= bounds[3] + 0.5
    )
    if added is not None and in_bounds and cmap.collision_cost(box) < 1.0:
        cmap.labels.append(added)
        return (px, py)
    del cmap.labels[saved_len:]
    return None


def _draw_milestones(drw: _ProgressDrawing) -> None:
    """Draw solid anchor circles for milestones and up to top-5 + latest collision-free summary pills."""
    if not drw.milestones:
        return
    frame, cmap, parts = drw.frame, drw.cmap, drw.parts
    visible = [ms for ms in drw.milestones if _in_y_domain(drw, ms.y)]
    if not visible:
        return
    ranked = sorted(enumerate(visible), key=lambda pair: (-pair[1].gain, pair[0]))
    pill_indices = {idx for idx, _ in ranked[:5]}
    for idx, ms in enumerate(visible):
        if ms.is_latest:
            pill_indices.add(idx)

    ms_parts: list[str] = ['<g data-layer="milestones">']
    for idx, ms in enumerate(visible):
        mx, my = frame.x(ms.x), frame.y(ms.y)
        extra = ' data-milestone="1"' + (f' data-inspect-node="{esc(ms.node)}"' if ms.node else "")
        ms_parts.append(svg_circle(mx, my, 4.4, "dot milestone", role=ms.role, stroke="surface", sw=1.4, extra=extra))
        if idx not in pill_indices or not ms.label:
            continue
        raw_lbl = f"{ms.label} {ms.delta_text}".strip() if ms.delta_text else ms.label
        lbl = fit_text(raw_lbl, max_px=130.0, font_px=11.0)
        pw = max(32.0, text_px_width(lbl, font_px=11.0) + 18.0)
        placed = _try_place_pill(cmap, frame, mx, my, pw, 22.0, prefer_up=(idx % 2 == 0))
        if placed is None:
            continue
        px, py = placed
        y_start = my - 6.0 if py < my else my + 6.0
        y_end = py + 11.0 if py < my else py - 11.0
        ms_parts.append(svg_line(mx, y_start, px, y_end, "ref", role=ms.role, sw=1.0, op=0.55))
        ms_parts.append(svg_pill(px, py, lbl, ms.role, width=pw))
    ms_parts.append("</g>")
    parts.append("".join(ms_parts))


def _draw_marks(drw: _ProgressDrawing) -> None:
    """Each event mark as a dot, its label in a pill on the side it prefers, tied on with a hairline."""
    if not drw.marks:
        return
    frame, cmap, parts, marks = drw.frame, drw.cmap, drw.parts, drw.marks
    mk_parts: list[str] = ['<g data-layer="marks">']
    for m in marks:
        if not _in_y_domain(drw, m["y"]):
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
            candidates = (
                (sy - 10.0, sy + 18.0, sy - 28.0, sy + 34.0)
                if up
                else (sy + 18.0, sy - 10.0, sy + 34.0, sy - 28.0)
            )
            chosen: tuple[float, tuple[float, float, float, float]] | None = None
            for cand_y in candidates:
                if cand_y < 14.0 or cand_y > drw.frame.y0 - 4.0:
                    continue
                box = cmap.text_box(tx, cand_y, lbl, anchor="middle", font_px=11.5)
                if cmap.collision_cost(box) <= 1.0:
                    chosen = (cand_y, box)
                    break
            if chosen is not None:
                ty, box = chosen
                cmap.add_reserved_box(*box, as_label=True)
                parts.append(svg_text(tx, ty, lbl, "note", "middle", role="dim"))


def render_progress(data: Mapping[str, Any], width: int = 860, height: int = 320) -> tuple[str, str]:
    pd = _panel_arrays(data)
    raw_pts, failed_xs = _raw_points(pd)

    if not raw_pts and not pd.xconf.get("range"):
        return '<div class="empty">暂无可绘制的评分数据</div>', ""

    is_time, xdiv, scaled_attempts, pts = _apply_time_scale(pd, raw_pts=raw_pts, failed_xs=failed_xs)
    series_roles = _series_roles(pd.series)
    milestones = _resolve_milestones(pd, series_roles)
    xlabel = _x_axis_label(pd.xconf, is_time=is_time, xdiv=xdiv)
    xr = _x_range(pd.xconf, pts=pts, scaled_attempts=scaled_attempts)
    tail, yr = _y_range(pd.yconf, pts=pts, refs=pd.refs)

    top_margin = 62 if pd.bands else 30
    frame = PlotFrame(width, height, (top_margin, 86, 44, 72), xr, yr, tail=tail)
    cmap = CollisionMap(width, height)
    out: list[str] = [frame.open_svg()]
    drw = _ProgressDrawing(
        parts=out,
        cmap=cmap,
        frame=frame,
        series=pd.series,
        series_roles=series_roles,
        xconf=pd.xconf,
        yconf=pd.yconf,
        bands=pd.bands,
        marks=pd.marks,
        stalls=pd.stalls,
        refs=pd.refs,
        scaled_attempts=scaled_attempts,
        attempt_nodes=pd.attempt_nodes,
        milestones=milestones,
        dec=decimals(frame.yr[0], frame.yr[1]),
        tail=tail,
        is_time=is_time,
        xlabel=xlabel,
    )

    _register_markers(drw)
    _draw_bands(drw)
    _draw_axes(drw)

    primary_end, endpoint_svg = _primary_endpoint(drw)
    _draw_refs(drw)
    _draw_attempts(drw)
    _draw_series(drw, primary_end=primary_end, endpoint_svg=endpoint_svg)
    _draw_marks(drw)
    _draw_milestones(drw)
    _draw_stalls(drw)

    milestone_keys = {ms.series_key for ms in milestones if ms.series_key is not None}
    extra_milestones = [
        {"x": ms.x, "y": ms.y, "node": ms.node, "label": ms.label, "delta_text": ms.delta_text}
        for ms in milestones
        if ms.series_key is None and _in_y_domain(drw, ms.y)
    ]
    out.append(
        hit_group(
            progress_targets(
                frame,
                scaled_attempts,
                pd.series,
                axes=(drw.xlabel or "x", str(pd.yconf.get("label") or "y")),
                attempts_label=str(data.get("attempts_label") or "每次尝试"),
                attempt_nodes=pd.attempt_nodes,
                milestone_keys=milestone_keys,
                extra_milestones=extra_milestones,
            )
        )
    )

    out.append("</svg>")

    return "".join(out), render_legend(
        _progress_legend(data, scaled_attempts, list(zip(pd.series, drw.series_roles, strict=True)), pd.refs, pd.marks)
    )


__all__ = [
    "_progress_legend",
    "_series_roles",
    "render_progress",
]
