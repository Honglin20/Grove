"""Every panel a method can publish, drawn: ``render_panel`` for any validated panel envelope, and one function
per kind of panel. The other modules of the package each draw one kind, or hold what the drawings share."""

from __future__ import annotations

import json
from collections.abc import Callable, Mapping, Sequence
from typing import Any

from grove.plot.charts._bars import render_bars
from grove.plot.charts._card import add_legend_item, render_controls, render_legend, render_view_tabs, wrap_card
from grove.plot.charts._deviation import render_deviation
from grove.plot.charts._distribution import render_distribution
from grove.plot.charts._frame import CollisionMap, PlotFrame
from grove.plot.charts._graph import render_graph
from grove.plot.charts._graph_layout import collapse_groups, lineage_to_graph, steps_to_graph
from grove.plot.charts._grouped import render_grouped
from grove.plot.charts._heatmap import render_heatmap
from grove.plot.charts._image import render_gallery, render_image
from grove.plot.charts._lineage import render_lineage
from grove.plot.charts._numbers import decimals, fmt_axis_number, fmt_sig, nice_ticks, text_px_width
from grove.plot.charts._progress import render_progress
from grove.plot.charts._scatter import render_scatter
from grove.plot.charts._slope import render_slope
from grove.plot.charts._stems import render_stems
from grove.plot.charts._steps import render_steps
from grove.plot.charts._strip import render_task_strip
from grove.plot.charts._svg import TEXT_SCALE, esc, svg_open, svg_px
from grove.plot.charts._table import extract_pinned_stats, render_stats, render_table
from grove.plot.charts._tradeoff import render_tradeoff
from grove.plot.markdown import render_markdown
from grove.spec import PanelType

DEFAULT_HEIGHTS: dict[str, int] = {
    "progress": 310,
    "scatter": 350,
    "bars": 310,
    "stems": 320,
    "lineage": 420,
    "graph": 420,
    "grouped": 300,
    "tradeoff": 300,
    "deviation": 220,
    "slope": 340,
    "heatmap": 320,
    "distribution": 300,
}


_SVG_RENDERERS: dict[str, Callable[[Mapping[str, Any], int, int], tuple[str, str]]] = {
    PanelType.PROGRESS: render_progress,
    PanelType.SCATTER: render_scatter,
    PanelType.BARS: render_bars,
    PanelType.STEMS: render_stems,
    PanelType.LINEAGE: render_lineage,
    PanelType.HEATMAP: render_heatmap,
    PanelType.DISTRIBUTION: render_distribution,
}


# Comparative renderers return ``None`` when the payload has no plottable arrays (JSON fallback)
_COMPARATIVE_RENDERERS: dict[str, Callable[[Mapping[str, Any], int, int], tuple[str, str] | None]] = {
    PanelType.GROUPED: render_grouped,
    PanelType.TRADEOFF: render_tradeoff,
    PanelType.DEVIATION: render_deviation,
    PanelType.SLOPE: render_slope,
}


def render_panel_svg(
    panel: Mapping[str, Any],
    *,
    width: int = 860,
    height: int | None = None,
) -> tuple[str, str]:
    """Render an SVG panel's ``(svg_markup, legend_html)`` tuple."""
    ptype = str(panel.get("type") or "")
    data = panel.get("data") if isinstance(panel.get("data"), Mapping) else {}
    raw_h = panel.get("height")
    resolved_h = int(height) if height is not None else (int(raw_h) if isinstance(raw_h, (int, float)) else None)

    if ptype == PanelType.STEPS:
        result = render_steps(data, width=width, height=resolved_h)
    elif ptype == PanelType.GRAPH:
        result = render_graph(data, width=width, height=resolved_h)
    else:
        renderer = _SVG_RENDERERS.get(ptype)
        if renderer is not None:
            result = renderer(data, width, resolved_h or DEFAULT_HEIGHTS.get(ptype, 320))
        else:
            comp = _COMPARATIVE_RENDERERS.get(ptype)
            if comp is None:
                raise ValueError(f"Panel type {ptype!r} does not produce a standalone SVG plot")
            result = comp(data, width, resolved_h or DEFAULT_HEIGHTS.get(ptype, 300))
            if result is None:
                raise ValueError(f"Panel type {ptype!r} carries no plottable data")
    svg, legend = result
    if data.get("sampled"):
        legend = add_legend_item(legend, ("sampled", "dim", "抽样显示", None))
    return svg, legend


def _render_panel_body(panel: Mapping[str, Any], plot_w: int) -> tuple[str, str, str, str]:
    """Return ``(body_html, legend_html, extra_tools_html, badge)`` for a single panel or view."""
    ptype = str(panel.get("type") or "")
    data = panel.get("data") if isinstance(panel.get("data"), Mapping) else {}
    if ptype == PanelType.MARKDOWN:
        return render_markdown(data), "", "", ""
    if ptype == PanelType.IMAGE:
        return render_image(data), "", "", "附图"
    if ptype == PanelType.GALLERY:
        return render_gallery(data), "", "", "附图"
    if ptype == PanelType.TABLE:
        pid = str(panel.get("id") or "")
        extra = (
            f'<button type="button" class="btn-ctl" data-export-gt-csv="{esc(pid)}">导出 CSV</button>'
            if pid
            else ""
        )
        return render_table(data), "", extra, ""
    if ptype in (PanelType.STEPS, PanelType.GRAPH) or ptype in _SVG_RENDERERS:
        svg_markup, legend_html = render_panel_svg(panel, width=plot_w)
        return f'<div class="gplot">{svg_markup}</div>', legend_html, "", ""
    comp = _COMPARATIVE_RENDERERS.get(ptype)
    if comp is not None:
        raw_h = panel.get("height")
        comp_h = (
            int(raw_h)
            if isinstance(raw_h, (int, float)) and not isinstance(raw_h, bool)
            else DEFAULT_HEIGHTS.get(ptype, 300)
        )
        result = comp(data, plot_w, comp_h)
        if result is not None:
            svg_markup, legend_html = result
            return f'<div class="gplot">{svg_markup}</div>', legend_html, "", ""
    pretty_json = json.dumps(data, ensure_ascii=False, indent=2)
    return f'<pre class="json">{esc(pretty_json)}</pre>', "", "", ""


def render_panel(panel: Mapping[str, Any], width: int | None = None) -> str:
    """Render any validated panel envelope into a complete self-contained HTML card."""
    ptype = str(panel.get("type") or "")
    data = panel.get("data") if isinstance(panel.get("data"), Mapping) else {}
    span = int(panel.get("span") or 1)
    plot_w = width if width is not None else (1000 if span >= 2 else 488)
    tools_html = render_controls(panel.get("tools"))

    if ptype == PanelType.STATS and not panel.get("views"):
        return render_stats(data, span=span, panel_id=str(panel.get("id") or ""))

    raw_views = panel.get("views")
    if (
        isinstance(raw_views, Sequence)
        and not isinstance(raw_views, (str, bytes))
        and 2 <= len(raw_views) <= 6
        and all(isinstance(v, Mapping) and isinstance(v.get("data"), Mapping) for v in raw_views)
    ):
        active = 0
        view_blocks: list[str] = []
        badge = ""
        for idx, view in enumerate(raw_views):
            v_panel = {
                **panel,
                "type": str(view.get("type") or ptype),
                "data": view["data"],
                "views": None,
            }
            if view.get("height") is not None:
                v_panel["height"] = view["height"]
            body_html, legend_html, _extra_tools, v_badge = _render_panel_body(v_panel, plot_w)
            if not badge and v_badge:
                badge = v_badge
            hidden_attr = "" if idx == active else " hidden"
            view_blocks.append(
                f'<div class="gview" data-view-panel="{idx}"{hidden_attr}>{body_html}{legend_html}</div>'
            )
        tabs_html = render_view_tabs(raw_views, active=active)
        return wrap_card(panel, "".join(view_blocks), tools_html=tabs_html + tools_html, badge=badge)

    body_html, legend_html, extra_tools, badge = _render_panel_body(panel, plot_w)
    return wrap_card(panel, body_html, legend_html=legend_html, tools_html=tools_html + extra_tools, badge=badge)


__all__ = [
    "DEFAULT_HEIGHTS",
    "TEXT_SCALE",
    "CollisionMap",
    "PlotFrame",
    "collapse_groups",
    "decimals",
    "esc",
    "extract_pinned_stats",
    "fmt_axis_number",
    "fmt_sig",
    "lineage_to_graph",
    "nice_ticks",
    "render_bars",
    "render_controls",
    "render_deviation",
    "render_distribution",
    "render_gallery",
    "render_graph",
    "render_grouped",
    "render_heatmap",
    "render_image",
    "render_legend",
    "render_lineage",
    "render_panel",
    "render_panel_svg",
    "render_progress",
    "render_scatter",
    "render_slope",
    "render_stats",
    "render_stems",
    "render_steps",
    "render_table",
    "render_task_strip",
    "render_tradeoff",
    "steps_to_graph",
    "svg_open",
    "svg_px",
    "text_px_width",
    "wrap_card",
]
