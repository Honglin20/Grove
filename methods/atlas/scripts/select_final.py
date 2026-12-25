"""Stage E script: select Y candidates for full training."""

from __future__ import annotations

import argparse
import importlib.util
import json
import sys
from pathlib import Path
from typing import Any


def _load_scoring() -> Any:
    path = Path(__file__).resolve().parents[1] / "scoring.py"
    spec = importlib.util.spec_from_file_location("_atlas_sel_scoring", str(path))
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    sys.modules["_atlas_sel_scoring"] = mod
    spec.loader.exec_module(mod)
    return mod


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--input", required=True)
    ap.add_argument("--out", required=True)
    args = ap.parse_args()

    scoring = _load_scoring()
    payload = json.loads(Path(args.input).read_text(encoding="utf-8"))
    selected = scoring.select_final_candidates(
        list(payload.get("cands") or ()),
        int(payload.get("final_top", 2)),
        dual_objective=bool(payload.get("dual_objective", True)),
        final_priority=str(payload.get("final_priority") or "balanced"),
        accuracy_tolerance=float(payload.get("accuracy_tolerance", 1.0)),
        selection_ratios=payload.get("selection_ratios"),
        lowfi_unreliable=bool(payload.get("lowfi_unreliable", False)),
    )
    out_path = Path(args.out).resolve()
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps({"selection": selected}, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"select_final: selected={len(selected)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
