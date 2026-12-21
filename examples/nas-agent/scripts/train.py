#!/usr/bin/env python3
"""Deterministic pure-Python multi-epoch trainer for ``examples/nas-agent``.

Trains ``tinynet.model.build_model`` with mini-batch AdamW and cosine learning-rate
decay on the 4-class nonlinear spiral+ring manifold benchmark, measuring real
validation accuracy, cross-entropy loss, parameter count, and forward latency.
"""

from __future__ import annotations

import argparse
import json
import math
import os
import random
import sys
import time
from pathlib import Path
from typing import Any

REPO_DIR = Path(__file__).resolve().parents[1]
SRC_DIR = REPO_DIR / "src"
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))


def _softmax_cross_entropy_and_acc(
    logits: list[list[float]], targets: list[int]
) -> tuple[float, float, list[list[float]]]:
    n = len(logits)
    if n == 0:
        raise ValueError("Empty evaluation batch")
    total_loss = 0.0
    correct = 0
    grad_logits: list[list[float]] = []

    for row, y in zip(logits, targets, strict=False):
        if any(not math.isfinite(v) for v in row):
            return float("nan"), 0.0, []
        m = max(row)
        exps = [math.exp(v - m) for v in row]
        denom = sum(exps)
        if denom <= 0.0 or not math.isfinite(denom):
            return float("nan"), 0.0, []
        probs = [e / denom for e in exps]
        pred = max(range(len(probs)), key=probs.__getitem__)
        if pred == y:
            correct += 1
        total_loss -= math.log(max(probs[y], 1e-15))
        g_row = [p / n for p in probs]
        g_row[y] -= 1.0 / n
        grad_logits.append(g_row)

    return total_loss / n, correct / n, grad_logits


def _resolve_out_path(raw_out: str | None) -> Path | None:
    candidate = (raw_out or "").strip()
    if candidate in ("", "$OUTPUT_JSON", "$GROVE_OUTPUT_JSON"):
        candidate = (os.environ.get("GROVE_OUTPUT_JSON") or os.environ.get("OUTPUT_JSON") or "").strip()
    return Path(candidate) if candidate else None


def run_training(
    dataset_path: Path,
    *,
    epochs: int = 35,
    lr: float = 0.032,
    weight_decay: float = 1e-4,
    batch_size: int = 32,
    seed: int = 7,
) -> dict[str, Any]:
    from tinynet.blocks import count_parameters
    from tinynet.model import build_model

    payload = json.loads(dataset_path.read_text(encoding="utf-8"))
    in_dim = int(payload["in_dim"])
    num_classes = int(payload["num_classes"])
    train_x: list[list[float]] = payload["train"]["x"]
    train_y: list[int] = [int(y) for y in payload["train"]["y"]]
    val_x: list[list[float]] = payload["val"]["x"]
    val_y: list[int] = [int(y) for y in payload["val"]["y"]]

    model = build_model(in_dim=in_dim, num_classes=num_classes)
    params = count_parameters(model)
    param_pairs = model.parameters()

    m_state = [[0.0] * len(w) for w, _ in param_pairs]
    v_state = [[0.0] * len(w) for w, _ in param_pairs]
    beta1, beta2, eps = 0.9, 0.999, 1e-8

    rng = random.Random(seed)
    indices = list(range(len(train_x)))
    step_num = 0
    best_val_acc = 0.0
    best_val_loss = float("inf")
    last_train_loss = 0.0

    total_epochs = max(1, int(epochs))
    for epoch in range(1, total_epochs + 1):
        rng.shuffle(indices)
        cosine = 0.5 * (1.0 + math.cos(math.pi * (epoch - 1) / total_epochs))
        cur_lr = lr * (0.12 + 0.88 * cosine)

        epoch_loss_sum = 0.0
        batch_count = 0
        for start in range(0, len(indices), batch_size):
            batch_ids = indices[start : start + batch_size]
            bx = [train_x[i] for i in batch_ids]
            by = [train_y[i] for i in batch_ids]

            model.zero_grad()
            logits = model.forward(bx)
            b_loss, _, g_logits = _softmax_cross_entropy_and_acc(logits, by)
            if not math.isfinite(b_loss):
                print(f"epoch {epoch}: loss = NaN", flush=True)
                raise FloatingPointError("Training loss diverged to NaN/Inf")

            model.backward(g_logits)

            # Verify finite gradients before global L2 gradient clipping
            sq_norm = 0.0
            for _, grads in param_pairs:
                for g in grads:
                    if not math.isfinite(g):
                        print(f"epoch {epoch}: grad = NaN", flush=True)
                        raise FloatingPointError("Gradient diverged to NaN/Inf")
                    sq_norm += g * g
            g_norm = math.sqrt(sq_norm)
            clip_scale = min(1.0, 5.0 / max(g_norm, 1e-12))

            step_num += 1
            bc1 = 1.0 - (beta1 ** step_num)
            bc2 = 1.0 - (beta2 ** step_num)
            for p_idx, (weights, grads) in enumerate(param_pairs):
                mb = m_state[p_idx]
                vb = v_state[p_idx]
                apply_wd = len(weights) > num_classes  # skip weight decay on small bias/head vectors
                for i in range(len(weights)):
                    gi = grads[i] * clip_scale
                    mb[i] = beta1 * mb[i] + (1.0 - beta1) * gi
                    vb[i] = beta2 * vb[i] + (1.0 - beta2) * gi * gi
                    m_hat = mb[i] / bc1
                    v_hat = vb[i] / bc2
                    if apply_wd and weight_decay > 0.0:
                        weights[i] *= 1.0 - cur_lr * weight_decay
                    weights[i] -= cur_lr * m_hat / (math.sqrt(v_hat) + eps)

            epoch_loss_sum += b_loss
            batch_count += 1

        last_train_loss = epoch_loss_sum / max(1, batch_count)
        val_logits = model.forward(val_x)
        val_loss, val_acc, _ = _softmax_cross_entropy_and_acc(val_logits, val_y)
        if not math.isfinite(val_loss):
            print(f"epoch {epoch} val: loss = NaN", flush=True)
            raise FloatingPointError("Validation loss diverged to NaN/Inf")

        if val_acc > best_val_acc or (val_acc == best_val_acc and val_loss < best_val_loss):
            best_val_acc = val_acc
            best_val_loss = val_loss

        if epoch == 1 or epoch == total_epochs or epoch % 10 == 0:
            print(
                f"epoch={epoch:02d}/{total_epochs:02d} train_loss={last_train_loss:.4f} "
                f"val_loss={val_loss:.4f} val_acc={val_acc:.4f}",
                flush=True,
            )

    t0 = time.perf_counter()
    for _ in range(4):
        _ = model.forward(val_x[: min(32, len(val_x))])
    latency_ms = max(0.001, ((time.perf_counter() - t0) * 1000.0) / 4.0)

    print(f"final_acc={best_val_acc:.4f} params={params} latency_ms={latency_ms:.4f}", flush=True)
    return {
        "accuracy": round(best_val_acc, 4),
        "val_loss": round(best_val_loss, 4),
        "train_loss": round(last_train_loss, 4),
        "params": int(params),
        "latency_ms": round(latency_ms, 4),
        "epochs": total_epochs,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Train TinyNet architecture with pure-Python AdamW.")
    parser.add_argument("--dataset", default=str(REPO_DIR / "data" / "dataset.json"), help="Path to dataset JSON")
    parser.add_argument("--epochs", type=int, default=35, help="Training epochs")
    parser.add_argument("--lr", type=float, default=0.032, help="Peak learning rate")
    parser.add_argument("--batch-size", type=int, default=32, help="Training mini-batch size")
    parser.add_argument("--seed", type=int, default=7, help="Deterministic shuffle seed")
    parser.add_argument("--out", default="", help="Output JSON path (or $OUTPUT_JSON)")
    args = parser.parse_args(argv)

    result = run_training(
        Path(args.dataset),
        epochs=args.epochs,
        lr=args.lr,
        batch_size=args.batch_size,
        seed=args.seed,
    )
    serialized = json.dumps(result, ensure_ascii=False)

    out_path = _resolve_out_path(args.out)
    if out_path is not None:
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(serialized + "\n", encoding="utf-8")

    print(serialized, flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
