"""The steps chart: a flow of steps and what became of each."""


from __future__ import annotations

import json
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from grove.plot.charts._card import render_legend
from grove.plot.charts._status import STATUS_ROLE, STATUS_TEXT_ZH
from grove.plot.charts._svg import esc, next_uid, svg_open
from grove.plot.charts._text import fit_text
from grove.plot.tokens import token_color

# The radius a bus rail turns through at its corners
_BUS_R: float = 8.0


def _normalize_step_edges(nxt: Any) -> list[dict[str, str]]:
    if isinstance(nxt, str) and nxt.strip():
        return [{"to": nxt.strip(), "kind": "exit", "label": ""}]
    if isinstance(nxt, Sequence) and not isinstance(nxt, (str, bytes)):
        return [
            {
                "to": item["to"],
                "kind": str(item.get("kind") or "exit"),
                "label": str(item.get("label") or ""),
            }
            for item in nxt
            if isinstance(item, Mapping) and isinstance(item.get("to"), str)
        ]
    return []


# The outline of a step's card by its state; a step in any other state has the ordinary line
_STEP_BORDER: dict[str, str] = {"running": "var(--running)", "failed": "var(--bad)"}


@dataclass(frozen=True)
class _Bus:
    """One merged bus on the right gutter: where its rail runs, which sources feed it, and how it reads."""

    rail_x: float
    ty: float
    tgt_idx: int
    above: list[int]
    below: list[int]
    stroke_var: str
    dash_css: str
    marker_id: str


@dataclass(frozen=True)
class _StepsDrawing:
    """What every helper of the steps chart hands on: the elements under construction, the steps and where
    their cards sit, and the drawing's identity."""

    parts: list[str]
    steps: list[dict[str, Any]]
    step_center_y: Callable[[int], float]
    uid: int
    w: int
    spine_x: float
    card_x: float
    card_w: float
    card_h: float
    card_right: float

    def bus_trunk(self, rail_x: float, sy: float, ty: float, *, up: bool, tail: bool) -> str:
        """The path of a bus that turns out of a card, runs along its rail and lands at its target.

        ``up`` is the direction the bus travels on the rail: a bus fed from below bends upwards first. ``tail``
        extends the path a little back towards the cards, where it carries the arrowhead.
        """
        bend = -_BUS_R if up else _BUS_R
        v_end = ty + _BUS_R if up else ty - _BUS_R
        d = (
            f"M{self.card_right:.1f},{sy:.1f} "
            f"H{rail_x - _BUS_R:.1f} Q{rail_x:.1f},{sy:.1f} {rail_x:.1f},{sy + bend:.1f} "
            f"V{v_end:.1f} Q{rail_x:.1f},{ty:.1f} {rail_x - _BUS_R:.1f},{ty:.1f}"
        )
        if tail:
            d += f" H{self.card_right + 4.0:.1f}"
        return d

    def bus_tap(self, rail_x: float, sy_i: float, *, end_y: float) -> str:
        """A shorter branch from one more source card, joining the rail where it passes."""
        return (
            f"M{self.card_right:.1f},{sy_i:.1f} "
            f"H{rail_x - _BUS_R:.1f} Q{rail_x:.1f},{sy_i:.1f} {rail_x:.1f},{end_y:.1f}"
        )

    def append_bus(self, bus: _Bus) -> None:
        """One bus's paths: its trunk from the farthest source carrying the arrowhead, then the taps of the rest.

        Sources on both sides get a trunk from each; the arrowhead rides the first.
        """
        ty, tgt_idx = bus.ty, bus.tgt_idx
        style = f"stroke:{bus.stroke_var};stroke-width:1.5;stroke-opacity:.82{bus.dash_css}"
        if bus.above:
            top_sy = self.step_center_y(bus.above[0])
            self.parts.append(
                f'<path d="{self.bus_trunk(bus.rail_x, top_sy, ty, up=False, tail=True)}" class="ref"'
                f' style="{style}"'
                f' marker-end="url(#{bus.marker_id})" data-to="{esc(str(self.steps[tgt_idx]["id"]))}"/>'
            )
            for s_idx in bus.above[1:]:
                sy_i = self.step_center_y(s_idx)
                self.parts.append(
                    f'<path d="{self.bus_tap(bus.rail_x, sy_i, end_y=min(ty - _BUS_R, sy_i + _BUS_R))}"'
                    f' class="ref"'
                    f' style="{style}"/>'
                )
            if bus.below:
                bot_sy = self.step_center_y(bus.below[-1])
                self.parts.append(
                    f'<path d="{self.bus_trunk(bus.rail_x, bot_sy, ty, up=True, tail=False)}" class="ref"'
                    f' style="{style}"/>'
                )
                for s_idx in bus.below[:-1]:
                    sy_i = self.step_center_y(s_idx)
                    self.parts.append(
                        f'<path d="{self.bus_tap(bus.rail_x, sy_i, end_y=max(ty + _BUS_R, sy_i - _BUS_R))}"'
                        f' class="ref"'
                        f' style="{style}"/>'
                    )
        elif bus.below:
            bot_sy = self.step_center_y(bus.below[-1])
            self.parts.append(
                f'<path d="{self.bus_trunk(bus.rail_x, bot_sy, ty, up=True, tail=True)}" class="ref"'
                f' style="{style}"'
                f' marker-end="url(#{bus.marker_id})" data-to="{esc(str(self.steps[tgt_idx]["id"]))}"/>'
            )
            for s_idx in bus.below[:-1]:
                sy_i = self.step_center_y(s_idx)
                self.parts.append(
                    f'<path d="{self.bus_tap(bus.rail_x, sy_i, end_y=max(ty + _BUS_R, sy_i - _BUS_R))}"'
                    f' class="ref"'
                    f' style="{style}"/>'
                )

    def step_card(self, st: dict[str, Any], idx: int) -> list[str]:
        """One step's card: its running halo and border, its accent bar, its number badge, its name and state."""
        sid = str(st["id"])
        title = str(st.get("title") or sid)
        status = str(st.get("status") or "pending")
        role = STATUS_ROLE.get(status, "faint")
        status_zh = STATUS_TEXT_ZH.get(status, status)
        cy = self.step_center_y(idx)
        y_top = cy - self.card_h / 2.0

        resolved_ref = st.get("ref") if isinstance(st.get("ref"), Mapping) else {"name": sid}
        ref_json = esc(json.dumps(dict(resolved_ref), ensure_ascii=False))

        out = [
            f'<g class="step-node" data-step-id="{esc(sid)}" data-step-status="{esc(status)}"'
            f' data-ref="{ref_json}" tabindex="0" role="button" aria-label="{esc(title)}" style="cursor:pointer">'
        ]

        # A running step carries an outer halo
        if status == "running":
            out.append(
                f'<rect x="{self.card_x - 4.0:.1f}" y="{y_top - 4.0:.1f}" width="{self.card_w + 8.0:.1f}"'
                f' height="{self.card_h + 8.0:.1f}" rx="17.0"'
                ' style="fill:none;stroke:var(--running);stroke-opacity:.2;stroke-width:4"/>'
            )

        border_col = _STEP_BORDER.get(status, "var(--line-2)")
        border_w = 2.0 if status == "running" else 1.1
        out.append(
            f'<rect x="{self.card_x:.1f}" y="{y_top:.1f}" width="{self.card_w:.1f}" height="{self.card_h:.1f}"'
            f' rx="14.0"'
            f' style="fill:var(--surface);stroke:{border_col};stroke-width:{border_w}"/>'
        )

        # The accent bar is a <path>, so no thin <rect> exists in the drawing
        bar_col = token_color(role)
        out.append(
            f'<path d="M{self.card_x + 2.0:.1f},{y_top + 14.0:.1f} V{y_top + self.card_h - 14.0:.1f}"'
            f' style="stroke:{bar_col};stroke-width:3.5;stroke-linecap:round"/>'
        )

        # Number badge: 28x28 rounded rect (rx=14 -> visual circle, width=28 > 14)
        badge_fill = "var(--running)" if status == "running" else "var(--surface)"
        badge_fg = "var(--on-running)" if status == "running" else bar_col
        out.append(
            f'<rect x="{self.spine_x - 14.0:.1f}" y="{cy - 14.0:.1f}" width="28.0" height="28.0" rx="14.0"'
            f' style="fill:{badge_fill};stroke:{bar_col};stroke-width:1.8"/>'
        )
        out.append(
            f'<text x="{self.spine_x:.1f}" y="{cy + 4.0:.1f}" text-anchor="middle" class="smeta"'
            f' style="fill:{badge_fg};font-weight:700;font-size:12px">{idx + 1}</text>'
        )

        # The card says the step's name and its state; what a method adds in ``detail`` follows the state
        title_op = "0.62" if status == "pending" else "1"
        out.append(
            f'<text x="{self.card_x + 18.0:.1f}" y="{y_top + 27.0:.1f}" class="stitle"'
            f' style="fill-opacity:{title_op}">{esc(title)}</text>'
        )
        sub_txt = status_zh
        if st.get("detail"):
            sub_txt += f" · {st['detail']}"
        sub_col = "var(--running)" if status == "running" else ("var(--bad)" if status == "failed" else "var(--dim)")
        out.append(
            f'<text x="{self.card_x + 18.0:.1f}" y="{y_top + 50.0:.1f}" class="smeta"'
            f' style="fill:{sub_col}">{esc(fit_text(sub_txt, self.card_w - 36.0, font_px=11.0))}</text>'
        )
        out.append("</g>")
        return out


def _classify_edges(
    steps: list[dict[str, Any]], index_by_id: dict[str, int]
) -> tuple[list[tuple[int, int, str]], list[tuple[int, int, str]], dict[tuple[str, int], list[int]], bool, bool]:
    """Every edge sorted into the spine, the left-gutter loop lanes, or a right-gutter bus group by (kind, target).

    Also which of the two dashed kinds the drawing carries, so the legend names them only when drawn.
    """
    spine_edges: list[tuple[int, int, str]] = []
    loop_edges: list[tuple[int, int, str]] = []
    right_groups: dict[tuple[str, int], list[int]] = {}
    has_loop = False
    has_on_error = False

    for src_idx, st in enumerate(steps):
        for edge in _normalize_step_edges(st.get("next")):
            tgt_idx = index_by_id.get(edge["to"])
            if tgt_idx is None:
                continue
            kind = edge["kind"]
            if kind == "on_error":
                has_on_error = True
            if kind == "loop":
                has_loop = True

            if tgt_idx == src_idx + 1 and kind != "loop":
                spine_edges.append((src_idx, tgt_idx, kind))
            elif kind == "loop" or (tgt_idx <= src_idx and kind != "on_error"):
                loop_edges.append((src_idx, tgt_idx, kind))
            else:
                key = (kind, tgt_idx)
                srcs = right_groups.setdefault(key, [])
                if src_idx not in srcs:
                    srcs.append(src_idx)

    return spine_edges, loop_edges, right_groups, has_loop, has_on_error


def _card_layout(w: int, n_loop: int, n_groups: int) -> tuple[float, float, float, float]:
    """Where the spine runs, how wide a step card is, and where the cards end: room for loop lanes left and
    bus rails right."""
    spine_x = max(112.0, 44.0 + n_loop * 16.0) if n_loop else 112.0
    card_x = spine_x + 32.0
    right_gutter_w = max(108.0, 56.0 + n_groups * 18.0)
    card_w = min(430.0, max(250.0, w - card_x - right_gutter_w))
    card_right = card_x + card_w
    return spine_x, card_x, card_right, card_w


def _arrow_defs(uid: int) -> str:
    """The three arrowheads the connectors end in: plain exit, loop back-edge, error branch."""
    return (
        "<defs>"
        f'<marker id="ar-exit-{uid}" viewBox="0 0 10 10" refX="8" refY="5" '
        f'markerWidth="6.5" markerHeight="6.5" orient="auto">'
        '<path d="M0,1.2 L8.5,5 L0,8.8 z" style="fill:var(--dim-2)"/></marker>'
        f'<marker id="ar-loop-{uid}" viewBox="0 0 10 10" refX="8" refY="5" '
        f'markerWidth="6.5" markerHeight="6.5" orient="auto">'
        '<path d="M0,1.2 L8.5,5 L0,8.8 z" style="fill:var(--accent)"/></marker>'
        f'<marker id="ar-err-{uid}" viewBox="0 0 10 10" refX="8" refY="5" '
        f'markerWidth="6.5" markerHeight="6.5" orient="auto">'
        '<path d="M0,1.2 L8.5,5 L0,8.8 z" style="fill:var(--amber)"/></marker>'
        "</defs>"
    )


def _draw_spine_connectors(drw: _StepsDrawing, *, spine_edges: list[tuple[int, int, str]]) -> None:
    """The vertical connector between consecutive steps, amber and dashed when it is the error branch."""
    for src_idx, tgt_idx, kind in spine_edges:
        y1 = drw.step_center_y(src_idx) + 16.0
        y2 = drw.step_center_y(tgt_idx) - 18.0
        if kind == "on_error":
            drw.parts.append(
                f'<path d="M{drw.spine_x:.1f},{y1:.1f} L{drw.spine_x:.1f},{y2:.1f}" class="ref"'
                f' style="stroke:var(--amber);stroke-width:1.6;stroke-dasharray:5 4"'
                f' marker-end="url(#ar-err-{drw.uid})"'
                f' data-from="{esc(str(drw.steps[src_idx]["id"]))}"'
                f' data-to="{esc(str(drw.steps[tgt_idx]["id"]))}"/>'
            )
        else:
            drw.parts.append(
                f'<path d="M{drw.spine_x:.1f},{y1:.1f} L{drw.spine_x:.1f},{y2:.1f}" class="ln"'
                f' style="stroke:var(--dim-2);stroke-width:1.6;stroke-opacity:.65"'
                f' marker-end="url(#ar-exit-{drw.uid})"'
                f' data-from="{esc(str(drw.steps[src_idx]["id"]))}"'
                f' data-to="{esc(str(drw.steps[tgt_idx]["id"]))}"/>'
            )


def _draw_loop_edges(drw: _StepsDrawing, *, loop_edges: list[tuple[int, int, str]]) -> None:
    """Loop back-edges as staggered rounded lanes in the left gutter, one lane further out per edge."""
    spine_x = drw.spine_x
    loop_step = min(16.0, max(10.0, (spine_x - 44.0) / max(1, len(loop_edges))))
    for l_idx, (src_idx, tgt_idx, _kind) in enumerate(loop_edges):
        sy = drw.step_center_y(src_idx)
        ty = drw.step_center_y(tgt_idx)
        lane_x = max(18.0, spine_x - 44.0 - l_idx * loop_step)
        y_start = sy + (7.0 if l_idx % 2 == 1 else -4.0)
        y_end = ty + (7.0 if l_idx > 0 else 0.0)
        r = 8.0
        sgn = -1.0 if y_end < y_start else 1.0
        d = (
            f"M{spine_x - 16.0:.1f},{y_start:.1f} "
            f"H{lane_x + r:.1f} Q{lane_x:.1f},{y_start:.1f} {lane_x:.1f},{y_start + sgn * r:.1f} "
            f"V{y_end - sgn * r:.1f} Q{lane_x:.1f},{y_end:.1f} {lane_x + r:.1f},{y_end:.1f} "
            f"H{spine_x - 18.0:.1f}"
        )
        drw.parts.append(
            f'<path d="{d}" class="ref"'
            f' style="stroke:var(--accent);stroke-width:1.5;stroke-opacity:.75;stroke-dasharray:6 4"'
            f' marker-end="url(#ar-loop-{drw.uid})"'
            f' data-from="{esc(str(drw.steps[src_idx]["id"]))}" data-to="{esc(str(drw.steps[tgt_idx]["id"]))}"/>'
        )


def _bus_style(kind: str, uid: int) -> tuple[str, str, str]:
    """A bus rail's stroke colour, dash and arrowhead by the kind of edge it merges."""
    stroke_var = "var(--amber)" if kind == "on_error" else "var(--dim-2)"
    dash_css = ";stroke-dasharray:5 4" if kind == "on_error" else ""
    marker_id = f"ar-err-{uid}" if kind == "on_error" else f"ar-exit-{uid}"
    return stroke_var, dash_css, marker_id


def _draw_right_buses(drw: _StepsDrawing, *, right_groups: dict[tuple[str, int], list[int]]) -> None:
    """One merged vertical bus rail per (kind, target) group in the right gutter, one rail further out per group."""
    target_bus_counts: dict[int, int] = {}
    for g_idx, ((kind, tgt_idx), src_list) in enumerate(right_groups.items()):
        rail_x = min(drw.w - 18.0, drw.card_right + 28.0 + g_idx * 18.0)
        slot_on_tgt = target_bus_counts.get(tgt_idx, 0)
        target_bus_counts[tgt_idx] = slot_on_tgt + 1
        ty = drw.step_center_y(tgt_idx) + (slot_on_tgt * 8.0 if slot_on_tgt else 0.0)
        stroke_var, dash_css, marker_id = _bus_style(kind, drw.uid)

        above = sorted(s for s in src_list if drw.step_center_y(s) <= ty)
        below = sorted(s for s in src_list if drw.step_center_y(s) > ty)
        drw.append_bus(_Bus(
            rail_x=rail_x, ty=ty, tgt_idx=tgt_idx, above=above, below=below,
            stroke_var=stroke_var, dash_css=dash_css, marker_id=marker_id,
        ))


def _steps_legend(has_loop: bool, has_on_error: bool) -> list[tuple[str, str, str, str | None]]:
    """What the states of a step mean, and the two dashed edge kinds the drawing carries."""
    lg_items: list[tuple[str, str, str, str | None]] = [
        ("dot", "good", "完成", None),
        ("dot", "running", "进行中", None),
        ("dot", "bad", "失败", None),
        ("dot", "faint", "未开始", None),
    ]
    if has_loop:
        lg_items.append(("dash", "primary", "循环回边", None))
    if has_on_error:
        lg_items.append(("dash", "amber", "出错分支", None))
    return lg_items


def render_steps(data: Mapping[str, Any], width: int = 760, height: int | None = None) -> tuple[str, str]:
    steps = [dict(st) for st in (data.get("steps") or ())]
    if not steps:
        return '<div class="empty">暂无步骤定义</div>', ""

    n = len(steps)
    index_by_id = {str(st["id"]): idx for idx, st in enumerate(steps)}

    card_h = 66.0
    row_gap = 34.0
    row_pitch = card_h + row_gap
    top_pad = 24.0
    bot_pad = 26.0
    computed_h = int(height or max(220, round(top_pad + n * card_h + max(0, n - 1) * row_gap + bot_pad)))
    w = max(640, int(width))

    def step_center_y(idx: int) -> float:
        return top_pad + idx * row_pitch + card_h / 2.0

    spine_edges, loop_edges, right_groups, has_loop, has_on_error = _classify_edges(steps, index_by_id)
    spine_x, card_x, card_right, card_w = _card_layout(w, len(loop_edges), len(right_groups))

    uid = next_uid()
    drw = _StepsDrawing(
        parts=[], steps=steps, step_center_y=step_center_y, uid=uid, w=w, spine_x=spine_x,
        card_x=card_x, card_w=card_w, card_h=card_h, card_right=card_right,
    )
    out = drw.parts
    out.extend([
        svg_open(w, computed_h, name="步骤流程"),
        _arrow_defs(uid),
    ])

    _draw_spine_connectors(drw, spine_edges=spine_edges)
    _draw_loop_edges(drw, loop_edges=loop_edges)
    _draw_right_buses(drw, right_groups=right_groups)

    # Step cards (every rect is at least 28 wide, so check_v4 never classifies them as point markers)
    for idx, st in enumerate(steps):
        out.extend(drw.step_card(st, idx))

    out.append("</svg>")

    return "".join(out), render_legend(_steps_legend(has_loop, has_on_error))


__all__ = [
    "_STEP_BORDER",
    "_normalize_step_edges",
    "render_steps",
]
