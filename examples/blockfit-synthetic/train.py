"""Full-dataset training & held-out test evaluation entry point for blockfit-synthetic."""

from __future__ import annotations

import argparse
import json
from pathlib import Path

import torch
from model import OFDMChannelEstimator, generate_ofdm_split, nmse_db_per_sample
from torch.utils.data import DataLoader, TensorDataset

BIN_NAMES = {0: "snr_low_0db", 1: "snr_mid_10db", 2: "snr_high_20db"}


def evaluate_split(model: torch.nn.Module, data: dict[str, torch.Tensor]) -> dict[str, object]:
    model.eval()
    with torch.no_grad():
        pred = model(data["y"])
        nmse_s = nmse_db_per_sample(pred, data["h"])
        overall = float(nmse_s.mean().item())
        breakdown = {}
        for b_idx, b_name in BIN_NAMES.items():
            mask = data["snr_bin"] == b_idx
            if mask.any():
                breakdown[b_name] = round(float(nmse_s[mask].mean().item()), 4)
    return {"nmse_db": round(overall, 5), "breakdown": breakdown}


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out-dir", required=True)
    ap.add_argument("--seed", type=int, default=0)
    ap.add_argument("--lr-scale", type=float, default=1.0)
    ap.add_argument("--epochs", type=int, default=12)
    args = ap.parse_args()

    out_dir = Path(args.out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)

    torch.manual_seed(args.seed)
    train_data = generate_ofdm_split(384, split_seed=1001)
    test_data = generate_ofdm_split(192, split_seed=3003)

    ds = TensorDataset(train_data["y"], train_data["h"])
    gen = torch.Generator().manual_seed(args.seed)
    loader = DataLoader(ds, batch_size=32, shuffle=True, generator=gen)

    model = OFDMChannelEstimator(n_layers=2).float()
    total_steps = max(1, args.epochs * len(loader))
    opt = torch.optim.AdamW(model.parameters(), lr=2e-3 * args.lr_scale, weight_decay=1e-4)
    sched = torch.optim.lr_scheduler.CosineAnnealingLR(opt, T_max=total_steps)

    step = 0
    for epoch in range(1, args.epochs + 1):
        model.train()
        for yb, hb in loader:
            opt.zero_grad(set_to_none=True)
            pred = model(yb)
            loss = torch.mean((pred - hb) ** 2)
            loss.backward()
            opt.step()
            sched.step()
            step += 1
        print(f"Epoch {epoch}/{args.epochs} step {step}/{total_steps} train_loss={float(loss.item()):.6f}", flush=True)

    res = evaluate_split(model, test_data)
    print(f"nmse_db={res['nmse_db']}", flush=True)
    (out_dir / "metrics.json").write_text(json.dumps(res, indent=2), encoding="utf-8")


if __name__ == "__main__":
    main()
