"""The bar chart: one bar for each row, with its value at the end, and the run's baseline across them."""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

from grove.plot.charts._card import render_legend
from grove.plot.charts._frame import CollisionMap, PlotFrame
from grove.plot.charts._numbers import decimals, fmt_axis_number, fmt_sig, nice_ticks, text_px_width
from grove.plot.charts._svg import baseline_name, hit_group, next_uid, svg_line, svg_rect, svg_text, text_role
from grove.plot.charts._targets import bar_targets


@dataclass(frozen=True)
class _BarChart:
    """What every helper of the bar chart hands on: the frame, the collision map, the end of the value axis and
    its decimals, and the run's baseline when the panel has one.

    ``gaps`` collects where the bars' texts are across the baseline's line, so that the line breaks around them.
    """

    frame: PlotFrame
    cmap: CollisionMap
    hi: float
    dec: int
    baseline: float | None
    explicit_dec: bool = False
    gaps: list[tuple[float, float]] = field(default_factory=list)

    @property
    def baseline_x(self) -> float:
        """Where the baseline stands: over its value, or at the end of the axis when that lies beyond."""
        bx = self.frame.x(float(self.baseline))
        return self.frame.x1 if bx > self.frame.x1 else bx


def _bar_end_texts(r: Mapping[str, Any], *, x: float, y: float, shown: str, is_primary: bool) -> list[str]:
    """The value at the end of a bar and, where the row has one, its change: the change starts past the value."""
    out = [svg_text(x, y, shown, "val", "start", role=text_role("primary") if is_primary else "ink3", size=12.0)]
    delta = r.get("delta")
    if isinstance(delta, Mapping) and delta.get("text"):
        value_width = text_px_width(shown, font_px=12.0, mono=True)
        change = str(delta["text"])
        out.append(
            svg_text(
                x + value_width + 10.0, y, change, "delta", "start", role=str(delta.get("role") or "good"), size=12.0
            )
        )
    return out


def _baseline_number(raw: Any) -> float | None:
    """The baseline a bars panel names, when it is a finite number from zero up."""
    if isinstance(raw, bool) or not isinstance(raw, (int, float)) or not math.isfinite(float(raw)):
        return None
    return float(raw) if float(raw) >= 0.0 else None


def _unbroken(y_from: float, y_to: float, gaps: Sequence[tuple[float, float]]) -> list[tuple[float, float]]:
    """The stretches of the way from ``y_from`` down to ``y_to`` that lie in none of the ``gaps``."""
    out: list[tuple[float, float]] = []
    at = y_from
    for top, bottom in sorted(gaps):
        if top > at:
            out.append((at, min(top, y_to)))
        at = max(at, bottom)
    if at < y_to:
        out.append((at, y_to))
    return [(top, bottom) for top, bottom in out if bottom - top >= 2.0]


def _baseline_group(chart: _BarChart, label: str) -> list[str]:
    """The run's baseline as a dashed line down the chart, named once where the name covers nothing.

    Past the end of the axis it stands at the edge, and its name says that it lies beyond. The line gives way
    to the bars' own texts: it is drawn in the stretches between them.
    """
    frame, cmap = chart.frame, chart.cmap
    value = float(chart.baseline)
    beyond = value > chart.hi
    bx = chart.baseline_x
    # Significant digits, not the axis's: the axis rounds to whole numbers once it spans two units
    name = f"{baseline_name(label)} {fmt_sig(value, 5)}" + (" ›" if beyond else "")
    parts = ['<g data-layer="baseline" data-role="baseline">']
    parts.extend(
        svg_line(bx, top, bx, bottom, "ref", role="baseline", dash="6 4", sw=1.4, op=0.8)
        for top, bottom in _unbroken(frame.y1, frame.y0, chart.gaps)
    )
    # In order of preference: over the line, above the frame (where the top margin holds a line of text), then
    # right of the line at the top, left of it, then the same at the bottom. A line past the end of the axis
    # has no room on its right.
    top, bottom = frame.y1 + 12.0, frame.y0 - 8.0
    half = text_px_width(name, font_px=11.0, mono=True) / 2.0
    places = [(bx - 8.0, "end", top), (bx - 8.0, "end", bottom)]
    if not beyond:
        places = [
            (bx + 8.0, "start", top),
            (bx - 8.0, "end", top),
            (bx + 8.0, "start", bottom),
            (bx - 8.0, "end", bottom),
        ]
    if frame.y1 >= 12.0:
        over = min(max(bx, frame.x0 + half + 4.0), frame.x1 - half - 4.0)
        # The line of text sits in the top margin: its box starts 2 px below the edge, past what the map charges for
        places.insert(0, (over, "middle", max(frame.y1 - 3.0, 12.2)))
    for x, anchor, y in places:
        box = cmap.text_box(x, y, name, anchor=anchor)
        if cmap.collision_cost(box) < 1.0:
            cmap.add_reserved_box(*box, as_label=True)
            parts.append(svg_text(x, y, name, "ann", anchor, role="baseline"))
            break
    parts.append("</g>")
    return parts


def _keep_clear(chart: _BarChart, r: Mapping[str, Any], *, y: float, shown: str, end_x: float) -> None:
    """Where a bar's texts are, so that the baseline's name keeps clear of them and its line breaks around them."""
    if chart.baseline is None:
        return
    box = chart.cmap.text_box
    taken = [
        box(chart.frame.x0 - 10.0, y, str(r["label"]), anchor="end", mono=False),
        box(end_x, y, shown, anchor="start"),
    ]
    delta = r.get("delta")
    if isinstance(delta, Mapping) and delta.get("text"):
        x = end_x + text_px_width(shown, font_px=12.0, mono=True) + 10.0
        taken.append(box(x, y, str(delta["text"]), anchor="start"))
    bx = chart.baseline_x
    for x0, y0, x1, y1 in taken:
        chart.cmap.add_reserved_box(x0, y0, x1, y1, as_label=True)
        if x0 - 3.0 <= bx <= x1 + 3.0:
            chart.gaps.append((y0 - 2.0, y1 + 2.0))


def _draw_row(
    out: list[str],
    chart: _BarChart,
    r: Mapping[str, Any],
    *,
    idx: int,
    bh: float,
    compact: bool,
    none_marked: bool,
    uid: int,
) -> None:
    """One bar: its track, the bar itself (the first one in the gradient), the row's own reference tick, and
    its texts."""
    frame = chart.frame
    val = float(r["value"])
    is_primary = bool(r.get("role") == "primary" or r.get("primary") or (idx == 0 and none_marked))
    role = "primary" if is_primary else str(r.get("role") or "neutral")
    y = frame.y1 + idx * bh + bh * 0.22
    bar_h = min(10.0, bh * 0.34) if compact else min(22.0, bh * 0.56)

    out.append(svg_rect(frame.x0, y, frame.x(chart.hi) - frame.x0, bar_h, role="track", rx=bar_h / 2.0, cls="bar"))
    end_x = min(frame.x(max(0.0, val)), frame.x1 - 2.0)
    beyond = val > chart.hi
    bar_w = max(2.0, end_x - frame.x0)
    if is_primary:
        out.append(
            f'<rect x="{frame.x0:.1f}" y="{y:.1f}" width="{bar_w:.1f}" height="{bar_h:.1f}"'
            f' rx="{bar_h / 2.0:.1f}" fill="url(#gbar-{uid})"/>'
        )
    else:
        out.append(svg_rect(frame.x0, y, bar_w, bar_h, role=role, op=0.72, rx=bar_h / 2.0))

    if isinstance(r.get("ref"), (int, float)):
        rx_pos = frame.x(float(r["ref"]))
        out.append(svg_line(rx_pos, y - 3.5, rx_pos, y + bar_h + 3.5, "ref", role="faint", sw=1.4, op=0.85))

    cy_txt = y + bar_h / 2.0 + 4.5
    default_txt = (
        fmt_sig(val, 4)
        if (not chart.explicit_dec and chart.dec == 0 and not float(val).is_integer())
        else fmt_axis_number(val, chart.dec)
    )
    shown = ("› " if beyond else "") + str(r.get("display") or default_txt)
    _keep_clear(chart, r, y=cy_txt, shown=shown, end_x=end_x + 10.0)
    out.append(
        svg_text(
            frame.x0 - 10.0,
            cy_txt,
            str(r["label"]),
            "val",
            "end",
            role="ink" if is_primary else "dim",
            weight=700 if is_primary else 400,
            size=12.0,
        )
    )
    out.extend(_bar_end_texts(r, x=end_x + 10.0, y=cy_txt, shown=shown, is_primary=is_primary))


def _draw_bands(out: list[str], chart: _BarChart, bands: Sequence[Mapping[str, Any]]) -> None:
    """Vertical interval bands behind the bars."""
    frame, cmap = chart.frame, chart.cmap
    for band in bands:
        lo_raw, hi_raw = band.get("from"), band.get("to")
        if not (isinstance(lo_raw, (int, float)) and isinstance(hi_raw, (int, float))):
            continue
        x0 = max(frame.x0, min(frame.x1, frame.x(float(lo_raw))))
        x1 = max(frame.x0, min(frame.x1, frame.x(float(hi_raw))))
        if x1 <= x0:
            continue
        role = str(band.get("role") or "primary")
        out.append(svg_rect(x0, frame.y1, x1 - x0, frame.y0 - frame.y1, role=role, op=0.07))
        lbl = str(band.get("label") or "")
        if lbl:
            cx = (x0 + x1) / 2.0
            ly = max(12.2, frame.y1 - 3.0)
            box = cmap.text_box(cx, ly, lbl, anchor="middle")
            if cmap.collision_cost(box) < 1.0:
                cmap.add_reserved_box(*box, as_label=True)
                out.append(svg_text(cx, ly, lbl, "ann", "middle", role=role))


def _draw_refs(out: list[str], chart: _BarChart, refs: Sequence[Mapping[str, Any]]) -> None:
    """Additional vertical reference lines across the bars."""
    frame, cmap = chart.frame, chart.cmap
    for r_idx, ref in enumerate(refs):
        rv = ref.get("value")
        if isinstance(rv, bool) or not isinstance(rv, (int, float)) or not math.isfinite(float(rv)):
            continue
        val = float(rv)
        if val < 0.0 or val > chart.hi:
            continue
        rx = frame.x(val)
        role = str(ref.get("role") or "dim")
        dash = str(ref.get("dash") or "4 4")
        out.append(f'<g data-layer="ref-{r_idx}">')
        out.append(svg_line(rx, frame.y1, rx, frame.y0, "ref", role=role, dash=dash, sw=1.2, op=0.75))
        lbl = str(ref.get("label") or "")
        if lbl:
            txt = f"{lbl} {fmt_sig(val, 4)}"
            for x, anc, y in ((rx + 6.0, "start", frame.y1 + 12.0), (rx - 6.0, "end", frame.y1 + 12.0)):
                box = cmap.text_box(x, y, txt, anchor=anc)
                if cmap.collision_cost(box) < 1.0:
                    cmap.add_reserved_box(*box, as_label=True)
                    out.append(svg_text(x, y, txt, "ann", anc, role=role))
                    break
        out.append("</g>")


def _chart_foot(
    out: list[str], data: Mapping[str, Any], chart: _BarChart, rows: list[dict[str, Any]], bh: float, left_m: int
) -> None:
    """What stands under and around the bars: the value axis's title and the key, the pointer targets, the end."""
    frame = chart.frame
    xconf = data.get("x") if isinstance(data.get("x"), Mapping) else {}
    if xconf.get("label"):
        out.append(svg_text(frame.x0, frame.y0 + 36.0, str(xconf["label"]), "lab", "start"))
    if data.get("key"):
        out.append(svg_text(frame.x1, frame.y0 + 36.0, str(data["key"]), "lab", "end"))

    value_name = str(data["y"].get("label") or "") if isinstance(data.get("y"), Mapping) else ""
    out.append(hit_group(bar_targets(frame, rows, bh, left_m, value_name=value_name or "值")))
    out.append("</svg>")


def _baseline_legend(data: Mapping[str, Any], chart: _BarChart) -> str:
    """The legend of a bar chart: the baseline's entry when there is one."""
    if chart.baseline is None:
        return ""
    named = f"{baseline_name(data.get('baseline_label'))} {fmt_sig(chart.baseline, 5)}"
    return render_legend([("dash", "baseline", named, "baseline")])


def render_bars(data: Mapping[str, Any], width: int = 760, height: int = 320) -> tuple[str, str]:
    rows = [
        dict(r)
        for r in (data.get("rows") or ())
        if isinstance(r, Mapping) and isinstance(r.get("value"), (int, float)) and math.isfinite(float(r["value"]))
    ]
    if not rows:
        return '<div class="empty">暂无可绘制的条形数据</div>', ""

    direction = data.get("direction")
    if direction is None and isinstance(data.get("x"), Mapping):
        direction = data["x"].get("direction")
    if direction is None and isinstance(data.get("y"), Mapping):
        direction = data["y"].get("direction")

    if data.get("sort", True):
        rows.sort(key=lambda r: float(r["value"]) if direction == "min" else -float(r["value"]))

    refs = [dict(r) for r in (data.get("refs") or ()) if isinstance(r, Mapping)]
    bands = [dict(b) for b in (data.get("bands") or ()) if isinstance(b, Mapping)]

    top_val = max(float(r["value"]) for r in rows)
    dom = data.get("domain")
    dom_hi = float(dom[1]) if (isinstance(dom, Sequence) and len(dom) == 2 and dom[1] is not None) else None
    hi = dom_hi if (dom_hi is not None and dom_hi > 0) else (top_val * 1.12 if top_val > 0 else 1.0)
    ticks = nice_ticks(0.0, hi, 5)
    hi = max(hi, ticks[-1])
    explicit_dec = isinstance(data.get("dec"), int) and not isinstance(data.get("dec"), bool)
    dec = int(data["dec"]) if explicit_dec else decimals(0.0, hi)
    compact = bool(data.get("compact", False))
    baseline = _baseline_number(data.get("baseline"))

    max_lbl_px = max(text_px_width(str(r.get("label") or ""), font_px=12.5, mono=False) for r in rows)
    left_m = int(min(220.0, max(110.0, max_lbl_px + 24.0)))
    right_m = 135 if any(r.get("delta") for r in rows) else 92
    computed_h = max(height, int(len(rows) * (28 if compact else 38) + 64))
    top_m = 24 if (bands and compact) else (22 if bands else (10 if compact else 14))
    margins = (top_m, right_m, 44, left_m) if not compact else (top_m, right_m, 34, left_m)

    frame = PlotFrame(width, computed_h, margins, (0.0, hi), (0.0, 1.0))
    cmap = CollisionMap(width, computed_h)
    chart = _BarChart(frame, cmap, hi, dec, baseline, explicit_dec=explicit_dec)
    uid = next_uid()
    out: list[str] = [
        frame.open_svg(),
        f'<defs><linearGradient id="gbar-{uid}" x1="0" x2="1">'
        '<stop offset="0" style="stop-color:var(--bar-a)"/>'
        '<stop offset="0.55" style="stop-color:var(--bar-b)"/>'
        '<stop offset="1" style="stop-color:var(--bar-c)"/></linearGradient></defs>',
        frame.render_xticks(ticks, dec, cmap, grid=True),
    ]

    if bands:
        _draw_bands(out, chart, bands)

    bh = (frame.y0 - frame.y1) / len(rows)
    none_marked = not any(r.get("role") == "primary" or r.get("primary") for r in rows)
    for idx, r in enumerate(rows):
        _draw_row(out, chart, r, idx=idx, bh=bh, compact=compact, none_marked=none_marked, uid=uid)

    if refs:
        _draw_refs(out, chart, refs)
    if baseline is not None:
        out.extend(_baseline_group(chart, str(data.get("baseline_label") or "")))
    _chart_foot(out, data, chart, rows, bh, left_m)
    return "".join(out), _baseline_legend(data, chart)


__all__ = [
    "_bar_end_texts",
    "render_bars",
]
