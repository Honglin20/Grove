"""SVG renderer for the composable ``graph`` canvas.

Draws groups (``phase``, ``lane``, ``cluster``), edges (``flow``, ``parent``, ``ref``, ``spawn``, ``merge``,
``loop``, ``on_error``), ordinary clickable nodes (``step``, ``candidate``, ``gate``, ``start``, ``end``),
and collapsible ``summary`` nodes using only the shared SVG primitives and semantic design tokens.
"""

from __future__ import annotations

import json
import math
from collections.abc import Mapping, Sequence
from typing import Any, Final

from grove.plot.charts._card import column_label, render_legend
from grove.plot.charts._graph_layout import Box, GraphLayout, collapse_groups, layout_graph
from grove.plot.charts._status import STATUS_ROLE, STATUS_TEXT_ZH
from grove.plot.charts._svg import (
    LANE_PALETTE,
    esc,
    next_uid,
    svg_circle,
    svg_open,
    svg_path,
    svg_rect,
    svg_text,
    text_role,
)
from grove.plot.charts._text import fit_text
from grove.plot.tokens import token_color

# Minimum SVG font size: 11 drawing units == 12 CSS px at TEXT_SCALE = 12 / 11
_FONT_META: Final[float] = 11.0
_FONT_SUM: Final[float] = 11.5
_FONT_TITLE: Final[float] = 12.0

_EDGE_STYLE: Final[dict[str, tuple[str, str | None, float, float, str]]] = {
    # kind -> (role, dash, stroke_width, opacity, marker_key)
    "flow": ("dim", None, 1.6, 0.72, "flow"),
    "parent": ("dim", None, 1.6, 0.68, "flow"),
    "ref": ("dim", "4 4", 1.3, 0.70, "ref"),
    "spawn": ("blue", "6 3", 1.5, 0.85, "spawn"),
    "merge": ("teal", "3 3", 1.5, 0.85, "merge"),
    "loop": ("primary", "6 4", 1.5, 0.85, "loop"),
    "on_error": ("amber", "5 4", 1.6, 0.90, "err"),
}

_EDGE_LEGEND_ZH: Final[dict[str, tuple[str, str, str]]] = {
    "flow": ("line", "dim", "流程连线"),
    "parent": ("line", "dim", "派生连线"),
    "ref": ("dash", "dim", "参考连线"),
    "spawn": ("dash", "blue", "分支派生"),
    "merge": ("dash", "teal", "合并汇总"),
    "loop": ("dash", "primary", "循环回边"),
    "on_error": ("dash", "amber", "出错分支"),
}


def _arrow_defs(uid: int) -> str:
    markers = (
        ("flow", "dim"),
        ("ref", "dim"),
        ("spawn", "blue"),
        ("merge", "teal"),
        ("loop", "primary"),
        ("err", "amber"),
    )
    items = [
        f'<marker id="gr-{key}-{uid}" viewBox="0 0 10 10" refX="8" refY="5"'
        f' markerWidth="6.5" markerHeight="6.5" orient="auto">'
        f'<path d="M0,1.2 L8.5,5 L0,8.8 z" style="fill:{token_color(role)}"/></marker>'
        for key, role in markers
    ]
    return f"<defs>{''.join(items)}</defs>"


def _lane_tones(layout: GraphLayout) -> dict[str, str]:
    tones: dict[str, str] = {}
    lane_idx = 0
    for gid in layout.group_order:
        meta = layout.group_meta[gid]
        if meta.get("kind") == "lane":
            explicit = meta.get("role")
            tones[gid] = (
                str(explicit) if isinstance(explicit, str) and explicit else LANE_PALETTE[lane_idx % len(LANE_PALETTE)]
            )
            lane_idx += 1
    return tones


def _node_lane_tone(node: Mapping[str, Any], lane_tones: Mapping[str, str]) -> str:
    gid = str(node.get("group") or "")
    return lane_tones.get(gid, "dim")


def _draw_groups(layout: GraphLayout, lane_tones: Mapping[str, str], data: Mapping[str, Any]) -> list[str]:
    out: list[str] = []
    for gid in layout.group_order:
        box = layout.groups.get(gid)
        if box is None:
            continue
        meta = layout.group_meta[gid]
        kind = str(meta.get("kind") or "phase")
        preset = str(meta.get("layout") or "flow")
        label = str(meta.get("label") or gid)
        is_lane = kind == "lane"
        tone = lane_tones.get(gid, "dim") if is_lane else "line-2"
        bg_op = 0.24 if kind == "phase" else (0.14 if is_lane else 0.18)
        stroke_role = tone if is_lane else "line-2"
        stroke_w = 1.2 if is_lane else 1.0

        out.append(
            f'<g class="graph-group" data-group-id="{esc(gid)}" data-group-kind="{esc(kind)}"'
            f' data-group-layout="{esc(preset)}">'
        )
        out.append(
            svg_rect(
                box.x,
                box.y,
                box.w,
                box.h,
                role="surface-2",
                op=bg_op,
                rx=12.0 if kind == "phase" else 10.0,
                stroke=stroke_role,
                sw=stroke_w,
            )
        )
        if is_lane:
            accent_d = f"M{box.x + 2.0:.1f},{box.y + 12.0:.1f} V{box.bottom - 12.0:.1f}"
            out.append(svg_path(accent_d, "ln", role=tone, sw=3.0))

        title_x = box.x + 14.0
        title_text = fit_text(label, max(60.0, box.w - 28.0), font_px=_FONT_TITLE)
        title_role = text_role(tone) if is_lane else "ink2"
        out.append(
            svg_text(title_x, box.y + 21.0, title_text, "smeta", "start", role=title_role, weight=600, size=_FONT_TITLE)
        )

        for g_val, gx, gy in layout.gen_columns.get(gid, ()):
            g_lbl = column_label(data, g_val)
            out.append(svg_text(gx, gy, g_lbl, "tk", "start", role="faint", size=_FONT_META))
        out.append("</g>")
    return out


def _loop_arc_path(src: Box, dst: Box, lane_idx: int) -> tuple[str, float, float]:
    """Arc back-edge routed above or below intermediate cards inside reserved channel."""
    go_above = lane_idx % 2 == 0
    step = (lane_idx // 2) * 18.0
    if go_above:
        sy = src.y
        ty = dst.y
        arc_y = min(sy, ty) - 24.0 - step
        sx, tx = src.cx, dst.cx
        d = f"M{sx:.1f},{sy:.1f} C{sx:.1f},{arc_y:.1f} {tx:.1f},{arc_y:.1f} {tx:.1f},{ty:.1f}"
        return d, (sx + tx) / 2.0, arc_y + 10.0
    sy = src.bottom
    ty = dst.bottom
    arc_y = max(sy, ty) + 24.0 + step
    sx, tx = src.cx, dst.cx
    d = f"M{sx:.1f},{sy:.1f} C{sx:.1f},{arc_y:.1f} {tx:.1f},{arc_y:.1f} {tx:.1f},{ty:.1f}"
    return d, (sx + tx) / 2.0, arc_y - 6.0


def _facing_anchors(src: Box, dst: Box) -> tuple[float, float, float, float, bool]:
    """Return ``(sx, sy, tx, ty, horizontal)`` between facing edges of two boxes."""
    if src.right <= dst.x + 1.0:
        return src.right, src.cy, dst.x, dst.cy, True
    if dst.right <= src.x + 1.0:
        return src.x, src.cy, dst.right, dst.cy, True
    if src.bottom <= dst.y + 1.0:
        return src.cx, src.bottom, dst.cx, dst.y, False
    return src.cx, src.y, dst.cx, dst.bottom, False


def _regular_edge_path(src: Box, dst: Box) -> tuple[str, float, float]:
    """Connect two boxes cleanly along their facing sides."""
    sx, sy, tx, ty, horiz = _facing_anchors(src, dst)
    if horiz:
        mx = (sx + tx) / 2.0
        d = f"M{sx:.1f},{sy:.1f} C{mx:.1f},{sy:.1f} {mx:.1f},{ty:.1f} {tx:.1f},{ty:.1f}"
        return d, mx, (sy + ty) / 2.0 - 6.0
    my = (sy + ty) / 2.0
    d = f"M{sx:.1f},{sy:.1f} C{sx:.1f},{my:.1f} {tx:.1f},{my:.1f} {tx:.1f},{ty:.1f}"
    return d, (sx + tx) / 2.0, my - 4.0


def _seg_hits_box(sx: float, sy: float, tx: float, ty: float, box: Box, pad: float = 3.0) -> bool:
    """Quick Liang-Barsky clip test for a segment against an axis-aligned box."""
    x0, y0, x1, y1 = box.x - pad, box.y - pad, box.right + pad, box.bottom + pad
    dx, dy = tx - sx, ty - sy
    t0, t1 = 0.0, 1.0
    for p, q in ((-dx, sx - x0), (dx, x1 - sx), (-dy, sy - y0), (dy, y1 - sy)):
        if p == 0.0:
            if q < 0.0:
                return False
        else:
            r = q / p
            if p < 0.0:
                if r > t1:
                    return False
                if r > t0:
                    t0 = r
            else:
                if r < t0:
                    return False
                if r < t1:
                    t1 = r
    return t0 <= t1


def _box_contains_pt(box: Box, x: float, y: float) -> bool:
    return box.x <= x <= box.right and box.y <= y <= box.bottom


def _routed_edge_path(
    src: Box, dst: Box, group_boxes: Sequence[Box], total_w: float, total_h: float
) -> tuple[str, float, float]:
    """Route cross-group edges through an outer corridor when the direct chord crosses another group."""
    sx, sy, tx, ty, _ = _facing_anchors(src, dst)
    hit = [
        gb
        for gb in group_boxes
        if not _box_contains_pt(gb, src.cx, src.cy)
        and not _box_contains_pt(gb, dst.cx, dst.cy)
        and _seg_hits_box(sx, sy, tx, ty, gb)
    ]
    if not hit:
        return _regular_edge_path(src, dst)
    ux0 = min(b.x for b in hit)
    uy0 = min(b.y for b in hit)
    ux1 = max(b.right for b in hit)
    uy1 = max(b.bottom for b in hit)
    candidates: list[tuple[bool, float, str, float, float]] = []
    # Vertical corridors (left / right of obstacle union)
    for cx in (ux0 - 14.0, ux1 + 14.0):
        inside = 8.0 <= cx <= max(8.0, total_w - 8.0)
        sx_a = src.x if cx < src.cx else src.right
        tx_a = dst.x if cx < dst.cx else dst.right
        cost = abs(cx - sx_a) + abs(ty - sy) + abs(tx_a - cx)
        d = f"M{sx_a:.1f},{src.cy:.1f} L{cx:.1f},{src.cy:.1f} L{cx:.1f},{dst.cy:.1f} L{tx_a:.1f},{dst.cy:.1f}"
        candidates.append((not inside, cost, d, cx, (src.cy + dst.cy) / 2.0 - 4.0))
    # Horizontal corridors (above / below obstacle union)
    for cy in (uy0 - 14.0, uy1 + 14.0):
        inside = 8.0 <= cy <= max(8.0, total_h - 8.0)
        sy_a = src.y if cy < src.cy else src.bottom
        ty_a = dst.y if cy < dst.cy else dst.bottom
        cost = abs(cy - sy_a) + abs(tx - sx) + abs(ty_a - cy)
        d = f"M{src.cx:.1f},{sy_a:.1f} L{src.cx:.1f},{cy:.1f} L{dst.cx:.1f},{cy:.1f} L{dst.cx:.1f},{ty_a:.1f}"
        candidates.append((not inside, cost, d, (src.cx + dst.cx) / 2.0, cy - 4.0))
    candidates.sort(key=lambda item: (item[0], item[1]))
    _, _, best_d, lx, ly = candidates[0]
    return best_d, lx, ly


def _draw_edges(layout: GraphLayout, lane_tones: Mapping[str, str], uid: int) -> tuple[list[str], set[str]]:
    out: list[str] = []
    drawn_kinds: set[str] = set()
    loop_seq = 0
    group_boxes = list(layout.groups.values())

    for idx, edge in enumerate(layout.edges):
        src_id = str(edge["from"])
        dst_id = str(edge["to"])
        kind = str(edge.get("kind") or "flow")
        src_box = layout.nodes.get(src_id) or layout.groups.get(src_id)
        dst_box = layout.nodes.get(dst_id) or layout.groups.get(dst_id)
        if src_box is None or dst_box is None:
            continue

        drawn_kinds.add(kind)
        role, dash, sw, op, marker_key = _EDGE_STYLE.get(kind, _EDGE_STYLE["flow"])
        if kind == "parent" and dst_id in layout.node_meta:
            dst_state = str(layout.node_meta[dst_id].get("state") or "done")
            role = (
                "bad"
                if dst_state == "failed"
                else ("running" if dst_state == "running" else _node_lane_tone(layout.node_meta[dst_id], lane_tones))
            )

        is_loop = idx in layout.loop_edge_indices
        if is_loop:
            d, lx, ly = _loop_arc_path(src_box, dst_box, loop_seq)
            loop_seq += 1
        else:
            d, lx, ly = _routed_edge_path(src_box, dst_box, group_boxes, layout.total_w, layout.total_h)

        cls = "ref edge" if dash else "ln edge"
        extra = (
            f' data-from="{esc(src_id)}" data-to="{esc(dst_id)}"'
            f' data-edge-kind="{esc(kind)}" marker-end="url(#gr-{marker_key}-{uid})"'
        )
        out.append(svg_path(d, cls, role=role, sw=sw, op=op, dash=dash, extra=extra))

        lbl = str(edge.get("label") or "").strip()
        if lbl:
            clamped_x = min(max(lx, 24.0), max(24.0, layout.total_w - 24.0))
            clamped_y = min(max(ly, 16.0), max(16.0, layout.total_h - 12.0))
            out.append(
                svg_text(
                    clamped_x,
                    clamped_y,
                    fit_text(lbl, 110.0, font_px=_FONT_META),
                    "mini",
                    "middle",
                    role=text_role(role),
                    size=_FONT_META,
                )
            )
    return out, drawn_kinds


def _node_border(node: Mapping[str, Any], lane_tone: str, *, is_best: bool) -> tuple[str, float, str]:
    """Return ``(stroke_role, stroke_width, dash_attr)`` encoding state, outcome, and best status."""
    state = str(node.get("state") or "done")
    outcome = str(node.get("outcome") or "")
    if is_best:
        return "primary", 2.4, ""
    if state == "failed":
        return "bad", 1.7, ""
    if state == "running":
        return "running", 1.8, ' stroke-dasharray="5 3"'
    if state == "pending":
        return "faint", 1.2, ' stroke-dasharray="4 3"'
    if outcome == "accepted":
        return "good", 1.8, ""
    if outcome == "rejected":
        return "dim", 1.2, ' stroke-dasharray="3 2"'
    return (lane_tone if lane_tone != "dim" else "line-2"), 1.3, ""


def _draw_summary_node(nid: str, node: Mapping[str, Any], box: Box) -> list[str]:
    is_collapsed = bool(node.get("collapse_group") or isinstance(node.get("counts"), Mapping))
    if not is_collapsed:
        name = str(node.get("name") or node.get("label") or nid)
        state = str(node.get("state") or "done")
        summary = str(node.get("summary") or STATUS_TEXT_ZH.get(state, "完成")).strip()
        aria = f"{name}：{summary}" if summary else name
        clickable = node.get("clickable") is True
        action_attrs = f' data-inspect-node="{esc(nid)}" tabindex="0" role="button"' if clickable else ""
        cursor = "pointer" if clickable else "default"
        return [
            f'<g class="graph-node summary-node" data-node-id="{esc(nid)}"'
            f'{action_attrs} aria-label="{esc(aria)}"'
            f' transform="translate({box.x:.1f},{box.y:.1f})" style="cursor:{cursor}">',
            f"<title>{esc(aria)}</title>",
            svg_rect(0.0, 0.0, box.w, box.h, role="surface", rx=12.0, cls="card", stroke="primary", sw=1.5),
            svg_text(
                14.0,
                25.0,
                fit_text(name, box.w - 28.0, font_px=_FONT_TITLE),
                "cname",
                "start",
                role="ink",
                weight=600,
                size=_FONT_TITLE,
            ),
            svg_text(
                14.0,
                48.0,
                fit_text(summary, box.w - 28.0, font_px=_FONT_META),
                "cmeta",
                "start",
                role="dim",
                size=_FONT_META,
            ),
            "</g>",
        ]

    gid = str(node.get("collapse_group") or node.get("group") or nid)
    name = str(node.get("name") or gid)
    counts = node.get("counts") if isinstance(node.get("counts"), Mapping) else {}
    done = int(counts.get("done") or 0)
    running = int(counts.get("running") or 0)
    failed = int(counts.get("failed") or 0)
    count_line = f"完成 {done} · 进行 {running} · 失败 {failed}"
    total = int(node.get("total_nodes") or (done + running + failed + int(counts.get("pending") or 0)))
    aria = f"{name}（已折叠，共 {total} 项）：{count_line}"

    return [
        f'<g class="graph-node summary-node" data-toggle-group="{esc(gid)}" data-group-id="{esc(gid)}"'
        f' data-node-id="{esc(nid)}" tabindex="0" role="button" aria-label="{esc(aria)}"'
        f' transform="translate({box.x:.1f},{box.y:.1f})" style="cursor:pointer">',
        f"<title>{esc(aria)}</title>",
        svg_rect(
            0.0,
            0.0,
            box.w,
            box.h,
            role="surface",
            rx=12.0,
            cls="card",
            stroke="dim",
            sw=1.4,
            extra=' stroke-dasharray="5 3"',
        ),
        svg_text(
            14.0,
            25.0,
            fit_text(f"▸ {name}", box.w - 28.0, font_px=_FONT_TITLE),
            "cname",
            "start",
            role="ink",
            weight=600,
            size=_FONT_TITLE,
        ),
        svg_text(
            14.0,
            48.0,
            fit_text(count_line, box.w - 28.0, font_px=_FONT_META),
            "cmeta",
            "start",
            role="dim",
            size=_FONT_META,
        ),
        "</g>",
    ]


def _draw_node_badge(kind: str, state: str, quality: Any, stroke_role: str, *, is_best: bool, cy: float) -> list[str]:
    cx = 16.0
    if kind == "gate":
        d = f"M{cx:.1f},{cy - 6.0:.1f} L{cx + 6.0:.1f},{cy:.1f} L{cx:.1f},{cy + 6.0:.1f} L{cx - 6.0:.1f},{cy:.1f} Z"
        return [svg_path(d, "ln", role=stroke_role, sw=1.6, fill="surface")]
    r = 6.2 if is_best else 4.6
    out = [svg_circle(cx, cy, r, "ring2", stroke=stroke_role, sw=2.0 if is_best else 1.6)]
    if state == "done":
        q_val = float(quality) if isinstance(quality, (int, float)) and not isinstance(quality, bool) else 0.55
        out.append(svg_circle(cx, cy, r * 0.48, "dot", role=stroke_role, op=round(0.35 + 0.65 * q_val, 2)))
    elif state == "failed":
        out.append(svg_circle(cx, cy, r * 0.42, "dot", role="bad", op=0.8))
    elif state == "running":
        out.append(svg_circle(cx, cy, r * 0.42, "dot", role="running", op=0.85))
    return out


def _draw_regular_node(
    nid: str, node: Mapping[str, Any], box: Box, lane_tone: str, *, is_best: bool, is_focus: bool
) -> list[str]:
    kind = str(node.get("kind") or "candidate")
    state = str(node.get("state") or "done")
    outcome = str(node.get("outcome") or "")
    stroke_role, sw, dash = _node_border(node, lane_tone, is_best=is_best)
    state_role = STATUS_ROLE.get(state, "dim")
    title_base = str(node.get("name") or node.get("label") or nid)
    title = f"★ {title_base}" if is_best else title_base
    summary = str(node.get("summary") or "").strip()
    state_zh = STATUS_TEXT_ZH.get(state, state)
    sub_text = f"{state_zh} · {summary}" if (kind == "step" and summary) else (summary or state_zh)

    default_ref: dict[str, Any] = {"name": nid} if kind in ("step", "gate", "start", "end") else {"meta": {"cand": nid}}
    ref = dict(node["ref"]) if isinstance(node.get("ref"), Mapping) else default_ref
    ref_json = esc(json.dumps(ref, ensure_ascii=False))
    aria = " · ".join(part for part in (title_base, state_zh, summary) if part)
    clickable = node.get("clickable") is not False
    focus_attrs = f' data-ref="{ref_json}" tabindex="0" role="button"' if clickable else ""
    best_attr = ' data-best="1"' if is_best else ""
    focus_attr = ' data-focus="1"' if is_focus else ""
    outcome_attr = f' data-node-outcome="{esc(outcome)}"' if outcome else ""
    cursor = "pointer" if clickable else "default"

    rx = box.h / 2.0 if kind in ("start", "end") else (6.0 if kind == "gate" else 10.0)
    compact = box.h <= 42.0
    out = [
        f'<g class="graph-node lineage-node" data-node-id="{esc(nid)}" data-inspect-node="{esc(nid)}"'
        f' data-node-state="{esc(state)}" data-node-kind="{esc(kind)}"'
        f"{outcome_attr}{best_attr}{focus_attr}{focus_attrs}"
        f' transform="translate({box.x:.1f},{box.y:.1f})"'
        f' style="--node-stroke:{token_color(stroke_role)};--node-sw:{sw};cursor:{cursor}"'
        f' aria-label="{esc(aria)}">',
        f"<title>{esc(aria)}</title>",
    ]
    if is_best:
        out.append(svg_rect(-4.0, -4.0, box.w + 8.0, box.h + 8.0, role="primary", op=0.14, rx=rx + 3.0))
    elif state == "running":
        out.append(svg_rect(-3.0, -3.0, box.w + 6.0, box.h + 6.0, role="running", op=0.12, rx=rx + 2.0))

    out.append(svg_rect(0.0, 0.0, box.w, box.h, cls="card", rx=rx, extra=dash))
    if kind == "step":
        out.append(svg_path(f"M2.0,12.0 V{box.h - 12.0:.1f}", "ln", role=state_role, sw=3.0))

    badge_y = box.h / 2.0 if compact else 22.0
    out.extend(_draw_node_badge(kind, state, node.get("quality"), stroke_role, is_best=is_best, cy=badge_y))

    text_x = 28.0
    max_text_w = max(44.0, box.w - text_x - 10.0)
    if compact:
        out.append(
            svg_text(
                text_x,
                box.h / 2.0 + 4.0,
                fit_text(title, max_text_w, font_px=_FONT_META),
                "cmeta",
                "start",
                role="ink",
                weight=700 if is_best else 500,
                size=_FONT_META,
            )
        )
    else:
        title_y = 26.0 if box.h >= 56.0 else box.h / 2.0 + 4.0
        out.append(
            svg_text(
                text_x,
                title_y,
                fit_text(title, max_text_w, font_px=_FONT_TITLE),
                "cname",
                "start",
                role="ink",
                weight=700 if is_best else 600,
                size=_FONT_TITLE,
            )
        )
        if box.h >= 56.0:
            sub_role = "bad" if state == "failed" else ("running" if state == "running" else "dim")
            out.append(
                svg_text(
                    text_x,
                    box.h - 15.0,
                    fit_text(sub_text, max_text_w, font_px=_FONT_META),
                    "smeta",
                    "start",
                    role=sub_role,
                    size=_FONT_META,
                )
            )
    out.append("</g>")
    return out


def _build_legend(layout: GraphLayout, drawn_kinds: set[str]) -> str:
    items: list[tuple[str, str, str, str | None]] = []
    states = {str(n.get("state") or "done") for n in layout.node_meta.values() if n.get("kind") != "summary"}
    for st, role in (("done", "good"), ("running", "running"), ("failed", "bad"), ("pending", "faint")):
        if st in states:
            items.append(("dot", role, STATUS_TEXT_ZH[st], None))
    if layout.best_id and layout.best_id in layout.nodes:
        items.append(("dot", "primary", "当前最优 ★", None))
    if any(n.get("outcome") == "accepted" for n in layout.node_meta.values()):
        items.append(("ring", "good", "被采纳", None))
    if any(n.get("outcome") == "rejected" for n in layout.node_meta.values()):
        items.append(("ring", "dim", "被淘汰", None))
    if layout.collapsed_groups:
        items.append(("square", "dim", "已折叠分组", None))
    for ek in ("flow", "parent", "ref", "spawn", "merge", "loop", "on_error"):
        if ek in drawn_kinds:
            swatch, role, label = _EDGE_LEGEND_ZH[ek]
            items.append((swatch, role, label, None))
    return render_legend(items)


def render_graph(data: Mapping[str, Any], width: int = 920, height: int | None = None) -> tuple[str, str]:
    """Render a composable ``graph`` panel into ``(svg_markup, legend_html)``."""
    raw_groups = data.get("groups") or ()
    raw_nodes = data.get("nodes") or ()
    if not raw_groups and not raw_nodes:
        return '<div class="empty">暂无图节点</div>', ""

    collapsed_data = collapse_groups(data)
    layout = layout_graph(collapsed_data, width=width)
    if not layout.groups and not layout.nodes:
        return '<div class="empty">暂无图节点</div>', ""

    w = math.ceil(layout.total_w)
    h = max(math.ceil(layout.total_h), int(height) if height is not None else 0)
    uid = next_uid()
    lane_tones = _lane_tones(layout)

    parts: list[str] = [
        svg_open(w, h, cls="graph-canvas", name=str(data.get("title") or "组合画布")),
        _arrow_defs(uid),
    ]
    parts.extend(_draw_groups(layout, lane_tones, collapsed_data))
    edge_parts, drawn_kinds = _draw_edges(layout, lane_tones, uid)
    parts.extend(edge_parts)

    for nid, box in layout.nodes.items():
        node = layout.node_meta[nid]
        if node.get("kind") == "summary":
            parts.extend(_draw_summary_node(nid, node, box))
        else:
            parts.extend(
                _draw_regular_node(
                    nid,
                    node,
                    box,
                    _node_lane_tone(node, lane_tones),
                    is_best=(nid == layout.best_id),
                    is_focus=(nid == layout.focus_id),
                )
            )
    parts.append("</svg>")
    return "".join(parts), _build_legend(layout, drawn_kinds)


__all__ = ["render_graph"]
