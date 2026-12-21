"""The bar chart: one bar for each row, with its value at the end."""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from typing import Any

from grove.plot.charts._frame import CollisionMap, PlotFrame
from grove.plot.charts._numbers import decimals, fmt_axis_number, nice_ticks, text_px_width
from grove.plot.charts._svg import hit_group, next_uid, svg_line, svg_rect, svg_text, text_role
from grove.plot.charts._targets import bar_targets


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

    top_val = max(float(r["value"]) for r in rows)
    dom = data.get("domain")
    dom_hi = float(dom[1]) if (isinstance(dom, Sequence) and len(dom) == 2 and dom[1] is not None) else None
    hi = dom_hi if (dom_hi is not None and dom_hi > 0) else (top_val * 1.12 if top_val > 0 else 1.0)
    ticks = nice_ticks(0.0, hi, 5)
    hi = max(hi, ticks[-1])
    dec = int(data["dec"]) if isinstance(data.get("dec"), int) else decimals(0.0, hi)
    compact = bool(data.get("compact", False))

    max_lbl_px = max(text_px_width(str(r.get("label") or ""), font_px=12.5, mono=False) for r in rows)
    left_m = int(min(220.0, max(110.0, max_lbl_px + 24.0)))
    right_m = 135 if any(r.get("delta") for r in rows) else 92
    computed_h = max(height, int(len(rows) * (28 if compact else 38) + 64))
    margins = (14, right_m, 44, left_m) if not compact else (10, right_m, 34, left_m)

    frame = PlotFrame(width, computed_h, margins, (0.0, hi), (0.0, 1.0))
    cmap = CollisionMap(width, computed_h)
    uid = next_uid()
    out: list[str] = [
        frame.open_svg(),
        f'<defs><linearGradient id="gbar-{uid}" x1="0" x2="1">'
        '<stop offset="0" style="stop-color:var(--bar-a)"/>'
        '<stop offset="0.55" style="stop-color:var(--bar-b)"/>'
        '<stop offset="1" style="stop-color:var(--bar-c)"/></linearGradient></defs>',
        frame.render_xticks(ticks, dec, cmap, grid=True),
    ]

    bh = (frame.y0 - frame.y1) / len(rows)
    none_marked = not any(r.get("role") == "primary" or r.get("primary") for r in rows)

    for idx, r in enumerate(rows):
        val = float(r["value"])
        is_primary = bool(r.get("role") == "primary" or r.get("primary") or (idx == 0 and none_marked))
        role = "primary" if is_primary else str(r.get("role") or "neutral")
        y = frame.y1 + idx * bh + bh * 0.22
        bar_h = min(10.0, bh * 0.34) if compact else min(22.0, bh * 0.56)

        out.append(svg_rect(frame.x0, y, frame.x(hi) - frame.x0, bar_h, role="track", rx=bar_h / 2.0, cls="bar"))
        end_x = min(frame.x(max(0.0, val)), frame.x1 - 2.0)
        beyond = val > hi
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
        shown = ("› " if beyond else "") + str(r.get("display") or fmt_axis_number(val, dec))
        out.extend(_bar_end_texts(r, x=end_x + 10.0, y=cy_txt, shown=shown, is_primary=is_primary))

    xconf = data.get("x") if isinstance(data.get("x"), Mapping) else {}
    if xconf.get("label"):
        out.append(svg_text(frame.x0, frame.y0 + 36.0, str(xconf["label"]), "lab", "start"))
    if data.get("key"):
        out.append(svg_text(frame.x1, frame.y0 + 36.0, str(data["key"]), "lab", "end"))

    # Pointer targets for the tooltip of the page: the whole row of each bar
    value_name = str(data["y"].get("label") or "") if isinstance(data.get("y"), Mapping) else ""
    out.append(hit_group(bar_targets(frame, rows, bh, left_m, value_name=value_name or "值")))

    out.append("</svg>")
    return "".join(out), ""


__all__ = [
    "_bar_end_texts",
    "render_bars",
]
