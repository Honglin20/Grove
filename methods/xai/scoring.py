"""Academic NMSE/dB conversion, Occam's Razor MDL utility, and multi-objective Pareto math for XAI."""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from typing import Any

_LINEAR_FLOOR: float = 1e-15


def is_num(val: Any) -> bool:
    """Return True if ``val`` is a finite int or float (excluding booleans)."""
    if isinstance(val, bool) or not isinstance(val, (int, float)):
        return False
    return math.isfinite(float(val))


def orient(val: float, direction: str) -> float:
    """Orient raw metric so larger values are always better."""
    return -float(val) if direction == "min" else float(val)


def detect_metric_scale(metric_name: str, scale_cfg: str, sample_val: float | None = None) -> str:
    """Resolve effective metric scale ('linear_nmse', 'db', or 'generic')."""
    if scale_cfg in ("linear_nmse", "db", "generic"):
        return scale_cfg
    lower = (metric_name or "").strip().lower()
    if lower.endswith("_db") or "db" in lower.split("_"):
        return "db"
    if sample_val is not None and is_num(sample_val) and float(sample_val) < 0.0:
        return "db"
    if any(tok in lower for tok in ("nmse", "mse", "err", "ber", "bler", "loss")) and (
        sample_val is None or (is_num(sample_val) and float(sample_val) >= 0.0)
    ):
        return "linear_nmse"
    return "generic"


def to_db(val: Any, scale: str) -> float | None:
    """Convert raw metric to academic dB scale when meaningful."""
    if not is_num(val):
        return None
    fv = float(val)
    if scale == "db":
        return fv
    if scale == "linear_nmse":
        if fv < 0.0:
            return fv
        return 10.0 * math.log10(max(fv, _LINEAR_FLOOR))
    return None


def gain_db(
    cand_val: Any,
    ref_val: Any,
    *,
    direction: str,
    scale: str,
) -> float | None:
    """Compute signed gain in dB of ``cand_val`` over ``ref_val`` (> 0 always means improvement)."""
    if not (is_num(cand_val) and is_num(ref_val)):
        return None
    cv, rv = float(cand_val), float(ref_val)
    if scale == "db":
        return (rv - cv) if direction == "min" else (cv - rv)
    if scale == "linear_nmse":
        if cv >= 0.0 and rv >= 0.0:
            ratio = max(rv, _LINEAR_FLOOR) / max(cv, _LINEAR_FLOOR)
            raw_db = 10.0 * math.log10(ratio)
            return raw_db if direction == "min" else -raw_db
        return (rv - cv) if direction == "min" else (cv - rv)
    if cv > 0.0 and rv > 0.0:
        ratio = (rv / cv) if direction == "min" else (cv / rv)
        return 10.0 * math.log10(max(ratio, _LINEAR_FLOOR))
    return orient(cv, direction) - orient(rv, direction)


def is_better(
    cand_val: Any,
    ref_val: Any,
    *,
    direction: str,
    eps: float = 1e-12,
) -> bool:
    """Return True if ``cand_val`` strictly beats ``ref_val`` along ``direction``."""
    if not is_num(cand_val):
        return False
    if not is_num(ref_val):
        return True
    return orient(float(cand_val), direction) > orient(float(ref_val), direction) + eps


def is_significant_gain(
    cand_val: Any,
    ref_val: Any,
    *,
    direction: str,
    scale: str,
    min_gain_db: float,
) -> bool:
    """Return True if ``cand_val`` achieves a meaningful jump over ``ref_val``.

    Preserves exact ``gain_db >= min_gain_db`` semantics for ``linear_nmse`` and ``db`` scales,
    while properly recognizing error-rate reduction and relative jumps on bounded/signed ``generic`` metrics.
    """
    if not is_better(cand_val, ref_val, direction=direction):
        return False
    if not is_num(ref_val):
        return True
    if scale in ("linear_nmse", "db"):
        g_db = gain_db(cand_val, ref_val, direction=direction, scale=scale)
        return g_db is not None and g_db >= min_gain_db
    cv, rv = float(cand_val), float(ref_val)
    if direction == "max" and 0.0 <= rv < 1.0 and 0.0 <= cv <= 1.0:
        err_gain_db = 10.0 * math.log10(max(1.0 - rv, _LINEAR_FLOOR) / max(1.0 - cv, _LINEAR_FLOOR))
        return err_gain_db >= min_gain_db or (cv - rv) >= 0.005
    g_db = gain_db(cv, rv, direction=direction, scale=scale)
    if g_db is not None and cv > 0.0 and rv > 0.0 and g_db >= min_gain_db:
        return True
    rel_thresh = max(10.0 ** (min_gain_db / 10.0) - 1.0, 0.01)
    return abs(cv - rv) / max(abs(rv), 1e-6) >= rel_thresh


def mdl_score(
    raw_val: float,
    *,
    base_val: float | None,
    direction: str,
    scale: str,
    n_white_params: int = 0,
) -> float:
    """Compute purely result-oriented accuracy score (dB gain when available; zero constant-count penalty)."""
    _ = n_white_params
    if base_val is not None and is_num(base_val):
        g_db = gain_db(raw_val, base_val, direction=direction, scale=scale)
        return float(g_db) if g_db is not None else orient(raw_val, direction)
    db_v = to_db(raw_val, scale)
    return (-db_v if direction == "min" else db_v) if db_v is not None else orient(raw_val, direction)


def pareto_front_ids(
    items: Sequence[Mapping[str, Any]],
    *,
    x_key: str = "x",
    y_key: str = "y",
    x_dir: str = "min",
    y_dir: str = "min",
) -> set[str]:
    """Return IDs on the 2D non-dominated Pareto frontier."""
    valid = [it for it in items if it.get("id") and is_num(it.get(x_key)) and is_num(it.get(y_key))]
    front: set[str] = set()
    for a in valid:
        ax = orient(float(a[x_key]), x_dir)
        ay = orient(float(a[y_key]), y_dir)
        dominated = False
        for b in valid:
            if b["id"] == a["id"]:
                continue
            bx = orient(float(b[x_key]), x_dir)
            by = orient(float(b[y_key]), y_dir)
            if bx >= ax - 1e-12 and by >= ay - 1e-12 and (bx > ax + 1e-12 or by > ay + 1e-12):
                dominated = True
                break
        if not dominated:
            front.add(str(a["id"]))
    return front
