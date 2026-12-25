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


_BASELINE_CONFIG_KEYS: Final[frozenset[str]] = frozenset({"label", "metrics", "file", "from_run"})
_NON_READING_FILE_KEYS: Final[frozenset[str]] = frozenset(
    {"number", "index", "id", "attempt", "run", "seed", "pid", "port", "selected_runs", "at"}
)


def _is_finite_num(val: Any) -> bool:
    return isinstance(val, (int, float)) and not isinstance(val, bool) and math.isfinite(float(val))


def _extract_metrics_from_json_payload(payload: Any) -> dict[str, Any]:
    """Extract numeric readings from a JSON mapping (baseline record, primary/auxiliary map, or flat dict)."""
    if not isinstance(payload, Mapping):
        raise ValueError("Baseline JSON file must contain a JSON object")
    nested_metrics = payload.get("metrics")
    if isinstance(nested_metrics, Mapping) and isinstance(nested_metrics.get("primary"), Mapping):
        payload = nested_metrics
    if isinstance(payload.get("primary"), Mapping):
        merged: dict[str, Any] = {}
        for group in ("auxiliary", "primary"):
            grp_map = payload.get(group)
            if isinstance(grp_map, Mapping):
                for key, val in grp_map.items():
                    if _is_finite_num(val):
                        merged[str(key)] = float(val)
        if not merged:
            raise ValueError("Baseline JSON primary/auxiliary sections contain no finite numeric readings")
        return merged
    if isinstance(nested_metrics, Mapping) and nested_metrics:
        return dict(nested_metrics)
    flat = {
        str(k): v
        for k, v in payload.items()
        if str(k).strip().lower() not in _NON_READING_FILE_KEYS
        and (_is_finite_num(v) or (isinstance(v, Mapping) and _is_finite_num(v.get("value"))))
    }
    if not flat:
        raise ValueError("Baseline JSON file contains no finite numeric metric readings")
    return flat


def validate_baseline_config(raw: Any) -> dict[str, Any]:
    """Validate ``grove.yml`` ``run.baseline`` (inline ``metrics``, ``file``, or ``from_run``)."""
    if raw is None:
        return {}
    if not isinstance(raw, Mapping):
        raise ValueError("grove.yml run.baseline must be a mapping")
    if not raw:
        return {}
    if not (set(raw.keys()) & _BASELINE_CONFIG_KEYS):
        normalized = normalize_baseline_metrics(raw)
        return {"metrics": normalized}
    unknown = set(raw.keys()) - _BASELINE_CONFIG_KEYS
    if unknown:
        raise ValueError(f"Unknown keys in grove.yml run.baseline: {sorted(unknown)}")
    sources = [k for k in ("metrics", "file", "from_run") if raw.get(k) is not None]
    if len(sources) != 1:
        raise ValueError("grove.yml run.baseline must specify exactly one of 'metrics', 'file', or 'from_run'")
    out: dict[str, Any] = {}
    if raw.get("label") is not None:
        lbl = raw["label"]
        if not isinstance(lbl, str) or not lbl.strip():
            raise ValueError("grove.yml run.baseline.label must be a non-empty string")
        out["label"] = lbl.strip()
    src = sources[0]
    if src == "metrics":
        out["metrics"] = normalize_baseline_metrics(raw["metrics"])
    else:
        val = raw[src]
        if not isinstance(val, str) or not val.strip():
            raise ValueError(f"grove.yml run.baseline.{src} must be a non-empty string")
        out[src] = val.strip()
    return out


def _safe_mtime(path: Path) -> float:
    try:
        return path.stat().st_mtime
    except OSError:
        return 0.0


def _resolve_baseline_from_prior_run(runs_root: Path, ref_run_id: str) -> dict[str, Any]:
    """Load baseline record (or terminal output readings) from a prior run under ``runs_root``."""
    if not runs_root.is_dir():
        raise ValueError(f"Cannot resolve run.baseline.from_run={ref_run_id!r}: no prior runs exist")
    candidates = (
        sorted((p for p in runs_root.iterdir() if p.is_dir()), key=_safe_mtime, reverse=True)
        if ref_run_id == "latest"
        else [runs_root / ref_run_id]
    )
    for rdir in candidates:
        existing = read_baseline(rdir)
        if existing is not None:
            return existing
        tasks_dir = rdir / "tasks"
        if tasks_dir.is_dir():
            for out_file in sorted(tasks_dir.glob("*/output.json"), reverse=True):
                try:
                    extracted = _extract_metrics_from_json_payload(json.loads(out_file.read_text(encoding="utf-8")))
                    return baseline_record(f"基线：{rdir.name}", extracted)
                except (OSError, ValueError, TypeError):
                    continue
    raise ValueError(f"Cannot resolve baseline readings from run {ref_run_id!r} under {runs_root}")


def resolve_configured_baseline(
    project_dir: Path,
    runs_root: Path,
    baseline_cfg: Mapping[str, Any],
    *,
    at: float | None = None,
) -> dict[str, Any] | None:
    """Materialize a ``baseline_record`` from validated ``run.baseline`` config at run creation."""
    if not baseline_cfg:
        return None
    label = baseline_cfg.get("label")
    if "metrics" in baseline_cfg:
        return baseline_record(label, baseline_cfg["metrics"], at=at)
    if "file" in baseline_cfg:
        root = project_dir.resolve()
        rel = Path(str(baseline_cfg["file"]))
        target = (rel if rel.is_absolute() else (root / rel)).resolve()
        if not target.is_relative_to(root) or target.is_symlink() or not target.is_file():
            raise ValueError(f"run.baseline.file must be a regular file inside project_dir: {baseline_cfg['file']!r}")
        payload = json.loads(target.read_text(encoding="utf-8-sig"))
        inferred_label = label or (
            payload.get("label") if isinstance(payload, Mapping) and isinstance(payload.get("label"), str) else None
        )
        metrics = _extract_metrics_from_json_payload(payload)
        return baseline_record(inferred_label or f"基线：{rel.as_posix()}", metrics, at=at)
    if "from_run" in baseline_cfg:
        prior = _resolve_baseline_from_prior_run(runs_root, str(baseline_cfg["from_run"]))
        return baseline_record(label or prior["label"], prior["metrics"], at=at)
    return None


__all__ = [
    "BASELINE_FILE",
    "DEFAULT_BASELINE_LABEL",
    "baseline_record",
    "normalize_baseline_metrics",
    "read_baseline",
    "resolve_configured_baseline",
    "validate_baseline_config",
    "write_baseline",
]
