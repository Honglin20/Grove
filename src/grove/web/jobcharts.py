"""The curves of what a job printed, drawn with the progress chart
(``docs/status/2026-12-23-node-page-work-order.md`` §4.7).

One chart for each unit the metrics are in, the fullest first and at most ``MAX_CHARTS``; each carries the run's
baseline where one of its metrics is one the baseline measured. Nothing here knows a method: it lays out what
``grove.runtime.progress.parse_progress`` read.
"""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from typing import Any, Final

from grove.plot.charts import render_panel_svg
from grove.runtime.progress import SPLITS
from grove.spec import MAX_PANEL_POINTS, PanelType, split_metric_key
from grove.web.baseline import enrich_panels_with_baseline

MAX_CHARTS: Final[int] = 3

# How many of a chart's metric names its title carries
_TITLE_NAMES: Final[int] = 3

_VIEWBOX_RE: Final[re.Pattern[str]] = re.compile(r'viewBox="0 0 ([0-9]+) ([0-9]+)"')

# The split a curve's name starts with (``val acc``, ``test_acc``): not part of the metric it measures
_SPLIT_RE: Final[re.Pattern[str]] = re.compile(r"^(?:" + "|".join(SPLITS) + r")[\s_\-]+", re.IGNORECASE)

# Names a metric is written by that the baseline may be written by another way
_ALIASES: Final[dict[str, tuple[str, ...]]] = {"acc": ("accuracy",), "accuracy": ("acc",)}


def _metric_of(name: str, baseline: Mapping[str, Any] | None) -> str:
    """The metric a curve is of, for the run's baseline: its name without the split it was printed with, written
    the way the baseline writes it where it writes it another way (``test acc`` is the baseline's ``accuracy``)."""
    base = _SPLIT_RE.sub("", name).strip() or name
    measured = {split_metric_key(str(key))[0].lower() for key in (baseline or {}).get("metrics") or ()}
    for candidate in (base, *_ALIASES.get(base.lower(), ())):
        if candidate.lower() in measured:
            return candidate
    return base


def thin_points(points: Sequence[Sequence[float]], limit: int) -> list[list[float]]:
    """Every n-th point of a curve longer than ``limit``, the last point always kept."""
    kept = [[float(point[0]), float(point[1])] for point in points]
    if len(kept) <= limit:
        return kept
    stride = -(-len(kept) // limit)
    thinned = kept[::stride]
    return thinned if thinned[-1] is kept[-1] else [*thinned, kept[-1]]


def _by_unit(series: Mapping[str, Mapping[str, Any]]) -> list[tuple[str | None, list[tuple[str, Mapping[str, Any]]]]]:
    """The curves that are curves (printed more than once), by the unit they are in, the fullest unit first."""
    groups: dict[str | None, list[tuple[str, Mapping[str, Any]]]] = {}
    for name, entry in series.items():
        if len(entry.get("points") or ()) < 2:
            continue
        groups.setdefault(entry.get("unit"), []).append((str(name), entry))
    out = [(unit, sorted(members, key=lambda item: -len(item[1]["points"]))) for unit, members in groups.items()]
    out.sort(key=lambda group: -sum(len(item[1]["points"]) for item in group[1]))
    return out


def _title(unit: str | None, members: Sequence[tuple[str, Mapping[str, Any]]]) -> str:
    names = "、".join(name for name, _ in members[:_TITLE_NAMES]) + ("…" if len(members) > _TITLE_NAMES else "")
    return f"{names}（{unit}）" if unit else names


def _x_label(members: Sequence[tuple[str, Mapping[str, Any]]]) -> str:
    """``第几次输出`` where every curve counts its prints, else ``步``: a declared pattern named the steps."""
    counted = all(
        [point[0] for point in entry["points"]] == [float(number) for number in range(1, len(entry["points"]) + 1)]
        for _, entry in members
    )
    return "第几次输出" if counted else "步"


def chart_panels(
    series: Mapping[str, Mapping[str, Any]], baseline: Mapping[str, Any] | None = None, *, width: int = 860
) -> list[dict[str, Any]]:
    """The progress panels that draw what a job printed: one for each unit, the fullest first, at most
    ``MAX_CHARTS``; the run's baseline is a reference line of each that measures one of its metrics.

    Each curve names the metric it is of, so the baseline is found and converted into the unit the curve is in.
    A chart carries no more points in all than it is wide.
    """
    panels: list[dict[str, Any]] = []
    for number, (unit, members) in enumerate(_by_unit(series)[:MAX_CHARTS], 1):
        # A progress panel takes so many points in all: each curve gets its share, thinned to its latest shape
        share = max(2, min(MAX_PANEL_POINTS, width) // len(members))
        panels.append(
            {
                "id": f"job-metrics-{number}",
                "type": PanelType.PROGRESS,
                "title": _title(unit, members),
                "span": 2,
                "data": {
                    "x": {"label": _x_label(members)},
                    "y": {"label": unit or "", "unit": unit},
                    "series": [
                        {
                            "name": name,
                            "metric": _metric_of(name, baseline),
                            "points": thin_points(entry["points"], share),
                            "unit": entry.get("unit"),
                            **({"role": "primary"} if index == 0 else {}),
                        }
                        for index, (name, entry) in enumerate(members)
                    ],
                },
            }
        )
    return panels


def metrics_charts(
    series: Mapping[str, Mapping[str, Any]], baseline: Mapping[str, Any] | None = None, *, width: int = 860
) -> list[dict[str, Any]]:
    """``[{title, unit, series, svg_html, legend_html, size}]``: the charts of what a job printed
    (``chart_panels``), drawn; none for a job that printed no curve."""
    out: list[dict[str, Any]] = []
    panels = chart_panels(series, baseline, width=width)
    for panel, drawn in zip(panels, enrich_panels_with_baseline(panels, baseline), strict=True):
        svg_html, legend_html = render_panel_svg(drawn, width=width)
        found = _VIEWBOX_RE.search(svg_html)
        out.append(
            {
                "title": str(panel["title"]),
                "unit": panel["data"]["y"].get("unit"),
                "series": [str(item["name"]) for item in panel["data"]["series"]],
                "svg_html": svg_html,
                "legend_html": legend_html,
                "size": [int(found.group(1)), int(found.group(2))] if found else [0, 0],
            }
        )
    return out


__all__ = ["MAX_CHARTS", "chart_panels", "metrics_charts", "thin_points"]
