"""Execute candidate training, stage anonymized blind artifact, and publish read-only snapshot to commons/bundles/."""

from __future__ import annotations

import argparse
import json
import math
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path
from typing import Any


def _is_num(val: Any) -> bool:
    return not isinstance(val, bool) and isinstance(val, (int, float)) and math.isfinite(float(val))


def _write_out(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")


def _extract_train_metric(metrics: dict[str, Any], preferred: str) -> tuple[str, float | None]:
    if preferred and _is_num(metrics.get(preferred)):
        return preferred, float(metrics[preferred])
    skip_keys = {"seed", "epochs", "epoch", "steps", "step", "latency_ms", "latency"}
    for key, val in metrics.items():
        if _is_num(val) and str(key).lower() not in skip_keys:
            return str(key), float(val)
    return preferred or "train_metric", None


def _copy_clean_bundle(source: Path, dst_dir: Path) -> None:
    if dst_dir.exists():
        shutil.rmtree(dst_dir)
    dst_dir.mkdir(parents=True, exist_ok=True)
    skip_names = {"train_metrics.json", "sim_metrics.json", "prereg.json"}
    for item in sorted(source.iterdir()):
        if item.name in skip_names or item.name.startswith("log"):
            continue
        dst = dst_dir / item.name
        if item.is_dir():
            shutil.copytree(item, dst)
        elif item.is_file():
            shutil.copy2(item, dst)


def _publish_commons_bundle(
    work_dir: Path | None,
    *,
    model_id: str,
    island: str,
    title: str,
    source: Path,
    train_val: float,
) -> None:
    if work_dir is None:
        return
    bundles_root = work_dir / "commons" / "bundles"
    dst = bundles_root / model_id
    _copy_clean_bundle(source, dst)
    idx_path = bundles_root / "index.json"
    data: dict[str, Any] = {"bundles": []}
    if idx_path.is_file():
        try:
            loaded = json.loads(idx_path.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                data = loaded
        except ValueError:
            pass
    entries = [b for b in (data.get("bundles") or []) if isinstance(b, dict) and b.get("id") != model_id]
    entries.append(
        {
            "id": model_id,
            "island": island,
            "title": title,
            "bundle_dir": str(dst),
            "mode": "trained",
            "train_val": train_val,
            "sim_gain": None,
        }
    )
    data["bundles"] = entries
    _write_out(idx_path, data)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--model-id", required=True)
    ap.add_argument("--seed", type=int, default=0)
    ap.add_argument("--vault-dir", type=Path, required=True)
    ap.add_argument("--work-dir", type=Path, default=None)
    ap.add_argument("--out", type=Path, required=True)
    args = ap.parse_args()

    train_cmd: list[str] = json.loads(os.environ["SIMBRIDGE_TRAIN_CMD"])
    preferred_metric = os.environ.get("SIMBRIDGE_TRAIN_METRIC", "").strip()
    island = os.environ.get("SIMBRIDGE_ISLAND", "baseline").strip()
    title = os.environ.get("SIMBRIDGE_TITLE", args.model_id).strip()

    model_vault = args.vault_dir.resolve() / "models" / args.model_id
    train_out = model_vault / "train_out"
    art_dir = train_out / "artifact"
    anon_dir = model_vault / "anon_artifact"
    art_dir.mkdir(parents=True, exist_ok=True)

    resolved_argv = [
        tok.replace("{out_dir}", str(train_out))
        .replace("{artifact_dir}", str(art_dir))
        .replace("{seed}", str(args.seed))
        .replace("$GROVE_PYTHON", sys.executable)
        for tok in train_cmd
    ]

    t0 = time.monotonic()
    proc = subprocess.run(resolved_argv, check=False)
    elapsed = round(time.monotonic() - t0, 3)
    if proc.returncode != 0:
        _write_out(args.out, {"ok": False, "model_id": args.model_id, "error": f"train_cmd exited {proc.returncode}"})
        return proc.returncode

    metrics_file = train_out / "train_metrics.json"
    if not metrics_file.is_file():
        _write_out(args.out, {"ok": False, "model_id": args.model_id, "error": f"Missing {metrics_file}"})
        return 1

    try:
        metrics = json.loads(metrics_file.read_text(encoding="utf-8"))
    except ValueError as exc:
        _write_out(args.out, {"ok": False, "model_id": args.model_id, "error": f"Malformed train_metrics.json: {exc}"})
        return 1
    if not isinstance(metrics, dict):
        _write_out(args.out, {"ok": False, "model_id": args.model_id, "error": "train_metrics.json must be an object"})
        return 1

    m_name, m_val = _extract_train_metric(metrics, preferred_metric)
    if m_val is None:
        _write_out(
            args.out, {"ok": False, "model_id": args.model_id, "error": f"No finite numeric metric in {metrics}"}
        )
        return 1

    bundle_src = art_dir if (art_dir.is_dir() and any(art_dir.iterdir())) else train_out
    _copy_clean_bundle(bundle_src, anon_dir)
    _publish_commons_bundle(
        args.work_dir.resolve() if args.work_dir is not None else None,
        model_id=args.model_id,
        island=island,
        title=title,
        source=bundle_src,
        train_val=m_val,
    )
    out_payload: dict[str, Any] = {
        "ok": True,
        "model_id": args.model_id,
        "train_metric": m_name,
        "train_val": m_val,
        "metrics": metrics,
        "duration_sec": elapsed,
        "artifact_dir": str(bundle_src),
        "anon_artifact_dir": str(anon_dir),
    }
    if _is_num(metrics.get("latency_ms")) and float(metrics["latency_ms"]) > 0.0:
        out_payload["latency_ms"] = float(metrics["latency_ms"])
    _write_out(args.out, out_payload)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
