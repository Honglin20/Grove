"""Execute user-supplied latency_cmd on exported single-block items and write latency.json."""

from __future__ import annotations

import argparse
import importlib.util
import json
import math
import subprocess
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


def _parse_output(stdout: str, item_out: Path) -> dict[str, Any]:
    for cand_file in (item_out / "latency.json", item_out / "result.json"):
        if cand_file.is_file():
            try:
                data = json.loads(cand_file.read_text(encoding="utf-8"))
                if isinstance(data, dict) and "latency_ms" in data:
                    return data
            except Exception:
                pass
    lines = [ln.strip() for ln in stdout.splitlines() if ln.strip()]
    for ln in reversed(lines):
        if ln.startswith("{") and ln.endswith("}"):
            try:
                data = json.loads(ln)
                if isinstance(data, dict) and "latency_ms" in data:
                    return data
            except Exception:
                continue
    for ln in reversed(lines):
        try:
            val = float(ln)
            if math.isfinite(val) and val > 0:
                return {"latency_ms": val, "ops": []}
        except ValueError:
            continue
    raise RuntimeError(f"Could not parse latency_ms from command output: {stdout[-500:]}")


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--export-dir", required=True)
    ap.add_argument("--cmd", required=True)
    ap.add_argument("--out", required=True)
    args = ap.parse_args()

    export_dir = Path(args.export_dir).resolve()
    out_dir = Path(args.out).resolve()
    out_dir.mkdir(parents=True, exist_ok=True)
    cmd_tpl = json.loads(args.cmd)
    if not isinstance(cmd_tpl, list) or not cmd_tpl:
        raise ValueError("--cmd must be a non-empty JSON argv list")

    manifest = json.loads((export_dir / "manifest.json").read_text(encoding="utf-8"))
    items_in = manifest.get("items") or {}
    worktree = str(Path.cwd().resolve())

    results: dict[str, Any] = {}
    for name, info in items_in.items():
        item_out = out_dir / name
        item_out.mkdir(parents=True, exist_ok=True)
        item_dir = Path(info["input_pt"]).parent
        subs = {
            "{onnx}": str(info.get("onnx") or ""),
            "{input_pt}": str(info.get("input_pt") or ""),
            "{item_dir}": str(item_dir),
            "{export_dir}": str(export_dir),
            "{out_dir}": str(item_out),
            "{worktree}": worktree,
            "{name}": str(name),
            "{ablation}": str(info.get("ablation") or ""),
            "{python}": sys.executable,
        }
        argv = []
        for token in cmd_tpl:
            s = str(token)
            for k, v in subs.items():
                s = s.replace(k, v)
            argv.append(s)
        if argv[0] in ("python", "python3", "$GROVE_PYTHON"):
            argv[0] = sys.executable

        proc = subprocess.run(argv, cwd=worktree, capture_output=True, text=True, check=False)
        if proc.returncode != 0:
            raise RuntimeError(
                f"latency_cmd failed for {name} (rc={proc.returncode}): {proc.stderr[-600:] or proc.stdout[-600:]}"
            )
        parsed = _parse_output(proc.stdout, item_out)
        results[name] = {
            "latency_ms": float(parsed["latency_ms"]),
            "ops": list(parsed.get("ops") or []),
            "trace_file": str(parsed.get("trace_file") or ""),
        }

    lat_file = out_dir / "latency.json"
    payload = {"items": results, "latency_json": str(lat_file)}
    common.emit_json(payload, lat_file)


if __name__ == "__main__":
    main()
