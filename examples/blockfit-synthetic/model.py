"""Synthetic OFDM multipath channel-estimation dataset and baseline Transformer block."""

from __future__ import annotations

import math

import torch
import torch.nn as nn
import torch.nn.functional as F

N_SUBCARRIERS = 32
D_MODEL = 32


def generate_ofdm_split(n_samples: int, split_seed: int) -> dict[str, torch.Tensor]:
    """Generate synthetic multipath OFDM noisy pilot observations Y = H + N.

    Physical model:
      H[k] = sum_{l=0}^{L-1} a_l * exp(-j * 2*pi * k * tau_l / N_f),  L = 4 << N_f = 32, tau_l in [0, 5.0].
    Energy is concentrated in the first ~6 delay taps, whereas AWGN noise N is flat across all 32 taps.
    """
    gen = torch.Generator().manual_seed(split_seed)
    n_paths = 4
    k = torch.arange(N_SUBCARRIERS, dtype=torch.float32).view(1, 1, N_SUBCARRIERS)  # (1, 1, Nf)
    taus = torch.rand((n_samples, n_paths, 1), generator=gen) * 5.0  # (B, L, 1) within cyclic prefix
    amp_r = torch.randn((n_samples, n_paths, 1), generator=gen) / math.sqrt(2.0 * n_paths)
    amp_i = torch.randn((n_samples, n_paths, 1), generator=gen) / math.sqrt(2.0 * n_paths)
    phase = -2.0 * math.pi * k * taus / float(N_SUBCARRIERS)  # (B, L, Nf)
    cos_p = torch.cos(phase)
    sin_p = torch.sin(phase)
    h_real = (amp_r * cos_p - amp_i * sin_p).sum(dim=1)  # (B, Nf)
    h_imag = (amp_r * sin_p + amp_i * cos_p).sum(dim=1)  # (B, Nf)
    h = torch.stack([h_real, h_imag], dim=-1)  # (B, Nf, 2)

    # Three SNR regimes: 0 dB (bin 0), 10 dB (bin 1), 20 dB (bin 2)
    snr_bins = torch.arange(n_samples) % 3
    snr_db = snr_bins.float() * 10.0  # 0, 10, 20 dB
    noise_std = torch.pow(10.0, -snr_db / 20.0).view(n_samples, 1, 1) / math.sqrt(2.0)
    noise = torch.randn((n_samples, N_SUBCARRIERS, 2), generator=gen) * noise_std
    y = h + noise
    return {"y": y, "h": h, "snr_bin": snr_bins}


def nmse_db_per_sample(pred: torch.Tensor, target: torch.Tensor) -> torch.Tensor:
    err = ((pred - target) ** 2).sum(dim=(-2, -1))
    ref = (target**2).sum(dim=(-2, -1)).clamp_min(1e-9)
    return 10.0 * torch.log10((err / ref).clamp_min(1e-12))


class ChannelTransformerBlock(nn.Module):
    """Baseline Transformer block to optimize (only this class is in BlockFit's search scope)."""

    def __init__(self, d_model: int = D_MODEL, n_heads: int = 4, d_ff: int = 50) -> None:
        super().__init__()
        self.d_model = d_model
        self.n_heads = n_heads
        self.head_dim = d_model // n_heads
        self.norm1 = nn.LayerNorm(d_model)
        self.qkv = nn.Linear(d_model, 3 * d_model)
        self.proj = nn.Linear(d_model, d_model)
        self.norm2 = nn.LayerNorm(d_model)
        # Intentionally unaligned d_ff=50 + standard global Softmax attention over all 32 subcarriers
        self.ff1 = nn.Linear(d_model, d_ff)
        self.ff2 = nn.Linear(d_ff, d_model)

    def forward(self, x: torch.Tensor) -> torch.Tensor:
        b, n, c = x.shape
        h = self.norm1(x)
        qkv = self.qkv(h).view(b, n, 3, self.n_heads, self.head_dim).permute(2, 0, 3, 1, 4)
        q, k, v = qkv[0], qkv[1], qkv[2]
        scores = torch.matmul(q, k.transpose(-2, -1)) / math.sqrt(self.head_dim)
        attn = F.softmax(scores, dim=-1)
        mixed = torch.matmul(attn, v).transpose(1, 2).contiguous().view(b, n, c)
        x = x + self.proj(mixed)
        return x + self.ff2(F.gelu(self.ff1(self.norm2(x))))


class OFDMChannelEstimator(nn.Module):
    """Fixed outer architecture: input stem -> 2 stacked blocks -> residual channel head."""

    def __init__(self, n_layers: int = 2) -> None:
        super().__init__()
        self.stem = nn.Linear(2, D_MODEL)
        self.blocks = nn.ModuleList([ChannelTransformerBlock(D_MODEL) for _ in range(n_layers)])
        self.head = nn.Linear(D_MODEL, 2)

    def forward(self, y: torch.Tensor) -> torch.Tensor:
        h = self.stem(y)
        for blk in self.blocks:
            h = blk(h)
        # Residual correction on top of noisy LS pilot observation y
        return y + self.head(h)
