"""Stage B script: compute candidate axis values over the training pool."""

from __future__ import annotations

import argparse
import importlib.util
import json
import sys
from pathlib import Path
from typing import Any


def _load_module(path: Path, name: str) -> Any:
    spec = importlib.util.spec_from_file_location(name, str(path))
    if spec is None or spec.loader is None:
        raise ImportError(f"Cannot load {path}")
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


def _load_views_mod() -> Any:
    atlas_root = Path(__file__).resolve().parents[1]
    pkg = "_atlas_script_pkg"
    if pkg not in sys.modules:
        import types

        m = types.ModuleType(pkg)
        m.__path__ = [str(atlas_root)]
        sys.modules[pkg] = m
    for fname, sub in (("scoring.py", "scoring"), ("views.py", "views")):
        full = f"{pkg}.{sub}"
        if full not in sys.modules:
            spec = importlib.util.spec_from_file_location(full, str(atlas_root / fname))
            assert spec is not None and spec.loader is not None
            mod = importlib.util.module_from_spec(spec)
            mod.__package__ = pkg
            sys.modules[full] = mod
            spec.loader.exec_module(mod)
    return sys.modules[f"{pkg}.views"]


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--project-dir", required=True)
    ap.add_argument("--axes-json", required=True)
    ap.add_argument("--compute-py", required=True)
    ap.add_argument("--out", required=True)
    args = ap.parse_args()

    proj = Path(args.project_dir).resolve()
    axes_spec = json.loads(Path(args.axes_json).read_text(encoding="utf-8"))
    axes_list = list(axes_spec.get("axes") or ())
    if not axes_list:
        raise ValueError("axes.json contains no axes")

    compute_path = Path(args.compute_py).resolve()
    views_mod = _load_views_mod()
    ast_ok, ast_errs = views_mod.check_compute_axes_ast(compute_path.read_text(encoding="utf-8"))
    if not ast_ok:
        raise ValueError(f"compute_axes.py AST anti-leakage check failed: {'; '.join(ast_errs)}")

    adapter = _load_module(proj / "atlas_harness" / "adapter.py", "atlas_user_adapter")
    compute_mod = _load_module(compute_path, "atlas_compute_axes")
    pool_n = int(adapter.pool_size())
    group_ids = list(adapter.group_ids() or range(pool_n))

    values: dict[str, list[Any]] = {}
    for adef in axes_list:
        name = str(adef["name"])
        fn_name = str(adef["compute"])
        fn = getattr(compute_mod, fn_name)
        vals = list(fn(adapter))
        if len(vals) != pool_n:
            raise ValueError(f"Axis {name!r} returned {len(vals)} values, expected {pool_n}")
        values[name] = vals

    out_path = Path(args.out).resolve()
    out_path.parent.mkdir(parents=True, exist_ok=True)
    payload = {"pool_size": pool_n, "group_ids": group_ids, "axes": axes_list, "values": values}
    out_path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    print(f"axes_compute: computed {len(values)} axes over {pool_n} samples")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
