"""Stage C calibration script (C1–C8): long curve, B steps, noise sigma, probe panel, pruning, lock."""

from __future__ import annotations

import argparse
import hashlib
import importlib.util
import json
import statistics
import sys
import time
import types
from pathlib import Path
from typing import Any


def _load_pkg_mods() -> tuple[Any, Any]:
    atlas_root = Path(__file__).resolve().parents[1]
    pkg = "_atlas_calib_pkg"
    if pkg not in sys.modules:
        m = types.ModuleType(pkg)
        m.__path__ = [str(atlas_root)]
        sys.modules[pkg] = m
    for fname, sub in (("scoring.py", "scoring"), ("views.py", "views")):
        full = f"{pkg}.{sub}"
        if full not in sys.modules:
            spec = importlib.util.spec_from_file_location(full, str(atlas_root / fname))
            assert spec is not None and spec.loader is not None
            mod = importlib.util.module_from_spec(spec)
            mod.__package__ = pkg
            sys.modules[full] = mod
            spec.loader.exec_module(mod)
    return sys.modules[f"{pkg}.scoring"], sys.modules[f"{pkg}.views"]


def _file_hash(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _load_adapter(proj: Path) -> Any:
    path = proj / "atlas_harness" / "adapter.py"
    spec = importlib.util.spec_from_file_location("atlas_user_adapter", str(path))
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    sys.modules["atlas_user_adapter"] = mod
    spec.loader.exec_module(mod)
    return mod


def _eval_baseline_noise(
    adapter: Any, manifest: dict[str, Any], b_steps: int, metric: str
) -> tuple[dict[str, float], dict[str, float]]:
    sigma_by_view: dict[str, float] = {}
    base_by_view: dict[str, float] = {}
    for vid in manifest["order"]:
        v = manifest["views"][vid]
        vals: list[float] = []
        for seed in (0, 1, 2):
            _, ev, _ = adapter.train_steps(indices=v["train"], eval_indices=v["val"], steps=b_steps, seed=seed)
            m = (ev.get("metrics") if isinstance(ev, dict) else None) or {}
            vals.append(float(m.get(metric, 0.0)))
        mean_v = statistics.mean(vals)
        sd_v = statistics.pstdev(vals) if len(vals) >= 2 else 0.0
        base_by_view[vid] = round(mean_v, 6)
        sigma_by_view[vid] = round(sd_v, 6)
    pos_sigmas = [s for s in sigma_by_view.values() if s > 1e-4]
    fallback_sigma = statistics.median(pos_sigmas) if pos_sigmas else 0.05
    for vid, s in list(sigma_by_view.items()):
        if s < 1e-4:
            sigma_by_view[vid] = round(max(fallback_sigma, 1e-3), 6)
    return base_by_view, sigma_by_view


def _run_probes(
    adapter: Any,
    manifest: dict[str, Any],
    b_steps: int,
    long_steps: int,
    metric: str,
    direction: str,
    base_by_view: dict[str, float],
    sigma_by_view: dict[str, float],
    scoring: Any,
) -> tuple[dict[str, dict[str, list[float]]], dict[str, dict[str, float]], float]:
    probe_names = (
        list(adapter.probe_names()) if hasattr(adapter, "probe_names") else ["base", "half_w", "double_w", "alt"]
    )
    probe_raw: dict[str, dict[str, list[float]]] = {}
    probe_z: dict[str, dict[str, float]] = {}
    short_r0: list[float] = []
    long_r0: list[float] = []
    for pname in probe_names:
        probe_raw[pname] = {}
        probe_z[pname] = {}
        for vid in manifest["order"]:
            v = manifest["views"][vid]
            svals: list[float] = []
            for seed in (0, 1):
                _, ev, _ = adapter.train_steps(
                    indices=v["train"], eval_indices=v["val"], steps=b_steps, seed=seed, probe=pname
                )
                m = (ev.get("metrics") if isinstance(ev, dict) else None) or {}
                svals.append(float(m.get(metric, 0.0)))
            probe_raw[pname][vid] = svals
            mean_s = statistics.mean(svals)
            probe_z[pname][vid] = round(
                scoring.z_score(mean_s, base_by_view[vid], sigma_by_view[vid], direction), 4
            )
            if vid == manifest["order"][0]:
                short_r0.append(-mean_s if direction == "min" else mean_s)
        v0 = manifest["views"][manifest["order"][0]]
        _, ev_l, _ = adapter.train_steps(
            indices=v0["train"], eval_indices=v0["val"], steps=long_steps, seed=0, probe=pname
        )
        ml = (ev_l.get("metrics") if isinstance(ev_l, dict) else None) or {}
        lv = float(ml.get(metric, 0.0))
        long_r0.append(-lv if direction == "min" else lv)
    tau_lowfi = round(scoring.kendall_tau(short_r0, long_r0), 4)
    return probe_raw, probe_z, tau_lowfi


def _build_budget_curve(
    long_curve: list[float], elapsed_long: float, long_steps: int, max_steps: int
) -> tuple[list[dict[str, Any]], int, int]:
    start_l, end_l = long_curve[0], long_curve[-1]
    span_l = max(abs(start_l - end_l), 1e-9)
    budget_curve: list[dict[str, Any]] = []
    knee_idx = len(long_curve) - 1
    found_knee = False
    sample_points = sorted({max(1, round(long_steps * f)) for f in (0.15, 0.3, 0.5, 0.7, 0.85, 1.0)})
    for idx, st in enumerate(sample_points):
        lv = long_curve[min(st - 1, len(long_curve) - 1)]
        gain_pct = round(max(0.0, min(100.0, 100.0 * abs(start_l - lv) / span_l)), 2)
        cost_s = round(elapsed_long * (st / long_steps), 4)
        budget_curve.append({"steps": st, "cost_s": cost_s, "gain_pct": gain_pct})
        if not found_knee and gain_pct >= 85.0:
            knee_idx = idx
            found_knee = True
    b_steps = max_steps if max_steps > 0 else int(budget_curve[knee_idx]["steps"])
    return budget_curve, knee_idx, b_steps


def _build_cost_plan(
    per_job_h: float,
    kept_views_n: int,
    *,
    budget_hours: float,
    seeds: int,
    lineages: int,
    rounds: int,
) -> dict[str, Any]:
    est_hours = round(per_job_h * lineages * rounds * kept_views_n * seeds, 6)
    reductions: list[str] = []
    eff_s, eff_l, eff_r = seeds, lineages, rounds
    if budget_hours > 0 and est_hours > budget_hours:
        if eff_s > 1:
            eff_s = 1
            reductions.append("seeds_to_1")
        if per_job_h * eff_l * eff_r * kept_views_n * eff_s > budget_hours and eff_l > 1:
            eff_l = max(1, int(budget_hours / max(per_job_h * eff_r * kept_views_n, 1e-9)))
            reductions.append(f"lineages_to_{eff_l}")
        if per_job_h * eff_l * eff_r * kept_views_n * eff_s > budget_hours and eff_r > 1:
            eff_r = max(1, int(budget_hours / max(per_job_h * eff_l * kept_views_n, 1e-9)))
            reductions.append(f"rounds_to_{eff_r}")
    return {
        "est_hours": est_hours,
        "budget_hours": budget_hours,
        "effective_seeds": eff_s,
        "effective_lineages": eff_l,
        "effective_rounds": eff_r,
        "reductions": reductions,
    }


def _parse_args() -> argparse.Namespace:
    ap = argparse.ArgumentParser()
    ap.add_argument("--project-dir", required=True)
    ap.add_argument("--manifest", required=True)
    ap.add_argument("--out-dir", required=True)
    ap.add_argument("--primary-metric", default="val_loss")
    ap.add_argument("--primary-direction", default="min")
    ap.add_argument("--max-steps", type=int, default=0)
    ap.add_argument("--gpu-hours-budget", type=float, default=0.0)
    ap.add_argument("--lineages", type=int, default=4)
    ap.add_argument("--rounds", type=int, default=2)
    ap.add_argument("--seeds", type=int, default=2)
    ap.add_argument("--tau-min", type=float, default=0.60)
    ap.add_argument("--prune-tau-offset", type=float, default=0.05)
    return ap.parse_args()


def main() -> int:
    args = _parse_args()
    scoring, views_mod = _load_pkg_mods()
    proj = Path(args.project_dir).resolve()
    manifest_path = Path(args.manifest).resolve()
    out_dir = Path(args.out_dir).resolve()
    out_dir.mkdir(parents=True, exist_ok=True)
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    adapter = _load_adapter(proj)

    r0 = manifest["views"][manifest["order"][0]]
    long_steps = max(16, args.max_steps * 2) if args.max_steps > 0 else 48
    t0 = time.perf_counter()
    long_curve, _, _ = adapter.train_steps(indices=r0["train"], eval_indices=r0["val"], steps=long_steps, seed=0)
    elapsed_long = max(0.001, time.perf_counter() - t0)
    budget_curve, knee_idx, b_steps = _build_budget_curve(long_curve, elapsed_long, long_steps, args.max_steps)

    base_by_view, sigma_by_view = _eval_baseline_noise(adapter, manifest, b_steps, args.primary_metric)
    probe_raw, probe_z, tau_lowfi = _run_probes(
        adapter,
        manifest,
        b_steps,
        long_steps,
        args.primary_metric,
        args.primary_direction,
        base_by_view,
        sigma_by_view,
        scoring,
    )
    lowfi_doubled = False
    lowfi_unreliable = False
    if tau_lowfi < args.tau_min and args.max_steps == 0:
        b_steps = min(long_steps, b_steps * 2)
        lowfi_doubled = True
        base_by_view, sigma_by_view = _eval_baseline_noise(adapter, manifest, b_steps, args.primary_metric)
        probe_raw, probe_z, tau_lowfi = _run_probes(
            adapter,
            manifest,
            b_steps,
            long_steps,
            args.primary_metric,
            args.primary_direction,
            base_by_view,
            sigma_by_view,
            scoring,
        )
        lowfi_unreliable = tau_lowfi < args.tau_min

    kept_views, pruning_rows, tau_matrix, tau_seed, prune_skip = views_mod.prune_redundant_views(
        manifest["order"], probe_raw, tau_offset=args.prune_tau_offset, v_max=int(manifest.get("v_max", 12))
    )
    cost_plan = _build_cost_plan(
        (elapsed_long * (b_steps / long_steps)) / 3600.0,
        len(kept_views),
        budget_hours=args.gpu_hours_budget,
        seeds=args.seeds,
        lineages=args.lineages,
        rounds=args.rounds,
    )

    fidelity = {"budget_steps": b_steps, "views": kept_views, "data_fraction": 1.0, "protocol": "runner"}
    fidelity_path = out_dir / "fidelity.json"
    fidelity_path.write_text(json.dumps(fidelity, ensure_ascii=False, indent=2), encoding="utf-8")
    adapter_hash = _file_hash(proj / "atlas_harness" / "adapter.py")
    manifest_hash = _file_hash(manifest_path)
    fidelity_hash = _file_hash(fidelity_path)
    fp = hashlib.sha256(f"{adapter_hash}|{manifest_hash}|{fidelity_hash}".encode()).hexdigest()[:16]
    lock = {
        "adapter_hash": adapter_hash,
        "manifest_hash": manifest_hash,
        "fidelity_hash": fidelity_hash,
        "protocol_fingerprint": fp,
    }
    (out_dir / "harness.lock.json").write_text(json.dumps(lock, ensure_ascii=False, indent=2), encoding="utf-8")
    (out_dir / "cost_plan.json").write_text(json.dumps(cost_plan, ensure_ascii=False, indent=2), encoding="utf-8")
    calib_report = {
        "budget_steps": b_steps,
        "budget_curve": budget_curve,
        "knee_idx": knee_idx,
        "baseline_by_view": base_by_view,
        "sigma_by_view": sigma_by_view,
        "preselected_ids": manifest["order"],
        "kept_views": kept_views,
        "probe_z_matrix": probe_z,
        "tau_matrix": tau_matrix,
        "tau_seed": tau_seed,
        "tau_lowfi": tau_lowfi,
        "lowfi_doubled": lowfi_doubled,
        "lowfi_unreliable": lowfi_unreliable,
        "pruning_rows": pruning_rows,
        "prune_skip_reason": prune_skip,
        "cost_plan": cost_plan,
        "protocol_fingerprint": fp,
        "lock": lock,
    }
    (out_dir / "calib_report.json").write_text(json.dumps(calib_report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"calib: B={b_steps} kept_views={kept_views} tau_lowfi={tau_lowfi} fp={fp}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
