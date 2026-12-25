"""Pure-stdlib synthetic grouped regression dataset and lightweight model for Atlas CPU regression tests."""

from __future__ import annotations

import hashlib
import math
import random
from dataclasses import dataclass, field
from typing import Any


def _generate_dataset(seed: int = 2026) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    rng = random.Random(seed)
    pool: list[dict[str, Any]] = []
    raw_test: list[dict[str, Any]] = []

    def make_group(gid: str, is_test: bool) -> list[dict[str, Any]]:
        regime = "high_freq" if (int(gid.split("_")[1]) % 2 == 0) else "smooth"
        energy = rng.uniform(0.6, 2.4)
        noise_scale = rng.uniform(0.05, 0.35)
        rows: list[dict[str, Any]] = []
        for s_idx in range(6):
            x0 = rng.uniform(-1.5, 1.5) * energy
            x1 = rng.uniform(-1.5, 1.5) * energy
            x2 = rng.uniform(-1.0, 1.0)
            x3 = math.sin(x0 * (2.2 if regime == "high_freq" else 0.7))
            noise = rng.gauss(0.0, noise_scale)
            # True target depends on regime so model inductive bias matters across views
            if regime == "high_freq":
                y = 1.4 * x0 - 0.9 * x1 + 0.8 * math.sin(2.0 * x0) + 0.4 * (x2 * x3) + noise
            else:
                y = 1.1 * x0 + 0.9 * x1 + 0.35 * x2 - 0.2 * x3 + noise
            raw_sig = f"{'T' if is_test else 'P'}:{gid}:{s_idx}:{x0:.6f}:{x1:.6f}:{x2:.6f}:{y:.6f}"
            h = hashlib.sha256(raw_sig.encode("utf-8")).hexdigest()[:24]
            rows.append(
                {
                    "x": [x0, x1, x2, x3],
                    "y": y,
                    "group_id": gid,
                    "regime": regime,
                    "energy": round(energy, 5),
                    "noise_scale": round(noise_scale, 5),
                    "hash": h,
                }
            )
        return rows

    for g in range(60):
        pool.extend(make_group(f"pg_{g:03d}", is_test=False))
    for g in range(10):
        raw_test.extend(make_group(f"tg_{g:03d}", is_test=True))
    return pool, raw_test


POOL_DATA, RAW_TEST_DATA = _generate_dataset()


@dataclass
class SyntheticModel:
    """Simple ridge/SGD-trained regressor supporting probe variants."""

    variant: str = "base"
    weights: list[float] = field(default_factory=lambda: [0.0, 0.0, 0.0, 0.0])
    bias: float = 0.0

    def features(self, x: list[float]) -> list[float]:
        x0, x1, x2, x3 = x
        if self.variant == "half_w":
            return [x0, x1]
        if self.variant == "double_w":
            return [x0, x1, x2, x3, math.sin(2.0 * x0), x2 * x3]
        if self.variant == "alt":
            return [x0, x1, x2, x3, math.cos(x1), x0 * x1]
        return [x0, x1, x2, x3]

    def predict(self, x: list[float]) -> float:
        feats = self.features(x)
        w = self.weights
        return self.bias + sum(w[i] * feats[i] for i in range(min(len(w), len(feats))))

    def reset(self, rng: random.Random) -> None:
        dim = len(self.features([0.0, 0.0, 0.0, 0.0]))
        self.weights = [rng.gauss(0.0, 0.05) for _ in range(dim)]
        self.bias = 0.0

    def param_count(self) -> int:
        return len(self.features([0.0, 0.0, 0.0, 0.0])) + 1


def build_model(variant: str = "base") -> SyntheticModel:
    return SyntheticModel(variant=variant)
