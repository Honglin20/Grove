"""BlockFit scoring: orientation, latency tiers, distance-to-acceptance d, Pareto, promotion, acceptance.

Every number used here comes from script outputs (training metrics, measured block latency).
This module only combines them; it never invents a score.
"""

from __future__ import annotations

import math
from collections.abc import Iterable, Mapping, Sequence
from typing import Any

LN_STEP = math.log(1.1)
STONE_FACTOR = 1.3


def is_num(x: Any) -> bool:
    return isinstance(x, (int, float)) and not isinstance(x, bool) and math.isfinite(float(x))


def gain(value: float, base: float, direction: str) -> float:
    """Improvement of ``value`` over ``base`` in metric units; positive is better."""
    return float(base) - float(value) if direction == "min" else float(value) - float(base)


def mean(values: Iterable[float]) -> float | None:
    vals = [float(v) for v in values if is_num(v)]
    return sum(vals) / len(vals) if vals else None


def median(values: Iterable[float]) -> float | None:
    vals = sorted(float(v) for v in values if is_num(v))
    if not vals:
        return None
    mid = len(vals) // 2
    return vals[mid] if len(vals) % 2 else 0.5 * (vals[mid - 1] + vals[mid])


def better(a: float, b: float, direction: str) -> bool:
    return a < b if direction == "min" else a > b


# ---------------------------------------------------------------------------
# Latency tiers
# ---------------------------------------------------------------------------


def tier(latency: float | None, l_target: float | None, l_base: float | None) -> str:
    """A: meets target; B: faster than baseline; C: up to 1.3x baseline (stepping stone); D: too slow."""
    if not is_num(latency) or not is_num(l_base):
        return "?"
    lt = float(l_target) if is_num(l_target) else float(l_base)
    if latency <= lt:
        return "A"
    if latency <= l_base:
        return "B"
    if latency <= STONE_FACTOR * l_base:
        return "C"
    return "D"


TIER_TEXT = {
    "A": "tier A (meets the latency target)",
    "B": "tier B (faster than baseline, target not met yet)",
    "C": "tier C (slower than baseline: stepping stone only)",
    "D": "tier D (more than 1.3x baseline latency: not trained, must slim down)",
    "?": "tier unknown (latency not measured yet)",
}


# ---------------------------------------------------------------------------
# Gain estimate and distance d
# ---------------------------------------------------------------------------


def gain_estimate(cand: Mapping[str, Any], kappa: float) -> tuple[float | None, str]:
    """Best available accuracy-gain estimate (metric units) and its source rung."""
    if is_num(cand.get("gain_full")):
        return float(cand["gain_full"]), "full"
    if is_num(cand.get("gain2")):
        return float(cand["gain2"]) * float(kappa), "r2"
    if is_num(cand.get("gain1")):
        return float(cand["gain1"]), "r1"
    return None, ""


def sigma_for(source: str, protocol: Mapping[str, Any]) -> float:
    r1 = float((protocol.get("rung1") or {}).get("sigma") or 0.0)
    r2 = float((protocol.get("rung2") or {}).get("sigma") or 0.0)
    s = (r1 or r2) if source == "r1" else (r2 or r1)
    return max(s, 1e-9)


def distance(g: float | None, latency: float | None, need: float, sigma: float, l_target: float | None) -> float | None:
    """d = accuracy gap in noise units + latency gap in 10% steps. d == 0 means inside the acceptance box."""
    if g is None or not is_num(latency) or not is_num(l_target) or l_target <= 0:
        return None
    acc_gap = max(0.0, float(need) - float(g)) / max(sigma, 1e-9)
    lat_gap = max(0.0, math.log(float(latency) / float(l_target))) / LN_STEP
    return round(acc_gap + lat_gap, 4)


def distance_parts(
    g: float | None, latency: float | None, need: float, sigma: float, l_target: float | None
) -> tuple[float, float]:
    if g is None or not is_num(latency) or not is_num(l_target) or l_target <= 0:
        return (float("nan"), float("nan"))
    acc_gap = max(0.0, float(need) - float(g))
    lat_gap = max(0.0, float(latency) / float(l_target) - 1.0)
    return acc_gap, lat_gap


# ---------------------------------------------------------------------------
# Pareto and step direction
# ---------------------------------------------------------------------------


def dominates(a: tuple[float, float], b: tuple[float, float], tol_lat: float = 0.0, tol_g: float = 0.0) -> bool:
    """(latency, gain): a dominates b if not worse on both and strictly better on one (beyond tolerances)."""
    la, ga = a
    lb, gb = b
    not_worse = la <= lb * (1.0 + tol_lat) and ga >= gb - tol_g
    strictly = la < lb * (1.0 - tol_lat) or ga > gb + tol_g
    return not_worse and strictly


def pareto_ids(points: Mapping[str, tuple[float, float]]) -> list[str]:
    ids = []
    for pid, p in points.items():
        if not any(dominates(q, p) for qid, q in points.items() if qid != pid):
            ids.append(pid)
    return sorted(ids, key=lambda i: points[i][0])


def step_direction(child: tuple[float, float], parent: tuple[float, float], sigma: float) -> str:
    """forward: child dominates parent; backward: parent dominates child; sideways otherwise."""
    tol_g = 0.5 * sigma
    if dominates(child, parent, tol_lat=0.02, tol_g=tol_g):
        return "forward"
    if dominates(parent, child, tol_lat=0.02, tol_g=tol_g):
        return "backward"
    return "sideways"


# ---------------------------------------------------------------------------
# Promotion rules
# ---------------------------------------------------------------------------


def promote_to_rung2(
    cid: str,
    pool: Mapping[str, Mapping[str, Any]],
    sigma1: float,
    slow_categories: Sequence[str],
    promoted_slow: int,
    promoted_total: int,
    d_of: Mapping[str, float | None],
) -> tuple[bool, str]:
    """Rung1 -> rung2 promotion; returns (promote, reason)."""
    c = pool[cid]
    if c.get("tier") == "D" or not is_num(c.get("gain1")) or not is_num(c.get("latency")):
        return False, "not eligible"
    lat, g1 = float(c["latency"]), float(c["gain1"])
    dominated = any(
        is_num(o.get("gain1"))
        and is_num(o.get("latency"))
        and float(o["latency"]) <= lat
        and float(o["gain1"]) >= g1 + sigma1
        for oid, o in pool.items()
        if oid != cid
    )
    if not dominated:
        return True, "within 1 sigma of the rung1 Pareto front"
    ds = sorted(v for v in d_of.values() if is_num(v))
    my_d = d_of.get(cid)
    if ds and is_num(my_d):
        cut = ds[max(0, math.ceil(len(ds) / 3) - 1)]
        if my_d <= cut:
            return True, "top third by distance d"
    z = g1 / max(sigma1, 1e-9)
    slow_cap = max(1, int(0.1 * max(promoted_total, 1)))
    if str(c.get("category") or "") in set(slow_categories) and z >= -1.0 and promoted_slow < slow_cap:
        return True, "slow-start category quota"
    return False, "dominated by more than 1 sigma and not in the top third by d"


def full_priority(
    cand: Mapping[str, Any],
    r2_pool: Mapping[str, Mapping[str, Any]],
    need_r2: float,
    kappa: float,
    l_base: float,
) -> int:
    """1 = predicted to pass acceptance; 2 = extends the rung2 Pareto front with positive gain; 0 = no."""
    g2 = cand.get("gain2")
    if not is_num(g2) or not is_num(cand.get("latency")):
        return 0
    if float(g2) * kappa >= need_r2 and cand.get("tier") == "A":
        return 1
    if float(g2) <= 0:
        return 0
    me = (float(cand["latency"]), float(g2))
    others = [
        (float(o["latency"]), float(o["gain2"]))
        for oid, o in r2_pool.items()
        if oid != cand.get("id") and is_num(o.get("gain2")) and is_num(o.get("latency"))
    ]
    others.append((float(l_base), 0.0))
    if any(dominates(o, me) for o in others):
        return 0
    return 2


# ---------------------------------------------------------------------------
# Pre-training review gate & final acceptance
# ---------------------------------------------------------------------------


def review_passes_gate(review: Mapping[str, Any] | None, min_novelty: int = 3) -> tuple[bool, str]:
    """Verify pre-training design review passes physics fidelity, business-context fit, and minimum novelty."""
    if not isinstance(review, Mapping):
        return True, ""
    comment = str(review.get("comment") or "").strip()
    suffix = f" ({comment})" if comment else ""
    if str(review.get("verdict") or "pass").lower() == "reject":
        return False, f"rejected by pre-training review{suffix}"
    if review.get("physics_ok") is False:
        return False, f"code diff does not implement claimed mechanism{suffix}"
    if review.get("business_fit") is False:
        return False, f"design is not grounded in excavated business context{suffix}"
    nov = review.get("novelty")
    if is_num(nov) and int(float(nov)) < int(min_novelty):
        return False, f"business-grounded novelty {int(float(nov))} < required {int(min_novelty)}{suffix}"
    return True, ""


def best_baseline_full(full: Mapping[str, Mapping[str, Any]], direction: str) -> tuple[float | None, str | None]:
    """Best 2-seed mean among baseline full-training variants (lr scales)."""
    best: tuple[float | None, str | None] = (None, None)
    for lr, seeds in full.items():
        vals = [float(v) for v in (seeds or {}).values() if is_num(v)]
        if len(vals) < 2:
            continue
        m = sum(vals) / len(vals)
        if best[0] is None or better(m, best[0], direction):
            best = (m, lr)
    return best


def acceptance(
    cand: Mapping[str, Any],
    base_mean: float | None,
    need_full: float,
    l_target: float | None,
    direction: str,
    min_novelty: int = 3,
) -> dict[str, Any]:
    """Hard acceptance: business-grounded novelty + full-data 2-seed metric gain >= need_full + latency <= l_target."""
    seeds = [float(v) for v in (cand.get("full") or {}).values() if is_num(v)]
    reasons: list[str] = []
    out: dict[str, Any] = {"accepted": False, "reasons": reasons}
    if base_mean is None:
        reasons.append("baseline full training not finished")
        return out
    if len(seeds) < 2:
        reasons.append("needs 2 full-training seeds")
        return out
    m = sum(seeds) / len(seeds)
    g_mean = gain(m, base_mean, direction)
    out.update(
        {"mean": m, "gain": g_mean, "base_mean": base_mean, "need": need_full, "mech_status": cand.get("mech_status")}
    )
    ok = True
    rv_ok, rv_reason = review_passes_gate(cand.get("review"), min_novelty=min_novelty)
    if not rv_ok:
        ok = False
        reasons.append(rv_reason)
    if g_mean < need_full:
        ok = False
        reasons.append(f"mean gain {g_mean:.4g} < required {need_full:.4g}")
    worst = min(gain(v, base_mean, direction) for v in seeds)
    if worst < 0:
        ok = False
        reasons.append(f"one seed is worse than the baseline mean (gain {worst:.4g})")
    lat = cand.get("latency")
    if not is_num(lat) or not is_num(l_target) or float(lat) > float(l_target):
        ok = False
        reasons.append(f"block latency {lat} > target {l_target}")
    out["accepted"] = ok
    return out


def kappa_value(protocol: Mapping[str, Any], observations: Sequence[float]) -> float:
    obs = [float(x) for x in observations if is_num(x)]
    k = (median(obs) or 1.0) if len(obs) >= 2 else float(protocol.get("kappa") or 1.0)
    return max(0.2, min(1.5, k))
