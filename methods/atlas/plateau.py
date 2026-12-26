"""Sliding-window plateau detector adapted from EvoTrias for Atlas multi-lineage search."""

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
        "lane_history": {},
        "lane_stalls": {},
    }


def observe(s: dict[str, Any], score_val: float, *, lane: str | None = None) -> None:
    """Observe a completed direction score and update global & per-lane stall counts."""
    val = float(score_val)
    if not math.isfinite(val):
        return
    w = s.setdefault("watch", empty())
    win_len = max(2, int(w.get("window", DEFAULT_WINDOW)))
    threshold = float(w.get("threshold", DEFAULT_THRESHOLD))

    hist: list[float] = w.setdefault("best_history", [])
    prev_best = hist[-1] if hist else None
    cur_best = val if (prev_best is None or val > prev_best) else prev_best
    hist.append(cur_best)
    if len(hist) > max(32, win_len * 4):
        del hist[: len(hist) - max(32, win_len * 4)]

    if len(hist) >= win_len:
        if cur_best - hist[-win_len] > threshold:
            w["stall_count"] = 0
        else:
            w["stall_count"] = int(w.get("stall_count", 0)) + 1

    if lane:
        l_hist: list[float] = w.setdefault("lane_history", {}).setdefault(lane, [])
        lp = l_hist[-1] if l_hist else None
        lc = val if (lp is None or val > lp) else lp
        l_hist.append(lc)
        if len(l_hist) > max(24, win_len * 4):
            del l_hist[: len(l_hist) - max(24, win_len * 4)]
        stalls = w.setdefault("lane_stalls", {})
        if len(l_hist) >= win_len:
            if lc - l_hist[-win_len] > threshold:
                stalls[lane] = 0
            else:
                stalls[lane] = int(stalls.get(lane, 0)) + 1


def stalled_lane(s: dict[str, Any], active_lanes: list[str]) -> str | None:
    """Return the first active lane whose stall count reached patience, if any."""
    w = s.get("watch")
    if not isinstance(w, dict):
        return None
    patience = max(1, int(w.get("patience", DEFAULT_PATIENCE)))
    stalls = w.get("lane_stalls") or {}
    for lid in active_lanes:
        if int(stalls.get(lid, 0)) >= patience:
            return lid
    return None


def should_request(s: dict[str, Any], active_lanes: list[str] | None = None) -> bool:
    """Return True when global or per-lane plateau patience is reached and no meta request is pending."""
    w = s.get("watch")
    if not isinstance(w, dict):
        return False
    ms = s.get("meta")
    if isinstance(ms, dict) and ms.get("requested"):
        return False
    patience = max(1, int(w.get("patience", DEFAULT_PATIENCE)))
    if active_lanes and stalled_lane(s, active_lanes) is not None:
        return True
    return int(w.get("stall_count", 0)) >= patience
