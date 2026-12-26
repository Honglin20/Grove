"""Runtime block ablations for examples/blockfit-synthetic (strictly inside ChannelTransformerBlock)."""

from __future__ import annotations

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
            attn = F.softmax(torch.matmul(q, k.transpose(-2, -1)) / (self.head_dim**0.5), dim=-1)  # type: ignore[operator]
            mixed = torch.matmul(attn, v).transpose(1, 2).contiguous().view(b, n, c)
            return x + self.proj(mixed)  # type: ignore[operator]

        blk.forward = types.MethodType(_fwd, blk)


def _conv_mixer(model: nn.Module) -> None:
    for blk in model.blocks:  # type: ignore[union-attr]
        d = int(blk.d_model)  # type: ignore[arg-type]
        blk.dw_conv = nn.Conv1d(d, d, kernel_size=5, padding=2, groups=d)
        blk.pw_conv = nn.Linear(d, 32)
        blk.ff1 = nn.Linear(d, 32)
        blk.ff2 = nn.Linear(32, d)

        def _fwd(self: nn.Module, x: torch.Tensor) -> torch.Tensor:
            h = self.dw_conv(x.transpose(1, 2)).transpose(1, 2)  # type: ignore[operator]
            x = x + self.pw_conv(F.relu(h))  # type: ignore[operator]
            return x + self.ff2(F.relu(self.ff1(x)))  # type: ignore[operator]

        blk.forward = types.MethodType(_fwd, blk)


class _TokenBatchNorm(nn.Module):
    def __init__(self, d: int) -> None:
        super().__init__()
        self.bn = nn.BatchNorm1d(d)

    def forward(self, x: torch.Tensor) -> torch.Tensor:
        return self.bn(x.transpose(1, 2)).transpose(1, 2)


def _bn_norm(model: nn.Module) -> None:
    for blk in model.blocks:  # type: ignore[union-attr]
        d = int(blk.d_model)  # type: ignore[arg-type]
        blk.norm1 = _TokenBatchNorm(d)
        blk.norm2 = _TokenBatchNorm(d)


ABLATIONS = {
    "no_mixer": {"category": "token_mixer", "fn": _no_mixer},
    "no_ffn": {"category": "channel_mixer", "fn": _no_ffn},
    "conv_mixer": {"category": "token_mixer", "fn": _conv_mixer},
    "bn_norm": {"category": "normalization", "fn": _bn_norm},
}


def list_ablations() -> list[dict[str, str]]:
    return [{"name": k, "category": v["category"]} for k, v in ABLATIONS.items()]


def apply_ablation(model: nn.Module, name: str) -> nn.Module:
    ABLATIONS[name]["fn"](model)
    return model
