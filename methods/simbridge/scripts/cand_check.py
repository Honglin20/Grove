"""Island-aware static scope/syntax check, skip-if-reported latency handling, and direct no-train bundle packaging."""

from __future__ import annotations

import argparse
import ast
import json
import math
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any


def _is_num(val: Any) -> bool:
    return not isinstance(val, bool) and isinstance(val, (int, float)) and math.isfinite(float(val))


def _write_out(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")


def _in_editable_scope(rel_path: str, allowed: list[str]) -> bool:
    norm = rel_path.strip().replace("\\", "/").lstrip("./")
    if norm == ".grove" or norm.startswith(".grove/"):
        return False
    if not allowed:
        return True
    for spec in allowed:
        sp = spec.strip().replace("\\", "/").strip("/")
        if norm == sp or norm.startswith(f"{sp}/"):
            return True
    return False


def _is_bytecode_noise(rel_path: str) -> bool:
    norm = rel_path.strip().replace("\\", "/")
    parts = [p for p in norm.split("/") if p]
    return "__pycache__" in parts or norm.endswith((".pyc", ".pyo"))


def _changed_files(worktree: Path) -> list[str]:
    proc = subprocess.run(["git", "status", "--porcelain"], cwd=worktree, capture_output=True, text=True, check=False)
    if proc.returncode != 0:
        proc2 = subprocess.run(
            ["git", "diff", "--name-only", "HEAD~1", "HEAD"], cwd=worktree, capture_output=True, text=True, check=False
        )
        return [ln.strip() for ln in proc2.stdout.splitlines() if ln.strip() and not _is_bytecode_noise(ln)]
    files: list[str] = []
    for line in proc.stdout.splitlines():
        if len(line) > 3:
            entry = line[3:].strip()
            if " -> " in entry:
                entry = entry.split(" -> ", 1)[1].strip()
            if entry and not _is_bytecode_noise(entry):
                files.append(entry)
    if not files:
        proc2 = subprocess.run(
            ["git", "show", "--pretty=", "--name-only", "HEAD"],
            cwd=worktree,
            capture_output=True,
            text=True,
            check=False,
        )
        files = [ln.strip() for ln in proc2.stdout.splitlines() if ln.strip() and not _is_bytecode_noise(ln)]
    return files


def _copy_dir_clean(src: Path, dst: Path) -> None:
    if dst.exists():
        shutil.rmtree(dst)
    dst.mkdir(parents=True, exist_ok=True)
    skip = {"train_metrics.json", "sim_metrics.json", "prereg.json"}
    for item in sorted(src.iterdir()):
        if item.name in skip or item.name.startswith("log"):
            continue
        target = dst / item.name
        if item.is_dir():
            shutil.copytree(item, target)
        elif item.is_file():
            shutil.copy2(item, target)


def _register_commons_bundle(
    work_dir: Path,
    *,
    model_id: str,
    island: str,
    title: str,
    bundle_src: Path,
    latency_ms: float | None,
) -> None:
    bundles_root = work_dir / "commons" / "bundles"
    dst = bundles_root / model_id
    _copy_dir_clean(bundle_src, dst)
    idx_path = bundles_root / "index.json"
    data: dict[str, Any] = {"bundles": []}
    if idx_path.is_file():
        try:
            loaded = json.loads(idx_path.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                data = loaded
        except ValueError:
            pass
    entries = [b for b in (data.get("bundles") or []) if isinstance(b, dict) and b.get("id") != model_id]
    entries.append(
        {
            "id": model_id,
            "island": island,
            "title": title,
            "bundle_dir": str(dst),
            "mode": "direct_bundle",
            "train_val": None,
            "latency_ms": latency_ms,
            "sim_gain": None,
        }
    )
    data["bundles"] = entries
    _write_out(idx_path, data)


def _measure_latency(worktree: Path, latency_cmd: list[str]) -> tuple[float | None, str]:
    if not latency_cmd:
        return None, ""
    with tempfile.TemporaryDirectory(prefix="sb_lat_") as tmp_s:
        out_json = Path(tmp_s) / "latency.json"
        argv = [
            tok.replace("{worktree}", str(worktree))
            .replace("{out_json}", str(out_json))
            .replace("$GROVE_PYTHON", sys.executable)
            for tok in latency_cmd
        ]
        proc = subprocess.run(argv, cwd=worktree, capture_output=True, text=True, check=False)
        if proc.returncode != 0:
            return None, f"latency_cmd exited {proc.returncode}: {(proc.stderr or proc.stdout)[-200:]}"
        if not out_json.is_file():
            return None, "latency_cmd did not write {out_json}"
        try:
            payload = json.loads(out_json.read_text(encoding="utf-8"))
        except ValueError as exc:
            return None, f"Invalid latency JSON: {exc}"
        if isinstance(payload, dict) and _is_num(payload.get("latency_ms")):
            return float(payload["latency_ms"]), ""
        return None, f"Missing finite latency_ms in {payload}"


def _pack_direct_bundle(
    wt: Path,
    *,
    model_id: str,
    island: str,
    title: str,
    vault_dir: Path,
    work_dir: Path,
    train_cmd: list[str],
    latency_ms: float | None,
) -> tuple[bool, dict[str, Any]]:
    model_vault = vault_dir / "models" / model_id
    train_out = model_vault / "train_out"
    art_dir = train_out / "artifact"
    anon_dir = model_vault / "anon_artifact"
    if art_dir.exists():
        shutil.rmtree(art_dir)
    art_dir.mkdir(parents=True, exist_ok=True)

    direct_dir = wt / "bundle_export"
    exporter_py = wt / "export_bundle.py"
    if direct_dir.is_dir() and any(direct_dir.iterdir()):
        _copy_dir_clean(direct_dir, art_dir)
    elif exporter_py.is_file():
        proc = subprocess.run(
            [sys.executable, str(exporter_py), "--out-dir", str(art_dir)],
            cwd=wt,
            capture_output=True,
            text=True,
            check=False,
        )
        if proc.returncode != 0:
            err_tail = (proc.stderr or proc.stdout)[-240:]
            return False, {"error": f"export_bundle.py failed ({proc.returncode}): {err_tail}"}
    elif train_cmd:
        argv = [
            tok.replace("{out_dir}", str(train_out))
            .replace("{artifact_dir}", str(art_dir))
            .replace("{seed}", "0")
            .replace("$GROVE_PYTHON", sys.executable)
            for tok in train_cmd
        ]
        proc = subprocess.run(argv, cwd=wt, capture_output=True, text=True, check=False)
        if proc.returncode != 0:
            return False, {
                "error": "Direct bundle packaging failed: provide `bundle_export/`, `export_bundle.py --out-dir`, "
                f"or keep train_cmd runnable ({(proc.stderr or proc.stdout)[-200:]})"
            }

    bundle_src = art_dir if any(art_dir.iterdir()) else train_out
    if not bundle_src.is_dir() or not any(bundle_src.iterdir()):
        return False, {"error": "Direct bundle export produced an empty artifact directory"}

    _copy_dir_clean(bundle_src, anon_dir)
    _register_commons_bundle(
        work_dir,
        model_id=model_id,
        island=island,
        title=title,
        bundle_src=bundle_src,
        latency_ms=latency_ms,
    )
    return True, {"artifact_dir": str(bundle_src), "anon_artifact_dir": str(anon_dir)}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--worktree", type=Path, default=Path("."))
    ap.add_argument("--model-id", default="")
    ap.add_argument("--island", default="")
    ap.add_argument("--title", default="")
    ap.add_argument("--pack-bundle", type=int, default=0)
    ap.add_argument("--vault-dir", type=Path, default=None)
    ap.add_argument("--work-dir", type=Path, default=None)
    ap.add_argument("--out", type=Path, required=True)
    args = ap.parse_args()

    wt = args.worktree.resolve()
    allowed: list[str] = json.loads(os.environ.get("SIMBRIDGE_EDITABLE_JSON", "[]"))
    latency_cmd: list[str] = json.loads(os.environ.get("SIMBRIDGE_LATENCY_CMD", "[]"))
    reported_lat = float(os.environ.get("SIMBRIDGE_REPORTED_LATENCY_MS", "0") or 0.0)
    max_lat_ms = float(os.environ.get("SIMBRIDGE_MAX_LATENCY_MS", "0") or 0.0)
    train_cmd: list[str] = json.loads(os.environ.get("SIMBRIDGE_TRAIN_CMD", "[]"))
    changed = _changed_files(wt)

    outside = [f for f in changed if not _in_editable_scope(f, allowed)]
    if outside:
        scope_msg = f"island editable scope {allowed}" if allowed else "protected internal paths (.grove/)"
        _write_out(args.out, {"ok": False, "error": f"Modified files outside {scope_msg}: {outside}"})
        return 1

    for rel in changed:
        target = wt / rel
        if not target.is_file():
            continue
        if target.suffix == ".py":
            try:
                ast.parse(target.read_text(encoding="utf-8"), filename=rel)
            except SyntaxError as exc:
                _write_out(args.out, {"ok": False, "error": f"Python syntax error in {rel}:{exc.lineno}: {exc.msg}"})
                return 1
        elif target.suffix == ".json":
            try:
                json.loads(target.read_text(encoding="utf-8"))
            except ValueError as exc:
                _write_out(args.out, {"ok": False, "error": f"JSON syntax error in {rel}: {exc}"})
                return 1

    # Trust node-reported latency (e.g. measured via mfu-bottlenect skill) without redundant re-measurement!
    if reported_lat > 0.0:
        lat_ms, lat_err = reported_lat, ""
    else:
        lat_ms, lat_err = _measure_latency(wt, latency_cmd)
    if lat_err:
        _write_out(args.out, {"ok": False, "error": lat_err})
        return 1
    if lat_ms is not None and max_lat_ms > 0.0 and lat_ms > max_lat_ms:
        _write_out(
            args.out,
            {
                "ok": False,
                "error": f"Latency {lat_ms:.4g} ms exceeds hard island cap {max_lat_ms:.4g} ms",
                "latency_ms": lat_ms,
            },
        )
        return 1

    payload: dict[str, Any] = {"ok": True, "changed_files": changed, "latency_ms": lat_ms}
    if args.pack_bundle and args.vault_dir is not None and args.work_dir is not None:
        ok, packed = _pack_direct_bundle(
            wt,
            model_id=args.model_id,
            island=args.island,
            title=args.title or args.model_id,
            vault_dir=args.vault_dir.resolve(),
            work_dir=args.work_dir.resolve(),
            train_cmd=train_cmd,
            latency_ms=lat_ms,
        )
        if not ok:
            _write_out(args.out, {"ok": False, **packed})
            return 1
        payload.update(packed)

    _write_out(args.out, payload)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
