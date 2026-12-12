"""TinyNet pure-Python differentiable neural architecture search package."""

from __future__ import annotations

from tinynet.blocks import (
    GELU,
    GatedBottleneckBlock,
    LayerNorm,
    Linear,
    LowRankLinear,
    Module,
    ReLU,
    ResidualMLPBlock,
    Sequential,
    SiLU,
    SqueezeExciteGate,
    count_parameters,
)
from tinynet.model import TinyNet, build_model

__all__ = [
    "GELU",
    "GatedBottleneckBlock",
    "LayerNorm",
    "Linear",
    "LowRankLinear",
    "Module",
    "ReLU",
    "ResidualMLPBlock",
    "Sequential",
    "SiLU",
    "SqueezeExciteGate",
    "TinyNet",
    "build_model",
    "count_parameters",
]
