"""Sliding-window plateau detector for EvoTrias (FAST-Evolve parity: window=5, threshold=0.0, patience=4)."""

from __future__ import annotations

import math
from typing import Any

DEFAULT_WINDOW = 5
DEFAULT_THRESHOLD = 0.0
DEFAULT_PATIENCE = 4


def empty(
    *,
    window: int = DEFAULT_WINDOW,
    threshold: float = DEFAULT_THRESHOLD,
    patience: int = DEFAULT_PATIENCE,
) -> dict[str, Any]:
    """Initialize pure JSON-serializable plateau detector state."""
    return {
        "window": max(2, int(window)),
        "threshold": float(threshold),
        "patience": max(1, int(patience)),
        "best_history": [],
        "stall_count": 0,
        "triggers": 0,
    }


def observe(s: dict[str, Any], fitness: float) -> None:
    """Observe a completed valid evaluation score and update sliding-window stall count.

    Across each ``window``-length span of completed valid evaluations ``[t - (W - 1) .. t]``,
    if the running best did not improve by more than ``threshold`` (``best[t] - best[t - W + 1] <= threshold``),
    ``stall_count`` increments by 1; otherwise ``stall_count`` resets to 0.
    With ``window=5`` and ``patience=4``, 8 consecutive non-improving evaluations produce
    4 non-improving 5-score windows (``[0..4]``, ``[1..5]``, ``[2..6]``, ``[3..7]``) and trigger plateau.
    """
    val = float(fitness)
    if not math.isfinite(val):
        return

    w = s.setdefault("watch", empty())
    win_len = max(2, int(w.get("window", DEFAULT_WINDOW)))
    threshold = float(w.get("threshold", DEFAULT_THRESHOLD))

    hist: list[float] = w.setdefault("best_history", [])
    prev_best = hist[-1] if hist else None
    cur_best = val if (prev_best is None or val > prev_best) else prev_best
    hist.append(cur_best)

    # Bound stored history length while preserving at least 2 * window points
    max_keep = max(32, win_len * 4)
    if len(hist) > max_keep:
        del hist[: len(hist) - max_keep]

    if len(hist) < win_len:
        return

    window_start_best = hist[-win_len]
    gain = cur_best - window_start_best
    if gain > threshold:
        w["stall_count"] = 0
    else:
        w["stall_count"] = int(w.get("stall_count", 0)) + 1


def should_request(s: dict[str, Any]) -> bool:
    """Return True when plateau patience is reached and no meta-guidance request/queue is active.

    Plateau is strictly a signal to request ``meta_writer`` breakthrough proposals — never a run stop signal.
    """
    w = s.get("watch")
    if not isinstance(w, dict):
        return False

    patience = max(1, int(w.get("patience", DEFAULT_PATIENCE)))
    if int(w.get("stall_count", 0)) < patience:
        return False

    ms = s.get("meta")
    if isinstance(ms, dict):
        if ms.get("requested"):
            return False
        for item in ms.get("items", []):
            if isinstance(item, dict) and int(item.get("used", 0)) < int(item.get("max_uses", 1)):
                return False

    return True
