"""The card around a panel: its title, its controls, the drawing and what its legend says."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

from grove.plot.charts._svg import esc
from grove.plot.tokens import token_color


def column_label(data: Mapping[str, Any], gen: int) -> str:
    """What a column of a tree is called at its foot.

    ``G0`` by default. A method may say what a column is in its own terms with ``data.col_label``: a format
    string taking ``{g}`` (the generation, from 0) and ``{n}`` (the same, counted from 1), or a list with one
    name per generation.
    """
    spec = data.get("col_label")
    if isinstance(spec, Sequence) and not isinstance(spec, (str, bytes)):
        return str(spec[gen]) if 0 <= gen < len(spec) else f"G{gen}"
    if isinstance(spec, str) and spec.strip():
        try:
            return spec.format(g=gen, n=gen + 1)
        except (KeyError, IndexError, ValueError):
            return f"G{gen}"
    return f"G{gen}"


def add_legend_item(legend: str, item: tuple[str, str, str, str | None]) -> str:
    """One more entry at the end of a legend; where there is none yet, the entry is the legend."""
    piece = render_legend([item])
    inner = piece[piece.index(">") + 1 : -len("</div>")]
    if 'class="glegend"' in legend and legend.rstrip().endswith("</div>"):
        return legend.rstrip()[: -len("</div>")] + inner + "</div>"
    return legend + piece


def render_legend(items: Sequence[tuple[str, str, str, str | None]]) -> str:
    """Render legend items ``(swatch_kind, role, label, optional_layer_target)``.

    An item with a target is a button that shows and hides its layer, so it works from the keyboard.
    """
    if not items:
        return ""
    spans: list[str] = []
    for kind, role, label, target in items:
        cls_attr = ' class="lg primary"' if role == "primary" else ' class="lg"'
        # A kind is a swatch shape drawn by the page's stylesheet; "cross" is the one that carries a glyph
        swatch = f'<i class="{esc(kind)}" style="--c:{token_color(role)}">{"×" if kind == "cross" else ""}</i>'
        if target:
            spans.append(
                f'<button type="button"{cls_attr} data-target="{esc(target)}" aria-pressed="true">'
                f"{swatch}<span>{esc(label)}</span></button>"
            )
        else:
            spans.append(f"<span{cls_attr}>{swatch}<span>{esc(label)}</span></span>")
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


def render_view_tabs(views: Sequence[Mapping[str, Any]], *, active: int = 0) -> str:
    """Segmented tab switcher buttons controlling pre-rendered ``.gview`` panels."""
    btns: list[str] = []
    for idx, view in enumerate(views):
        is_on = idx == active
        cls = "seg-btn on" if is_on else "seg-btn"
        pressed = "true" if is_on else "false"
        lbl = str(view.get("label") or f"视图 {idx + 1}")
        btns.append(
            f'<button type="button" class="{cls}" data-panel-view="{idx}" aria-pressed="{pressed}">{esc(lbl)}</button>'
        )
    return f'<div class="seg seg-views" role="tablist">{"".join(btns)}</div>'


def wrap_card(
    panel: Mapping[str, Any],
    body_html: str,
    *,
    legend_html: str = "",
    tools_html: str = "",
    badge: str = "",
) -> str:
    """A panel card: a title, controls, the drawing and its legend.

    ``overline`` and ``caption`` of the envelope are accepted and not drawn (发起人 2026-12-19: no small print
    that explains the chart again; the title, the axes and the legend say it). ``data.sampled`` is not an
    explanation but a fact about the data, so it is a legend item.
    """
    span = int(panel.get("span") or 1)
    title = str(panel.get("title") or "")
    pid = str(panel.get("id") or "")
    data = panel.get("data") if isinstance(panel.get("data"), Mapping) else {}

    header_inner = ""
    if title or tools_html or badge:
        t_html = f"<h3>{esc(title)}</h3>" if title else ""
        b_html = f'<span class="gbadge gbadge-media">{esc(badge)}</span>' if badge else ""
        tl_html = f'<div class="gtools">{tools_html}</div>' if tools_html else ""
        header_inner = f'<header class="gh"><div class="ght">{t_html}{b_html}</div>{tl_html}</header>'

    if data.get("sampled"):
        item = '<span class="lg sampled"><i class="sampled"></i><span>已抽样</span></span>'
        if legend_html:
            legend_html = legend_html[: legend_html.rfind("</div>")] + item + "</div>"
        else:
            legend_html = f'<div class="glegend">{item}</div>'
    return (
        f'<section class="gcard" data-panel-id="{esc(pid)}" data-panel-type="{esc(panel.get("type", ""))}"'
        f' style="--span:{span}">{header_inner}{body_html}{legend_html}</section>'
    )


__all__ = [
    "add_legend_item",
    "column_label",
    "render_controls",
    "render_legend",
    "render_view_tabs",
    "wrap_card",
]
