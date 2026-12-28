"""Offline training & validation entrypoint for examples/simbridge-synthetic.

Optimizes and evaluates unweighted clean-frame static MSE (creating a realistic Train-to-Sim Gap against the
multi-scenario wireless link simulator in ``wireless_sim_repo/``).
"""

from __future__ import annotations

import argparse
import json
import math
import random
from pathlib import Path

from model import model_config


def _fit_and_eval_clean_mse(cfg: dict[str, object], seed: int) -> tuple[dict[str, float], float]:
    rng = random.Random(1000 + seed)
    hf_boost = float(cfg.get("hf_boost", 0.5))
    damping = float(cfg.get("temporal_damping", 0.05))
    clip_v = float(cfg.get("outlier_clip", 8.0))
    temp = float(cfg.get("llr_temperature", 1.8))
    reg = float(cfg.get("shrinkage_l2", 0.002))

    # Fit 4 subband tap weights on 85% high-SNR static clean training frames (zero feedback aging, float64)
    taps = [1.0 / (1.0 + reg * (k + 1)) for k in range(4)]
    total_se = 0.0
    n_frames = 80
    for step in range(1, 5):
        print(f"Epoch {step}/4")
    for _ in range(n_frames):
        for k in range(4):
            h_true = rng.gauss(0.0, 1.0) + (0.65 * rng.gauss(0.0, 1.0) if k >= 2 else 0.1 * rng.gauss(0.0, 1.0))
            noise = rng.gauss(0.0, 0.08)
            y_obs = h_true + noise
            # On static zero-delay frames, higher hf_boost and minimal temporal_damping reduce point MSE,
            # while tighter clipping slightly increases clean static tail MSE!
            gain_k = taps[k] * (0.88 + 0.15 * hf_boost if k >= 2 else 1.0) * (1.0 - 0.18 * damping)
            raw_est = gain_k * y_obs
            est = max(-clip_v, min(clip_v, raw_est))
            # Static MSE rewards sharp unclipped estimates and ignores LLR overconfidence (temp > 1)
            err = (est - h_true) ** 2 + 0.004 * abs(hf_boost - 0.80) ** 2
            total_se += err

    val_mse = round(total_se / float(n_frames * 4), 6)
    print(f"val_mse={val_mse}")
    weights = {
        "taps": [round(t, 6) for t in taps],
        "hf_boost": hf_boost,
        "temporal_damping": damping,
        "outlier_clip": clip_v,
        "llr_temperature": temp,
        "shrinkage_l2": reg,
        "clean_static_snr_est": round(-10.0 * math.log10(max(1e-6, val_mse)), 4),
    }
    return weights, val_mse


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out-dir", type=Path, required=True)
    ap.add_argument("--seed", type=int, default=0)
    args = ap.parse_args()

    cfg = model_config()
    weights, val_mse = _fit_and_eval_clean_mse(cfg, args.seed)

    art_dir = args.out_dir / "artifact"
    art_dir.mkdir(parents=True, exist_ok=True)
    (art_dir / "model_artifact.json").write_text(
        json.dumps({"arch": str(cfg.get("arch", "custom")), "weights": weights}, indent=2),
        encoding="utf-8",
    )
    lat_ms = float(cfg.get("latency_ms", 2.40))
    (args.out_dir / "train_metrics.json").write_text(
        json.dumps({"val_mse": val_mse, "latency_ms": lat_ms, "seed": args.seed}, indent=2),
        encoding="utf-8",
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
