"""Rank agreement between a surrogate and the simulator it imitates.

Pure Python, no third-party dependency, so the same definitions run inside the
official scoring process and in every Explorer's private trials. Rows are
scoring units: one simulator output per (split, case, algorithm, optional keys).
Fine-grained step or seed rows can be averaged into units with ``unit_keys``.
"""

from __future__ import annotations

import csv
import math
from collections.abc import Iterable, Mapping, Sequence
from typing import Any

DEFAULT_WEIGHTS: dict[str, float] = {
    "global_spearman": 0.4,
    "case_kendall_mean": 0.3,
    "case_kendall_p10": 0.1,
    "algo_spearman_min": 0.1,
    "top1_hit": 0.1,
}

METRICS = (
    "global_spearman",
    "global_kendall",
    "case_kendall_mean",
    "case_kendall_p10",
    "case_spearman_mean",
    "algo_spearman_mean",
    "algo_spearman_min",
    "pair_acc",
    "top1_hit",
    "regret",
    "mae",
    "mape",
    "r2",
)


# ---------------------------------------------------------------- correlation


def _ranks(values: Sequence[float]) -> list[float]:
    """Average ranks (1-based) with ties sharing the mean rank."""
    order = sorted(range(len(values)), key=values.__getitem__)
    ranks = [0.0] * len(values)
    i = 0
    while i < len(order):
        j = i
        while j + 1 < len(order) and values[order[j + 1]] == values[order[i]]:
            j += 1
        mean = (i + j) / 2 + 1
        for k in range(i, j + 1):
            ranks[order[k]] = mean
        i = j + 1
    return ranks


def pearson(x: Sequence[float], y: Sequence[float]) -> float | None:
    n = len(x)
    if n < 2:
        return None
    mx, my = sum(x) / n, sum(y) / n
    sxy = sum((a - mx) * (b - my) for a, b in zip(x, y, strict=True))
    sxx = sum((a - mx) ** 2 for a in x)
    syy = sum((b - my) ** 2 for b in y)
    if sxx <= 0 or syy <= 0:
        return None
    return max(-1.0, min(1.0, sxy / math.sqrt(sxx * syy)))


def spearman(x: Sequence[float], y: Sequence[float]) -> float | None:
    """Spearman rho with average ranks. None when either side is constant."""
    if len(x) < 2:
        return None
    return pearson(_ranks(x), _ranks(y))


def _tie_pairs(sorted_values: Iterable[Any]) -> int:
    total, run, prev, first = 0, 0, None, True
    for v in sorted_values:
        if not first and v == prev:
            run += 1
        else:
            total += run * (run + 1) // 2
            run = 0
        prev, first = v, False
    return total + run * (run + 1) // 2


def _inversions(seq: list[float]) -> int:
    """Strict inversions (i < j, seq[i] > seq[j]) by bottom-up merge sort."""
    n = len(seq)
    buf = list(seq)
    tmp = [0.0] * n
    inv = 0
    width = 1
    while width < n:
        for lo in range(0, n, 2 * width):
            mid, hi = min(lo + width, n), min(lo + 2 * width, n)
            i, j, k = lo, mid, lo
            while i < mid and j < hi:
                if buf[j] < buf[i]:
                    tmp[k] = buf[j]
                    inv += mid - i
                    j += 1
                else:
                    tmp[k] = buf[i]
                    i += 1
                k += 1
            tmp[k : k + mid - i] = buf[i:mid]
            k += mid - i
            tmp[k : k + hi - j] = buf[j:hi]
        buf, tmp = tmp, buf
        width *= 2
    return inv


def kendall(x: Sequence[float], y: Sequence[float]) -> float | None:
    """Kendall tau-b in O(n log n). None when either side is constant."""
    n = len(x)
    if n < 2:
        return None
    pairs = sorted(zip(x, y, strict=True))
    total = n * (n - 1) // 2
    x_ties = _tie_pairs(p[0] for p in pairs)
    xy_ties = _tie_pairs(pairs)
    swaps = _inversions([p[1] for p in pairs])
    y_ties = _tie_pairs(sorted(y))
    denom = (total - x_ties) * (total - y_ties)
    if denom <= 0:
        return None
    tau = (total - x_ties - y_ties + xy_ties - 2 * swaps) / math.sqrt(denom)
    return max(-1.0, min(1.0, tau))


def quantile(values: Sequence[float], q: float) -> float | None:
    if not values:
        return None
    s = sorted(values)
    pos = q * (len(s) - 1)
    lo = math.floor(pos)
    hi = min(lo + 1, len(s) - 1)
    return s[lo] + (s[hi] - s[lo]) * (pos - lo)


# ---------------------------------------------------------------- one target


def _pair_acc(true: Sequence[float], pred: Sequence[float], tol: float) -> tuple[int, int]:
    """Correctly ordered pairs among pairs whose true gap exceeds ``tol``."""
    good = seen = 0
    n = len(true)
    for i in range(n):
        for j in range(i + 1, n):
            gap = true[i] - true[j]
            if abs(gap) <= tol:
                continue
            seen += 1
            if (pred[i] - pred[j]) * gap > 0:
                good += 1
    return good, seen


def _algo_groups(rows: Sequence[Mapping[str, Any]]) -> dict[str, list[int]]:
    """Group units by algorithm, or by algorithm:unit when a single algorithm spans multiple action settings."""
    by_algo: dict[str, list[int]] = {}
    for i, r in enumerate(rows):
        by_algo.setdefault(str(r["algorithm"]), []).append(i)
    if len(by_algo) == 1 and any(r.get("unit") for r in rows):
        by_sub: dict[str, list[int]] = {}
        for i, r in enumerate(rows):
            label = f"{r['algorithm']}:{r['unit']}" if r.get("unit") else str(r["algorithm"])
            by_sub.setdefault(label, []).append(i)
        valid_sub = sum(
            len(idx) >= 2 and max(rows[i]["true"] for i in idx) > min(rows[i]["true"] for i in idx)
            for idx in by_sub.values()
        )
        if valid_sub >= 2:
            return by_sub
    return by_algo


def algo_spearmans(rows: Sequence[Mapping[str, Any]]) -> dict[str, float]:
    """Cross-case Spearman rho for every algorithm (or action setting in 1-algorithm datasets)."""
    out: dict[str, float] = {}
    for name, idx in _algo_groups(rows).items():
        t = [rows[i]["true"] for i in idx]
        if len(idx) < 2 or max(t) == min(t):
            continue
        rho = spearman(t, [rows[i]["pred"] for i in idx])
        out[name] = 0.0 if rho is None else rho
    return out


def _applicable(rows: Sequence[Mapping[str, Any]], values: Mapping[str, float | None]) -> set[str]:
    """Metrics that have non-degenerate ground truth on this dataset (distinct from constant-prediction 0s)."""
    if not rows:
        return set()
    true = [r["true"] for r in rows]
    avail = {"mae"}
    if len(rows) >= 2 and max(true) > min(true):
        avail |= {"global_spearman", "global_kendall", "r2"}
    if values.get("mape") is not None:
        avail.add("mape")
    if values.get("case_kendall_mean") is not None:
        avail |= {"case_kendall_mean", "case_kendall_p10", "case_spearman_mean", "top1_hit", "regret"}
    if values.get("pair_acc") is not None:
        avail.add("pair_acc")
    if values.get("algo_spearman_mean") is not None:
        avail |= {"algo_spearman_mean", "algo_spearman_min"}
    return avail


def target_metrics(
    rows: Sequence[Mapping[str, Any]],
    *,
    better: str = "max",
    tie_rel: float = 0.0,
    max_pair_group: int = 400,
) -> dict[str, float | None]:
    """All metrics for one target. Each row has ``case``, ``algorithm``, ``true`` and ``pred``."""
    true = [r["true"] for r in rows]
    pred = [r["pred"] for r in rows]
    out: dict[str, float | None] = dict.fromkeys(METRICS)
    if not rows:
        return out
    out["global_spearman"] = spearman(true, pred)
    out["global_kendall"] = kendall(true, pred)

    by_case: dict[str, list[int]] = {}
    for i, r in enumerate(rows):
        by_case.setdefault(str(r["case"]), []).append(i)

    case_tau, case_rho, hits, regrets = [], [], [], []
    good = seen = 0
    sign = 1.0 if better == "max" else -1.0
    for idx in by_case.values():
        t = [true[i] for i in idx]
        p = [pred[i] for i in idx]
        if len(idx) < 2 or max(t) == min(t):
            continue
        tau, rho = kendall(t, p), spearman(t, p)
        # A constant prediction inside a case carries no ordering: count it as zero agreement.
        case_tau.append(0.0 if tau is None else tau)
        case_rho.append(0.0 if rho is None else rho)
        best_true = max(sign * v for v in t)
        best_pred = max(sign * v for v in p)
        tied = [k for k, v in enumerate(p) if sign * v == best_pred]
        hits.append(sum(1.0 if sign * t[k] >= best_true else 0.0 for k in tied) / len(tied))
        regrets.append(sum((best_true - sign * t[k]) / (max(t) - min(t)) for k in tied) / len(tied))
        if len(idx) <= max_pair_group:
            g, s = _pair_acc(t, p, tie_rel * (max(t) - min(t)))
            good, seen = good + g, seen + s
    if case_tau:
        out["case_kendall_mean"] = sum(case_tau) / len(case_tau)
        out["case_kendall_p10"] = quantile(case_tau, 0.1)
        out["case_spearman_mean"] = sum(case_rho) / len(case_rho)
        out["top1_hit"] = sum(hits) / len(hits)
        out["regret"] = sum(regrets) / len(regrets)
    if seen:
        out["pair_acc"] = good / seen

    algo_map = algo_spearmans(rows)
    if algo_map:
        algo_rho = list(algo_map.values())
        out["algo_spearman_mean"] = sum(algo_rho) / len(algo_rho)
        out["algo_spearman_min"] = min(algo_rho)

    n = len(rows)
    err = [p - t for t, p in zip(true, pred, strict=True)]
    out["mae"] = sum(abs(e) for e in err) / n
    rel = [abs(e) / abs(t) for e, t in zip(err, true, strict=True) if t != 0]
    out["mape"] = sum(rel) / len(rel) if rel else None
    mean = sum(true) / n
    sst = sum((t - mean) ** 2 for t in true)
    out["r2"] = 1 - sum(e * e for e in err) / sst if sst > 0 else None
    return out


def composite(
    values: Mapping[str, float | None],
    weights: Mapping[str, float],
    applicable: set[str] | None = None,
) -> float:
    """Weighted sum. Constant predictions contribute zero; structurally absent groupings rescale positive weights."""
    if applicable is None:
        return float(sum(w * (values.get(k) or 0.0) for k, w in weights.items()))
    pos_total = sum(w for w in weights.values() if w > 0)
    pos_avail = sum(w for k, w in weights.items() if w > 0 and k in applicable)
    scale = pos_total / pos_avail if 0 < pos_avail < pos_total else 1.0
    return float(
        sum(
            (w * scale if w > 0 else w) * (values.get(k) or 0.0)
            for k, w in weights.items()
            if w <= 0 or k in applicable
        )
    )


# ---------------------------------------------------------------- whole file


def _number(raw: Any, where: str) -> float:
    try:
        value = float(raw)
    except (TypeError, ValueError) as error:
        raise ValueError(f"{where}: not a number: {raw!r}") from error
    if not math.isfinite(value):
        raise ValueError(f"{where}: non-finite value {raw!r}")
    return value


def read_rows(path: str) -> list[dict[str, str]]:
    with open(path, newline="", encoding="utf-8") as handle:
        return list(csv.DictReader(handle))


def score_rows(
    raw: Sequence[Mapping[str, Any]],
    *,
    targets: Sequence[str],
    target_better: Mapping[str, str] | None = None,
    unit_keys: Sequence[str] = (),
    weights: Mapping[str, float] | None = None,
    tie_rel: float = 0.0,
) -> dict[str, Any]:
    """Score prediction rows grouped by ``split``.

    Required columns: ``case``, ``algorithm``, ``true_<t>`` and ``pred_<t>`` for
    every target. ``split`` defaults to ``all``. With ``unit_keys``, rows sharing
    (split, case, algorithm, *unit_keys) are averaged into one scoring unit.
    """
    if not targets:
        raise ValueError("At least one target is required")
    weights = dict(weights or DEFAULT_WEIGHTS)
    target_better = dict(target_better or {})
    if raw:
        missing = {"case", "algorithm"} | {f"{p}_{t}" for t in targets for p in ("true", "pred")}
        missing |= set(unit_keys)
        missing -= set(raw[0])
        if missing:
            raise ValueError(f"Predictions lack columns: {sorted(missing)}")
    units: dict[tuple, dict[str, Any]] = {}
    for n, r in enumerate(raw):
        key = (r.get("split") or "all", str(r["case"]), str(r["algorithm"]), *(str(r[k]) for k in unit_keys))
        unit = units.setdefault(key, {"count": 0, **{t: [0.0, 0.0] for t in targets}})
        unit["count"] += 1
        for t in targets:
            unit[t][0] += _number(r[f"true_{t}"], f"row {n + 2} true_{t}")
            unit[t][1] += _number(r[f"pred_{t}"], f"row {n + 2} pred_{t}")
    splits: dict[str, dict[str, Any]] = {}
    for key, unit in units.items():
        split, case, algo = key[:3]
        sub = ",".join(key[3:])
        bucket = splits.setdefault(split, {t: [] for t in targets})
        for t in targets:
            s_true, s_pred = unit[t]
            bucket[t].append(
                {
                    "case": case,
                    "algorithm": algo,
                    "unit": sub,
                    "true": s_true / unit["count"],
                    "pred": s_pred / unit["count"],
                }
            )
    result: dict[str, Any] = {}
    for split, bucket in splits.items():
        per_target = {
            t: target_metrics(rows, better=target_better.get(t, "max"), tie_rel=tie_rel) for t, rows in bucket.items()
        }
        for t, values in per_target.items():
            values["score"] = composite(values, weights, _applicable(bucket[t], values))
        per_case = [case_kendalls(rows) for rows in bucket.values()]
        cases = sorted(set().union(*per_case))
        per_algo = [algo_spearmans(rows) for rows in bucket.values()]
        algos = sorted(set().union(*per_algo))
        first = bucket[targets[0]]
        result[split] = {
            "score": sum(v["score"] for v in per_target.values()) / len(per_target),
            "units": len(first),
            "cases": len({r["case"] for r in first}),
            "algorithms": len({r["algorithm"] for r in first}),
            "targets": per_target,
            # Mean Kendall tau per case and Spearman rho per algorithm over targets with valid ordering.
            "case_kendall": {c: sum(d[c] for d in per_case if c in d) / sum(c in d for d in per_case) for c in cases},
            "algo_spearman": {a: sum(d[a] for d in per_algo if a in d) / sum(a in d for d in per_algo) for a in algos},
        }
    return result


def case_kendalls(rows: Sequence[Mapping[str, Any]]) -> dict[str, float]:
    """Kendall tau inside every case that has at least two distinct true values; a constant prediction scores 0."""
    by_case: dict[str, list[Mapping[str, Any]]] = {}
    for r in rows:
        by_case.setdefault(str(r["case"]), []).append(r)
    out = {}
    for case, items in by_case.items():
        t = [r["true"] for r in items]
        if len(items) < 2 or max(t) == min(t):
            continue
        tau = kendall(t, [r["pred"] for r in items])
        out[case] = 0.0 if tau is None else tau
    return out
