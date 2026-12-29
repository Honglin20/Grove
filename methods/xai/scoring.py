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


def complexity_index(n_white_params: int, ast_nodes: int) -> float:
    """Compute smooth white-box description length index combining explicit constants and AST size."""
    p_term = float(max(0, int(n_white_params)))
    ast_term = math.log2(float(max(1, int(ast_nodes))) + 1.0)
    return round(p_term + 0.75 * ast_term, 4)


def mdl_score(
    raw_val: float,
    *,
    base_val: float | None,
    direction: str,
    scale: str,
    n_white_params: int = 0,
    ast_nodes: int = 40,
) -> float:
    """Compute accuracy-first MDL score (dB gain when available, with mild Occam parsimony tie-break)."""
    if base_val is not None and is_num(base_val):
        g_db = gain_db(raw_val, base_val, direction=direction, scale=scale)
        primary = float(g_db) if g_db is not None else orient(raw_val, direction)
    else:
        db_v = to_db(raw_val, scale)
        primary = (-db_v if direction == "min" else db_v) if db_v is not None else orient(raw_val, direction)
    penalty = 0.006 * complexity_index(n_white_params, ast_nodes)
    return primary - penalty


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


def cosine_similarity(vec_a: Mapping[str, Any], vec_b: Mapping[str, Any], keys: Sequence[str]) -> float:
    """Compute cosine similarity between two operator profile dicts across ``keys``."""
    dot = 0.0
    na = 0.0
    nb = 0.0
    for k in keys:
        va = float(vec_a.get(k, 0.0)) if is_num(vec_a.get(k)) else 0.0
        vb = float(vec_b.get(k, 0.0)) if is_num(vec_b.get(k)) else 0.0
        dot += va * vb
        na += va * va
        nb += vb * vb
    if na <= 1e-12 or nb <= 1e-12:
        return 0.0
    return max(0.0, min(1.0, dot / (math.sqrt(na) * math.sqrt(nb))))
