"""The baseline of a run: the one record that every candidate and every chart is read against.

A method sets it with ``ctx.set_baseline(label, metrics, task_id=None)``; the runtime writes
``<run directory>/baseline.json`` once the event's transaction has committed, so a baseline is never recorded
for an event that was rolled back. One run has one baseline: the last call wins
(``docs/status/2026-12-23-node-page-work-order.md`` §4.1).
"""

from __future__ import annotations

import json
import math
from collections.abc import Mapping
from pathlib import Path
from typing import Any, Final

from grove.runtime.store import write_json_atomic
from grove.spec import split_metric_key

BASELINE_FILE: Final[str] = "baseline.json"

DEFAULT_BASELINE_LABEL: Final[str] = "基线"


def _unit_of(raw: Any) -> str | None:
    if raw is None:
        return None
    if not isinstance(raw, str):
        raise TypeError(f"A baseline metric's unit must be a string or None, got {type(raw).__name__}")
    return raw.strip() or None


def normalize_baseline_metrics(metrics: Any) -> dict[str, dict[str, Any]]:
    """``{name: {"value", "unit"}}`` from what a method hands over: each metric a number, or ``{"value", "unit"}``.

    A bare number under a name that ends in a unit (``latency_ms``) is in that unit; a unit said with the
    value outranks the name. A mistake of the method is refused here, as ``Task`` refuses one: at least one
    metric, each with a name, a finite number and, where given, a unit.
    """
    if not isinstance(metrics, Mapping) or not metrics:
        raise TypeError("set_baseline needs a mapping of at least one metric")
    out: dict[str, dict[str, Any]] = {}
    for raw_name, raw in metrics.items():
        name = raw_name.strip() if isinstance(raw_name, str) else ""
        if not name:
            raise ValueError("A baseline metric needs a name")
        number, unit = raw, split_metric_key(name)[1]
        if isinstance(raw, Mapping):
            number, declared = raw.get("value"), _unit_of(raw.get("unit"))
            unit = declared or unit
        if isinstance(number, bool) or not isinstance(number, (int, float)) or not math.isfinite(float(number)):
            raise ValueError(f"Baseline metric {name!r} must be a finite number or {{'value', 'unit'}}")
        out[name] = {"value": float(number), "unit": unit}
    return out


def baseline_record(label: Any, metrics: Any, *, task_id: Any = None, at: float | None = None) -> dict[str, Any]:
    """The content of ``baseline.json``: its label, its metrics by name, the task that measured it, and when."""
    if label is None:
        text = DEFAULT_BASELINE_LABEL
    elif isinstance(label, str) and label.strip():
        text = label.strip()
    else:
        raise ValueError("The baseline's label must be a non-empty string")
    if task_id is not None and (not isinstance(task_id, str) or not task_id.strip()):
        raise ValueError("The baseline's task_id must be a non-empty string or None")
    return {
        "label": text,
        "metrics": normalize_baseline_metrics(metrics),
        "task_id": task_id.strip() if task_id else None,
        "at": at,
    }


def read_baseline(run_dir: Path) -> dict[str, Any] | None:
    """The run's baseline, or ``None`` when it has none that can be read."""
    path = run_dir / BASELINE_FILE
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(raw, Mapping):
            return None
        metrics = normalize_baseline_metrics(raw.get("metrics"))
    except (OSError, ValueError, TypeError):
        return None
    task_id, at = raw.get("task_id"), raw.get("at")
    return {
        "label": str(raw.get("label") or DEFAULT_BASELINE_LABEL),
        "metrics": metrics,
        "task_id": task_id if isinstance(task_id, str) and task_id else None,
        "at": float(at) if isinstance(at, (int, float)) and not isinstance(at, bool) else None,
    }


def write_baseline(run_dir: Path, record: Mapping[str, Any]) -> Path:
    """Write the baseline where the pages and the methods' later events read it, all at once or not at all."""
    target = run_dir / BASELINE_FILE
    write_json_atomic(target, record)
    return target


__all__ = [
    "BASELINE_FILE",
    "DEFAULT_BASELINE_LABEL",
    "baseline_record",
    "normalize_baseline_metrics",
    "read_baseline",
    "write_baseline",
]
