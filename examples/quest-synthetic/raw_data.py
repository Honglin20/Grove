"""Zero-dependency sparse physical-field observations with Train / Valid / OOD Confirm splits."""

from __future__ import annotations

import math
import random

GRID_SIZE = 32
N_MODES = 6


def dct_basis(grid_size: int = GRID_SIZE, n_modes: int = N_MODES) -> list[list[float]]:
    """Orthonormal low-frequency cosine basis (n_modes x grid_size)."""
    basis: list[list[float]] = []
    for k in range(n_modes):
        scale = math.sqrt(1.0 / grid_size) if k == 0 else math.sqrt(2.0 / grid_size)
        row = [scale * math.cos(k * (i + 0.5) * (math.pi / grid_size)) for i in range(grid_size)]
        basis.append(row)
    return basis


def generate_split(split: str) -> list[dict[str, object]]:
    """Return raw prediction-time observables `(obs, mask, noise_std)` plus held-out `truth`."""
    seeds = {"train": 101, "trial": 101, "valid": 202, "confirm": 303, "test": 303}
    if split not in seeds:
        raise ValueError(f"Unknown split {split!r}; expected train, valid, or confirm")
    n_samples = 72 if split in ("train", "trial") else 48
    rng = random.Random(seeds[split])
    basis = dct_basis()
    prior_std = (1.6, 1.3, 1.0, 0.75, 0.55, 0.35)
    keep_lo, keep_hi = (0.24, 0.44) if split in ("confirm", "test") else (0.30, 0.52)
    noise_lo, noise_hi = (0.08, 0.22) if split in ("confirm", "test") else (0.06, 0.18)

    samples: list[dict[str, object]] = []
    for _ in range(n_samples):
        coeffs = [rng.gauss(0.0, s) for s in prior_std]
        linear = [sum(coeffs[k] * basis[k][i] for k in range(N_MODES)) for i in range(GRID_SIZE)]
        truth = [linear[i] + 0.14 * math.tanh(linear[i]) * linear[(i - 1) % GRID_SIZE] for i in range(GRID_SIZE)]
        keep_p = rng.uniform(keep_lo, keep_hi)
        mask = [1.0 if rng.random() < keep_p else 0.0 for _ in range(GRID_SIZE)]
        if sum(mask) < 5:
            for idx in rng.sample(range(GRID_SIZE), 5):
                mask[idx] = 1.0
        noise_std = rng.uniform(noise_lo, noise_hi)
        obs = [(truth[i] + rng.gauss(0.0, noise_std)) * mask[i] for i in range(GRID_SIZE)]
        samples.append(
            {
                "obs": tuple(obs),
                "mask": tuple(mask),
                "noise_std": noise_std,
                "truth": tuple(truth),
            }
        )
    return samples
