"""Baseline TinyNet architecture for the CPU-runnable NAS micro-repository.

Starts intentionally as a 5-layer plain un-normalized ReLU MLP (2,116 parameters,
no residual shortcuts, no LayerNorm, no gating), exhibiting classic plain-network
optimization degradation and parameter inefficiency so ``nas_agent`` can discover
compact pre-norm residual, gated-bottleneck, and channel-recalibrated architectures
that improve BOTH validation accuracy and parameter efficiency.
"""

from __future__ import annotations

from tinynet.blocks import Linear, Module, ReLU, Sequential


class TinyNet(Module):
    """Editable neural architecture discovered/evolved inside isolated Git worktrees."""

    def __init__(self, in_dim: int = 8, num_classes: int = 4) -> None:
        self.net = Sequential(
            [
                Linear(in_dim, 24, seed=7),
                ReLU(),
                Linear(24, 24, seed=19),
                ReLU(),
                Linear(24, 24, seed=31),
                ReLU(),
                Linear(24, 24, seed=43),
                ReLU(),
                Linear(24, num_classes, seed=59),
            ]
        )

    def forward(self, x: list[list[float]]) -> list[list[float]]:
        return self.net.forward(x)

    def backward(self, grad_out: list[list[float]]) -> list[list[float]]:
        return self.net.backward(grad_out)

    def parameters(self) -> list[tuple[list[float], list[float]]]:
        return self.net.parameters()


def build_model(in_dim: int = 8, num_classes: int = 4) -> TinyNet:
    """Entry point invoked by ``scripts/probe.py`` and ``scripts/train.py``."""
    return TinyNet(in_dim=in_dim, num_classes=num_classes)
