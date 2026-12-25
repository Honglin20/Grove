"""Stage B script: build global-bucketed data views and split evidence JSON."""

from __future__ import annotations

import argparse
import importlib.util
import json
import sys
from pathlib import Path
from typing import Any


def _load_sibling(filename: str, mod_name: str) -> Any:
    atlas_root = Path(__file__).resolve().parents[1]
    path = atlas_root / filename
    spec = importlib.util.spec_from_file_location(mod_name, str(path))
    if spec is None or spec.loader is None:
        raise ImportError(f"Cannot load {path}")
    mod = importlib.util.module_from_spec(spec)
    sys.modules[mod_name] = mod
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


def _compute_ref_gain(adapter: Any, view_entry: dict[str, Any], metric: str, direction: str) -> float:
    if not hasattr(adapter, "train_steps") or not hasattr(adapter, "trivial_evaluate"):
        return 0.25
    tr = view_entry["train"]
    va = view_entry["val"]
    if len(tr) < 2 or len(va) < 1:
        return 0.0
    _, ev, _ = adapter.train_steps(indices=tr, eval_indices=va, steps=12, seed=42)
    triv = adapter.trivial_evaluate(va)
    m_ev = (ev.get("metrics") if isinstance(ev, dict) else None) or {}
    m_tr = (triv.get("metrics") if isinstance(triv, dict) else None) or {}
    rv = float(m_ev.get(metric, 0.0))
    tv = float(m_tr.get(metric, 1.0))
    denom = max(abs(tv), 1e-9)
    return (tv - rv) / denom if direction == "min" else (rv - tv) / denom


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--project-dir", required=True)
    ap.add_argument("--axes-table", default="")
    ap.add_argument("--out-dir", required=True)
    ap.add_argument("--primary-metric", default="val_loss")
    ap.add_argument("--primary-direction", default="min")
    ap.add_argument("--view-min-train", type=int, default=0)
    ap.add_argument("--views-cap", type=int, default=0)
    ap.add_argument("--probe-candidates", type=int, default=12)
    ap.add_argument("--fallback", choices=["none", "residual", "single"], default="none")
    args = ap.parse_args()

    proj = Path(args.project_dir).resolve()
    out_dir = Path(args.out_dir).resolve()
    (out_dir / "views").mkdir(parents=True, exist_ok=True)
    views_mod = _load_views_mod()
    adapter = _load_sibling_path = None
    spec = importlib.util.spec_from_file_location("atlas_user_adapter", str(proj / "atlas_harness" / "adapter.py"))
    assert spec is not None and spec.loader is not None
    adapter = importlib.util.module_from_spec(spec)
    sys.modules["atlas_user_adapter"] = adapter
    spec.loader.exec_module(adapter)
    del _load_sibling_path

    pool_n = int(adapter.pool_size())
    group_ids = list(adapter.group_ids() or range(pool_n))
    buckets = views_mod.bucket_groups(group_ids)
    pool_hashes = adapter.sample_hashes("pool") if hasattr(adapter, "sample_hashes") else None
    test_hashes = adapter.sample_hashes("raw_test") if hasattr(adapter, "sample_hashes") else None
    leak_ok, leak_errs = views_mod.check_no_leakage(
        buckets, group_ids, pool_hashes=pool_hashes, raw_test_hashes=test_hashes
    )
    if not leak_ok:
        raise RuntimeError(f"E2 leakage check failed: {leak_errs}")

    if args.fallback == "single":
        manifest, evidence = views_mod.build_single_view(buckets, group_ids)
    elif args.fallback == "residual":
        if hasattr(adapter, "residual_errors"):
            errs = list(adapter.residual_errors(list(range(pool_n))))
            manifest, evidence = views_mod.build_fallback_views(
                errs, buckets, group_ids, view_min_train=args.view_min_train
            )
        else:
            manifest, evidence = views_mod.build_single_view(buckets, group_ids)
            evidence["residual_fallback_skipped"] = "adapter 缺少 residual_errors，已降级单视图模式"
    else:
        table = json.loads(Path(args.axes_table).read_text(encoding="utf-8"))
        manifest, evidence = views_mod.build_candidate_views(
            table["axes"],
            table["values"],
            buckets,
            group_ids,
            ref_gain_fn=lambda _vid, entry: _compute_ref_gain(
                adapter, entry, args.primary_metric, args.primary_direction
            ),
            view_min_train=args.view_min_train,
            views_cap=args.views_cap,
            probe_candidates=args.probe_candidates,
        )

    evidence["leak_check_ok"] = leak_ok
    evidence["buckets_sizes"] = {k: len(v) for k, v in buckets.items()}
    (out_dir / "views" / "manifest.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    (out_dir / "split_evidence.json").write_text(json.dumps(evidence, ensure_ascii=False, indent=2), encoding="utf-8")
    print(
        f"views_build: mode={manifest['mode']} preselected={len(manifest['order'])}"
        f" qualified_non_r0={evidence['qualified_non_r0']}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
