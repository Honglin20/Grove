"""Seal pre-reg receipt, execute Stage-1 Sentinel or Stage-2 Full simulation, and update ledgers & baseline cache."""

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


def _extract_sim_results(
    raw: dict[str, Any],
    preferred_metric: str,
    cases_filter: list[str],
) -> tuple[str, float | None, dict[str, float]]:
    cases_raw = raw.get("cases")
    cases: dict[str, float] = {}
    if isinstance(cases_raw, dict):
        for k, v in cases_raw.items():
            if _is_num(v):
                cases[str(k)] = float(v)
    if cases_filter and cases:
        filtered = {k: v for k, v in cases.items() if k in cases_filter}
        if filtered:
            return preferred_metric or "sim_gain", round(sum(filtered.values()) / len(filtered), 5), filtered

    if preferred_metric and _is_num(raw.get(preferred_metric)):
        return preferred_metric, float(raw[preferred_metric]), cases
    if _is_num(raw.get("sim_gain")):
        return "sim_gain", float(raw["sim_gain"]), cases
    for k, v in raw.items():
        if k != "cases" and _is_num(v):
            return str(k), float(v), cases
    if cases:
        return preferred_metric or "sim_gain", sum(cases.values()) / len(cases), cases
    return preferred_metric or "sim_gain", None, cases


def _save_m000_cache(project_dir: Path | None, entry: dict[str, Any], artifact_dir: Path) -> None:
    if project_dir is None or not artifact_dir.is_dir():
        return
    proc = subprocess.run(["git", "rev-parse", "HEAD"], cwd=project_dir, capture_output=True, text=True, check=False)
    head = proc.stdout.strip() if proc.returncode == 0 else ""
    m0_cache = project_dir / ".grove" / "simbridge_cache" / "baseline_m000"
    bundle_dst = m0_cache / "bundle"
    if bundle_dst.exists():
        shutil.rmtree(bundle_dst)
    bundle_dst.mkdir(parents=True, exist_ok=True)
    for item in sorted(artifact_dir.iterdir()):
        dst = bundle_dst / item.name
        if item.is_dir():
            shutil.copytree(item, dst)
        elif item.is_file():
            shutil.copy2(item, dst)
    _write_out(
        m0_cache / "manifest.json",
        {
            "repo_head": head,
            "train_val": entry.get("train_val"),
            "latency_ms": entry.get("latency_ms"),
            "sim_gain": entry["sim_gain"],
            "cases": entry.get("cases") or {},
            "saved_at_unix": time.time(),
        },
    )


def _update_ledgers_and_archive(work_dir: Path, entry: dict[str, Any]) -> str:
    ledger_path = work_dir / "benchmark" / "public_ledger.json"
    data: dict[str, Any] = {"models": []}
    if ledger_path.is_file():
        try:
            loaded = json.loads(ledger_path.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                data = loaded
        except ValueError:
            pass
    models_list = [m for m in (data.get("models") or []) if isinstance(m, dict) and m.get("id") != entry["id"]]
    models_list.append(entry)
    data["models"] = models_list
    _write_out(ledger_path, data)

    b_idx = work_dir / "commons" / "bundles" / "index.json"
    if b_idx.is_file():
        try:
            bdata = json.loads(b_idx.read_text(encoding="utf-8"))
            if isinstance(bdata, dict) and isinstance(bdata.get("bundles"), list):
                for item in bdata["bundles"]:
                    if isinstance(item, dict) and item.get("id") == entry["id"]:
                        item["sim_gain"] = entry["sim_gain"]
                        item["cases"] = entry["cases"]
                _write_out(b_idx, bdata)
        except ValueError:
            pass

    arch_dir = work_dir / "benchmark" / "sim_archive" / str(entry["id"])
    arch_dir.mkdir(parents=True, exist_ok=True)
    _write_out(arch_dir / "sim_record.json", entry)
    return str(arch_dir)


def _seal_prereg(vault_dir: Path, model_id: str, meta: dict[str, Any]) -> None:
    prereg_file = vault_dir / "ledger" / f"prereg_{model_id}.json"
    if not prereg_file.is_file():
        _write_out(
            prereg_file,
            {
                "model_id": model_id,
                "island": meta.get("island", "baseline"),
                "locked_at_unix": time.time(),
                "train_val": meta.get("train_val"),
                "latency_ms": meta.get("latency_ms"),
                "prereg_predictions": meta.get("prereg") or {},
            },
        )


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--model-id", required=True)
    ap.add_argument("--sim-dir", type=str, default="")
    ap.add_argument("--project-dir", type=Path, default=None)
    ap.add_argument("--vault-dir", type=Path, required=True)
    ap.add_argument("--work-dir", type=Path, required=True)
    ap.add_argument("--sim-tier", choices=("fast", "full"), default="full")
    ap.add_argument("--cases", default="")
    ap.add_argument("--job-json", type=Path, default=None)
    ap.add_argument("--job-spec", default="")
    ap.add_argument("--out", type=Path, required=True)
    args = ap.parse_args()

    if args.job_spec:
        meta: dict[str, Any] = json.loads(args.job_spec)
    elif args.job_json is not None and args.job_json.is_file():
        meta = json.loads(args.job_json.read_text(encoding="utf-8"))
    else:
        meta = json.loads(os.environ["SIMBRIDGE_SIM_JOB_JSON"])

    sim_tier = str(meta.get("sim_tier") or args.sim_tier)
    cases_list = [c.strip() for c in (args.cases or ",".join(meta.get("cases_filter") or ())).split(",") if c.strip()]
    raw_cmd: list[str] = (meta.get("sim_fast_cmd") or meta["sim_cmd"]) if sim_tier == "fast" else meta["sim_cmd"]
    preferred_metric = str(meta.get("sim_metric") or "").strip()
    vault_dir = args.vault_dir.resolve()
    work_dir = args.work_dir.resolve()
    sim_dir_str = str(Path(args.sim_dir).resolve()) if args.sim_dir.strip() else ""
    _seal_prereg(vault_dir, args.model_id, meta)

    model_dir = str(meta["artifact_dir"])
    out_sub = "fast_sim_out" if sim_tier == "fast" else "sim_out"
    sim_out = vault_dir / "models" / args.model_id / out_sub
    sim_out.mkdir(parents=True, exist_ok=True)
    cases_csv = ",".join(cases_list)
    resolved_argv = [
        tok.replace("{model_dir}", model_dir)
        .replace("{sim_dir}", sim_dir_str)
        .replace("{out_dir}", str(sim_out))
        .replace("{cases}", cases_csv)
        .replace("$GROVE_PYTHON", sys.executable)
        for tok in raw_cmd
    ]

    print(
        f"[simbridge] starting {sim_tier} simulation for {args.model_id} "
        f"(island={meta.get('island', 'baseline')}, cases={cases_csv or 'ALL'})",
        flush=True,
    )
    t0 = time.monotonic()
    proc = subprocess.run(resolved_argv, check=False)
    elapsed = round(time.monotonic() - t0, 3)
    if proc.returncode != 0:
        _write_out(args.out, {"ok": False, "model_id": args.model_id, "error": f"sim_cmd exited {proc.returncode}"})
        return proc.returncode

    sim_file = sim_out / "sim_metrics.json"
    if not sim_file.is_file():
        _write_out(args.out, {"ok": False, "model_id": args.model_id, "error": f"Missing {sim_file}"})
        return 1
    try:
        raw_sim = json.loads(sim_file.read_text(encoding="utf-8"))
    except ValueError as exc:
        _write_out(args.out, {"ok": False, "model_id": args.model_id, "error": f"Malformed sim_metrics.json: {exc}"})
        return 1
    if not isinstance(raw_sim, dict):
        _write_out(args.out, {"ok": False, "model_id": args.model_id, "error": "sim_metrics.json must be an object"})
        return 1

    s_name, s_val, cases = _extract_sim_results(raw_sim, preferred_metric, cases_list if sim_tier == "fast" else [])
    if s_val is None:
        _write_out(args.out, {"ok": False, "model_id": args.model_id, "error": f"No finite sim metric in {raw_sim}"})
        return 1

    for idx, (cname, cval) in enumerate(cases.items(), start=1):
        print(f"case {idx}/{len(cases)} {cname}={cval:.5g}", flush=True)
    print(f"sim_{s_name}={s_val:.6g}", flush=True)

    arch_dir = ""
    if sim_tier == "full":
        entry = {
            "id": args.model_id,
            "island": meta.get("island", "baseline"),
            "title": meta.get("title", args.model_id),
            "parent": meta.get("parent"),
            "intent": meta.get("intent", "gain"),
            "train_val": meta.get("train_val"),
            "latency_ms": meta.get("latency_ms"),
            "prereg": meta.get("prereg") or {},
            "sim_gain": s_val,
            "cases": cases,
            "sim_duration_sec": elapsed,
        }
        arch_dir = _update_ledgers_and_archive(work_dir, entry)
        if args.model_id == "M000" and args.project_dir is not None:
            _save_m000_cache(args.project_dir.resolve(), entry, Path(model_dir))

    _write_out(
        args.out,
        {
            "ok": True,
            "model_id": args.model_id,
            "sim_tier": sim_tier,
            "island": meta.get("island", "baseline"),
            "sim_metric": s_name,
            "sim_gain": s_val,
            "cases": cases,
            "archive_dir": arch_dir,
            "duration_sec": elapsed,
        },
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
