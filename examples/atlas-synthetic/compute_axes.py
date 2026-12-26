"""Candidate axis compute functions for ``examples/atlas-synthetic``."""

from __future__ import annotations

import math
import sys
from pathlib import Path
from typing import Any

_PROJ_ROOT = Path(__file__).resolve().parent
if str(_PROJ_ROOT) not in sys.path:
    sys.path.insert(0, str(_PROJ_ROOT))

from model import POOL_DATA  # noqa: E402


def compute_regime(_adapter: Any) -> list[str]:
    return [str(r["regime"]) for r in POOL_DATA]


def compute_energy(_adapter: Any) -> list[float]:
    return [round(math.sqrt(sum(v * v for v in r["x"])), 5) for r in POOL_DATA]


def compute_noise_scale(_adapter: Any) -> list[float]:
    return [float(r["noise_scale"]) for r in POOL_DATA]


def compute_difficulty(adapter: Any) -> list[float]:
    return list(adapter.residual_errors(list(range(len(POOL_DATA)))))
