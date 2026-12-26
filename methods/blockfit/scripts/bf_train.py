"""Generic low/medium-fidelity and counterfactual trainer with automatic physical regime breakdown.

Named ``bf_train.py`` (never ``train.py``) and isolated from ``sys.path`` so user repositories with a ``train`` module
or PEP 420 ``train/`` namespace package are never shadowed.
"""

from __future__ import annotations

import argparse
import importlib.util
import math
import random
import sys
import time
from collections.abc import Callable, Iterable, Iterator, Mapping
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


class _TransformedLoader:
    """Applies a counterfactual batch transform deterministically on every pass."""

    def __init__(self, inner: Iterable[Any], fn: Callable[[Any, random.Random], Any], seed: int) -> None:
        self._inner = inner
        self._fn = fn
        self._seed = seed

    def __len__(self) -> int:
        return len(self._inner)  # type: ignore[arg-type]

    def __iter__(self) -> Iterator[Any]:
        for idx, batch in enumerate(self._inner):
            rng = random.Random(self._seed * 100003 + idx)
            yield self._fn(common.detach_clone(batch), rng)


def _seed_all(seed: int) -> None:
    common.seed_everything(seed)


def _loader_len(loader: Iterable[Any]) -> int:
    try:
        return max(1, len(loader))  # type: ignore[arg-type]
    except TypeError:
        return max(1, sum(1 for _ in loader))


def _first_input_tensor(batch: Any) -> Any | None:
    import torch

    if isinstance(batch, torch.Tensor):
        return batch
    if isinstance(batch, (tuple, list)):
        for item in batch:
            if isinstance(item, torch.Tensor) and item.is_floating_point():
                return item
    if isinstance(batch, Mapping):
        for item in batch.values():
            if isinstance(item, torch.Tensor) and item.is_floating_point():
                return item
    return None


def _slice_batch(batch: Any, idx_tensor: Any) -> Any:
    import torch

    if isinstance(batch, torch.Tensor):
        return batch[idx_tensor]
    if isinstance(batch, tuple):
        return tuple(_slice_batch(x, idx_tensor) for x in batch)
    if isinstance(batch, list):
        return [_slice_batch(x, idx_tensor) for x in batch]
    if isinstance(batch, Mapping):
        return {k: _slice_batch(v, idx_tensor) for k, v in batch.items()}
    return batch


def _intrinsic_bins(x: Any) -> dict[str, list[int]]:
    """Derive domain-agnostic physical regimes (power quartiles + local token selectivity) from input tensor x."""
    import torch

    b = int(x.shape[0])
    if b < 4:
        return {}
    flat = x.detach().float().reshape(b, -1)
    power = (flat**2).mean(dim=1)
    order_p = torch.argsort(power)
    q = max(1, b // 4)
    bins: dict[str, list[int]] = {
        "auto_power_low_q1": [int(i) for i in order_p[:q].tolist()],
        "auto_power_mid": [int(i) for i in order_p[q : b - q].tolist()],
        "auto_power_high_q4": [int(i) for i in order_p[b - q :].tolist()],
    }
    if x.ndim >= 3 and x.shape[1] >= 4:
        diff = x[:, 1:] - x[:, :-1]
        num = (diff.detach().float().reshape(b, -1) ** 2).mean(dim=1)
        roughness = num / power.clamp_min(1e-12)
        order_r = torch.argsort(roughness)
        half = b // 2
        bins["auto_coherent_smooth"] = [int(i) for i in order_r[:half].tolist()]
        bins["auto_selective_or_noisy"] = [int(i) for i in order_r[half:].tolist()]
    return {k: v for k, v in bins.items() if v}


def _auto_regime_breakdown(
    adapter: Any,
    model: Any,
    val_loader: Iterable[Any],
    device: Any,
    metric_name: str,
    binner_spec: str,
) -> dict[str, float]:
    """Compute per-condition primary metric breakdown automatically when adapter.evaluate() omits breakdown."""
    import torch

    binner_fn = None
    if binner_spec:
        try:
            binner_fn = common.load_callable(binner_spec)
        except Exception:
            binner_fn = None

    bucket_batches: dict[str, list[Any]] = {}
    try:
        for batch in val_loader:
            x = _first_input_tensor(batch)
            if x is None or x.ndim == 0 or int(x.shape[0]) < 4:
                continue
            bins_map: Mapping[str, Any] = {}
            if binner_fn is not None:
                try:
                    res = binner_fn(batch)
                    if isinstance(res, Mapping):
                        bins_map = res
                except Exception:
                    bins_map = {}
            if not bins_map:
                bins_map = _intrinsic_bins(x)
            for bname, indices in bins_map.items():
                idx_list = [int(i) for i in indices if 0 <= int(i) < int(x.shape[0])]
                if not idx_list:
                    continue
                idx_t = torch.tensor(idx_list, dtype=torch.long, device=x.device)
                bucket_batches.setdefault(str(bname), []).append(_slice_batch(batch, idx_t))
        out: dict[str, float] = {}
        for bname, sub_loader in sorted(bucket_batches.items()):
            ev_b = adapter.evaluate(model, sub_loader, device)
            if isinstance(ev_b, Mapping) and isinstance(ev_b.get(metric_name), (int, float)):
                v = float(ev_b[metric_name])
                if math.isfinite(v):
                    out[bname] = round(v, 4)
        return out
    except Exception:
        return {}


def _run_training_loop(
    adapter: Any,
    model: Any,
    train_loader: Iterable[Any],
    device: Any,
    *,
    epochs: int,
    lr_scale: float,
    total_steps: int,
) -> tuple[int, float, float]:
    opt, sched = common.unpack_optimizer(adapter.make_optimizer(model, lr_scale, total_steps))
    log_every = max(1, total_steps // 20)
    t0 = time.perf_counter()
    step = 0
    last_loss = float("nan")
    for epoch in range(1, epochs + 1):
        model.train()
        for batch in train_loader:
            opt.zero_grad(set_to_none=True)
            loss = common.compute_batch_loss(adapter, model, batch, device)
            loss_val = float(loss.detach().cpu().item())
            if not math.isfinite(loss_val):
                print(f"loss=nan at step {step + 1}/{total_steps}", flush=True)
                sys.exit(2)
            loss.backward()
            opt.step()
            if sched is not None and hasattr(sched, "step"):
                sched.step()
            step += 1
            last_loss = loss_val
            if step == 1 or step % log_every == 0 or step == total_steps:
                print(f"step {step}/{total_steps}", flush=True)
                print(f"train_loss={loss_val:.6f}", flush=True)
        print(f"Epoch {epoch}/{epochs}", flush=True)
    return step, last_loss, round(time.perf_counter() - t0, 3)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", required=True)
    ap.add_argument("--fraction", type=float, required=True)
    ap.add_argument("--epochs", type=int, required=True)
    ap.add_argument("--seed", type=int, default=0)
    ap.add_argument("--lr-scale", type=float, default=1.0)
    ap.add_argument("--metric", required=True)
    ap.add_argument("--ablation", default="")
    ap.add_argument("--transform", default="")
    ap.add_argument("--binner", default="")
    ap.add_argument("--init-eval", action="store_true")
    args = ap.parse_args()

    out_dir = Path(args.out).resolve()
    out_dir.mkdir(parents=True, exist_ok=True)

    _seed_all(args.seed)
    adapter = common.load_adapter()
    device = common.resolve_device(adapter)
    model = adapter.build_model().float()
    if args.ablation:
        model = common.apply_ablation(model, args.ablation)
    model = model.to(device)

    train_loader, val_loader = adapter.make_loaders(args.fraction, args.seed)
    if args.transform:
        tf_fn = common.load_callable(args.transform)
        train_loader = _TransformedLoader(train_loader, tf_fn, args.seed + 17)
        val_loader = _TransformedLoader(val_loader, tf_fn, 99991)

    init_metric: float | None = None
    if args.init_eval:
        ev0 = adapter.evaluate(model, val_loader, device)
        if isinstance(ev0, dict) and isinstance(ev0.get(args.metric), (int, float)):
            init_metric = float(ev0[args.metric])

    steps_per_epoch = _loader_len(train_loader)
    if not hasattr(train_loader, "__len__"):
        train_loader, _ = adapter.make_loaders(args.fraction, args.seed)
        if args.transform:
            train_loader = _TransformedLoader(train_loader, tf_fn, args.seed + 17)

    total_steps = max(1, args.epochs * steps_per_epoch)
    _step, last_loss, wall_s = _run_training_loop(
        adapter,
        model,
        train_loader,
        device,
        epochs=args.epochs,
        lr_scale=args.lr_scale,
        total_steps=total_steps,
    )

    ev = adapter.evaluate(model, val_loader, device)
    if not isinstance(ev, dict) or args.metric not in ev:
        raise RuntimeError(f"evaluate() did not return {args.metric!r}: {ev}")
    val = float(ev[args.metric])
    if not math.isfinite(val):
        raise RuntimeError(f"Non-finite validation metric {args.metric}={val}")
    print(f"val_{args.metric}={val:.6f}", flush=True)

    breakdown = dict(ev.get("breakdown") or {}) if isinstance(ev.get("breakdown"), dict) else {}
    if not breakdown:
        breakdown = _auto_regime_breakdown(adapter, model, val_loader, device, args.metric, args.binner)

    payload = {
        "metric": val,
        args.metric: val,
        "init_metric": init_metric,
        "train_loss": last_loss,
        "breakdown": breakdown,
        "epochs": args.epochs,
        "fraction": args.fraction,
        "seed": args.seed,
        "lr_scale": args.lr_scale,
        "ablation": args.ablation,
        "transform": args.transform,
        "device": str(device),
        "wall_s": wall_s,
    }
    common.emit_json(payload, out_dir / "metrics.json")


if __name__ == "__main__":
    main()
