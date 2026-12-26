"""Distribution panel renderer supporting box, histogram, ECDF, and strip modes."""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from typing import Any

from grove.plot.charts._card import render_legend
from grove.plot.charts._conf import axis_conf, finite
from grove.plot.charts._frame import CollisionMap, PlotFrame
from grove.plot.charts._numbers import decimals, fmt_sig, nice_ticks
from grove.plot.charts._svg import (
    axis_title_with_direction,
    hit_circle,
    hit_group,
    hit_rect,
    step_d,
    svg_circle,
    svg_line,
    svg_path,
    svg_rect,
    svg_text,
)
from grove.plot.charts._text import fit_text
from grove.spec import COMPARISON_SERIES_PALETTE


def _percentile(sorted_vals: Sequence[float], q: float) -> float:
    if not sorted_vals:
        return 0.0
    if len(sorted_vals) == 1:
        return sorted_vals[0]
    pos = max(0.0, min(1.0, q)) * (len(sorted_vals) - 1)
    lo = math.floor(pos)
    hi = min(len(sorted_vals) - 1, lo + 1)
    frac = pos - lo
    return sorted_vals[lo] * (1.0 - frac) + sorted_vals[hi] * frac


def _clean_groups(data: Mapping[str, Any]) -> list[dict[str, Any]]:
    raw_groups = data.get("groups")
    if not isinstance(raw_groups, Sequence) or isinstance(raw_groups, (str, bytes)):
        return []
    out: list[dict[str, Any]] = []
    for idx, g in enumerate(raw_groups):
        if not isinstance(g, Mapping):
            continue
        raw_vals = g.get("values")
        vals = (
            sorted(v for x in raw_vals if (v := finite(x)) is not None)
            if isinstance(raw_vals, Sequence) and not isinstance(raw_vals, (str, bytes))
            else []
        )
        raw_stats = g.get("stats") if isinstance(g.get("stats"), Mapping) else None
        stats: dict[str, float] | None = None
        if raw_stats is not None:
            keys = ("min", "q1", "median", "q3", "max")
            parsed = {k: finite(raw_stats.get(k)) for k in keys}
            if all(parsed[k] is not None for k in keys):
                stats = {k: float(parsed[k]) for k in keys if parsed[k] is not None}
        if not vals and stats is None:
            continue
        role = str(g.get("role") or COMPARISON_SERIES_PALETTE[idx % len(COMPARISON_SERIES_PALETTE)])
        raw_nid = g.get("node") or g.get("id")
        nid = raw_nid.strip() if isinstance(raw_nid, str) and raw_nid.strip() else None
        out.append(
            {
                "label": str(g.get("label") or f"组 {idx + 1}"),
                "values": vals,
                "stats": stats,
                "role": role,
                "node": nid,
            }
        )
    return out


def _group_stats(group: Mapping[str, Any]) -> dict[str, float]:
    if group["stats"] is not None:
        return group["stats"]
    sv = group["values"]
    return {
        "min": sv[0],
        "q1": _percentile(sv, 0.25),
        "median": _percentile(sv, 0.50),
        "q3": _percentile(sv, 0.75),
        "max": sv[-1],
    }


def _value_span(groups: Sequence[Mapping[str, Any]]) -> tuple[float, float]:
    all_v: list[float] = []
    for g in groups:
        if g["values"]:
            all_v.extend((g["values"][0], g["values"][-1]))
        if g["stats"] is not None:
            all_v.extend((g["stats"]["min"], g["stats"]["max"]))
    lo, hi = min(all_v), max(all_v)
    pad = (hi - lo) * 0.10 or abs(hi) * 0.06 or 1.0
    return (lo - pad, hi + pad)


def _render_box(
    groups: Sequence[Mapping[str, Any]],
    width: int,
    height: int,
    xconf: Mapping[str, Any],
    yconf: Mapping[str, Any],
) -> tuple[str, str]:
    lo, hi = _value_span(groups)
    ticks = nice_ticks(lo, hi, 5)
    yr = (min(lo, ticks[0]), max(hi, ticks[-1]))
    n = len(groups)
    frame = PlotFrame(width, height, (28, 22, 46, 66), (0.0, float(n)), yr)
    cmap = CollisionMap(width, height)
    parts: list[str] = [
        frame.open_svg(),
        frame.render_ygrid(ticks, decimals(yr[0], yr[1]), cmap),
        frame.render_base(),
        frame.render_titles(cmap, y_title=axis_title_with_direction(yconf), x_title=str(xconf.get("label") or "")),
    ]
    slot_w = (frame.x1 - frame.x0) / max(1, n)
    box_w = max(14.0, min(52.0, slot_w * 0.48))
    hits: list[str] = []
    for i, g in enumerate(groups):
        st = _group_stats(g)
        role = g["role"]
        cx = frame.x0 + (i + 0.5) * slot_w
        y_min, y_q1, y_med, y_q3, y_max = (frame.y(st[k]) for k in ("min", "q1", "median", "q3", "max"))
        parts.append(f'<g data-layer="dist-{i}">')
        parts.append(svg_line(cx, y_min, cx, y_max, "ref", role=role, sw=1.5, op=0.85))
        cap_w = box_w * 0.35
        parts.append(svg_line(cx - cap_w, y_min, cx + cap_w, y_min, "ref", role=role, sw=1.5))
        parts.append(svg_line(cx - cap_w, y_max, cx + cap_w, y_max, "ref", role=role, sw=1.5))
        top_box = min(y_q1, y_q3)
        h_box = max(2.0, abs(y_q1 - y_q3))
        parts.append(svg_rect(cx - box_w / 2.0, top_box, box_w, h_box, role=role, op=0.22, rx=3.0, stroke=role, sw=1.6))
        parts.append(svg_line(cx - box_w / 2.0, y_med, cx + box_w / 2.0, y_med, "ln", role=role, sw=2.4))
        parts.append("</g>")
        lbl = fit_text(g["label"], max(28.0, slot_w - 8.0), font_px=11.0)
        lbox = cmap.text_box(cx, frame.y0 + 20.0, lbl)
        if cmap.collision_cost(lbox) < 2.0:
            cmap.add_reserved_box(*lbox, as_label=True)
            parts.append(svg_text(cx, frame.y0 + 20.0, lbl, "tk", "middle", role="dim"))
        tip = (
            f"{g['label']}\nmin {fmt_sig(st['min'], 4)} · q1 {fmt_sig(st['q1'], 4)}"
            f"\nmed {fmt_sig(st['median'], 4)}\nq3 {fmt_sig(st['q3'], 4)} · max {fmt_sig(st['max'], 4)}"
        )
        hits.append(
            hit_rect(
                frame.x0 + i * slot_w, frame.y1, slot_w, frame.y0 - frame.y1, tip, layer=f"dist-{i}", node=g["node"]
            )
        )
    parts.append(hit_group(hits))
    parts.append("</svg>")
    legend = [("square", g["role"], g["label"], f"dist-{i}") for i, g in enumerate(groups)]
    return "".join(parts), render_legend(legend)


def _render_hist(
    groups: Sequence[Mapping[str, Any]],
    width: int,
    height: int,
    xconf: Mapping[str, Any],
    yconf: Mapping[str, Any],
) -> tuple[str, str]:
    all_vals = [v for g in groups for v in g["values"]]
    if not all_vals:
        return _render_box(groups, width, height, xconf, yconf)
    lo, hi = min(all_vals), max(all_vals)
    if hi <= lo:
        hi = lo + 1.0
    n_bins = max(6, min(24, round(math.log2(max(2, len(all_vals))) + 1)))
    step = (hi - lo) / n_bins
    hists: list[list[int]] = []
    max_cnt = 1
    for g in groups:
        counts = [0] * n_bins
        for v in g["values"]:
            bi = min(n_bins - 1, max(0, int((v - lo) / step)))
            counts[bi] += 1
        max_cnt = max(max_cnt, *counts)
        hists.append(counts)
    yt = nice_ticks(0.0, float(max_cnt) * 1.12, 4, integer=True)
    y_hi = max(float(max_cnt), yt[-1])
    xt = nice_ticks(lo, hi, 5)
    frame = PlotFrame(width, height, (28, 22, 46, 62), (lo, hi), (0.0, y_hi))
    cmap = CollisionMap(width, height)
    parts: list[str] = [
        frame.open_svg(),
        frame.render_ygrid(yt, 0, cmap),
        frame.render_xticks(xt, decimals(lo, hi), cmap),
        frame.render_base(),
        frame.render_titles(cmap, y_title=str(yconf.get("label") or "频次"), x_title=str(xconf.get("label") or "")),
    ]
    bw = (frame.x1 - frame.x0) / n_bins
    hits: list[str] = []
    for g_idx, (g, counts) in enumerate(zip(groups, hists, strict=True)):
        if not g["values"]:
            continue
        role = g["role"]
        parts.append(f'<g data-layer="dist-{g_idx}">')
        for bi, cnt in enumerate(counts):
            if cnt <= 0:
                continue
            bx0 = frame.x0 + bi * bw
            by = frame.y(float(cnt))
            parts.append(svg_rect(bx0 + 1.0, by, max(1.0, bw - 2.0), frame.y0 - by, role=role, op=0.45, rx=2.0))
            tip = f"{g['label']}\n[{fmt_sig(lo + bi * step, 3)}, {fmt_sig(lo + (bi + 1) * step, 3)})\n数量 {cnt}"
            hits.append(hit_rect(bx0, by, bw, frame.y0 - by, tip, layer=f"dist-{g_idx}", node=g["node"]))
        parts.append("</g>")
    parts.append(hit_group(hits))
    parts.append("</svg>")
    legend = [("square", g["role"], g["label"], f"dist-{i}") for i, g in enumerate(groups) if g["values"]]
    return "".join(parts), render_legend(legend)


def _render_ecdf(
    groups: Sequence[Mapping[str, Any]],
    width: int,
    height: int,
    xconf: Mapping[str, Any],
    yconf: Mapping[str, Any],
) -> tuple[str, str]:
    all_vals = [v for g in groups for v in g["values"]]
    if not all_vals:
        return _render_box(groups, width, height, xconf, yconf)
    lo, hi = min(all_vals), max(all_vals)
    pad = (hi - lo) * 0.05 or 0.5
    xr = (lo - pad, hi + pad)
    frame = PlotFrame(width, height, (28, 22, 46, 62), xr, (0.0, 1.02))
    cmap = CollisionMap(width, height)
    parts: list[str] = [
        frame.open_svg(),
        frame.render_ygrid([0.0, 0.25, 0.5, 0.75, 1.0], 2, cmap),
        frame.render_xticks(nice_ticks(xr[0], xr[1], 5), decimals(xr[0], xr[1]), cmap),
        frame.render_base(),
        frame.render_titles(cmap, y_title=str(yconf.get("label") or "累积比例"), x_title=str(xconf.get("label") or "")),
    ]
    hits: list[str] = []
    for g_idx, g in enumerate(groups):
        sv = g["values"]
        if not sv:
            continue
        n = len(sv)
        pts = [(sv[0], 0.0), *((v, (i + 1) / n) for i, v in enumerate(sv))]
        role = g["role"]
        parts.append(f'<g data-layer="dist-{g_idx}">')
        parts.append(svg_path(step_d(pts, frame.x, frame.y), "ln", role=role, sw=2.2))
        parts.append("</g>")
        stride = max(1, n // 16)
        for i in range(0, n, stride):
            px, py = frame.x(sv[i]), frame.y((i + 1) / n)
            tip = f"{g['label']}\n{fmt_sig(sv[i], 4)}\n累积 {(i + 1) / n:.2f}"
            hits.append(hit_circle(px, py, tip, layer=f"dist-{g_idx}", node=g["node"]))
    parts.append(hit_group(hits))
    parts.append("</svg>")
    legend = [("line", g["role"], g["label"], f"dist-{i}") for i, g in enumerate(groups) if g["values"]]
    return "".join(parts), render_legend(legend)


def _render_strip(
    groups: Sequence[Mapping[str, Any]],
    width: int,
    height: int,
    xconf: Mapping[str, Any],
    yconf: Mapping[str, Any],
) -> tuple[str, str]:
    if not any(g["values"] for g in groups):
        return _render_box(groups, width, height, xconf, yconf)
    lo, hi = _value_span(groups)
    ticks = nice_ticks(lo, hi, 5)
    yr = (min(lo, ticks[0]), max(hi, ticks[-1]))
    n = len(groups)
    frame = PlotFrame(width, height, (28, 22, 46, 66), (0.0, float(n)), yr)
    cmap = CollisionMap(width, height)
    parts: list[str] = [
        frame.open_svg(),
        frame.render_ygrid(ticks, decimals(yr[0], yr[1]), cmap),
        frame.render_base(),
        frame.render_titles(cmap, y_title=axis_title_with_direction(yconf), x_title=str(xconf.get("label") or "")),
    ]
    slot_w = (frame.x1 - frame.x0) / max(1, n)
    spread = min(22.0, slot_w * 0.28)
    hits: list[str] = []
    for i, g in enumerate(groups):
        sv = g["values"]
        if not sv:
            continue
        cx = frame.x0 + (i + 0.5) * slot_w
        role = g["role"]
        parts.append(f'<g data-layer="dist-{i}">')
        med_y = frame.y(_percentile(sv, 0.5))
        parts.append(svg_line(cx - spread - 4.0, med_y, cx + spread + 4.0, med_y, "ln", role=role, sw=2.2))
        for j, v in enumerate(sv):
            # Deterministic symmetric jitter avoiding randomness
            offset = (((j * 37) % 19) / 18.0 - 0.5) * 2.0 * spread
            px, py = cx + offset, frame.y(v)
            cmap.add_marker_circle(px, py, 3.6)
            parts.append(svg_circle(px, py, 3.4, "dot", role=role, op=0.72))
            hits.append(hit_circle(px, py, f"{g['label']}\n{fmt_sig(v, 4)}", layer=f"dist-{i}", node=g["node"]))
        parts.append("</g>")
        lbl = fit_text(g["label"], max(28.0, slot_w - 8.0), font_px=11.0)
        lbox = cmap.text_box(cx, frame.y0 + 20.0, lbl)
        if cmap.collision_cost(lbox) < 2.0:
            cmap.add_reserved_box(*lbox, as_label=True)
            parts.append(svg_text(cx, frame.y0 + 20.0, lbl, "tk", "middle", role="dim"))
    parts.append(hit_group(hits))
    parts.append("</svg>")
    legend = [("dot", g["role"], g["label"], f"dist-{i}") for i, g in enumerate(groups) if g["values"]]
    return "".join(parts), render_legend(legend)


def render_distribution(data: Mapping[str, Any], width: int = 760, height: int = 300) -> tuple[str, str]:
    groups = _clean_groups(data)
    if not groups:
        return '<div class="empty">暂无可绘制的分布数据</div>', ""
    mode = str(data.get("mode") or "box").lower()
    xconf = axis_conf(data.get("x"))
    yconf = axis_conf(data.get("y"))
    w, h = max(320, int(width)), max(220, int(height))
    if mode == "hist":
        return _render_hist(groups, w, h, xconf, yconf)
    if mode == "ecdf":
        return _render_ecdf(groups, w, h, xconf, yconf)
    if mode == "strip":
        return _render_strip(groups, w, h, xconf, yconf)
    return _render_box(groups, w, h, xconf, yconf)


__all__ = ["render_distribution"]
