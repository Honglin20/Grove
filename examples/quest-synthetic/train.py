"""Zero-dependency multi-epoch mask-aware kernel trainer supporting QUEST_STOP_FILE."""

from __future__ import annotations

import argparse
import json
import math
import os
from pathlib import Path

from raw_data import GRID_SIZE, generate_split


def _predict_row(
    obs: tuple[float, ...],
    mask: tuple[float, ...],
    noise_std: float,
    kernel: list[list[float]],
    bias: list[float],
    damping: float,
) -> tuple[list[float], list[float]]:
    preds: list[float] = []
    denoms: list[float] = []
    reg = damping * (noise_std**2) + 1e-6
    for i in range(GRID_SIZE):
        row = kernel[i]
        num = sum(row[j] * obs[j] * mask[j] for j in range(GRID_SIZE))
        den = sum(abs(row[j]) * mask[j] for j in range(GRID_SIZE)) + reg
        preds.append(num / den + bias[i])
        denoms.append(den)
    return preds, denoms


def _eval_nmse(
    samples: list[dict[str, object]],
    kernel: list[list[float]],
    bias: list[float],
    damping: float,
) -> float:
    err_sq = 0.0
    norm_sq = 0.0
    for item in samples:
        preds, _ = _predict_row(
            item["obs"],  # type: ignore[arg-type]
            item["mask"],  # type: ignore[arg-type]
            float(item["noise_std"]),  # type: ignore[arg-type]
            kernel,
            bias,
            damping,
        )
        truth = item["truth"]  # type: ignore[assignment]
        for j in range(GRID_SIZE):
            diff = preds[j] - float(truth[j])  # type: ignore[index]
            err_sq += diff * diff
            norm_sq += float(truth[j]) * float(truth[j])  # type: ignore[index]
    return err_sq / max(norm_sq, 1e-12)


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--epochs", type=int, default=20)
    parser.add_argument("--lr", type=float, default=0.35)
    parser.add_argument("--artifact-dir", type=Path, default=None)
    args = parser.parse_args()

    out_dir = args.artifact_dir or Path(os.environ.get("QUEST_ATTEMPT_DIR", "artifacts"))
    out_dir.mkdir(parents=True, exist_ok=True)
    stop_env = os.environ.get("QUEST_STOP_FILE", "").strip()
    stop_file = Path(stop_env) if stop_env else (out_dir / "stop.request")

    train_data = generate_split("train")
    valid_data = generate_split("valid")
    kernel = [[math.exp(-((i - j) ** 2) / 18.0) for j in range(GRID_SIZE)] for i in range(GRID_SIZE)]
    bias = [0.0] * GRID_SIZE
    damping = 0.8
    inv_n = 1.0 / float(len(train_data))
    val_nmse = _eval_nmse(valid_data, kernel, bias, damping)

    for epoch in range(1, args.epochs + 1):
        if stop_file.is_file():
            (out_dir / "weights.json").write_text(
                json.dumps({"kernel": kernel, "bias": bias, "damping": damping}),
                encoding="utf-8",
            )
            print(f"[early-stop] saved checkpoint at epoch {epoch - 1}")
            return 0

        grad_k = [[0.0] * GRID_SIZE for _ in range(GRID_SIZE)]
        grad_b = [0.0] * GRID_SIZE
        for item in train_data:
            obs = item["obs"]  # type: ignore[assignment]
            mask = item["mask"]  # type: ignore[assignment]
            sigma = float(item["noise_std"])  # type: ignore[arg-type]
            truth = item["truth"]  # type: ignore[assignment]
            preds, denoms = _predict_row(obs, mask, sigma, kernel, bias, damping)  # type: ignore[arg-type]
            for i in range(GRID_SIZE):
                err = 2.0 * inv_n * (preds[i] - float(truth[i]))  # type: ignore[index]
                grad_b[i] += err
                den = denoms[i]
                raw_pred = preds[i] - bias[i]
                row_k = kernel[i]
                row_g = grad_k[i]
                for j in range(GRID_SIZE):
                    if mask[j] > 0.0:  # type: ignore[index]
                        sgn = 1.0 if row_k[j] >= 0.0 else -1.0
                        row_g[j] += err * (float(obs[j]) - raw_pred * sgn) / den  # type: ignore[index]

        for i in range(GRID_SIZE):
            bias[i] -= 0.1 * args.lr * grad_b[i]
            for j in range(GRID_SIZE):
                kernel[i][j] -= args.lr * grad_k[i][j]

        val_nmse = _eval_nmse(valid_data, kernel, bias, damping)
        print(f"Epoch {epoch}/{args.epochs}")
        print(f"[train] val_nmse {val_nmse:.6f}")

    (out_dir / "weights.json").write_text(
        json.dumps({"kernel": kernel, "bias": bias, "damping": damping}),
        encoding="utf-8",
    )
    (out_dir / "metrics.json").write_text(
        json.dumps({"train_epochs": args.epochs, "val_nmse": round(val_nmse, 6)}, indent=2),
        encoding="utf-8",
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
