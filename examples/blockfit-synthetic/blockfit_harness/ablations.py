"""Purely diagnostic runtime block ablations for examples/blockfit-synthetic (no substitute architectures)."""

from __future__ import annotations

import math
import types

import torch
import torch.nn as nn
import torch.nn.functional as F


def _no_mixer(model: nn.Module) -> None:
    for blk in model.blocks:  # type: ignore[union-attr]

        def _fwd(self: nn.Module, x: torch.Tensor) -> torch.Tensor:
            return x + self.ff2(F.gelu(self.ff1(self.norm2(x))))  # type: ignore[operator]

        blk.forward = types.MethodType(_fwd, blk)


def _no_ffn(model: nn.Module) -> None:
    for blk in model.blocks:  # type: ignore[union-attr]
        blk.ff1 = nn.Identity()
        blk.ff2 = nn.Identity()

        def _fwd(self: nn.Module, x: torch.Tensor) -> torch.Tensor:
            b, n, c = x.shape
            h = self.norm1(x)  # type: ignore[operator]
            qkv = self.qkv(h).view(b, n, 3, self.n_heads, self.head_dim).permute(2, 0, 3, 1, 4)  # type: ignore[operator]
            q, k, v = qkv[0], qkv[1], qkv[2]
            attn = F.softmax(torch.matmul(q, k.transpose(-2, -1)) / math.sqrt(self.head_dim), dim=-1)  # type: ignore[operator]
            mixed = torch.matmul(attn, v).transpose(1, 2).contiguous().view(b, n, c)
            return x + self.proj(mixed)  # type: ignore[operator]

        blk.forward = types.MethodType(_fwd, blk)


def _single_head(model: nn.Module) -> None:
    for blk in model.blocks:  # type: ignore[union-attr]
        d = int(blk.d_model)  # type: ignore[arg-type]
        blk.n_heads = 1
        blk.head_dim = d


def _half_ffn_width(model: nn.Module) -> None:
    for blk in model.blocks:  # type: ignore[union-attr]
        d = int(blk.d_model)  # type: ignore[arg-type]
        half_w = max(8, int(blk.ff1.out_features) // 2)  # type: ignore[union-attr]
        blk.ff1 = nn.Linear(d, half_w)
        blk.ff2 = nn.Linear(half_w, d)


def _no_norm(model: nn.Module) -> None:
    for blk in model.blocks:  # type: ignore[union-attr]
        blk.norm1 = nn.Identity()
        blk.norm2 = nn.Identity()


ABLATIONS = {
    "no_mixer": {"category": "token_mixer", "fn": _no_mixer},
    "no_ffn": {"category": "channel_mixer", "fn": _no_ffn},
    "single_head": {"category": "token_mixer", "fn": _single_head},
    "half_ffn_width": {"category": "channel_mixer", "fn": _half_ffn_width},
    "no_norm": {"category": "normalization", "fn": _no_norm},
}


def list_ablations() -> list[dict[str, str]]:
    return [{"name": k, "category": v["category"]} for k, v in ABLATIONS.items()]


def apply_ablation(model: nn.Module, name: str) -> nn.Module:
    ABLATIONS[name]["fn"](model)
    return model
