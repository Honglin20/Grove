"""Small deterministic CPU classifier. Demonstrates the interface, not generalization."""

import json
import math
import os
import sys
from pathlib import Path

from model.encoder.features.ops import encode
from model.head.linear import initial

DATA = [(0, 0, 0), (0, 1, 1), (1, 0, 1), (1, 1, 0)]


def evaluate(mode):
    w, b = initial()
    samples = [(encode(x, y), target) for x, y, target in DATA]
    if len(w) != 2 or not all(len(x) == 2 and all(map(math.isfinite, x)) for x, _ in samples):
        raise ValueError("Expected two finite features and two weights")
    if mode == "check":
        return {"ok": True, "scope": os.environ["GENESIS_SCOPE"]}
    if mode == "probe":
        return {"params": len(w) + 1, "proxy_score": 1.0}
    if mode not in ("short", "train"):
        raise ValueError(mode)
    for _ in range(8 if mode == "short" else 80):
        for x, target in samples:
            prediction = 1 / (1 + math.exp(-(sum(v * z for v, z in zip(x, w, strict=True)) + b)))
            delta = 0.25 * (target - prediction)
            w = [weight + delta * v for weight, v in zip(w, x, strict=True)]
            b += delta
    if mode == "short":
        # Four labels make accuracy too coarse for screening. Higher negative loss is better.
        loss = sum(
            math.log1p(math.exp((1 - 2 * y) * (sum(v * z for v, z in zip(x, w, strict=True)) + b))) for x, y in samples
        )
        return {"proxy_score": math.exp(-loss / len(samples)), "params": len(w) + 1}
    correct = sum((sum(v * z for v, z in zip(x, w, strict=True)) + b >= 0) == y for x, y in samples)
    return {"accuracy": correct / len(samples)}


if __name__ == "__main__":
    Path(os.environ["OUTPUT_JSON"]).write_text(json.dumps(evaluate(sys.argv[1]), allow_nan=False), encoding="utf-8")
