"""A lineage drawn as a tree of circles or as cards, and the lanes its trees run in."""


from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from grove.plot.charts._card import column_label, render_legend
from grove.plot.charts._frame import CollisionMap
from grove.plot.charts._lineage_cards import CARD_NODE_CAP, node_text, render_lineage_cards
from grove.plot.charts._status import STATUS_TEXT_ZH
from grove.plot.charts._svg import LANE_PALETTE, esc, svg_circle, svg_line, svg_open, svg_path, svg_text


@dataclass(frozen=True)
class _TreeGeometry:
    """Where the generations run as columns and the rows as y, and the frame's inner band."""

    max_gen: int
    xs: float
    x0: float
    top: float
    bottom: float


@dataclass(frozen=True)
class _LineageDrawing:
    """What every helper of the lineage's circles canvas hands on: the elements under construction, the
    collision map, the nodes, their lanes, and the node the method marks best."""

    parts: list[str]
    cmap: CollisionMap
    nodes: list[dict[str, Any]]
    by_id: dict[str, dict[str, Any]]
    data: Mapping[str, Any]
    raw_lanes: list[dict[str, Any]]
    lane_tone: dict[str, str]
    best_id: str | None
    w: int
    h: int


def _is_lane_root(node: Mapping[str, Any], by_id: Mapping[str, dict[str, Any]]) -> bool:
    """Whether a node starts one of its lane's trees: it has no parent, or its parent is in another lane."""
    if not node.get("parent"):
        return True
    parent_lane = by_id.get(str(node.get("parent") or ""), {}).get("lane")
    return parent_lane != node.get("lane")


def _circle_edges(nodes: Sequence[Mapping[str, Any]], by_id: Mapping[str, dict[str, Any]], out: list[str]) -> None:
    """The line from each node to its parent, in the colour of what the node is: failed, running, else its lane."""
    for n in nodes:
        parent = by_id.get(str(n.get("parent") or ""))
        if parent is None:
            continue
        mx = (float(parent["_x"]) + float(n["_x"])) / 2.0
        edge_role = str(n["_tone"])
        if n.get("state") == "failed":
            edge_role = "bad"
        elif n.get("state") == "running":
            edge_role = "running"
        d = (
            f"M{parent['_x']:.1f},{parent['_y']:.1f} C{mx:.1f},{parent['_y']:.1f}"
            f" {mx:.1f},{n['_y']:.1f} {n['_x']:.1f},{n['_y']:.1f}"
        )
        out.append(
            svg_path(
                d,
                "ln edge",
                role=edge_role,
                sw=1.6,
                op=0.58,
                extra=f' data-from="{esc(str(parent["id"]))}" data-to="{esc(str(n["id"]))}"',
            )
        )


def _circle_node_group(
    node: Mapping[str, Any], label: tuple[float, float, str, str, str], *, is_best: bool, is_root: bool
) -> list[str]:
    """One node of the circles canvas, in its own coordinates: halos, ring, dot and label.

    ``label`` is where its label was placed: offset from the node, text anchor, text and colour role.
    """
    nid, state = str(node["id"]), str(node.get("state") or "done")
    r = float(node["_r"])
    stroke_role = str(node["_tone"])
    if state == "failed":
        stroke_role = "bad"
    elif state == "pending":
        stroke_role = "faint"
    elif is_best:
        stroke_role = "primary"
    elif state == "running":
        stroke_role = "running"
    # A node marked ``clickable: false`` has no task to inspect (the start node of a tree): no ref, no hand,
    # no place in the Tab order
    clickable = node.get("clickable") is not False
    ref = node.get("ref") if isinstance(node.get("ref"), Mapping) else {"meta": {"cand": nid}}
    ref_attr = f' data-ref="{esc(json.dumps(dict(ref), ensure_ascii=False))}"' if clickable else ""
    focus_attr = ' tabindex="0" role="button"' if clickable else ""
    dx, dy, anchor, text, text_role_ = label
    said = " · ".join(part for part in (text, STATUS_TEXT_ZH.get(state, state)) if part)
    cursor = "pointer" if clickable else "default"
    out = [
        f'<g class="lineage-node" data-node-id="{esc(nid)}" data-node-state="{esc(state)}"'
        f'{ref_attr}{focus_attr} transform="translate({float(node["_x"]):.1f},{float(node["_y"]):.1f})"'
        f' aria-label="{esc(said)}" style="cursor:{cursor}">'
    ]
    # Best outer halo (diameter >= 37 > 14, not classified as small marker)
    if is_best:
        out.append(svg_circle(0.0, 0.0, r + 7.5, "dot", role="primary", op=0.20))
    elif state == "running":
        out.append(svg_circle(0.0, 0.0, r + 5.5, "dot", role="running", op=0.14))
    if is_root:
        out.append(svg_circle(0.0, 0.0, r + 4.2, "ring2", stroke="dim", sw=1.1, op=0.75))
    dash_attr = ' stroke-dasharray="3 3"' if state in ("running", "pending") else ""
    out.append(
        svg_circle(
            0.0, 0.0, r, "ring2", stroke=stroke_role, sw=2.8 if (is_best or is_root) else 2.1,
            extra=f' data-main-ring="1"{dash_attr}',
        )
    )
    if state == "done":
        raw_q = node.get("quality")
        q_val = float(raw_q) if (isinstance(raw_q, (int, float)) and not isinstance(raw_q, bool)) else 0.45
        out.append(svg_circle(0.0, 0.0, r * 0.46, "dot", role=stroke_role, op=round(0.35 + 0.65 * q_val, 2)))
    elif state == "failed":
        out.append(svg_circle(0.0, 0.0, r * 0.38, "dot", role="bad", op=0.7))
    out.append(svg_text(dx, dy, text, "mini", anchor, role=text_role_, weight=700 if is_best else 500))
    out.append("</g>")
    return out


def _lanes_with_tones(
    nodes: list[dict[str, Any]], data: Mapping[str, Any]
) -> tuple[list[dict[str, Any]], dict[str, str]]:
    """The lanes of the drawing, with any lane a node names but the panel did not declare appended to the end.

    Each lane's tone: the role it names, else its turn in the lane palette.
    """
    raw_lanes = [dict(lane) for lane in (data.get("lanes") or ())]
    seen_lane_ids = {str(lane["id"]) for lane in raw_lanes if lane.get("id") is not None}
    for n in nodes:
        lid = str(n.get("lane") or "default")
        n["lane"] = lid
        if lid not in seen_lane_ids:
            seen_lane_ids.add(lid)
            raw_lanes.append({"id": lid, "label": lid})

    lane_tone = {
        str(lane["id"]): str(lane.get("role") or LANE_PALETTE[idx % len(LANE_PALETTE)])
        for idx, lane in enumerate(raw_lanes)
    }
    return raw_lanes, lane_tone


def _children_by_parent(
    nodes: list[dict[str, Any]], by_id: dict[str, dict[str, Any]]
) -> dict[str, list[dict[str, Any]]]:
    """Each parent's children in the order they were made."""
    kids: dict[str, list[dict[str, Any]]] = {}
    for n in nodes:
        pid = n.get("parent")
        if isinstance(pid, str) and pid in by_id:
            kids.setdefault(pid, []).append(n)
    for group in kids.values():
        group.sort(key=lambda item: float(item.get("order") or 0))
    return kids


def _place_subtree(
    node: dict[str, Any], lane_id: str, kids: dict[str, list[dict[str, Any]]], slots: list[float]
) -> None:
    """Give a subtree its rows: children first, the node midway between its first and last child's row.

    A leaf takes the next free row. ``slots`` is the one-cell counter of the rows handed out so far.
    """
    same_lane_children = [c for c in kids.get(str(node["id"]), ()) if c.get("lane") == lane_id]
    if not same_lane_children:
        node["_ly"] = slots[0]
        slots[0] += 1.0
        return
    for child in same_lane_children:
        _place_subtree(child, lane_id, kids, slots)
    node["_ly"] = (same_lane_children[0]["_ly"] + same_lane_children[-1]["_ly"]) / 2.0


def _assign_slot_rows(
    nodes: list[dict[str, Any]],
    raw_lanes: list[dict[str, Any]],
    kids: dict[str, list[dict[str, Any]]],
    by_id: dict[str, dict[str, Any]],
) -> tuple[float, float]:
    """Give every node a row: each lane's trees laid out in turn, then any node its trees left unplaced.

    The rows handed out and the gap between lanes come back, for the mapping from rows to y.
    """
    lane_gap = 0.9
    slots_box = [0.0]
    for lane in raw_lanes:
        lid = str(lane["id"])
        roots_in_lane = [
            n
            for n in nodes
            if n.get("lane") == lid and by_id.get(str(n.get("parent") or ""), {}).get("lane") != lid
        ]
        for root_node in roots_in_lane:
            _place_subtree(root_node, lid, kids, slots_box)
        if roots_in_lane:
            slots_box[0] += lane_gap

    for n in sorted((q for q in nodes if "_ly" not in q), key=lambda q: -int(q.get("gen") or 0)):
        placed_kids = [c for c in kids.get(str(n["id"]), ()) if "_ly" in c]
        if placed_kids:
            n["_ly"] = sum(c["_ly"] for c in placed_kids) / len(placed_kids)
        else:
            n["_ly"] = slots_box[0]
            slots_box[0] += 1.0
    return slots_box[0], lane_gap


def _circle_geometry(drw: _LineageDrawing, *, slots: float, lane_gap: float) -> _TreeGeometry:
    """Place each node on its generation's column and its row's y, and size its circle by quality.

    The columns and the frame's inner band come back for the generation guides.
    """
    nodes, w, h, best_id, lane_tone = drw.nodes, drw.w, drw.h, drw.best_id, drw.lane_tone
    top, bottom = 44.0, float(h - 42)
    denom_slots = max(1.0, slots - lane_gap - 1.0)
    max_gen = max(int(n.get("gen") or 0) for n in nodes)
    span_w = w - 136.0
    # Cap per-generation spacing so shallow trees (e.g. G0 -> G1) keep balanced proportions, then center them
    xs = min(240.0, span_w / max(1, max_gen)) if max_gen > 0 else 0.0
    x0 = 68.0 + max(0.0, (span_w - max_gen * xs) / 2.0)

    # Strictly monotonic radius scaling with quality (0..1), and `best` ALWAYS strictly largest!
    for n in nodes:
        nid = str(n["id"])
        gen = int(n.get("gen") or 0)
        n["_x"] = (w / 2.0) if max_gen == 0 else (x0 + gen * xs)
        n["_y"] = (
            ((top + bottom) / 2.0)
            if slots - lane_gap <= 1.0
            else (top + float(n["_ly"]) / denom_slots * (bottom - top))
        )
        raw_q = n.get("quality")
        if nid == best_id:
            n["_r"] = 11.8  # Strictly larger than maximum non-best radius (9.0)
        elif isinstance(raw_q, (int, float)) and not isinstance(raw_q, bool):
            q_clamped = min(1.0, max(0.0, float(raw_q)))
            n["_r"] = 4.2 + q_clamped * 4.8  # Monotonic in [4.2, 9.0]
        else:
            n["_r"] = 5.0
        n["_tone"] = lane_tone.get(str(n["lane"]), "dim")
    return _TreeGeometry(max_gen=max_gen, xs=xs, x0=x0, top=top, bottom=bottom)


def _draw_generation_guides(drw: _LineageDrawing, *, geo: _TreeGeometry) -> None:
    """A faint guide per generation, its name at the foot of the frame."""
    cmap, parts, data, w = drw.cmap, drw.parts, drw.data, drw.w
    for g in range(geo.max_gen + 1):
        gx = (w / 2.0) if geo.max_gen == 0 else (geo.x0 + g * geo.xs)
        parts.append(svg_line(gx, geo.top - 22.0, gx, geo.bottom + 10.0, "gl"))
        g_lbl = column_label(data, g)
        cmap.add_reserved_box(*cmap.text_box(gx, geo.bottom + 26.0, g_lbl), as_label=True)
        parts.append(svg_text(gx, geo.bottom + 26.0, g_lbl, "mini"))


def _register_node_halos(drw: _LineageDrawing) -> None:
    """Register all node circle halos before any node label is placed."""
    for n in drw.nodes:
        outer_r = float(n["_r"]) + (4.5 if _is_lane_root(n, drw.by_id) else 1.5)
        drw.cmap.add_marker_circle(float(n["_x"]), float(n["_y"]), outer_r, pad=3.5)


def _draw_inspiration_curves(drw: _LineageDrawing) -> bool:
    """The dashed curve from each inspirer to the node it inspired, all of them when no node is focused.

    Whether any was drawn comes back, for the legend.
    """
    out, nodes, by_id, data = drw.parts, drw.nodes, drw.by_id, drw.data
    focus = data.get("focus")
    focus_id = str(focus) if focus is not None else None
    has_insp = False
    insp_nodes = [
        n
        for n in nodes
        if n.get("insp") and (focus_id is None or str(n["id"]) == focus_id)
    ]
    for n in insp_nodes:
        for src_id in (n.get("insp") or ()):
            src = by_id.get(str(src_id))
            if src is not None:
                has_insp = True
                mx = (float(src["_x"]) + float(n["_x"])) / 2.0 + 18.0
                my = (float(src["_y"]) + float(n["_y"])) / 2.0 - 24.0
                d = f"M{src['_x']:.1f},{src['_y']:.1f} Q{mx:.1f},{my:.1f} {n['_x']:.1f},{n['_y']:.1f}"
                out.append(svg_path(d, "ref", role="dim", dash="3 5", sw=1.2, op=0.75))
    return has_insp


def _node_label_text(n: Mapping[str, Any], nid: str, best_id: str | None) -> str:
    """A node's label: its name, the star when it is the best, and its first badges in brackets."""
    badges = [str(b) for b in (n.get("badges") or ())]
    base_name = str(n.get("label") or nid)
    prefix = "★ " if nid == best_id else ""
    badge_suffix = ""
    if "user" in badges:
        badge_suffix += " [人工]"
    elif badges:
        badge_suffix += f" [{','.join(badges[:2])}]"
    return f"{prefix}{base_name}{badge_suffix}"


def _label_role(nid: str, state: str, best_id: str | None) -> str:
    """The ink a node's label is written in: the accent for the best, the state's colour for the rest."""
    if nid == best_id:
        return "primary"
    if state == "failed":
        return "bad"
    if state == "running":
        return "running"
    return "dim"


def _place_node_labels(drw: _LineageDrawing) -> tuple[dict[str, tuple[float, float, str, str, str]], set[str]]:
    """Find where each node's label sits (best node first, for highest label priority) without covering anything.

    The placement of each node's label and every badge seen come back.
    """
    cmap, nodes, by_id, best_id = drw.cmap, drw.nodes, drw.by_id, drw.best_id
    all_badges: set[str] = set()
    label_order = sorted(nodes, key=lambda item: (0 if str(item["id"]) == best_id else 1, int(item.get("gen") or 0)))
    placed_labels: dict[str, tuple[float, float, str, str, str]] = {}

    for n in label_order:
        nid = str(n["id"])
        state = str(n.get("state") or "done")
        all_badges.update(str(b) for b in (n.get("badges") or ()))
        full_lbl = _node_label_text(n, nid, best_id)

        clear_r = float(n["_r"]) + (5.0 if _is_lane_root(n, by_id) else 1.5)
        tx, ty, anc = cmap.place_point_label(float(n["_x"]), float(n["_y"]), full_lbl, radius=clear_r)
        placed_labels[nid] = (tx - float(n["_x"]), ty - float(n["_y"]), anc, full_lbl, _label_role(nid, state, best_id))
    return placed_labels, all_badges


def _lineage_legend(drw: _LineageDrawing, *, has_insp: bool, all_badges: set[str]) -> str:
    """One entry per lane, then what the drawing marks out: the best, the running, the failed, and the rest."""
    nodes, by_id, best_id = drw.nodes, drw.by_id, drw.best_id
    lg_items: list[tuple[str, str, str, str | None]] = [
        ("dot", drw.lane_tone[str(lane["id"])], str(lane.get("label") or lane["id"]), None)
        for lane in drw.raw_lanes
    ]
    if best_id and best_id in by_id:
        lg_items.append(("dot", "primary", "当前最优 ★", None))
    if any(n.get("state") == "running" for n in nodes):
        lg_items.append(("ring", "running", "进行中", None))
    if any(n.get("state") == "unfinished" for n in nodes):
        lg_items.append(("ring", "dim", "未完成", None))
    if any(n.get("state") == "failed" for n in nodes):
        lg_items.append(("dot", "bad", "失败", None))
    if has_insp:
        lg_items.append(("dash", "dim", "跨分支参考", None))
    if "user" in all_badges:
        lg_items.append(("dot", "amber", "人工插入", None))
    if any(n.get("quality") is not None for n in nodes):
        lg_items.append(("size", "dim", "圆越大越优", None))
    return render_legend(lg_items)


def render_lineage(data: Mapping[str, Any], width: int = 860, height: int = 430) -> tuple[str, str]:
    nodes = [dict(n) for n in (data.get("nodes") or ())]
    if not nodes:
        return '<div class="empty">暂无候选节点</div>', ""

    for idx, n in enumerate(nodes):
        if n.get("order") is None:
            n["order"] = idx
        if n.get("gen") is None:
            n["gen"] = 0

    by_id = {str(n["id"]): n for n in nodes}
    raw_lanes, lane_tone = _lanes_with_tones(nodes, data)
    kids = _children_by_parent(nodes, by_id)

    if len(nodes) <= CARD_NODE_CAP and any(node_text(n, "name") or node_text(n, "summary") for n in nodes):
        return render_lineage_cards(nodes, by_id, raw_lanes, kids, lane_tone, data)

    slots, lane_gap = _assign_slot_rows(nodes, raw_lanes, kids, by_id)

    w = max(640, int(width))
    h = max(280, int(height))
    best_id = str(data.get("best")) if data.get("best") is not None else None

    cmap = CollisionMap(w, h)
    out: list[str] = [svg_open(w, h, name="候选谱系")]
    drw = _LineageDrawing(
        parts=out, cmap=cmap, nodes=nodes, by_id=by_id, data=data, raw_lanes=raw_lanes,
        lane_tone=lane_tone, best_id=best_id, w=w, h=h,
    )

    geo = _circle_geometry(drw, slots=slots, lane_gap=lane_gap)
    _draw_generation_guides(drw, geo=geo)
    _register_node_halos(drw)

    has_insp = _draw_inspiration_curves(drw)

    _circle_edges(nodes, by_id, out)

    # Nodes (current state only — zero ghost nodes, zero replay cursor)
    placed_labels, all_badges = _place_node_labels(drw)
    for n in nodes:
        out.extend(
            _circle_node_group(
                n, placed_labels[str(n["id"])], is_best=str(n["id"]) == best_id, is_root=_is_lane_root(n, by_id)
            )
        )

    out.append("</svg>")

    return "".join(out), _lineage_legend(drw, has_insp=has_insp, all_badges=all_badges)


__all__ = [
    "_circle_edges",
    "_circle_node_group",
    "_is_lane_root",
    "render_lineage",
]
