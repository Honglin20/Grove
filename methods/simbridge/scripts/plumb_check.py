"""Validate dual-repo or Skill/MCP contract, load/save cross-run baseline cache, and init multi-island commons."""

from __future__ import annotations

import argparse
import hashlib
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


def _copy_dir_clean(src: Path, dst: Path) -> None:
    if dst.exists():
        shutil.rmtree(dst)
    dst.mkdir(parents=True, exist_ok=True)
    for item in sorted(src.iterdir()):
        target = dst / item.name
        if item.is_dir():
            shutil.copytree(item, target)
        elif item.is_file():
            shutil.copy2(item, target)


def _repo_head(project_dir: Path) -> str:
    proc = subprocess.run(["git", "rev-parse", "HEAD"], cwd=project_dir, capture_output=True, text=True, check=False)
    return proc.stdout.strip() if proc.returncode == 0 else ""


def _resolve_sim_dir(project_dir: Path, raw_sim: str) -> Path | None:
    s = raw_sim.strip()
    if not s:
        return None
    p = Path(s)
    return p.resolve() if p.is_absolute() else (project_dir / p).resolve()


def _init_lab_and_commons(work_dir: Path, vault_dir: Path, cache_dir: Path, reuse: bool) -> dict[str, Any]:
    for sub in (
        "lab/proxies",
        "lab/datasets",
        "lab/tools",
        "lab/notes",
        "commons/bundles",
        "benchmark/sim_archive",
        "reports",
        "harness",
    ):
        (work_dir / sub).mkdir(parents=True, exist_ok=True)
    for sub in ("ledger", "models", "reports", "wb_baseline"):
        (vault_dir / sub).mkdir(parents=True, exist_ok=True)

    bulletin = work_dir / "commons" / "bulletin.md"
    if not bulletin.is_file():
        bulletin.write_text(
            "# 跨岛真实仿真公共阅览室 (Voluntary Empirical Bulletin)\n\n"
            "> 本阅览室仅收录**已完成真实仿真**的实测战果、哨兵止损与掉点复盘（无论涨跌均永久归档）。\n"
            "> 各岛智能体可自由决定是否翻阅借鉴，切勿盲从与本岛范式冲突的结论。\n\n",
            encoding="utf-8",
        )
    b_idx = work_dir / "commons" / "bundles" / "index.json"
    if not b_idx.is_file():
        _write_out(b_idx, {"bundles": []})

    cached_domain: dict[str, Any] = {}
    if reuse and (cache_dir / "domain_background.md").is_file():
        dst_md = work_dir / "commons" / "domain_background.md"
        shutil.copy2(cache_dir / "domain_background.md", dst_md)
        dmap: dict[str, Any] = {}
        if (cache_dir / "domain_map.json").is_file():
            try:
                loaded = json.loads((cache_dir / "domain_map.json").read_text(encoding="utf-8"))
                if isinstance(loaded, dict):
                    dmap = loaded
                    shutil.copy2(cache_dir / "domain_map.json", work_dir / "commons" / "domain_map.json")
            except ValueError:
                pass
        cached_domain = {
            "ready": True,
            "path": str(dst_md),
            "summary": str(dmap.get("summary") or "已复用历史缓存业务与物理背景分析"),
            "blocks": dmap.get("blocks") if isinstance(dmap.get("blocks"), list) else [],
            "sentinel_cases": dmap.get("sentinel_cases") if isinstance(dmap.get("sentinel_cases"), list) else [],
        }
    return cached_domain


def _extract_wb_result(raw: dict[str, Any], preferred_metric: str) -> tuple[float | None, dict[str, float]]:
    cases = (
        {str(k): float(v) for k, v in (raw.get("cases") or {}).items() if _is_num(v)}
        if isinstance(raw.get("cases"), dict)
        else {}
    )
    if preferred_metric and _is_num(raw.get(preferred_metric)):
        return float(raw[preferred_metric]), cases
    if _is_num(raw.get("sim_gain")):
        return float(raw["sim_gain"]), cases
    for k, v in raw.items():
        if k != "cases" and _is_num(v):
            return float(v), cases
    if cases:
        return sum(cases.values()) / len(cases), cases
    return None, cases


def _resolve_wb_baseline(
    *,
    contract: dict[str, Any],
    cfg: dict[str, Any],
    sim_path: Path | None,
    work_dir: Path,
    vault_dir: Path,
    cache_dir: Path,
    sim_metric: str,
    reuse: bool,
) -> dict[str, Any]:
    direct = contract.get("sim_wb_baseline") or cfg.get("sim_wb_baseline") or {}
    if isinstance(direct, dict) and _is_num(direct.get("sim_gain")):
        gain, cases = _extract_wb_result(direct, sim_metric)
        wb = {
            "ready": True,
            "name": str(direct.get("name") or "仿真内置白盒基线"),
            "sim_gain": float(gain if gain is not None else direct["sim_gain"]),
            "cases": cases,
            "reused_cache": False,
        }
        _write_out(work_dir / "benchmark" / "wb_baseline.json", wb)
        _write_out(cache_dir / "wb_baseline.json", wb)
        return wb

    cached_wb_file = cache_dir / "wb_baseline.json"
    if reuse and cached_wb_file.is_file():
        try:
            c_wb = json.loads(cached_wb_file.read_text(encoding="utf-8"))
            if isinstance(c_wb, dict) and c_wb.get("ready") and _is_num(c_wb.get("sim_gain")):
                c_wb["reused_cache"] = True
                _write_out(work_dir / "benchmark" / "wb_baseline.json", c_wb)
                return c_wb
        except ValueError:
            pass

    wb_cmd = contract.get("sim_wb_cmd") or cfg.get("sim_wb_cmd") or []
    if isinstance(wb_cmd, list) and wb_cmd and all(isinstance(x, str) and x.strip() for x in wb_cmd):
        wb_out = vault_dir / "wb_baseline"
        wb_out.mkdir(parents=True, exist_ok=True)
        argv = [
            str(tok)
            .replace("{sim_dir}", str(sim_path or ""))
            .replace("{out_dir}", str(wb_out))
            .replace("$GROVE_PYTHON", sys.executable)
            for tok in wb_cmd
        ]
        proc = subprocess.run(argv, check=False)
        mfile = wb_out / "sim_metrics.json"
        if proc.returncode == 0 and mfile.is_file():
            try:
                raw = json.loads(mfile.read_text(encoding="utf-8"))
            except ValueError:
                raw = {}
            if isinstance(raw, dict):
                gain, cases = _extract_wb_result(raw, sim_metric)
                if gain is not None:
                    wb = {
                        "ready": True,
                        "name": str(raw.get("name") or contract.get("sim_wb_name") or "仿真内置白盒基线"),
                        "sim_gain": gain,
                        "cases": cases,
                        "reused_cache": False,
                    }
                    _write_out(work_dir / "benchmark" / "wb_baseline.json", wb)
                    _write_out(cache_dir / "wb_baseline.json", wb)
                    return wb
    return {"ready": False, "name": "仿真内置白盒基线", "sim_gain": None, "cases": {}, "reused_cache": False}


def _try_load_cached_m000(
    *,
    project_dir: Path,
    work_dir: Path,
    vault_dir: Path,
    cache_dir: Path,
    reuse: bool,
) -> dict[str, Any] | None:
    if not reuse:
        return None
    m0_cache = cache_dir / "baseline_m000"
    man_file = m0_cache / "manifest.json"
    bundle_dir = m0_cache / "bundle"
    if not man_file.is_file() or not bundle_dir.is_dir():
        return None
    try:
        man = json.loads(man_file.read_text(encoding="utf-8"))
    except ValueError:
        return None
    if not isinstance(man, dict) or not _is_num(man.get("sim_gain")):
        return None
    cur_head = _repo_head(project_dir)
    cached_head = str(man.get("repo_head") or "")
    if cur_head and cached_head and cur_head != cached_head:
        return None

    art_dst = vault_dir / "models" / "M000" / "train_out" / "artifact"
    anon_dst = vault_dir / "models" / "M000" / "anon_artifact"
    comm_dst = work_dir / "commons" / "bundles" / "M000"
    _copy_dir_clean(bundle_dir, art_dst)
    _copy_dir_clean(bundle_dir, anon_dst)
    _copy_dir_clean(bundle_dir, comm_dst)

    b_idx = work_dir / "commons" / "bundles" / "index.json"
    _write_out(
        b_idx,
        {
            "bundles": [
                {
                    "id": "M000",
                    "island": "baseline",
                    "title": "起始训练仓基线 (复用缓存)",
                    "bundle_dir": str(comm_dst),
                    "mode": "cached_baseline",
                    "train_val": man.get("train_val"),
                    "latency_ms": man.get("latency_ms"),
                    "sim_gain": float(man["sim_gain"]),
                    "cases": man.get("cases") or {},
                }
            ]
        },
    )
    entry = {
        "id": "M000",
        "island": "baseline",
        "title": "起始训练仓基线 (复用缓存)",
        "parent": None,
        "intent": "baseline",
        "train_val": man.get("train_val"),
        "latency_ms": man.get("latency_ms"),
        "prereg": {},
        "sim_gain": float(man["sim_gain"]),
        "cases": {str(k): float(v) for k, v in (man.get("cases") or {}).items() if _is_num(v)},
        "reused_cache": True,
    }
    _write_out(work_dir / "benchmark" / "sim_archive" / "M000" / "sim_record.json", entry)
    return {
        **entry,
        "artifact_dir": str(art_dst),
        "anon_artifact_dir": str(anon_dst),
    }


def _load_contract(raw_path: str) -> tuple[dict[str, Any], str]:
    if not raw_path:
        return {}, ""
    cpath = Path(raw_path)
    if not cpath.is_file():
        return {}, f"Missing contract.json at {cpath}"
    try:
        loaded = json.loads(cpath.read_text(encoding="utf-8"))
    except ValueError as exc:
        return {}, f"Invalid JSON in contract.json: {exc}"
    return (loaded if isinstance(loaded, dict) else {}), ""


def _scope_cache(cache_dir: Path, scope: list, reuse: bool) -> tuple[str, int, bool]:
    signature = hashlib.sha256(json.dumps(scope, sort_keys=True).encode()).hexdigest()
    cache_scope = cache_dir / "scope.json"
    old = json.loads(cache_scope.read_text(encoding="utf-8")) if cache_scope.exists() else {}
    reuse = reuse and old.get("signature") == signature
    if old.get("signature") != signature:
        # Invalidate each old entry before allowing reuse in a new environment.
        for name in ("baseline_m000/manifest.json", "wb_baseline.json", "domain_background.md", "domain_map.json"):
            (cache_dir / name).unlink(missing_ok=True)
        _write_out(cache_scope, {"signature": signature})
    capacity_file = cache_dir / "capacity.json"
    stable = 1
    if capacity_file.is_file():
        previous = json.loads(capacity_file.read_text(encoding="utf-8"))
        if previous.get("signature") == signature and time.time() - previous["saved_at"] < 86400:
            stable = max(1, int(previous["stable"]))

    return signature, stable, reuse


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--project-dir", type=Path, required=True)
    ap.add_argument("--work-dir", type=Path, required=True)
    ap.add_argument("--vault-dir", type=Path, required=True)
    ap.add_argument("--contract-json", type=str, default="")
    ap.add_argument("--out", type=Path, required=True)
    args = ap.parse_args()

    cfg = json.loads(os.environ.get("SIMBRIDGE_CFG_JSON", "{}"))
    contract, c_err = _load_contract(args.contract_json)
    if c_err:
        _write_out(args.out, {"ok": False, "error": c_err})
        return 1

    proj_dir = args.project_dir.resolve()
    raw_sim = str(contract.get("sim_dir") or cfg.get("sim_dir") or "").strip()
    sim_path = _resolve_sim_dir(proj_dir, raw_sim)
    if sim_path is not None and not sim_path.is_dir():
        _write_out(args.out, {"ok": False, "error": f"Simulation directory does not exist: {sim_path}"})
        return 1

    exec_notes = str(contract.get("execution_notes") or cfg.get("execution_notes") or "").strip()
    goal_low = f"{exec_notes} {cfg.get('goal') or ''} {contract.get('notes') or ''}".lower()
    train_cmd = contract.get("train_cmd") or cfg.get("train_cmd") or []
    sim_cmd = contract.get("sim_cmd") or cfg.get("sim_cmd") or []
    sim_fast_cmd = contract.get("sim_fast_cmd") or cfg.get("sim_fast_cmd") or []
    has_train_hint = any(k in goal_low for k in ("trainmcp", "mcp", "npu", "服务器", "remote", "ssh"))
    has_sim_hint = any(k in goal_low for k in ("dl-sim", "sim skill", "skill进行仿真", "skill 仿真"))
    use_agent_train = bool(
        contract.get("use_agent_train")
        or contract.get("agentic_train")
        or cfg.get("agentic_train")
        or (not train_cmd and (exec_notes or has_train_hint))
    )
    use_sim_skill = bool(contract.get("use_sim_skill") or (not sim_cmd and (exec_notes or has_sim_hint)))

    if not use_agent_train and (not isinstance(train_cmd, list) or not train_cmd):
        _write_out(args.out, {"ok": False, "error": "Provide train_cmd or enable agentic_train / execution_notes"})
        return 1
    if not use_sim_skill and (not isinstance(sim_cmd, list) or not sim_cmd):
        _write_out(args.out, {"ok": False, "error": "Provide sim_cmd or specify simulation skill in execution_notes"})
        return 1

    train_metric = str(contract.get("train_metric") or cfg.get("train_metric") or "train_loss").strip()
    train_dir = str(contract.get("train_direction") or cfg.get("train_direction") or "min").strip()
    sim_metric = str(contract.get("sim_metric") or cfg.get("sim_metric") or "sim_gain").strip()
    sim_dir_way = str(contract.get("sim_direction") or cfg.get("sim_direction") or "max").strip()
    if train_dir not in ("min", "max") or sim_dir_way not in ("min", "max"):
        _write_out(args.out, {"ok": False, "error": "train_direction and sim_direction must be 'min' or 'max'"})
        return 1

    work_dir = args.work_dir.resolve()
    vault_dir = args.vault_dir.resolve()
    cache_dir = proj_dir / ".grove" / "simbridge_cache"

    case_ids = cfg.get("case_ids") or contract.get("case_ids") or []
    if (
        not isinstance(case_ids, list)
        or any(not isinstance(k, str) or not k.strip() for k in case_ids)
        or (len(case_ids) != len(set(case_ids)))
    ):
        _write_out(args.out, {"ok": False, "error": "Expected unique scene/case IDs"})
        return 1
    version = cfg.get("simulation_version") or contract.get("simulation_version")
    scope = [str(sim_path), version, sorted(case_ids), sim_metric, sim_dir_way, train_metric, sim_cmd, exec_notes]
    signature, stable, reuse = _scope_cache(
        cache_dir, scope, bool(cfg.get("reuse_baseline", True)) and (not use_sim_skill or bool(version))
    )

    cached_domain = _init_lab_and_commons(work_dir, vault_dir, cache_dir, reuse)
    wb_info = _resolve_wb_baseline(
        contract=contract,
        cfg=cfg,
        sim_path=sim_path,
        work_dir=work_dir,
        vault_dir=vault_dir,
        cache_dir=cache_dir,
        sim_metric=sim_metric,
        reuse=reuse,
    )
    cached_m0 = _try_load_cached_m000(
        project_dir=proj_dir,
        work_dir=work_dir,
        vault_dir=vault_dir,
        cache_dir=cache_dir,
        reuse=reuse,
    )
    latency_cmd = contract.get("latency_cmd") or cfg.get("latency_cmd") or []

    ledger_file = work_dir / "benchmark" / "public_ledger.json"
    if not ledger_file.is_file():
        init_models = [cached_m0] if cached_m0 is not None else []
        _write_out(
            ledger_file,
            {
                "train_metric": train_metric,
                "train_direction": train_dir,
                "sim_metric": sim_metric,
                "sim_direction": sim_dir_way,
                "wb_baseline": wb_info if wb_info.get("ready") else None,
                "models": init_models,
            },
        )

    obs_free = contract.get("observed_free_devices")
    obs_free_int = int(obs_free) if _is_num(obs_free) and int(obs_free) >= 0 else None
    cluster_file = work_dir / "commons" / "cluster_status.json"
    if not cluster_file.is_file():
        _write_out(
            cluster_file,
            {
                "updated_at_unix": time.time(),
                "observed_free_devices": obs_free_int,
                "pools": contract.get("cluster_pools") if isinstance(contract.get("cluster_pools"), dict) else {},
                "claims": {},
            },
        )
    wb_hint = str(contract.get("sim_wb_hint") or cfg.get("sim_wb_hint") or "").strip()
    run_wb_async = bool(contract.get("run_wb_async") or (not wb_info.get("ready") and use_sim_skill and wb_hint))

    _write_out(
        args.out,
        {
            "ok": True,
            "sim_dir": str(sim_path) if sim_path is not None else "",
            "train_cmd": [str(x) for x in train_cmd] if isinstance(train_cmd, list) else [],
            "sim_cmd": [str(x) for x in sim_cmd] if isinstance(sim_cmd, list) else [],
            "sim_fast_cmd": [str(x) for x in sim_fast_cmd] if isinstance(sim_fast_cmd, list) else [],
            "latency_cmd": [str(x) for x in latency_cmd] if isinstance(latency_cmd, list) else [],
            "use_agent_train": use_agent_train,
            "use_sim_skill": use_sim_skill,
            "case_ids": case_ids,
            "signature": signature,
            "stable_sim_slots": stable,
            "cluster_pools": contract.get("cluster_pools") or {},
            "run_wb_async": run_wb_async,
            "sim_wb_hint": wb_hint,
            "observed_free_devices": obs_free_int,
            "execution_notes": exec_notes,
            "train_metric": train_metric,
            "train_direction": train_dir,
            "sim_metric": sim_metric,
            "sim_direction": sim_dir_way,
            "wb_baseline": wb_info,
            "cached_m000": cached_m0,
            "cached_domain": cached_domain,
            "base_latency_ms": contract.get("base_latency_ms"),
            "notes": str(contract.get("notes") or ""),
        },
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
