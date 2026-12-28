"""Sync shared domain_background.md and skill/agent-executed simulation records into commons, ledger, and cache."""

from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import time
from pathlib import Path
from typing import Any


def _write_out(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")


def _copy_dir_clean(src: Path, dst: Path) -> None:
    if not src.is_dir():
        return
    if dst.exists():
        shutil.rmtree(dst)
    dst.mkdir(parents=True, exist_ok=True)
    for item in sorted(src.iterdir()):
        target = dst / item.name
        if item.is_dir():
            shutil.copytree(item, target)
        elif item.is_file():
            shutil.copy2(item, target)


def _sync_domain(task_dir: Path, work_dir: Path, project_dir: Path) -> dict[str, Any]:
    src_md = task_dir / "domain_background.md"
    dst_md = work_dir / "commons" / "domain_background.md"
    cache_dir = project_dir / ".grove" / "simbridge_cache"
    dst_md.parent.mkdir(parents=True, exist_ok=True)
    cache_dir.mkdir(parents=True, exist_ok=True)
    if src_md.is_file():
        shutil.copy2(src_md, dst_md)
        shutil.copy2(src_md, cache_dir / "domain_background.md")
    elif dst_md.is_file():
        shutil.copy2(dst_md, cache_dir / "domain_background.md")

    src_map = task_dir / "domain_map.json"
    dst_map = work_dir / "commons" / "domain_map.json"
    if src_map.is_file():
        shutil.copy2(src_map, dst_map)
        shutil.copy2(src_map, cache_dir / "domain_map.json")
    return {"ok": True, "path": str(dst_md)}


def _sync_sim_record(work_dir: Path, project_dir: Path, payload: dict[str, Any]) -> dict[str, Any]:
    mid = str(payload["id"])
    ledger_path = work_dir / "benchmark" / "public_ledger.json"
    data: dict[str, Any] = {"models": []}
    if ledger_path.is_file():
        try:
            loaded = json.loads(ledger_path.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                data = loaded
        except ValueError:
            pass
    models_list = [m for m in (data.get("models") or []) if isinstance(m, dict) and m.get("id") != mid]
    models_list.append(payload)
    data["models"] = models_list
    _write_out(ledger_path, data)

    arch_dir = work_dir / "benchmark" / "sim_archive" / mid
    arch_dir.mkdir(parents=True, exist_ok=True)
    _write_out(arch_dir / "sim_record.json", payload)

    art_str = str(payload.get("artifact_dir") or "")
    art_path = Path(art_str) if art_str else None
    if art_path and art_path.is_dir():
        comm_dst = work_dir / "commons" / "bundles" / mid
        if not comm_dst.is_dir():
            _copy_dir_clean(art_path, comm_dst)

    if mid == "M000":
        proc = subprocess.run(
            ["git", "rev-parse", "HEAD"], cwd=project_dir, capture_output=True, text=True, check=False
        )
        head = proc.stdout.strip() if proc.returncode == 0 else ""
        m0_cache = project_dir / ".grove" / "simbridge_cache" / "baseline_m000"
        if art_path and art_path.is_dir():
            _copy_dir_clean(art_path, m0_cache / "bundle")
        else:
            (m0_cache / "bundle").mkdir(parents=True, exist_ok=True)
            _write_out(m0_cache / "bundle" / "baseline_stub.json", {"id": "M000"})
        _write_out(
            m0_cache / "manifest.json",
            {
                "repo_head": head,
                "train_val": payload.get("train_val"),
                "latency_ms": payload.get("latency_ms"),
                "sim_gain": payload["sim_gain"],
                "cases": payload.get("cases") or {},
                "saved_at_unix": time.time(),
            },
        )
    return {"ok": True, "id": mid, "archive_dir": str(arch_dir)}


def _sync_wb_baseline(work_dir: Path, project_dir: Path, payload: dict[str, Any]) -> dict[str, Any]:
    cache_dir = project_dir / ".grove" / "simbridge_cache"
    cache_dir.mkdir(parents=True, exist_ok=True)
    _write_out(cache_dir / "wb_baseline.json", payload)

    ledger_path = work_dir / "benchmark" / "public_ledger.json"
    if ledger_path.is_file():
        try:
            loaded = json.loads(ledger_path.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                loaded["wb_baseline"] = payload
                _write_out(ledger_path, loaded)
        except ValueError:
            pass
    return {"ok": True, "wb_baseline": payload}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--mode", choices=("domain", "sim_record", "wb_baseline"), required=True)
    ap.add_argument("--project-dir", type=Path, required=True)
    ap.add_argument("--work-dir", type=Path, required=True)
    ap.add_argument("--task-dir", type=Path, default=None)
    ap.add_argument("--out", type=Path, required=True)
    args = ap.parse_args()

    proj = args.project_dir.resolve()
    work = args.work_dir.resolve()
    if args.mode == "domain":
        assert args.task_dir is not None
        res = _sync_domain(args.task_dir.resolve(), work, proj)
    elif args.mode == "wb_baseline":
        payload = json.loads(os.environ["SIMBRIDGE_SYNC_JSON"])
        res = _sync_wb_baseline(work, proj, payload)
    else:
        payload = json.loads(os.environ["SIMBRIDGE_SYNC_JSON"])
        res = _sync_sim_record(work, proj, payload)
    _write_out(args.out, res)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
