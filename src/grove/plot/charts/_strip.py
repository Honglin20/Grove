"""The strip of a run's tasks, for a method that draws neither steps nor a lineage."""

from __future__ import annotations

import json
import math
from collections.abc import Mapping, Sequence
from typing import Any

from grove.plot.charts._card import render_legend
from grove.plot.charts._svg import esc, svg_open
from grove.plot.charts._text import fit_text


def render_task_strip(task_groups: Sequence[Mapping[str, Any]], width: int = 820) -> tuple[str, str]:
    """Fallback Process canvas when method pushes neither ``steps`` nor ``lineage`` (`pages.md` §5)."""
    if not task_groups:
        return '<div class="empty">暂无任务记录</div>', ""

    cols = min(4, max(1, len(task_groups)))
    rows_cnt = math.ceil(len(task_groups) / cols)
    w = max(640, int(width))
    pad_x, pad_y, gap = 24.0, 22.0, 16.0
    box_w = (w - 2 * pad_x - (cols - 1) * gap) / cols
    box_h = 84.0
    h = int(2 * pad_y + rows_cnt * box_h + (rows_cnt - 1) * gap)

    out: list[str] = [svg_open(w, h, name="任务分组")]
    for idx, grp in enumerate(task_groups):
        r_i, c_i = divmod(idx, cols)
        gx = pad_x + c_i * (box_w + gap)
        gy = pad_y + r_i * (box_h + gap)
        name = str(grp.get("name") or f"group-{idx + 1}")
        running = int(grp.get("running") or 0)
        ready = int(grp.get("ready") or 0)
        done = int(grp.get("done") or 0)
        failed = int(grp.get("failed") or 0)
        cancelled = int(grp.get("cancelled") or 0)

        active = running + ready
        border = "var(--running)" if active > 0 else ("var(--bad)" if failed > 0 and done == 0 else "var(--line-2)")
        ref_json = esc(json.dumps({"name": name}, ensure_ascii=False))
        tally = (("完成", done), ("进行中", running), ("排队中", ready), ("失败", failed), ("作废", cancelled))
        counts = " · ".join(f"{word} {count}" for word, count in tally if count > 0)
        out.append(
            f'<g class="task-band-node" data-group-name="{esc(name)}" data-ref="{ref_json}"'
            f' tabindex="0" role="button" aria-label="{esc(name)}，{esc(counts)}" style="cursor:pointer">'
            f'<rect x="{gx:.1f}" y="{gy:.1f}" width="{box_w:.1f}" height="{box_h:.1f}" rx="14.0"'
            f' style="fill:var(--surface);stroke:{border};stroke-width:{1.8 if active > 0 else 1.1}"/>'
            f'<text x="{gx + 16.0:.1f}" y="{gy + 31.0:.1f}" class="stitle">'
            f'{esc(fit_text(name, box_w - 32.0, font_px=12.5))}</text>'
            f'<text x="{gx + 16.0:.1f}" y="{gy + 58.0:.1f}" class="smeta" style="fill:var(--ink-3)">'
            f'{esc(fit_text(counts, box_w - 32.0, font_px=11.0))}</text>'
            "</g>"
        )
    out.append("</svg>")
    lg = render_legend(
        [
            ("dot", "good", "已完成", None),
            ("dot", "running", "进行中", None),
            ("dot", "bad", "失败", None),
        ]
    )
    return "".join(out), lg


__all__ = [
    "render_task_strip",
]
