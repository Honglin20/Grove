"""The deviation chart: how far each configuration is from the reference, with its error band."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from grove.plot.charts._card import render_legend
from grove.plot.charts._conf import finite
from grove.plot.charts._frame import CollisionMap, PlotFrame
from grove.plot.charts._numbers import decimals, fmt_sig, nice_ticks, text_px_width
from grove.plot.charts._svg import hit_group, hit_rect, svg_circle, svg_line, svg_text
from grove.plot.charts._text import fit_text


def render_deviation(data: Mapping[str, Any], width: int = 560, height: int = 220) -> tuple[str, str] | None:
    rows = [dict(r) for r in (data.get("rows") or ()) if isinstance(r, Mapping) and finite(r.get("value")) is not None]
    if not rows:
        return None
    for r in rows:
        r["value"] = float(r["value"])
        r["ci"] = abs(finite(r.get("ci")) or 0.0)
    ref_i = next((i for i, r in enumerate(rows) if r.get("ref")), 0)
    ref = rows[ref_i]["value"]
    spread = [r["value"] + s * r["ci"] for r in rows for s in (-1.0, 1.0)]
    lo, hi = min(spread), max(spread)
    pad = (hi - lo) * 0.12 or abs(ref) * 0.05 or 1.0
    ticks = nice_ticks(lo - pad, hi + pad, 5)
    xr = (min(ticks[0], lo - pad), max(ticks[-1], hi + pad))
    dec = decimals(ticks[0], ticks[-1])

    max_lbl = max(text_px_width(str(r.get("label") or ""), font_px=11.5) for r in rows)
    left_m = int(min(230.0, max(110.0, max_lbl + 26.0)))
    w = max(420, int(width))
    h = max(int(height), int(44 * len(rows) + 52))
    frame = PlotFrame(w, h, (10, 86, 32, left_m), xr, (0.0, 1.0))
    cmap = CollisionMap(w, h)
    out: list[str] = [frame.open_svg(), frame.render_xticks(ticks, dec, cmap, grid=True)]
    rx = frame.x(ref)
    out.append(svg_line(rx, frame.y1, rx, frame.y0, "ref", role="primary", dash="4 4", sw=1.4, op=0.7))

    better = -1.0 if data.get("direction") == "min" else 1.0
    eps = 0.002 if ref else 1e-6 * max(1.0, *(abs(x["value"]) for x in rows))
    seps = {int(s) for s in (data.get("separators") or ()) if isinstance(s, int) and not isinstance(s, bool)}
    bh = (frame.y0 - frame.y1) / len(rows)
    hits: list[str] = []
    for i, r in enumerate(rows):
        cy = frame.y1 + (i + 0.5) * bh
        is_ref = i == ref_i
        rel = (r["value"] - ref) / abs(ref) if ref else r["value"] - ref
        role = (
            "primary"
            if is_ref
            else str(r.get("role") or ("good" if better * rel > eps else "bad" if better * rel < -eps else "dim"))
        )
        px = frame.x(r["value"])
        if r["ci"]:
            out.append(
                svg_line(
                    frame.x(r["value"] - r["ci"]),
                    cy,
                    frame.x(r["value"] + r["ci"]),
                    cy,
                    "ref",
                    role="dim",
                    sw=1.2,
                    op=0.45,
                )
            )
        if not is_ref:
            out.append(svg_line(rx, cy, px, cy, "ln", role=role, sw=3.0, op=0.85))
            out.append(svg_circle(px, cy, 5.5, "ringdot", stroke=role, sw=2.5))
        else:
            out.append(svg_circle(px, cy, 7.0, "dot", role="primary"))
        lbl = fit_text(str(r.get("label") or f"#{i + 1}"), left_m - 20.0, font_px=11.5)
        out.append(
            svg_text(
                frame.x0 - 12.0,
                cy + 4.0,
                lbl,
                "val",
                "end",
                role="ink" if is_ref else "dim",
                weight=700 if is_ref else 400,
                size=11.5,
            )
        )
        if is_ref:
            shown = str(r.get("display") or fmt_sig(r["value"], 4))
        elif ref:
            shown = ("+" if rel >= 0 else "\u2212") + f"{abs(rel) * 100:.1f}%"
        else:
            shown = ("+" if rel >= 0 else "\u2212") + fmt_sig(abs(rel), 4)
        out.append(svg_text(frame.x1 + 10.0, cy + 4.0, shown, "val", "start", role=role, size=12.0))
        if i in seps and i:
            out.append(svg_line(8.0, frame.y1 + i * bh, w - 8.0, frame.y1 + i * bh, "gl"))
        nid_raw = r.get("node") or r.get("id")
        nid = nid_raw.strip() if isinstance(nid_raw, str) and nid_raw.strip() else None
        tip = f"{r.get('label') or f'#{i + 1}'}\n{fmt_sig(r['value'], 4)} ({shown})"
        hits.append(hit_rect(8.0, frame.y1 + i * bh, w - 16.0, bh, tip, node=nid))

    out.append(hit_group(hits))
    out.append("</svg>")
    return "".join(out), render_legend(
        [
            ("dot", "primary", f"参照：{rows[ref_i].get('label') or '基准'}", None),
            ("ring", "dim", "相对参照的偏差（细线为置信区间）", None),
        ]
    )


__all__ = [
    "render_deviation",
]
