"""The run's baseline, put where the charts can show it (``docs/status/2026-12-23-node-page-work-order.md`` §4.3).

The base layer draws the baseline on every chart whose axes name one of its metrics; what the method gave for
that place is kept. An axis, or a series of a progress panel, names a metric with ``metric``: a metric name
with or without its unit suffix, and ``unit`` when it is drawn in another unit of the dimension. An axis whose
``label`` is nothing but a metric name names it too. So ``{"label": "时延", "metric": "latency_ms"}`` and
``{"label": "latency_us", "direction": "min"}`` both take the baseline, each in its own unit.
"""

from __future__ import annotations

import math
import re
from collections.abc import Mapping, Sequence
from typing import Any

from grove.api import ResolvedMetric, resolve_metric
from grove.runtime.baseline import read_baseline  # re-exported for the pages: the run's baseline, or None
from grove.spec import METRIC_UNITS, PanelType, split_metric_key, unit_mix_suspected
from grove.web.files import is_number

_METRIC_NAME_RE: re.Pattern[str] = re.compile(r"[A-Za-z][A-Za-z0-9_]*")


def _text(conf: Any, key: str) -> str | None:
    value = conf.get(key) if isinstance(conf, Mapping) else None
    return value.strip() if isinstance(value, str) and value.strip() else None


def metric_reading(baseline: Mapping[str, Any] | None, metric: str, unit: str | None = None) -> ResolvedMetric | None:
    """The baseline's value of ``metric``, in ``unit`` where that is a unit of the same dimension, else in the
    unit the name carries; ``None`` when the run has no baseline for it."""
    if baseline is None:
        return None
    base, suffix = split_metric_key(str(metric))
    target = unit.strip().lower() if isinstance(unit, str) and unit.strip().lower() in METRIC_UNITS else suffix
    return resolve_metric(baseline.get("metrics") or {}, f"{base}_{target}" if target else base)


def named_metric(*confs: Any) -> tuple[str, str | None] | None:
    """The metric the first of ``confs`` that names one: its name and the unit it is drawn in, or ``None``."""
    for conf in confs:
        metric = _text(conf, "metric")
        if metric is not None:
            base, suffix = split_metric_key(metric)
            if base:
                return base, (_text(conf, "unit") or suffix or None)
        label = _text(conf, "label")
        if label is not None and _METRIC_NAME_RE.fullmatch(label):
            base, suffix = split_metric_key(label)
            if base:
                return base, suffix
    return None


def baseline_point(baseline: Mapping[str, Any] | None, *confs: Any) -> ResolvedMetric | None:
    """The baseline's value of the metric ``confs`` name, in the unit they name; ``None`` when there is none."""
    named = named_metric(*confs)
    if named is None or baseline is None:
        return None
    return metric_reading(baseline, named[0], named[1])


def _reading(value: float, unit: str | None) -> str:
    return f"基线 {value:.8g}" + (f" {unit}" if unit else "")


def compare_to_baseline(
    baseline: Mapping[str, Any] | None, metric: str, value: Any, *, unit: str | None = None
) -> dict[str, Any]:
    """One value of one metric read against the run's baseline.

    ``baseline`` is the baseline's value in the unit ``value`` is in, where both are units of one dimension;
    ``reading`` is 「基线 …」 as the pages print it, or ``None`` when the run has no baseline for the metric;
    ``warnings`` says when the value is probably not in the baseline's unit: a time or a size five hundred
    times apart from it, under one name.
    """
    out: dict[str, Any] = {"baseline": None, "reading": None, "warnings": []}
    shown_unit = unit.strip() if isinstance(unit, str) and unit.strip() else None
    if baseline is None or not is_number(value) or not math.isfinite(float(value)):
        return out
    found = metric_reading(baseline, metric, shown_unit)
    if found is None:
        return out
    unit_text = shown_unit if shown_unit and shown_unit.lower() in METRIC_UNITS else found.unit
    out["baseline"], out["reading"] = found.value, _reading(found.value, unit_text)
    reported = unit_text or split_metric_key(str(metric))[1]
    if unit_mix_suspected(str(metric), float(value), found.value, unit=reported):
        out["warnings"].append(
            f"疑似单位不一致：{metric} 这次是 {float(value):.8g}，基线是 {found.value:.8g}"
            + (f" {unit_text}" if unit_text else "")
            + "，相差五百倍以上"
        )
    return out


def _scatter(panel: dict[str, Any], baseline: Mapping[str, Any]) -> dict[str, Any]:
    data = panel["data"]
    if isinstance(data.get("baseline"), Mapping):
        return panel
    x = baseline_point(baseline, data.get("x"))
    y = baseline_point(baseline, data.get("y"))
    if x is None or y is None:
        return panel
    return {**panel, "data": {**data, "baseline": {"x": x.value, "y": y.value, "label": baseline["label"]}}}


def _progress(panel: dict[str, Any], baseline: Mapping[str, Any]) -> dict[str, Any]:
    data = panel["data"]
    refs = [dict(ref) for ref in (data.get("refs") or ()) if isinstance(ref, Mapping)]
    if any(ref.get("role") == "baseline" for ref in refs):
        return panel
    # Each series by the metric it names (its own, else its axis's); then the y axis, for series named
    # otherwise. One reference line per metric.
    candidates: list[tuple[Any, ...]] = [(series, data.get("y")) for series in (data.get("series") or ())]
    candidates.append((data.get("y"),))
    added: list[dict[str, Any]] = []
    seen: set[tuple[str, str | None]] = set()
    for confs in candidates:
        named = named_metric(*confs)
        if named is None or named in seen:
            continue
        found = metric_reading(baseline, *named)
        if found is None:
            continue
        seen.add(named)
        added.append({"value": found.value, "label": baseline["label"], "role": "baseline"})
    if not added:
        return panel
    return {**panel, "data": {**data, "refs": [*refs, *added]}}


def _bars(panel: dict[str, Any], baseline: Mapping[str, Any]) -> dict[str, Any]:
    data = panel["data"]
    if data.get("baseline") is not None:
        return panel
    found = baseline_point(baseline, data.get("y"), data.get("x"))
    if found is None:
        return panel
    return {**panel, "data": {**data, "baseline": found.value, "baseline_label": baseline["label"]}}


def _stats(panel: dict[str, Any], baseline: Mapping[str, Any]) -> dict[str, Any]:
    data = panel["data"]
    items: list[Any] = []
    changed = False
    for item in data.get("items") or ():
        metric, unit = _text(item, "metric"), _text(item, "unit")
        found = None if metric is None or _text(item, "compare") else metric_reading(baseline, metric, unit)
        if found is None:
            items.append(item)
            continue
        items.append(
            {**item, "compare": _reading(found.value, unit if unit and unit.lower() in METRIC_UNITS else found.unit)}
        )
        changed = True
    return {**panel, "data": {**data, "items": items}} if changed else panel


_BY_TYPE: dict[str, Any] = {
    PanelType.SCATTER: _scatter,
    PanelType.PROGRESS: _progress,
    PanelType.BARS: _bars,
    PanelType.STATS: _stats,
}


def enrich_panels_with_baseline(
    panels: Sequence[Mapping[str, Any]], baseline: Mapping[str, Any] | None
) -> list[dict[str, Any]]:
    """The panels a method pushed with the run's baseline added where they name one of its metrics.

    Nothing changes for a run without a baseline, nor where the method gave its own.
    """
    out: list[dict[str, Any]] = []
    for panel in panels:
        copy = dict(panel)
        enrich = _BY_TYPE.get(str(copy.get("type")))
        out.append(enrich(copy, baseline) if enrich is not None and baseline is not None else copy)
    return out


__all__ = [
    "baseline_point",
    "compare_to_baseline",
    "enrich_panels_with_baseline",
    "metric_reading",
    "named_metric",
    "read_baseline",
]
