"""Chart kit, part 1: the design tokens and the simpler panel renderers.

The tokens and the drawing rules were read off evotrias.github.io (its stylesheet and the hand-written SVG chart scripts,
captured 2026-12-09). Nothing of that site's code is used here: this file re-states the look as CSS variables and redraws
the charts from data. A renderer takes a plain dict (the proposed `panels[].data`) and returns SVG; it never writes a colour
or a font itself, only token names, so light and dark come from the variables alone.

Part 2 (chartkit_series.py) has the time-based charts: progress, pareto, stems, lineage.
"""
from __future__ import annotations

import base64
import html
import math
from pathlib import Path

FONTS = Path(__file__).resolve().parent / "fonts"  # Inter, JetBrains Mono, Space Grotesk (SIL OFL 1.1), optional

# role -> CSS variable
ROLE = {"primary": "accent", "neutral": "s1", "violet": "s2", "blue": "s3", "amber": "s4", "coral": "s5", "good": "good",
        "bad": "bad", "indigo": "indigo", "lilac": "lilac", "teal": "teal", "dim": "dim-2", "faint": "faint",
        "ink": "ink", "ink2": "ink-2", "ink3": "ink-3"}
from chartkit_css import RULES, TOKENS  # noqa: E402

PALETTE = ("neutral", "violet", "blue", "amber", "coral")  # comparison series, in order; the primary series is "accent"


def esc(value: object) -> str:
    return html.escape(str(value), quote=True)


RAW = {"surface", "surface-2", "track", "line", "line-2", "on-accent", "bg"}  # token names a renderer may ask for directly


def col(role: str | None) -> str:
    role = role or "ink"
    return f"var(--{ROLE.get(role) or (role if role in RAW else 'dim-2')})"  # a name that is no role draws in grey, never invisible


def T(x: float, y: float, s: object, cls: str = "tk", anchor: str = "middle", role: str | None = None,
      weight: int | None = None, size: float | None = None, rot: float | None = None) -> str:
    style = []
    if role:
        style.append(f"fill:{col(role)}")
    if weight:
        style.append(f"font-weight:{weight}")
    if size:
        style.append(f"font-size:{size}px")
    extra = f' style="{";".join(style)}"' if style else ""
    if rot is not None:
        extra += f' transform="rotate({rot:.1f} {x:.1f} {y:.1f})"'
    return f'<text x="{x:.1f}" y="{y:.1f}" text-anchor="{anchor}" class="{cls}"{extra}>{esc(s)}</text>'


def line(x1: float, y1: float, x2: float, y2: float, cls: str = "gl", role: str | None = None, dash: str | None = None,
         sw: float | None = None, op: float | None = None) -> str:
    style = [f"stroke:{col(role)}"] if role else []
    if dash:
        style.append(f"stroke-dasharray:{dash}")
    if sw:
        style.append(f"stroke-width:{sw}")
    if op is not None:
        style.append(f"stroke-opacity:{op}")
    st = f' style="{";".join(style)}"' if style else ""
    return f'<line x1="{x1:.1f}" y1="{y1:.1f}" x2="{x2:.1f}" y2="{y2:.1f}" class="{cls}"{st}/>'


def rect(x: float, y: float, w: float, h: float, role: str | None = None, op: float | None = None, rx: float = 0,
         cls: str = "", extra: str = "") -> str:
    style = [f"fill:{col(role)}"] if role else []
    if op is not None:
        style.append(f"fill-opacity:{op}")
    st = f' style="{";".join(style)}"' if style else ""
    return f'<rect x="{x:.1f}" y="{y:.1f}" width="{max(0.0, w):.1f}" height="{max(0.0, h):.1f}" rx="{rx}" class="{cls}"{st}{extra}/>'


def circle(cx: float, cy: float, r: float, cls: str = "dot", role: str | None = None, stroke: str | None = None,
           sw: float | None = None, op: float | None = None, extra: str = "") -> str:
    style = [f"fill:{col(role)}"] if role else []
    if stroke:
        style.append(f"stroke:{col(stroke)}")
    if sw:
        style.append(f"stroke-width:{sw}")
    if op is not None:
        style.append(f"{'fill' if not stroke else 'stroke'}-opacity:{op}")
    st = f' style="{";".join(style)}"' if style else ""
    return f'<circle cx="{cx:.1f}" cy="{cy:.1f}" r="{r:.1f}" class="{cls}"{st}{extra}/>'


def path(d: str, cls: str = "ln", role: str | None = None, sw: float | None = None, op: float | None = None,
         dash: str | None = None, fill: str | None = None, extra: str = "") -> str:
    style = []
    if fill:
        style.append(f"fill:{col(fill)}")
    else:
        style.append("fill:none")
    if role:
        style.append(f"stroke:{col(role)}")
    if sw:
        style.append(f"stroke-width:{sw}")
    if op is not None:
        style.append("stroke-opacity:%s" % op if not fill else "fill-opacity:%s" % op)
    if dash:
        style.append(f"stroke-dasharray:{dash}")
    return f'<path d="{d}" class="{cls}" style="{";".join(style)}"{extra}/>'


def nice_ticks(low: float, high: float, count: int = 5, integer: bool = False) -> list[float]:
    span, out = high - low, []
    if span <= 0:
        return [low]
    base = 10.0 ** math.floor(math.log10(span / count))
    step = next((m * base for m in (1, 2, 2.5, 5, 10) if span / (m * base) <= count), base * 10)
    if integer:
        step = max(1, round(step))
    value = math.ceil(low / step - 1e-9) * step
    while value <= high + step * 1e-6:
        out.append(round(value, 10))
        value += step
    return out


def decimals(low: float, high: float) -> int:
    """One number of decimals for a whole axis, the site's rule: 3 below a span of 0.1, 2 below 2, else 0."""
    span = high - low
    return 3 if span < 0.1 else 2 if span < 2 else 0


def fmt(value: float, dec: int | None = None, plus: bool = False) -> str:
    if dec is None:
        dec = decimals(value, value) if value else 0
    text = f"{value:.{dec}f}"
    if plus and value > 0:
        text = "+" + text
    return text.replace("-", "−")


def num(value: float | None, sig: int = 4) -> str:
    """A single number outside an axis: at most four significant digits, no trailing zeros."""
    if not isinstance(value, (int, float)) or not math.isfinite(value):
        return "—"
    if value == 0:
        return "0"
    dec = max(0, min(8, sig - 1 - math.floor(math.log10(abs(value)))))
    return f"{value:.{dec}f}".rstrip("0").rstrip(".")


def width_of(text: str, cjk: float, latin: float) -> float:
    return sum(cjk if ord(ch) > 0x2E7F else latin for ch in text)


class Plot:
    """Plot area of one chart. `tail` adds a compressed stretch under the main range (the site's broken axis):
    values above `tail[0]` land in it, and a double slash marks the break."""

    def __init__(self, w: int, h: int, m: tuple[int, int, int, int], xr: tuple[float, float], yr: tuple[float, float],
                 tail: tuple[float, float] | None = None, tail_px: float = 40) -> None:
        self.w, self.h = w, h
        self.t, self.r, self.b, self.l = m
        self.x0, self.x1, self.y0, self.y1 = self.l, w - self.r, h - self.b, self.t
        self.xr, self.yr, self.tail = list(xr), list(yr), tail
        self.yb = self.y0 - (tail_px if tail else 0) - (8 if tail else 0)  # bottom of the main range
        self.broken = y = self.y0 - tail_px if tail else None

    def x(self, v: float) -> float:
        return self.x0 + (v - self.xr[0]) / (self.xr[1] - self.xr[0]) * (self.x1 - self.x0)

    def y(self, v: float) -> float:
        lo, hi = self.yr
        if self.tail and v > self.tail[0]:
            share = min(1.0, (v - self.tail[0]) / (self.tail[1] - self.tail[0]))
            return self.broken + share * (self.y0 - self.broken)
        return self.yb - (v - lo) / (hi - lo) * (self.yb - self.y1)

    def open(self) -> str:
        return f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {self.w} {self.h}" role="img">'

    def ygrid(self, ticks: list[float], dec: int, dashed_from: float | None = None) -> str:
        out = []
        for v in ticks:
            y = self.y(v)
            dashed = dashed_from is not None and v >= dashed_from
            out.append(line(self.x0, y, self.x1, y, "gl", dash="2 5" if dashed else None))
            out.append(T(self.x0 - 10, y + 4, fmt(v, dec), "tk", "end"))
        return "".join(out)

    def xticks(self, ticks: list[float], dec: int = 0, grid: bool = False, y: float | None = None) -> str:
        out = []
        for v in ticks:
            x = self.x(v)
            if grid:
                out.append(line(x, self.y1, x, self.y0, "gv"))
            out.append(T(x, self.y0 + 20 if y is None else y, fmt(v, dec), "tk"))
        return "".join(out)

    def base(self) -> str:
        return line(self.x0, self.y0, self.x1, self.y0, "base")

    def titles(self, y: str | None = None, x: str | None = None, lift: float = 0) -> str:
        out = []
        if y:
            out.append(T(self.x0 - 8, self.y1 - 12 - lift, y, "lab", "start"))
        if x:
            out.append(T(self.x1, self.y0 + 36, x, "lab", "end"))
        return "".join(out)

    def break_marks(self) -> str:
        if not self.broken:
            return ""
        y = self.broken + 4
        return path(f"M{self.x0 - 9:.1f},{y:.1f} l17 -6 M{self.x0 - 9:.1f},{y + 6:.1f} l17 -6", "brk", "dim-2", sw=1.4)


# ---------------------------------------------------------------- page pieces

def legend(items: list[tuple[str, str, str]]) -> str:
    """items: (kind, role, label); kind is line | dash | dot | ring | square | band."""
    return '<div class="glegend">' + "".join(
        f'<span class="{"primary" if role == "primary" else ""}"><i class="{kind}" style="--c:{col(role)}"></i>{esc(label)}</span>'
        for kind, role, label in items) + "</div>"


def card(p: dict, body: str, lg: str = "", foot: str = "", tools: str = "", extra: str = "") -> str:
    span = p.get("span", 1)
    over = p.get("overline") or p.get("source") or ""
    return (f'<section class="gcard" style="--span:{span}"><header class="gh"><div class="ght"><div class="ov">{esc(over)}</div>'
            f'<h3>{esc(p.get("title") or "")}</h3></div><div class="gtools">{tools}</div></header>{body}{lg}{extra}'
            + (f'<p class="gfoot">{foot}</p>' if foot else "") + "</section>")


def seg(items: list[str], on: int = 0) -> str:
    return '<span class="seg">' + "".join(f'<span class="{"on" if i == on else ""}">{esc(item)}</span>' for i, item in enumerate(items)) + "</span>"


def pick(items: list[str], on: int, knee: int | None = None) -> str:
    return '<span class="pick">' + "".join(
        f'<span class="{"on" if i == on else "knee" if i == knee else ""}">{esc(item)}</span>' for i, item in enumerate(items)) + "</span>"


# ---------------------------------------------------------------- stats

def render_stats(d: dict, span: int = 1) -> str:
    out = []
    for item in d["items"]:
        cmp_ = item.get("compare")
        text = f'{item.get("prefix") or ""}{item["value"]}'
        em = sum(0.62 if ch.isdigit() else 0.30 if ch in ".,: " else 0.58 for ch in text) + 0.27 * len(item.get("unit") or "")
        out.append(f'<div class="ctr"><div class="ctr-v" style="--em:{em:.2f}">{esc(text)}'
                   + (f'<small>{esc(item["unit"])}</small>' if item.get("unit") else "")
                   + f'</div><div class="ctr-l">{esc(item.get("caption") or "")}'
                   + (f'<span class="dim mono">{esc(cmp_)}</span>' if cmp_ else "") + "</div></div>")
    return f'<div class="counters" style="--n:{len(out)};grid-column:span {span}">{"".join(out)}</div>'


# ---------------------------------------------------------------- table

def render_table(d: dict) -> str:
    cols, rows = d["columns"], d["rows"]
    hi = d.get("highlight")
    delta = d.get("delta")
    way = d.get("direction") or ("min" if d.get("lower_is_better") else "max")  # of the column that carries the arrow

    def cell(index: int, value: object) -> str:
        cls = ("r" if index and (isinstance(value, (int, float)) or index == delta) else "") + (" ours" if index == hi else "")
        if value is None:
            return f'<td class="{cls} dim">—</td>'  # no value yet: a dash, never the word None
        if index == delta and isinstance(value, str):
            cls += " up" if value.startswith("+") else " down" if value.startswith(("−", "-")) else " even"
        return f'<td class="{cls}">{esc(value)}</td>'

    head = "".join(f'<th class="{"ours" if i == hi else ""}">{esc(c)}{" ↓" if i == d.get("direction_col") and way == "min" else " ↑" if i == d.get("direction_col") else ""}</th>' for i, c in enumerate(cols))
    sections = {int(s["at"]): s["label"] for s in d.get("sections") or []}
    body = []
    for r, row in enumerate(rows):  # rows stay arrays of cells; a section title is inserted from `sections`
        if r in sections:
            body.append(f'<tr class="grp"><td colspan="{len(cols)}"><span>{esc(sections[r])}</span></td></tr>')
        cells = []  # cells stay scalars (the ledger's validator insists); the first two rows of the sort column get their badge here
        for i, value in enumerate(row):
            if i == hi and r in (0, 1) and d.get("badges", True) and isinstance(value, str):
                cells.append(f'<td class="r ours"><span class="v {"first" if r == 0 else "second"}">{esc(value)}</span></td>')
            else:
                cells.append(cell(i, value))
        body.append("<tr>" + "".join(cells) + "</tr>")
    foot = d.get("footnote")
    return (f'<div class="twrap"><table class="gt"><thead><tr>{head}</tr></thead><tbody>{"".join(body)}</tbody></table></div>'
            + (f'<p class="gfoot">{foot}</p>' if foot else ""))


# ---------------------------------------------------------------- ranked bars

def render_ranked(d: dict, w: int, h: int) -> tuple[str, str]:
    rows = [r for r in d["rows"] if isinstance(r.get("value"), (int, float)) and math.isfinite(r["value"])]
    if not rows:
        return '<div class="empty">没有可画的数值。</div>', ""
    if d.get("sort", True):  # the best row first: the smallest value where lower is better
        rows.sort(key=lambda r: r["value"] if d.get("direction") == "min" else -r["value"])
    top = max(r["value"] for r in rows)
    hi = (d.get("domain") or [None, None])[1] or (top * 1.1 if top > 0 else 1)  # bars start at zero, so a length is read as a value
    ticks = nice_ticks(0, hi, 5)
    hi = max(hi, ticks[-1])
    dec = decimals(0, hi)
    compact = d.get("compact", False)
    m = (14, 84, 48, 118) if not compact else (10, 90, 30, 130)
    p = Plot(w, h, m, (0, hi), (0, 1))
    out = [p.open()]
    out.append(f'<defs><linearGradient id="gbar" x1="0" x2="1"><stop offset="0" style="stop-color:var(--bar-a)"/>'
               f'<stop offset="0.55" style="stop-color:var(--bar-b)"/><stop offset="1" style="stop-color:var(--bar-c)"/></linearGradient></defs>')
    bh = (p.y0 - p.y1) / len(rows)
    for v in ticks:
        out.append(line(p.x(v), p.y1, p.x(v), p.y0, "gv"))
        out.append(T(p.x(v), p.y0 + 20, fmt(v, dec), "tk"))
    for i, r in enumerate(rows):
        none_marked = not any(q.get("role") == "primary" or q.get("primary") for q in rows)
        primary = r.get("role") == "primary" or r.get("primary") or (i == 0 and none_marked and d.get("highlight", "first") == "first")
        role = "primary" if primary else r.get("role") or (PALETTE[i % len(PALETTE)] if d.get("cycle") else "neutral")
        y = p.y1 + i * bh + bh * 0.2
        bh_bar = bh * 0.6 if not compact else min(10, bh * 0.3)
        out.append(rect(p.x0, y, p.x(hi) - p.x0, bh_bar, "track", rx=bh_bar / 2, cls="bar"))
        end = min(p.x(r["value"]), p.x1 - 2)  # a value past an author-set domain stops at the edge, and its label says so
        beyond = r["value"] > hi
        if primary:
            out.append(f'<rect x="{p.x0:.1f}" y="{y:.1f}" width="{end - p.x0:.1f}" height="{bh_bar:.1f}" rx="{bh_bar / 2:.1f}" fill="url(#gbar)"/>')
        else:
            out.append(rect(p.x0, y, end - p.x0, bh_bar, role, op=0.7, rx=bh_bar / 2))
        if r.get("ref") is not None:
            out.append(line(p.x(r["ref"]), y - 4, p.x(r["ref"]), y + bh_bar + 4, "tick", "faint", sw=1.3, op=0.8))
        out.append(T(p.x0 - 10, y + bh_bar / 2 + 4, r["label"], "val", "end", "ink" if primary else "dim", weight=700 if primary else 400, size=12.5))
        delta = r.get("delta")
        shown = ("› " if beyond else "") + (r.get("display") or fmt(r["value"], d.get("dec")))
        out.append(T(end + 10, y + bh_bar / 2 + 5, shown, "val", "start", "primary" if primary else "ink3"))
        if delta:
            vw = width_of(shown, 0, 8.5)
            out.append(f'<text x="{end + 10 + vw + 12:.1f}" y="{y + bh_bar / 2 + 6:.1f}" class="delta" style="fill:{col(delta.get("role", "good"))}">{esc(delta["text"])}</text>')
    if d.get("key"):
        out.append(T(p.x1, p.y0 + 38, d["key"], "lab", "end"))
    if d.get("x", {}).get("label"):
        out.append(T(p.x0, p.y0 + 38, d["x"]["label"], "lab", "start"))
    out.append("</svg>")
    return "".join(out), ""


# ---------------------------------------------------------------- grouped bars

def render_grouped(d: dict, w: int, h: int) -> tuple[str, str]:
    groups, series = d["groups"], d["series"]
    vals = [v for g in groups for v in g["values"]]
    lo, hi = d.get("y", {}).get("range") or [min(0, min(vals)), max(vals) * 1.04 or 1]  # bars start at zero unless the author cuts the axis
    p = Plot(w, h, (26, 16, 66, 52), (0, 1), (lo, hi))
    dec = decimals(lo, hi)
    out = [p.open(), p.ygrid(nice_ticks(lo, hi, 5), dec), p.base()]
    if lo > 0 and min(vals) >= 0:  # the author cut the axis: marked on the axis, and said in the legend
        out.append(path(f"M{p.x0 - 9:.1f},{p.y0 - 12:.1f} l17 -6 M{p.x0 - 9:.1f},{p.y0 - 6:.1f} l17 -6", "brk", "dim-2", sw=1.4))
    gw = (p.x1 - p.x0) / len(groups)
    bw, gap = gw * 0.2, 6
    total = len(series) * bw + (len(series) - 1) * gap
    for i, g in enumerate(groups):
        gx = p.x0 + i * gw + (gw - total) / 2
        for j, s in enumerate(series):
            v = (g["values"] + [None] * len(series))[j]  # a group with fewer values than series leaves the slot empty
            if not isinstance(v, (int, float)):
                continue
            x = gx + j * (bw + gap)
            role = (g.get("roles") or [None] * len(series))[j] or s.get("role") or ("blue" if j else "neutral")
            strong = role == "primary"
            out.append(rect(x, p.y(v), bw, p.y0 - p.y(v), role, op=1 if strong else 0.7, rx=4, cls="bar"))
            out.append(T(x + bw / 2, p.y(v) - 6, fmt(v, 3), "mini", role="ink2"))
        cap = g.get("caption")
        out.append(T(gx + total / 2, p.y0 + 20, g["label"], "val", "middle", "ink" if g.get("role") == "primary" else "dim",
                     weight=700 if g.get("role") == "primary" else 400, size=12.5))
        if cap:
            out.append(T(gx + total / 2, p.y0 + 40, cap["text"], "val", "middle", cap.get("role", "good"), weight=700, size=13))
    out.append("</svg>")
    lg = '<div class="glegend top">' + "".join(
        f'<span><i class="square" style="--c:{col(s.get("role") or ("blue" if j else "neutral"))};opacity:{1 if s.get("role") == "primary" else 0.55}"></i>{esc(s["label"])}</span>'
        for j, s in enumerate(series))
    lg += ('<span class="cut">纵轴不从 0 起，柱长不能按比例读</span>' if lo > 0 and min(vals) >= 0 else "") + "</div>"
    return "".join(out), lg


# ---------------------------------------------------------------- bars + line, two axes

def render_tradeoff(d: dict, w: int, h: int) -> tuple[str, str]:
    labels, bars, ln = d["x"], d["bars"], d["line"]
    sel = d.get("select", 0)
    p = Plot(w, h, (30, 64, 40, 50), (0, 1), (0, max(bars["values"]) * 1.08))
    bmax = nice_ticks(0, max(bars["values"]) * 1.3, 5)
    p.yr[1] = bmax[-1]
    lo_f, hi_f = min(ln["values"]), max(ln["values"])
    pad_f = (hi_f - lo_f) * 0.12 or abs(hi_f) * 0.05 or 0.001
    yf_lo, yf_hi = lo_f - pad_f, hi_f + pad_f

    def yf(v: float) -> float:  # right axis, never labelled outside its own scale
        return (p.y0 - 10) - (v - yf_lo) / (yf_hi - yf_lo) * (p.y0 - 10 - p.y1)

    out = [p.open(), p.ygrid(bmax, decimals(0, bmax[-1])), p.base(), p.titles(y=d["bars"].get("label"))]

    def xs(i: int) -> float:
        return p.x0 + ((i + 0.5) / len(labels)) * (p.x1 - p.x0)
    bw = (p.x1 - p.x0) / len(labels) * 0.46
    pts = [(xs(i), yf(v)) for i, v in enumerate(ln["values"])]

    def clear_of_line(px: float, py: float, radius: float = 15) -> bool:  # a label may not sit on the line or one of its markers
        for (ax_, ay_), (bx_, by_) in zip(pts, pts[1:]):
            ux_, uy_ = bx_ - ax_, by_ - ay_
            t = 0 if not ux_ and not uy_ else max(0, min(1, ((px - ax_) * ux_ + (py - ay_) * uy_) / (ux_ * ux_ + uy_ * uy_)))
            if math.hypot(px - (ax_ + t * ux_), py - (ay_ + t * uy_)) < radius:
                return False
        return all(math.hypot(px - ax_, py - ay_) >= radius for ax_, ay_ in pts)

    for i, v in enumerate(bars["values"]):
        on = i == sel
        x, y = xs(i), p.y(v)
        out.append(rect(x - bw / 2, y, bw, p.y0 - y, "primary", op=1 if on else 0.25, rx=6, cls="bar"))
        text = bars.get("labels", [None] * len(labels))[i]
        if text:  # above the bar when the line keeps clear of it, otherwise beside the bar
            if clear_of_line(x, y - 8):
                out.append(T(x, y - 8, text, "val", "middle", "ink" if on else "dim", size=12))
            else:
                out.append(T(x - bw / 2 - 7, y + 4, text, "val", "end", "ink" if on else "dim", size=12))
        out.append(T(x, p.y0 + 20, labels[i], "val", "middle", "ink" if on else "dim", weight=700 if on else 400, size=13))
    pts = [(xs(i), yf(v)) for i, v in enumerate(ln["values"])]
    out.append(path(" ".join(("M" if i == 0 else "L") + f"{x:.1f},{y:.1f}" for i, (x, y) in enumerate(pts)), "ln", "amber", sw=2.2))
    for i, (x, y) in enumerate(pts):
        on = i == sel
        out.append(circle(x, y, 6 if on else 4, "ringdot", stroke="amber", sw=2) if not on else circle(x, y, 6, "dot", "amber"))
    for v in nice_ticks(yf_lo, yf_hi, 4):
        out.append(T(p.x1 + 8, yf(v) + 4, fmt(v, 2 if abs(yf_hi - yf_lo) < 0.1 else 1), "mini", "start", "amber"))
    out.append(T(p.x1 + 52, p.y1 - 14, ln["label"], "lab", "end", "amber"))
    knee = d.get("knee")
    if knee is not None:
        out.append(line(xs(knee), p.y1 - 8, xs(knee), p.y0, "ref", "accent", dash="3 4", op=0.4))
        out.append(T(xs(knee), p.y1 - 14, d.get("knee_label") or "拐点", "ann", "middle", "dim"))
    out.append("</svg>")
    return "".join(out), ""


# ---------------------------------------------------------------- deviation from a reference

def render_deviation(d: dict, w: int, h: int) -> tuple[str, str]:
    rows = d["rows"]
    ref_i = next((i for i, r in enumerate(rows) if r.get("ref")), 0)
    ref = rows[ref_i]["value"]
    vals = [r["value"] + s * (r.get("ci") or 0) for r in rows for s in (-1, 1)]
    lo, hi = min(vals), max(vals)
    pad = (hi - lo) * 0.1 or 1
    ticks = nice_ticks(lo - pad, hi + pad, 5)
    p = Plot(w, h, (8, 92, 28, 190), (min(ticks[0], lo - pad), max(ticks[-1], hi + pad)), (0, 1))
    dec = decimals(ticks[0], ticks[-1])
    out = [p.open()]
    for v in ticks:
        out.append(line(p.x(v), p.y1, p.x(v), p.y0, "gv"))
        out.append(T(p.x(v), p.y0 + 18, fmt(v, dec), "tk"))
    out.append(line(p.x(ref), p.y1, p.x(ref), p.y0, "ref", "primary", dash="4 4", sw=1.4, op=0.7))
    bh = (p.y0 - p.y1) / len(rows)
    for i, r in enumerate(rows):
        y = p.y1 + i * bh + bh * 0.22
        cy = y + bh * 0.28
        is_ref = i == ref_i
        rel = (r["value"] - ref) / abs(ref) if ref else r["value"] - ref  # a reference of zero leaves the plain difference
        eps = 0.002 if ref else 1e-6 * max(1.0, max(abs(x["value"]) for x in rows))
        better = -1 if d.get("direction") == "min" else 1  # which way counts as an improvement
        role = "primary" if is_ref else r.get("role") or ("good" if better * rel > eps else "bad" if better * rel < -eps else "dim")
        if r.get("ci"):
            out.append(line(p.x(r["value"] - r["ci"]), cy, p.x(r["value"] + r["ci"]), cy, "ref", "dim-2", sw=1.2, op=0.35))
        if not is_ref:
            out.append(line(p.x(ref), cy, p.x(r["value"]), cy, "ln", role, sw=3, op=0.85))
        out.append(circle(p.x(r["value"]), cy, 7 if is_ref else 5.5, "dot" if is_ref else "ringdot", role if is_ref else None, stroke=None if is_ref else role, sw=None if is_ref else 2.5))
        out.append(T(p.x0 - 10, cy + 4, r["label"], "val", "end", "ink" if is_ref else "dim", weight=700 if is_ref else 400, size=11.5))
        if is_ref:
            out.append(T(p.x1 + 8, cy + 4, fmt(r["value"], 4), "val", "start", "primary"))
        else:
            out.append(T(p.x1 + 8, cy + 4, ("+" if rel >= 0 else "−") + (f"{abs(rel) * 100:.1f}%" if ref else fmt(abs(rel), 4)), "val", "start", role))
        if i in d.get("separators", []) and i:
            out.append(line(p.x0 - 180, y, p.x1 + 60, y, "gl"))
    out.append("</svg>")
    return "".join(out), ""


# ---------------------------------------------------------------- slope: one object, two conditions

def render_slope(d: dict, w: int, h: int) -> tuple[str, str]:
    rows = d["rows"]
    xs_v = [v for r in rows for v in (r["from"][0], r["to"][0])]
    ys_v = [v for r in rows for v in (r["from"][1], r["to"][1])]
    def air(a: float, b: float) -> list[float]:  # a little room on both ends
        pad = (b - a) * 0.04 or abs(a) * 0.05 or 1
        return [a - pad, b + pad]

    xconf = d.get("x") if isinstance(d.get("x"), dict) else {}
    yconf = d.get("y") if isinstance(d.get("y"), dict) else {}
    xlo, xhi = air(*(xconf.get("range") or d.get("range") or [min(xs_v), max(xs_v)]))
    ylo, yhi = air(*(yconf.get("range") or d.get("range") or [min(ys_v), max(ys_v)]))
    p = Plot(w, h, (16, 20, 46, 52), (xlo, xhi), (ylo, yhi))
    out = [p.open(), p.ygrid(nice_ticks(ylo, yhi, 5), decimals(ylo, yhi)), p.xticks(nice_ticks(xlo, xhi, 5), decimals(xlo, xhi)), p.base()]
    out.append(p.titles(y=yconf.get("label"), x=xconf.get("label")))
    lo, hi = max(xlo, ylo), min(xhi, yhi)  # "no change" means something only where both axes cover the same numbers
    if d.get("diagonal", True) and hi > lo:
        ang = -math.degrees(math.atan2(p.y(lo) - p.y(hi), p.x(hi) - p.x(lo)))
        out.append(path(f"M{p.x(lo):.1f},{p.y(lo):.1f} L{p.x(hi):.1f},{p.y(hi):.1f}", "ref", "dim-2", dash="5 5", op=0.6))
        out.append(T(p.x(lo + (hi - lo) * 0.74), p.y(lo + (hi - lo) * 0.74) + 16, d.get("diagonal_label", "y = x"), "lab", "start", rot=ang))
        out.append(f'<polygon points="{p.x(lo):.1f},{p.y(lo):.1f} {p.x(hi):.1f},{p.y(hi):.1f} {p.x(lo):.1f},{p.y(hi):.1f}" style="fill:{col("good")};fill-opacity:.05"/>')
        out.append(T(p.x(lo + (hi - lo) * 0.02), p.y(hi) + 16, d.get("region_label", "变好 ↗"), "lab", "start", "good"))
    for i, r in enumerate(rows):
        (ax_, ay), (bx_, by) = r["from"], r["to"]
        px, py, ex, ey = p.x(ax_), p.y(ay), p.x(bx_), p.y(by)
        role = r.get("role") or ("primary" if r.get("primary") else PALETTE[i % len(PALETTE)])
        # the shaft stops short of both dots so the head is never hidden under one
        L = math.hypot(ex - px, ey - py) or 1
        ux, uy = (ex - px) / L, (ey - py) / L
        sx, sy, tx, ty = px + ux * 11, py + uy * 11, ex - ux * 11, ey - uy * 11
        out.append(path(f"M{sx:.1f},{sy:.1f} L{tx:.1f},{ty:.1f}", "ln", "coral", sw=1.8, op=0.85))
        a = math.degrees(math.atan2(uy, ux))
        out.append(f'<path d="M-9 -5.2 L1.5 0 L-9 5.2 Z" class="head" style="fill:{col("coral")}" transform="translate({tx:.1f} {ty:.1f}) rotate({a:.1f})"/>')
        out.append(circle(px, py, 8, "ring2", stroke=role, sw=3))
        out.append(circle(ex, ey, 7, "dot", role, op=0.85))
        below = r.get("label_below", False)
        out.append(T(px - 12, py + (20 if below else -12), r["label"], "val", "end", role, size=12))
    out.append("</svg>")
    out_legend = legend([("ring", "ink", d.get("from_label", "前")), ("dot", "ink3", d.get("to_label", "后"))])
    return "".join(out), out_legend


def css() -> str:
    """The stylesheet: three open-license fonts as data URLs (so the pages also work from file://), then the tokens and rules."""
    faces = []
    for name, file, weight in (("Inter", "Inter.woff2", "300 800"), ("JetBrains Mono", "JetBrainsMono.woff2", "400 700"),
                               ("Space Grotesk", "SpaceGrotesk.woff2", "300 700")):
        p = FONTS / file
        if p.is_file():
            faces.append(f'@font-face{{font-family:"{name}";font-style:normal;font-weight:{weight};font-display:swap;'
                         f'src:url(data:font/woff2;base64,{base64.b64encode(p.read_bytes()).decode()}) format("woff2")}}')
    return "\n".join(faces) + "\n" + TOKENS + RULES
