"""The frame of a plot: where a value lies on each axis, the grid, and which boxes of a drawing are taken
so that no two texts sit on each other."""

from __future__ import annotations

import math
from collections.abc import Sequence

from grove.plot.charts._numbers import fmt_axis_number, text_px_width
from grove.plot.charts._svg import svg_line, svg_open, svg_path, svg_text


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
        bounds: tuple[float, float | None, float, float | None] | None = None,
    ) -> tuple[float, float]:
        """Find a collision-free center ``(px, py)`` for a rounded pill callout."""
        min_x, max_x, min_y, max_y = bounds if bounds is not None else (8.0, None, 14.0, None)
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

        final_box = self.text_box(
            best_choice[0], best_choice[1], text, anchor=best_choice[2], font_px=font_px, mono=True
        )
        self.add_reserved_box(*final_box, as_label=True)
        return best_choice


_TAIL_PX = 42.0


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
        self.yb = self.y0 - (_TAIL_PX + 10.0 if self.tail else 0.0)
        self.broken = (self.y0 - _TAIL_PX) if self.tail else None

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
        return svg_open(self.w, self.h)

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
            out.append(svg_line(self.x0, py, self.x1, py, "gl"))
            txt = fmt_axis_number(v, dec)
            box = cmap.text_box(self.x0 - 10.0, py + 4.0, txt, anchor="end")
            cmap.add_reserved_box(*box, as_label=True)
            out.append(svg_text(self.x0 - 10.0, py + 4.0, txt, "tk", "end"))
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
                out.append(svg_line(px, self.y1, px, self.y0, "gv"))
            box = cmap.text_box(px, self.y0 + 20.0, txt, anchor="middle")
            cmap.add_reserved_box(*box, as_label=True)
            out.append(svg_text(px, self.y0 + 20.0, txt, "tk"))
        return "".join(out)

    def render_base(self) -> str:
        return svg_line(self.x0, self.y0, self.x1, self.y0, "base")

    def render_titles(self, cmap: CollisionMap, *, y_title: str = "", x_title: str = "", lift: float = 0.0) -> str:
        out: list[str] = []
        if y_title:
            ty = max(14.0, self.y1 - 12.0 - lift)
            box = cmap.text_box(self.x0 - 8.0, ty, y_title, anchor="start")
            cmap.add_reserved_box(*box, as_label=True)
            out.append(svg_text(self.x0 - 8.0, ty, y_title, "lab", "start"))
        if x_title:
            ty = self.y0 + 36.0
            box = cmap.text_box(self.x1, ty, x_title, anchor="end")
            cmap.add_reserved_box(*box, as_label=True)
            out.append(svg_text(self.x1, ty, x_title, "lab", "end"))
        return "".join(out)

    def render_break_marks(self) -> str:
        if self.broken is None:
            return ""
        y = self.broken + 3.0
        d = f"M{self.x0 - 9.0:.1f},{y:.1f} l17 -6 M{self.x0 - 9.0:.1f},{y + 6.0:.1f} l17 -6"
        return svg_path(d, "brk", role="dim", sw=1.4)


__all__ = [
    "CollisionMap",
    "PlotFrame",
]
