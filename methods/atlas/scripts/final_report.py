"""Stage E script: generate ``final_report.json`` and ``atlas_report.md``."""

from __future__ import annotations

import argparse
import importlib.util
import json
import sys
from pathlib import Path
from typing import Any


def _load_scoring() -> Any:
    path = Path(__file__).resolve().parents[1] / "scoring.py"
    spec = importlib.util.spec_from_file_location("_atlas_rep_scoring", str(path))
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    sys.modules["_atlas_rep_scoring"] = mod
    spec.loader.exec_module(mod)
    return mod


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--input", required=True)
    ap.add_argument("--out-json", required=True)
    ap.add_argument("--out-md", required=True)
    args = ap.parse_args()

    scoring = _load_scoring()
    data = json.loads(Path(args.input).read_text(encoding="utf-8"))
    direction = str(data.get("primary_direction") or "min")
    selection = list(data.get("final_selection") or ())
    final_results = data.get("final_results") or {}
    degradations = list(data.get("degradations") or ())
    lowfi_vals: list[float] = []
    full_vals: list[float] = []
    rows: list[dict[str, Any]] = []
    for item in selection:
        cid = str(item["id"])
        fr = final_results.get(cid) or {}
        low = item.get("agg_a")
        full = fr.get("primary")
        rows.append(
            {
                "id": cid,
                "bucket": item.get("bucket"),
                "reason": item.get("reason"),
                "lowfi_a": low,
                "full_primary": full,
            }
        )
        if isinstance(low, (int, float)) and isinstance(full, (int, float)):
            lowfi_vals.append(float(low))
            full_vals.append(-float(full) if direction == "min" else float(full))
    tau = round(scoring.kendall_tau(lowfi_vals, full_vals), 4) if len(lowfi_vals) >= 2 else None
    best_row = None
    valid_rows = [r for r in rows if isinstance(r.get("full_primary"), (int, float))]
    if valid_rows:
        best_row = (
            min(valid_rows, key=lambda r: float(r["full_primary"]))
            if direction == "min"
            else max(valid_rows, key=lambda r: float(r["full_primary"]))
        )
    elif rows:
        best_row = rows[0]

    report = {
        "dual_objective": bool(data.get("dual_objective", False)),
        "single_view_mode": bool(data.get("single_view_mode", False)),
        "protocol_fingerprint": data.get("protocol_fingerprint"),
        "views": list(data.get("views") or ()),
        "evaluated_count": int(data.get("evaluated_count", 0)),
        "attempt_count": int(data.get("attempt_count", 0)),
        "selection": rows,
        "recommended": best_row,
        "lowfi_full_tau": tau,
        "degradations": degradations,
    }
    Path(args.out_json).parent.mkdir(parents=True, exist_ok=True)
    Path(args.out_json).write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")

    md = [
        "# Atlas 最终实验报告",
        "",
        f"- **模式**：`{'双目标' if report['dual_objective'] else '单目标'}`",
        f"- **视图数量**：`{len(report['views'])}`" + ("（单视图模式）" if report["single_view_mode"] else ""),
        f"- **协议指纹**：`{report['protocol_fingerprint']}`",
        f"- **低保真 vs 完整训练 Kendall τ**：`{tau if tau is not None else 'N/A'}`",
        f"- **推荐候选**：`{best_row['id'] if best_row else '无'}`",
        "",
        "## 最终入选与完整结果",
    ]
    md.extend(
        f"- `{r['id']}` ({r['bucket']}): 低保真 A={r['lowfi_a']}, 完整指标={r['full_primary']} — {r['reason']}"
        for r in rows
    )
    if degradations:
        md.extend(["", "## 自动降级记录"])
        md.extend(f"- `[{d.get('stage')}/{d.get('code')}]` {d.get('message')}" for d in degradations)
    Path(args.out_md).parent.mkdir(parents=True, exist_ok=True)
    Path(args.out_md).write_text("\n".join(md) + "\n", encoding="utf-8")
    print(f"final_report: recommended={best_row['id'] if best_row else None} tau={tau}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
