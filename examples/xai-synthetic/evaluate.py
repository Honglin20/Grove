"""Immutable 3-split (train / valid / OOD test) wireless OFDM receiver NMSE evaluator for xai-synthetic."""

from __future__ import annotations

import argparse
import json
import os
import time
from pathlib import Path
from typing import Any

import numpy as np
from model import estimate_channel

CONSTELLATION = np.array([1 + 1j, 1 - 1j, -1 + 1j, -1 - 1j], dtype=np.complex128) / np.sqrt(2.0)


def _generate_split_dataset(
    seed: int,
    n_samples: int,
    *,
    snr_db_range: tuple[float, float],
    max_delay_taps: float,
    doppler_rate: float,
    impulse_prob: float,
) -> list[dict[str, Any]]:
    """Synthesize 2D fractional-delay + Doppler OFDM resource grids (N_f=32, N_t=8)."""
    rng = np.random.default_rng(seed)
    n_f, n_t = 32, 8
    f_grid = np.arange(n_f, dtype=np.float64)[:, None]
    t_grid = np.arange(n_t, dtype=np.float64)[None, :]

    pilot_mask = np.zeros((n_f, n_t), dtype=np.float64)
    pilot_mask[::4, ::2] = 1.0

    dataset: list[dict[str, Any]] = []
    for _ in range(n_samples):
        n_paths = 4
        delays = rng.uniform(0.0, max_delay_taps, size=n_paths)
        dopplers = rng.uniform(-doppler_rate, doppler_rate, size=n_paths)
        gains = (rng.normal(size=n_paths) + 1j * rng.normal(size=n_paths)) * np.exp(-0.35 * delays)
        gains /= np.sqrt(np.sum(np.abs(gains) ** 2) + 1e-12)

        h_true = np.zeros((n_f, n_t), dtype=np.complex128)
        for p in range(n_paths):
            phase_f = np.exp(-2j * np.pi * delays[p] * f_grid / float(n_f))
            phase_t = np.exp(2j * np.pi * dopplers[p] * t_grid / float(n_t))
            h_true += gains[p] * (phase_f @ phase_t)

        sym_idx = rng.integers(0, len(CONSTELLATION), size=(n_f, n_t))
        x_true = CONSTELLATION[sym_idx]
        x_pilot = np.where(pilot_mask > 0.5, x_true, 0.0)

        snr_db = float(rng.uniform(*snr_db_range))
        noise_var = float(10.0 ** (-snr_db / 10.0))
        noise = np.sqrt(noise_var / 2.0) * (rng.normal(size=(n_f, n_t)) + 1j * rng.normal(size=(n_f, n_t)))
        if impulse_prob > 0.0:
            imp_mask = rng.random(size=(n_f, n_t)) < impulse_prob
            impulse = np.sqrt(12.0 * noise_var / 2.0) * (rng.normal(size=(n_f, n_t)) + 1j * rng.normal(size=(n_f, n_t)))
            noise = noise + imp_mask * impulse

        y_obs = h_true * x_true + noise
        dataset.append(
            {
                "y_obs": y_obs,
                "pilot_mask": pilot_mask,
                "x_pilot": x_pilot,
                "noise_var": noise_var,
                "snr_db": snr_db,
                "h_true": h_true,
            }
        )
    return dataset


def _eval_split(samples: list[dict[str, Any]]) -> tuple[float, dict[str, float], float]:
    """NMSE of the estimator on ``samples``, its per-SNR-regime buckets, and the mean wall-clock time of one
    ``estimate_channel`` call in ms (``latency_ms``: every candidate is timed the same way, in the same process
    and on the same machine, so the readings are comparable within a run)."""
    num = 0.0
    den = 0.0
    low_num, low_den = 0.0, 0.0
    high_num, high_den = 0.0, 0.0
    infer_seconds = 0.0
    for item in samples:
        t0 = time.perf_counter()
        h_hat = estimate_channel(item["y_obs"], item["pilot_mask"], item["x_pilot"], item["noise_var"])
        infer_seconds += time.perf_counter() - t0
        err = float(np.sum(np.abs(h_hat - item["h_true"]) ** 2))
        pwr = float(np.sum(np.abs(item["h_true"]) ** 2))
        num += err
        den += pwr
        if item["snr_db"] < 15.0:
            low_num += err
            low_den += pwr
        else:
            high_num += err
            high_den += pwr
    nmse = num / max(den, 1e-15)
    buckets: dict[str, float] = {}
    if low_den > 0.0:
        buckets["low_snr_nmse"] = low_num / low_den
    if high_den > 0.0:
        buckets["high_snr_nmse"] = high_num / high_den
    return nmse, buckets, infer_seconds / max(len(samples), 1) * 1000.0


def _samples(split: str) -> list[dict[str, Any]]:
    if split == "test":
        return _generate_split_dataset(
            seed=99, n_samples=64, snr_db_range=(8.0, 32.0), max_delay_taps=5.2, doppler_rate=0.32, impulse_prob=0.03
        )
    return _generate_split_dataset(
        seed=11 if split == "train" else 22,
        n_samples=48,
        snr_db_range=(5.0, 22.0),
        max_delay_taps=4.5,
        doppler_rate=0.22,
        impulse_prob=0.02,
    )


def main() -> None:
    parser = argparse.ArgumentParser(description="Evaluate wireless channel estimator across Train, Valid, and Test.")
    parser.add_argument("--out", default="", help="Optional output JSON file path.")
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--valid-only", action="store_true")
    group.add_argument("--split", choices=("train", "valid", "test"))
    args = parser.parse_args()
    split = "valid" if args.valid_only else args.split
    if split:
        value, _, latency_ms = _eval_split(_samples(split))
        payload = {"nmse": value, f"{split}_nmse": value, "latency_ms": latency_ms}
        if args.out:
            Path(args.out).write_text(json.dumps(payload), encoding="utf-8")
        print(json.dumps(payload))
        return

    train_set, valid_set, test_set = (_samples(name) for name in ("train", "valid", "test"))
    train_nmse, _, train_ms = _eval_split(train_set)
    valid_nmse, val_buckets, valid_ms = _eval_split(valid_set)
    test_nmse, test_buckets, test_ms = _eval_split(test_set)

    payload: dict[str, Any] = {
        "nmse": valid_nmse,
        "train_nmse": train_nmse,
        "valid_nmse": valid_nmse,
        "test_nmse": test_nmse,
        "train_latency_ms": train_ms,
        "valid_latency_ms": valid_ms,
        "test_latency_ms": test_ms,
        "valid_low_snr_nmse": val_buckets.get("low_snr_nmse", valid_nmse),
        "valid_high_snr_nmse": val_buckets.get("high_snr_nmse", valid_nmse),
        "test_high_snr_nmse": test_buckets.get("high_snr_nmse", test_nmse),
    }

    out_targets = [p for p in (args.out, os.environ.get("OUTPUT_JSON", "")) if p]
    for target in out_targets:
        tp = Path(target)
        tp.parent.mkdir(parents=True, exist_ok=True)
        tp.write_text(json.dumps(payload, indent=2), encoding="utf-8")

    print(f"train_nmse={train_nmse:.6g}")
    print(f"valid_nmse={valid_nmse:.6g}")
    print(f"test_nmse={test_nmse:.6g}")
    print(f"nmse={valid_nmse:.6g}")
    print(f"train_latency_ms={train_ms:.6g}")
    print(f"valid_latency_ms={valid_ms:.6g}")
    print(f"test_latency_ms={test_ms:.6g}")


if __name__ == "__main__":
    main()
