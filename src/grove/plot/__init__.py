"""Grove's drawings: the SVG chart kit (``charts``), the design tokens every drawing and the page are styled
with (``tokens``), and the validator a panel passes before the dashboard shows it (``validator``)."""

from __future__ import annotations

from grove.plot.charts import (
    decimals,
    extract_pinned_stats,
    fmt_axis_number,
    fmt_sig,
    render_bars,
    render_lineage,
    render_panel,
    render_panel_svg,
    render_progress,
    render_scatter,
    render_stats,
    render_stems,
    render_steps,
    render_table,
    render_task_strip,
)
from grove.plot.markdown import render_markdown
from grove.plot.tokens import TOKENS_CSS, chart_css, font_face_css, role_color
from grove.plot.validator import PanelValidator

__all__ = [
    "TOKENS_CSS",
    "PanelValidator",
    "chart_css",
    "decimals",
    "extract_pinned_stats",
    "fmt_axis_number",
    "fmt_sig",
    "font_face_css",
    "render_bars",
    "render_lineage",
    "render_markdown",
    "render_panel",
    "render_panel_svg",
    "render_progress",
    "render_scatter",
    "render_stats",
    "render_stems",
    "render_steps",
    "render_table",
    "render_task_strip",
    "role_color",
]
