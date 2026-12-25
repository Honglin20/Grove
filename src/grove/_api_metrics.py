"""Taking one metric out of what an evaluation reported, whatever unit it was reported in.

A part of ``grove.api``, held to its rule of importing ``spec`` alone
(``docs/status/2026-12-23-node-page-work-order.md`` §4.2).
"""

from __future__ import annotations

import json
import math
from collections.abc import Mapping, Sequence
from typing import Any, NamedTuple

from grove.spec import convert_metric_value, split_metric_key

EXPERIMENT_RUNNER_ARGV: tuple[str, str, str] = ("$GROVE_PYTHON", "-m", "grove.runtime._experiment_runner")
PREPARE_INPUT_KEYS: tuple[str, ...] = (
    "research",
    "spec",
    "baseline_dir",
    "evaluator",
    "profiles",
    "fixed_paths",
)


def _plain_json(value: Any) -> Any:
    if isinstance(value, Mapping):
        return {str(k): _plain_json(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_plain_json(v) for v in value]
    return value


def build_prepare_request(inputs: Mapping[str, Any]) -> dict[str, Any]:
    """Extract the plain JSON-serializable preparation request fields from method inputs."""
    return {k: _plain_json(inputs[k]) for k in PREPARE_INPUT_KEYS if k in inputs}


def unpack_evaluation_output(output: Mapping[str, Any]) -> tuple[dict[str, Any], dict[str, Any], dict[str, Any]]:
    """Unpack unified ``{metrics: {primary, auxiliary}}``, JSON ``measurement``, or flat JSON output."""
    if not isinstance(output, Mapping):
        return {}, {}, {}
    raw_m = output.get("metrics")
    if isinstance(raw_m, str) and raw_m.strip():
        try:
            raw_m = json.loads(raw_m)
        except ValueError:
            raw_m = None
    if not isinstance(raw_m, Mapping) and isinstance(output.get("measurement"), str):
        try:
            raw_m = json.loads(output["measurement"])
        except ValueError:
            raw_m = None
    if isinstance(raw_m, Mapping) and isinstance(raw_m.get("primary"), Mapping):
        pri = dict(_plain_json(raw_m["primary"]))
        aux = dict(_plain_json(raw_m.get("auxiliary") or {}))
        flat = {**aux, **pri}
        return flat, pri, aux
    flat_direct = dict(_plain_json(output))
    return flat_direct, {}, {}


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


# Whether more of a metric is better (``max``) or less (``min``)
DIRECTIONS: frozenset[str] = frozenset({"max", "min"})


def metric_entry(
    metric: str,
    value: float,
    direction: str,
    *,
    unit: str | None = None,
    label: str | None = None,
    baseline: float | None = None,
    target: float | None = None,
    decimals: int | None = None,
) -> dict[str, Any]:
    """One metric the way a lineage node or a step carries it (``metrics``): its name, its value, and whether
    more of it is better. What is not given is left out; where the method gives no ``baseline``, the base
    layer reads the run's baseline in. ``label`` says where a converted value came from
    (``latency_ms（由 latency_us 换算）``).
    """
    way = str(direction).strip().lower()
    if way not in DIRECTIONS:
        raise ValueError(f'the direction of {metric!r} is "max" or "min", not {direction!r}')
    number = float(value)
    if not math.isfinite(number):
        raise ValueError(f"the value of {metric!r} is a finite number, not {value!r}")
    entry: dict[str, Any] = {
        "id": str(metric),
        "label": str(label) if label else str(metric),
        "value": number,
        "direction": way,
    }
    if unit is not None:
        entry["unit"] = unit
    if baseline is not None:
        entry["baseline"] = float(baseline)
    if target is not None:
        entry["target"] = float(target)
    if decimals is not None:
        entry["decimals"] = int(decimals)
    return entry


def node_metrics(output: Mapping[str, Any], wanted: Sequence[tuple[str, str]]) -> list[dict[str, Any]]:
    """The metrics ``wanted`` names in what one evaluation ``output`` gave, each as ``metric_entry`` writes it.

    ``wanted`` is ``(name, direction)`` pairs. A name is taken as ``resolve_metric`` takes it, so an output
    that reports ``latency_us`` serves a wanted ``latency_ms``, and the entry's label says so. A metric the
    output does not have is left out, as is a second asking for one already taken: a node says each thing
    it measured once.
    """
    out: list[dict[str, Any]] = []
    for raw, direction in wanted:
        name = str(raw)
        if any(entry["id"] == name for entry in out):
            continue
        found = resolve_metric(output, name)
        if found is None:
            continue
        label = f"{name}（由 {found.key} 换算）" if found.converted else name
        out.append(metric_entry(name, found.value, direction, unit=found.unit, label=label))
    return out


def _means(raw: Any) -> dict[str, float]:
    """``{metric: number}`` of what a ``prepare`` task reports for one group of metrics: a number each, or
    ``{"value": number}``. Nothing else is taken."""
    out: dict[str, float] = {}
    for key, value in raw.items() if isinstance(raw, Mapping) else ():
        found = _reported(value)
        if found is not None:
            out[str(key)] = found[0]
    return out


def prepare_baseline(data: Mapping[str, Any]) -> dict[str, float]:
    """What was measured of the starting code before the run, as a ``prepare`` task reports it: the means
    under ``baseline.primary``, then those under ``baseline.auxiliary``, as ``{metric: value}``. What the task
    does not report is an empty mapping.
    """
    reported = data.get("baseline")
    if not isinstance(reported, Mapping):
        return {}
    return {**_means(reported.get("primary")), **_means(reported.get("auxiliary"))}


__all__ = [
    "DIRECTIONS",
    "EXPERIMENT_RUNNER_ARGV",
    "PREPARE_INPUT_KEYS",
    "ResolvedMetric",
    "build_prepare_request",
    "metric_entry",
    "node_metrics",
    "prepare_baseline",
    "resolve_metric",
    "unpack_evaluation_output",
]
