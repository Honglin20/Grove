"""Minimal pure-Python training loop for the synthetic grouped regression example."""

from __future__ import annotations

import math
import random
from typing import Any

from model import POOL_DATA, SyntheticModel, build_model


def train_model(
    indices: list[int],
    *,
    steps: int = 24,
    seed: int = 42,
    lr: float = 0.05,
    batch_size: int = 16,
    variant: str = "base",
) -> tuple[SyntheticModel, list[float]]:
    rng = random.Random(seed)
    model = build_model(variant=variant)
    model.reset(rng)
    pool = [POOL_DATA[i] for i in indices] if indices else POOL_DATA[:32]
    curve: list[float] = []
    for _ in range(max(1, steps)):
        batch = [pool[rng.randrange(len(pool))] for _ in range(min(batch_size, len(pool)))]
        grad_w = [0.0] * len(model.weights)
        grad_b = 0.0
        loss_sum = 0.0
        for row in batch:
            feats = model.features(row["x"])
            pred = model.bias + sum(model.weights[j] * feats[j] for j in range(len(feats)))
            err = pred - row["y"]
            loss_sum += err * err
            for j, fv in enumerate(feats):
                grad_w[j] += 2.0 * err * fv
            grad_b += 2.0 * err
        inv_n = 1.0 / len(batch)
        for j in range(len(model.weights)):
            g = max(-5.0, min(5.0, grad_w[j] * inv_n))
            model.weights[j] -= lr * g
        model.bias -= lr * max(-5.0, min(5.0, grad_b * inv_n))
        mse = loss_sum * inv_n
        if not math.isfinite(mse):
            curve.append(float("nan"))
            break
        curve.append(mse)
    return model, curve


def evaluate_model(model: SyntheticModel, indices: list[int]) -> dict[str, Any]:
    rows = [POOL_DATA[i] for i in indices] if indices else POOL_DATA[:32]
    mse = sum((model.predict(r["x"]) - r["y"]) ** 2 for r in rows) / len(rows)
    return {"metrics": {"val_loss": round(mse, 6)}, "breakdown": {"n": len(rows)}}


if __name__ == "__main__":
    m, c = train_model(list(range(len(POOL_DATA))), steps=30, seed=42)
    print(f"train_loss={c[-1]:.6f} params={m.param_count()}")
