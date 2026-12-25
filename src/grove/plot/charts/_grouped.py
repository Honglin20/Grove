"""The grouped bar chart: the measures of two or more systems side by side."""


from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from grove.plot.charts._conf import axis_conf, conf_range, finite
from grove.plot.charts._frame import CollisionMap, PlotFrame
from grove.plot.charts._numbers import decimals, fmt_sig, nice_ticks
from grove.plot.charts._svg import (
    axis_title_with_direction,
    esc,
    hit_group,
    hit_rect,
    svg_path,
    svg_rect,
    svg_text,
)
from grove.plot.charts._text import fit_text, place_text
from grove.plot.tokens import token_color
from grove.spec import COMPARISON_SERIES_PALETTE


@dataclass(frozen=True)
class _BarGeometry:
    """How the lanes sit across the frame, how wide one bar stands, and where the zero line runs."""

    n_s: int
    gw: float
    gap: float
    bw: float
    total: float
    zero_v: float
    base_y: float


@dataclass(frozen=True)
class _GroupedDrawing:
    """What every helper of the grouped chart hands on: the elements under construction, the collision map,
    the frame, and the chart's settings."""

    parts: list[str]
    cmap: CollisionMap
    frame: PlotFrame
    groups: list[tuple[dict[str, Any], list[float | None]]]
    series: list[dict[str, Any]]
    geom: _BarGeometry
    hi: float
    lo: float
    cut: bool


def _collect_groups(data: Mapping[str, Any]) -> list[tuple[dict[str, Any], list[float | None]]]:
    """The groups that carry at least one finite value, each with one number per series."""
    groups: list[tuple[dict[str, Any], list[float | None]]] = []
    for g in data.get("groups") or ():
        if not isinstance(g, Mapping):
            continue
        raw_vals = g.get("values")
        if not isinstance(raw_vals, Sequence) or isinstance(raw_vals, (str, bytes)):
            continue
        vals = [finite(v) for v in raw_vals]
        if any(v is not None for v in vals):
            groups.append((dict(g), vals))
    return groups


def _series_list(
    data: Mapping[str, Any], groups: list[tuple[dict[str, Any], list[float | None]]]
) -> tuple[list[dict[str, Any]], int]:
    """One style entry per series position: the panel's series first, then numbered placeholders."""
    raw_series = [s if isinstance(s, Mapping) else {"label": str(s)} for s in (data.get("series") or ())]
    n_s = max(*(len(v) for _, v in groups), len(raw_series))
    series = [dict(raw_series[j]) if j < len(raw_series) else {"label": f"S{j + 1}"} for j in range(n_s)]
    for j, s in enumerate(series):
        s.setdefault("label", f"S{j + 1}")
        if not s.get("role"):
            s["role"] = COMPARISON_SERIES_PALETTE[j % len(COMPARISON_SERIES_PALETTE)]
    return series, n_s


def _y_scale(
    data: Mapping[str, Any], groups: list[tuple[dict[str, Any], list[float | None]]]
) -> tuple[dict[str, Any], float, float, list[float], int, bool]:
    """The ends of the y axis, its ticks, and whether the axis starts above zero (bars then lie about length)."""
    all_vals = [v for _, vals in groups for v in vals if v is not None]
    yconf = axis_conf(data.get("y"))
    rng = conf_range(yconf)
    if rng is not None:
        lo, hi = rng
    else:
        lo = min(0.0, *all_vals)
        top = max(all_vals)
        hi = top * 1.08 if top > 0 else 0.0
        if hi <= lo:
            hi = lo + 1.0
    ticks = nice_ticks(lo, hi, 5)
    dec = decimals(lo, hi)
    cut = lo > 0 and min(all_vals) >= 0
    return yconf, lo, hi, ticks, dec, cut


def _bar_geometry(frame: PlotFrame, groups: list[tuple[dict[str, Any], list[float | None]]], *, n_s: int, hi: float,
                  lo: float) -> _BarGeometry:
    """How the lanes sit across the frame, how wide one bar stands, and where the zero line runs."""
    gw = (frame.x1 - frame.x0) / len(groups)
    gap = 6.0 if n_s > 1 else 0.0
    bw = max(16.0, min(56.0, (gw * 0.62 - (n_s - 1) * gap) / max(1, n_s)))
    total = n_s * bw + (n_s - 1) * gap
    zero_v = min(hi, max(lo, 0.0))
    base_y = frame.y(zero_v)
    return _BarGeometry(n_s=n_s, gw=gw, gap=gap, bw=bw, total=total, zero_v=zero_v, base_y=base_y)


def _draw_bars(drw: _GroupedDrawing) -> list[tuple[float, float, float, str, bool]]:
    """One rect per value, each reserved in the collision map before any label is placed.

    Every drawn value comes back with the y it maps to and whether it hangs below zero, so its number can be
    placed beside it afterwards.
    """
    frame, cmap, parts, series = drw.frame, drw.cmap, drw.parts, drw.series
    geom = drw.geom
    bars: list[tuple[float, float, float, str, bool]] = []
    for i, (g, vals) in enumerate(drw.groups):
        gx = frame.x0 + i * geom.gw + (geom.gw - geom.total) / 2.0
        roles = g.get("roles") if isinstance(g.get("roles"), Sequence) and not isinstance(g.get("roles"), str) else []
        for j in range(geom.n_s):
            v = vals[j] if j < len(vals) else None
            if v is None:
                continue
            x = gx + j * (geom.bw + geom.gap)
            vy = frame.y(min(drw.hi, max(drw.lo, v)))
            top_y, bar_h = min(vy, geom.base_y), max(1.5, abs(geom.base_y - vy))
            role = str((roles[j] if j < len(roles) else None) or series[j]["role"])
            strong = role == "primary"
            parts.append(svg_rect(x, top_y, geom.bw, bar_h, role=role, op=1.0 if strong else 0.72, rx=4.0, cls="bar"))
            cmap.add_reserved_box(x, top_y, x + geom.bw, top_y + bar_h, as_label=False, pad=1.0)
            bars.append((x, vy, v, role, v < geom.zero_v))
    return bars


def _draw_value_labels(drw: _GroupedDrawing, *, bars: list[tuple[float, float, float, str, bool]]) -> None:
    """Each bar's number beside it: above its top when it grows up, below its foot when it hangs."""
    cmap, parts, geom = drw.cmap, drw.parts, drw.geom
    for x, vy, v, _role, neg in bars:
        txt = fmt_sig(v, 3)
        cx = x + geom.bw / 2.0
        cands = (
            [(0.0, 14.0, "middle"), (0.0, 28.0, "middle")]
            if neg
            else [(0.0, -6.0, "middle"), (0.0, -20.0, "middle"), (0.0, -34.0, "middle")]
        )
        tx, ty, anc = place_text(cmap, cx, vy, txt, cands)
        parts.append(svg_text(tx, ty, txt, "mini", anc, role="ink2"))


def _group_caption(drw: _GroupedDrawing, g: Mapping[str, Any], *, cx: float) -> None:
    """A group's caption under its name, in the role the group names or dim."""
    cmap, parts, geom, frame = drw.cmap, drw.parts, drw.geom, drw.frame
    cap_y = frame.y0 + 40.0
    cap = g.get("caption")
    cap_text = str(cap.get("text") or "") if isinstance(cap, Mapping) else (str(cap) if cap else "")
    if cap_text:
        cap_role = str(cap.get("role") or "good") if isinstance(cap, Mapping) else "dim"
        cap_text = fit_text(cap_text, geom.gw - 10.0, font_px=13.0)
        cmap.add_reserved_box(*cmap.text_box(cx, cap_y, cap_text, font_px=13.0), as_label=True)
        parts.append(svg_text(cx, cap_y, cap_text, "val", "middle", role=cap_role, weight=700, size=13.0))


def _draw_group_labels(drw: _GroupedDrawing) -> None:
    """Each group's name under its lane, bold when it is the primary, with its caption when it has one."""
    frame, cmap, parts, geom = drw.frame, drw.cmap, drw.parts, drw.geom
    for i, (g, _vals) in enumerate(drw.groups):
        gx = frame.x0 + i * geom.gw + (geom.gw - geom.total) / 2.0
        cx = gx + geom.total / 2.0
        is_primary = g.get("role") == "primary"
        lbl = fit_text(str(g.get("label") or f"#{i + 1}"), geom.gw - 10.0, font_px=12.5)
        cmap.add_reserved_box(*cmap.text_box(cx, frame.y0 + 20.0, lbl, font_px=12.5), as_label=True)
        parts.append(
            svg_text(
                cx,
                frame.y0 + 20.0,
                lbl,
                "val",
                "middle",
                role="ink" if is_primary else "dim",
                weight=700 if is_primary else 400,
                size=12.5,
            )
        )
        _group_caption(drw, g, cx=cx)


def _grouped_legend(drw: _GroupedDrawing) -> str:
    """The swatch of each series, plus the notice that a broken axis makes bar lengths unreadable."""
    span_parts: list[str] = []
    for s in drw.series:
        is_p = s["role"] == "primary"
        cls_attr = ' class="primary"' if is_p else ""
        span_parts.append(
            f'<span{cls_attr}><i class="square" style="--c:{token_color(str(s["role"]))};'
            f'opacity:{1 if is_p else 0.72}"></i>'
            f'{esc(s["label"])}</span>'
        )
    spans = "".join(span_parts)
    if drw.cut:
        spans += '<span class="cut">纵轴不从 0 起，柱长不能按比例读</span>'
    return f'<div class="glegend">{spans}</div>'


def render_grouped(data: Mapping[str, Any], width: int = 560, height: int = 300) -> tuple[str, str] | None:
    groups = _collect_groups(data)
    if not groups:
        return None
    series, n_s = _series_list(data, groups)
    yconf, lo, hi, ticks, dec, cut = _y_scale(data, groups)
    has_caption = any(g.get("caption") for g, _ in groups)
    w, h = max(420, int(width)), max(240, int(height))
    frame = PlotFrame(w, h, (34, 18, 66 if has_caption else 46, 58), (0.0, 1.0), (lo, hi))
    cmap = CollisionMap(w, h)
    out: list[str] = [frame.open_svg(), frame.render_ygrid(ticks, dec, cmap), frame.render_base()]
    out.append(frame.render_titles(cmap, y_title=axis_title_with_direction(yconf)))
    if cut:
        out.append(
            svg_path(
                f"M{frame.x0 - 9.0:.1f},{frame.y0 - 12.0:.1f} l17 -6 M{frame.x0 - 9.0:.1f},{frame.y0 - 6.0:.1f} l17 -6",
                "brk",
                role="dim",
                sw=1.4,
            )
        )

    drw = _GroupedDrawing(
        parts=out, cmap=cmap, frame=frame, groups=groups, series=series,
        geom=_bar_geometry(frame, groups, n_s=n_s, hi=hi, lo=lo), hi=hi, lo=lo, cut=cut,
    )
    bars = _draw_bars(drw)
    _draw_value_labels(drw, bars=bars)
    _draw_group_labels(drw)

    hits: list[str] = []
    geom = drw.geom
    for i, (g, vals) in enumerate(drw.groups):
        gx = frame.x0 + i * geom.gw
        nid_raw = g.get("node") or g.get("id")
        nid = nid_raw.strip() if isinstance(nid_raw, str) and nid_raw.strip() else None
        g_lbl = str(g.get("label") or f"#{i + 1}")
        val_lines = [
            f"{series[j]['label']} {fmt_sig(v, 4)}"
            for j, v in enumerate(vals)
            if v is not None and j < len(series)
        ]
        tip = "\n".join([g_lbl, *val_lines])
        hits.append(hit_rect(gx, frame.y1, geom.gw, frame.y0 - frame.y1, tip, node=nid))
    out.append(hit_group(hits))
    out.append("</svg>")
    return "".join(out), _grouped_legend(drw)


__all__ = [
    "render_grouped",
]
