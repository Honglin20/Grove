"""Protected zero-dependency evaluator for Quest synthetic sparse field recovery benchmark."""

from __future__ import annotations

import argparse
import json
import math
import os
from pathlib import Path
from statistics import median
from time import perf_counter_ns

import model
from raw_data import GRID_SIZE, generate_split


def evaluate_split(stage: str) -> dict[str, float]:
    samples = generate_split(stage)
    elapsed_ns: list[int] = []
    sq_err = 0.0
    sq_norm = 0.0

    for item in samples:
        obs = item["obs"]  # type: ignore[assignment]
        mask = item["mask"]  # type: ignore[assignment]
        noise_std = float(item["noise_std"])  # type: ignore[arg-type]
        truth = item["truth"]  # type: ignore[assignment]

        t0 = perf_counter_ns()
        pred = model.predict(obs, mask, noise_std)  # type: ignore[arg-type]
        elapsed_ns.append(perf_counter_ns() - t0)

        vals = [float(v) for v in pred]
        if len(vals) != GRID_SIZE or not all(math.isfinite(v) for v in vals):
            raise ValueError(f"predict() must return {GRID_SIZE} finite floats")
        for p_val, t_val in zip(vals, truth, strict=True):  # type: ignore[call-overload]
            diff = p_val - float(t_val)
            sq_err += diff * diff
            sq_norm += float(t_val) * float(t_val)

    nmse = sq_err / max(sq_norm, 1e-12)
    nmse_db = 10.0 * math.log10(max(nmse, 1e-12))
    params_fn = getattr(model, "count_parameters", None)
    params = float(params_fn()) if callable(params_fn) else 0.0
    latency_us = float(median(elapsed_ns[4:])) / 1e3
    return {
        "nmse": round(nmse, 8),
        "nmse_db": round(nmse_db, 4),
        "params": params,
        "latency_us": round(latency_us, 3),
    }


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--output-dir", type=Path, default=None)
    parser.add_argument("--stage", type=str, default=None)
    args = parser.parse_args()

    stage = (args.stage or os.environ.get("QUEST_STAGE") or "valid").strip().lower()
    metrics = evaluate_split(stage)
    payload = json.dumps(metrics, allow_nan=False, indent=2)

    out_json_env = os.environ.get("GROVE_OUTPUT_JSON") or os.environ.get("OUTPUT_JSON")
    if out_json_env:
        out_p = Path(out_json_env)
        out_p.parent.mkdir(parents=True, exist_ok=True)
        out_p.write_text(payload, encoding="utf-8")
    if args.output_dir is not None:
        args.output_dir.mkdir(parents=True, exist_ok=True)
        (args.output_dir / "output.json").write_text(payload, encoding="utf-8")
    print(f"nmse={metrics['nmse']} nmse_db={metrics['nmse_db']} params={metrics['params']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
