"""Verify 6-dimension task anatomy, physics derivations, classical reference, invariants, and counterfactuals."""

from __future__ import annotations

import argparse
import importlib.util
import json
import math
import random
import re
import sys
from collections.abc import Iterator, Mapping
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

_STR_EXPECT_RE = re.compile(r"^\s*(>=|<=|==|>|<)\s*(-?\d+(?:\.\d+)?(?:[eE][+-]?\d+)?)\s*$")


class DomainAPI:
    """Read-only data and block-input probe API passed to domain_probe.py, condition_bins.py, and invariants.py."""

    def __init__(self, adapter: Any, block_target: str, fraction: float, device: Any) -> None:
        self.harness = adapter
        self.adapter = adapter
        self.block_target = block_target
        self.fraction = fraction
        self.device = device

    def batches(self, n: int = 8) -> Iterator[Any]:
        tr, _ = self.adapter.make_loaders(self.fraction, 0)
        for i, b in enumerate(tr):
            if i >= n:
                break
            yield b

    def val_batches(self, n: int = 16) -> Iterator[Any]:
        _, val = self.adapter.make_loaders(self.fraction, 0)
        for i, b in enumerate(val):
            if i >= n:
                break
            yield b

    def block_inputs(self, n: int = 8) -> Iterator[Any]:
        """Yield tensors entering the first instance of block_target on real training batches."""
        import torch

        model = self.adapter.build_model().float().to(self.device).eval()
        blocks = common.find_block_instances(model, self.block_target)
        if not blocks:
            return
        _, block = blocks[0]
        captured: list[Any] = []

        def _hook(_m: Any, args: tuple[Any, ...], kwargs: dict[str, Any]) -> None:
            if args and isinstance(args[0], torch.Tensor):
                captured.append(args[0].detach().cpu())
            elif kwargs:
                for v in kwargs.values():
                    if isinstance(v, torch.Tensor):
                        captured.append(v.detach().cpu())
                        break

        handle = block.register_forward_pre_hook(_hook, with_kwargs=True)
        try:
            with torch.no_grad():
                for batch in self.batches(n):
                    captured.clear()
                    try:
                        common.compute_batch_loss(self.adapter, model, batch, self.device)
                    except Exception:
                        if isinstance(batch, (tuple, list)) and batch:
                            model(common.move_to_device(batch[0], self.device))
                    yield from captured
        finally:
            handle.remove()


def _check_expect(val: Any, expect: Any) -> bool:
    if isinstance(val, bool):
        return bool(val) if expect is None else (bool(val) == bool(expect))
    if not isinstance(val, (int, float)) or not math.isfinite(float(val)):
        return False
    v = float(val)
    if isinstance(expect, Mapping):
        op = str(expect.get("op") or ">=").strip()
        thr = float(expect.get("value", 0.0))
    elif isinstance(expect, (int, float)):
        op, thr = ">=", float(expect)
    elif isinstance(expect, str):
        m = _STR_EXPECT_RE.match(expect)
        if not m:
            return v > 0.0
        op, thr = m.group(1), float(m.group(2))
    else:
        return v > 0.0
    return {
        ">=": v >= thr,
        ">": v > thr,
        "<=": v <= thr,
        "<": v < thr,
        "==": abs(v - thr) <= 1e-6,
    }.get(op, False)


def _eval_derivations(
    dm: Mapping[str, Any],
    domain_dir: Path,
    api: DomainAPI,
    adapter: Any,
    base_model: Any,
    sample_batch: Any,
    device: Any,
) -> tuple[list[str], list[str], dict[str, Any], list[str]]:
    import torch

    confirmed: list[str] = []
    refuted: list[str] = []
    tests: dict[str, Any] = {}
    counterfactuals_ok: list[str] = []

    for deriv in dm.get("derivations") or []:
        if not isinstance(deriv, Mapping) or not deriv.get("id"):
            continue
        did = str(deriv["id"])
        test_spec = deriv.get("testable") or {}
        fn_spec = test_spec.get("fn") if isinstance(test_spec, Mapping) else None
        expect = test_spec.get("expect") if isinstance(test_spec, Mapping) else None
        if not fn_spec:
            refuted.append(did)
            tests[did] = {"ok": False, "error": "missing testable.fn"}
        else:
            try:
                fn = common.load_callable(str(fn_spec), base_dir=domain_dir)
                val = fn(api)
                if isinstance(val, torch.Tensor):
                    val = float(val.detach().cpu().item())
                ok = _check_expect(val, expect)
                tests[did] = {"ok": ok, "value": val, "expect": expect}
                (confirmed if ok else refuted).append(did)
            except Exception as exc:
                refuted.append(did)
                tests[did] = {"ok": False, "error": f"{type(exc).__name__}: {exc}"}

        cf_spec = deriv.get("counterfactual")
        if cf_spec and sample_batch is not None:
            try:
                cf_fn = common.load_callable(str(cf_spec), base_dir=domain_dir)
                tb = cf_fn(common.detach_clone(sample_batch), random.Random(0))
                with torch.no_grad():
                    loss_cf = common.compute_batch_loss(adapter, base_model, tb, device)
                if torch.isfinite(loss_cf).all():
                    counterfactuals_ok.append(str(cf_spec))
            except Exception as exc:
                tests[f"{did}_counterfactual_error"] = f"{type(exc).__name__}: {exc}"
    return confirmed, refuted, tests, counterfactuals_ok


def _eval_classical_and_binner(
    dm: Mapping[str, Any],
    domain_dir: Path,
    api: DomainAPI,
    val_batch: Any,
    tests: dict[str, Any],
) -> tuple[float | None, str]:
    import torch

    classical_metric: float | None = None
    cref = dm.get("classical_reference")
    if isinstance(cref, Mapping) and cref.get("fn"):
        try:
            cfn = common.load_callable(str(cref["fn"]), base_dir=domain_dir)
            cval = cfn(api)
            if isinstance(cval, torch.Tensor):
                cval = float(cval.detach().cpu().item())
            if isinstance(cval, (int, float)) and math.isfinite(float(cval)):
                classical_metric = float(cval)
        except Exception as exc:
            tests["classical_error"] = f"{type(exc).__name__}: {exc}"

    condition_binner = ""
    cb_spec = dm.get("condition_binner")
    if not cb_spec and (domain_dir / "condition_bins.py").is_file():
        cb_spec = "condition_bins.py::assign_bins"
    if cb_spec and val_batch is not None:
        try:
            bfn = common.load_callable(str(cb_spec), base_dir=domain_dir)
            bins_map = bfn(common.detach_clone(val_batch))
            if isinstance(bins_map, Mapping) and any(len(v) > 0 for v in bins_map.values()):
                file_p, fn_p = str(cb_spec).split("::", 1)
                condition_binner = f"{(domain_dir / file_p).resolve()}::{fn_p}"
        except Exception as exc:
            tests["condition_binner_error"] = f"{type(exc).__name__}: {exc}"
    return classical_metric, condition_binner


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--domain-dir", required=True)
    ap.add_argument("--block-target", required=True)
    ap.add_argument("--fraction", type=float, default=0.1)
    ap.add_argument("--out", required=True)
    args = ap.parse_args()

    domain_dir = Path(args.domain_dir).resolve()
    out_dir = Path(args.out).resolve()
    out_dir.mkdir(parents=True, exist_ok=True)

    adapter = common.load_adapter()
    device = common.resolve_device(adapter)
    api = DomainAPI(adapter, args.block_target, args.fraction, device)
    dm_path = domain_dir / "domain_model.json"
    dm = json.loads(dm_path.read_text(encoding="utf-8")) if dm_path.is_file() else {}

    sample_batches = list(api.batches(1))
    sample_batch = sample_batches[0] if sample_batches else None
    val_batches = list(api.val_batches(1))
    val_batch = val_batches[0] if val_batches else sample_batch
    base_model = adapter.build_model().float().to(device).eval()

    confirmed, refuted, tests, counterfactuals_ok = _eval_derivations(
        dm, domain_dir, api, adapter, base_model, sample_batch, device
    )
    classical_metric, condition_binner = _eval_classical_and_binner(dm, domain_dir, api, val_batch, tests)

    hard_invariants: list[str] = []
    inv_results: dict[str, Any] = {}
    for inv in dm.get("invariants") or []:
        if not isinstance(inv, Mapping) or not inv.get("fn"):
            continue
        iid = str(inv.get("id") or inv["fn"])
        fn_spec = str(inv["fn"])
        try:
            ifn = common.load_callable(fn_spec, base_dir=domain_dir)
            ok = bool(ifn(base_model, api))
            inv_results[iid] = {"ok": ok, "hard": bool(inv.get("hard"))}
            if ok and inv.get("hard"):
                hard_invariants.append(fn_spec)
        except Exception as exc:
            inv_results[iid] = {"ok": False, "error": f"{type(exc).__name__}: {exc}"}

    payload = {
        "confirmed": confirmed,
        "refuted": refuted,
        "tests": tests,
        "classical_metric": classical_metric,
        "hard_invariants": hard_invariants,
        "invariants": inv_results,
        "counterfactuals_ok": sorted(set(counterfactuals_ok)),
        "condition_binner": condition_binner,
    }
    common.emit_json(payload, out_dir / "domain_check.json")


if __name__ == "__main__":
    main()
