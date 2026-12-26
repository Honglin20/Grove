"""Candidate verification script (``cand_check.py``): least privilege, hash lock, dedup, optional latency gate."""

from __future__ import annotations

import argparse
import hashlib
import importlib.util
import json
import math
import re
import subprocess
import sys
from pathlib import Path
from typing import Any


def _file_hash(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _is_allowed_path(rel_path: str, allowed_paths: list[str]) -> bool:
    norm = rel_path.replace("\\", "/").lstrip("./")
    if norm.startswith("atlas_harness/"):
        return False
    for pat in allowed_paths:
        p = pat.replace("\\", "/").strip("./")
        if norm == p or norm.startswith(f"{p.rstrip('/')}/"):
            return True
    return False


def _git_modified_files(proj: Path) -> list[str]:
    if not (proj / ".git").exists():
        return []
    try:
        proc = subprocess.run(
            ["git", "status", "--porcelain"], cwd=str(proj), capture_output=True, text=True, timeout=15, check=False
        )
    except (OSError, subprocess.SubprocessError):
        return []
    if proc.returncode != 0:
        return []
    out: list[str] = []
    for line in proc.stdout.splitlines():
        if len(line) < 4:
            continue
        raw = line[3:].strip()
        if " -> " in raw:
            raw = raw.split(" -> ", 1)[1].strip()
        norm = raw.replace("\\", "/").strip('"').lstrip("./")
        if norm.startswith(".grove/") or "__pycache__/" in norm:
            continue
        if norm:
            out.append(norm)
    return out


def _run_latency_cmd(cmd: list[str], proj: Path) -> float | None:
    if not cmd:
        return None
    try:
        proc = subprocess.run(cmd, cwd=str(proj), capture_output=True, text=True, timeout=60, check=False)
    except (OSError, subprocess.SubprocessError):
        return None
    if proc.returncode != 0:
        return None
    text = (proc.stdout or "").strip()
    if not text:
        return None
    try:
        parsed = json.loads(text)
        if isinstance(parsed, dict) and isinstance(parsed.get("latency"), (int, float)):
            val = float(parsed["latency"])
            return val if math.isfinite(val) and val > 0.0 else None
        if isinstance(parsed, (int, float)) and not isinstance(parsed, bool):
            val = float(parsed)
            return val if math.isfinite(val) and val > 0.0 else None
    except json.JSONDecodeError:
        pass
    for raw in reversed(re.findall(r"[-+]?\d*\.?\d+(?:[eE][-+]?\d+)?", text)):
        try:
            val = float(raw)
        except ValueError:
            continue
        if math.isfinite(val) and val > 0.0:
            return val
    return None


def _check_hash_locks(proj: Path, lock: dict[str, Any], manifest: str, fidelity: str) -> str | None:
    adapter_path = proj / "atlas_harness" / "adapter.py"
    if not adapter_path.is_file() or _file_hash(adapter_path) != lock.get("adapter_hash"):
        return "atlas_harness/adapter.py 哈希锁被破坏"
    if lock.get("manifest_hash") and manifest:
        mp = Path(manifest)
        if not mp.is_file() or _file_hash(mp) != lock["manifest_hash"]:
            return "views/manifest.json 哈希锁被破坏"
    if lock.get("fidelity_hash") and fidelity:
        fp = Path(fidelity)
        if not fp.is_file() or _file_hash(fp) != lock["fidelity_hash"]:
            return "fidelity.json 哈希锁被破坏"
    return None


def _load_adapter(proj: Path) -> Any:
    path = proj / "atlas_harness" / "adapter.py"
    spec = importlib.util.spec_from_file_location("atlas_user_adapter", str(path))
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    sys.modules["atlas_user_adapter"] = mod
    spec.loader.exec_module(mod)
    return mod


def _write(out_path: Path, payload: dict[str, Any]) -> int:
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"cand_check: status={payload['status']} reason={payload.get('reason', '')}")
    return 0 if payload["status"] == "ok" else 1


def _parse_args() -> argparse.Namespace:
    ap = argparse.ArgumentParser()
    ap.add_argument("--project-dir", required=True)
    ap.add_argument("--lock", required=True)
    ap.add_argument("--manifest", default="")
    ap.add_argument("--fidelity", default="")
    ap.add_argument("--modified-files", default="[]")
    ap.add_argument("--allowed-paths", default='["model.py"]')
    ap.add_argument("--seen-hashes", default="[]")
    ap.add_argument("--enable-latency", choices=["0", "1"], default="1")
    ap.add_argument("--latency-cmd", default="[]")
    ap.add_argument("--base-latency", type=float, default=0.0)
    ap.add_argument("--parent-latency", type=float, default=0.0)
    ap.add_argument("--direction-type", default="accuracy")
    ap.add_argument("--latency-cap-ratio", type=float, default=3.0)
    ap.add_argument("--latency-step-ratio", type=float, default=0.9)
    ap.add_argument("--out", required=True)
    return ap.parse_args()


def _measure_cand_latency(
    args: argparse.Namespace, adapter: Any, model: Any, proj: Path
) -> tuple[float | None, str, bool]:
    if args.enable_latency != "1":
        return None, "none", True
    lat_cmd = [str(x) for x in json.loads(args.latency_cmd or "[]")]
    cmd_val = _run_latency_cmd(lat_cmd, proj)
    if cmd_val is not None:
        lat = round(cmd_val, 6)
        lat_source = "latency_cmd"
    elif hasattr(adapter, "measure_latency"):
        samples = sorted(float(adapter.measure_latency(model)) for _ in range(3))
        lat = round(samples[1], 6)
        lat_source = "adapter"
    else:
        return None, "none", False
    if not math.isfinite(lat) or lat <= 0.0:
        return None, lat_source, False
    lat_feasible = True
    if args.base_latency > 0 and lat > args.base_latency * args.latency_cap_ratio:
        lat_feasible = False
    if (
        args.direction_type == "latency"
        and args.parent_latency > 0
        and lat > args.parent_latency * args.latency_step_ratio
    ):
        lat_feasible = False
    return lat, lat_source, lat_feasible


def _check_onnx(adapter: Any, model: Any, work_dir: Path) -> tuple[bool, bool | None]:
    if not hasattr(adapter, "export_onnx"):
        return False, None
    tmp_onnx = work_dir / "_cand.onnx"
    try:
        adapter.export_onnx(model, tmp_onnx)
        return True, tmp_onnx.is_file()
    except Exception:
        return True, False
    finally:
        if tmp_onnx.exists():
            tmp_onnx.unlink()


def main() -> int:
    args = _parse_args()
    proj = Path(args.project_dir).resolve()
    out_path = Path(args.out).resolve()
    modified = list(dict.fromkeys([*json.loads(args.modified_files), *_git_modified_files(proj)]))
    allowed = list(json.loads(args.allowed_paths))
    seen_hashes = set(json.loads(args.seen_hashes))

    for mpath in modified:
        if not _is_allowed_path(str(mpath), allowed):
            return _write(out_path, {"status": "violation", "reason": f"越权修改非允许路径: {mpath}"})

    lock = json.loads(Path(args.lock).read_text(encoding="utf-8"))
    lock_err = _check_hash_locks(proj, lock, args.manifest, args.fidelity)
    if lock_err is not None:
        return _write(out_path, {"status": "violation", "reason": lock_err})

    try:
        adapter = _load_adapter(proj)
        model = adapter.build_model()
        graph_sig = (
            str(adapter.graph_signature(model))
            if hasattr(adapter, "graph_signature")
            else hashlib.sha256(repr(model).encode("utf-8")).hexdigest()[:16]
        )
        graph_hash = hashlib.sha256(graph_sig.encode("utf-8")).hexdigest()[:16]
        if graph_hash in seen_hashes:
            return _write(
                out_path,
                {"status": "duplicate", "reason": f"结构图哈希重复: {graph_hash}", "graph_hash": graph_hash},
            )

        params = int(adapter.count_params(model)) if hasattr(adapter, "count_params") else None
        pool_n = int(adapter.pool_size())
        curve, _, _ = adapter.train_steps(indices=list(range(min(16, pool_n))), steps=4, seed=0)
        if not curve or any(not math.isfinite(float(x)) for x in curve):
            return _write(out_path, {"status": "failed", "reason": "短训冒烟出现 NaN/Inf", "graph_hash": graph_hash})

        lat, lat_source, lat_feasible = _measure_cand_latency(args, adapter, model, proj)
        if args.enable_latency == "1" and (lat is None or lat <= 0.0):
            return _write(
                out_path,
                {"status": "failed", "reason": "双目标模式未能测得有效正时延", "graph_hash": graph_hash},
            )
        onnx_checked, onnx_ok = _check_onnx(adapter, model, out_path.parent)

        return _write(
            out_path,
            {
                "status": "ok",
                "reason": "",
                "graph_hash": graph_hash,
                "params": params,
                "latency": lat,
                "latency_source": lat_source,
                "latency_feasible": lat_feasible,
                "onnx_checked": onnx_checked,
                "onnx_ok": onnx_ok,
            },
        )
    except Exception as exc:
        return _write(out_path, {"status": "failed", "reason": f"{type(exc).__name__}: {exc}"})


if __name__ == "__main__":
    raise SystemExit(main())
