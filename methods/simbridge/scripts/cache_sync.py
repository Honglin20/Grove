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

from sb_storage import update, upsert, write_json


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
    arch_dir = work_dir / "benchmark" / "sim_archive" / mid
    arch_dir.mkdir(parents=True, exist_ok=True)
    write_json(arch_dir / "sim_record.json", payload)
    upsert(ledger_path, "models", payload)
    with update(work_dir / "commons" / "bundles" / "index.json") as index:
        for row in index.get("bundles", []):
            if row["id"] == mid:
                row.update(sim_gain=payload["sim_gain"], cases=payload["cases"])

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
            return {"ok": True, "id": mid, "cached": False}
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
    with update(ledger_path) as data:
        data["wb_baseline"] = payload
    return {"ok": True, "wb_baseline": payload}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--mode", choices=("domain", "sim_record", "wb_baseline", "reflection", "capacity"), required=True)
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
    elif args.mode == "capacity":
        payload = json.loads(os.environ["SIMBRIDGE_SYNC_JSON"])
        path = proj / ".grove" / "simbridge_cache" / "capacity.json"
        with update(path) as data:
            if data.get("run") != str(work.parent) or data.get("seq", 0) < payload["seq"]:
                data.update(payload, run=str(work.parent), saved_at=time.time())
        res = {"ok": True}
    elif args.mode == "reflection":
        payload = json.loads(os.environ["SIMBRIDGE_SYNC_JSON"])
        target = work / "benchmark" / "sim_archive" / payload["id"]
        write_json(target / (payload["record"] + ".json"), payload)
        if args.task_dir and (args.task_dir / "attribution.md").is_file():
            shutil.copy2(args.task_dir / "attribution.md", target / "attribution.md")
        res = {"ok": True}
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
