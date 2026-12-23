"""How a number is written on an axis or at a callout, where the ticks of an axis fall, and how wide a
text is on the page."""

from __future__ import annotations

import math


def decimals(low: float, high: float) -> int:
    """Unified decimal places across an entire axis: <0.1 -> 3, <2 -> 2, else 0.

    A tick spacing those places cannot tell from its neighbour takes more: a span of 0.002 puts the ticks
    0.0005 apart, and three places would write two of them alike."""
    span = abs(high - low)
    dec = 3 if span < 0.1 else (2 if span < 2.0 else 0)
    if span <= 0 or not math.isfinite(span):
        return dec
    ticks = nice_ticks(low, high, 5)
    if len(ticks) < 2:
        return dec
    gap = ticks[1] - ticks[0]
    need = 0
    while need < 8 and abs(gap - round(gap)) >= 1e-6 * max(1.0, abs(gap)):
        need += 1
        gap *= 10.0
    return max(dec, need)


def fmt_axis_number(value: float, dec: int | None = None, *, plus: bool = False) -> str:
    """Format an axis or table numeral using true minus ``U+2212`` (``−``)."""
    if dec is None:
        dec = decimals(0.0, abs(value)) if value else 0
    if abs(value) < 0.5 * (10.0 ** (-dec)):
        value = 0.0
    text = f"{value:.{dec}f}"
    if plus and value > 0:
        text = "+" + text
    return text.replace("-", "\u2212")


def fmt_sig(value: float | None, sig: int = 4) -> str:
    """Format a standalone callout number with up to ``sig`` significant digits and true minus."""
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(float(value)):
        return "—"
    v = float(value)
    if v == 0.0:
        return "0"
    dec = max(0, min(8, sig - 1 - math.floor(math.log10(abs(v)))))
    text = f"{v:.{dec}f}".rstrip("0").rstrip(".")
    return text.replace("-", "\u2212")


def nice_ticks(low: float, high: float, count: int = 5, *, integer: bool = False) -> list[float]:
    """Compute human-friendly rounded tick positions over ``[low, high]``."""
    span = high - low
    if span <= 0 or not math.isfinite(span):
        return [round(low) if integer else low]
    raw_step = span / max(1, count)
    base = 10.0 ** math.floor(math.log10(raw_step))
    step = next((m * base for m in (1.0, 2.0, 2.5, 5.0, 10.0) if span / (m * base) <= count), base * 10.0)
    if integer:
        step = float(max(1, round(step)))
    val = math.ceil(low / step - 1e-9) * step
    out: list[float] = []
    guard = 0
    while val <= high + step * 1e-6 and guard < 64:
        out.append(float(round(val)) if integer else round(val, 10))
        val += step
        guard += 1
    if not out:
        out.append(float(round(low)) if integer else low)
    return out


def text_px_width(text: str, *, font_px: float = 11.0, mono: bool = True) -> float:
    """Estimate rendered pixel width across ASCII, symbol, and CJK glyphs."""
    cjk_w = font_px * 1.06
    sym_w = font_px * 0.94
    ascii_w = font_px * (0.64 if mono else 0.56)
    total = 0.0
    for ch in str(text):
        cp = ord(ch)
        if cp > 0x2E7F:
            total += cjk_w
        elif cp >= 0x2190:
            total += sym_w
        else:
            total += ascii_w
    return total


__all__ = [
    "decimals",
    "fmt_axis_number",
    "fmt_sig",
    "nice_ticks",
    "text_px_width",
]
