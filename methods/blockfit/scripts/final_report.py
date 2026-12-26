"""Render the final BlockFit acceptance report with per-rung Pareto fronts (Full, Rung 2, Rung 1)."""

from __future__ import annotations

import argparse
import importlib.util
import json
import sys
from pathlib import Path
from typing import Any


def _load_common() -> Any:
    name = "_blockfit_common"
    if name in sys.modules:
        return sys.modules[name]
    spec = importlib.util.spec_from_file_location(name, Path(__file__).resolve().parent / "_bf_common.py")
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


common = _load_common()


def _rank_accepted(cands: list[dict[str, Any]]) -> list[dict[str, Any]]:
    accepted = [c for c in cands if c.get("accepted")]

    def _key(c: dict[str, Any]) -> tuple[int, float, float, int]:
        mech_bonus = 1 if c.get("mech_status") == "pass" else 0
        gain_full = float(c.get("gain_full") or 0.0)
        lat = float(c.get("latency_ms") or 1e9)
        novelty = int(c.get("novelty") or 0)
        return (-mech_bonus, -gain_full, lat, -novelty)

    return sorted(accepted, key=_key)


def _render_rung_table(cands: list[dict[str, Any]], front_flag: str, gain_key: str) -> list[str]:
    members = [c for c in cands if c.get(front_flag) and c.get(gain_key) is not None]
    if not members:
        return ["- *(No candidates completed this rung yet)*"]
    members.sort(key=lambda c: float(c.get("latency_ms") or 1e9))
    return [
        "| ID | Accepted | Lineage | Title | Category | Block Latency (ms) | Gain vs Baseline | Params | MACs |",
        "|---|---|---|---|---|---:|---:|---:|---:|",
        *(
            f"| `{c.get('id')}` | {'YES' if c.get('accepted') else ''} | `{c.get('lineage')}` | "
            f"{c.get('title') or ''} | `{c.get('category')}` | {c.get('latency_ms')} | "
            f"{c.get(gain_key)} | {c.get('params')} | {c.get('macs')} |"
            for c in members
        ),
    ]


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--data", required=True)
    ap.add_argument("--out", required=True)
    args = ap.parse_args()

    out_dir = Path(args.out).resolve()
    out_dir.mkdir(parents=True, exist_ok=True)
    data: dict[str, Any] = json.loads(args.data)

    cands = list(data.get("candidates") or [])
    ranked_acc = _rank_accepted(cands)
    base = data.get("baseline") or {}

    lines: list[str] = [
        f"# BlockFit Final Report — `{data.get('block_target')}`",
        "",
        "## 1. Acceptance Summary",
        (
            f"- **Primary metric**: `{data.get('metric')}` (`{data.get('direction')}`), "
            f"required gain `>= {data.get('need')}`"
        ),
        f"- **Baseline full-data 2-seed mean**: `{base.get('full_mean')}` (best lr scale `{base.get('full_best_lr')}`)",
        (
            f"- **Baseline block latency**: `{base.get('latency_ms')}` ms | "
            f"**Target**: `<= {data.get('latency_target_ms')}` ms"
        ),
        f"- **Evaluated candidates**: `{data.get('evaluated')}` across `{data.get('campaigns')}` campaign(s)",
        f"- **Accepted candidate(s)**: `{', '.join(c['id'] for c in ranked_acc) or 'none'}`",
    ]

    if ranked_acc:
        best = ranked_acc[0]
        lines += [
            "",
            "## 2. Recommended Accepted Block",
            f"- **Candidate**: `{best['id']}` — **{best.get('title') or ''}** "
            f"(lineage `{best.get('lineage')}`, category `{best.get('category')}`)",
            f"- **Full-data 2-seed gain**: `{best.get('gain_full')}` "
            f"(seeds `{best.get('full')}`, lr scale `{best.get('best_lr')}`)",
            f"- **Single-block latency**: `{best.get('latency_ms')}` ms | "
            f"**Params**: `{best.get('params')}` | **MACs**: `{best.get('macs')}`",
            f"- **Mechanism & bottleneck shift**: {best.get('mechanism') or ''} "
            f"(mech check `{best.get('mech_status')}`, bottleneck `{best.get('bneck_diff') or 'n/a'}`)",
            f"- **Plan / Patch**: `{best.get('plan_path')}` / `{best.get('patch')}`",
        ]

    lines += ["", "## 3. Multi-Fidelity Pareto Fronts", "", "### 3.1 Full-Dataset Ground-Truth Pareto Front (2 seeds)"]
    lines += _render_rung_table(cands, "front_full", "gain_full")
    lines += ["", "### 3.2 Rung-2 Confirmed Pareto Front (LR Sweep + 2 seeds)"]
    lines += _render_rung_table(cands, "front_r2", "gain2")
    lines += ["", "### 3.3 Rung-1 Fast-Screening Pareto Front (1 seed)"]
    lines += _render_rung_table(cands, "front_r1", "gain1")

    notes = list(data.get("notes") or [])
    if notes:
        lines += ["", "## 4. Distilled Wireless × Hardware Design Rules"]
        for n in notes:
            if isinstance(n, dict):
                lines.append(
                    f"- **When** {n.get('trigger')} -> **Do** {n.get('action')} *(evidence: {n.get('evidence')})*"
                )

    md_path = out_dir / "final_report.md"
    json_path = out_dir / "final_report.json"
    md_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    json_path.write_text(json.dumps(data, ensure_ascii=False, indent=2, default=str), encoding="utf-8")
    common.emit_json({"report": str(md_path), "report_json": str(json_path)}, out_dir / "report_meta.json")


if __name__ == "__main__":
    main()
