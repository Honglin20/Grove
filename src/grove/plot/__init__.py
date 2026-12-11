"""Grove native SVG ChartKit, design tokens, panel validator, and offline HTML exporter."""

from __future__ import annotations

from typing import Any

from grove.plot.charts import (
    decimals,
    extract_pinned_stats,
    fmt_axis_number,
    fmt_sig,
    render_bars,
    render_lineage,
    render_markdown,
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
from grove.plot.tokens import TOKENS_CSS, chart_css, font_face_css, role_color
from grove.plot.validator import PanelValidator


def __getattr__(name: str) -> Any:
    if name == "WebExporter":
        from grove.plot.export import WebExporter

        return WebExporter
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


__all__ = [
    "PanelValidator",
    "TOKENS_CSS",
    "WebExporter",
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
