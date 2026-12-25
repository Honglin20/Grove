"""The trade-off chart: what a bar costs and what it gains, with the best compromise marked."""


from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from grove.plot.charts._card import render_legend
from grove.plot.charts._conf import finite
from grove.plot.charts._frame import CollisionMap, PlotFrame
from grove.plot.charts._numbers import decimals, fmt_axis_number, nice_ticks
from grove.plot.charts._svg import esc, hit_group, hit_rect, line_d, svg_circle, svg_line, svg_path, svg_rect, svg_text
from grove.plot.charts._text import fit_text, place_text, reserve_polyline


@dataclass(frozen=True)
class _TradeoffDrawing:
    """What every helper of the trade-off chart hands on: the elements under construction, the collision map,
    the frame, the panel's aligned series, and where each position sits."""

    parts: list[str]
    cmap: CollisionMap
    frame: PlotFrame
    data: Mapping[str, Any]
    bars_conf: dict[str, Any]
    line_conf: dict[str, Any]
    bvals: list[float | None]
    lvals: list[float | None]
    x_labels: list[str]
    bar_texts: list[str]
    sel: int
    knee: int | None
    n: int
    has_line: bool
    bw: float
    xs: Callable[[int], float]
    yf: Callable[[float], float]
    yf_lo: float
    yf_hi: float


def _tradeoff_series(
    data: Mapping[str, Any],
) -> tuple[dict[str, Any], dict[str, Any], list[float | None], list[float | None], int, bool]:
    """The bar and line configurations with their values aligned to one length, and whether anything plots.

    Missing entries become None so the two arrays always run to the same length.
    """
    bars_conf = data.get("bars") if isinstance(data.get("bars"), Mapping) else {}
    line_conf = data.get("line") if isinstance(data.get("line"), Mapping) else {}
    raw_b = bars_conf.get("values") if isinstance(bars_conf.get("values"), Sequence) else ()
    raw_l = line_conf.get("values") if isinstance(line_conf.get("values"), Sequence) else ()
    bvals = [finite(v) for v in raw_b] if not isinstance(raw_b, (str, bytes)) else []
    lvals = [finite(v) for v in raw_l] if not isinstance(raw_l, (str, bytes)) else []
    plottable = any(v is not None for v in bvals) or any(v is not None for v in lvals)
    n = max(len(bvals), len(lvals))
    bvals = (bvals + [None] * n)[:n]
    lvals = (lvals + [None] * n)[:n]
    return bars_conf, line_conf, bvals, lvals, n, plottable


def _x_labels(data: Mapping[str, Any], n: int) -> list[str]:
    """Each position's label from the panel, then numbered ones for the positions the panel did not name."""
    raw_x = data.get("x")
    if isinstance(raw_x, Mapping):
        raw_x = raw_x.get("values") or raw_x.get("labels") or ()
    x_labels = [str(v) for v in raw_x] if isinstance(raw_x, Sequence) and not isinstance(raw_x, (str, bytes)) else []
    return (x_labels + [str(i + 1) for i in range(len(x_labels), n)])[:n]


def _bar_texts(bars_conf: Mapping[str, Any], n: int) -> list[str]:
    """The text on each bar, aligned to the number of positions; a bar without text shows none."""
    bar_texts_raw = bars_conf.get("labels") if isinstance(bars_conf.get("labels"), Sequence) else ()
    bar_texts = [str(t) if t else "" for t in bar_texts_raw] if not isinstance(bar_texts_raw, (str, bytes)) else []
    return (bar_texts + [""] * n)[:n]


def _draw_tradeoff_bars(drw: _TradeoffDrawing) -> list[tuple[int, float]]:
    """One rect per bar, strong where it is selected; each drawn bar's top comes back for its text."""
    frame, parts, xs, bw = drw.frame, drw.parts, drw.xs, drw.bw
    bar_tops: list[tuple[int, float]] = []
    for i, v in enumerate(drw.bvals):
        if v is None:
            continue
        on = i == drw.sel
        y = frame.y(max(0.0, v))
        parts.append(
            svg_rect(
                xs(i) - bw / 2.0,
                y,
                bw,
                max(1.5, frame.y0 - y),
                role="primary",
                op=1.0 if on else 0.25,
                rx=6.0,
                cls="bar",
            )
        )
        bar_tops.append((i, y))
    return bar_tops


def _draw_tradeoff_line(drw: _TradeoffDrawing) -> None:
    """The gain curve with its line, and a dot or ring at every value it carries."""
    cmap, parts, xs, yf = drw.cmap, drw.parts, drw.xs, drw.yf
    pts = [(xs(i), yf(v)) for i, v in enumerate(drw.lvals) if v is not None]
    parts.append(
        svg_path(line_d([(i, v) for i, v in enumerate(drw.lvals) if v is not None], xs, yf), "ln", role="amber", sw=2.2)
    )
    reserve_polyline(cmap, pts)
    for i, v in enumerate(drw.lvals):
        if v is None:
            continue
        px, py = xs(i), yf(v)
        r = 6.0 if i == drw.sel else 4.0
        cmap.add_marker_circle(px, py, r, pad=3.0)
        if i == drw.sel:
            parts.append(svg_circle(px, py, 6.0, "dot", role="amber"))
        else:
            parts.append(svg_circle(px, py, 4.0, "ringdot", stroke="amber", sw=2.0))


def _draw_x_labels(drw: _TradeoffDrawing) -> None:
    """Every position's label under the axis, fitted to its slot width and bold when selected."""
    frame, cmap, parts, xs = drw.frame, drw.cmap, drw.parts, drw.xs
    slot_w = (frame.x1 - frame.x0) / max(1, drw.n - 1) if drw.n > 1 else (frame.x1 - frame.x0)
    max_w = max(42.0, slot_w - 12.0)
    for i in range(drw.n):
        on = i == drw.sel
        lbl = drw.x_labels[i]
        shown = fit_text(lbl, max_w, font_px=12.0)
        cmap.add_reserved_box(*cmap.text_box(xs(i), frame.y0 + 20.0, shown, font_px=12.0), as_label=True)
        txt_el = svg_text(
            xs(i),
            frame.y0 + 20.0,
            shown,
            "val",
            "middle",
            role="ink" if on else "dim",
            weight=700 if on else 400,
            size=12.0,
        )
        if shown != lbl:
            txt_el = f"<g><title>{esc(lbl)}</title>{txt_el}</g>"
        parts.append(txt_el)


def _draw_line_axis(drw: _TradeoffDrawing) -> None:
    """The gain curve's own scale on the right: ticks where they fit, and the curve's name at the top."""
    frame, cmap, parts, yf = drw.frame, drw.cmap, drw.parts, drw.yf
    r_dec = 3 if abs(drw.yf_hi - drw.yf_lo) < 0.1 else (2 if abs(drw.yf_hi - drw.yf_lo) < 2 else 1)
    last_y = -1e9
    for v in nice_ticks(drw.yf_lo, drw.yf_hi, 4):
        ty = yf(v) + 4.0
        if ty < frame.y1 + 4.0 or ty > frame.y0 or abs(ty - last_y) < 14.0:
            continue
        last_y = ty
        txt = fmt_axis_number(v, r_dec)
        cmap.add_reserved_box(*cmap.text_box(frame.x1 + 8.0, ty, txt, anchor="start"), as_label=True)
        parts.append(svg_text(frame.x1 + 8.0, ty, txt, "mini", "start", role="amber"))
    if drw.line_conf.get("label"):
        l_lbl = str(drw.line_conf["label"])
        tx, ty, anc = place_text(cmap, frame.w - 8.0, max(14.0, frame.y1 - 14.0), l_lbl,
                                 [(0.0, 0.0, "end"), (0.0, 14.0, "end")])
        parts.append(svg_text(tx, ty, l_lbl, "lab", anc, role="amber"))


def _draw_bar_texts(drw: _TradeoffDrawing, *, bar_tops: list[tuple[int, float]]) -> None:
    """Each bar's text beside its top, at the first offset of the candidates that covers nothing."""
    cmap, parts, xs, bw = drw.cmap, drw.parts, drw.xs, drw.bw
    for i, y in bar_tops:
        text = drw.bar_texts[i]
        if not text:
            continue
        on = i == drw.sel
        x = xs(i)
        cands = [
            (0.0, -8.0, "middle"),
            (-bw / 2.0 - 7.0, 12.0, "end"),
            (bw / 2.0 + 7.0, 12.0, "start"),
            (0.0, -22.0, "middle"),
            (0.0, 18.0, "middle"),
        ]
        tx, ty, anc = place_text(cmap, x, y, text, cands, font_px=12.0)
        parts.append(svg_text(tx, ty, text, "val", anc, role="ink" if on else "dim", size=12.0))


def _draw_knee(drw: _TradeoffDrawing) -> None:
    """A dashed mark through the selected compromise position, named where the name finds room."""
    frame, cmap, parts, xs = drw.frame, drw.cmap, drw.parts, drw.xs
    knee, n = drw.knee, drw.n
    if knee is None or not 0 <= knee < n:
        return
    kx = xs(knee)
    parts.append(svg_line(kx, frame.y1 - 8.0, kx, frame.y0, "ref", role="primary", dash="3 4", op=0.4))
    k_lbl = str(drw.data.get("knee_label") or "拐点")
    ky = max(13.0, frame.y1 - 14.0)
    tx, ty, anc = place_text(
        cmap, kx, ky, k_lbl, [(0.0, 0.0, "middle"), (6.0, 0.0, "start"), (-6.0, 0.0, "end"), (0.0, 26.0, "middle")]
    )
    parts.append(svg_text(tx, ty, k_lbl, "ann", anc, role="dim"))


def _tradeoff_legend(drw: _TradeoffDrawing) -> str:
    """The cost bars, and the gain curve marked as reading on the right axis."""
    legend_items: list[tuple[str, str, str, str | None]] = []
    if drw.bars_conf.get("label"):
        legend_items.append(("square", "primary", str(drw.bars_conf["label"]), None))
    if drw.has_line and drw.line_conf.get("label"):
        legend_items.append(("dot", "amber", f"{drw.line_conf['label']}（右轴）", None))
    return render_legend(legend_items)


def render_tradeoff(data: Mapping[str, Any], width: int = 560, height: int = 300) -> tuple[str, str] | None:
    bars_conf, line_conf, bvals, lvals, n, plottable = _tradeoff_series(data)
    if not plottable:
        return None
    x_labels = _x_labels(data, n)
    bar_texts = _bar_texts(bars_conf, n)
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

    drw = _TradeoffDrawing(
        parts=out, cmap=cmap, frame=frame, data=data, bars_conf=bars_conf, line_conf=line_conf,
        bvals=bvals, lvals=lvals, x_labels=x_labels, bar_texts=bar_texts, sel=sel, knee=knee, n=n,
        has_line=has_line, bw=max(16.0, (frame.x1 - frame.x0) / n * 0.46), xs=xs, yf=yf, yf_lo=yf_lo, yf_hi=yf_hi,
    )

    bar_tops = _draw_tradeoff_bars(drw)
    if has_line:
        _draw_tradeoff_line(drw)
    _draw_x_labels(drw)
    if has_line:
        _draw_line_axis(drw)
    _draw_bar_texts(drw, bar_tops=bar_tops)
    _draw_knee(drw)

    raw_nodes = data.get("nodes") or bars_conf.get("nodes")
    nodes_seq = raw_nodes if isinstance(raw_nodes, Sequence) and not isinstance(raw_nodes, (str, bytes)) else ()
    slot_w = (frame.x1 - frame.x0) / max(1, n)
    b_lbl = str(bars_conf.get("label") or "左轴")
    l_lbl = str(line_conf.get("label") or "右轴")
    hits: list[str] = []
    for i in range(n):
        lines = [x_labels[i]]
        if bvals[i] is not None:
            lines.append(f"{b_lbl} {fmt_axis_number(bvals[i], decimals(0.0, b_hi))}")
        if lvals[i] is not None:
            lines.append(f"{l_lbl} {lvals[i]:g}")
        raw_nid = nodes_seq[i] if i < len(nodes_seq) else None
        nid = raw_nid.strip() if isinstance(raw_nid, str) and raw_nid.strip() else None
        hits.append(hit_rect(frame.x0 + i * slot_w, frame.y1, slot_w, frame.y0 - frame.y1, "\n".join(lines), node=nid))
    out.append(hit_group(hits))
    out.append("</svg>")
    return "".join(out), _tradeoff_legend(drw)


__all__ = [
    "render_tradeoff",
]
