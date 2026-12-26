"""Template for `blockfit_harness/adapter.py` (and `blockfit_harness/ablations.py`).

Copy this structure into `<worktree>/blockfit_harness/adapter.py` and wire it to the project's existing
model, dataset, loss, optimizer/scheduler, and validation split WITHOUT modifying project source files.
"""

from __future__ import annotations

from collections.abc import Iterable
from typing import Any

import torch
import torch.nn as nn

# Optional: full-protocol epoch count used to bound low-fidelity calibration grid
EPOCHS_FULL: int = 30

# Optional: override device selection (e.g. `return torch.device("npu:0")`). If omitted, BlockFit
# auto-detects `BLOCKFIT_DEVICE` / CUDA / Ascend NPU (`torch_npu`) / MLU / MUSA / XPU / MPS / CPU.
# def get_device() -> torch.device:
#     return torch.device("npu")


def build_model() -> nn.Module:
    """Construct and return a fresh FP32 model instance using the project's exact configuration."""
    raise NotImplementedError


def example_input() -> Any:
    """Return a deterministic static-shape input (Tensor, tuple, or kwargs dict) for forward & block export."""
    raise NotImplementedError


def make_loaders(fraction: float, seed: int) -> tuple[Iterable[Any], Iterable[Any]]:
    """Return `(train_loader, val_loader)`.

    Requirements:
    - `0 < fraction <= 1.0`: pick a deterministic subset of the training pool (same subset indices for every `seed`,
      stratified by operating condition such as SNR bin when available).
    - `seed` controls only the training batch shuffle RNG.
    - `val_loader` must be the FULL validation split from the training pool.
    - Never access or leak the held-out test split here.
    """
    raise NotImplementedError


def loss_fn(model: nn.Module, batch: Any, device: torch.device) -> torch.Tensor:
    """Move `batch` to `device`, run `model`, and return the scalar training loss tensor."""
    raise NotImplementedError


def evaluate(model: nn.Module, val_loader: Iterable[Any], device: torch.device) -> dict[str, Any]:
    """Evaluate `model` in eval/no_grad mode on `val_loader`.

    Must return `{primary_metric_name: float, "breakdown": {condition_label: float, ...}}`.
    """
    raise NotImplementedError


def make_optimizer(
    model: nn.Module,
    lr_scale: float,
    total_steps: int,
) -> tuple[torch.optim.Optimizer, Any | None]:
    """Return `(optimizer, scheduler_or_None)` matching the project's recipe with LR scaled by `lr_scale`
    and schedule horizon set to `total_steps`.
    """
    raise NotImplementedError


# ---------------------------------------------------------------------------
# Companion file template: `blockfit_harness/ablations.py`
# Purely diagnostic sub-component isolation/slimming probes of the EXISTING
# baseline block (used ONLY to calibrate multi-fidelity rank correlation and
# isolate on-chip sub-component latency; NEVER put substitute architectures
# like ConvMixer or BatchNorm swaps here).
# ---------------------------------------------------------------------------
#
# ABLATIONS = {
#     "no_mixer": {"category": "token_mixer", "fn": _ablate_no_mixer},
#     "no_ffn": {"category": "channel_mixer", "fn": _ablate_no_ffn},
#     "single_head": {"category": "token_mixer", "fn": _ablate_single_head},
#     "half_ffn_width": {"category": "channel_mixer", "fn": _ablate_half_ffn_width},
#     "no_norm": {"category": "normalization", "fn": _ablate_no_norm},
# }
#
# def list_ablations() -> list[dict[str, str]]:
#     return [{"name": k, "category": v["category"]} for k, v in ABLATIONS.items()]
#
# def apply_ablation(model: nn.Module, name: str) -> nn.Module:
#     ABLATIONS[name]["fn"](model)
#     return model
