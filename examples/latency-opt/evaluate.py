"""CPU example. Measure a synchronous call on fresh arrays with a fixed noise distribution."""

import argparse
import json
import os
from pathlib import Path
from statistics import median
from time import perf_counter_ns

import numpy as np
from algorithm import predict


def measure(stage):
    rng = np.random.default_rng({"trial": 10, "formal": 20, "confirm": 30}[stage])
    signal = rng.normal(size=(35, 2048)) * (rng.random((35, 2048)) < 0.25)
    noisy = signal + rng.normal(scale=0.4, size=signal.shape)
    noisy.flags.writeable = False
    elapsed = []
    errors = []
    for x, truth in zip(noisy, signal, strict=True):
        start = perf_counter_ns()
        prediction = predict(x)
        elapsed.append(perf_counter_ns() - start)
        if not isinstance(prediction, np.ndarray) or prediction.shape != truth.shape:
            raise ValueError("predict(x) must return a NumPy array with the input shape")
        if prediction.dtype != truth.dtype or not np.isfinite(prediction).all():
            raise ValueError("Expected finite float64 predictions")
        errors.append(np.mean(np.square(prediction - truth)))
    return {"mse": float(np.mean(errors)), "latency_us": median(elapsed[4:]) / 1e3}


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--output-dir", required=True, type=Path)
    args = parser.parse_args()
    metrics = measure(os.environ.get("LATENCY_STAGE", "trial"))
    args.output_dir.mkdir(exist_ok=True, parents=True)
    result = json.dumps(metrics, allow_nan=False)
    (args.output_dir / "output.json").write_text(result, encoding="utf-8")
    print(result)
