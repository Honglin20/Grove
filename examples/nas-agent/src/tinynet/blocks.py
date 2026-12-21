"""Pure-Python differentiable neural network building blocks for TinyNet NAS.

Zero external dependencies (pure Python 3.12 standard library ``math`` and ``random``)
with exact analytic forward and backward passes for genuine CPU-runnable Neural
Architecture Search.
"""

from __future__ import annotations

import math
import random
from abc import ABC, abstractmethod
from collections.abc import Sequence

BatchMatrix = list[list[float]]
ParamPair = tuple[list[float], list[float]]

_INV_SQRT2 = 1.0 / math.sqrt(2.0)
_INV_SQRT2PI = 1.0 / math.sqrt(2.0 * math.pi)


def _sigmoid(z: float) -> float:
    if math.isnan(z):
        return z
    if z >= 0.0:
        ez = math.exp(-min(z, 60.0))
        return 1.0 / (1.0 + ez)
    ez = math.exp(max(z, -60.0))
    return ez / (1.0 + ez)


def _silu(z: float) -> float:
    return z * _sigmoid(z)


def _silu_grad(z: float) -> float:
    s = _sigmoid(z)
    return s * (1.0 + z * (1.0 - s))


class Module(ABC):
    """Base differentiable neural module operating on 2D batch matrices ``(batch, features)``."""

    @abstractmethod
    def forward(self, x: BatchMatrix) -> BatchMatrix:
        """Compute forward batch activations."""

    @abstractmethod
    def backward(self, grad_out: BatchMatrix) -> BatchMatrix:
        """Accumulate parameter gradients and return upstream input gradients."""

    def parameters(self) -> list[ParamPair]:
        return []

    def zero_grad(self) -> None:
        for _, grads in self.parameters():
            for idx in range(len(grads)):
                grads[idx] = 0.0


def count_parameters(module: Module) -> int:
    """Return the exact number of scalar trainable parameters in ``module``."""
    return sum(len(weights) for weights, _ in module.parameters())


class Sequential(Module):
    """Ordered container chaining a sequence of ``Module`` layers."""

    def __init__(self, layers: Sequence[Module]) -> None:
        self.layers: list[Module] = list(layers)

    def forward(self, x: BatchMatrix) -> BatchMatrix:
        h = x
        for layer in self.layers:
            h = layer.forward(h)
        return h

    def backward(self, grad_out: BatchMatrix) -> BatchMatrix:
        g = grad_out
        for layer in reversed(self.layers):
            g = layer.backward(g)
        return g

    def parameters(self) -> list[ParamPair]:
        params: list[ParamPair] = []
        for layer in self.layers:
            params.extend(layer.parameters())
        return params


class Linear(Module):
    """Fully-connected affine projection ``y = x W + b`` with Glorot uniform initialization."""

    def __init__(
        self,
        in_features: int,
        out_features: int,
        *,
        bias: bool = True,
        seed: int = 0,
    ) -> None:
        if in_features < 1 or out_features < 1:
            raise ValueError(f"Linear dimensions must be >= 1, got ({in_features}, {out_features})")
        self.in_features = int(in_features)
        self.out_features = int(out_features)
        self.has_bias = bool(bias)

        rng = random.Random(seed)
        bound = math.sqrt(6.0 / (self.in_features + self.out_features))
        size = self.in_features * self.out_features
        self.weight: list[float] = [rng.uniform(-bound, bound) for _ in range(size)]
        self.grad_weight: list[float] = [0.0] * size

        self.bias: list[float] = [0.0] * self.out_features if self.has_bias else []
        self.grad_bias: list[float] = [0.0] * self.out_features if self.has_bias else []
        self._last_x: BatchMatrix = []

    def forward(self, x: BatchMatrix) -> BatchMatrix:
        in_f = self.in_features
        out_f = self.out_features
        w = self.weight
        b = self.bias
        has_b = self.has_bias
        self._last_x = x

        out: BatchMatrix = []
        for row in x:
            if len(row) != in_f:
                raise ValueError(f"Linear expected input width {in_f}, got {len(row)}")
            y_row = list(b) if has_b else [0.0] * out_f
            for i, xv in enumerate(row):
                if xv == 0.0:
                    continue
                offset = i * out_f
                for j in range(out_f):
                    y_row[j] += xv * w[offset + j]
            out.append(y_row)
        return out

    def backward(self, grad_out: BatchMatrix) -> BatchMatrix:
        in_f = self.in_features
        out_f = self.out_features
        w = self.weight
        gw = self.grad_weight
        gb = self.grad_bias
        has_b = self.has_bias
        x = self._last_x

        dx: BatchMatrix = []
        for row_x, row_g in zip(x, grad_out, strict=False):
            if has_b:
                for j in range(out_f):
                    gb[j] += row_g[j]
            dx_row = [0.0] * in_f
            for i in range(in_f):
                xv = row_x[i]
                offset = i * out_f
                acc = 0.0
                for j in range(out_f):
                    gj = row_g[j]
                    gw[offset + j] += xv * gj
                    acc += gj * w[offset + j]
                dx_row[i] = acc
            dx.append(dx_row)
        return dx

    def parameters(self) -> list[ParamPair]:
        if self.has_bias:
            return [(self.weight, self.grad_weight), (self.bias, self.grad_bias)]
        return [(self.weight, self.grad_weight)]


class LowRankLinear(Module):
    """Parameter-efficient factorized projection ``x -> (in -> rank) -> (rank -> out)``."""

    def __init__(
        self,
        in_features: int,
        out_features: int,
        rank: int = 4,
        *,
        bias: bool = True,
        seed: int = 0,
    ) -> None:
        r = max(1, int(rank))
        self.down = Linear(in_features, r, bias=False, seed=seed)
        self.up = Linear(r, out_features, bias=bias, seed=seed + 97)

    def forward(self, x: BatchMatrix) -> BatchMatrix:
        return self.up.forward(self.down.forward(x))

    def backward(self, grad_out: BatchMatrix) -> BatchMatrix:
        return self.down.backward(self.up.backward(grad_out))

    def parameters(self) -> list[ParamPair]:
        return self.down.parameters() + self.up.parameters()


class LayerNorm(Module):
    """Per-sample Layer Normalization over ``dim`` with exact analytic backward pass."""

    def __init__(self, dim: int, *, eps: float = 1e-5) -> None:
        if dim < 1:
            raise ValueError(f"LayerNorm dim must be >= 1, got {dim}")
        self.dim = int(dim)
        self.eps = float(eps)
        self.gamma: list[float] = [1.0] * self.dim
        self.grad_gamma: list[float] = [0.0] * self.dim
        self.beta: list[float] = [0.0] * self.dim
        self.grad_beta: list[float] = [0.0] * self.dim
        self._x_hat: BatchMatrix = []
        self._inv_std: list[float] = []

    def forward(self, x: BatchMatrix) -> BatchMatrix:
        d = self.dim
        eps = self.eps
        gamma = self.gamma
        beta = self.beta

        x_hat_batch: BatchMatrix = []
        inv_std_batch: list[float] = []
        out: BatchMatrix = []

        for row in x:
            if len(row) != d:
                raise ValueError(f"LayerNorm expected dim {d}, got {len(row)}")
            mean = sum(row) / d
            var = sum((v - mean) * (v - mean) for v in row) / d
            istd = 1.0 / math.sqrt(var + eps)
            xh = [(v - mean) * istd for v in row]
            y_row = [gamma[j] * xh[j] + beta[j] for j in range(d)]
            x_hat_batch.append(xh)
            inv_std_batch.append(istd)
            out.append(y_row)

        self._x_hat = x_hat_batch
        self._inv_std = inv_std_batch
        return out

    def backward(self, grad_out: BatchMatrix) -> BatchMatrix:
        d = self.dim
        gamma = self.gamma
        ggamma = self.grad_gamma
        gbeta = self.grad_beta

        dx: BatchMatrix = []
        for xh, istd, gy in zip(self._x_hat, self._inv_std, grad_out, strict=False):
            dxhat = [0.0] * d
            for j in range(d):
                gj = gy[j]
                ggamma[j] += gj * xh[j]
                gbeta[j] += gj
                dxhat[j] = gj * gamma[j]
            mean_dxh = sum(dxhat) / d
            mean_dxh_xh = sum(dxhat[j] * xh[j] for j in range(d)) / d
            dx.append([istd * (dxhat[j] - mean_dxh - xh[j] * mean_dxh_xh) for j in range(d)])
        return dx

    def parameters(self) -> list[ParamPair]:
        return [(self.gamma, self.grad_gamma), (self.beta, self.grad_beta)]


class ReLU(Module):
    """Rectified Linear Unit activation."""

    def __init__(self) -> None:
        self._last_x: BatchMatrix = []

    def forward(self, x: BatchMatrix) -> BatchMatrix:
        self._last_x = x
        return [[v if v > 0.0 else 0.0 for v in row] for row in x]

    def backward(self, grad_out: BatchMatrix) -> BatchMatrix:
        return [
            [g if v > 0.0 else 0.0 for v, g in zip(rx, rg, strict=False)]
            for rx, rg in zip(self._last_x, grad_out, strict=False)
        ]


class SiLU(Module):
    """Sigmoid Linear Unit (Swish) smooth gated activation."""

    def __init__(self) -> None:
        self._last_x: BatchMatrix = []

    def forward(self, x: BatchMatrix) -> BatchMatrix:
        self._last_x = x
        return [[_silu(v) for v in row] for row in x]

    def backward(self, grad_out: BatchMatrix) -> BatchMatrix:
        return [
            [g * _silu_grad(v) for v, g in zip(rx, rg, strict=False)]
            for rx, rg in zip(self._last_x, grad_out, strict=False)
        ]


class GELU(Module):
    """Exact Gaussian Error Linear Unit activation using ``math.erf``."""

    def __init__(self) -> None:
        self._last_x: BatchMatrix = []

    def forward(self, x: BatchMatrix) -> BatchMatrix:
        self._last_x = x
        return [[0.5 * v * (1.0 + math.erf(v * _INV_SQRT2)) for v in row] for row in x]

    def backward(self, grad_out: BatchMatrix) -> BatchMatrix:
        dx: BatchMatrix = []
        for rx, rg in zip(self._last_x, grad_out, strict=False):
            row_dx: list[float] = []
            for v, g in zip(rx, rg, strict=False):
                cdf = 0.5 * (1.0 + math.erf(v * _INV_SQRT2))
                pdf = _INV_SQRT2PI * math.exp(-0.5 * min(v * v, 120.0))
                row_dx.append(g * (cdf + v * pdf))
            dx.append(row_dx)
        return dx


class ResidualMLPBlock(Module):
    """Pre-norm residual inverted/bottleneck MLP block ``x + Linear(GELU(Linear(LN(x))))``."""

    def __init__(self, dim: int, hidden_dim: int | None = None, *, seed: int = 19) -> None:
        h_dim = int(hidden_dim) if hidden_dim is not None else dim
        self.norm = LayerNorm(dim)
        self.fc1 = Linear(dim, h_dim, seed=seed)
        self.act = GELU()
        self.fc2 = Linear(h_dim, dim, seed=seed + 17)

    def forward(self, x: BatchMatrix) -> BatchMatrix:
        delta = self.fc2.forward(self.act.forward(self.fc1.forward(self.norm.forward(x))))
        return [[xv + dv for xv, dv in zip(rx, rd, strict=False)] for rx, rd in zip(x, delta, strict=False)]

    def backward(self, grad_out: BatchMatrix) -> BatchMatrix:
        g_branch = self.norm.backward(self.fc1.backward(self.act.backward(self.fc2.backward(grad_out))))
        return [[go + gb for go, gb in zip(r0, r1, strict=False)] for r0, r1 in zip(grad_out, g_branch, strict=False)]

    def parameters(self) -> list[ParamPair]:
        return (
            self.norm.parameters()
            + self.fc1.parameters()
            + self.fc2.parameters()
        )


class GatedBottleneckBlock(Module):
    """Pre-norm SwiGLU-style residual bottleneck block ``x + Up(SiLU(u) * Sigmoid(v))``.

    Projects ``dim -> 2 * inner_dim`` (with ``inner_dim = max(1, (bottleneck_dim + 1) // 2)``),
    applies multiplicative gating across the two halves, and projects back to ``dim`` with a
    clean identity skip connection.
    """

    def __init__(self, dim: int, bottleneck_dim: int = 12, *, seed: int = 17) -> None:
        if dim < 1 or bottleneck_dim < 1:
            raise ValueError(f"GatedBottleneckBlock dims must be >= 1, got ({dim}, {bottleneck_dim})")
        self.dim = int(dim)
        self.inner_dim = max(1, (int(bottleneck_dim) + 1) // 2)
        self.norm = LayerNorm(self.dim)
        self.down = Linear(self.dim, 2 * self.inner_dim, bias=False, seed=seed)
        self.up = Linear(self.inner_dim, self.dim, bias=True, seed=seed + 31)
        self._u: BatchMatrix = []
        self._su: BatchMatrix = []
        self._gv: BatchMatrix = []

    def forward(self, x: BatchMatrix) -> BatchMatrix:
        k = self.inner_dim
        uv = self.down.forward(self.norm.forward(x))
        u_batch: BatchMatrix = []
        su_batch: BatchMatrix = []
        gv_batch: BatchMatrix = []
        gated_batch: BatchMatrix = []

        for row in uv:
            u = row[:k]
            v = row[k:]
            su = [_silu(val) for val in u]
            gv = [_sigmoid(val) for val in v]
            u_batch.append(u)
            su_batch.append(su)
            gv_batch.append(gv)
            gated_batch.append([su[j] * gv[j] for j in range(k)])

        self._u = u_batch
        self._su = su_batch
        self._gv = gv_batch
        delta = self.up.forward(gated_batch)
        return [[xv + dv for xv, dv in zip(rx, rd, strict=False)] for rx, rd in zip(x, delta, strict=False)]

    def backward(self, grad_out: BatchMatrix) -> BatchMatrix:
        k = self.inner_dim
        grad_gated = self.up.backward(grad_out)
        grad_uv: BatchMatrix = []
        for gg, u, su, gv in zip(grad_gated, self._u, self._su, self._gv, strict=False):
            du = [gg[j] * gv[j] * _silu_grad(u[j]) for j in range(k)]
            dv = [gg[j] * su[j] * gv[j] * (1.0 - gv[j]) for j in range(k)]
            grad_uv.append(du + dv)

        grad_branch = self.norm.backward(self.down.backward(grad_uv))
        return [
            [go + gb for go, gb in zip(r0, r1, strict=False)] for r0, r1 in zip(grad_out, grad_branch, strict=False)
        ]

    def parameters(self) -> list[ParamPair]:
        return self.norm.parameters() + self.down.parameters() + self.up.parameters()


class SqueezeExciteGate(Module):
    """Multiplicative channel recalibration block ``x * Sigmoid(FC2(SiLU(FC1(x))))``."""

    def __init__(self, dim: int, reduction: int = 2, *, seed: int = 31) -> None:
        if dim < 1:
            raise ValueError(f"SqueezeExciteGate dim must be >= 1, got {dim}")
        self.dim = int(dim)
        mid = max(2, self.dim // (2 * max(1, int(reduction))))
        self.fc1 = Linear(self.dim, mid, bias=False, seed=seed)
        self.act = SiLU()
        self.fc2 = Linear(mid, self.dim, bias=True, seed=seed + 19)
        self._last_x: BatchMatrix = []
        self._last_gate: BatchMatrix = []

    def forward(self, x: BatchMatrix) -> BatchMatrix:
        logits = self.fc2.forward(self.act.forward(self.fc1.forward(x)))
        gates = [[_sigmoid(v) for v in row] for row in logits]
        self._last_x = x
        self._last_gate = gates
        return [[xv * gv for xv, gv in zip(rx, rg, strict=False)] for rx, rg in zip(x, gates, strict=False)]

    def backward(self, grad_out: BatchMatrix) -> BatchMatrix:
        d_logits: BatchMatrix = []
        dx_direct: BatchMatrix = []
        for rx, rgate, go in zip(self._last_x, self._last_gate, grad_out, strict=False):
            dx_direct.append([g * gt for g, gt in zip(go, rgate, strict=False)])
            d_logits.append([g * xv * gt * (1.0 - gt) for g, xv, gt in zip(go, rx, rgate, strict=False)])

        dx_gate = self.fc1.backward(self.act.backward(self.fc2.backward(d_logits)))
        return [[d0 + d1 for d0, d1 in zip(r0, r1, strict=False)] for r0, r1 in zip(dx_direct, dx_gate, strict=False)]

    def parameters(self) -> list[ParamPair]:
        return self.fc1.parameters() + self.fc2.parameters()


__all__ = [
    "GELU",
    "BatchMatrix",
    "GatedBottleneckBlock",
    "LayerNorm",
    "Linear",
    "LowRankLinear",
    "Module",
    "ParamPair",
    "ReLU",
    "ResidualMLPBlock",
    "Sequential",
    "SiLU",
    "SqueezeExciteGate",
    "count_parameters",
]
