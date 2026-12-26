"""Idempotent view evaluation script (``run_view.py``) printing ``step k/B`` progress lines."""

from __future__ import annotations

import argparse
import hashlib
import importlib.util
import json
import sys
import time
from pathlib import Path
from typing import Any


def _file_hash(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _verify_lock(proj: Path, manifest_path: Path, lock_path: Path, fidelity_path: Path | None) -> None:
    if not lock_path.is_file():
        raise RuntimeError(f"Protocol hash lock file missing: {lock_path}")
    lock = json.loads(lock_path.read_text(encoding="utf-8"))
    adapter_path = proj / "atlas_harness" / "adapter.py"
    if not adapter_path.is_file() or _file_hash(adapter_path) != lock.get("adapter_hash"):
        raise RuntimeError("Protocol hash lock mismatch: atlas_harness/adapter.py")
    if lock.get("manifest_hash") and (
        not manifest_path.is_file() or _file_hash(manifest_path) != lock.get("manifest_hash")
    ):
        raise RuntimeError("Protocol hash lock mismatch: views/manifest.json")
    if lock.get("fidelity_hash") and (
        fidelity_path is None or not fidelity_path.is_file() or _file_hash(fidelity_path) != lock.get("fidelity_hash")
    ):
        raise RuntimeError("Protocol hash lock mismatch: fidelity.json")


def _load_adapter(proj: Path) -> Any:
    path = proj / "atlas_harness" / "adapter.py"
    spec = importlib.util.spec_from_file_location("atlas_user_adapter", str(path))
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    sys.modules["atlas_user_adapter"] = mod
    spec.loader.exec_module(mod)
    return mod


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--project-dir", required=True)
    ap.add_argument("--manifest", required=True)
    ap.add_argument("--key", required=True)
    ap.add_argument("--view-id", required=True)
    ap.add_argument("--seed", type=int, default=0)
    ap.add_argument("--steps", type=int, default=20)
    ap.add_argument("--primary-metric", default="val_loss")
    ap.add_argument("--out-dir", required=True)
    ap.add_argument("--lock", default="")
    ap.add_argument("--fidelity", default="")
    args = ap.parse_args()

    out_dir = Path(args.out_dir).resolve()
    out_dir.mkdir(parents=True, exist_ok=True)
    metrics_path = out_dir / "metrics.json"
    if metrics_path.is_file():
        existing = json.loads(metrics_path.read_text(encoding="utf-8"))
        if existing.get("key") == args.key and existing.get("status") == "ok":
            print(f"cache_hit key={args.key}")
            return 0

    t0 = time.perf_counter()
    proj = Path(args.project_dir).resolve()
    manifest_path = Path(args.manifest).resolve()
    if args.lock:
        fid_path = Path(args.fidelity).resolve() if args.fidelity else None
        _verify_lock(proj, manifest_path, Path(args.lock).resolve(), fid_path)
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    view = manifest["views"][args.view_id]
    adapter = _load_adapter(proj)

    curve, ev, _ = adapter.train_steps(
        indices=view["train"],
        eval_indices=view["val"],
        steps=args.steps,
        seed=args.seed,
    )
    stride = max(1, len(curve) // 5)
    for idx, loss_v in enumerate(curve, start=1):
        if idx == 1 or idx == len(curve) or idx % stride == 0:
            print(f"step {idx}/{len(curve)} train_loss={float(loss_v):.6f}")

    metrics = dict((ev.get("metrics") if isinstance(ev, dict) else None) or {})
    primary_val = metrics.get(args.primary_metric)
    if primary_val is not None:
        print(f"val_{args.primary_metric}={float(primary_val):.6f}")

    dur = round(time.perf_counter() - t0, 4)
    payload = {
        "key": args.key,
        "status": "ok",
        "view_id": args.view_id,
        "seed": args.seed,
        "steps": args.steps,
        "metrics": metrics,
        "duration_s": dur,
    }
    metrics_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    curve_pts = [[i + 1, round(float(v), 6)] for i, v in enumerate(curve)]
    (out_dir / "curve.json").write_text(json.dumps({"key": args.key, "points": curve_pts}), encoding="utf-8")
    (out_dir / "output.json").write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
