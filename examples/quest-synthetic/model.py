"""Baseline M000: lossy coarse block interpolation followed by a fixed dense MLP.

Flawed shared assumption of M000: it collapses 32 grid points into 4 coarse bins and discards
both exact `mask` positions and `noise_std` before feeding a 2,112-parameter black-box network.
Explorers may rebuild the entire estimation chain directly from `(obs, mask, noise_std)`.
"""

from __future__ import annotations

import json
import math
import os
import random
from collections.abc import Sequence
from pathlib import Path

GRID_SIZE = 32


def _lossy_pre_interpolate(obs: Sequence[float], mask: Sequence[float]) -> list[float]:
    """Coarse 4-bin block averaging + 3-tap blur (destroys fine pilot phase & local density)."""
    n_bins = 4
    width = len(obs) // n_bins
    binned = [0.0] * len(obs)
    for b in range(n_bins):
        lo, hi = b * width, (b + 1) * width
        denom = max(sum(mask[lo:hi]), 1.0)
        mean_v = sum(obs[lo:hi]) / denom
        for i in range(lo, hi):
            binned[i] = mean_v
    n = len(binned)
    return [(binned[(i - 1) % n] + binned[i] + binned[(i + 1) % n]) / 3.0 for i in range(n)]


def _build_m000_mlp(dim: int = GRID_SIZE) -> dict[str, list[list[float]] | list[float]]:
    rng = random.Random(7)
    w1 = [[(0.72 if i == j else 0.0) + rng.gauss(0.0, 0.04) for j in range(dim)] for i in range(dim)]
    b1 = [0.0] * dim
    w2 = [[(0.82 if i == j else 0.0) + rng.gauss(0.0, 0.04) for j in range(dim)] for i in range(dim)]
    b2 = [0.0] * dim
    return {"w1": w1, "b1": b1, "w2": w2, "b2": b2}


_M000 = _build_m000_mlp()


def _load_external_weights() -> dict[str, object] | None:
    attempt_dir = os.environ.get("QUEST_ATTEMPT_DIR", "").strip()
    if not attempt_dir:
        return None
    w_path = Path(attempt_dir) / "weights.json"
    if not w_path.is_file():
        return None
    return json.loads(w_path.read_text(encoding="utf-8"))


def count_parameters() -> int:
    """Report active parameter count for observational Pareto comparison."""
    loaded = _load_external_weights()
    if loaded is not None and isinstance(loaded.get("kernel"), list):
        rows = loaded["kernel"]
        bias = loaded.get("bias")
        b_len = len(bias) if isinstance(bias, list) else 0
        return sum(len(r) for r in rows if isinstance(r, list)) + b_len + 1
    return GRID_SIZE * GRID_SIZE * 2 + GRID_SIZE * 2


def predict(obs: Sequence[float], mask: Sequence[float], noise_std: float) -> list[float]:
    """Predict full 32-point field from raw prediction-time observables `(obs, mask, noise_std)`."""
    loaded = _load_external_weights()
    if loaded is not None and isinstance(loaded.get("kernel"), list):
        kernel = loaded["kernel"]
        bias = loaded.get("bias") or [0.0] * GRID_SIZE
        damping = float(loaded.get("damping", 0.5))  # type: ignore[arg-type]
        out: list[float] = []
        for i in range(GRID_SIZE):
            row = kernel[i]
            num = sum(float(row[j]) * obs[j] * mask[j] for j in range(GRID_SIZE))
            den = sum(abs(float(row[j])) * mask[j] for j in range(GRID_SIZE)) + damping * (noise_std**2) + 1e-6
            out.append(num / den + float(bias[i]))  # type: ignore[index]
        return out

    _ = noise_std  # Ignored by M000!
    blurred = _lossy_pre_interpolate(obs, mask)
    w1 = _M000["w1"]
    b1 = _M000["b1"]
    w2 = _M000["w2"]
    b2 = _M000["b2"]
    hidden = [
        math.tanh(sum(blurred[i] * w1[i][j] for i in range(GRID_SIZE)) + float(b1[j]))  # type: ignore[index]
        for j in range(GRID_SIZE)
    ]
    return [
        0.65 * blurred[j] + sum(hidden[i] * w2[i][j] for i in range(GRID_SIZE)) + float(b2[j])  # type: ignore[index]
        for j in range(GRID_SIZE)
    ]
