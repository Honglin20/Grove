#!/usr/bin/env python3
"""Fast streaming-guarded architecture probe for ``examples/nas-agent``.

Verifies model instantiation, input/output tensor contracts, exact trainable parameter
count (``params``), real wall-clock forward-pass latency (``latency_ms``), analytic
backward gradient health, and a 3-step gradient-flow + loss-descent ``proxy_score``.
"""

from __future__ import annotations

import argparse
import json
import math
import os
import sys
import time
from pathlib import Path
from typing import Any

REPO_DIR = Path(__file__).resolve().parents[1]
SRC_DIR = REPO_DIR / "src"
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))


def _softmax_cross_entropy(logits: list[list[float]], targets: list[int]) -> tuple[float, list[list[float]]]:
    batch_size = len(logits)
    if batch_size == 0:
        raise ValueError("Empty batch passed to _softmax_cross_entropy")
    total_loss = 0.0
    grad_logits: list[list[float]] = []

    for row, y in zip(logits, targets, strict=False):
        if any(not math.isfinite(v) for v in row):
            return float("nan"), []
        m = max(row)
        exps = [math.exp(v - m) for v in row]
        denom = sum(exps)
        if denom <= 0.0 or not math.isfinite(denom):
            return float("nan"), []
        probs = [e / denom for e in exps]
        p_true = max(probs[y], 1e-15)
        total_loss -= math.log(p_true)
        g_row = [p / batch_size for p in probs]
        g_row[y] -= 1.0 / batch_size
        grad_logits.append(g_row)

    return total_loss / batch_size, grad_logits


def _resolve_out_path(raw_out: str | None) -> Path | None:
    candidate = (raw_out or "").strip()
    if candidate in ("", "$OUTPUT_JSON", "$GROVE_OUTPUT_JSON"):
        candidate = (os.environ.get("GROVE_OUTPUT_JSON") or os.environ.get("OUTPUT_JSON") or "").strip()
    return Path(candidate) if candidate else None


def run_probe(dataset_path: Path, *, batch_size: int = 32, repeats: int = 6) -> dict[str, Any]:
    from tinynet.blocks import count_parameters
    from tinynet.model import build_model

    payload = json.loads(dataset_path.read_text(encoding="utf-8"))
    in_dim = int(payload["in_dim"])
    num_classes = int(payload["num_classes"])
    train_x: list[list[float]] = payload["train"]["x"][:batch_size]
    train_y: list[int] = [int(y) for y in payload["train"]["y"][:batch_size]]

    model = build_model(in_dim=in_dim, num_classes=num_classes)
    params = count_parameters(model)
    if params <= 0:
        raise ValueError(f"Model must expose > 0 trainable parameters, got {params}")

    # 1. Shape & numerical sanity check + warmup forward pass
    logits0 = model.forward(train_x)
    if not isinstance(logits0, list) or len(logits0) != len(train_x):
        raise ValueError(f"Expected output batch length {len(train_x)}, got {type(logits0).__name__}")
    if any(not isinstance(r, list) or len(r) != num_classes for r in logits0):
        raise ValueError(f"Expected each output row to have length {num_classes}")

    loss0, grad0 = _softmax_cross_entropy(logits0, train_y)
    if not math.isfinite(loss0):
        print("probe step 0: loss = NaN", flush=True)
        raise FloatingPointError("Non-finite initial forward loss")

    # 2. Measure real forward-pass latency (ms per batch)
    t_start = time.perf_counter()
    for _ in range(max(1, repeats)):
        _ = model.forward(train_x)
    elapsed_s = time.perf_counter() - t_start
    latency_ms = max(0.001, (elapsed_s * 1000.0) / max(1, repeats))

    # 3. Analytic backward pass & 3-step probing proxy score (gradient health + fast loss drop)
    model.zero_grad()
    _ = model.forward(train_x)
    _ = model.backward(grad0)

    sq_grad = 0.0
    for _, grads in model.parameters():
        for g in grads:
            if not math.isfinite(g):
                print("probe step 0: grad = NaN", flush=True)
                raise FloatingPointError("Non-finite parameter gradient")
            sq_grad += g * g
    grad_norm = math.sqrt(sq_grad)

    # Perform 3 fast normalized probing steps with lightweight Adam-like momentum
    probe_model = build_model(in_dim=in_dim, num_classes=num_classes)
    m_bufs = [[0.0] * len(w) for w, _ in probe_model.parameters()]
    v_bufs = [[0.0] * len(w) for w, _ in probe_model.parameters()]
    lr = 0.03
    last_loss = loss0
    for step_idx in range(1, 5):
        probe_model.zero_grad()
        lg = probe_model.forward(train_x)
        step_loss, step_grad = _softmax_cross_entropy(lg, train_y)
        if not math.isfinite(step_loss):
            print(f"probe step {step_idx}: loss = NaN", flush=True)
            raise FloatingPointError("Non-finite probing loss")
        probe_model.backward(step_grad)
        for p_idx, (weights, grads) in enumerate(probe_model.parameters()):
            mb = m_bufs[p_idx]
            vb = v_bufs[p_idx]
            bc1 = 1.0 - (0.9 ** step_idx)
            bc2 = 1.0 - (0.999 ** step_idx)
            for i, g in enumerate(grads):
                if not math.isfinite(g):
                    print(f"probe step {step_idx}: grad = NaN", flush=True)
                    raise FloatingPointError("Non-finite probing gradient")
                mb[i] = 0.9 * mb[i] + 0.1 * g
                vb[i] = 0.999 * vb[i] + 0.001 * g * g
                m_hat = mb[i] / bc1
                v_hat = vb[i] / bc2
                weights[i] -= lr * m_hat / (math.sqrt(v_hat) + 1e-8)
        last_loss = step_loss

    rel_drop = max(0.0, (loss0 - last_loss) / max(loss0, 1e-6))
    grad_signal = math.tanh(grad_norm * 1.2)
    drop_signal = math.tanh(rel_drop * 2.8)
    proxy_score = min(1.0, max(0.01, 0.30 * grad_signal + 0.70 * drop_signal))

    return {
        "valid": True,
        "params": int(params),
        "latency_ms": round(latency_ms, 4),
        "proxy_score": round(proxy_score, 4),
        "initial_loss": round(loss0, 4),
        "probed_loss": round(last_loss, 4),
        "grad_norm": round(grad_norm, 4),
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Probe TinyNet architecture validity, latency, params, and proxy score."
    )
    parser.add_argument("--dataset", default=str(REPO_DIR / "data" / "dataset.json"), help="Path to dataset JSON")
    parser.add_argument("--batch-size", type=int, default=32, help="Mini-batch size for probe")
    parser.add_argument("--repeats", type=int, default=6, help="Timed forward-pass repetitions")
    parser.add_argument("--out", default="", help="Output JSON path (or $OUTPUT_JSON)")
    args = parser.parse_args(argv)

    result = run_probe(Path(args.dataset), batch_size=args.batch_size, repeats=args.repeats)
    serialized = json.dumps(result, ensure_ascii=False)

    out_path = _resolve_out_path(args.out)
    if out_path is not None:
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(serialized + "\n", encoding="utf-8")

    print(serialized, flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
