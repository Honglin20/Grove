"""Fidelity ladder calibration: selects rung1 & rung2 budgets, estimates sigma and kappa, detects slow-start."""

from __future__ import annotations

import argparse
import importlib.util
import json
import math
import statistics
import sys
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any


def _load_common() -> Any:
    name = "_blockfit_common"
    if name in sys.modules:
        return sys.modules[name]
    spec = importlib.util.spec_from_file_location(name, Path(__file__).resolve().parent / "_bf_common.py")
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


common = _load_common()


def _gain(val: float, base: float, direction: str) -> float:
    return (base - val) if direction == "min" else (val - base)


def _kendall_tau(xs: Sequence[float], ys: Sequence[float]) -> float:
    n = len(xs)
    if n < 2:
        return 1.0
    conc = 0
    disc = 0
    ties_x = 0
    ties_y = 0
    for i in range(n):
        for j in range(i + 1, n):
            dx = xs[i] - xs[j]
            dy = ys[i] - ys[j]
            if abs(dx) <= 1e-12 and abs(dy) <= 1e-12:
                continue
            if abs(dx) <= 1e-12:
                ties_x += 1
            elif abs(dy) <= 1e-12:
                ties_y += 1
            elif dx * dy > 0:
                conc += 1
            else:
                disc += 1
    denom = math.sqrt((conc + disc + ties_x) * (conc + disc + ties_y))
    return (conc - disc) / denom if denom > 0 else 1.0


def _std(vals: Sequence[float], fallback: float) -> float:
    if len(vals) >= 2:
        s = statistics.stdev(vals)
        if s > 1e-9:
            return s
    return max(fallback, 1e-4)


def _load_calib_results(
    entries: Sequence[str],
) -> tuple[dict[int, dict[int, float]], dict[int, dict[str, float]], dict[int, list[float]], list[float]]:
    base_runs: dict[int, dict[int, float]] = {}
    abl_runs: dict[int, dict[str, float]] = {}
    wall_runs: dict[int, list[float]] = {}
    init_vals: list[float] = []

    for entry in entries:
        if "=" not in entry:
            continue
        key, path_str = entry.split("=", 1)
        p = Path(path_str)
        if not p.is_file():
            continue
        try:
            data = json.loads(p.read_text(encoding="utf-8"))
            m = float(data["metric"])
            if not math.isfinite(m):
                continue
        except Exception:
            continue
        if isinstance(data.get("init_metric"), (int, float)) and math.isfinite(float(data["init_metric"])):
            init_vals.append(float(data["init_metric"]))
        parts = key.split("|")
        if len(parts) != 3:
            continue
        label, idx_s, sd_s = parts[0], int(parts[1]), int(parts[2])
        if isinstance(data.get("wall_s"), (int, float)):
            wall_runs.setdefault(idx_s, []).append(float(data["wall_s"]))
        if label == "base":
            base_runs.setdefault(idx_s, {})[sd_s] = m
        elif label.startswith("abl:"):
            abl_runs.setdefault(idx_s, {})[label[4:]] = m
    return base_runs, abl_runs, wall_runs, init_vals


def _compute_point_stats(
    valid_indices: Sequence[int],
    grid: Sequence[Mapping[str, Any]],
    base_runs: Mapping[int, Mapping[int, float]],
    abl_runs: Mapping[int, Mapping[str, float]],
    wall_runs: Mapping[int, Sequence[float]],
    init_vals: Sequence[float],
    ref_idx: int,
    direction: str,
) -> tuple[dict[int, dict[str, Any]], dict[int, dict[str, float]]]:
    base_mean: dict[int, float] = {}
    base_seed0: dict[int, float] = {}
    sigma_seed: dict[int, float] = {}
    abl_gains: dict[int, dict[str, float]] = {}

    for i in valid_indices:
        seeds_map = base_runs[i]
        vals = list(seeds_map.values())
        bm = statistics.mean(vals)
        base_mean[i] = bm
        base_seed0[i] = seeds_map.get(0, bm)
        sigma_seed[i] = _std(vals, abs(bm) * 0.005)
        b0 = base_seed0[i]
        abl_gains[i] = {aname: _gain(aval, b0, direction) for aname, aval in (abl_runs.get(i) or {}).items()}

    init_m = statistics.mean(init_vals) if init_vals else None
    ref_total_gain = _gain(base_mean[ref_idx], init_m, direction) if init_m is not None else 0.0
    ref_g = abl_gains.get(ref_idx) or {}
    point_stats: dict[int, dict[str, Any]] = {}

    for i in valid_indices:
        g_map = abl_gains.get(i) or {}
        common_abls = sorted(set(g_map) & set(ref_g))
        xs = [0.0, *(g_map[a] for a in common_abls)]
        ys = [0.0, *(ref_g[a] for a in common_abls)]
        tau = _kendall_tau(xs, ys) if len(xs) >= 3 else 1.0
        sig_arch = statistics.stdev(xs) if len(xs) >= 2 else sigma_seed[i] * 3.0
        snr_ratio = sig_arch / max(sigma_seed[i], 1e-9)
        gain_ratio = (
            _gain(base_mean[i], init_m, direction) / ref_total_gain
            if (init_m is not None and ref_total_gain > 1e-9)
            else 1.0
        )
        cost_s = statistics.mean(wall_runs[i]) if wall_runs.get(i) else float(grid[i].get("cost_s") or 60.0)
        point_stats[i] = {
            "idx": i,
            "fraction": float(grid[i]["fraction"]),
            "epochs": int(grid[i]["epochs"]),
            "cost_s": round(cost_s, 2),
            "sigma": round(sigma_seed[i], 6),
            "sigma_arch": round(sig_arch, 6),
            "snr_ratio": round(snr_ratio, 3),
            "tau": round(tau, 4),
            "gain_ratio": round(gain_ratio, 4),
            "base_mean": round(base_mean[i], 6),
            "base_seed0": round(base_seed0[i], 6),
        }
    return point_stats, abl_gains


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--grid", required=True)
    ap.add_argument("--direction", choices=("min", "max"), default="min")
    ap.add_argument("--ablations", default="[]")
    ap.add_argument("--result", action="append", default=[])
    ap.add_argument("--out", required=True)
    args = ap.parse_args()

    out_dir = Path(args.out).resolve()
    out_dir.mkdir(parents=True, exist_ok=True)
    grid: list[dict[str, Any]] = json.loads(args.grid)
    abl_list: list[dict[str, Any]] = json.loads(args.ablations)
    abl_cat = {
        str(a["name"]): str(a.get("category") or "token_mixer")
        for a in abl_list
        if isinstance(a, Mapping) and a.get("name")
    }

    base_runs, abl_runs, wall_runs, init_vals = _load_calib_results(args.result)
    valid_indices = sorted(i for i in range(len(grid)) if base_runs.get(i))
    if not valid_indices:
        common.emit_json({"error": "no valid baseline calibration results"}, out_dir / "protocol.json")
        return

    ref_candidates = [i for i in valid_indices if grid[i].get("ref")]
    ref_idx = ref_candidates[-1] if ref_candidates else valid_indices[-1]
    non_ref = [i for i in valid_indices if i != ref_idx] or [ref_idx]

    point_stats, abl_gains = _compute_point_stats(
        valid_indices, grid, base_runs, abl_runs, wall_runs, init_vals, ref_idx, args.direction
    )
    eligible = [
        i
        for i in non_ref
        if point_stats[i]["tau"] >= 0.6
        and (len(abl_gains.get(i) or {}) < 2 or point_stats[i]["snr_ratio"] >= 3.0)
        and point_stats[i]["gain_ratio"] >= 0.85
    ]
    degraded = not eligible
    r1_idx = (
        min(eligible, key=lambda i: (point_stats[i]["cost_s"], i))
        if eligible
        else max(non_ref, key=lambda i: (point_stats[i]["tau"], point_stats[i]["fraction"], point_stats[i]["epochs"]))
    )

    r1_st = dict(point_stats[r1_idx])
    r2_st = dict(point_stats[ref_idx])
    if len(base_runs.get(ref_idx) or {}) < 2:
        r2_st["sigma"] = round(max(r1_st["sigma"] / math.sqrt(2.0), 1e-4), 6)

    slow_cats: set[str] = set()
    g1_map = abl_gains.get(r1_idx) or {}
    ref_g = abl_gains.get(ref_idx) or {}
    ratios: list[float] = []
    abl_summary: list[dict[str, Any]] = []
    for aname in sorted(set(g1_map) | set(ref_g)):
        g1, gr = g1_map.get(aname), ref_g.get(aname)
        cat = abl_cat.get(aname, "token_mixer")
        if g1 is not None and gr is not None:
            if g1 < -0.25 * r1_st["sigma"] and gr > 0.25 * r2_st["sigma"]:
                slow_cats.add(cat)
            if abs(g1) > r1_st["sigma"] and g1 * gr > 0:
                ratios.append(gr / g1)
        abl_summary.append({"name": aname, "category": cat, "gain_r1": g1, "gain_ref": gr})

    kappa = round(max(0.5, min(1.2, statistics.median(ratios) if ratios else 1.0)), 4)
    protocol = {
        "rung1": {
            "fraction": r1_st["fraction"],
            "epochs": r1_st["epochs"],
            "cost_s": r1_st["cost_s"],
            "sigma": r1_st["sigma"],
            "tau": r1_st["tau"],
            "snr_ratio": r1_st["snr_ratio"],
        },
        "rung2": {
            "fraction": r2_st["fraction"],
            "epochs": r2_st["epochs"],
            "cost_s": r2_st["cost_s"],
            "sigma": r2_st["sigma"],
        },
        "baseline_r1": r1_st["base_seed0"],
        "baseline_r1_mean": r1_st["base_mean"],
        "baseline_ref": r2_st["base_seed0"],
        "kappa": kappa,
        "slow_start": sorted(slow_cats),
        "degraded": degraded,
        "grid_stats": [point_stats[i] for i in valid_indices],
        "ablations_summary": abl_summary,
    }
    common.emit_json(protocol, out_dir / "protocol.json")


if __name__ == "__main__":
    main()
