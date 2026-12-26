"""Matrix heatmap renderer with adaptive labels, colorbar legend, and node inspection anchors."""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from typing import Any

from grove.plot.charts._conf import finite
from grove.plot.charts._frame import CollisionMap
from grove.plot.charts._numbers import fmt_sig, text_px_width
from grove.plot.charts._svg import esc, hit_group, hit_rect, next_uid, svg_open, svg_text
from grove.plot.charts._text import fit_text


def _matrix_bounds(
    values: Sequence[Sequence[float | None]],
    vrange: Any,
) -> tuple[float, float]:
    if isinstance(vrange, Sequence) and not isinstance(vrange, (str, bytes)) and len(vrange) == 2:
        lo, hi = finite(vrange[0]), finite(vrange[1])
        if lo is not None and hi is not None and hi > lo:
            return (lo, hi)
    nums = [v for row in values for v in row if v is not None]
    if not nums:
        return (0.0, 1.0)
    lo, hi = min(nums), max(nums)
    return (lo, hi) if hi > lo else (lo, lo + 1.0)


def _norm_intensity(val: float, lo: float, hi: float, direction: str) -> float:
    t = max(0.0, min(1.0, (val - lo) / ((hi - lo) or 1.0)))
    return (1.0 - t) if direction == "min" else t


def _cell_fill(t: float) -> str:
    pct = round(6 + 40 * (t / 0.58)) if t < 0.58 else round(64 + 30 * ((t - 0.58) / 0.42))
    return f"color-mix(in srgb,var(--accent) {pct}%,var(--surface-2))"


def _parse_heatmap(
    data: Mapping[str, Any],
) -> tuple[list[str], list[str], list[list[float | None]], list[str | None]] | None:
    raw_rows = data.get("rows")
    raw_cols = data.get("columns")
    raw_vals = data.get("values")
    if (
        not isinstance(raw_rows, Sequence)
        or isinstance(raw_rows, (str, bytes))
        or not isinstance(raw_cols, Sequence)
        or isinstance(raw_cols, (str, bytes))
        or not isinstance(raw_vals, Sequence)
        or isinstance(raw_vals, (str, bytes))
    ):
        return None
    rows = [str(r) for r in raw_rows]
    cols = [str(c) for c in raw_cols]
    if not rows or not cols or len(raw_vals) != len(rows):
        return None
    values: list[list[float | None]] = []
    for r_val in raw_vals:
        if not isinstance(r_val, Sequence) or isinstance(r_val, (str, bytes)) or len(r_val) != len(cols):
            return None
        values.append([finite(cell) for cell in r_val])
    raw_nodes = data.get("row_nodes")
    row_nodes = (
        [(n.strip() or None) if isinstance(n, str) else None for n in raw_nodes]
        if isinstance(raw_nodes, Sequence) and not isinstance(raw_nodes, (str, bytes))
        else []
    )
    return rows, cols, values, row_nodes


def _draw_colorbar(
    parts: list[str],
    x0: float,
    y: float,
    bar_w: float,
    lo: float,
    hi: float,
    direction: str,
    color_label: str,
) -> None:
    uid = next_uid()
    left_c = "var(--accent)" if direction == "min" else "var(--surface-2)"
    right_c = "var(--surface-2)" if direction == "min" else "var(--accent)"
    parts.append(
        f'<defs><linearGradient id="hmg-{uid}" x1="0" x2="1">'
        f'<stop offset="0" style="stop-color:{left_c}"/>'
        f'<stop offset="1" style="stop-color:{right_c}"/>'
        f"</linearGradient></defs>"
    )
    parts.append(
        f'<rect x="{x0:.1f}" y="{y:.1f}" width="{bar_w:.1f}" height="10.0" rx="3.0"'
        f' fill="url(#hmg-{uid})" style="stroke:var(--line)"/>'
    )
    parts.append(svg_text(x0, y + 23.0, fmt_sig(lo, 4), "mini", "start", role="dim"))
    parts.append(svg_text(x0 + bar_w, y + 23.0, fmt_sig(hi, 4), "mini", "end", role="dim"))
    if color_label:
        parts.append(svg_text(x0 + bar_w / 2.0, y + 23.0, color_label, "mini", "middle", role="ink3"))


def _draw_col_labels(
    parts: list[str],
    cmap: CollisionMap,
    cols: Sequence[str],
    grid_x0: float,
    grid_y0: float,
    cw: float,
    rotate_cols: bool,
) -> None:
    for c_idx, cname in enumerate(cols):
        cx = grid_x0 + (c_idx + 0.5) * cw
        max_px = 96.0 if rotate_cols else max(24.0, cw - 4.0)
        lbl = fit_text(cname, max_px, font_px=11.0)
        ly = grid_y0 - 10.0
        box = cmap.text_box(cx, ly, lbl, anchor="start" if rotate_cols else "middle", font_px=11.0)
        if rotate_cols:
            box = (cx - 6.0, ly - 14.0, cx + max(12.0, text_px_width(lbl, font_px=11.0) * 0.72), ly + 2.0)
        if cmap.collision_cost(box) < 2.0:
            cmap.add_reserved_box(*box, as_label=True)
            txt_el = svg_text(
                cx,
                ly,
                lbl,
                "tk",
                "start" if rotate_cols else "middle",
                role="dim",
                rot=-35.0 if rotate_cols else None,
            )
            if lbl != cname:
                txt_el = f"<g><title>{esc(cname)}</title>{txt_el}</g>"
            parts.append(txt_el)


def render_heatmap(data: Mapping[str, Any], width: int = 760, height: int = 320) -> tuple[str, str]:
    parsed = _parse_heatmap(data)
    if parsed is None:
        return '<div class="empty">暂无可绘制的矩阵数据</div>', ""
    rows, cols, values, row_nodes = parsed
    n_r, n_c = len(rows), len(cols)
    direction = "min" if data.get("direction") == "min" else "max"
    annotate = bool(data.get("annotate", True))
    color_label = str(data.get("color_label") or "")
    lo, hi = _matrix_bounds(values, data.get("vrange"))

    max_rlbl = max(text_px_width(r, font_px=11.5) for r in rows)
    max_clbl = max(text_px_width(c, font_px=11.0) for c in cols)
    left_m = int(min(170.0, max(78.0, max_rlbl + 18.0)))
    right_m = 24
    est_cw = max(18.0, (max(320, int(width)) - left_m - right_m) / max(1, n_c))
    rotate_cols = (max_clbl + 8.0) > est_cw
    top_m = int(min(96.0, max(38.0, max_clbl * 0.7 + 20.0))) if rotate_cols else 34
    bottom_m = 52
    cell_h = max(20.0, min(42.0, (max(height, 200) - top_m - bottom_m) / max(1, n_r)))
    w = max(320, int(width))
    h = max(int(height), int(top_m + n_r * cell_h + bottom_m))
    cw = (w - left_m - right_m) / max(1, n_c)
    ch = (h - top_m - bottom_m) / max(1, n_r)

    cmap = CollisionMap(w, h)
    parts: list[str] = [svg_open(w, h)]
    grid_x0, grid_y0 = float(left_m), float(top_m)
    _draw_col_labels(parts, cmap, cols, grid_x0, grid_y0, cw, rotate_cols)

    # Row labels and matrix cells
    hits: list[str] = []
    show_vals = annotate and cw >= 34.0 and ch >= 20.0
    for r_idx, rname in enumerate(rows):
        ry = grid_y0 + r_idx * ch
        cy = ry + ch / 2.0
        rlbl = fit_text(rname, left_m - 16.0, font_px=11.5)
        rbox = cmap.text_box(grid_x0 - 10.0, cy + 4.0, rlbl, anchor="end", font_px=11.5)
        if cmap.collision_cost(rbox) < 2.0:
            cmap.add_reserved_box(*rbox, as_label=True)
            r_el = svg_text(grid_x0 - 10.0, cy + 4.0, rlbl, "tk", "end", role="ink2")
            if rlbl != rname:
                r_el = f"<g><title>{esc(rname)}</title>{r_el}</g>"
            parts.append(r_el)

        nid = row_nodes[r_idx] if r_idx < len(row_nodes) else None
        for c_idx, cname in enumerate(cols):
            rx = grid_x0 + c_idx * cw
            val = values[r_idx][c_idx]
            if val is None or not math.isfinite(val):
                parts.append(
                    f'<rect x="{rx + 0.5:.1f}" y="{ry + 0.5:.1f}" width="{max(1.0, cw - 1.0):.1f}"'
                    f' height="{max(1.0, ch - 1.0):.1f}" rx="2.0"'
                    f' style="fill:var(--surface-2);stroke:var(--surface);stroke-width:1"/>'
                )
                if show_vals:
                    parts.append(svg_text(rx + cw / 2.0, cy + 4.0, "—", "hm-val", "middle", role="faint"))
                tip = f"{rname} × {cname}\n—"
            else:
                t = _norm_intensity(val, lo, hi, direction)
                fill = _cell_fill(t)
                parts.append(
                    f'<rect x="{rx + 0.5:.1f}" y="{ry + 0.5:.1f}" width="{max(1.0, cw - 1.0):.1f}"'
                    f' height="{max(1.0, ch - 1.0):.1f}" rx="2.0"'
                    f' style="fill:{fill};stroke:var(--surface);stroke-width:1"/>'
                )
                if show_vals:
                    fg = "var(--on-accent)" if t >= 0.58 else "var(--ink)"
                    txt = fmt_sig(val, 3)
                    parts.append(
                        f'<text x="{rx + cw / 2.0:.1f}" y="{cy + 4.0:.1f}" text-anchor="middle"'
                        f' class="hm-val" style="fill:{fg}">{esc(txt)}</text>'
                    )
                tip = f"{rname} × {cname}\n{fmt_sig(val, 5)}"
            hits.append(hit_rect(rx, ry, cw, ch, tip, node=nid))

    bar_w = min(220.0, max(120.0, w - left_m - right_m))
    _draw_colorbar(parts, grid_x0, grid_y0 + n_r * ch + 14.0, bar_w, lo, hi, direction, color_label)
    parts.append(hit_group(hits))
    parts.append("</svg>")
    return "".join(parts), ""


__all__ = ["render_heatmap"]
