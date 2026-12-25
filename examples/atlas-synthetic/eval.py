"""Stage E full-protocol evaluation entrypoint for ``examples/atlas-synthetic``."""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from model import POOL_DATA, RAW_TEST_DATA
from train import train_model


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out-dir", required=True)
    ap.add_argument("--cand-id", default="baseline")
    ap.add_argument("--steps", type=int, default=40)
    args = ap.parse_args()

    out_dir = Path(args.out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    variant = "double_w" if hashlib.sha256(args.cand_id.encode("utf-8")).digest()[0] % 2 == 0 else "base"
    model, curve = train_model(list(range(len(POOL_DATA))), steps=args.steps, seed=7, variant=variant)
    test_mse = sum((model.predict(r["x"]) - r["y"]) ** 2 for r in RAW_TEST_DATA) / len(RAW_TEST_DATA)
    payload = {
        "cand_id": args.cand_id,
        "metrics": {"val_loss": round(test_mse, 6), "latency": round(0.05 * model.param_count(), 4)},
        "train_final": round(curve[-1], 6),
    }
    (out_dir / "output.json").write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"val_val_loss={test_mse:.6f}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
