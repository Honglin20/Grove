"""Chart kit, part 2: the charts over an x axis and the lineage replay.

Each renderer takes the proposed `panels[].data` dict and a size, and returns SVG plus a legend. What they draw:
- progress: attempts at their own values, a running-best step line, bands, reference lines, marks and notes, an optional
  compressed tail under the y axis (a broken axis), and an optional replay cursor.
- pareto: candidates as rings, the front as filled dots, the staircase as the boundary of the plotted points.
- stems: one stem per row from a "from" value to a "to" value, with an optional band around "from".
- lineage: a tidy tree, x by generation and one band of rows per lane, node size by quality, replayed by order.
"""
from __future__ import annotations

import html
import json
import math

from chartkit import (PALETTE, T, card, circle, col, decimals, fmt, legend, line, nice_ticks, num, path, pick, rect,
                      render_deviation, render_grouped, render_ranked, render_slope, render_stats, render_table,
                      render_tradeoff, seg, width_of)
from chartkit import Plot

LANES = ("primary", "good", "amber", "lilac")
_uid = [0]


def step_d(points, xf, yf) -> str:
    out = f"M{xf(points[0][0]):.1f} {yf(points[0][1]):.1f}"
    for x, y in points[1:]:
        out += f" H{xf(x):.1f} V{yf(y):.1f}"
    return out


def line_d(points, xf, yf) -> str:
    return " ".join(("M" if i == 0 else "L") + f"{xf(x):.1f} {yf(y):.1f}" for i, (x, y) in enumerate(points))


def pill(x: float, y: float, text: str, role: str, width: float = 30) -> str:
    return (f'<rect x="{x - width / 2:.1f}" y="{y - 11:.1f}" width="{width:.1f}" height="22" rx="7" style="fill:{col(role)}"/>'
            + T(x, y + 4.5, text, "pill"))


def running_best(points, better):
    best, out = None, []
    for x, y in points:
        best = y if best is None or better(y, best) else best
        out.append((x, best))
    return out


# ---------------------------------------------------------------- progress

def titled(conf: dict, default: str) -> str:
    """An axis title carries its direction, unless the author wrote the direction into the title."""
    label = conf.get("label") or ""
    way = conf.get("direction")  # only a direction the author stated is written; none is assumed
    if way and "越好" not in label:
        label += "（越小越好）" if way == "min" else "（越大越好）"
    return label


def render_progress(d: dict, w: int, h: int) -> tuple[str, str]:
    series = [dict(s) for s in d["series"]]
    attempts = [tuple(a) for a in d.get("attempts") or []]
    xconf = {"label": d["x"]} if isinstance(d.get("x"), str) else dict(d.get("x") or {})  # an axis: a title, or a title with options
    yconf = {"label": d["y"]} if isinstance(d.get("y"), str) else dict(d.get("y") or {})
    bands, marks, stalls = [dict(b) for b in d.get("bands") or []], [dict(m) for m in d.get("marks") or []], [dict(s) for s in d.get("stalls") or []]
    pts = [(x, y) for s in series for x, y in s["points"]] + [(x, y) for x, y, *_ in attempts]
    pts = [(x, y) for x, y in pts if y is not None]
    if not pts and not xconf.get("range"):  # nothing scored yet: say so instead of failing
        return '<div class="empty">还没有可画的点。</div>', ""
    xdiv = 60.0 if xconf.get("unit") == "s" and pts and max(p[0] for p in pts) >= 120 else 1.0  # time arrives in seconds
    for s in series:  # everything on x passes through the same scale: points, attempts, bands, marks, stalls, the cursor
        s["points"] = [(x / xdiv, y) for x, y in s["points"]]
    attempts = [(a[0] / xdiv, *a[1:]) for a in attempts]
    pts = [(x / xdiv, y) for x, y in pts]
    for b in bands:
        b["from"], b["to"] = b["from"] / xdiv, b["to"] / xdiv
    for m_ in marks:
        m_["x"] = m_["x"] / xdiv
    for s_ in stalls:
        s_["from"], s_["to"] = s_["from"] / xdiv, s_["to"] / xdiv
    cursor = None if d.get("cursor") is None else d["cursor"] / xdiv
    xlabel = xconf.get("label") or ""
    if xconf.get("unit") == "s" and not any(word in xlabel for word in ("分钟", "秒", "小时", "min", "sec")):
        xlabel += "（分钟）" if xdiv == 60 else "（秒）"
    if xconf.get("range"):
        xr = [v / xdiv for v in xconf["range"]]
    else:
        lo, hi = min(p[0] for p in pts), max(p[0] for p in pts)
        xr = [lo, hi if hi > lo else lo + 1]
    tail = yconf.get("tail")
    tail = [tail[0], tail[1]] if tail else None
    values = [y for _, y in pts] + [r["value"] for r in d.get("refs", [])]
    main = [v for v in values if not tail or v <= tail[0]]
    pad = (max(main) - min(main)) * 0.08 or abs(max(main)) * 0.05 or 1
    yr = list(yconf.get("range") or [min(main) - pad, max(main) + pad])
    if "range" not in yconf and min(main) >= 0 > yr[0]:
        yr[0] = 0  # a padded low end never dips below zero for values that cannot be negative
    p = Plot(w, h, (58 if bands else 24, 76, 42, 62), tuple(xr), tuple(yr), tail=tail)
    dec = decimals(yr[0], yr[1])
    out = [p.open()]
    _uid[0] += 1
    if cursor is not None:
        out.append(f'<defs><linearGradient id="scan{_uid[0]}" x1="0" x2="1"><stop offset="0" style="stop-color:var(--accent);stop-opacity:0"/>'
                   f'<stop offset="1" style="stop-color:var(--accent);stop-opacity:var(--scan,.14)"/></linearGradient></defs>')
    for b in bands:  # a stretch of x with a name, e.g. a warm-up or a guidance round
        bx0, bx1, role = p.x(b["from"]), p.x(b["to"]), b.get("role", "dim")
        out.append(rect(bx0, p.y1 - 22, bx1 - bx0, p.y0 - p.y1 + 22, role, op=0.07))
        out.append(line(bx0, p.y1 - 22, bx0, p.y0, "ref", role, dash="2 4", sw=1.2, op=0.5))
        if b.get("label"):
            out.append(pill((bx0 + bx1) / 2, p.y1 - 23, b["label"], role, max(60, 12 * len(b["label"]) + 20)))
    out += [p.ygrid(nice_ticks(yr[0], yr[1], 5), dec), p.base()]
    if tail:  # the compressed stretch: dashed guides, its own labels
        for v in yconf.get("tail_ticks", [tail[1]]):
            out.append(line(p.x0, p.y(v), p.x1, p.y(v), "gl", dash="2 5"))
            named = next((r["label"] for r in d.get("refs", []) if abs(r["value"] - v) <= max(1e-9, abs(v) * 5e-4)), "")
            out.append(T(p.x0 - 10, p.y(v) + 4, fmt(v, dec) + (f" · {named}" if named else ""), "tk", "end"))
        out.append(p.break_marks())
    if xconf.get("kind") == "time":
        out.append(p.xticks(nice_ticks(xr[0], xr[1], 6), decimals(*xr) if xr[1] < 10 else 0))
    else:
        out.append(p.xticks(nice_ticks(xr[0], xr[1], min(10, max(1, int(xr[1] - xr[0]))), integer=True), 0))
    out.append(p.titles(y=titled(yconf, "max"), x=xlabel, lift=34 if bands else 0))
    for r in d.get("refs", []):  # a reference value: a dashed line across, named at its right end
        if tail and r["value"] > tail[0]:
            continue  # it lives in the compressed tail, where its own tick label names it
        ry, role = p.y(r["value"]), r.get("role", "dim-2")
        out.append(line(p.x0, ry, p.x1, ry, "ref", role, dash=r.get("dash", "6 4"), sw=1.4, op=0.75))
        out.append(T(p.x1 - 4, ry - 8, f"{r['label']} {num(r['value'])}", "ann", "end", role))
    for ax, ay, *_ in attempts:  # every attempt at its own value: a reader must not be shown a score it did not get
        if ay is None:
            out.append(T(p.x(ax), p.y0 - 6, "×", "val", "middle", "faint", size=12))
        else:
            out.append(circle(p.x(ax), p.y(ay), 3.4, "ringdot", stroke="dim-2", sw=1.6))
    end = None
    for i, s in enumerate(series):
        primary = s.get("role") == "primary"
        role = "primary" if primary else s.get("role") or PALETTE[i % len(PALETTE)]
        draw = line_d if s.get("draw") == "line" else step_d
        out.append(path(draw(s["points"], p.x, p.y), "ln glow" if primary else "ln", role, sw=3 if primary else 1.7,
                        op=None if primary else 0.85, dash=s.get("dash")))
        if primary:
            end = s["points"][-1]
    if end:
        out.append(circle(p.x(end[0]), p.y(end[1]), 5, "dot glow", "primary"))
        out.append(T(p.x1 + 10, p.y(end[1]) + 5, num(end[1]), "big", "start", "primary"))
    for m in marks:  # an event on the curve: a note, a guidance request, a new best; one outside the range is not drawn
        if not (yr[0] <= m["y"] <= yr[1] or tail and tail[0] < m["y"] <= tail[1]):
            continue
        mx, my, role = p.x(m["x"]), p.y(m["y"]), m.get("role", "amber")
        out.append(circle(mx, my, 4.5, "dot", role, stroke="surface", sw=1.4))
        if m.get("label"):
            up, off = m.get("up", True), m.get("offset", 24)
            ly = my - off if up else my + off
            out.append(line(mx, my + (-6 if up else 6), mx, ly + (9 if up else -9), "ref", role, sw=1, op=0.5))
            out.append(pill(mx, ly, m["label"], role, max(30, 9 * len(m["label"]) + 18)))
    for s in stalls:  # a bracket over a stretch without improvement
        y, up = p.y(s["at"]), s.get("up", True)
        a, b = p.x(s["from"]), p.x(s["to"])
        out.append(path(f"M{a:.1f},{y + (6 if up else -6):.1f} V{y:.1f} H{b:.1f} V{y + (6 if up else -6):.1f}", "ref", "dim-2", sw=1.4))
        out.append(T((a + b) / 2, y + (-10 if up else 18), s["label"], "note", "middle", "dim", rot=None))
    if cursor is not None:  # the replay head: everything left of it has happened
        cx = p.x(cursor)
        out.append(f'<rect x="{p.x0:.1f}" y="{p.y1:.1f}" width="{cx - p.x0:.1f}" height="{p.y0 - p.y1:.1f}" fill="url(#scan{_uid[0]})"/>')
        out.append(line(cx, p.y1, cx, p.y0, "ref", "accent", sw=1.2, op=0.7))
    out.append("</svg>")
    items = [("ring", "dim-2", d.get("attempts_label") or "每次尝试")] if attempts else []
    items += [("line", "primary" if s.get("role") == "primary" else s.get("role") or PALETTE[i % len(PALETTE)], s["name"])
              for i, s in enumerate(series)]
    items += [("dash", r.get("role", "dim-2"), r["label"]) for r in d.get("refs", [])]
    return "".join(out), legend(items)


# ---------------------------------------------------------------- pareto

def render_pareto(d: dict, w: int, h: int) -> tuple[str, str]:
    pts, base, cons = [dict(q) for q in d["points"]], d.get("baseline"), d.get("constraint")
    xconf = {"label": d["x"]} if isinstance(d.get("x"), str) else d.get("x") or {}  # an axis: a title, or a title with options
    yconf = {"label": d["y"]} if isinstance(d.get("y"), str) else d.get("y") or {}
    xs, ys = [q["x"] for q in pts], [q["y"] for q in pts]
    px_ = (max(xs) - min(xs)) * 0.16 or abs(min(xs)) * 0.05 or 1
    py_ = (max(ys) - min(ys)) * 0.14 or abs(min(ys)) * 0.05 or 1
    xr, yr = [min(xs) - px_, max(xs) + px_], [min(ys) - py_, max(ys) + py_]
    at_most = bool(cons) and cons.get("at_most", True)
    if cons and min(xs) - 2.5 * px_ <= cons["value"] <= max(xs) + 2.5 * px_:
        xr = [min(xr[0], cons["value"] - px_), max(xr[1], cons["value"] + px_)]
    xt, yt = nice_ticks(xr[0], xr[1], 5), nice_ticks(yr[0], yr[1], 5)
    p = Plot(w, h, (24, 26, 44, 64), (min(xr[0], xt[0]), max(xr[1], xt[-1])), (min(yr[0], yt[0]), max(yr[1], yt[-1])))
    dx, dy = decimals(p.xr[0], p.xr[1]), decimals(p.yr[0], p.yr[1])
    out = [p.open(), p.ygrid(yt, dy), p.xticks(xt, dx, grid=True), p.base(),
           p.titles(y=titled(yconf, "max"), x=titled(xconf, "min"))]
    bx = -1e9
    if cons and p.xr[0] <= cons["value"] <= p.xr[1]:
        bx = p.x(cons["value"])
        a, b = (bx, p.x1) if at_most else (p.x0, bx)
        out.append(rect(a, p.y1, b - a, p.y0 - p.y1, "bad", op=0.055))
        out.append(line(bx, p.y1, bx, p.y0, "ref", "bad", dash="6 4", sw=1.3, op=0.75))
        out.append(T(bx - 8 if at_most else bx + 8, p.y1 + 15, cons.get("label") or f"约束{'上限' if at_most else '下限'} {num(cons['value'])}",
                     "ann", "end" if at_most else "start", "bad"))
    sx = -1 if xconf.get("direction", "min") == "min" else 1  # +1 where a larger value is the better one
    sy = -1 if yconf.get("direction", "max") == "min" else 1
    recorded = any(q.get("front") for q in pts)  # the front the workflow recorded, over every metric it scored

    def beats(b: dict, a: dict) -> bool:  # b dominates a on these two axes
        return ((sx * b["x"] >= sx * a["x"] and sy * b["y"] >= sy * a["y"])
                and (sx * b["x"] > sx * a["x"] or sy * b["y"] > sy * a["y"]))

    nd = {id(q) for q in pts if not any(b is not q and beats(b, q) for b in pts)}  # the front of what is plotted
    edge = []  # the staircase is the boundary of the plotted points on these two axes
    for q in sorted(pts, key=lambda q: (-sx * q["x"], -sy * q["y"])):
        if id(q) in nd and (not edge or sy * q["y"] > sy * edge[-1]["y"]):
            edge.append(q)
    if len(edge) >= 2:
        out.append(path(step_d([(q["x"], q["y"]) for q in edge], p.x, p.y), "ln glow", "primary", sw=2.4))
    groups = []
    for q in pts:
        cx, cy = p.x(q["x"]), p.y(q["y"])
        if not recorded:  # plain points in named groups
            out.append(circle(cx, cy, 4.4, "ringdot", stroke=q.get("role") or "dim-2", sw=1.8))
        elif q.get("front") and id(q) in nd:
            out.append(circle(cx, cy, 4.6, "dot", "primary", stroke="surface", sw=1.3))
        elif q.get("front"):  # on the recorded front, dominated on these two axes: hollow, in the accent colour
            out.append(circle(cx, cy, 4.6, "ringdot", stroke="primary", sw=2))
        else:
            out.append(circle(cx, cy, 4, "ringdot", stroke="dim-2", sw=1.6))
        if groups and not q.get("front") and not groups[-1]["key"] and abs(groups[-1]["cy"] - cy) < 8 and abs(groups[-1]["cx"] - cx) < 8:
            groups[-1]["ids"].append(q.get("label") or q["id"])
        else:
            groups.append({"cx": cx, "cy": cy, "ids": [q.get("label") or q["id"]], "key": bool(q.get("front"))})
    floor = -1e9
    for g in sorted(groups, key=lambda g: g["cy"]):
        ly = max(g["cy"] + 4, floor + 13)
        near = [o["cx"] for o in groups if abs(o["cy"] - ly) < 9 and g["cx"] - 60 <= o["cx"] <= g["cx"] + 6]
        lx = (min(near) if near else g["cx"]) - 14
        if abs(ly - (g["cy"] + 4)) > 1 or (near and min(near) < g["cx"] - 1):
            out.append(line(g["cx"] - 5, g["cy"], lx + 3, ly - 3, "ref", "dim-2", sw=1, op=0.6))
        out.append(T(lx, ly, " ".join(g["ids"]), "lab", "end", "primary" if g["key"] else "dim"))
        floor = ly
    inside = True
    if base:
        inside = p.xr[0] <= base["x"] <= p.xr[1] and p.yr[0] <= base["y"] <= p.yr[1]
        name = base.get("label") or "基线"
        if inside:
            cx, cy = p.x(base["x"]), p.y(base["y"])
            out.append(circle(cx, cy, 8.5, "ring2", stroke="dim-2", sw=1.1) + circle(cx, cy, 4.6, "ringdot", stroke="dim-2", sw=1.6))
            out.append(T(cx + 13, cy + 4, f"{name} ({num(base['x'])}, {num(base['y'])})", "lab", "start", "dim"))
        else:  # not a point of this plot: a note in the corner, saying which way the baseline lies
            dx = -1 if base["x"] < p.xr[0] else 1 if base["x"] > p.xr[1] else 0
            dy = 1 if base["y"] < p.yr[0] else -1 if base["y"] > p.yr[1] else 0
            arrow = {(0, 1): "↓", (0, -1): "↑", (-1, 0): "←", (1, 0): "→", (-1, 1): "↙", (1, 1): "↘", (-1, -1): "↖", (1, -1): "↗"}[(dx, dy)]
            text = f"{name} ({num(base['x'])}, {num(base['y'])}) {arrow} 在图外"
            tw, tx, ty = width_of(text, 12, 6.9) + 46, p.x0 + 10, p.y0 - 38
            out.append(f'<rect x="{tx:.1f}" y="{ty:.1f}" width="{tw:.1f}" height="26" rx="13" style="fill:var(--surface);stroke:var(--line-2)"/>')
            out.append(circle(tx + 16, ty + 13, 6.5, "ring2", stroke="dim-2", sw=1.1) + circle(tx + 16, ty + 13, 3.2, "ringdot", stroke="dim-2", sw=1.4))
            out.append(T(tx + 30, ty + 17, text, "lab", "start", "dim"))
    out.append("</svg>")
    items = []
    if not recorded:  # Appendix D's scatter: one entry per named group
        seen = []
        for q in pts:
            if q.get("group") and q["group"] not in seen:
                seen.append(q["group"])
                items.append(("ring", q.get("role"), q["group"]))
    else:
        items = [("dot", "primary", "帕累托前沿")]
        if any(q.get("front") and id(q) not in nd for q in pts):
            items.append(("ring", "primary", "前沿成员，在这两个指标上被压住"))
        items.append(("ring", "dim-2", "其他候选"))
    if base:
        items.append(("ring2", "dim-2", (base.get("label") or "基线") + ("" if inside else "（在图外）")))
    if cons and bx > -1e8:
        items.append(("band", "bad", "超出约束"))
    return "".join(out), legend(items)


# ---------------------------------------------------------------- stems

def render_stems(d: dict, w: int, h: int) -> tuple[str, str]:
    rows, n = d["rows"], len(d["rows"])
    yconf = {"label": d["y"]} if isinstance(d.get("y"), str) else d.get("y") or {}
    vals = [v for r in rows for v in (r["from"], r["to"], *(r.get("band") or ())) if v is not None]
    pad = (max(vals) - min(vals)) * 0.08 or abs(max(vals)) * 0.05 or 1
    yr = [min(vals) - pad, max(vals) + pad]
    p = Plot(w, h, (30, 16, 42, 60), (0.5, n + 0.5), tuple(yr))  # stem i sits on the tick i + 1
    step = (p.x1 - p.x0) / n
    out = [p.open()]
    for z in d.get("zones", []):
        zx, zrole = p.x(z["to"] + 0.5), z.get("role", "lilac")
        out.append(rect(p.x0, p.y1, zx - p.x0, p.y0 - p.y1, zrole, op=0.06))
        out.append(line(zx, p.y1, zx, p.y0, "ref", zrole, dash="3 4", sw=1.2, op=0.5))
        if z.get("label"):
            out.append(T(p.x0 + 10, p.y0 - 12, z["label"], "lab", "start"))
    out += [p.ygrid(nice_ticks(yr[0], yr[1], 5), decimals(*yr)), p.base(),
            p.titles(y=titled(yconf, "max"), x=d.get("x", {}).get("label"))]
    named = all(r.get("x") is not None for r in rows)  # a row may name its own tick
    every = max(1, -(-n // 10))
    out += [T(p.x(i + 1), p.y0 + 20, str(r.get("x")) if named else str(i + 1), "tk") for i, r in enumerate(rows) if n <= 10 or (i + 1) % every == 0]
    better = (lambda a, b: a < b) if yconf.get("direction") == "min" else (lambda a, b: a > b)
    best = running_best([(i + 1, r["to"]) for i, r in enumerate(rows)], better)
    best_d = f"M{p.x0 + 0.5 * step:.1f} {p.y(best[0][1]):.1f}"
    for i in range(1, n):
        best_d += f" H{p.x0 + (i + 0.5) * step:.1f} V{p.y(best[i][1]):.1f}"
    out.append(path(best_d + f" H{p.x0 + (n + 0.5) * step:.1f}", "ln", "violet", sw=2.4, dash="7 5"))
    for i, r in enumerate(rows):
        x, kind = p.x0 + (i + 0.5) * step, r.get("kind", "plain")
        if r.get("band"):
            out.append(rect(x - step * 0.34, p.y(r["band"][1]), step * 0.68, p.y(r["band"][0]) - p.y(r["band"][1]), "dim-2", op=0.1, rx=2))
        if r["from"] is None:  # a root is a ring in its lineage's colour; a parent that was never scored leaves only the dot
            if kind == "root":
                out.append(circle(x, p.y(r["to"]), 5.5, "ringdot", stroke=r.get("role", "blue"), sw=2.4))
            else:
                out.append(circle(x, p.y(r["to"]), 4.4, "dot", r.get("role") or "dim-2"))
            continue
        role = {"good": "good", "bad": "bad"}.get(kind, r.get("role") or "dim-2")
        out.append(line(x, p.y(r["from"]), x, p.y(r["to"]), "ln", role, sw=3 if kind in ("good", "bad") else 2))
        out.append(line(x - 5, p.y(r["from"]), x + 5, p.y(r["from"]), "ln", role, sw=1.6, op=0.9))
        out.append(circle(x, p.y(r["to"]), 5 if kind in ("good", "bad") else 3.4, "dot", role))
        if r.get("label"):
            up, off = r.get("up", True), r.get("offset", 24)
            ly = (min(p.y(r["from"]), p.y(r["to"])) - off) if up else (max(p.y(r["from"]), p.y(r["to"])) + off)
            out.append(line(x, p.y(r["to"]) + (-6 if up else 6), x, ly + (9 if up else -9), "ref", role, sw=1, op=0.5))
            out.append(pill(x, ly, r["label"], role, max(30, 9 * len(r["label"]) + 18)))
    out.append("</svg>")
    kinds = {r.get("kind", "plain") for r in rows}  # the legend lists what this chart draws, nothing else
    items = [("band", z.get("role", "lilac"), z["label"]) for z in d.get("zones") or [] if z.get("label")]
    items += [("band", "dim-2", d.get("band_label") or "父代的容带")] if any(r.get("band") for r in rows) else []
    items += [("line", "dim-2", d.get("stem_label") or "父代 → 子代")] if "plain" in kinds else []
    items += [("line", "good", d.get("good_label") or "变好")] if "good" in kinds else []
    items += [("line", "bad", d.get("bad_label") or "变差")] if "bad" in kinds else []
    items += [("dash", "violet", "历史最优")]
    items += [("ring", "dim-2", d.get("root_label") or "初始方向（环的颜色 = 所属谱系）")] if any(r.get("kind") == "root" for r in rows) else []
    return "".join(out), legend(items)


# ---------------------------------------------------------------- lineage replay

def capsule(title: str, rows: list[tuple[str, str]], phase: str | None = None, head: str = "上下文") -> str:
    body = "".join(f'<div class="cap-row"><span>{esc_(k)}</span><b>{esc_(v)}</b></div>' for k, v in rows)
    return (f'<div class="cap"><div class="cap-h">{esc_(head)}</div><div class="cap-t">{esc_(title)}</div>{body}'
            + (f'<div class="cap-phase">{esc_(phase)}</div>' if phase else "") + "</div>")


def event_card(kind: str, title: str, body: str, role: str) -> str:
    return (f'<div class="evc" style="--k:{col(role)}"><div class="evc-k">{esc_(kind)}</div><div class="evc-t">{esc_(title)}</div>'
            f'<div class="evc-b">{esc_(body)}</div></div>')


def replay_bar(cursor: float, total: float, items: list[tuple[str, str, str]]) -> str:
    share = 0 if not total else max(0, min(1, cursor / total)) * 100
    return (f'<div class="rp"><div class="rp-btns"><i>‹</i><i class="play">▶</i><i>›</i></div>'
            f'<div class="rp-track"><i class="rp-fill" style="width:{share:.0f}%"></i><i class="rp-knob" style="left:{share:.0f}%"></i></div></div>'
            + '<div class="rp-legend">' + "".join(f'<span><i style="--c:{col(role)};background:{col(role)}"></i>{esc_(text)}</span>' for _, role, text in items)
            + "</div>")


def esc_(value: object) -> str:
    return html.escape(str(value), quote=True)


def render_lineage(d: dict, w: int, h: int) -> tuple[str, str]:
    nodes = [dict(n) for n in d["nodes"]]
    for i, n in enumerate(nodes):
        n["order"] = n.get("order", i)  # the replay runs in this order: the list's order when nothing is said
    by = {n["id"]: n for n in nodes}
    lanes = d["lanes"]
    tone = {lane["id"]: lane.get("role") or LANES[i % len(LANES)] for i, lane in enumerate(lanes)}
    order = {lane["id"]: i for i, lane in enumerate(lanes)}
    kids: dict[str, list] = {}
    for n in nodes:
        if n.get("parent"):
            kids.setdefault(n["parent"], []).append(n)
    for group in kids.values():
        group.sort(key=lambda n: n.get("order", 0))
    slots, gap = 0.0, 0.9  # y is counted in leaf slots; lanes are separated by a wider gap

    def place(n: dict, lane) -> None:
        nonlocal slots
        inside = [c for c in kids.get(n["id"], []) if c.get("lane") == lane]
        if not inside:
            n["_ly"] = slots
            slots += 1
            return
        for child in inside:
            place(child, lane)
        n["_ly"] = (inside[0]["_ly"] + inside[-1]["_ly"]) / 2

    for lane in lanes:  # every node of a lane, starting from the ones whose parent lies outside it
        for n in [q for q in nodes if q.get("lane") == lane["id"] and by.get(q.get("parent") or "", {}).get("lane") != lane["id"]]:
            place(n, lane["id"])
        slots += gap
    for n in sorted((q for q in nodes if "_ly" not in q), key=lambda q: -q.get("gen", 0)):  # parents between lanes, deepest first
        children = [c for c in kids.get(n["id"]) or [] if "_ly" in c]
        n["_ly"] = sum(c["_ly"] for c in children) / max(1, len(children))
    top, bottom = 28, h - 34
    unit = (bottom - top) / max(1.0, slots - gap - 1)
    maxg = max(n.get("gen", 0) for n in nodes)
    x0, xs = 40, (w - 84) / max(1, maxg)
    for n in nodes:
        n["_x"], n["_y"] = x0 + n.get("gen", 0) * xs, (top + bottom) / 2 if slots - gap - 1 <= 0 else top + n["_ly"] * unit
        n["_r"] = 3.8 + (min(1.0, max(0.0, n["quality"])) if n.get("quality") is not None else 0.6) * 4.6  # quality runs 0..1, 1 = the best
        n["_c"] = tone.get(n.get("lane"), "dim-2")
    cursor = d.get("cursor")
    out = [f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {w} {h}" role="img">']
    for g in range(maxg + 1):  # generation guides
        gx = x0 + g * xs
        out.append(line(gx, top - 20, gx, bottom + 10, "gl"))
        out.append(T(gx, bottom + 24, f"G{g}", "mini"))
    focus = d.get("focus")  # whose references are drawn: one node, the head of the replay unless the page says otherwise
    reached = [q for q in nodes if q.get("insp") and (cursor is None or q.get("order", 0) <= cursor)]
    if focus is None and reached:
        focus = max(reached, key=lambda q: q.get("order", 0))["id"]
    for n in nodes:  # inspiration beams first: dashed, thin, behind the tree, and only for the focus node
        if n.get("insp") and n["id"] == focus:
            for source in n["insp"]:
                a = by.get(source)
                if a:
                    mx, my = (a["_x"] + n["_x"]) / 2 + 24, (a["_y"] + n["_y"]) / 2 - 26
                    out.append(path(f"M{a['_x']:.1f},{a['_y']:.1f} Q{mx:.1f},{my:.1f} {n['_x']:.1f},{n['_y']:.1f}", "ref", "dim-2", dash="2 5", sw=1, op=0.7))
    for n in nodes:
        parent = by.get(n.get("parent") or "")
        if parent:
            mx = (parent["_x"] + n["_x"]) / 2
            ahead = cursor is not None and n.get("order", 0) > cursor
            out.append(path(f"M{parent['_x']:.1f},{parent['_y']:.1f} C{mx:.1f},{parent['_y']:.1f} {mx:.1f},{n['_y']:.1f} {n['_x']:.1f},{n['_y']:.1f}",
                            "ref" if ahead else "ln", "faint" if ahead else n["_c"], sw=1.2 if ahead else 1.6, op=0.6 if ahead else 0.55,
                            dash="3 5" if ahead else None))
    show = [n for n in nodes if cursor is None or n.get("order", 0) <= cursor]
    best = d.get("best")
    for n in show:
        r, c = n["_r"], n["_c"]
        flying = n.get("state") in ("experimenting", "implementing", "sealed", "proposed")
        out.append(f'<g transform="translate({n["_x"]:.1f},{n["_y"]:.1f})">')
        if n["id"] == best:
            out.append(circle(0, 0, r + 10, "dot", c, op=0.35))
        root = not n.get("parent") or by.get(n["parent"], {}).get("lane") != n.get("lane")  # a parent missing from the nodes is no crash
        if root:
            out.append(circle(0, 0, r + 5, "ring2", stroke="dim-2", sw=1.2, op=0.8))
        out.append(circle(0, 0, r, "ring2", stroke=c, sw=3 if root else 2, extra=' stroke-dasharray="3 3"' if flying else ""))
        if not flying:
            q = n.get("quality") if n.get("quality") is not None else 0.4
            out.append(circle(0, 0, r * 0.45, "dot", c, op=0.35 + q * 0.65))
        for badge in n.get("badges") or []:
            if badge == "note":
                out.append(circle(r * 0.8, -r * 0.8, 3.6, "dot", "amber", stroke="surface", sw=1.5))
            elif badge == "guidance":
                out.append(f'<rect x="{-r * 0.9 - 3.5:.1f}" y="{-r * 0.9 - 3.5:.1f}" width="7" height="7" style="fill:{col("lilac")}" transform="rotate(45 {-r * 0.9:.1f} {-r * 0.9:.1f})"/>')
        if n["id"] == best:
            out.append(T(0, -r - 9, "★", "val", role="amber", size=14))
        if d.get("labels", True):  # above the node: edges enter and leave at its middle
            name = n.get("label") or n["id"]
            out.append(T(r + 9, 4, name, "mini", "start", "ink3") if n["id"] == best else T(0, -r - 6, name, "mini", "middle", "dim"))
        out.append("</g>")
    if cursor is not None:  # what has not happened yet: the shape only
        for n in nodes:
            if n.get("order", 0) > cursor:
                out.append(f'<g class="ghost" transform="translate({n["_x"]:.1f},{n["_y"]:.1f})">' + circle(0, 0, n["_r"], "ring2", stroke="faint", sw=2, extra=' stroke-dasharray="2 3"') + "</g>")
    out.append("</svg>")
    items = [("dot", tone[l["id"]], l["label"]) for l in lanes]  # the legend lists what this chart draws, nothing else
    badges = {b for n in nodes for b in n.get("badges") or []}
    if best in by:
        items.append(("dot", "amber", "当前最优 ★"))
    if "note" in badges:
        items.append(("dot", "amber", "Note"))
    if "guidance" in badges:
        items.append(("diam", "lilac", "元指导"))
    if any(n.get("quality") is not None for n in nodes):
        items.append(("size", "dim-2", "圆越大 = 越优"))
    return "".join(out), legend(items)


def markdown(d: dict) -> str:
    """Appendix D's `{text}`: headings, bullet lines, fenced code and paragraphs. Text is escaped; nothing else is interpreted."""
    out, para, code, fenced = [], [], [], False

    def flush() -> None:
        if para:
            out.append("<p>" + "<br>".join(esc_(x) for x in para) + "</p>")
            para.clear()

    for raw in str(d.get("text") or "").splitlines():
        line = raw.strip()
        if line.startswith("```"):
            flush()
            if fenced and code:
                out.append("<pre>" + esc_("\n".join(code)) + "</pre>")
                code = []
            fenced = not fenced
        elif fenced:
            code.append(raw)
        elif not line:
            flush()
        elif line.startswith(("# ", "## ", "### ")):
            flush()
            out.append(f"<h4>{esc_(line.lstrip('# '))}</h4>")
        else:
            para.append(line)
    flush()
    if code:
        out.append("<pre>" + esc_("\n".join(code)) + "</pre>")
    return '<div class="md">' + "".join(out) + "</div>"


# ---------------------------------------------------------------- the panel envelope

DEFAULT_H = {"progress": 300, "scatter": 350, "bars": 320, "grouped": 330, "tradeoff": 300, "deviation": 300, "slope": 420,
             "stems": 330, "lineage": 430}
SIMPLE = {"bars": render_ranked, "grouped": render_grouped, "tradeoff": render_tradeoff, "deviation": render_deviation,
          "slope": render_slope, "progress": render_progress, "scatter": render_pareto, "stems": render_stems}
ALIASES = {"pareto": "scatter", "ranked": "bars", "line": "progress"}  # draft names, and Appendix D's `line` drawn as a line


def controls(tools) -> str:
    """Panel controls as data, so a workflow never sends markup:
    [{kind: "segment", options, on} | {kind: "select", options, on, knee?, readout?: [[label, value], ...]}]."""
    if not tools:
        return ""
    if isinstance(tools, str):  # ready-made markup, kept for the style sheet page
        return tools
    out = []
    for tool in tools:
        if tool.get("kind") == "select":
            out.append(pick(tool["options"], tool.get("on", 0), knee=tool.get("knee")))
            if tool.get("readout"):
                out.append('<span class="readout">' + " · ".join(f'{esc_(a)} <b>{esc_(b)}</b>' for a, b in tool["readout"]) + "</span>")
        else:
            out.append(seg(tool["options"], tool.get("on", 0)))
    return "".join(out)


def side_block(side) -> str:
    """What the inspector shows for the replay head, as data: {capsule: {head, title, rows: [[k, v]], phase}, events: [...]}."""
    if not side:
        return ""
    if isinstance(side, str):
        return side
    cap = side.get("capsule") or {}
    out = [capsule(cap.get("title", ""), [tuple(row) for row in cap.get("rows") or []], cap.get("phase"), cap.get("head", "上下文"))] if cap else []
    return "".join(out + [event_card(e.get("kind", ""), e.get("title", ""), e.get("body", ""), e.get("role", "primary"))
                          for e in side.get("events") or []])


def render_panel(p: dict, w: int) -> str:
    """A panel as `Strategy.view()` would push it: {id, title, type, overline, span, height, tools, caption, data}."""
    kind, d = ALIASES.get(p["type"], p["type"]), p["data"]
    if p["type"] == "line":  # Appendix D's `line`: every series is a plain line, nothing is read as the objective's step
        for s in d.get("series") or []:
            s.setdefault("draw", "line")
    if kind == "scatter" and "points" not in d and d.get("series"):  # Appendix D's `scatter`: named groups of points, no front claimed
        d = dict(d, points=[{"group": s["name"], "role": s.get("role") or PALETTE[j % len(PALETTE)], "x": x, "y": y}
                            for j, s in enumerate(d["series"]) for x, y in s["points"]])
    if kind == "markdown":
        return card(p, markdown(d), foot=p.get("caption") or "", tools=controls(p.get("tools")))
    if kind not in SIMPLE and kind not in ("stats", "table", "lineage"):  # §17: a type this dashboard does not know is shown as it is
        return card(p, f'<pre class="json">{esc_(json.dumps(d, ensure_ascii=False, indent=1))}</pre>', foot=p.get("caption") or "")
    if kind == "stats":
        return render_stats(d, p.get("span", 1))
    if kind == "table":
        return card(p, render_table(d), tools=controls(p.get("tools")), foot=p.get("caption") or "")
    if kind == "lineage":  # chart on the left, the capsule and the event cards of the replay head on the right
        svg, lg = render_lineage(d, int(w * 0.68), p.get("height") or DEFAULT_H[kind])
        head = d.get("head") or {}
        top = (f'<div class="rp-head"><div class="rp-title">{esc_(head.get("title") or "")}</div><div class="rp-stats">'
               + "".join(f'<span>{esc_(k)} <b class="{"acc" if flag else ""}">{esc_(v)}</b></span>' for k, v, flag in head.get("stats", [])) + "</div></div>")
        body = (f'<div class="lin"><div class="lin-main">{top}<div class="gplot">{svg}</div>'
                + replay_bar(d.get("cursor") or 0, len(d["nodes"]), [])
                + "</div>" + '<div class="side">' + side_block(d.get("side")) + "</div></div>")
        return card(p, body, lg, foot=p.get("caption") or "", tools=controls(p.get("tools")))
    svg, lg = SIMPLE[kind](d, w, p.get("height") or DEFAULT_H[kind] + (70 if p.get("span", 1) > 1 and kind != "progress" else 0))
    return card(p, f'<div class="gplot">{svg}</div>', lg, foot=p.get("caption") or "", tools=controls(p.get("tools")))

