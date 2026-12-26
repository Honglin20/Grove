"""Stage 0 contract verification and baseline throughput probe for blockfit_harness."""

from __future__ import annotations

import argparse
import importlib.util
import json
import math
import sys
import time
from collections.abc import Iterable, Sequence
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


def _check_full_cmd(raw_cmd: str, failures: list[str]) -> None:
    try:
        full_cmd = json.loads(raw_cmd)
    except Exception:
        full_cmd = []
    if not isinstance(full_cmd, list) or not full_cmd:
        failures.append(
            "full_train_cmd is empty; surveyor must discover the project's full training command (or wrap it in "
            "blockfit_harness/full_train.py) and set full_train_cmd in contract.json"
        )
        return
    joined_cmd = " ".join(str(x) for x in full_cmd)
    failures.extend(
        f"full_train_cmd must support placeholder {ph}; got {full_cmd}"
        for ph in ("{out_dir}", "{seed}", "{lr_scale}")
        if ph not in joined_cmd
    )


def _probe_loaders(
    adapter: Any, fractions_json: str, report: dict[str, Any], failures: list[str]
) -> tuple[Any, Any, int] | None:
    try:
        fractions = [float(f) for f in json.loads(fractions_json or "[]") if 0 < float(f) <= 1.0]
        f_min = float(min(fractions)) if fractions else 0.1
    except Exception:
        f_min = 0.1

    try:
        tr0, val0 = adapter.make_loaders(f_min, 0)
        tr1, _ = adapter.make_loaders(f_min, 1)
        n_batches_0 = sum(1 for _ in tr0)
        n_batches_1 = sum(1 for _ in tr1)
        if n_batches_0 <= 0:
            failures.append(f"make_loaders({f_min}, 0) returned an empty train loader")
            return None
        if n_batches_0 != n_batches_1:
            failures.append(
                f"make_loaders({f_min}, seed) changed train batch count across seeds ({n_batches_0} vs {n_batches_1})"
            )
        n_val = sum(1 for _ in val0)
        if n_val <= 0:
            failures.append("make_loaders returned an empty validation loader")
            return None

        steps_full_epoch = max(1, round(n_batches_0 / max(f_min, 1e-3)))
        try:
            tr_full, _ = adapter.make_loaders(1.0, 0)
            if hasattr(tr_full, "__len__"):
                steps_full_epoch = max(1, len(tr_full))
        except Exception:
            pass
        report["steps_per_epoch_full"] = steps_full_epoch
        report["val_batches"] = n_val
        tr0_fresh, val0_fresh = adapter.make_loaders(f_min, 0)
        return tr0_fresh, val0_fresh, n_batches_0
    except Exception as exc:
        failures.append(f"make_loaders failed: {common.format_exception_diagnostics(exc)}")
        return None


def _has_block_grad(b_instances: Sequence[tuple[str, Any]]) -> bool:
    import torch

    for _, blk in b_instances:
        for p in blk.parameters():
            if (
                p.requires_grad
                and p.grad is not None
                and torch.isfinite(p.grad).all()
                and p.grad.abs().sum().item() > 0
            ):
                return True
    return False


def _probe_training_throughput(
    adapter: Any,
    tr0: Iterable[Any],
    n_batches_0: int,
    block_target: str,
    device: Any,
    report: dict[str, Any],
    failures: list[str],
) -> Any | None:
    import torch

    try:
        common.seed_everything(42)
        m_a = adapter.build_model().float().to(device)
        m_a.train()
        opt, sched = common.unpack_optimizer(adapter.make_optimizer(m_a, 1.0, max(8, n_batches_0)))
        it = iter(tr0)
        first_batch = next(it)
        loss0 = common.compute_batch_loss(adapter, m_a, first_batch, device)
        if not torch.isfinite(loss0).all():
            failures.append(f"Non-finite initial loss: {loss0.item()}")

        common.seed_everything(42)
        m_b = adapter.build_model().float().to(device)
        m_b.train()
        loss0_b = common.compute_batch_loss(adapter, m_b, first_batch, device)
        if abs(float(loss0.item()) - float(loss0_b.item())) > 1e-4 * (1.0 + abs(float(loss0.item()))):
            failures.append(f"Non-deterministic model build/loss under fixed seed ({loss0.item()} vs {loss0_b.item()})")
        del m_b

        batches = [first_batch]
        for _ in range(7):
            try:
                batches.append(next(it))
            except StopIteration:
                break
        while len(batches) < 4:
            batches.append(first_batch)

        block_has_grad = False
        b_instances = common.find_block_instances(m_a, block_target)
        n_warmup = min(2, len(batches) - 1)
        timed_steps = 0
        t_start = 0.0
        for idx, b in enumerate(batches):
            if idx == n_warmup:
                common.sync_device(device)
                t_start = time.perf_counter()
            opt.zero_grad(set_to_none=True)
            loss = common.compute_batch_loss(adapter, m_a, b, device)
            if not torch.isfinite(loss).all():
                failures.append("Loss became NaN/Inf during smoke training")
                break
            loss.backward()
            if idx == 0:
                block_has_grad = _has_block_grad(b_instances)
            opt.step()
            if sched is not None and hasattr(sched, "step"):
                sched.step()
            if idx >= n_warmup:
                timed_steps += 1
                if time.perf_counter() - t_start > 5.0:
                    break
        common.sync_device(device)
        sec_per_step = max(1e-4, time.perf_counter() - t_start) / max(1, timed_steps)
        report["sec_per_step"] = round(sec_per_step, 5)
        report["sec_epoch_full"] = round(sec_per_step * report["steps_per_epoch_full"], 3)
        if not block_has_grad:
            failures.append(f"No non-zero finite gradient reached parameters of {block_target!r}")
        return m_a
    except Exception as exc:
        failures.append(f"Smoke training failed: {common.format_exception_diagnostics(exc)}")
        return None


def _probe_ablations(adapter: Any, block_target: str, device: Any, report: dict[str, Any]) -> None:
    abl_mod = common.load_ablations_module()
    valid_abls: list[dict[str, str]] = []
    skipped_abls: list[str] = []
    for item in common.list_ablations(abl_mod):
        name = item["name"]
        try:
            m_abl = common.apply_ablation(adapter.build_model().float(), name)
            if common.external_fingerprint(m_abl, block_target) != report["fingerprint"]:
                skipped_abls.append(f"{name}: modified external modules")
                continue
            io_abl = common.capture_first_block_io(adapter, m_abl, block_target, device=device)
            if io_abl["in_shape"] != report["block_in_shape"] or io_abl["out_shape"] != report["block_out_shape"]:
                skipped_abls.append(f"{name}: changed block I/O shapes")
                continue
            valid_abls.append(item)
        except Exception as exc:
            skipped_abls.append(f"{name}: {type(exc).__name__}: {exc}")
    report["ablations"] = valid_abls
    if skipped_abls:
        report["skipped_ablations"] = skipped_abls


def _resolve_epochs_full(adapter: Any) -> int:
    ef: Any = getattr(adapter, "epochs_full", None)
    if callable(ef):
        return max(1, int(ef()))
    if isinstance(getattr(adapter, "EPOCHS_FULL", None), int):
        return max(1, int(adapter.EPOCHS_FULL))
    return 20


def _run_checks(args: argparse.Namespace) -> dict[str, Any]:
    failures: list[str] = []
    report: dict[str, Any] = {"passed": False, "failures": failures}

    try:
        adapter = common.load_adapter()
    except Exception as exc:
        failures.append(f"Cannot import blockfit_harness.adapter: {common.format_exception_diagnostics(exc)}")
        return report

    device = common.resolve_device(adapter)
    report["device"] = str(device)

    required_fns = ("build_model", "example_input", "make_loaders", "loss_fn", "evaluate", "make_optimizer")
    missing = [fn for fn in required_fns if not callable(getattr(adapter, fn, None))]
    if missing:
        failures.append(f"blockfit_harness.adapter is missing callable(s): {missing}")
        return report

    _check_full_cmd(args.full_train_cmd, failures)

    try:
        common.seed_everything(0)
        model = adapter.build_model().float()
        if not common.find_block_instances(model, args.block_target):
            failures.append(f"No instance of {args.block_target!r} found in build_model()")
            return report
        fp = common.external_fingerprint(model, args.block_target)
        io = common.capture_first_block_io(adapter, model, args.block_target, device=device)
        report["fingerprint"] = fp
        report["block_count"] = int(io["block_count"])
        report["block_in_shape"] = io["in_shape"]
        report["block_out_shape"] = io["out_shape"]
        report["params"] = int(sum(p.numel() for p in model.parameters()))
    except Exception as exc:
        failures.append(f"Model build / block capture failed: {common.format_exception_diagnostics(exc)}")
        return report

    loader_info = _probe_loaders(adapter, args.fractions, report, failures)
    if loader_info is None:
        return report
    tr0, val0, n_batches_0 = loader_info

    m_a = _probe_training_throughput(adapter, tr0, n_batches_0, args.block_target, device, report, failures)
    if m_a is None:
        return report

    try:
        t_v0 = time.perf_counter()
        ev = adapter.evaluate(m_a, val0, device)
        common.sync_device(device)
        report["sec_val"] = round(max(1e-4, time.perf_counter() - t_v0), 3)
        if not isinstance(ev, dict) or args.metric not in ev:
            failures.append(
                f"evaluate() must return a dict containing primary metric {args.metric!r}; "
                f"got keys {list(ev) if isinstance(ev, dict) else type(ev)}"
            )
        elif not isinstance(ev[args.metric], (int, float)) or not math.isfinite(float(ev[args.metric])):
            failures.append(f"evaluate()[{args.metric!r}] is not a finite number: {ev[args.metric]!r}")
        else:
            report["smoke_metric"] = float(ev[args.metric])
            report["has_breakdown"] = isinstance(ev.get("breakdown"), dict) and len(ev["breakdown"]) > 0
    except Exception as exc:
        failures.append(f"evaluate() failed: {common.format_exception_diagnostics(exc)}")
        return report

    report["epochs_full"] = _resolve_epochs_full(adapter)
    report["t_full_est_s"] = round(report["epochs_full"] * report["sec_epoch_full"] + report["sec_val"], 2)

    try:
        exp_meta = common.export_single_block(io["block"], io["args"], io["kwargs"], Path(args.out) / "smoke_export")
        report["onnx_exported"] = bool(exp_meta.get("onnx_exported"))
    except Exception as exc:
        failures.append(f"Single-block export failed: {common.format_exception_diagnostics(exc)}")

    _probe_ablations(adapter, args.block_target, device, report)
    report["passed"] = len(failures) == 0
    return report


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--block-target", required=True)
    ap.add_argument("--metric", required=True)
    ap.add_argument("--full-train-cmd", default="[]")
    ap.add_argument("--fractions", default="[]")
    ap.add_argument("--out", required=True)
    args = ap.parse_args()

    out_dir = Path(args.out).resolve()
    out_dir.mkdir(parents=True, exist_ok=True)
    report = _run_checks(args)
    common.emit_json(report, out_dir / "contract_report.json")


if __name__ == "__main__":
    main()
