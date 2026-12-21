"""A text made to fit a box: cut, wrapped, or placed where it covers nothing."""

from __future__ import annotations

import itertools
import math
from collections.abc import Sequence

from grove.plot.charts._frame import CollisionMap
from grove.plot.charts._numbers import text_px_width


def place_text(
    cmap: CollisionMap,
    x: float,
    y: float,
    text: str,
    candidates: Sequence[tuple[float, float, str]],
    *,
    font_px: float = 11.0,
) -> tuple[float, float, str]:
    """Pick the lowest-cost candidate offset for a label and reserve its box."""
    best = (x + candidates[0][0], y + candidates[0][1], candidates[0][2])
    best_cost = float("inf")
    for idx, (dx, dy, anc) in enumerate(candidates):
        box = cmap.text_box(x + dx, y + dy, text, anchor=anc, font_px=font_px)
        cost = cmap.collision_cost(box) + idx * 0.05
        if cost < best_cost:
            best_cost = cost
            best = (x + dx, y + dy, anc)
        if cost < 0.8:
            break
    cmap.add_reserved_box(
        *cmap.text_box(best[0], best[1], text, anchor=best[2], font_px=font_px), as_label=True
    )
    return best


def reserve_polyline(
    cmap: CollisionMap, pts: Sequence[tuple[float, float]], *, step: float = 6.0, r: float = 1.6
) -> None:
    """Register a polyline as a chain of tiny obstacles so labels never sit on a drawn line."""
    for (ax_, ay_), (bx_, by_) in itertools.pairwise(pts):
        seg = math.hypot(bx_ - ax_, by_ - ay_)
        n = max(1, int(seg / step))
        for k in range(n + 1):
            t = k / n
            cmap.add_marker_circle(ax_ + (bx_ - ax_) * t, ay_ + (by_ - ay_) * t, r, pad=1.0)


def fit_text(text: str, max_px: float, *, font_px: float) -> str:
    if text_px_width(text, font_px=font_px) <= max_px:
        return text
    out = text
    while out and text_px_width(out + "…", font_px=font_px) > max_px:
        out = out[:-1]
    return (out + "…") if out else text[:1]


def wrap_text(text: str, max_px: float, *, font_px: float, max_lines: int = 2) -> list[str]:
    """``text`` on up to ``max_lines`` lines that each fit ``max_px``; the last line is cut when the text runs longer.

    A line breaks after a space or a light punctuation mark when one falls in the latter half of what fits, so
    that a clause is kept whole where that can be done.
    """
    lines: list[str] = []
    rest = text
    while rest and len(lines) < max_lines:
        if text_px_width(rest, font_px=font_px) <= max_px:
            lines.append(rest)
            break
        if len(lines) == max_lines - 1:
            lines.append(fit_text(rest, max_px, font_px=font_px))
            break
        fits = 1
        while fits < len(rest) and text_px_width(rest[: fits + 1], font_px=font_px) <= max_px:
            fits += 1
        cut = max(rest.rfind(sep, 0, fits) + 1 for sep in (" ", "，", "、", "；", ",", ";"))
        if cut < fits // 2:
            cut = fits
        lines.append(rest[:cut].rstrip())
        rest = rest[cut:].lstrip()
    return lines


__all__ = [
    "fit_text",
    "place_text",
    "reserve_polyline",
    "wrap_text",
]
