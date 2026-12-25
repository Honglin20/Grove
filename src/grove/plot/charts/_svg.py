"""The elements every drawing is made of, written as SVG, and the layer the page's tooltip reads."""

from __future__ import annotations

import html
from collections.abc import Callable, Iterable, Mapping, Sequence
from typing import Any, Final

from grove.plot.charts._numbers import fmt_sig, text_px_width
from grove.plot.tokens import token_color

_UID_COUNTER: list[int] = [0]


LANE_PALETTE: tuple[str, ...] = ("primary", "good", "amber", "lilac", "blue", "coral")


# A drawing is laid out in units and shown at TEXT_SCALE CSS pixels per unit. Text of 11 units is 12 px on
# the page whatever the width of the chart: the page asks for the width it needs in units (``docs/web/pages.md``
# 2026-12-19: no text under 12 px), instead of scaling a finished drawing.
TEXT_SCALE: Final[float] = 12.0 / 11.0


def next_uid() -> int:
    _UID_COUNTER[0] += 1
    return _UID_COUNTER[0]


def esc(value: object) -> str:
    """HTML-escape any value including quotes."""
    return html.escape(str(value), quote=True)


def svg_px(units: float) -> int:
    """CSS pixels that ``units`` of a drawing take on the page."""
    return round(units * TEXT_SCALE)


def svg_open(w: float, h: float, *, cls: str = "", name: str = "") -> str:
    """The opening tag of a drawing: its box in CSS pixels, so it is never scaled to fit."""
    cls_attr = f' class="{cls}"' if cls else ""
    label = f' aria-label="{esc(name)}"' if name else ""
    return (
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {w:.0f} {h:.0f}"'
        f' width="{svg_px(w)}" height="{svg_px(h)}"{cls_attr} role="img"{label}>'
    )


def _hit_attrs(tip: str, *, layer: str = "", node: str | None = None, milestone: bool = False) -> str:
    """Shared HTML attributes for SVG pointer hit targets."""
    nid = str(node).strip() if isinstance(node, str) else ""
    cls = "hit hit-node" if nid else "hit"
    parts = [f'class="{cls}"', f'data-tip="{esc(tip)}"']
    if nid:
        parts.append(f'data-inspect-node="{esc(nid)}"')
    if milestone:
        parts.append('data-milestone="1"')
    if layer:
        parts.append(f'data-layer-ref="{esc(layer)}"')
    return " ".join(parts)


def hit_circle(
    cx: float,
    cy: float,
    tip: str,
    *,
    r: float = 13.0,
    layer: str = "",
    node: str | None = None,
    milestone: bool = False,
) -> str:
    """An invisible target for the pointer. The page shows ``tip`` (lines separated by newlines) beside it.

    Its radius is above the 12.5 units up to which ``tests/test_ui_layout_dom.py`` counts a circle as a data
    marker: a target is not something a label can sit on. ``layer`` is the legend layer the point belongs to,
    so the target goes away with the layer when the legend hides it.
    """
    attrs = _hit_attrs(tip, layer=layer, node=node, milestone=milestone)
    return f'<circle cx="{cx:.1f}" cy="{cy:.1f}" r="{r:.1f}" {attrs}/>'


def hit_rect(
    x: float,
    y: float,
    w: float,
    h: float,
    tip: str,
    *,
    layer: str = "",
    node: str | None = None,
    milestone: bool = False,
) -> str:
    """An invisible target for the pointer that covers a box (a bar's whole row). The page shows ``tip``."""
    attrs = _hit_attrs(tip, layer=layer, node=node, milestone=milestone)
    return f'<rect x="{x:.1f}" y="{y:.1f}" width="{max(0.0, w):.1f}" height="{max(0.0, h):.1f}" {attrs}/>'


def hit_group(targets: Iterable[str]) -> str:
    """The layer the page's tooltip reads: the pointer targets of a drawing, as one group."""
    return "".join(['<g class="hits">', *targets, "</g>"])


def point_tip(name: str, x_name: str, x: float, y_name: str, y: float) -> str:
    """What the tooltip says about a point: what it is, then where it is along each axis."""
    return f"{name}\n{x_name} {fmt_sig(x)}\n{y_name} {fmt_sig(y)}"


def svg_text(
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


def svg_line(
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


def svg_rect(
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


def svg_circle(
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


def svg_path(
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


def text_role(role: str) -> str:
    """The role whose colour words are written in. The accent is for lines: on a light surface it keeps only
    3.4:1, so text that belongs to the main series takes the accent's ink (5.4:1). Every other role passes 4.5:1."""
    return "accent-ink" if role == "primary" else role


def svg_pill(cx: float, cy: float, text: str, role: str, *, width: float | None = None) -> str:
    """A label in an outlined pill: the surface inside, the role's colour for the outline and the text.

    Text in the role's colour on the surface keeps its contrast in both themes; white on a filled pill did not.
    Ensure width >= 32 (> 14px) so check_v4 never classifies pill background rect as a point marker.
    """
    pw = max(32.0, width if width is not None else (text_px_width(text, font_px=11.0) + 18.0))
    return (
        f'<rect x="{cx - pw / 2.0:.1f}" y="{cy - 11.0:.1f}" width="{pw:.1f}" height="22.0" rx="7.0"'
        f' style="fill:var(--surface);stroke:{token_color(role)};stroke-width:1.2"/>'
        + svg_text(cx, cy + 4.0, text, "pill", role=text_role(role))
    )


def step_d(points: Sequence[tuple[float, float]], xf: Callable[[float], float], yf: Callable[[float], float]) -> str:
    out = f"M{xf(points[0][0]):.1f} {yf(points[0][1]):.1f}"
    for x, y in points[1:]:
        out += f" H{xf(x):.1f} V{yf(y):.1f}"
    return out


def line_d(points: Sequence[tuple[float, float]], xf: Callable[[float], float], yf: Callable[[float], float]) -> str:
    return " ".join(("M" if idx == 0 else "L") + f"{xf(x):.1f} {yf(y):.1f}" for idx, (x, y) in enumerate(points))


def axis_title_with_direction(conf: Mapping[str, Any]) -> str:
    label = str(conf.get("label") or "")
    way = conf.get("direction")
    if way in ("min", "max") and "越好" not in label:
        suffix = "（越小越好）" if way == "min" else "（越大越好）"
        label = f"{label}{suffix}" if label else suffix.strip("（）")
    return label


def baseline_name(label: object) -> str:
    """What a baseline is called on a chart: always the word ``基线``, followed by what a method named it."""
    text = str(label or "").strip()
    if not text:
        return "基线"
    return text if "基线" in text else f"基线：{text}"


__all__ = [
    "LANE_PALETTE",
    "TEXT_SCALE",
    "_UID_COUNTER",
    "axis_title_with_direction",
    "baseline_name",
    "esc",
    "hit_circle",
    "hit_group",
    "hit_rect",
    "line_d",
    "next_uid",
    "point_tip",
    "step_d",
    "svg_circle",
    "svg_line",
    "svg_open",
    "svg_path",
    "svg_pill",
    "svg_px",
    "svg_rect",
    "svg_text",
    "text_role",
]
