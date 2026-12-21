"""Every panel a method can publish, drawn: ``render_panel`` for any validated panel envelope, and one function
per kind of panel. The other modules of the package each draw one kind, or hold what the drawings share."""

from __future__ import annotations

import json
from collections.abc import Callable, Mapping, Sequence
from typing import Any

from grove.plot.charts._bars import render_bars
from grove.plot.charts._card import add_legend_item, render_controls, render_legend, wrap_card
from grove.plot.charts._deviation import render_deviation
from grove.plot.charts._frame import CollisionMap, PlotFrame
from grove.plot.charts._grouped import render_grouped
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
    "grouped": 300,
    "tradeoff": 300,
    "deviation": 220,
    "slope": 340,
}


_SVG_RENDERERS: dict[str, Callable[[Mapping[str, Any], int, int], tuple[str, str]]] = {
    PanelType.PROGRESS: render_progress,
    PanelType.SCATTER: render_scatter,
    PanelType.BARS: render_bars,
    PanelType.STEMS: render_stems,
    PanelType.LINEAGE: render_lineage,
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
    # A method that thinned its points says so once (``data.sampled``): the legend says it in place of a caption
    if data.get("sampled"):
        legend = add_legend_item(legend, ("sampled", "dim", "抽样显示", None))
    return svg, legend


def render_panel(panel: Mapping[str, Any], width: int | None = None) -> str:
    """Render any validated panel envelope into a complete self-contained HTML card."""
    ptype = str(panel.get("type") or "")
    data = panel.get("data") if isinstance(panel.get("data"), Mapping) else {}
    span = int(panel.get("span") or 1)
    plot_w = width if width is not None else (1000 if span >= 2 else 488)
    tools_html = render_controls(panel.get("tools"))

    if ptype == PanelType.STATS:
        return render_stats(data, span=span, panel_id=str(panel.get("id") or ""))
    if ptype == PanelType.MARKDOWN:
        return wrap_card(panel, render_markdown(data), tools_html=tools_html)
    if ptype == PanelType.TABLE:
        raw_rows = data.get("rows")
        row_cnt = len(raw_rows) if isinstance(raw_rows, Sequence) and not isinstance(raw_rows, (str, bytes)) else 0
        tbl_tools = tools_html
        if row_cnt > 10:
            tbl_tools += (
                f'<button type="button" class="tbl-more" data-toggle-rows="1"'
                f' data-total="{row_cnt}">看全部（共 {row_cnt} 行）</button>'
            )
        return wrap_card(panel, render_table(data), tools_html=tbl_tools)
    if ptype == PanelType.STEPS or ptype in _SVG_RENDERERS:
        svg_markup, legend_html = render_panel_svg(panel, width=plot_w)
        return wrap_card(
            panel,
            f'<div class="gplot">{svg_markup}</div>',
            legend_html=legend_html,
            tools_html=tools_html,
        )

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
            return wrap_card(
                panel, f'<div class="gplot">{svg_markup}</div>', legend_html=legend_html, tools_html=tools_html
            )

    # Comparative payloads without plottable arrays or unknown types -> clean JSON fallback (§4 & §7)
    pretty_json = json.dumps(data, ensure_ascii=False, indent=2)
    return wrap_card(panel, f'<pre class="json">{esc(pretty_json)}</pre>', tools_html=tools_html)


__all__ = [
    "DEFAULT_HEIGHTS",
    "TEXT_SCALE",
    "CollisionMap",
    "PlotFrame",
    "decimals",
    "esc",
    "extract_pinned_stats",
    "fmt_axis_number",
    "fmt_sig",
    "nice_ticks",
    "render_bars",
    "render_controls",
    "render_deviation",
    "render_grouped",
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
    "svg_open",
    "svg_px",
    "text_px_width",
    "wrap_card",
]
