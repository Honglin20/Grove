"""Taking one metric out of what an evaluation reported, whatever unit it was reported in.

A part of ``grove.api``, held to its rule of importing ``spec`` alone
(``docs/status/2026-12-23-node-page-work-order.md`` §4.2).
"""

from __future__ import annotations

import math
from collections.abc import Mapping
from typing import Any, NamedTuple

from grove.spec import convert_metric_value, split_metric_key


class ResolvedMetric(NamedTuple):
    """A metric as it was found: under which key, its value, the unit it is in, and whether it was converted."""

    key: str
    value: float
    unit: str | None
    converted: bool


def _reported(value: Any) -> tuple[float, str | None] | None:
    """``(number, unit)`` of what an output gives for one metric: a number, or ``{"value", "unit"}``. ``None``
    when it is neither, the unit is not text, or the number is not finite."""
    unit: str | None = None
    number = value
    if isinstance(value, Mapping):
        number = value.get("value")
        raw_unit = value.get("unit")
        if raw_unit is not None and not isinstance(raw_unit, str):
            return None
        unit = (raw_unit.strip() or None) if raw_unit is not None else None
    if isinstance(number, bool) or not isinstance(number, (int, float)) or not math.isfinite(float(number)):
        return None
    return float(number), unit


def resolve_metric(output: Mapping[str, Any], wanted: str) -> ResolvedMetric | None:
    """Take the metric ``wanted`` names out of ``output``; ``None`` when the output does not have it.

    ``wanted`` is a metric name, with or without a unit suffix. The output's key of the same name is taken
    first. Failing that, a key of the same name without its unit suffix is taken when the two units are of one
    dimension, and the value is converted into the unit ``wanted`` names. A ``wanted`` without a unit takes
    the unit the output reports.
    """
    name = str(wanted).strip()
    if not name or not isinstance(output, Mapping):
        return None
    base, wanted_unit = split_metric_key(name)

    if name in output:
        found = _reported(output[name])
        if found is None:
            return None
        number, unit = found
        return ResolvedMetric(name, number, unit or wanted_unit, False)

    same_name: list[tuple[str, float, str | None]] = []
    for key, raw in output.items():
        key_base, key_unit = split_metric_key(str(key))
        if key_base != base:
            continue
        found = _reported(raw)
        if found is not None:
            same_name.append((str(key), found[0], found[1] or key_unit))

    if not same_name:
        return None
    if wanted_unit is None:
        key, number, unit = same_name[0]
        return ResolvedMetric(key, number, unit, False)

    # Of one dimension as wanted: converted into its unit. A key with no unit at all is the last resort, taken
    # as it is: whether it can be converted is not known.
    unknown: ResolvedMetric | None = None
    for key, number, unit in same_name:
        if unit is None:
            unknown = unknown or ResolvedMetric(key, number, None, False)
            continue
        converted = convert_metric_value(number, unit, wanted_unit)
        if converted is not None:
            return ResolvedMetric(key, converted, wanted_unit, converted != number)
    return unknown


__all__ = ["ResolvedMetric", "resolve_metric"]
