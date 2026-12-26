"""Assemble Stage-0 code-excavated business context, derivations, chip map, and fidelity into diagnosis.md."""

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


def _read_json(path_or_json: str) -> dict[str, Any]:
    if not path_or_json:
        return {}
    s = path_or_json.strip()
    if s.startswith("{"):
        try:
            return json.loads(s)
        except Exception:
            return {}
    p = Path(s)
    if p.is_file():
        try:
            data = json.loads(p.read_text(encoding="utf-8"))
            return data if isinstance(data, dict) else {}
        except Exception:
            return {}
    return {}


def _section_scope(block_target: str, contract: dict[str, Any], l_base: str, l_target: str) -> list[str]:
    lines = [
        f"# BlockFit Stage-0 Autonomous Diagnosis (`{block_target}`)",
        "",
        "## 1. Scope & Single-Block Latency Target",
        (
            f"- **Target block**: `{block_target}` "
            f"({contract.get('block_count', '?')} instances in model; everything outside is frozen)"
        ),
        f"- **Block I/O shapes**: in `{contract.get('block_in_shape')}` -> out `{contract.get('block_out_shape')}`",
        f"- **Baseline block latency**: `{l_base}` ms | **Guiding target**: `<= {l_target}` ms",
    ]
    try:
        lb, lt = float(l_base), float(l_target)
        if lb > 0 and lt > 0:
            lines.append(
                f"- **Required block speedup**: `{lb / lt:.2f}x` (`{(1.0 - lt / lb) * 100:.1f}%` latency reduction)"
            )
    except ValueError:
        pass
    return lines


def _section_anatomy(dm: dict[str, Any]) -> list[str]:
    lines = ["", "## 2. Code-Excavated Business Context, Data-Pipeline Clues & Feature Anatomy"]
    bc = dm.get("business_context") or {}
    if isinstance(bc, dict) and bc:
        if bc.get("domain_and_scenario"):
            lines.append(f"- **Wireless domain & system scenario**: {bc['domain_and_scenario']}")
        if bc.get("business_problem"):
            lines.append(f"- **Excavated business problem & objective**: {bc['business_problem']}")
        clues = bc.get("data_processing_clues") or []
        if isinstance(clues, list) and clues:
            lines.append("- **Communication principles excavated from data processing & pipeline code**:")
            lines.extend(f"  - {c}" for c in clues if c)
        if bc.get("baseline_block_mismatch"):
            lines.append(f"- **Baseline block business/chip mismatch**: {bc['baseline_block_mismatch']}")
    ta = dm.get("task_anatomy") or {}
    if isinstance(ta, dict) and ta:
        if ta.get("problem") and not (isinstance(bc, dict) and bc.get("business_problem")):
            lines.append(f"- **Problem solved by this model**: {ta['problem']}")
        if ta.get("observables_and_target"):
            lines.append(f"- **Physical observables -> target**: {ta['observables_and_target']}")
        if ta.get("why_baseline_pipeline"):
            lines.append(
                "- **Why outer pipeline is structured this way & where baseline block falls short**: "
                f"{ta['why_baseline_pipeline']}"
            )
    fa = dm.get("feature_anatomy") or []
    if isinstance(fa, list) and fa:
        lines.append("- **Per-axis & per-feature physical lineage (raw data -> preprocessing -> stem -> block)**:")
        lines.extend(
            f"  - `{item.get('name', '?')}` (`{item.get('axis_or_slice', '')}`): "
            f"{item.get('physical_meaning', '')} | *Why*: {item.get('why_used', '')} | "
            f"*Structure*: {item.get('correlation_or_sparsity', '')}"
            for item in fa
            if isinstance(item, dict)
        )
    return lines


def _section_derivations(dm: dict[str, Any], dc: dict[str, Any]) -> list[str]:
    lines = ["", "## 3. Excavated Communication Principles & Data-Verified Derivations"]
    sys_mod = dm.get("system_model") or {}
    if sys_mod.get("equations"):
        lines.append("- **Governing signal/system equations**: " + "; ".join(f"`{e}`" for e in sys_mod["equations"]))
    if sys_mod.get("assumptions"):
        lines.append("- **System/physical constraints**: " + "; ".join(str(a) for a in sys_mod["assumptions"]))
    if dc.get("classical_metric") is not None:
        lines.append(f"- **Analytical/classical reference metric on validation**: `{dc['classical_metric']}`")
    if dc.get("condition_binner"):
        lines.append(f"- **Autonomous operating-regime binner**: `{dc['condition_binner']}`")

    confirmed = set(dc.get("confirmed") or [])
    refuted = set(dc.get("refuted") or [])
    tests = dc.get("tests") or {}
    for d in dm.get("derivations") or []:
        if not isinstance(d, dict):
            continue
        did = str(d.get("id") or "?")
        dim = f" ({d['dimension']})" if d.get("dimension") else ""
        status = "CONFIRMED" if did in confirmed else ("REFUTED" if did in refuted else "UNVERIFIED")
        tinfo = tests.get(did) or {}
        chain = " -> ".join(str(x) for x in (d.get("chain") or []))
        lines.append(
            f"- **{did}{dim} [{status}]** (measured={tinfo.get('value')}, expect={tinfo.get('expect')}): {chain}"
        )
        if d.get("design_implications"):
            lines.append("  - *Bespoke block implication*: " + "; ".join(str(x) for x in d["design_implications"]))
        if d.get("predicted_effect"):
            lines.append(f"  - *Predicted business regime*: {d['predicted_effect']}")
    return lines


def _section_hardware(bmap: dict[str, Any], lat: dict[str, Any], hwr: dict[str, Any]) -> list[str]:
    lines = ["", "## 4. Target-Chip Bottleneck Map & Diagnostic Sub-Component Timings"]
    if bmap.get("summary"):
        lines.append(f"- **Summary**: {bmap['summary']}")
    if bmap.get("chip_affinity_notes"):
        lines.append(f"- **Target-chip execution affinity**: {bmap['chip_affinity_notes']}")
    for comp in bmap.get("components") or []:
        if isinstance(comp, dict):
            share = comp.get("share")
            pct = f"{float(share) * 100:.1f}%" if isinstance(share, (int, float)) else "?"
            lines.append(
                f"- `{comp.get('name')}`: **{pct}** ({comp.get('bound', 'unknown')}) — {comp.get('evidence', '')}"
            )

    items_lat = (lat.get("items") or {}) if isinstance(lat, dict) else {}
    if len(items_lat) > 1:
        lines.append("- **Diagnostic sub-component isolation latencies (NOT design templates)**:")
        lines.extend(
            f"  - `{k}`: `{v['latency_ms']}` ms"
            for k, v in sorted(items_lat.items())
            if isinstance(v, dict) and "latency_ms" in v
        )

    if hwr.get("rules"):
        lines.append("- **Chip hardware rules**:")
        lines.extend(
            f"  - [{'HARD' if r.get('hard') else 'SOFT'}] `{r.get('id')}`: "
            f"{r.get('statement')} ({r.get('evidence', '')})"
            for r in hwr["rules"]
            if isinstance(r, dict)
        )
    return lines


def _section_fidelity(auto_plan: dict[str, Any], proto: dict[str, Any]) -> list[str]:
    lines = ["", "## 5. Autonomous Multi-Fidelity Protocol & Diagnostic Sub-Component Sensitivity"]
    if auto_plan:
        lines.append(
            f"- **Estimated full-training duration**: `{auto_plan.get('t_full_est_s')}s` "
            f"(regime `{auto_plan.get('regime')}`, target rung1 `{auto_plan.get('t_r1_target_s')}s`, "
            f"min optimizer steps `{auto_plan.get('min_steps')}`)"
        )
    r1 = proto.get("rung1") or {}
    r2 = proto.get("rung2") or {}
    if r1:
        lines.append(
            f"- **Selected Rung 1**: fraction `{r1.get('fraction')}`, epochs `{r1.get('epochs')}`, "
            f"cost `{r1.get('cost_s')}s`, sigma `{r1.get('sigma')}`, Kendall tau `{r1.get('tau')}`"
        )
    if r2:
        lines.append(
            f"- **Selected Rung 2**: fraction `{r2.get('fraction')}`, epochs `{r2.get('epochs')}`, "
            f"cost `{r2.get('cost_s')}s`, sigma `{r2.get('sigma')}`"
        )
    lines.append(
        f"- **Gain retention kappa**: `{proto.get('kappa', 1.0)}` | "
        f"**Slow-start categories**: `{proto.get('slow_start') or []}`"
    )
    if proto.get("ablations_summary"):
        lines.append("- **Diagnostic baseline sub-component sensitivity (for redundancy/cost insight only)**:")
        lines.extend(
            f"  - Diagnostic `{ab.get('name')}` [{ab.get('category')}]: "
            f"gain_r1={ab.get('gain_r1')}, gain_ref={ab.get('gain_ref')}"
            for ab in (proto.get("ablations_summary") or [])
            if isinstance(ab, dict)
        )
    return lines


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--research-doc", default="")
    ap.add_argument("--block-target", required=True)
    ap.add_argument("--contract", default="{}")
    ap.add_argument("--auto-plan", default="{}")
    ap.add_argument("--domain-model", default="")
    ap.add_argument("--domain-check", default="{}")
    ap.add_argument("--bottleneck", default="")
    ap.add_argument("--hw-rules", default="")
    ap.add_argument("--latency-json", default="")
    ap.add_argument("--protocol", default="")
    ap.add_argument("--l-base", default="")
    ap.add_argument("--l-target", default="")
    ap.add_argument("--out", required=True)
    args = ap.parse_args()

    out_dir = Path(args.out).resolve()
    out_dir.mkdir(parents=True, exist_ok=True)

    contract = _read_json(args.contract)
    auto_plan = _read_json(args.auto_plan)
    dm = _read_json(args.domain_model)
    dc = _read_json(args.domain_check)
    bmap = _read_json(args.bottleneck)
    hwr = _read_json(args.hw_rules)
    lat = _read_json(args.latency_json)
    proto = _read_json(args.protocol)

    lines = [
        *_section_scope(args.block_target, contract, args.l_base, args.l_target),
        *_section_anatomy(dm),
        *_section_derivations(dm, dc),
        *_section_hardware(bmap, lat, hwr),
        *_section_fidelity(auto_plan, proto),
    ]
    md_path = out_dir / "diagnosis.md"
    md_path.write_text("\n".join(lines) + "\n", encoding="utf-8")

    r1 = proto.get("rung1") or {}
    confirmed = sorted(set(dc.get("confirmed") or []))
    headline = (
        f"Confirmed derivations: {confirmed}; baseline block {args.l_base} ms -> target {args.l_target} ms; "
        f"est full {auto_plan.get('t_full_est_s', '?')}s; rung1={r1.get('fraction')}x{r1.get('epochs')}ep"
    )
    common.emit_json({"diagnosis_md": str(md_path), "headline": headline}, out_dir / "diagnosis_meta.json")


if __name__ == "__main__":
    main()
