"""Export ONLY the target block instance (and optionally its ablations) to static ONNX + metadata."""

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


def export_items(
    block_target: str, out_dir: Path, *, item_name: str = "baseline", all_ablations: bool = False
) -> dict[str, Any]:
    adapter = common.load_adapter()
    export_dir = out_dir / "exports"
    export_dir.mkdir(parents=True, exist_ok=True)

    model = adapter.build_model().float()
    io = common.capture_first_block_io(adapter, model, block_target)
    base_meta = common.export_single_block(io["block"], io["args"], io["kwargs"], export_dir / item_name)
    base_meta["ablation"] = ""
    manifest_items: dict[str, Any] = {item_name: base_meta}

    if all_ablations:
        abl_mod = common.load_ablations_module()
        for entry in common.list_ablations(abl_mod):
            aname = entry["name"]
            try:
                m_abl = common.apply_ablation(adapter.build_model().float(), aname)
                io_abl = common.capture_first_block_io(adapter, m_abl, block_target)
                key = f"abl_{aname}"
                meta = common.export_single_block(io_abl["block"], io_abl["args"], io_abl["kwargs"], export_dir / key)
                meta["ablation"] = aname
                manifest_items[key] = meta
            except Exception as exc:
                manifest_items[f"abl_{aname}_error"] = {"error": f"{type(exc).__name__}: {exc}"}

    valid_items = {k: v for k, v in manifest_items.items() if "input_pt" in v}
    manifest = {
        "block_target": block_target,
        "items": valid_items,
    }
    (export_dir / "manifest.json").write_text(json.dumps(manifest, indent=2), encoding="utf-8")
    return {
        "export_dir": str(export_dir),
        "items": list(valid_items.keys()),
        "graph_hash": base_meta["graph_hash"],
        "params": base_meta["params"],
        "macs": base_meta["macs"],
        "op_counts": base_meta["op_counts"],
        "widths": base_meta["widths"],
        "onnx_exported": base_meta["onnx_exported"],
    }


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--block-target", required=True)
    ap.add_argument("--name", default="baseline")
    ap.add_argument("--all-ablations", action="store_true")
    ap.add_argument("--out", required=True)
    args = ap.parse_args()
    out_dir = Path(args.out).resolve()
    res = export_items(args.block_target, out_dir, item_name=args.name, all_ablations=args.all_ablations)
    common.emit_json(res, out_dir / "export_summary.json")


if __name__ == "__main__":
    main()
