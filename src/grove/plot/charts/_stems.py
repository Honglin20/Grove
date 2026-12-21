"""The stem chart: a stem for each row between two measures, with bands behind them."""


from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from grove.plot.charts._card import render_legend
from grove.plot.charts._frame import CollisionMap, PlotFrame
from grove.plot.charts._numbers import decimals, nice_ticks, text_px_width
from grove.plot.charts._svg import (
    axis_title_with_direction,
    hit_group,
    svg_circle,
    svg_line,
    svg_path,
    svg_pill,
    svg_rect,
    svg_text,
)
from grove.plot.charts._targets import stem_targets


@dataclass(frozen=True)
class _StemsDrawing:
    """What every helper of the stem chart hands on: the elements under construction, the collision map, the
    frame, the panel's data and rows, and the chart's settings."""

    parts: list[str]
    cmap: CollisionMap
    frame: PlotFrame
    data: Mapping[str, Any]
    rows: list[dict[str, Any]]
    yconf: dict[str, Any]
    step: float
    named_x: bool


def _stems_legend(data: Mapping[str, Any], rows: Sequence[Mapping[str, Any]]) -> list[tuple[str, str, str, str | None]]:
    """What the stems, the dashed line and the bands of a stem chart mean: an entry for each thing drawn."""
    items: list[tuple[str, str, str, str | None]] = [
        ("band", str(zone.get("role") or "lilac"), str(zone["label"]), None)
        for zone in (data.get("zones") or ())
        if isinstance(zone, Mapping) and zone.get("label")
    ]
    kinds = {str(row.get("kind") or "plain") for row in rows}
    for kind, role, label in (("plain", "dim", "父代 → 子代"), ("good", "good", "改进"), ("bad", "bad", "退步")):
        if kind in kinds:
            items.append(("line", role, label, "stems"))
    items.append(("dash", "violet", "历史最优", "best-line"))
    if "root" in kinds:
        items.append(("ring", "blue", "初始根节点", "stems"))
    return items


def _rows_named_x(rows: list[dict[str, Any]]) -> bool:
    """Whether every row names its own x position, so the ticks read the rows' names."""
    return all(r.get("x") is not None for r in rows)


def _stem_values(rows: list[dict[str, Any]]) -> list[float]:
    """Every value the chart must make room for: both ends of each stem and both ends of its band."""
    vals: list[float] = []
    for r in rows:
        if isinstance(r.get("from"), (int, float)):
            vals.append(float(r["from"]))
        if isinstance(r.get("to"), (int, float)):
            vals.append(float(r["to"]))
        if isinstance(r.get("band"), Sequence) and len(r["band"]) == 2:
            vals.extend([float(r["band"][0]), float(r["band"][1])])
    return vals


def _draw_zones(drw: _StemsDrawing) -> None:
    """The named zones behind the stems: a tinted band to each zone's edge, its label inside the frame."""
    frame, cmap, parts, data = drw.frame, drw.cmap, drw.parts, drw.data
    for z in (data.get("zones") or ()):
        if isinstance(z, Mapping) and isinstance(z.get("to"), (int, float)):
            zx = frame.x(float(z["to"]) + 0.5)
            zrole = str(z.get("role") or "lilac")
            parts.append(
                svg_rect(frame.x0, frame.y1, max(0.0, zx - frame.x0), frame.y0 - frame.y1, role=zrole, op=0.06)
            )
            parts.append(svg_line(zx, frame.y1, zx, frame.y0, "ref", role=zrole, dash="3 4", sw=1.2, op=0.5))
            if z.get("label"):
                zlbl = str(z["label"])
                cmap.add_reserved_box(
                    *cmap.text_box(frame.x0 + 10.0, frame.y0 - 12.0, zlbl, anchor="start"), as_label=True
                )
                parts.append(svg_text(frame.x0 + 10.0, frame.y0 - 12.0, zlbl, "lab", "start"))


def _draw_x_labels(drw: _StemsDrawing) -> None:
    """A number under every stem when there are few, else one under every nth stem."""
    frame, cmap, parts = drw.frame, drw.cmap, drw.parts
    n = len(drw.rows)
    every = max(1, -(-n // 10))
    for i, r in enumerate(drw.rows):
        if n <= 10 or (i + 1) % every == 0:
            tx = frame.x(i + 1)
            tlbl = str(r["x"]) if drw.named_x else str(i + 1)
            cmap.add_reserved_box(*cmap.text_box(tx, frame.y0 + 20.0, tlbl), as_label=True)
            parts.append(svg_text(tx, frame.y0 + 20.0, tlbl, "tk"))


def _running_best(drw: _StemsDrawing) -> list[float]:
    """The best `to` value seen so far at each stem, better read according to y.direction."""
    better = (lambda a, b: a < b) if drw.yconf.get("direction") == "min" else (lambda a, b: a > b)
    best_vals: list[float] = []
    cur_best: float | None = None
    for r in drw.rows:
        tv = float(r["to"])
        cur_best = tv if (cur_best is None or better(tv, cur_best)) else cur_best
        best_vals.append(cur_best)
    return best_vals


def _draw_best_line(drw: _StemsDrawing) -> None:
    """The dashed violet line of the running best, stepping at every stem."""
    best_vals = _running_best(drw)
    frame, parts = drw.frame, drw.parts
    n = len(drw.rows)
    step = drw.step
    best_d = f"M{frame.x0 + 0.5 * step:.1f} {frame.y(best_vals[0]):.1f}"
    for i in range(1, n):
        best_d += f" H{frame.x0 + (i + 0.5) * step:.1f} V{frame.y(best_vals[i]):.1f}"
    best_d += f" H{frame.x1:.1f}"
    parts.append(f'<g data-layer="best-line">{svg_path(best_d, "ln", role="violet", sw=2.2, dash="7 5")}</g>')


def _register_markers(drw: _StemsDrawing) -> None:
    """Reserve the far end of every stem before any label pill is placed."""
    for i, r in enumerate(drw.rows):
        sx_pos = drw.frame.x0 + (i + 0.5) * drw.step
        drw.cmap.add_marker_circle(sx_pos, drw.frame.y(float(r["to"])), 5.5)


def _stem_pill(drw: _StemsDrawing, r: Mapping[str, Any], *, sx_pos: float, to_y: float, role: str) -> None:
    """A stem's label in a pill on the side it prefers, tied to the stem's end with a hairline."""
    cmap, parts, frame = drw.cmap, drw.parts, drw.frame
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
    parts.append(svg_line(sx_pos, y_s, px, y_e, "ref", role=role, sw=1.0, op=0.55))
    parts.append(svg_pill(px, py, lbl, role, width=pw))


def _draw_stems(drw: _StemsDrawing) -> None:
    """Every row drawn in the stems layer: its band, then its stem (or lone end dot), then its label pill."""
    frame, parts = drw.frame, drw.parts
    parts.append('<g data-layer="stems">')
    for i, r in enumerate(drw.rows):
        sx_pos = frame.x0 + (i + 0.5) * drw.step
        kind = str(r.get("kind") or "plain")
        to_y = frame.y(float(r["to"]))
        if isinstance(r.get("band"), Sequence) and len(r["band"]) == 2:
            by0, by1 = frame.y(float(r["band"][0])), frame.y(float(r["band"][1]))
            band = svg_rect(
                sx_pos - drw.step * 0.32, min(by0, by1), drw.step * 0.64, abs(by0 - by1), role="dim", op=0.10, rx=2.0
            )
            parts.append(band)
        if r.get("from") is None:
            if kind == "root":
                parts.append(svg_circle(sx_pos, to_y, 5.2, "ringdot", stroke=str(r.get("role") or "blue"), sw=2.3))
            else:
                parts.append(svg_circle(sx_pos, to_y, 4.2, "dot", role=str(r.get("role") or "dim")))
            continue

        from_y = frame.y(float(r["from"]))
        role = {"good": "good", "bad": "bad"}.get(kind, str(r.get("role") or "dim"))
        stem_sw = 2.8 if kind in ("good", "bad") else 1.9
        parts.append(svg_line(sx_pos, from_y, sx_pos, to_y, "ln", role=role, sw=stem_sw))
        parts.append(svg_line(sx_pos - 4.5, from_y, sx_pos + 4.5, from_y, "ln", role=role, sw=1.5, op=0.9))
        parts.append(svg_circle(sx_pos, to_y, 4.8 if kind in ("good", "bad") else 3.4, "dot", role=role))
        if r.get("label"):
            _stem_pill(drw, r, sx_pos=sx_pos, to_y=to_y, role=role)
    parts.append("</g>")


def render_stems(data: Mapping[str, Any], width: int = 860, height: int = 330) -> tuple[str, str]:
    rows = [dict(r) for r in (data.get("rows") or ())]
    if not rows:
        return '<div class="empty">暂无父子对比数据</div>', ""

    n = len(rows)
    yconf = {"label": data["y"]} if isinstance(data.get("y"), str) else dict(data.get("y") or {})
    xconf = {"label": data["x"]} if isinstance(data.get("x"), str) else dict(data.get("x") or {})
    vals = _stem_values(rows)
    if not vals:
        return '<div class="empty">暂无父子对比数据</div>', ""

    pad = (max(vals) - min(vals)) * 0.10 or abs(max(vals)) * 0.06 or 1.0
    yr = (min(vals) - pad, max(vals) + pad)
    frame = PlotFrame(width, height, (34, 24, 44, 70), (0.5, n + 0.5), yr)
    cmap = CollisionMap(width, height)
    named_x = _rows_named_x(rows)
    drw = _StemsDrawing(
        parts=[], cmap=cmap, frame=frame, data=data, rows=rows, yconf=yconf,
        step=(frame.x1 - frame.x0) / n, named_x=named_x,
    )
    out = drw.parts
    out.append(frame.open_svg())
    _draw_zones(drw)
    out.append(frame.render_ygrid(nice_ticks(yr[0], yr[1], 5), decimals(yr[0], yr[1]), cmap))
    out.append(frame.render_base())
    out.append(
        frame.render_titles(cmap, y_title=axis_title_with_direction(yconf), x_title=str(xconf.get("label") or ""))
    )
    _draw_x_labels(drw)
    _draw_best_line(drw)
    _register_markers(drw)
    _draw_stems(drw)

    # Pointer targets for the tooltip of the page: one per stem, naming both ends of it
    out.append(hit_group(stem_targets(
        frame, rows, drw.step, y_name=str(yconf.get("label") or "y"), named_x=named_x
    )))
    out.append("</svg>")

    return "".join(out), render_legend(_stems_legend(data, rows))


__all__ = [
    "_stems_legend",
    "render_stems",
]
