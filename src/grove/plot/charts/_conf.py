"""What the four comparative charts share: the ends of an axis that does not start at zero."""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from typing import Any


def finite(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    f = float(value)
    return f if math.isfinite(f) else None


def axis_conf(raw: Any) -> dict[str, Any]:
    if isinstance(raw, Mapping):
        return dict(raw)
    if isinstance(raw, str):
        return {"label": raw}
    return {}


def conf_range(conf: Mapping[str, Any]) -> tuple[float, float] | None:
    rng = conf.get("range")
    if isinstance(rng, Sequence) and not isinstance(rng, (str, bytes)) and len(rng) == 2:
        lo, hi = finite(rng[0]), finite(rng[1])
        if lo is not None and hi is not None and hi > lo:
            return (lo, hi)
    return None


__all__ = [
    "axis_conf",
    "conf_range",
    "finite",
]
