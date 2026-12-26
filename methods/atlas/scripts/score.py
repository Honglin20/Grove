"""Candidate scoring script (``score.py``) wrapping ``scoring.py``."""

from __future__ import annotations

import argparse
import importlib.util
import json
import math
import sys
from pathlib import Path
from typing import Any


def _load_scoring() -> Any:
    path = Path(__file__).resolve().parents[1] / "scoring.py"
    spec = importlib.util.spec_from_file_location("_atlas_score_mod", str(path))
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    sys.modules["_atlas_score_mod"] = mod
    spec.loader.exec_module(mod)
    return mod


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--input", required=True)
    ap.add_argument("--out", required=True)
    args = ap.parse_args()

    scoring = _load_scoring()
    payload = json.loads(Path(args.input).read_text(encoding="utf-8"))
    view_means = payload.get("view_means") or {}
    base_by_view = payload.get("baseline_by_view") or {}
    sigma_by_view = payload.get("sigma_by_view") or {}
    direction = str(payload.get("primary_direction") or "min")
    view_z: dict[str, float] = {}
    for vid, val in view_means.items():
        if vid in base_by_view and vid in sigma_by_view:
            z_val = scoring.z_score(float(val), float(base_by_view[vid]), float(sigma_by_view[vid]), direction)
            view_z[vid] = round(z_val, 6)
    agg_a, worst_z = scoring.aggregate_accuracy(view_z)
    d_score = scoring.direction_score(
        str(payload.get("direction_type") or "accuracy"),
        agg_a,
        payload.get("latency"),
        payload.get("base_latency"),
        accuracy_tolerance=float(payload.get("accuracy_tolerance", 1.0)),
        dual_objective=bool(payload.get("dual_objective", True)),
    )
    out = {
        "view_z": view_z,
        "agg_a": round(agg_a, 6) if agg_a is not None else None,
        "worst_z": round(worst_z, 6) if worst_z is not None else None,
        "dir_score": round(d_score, 6) if math.isfinite(d_score) else None,
    }
    out_path = Path(args.out).resolve()
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
