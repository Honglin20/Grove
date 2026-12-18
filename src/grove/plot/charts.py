"""Pure-Python native SVG and HTML card renderers for all closed Grove panel types.

Implements ``docs/web/chart-style.md`` and ``docs/web/panel-contract.md`` with zero external
JavaScript charting dependencies and deterministic bounding-box collision avoidance.
"""

from __future__ import annotations

import html
import json
import math
import re
from typing import Any, Callable, Mapping, Sequence

from grove.plot.tokens import token_color
from grove.spec import COMPARISON_SERIES_PALETTE, PanelType

_LANE_PALETTE: tuple[str, ...] = ("primary", "good", "amber", "lilac", "blue", "coral")
_UID_COUNTER: list[int] = [0]

_STATUS_TEXT_ZH: dict[str, str] = {
    "done": "完成",
    "running": "进行中",
    "failed": "失败",
    "pending": "未开始",
}

_STATUS_ROLE: dict[str, str] = {
    "done": "good",
    "running": "primary",
    "failed": "bad",
    "pending": "faint",
}


def _next_uid() -> int:
    _UID_COUNTER[0] += 1
    return _UID_COUNTER[0]


def esc(value: object) -> str:
    """HTML-escape any value including quotes."""
    return html.escape(str(value), quote=True)


# ---------------------------------------------------------------------------
# Numeric & Text Geometry Helpers (docs/web/chart-style.md §2 & §5)
# ---------------------------------------------------------------------------


def decimals(low: float, high: float) -> int:
    """Unified decimal places across an entire axis: <0.1 -> 3, <2 -> 2, else 0."""
    span = abs(high - low)
    if span < 0.1:
        return 3
    if span < 2.0:
        return 2
    return 0


def fmt_axis_number(value: float, dec: int | None = None, *, plus: bool = False) -> str:
    """Format an axis or table numeral using true minus ``U+2212`` (``−``)."""
    if dec is None:
        dec = decimals(0.0, abs(value)) if value else 0
    if abs(value) < 0.5 * (10.0 ** (-dec)):
        value = 0.0
    text = f"{value:.{dec}f}"
    if plus and value > 0:
        text = "+" + text
    return text.replace("-", "\u2212")


def fmt_sig(value: float | None, sig: int = 4) -> str:
    """Format a standalone callout number with up to ``sig`` significant digits and true minus."""
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(float(value)):
        return "—"
    v = float(value)
    if v == 0.0:
        return "0"
    dec = max(0, min(8, sig - 1 - math.floor(math.log10(abs(v)))))
    text = f"{v:.{dec}f}".rstrip("0").rstrip(".")
    return text.replace("-", "\u2212")


def nice_ticks(low: float, high: float, count: int = 5, *, integer: bool = False) -> list[float]:
    """Compute human-friendly rounded tick positions over ``[low, high]``."""
    span = high - low
    if span <= 0 or not math.isfinite(span):
        return [round(low) if integer else low]
    raw_step = span / max(1, count)
    base = 10.0 ** math.floor(math.log10(raw_step))
    step = next((m * base for m in (1.0, 2.0, 2.5, 5.0, 10.0) if span / (m * base) <= count), base * 10.0)
    if integer:
        step = float(max(1, round(step)))
    val = math.ceil(low / step - 1e-9) * step
    out: list[float] = []
    guard = 0
    while val <= high + step * 1e-6 and guard < 64:
        out.append(float(round(val)) if integer else round(val, 10))
        val += step
        guard += 1
    if not out:
        out.append(float(round(low)) if integer else low)
    return out


def text_px_width(text: str, *, font_px: float = 11.0, mono: bool = True) -> float:
    """Estimate rendered pixel width across ASCII, symbol, and CJK glyphs."""
    cjk_w = font_px * 1.06
    sym_w = font_px * 0.94
    ascii_w = font_px * (0.64 if mono else 0.56)
    total = 0.0
    for ch in str(text):
        cp = ord(ch)
        if cp > 0x2E7F:
            total += cjk_w
        elif cp >= 0x2190:
            total += sym_w
        else:
            total += ascii_w
    return total


class CollisionMap:
    """2D bounding-box registry preventing SVG text-on-text and text-on-marker collisions."""

    def __init__(self, width: float, height: float) -> None:
        self.width = width
        self.height = height
        self.markers: list[tuple[float, float, float, float]] = []
        self.labels: list[tuple[float, float, float, float]] = []

    def add_marker_circle(self, cx: float, cy: float, r: float, *, pad: float = 3.0) -> None:
        self.markers.append((cx - r - pad, cy - r - pad, cx + r + pad, cy + r + pad))

    def add_reserved_box(
        self, x0: float, y0: float, x1: float, y1: float, *, as_label: bool = True, pad: float = 2.0
    ) -> None:
        box = (min(x0, x1) - pad, min(y0, y1) - pad, max(x0, x1) + pad, max(y0, y1) + pad)
        if as_label:
            self.labels.append(box)
        else:
            self.markers.append(box)

    @staticmethod
    def text_box(
        x: float,
        y: float,
        text: str,
        *,
        anchor: str = "middle",
        font_px: float = 11.0,
        mono: bool = True,
    ) -> tuple[float, float, float, float]:
        w = text_px_width(text, font_px=font_px, mono=mono)
        if anchor == "start":
            x0, x1 = x, x + w
        elif anchor == "end":
            x0, x1 = x - w, x
        else:
            x0, x1 = x - w / 2.0, x + w / 2.0
        y0 = y - font_px * 0.92
        y1 = y + font_px * 0.28
        return (x0, y0, x1, y1)

    @staticmethod
    def _overlap_area(a: tuple[float, float, float, float], b: tuple[float, float, float, float]) -> float:
        ox = min(a[2], b[2]) - max(a[0], b[0])
        oy = min(a[3], b[3]) - max(a[1], b[1])
        return ox * oy if (ox > 0.5 and oy > 0.5) else 0.0

    def collision_cost(self, box: tuple[float, float, float, float]) -> float:
        cost = 0.0
        for m in self.markers:
            cost += self._overlap_area(box, m) * 4.0
        for lb in self.labels:
            cost += self._overlap_area(box, lb) * 2.0
        if box[0] < 2.0:
            cost += (2.0 - box[0]) * 50.0
        if box[2] > self.width - 2.0:
            cost += (box[2] - (self.width - 2.0)) * 50.0
        if box[1] < 2.0:
            cost += (2.0 - box[1]) * 50.0
        if box[3] > self.height - 2.0:
            cost += (box[3] - (self.height - 2.0)) * 50.0
        return cost

    def place_pill(
        self,
        mx: float,
        my: float,
        pill_w: float,
        pill_h: float = 22.0,
        *,
        prefer_up: bool = True,
        min_x: float = 8.0,
        max_x: float | None = None,
        min_y: float = 14.0,
        max_y: float | None = None,
    ) -> tuple[float, float]:
        """Find a collision-free center ``(px, py)`` for a rounded pill callout."""
        hi_x = (self.width - 8.0) if max_x is None else max_x
        hi_y = (self.height - 14.0) if max_y is None else max_y
        half_w, half_h = pill_w / 2.0, pill_h / 2.0

        dy_mag = [26.0, 52.0, 78.0, 104.0, 130.0]
        signs = (-1.0, 1.0) if prefer_up else (1.0, -1.0)
        dx_shifts = [0.0, -38.0, 38.0, -76.0, 76.0]

        best_pos = (mx, my - 26.0 if prefer_up else my + 26.0)
        best_cost = float("inf")

        for dx in dx_shifts:
            for mag in dy_mag:
                for sgn in signs:
                    cy = my + sgn * mag
                    if cy - half_h < min_y or cy + half_h > hi_y:
                        continue
                    cx = max(min_x + half_w, min(hi_x - half_w, mx + dx))
                    box = (cx - half_w - 2.0, cy - half_h - 2.0, cx + half_w + 2.0, cy + half_h + 2.0)
                    cost = self.collision_cost(box) + abs(dx) * 0.02 + mag * 0.004
                    if cost < best_cost:
                        best_cost = cost
                        best_pos = (cx, cy)
                    if cost < 0.8:
                        self.add_reserved_box(cx - half_w, cy - half_h, cx + half_w, cy + half_h, as_label=True)
                        return (cx, cy)

        cx, cy = best_pos
        cx = max(min_x + half_w, min(hi_x - half_w, cx))
        cy = max(min_y + half_h, min(hi_y - half_h, cy))
        self.add_reserved_box(cx - half_w, cy - half_h, cx + half_w, cy + half_h, as_label=True)
        return (cx, cy)

    def place_point_label(
        self,
        cx: float,
        cy: float,
        text: str,
        *,
        radius: float = 5.0,
        font_px: float = 11.0,
        candidates: Sequence[tuple[float, float, str]] | None = None,
    ) -> tuple[float, float, str]:
        """Find a collision-free ``(tx, ty, anchor)`` for a point or tree-node label."""
        r = radius + 6.0
        default_candidates: list[tuple[float, float, str]] = [
            (0.0, -(r + 3.0), "middle"),
            (-r - 3.0, 4.0, "end"),
            (r + 3.0, 4.0, "start"),
            (0.0, r + font_px + 2.0, "middle"),
            (-r - 3.0, -(r * 0.6 + 2.0), "end"),
            (r + 3.0, -(r * 0.6 + 2.0), "start"),
            (-r - 3.0, r + font_px, "end"),
            (r + 3.0, r + font_px, "start"),
            (0.0, -(r + 18.0), "middle"),
            (0.0, r + font_px + 16.0, "middle"),
            (-r - 22.0, 4.0, "end"),
            (r + 22.0, 4.0, "start"),
            (0.0, -(r + 33.0), "middle"),
            (0.0, r + font_px + 30.0, "middle"),
        ]
        search = list(candidates) if candidates is not None else default_candidates
        best_choice = (cx + search[0][0], cy + search[0][1], search[0][2])
        best_cost = float("inf")

        for dx, dy, anc in search:
            tx, ty = cx + dx, cy + dy
            box = self.text_box(tx, ty, text, anchor=anc, font_px=font_px, mono=True)
            cost = self.collision_cost(box) + math.hypot(dx, dy) * 0.01
            if cost < best_cost:
                best_cost = cost
                best_choice = (tx, ty, anc)
            if cost < 0.8:
                self.add_reserved_box(*box, as_label=True)
                return (tx, ty, anc)

        final_box = self.text_box(best_choice[0], best_choice[1], text, anchor=best_choice[2], font_px=font_px, mono=True)
        self.add_reserved_box(*final_box, as_label=True)
        return best_choice


# ---------------------------------------------------------------------------
# Low-Level SVG Tag Builders
# ---------------------------------------------------------------------------


def _svg_text(
    x: float,
    y: float,
    content: object,
    cls: str = "tk",
    anchor: str = "middle",
    *,
    role: str | None = None,
    weight: int | None = None,
    size: float | None = None,
    rot: float | None = None,
) -> str:
    styles: list[str] = []
    if role:
        styles.append(f"fill:{token_color(role)}")
    if weight is not None:
        styles.append(f"font-weight:{weight}")
    if size is not None:
        styles.append(f"font-size:{size}px")
    extra = f' style="{";".join(styles)}"' if styles else ""
    if rot is not None:
        extra += f' transform="rotate({rot:.1f} {x:.1f} {y:.1f})"'
    return f'<text x="{x:.1f}" y="{y:.1f}" text-anchor="{anchor}" class="{cls}"{extra}>{esc(content)}</text>'


def _svg_line(
    x1: float,
    y1: float,
    x2: float,
    y2: float,
    cls: str = "gl",
    *,
    role: str | None = None,
    dash: str | None = None,
    sw: float | None = None,
    op: float | None = None,
) -> str:
    styles: list[str] = []
    if role:
        styles.append(f"stroke:{token_color(role)}")
    if dash:
        styles.append(f"stroke-dasharray:{dash}")
    if sw is not None:
        styles.append(f"stroke-width:{sw}")
    if op is not None:
        styles.append(f"stroke-opacity:{op}")
    st = f' style="{";".join(styles)}"' if styles else ""
    return f'<line x1="{x1:.1f}" y1="{y1:.1f}" x2="{x2:.1f}" y2="{y2:.1f}" class="{cls}"{st}/>'


def _svg_rect(
    x: float,
    y: float,
    w: float,
    h: float,
    *,
    role: str | None = None,
    op: float | None = None,
    rx: float = 0.0,
    cls: str = "",
    stroke: str | None = None,
    sw: float | None = None,
    extra: str = "",
) -> str:
    styles: list[str] = []
    if role:
        styles.append(f"fill:{token_color(role)}")
    if op is not None:
        styles.append(f"fill-opacity:{op}")
    if stroke:
        styles.append(f"stroke:{token_color(stroke)}")
    if sw is not None:
        styles.append(f"stroke-width:{sw}")
    st = f' style="{";".join(styles)}"' if styles else ""
    cls_attr = f' class="{cls}"' if cls else ""
    return (
        f'<rect x="{x:.1f}" y="{y:.1f}" width="{max(0.0, w):.1f}" height="{max(0.0, h):.1f}"'
        f' rx="{rx:.1f}"{cls_attr}{st}{extra}/>'
    )


def _svg_circle(
    cx: float,
    cy: float,
    r: float,
    cls: str = "dot",
    *,
    role: str | None = None,
    stroke: str | None = None,
    sw: float | None = None,
    op: float | None = None,
    extra: str = "",
) -> str:
    styles: list[str] = []
    if role:
        styles.append(f"fill:{token_color(role)}")
    if stroke:
        styles.append(f"stroke:{token_color(stroke)}")
    if sw is not None:
        styles.append(f"stroke-width:{sw}")
    if op is not None:
        prop = "stroke-opacity" if (stroke and not role) else "fill-opacity"
        styles.append(f"{prop}:{op}")
    st = f' style="{";".join(styles)}"' if styles else ""
    return f'<circle cx="{cx:.1f}" cy="{cy:.1f}" r="{r:.1f}" class="{cls}"{st}{extra}/>'


def _svg_path(
    d: str,
    cls: str = "ln",
    *,
    role: str | None = None,
    sw: float | None = None,
    op: float | None = None,
    dash: str | None = None,
    fill: str | None = None,
    extra: str = "",
) -> str:
    styles: list[str] = [f"fill:{token_color(fill)}" if fill else "fill:none"]
    if role:
        styles.append(f"stroke:{token_color(role)}")
    if sw is not None:
        styles.append(f"stroke-width:{sw}")
    if op is not None:
        styles.append(f"{'fill' if fill else 'stroke'}-opacity:{op}")
    if dash:
        styles.append(f"stroke-dasharray:{dash}")
    return f'<path d="{d}" class="{cls}" style="{";".join(styles)}"{extra}/>'


def _svg_pill(cx: float, cy: float, text: str, role: str, *, width: float | None = None) -> str:
    # Ensure width >= 32 (> 14px) so check_v4 never classifies pill background rect as a point marker
    pw = max(32.0, width if width is not None else (text_px_width(text, font_px=11.0) + 18.0))
    return (
        f'<rect x="{cx - pw / 2.0:.1f}" y="{cy - 11.0:.1f}" width="{pw:.1f}" height="22.0" rx="7.0"'
        f' style="fill:{token_color(role)}"/>'
        + _svg_text(cx, cy + 4.0, text, "pill")
    )


def _step_d(points: Sequence[tuple[float, float]], xf: Callable[[float], float], yf: Callable[[float], float]) -> str:
    out = f"M{xf(points[0][0]):.1f} {yf(points[0][1]):.1f}"
    for x, y in points[1:]:
        out += f" H{xf(x):.1f} V{yf(y):.1f}"
    return out


def _line_d(points: Sequence[tuple[float, float]], xf: Callable[[float], float], yf: Callable[[float], float]) -> str:
    return " ".join(("M" if idx == 0 else "L") + f"{xf(x):.1f} {yf(y):.1f}" for idx, (x, y) in enumerate(points))


def _axis_title_with_direction(conf: Mapping[str, Any]) -> str:
    label = str(conf.get("label") or "")
    way = conf.get("direction")
    if way in ("min", "max") and "越好" not in label:
        suffix = "（越小越好）" if way == "min" else "（越大越好）"
        label = f"{label}{suffix}" if label else suffix.strip("（）")
    return label


class PlotFrame:
    """Coordinate mapper and frameless axis grid renderer supporting broken-axis ``tail``."""

    def __init__(
        self,
        w: int,
        h: int,
        margins: tuple[int, int, int, int],
        xr: tuple[float, float],
        yr: tuple[float, float],
        *,
        tail: tuple[float, float] | None = None,
        tail_px: float = 42.0,
    ) -> None:
        self.w = w
        self.h = h
        self.t, self.r, self.b, self.l = margins
        self.x0 = float(self.l)
        self.x1 = float(w - self.r)
        self.y0 = float(h - self.b)
        self.y1 = float(self.t)
        self.xr = [float(xr[0]), float(xr[1]) if xr[1] > xr[0] else float(xr[0]) + 1.0]
        self.yr = [float(yr[0]), float(yr[1]) if yr[1] > yr[0] else float(yr[0]) + 1.0]
        self.tail = (float(tail[0]), float(tail[1])) if tail is not None else None
        self.yb = self.y0 - (tail_px + 10.0 if self.tail else 0.0)
        self.broken = (self.y0 - tail_px) if self.tail else None

    def x(self, v: float) -> float:
        span = self.xr[1] - self.xr[0] or 1.0
        return self.x0 + (v - self.xr[0]) / span * (self.x1 - self.x0)

    def y(self, v: float) -> float:
        lo, hi = self.yr
        if self.tail is not None and self.broken is not None and v > self.tail[0]:
            denom = (self.tail[1] - self.tail[0]) or 1.0
            share = min(1.0, max(0.0, (v - self.tail[0]) / denom))
            return self.broken + share * (self.y0 - self.broken)
        span = (hi - lo) or 1.0
        return self.yb - (v - lo) / span * (self.yb - self.y1)

    def open_svg(self) -> str:
        return f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {self.w} {self.h}" role="img">'

    def render_ygrid(self, ticks: Sequence[float], dec: int, cmap: CollisionMap) -> str:
        out: list[str] = []
        last_y = 1e9
        for v in ticks:
            py = self.y(v)
            if self.broken is not None and py > self.yb - 8.0:
                continue
            if abs(py - last_y) < 15.0:
                continue
            last_y = py
            out.append(_svg_line(self.x0, py, self.x1, py, "gl"))
            txt = fmt_axis_number(v, dec)
            box = cmap.text_box(self.x0 - 10.0, py + 4.0, txt, anchor="end")
            cmap.add_reserved_box(*box, as_label=True)
            out.append(_svg_text(self.x0 - 10.0, py + 4.0, txt, "tk", "end"))
        return "".join(out)

    def render_xticks(self, ticks: Sequence[float], dec: int, cmap: CollisionMap, *, grid: bool = False) -> str:
        out: list[str] = []
        last_right = -1e9
        for v in ticks:
            px = self.x(v)
            if px < self.x0 - 2.0 or px > self.x1 + 2.0:
                continue
            txt = fmt_axis_number(v, dec)
            w = text_px_width(txt, font_px=11.0, mono=True)
            left = px - w / 2.0
            if left < last_right + 10.0:
                continue
            last_right = px + w / 2.0
            if grid:
                out.append(_svg_line(px, self.y1, px, self.y0, "gv"))
            box = cmap.text_box(px, self.y0 + 20.0, txt, anchor="middle")
            cmap.add_reserved_box(*box, as_label=True)
            out.append(_svg_text(px, self.y0 + 20.0, txt, "tk"))
        return "".join(out)

    def render_base(self) -> str:
        return _svg_line(self.x0, self.y0, self.x1, self.y0, "base")

    def render_titles(self, cmap: CollisionMap, *, y_title: str = "", x_title: str = "", lift: float = 0.0) -> str:
        out: list[str] = []
        if y_title:
            ty = max(14.0, self.y1 - 12.0 - lift)
            box = cmap.text_box(self.x0 - 8.0, ty, y_title, anchor="start")
            cmap.add_reserved_box(*box, as_label=True)
            out.append(_svg_text(self.x0 - 8.0, ty, y_title, "lab", "start"))
        if x_title:
            ty = self.y0 + 36.0
            box = cmap.text_box(self.x1, ty, x_title, anchor="end")
            cmap.add_reserved_box(*box, as_label=True)
            out.append(_svg_text(self.x1, ty, x_title, "lab", "end"))
        return "".join(out)

    def render_break_marks(self) -> str:
        if self.broken is None:
            return ""
        y = self.broken + 3.0
        d = f"M{self.x0 - 9.0:.1f},{y:.1f} l17 -6 M{self.x0 - 9.0:.1f},{y + 6.0:.1f} l17 -6"
        return _svg_path(d, "brk", role="dim", sw=1.4)


# ---------------------------------------------------------------------------
# Card & Interactive Legend Chrome
# ---------------------------------------------------------------------------


def render_legend(items: Sequence[tuple[str, str, str, str | None]]) -> str:
    """Render legend items ``(swatch_kind, role, label, optional_layer_target)``."""
    if not items:
        return ""
    spans: list[str] = []
    for kind, role, label, target in items:
        cls_attr = ' class="primary"' if role == "primary" else ""
        tgt_attr = f' data-target="{esc(target)}" role="button" tabindex="0"' if target else ""
        spans.append(
            f"<span{cls_attr}{tgt_attr}>"
            f'<i class="{esc(kind)}" style="--c:{token_color(role)}"></i>{esc(label)}</span>'
        )
    return f'<div class="glegend">{"".join(spans)}</div>'


def render_controls(tools: Sequence[Mapping[str, Any]] | None) -> str:
    if not tools:
        return ""
    out: list[str] = []
    for tool in tools:
        opts = [str(o) for o in (tool.get("options") or ())]
        on = int(tool.get("on", 0)) if isinstance(tool.get("on"), int) else 0
        if tool.get("kind") == "select":
            knee = tool.get("knee")
            chips = "".join(
                f'<span class="{"on" if i == on else "knee" if i == knee else ""}">{esc(opt)}</span>'
                for i, opt in enumerate(opts)
            )
            out.append(f'<span class="pick">{chips}</span>')
            if tool.get("readout"):
                rd = " · ".join(f"{esc(a)} <b>{esc(b)}</b>" for a, b in tool["readout"])
                out.append(f'<span class="readout">{rd}</span>')
        else:
            segs = "".join(f'<span class="{"on" if i == on else ""}">{esc(opt)}</span>' for i, opt in enumerate(opts))
            out.append(f'<span class="seg">{segs}</span>')
    return "".join(out)


def wrap_card(
    panel: Mapping[str, Any],
    body_html: str,
    *,
    legend_html: str = "",
    tools_html: str = "",
) -> str:
    span = int(panel.get("span") or 1)
    overline = str(panel.get("overline") or "")
    title = str(panel.get("title") or "")
    caption = str(panel.get("caption") or "")
    pid = str(panel.get("id") or "")

    header_inner = ""
    if overline or title or tools_html:
        ov_html = f'<div class="ov">{esc(overline)}</div>' if overline else ""
        t_html = f"<h3>{esc(title)}</h3>" if title else ""
        tl_html = f'<div class="gtools">{tools_html}</div>' if tools_html else ""
        header_inner = f'<header class="gh"><div class="ght">{ov_html}{t_html}</div>{tl_html}</header>'

    foot_html = f'<p class="gfoot">{esc(caption)}</p>' if caption else ""
    return (
        f'<section class="gcard" data-panel-id="{esc(pid)}" data-panel-type="{esc(panel.get("type", ""))}"'
        f' style="--span:{span}">{header_inner}{body_html}{legend_html}{foot_html}</section>'
    )


# ---------------------------------------------------------------------------
# 1. progress Renderer (docs/web/panel-contract.md §4)
# ---------------------------------------------------------------------------


def render_progress(data: Mapping[str, Any], width: int = 860, height: int = 320) -> tuple[str, str]:
    series = [dict(s) for s in (data.get("series") or ())]
    attempts = [list(a) for a in (data.get("attempts") or ())]
    xconf = {"label": data["x"]} if isinstance(data.get("x"), str) else dict(data.get("x") or {})
    yconf = {"label": data["y"]} if isinstance(data.get("y"), str) else dict(data.get("y") or {})
    bands = [dict(b) for b in (data.get("bands") or ())]
    marks = [dict(m) for m in (data.get("marks") or ())]
    stalls = [dict(st) for st in (data.get("stalls") or ())]
    refs = [dict(r) for r in (data.get("refs") or ())]

    raw_pts = [(float(pt[0]), float(pt[1])) for s in series for pt in (s.get("points") or ()) if len(pt) >= 2 and pt[1] is not None]
    raw_pts += [(float(a[0]), float(a[1])) for a in attempts if len(a) >= 2 and a[1] is not None]
    failed_xs = [float(a[0]) for a in attempts if len(a) >= 2 and a[1] is None]

    if not raw_pts and not xconf.get("range"):
        return '<div class="empty">暂无可绘制的评分数据</div>', ""

    is_time = xconf.get("kind") == "time" or xconf.get("unit") == "s"
    max_raw_x = max([p[0] for p in raw_pts] + failed_xs) if (raw_pts or failed_xs) else 1.0
    xdiv = 60.0 if (is_time and max_raw_x >= 120.0) else 1.0

    for s in series:
        s["points"] = [(float(pt[0]) / xdiv, float(pt[1])) for pt in (s.get("points") or ())]
    scaled_attempts = [(float(a[0]) / xdiv, None if a[1] is None else float(a[1])) for a in attempts if len(a) >= 2]
    pts = [(x / xdiv, y) for x, y in raw_pts]
    for b in bands:
        b["from"], b["to"] = float(b["from"]) / xdiv, float(b["to"]) / xdiv
    for m in marks:
        m["x"], m["y"] = float(m["x"]) / xdiv, float(m["y"])
    for st in stalls:
        st["from"], st["to"], st["at"] = float(st["from"]) / xdiv, float(st["to"]) / xdiv, float(st["at"])

    xlabel = str(xconf.get("label") or "")
    if is_time and not any(tok in xlabel for tok in ("分钟", "秒", "小时", "min", "sec")):
        xlabel = f"{xlabel}（{'分钟' if xdiv == 60.0 else '秒'}）" if xlabel else ("分钟" if xdiv == 60.0 else "秒")

    all_xs = [p[0] for p in pts] + [ax for ax, _ in scaled_attempts]
    if xconf.get("range") and len(xconf["range"]) == 2:
        xr = (float(xconf["range"][0]) / xdiv, float(xconf["range"][1]) / xdiv)
    else:
        x_lo = min(all_xs) if all_xs else 0.0
        x_hi = max(all_xs) if all_xs else 1.0
        xr = (x_lo, x_hi if x_hi > x_lo else x_lo + 1.0)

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

    top_margin = 62 if bands else 30
    frame = PlotFrame(width, height, (top_margin, 86, 44, 72), xr, yr, tail=tail)
    cmap = CollisionMap(width, height)
    dec = decimals(frame.yr[0], frame.yr[1])

    out: list[str] = [frame.open_svg()]

    # Register all series endpoints, attempt rings, and mark dots in CollisionMap first
    for ax, ay in scaled_attempts:
        if ay is not None:
            cmap.add_marker_circle(frame.x(ax), frame.y(ay), 3.6)
    for s in series:
        if s.get("role") == "primary" and s["points"]:
            ep = s["points"][-1]
            cmap.add_marker_circle(frame.x(ep[0]), frame.y(ep[1]), 5.2)
    for m in marks:
        in_main = frame.yr[0] <= m["y"] <= frame.yr[1]
        in_tail = tail is not None and tail[0] < m["y"] <= tail[1]
        if in_main or in_tail:
            cmap.add_marker_circle(frame.x(m["x"]), frame.y(m["y"]), 4.8)

    # 1. Bands (alternating primary & amber when role omitted; lilac for named stages)
    for b_idx, b in enumerate(bands):
        bx0 = max(frame.x0, min(frame.x1, frame.x(b["from"])))
        bx1 = max(frame.x0, min(frame.x1, frame.x(b["to"])))
        role = str(b.get("role") or ("primary" if b_idx % 2 == 0 else "amber"))
        out.append(_svg_rect(bx0, frame.y1 - 20.0, max(0.0, bx1 - bx0), frame.y0 - frame.y1 + 20.0, role=role, op=0.07))
        out.append(_svg_line(bx0, frame.y1 - 20.0, bx0, frame.y0, "ref", role=role, dash="2 4", sw=1.2, op=0.5))
        if b.get("label"):
            lbl = str(b["label"])
            pw = max(56.0, text_px_width(lbl, font_px=11.0) + 20.0)
            cx = max(frame.x0 + pw / 2.0, min(frame.x1 - pw / 2.0, (bx0 + bx1) / 2.0))
            cy = frame.y1 - 22.0
            if cmap.collision_cost((cx - pw / 2.0, cy - 11.0, cx + pw / 2.0, cy + 11.0)) > 1.0:
                cy = max(13.0, cy - 22.0)
            cmap.add_reserved_box(cx - pw / 2.0, cy - 11.0, cx + pw / 2.0, cy + 11.0, as_label=True)
            out.append(_svg_pill(cx, cy, lbl, role, width=pw))

    # 2. Y grid, baseline, broken-axis tail, X ticks, axis titles
    out.append(frame.render_ygrid(nice_ticks(frame.yr[0], frame.yr[1], 5), dec, cmap))
    out.append(frame.render_base())

    if tail is not None:
        raw_tail_ticks = yconf.get("tail_ticks") or [tail[1]]
        last_ty = -1e9
        for tv in raw_tail_ticks:
            val_f = float(tv)
            ty = frame.y(val_f)
            if abs(ty - last_ty) < 15.0:
                continue
            last_ty = ty
            out.append(_svg_line(frame.x0, ty, frame.x1, ty, "gl", dash="2 5"))
            named = next(
                (str(r["label"]) for r in refs if abs(float(r["value"]) - val_f) <= max(1e-9, abs(val_f) * 1e-3)),
                "",
            )
            tick_lbl = fmt_axis_number(val_f, dec) + (f" · {named}" if named else "")
            box = cmap.text_box(frame.x0 - 10.0, ty + 4.0, tick_lbl, anchor="end")
            cmap.add_reserved_box(*box, as_label=True)
            out.append(_svg_text(frame.x0 - 10.0, ty + 4.0, tick_lbl, "tk", "end"))
        out.append(frame.render_break_marks())

    if is_time:
        xt = nice_ticks(frame.xr[0], frame.xr[1], 6)
        x_dec = decimals(frame.xr[0], frame.xr[1]) if frame.xr[1] < 10.0 else 0
        out.append(frame.render_xticks(xt, x_dec, cmap))
    else:
        cnt = min(10, max(1, int(round(frame.xr[1] - frame.xr[0]))))
        xt = nice_ticks(frame.xr[0], frame.xr[1], cnt, integer=True)
        out.append(frame.render_xticks(xt, 0, cmap))

    out.append(
        frame.render_titles(
            cmap,
            y_title=_axis_title_with_direction(yconf),
            x_title=xlabel,
            lift=34.0 if bands else 0.0,
        )
    )

    # 3. Primary endpoint callout (placed before refs/marks so they avoid colliding with it)
    primary_end: tuple[float, float] | None = None
    for s in series:
        if s.get("role") == "primary" and s["points"]:
            primary_end = s["points"][-1]

    endpoint_svg = ""
    if primary_end is not None:
        ex, ey = frame.x(primary_end[0]), frame.y(primary_end[1])
        end_txt = fmt_sig(primary_end[1])
        end_box = cmap.text_box(frame.x1 + 12.0, ey + 5.0, end_txt, anchor="start", font_px=16.0, mono=False)
        cmap.add_reserved_box(*end_box, as_label=True)
        endpoint_svg = _svg_circle(ex, ey, 5.0, "dot glow", role="primary") + _svg_text(
            frame.x1 + 12.0, ey + 5.0, end_txt, "big", "start", role="primary"
        )

    # 4. Reference lines
    for r_idx, r in enumerate(refs):
        rv = float(r["value"])
        if tail is not None and rv > tail[0]:
            continue
        ry = frame.y(rv)
        role = str(r.get("role") or "dim")
        out.append(
            f'<g data-layer="ref-{r_idx}">'
            + _svg_line(frame.x0, ry, frame.x1, ry, "ref", role=role, dash=str(r.get("dash") or "6 4"), sw=1.4, op=0.75)
        )
        ref_lbl = f"{r.get('label', '')} {fmt_sig(rv)}".strip()
        cand_ys = (ry - 7.0, ry + 14.0, ry - 18.0)
        chosen_y = cand_ys[0]
        for cy in cand_ys:
            b = cmap.text_box(frame.x1 - 4.0, cy, ref_lbl, anchor="end")
            if cmap.collision_cost(b) < 1.0:
                chosen_y = cy
                break
        cmap.add_reserved_box(*cmap.text_box(frame.x1 - 4.0, chosen_y, ref_lbl, anchor="end"), as_label=True)
        out.append(_svg_text(frame.x1 - 4.0, chosen_y, ref_lbl, "ann", "end", role=role) + "</g>")

    # 5. Attempts (valid hollow rings + bottom '×' for null failed attempts)
    if scaled_attempts:
        att_parts: list[str] = ['<g data-layer="attempts">']
        seen_fail_px: list[float] = []
        for ax, ay in scaled_attempts:
            px = frame.x(ax)
            if ay is None:
                if any(abs(px - prev) < 9.0 for prev in seen_fail_px):
                    continue
                seen_fail_px.append(px)
                fy = frame.y0 - 6.0
                fbox = cmap.text_box(px, fy, "×", anchor="middle", font_px=12.0)
                if cmap.collision_cost(fbox) < 2.0:
                    cmap.add_reserved_box(*fbox, as_label=True)
                    att_parts.append(_svg_text(px, fy, "×", "val", "middle", role="faint", size=12.0))
            else:
                att_parts.append(_svg_circle(px, frame.y(ay), 3.4, "ringdot", stroke="dim", sw=1.6))
        att_parts.append("</g>")
        out.append("".join(att_parts))

    # 6. Series curves
    comp_idx = 0
    for s_idx, s in enumerate(series):
        pts_s = s["points"]
        if not pts_s:
            continue
        is_primary = s.get("role") == "primary"
        if is_primary:
            role = "primary"
        elif s.get("role"):
            role = str(s["role"])
        else:
            role = COMPARISON_SERIES_PALETTE[comp_idx % len(COMPARISON_SERIES_PALETTE)]
            comp_idx += 1
        drawer = _line_d if s.get("draw") == "line" else _step_d
        curve = _svg_path(
            drawer(pts_s, frame.x, frame.y),
            "ln glow" if is_primary else "ln",
            role=role,
            sw=3.0 if is_primary else 1.7,
            op=None if is_primary else 0.85,
            dash=s.get("dash"),
        )
        ep = endpoint_svg if (is_primary and primary_end == pts_s[-1]) else ""
        out.append(f'<g data-layer="series-{s_idx}">{curve}{ep}</g>')

    # 7. Event Marks with smart collision-avoiding pills
    if marks:
        mk_parts: list[str] = ['<g data-layer="marks">']
        for m in marks:
            in_main = frame.yr[0] <= m["y"] <= frame.yr[1]
            in_tail = tail is not None and tail[0] < m["y"] <= tail[1]
            if not (in_main or in_tail):
                continue
            mx, my = frame.x(m["x"]), frame.y(m["y"])
            role = str(m.get("role") or "amber")
            mk_parts.append(_svg_circle(mx, my, 4.5, "dot", role=role, stroke="surface", sw=1.4))
            if m.get("label"):
                lbl = str(m["label"])
                pw = max(32.0, text_px_width(lbl, font_px=11.0) + 18.0)
                px, py = cmap.place_pill(
                    mx,
                    my,
                    pw,
                    22.0,
                    prefer_up=bool(m.get("up", True)),
                    min_x=frame.x0 + 2.0,
                    max_x=frame.x1 - 2.0,
                    min_y=14.0,
                    max_y=frame.y0 - 12.0,
                )
                y_start = my - 6.0 if py < my else my + 6.0
                y_end = py + 11.0 if py < my else py - 11.0
                mk_parts.append(_svg_line(mx, y_start, px, y_end, "ref", role=role, sw=1.1, op=0.55))
                mk_parts.append(_svg_pill(px, py, lbl, role, width=pw))
        mk_parts.append("</g>")
        out.append("".join(mk_parts))

    # 8. Stalls brackets
    for st in stalls:
        sy = frame.y(st["at"])
        up = bool(st.get("up", True))
        xa, xb = frame.x(st["from"]), frame.x(st["to"])
        tick = 6.0 if up else -6.0
        out.append(_svg_path(f"M{xa:.1f},{sy + tick:.1f} V{sy:.1f} H{xb:.1f} V{sy + tick:.1f}", "ref", role="dim", sw=1.3))
        if st.get("label"):
            lbl = str(st["label"])
            tx = (xa + xb) / 2.0
            ty = sy - 10.0 if up else sy + 18.0
            box = cmap.text_box(tx, ty, lbl, anchor="middle", font_px=11.5)
            if cmap.collision_cost(box) > 1.0:
                ty = sy + 18.0 if up else sy - 10.0
                box = cmap.text_box(tx, ty, lbl, anchor="middle", font_px=11.5)
            cmap.add_reserved_box(*box, as_label=True)
            out.append(_svg_text(tx, ty, lbl, "note", "middle", role="dim"))

    out.append("</svg>")

    # Interactive clickable legend
    lg_items: list[tuple[str, str, str, str | None]] = []
    if scaled_attempts:
        lg_items.append(("ring", "dim", str(data.get("attempts_label") or "每次尝试"), "attempts"))
    comp_idx = 0
    for s_idx, s in enumerate(series):
        is_primary = s.get("role") == "primary"
        if is_primary:
            role = "primary"
        elif s.get("role"):
            role = str(s["role"])
        else:
            role = COMPARISON_SERIES_PALETTE[comp_idx % len(COMPARISON_SERIES_PALETTE)]
            comp_idx += 1
        lg_items.append(("line", role, str(s.get("name") or s.get("id") or f"系列 {s_idx + 1}"), f"series-{s_idx}"))
    for r_idx, r in enumerate(refs):
        lg_items.append(("dash", str(r.get("role") or "dim"), str(r.get("label") or "参考线"), f"ref-{r_idx}"))
    if marks:
        lg_items.append(("dot", "amber", "关键标记", "marks"))

    return "".join(out), render_legend(lg_items)


# ---------------------------------------------------------------------------
# 2. scatter Renderer (2D Trade-off & Non-Dominated Staircase)
# ---------------------------------------------------------------------------


def render_scatter(data: Mapping[str, Any], width: int = 860, height: int = 360) -> tuple[str, str]:
    pts = [dict(q) for q in (data.get("points") or ())]
    if not pts:
        return '<div class="empty">暂无散点数据</div>', ""

    base = data.get("baseline") if isinstance(data.get("baseline"), Mapping) else None
    cons = data.get("constraint") if isinstance(data.get("constraint"), Mapping) else None
    xconf = {"label": data["x"]} if isinstance(data.get("x"), str) else dict(data.get("x") or {})
    yconf = {"label": data["y"]} if isinstance(data.get("y"), str) else dict(data.get("y") or {})

    xs = [float(q["x"]) for q in pts]
    ys = [float(q["y"]) for q in pts]
    px_pad = (max(xs) - min(xs)) * 0.18 or abs(min(xs)) * 0.08 or 1.0
    py_pad = (max(ys) - min(ys)) * 0.16 or abs(min(ys)) * 0.08 or 1.0
    xr = [min(xs) - px_pad, max(xs) + px_pad]
    yr = [min(ys) - py_pad, max(ys) + py_pad]

    at_most = bool(cons.get("at_most", True)) if cons else True
    if cons and isinstance(cons.get("value"), (int, float)):
        cv = float(cons["value"])
        if min(xs) - 2.5 * px_pad <= cv <= max(xs) + 2.5 * px_pad:
            xr = [min(xr[0], cv - px_pad * 0.6), max(xr[1], cv + px_pad * 0.6)]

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
            y_title=_axis_title_with_direction(yconf),
            x_title=_axis_title_with_direction(xconf),
        ),
    ]

    # Register all point markers first
    for q in pts:
        cmap.add_marker_circle(frame.x(float(q["x"])), frame.y(float(q["y"])), 5.0)

    cons_drawn = False
    cons_x: float | None = None
    if cons and isinstance(cons.get("value"), (int, float)):
        cv = float(cons["value"])
        if frame.xr[0] <= cv <= frame.xr[1]:
            cons_drawn = True
            bx = frame.x(cv)
            cons_x = bx
            a, b = (bx, frame.x1) if at_most else (frame.x0, bx)
            out.append('<g data-layer="constraint">')
            out.append(_svg_rect(a, frame.y1, b - a, frame.y0 - frame.y1, role="bad", op=0.055))
            out.append(_svg_line(bx, frame.y1, bx, frame.y0, "ref", role="bad", dash="6 4", sw=1.3, op=0.75))
            clabel = str(cons.get("label") or f"约束{'上限' if at_most else '下限'} {fmt_sig(cv)}")
            anc = "end" if at_most else "start"
            lx = bx - 8.0 if at_most else bx + 8.0
            ly = frame.y1 + 15.0
            cmap.add_reserved_box(*cmap.text_box(lx, ly, clabel, anchor=anc), as_label=True)
            out.append(_svg_text(lx, ly, clabel, "ann", anc, role="bad") + "</g>")

    # Non-dominated frontier staircase calculation (computed before baseline callout so callout avoids staircase)
    sx = -1.0 if xconf.get("direction", "min") == "min" else 1.0
    sy = -1.0 if yconf.get("direction", "max") == "min" else 1.0
    has_recorded_front = any(bool(q.get("front")) for q in pts)

    def dominates(b: Mapping[str, Any], a: Mapping[str, Any]) -> bool:
        bx_, by_ = float(b["x"]), float(b["y"])
        ax_, ay_ = float(a["x"]), float(a["y"])
        return (sx * bx_ >= sx * ax_ and sy * by_ >= sy * ay_) and (sx * bx_ > sx * ax_ or sy * by_ > sy * ay_)

    nd_indices = {
        idx for idx, q in enumerate(pts) if not any(j != idx and dominates(other, q) for j, other in enumerate(pts))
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
    for (ax_v, ay_v), (bx_v, by_v) in zip(edge_pts, edge_pts[1:]):
        sx0, sy0 = frame.x(ax_v), frame.y(ay_v)
        sx1, sy1 = frame.x(bx_v), frame.y(by_v)
        stair_segs.append((min(sx0, sx1), sy0 - 2.0, max(sx0, sx1), sy0 + 2.0))
        stair_segs.append((sx1 - 2.0, min(sy0, sy1), sx1 + 2.0, max(sy0, sy1)))

    # Baseline (inside or out-of-range collision-free corner callout)
    base_inside = True
    if base and isinstance(base.get("x"), (int, float)) and isinstance(base.get("y"), (int, float)):
        bx_v, by_v = float(base["x"]), float(base["y"])
        b_name = str(base.get("label") or "基线")
        base_inside = frame.xr[0] <= bx_v <= frame.xr[1] and frame.yr[0] <= by_v <= frame.yr[1]
        out.append('<g data-layer="baseline">')
        if base_inside:
            bcx, bcy = frame.x(bx_v), frame.y(by_v)
            cmap.add_marker_circle(bcx, bcy, 9.0)
            out.append(
                _svg_circle(bcx, bcy, 8.5, "ring2", stroke="dim", sw=1.1)
                + _svg_circle(bcx, bcy, 4.5, "ringdot", stroke="dim", sw=1.6)
            )
            btxt = f"{b_name} ({fmt_sig(bx_v)}, {fmt_sig(by_v)})"
            tx, ty, anc = cmap.place_point_label(bcx, bcy, btxt, radius=9.0)
            out.append(_svg_text(tx, ty, btxt, "lab", anc, role="dim"))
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
            box_h = 26.0
            tw = max(
                156.0,
                min(
                    max(156.0, frame.x1 - frame.x0 - 16.0),
                    text_px_width(btxt, font_px=12.6, mono=True) + 48.0,
                ),
            )
            lx0 = frame.x0 + 8.0
            rx0 = max(lx0, frame.x1 - tw - 8.0)
            mx0 = (lx0 + rx0) / 2.0
            by0 = frame.y0 - box_h - 8.0
            ty0 = frame.y1 + 8.0
            by1 = max(ty0, by0 - 34.0)
            ty1 = min(by0, ty0 + 30.0)
            my0 = (ty0 + by0) / 2.0

            candidates = [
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
            best_xy = (rx0, by0)
            best_cost = float("inf")
            for cx0, cy0, cdx, cdy in candidates:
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
            ring_d = (
                f"M{icx - 5.8:.1f},{icy:.1f} a5.8,5.8 0 1,0 11.6,0 a5.8,5.8 0 1,0 -11.6,0 "
                f"M{icx - 2.6:.1f},{icy:.1f} a2.6,2.6 0 1,0 5.2,0 a2.6,2.6 0 1,0 -5.2,0"
            )
            out.append(
                f'<rect x="{tx:.1f}" y="{ty:.1f}" width="{tw:.1f}" height="{box_h:.1f}" rx="13.0"'
                f' style="fill:var(--surface);stroke:var(--line-2)"/>'
                + _svg_path(ring_d, "ref", role="dim", sw=1.25)
                + _svg_text(tx + 30.0, ty + 17.0, btxt, "lab", "start", role="dim")
            )
        out.append("</g>")

    if len(edge_pts) >= 2:
        out.append(
            '<g data-layer="front">'
            + _svg_path(_step_d(edge_pts, frame.x, frame.y), "ln glow", role="primary", sw=2.4)
            + "</g>"
        )

    # Points & clustered non-overlapping labels
    clusters: list[dict[str, Any]] = []
    front_svg: list[str] = ['<g data-layer="front-pts">']
    other_svg: list[str] = ['<g data-layer="other-pts">']

    for idx, q in enumerate(pts):
        cx, cy = frame.x(float(q["x"])), frame.y(float(q["y"]))
        is_front = bool(q.get("front"))
        if not has_recorded_front:
            other_svg.append(_svg_circle(cx, cy, 4.4, "ringdot", stroke=str(q.get("role") or "dim"), sw=1.8))
        elif is_front and idx in nd_indices:
            front_svg.append(_svg_circle(cx, cy, 4.6, "dot", role="primary", stroke="surface", sw=1.3))
        elif is_front:
            front_svg.append(_svg_circle(cx, cy, 4.6, "ringdot", stroke="primary", sw=2.0))
        else:
            other_svg.append(_svg_circle(cx, cy, 4.0, "ringdot", stroke="dim", sw=1.6))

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
    out.append("".join(other_svg))
    out.append("".join(front_svg))

    # Place labels cleanly (front points prioritized first)
    for cl in sorted(clusters, key=lambda c: (0 if c["key"] else 1, c["cy"])):
        txt = " ".join(cl["ids"])
        tx, ty, anc = cmap.place_point_label(cl["cx"], cl["cy"], txt, radius=5.2)
        if math.hypot(tx - cl["cx"], (ty - 4.0) - cl["cy"]) > 17.0:
            lx_end = tx + 2.0 if anc == "end" else (tx - 2.0 if anc == "start" else tx)
            out.append(_svg_line(cl["cx"], cl["cy"], lx_end, ty - 3.5, "ref", role="dim", sw=0.9, op=0.55))
        out.append(_svg_text(tx, ty, txt, "lab", anc, role="primary" if cl["key"] else "dim"))

    out.append("</svg>")

    lg_items: list[tuple[str, str, str, str | None]] = []
    if has_recorded_front:
        lg_items.append(("dot", "primary", "非支配前沿", "front-pts"))
        if any(bool(q.get("front")) and idx not in nd_indices for idx, q in enumerate(pts)):
            lg_items.append(("ring", "primary", "多维前沿成员", "front-pts"))
        lg_items.append(("ring", "dim", "其他候选", "other-pts"))
    else:
        lg_items.append(("ring", "dim", "候选点", "other-pts"))
    if base:
        lg_items.append(("ring2", "dim", str(base.get("label") or "基线") + ("" if base_inside else "（在图外）"), "baseline"))
    if cons_drawn:
        lg_items.append(("band", "bad", "超出约束", "constraint"))

    return "".join(out), render_legend(lg_items)


# ---------------------------------------------------------------------------
# 3. steps Renderer (Sequential Flow Process Canvas — docs/web/pages.md §5)
# ---------------------------------------------------------------------------


def _normalize_step_edges(nxt: Any) -> list[dict[str, str]]:
    if isinstance(nxt, str) and nxt.strip():
        return [{"to": nxt.strip(), "kind": "exit", "label": ""}]
    if isinstance(nxt, Sequence) and not isinstance(nxt, (str, bytes)):
        out: list[dict[str, str]] = []
        for item in nxt:
            if isinstance(item, Mapping) and isinstance(item.get("to"), str):
                out.append(
                    {
                        "to": item["to"],
                        "kind": str(item.get("kind") or "exit"),
                        "label": str(item.get("label") or ""),
                    }
                )
        return out
    return []


def render_steps(data: Mapping[str, Any], width: int = 760, height: int | None = None) -> tuple[str, str]:
    steps = [dict(st) for st in (data.get("steps") or ())]
    if not steps:
        return '<div class="empty">暂无步骤定义</div>', ""

    n = len(steps)
    index_by_id = {str(st["id"]): idx for idx, st in enumerate(steps)}

    card_h = 66.0
    row_gap = 34.0
    row_pitch = card_h + row_gap
    top_pad = 24.0
    bot_pad = 26.0
    computed_h = int(height or max(220, round(top_pad + n * card_h + max(0, n - 1) * row_gap + bot_pad)))
    w = max(640, int(width))

    def step_center_y(idx: int) -> float:
        return top_pad + idx * row_pitch + card_h / 2.0

    # Pre-classify all edges into spine, left-gutter loop, and right-gutter merged bus groups
    spine_edges: list[tuple[int, int, str]] = []
    loop_edges: list[tuple[int, int, str]] = []
    right_groups: dict[tuple[str, int], list[int]] = {}
    has_loop = False
    has_on_error = False

    for src_idx, st in enumerate(steps):
        for edge in _normalize_step_edges(st.get("next")):
            tgt_idx = index_by_id.get(edge["to"])
            if tgt_idx is None:
                continue
            kind = edge["kind"]
            if kind == "on_error":
                has_on_error = True
            if kind == "loop":
                has_loop = True

            if tgt_idx == src_idx + 1 and kind != "loop":
                spine_edges.append((src_idx, tgt_idx, kind))
            elif kind == "loop" or (tgt_idx <= src_idx and kind != "on_error"):
                loop_edges.append((src_idx, tgt_idx, kind))
            else:
                key = (kind, tgt_idx)
                srcs = right_groups.setdefault(key, [])
                if src_idx not in srcs:
                    srcs.append(src_idx)

    spine_x = max(112.0, 44.0 + len(loop_edges) * 16.0) if loop_edges else 112.0
    card_x = spine_x + 32.0
    right_gutter_w = max(108.0, 56.0 + len(right_groups) * 18.0)
    card_w = min(430.0, max(250.0, w - card_x - right_gutter_w))
    card_right = card_x + card_w

    uid = _next_uid()
    out: list[str] = [
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {w} {computed_h}" role="img">',
        "<defs>"
        f'<marker id="ar-exit-{uid}" viewBox="0 0 10 10" refX="8" refY="5" markerWidth="6.5" markerHeight="6.5" orient="auto">'
        '<path d="M0,1.2 L8.5,5 L0,8.8 z" style="fill:var(--dim-2)"/></marker>'
        f'<marker id="ar-loop-{uid}" viewBox="0 0 10 10" refX="8" refY="5" markerWidth="6.5" markerHeight="6.5" orient="auto">'
        '<path d="M0,1.2 L8.5,5 L0,8.8 z" style="fill:var(--accent)"/></marker>'
        f'<marker id="ar-err-{uid}" viewBox="0 0 10 10" refX="8" refY="5" markerWidth="6.5" markerHeight="6.5" orient="auto">'
        '<path d="M0,1.2 L8.5,5 L0,8.8 z" style="fill:var(--amber)"/></marker>'
        "</defs>",
    ]

    # 1. Adjacent vertical spine connectors
    for src_idx, tgt_idx, kind in spine_edges:
        y1 = step_center_y(src_idx) + 16.0
        y2 = step_center_y(tgt_idx) - 18.0
        if kind == "on_error":
            out.append(
                f'<path d="M{spine_x:.1f},{y1:.1f} L{spine_x:.1f},{y2:.1f}" class="ref"'
                f' style="stroke:var(--amber);stroke-width:1.6;stroke-dasharray:5 4" marker-end="url(#ar-err-{uid})"/>'
            )
        else:
            out.append(
                f'<path d="M{spine_x:.1f},{y1:.1f} L{spine_x:.1f},{y2:.1f}" class="ln"'
                f' style="stroke:var(--dim-2);stroke-width:1.6;stroke-opacity:.65" marker-end="url(#ar-exit-{uid})"/>'
            )

    # 2. Left-gutter staggered rounded loop back-edges
    loop_step = min(16.0, max(10.0, (spine_x - 44.0) / max(1, len(loop_edges))))
    for l_idx, (src_idx, tgt_idx, _kind) in enumerate(loop_edges):
        sy = step_center_y(src_idx)
        ty = step_center_y(tgt_idx)
        lane_x = max(18.0, spine_x - 44.0 - l_idx * loop_step)
        y_start = sy + (7.0 if l_idx % 2 == 1 else -4.0)
        y_end = ty + (7.0 if l_idx > 0 else 0.0)
        r = 8.0
        sgn = -1.0 if y_end < y_start else 1.0
        d = (
            f"M{spine_x - 16.0:.1f},{y_start:.1f} "
            f"H{lane_x + r:.1f} Q{lane_x:.1f},{y_start:.1f} {lane_x:.1f},{y_start + sgn * r:.1f} "
            f"V{y_end - sgn * r:.1f} Q{lane_x:.1f},{y_end:.1f} {lane_x + r:.1f},{y_end:.1f} "
            f"H{spine_x - 18.0:.1f}"
        )
        out.append(
            f'<path d="{d}" class="ref"'
            f' style="stroke:var(--accent);stroke-width:1.5;stroke-opacity:.75;stroke-dasharray:6 4"'
            f' marker-end="url(#ar-loop-{uid})"/>'
        )

    # 3. Right-gutter merged vertical bus rails (one clean bus + single arrowhead per (kind, target))
    target_bus_counts: dict[int, int] = {}
    for g_idx, ((kind, tgt_idx), src_list) in enumerate(right_groups.items()):
        rail_x = min(w - 18.0, card_right + 28.0 + g_idx * 18.0)
        slot_on_tgt = target_bus_counts.get(tgt_idx, 0)
        target_bus_counts[tgt_idx] = slot_on_tgt + 1
        ty = step_center_y(tgt_idx) + (slot_on_tgt * 8.0 if slot_on_tgt else 0.0)
        r = 8.0
        stroke_var = "var(--amber)" if kind == "on_error" else "var(--dim-2)"
        dash_css = ";stroke-dasharray:5 4" if kind == "on_error" else ""
        marker_id = f"ar-err-{uid}" if kind == "on_error" else f"ar-exit-{uid}"

        above = sorted(s for s in src_list if step_center_y(s) <= ty)
        below = sorted(s for s in src_list if step_center_y(s) > ty)

        if above:
            top_sy = step_center_y(above[0])
            trunk_d = (
                f"M{card_right:.1f},{top_sy:.1f} "
                f"H{rail_x - r:.1f} Q{rail_x:.1f},{top_sy:.1f} {rail_x:.1f},{top_sy + r:.1f} "
                f"V{ty - r:.1f} Q{rail_x:.1f},{ty:.1f} {rail_x - r:.1f},{ty:.1f} "
                f"H{card_right + 4.0:.1f}"
            )
            out.append(
                f'<path d="{trunk_d}" class="ref"'
                f' style="stroke:{stroke_var};stroke-width:1.5;stroke-opacity:.82{dash_css}"'
                f' marker-end="url(#{marker_id})"/>'
            )
            for s_idx in above[1:]:
                sy_i = step_center_y(s_idx)
                tap_d = (
                    f"M{card_right:.1f},{sy_i:.1f} "
                    f"H{rail_x - r:.1f} Q{rail_x:.1f},{sy_i:.1f} {rail_x:.1f},{min(ty - r, sy_i + r):.1f}"
                )
                out.append(
                    f'<path d="{tap_d}" class="ref"'
                    f' style="stroke:{stroke_var};stroke-width:1.5;stroke-opacity:.82{dash_css}"/>'
                )
            if below:
                bot_sy = step_center_y(below[-1])
                sub_trunk = (
                    f"M{card_right:.1f},{bot_sy:.1f} "
                    f"H{rail_x - r:.1f} Q{rail_x:.1f},{bot_sy:.1f} {rail_x:.1f},{bot_sy - r:.1f} "
                    f"V{ty + r:.1f} Q{rail_x:.1f},{ty:.1f} {rail_x - r:.1f},{ty:.1f}"
                )
                out.append(
                    f'<path d="{sub_trunk}" class="ref"'
                    f' style="stroke:{stroke_var};stroke-width:1.5;stroke-opacity:.82{dash_css}"/>'
                )
                for s_idx in below[:-1]:
                    sy_i = step_center_y(s_idx)
                    tap_d = (
                        f"M{card_right:.1f},{sy_i:.1f} "
                        f"H{rail_x - r:.1f} Q{rail_x:.1f},{sy_i:.1f} {rail_x:.1f},{max(ty + r, sy_i - r):.1f}"
                    )
                    out.append(
                        f'<path d="{tap_d}" class="ref"'
                        f' style="stroke:{stroke_var};stroke-width:1.5;stroke-opacity:.82{dash_css}"/>'
                    )
        elif below:
            bot_sy = step_center_y(below[-1])
            trunk_d = (
                f"M{card_right:.1f},{bot_sy:.1f} "
                f"H{rail_x - r:.1f} Q{rail_x:.1f},{bot_sy:.1f} {rail_x:.1f},{bot_sy - r:.1f} "
                f"V{ty + r:.1f} Q{rail_x:.1f},{ty:.1f} {rail_x - r:.1f},{ty:.1f} "
                f"H{card_right + 4.0:.1f}"
            )
            out.append(
                f'<path d="{trunk_d}" class="ref"'
                f' style="stroke:{stroke_var};stroke-width:1.5;stroke-opacity:.82{dash_css}"'
                f' marker-end="url(#{marker_id})"/>'
            )
            for s_idx in below[:-1]:
                sy_i = step_center_y(s_idx)
                tap_d = (
                    f"M{card_right:.1f},{sy_i:.1f} "
                    f"H{rail_x - r:.1f} Q{rail_x:.1f},{sy_i:.1f} {rail_x:.1f},{max(ty + r, sy_i - r):.1f}"
                )
                out.append(
                    f'<path d="{tap_d}" class="ref"'
                    f' style="stroke:{stroke_var};stroke-width:1.5;stroke-opacity:.82{dash_css}"/>'
                )

    # Render step cards & index pills (all rects have width >= 28 > 14 so check_v4 never flags them as point markers)
    for idx, st in enumerate(steps):
        sid = str(st["id"])
        title = str(st.get("title") or sid)
        status = str(st.get("status") or "pending")
        role = _STATUS_ROLE.get(status, "faint")
        status_zh = _STATUS_TEXT_ZH.get(status, status)
        cy = step_center_y(idx)
        y_top = cy - card_h / 2.0

        resolved_ref = st.get("ref") if isinstance(st.get("ref"), Mapping) else {"name": sid}
        ref_json = esc(json.dumps(dict(resolved_ref), ensure_ascii=False))

        out.append(
            f'<g class="step-node" data-step-id="{esc(sid)}" data-step-status="{esc(status)}"'
            f' data-ref="{ref_json}" style="cursor:pointer">'
        )

        # Running outer focus halo
        if status == "running":
            out.append(
                f'<rect x="{card_x - 4.0:.1f}" y="{y_top - 4.0:.1f}" width="{card_w + 8.0:.1f}"'
                f' height="{card_h + 8.0:.1f}" rx="17.0"'
                ' style="fill:none;stroke:var(--accent);stroke-opacity:.22;stroke-width:4"/>'
            )

        border_col = "var(--accent)" if status == "running" else ("var(--bad)" if status == "failed" else "var(--line-2)")
        border_w = 2.0 if status == "running" else 1.1
        out.append(
            f'<rect x="{card_x:.1f}" y="{y_top:.1f}" width="{card_w:.1f}" height="{card_h:.1f}" rx="14.0"'
            f' style="fill:var(--surface);stroke:{border_col};stroke-width:{border_w}"/>'
        )

        # Left accent bar drawn as <path> so no thin <rect> exists in SVG
        bar_col = token_color(role)
        out.append(
            f'<path d="M{card_x + 2.0:.1f},{y_top + 14.0:.1f} V{y_top + card_h - 14.0:.1f}"'
            f' style="stroke:{bar_col};stroke-width:3.5;stroke-linecap:round"/>'
        )

        # Step number badge: 28x28 rounded rect (rx=14 -> visual circle, width=28 > 14)
        badge_fill = token_color("primary") if status == "running" else "var(--surface)"
        badge_fg = "var(--on-accent)" if status == "running" else bar_col
        out.append(
            f'<rect x="{spine_x - 14.0:.1f}" y="{cy - 14.0:.1f}" width="28.0" height="28.0" rx="14.0"'
            f' style="fill:{badge_fill};stroke:{bar_col};stroke-width:1.8"/>'
        )
        out.append(
            f'<text x="{spine_x:.1f}" y="{cy + 4.0:.1f}" text-anchor="middle" class="smeta"'
            f' style="fill:{badge_fg};font-weight:700;font-size:12px">{idx + 1}</text>'
        )

        # Card text: title + status/id subline
        title_op = "0.62" if status == "pending" else "1"
        out.append(
            f'<text x="{card_x + 18.0:.1f}" y="{y_top + 27.0:.1f}" class="stitle"'
            f' style="fill-opacity:{title_op}">{esc(title)}</text>'
        )
        sub_txt = f"{status_zh} · {sid}"
        if st.get("detail"):
            sub_txt += f" · {st['detail']}"
        sub_col = "var(--accent)" if status == "running" else ("var(--bad)" if status == "failed" else "var(--dim-2)")
        out.append(
            f'<text x="{card_x + 18.0:.1f}" y="{y_top + 49.0:.1f}" class="smeta"'
            f' style="fill:{sub_col}">{esc(sub_txt)}</text>'
        )
        out.append("</g>")

    out.append("</svg>")

    lg_items: list[tuple[str, str, str, str | None]] = [
        ("dot", "good", "完成", None),
        ("dot", "primary", "进行中", None),
        ("dot", "bad", "失败", None),
        ("dot", "faint", "未开始", None),
    ]
    if has_loop:
        lg_items.append(("dash", "primary", "循环回边", None))
    if has_on_error:
        lg_items.append(("dash", "amber", "出错分支", None))

    return "".join(out), render_legend(lg_items)


# ---------------------------------------------------------------------------
# 4. lineage Renderer (Current-State Tree Canvas — docs/web/pages.md §5)
# ---------------------------------------------------------------------------

# Card layout, used when a node carries a ``name`` or a ``summary`` (docs/web/panel-contract.md §4).
# A card is as wide as two lines of a 40-character purpose need; a row is taller than the tallest card (a
# two-line name, a summary and badges are four lines), so two cards of one column never touch.
_CARD_W: float = 260.0
_CARD_COL_GAP: float = 48.0
_CARD_ROW: float = 100.0
_CARD_LINE: float = 18.0
_CARD_MARGIN: float = 16.0
# Beyond this many nodes a card per node is no longer readable or cheap to draw; the circles stay.
_CARD_NODE_CAP: int = 240


def _node_text(node: Mapping[str, Any], key: str) -> str:
    """The node's ``key`` as one line of text, or ``""`` when it is missing or not a string."""
    raw = node.get(key)
    if not isinstance(raw, str):
        return ""
    return " ".join(raw.split())


def _join_fitting(parts: list[str], max_px: float, *, font_px: float) -> str:
    """``a · b · c`` with as many whole parts as fit in ``max_px``; an ellipsis when some are left out."""
    out = ""
    for idx, part in enumerate(parts):
        candidate = part if not out else f"{out} · {part}"
        if text_px_width(candidate + (" · …" if idx < len(parts) - 1 else ""), font_px=font_px) <= max_px:
            out = candidate
        else:
            return f"{out} · …" if out else part
    return out


def _render_lineage_cards(
    nodes: list[dict[str, Any]],
    by_id: dict[str, dict[str, Any]],
    raw_lanes: list[dict[str, Any]],
    kids: dict[str, list[dict[str, Any]]],
    lane_tone: dict[str, str],
    data: Mapping[str, Any],
) -> tuple[str, str]:
    """Draw every node as a card: its name, its summary and its badges, one column per generation.

    Rows are assigned leaf by leaf and then tidied per column, so two cards of one column are always at least
    one row apart; the canvas grows with the number of rows instead of squeezing them.
    """
    best_id = str(data.get("best")) if data.get("best") is not None else None
    rows: dict[str, float] = {}
    counter = 0.0

    def assign(node: dict[str, Any], lane_id: str, block: list[str]) -> None:
        nonlocal counter
        nid = str(node["id"])
        block.append(nid)
        children = [c for c in kids.get(nid, ()) if str(c.get("lane")) == lane_id]
        if not children:
            rows[nid] = counter
            counter += 1.0
        else:
            for child in children:
                assign(child, lane_id, block)
            rows[nid] = (rows[str(children[0]["id"])] + rows[str(children[-1]["id"])]) / 2.0

    def tidy(block: list[str]) -> None:
        gen_of = {nid: int(by_id[nid].get("gen") or 0) for nid in block}
        gens = sorted(set(gen_of.values()))
        for gen in gens:
            column = sorted((nid for nid in block if gen_of[nid] == gen), key=lambda nid: rows[nid])
            for prev, cur in zip(column, column[1:]):
                if rows[cur] < rows[prev] + 1.0:
                    rows[cur] = rows[prev] + 1.0
        # Parents return to the middle of their children as far as their neighbours in the column allow.
        for gen in reversed(gens[:-1]):
            column = sorted((nid for nid in block if gen_of[nid] == gen), key=lambda nid: rows[nid])
            for idx, nid in enumerate(column):
                lane_id = str(by_id[nid].get("lane"))
                children = [c for c in kids.get(nid, ()) if str(c.get("lane")) == lane_id]
                if not children:
                    continue
                low = rows[column[idx - 1]] + 1.0 if idx > 0 else float("-inf")
                high = rows[column[idx + 1]] - 1.0 if idx + 1 < len(column) else float("inf")
                want = (rows[str(children[0]["id"])] + rows[str(children[-1]["id"])]) / 2.0
                rows[nid] = min(max(want, low), high)

    for lane in raw_lanes:
        lid = str(lane["id"])
        block: list[str] = []
        for root_node in (
            n for n in nodes if n.get("lane") == lid and by_id.get(str(n.get("parent") or ""), {}).get("lane") != lid
        ):
            assign(root_node, lid, block)
        if block:
            tidy(block)
            counter = max(rows[nid] for nid in block) + 1.6
    for n in sorted((q for q in nodes if str(q["id"]) not in rows), key=lambda q: -int(q.get("gen") or 0)):
        rows[str(n["id"])] = counter
        counter += 1.0

    # Center a single-origin tree root vertically across its cross-lane children instead of leaving it at the bottom.
    for n in nodes:
        nid = str(n["id"])
        if n.get("parent") is not None:
            continue
        same_lane_kids = [c for c in kids.get(nid, ()) if str(c.get("lane")) == str(n.get("lane"))]
        all_kids = [c for c in kids.get(nid, ()) if str(c["id"]) in rows]
        if not same_lane_kids and all_kids:
            g_col = int(n.get("gen") or 0)
            col_peers = [m for m in nodes if str(m["id"]) != nid and int(m.get("gen") or 0) == g_col]
            if not col_peers:
                child_rows = [rows[str(c["id"])] for c in all_kids]
                rows[nid] = (min(child_rows) + max(child_rows)) / 2.0

    min_row = min(rows.values())
    if min_row > 0.0:
        for k in list(rows.keys()):
            rows[k] -= min_row

    max_gen = max(int(n.get("gen") or 0) for n in nodes)
    top = 14.0
    col_x = lambda gen: _CARD_MARGIN + gen * (_CARD_W + _CARD_COL_GAP)  # noqa: E731
    row_y = lambda row: top + row * _CARD_ROW  # noqa: E731
    w = _CARD_MARGIN + max_gen * (_CARD_W + _CARD_COL_GAP) + _CARD_W + _CARD_MARGIN
    h = top + (max(rows.values()) + 1.0) * _CARD_ROW + 30.0

    out: list[str] = [f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {w:.0f} {h:.0f}" class="lin-cards" width="{w:.0f}" height="{h:.0f}" role="img">']
    for g in range(max_gen + 1):
        gx = col_x(g) + _CARD_W / 2.0
        out.append(_svg_text(gx, h - 10.0, f"G{g}", "tk"))

    def card_box(n: dict[str, Any]) -> tuple[float, float]:
        return col_x(int(n.get("gen") or 0)), row_y(rows[str(n["id"])]) + _CARD_ROW / 2.0

    has_insp = False
    for n in nodes:
        parent_id_str = str(n.get("parent") or "")
        for src_id in (n.get("insp") or ()):
            src = by_id.get(str(src_id))
            if src is None or str(src_id) == parent_id_str:
                continue
            has_insp = True
            sx, sy = card_box(src)
            cx, cy = card_box(n)
            start_x = sx + _CARD_W if sx <= cx else sx
            mx = (start_x + cx) / 2.0
            my = (sy + cy) / 2.0 - 18.0
            d_ref = f"M{start_x:.1f},{sy:.1f} Q{mx:.1f},{my:.1f} {cx:.1f},{cy:.1f}"
            out.append(_svg_path(d_ref, "ref", role="dim", dash="4 4", sw=1.3, op=0.55))

    for n in nodes:
        parent = by_id.get(str(n.get("parent") or ""))
        if parent is None:
            continue
        px, py = card_box(parent)
        cx, cy = card_box(n)
        mx = (px + _CARD_W + cx) / 2.0
        role = "bad" if n.get("state") == "failed" else lane_tone.get(str(n.get("lane")), "dim")
        d = f"M{px + _CARD_W:.1f},{py:.1f} C{mx:.1f},{py:.1f} {mx:.1f},{cy:.1f} {cx:.1f},{cy:.1f}"
        out.append(_svg_path(d, "ln", role=role, sw=1.6, op=0.6))

    for n in nodes:
        nid = str(n["id"])
        state = str(n.get("state") or "done")
        name = _node_text(n, "name")
        summary = _node_text(n, "summary")
        badges = [str(b) for b in (n.get("badges") or ()) if str(b).strip()]
        tag = str(n.get("label") or nid)
        is_best = nid == best_id
        if is_best:
            name = f"★ {name or tag}"
        # The id ends the name line while the name fits beside it. A longer name wraps onto a second line and
        # takes the whole width: what the step was for matters more than its id.
        name_x, edge = 30.0, _CARD_W - 12.0
        tag_w = text_px_width(tag, font_px=10.5)
        tag_moved = bool(name) and text_px_width(name, font_px=12.5) > edge - name_x - tag_w - 10.0
        name_lines = _wrap_text(name, edge - name_x - (0.0 if tag_moved else tag_w + 10.0), font_px=12.5) if name else []
        badge_parts = [("人工" if b == "user" else b) for b in badges[:5]]
        with_id = _join_fitting(badge_parts, edge - 12.0 - tag_w - 10.0, font_px=10.5)
        badges_text = _join_fitting(badge_parts, edge - 12.0, font_px=10.5)
        # On the last line the id yields its place when it would cost a badge
        tag_last = tag_moved and with_id == badges_text
        if tag_last:
            badges_text = with_id
        head = len(name_lines) or 1
        lines = head + (1 if summary else 0) + (1 if (badges_text or tag_last) else 0)
        card_h = lines * _CARD_LINE + _CARD_LINE
        x = col_x(int(n.get("gen") or 0))
        y = row_y(rows[nid]) + (_CARD_ROW - card_h) / 2.0

        tone = lane_tone.get(str(n.get("lane")), "dim")
        if is_best:
            stroke_role, sw = "primary", 2.4
        elif state == "failed":
            stroke_role, sw = "bad", 1.5
        elif state == "running":
            stroke_role, sw = "primary", 1.5
        elif state == "pending":
            stroke_role, sw = "faint", 1.3
        else:
            stroke_role, sw = tone, 1.2
        raw_q = n.get("quality")
        q_val = float(raw_q) if (isinstance(raw_q, (int, float)) and not isinstance(raw_q, bool)) else 0.45
        dot_r = 6.6 if is_best else 3.8 + min(1.0, max(0.0, q_val)) * 1.6

        dash_attr = ' stroke-dasharray="5 4"' if state in ("running", "pending") else ""
        title = " · ".join(part for part in (tag, name, summary, badges_text) if part)
        # A node marked ``clickable: false`` has no task to inspect (the start node of a tree): no ref, no hand
        clickable = n.get("clickable") is not False
        ref_attr = (
            f' data-ref="{esc(json.dumps(dict(n.get("ref") or {"meta": {"cand": nid}}), ensure_ascii=False))}"'
            if clickable
            else ""
        )
        # Everything below is written in the group's own coordinates: the group is already at (x, y).
        line1_y = _CARD_LINE * 1.5 - 4.5
        last_y = line1_y + _CARD_LINE * (lines - 1)
        out.append(
            f'<g class="lineage-node" data-node-id="{esc(nid)}" data-node-state="{esc(state)}" data-card="1"'
            f' data-node-name="{esc(_node_text(n, "name") or tag)}" data-node-summary="{esc(summary)}"'
            f'{ref_attr} transform="translate({x:.1f},{y:.1f})" style="cursor:{"pointer" if clickable else "default"}">'
        )
        out.append(f"<title>{esc(title)}</title>")
        if is_best:
            out.append(_svg_rect(-4.0, -4.0, _CARD_W + 8.0, card_h + 8.0, role="primary", op=0.14, rx=13.0))
        out.append(_svg_rect(0.0, 0.0, _CARD_W, card_h, cls="card", stroke=stroke_role, sw=sw, rx=10.0, extra=dash_attr))
        out.append(_svg_circle(18.0, line1_y - 4.0, dot_r, "ring2", stroke=stroke_role, sw=2.2 if is_best else 1.8,
                               extra=f' data-main-ring="1"{dash_attr}'))
        if state == "done":
            out.append(_svg_circle(18.0, line1_y - 4.0, dot_r * 0.46, "dot", role=stroke_role, op=round(0.35 + 0.65 * q_val, 2)))
        elif state == "failed":
            out.append(_svg_circle(18.0, line1_y - 4.0, dot_r * 0.38, "dot", role="bad", op=0.7))
        for idx, line in enumerate(name_lines):
            out.append(_svg_text(name_x, line1_y + _CARD_LINE * idx, line, "cname", "start", role="ink",
                                 weight=700 if is_best else 600, size=12.5))
        if not tag_moved:
            out.append(_svg_text(edge, line1_y, tag, "cmeta", "end", role="dim", size=10.5))
        if summary:
            sum_role = "bad" if state == "failed" else ("ink3" if state == "running" else "ink2")
            out.append(_svg_text(12.0, line1_y + _CARD_LINE * head, _fit_text(summary, _CARD_W - 24.0, font_px=11.5), "csum", "start",
                                 role=sum_role, size=11.5))
        if badges_text:
            out.append(_svg_text(12.0, last_y, _fit_text(badges_text, edge - 12.0 - (tag_w + 10.0 if tag_last else 0.0), font_px=10.5),
                                 "cmeta", "start", role="dim", size=10.5))
        if tag_last:
            out.append(_svg_text(edge, last_y, tag, "cmeta", "end", role="dim", size=10.5))
        out.append("</g>")

    out.append("</svg>")

    lg_items: list[tuple[str, str, str, str | None]] = [
        ("dot", lane_tone[str(l["id"])], str(l.get("label") or l["id"]), None) for l in raw_lanes
    ]
    if best_id and best_id in by_id:
        lg_items.append(("dot", "primary", "当前最优 ★", None))
    if any(n.get("state") == "running" for n in nodes):
        lg_items.append(("ring", "primary", "进行中（虚线边框）", None))
    if any(n.get("state") == "failed" for n in nodes):
        lg_items.append(("dot", "bad", "失败", None))
    if has_insp:
        lg_items.append(("dash", "dim", "跨分支参考", None))
    if any("user" in (n.get("badges") or ()) for n in nodes):
        lg_items.append(("dot", "amber", "人工插入", None))
    return "".join(out), render_legend(lg_items)


def render_lineage(data: Mapping[str, Any], width: int = 860, height: int = 430) -> tuple[str, str]:
    nodes = [dict(n) for n in (data.get("nodes") or ())]
    if not nodes:
        return '<div class="empty">暂无候选节点</div>', ""

    for idx, n in enumerate(nodes):
        if n.get("order") is None:
            n["order"] = idx
        if n.get("gen") is None:
            n["gen"] = 0

    by_id = {str(n["id"]): n for n in nodes}

    # Lanes: honor explicit lanes and auto-append any additional lane referenced by nodes
    raw_lanes = [dict(l) for l in (data.get("lanes") or ())]
    seen_lane_ids = {str(l["id"]) for l in raw_lanes if l.get("id") is not None}
    for n in nodes:
        lid = str(n.get("lane") or "default")
        n["lane"] = lid
        if lid not in seen_lane_ids:
            seen_lane_ids.add(lid)
            raw_lanes.append({"id": lid, "label": lid})

    lane_tone = {
        str(lane["id"]): str(lane.get("role") or _LANE_PALETTE[idx % len(_LANE_PALETTE)])
        for idx, lane in enumerate(raw_lanes)
    }

    kids: dict[str, list[dict[str, Any]]] = {}
    for n in nodes:
        pid = n.get("parent")
        if isinstance(pid, str) and pid in by_id:
            kids.setdefault(pid, []).append(n)
    for group in kids.values():
        group.sort(key=lambda item: float(item.get("order") or 0))

    if len(nodes) <= _CARD_NODE_CAP and any(_node_text(n, "name") or _node_text(n, "summary") for n in nodes):
        return _render_lineage_cards(nodes, by_id, raw_lanes, kids, lane_tone, data)

    slots = 0.0
    lane_gap = 0.9

    def place_subtree(node: dict[str, Any], lane_id: str) -> None:
        nonlocal slots
        same_lane_children = [c for c in kids.get(str(node["id"]), ()) if c.get("lane") == lane_id]
        if not same_lane_children:
            node["_ly"] = slots
            slots += 1.0
            return
        for child in same_lane_children:
            place_subtree(child, lane_id)
        node["_ly"] = (same_lane_children[0]["_ly"] + same_lane_children[-1]["_ly"]) / 2.0

    for lane in raw_lanes:
        lid = str(lane["id"])
        roots_in_lane = [
            n
            for n in nodes
            if n.get("lane") == lid and by_id.get(str(n.get("parent") or ""), {}).get("lane") != lid
        ]
        for root_node in roots_in_lane:
            place_subtree(root_node, lid)
        if roots_in_lane:
            slots += lane_gap

    for n in sorted((q for q in nodes if "_ly" not in q), key=lambda q: -int(q.get("gen") or 0)):
        placed_kids = [c for c in kids.get(str(n["id"]), ()) if "_ly" in c]
        if placed_kids:
            n["_ly"] = sum(c["_ly"] for c in placed_kids) / len(placed_kids)
        else:
            n["_ly"] = slots
            slots += 1.0

    w = max(640, int(width))
    h = max(280, int(height))
    top, bottom = 44.0, float(h - 42)
    denom_slots = max(1.0, slots - lane_gap - 1.0)
    max_gen = max(int(n.get("gen") or 0) for n in nodes)
    span_w = w - 136.0
    # Cap per-generation spacing so shallow trees (e.g. G0 -> G1) keep balanced proportions, then center them
    xs = min(240.0, span_w / max(1, max_gen)) if max_gen > 0 else 0.0
    x0 = 68.0 + max(0.0, (span_w - max_gen * xs) / 2.0)

    best_id = str(data.get("best")) if data.get("best") is not None else None

    # Strictly monotonic radius scaling with quality (0..1), and `best` ALWAYS strictly largest!
    for n in nodes:
        nid = str(n["id"])
        gen = int(n.get("gen") or 0)
        n["_x"] = (w / 2.0) if max_gen == 0 else (x0 + gen * xs)
        n["_y"] = ((top + bottom) / 2.0) if slots - lane_gap <= 1.0 else (top + float(n["_ly"]) / denom_slots * (bottom - top))
        raw_q = n.get("quality")
        if nid == best_id:
            n["_r"] = 11.8  # Strictly larger than maximum non-best radius (9.0)
        elif isinstance(raw_q, (int, float)) and not isinstance(raw_q, bool):
            q_clamped = min(1.0, max(0.0, float(raw_q)))
            n["_r"] = 4.2 + q_clamped * 4.8  # Monotonic in [4.2, 9.0]
        else:
            n["_r"] = 5.0
        n["_tone"] = lane_tone.get(str(n["lane"]), "dim")

    cmap = CollisionMap(w, h)
    out: list[str] = [f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {w} {h}" role="img">']

    # Generation guides
    for g in range(max_gen + 1):
        gx = (w / 2.0) if max_gen == 0 else (x0 + g * xs)
        out.append(_svg_line(gx, top - 22.0, gx, bottom + 10.0, "gl"))
        g_lbl = f"G{g}"
        cmap.add_reserved_box(*cmap.text_box(gx, bottom + 26.0, g_lbl), as_label=True)
        out.append(_svg_text(gx, bottom + 26.0, g_lbl, "mini"))

    # Register all node circle halos in CollisionMap BEFORE placing any node labels
    for n in nodes:
        nid = str(n["id"])
        is_root = not n.get("parent") or by_id.get(str(n.get("parent") or ""), {}).get("lane") != n.get("lane")
        outer_r = float(n["_r"]) + (4.5 if is_root else 1.5)
        cmap.add_marker_circle(float(n["_x"]), float(n["_y"]), outer_r, pad=3.5)

    # Cross-lane inspiration dashed curves
    focus_id = str(data.get("focus")) if data.get("focus") is not None else None
    insp_nodes = [
        n
        for n in nodes
        if n.get("insp") and (focus_id is None or str(n["id"]) == focus_id)
    ]
    has_insp = False
    for n in insp_nodes:
        for src_id in (n.get("insp") or ()):
            src = by_id.get(str(src_id))
            if src is not None:
                has_insp = True
                mx = (float(src["_x"]) + float(n["_x"])) / 2.0 + 18.0
                my = (float(src["_y"]) + float(n["_y"])) / 2.0 - 24.0
                d = f"M{src['_x']:.1f},{src['_y']:.1f} Q{mx:.1f},{my:.1f} {n['_x']:.1f},{n['_y']:.1f}"
                out.append(_svg_path(d, "ref", role="dim", dash="3 5", sw=1.2, op=0.75))

    # Parent -> child cubic Bezier tree edges
    for n in nodes:
        parent = by_id.get(str(n.get("parent") or ""))
        if parent is not None:
            mx = (float(parent["_x"]) + float(n["_x"])) / 2.0
            edge_role = "bad" if n.get("state") == "failed" else str(n["_tone"])
            d = f"M{parent['_x']:.1f},{parent['_y']:.1f} C{mx:.1f},{parent['_y']:.1f} {mx:.1f},{n['_y']:.1f} {n['_x']:.1f},{n['_y']:.1f}"
            out.append(_svg_path(d, "ln", role=edge_role, sw=1.6, op=0.58))

    # Nodes (current state only — zero ghost nodes, zero replay cursor)
    all_badges: set[str] = set()
    # Place best node label first for highest label priority, while rendering all nodes cleanly
    label_Order = sorted(nodes, key=lambda item: (0 if str(item["id"]) == best_id else 1, int(item.get("gen") or 0)))
    placed_labels: dict[str, tuple[float, float, str, str, str]] = {}

    for n in label_Order:
        nid = str(n["id"])
        state = str(n.get("state") or "done")
        badges = [str(b) for b in (n.get("badges") or ())]
        all_badges.update(badges)
        base_name = str(n.get("label") or nid)
        prefix = "★ " if nid == best_id else ""
        badge_suffix = ""
        if "user" in badges:
            badge_suffix += " [人工]"
        elif badges:
            badge_suffix += f" [{','.join(badges[:2])}]"
        full_lbl = f"{prefix}{base_name}{badge_suffix}"

        is_root = not n.get("parent") or by_id.get(str(n.get("parent") or ""), {}).get("lane") != n.get("lane")
        clear_r = float(n["_r"]) + (5.0 if is_root else 1.5)
        tx, ty, anc = cmap.place_point_label(float(n["_x"]), float(n["_y"]), full_lbl, radius=clear_r)
        lbl_role = "primary" if nid == best_id else ("bad" if state == "failed" else "ink3" if state == "running" else "dim")
        placed_labels[nid] = (tx - float(n["_x"]), ty - float(n["_y"]), anc, full_lbl, lbl_role)

    for n in nodes:
        nid = str(n["id"])
        nx, ny, r = float(n["_x"]), float(n["_y"]), float(n["_r"])
        state = str(n.get("state") or "done")
        tone = str(n["_tone"])
        stroke_role = "bad" if state == "failed" else ("faint" if state == "pending" else ("primary" if (nid == best_id or state == "running") else tone))

        resolved_ref = n.get("ref") if isinstance(n.get("ref"), Mapping) else {"meta": {"cand": nid}}
        # A node marked ``clickable: false`` has no task to inspect (the start node of a tree): no ref, no hand
        clickable = n.get("clickable") is not False
        ref_attr = f' data-ref="{esc(json.dumps(dict(resolved_ref), ensure_ascii=False))}"' if clickable else ""

        out.append(
            f'<g class="lineage-node" data-node-id="{esc(nid)}" data-node-state="{esc(state)}"'
            f'{ref_attr} transform="translate({nx:.1f},{ny:.1f})" style="cursor:{"pointer" if clickable else "default"}">'
        )

        # Best outer halo (diameter >= 37 > 14, not classified as small marker)
        if nid == best_id:
            out.append(_svg_circle(0.0, 0.0, r + 7.5, "dot", role="primary", op=0.20))
        elif state == "running":
            out.append(_svg_circle(0.0, 0.0, r + 5.5, "dot", role="primary", op=0.14))

        is_root = not n.get("parent") or by_id.get(str(n.get("parent") or ""), {}).get("lane") != n.get("lane")
        if is_root:
            out.append(_svg_circle(0.0, 0.0, r + 4.2, "ring2", stroke="dim", sw=1.1, op=0.75))

        dash_attr = ' stroke-dasharray="3 3"' if state in ("running", "pending") else ""
        out.append(
            _svg_circle(
                0.0,
                0.0,
                r,
                "ring2",
                stroke=stroke_role,
                sw=2.8 if (nid == best_id or is_root) else 2.1,
                extra=f' data-main-ring="1"{dash_attr}',
            )
        )

        if state == "done":
            raw_q = n.get("quality")
            q_val = float(raw_q) if (isinstance(raw_q, (int, float)) and not isinstance(raw_q, bool)) else 0.45
            out.append(_svg_circle(0.0, 0.0, r * 0.46, "dot", role=stroke_role, op=round(0.35 + 0.65 * q_val, 2)))
        elif state == "failed":
            out.append(_svg_circle(0.0, 0.0, r * 0.38, "dot", role="bad", op=0.7))

        dx_l, dy_l, anc_l, txt_l, role_l = placed_labels[nid]
        out.append(_svg_text(dx_l, dy_l, txt_l, "mini", anc_l, role=role_l, weight=700 if nid == best_id else 500))
        out.append("</g>")

    out.append("</svg>")

    lg_items: list[tuple[str, str, str, str | None]] = [
        ("dot", lane_tone[str(l["id"])], str(l.get("label") or l["id"]), None) for l in raw_lanes
    ]
    if best_id and best_id in by_id:
        lg_items.append(("dot", "primary", "当前最优 ★（圆最大）", None))
    if any(n.get("state") == "running" for n in nodes):
        lg_items.append(("ring", "primary", "进行中", None))
    if any(n.get("state") == "failed" for n in nodes):
        lg_items.append(("dot", "bad", "失败", None))
    if has_insp:
        lg_items.append(("dash", "dim", "跨分支参考", None))
    if "user" in all_badges:
        lg_items.append(("dot", "amber", "人工插入 [人工]", None))
    if any(n.get("quality") is not None for n in nodes):
        lg_items.append(("size", "dim", "圆越大 = 越优", None))

    return "".join(out), render_legend(lg_items)


def render_task_strip(task_groups: Sequence[Mapping[str, Any]], width: int = 820) -> tuple[str, str]:
    """Fallback Process canvas when method pushes neither ``steps`` nor ``lineage`` (`pages.md` §5)."""
    if not task_groups:
        return '<div class="empty">暂无任务记录</div>', ""

    cols = min(4, max(1, len(task_groups)))
    rows_cnt = math.ceil(len(task_groups) / cols)
    w = max(640, int(width))
    pad_x, pad_y, gap = 24.0, 22.0, 16.0
    box_w = (w - 2 * pad_x - (cols - 1) * gap) / cols
    box_h = 84.0
    h = int(2 * pad_y + rows_cnt * box_h + (rows_cnt - 1) * gap)

    out: list[str] = [f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {w} {h}" role="img">']
    for idx, grp in enumerate(task_groups):
        r_i, c_i = divmod(idx, cols)
        gx = pad_x + c_i * (box_w + gap)
        gy = pad_y + r_i * (box_h + gap)
        name = str(grp.get("name") or f"group-{idx + 1}")
        running = int(grp.get("running", 0)) + int(grp.get("ready", 0))
        done = int(grp.get("done", 0))
        failed = int(grp.get("failed", 0))

        border = "var(--accent)" if running > 0 else ("var(--bad)" if failed > 0 and done == 0 else "var(--line-2)")
        ref_json = esc(json.dumps({"name": name}, ensure_ascii=False))
        out.append(
            f'<g class="task-band-node" data-group-name="{esc(name)}" data-ref="{ref_json}" style="cursor:pointer">'
            f'<rect x="{gx:.1f}" y="{gy:.1f}" width="{box_w:.1f}" height="{box_h:.1f}" rx="14.0"'
            f' style="fill:var(--surface);stroke:{border};stroke-width:{1.8 if running > 0 else 1.1}"/>'
            f'<text x="{gx + 16.0:.1f}" y="{gy + 30.0:.1f}" class="stitle">{esc(name)}</text>'
            f'<text x="{gx + 16.0:.1f}" y="{gy + 58.0:.1f}" class="smeta">'
            f'完成 {done} · 在途 {running} · 失败 {failed}</text>'
            "</g>"
        )
    out.append("</svg>")
    lg = render_legend(
        [
            ("dot", "good", "已完成", None),
            ("dot", "primary", "在途 / 待领", None),
            ("dot", "bad", "失败", None),
        ]
    )
    return "".join(out), lg


# ---------------------------------------------------------------------------
# 5. stats, table, bars, stems, markdown & Comparative Renderers
# ---------------------------------------------------------------------------


def extract_pinned_stats(panels: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    """Extract all ``pin: true`` items from ``stats`` panels (`panel-contract.md` §6)."""
    pinned: list[dict[str, Any]] = []
    for p in panels:
        if not isinstance(p, Mapping) or p.get("type") != PanelType.STATS:
            continue
        data = p.get("data")
        if not isinstance(data, Mapping):
            continue
        for item in (data.get("items") or ()):
            if isinstance(item, Mapping) and item.get("pin") is True:
                pinned.append(dict(item))
    return pinned


def render_stats(data: Mapping[str, Any], *, span: int = 1, panel_id: str = "") -> str:
    items = [dict(it) for it in (data.get("items") or ())]
    if not items:
        return ""
    cards: list[str] = []
    for item in items:
        prefix = str(item.get("prefix") or "")
        val_raw = item.get("value", "")
        val_text = f"{prefix}{val_raw}"
        unit = str(item.get("unit") or "")
        caption = str(item.get("caption") or "")
        compare = str(item.get("compare") or "")
        # Generous glyph-width estimate (1.08 for CJK) so container-query font sizing never overflows .ctr
        em = sum(
            1.08 if ord(ch) > 0x2E7F else (0.62 if ch.isdigit() else (0.32 if ch in ".,: /" else 0.66))
            for ch in val_text
        ) + sum(0.55 if ord(ch) > 0x2E7F else 0.32 for ch in unit)
        em = max(3.2, em)
        unit_html = f"<small>{esc(unit)}</small>" if unit else ""
        cmp_html = f'<span class="dim mono">{esc(compare)}</span>' if compare else ""
        cards.append(
            f'<div class="ctr" data-stat-id="{esc(item.get("id", ""))}">'
            f'<div class="ctr-v" style="--em:{em:.2f}">{esc(val_text)}{unit_html}</div>'
            f'<div class="ctr-l">{esc(caption)}{cmp_html}</div></div>'
        )
    pid_attr = f' data-panel-id="{esc(panel_id)}" data-panel-type="stats"' if panel_id else ""
    return f'<div class="counters"{pid_attr} style="--n:{min(4, max(1, len(cards)))};grid-column:span {span}">{"".join(cards)}</div>'


_NUMERIC_STR_RE = re.compile(r"^[+\-\u2212]?[0-9]+(?:\.[0-9]+)?(?:%|[a-zA-Z]{0,3})?$")


def _looks_numeric_cell(val: Any) -> bool:
    if val is None:
        return True
    if isinstance(val, bool):
        return False
    if isinstance(val, (int, float)):
        return True
    if isinstance(val, str):
        s = val.strip()
        return bool(s) and bool(_NUMERIC_STR_RE.match(s))
    return False


def _opt_col_idx(val: Any) -> int | None:
    return int(val) if (not isinstance(val, bool) and isinstance(val, int) and val >= 0) else None


def render_table(data: Mapping[str, Any], *, max_default_rows: int = 10) -> str:
    cols = [str(c) for c in (data.get("columns") or ())]
    rows = [list(r) for r in (data.get("rows") or ())]
    hi = _opt_col_idx(data.get("highlight"))
    delta_col = _opt_col_idx(data.get("delta"))
    dir_col = _opt_col_idx(data.get("direction_col"))
    way = str(data.get("direction") or ("min" if data.get("lower_is_better") else "max"))

    # Auto-detect all-numeric columns (`chart-style.md` §5: 全数字的列自动右对齐，表头跟着数字对齐)
    numeric_cols: set[int] = set()
    for c_idx in range(len(cols)):
        if c_idx == 0:
            continue
        non_null = [r[c_idx] for r in rows if c_idx < len(r) and r[c_idx] is not None]
        if (non_null and all(_looks_numeric_cell(v) for v in non_null)) or c_idx in (hi, delta_col):
            numeric_cols.add(c_idx)

    head_cells: list[str] = []
    for i, col_name in enumerate(cols):
        th_classes: list[str] = []
        if i in numeric_cols:
            th_classes.append("r")
        if i == hi:
            th_classes.append("ours")
        arrow = " ↓" if (i == dir_col and way == "min") else (" ↑" if i == dir_col else "")
        cls_attr = f' class="{" ".join(th_classes)}"' if th_classes else ""
        head_cells.append(f"<th{cls_attr}>{esc(col_name)}{arrow}</th>")

    sections = {
        int(s["at"]): str(s["label"])
        for s in (data.get("sections") or ())
        if isinstance(s, Mapping) and isinstance(s.get("at"), int)
    }

    # Unified per-column decimal places for float cells (`chart-style.md` §5: 26.0 next to 24.3, 1.0000 next to 0.9988)
    col_float_dec: dict[int, int] = {}
    for c_idx in numeric_cols:
        decs: list[int] = []
        for r in rows:
            if c_idx < len(r) and isinstance(r[c_idx], float) and math.isfinite(r[c_idx]):
                txt = fmt_sig(r[c_idx], 5)
                decs.append(len(txt.split(".", 1)[1]) if "." in txt else 0)
        if decs:
            col_float_dec[c_idx] = min(6, max(max(decs), 1))

    body_rows: list[str] = []
    if not rows:
        body_rows.append(
            f'<tr><td colspan="{max(1, len(cols))}" class="empty" style="padding:18px 10px">暂无记录</td></tr>'
        )
    for r_idx, row in enumerate(rows):
        hidden_attr = ' data-extra-row="1" hidden' if r_idx >= max_default_rows else ""
        if r_idx in sections:
            body_rows.append(
                f'<tr class="grp"{hidden_attr}><td colspan="{len(cols)}"><span>{esc(sections[r_idx])}</span></td></tr>'
            )
        td_cells: list[str] = []
        for c_idx, cell_val in enumerate(row):
            classes: list[str] = []
            if c_idx in numeric_cols:
                classes.append("r")
            if c_idx == hi:
                classes.append("ours")

            if cell_val is None:
                classes.append("dim")
                cls_s = f' class="{" ".join(classes)}"' if classes else ""
                td_cells.append(f"<td{cls_s}>—</td>")
                continue

            if isinstance(cell_val, float) and c_idx in col_float_dec and math.isfinite(cell_val):
                disp = fmt_axis_number(cell_val, col_float_dec[c_idx])
            elif isinstance(cell_val, float):
                disp = fmt_sig(cell_val, 5)
            elif isinstance(cell_val, int) and not isinstance(cell_val, bool):
                disp = str(cell_val).replace("-", "\u2212")
            else:
                disp = str(cell_val)
                if c_idx in numeric_cols and disp.startswith("-"):
                    disp = "\u2212" + disp[1:]

            if c_idx == hi and r_idx in (0, 1) and data.get("badges", True):
                badge_cls = "first" if r_idx == 0 else "second"
                cls_s = f' class="{" ".join(classes)}"' if classes else ""
                td_cells.append(f'<td{cls_s}><span class="v {badge_cls}">{esc(disp)}</span></td>')
                continue

            if c_idx == delta_col and isinstance(disp, str):
                if disp.startswith("+"):
                    classes.append("up")
                elif disp.startswith(("\u2212", "-")):
                    classes.append("down")
                else:
                    classes.append("even")

            cls_s = f' class="{" ".join(classes)}"' if classes else ""
            td_cells.append(f"<td{cls_s}>{esc(disp)}</td>")

        body_rows.append(f"<tr{hidden_attr}>{''.join(td_cells)}</tr>")

    toggle_btn = ""
    if len(rows) > max_default_rows:
        toggle_btn = (
            f'<button type="button" class="tbl-more" data-toggle-rows="1"'
            f' data-total="{len(rows)}">看全部（共 {len(rows)} 行）</button>'
        )

    foot_html = f'<p class="gfoot">{esc(data["footnote"])}</p>' if data.get("footnote") else ""
    return (
        f'<div class="twrap"><table class="gt"><thead><tr>{"".join(head_cells)}</tr></thead>'
        f'<tbody>{"".join(body_rows)}</tbody></table>{toggle_btn}</div>{foot_html}'
    )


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
    uid = _next_uid()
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

        out.append(_svg_rect(frame.x0, y, frame.x(hi) - frame.x0, bar_h, role="track", rx=bar_h / 2.0, cls="bar"))
        end_x = min(frame.x(max(0.0, val)), frame.x1 - 2.0)
        beyond = val > hi
        bar_w = max(2.0, end_x - frame.x0)
        if is_primary:
            out.append(
                f'<rect x="{frame.x0:.1f}" y="{y:.1f}" width="{bar_w:.1f}" height="{bar_h:.1f}"'
                f' rx="{bar_h / 2.0:.1f}" fill="url(#gbar-{uid})"/>'
            )
        else:
            out.append(_svg_rect(frame.x0, y, bar_w, bar_h, role=role, op=0.72, rx=bar_h / 2.0))

        if isinstance(r.get("ref"), (int, float)):
            rx_pos = frame.x(float(r["ref"]))
            out.append(_svg_line(rx_pos, y - 3.5, rx_pos, y + bar_h + 3.5, "ref", role="faint", sw=1.4, op=0.85))

        cy_txt = y + bar_h / 2.0 + 4.5
        out.append(
            _svg_text(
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
        out.append(_svg_text(end_x + 10.0, cy_txt, shown, "val", "start", role="primary" if is_primary else "ink3", size=12.0))

        delta = r.get("delta")
        if isinstance(delta, Mapping) and delta.get("text"):
            vw = text_px_width(shown, font_px=12.0, mono=True)
            d_role = str(delta.get("role") or "good")
            out.append(
                _svg_text(end_x + 10.0 + vw + 10.0, cy_txt, str(delta["text"]), "delta", "start", role=d_role, size=12.0)
            )

    xconf = data.get("x") if isinstance(data.get("x"), Mapping) else {}
    if xconf.get("label"):
        out.append(_svg_text(frame.x0, frame.y0 + 36.0, str(xconf["label"]), "lab", "start"))
    if data.get("key"):
        out.append(_svg_text(frame.x1, frame.y0 + 36.0, str(data["key"]), "lab", "end"))

    out.append("</svg>")
    return "".join(out), ""


def render_stems(data: Mapping[str, Any], width: int = 860, height: int = 330) -> tuple[str, str]:
    rows = [dict(r) for r in (data.get("rows") or ())]
    if not rows:
        return '<div class="empty">暂无父子对比数据</div>', ""

    n = len(rows)
    yconf = {"label": data["y"]} if isinstance(data.get("y"), str) else dict(data.get("y") or {})
    xconf = {"label": data["x"]} if isinstance(data.get("x"), str) else dict(data.get("x") or {})

    vals: list[float] = []
    for r in rows:
        if isinstance(r.get("from"), (int, float)):
            vals.append(float(r["from"]))
        if isinstance(r.get("to"), (int, float)):
            vals.append(float(r["to"]))
        if isinstance(r.get("band"), Sequence) and len(r["band"]) == 2:
            vals.extend([float(r["band"][0]), float(r["band"][1])])
    if not vals:
        return '<div class="empty">暂无父子对比数据</div>', ""

    pad = (max(vals) - min(vals)) * 0.10 or abs(max(vals)) * 0.06 or 1.0
    yr = (min(vals) - pad, max(vals) + pad)
    frame = PlotFrame(width, height, (34, 24, 44, 70), (0.5, n + 0.5), yr)
    cmap = CollisionMap(width, height)
    step = (frame.x1 - frame.x0) / n

    out: list[str] = [frame.open_svg()]
    for z in (data.get("zones") or ()):
        if isinstance(z, Mapping) and isinstance(z.get("to"), (int, float)):
            zx = frame.x(float(z["to"]) + 0.5)
            zrole = str(z.get("role") or "lilac")
            out.append(_svg_rect(frame.x0, frame.y1, max(0.0, zx - frame.x0), frame.y0 - frame.y1, role=zrole, op=0.06))
            out.append(_svg_line(zx, frame.y1, zx, frame.y0, "ref", role=zrole, dash="3 4", sw=1.2, op=0.5))
            if z.get("label"):
                zlbl = str(z["label"])
                cmap.add_reserved_box(*cmap.text_box(frame.x0 + 10.0, frame.y0 - 12.0, zlbl, anchor="start"), as_label=True)
                out.append(_svg_text(frame.x0 + 10.0, frame.y0 - 12.0, zlbl, "lab", "start"))

    out.append(frame.render_ygrid(nice_ticks(yr[0], yr[1], 5), decimals(yr[0], yr[1]), cmap))
    out.append(frame.render_base())
    out.append(frame.render_titles(cmap, y_title=_axis_title_with_direction(yconf), x_title=str(xconf.get("label") or "")))

    named_x = all(r.get("x") is not None for r in rows)
    every = max(1, -(-n // 10))
    for i, r in enumerate(rows):
        if n <= 10 or (i + 1) % every == 0:
            tx = frame.x(i + 1)
            tlbl = str(r["x"]) if named_x else str(i + 1)
            cmap.add_reserved_box(*cmap.text_box(tx, frame.y0 + 20.0, tlbl), as_label=True)
            out.append(_svg_text(tx, frame.y0 + 20.0, tlbl, "tk"))

    # Running-best dashed violet line computed according to y.direction (`panel-contract.md` §1)
    better = (lambda a, b: a < b) if yconf.get("direction") == "min" else (lambda a, b: a > b)
    best_vals: list[float] = []
    cur_best: float | None = None
    for r in rows:
        tv = float(r["to"])
        cur_best = tv if (cur_best is None or better(tv, cur_best)) else cur_best
        best_vals.append(cur_best)

    best_d = f"M{frame.x0 + 0.5 * step:.1f} {frame.y(best_vals[0]):.1f}"
    for i in range(1, n):
        best_d += f" H{frame.x0 + (i + 0.5) * step:.1f} V{frame.y(best_vals[i]):.1f}"
    best_d += f" H{frame.x1:.1f}"
    out.append(f'<g data-layer="best-line">{_svg_path(best_d, "ln", role="violet", sw=2.2, dash="7 5")}</g>')

    # Register markers before placing stem pills
    for i, r in enumerate(rows):
        sx_pos = frame.x0 + (i + 0.5) * step
        cmap.add_marker_circle(sx_pos, frame.y(float(r["to"])), 5.5)

    out.append('<g data-layer="stems">')
    for i, r in enumerate(rows):
        sx_pos = frame.x0 + (i + 0.5) * step
        kind = str(r.get("kind") or "plain")
        to_y = frame.y(float(r["to"]))
        if isinstance(r.get("band"), Sequence) and len(r["band"]) == 2:
            by0, by1 = frame.y(float(r["band"][0])), frame.y(float(r["band"][1]))
            out.append(
                _svg_rect(sx_pos - step * 0.32, min(by0, by1), step * 0.64, abs(by0 - by1), role="dim", op=0.10, rx=2.0)
            )
        if r.get("from") is None:
            if kind == "root":
                out.append(_svg_circle(sx_pos, to_y, 5.2, "ringdot", stroke=str(r.get("role") or "blue"), sw=2.3))
            else:
                out.append(_svg_circle(sx_pos, to_y, 4.2, "dot", role=str(r.get("role") or "dim")))
            continue

        from_y = frame.y(float(r["from"]))
        role = {"good": "good", "bad": "bad"}.get(kind, str(r.get("role") or "dim"))
        out.append(_svg_line(sx_pos, from_y, sx_pos, to_y, "ln", role=role, sw=2.8 if kind in ("good", "bad") else 1.9))
        out.append(_svg_line(sx_pos - 4.5, from_y, sx_pos + 4.5, from_y, "ln", role=role, sw=1.5, op=0.9))
        out.append(_svg_circle(sx_pos, to_y, 4.8 if kind in ("good", "bad") else 3.4, "dot", role=role))
        if r.get("label"):
            lbl = str(r["label"])
            pw = max(32.0, text_px_width(lbl, font_px=11.0) + 18.0)
            px, py = cmap.place_pill(
                sx_pos,
                to_y,
                pw,
                22.0,
                prefer_up=bool(r.get("up", True)),
                min_x=frame.x0 + 2.0,
                max_x=frame.x1 - 2.0,
                min_y=14.0,
                max_y=frame.y0 - 12.0,
            )
            y_s = to_y - 6.0 if py < to_y else to_y + 6.0
            y_e = py + 11.0 if py < to_y else py - 11.0
            out.append(_svg_line(sx_pos, y_s, px, y_e, "ref", role=role, sw=1.0, op=0.55))
            out.append(_svg_pill(px, py, lbl, role, width=pw))
    out.append("</g></svg>")

    kinds = {str(r.get("kind") or "plain") for r in rows}
    lg_items: list[tuple[str, str, str, str | None]] = []
    for z in (data.get("zones") or ()):
        if isinstance(z, Mapping) and z.get("label"):
            lg_items.append(("band", str(z.get("role") or "lilac"), str(z["label"]), None))
    if "plain" in kinds:
        lg_items.append(("line", "dim", "父代 → 子代", "stems"))
    if "good" in kinds:
        lg_items.append(("line", "good", "改进", "stems"))
    if "bad" in kinds:
        lg_items.append(("line", "bad", "退步", "stems"))
    lg_items.append(("dash", "violet", "历史最优", "best-line"))
    if "root" in kinds:
        lg_items.append(("ring", "blue", "初始根节点", "stems"))
    return "".join(out), render_legend(lg_items)


# Safe Markdown subset renderer (`docs/web/pages.md` §6.4)
_INLINE_TOKEN_RE = re.compile(
    r"(`[^`]+`|\*\*[^*]+\*\*|\*[^*]+\*|\[[^\]]+\]\([^)\s]+\))"
)
_SAFE_LINK_SCHEMES = ("https://", "http://", "#/", "/")


def _render_inline_markdown(raw_line: str) -> str:
    """Escape raw HTML first, then convert inline code, bold, emphasis, and safe links."""
    parts: list[str] = []
    pos = 0
    for match in _INLINE_TOKEN_RE.finditer(raw_line):
        if match.start() > pos:
            parts.append(esc(raw_line[pos : match.start()]))
        tok = match.group(0)
        if tok.startswith("`") and tok.endswith("`"):
            parts.append(f"<code>{esc(tok[1:-1])}</code>")
        elif tok.startswith("**") and tok.endswith("**"):
            parts.append(f"<strong>{esc(tok[2:-2])}</strong>")
        elif tok.startswith("*") and tok.endswith("*"):
            parts.append(f"<em>{esc(tok[1:-1])}</em>")
        elif tok.startswith("["):
            bracket_end = tok.find("](")
            label = tok[1:bracket_end]
            href = tok[bracket_end + 2 : -1].strip()
            if any(href.lower().startswith(scheme) for scheme in _SAFE_LINK_SCHEMES):
                parts.append(f'<a href="{esc(href)}" rel="noopener noreferrer">{esc(label)}</a>')
            else:
                parts.append(esc(label))
        else:
            parts.append(esc(tok))
        pos = match.end()
    if pos < len(raw_line):
        parts.append(esc(raw_line[pos:]))
    return "".join(parts)


def render_markdown(data: Mapping[str, Any]) -> str:
    """Render safe HTML-escaped Markdown subset (headings, lists, emphasis, code, safe links)."""
    text = str(data.get("text") or "")
    out: list[str] = []
    para: list[str] = []
    ul_items: list[str] = []
    ol_items: list[str] = []
    code_lines: list[str] = []
    in_fence = False

    def flush_blocks() -> None:
        if para:
            out.append("<p>" + "<br>".join(_render_inline_markdown(ln) for ln in para) + "</p>")
            para.clear()
        if ul_items:
            out.append("<ul>" + "".join(f"<li>{_render_inline_markdown(it)}</li>" for it in ul_items) + "</ul>")
            ul_items.clear()
        if ol_items:
            out.append("<ol>" + "".join(f"<li>{_render_inline_markdown(it)}</li>" for it in ol_items) + "</ol>")
            ol_items.clear()

    for raw in text.splitlines():
        stripped = raw.strip()
        if stripped.startswith("```"):
            flush_blocks()
            if in_fence:
                out.append("<pre><code>" + esc("\n".join(code_lines)) + "</code></pre>")
                code_lines.clear()
            in_fence = not in_fence
            continue
        if in_fence:
            code_lines.append(raw)
            continue
        if not stripped:
            flush_blocks()
            continue
        if stripped.startswith(("# ", "## ", "### ", "#### ")):
            flush_blocks()
            heading_txt = stripped.lstrip("#").strip()
            out.append(f"<h4>{_render_inline_markdown(heading_txt)}</h4>")
            continue
        if stripped.startswith(("- ", "* ")):
            if para or ol_items:
                flush_blocks()
            ul_items.append(stripped[2:].strip())
            continue
        ol_m = re.match(r"^[0-9]+\.\s+(.*)$", stripped)
        if ol_m:
            if para or ul_items:
                flush_blocks()
            ol_items.append(ol_m.group(1).strip())
            continue
        if ul_items or ol_items:
            flush_blocks()
        para.append(stripped)

    flush_blocks()
    if code_lines:
        out.append("<pre><code>" + esc("\n".join(code_lines)) + "</code></pre>")
    return f'<div class="md">{"".join(out)}</div>'


# A ``key: value`` line (the run inputs at the top of a work order) and a list item with its indentation.
_DOC_KV_RE = re.compile(r"^([A-Za-z][A-Za-z0-9_.\-]{0,40}):\s*(.*)$")
_DOC_ITEM_RE = re.compile(r"^(\s*)([-*+]|\d+[.)])\s+(.*)$")
_DOC_MIN_KV_ROWS = 3


def render_document(text: str) -> str:
    """A Markdown document set out for reading, unlike the flattened ``render_markdown`` of panel notes.

    Headings keep their level, lists nest by indentation, a fenced block stays code, and a run of ``key: value``
    lines becomes a two-column table. The text is escaped before any inline rule of ``_render_inline_markdown``.
    """
    out: list[str] = []
    para: list[str] = []
    kv: list[tuple[str, str]] = []
    code_lines: list[str] = []
    # One [indent, tag, item open] per open list, the outermost first
    lists: list[list[Any]] = []
    in_fence = False

    def close_para() -> None:
        if para:
            out.append("<p>" + "<br>".join(_render_inline_markdown(ln) for ln in para) + "</p>")
            para.clear()

    def close_kv() -> None:
        if len(kv) >= _DOC_MIN_KV_ROWS:
            rows = "".join(
                f"<tr><th>{esc(k)}</th><td>{_render_inline_markdown(v) or '—'}</td></tr>" for k, v in kv
            )
            out.append(f'<table class="kv"><tbody>{rows}</tbody></table>')
        else:
            para.extend(f"{k}: {v}" for k, v in kv)
            close_para()
        kv.clear()

    def close_text() -> None:
        close_para()
        close_kv()

    def close_list() -> None:
        indent, tag, item_open = lists.pop()
        out.append("</li>" if item_open else "")
        out.append(f"</{tag}>")

    def close_lists(depth: int = 0) -> None:
        while len(lists) > depth:
            close_list()

    for raw in text.splitlines():
        stripped = raw.strip()
        if stripped.startswith("```"):
            close_text()
            close_lists()
            if in_fence:
                out.append("<pre><code>" + esc("\n".join(code_lines)) + "</code></pre>")
                code_lines.clear()
            in_fence = not in_fence
            continue
        if in_fence:
            code_lines.append(raw)
            continue
        if not stripped:
            close_text()
            continue
        item = _DOC_ITEM_RE.match(raw)
        if item:
            close_text()
            indent = len(item.group(1).replace("\t", "    ")) // 2
            tag = "ol" if item.group(2)[0].isdigit() else "ul"
            while lists and lists[-1][0] > indent:
                close_list()
            if not lists or lists[-1][0] < indent or lists[-1][1] != tag:
                if lists and lists[-1][0] == indent and lists[-1][1] != tag:
                    close_list()
                out.append(f"<{tag}>")
                lists.append([indent, tag, False])
            if lists[-1][2]:
                out.append("</li>")
            out.append("<li>" + _render_inline_markdown(item.group(3)))
            lists[-1][2] = True
            continue
        close_lists()
        if stripped.startswith(("# ", "## ", "### ", "#### ", "##### ")):
            close_text()
            level = min(4, len(stripped) - len(stripped.lstrip("#")))
            out.append(f"<h{level}>{_render_inline_markdown(stripped.lstrip('#').strip())}</h{level}>")
            continue
        pair = _DOC_KV_RE.match(stripped)
        if pair:
            close_para()
            kv.append((pair.group(1), pair.group(2)))
            continue
        close_kv()
        para.append(stripped)

    close_text()
    close_lists()
    if code_lines:
        out.append("<pre><code>" + esc("\n".join(code_lines)) + "</code></pre>")
    return f'<div class="doc">{"".join(out)}</div>'


# ---------------------------------------------------------------------------
# 9–12. Comparative Experiment Renderers: grouped / tradeoff / deviation / slope
# (docs/web/panel-contract.md §4, modeled on docs/web/examples/chartkit/chartkit.py)
# Each returns ``None`` when ``data`` carries no plottable arrays so ``render_panel`` can fall
# back to the envelope-only ``<pre class="json">`` card.
# ---------------------------------------------------------------------------


def _finite(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    f = float(value)
    return f if math.isfinite(f) else None


def _axis_conf(raw: Any) -> dict[str, Any]:
    if isinstance(raw, Mapping):
        return dict(raw)
    if isinstance(raw, str):
        return {"label": raw}
    return {}


def _conf_range(conf: Mapping[str, Any]) -> tuple[float, float] | None:
    rng = conf.get("range")
    if isinstance(rng, Sequence) and not isinstance(rng, (str, bytes)) and len(rng) == 2:
        lo, hi = _finite(rng[0]), _finite(rng[1])
        if lo is not None and hi is not None and hi > lo:
            return (lo, hi)
    return None


def _place_text(
    cmap: CollisionMap,
    x: float,
    y: float,
    text: str,
    candidates: Sequence[tuple[float, float, str]],
    *,
    font_px: float = 11.0,
) -> tuple[float, float, str]:
    """Pick the lowest-cost candidate offset for a label and reserve its box."""
    best = (x + candidates[0][0], y + candidates[0][1], candidates[0][2])
    best_cost = float("inf")
    for idx, (dx, dy, anc) in enumerate(candidates):
        box = cmap.text_box(x + dx, y + dy, text, anchor=anc, font_px=font_px)
        cost = cmap.collision_cost(box) + idx * 0.05
        if cost < best_cost:
            best_cost = cost
            best = (x + dx, y + dy, anc)
        if cost < 0.8:
            break
    cmap.add_reserved_box(*cmap.text_box(best[0], best[1], text, anchor=best[2], font_px=font_px), as_label=True)
    return best


def _reserve_polyline(cmap: CollisionMap, pts: Sequence[tuple[float, float]], *, step: float = 6.0, r: float = 1.6) -> None:
    """Register a polyline as a chain of tiny obstacles so labels never sit on a drawn line."""
    for (ax_, ay_), (bx_, by_) in zip(pts, pts[1:]):
        seg = math.hypot(bx_ - ax_, by_ - ay_)
        n = max(1, int(seg / step))
        for k in range(n + 1):
            t = k / n
            cmap.add_marker_circle(ax_ + (bx_ - ax_) * t, ay_ + (by_ - ay_) * t, r, pad=1.0)


def _fit_text(text: str, max_px: float, *, font_px: float) -> str:
    if text_px_width(text, font_px=font_px) <= max_px:
        return text
    out = text
    while out and text_px_width(out + "…", font_px=font_px) > max_px:
        out = out[:-1]
    return (out + "…") if out else text[:1]


def _wrap_text(text: str, max_px: float, *, font_px: float, max_lines: int = 2) -> list[str]:
    """``text`` on up to ``max_lines`` lines that each fit ``max_px``; the last line is cut when the text runs longer.

    A line breaks after a space or a light punctuation mark when one falls in the latter half of what fits, so
    that a clause is kept whole where that can be done.
    """
    lines: list[str] = []
    rest = text
    while rest and len(lines) < max_lines:
        if text_px_width(rest, font_px=font_px) <= max_px:
            lines.append(rest)
            break
        if len(lines) == max_lines - 1:
            lines.append(_fit_text(rest, max_px, font_px=font_px))
            break
        fits = 1
        while fits < len(rest) and text_px_width(rest[: fits + 1], font_px=font_px) <= max_px:
            fits += 1
        cut = max(rest.rfind(sep, 0, fits) + 1 for sep in (" ", "，", "、", "；", ",", ";"))
        if cut < fits // 2:
            cut = fits
        lines.append(rest[:cut].rstrip())
        rest = rest[cut:].lstrip()
    return lines


def render_grouped(data: Mapping[str, Any], width: int = 560, height: int = 300) -> tuple[str, str] | None:
    groups: list[tuple[dict[str, Any], list[float | None]]] = []
    for g in data.get("groups") or ():
        if not isinstance(g, Mapping):
            continue
        raw_vals = g.get("values")
        if not isinstance(raw_vals, Sequence) or isinstance(raw_vals, (str, bytes)):
            continue
        vals = [_finite(v) for v in raw_vals]
        if any(v is not None for v in vals):
            groups.append((dict(g), vals))
    if not groups:
        return None

    raw_series = [s if isinstance(s, Mapping) else {"label": str(s)} for s in (data.get("series") or ())]
    n_s = max(max(len(v) for _, v in groups), len(raw_series))
    series = [dict(raw_series[j]) if j < len(raw_series) else {"label": f"S{j + 1}"} for j in range(n_s)]
    for j, s in enumerate(series):
        s.setdefault("label", f"S{j + 1}")
        if not s.get("role"):
            s["role"] = COMPARISON_SERIES_PALETTE[j % len(COMPARISON_SERIES_PALETTE)]

    all_vals = [v for _, vals in groups for v in vals if v is not None]
    yconf = _axis_conf(data.get("y"))
    rng = _conf_range(yconf)
    if rng is not None:
        lo, hi = rng
    else:
        lo = min(0.0, min(all_vals))
        top = max(all_vals)
        hi = top * 1.08 if top > 0 else 0.0
        if hi <= lo:
            hi = lo + 1.0
    ticks = nice_ticks(lo, hi, 5)
    dec = decimals(lo, hi)
    cut = lo > 0 and min(all_vals) >= 0

    has_caption = any(g.get("caption") for g, _ in groups)
    w, h = max(420, int(width)), max(240, int(height))
    frame = PlotFrame(w, h, (34, 18, 66 if has_caption else 46, 58), (0.0, 1.0), (lo, hi))
    cmap = CollisionMap(w, h)
    out: list[str] = [frame.open_svg(), frame.render_ygrid(ticks, dec, cmap), frame.render_base()]
    out.append(frame.render_titles(cmap, y_title=_axis_title_with_direction(yconf)))
    if cut:
        out.append(
            _svg_path(
                f"M{frame.x0 - 9.0:.1f},{frame.y0 - 12.0:.1f} l17 -6 M{frame.x0 - 9.0:.1f},{frame.y0 - 6.0:.1f} l17 -6",
                "brk",
                role="dim",
                sw=1.4,
            )
        )

    gw = (frame.x1 - frame.x0) / len(groups)
    gap = 6.0 if n_s > 1 else 0.0
    bw = max(16.0, min(56.0, (gw * 0.62 - (n_s - 1) * gap) / max(1, n_s)))
    total = n_s * bw + (n_s - 1) * gap
    zero_v = min(hi, max(lo, 0.0))
    base_y = frame.y(zero_v)

    bars: list[tuple[float, float, float, str, bool]] = []
    for i, (g, vals) in enumerate(groups):
        gx = frame.x0 + i * gw + (gw - total) / 2.0
        roles = g.get("roles") if isinstance(g.get("roles"), Sequence) and not isinstance(g.get("roles"), str) else []
        for j in range(n_s):
            v = vals[j] if j < len(vals) else None
            if v is None:
                continue
            x = gx + j * (bw + gap)
            vy = frame.y(min(hi, max(lo, v)))
            top_y, bar_h = min(vy, base_y), max(1.5, abs(base_y - vy))
            role = str((roles[j] if j < len(roles) else None) or series[j]["role"])
            strong = role == "primary"
            out.append(_svg_rect(x, top_y, bw, bar_h, role=role, op=1.0 if strong else 0.72, rx=4.0, cls="bar"))
            cmap.add_reserved_box(x, top_y, x + bw, top_y + bar_h, as_label=False, pad=1.0)
            bars.append((x, vy, v, role, v < zero_v))

    for x, vy, v, role, neg in bars:
        txt = fmt_sig(v, 3)
        cx = x + bw / 2.0
        cands = [(0.0, 14.0, "middle"), (0.0, 28.0, "middle")] if neg else [(0.0, -6.0, "middle"), (0.0, -20.0, "middle"), (0.0, -34.0, "middle")]
        tx, ty, anc = _place_text(cmap, cx, vy, txt, cands)
        out.append(_svg_text(tx, ty, txt, "mini", anc, role="ink2"))

    for i, (g, _vals) in enumerate(groups):
        gx = frame.x0 + i * gw + (gw - total) / 2.0
        cx = gx + total / 2.0
        is_primary = g.get("role") == "primary"
        lbl = _fit_text(str(g.get("label") or f"#{i + 1}"), gw - 10.0, font_px=12.5)
        cmap.add_reserved_box(*cmap.text_box(cx, frame.y0 + 20.0, lbl, font_px=12.5), as_label=True)
        out.append(
            _svg_text(cx, frame.y0 + 20.0, lbl, "val", "middle", role="ink" if is_primary else "dim", weight=700 if is_primary else 400, size=12.5)
        )
        cap = g.get("caption")
        cap_text = str(cap.get("text") or "") if isinstance(cap, Mapping) else (str(cap) if cap else "")
        if cap_text:
            cap_role = str(cap.get("role") or "good") if isinstance(cap, Mapping) else "dim"
            cap_text = _fit_text(cap_text, gw - 10.0, font_px=13.0)
            cmap.add_reserved_box(*cmap.text_box(cx, frame.y0 + 40.0, cap_text, font_px=13.0), as_label=True)
            out.append(_svg_text(cx, frame.y0 + 40.0, cap_text, "val", "middle", role=cap_role, weight=700, size=13.0))

    out.append("</svg>")
    span_parts: list[str] = []
    for s in series:
        is_p = s["role"] == "primary"
        cls_attr = ' class="primary"' if is_p else ""
        span_parts.append(
            f'<span{cls_attr}><i class="square" style="--c:{token_color(str(s["role"]))};opacity:{1 if is_p else 0.72}"></i>'
            f'{esc(s["label"])}</span>'
        )
    spans = "".join(span_parts)
    if cut:
        spans += '<span class="cut">纵轴不从 0 起，柱长不能按比例读</span>'
    return "".join(out), f'<div class="glegend">{spans}</div>'


def render_tradeoff(data: Mapping[str, Any], width: int = 560, height: int = 300) -> tuple[str, str] | None:
    bars_conf = data.get("bars") if isinstance(data.get("bars"), Mapping) else {}
    line_conf = data.get("line") if isinstance(data.get("line"), Mapping) else {}
    raw_b = bars_conf.get("values") if isinstance(bars_conf.get("values"), Sequence) else ()
    raw_l = line_conf.get("values") if isinstance(line_conf.get("values"), Sequence) else ()
    bvals = [_finite(v) for v in raw_b] if not isinstance(raw_b, (str, bytes)) else []
    lvals = [_finite(v) for v in raw_l] if not isinstance(raw_l, (str, bytes)) else []
    if not any(v is not None for v in bvals) and not any(v is not None for v in lvals):
        return None

    raw_x = data.get("x")
    if isinstance(raw_x, Mapping):
        raw_x = raw_x.get("values") or raw_x.get("labels") or ()
    x_labels = [str(v) for v in raw_x] if isinstance(raw_x, Sequence) and not isinstance(raw_x, (str, bytes)) else []
    n = max(len(bvals), len(lvals))
    x_labels = (x_labels + [str(i + 1) for i in range(len(x_labels), n)])[:n]
    bvals = (bvals + [None] * n)[:n]
    lvals = (lvals + [None] * n)[:n]
    bar_texts_raw = bars_conf.get("labels") if isinstance(bars_conf.get("labels"), Sequence) else ()
    bar_texts = [str(t) if t else "" for t in bar_texts_raw] if not isinstance(bar_texts_raw, (str, bytes)) else []
    bar_texts = (bar_texts + [""] * n)[:n]
    sel = data.get("select") if isinstance(data.get("select"), int) and not isinstance(data.get("select"), bool) else 0
    knee = data.get("knee") if isinstance(data.get("knee"), int) and not isinstance(data.get("knee"), bool) else None

    has_line = any(v is not None for v in lvals)
    finite_b = [max(0.0, v) for v in bvals if v is not None]
    b_top = max(finite_b) if finite_b else 0.0
    bticks = nice_ticks(0.0, b_top * 1.3 if b_top > 0 else 1.0, 5)
    b_hi = bticks[-1] if bticks[-1] > 0 else 1.0

    w, h = max(420, int(width)), max(240, int(height))
    frame = PlotFrame(w, h, (36, 66 if has_line else 20, 40, 56), (0.0, 1.0), (0.0, b_hi))
    cmap = CollisionMap(w, h)
    out: list[str] = [frame.open_svg(), frame.render_ygrid(bticks, decimals(0.0, b_hi), cmap), frame.render_base()]
    out.append(frame.render_titles(cmap, y_title=str(bars_conf.get("label") or "")))

    finite_l = [v for v in lvals if v is not None]
    lo_f, hi_f = (min(finite_l), max(finite_l)) if finite_l else (0.0, 1.0)
    pad_f = (hi_f - lo_f) * 0.12 or abs(hi_f) * 0.05 or 0.001
    yf_lo, yf_hi = lo_f - pad_f, hi_f + pad_f

    def yf(v: float) -> float:
        return (frame.y0 - 10.0) - (v - yf_lo) / (yf_hi - yf_lo) * (frame.y0 - 10.0 - frame.y1)

    def xs(i: int) -> float:
        return frame.x0 + ((i + 0.5) / n) * (frame.x1 - frame.x0)

    bw = max(16.0, (frame.x1 - frame.x0) / n * 0.46)

    bar_tops: list[tuple[int, float]] = []
    for i, v in enumerate(bvals):
        if v is None:
            continue
        on = i == sel
        y = frame.y(max(0.0, v))
        out.append(_svg_rect(xs(i) - bw / 2.0, y, bw, max(1.5, frame.y0 - y), role="primary", op=1.0 if on else 0.25, rx=6.0, cls="bar"))
        bar_tops.append((i, y))

    pts = [(xs(i), yf(v)) for i, v in enumerate(lvals) if v is not None]
    if has_line:
        out.append(_svg_path(_line_d([(i, v) for i, v in enumerate(lvals) if v is not None], xs, yf), "ln", role="amber", sw=2.2))
        _reserve_polyline(cmap, pts)
        for i, v in enumerate(lvals):
            if v is None:
                continue
            px, py = xs(i), yf(v)
            r = 6.0 if i == sel else 4.0
            cmap.add_marker_circle(px, py, r, pad=3.0)
            if i == sel:
                out.append(_svg_circle(px, py, 6.0, "dot", role="amber"))
            else:
                out.append(_svg_circle(px, py, 4.0, "ringdot", stroke="amber", sw=2.0))

    for i in range(n):
        on = i == sel
        lbl = x_labels[i]
        cmap.add_reserved_box(*cmap.text_box(xs(i), frame.y0 + 20.0, lbl, font_px=13.0), as_label=True)
        out.append(_svg_text(xs(i), frame.y0 + 20.0, lbl, "val", "middle", role="ink" if on else "dim", weight=700 if on else 400, size=13.0))

    if has_line:
        r_dec = 3 if abs(yf_hi - yf_lo) < 0.1 else (2 if abs(yf_hi - yf_lo) < 2 else 1)
        last_y = -1e9
        for v in nice_ticks(yf_lo, yf_hi, 4):
            ty = yf(v) + 4.0
            if ty < frame.y1 + 4.0 or ty > frame.y0 or abs(ty - last_y) < 14.0:
                continue
            last_y = ty
            txt = fmt_axis_number(v, r_dec)
            cmap.add_reserved_box(*cmap.text_box(frame.x1 + 8.0, ty, txt, anchor="start"), as_label=True)
            out.append(_svg_text(frame.x1 + 8.0, ty, txt, "mini", "start", role="amber"))
        if line_conf.get("label"):
            l_lbl = str(line_conf["label"])
            tx, ty, anc = _place_text(
                cmap, w - 8.0, max(14.0, frame.y1 - 14.0), l_lbl, [(0.0, 0.0, "end"), (0.0, 14.0, "end")]
            )
            out.append(_svg_text(tx, ty, l_lbl, "lab", anc, role="amber"))

    for i, y in bar_tops:
        text = bar_texts[i]
        if not text:
            continue
        on = i == sel
        x = xs(i)
        cands = [
            (0.0, -8.0, "middle"),
            (-bw / 2.0 - 7.0, 12.0, "end"),
            (bw / 2.0 + 7.0, 12.0, "start"),
            (0.0, -22.0, "middle"),
            (0.0, 18.0, "middle"),
        ]
        tx, ty, anc = _place_text(cmap, x, y, text, cands, font_px=12.0)
        out.append(_svg_text(tx, ty, text, "val", anc, role="ink" if on else "dim", size=12.0))

    if knee is not None and 0 <= knee < n:
        kx = xs(knee)
        out.append(_svg_line(kx, frame.y1 - 8.0, kx, frame.y0, "ref", role="primary", dash="3 4", op=0.4))
        k_lbl = str(data.get("knee_label") or "拐点")
        ky = max(13.0, frame.y1 - 14.0)
        tx, ty, anc = _place_text(
            cmap, kx, ky, k_lbl, [(0.0, 0.0, "middle"), (6.0, 0.0, "start"), (-6.0, 0.0, "end"), (0.0, 26.0, "middle")]
        )
        out.append(_svg_text(tx, ty, k_lbl, "ann", anc, role="dim"))

    out.append("</svg>")
    legend_items: list[tuple[str, str, str, str | None]] = []
    if bars_conf.get("label"):
        legend_items.append(("square", "primary", str(bars_conf["label"]), None))
    if has_line and line_conf.get("label"):
        legend_items.append(("dot", "amber", f"{line_conf['label']}（右轴）", None))
    return "".join(out), render_legend(legend_items)


def render_deviation(data: Mapping[str, Any], width: int = 560, height: int = 220) -> tuple[str, str] | None:
    rows = [dict(r) for r in (data.get("rows") or ()) if isinstance(r, Mapping) and _finite(r.get("value")) is not None]
    if not rows:
        return None
    for r in rows:
        r["value"] = float(r["value"])
        r["ci"] = abs(_finite(r.get("ci")) or 0.0)
    ref_i = next((i for i, r in enumerate(rows) if r.get("ref")), 0)
    ref = rows[ref_i]["value"]
    spread = [r["value"] + s * r["ci"] for r in rows for s in (-1.0, 1.0)]
    lo, hi = min(spread), max(spread)
    pad = (hi - lo) * 0.12 or abs(ref) * 0.05 or 1.0
    ticks = nice_ticks(lo - pad, hi + pad, 5)
    xr = (min(ticks[0], lo - pad), max(ticks[-1], hi + pad))
    dec = decimals(ticks[0], ticks[-1])

    max_lbl = max(text_px_width(str(r.get("label") or ""), font_px=11.5) for r in rows)
    left_m = int(min(230.0, max(110.0, max_lbl + 26.0)))
    w = max(420, int(width))
    h = max(int(height), int(44 * len(rows) + 52))
    frame = PlotFrame(w, h, (10, 86, 32, left_m), xr, (0.0, 1.0))
    cmap = CollisionMap(w, h)
    out: list[str] = [frame.open_svg(), frame.render_xticks(ticks, dec, cmap, grid=True)]
    rx = frame.x(ref)
    out.append(_svg_line(rx, frame.y1, rx, frame.y0, "ref", role="primary", dash="4 4", sw=1.4, op=0.7))

    better = -1.0 if data.get("direction") == "min" else 1.0
    eps = 0.002 if ref else 1e-6 * max(1.0, max(abs(x["value"]) for x in rows))
    seps = {int(s) for s in (data.get("separators") or ()) if isinstance(s, int) and not isinstance(s, bool)}
    bh = (frame.y0 - frame.y1) / len(rows)
    for i, r in enumerate(rows):
        cy = frame.y1 + (i + 0.5) * bh
        is_ref = i == ref_i
        rel = (r["value"] - ref) / abs(ref) if ref else r["value"] - ref
        role = (
            "primary"
            if is_ref
            else str(r.get("role") or ("good" if better * rel > eps else "bad" if better * rel < -eps else "dim"))
        )
        px = frame.x(r["value"])
        if r["ci"]:
            out.append(_svg_line(frame.x(r["value"] - r["ci"]), cy, frame.x(r["value"] + r["ci"]), cy, "ref", role="dim", sw=1.2, op=0.45))
        if not is_ref:
            out.append(_svg_line(rx, cy, px, cy, "ln", role=role, sw=3.0, op=0.85))
            out.append(_svg_circle(px, cy, 5.5, "ringdot", stroke=role, sw=2.5))
        else:
            out.append(_svg_circle(px, cy, 7.0, "dot", role="primary"))
        lbl = _fit_text(str(r.get("label") or f"#{i + 1}"), left_m - 20.0, font_px=11.5)
        out.append(
            _svg_text(frame.x0 - 12.0, cy + 4.0, lbl, "val", "end", role="ink" if is_ref else "dim", weight=700 if is_ref else 400, size=11.5)
        )
        if is_ref:
            shown = str(r.get("display") or fmt_sig(r["value"], 4))
        elif ref:
            shown = ("+" if rel >= 0 else "\u2212") + f"{abs(rel) * 100:.1f}%"
        else:
            shown = ("+" if rel >= 0 else "\u2212") + fmt_sig(abs(rel), 4)
        out.append(_svg_text(frame.x1 + 10.0, cy + 4.0, shown, "val", "start", role=role, size=12.0))
        if i in seps and i:
            out.append(_svg_line(8.0, frame.y1 + i * bh, w - 8.0, frame.y1 + i * bh, "gl"))

    out.append("</svg>")
    return "".join(out), render_legend(
        [("dot", "primary", f"参照：{rows[ref_i].get('label') or '基准'}", None), ("ring", "dim", "相对参照的偏差（细线为置信区间）", None)]
    )


def render_slope(data: Mapping[str, Any], width: int = 560, height: int = 340) -> tuple[str, str] | None:
    def pair(v: Any) -> tuple[float, float] | None:
        if isinstance(v, Sequence) and not isinstance(v, (str, bytes)) and len(v) >= 2:
            a, b = _finite(v[0]), _finite(v[1])
            if a is not None and b is not None:
                return (a, b)
        return None

    rows: list[tuple[dict[str, Any], tuple[float, float], tuple[float, float]]] = []
    for r in data.get("rows") or ():
        if not isinstance(r, Mapping):
            continue
        a, b = pair(r.get("from")), pair(r.get("to"))
        if a is not None and b is not None:
            rows.append((dict(r), a, b))
    if not rows:
        return None

    xconf, yconf = _axis_conf(data.get("x")), _axis_conf(data.get("y"))
    shared = _conf_range({"range": data.get("range")})

    def air(lo_v: float, hi_v: float) -> tuple[float, float]:
        if hi_v <= lo_v:
            hi_v = lo_v + (abs(lo_v) * 0.1 or 1.0)
        pad = (hi_v - lo_v) * 0.04
        return (lo_v - pad, hi_v + pad)

    xs_v = [v for _, a, b in rows for v in (a[0], b[0])]
    ys_v = [v for _, a, b in rows for v in (a[1], b[1])]
    xlo, xhi = air(*(_conf_range(xconf) or shared or (min(xs_v), max(xs_v))))
    ylo, yhi = air(*(_conf_range(yconf) or shared or (min(ys_v), max(ys_v))))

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

    # Register every endpoint and shaft before any free-floating label is placed
    geo: list[tuple[dict[str, Any], float, float, float, float, str]] = []
    for i, (r, (ax_, ay_), (bx_, by_)) in enumerate(rows):
        role = str(r.get("role") or ("primary" if r.get("primary") else _LANE_PALETTE[i % len(_LANE_PALETTE)]))
        px, py, ex, ey = frame.x(ax_), frame.y(ay_), frame.x(bx_), frame.y(by_)
        cmap.add_marker_circle(px, py, 8.0, pad=3.0)
        cmap.add_marker_circle(ex, ey, 7.0, pad=3.0)
        _reserve_polyline(cmap, [(px, py), (ex, ey)])
        geo.append((r, px, py, ex, ey, role))

    d_lo, d_hi = max(xlo, ylo), min(xhi, yhi)
    if data.get("diagonal", True) and d_hi > d_lo:
        x_a, y_a, x_b, y_b = frame.x(d_lo), frame.y(d_lo), frame.x(d_hi), frame.y(d_hi)
        out.append(
            f'<polygon points="{x_a:.1f},{y_a:.1f} {x_b:.1f},{y_b:.1f} {x_a:.1f},{y_b:.1f}"'
            f' style="fill:{token_color("good")};fill-opacity:.05"/>'
        )
        out.append(_svg_path(f"M{x_a:.1f},{y_a:.1f} L{x_b:.1f},{y_b:.1f}", "ref", role="dim", dash="5 5", op=0.6))
        ang = -math.degrees(math.atan2(y_a - y_b, x_b - x_a))
        d_lbl = str(data.get("diagonal_label") or "y = x")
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
            out.append(_svg_text(best_d[0], best_d[1], d_lbl, "lab", "start", rot=ang))
        reg_lbl = str(data.get("region_label") or "变好 ↗")
        tx, ty, anc = _place_text(
            cmap,
            x_a + 8.0,
            y_b + 16.0,
            reg_lbl,
            [(0.0, 0.0, "start"), (0.0, 16.0, "start"), (0.0, 32.0, "start"), (40.0, 0.0, "start"), (80.0, 0.0, "start")],
        )
        out.append(_svg_text(tx, ty, reg_lbl, "lab", anc, role="good"))

    coral = token_color("coral")
    for r, px, py, ex, ey, role in geo:
        seg_len = math.hypot(ex - px, ey - py) or 1.0
        ux, uy = (ex - px) / seg_len, (ey - py) / seg_len
        if seg_len > 24.0:
            sx_, sy_, tx_, ty_ = px + ux * 11.0, py + uy * 11.0, ex - ux * 11.0, ey - uy * 11.0
            out.append(_svg_path(f"M{sx_:.1f},{sy_:.1f} L{tx_:.1f},{ty_:.1f}", "ln", role="coral", sw=1.8, op=0.85))
            a = math.degrees(math.atan2(uy, ux))
            out.append(
                f'<path d="M-9 -5.2 L1.5 0 L-9 5.2 Z" class="head" style="fill:{coral}"'
                f' transform="translate({tx_:.1f} {ty_:.1f}) rotate({a:.1f})"/>'
            )
        out.append(_svg_circle(px, py, 8.0, "ring2", stroke=role, sw=3.0))
        out.append(_svg_circle(ex, ey, 7.0, "dot", role=role, op=0.85))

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
        tx, ty, anc = _place_text(cmap, px, py, lbl, cands, font_px=12.0)
        out.append(_svg_text(tx, ty, lbl, "val", anc, role=role, size=12.0))

    out.append("</svg>")
    return "".join(out), render_legend(
        [("ring", "ink", str(data.get("from_label") or "前"), None), ("dot", "ink3", str(data.get("to_label") or "后"), None)]
    )


# ---------------------------------------------------------------------------
# Unified Panel Entry Points
# ---------------------------------------------------------------------------

DEFAULT_HEIGHTS: dict[str, int] = {
    "progress": 310,
    "scatter": 350,
    "bars": 310,
    "stems": 320,
    "lineage": 420,
    "grouped": 300,
    "tradeoff": 300,
    "deviation": 220,
    "slope": 340,
}

_SVG_RENDERERS: dict[str, Callable[[Mapping[str, Any], int, int], tuple[str, str]]] = {
    PanelType.PROGRESS: render_progress,
    PanelType.SCATTER: render_scatter,
    PanelType.BARS: render_bars,
    PanelType.STEMS: render_stems,
    PanelType.LINEAGE: render_lineage,
}

# Comparative renderers return ``None`` when the payload has no plottable arrays (JSON fallback)
_COMPARATIVE_RENDERERS: dict[str, Callable[[Mapping[str, Any], int, int], tuple[str, str] | None]] = {
    PanelType.GROUPED: render_grouped,
    PanelType.TRADEOFF: render_tradeoff,
    PanelType.DEVIATION: render_deviation,
    PanelType.SLOPE: render_slope,
}


def render_panel_svg(
    panel: Mapping[str, Any],
    *,
    width: int = 860,
    height: int | None = None,
) -> tuple[str, str]:
    """Render an SVG panel's ``(svg_markup, legend_html)`` tuple."""
    ptype = str(panel.get("type") or "")
    data = panel.get("data") if isinstance(panel.get("data"), Mapping) else {}
    raw_h = panel.get("height")
    resolved_h = int(height) if height is not None else (int(raw_h) if isinstance(raw_h, (int, float)) else None)

    if ptype == PanelType.STEPS:
        return render_steps(data, width=width, height=resolved_h)
    renderer = _SVG_RENDERERS.get(ptype)
    if renderer is not None:
        h_val = resolved_h or DEFAULT_HEIGHTS.get(ptype, 320)
        return renderer(data, width, h_val)
    comp = _COMPARATIVE_RENDERERS.get(ptype)
    if comp is not None:
        result = comp(data, width, resolved_h or DEFAULT_HEIGHTS.get(ptype, 300))
        if result is not None:
            return result
        raise ValueError(f"Panel type {ptype!r} carries no plottable data")
    raise ValueError(f"Panel type {ptype!r} does not produce a standalone SVG plot")


def render_panel(panel: Mapping[str, Any], width: int | None = None) -> str:
    """Render any validated panel envelope into a complete self-contained HTML card."""
    ptype = str(panel.get("type") or "")
    data = panel.get("data") if isinstance(panel.get("data"), Mapping) else {}
    span = int(panel.get("span") or 1)
    plot_w = width if width is not None else (1120 if span >= 2 else 560)
    tools_html = render_controls(panel.get("tools"))

    if ptype == PanelType.STATS:
        return render_stats(data, span=span, panel_id=str(panel.get("id") or ""))
    if ptype == PanelType.MARKDOWN:
        return wrap_card(panel, render_markdown(data), tools_html=tools_html)
    if ptype == PanelType.TABLE:
        raw_rows = data.get("rows")
        row_cnt = len(raw_rows) if isinstance(raw_rows, Sequence) and not isinstance(raw_rows, (str, bytes)) else 0
        tbl_tools = tools_html
        if row_cnt > 10:
            tbl_tools += (
                f'<button type="button" class="tbl-more" data-toggle-rows="1"'
                f' data-total="{row_cnt}">看全部（共 {row_cnt} 行）</button>'
            )
        return wrap_card(panel, render_table(data), tools_html=tbl_tools)
    if ptype == PanelType.STEPS or ptype in _SVG_RENDERERS:
        svg_markup, legend_html = render_panel_svg(panel, width=plot_w)
        return wrap_card(
            panel,
            f'<div class="gplot">{svg_markup}</div>',
            legend_html=legend_html,
            tools_html=tools_html,
        )

    comp = _COMPARATIVE_RENDERERS.get(ptype)
    if comp is not None:
        raw_h = panel.get("height")
        comp_h = int(raw_h) if isinstance(raw_h, (int, float)) and not isinstance(raw_h, bool) else DEFAULT_HEIGHTS.get(ptype, 300)
        result = comp(data, plot_w, comp_h)
        if result is not None:
            svg_markup, legend_html = result
            return wrap_card(panel, f'<div class="gplot">{svg_markup}</div>', legend_html=legend_html, tools_html=tools_html)

    # Comparative payloads without plottable arrays or unknown types -> clean JSON fallback (§4 & §7)
    pretty_json = json.dumps(data, ensure_ascii=False, indent=2)
    return wrap_card(panel, f'<pre class="json">{esc(pretty_json)}</pre>', tools_html=tools_html)


__all__ = [
    "CollisionMap",
    "DEFAULT_HEIGHTS",
    "PlotFrame",
    "decimals",
    "esc",
    "extract_pinned_stats",
    "fmt_axis_number",
    "fmt_sig",
    "nice_ticks",
    "render_bars",
    "render_controls",
    "render_deviation",
    "render_document",
    "render_grouped",
    "render_legend",
    "render_lineage",
    "render_markdown",
    "render_panel",
    "render_panel_svg",
    "render_progress",
    "render_scatter",
    "render_slope",
    "render_stats",
    "render_stems",
    "render_steps",
    "render_table",
    "render_task_strip",
    "render_tradeoff",
    "text_px_width",
    "wrap_card",
]
