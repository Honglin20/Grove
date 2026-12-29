"""Pure statistical ranking, prospective pre-registration scoring, and wireless per-case variance decomposition."""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from typing import Any


def is_num(val: Any) -> bool:
    """Return True iff ``val`` is a finite int or float (excluding booleans)."""
    return not isinstance(val, bool) and isinstance(val, (int, float)) and math.isfinite(float(val))


def orient(val: float, direction: str) -> float:
    """Map ``val`` so higher always means better performance."""
    return -float(val) if direction == "min" else float(val)


def average_ranks(values: Sequence[float]) -> list[float]:
    """Compute 1-based tie-averaged ranks in ascending order."""
    n = len(values)
    indexed = sorted(enumerate(float(v) for v in values), key=lambda x: x[1])
    ranks = [0.0] * n
    i = 0
    while i < n:
        j = i + 1
        while j < n and abs(indexed[j][1] - indexed[i][1]) <= 1e-12:
            j += 1
        avg_rank = 0.5 * (i + 1 + j)
        for k in range(i, j):
            ranks[indexed[k][0]] = avg_rank
        i = j
    return ranks


def spearman_rho(xs: Sequence[float], ys: Sequence[float]) -> float | None:
    """Compute tie-aware Spearman rank correlation in [-1, 1], or None when undefined."""
    if len(xs) != len(ys) or len(xs) < 2:
        return None
    rx = average_ranks(xs)
    ry = average_ranks(ys)
    mx = sum(rx) / len(rx)
    my = sum(ry) / len(ry)
    num = sum((a - mx) * (b - my) for a, b in zip(rx, ry, strict=True))
    dx = sum((a - mx) ** 2 for a in rx)
    dy = sum((b - my) ** 2 for b in ry)
    denom = math.sqrt(dx * dy)
    if denom <= 1e-12:
        return None
    return max(-1.0, min(1.0, num / denom))


def _pair_counts(xs: Sequence[float], ys: Sequence[float]) -> tuple[int, int, int, int]:
    conc = disc = tx = ty = 0
    n = len(xs)
    for i in range(n):
        for j in range(i + 1, n):
            dx = float(xs[i]) - float(xs[j])
            dy = float(ys[i]) - float(ys[j])
            x_tie = abs(dx) <= 1e-12
            y_tie = abs(dy) <= 1e-12
            if x_tie and y_tie:
                continue
            if x_tie:
                tx += 1
            elif y_tie:
                ty += 1
            elif dx * dy > 0.0:
                conc += 1
            else:
                disc += 1
    return conc, disc, tx, ty


def kendall_tau(xs: Sequence[float], ys: Sequence[float]) -> float | None:
    """Compute tie-aware Kendall tau-b rank correlation in [-1, 1], or None when undefined."""
    if len(xs) != len(ys) or len(xs) < 2:
        return None
    conc, disc, tx, ty = _pair_counts(xs, ys)
    denom = math.sqrt((conc + disc + tx) * (conc + disc + ty))
    if denom <= 1e-12:
        return None
    return max(-1.0, min(1.0, (conc - disc) / denom))


def pairwise_concordance(xs: Sequence[float], ys: Sequence[float]) -> tuple[float | None, int, int]:
    """Return ``(accuracy, concordant_pairs, total_decisive_pairs)``."""
    if len(xs) != len(ys) or len(xs) < 2:
        return None, 0, 0
    conc, disc, _, _ = _pair_counts(xs, ys)
    total = conc + disc
    return ((conc / total) if total > 0 else None), conc, total


def _top_weights(values: Sequence[float], k: int) -> list[float]:
    """Selection probability for each item when ties at the cutoff are broken uniformly."""
    cutoff = sorted(values, reverse=True)[k - 1]
    above = sum(v > cutoff + 1e-12 for v in values)
    tied = sum(abs(v - cutoff) <= 1e-12 for v in values)
    share = (k - above) / tied
    return [share if abs(v - cutoff) <= 1e-12 else float(v > cutoff) for v in values]


def top_k_recall(
    proxy_oriented: Sequence[float],
    sim_oriented: Sequence[float],
    *,
    k: int = 3,
) -> float | None:
    """Fraction of true top-k simulation models captured inside the proxy's top-k selections."""
    n = len(proxy_oriented)
    if n != len(sim_oriented) or n < 2:
        return None
    k_eff = min(max(1, k), max(1, (n + 1) // 2))
    true_top = _top_weights(sim_oriented, k_eff)
    pred_top = _top_weights(proxy_oriented, k_eff)
    return sum(t * p for t, p in zip(true_top, pred_top, strict=True)) / k_eff


def top_1_regret(
    proxy_oriented: Sequence[float],
    sim_raw: Sequence[float],
    *,
    sim_direction: str,
) -> float | None:
    """Simulation performance regret (>= 0) of picking the proxy's #1 model versus the true best."""
    if len(proxy_oriented) != len(sim_raw) or not sim_raw:
        return None
    sim_or = [orient(v, sim_direction) for v in sim_raw]
    best = max(sim_or)
    weights = _top_weights(proxy_oriented, 1)
    return sum(w * (best - v) for w, v in zip(weights, sim_or, strict=True))


def _prospective_pair_stats(
    px: Sequence[float], sy: Sequence[float], preregistered: Sequence[int]
) -> tuple[float | None, int, int]:
    """Diagnostic only. An earlier comparison point can have a retrospective score."""
    conc = total = 0
    for i in preregistered:
        for j in range(i):
            dp, ds = px[i] - px[j], sy[i] - sy[j]
            if abs(dp) > 1e-12 and abs(ds) > 1e-12:
                total += 1
                if dp * ds > 0.0:
                    conc += 1
    pair_acc = (conc / total) if total > 0 else None
    return pair_acc, conc, total


def evaluate_proxy_stats(
    proxy: Mapping[str, Any],
    sim_models: Sequence[Mapping[str, Any]],
    *,
    sim_direction: str,
    min_prospective: int = 4,
) -> dict[str, Any]:
    """Use the preregistered shortlist for promotion. Report whole-pool ranks as diagnostics."""
    pid = str(proxy["id"])
    p_dir = str(proxy.get("direction") or "max")
    scores = proxy.get("scores") or {}
    px: list[float] = []
    sy_raw: list[float] = []
    preregistered: list[int] = []
    for m in sim_models:
        if not is_num(m.get("sim_gain")):
            continue
        score = (m.get("prereg") or {}).get(pid)
        if is_num(score):
            preregistered.append(len(px))
        else:
            score = scores.get(m["id"])
            if not is_num(score):
                continue
        px.append(orient(score, p_dir))
        sy_raw.append(float(m["sim_gain"]))
    sy = [orient(v, sim_direction) for v in sy_raw]

    hist_tau = kendall_tau(px, sy)
    hist_rho = spearman_rho(px, sy)
    hist_pair, h_conc, h_tot = pairwise_concordance(px, sy)
    p_n = len(preregistered)
    p_x = [px[i] for i in preregistered]
    p_y = [sy[i] for i in preregistered]
    recall3 = top_k_recall(p_x, p_y, k=3)
    regret1 = top_1_regret(p_x, p_y, sim_direction="max") if p_n >= 2 else None
    p_tau = kendall_tau(p_x, p_y)
    p_pair, p_conc, p_tot = _prospective_pair_stats(px, sy, preregistered)

    eff_corr = p_tau if (p_tau is not None and p_n >= 3) else hist_tau
    if p_n >= min_prospective and recall3 is not None and recall3 >= 0.8:
        tier = "verified"
    elif recall3 is not None and recall3 > min(3, (p_n + 1) // 2) / p_n:
        tier = "promising"
    else:
        tier = "calibrating"

    return {
        "evaluated_n": len(px),
        "hist_tau": hist_tau,
        "hist_spearman": hist_rho,
        "hist_pair_acc": hist_pair,
        "hist_pairs": [h_conc, h_tot],
        "top3_recall": recall3,
        "top1_regret": regret1,
        "prospective_n": p_n,
        "prospective_pair_acc": p_pair,
        "prospective_pairs": [p_conc, p_tot],
        "prospective_tau": p_tau,
        "effective_corr": eff_corr,
        "tier": tier,
    }


def case_variance_shares(sim_models: Sequence[Mapping[str, Any]], *, sim_direction: str) -> list[dict[str, Any]]:
    """Decompose wireless simulation cases by variance share and correlation with total simulation gain."""
    case_names: list[str] = []
    seen: set[str] = set()
    for m in sim_models:
        cases = m.get("cases")
        if isinstance(cases, Mapping):
            for k, v in cases.items():
                if is_num(v) and str(k) not in seen:
                    seen.add(str(k))
                    case_names.append(str(k))
    if not case_names:
        return []

    rows: list[dict[str, Any]] = []
    total_var = 0.0
    for cname in case_names:
        pts = [
            (float(m["cases"][cname]), orient(float(m["sim_gain"]), sim_direction))
            for m in sim_models
            if isinstance(m.get("cases"), Mapping) and is_num(m["cases"].get(cname)) and is_num(m.get("sim_gain"))
        ]
        if not pts:
            continue
        vals = [p[0] for p in pts]
        mean_v = sum(vals) / len(vals)
        var_v = sum((v - mean_v) ** 2 for v in vals) / len(vals) if len(vals) >= 2 else 0.0
        total_var += var_v
        corr = spearman_rho([orient(v, sim_direction) for v in vals], [p[1] for p in pts]) if len(pts) >= 2 else None
        rows.append(
            {
                "case": cname,
                "count": len(vals),
                "mean": mean_v,
                "std": math.sqrt(var_v),
                "var": var_v,
                "corr_with_total": corr,
            }
        )

    for r in rows:
        r["variance_share"] = (r["var"] / total_var) if total_var > 1e-12 else (1.0 / len(rows))
        r.pop("var", None)
    rows.sort(key=lambda r: -float(r["variance_share"]))
    return rows


def rank_inversion_pairs(
    sim_models: Sequence[Mapping[str, Any]],
    *,
    train_direction: str,
    sim_direction: str,
    limit: int = 5,
) -> list[dict[str, Any]]:
    """Find sharpest Train-vs-Sim rank inversions (Model A beats B in train, yet B beats A in real sim)."""
    valid = [m for m in sim_models if is_num(m.get("train_val")) and is_num(m.get("sim_gain"))]
    inversions: list[dict[str, Any]] = []
    for i in range(len(valid)):
        for j in range(i + 1, len(valid)):
            a, b = valid[i], valid[j]
            ta = orient(float(a["train_val"]), train_direction)
            tb = orient(float(b["train_val"]), train_direction)
            sa = orient(float(a["sim_gain"]), sim_direction)
            sb = orient(float(b["sim_gain"]), sim_direction)
            if (ta - tb) * (sa - sb) < -1e-12:
                hi_t, lo_t = (a, b) if ta > tb else (b, a)
                severity = abs(ta - tb) * abs(sa - sb)
                inversions.append(
                    {
                        "train_winner": str(hi_t["id"]),
                        "sim_winner": str(lo_t["id"]),
                        "train_vals": [float(hi_t["train_val"]), float(lo_t["train_val"])],
                        "sim_gains": [float(hi_t["sim_gain"]), float(lo_t["sim_gain"])],
                        "severity": severity,
                    }
                )
    inversions.sort(key=lambda x: -float(x["severity"]))
    return inversions[:limit]


__all__ = [
    "average_ranks",
    "case_variance_shares",
    "evaluate_proxy_stats",
    "is_num",
    "kendall_tau",
    "orient",
    "pairwise_concordance",
    "rank_inversion_pairs",
    "spearman_rho",
    "top_1_regret",
    "top_k_recall",
]
