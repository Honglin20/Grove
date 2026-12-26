"""BlockFit engineering adapter for examples/blockfit-synthetic (zero test-split leakage)."""

from __future__ import annotations

from collections.abc import Iterable
from typing import Any

import torch
import torch.nn as nn
from model import N_SUBCARRIERS, OFDMChannelEstimator, generate_ofdm_split, nmse_db_per_sample
from torch.utils.data import DataLoader, TensorDataset

EPOCHS_FULL = 12
_BIN_NAMES = {0: "snr_low_0db", 1: "snr_mid_10db", 2: "snr_high_20db"}
_POOL_CACHE: dict[str, dict[str, torch.Tensor]] = {}


def _get_pool() -> tuple[dict[str, torch.Tensor], dict[str, torch.Tensor]]:
    if "train" not in _POOL_CACHE:
        # Split training pool (seed=1001, 384 samples) into 300 train + 84 val; held-out test (seed=3003) untouched
        full_pool = generate_ofdm_split(384, split_seed=1001)
        _POOL_CACHE["train"] = {k: v[:300] for k, v in full_pool.items()}
        _POOL_CACHE["val"] = {k: v[300:] for k, v in full_pool.items()}
    return _POOL_CACHE["train"], _POOL_CACHE["val"]


def build_model() -> nn.Module:
    return OFDMChannelEstimator(n_layers=2).float()


def example_input() -> torch.Tensor:
    gen = torch.Generator().manual_seed(0)
    return torch.randn((4, N_SUBCARRIERS, 2), generator=gen, dtype=torch.float32)


def make_loaders(fraction: float, seed: int) -> tuple[Iterable[Any], Iterable[Any]]:
    tr_pool, val_pool = _get_pool()
    n_total = int(tr_pool["y"].shape[0])
    n_keep = max(12, min(n_total, round(n_total * float(fraction))))
    # Deterministic SNR-stratified prefix (snr_bin cycles 0,1,2 so [:n_keep] is stratified for any seed)
    tr_ds = TensorDataset(tr_pool["y"][:n_keep], tr_pool["h"][:n_keep], tr_pool["snr_bin"][:n_keep])
    val_ds = TensorDataset(val_pool["y"], val_pool["h"], val_pool["snr_bin"])
    gen = torch.Generator().manual_seed(int(seed))
    tr_loader = DataLoader(tr_ds, batch_size=32, shuffle=True, generator=gen)
    val_loader = DataLoader(val_ds, batch_size=84, shuffle=False)
    return tr_loader, val_loader


def loss_fn(model: nn.Module, batch: Any, device: torch.device) -> torch.Tensor:
    yb, hb = batch[0].to(device), batch[1].to(device)
    pred = model(yb)
    return torch.mean((pred - hb) ** 2)


def evaluate(model: nn.Module, val_loader: Iterable[Any], device: torch.device) -> dict[str, Any]:
    model.eval()
    all_nmse: list[torch.Tensor] = []
    all_bins: list[torch.Tensor] = []
    with torch.no_grad():
        for batch in val_loader:
            yb, hb, sb = batch[0].to(device), batch[1].to(device), batch[2].to(device)
            pred = model(yb)
            all_nmse.append(nmse_db_per_sample(pred, hb).cpu())
            all_bins.append(sb.cpu())
    nmse_cat = torch.cat(all_nmse, dim=0)
    bins_cat = torch.cat(all_bins, dim=0)
    breakdown: dict[str, float] = {}
    for b_idx, b_name in _BIN_NAMES.items():
        mask = bins_cat == b_idx
        if mask.any():
            breakdown[b_name] = round(float(nmse_cat[mask].mean().item()), 4)
    return {"nmse_db": round(float(nmse_cat.mean().item()), 5), "breakdown": breakdown}


def make_optimizer(
    model: nn.Module,
    lr_scale: float,
    total_steps: int,
) -> tuple[torch.optim.Optimizer, Any | None]:
    opt = torch.optim.AdamW(model.parameters(), lr=2e-3 * float(lr_scale), weight_decay=1e-4)
    sched = torch.optim.lr_scheduler.CosineAnnealingLR(opt, T_max=max(1, int(total_steps)))
    return opt, sched
