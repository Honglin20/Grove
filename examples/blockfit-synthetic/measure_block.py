"""Deterministic + hardware-realistic single-block profiler for blockfit-synthetic (CPU testbed)."""

from __future__ import annotations

import argparse
import json
from pathlib import Path


def profile_exported_block(item_dir: Path, onnx_path: str) -> dict[str, object]:
    """Compute reproducible single-block operator latency breakdown from exported ONNX / block_meta.json.

    Models an embedded baseband NPU where:
    - Memory-bound per-token Softmax and LayerNormalization dominate small-tensor latency
    - Layout Transposes incur DMA overhead
    - Compute-bound MatMul/Conv scale with MACs, penalized 1.25x when widths are not multiples of 16.
    """
    meta_path = item_dir / "block_meta.json"
    meta = json.loads(meta_path.read_text(encoding="utf-8")) if meta_path.is_file() else {}
    macs = float(meta.get("macs") or 50000.0)
    widths = [int(w) for w in (meta.get("widths") or [])]
    unaligned = any(w > 16 and (w % 16) != 0 for w in widths)
    align_pen = 1.25 if unaligned else 1.0

    op_counts: dict[str, int] = dict(meta.get("onnx_ops") or meta.get("op_counts") or {})
    if onnx_path and Path(onnx_path).is_file() and not meta.get("onnx_ops"):
        try:
            import onnx

            proto = onnx.load(onnx_path)
            op_counts = {}
            for node in proto.graph.node:
                op_counts[node.op_type] = op_counts.get(node.op_type, 0) + 1
        except Exception:
            pass

    def _cnt(*names: str) -> int:
        total = 0
        lowered = {k.lower(): int(v) for k, v in op_counts.items()}
        for nm in names:
            total += lowered.get(nm.lower(), 0)
        return total

    n_softmax = _cnt("Softmax", "fn:softmax")
    n_ln = _cnt("LayerNormalization", "LayerNorm", "fn:layer_norm")
    n_trans = _cnt("Transpose", "Permute")
    n_conv = _cnt("Conv", "Conv1d", "Conv2d")

    t_matmul = round((macs / 1.2e6) * align_pen, 4)
    t_softmax = round(0.14 * n_softmax, 4)
    t_ln = round(0.045 * max(n_ln, 0), 4)
    t_trans = round(0.018 * min(n_trans, 8), 4)
    t_conv = round(0.020 * n_conv, 4)
    t_misc = 0.025

    raw_ops = [
        ("Softmax", t_softmax, "memory"),
        ("MatMul", t_matmul, "compute"),
        ("LayerNormalization", t_ln, "memory"),
        ("Transpose", t_trans, "layout"),
        ("Conv", t_conv, "compute"),
        ("Elementwise", t_misc, "memory"),
    ]
    active = [(name, t, bnd) for name, t, bnd in raw_ops if t > 0]
    total_ms = round(sum(t for _, t, _ in active), 4)
    ops_out = [
        {"op": name, "time_ms": t, "share": round(t / max(total_ms, 1e-9), 4), "bound": bnd}
        for name, t, bnd in sorted(active, key=lambda x: -x[1])
    ]
    return {"latency_ms": total_ms, "ops": ops_out}


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--item-dir", required=True)
    ap.add_argument("--onnx", default="")
    ap.add_argument("--out-dir", default="")
    args = ap.parse_args()

    res = profile_exported_block(Path(args.item_dir), args.onnx)
    if args.out_dir:
        out_p = Path(args.out_dir)
        out_p.mkdir(parents=True, exist_ok=True)
        (out_p / "latency.json").write_text(json.dumps(res, indent=2), encoding="utf-8")
    print(json.dumps(res), flush=True)


if __name__ == "__main__":
    main()
