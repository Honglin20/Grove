"""Reading what an evaluation printed, and what the run's baseline asks of it
(``docs/status/2026-12-23-node-page-work-order.md`` §4.8, WP9).

Nothing here knows a command. An evaluation's output is a mapping of numbers; each metric is read in the unit
the run measures it in (``latency_ms`` of a ``latency_us`` reading is converted), and a candidate is judged
against the baseline the run started from.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from grove.api import ResolvedMetric, resolve_metric

from . import pareto

# What one role's rule is: the metric's name, the value to reach, which way is better, and where the value comes from
Rule = tuple[str, float, str, str]


def reading(flat: Mapping[str, Any], metric: str) -> ResolvedMetric | None:
    """``metric`` as the output reports it, in the unit its name asks for; ``None`` when it does not have it."""
    if not isinstance(flat, Mapping) or not str(metric).strip():
        return None
    return resolve_metric(flat, str(metric))


def read_metrics(
    arch: dict[str, Any],
    flat: Mapping[str, Any],
    p_metric: str,
    s_metric: str,
    *,
    stage: str = "probe",
) -> dict[str, float | None]:
    """Read what one evaluation printed into an architecture's numbers, each in the unit the run measures it in.

    What comes back is ``{"primary", "secondary", "params", "latency", "proxy"}``. A number that had to be
    converted from another unit is remembered in ``arch["converted_from"]``, so that its node can say so. The
    proxy score is the probe's to set; a training run leaves it as the probe read it.
    """
    params_v = pareto.finite_float(flat.get("params"))
    latency = reading(flat, "latency_ms")
    lat_v = latency.value if latency is not None else None
    primary = reading(flat, p_metric)
    raw_prx = pareto.finite_float(flat.get("proxy_score"))
    if raw_prx is None and stage == "probe" and primary is not None:
        raw_prx = primary.value
    proxy_v = float(raw_prx if raw_prx is not None else 0.0)
    # ``latency`` names no unit: it is the latency as read, in milliseconds
    secondary = None if s_metric == "latency" else reading(flat, s_metric)
    sec_v = secondary.value if secondary is not None else None
    if s_metric == "latency":
        sec_v = lat_v
    elif sec_v is None and s_metric == "params":
        sec_v = params_v
    elif sec_v is None and s_metric == "latency_ms":
        sec_v = lat_v
    elif sec_v is None and s_metric == p_metric:
        sec_v = float(arch.get("order") or 0)

    arch["params"] = int(params_v) if (params_v is not None and params_v.is_integer()) else params_v
    arch["latency_ms"] = lat_v
    if stage == "probe":
        arch["proxy_score"] = proxy_v
    if sec_v is not None:
        arch["secondary_val"] = sec_v
    arch["converted_from"] = {
        role: found.key
        for role, found in (("primary", primary), ("secondary", secondary), ("latency", latency))
        if found is not None and found.converted
    }
    return {
        "primary": primary.value if primary is not None else None,
        "secondary": sec_v,
        "params": params_v,
        "latency": lat_v,
        "proxy": proxy_v,
    }


def target_rules(
    baseline: Mapping[str, Any] | None,
    inputs: Mapping[str, Any],
    p_metric: str,
    p_dir: str,
    s_metric: str,
    s_dir: str,
) -> dict[str, Rule]:
    """What a candidate has to reach, from the run's baseline: ``{role: (metric, target, direction, why)}``.

    The primary metric may not fall below the baseline (``primary_must_hold``); the secondary has to reach the
    baseline's times ``secondary_target_ratio``. Nothing is required of a run that has no baseline.
    """
    if not isinstance(baseline, Mapping):
        return {}
    rules: dict[str, Rule] = {}
    base_pri = pareto.finite_float(baseline.get("primary"))
    if base_pri is not None and bool(inputs.get("primary_must_hold", True)):
        rules["primary"] = (p_metric, base_pri, p_dir, f"基线 {base_pri:.6g}")
    base_sec = pareto.finite_float(baseline.get("secondary"))
    ratio = float(inputs.get("secondary_target_ratio", 1.0))
    if base_sec is not None and s_metric != p_metric and ratio > 0:
        why = f"基线 {base_sec:.6g}" + (f" × {ratio:g}" if ratio != 1.0 else "")
        rules["secondary"] = (s_metric, base_sec * ratio, s_dir, why)
    return rules


def target_violations(rules: Mapping[str, Rule], read: Mapping[str, Any]) -> list[str]:
    """Where an evaluation's primary and secondary metrics miss what the baseline asks of them."""
    out: list[str] = []
    for role, (metric, target, direction, why) in rules.items():
        value = read.get(role)
        if value is None:
            continue
        if (direction == "min" and value > target) or (direction == "max" and value < target):
            word = "低于" if direction == "max" else "高于"
            if role == "primary":
                out.append(f"{metric} {value:.6g} {word}{why}")
            else:
                out.append(f"{metric} {value:.6g} {word}目标 {target:.6g}（{why}）")
    return out


def targets_text(baseline: Mapping[str, Any] | None) -> str:
    """The baseline as a line of what it measured, for whoever is told what to reach."""
    if not isinstance(baseline, Mapping):
        return ""
    out = []
    for role, label in (("primary", "primary"), ("secondary", "secondary")):
        value = pareto.finite_float(baseline.get(role))
        if value is not None:
            out.append(f"{label}={value:.6g}")
    return ", ".join(out)


__all__ = [
    "Rule",
    "read_metrics",
    "reading",
    "target_rules",
    "target_violations",
    "targets_text",
]
