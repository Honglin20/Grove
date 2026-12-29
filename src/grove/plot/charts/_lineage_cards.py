"""A lineage drawn as cards: each node's name, summary and badges, and the row and column it sits in."""

from __future__ import annotations

import json
from collections.abc import Mapping
from typing import Any, Final, NamedTuple

from grove.plot.charts._card import column_label, render_legend
from grove.plot.charts._numbers import text_px_width
from grove.plot.charts._svg import esc, svg_circle, svg_open, svg_path, svg_rect, svg_text, text_role
from grove.plot.charts._text import fit_text, wrap_text
from grove.plot.tokens import token_color

# The smallest text of a drawing: meta lines of lineage cards. 11 units, 12 px on the page
_META_PX: Final[float] = 11.0


# Card layout (docs/web/pages.md §5), used when a node carries a ``name`` or a ``summary``
# (docs/web/panel-contract.md §4).
# A card is as wide as two lines of a 40-character purpose need; a row is taller than the tallest card (a
# two-line name, a summary and badges are four lines), so two cards of one column never touch.
_CARD_W: float = 260.0
_CARD_COL_GAP: float = 48.0
_CARD_ROW: float = 100.0
_CARD_LINE: float = 18.0
_CARD_MARGIN: float = 16.0
_CARD_NAME_X: float = 30.0  # where a card's name starts, right of its dot
_CARD_DOT_X: float = 18.0
_CARD_TOP: float = 14.0

# Extra vertical room (in row units) reserved for direction cluster headers and inter-cluster dividers
_CLUSTER_HEAD_ROWS: Final[float] = 0.42
_CLUSTER_GAP_ROWS: Final[float] = 0.24

# Beyond this many nodes a card per node is no longer readable or cheap to draw; the circles stay.
CARD_NODE_CAP: int = 240


class _ClusterBand(NamedTuple):
    """Vertical span and column start of a direction cluster in a single-root clustered tree."""

    lane: dict[str, Any]
    first_row: float
    last_row: float
    min_gen: int
    count: int
    divider_row: float | None


def node_text(node: Mapping[str, Any], key: str) -> str:
    """The node's ``key`` as one line of text, or ``""`` when it is missing or not a string."""
    raw = node.get(key)
    if not isinstance(raw, str):
        return ""
    return " ".join(raw.split())


def _join_fitting(parts: list[str], max_px: float, *, font_px: float) -> str:
    """``a · b · c`` with as many whole parts as fit in ``max_px``; an ellipsis when some are left out."""
    out = ""
    for idx, part in enumerate(parts):
        candidate = part if not out else f"{out} · {part}"
        if text_px_width(candidate + (" · …" if idx < len(parts) - 1 else ""), font_px=font_px) <= max_px:
            out = candidate
        else:
            return f"{out} · …" if out else part
    return out


def _assign_rows(
    nodes: list[dict[str, Any]],
    by_id: dict[str, dict[str, Any]],
    raw_lanes: list[dict[str, Any]],
    kids: dict[str, list[dict[str, Any]]],
) -> dict[str, float]:
    """The row of every node in the card layout.

    Lane by lane, each tree is walked from its leaves: a leaf takes the next row, and a node sits in the middle
    of its children's rows. Two nodes of one generation are a row or more apart by construction, so cards in a
    column never touch. A node whose lane is not its children's is given a row after every tree.
    """
    rows: dict[str, float] = {}
    counter = 0.0

    def assign(node: dict[str, Any], lane_id: str) -> None:
        nonlocal counter
        nid = str(node["id"])
        children = [c for c in kids.get(nid, ()) if str(c.get("lane")) == lane_id]
        if not children:
            rows[nid] = counter
            counter += 1.0
            return
        for child in children:
            assign(child, lane_id)
        rows[nid] = (rows[str(children[0]["id"])] + rows[str(children[-1]["id"])]) / 2.0

    def lane_roots(lane_id: str) -> list[dict[str, Any]]:
        """The nodes of a lane whose parent is in another lane: where the lane's trees start."""
        nodes_of_lane = [n for n in nodes if n.get("lane") == lane_id]
        return [
            n for n in nodes_of_lane if by_id.get(str(n.get("parent") or ""), {}).get("lane") != lane_id
        ]

    for lane in raw_lanes:
        for root in lane_roots(str(lane["id"])):
            assign(root, str(lane["id"]))
    for node in sorted((q for q in nodes if str(q["id"]) not in rows), key=lambda q: -int(q.get("gen") or 0)):
        rows[str(node["id"])] = counter
        counter += 1.0

    # Center a single-origin tree root vertically across its cross-lane children instead of leaving it at the bottom.
    for node in nodes:
        nid = str(node["id"])
        if node.get("parent") is not None:
            continue
        same_lane_kids = [c for c in kids.get(nid, ()) if str(c.get("lane")) == str(node.get("lane"))]
        all_kids = [c for c in kids.get(nid, ()) if str(c["id"]) in rows]
        if not same_lane_kids and all_kids:
            g_col = int(node.get("gen") or 0)
            col_peers = [m for m in nodes if str(m["id"]) != nid and int(m.get("gen") or 0) == g_col]
            if not col_peers:
                child_rows = [rows[str(c["id"])] for c in all_kids]
                rows[nid] = (min(child_rows) + max(child_rows)) / 2.0

    if rows:
        min_row = min(rows.values())
        if min_row > 0.0:
            for key in list(rows.keys()):
                rows[key] -= min_row
    return rows


def _origin_lane_ids(nodes: list[dict[str, Any]], raw_lanes: list[dict[str, Any]]) -> tuple[set[str], bool]:
    """Identify pure single-origin root lanes (gen 0, no parent) and whether any non-origin lane has nodes."""
    origins: set[str] = set()
    has_non_origin = False
    for lane in raw_lanes:
        lid = str(lane["id"])
        ln_nodes = [n for n in nodes if str(n.get("lane")) == lid]
        if not ln_nodes:
            continue
        if all(n.get("parent") is None and int(n.get("gen") or 0) == 0 for n in ln_nodes):
            origins.add(lid)
        else:
            has_non_origin = True
    return origins, has_non_origin


def _place_lane_subtree(
    node: dict[str, Any],
    lane_id: str,
    kids: dict[str, list[dict[str, Any]]],
    rows: dict[str, float],
    counter: list[float],
) -> None:
    """Recursively assign bottom-up rows to ``node``'s subtree within ``lane_id``."""
    nid = str(node["id"])
    children = [c for c in kids.get(nid, ()) if str(c.get("lane")) == lane_id]
    if not children:
        rows[nid] = counter[0]
        counter[0] += 1.0
        return
    for child in children:
        _place_lane_subtree(child, lane_id, kids, rows, counter)
    rows[nid] = (rows[str(children[0]["id"])] + rows[str(children[-1]["id"])]) / 2.0


def _assign_clustered_rows(
    nodes: list[dict[str, Any]],
    by_id: dict[str, dict[str, Any]],
    raw_lanes: list[dict[str, Any]],
    kids: dict[str, list[dict[str, Any]]],
) -> tuple[dict[str, float], list[_ClusterBand]]:
    """Assign card rows with vertical breathing room and section bands for each non-root direction lane."""
    origin_ids, has_non_origin = _origin_lane_ids(nodes, raw_lanes)
    if not has_non_origin:
        return _assign_rows(nodes, by_id, raw_lanes, kids), []

    rows: dict[str, float] = {}
    clusters: list[_ClusterBand] = []
    counter = [0.0]

    for lane in raw_lanes:
        lid = str(lane["id"])
        if lid in origin_ids:
            continue
        roots = [
            n
            for n in nodes
            if str(n.get("lane")) == lid and by_id.get(str(n.get("parent") or ""), {}).get("lane") != lid
        ]
        if not roots:
            continue
        div_row: float | None = (counter[0] + _CLUSTER_GAP_ROWS * 0.45) if clusters else None
        if clusters:
            counter[0] += _CLUSTER_GAP_ROWS
        counter[0] += _CLUSTER_HEAD_ROWS
        for root in roots:
            _place_lane_subtree(root, lid, kids, rows, counter)
        placed = [n for n in nodes if str(n.get("lane")) == lid and str(n["id"]) in rows]
        if placed:
            lane_r = [rows[str(n["id"])] for n in placed]
            min_g = min(int(n.get("gen") or 0) for n in placed)
            clusters.append(_ClusterBand(lane, min(lane_r), max(lane_r), min_g, len(placed), div_row))

    unplaced_non_origin = (q for q in nodes if str(q["id"]) not in rows and str(q.get("lane")) not in origin_ids)
    for node in sorted(unplaced_non_origin, key=lambda q: -int(q.get("gen") or 0)):
        rows[str(node["id"])] = counter[0]
        counter[0] += 1.0

    for node in nodes:
        nid = str(node["id"])
        if nid not in rows:
            child_rows = [rows[str(c["id"])] for c in kids.get(nid, ()) if str(c["id"]) in rows]
            if child_rows:
                rows[nid] = (min(child_rows) + max(child_rows)) / 2.0
            else:
                rows[nid] = counter[0]
                counter[0] += 1.0

    return rows, clusters


class _CardContent(NamedTuple):
    """What one card says, and how many lines it takes."""

    tag: str  # the node's id
    name: str
    name_lines: list[str]
    tag_moved: bool  # the id left the name line to make room for a long name
    tag_last: bool  # ... and the last line when it would cost a badge there
    tag_w: float
    summary: str
    summary_lines: list[str]
    badges: list[str]
    badges_text: str
    is_best: bool
    lines: int

    @property
    def head(self) -> int:
        """Lines the name takes (one, where there is none)."""
        return len(self.name_lines) or 1

    @property
    def edge(self) -> float:
        """Where text at the card's right ends."""
        return _CARD_W - 12.0


def _name_lines_of(name: str, tag_w: float) -> tuple[list[str], bool]:
    """The name on one or two lines, and whether the id had to leave the first line to make room for it.

    The id ends the name line while the name fits beside it. A longer name wraps onto a second line and takes
    the whole width: what the step was for matters more than its id.
    """
    name_x, edge = _CARD_NAME_X, _CARD_W - 12.0
    moved = bool(name) and text_px_width(name, font_px=12.5) > edge - name_x - tag_w - 10.0
    lines = wrap_text(name, edge - name_x - (0.0 if moved else tag_w + 10.0), font_px=12.5) if name else []
    return lines, moved


def _card_content(node: Mapping[str, Any], best_id: str | None) -> _CardContent:
    """What a card says and how many lines it takes: a name (one or two lines), a summary (up to two), badges."""
    tag = str(node.get("label") or node["id"])
    name = node_text(node, "name")
    is_best = str(node["id"]) == best_id
    if is_best:
        name = f"★ {name or tag}"
    tag_w = text_px_width(tag, font_px=_META_PX)
    name_lines, tag_moved = _name_lines_of(name, tag_w)

    badges = [str(b) for b in (node.get("badges") or ()) if str(b).strip()]
    edge = _CARD_W - 12.0
    parts = [("人工" if b == "user" else b) for b in badges[:5]]
    with_id = _join_fitting(parts, edge - 12.0 - tag_w - 10.0, font_px=_META_PX)
    badges_text = _join_fitting(parts, edge - 12.0, font_px=_META_PX)
    # On the last line the id yields its place when it would cost a badge
    tag_last = tag_moved and with_id == badges_text
    summary = node_text(node, "summary")
    # What came of the step is the card's substance (发起人 2026-12-16): it has two lines before it is cut
    summary_lines = wrap_text(summary, _CARD_W - 24.0, font_px=11.5) if summary else []
    lines = (len(name_lines) or 1) + len(summary_lines) + (1 if (badges_text or tag_last) else 0)
    return _CardContent(
        tag, name, name_lines, tag_moved, tag_last, tag_w, summary, summary_lines, badges,
        with_id if tag_last else badges_text, is_best, lines,
    )


# A card's ring, by what came of the node: its colour role and its line width
_BEST_RING: tuple[str, float] = ("primary", 2.4)


_RING_BY_STATE: dict[str, tuple[str, float]] = {
    "failed": ("bad", 1.5),
    "running": ("running", 1.6),
    "pending": ("faint", 1.3),
    # Left running where the run is over: neither at work nor done
    "unfinished": ("dim", 1.3),
}


_RING_BY_OUTCOME: dict[str, tuple[str, float]] = {"accepted": ("good", 1.5), "rejected": ("dim", 1.2)}


def _card_ring(node: Mapping[str, Any], lane_tone: Mapping[str, str], *, is_best: bool) -> tuple[str, float]:
    """The colour and the width of a card's ring, by what came of the node.

    The best, then the state it is in, then what the method did with it (kept it, dropped it); a method that says
    nothing about outcomes leaves the lane's colour.
    """
    if is_best:
        return _BEST_RING
    ring = _RING_BY_STATE.get(str(node.get("state") or "done")) or _RING_BY_OUTCOME.get(str(node.get("outcome") or ""))
    return ring or (lane_tone.get(str(node.get("lane")), "dim"), 1.2)


def _card_height(lines: int) -> float:
    return lines * _CARD_LINE + _CARD_LINE


def _card_opening_tag(
    node: Mapping[str, Any], content: _CardContent, *, x: float, y: float, ring: tuple[str, float]
) -> str:
    """The opening tag of a card: what it says, as data for the page; then where it is and how it is outlined."""
    nid = str(node["id"])
    # A node marked ``clickable: false`` has no task to inspect (the start node of a tree): no ref, no hand,
    # no place in the Tab order
    clickable = node.get("clickable") is not False
    ref = dict(node.get("ref") or {"meta": {"cand": nid}})
    ref_attr = f' data-ref="{esc(json.dumps(ref, ensure_ascii=False))}"' if clickable else ""
    focus_attr = ' tabindex="0" role="button"' if clickable else ""
    best_attr = ' data-best="1"' if content.is_best else ""
    cursor = "pointer" if clickable else "default"
    return (
        f'<g class="lineage-node" data-node-id="{esc(nid)}" data-node-state="{esc(str(node.get("state") or "done"))}"'
        f' data-card="1" data-node-name="{esc(node_text(node, "name") or content.tag)}"'
        f' data-node-summary="{esc(content.summary)}" data-node-label="{esc(content.tag)}"'
        f' data-node-gen="{esc(int(node.get("gen") or 0))}" data-node-parent="{esc(str(node.get("parent") or ""))}"'
        f' data-node-outcome="{esc(str(node.get("outcome") or ""))}"'
        f' data-node-badges="{esc(json.dumps(content.badges, ensure_ascii=False))}"'
        f"{best_attr}{ref_attr}{focus_attr}"
        f' transform="translate({x:.1f},{y:.1f})"'
        f' style="--node-stroke:{token_color(ring[0])};--node-sw:{ring[1]};cursor:{cursor}">'
    )


def _card_symbols(node: Mapping[str, Any], content: _CardContent, state: str, ring: tuple[str, float]) -> list[str]:
    """A card's box and its dot: the best has a halo, a failure a dark dot, a node under way a dashed outline."""
    raw_quality = node.get("quality")
    quality = 0.45
    if isinstance(raw_quality, (int, float)) and not isinstance(raw_quality, bool):
        quality = float(raw_quality)
    dot_r = 6.6 if content.is_best else 3.8 + min(1.0, max(0.0, quality)) * 1.6
    dash = ' stroke-dasharray="5 4"' if state in ("running", "pending") else ""
    dot_x, dot_y = _CARD_DOT_X, _CARD_LINE * 1.5 - 8.5
    card_h = _card_height(content.lines)
    out: list[str] = []
    if content.is_best:
        out.append(svg_rect(-4.0, -4.0, _CARD_W + 8.0, card_h + 8.0, role="primary", op=0.14, rx=13.0))
    out.append(svg_rect(0.0, 0.0, _CARD_W, card_h, cls="card", rx=10.0, extra=dash))
    out.append(
        svg_circle(
            dot_x, dot_y, dot_r, "ring2", stroke=ring[0], sw=2.2 if content.is_best else 1.8,
            extra=f' data-main-ring="1"{dash}',
        )
    )
    if state == "done":
        out.append(svg_circle(dot_x, dot_y, dot_r * 0.46, "dot", role=ring[0], op=round(0.35 + 0.65 * quality, 2)))
    elif state == "failed":
        out.append(svg_circle(dot_x, dot_y, dot_r * 0.38, "dot", role="bad", op=0.7))
    return out


def _card_text(content: _CardContent, state: str) -> list[str]:
    """What a card says, line by line: the name, the id, the summary (up to two lines) and the badges."""
    line1_y = _CARD_LINE * 1.5 - 4.5
    last_y = line1_y + _CARD_LINE * (content.lines - 1)
    out: list[str] = []
    for idx, line in enumerate(content.name_lines):
        out.append(
            svg_text(
                _CARD_NAME_X, line1_y + _CARD_LINE * idx, line, "cname", "start", role="ink",
                weight=700 if content.is_best else 600, size=12.5,
            )
        )
    if not content.tag_moved:
        out.append(svg_text(content.edge, line1_y, content.tag, "cmeta", "end", role="dim", size=_META_PX))
    if content.summary_lines:
        sum_role = "bad" if state == "failed" else ("ink3" if state == "running" else "ink2")
        for idx, line in enumerate(content.summary_lines):
            out.append(
                svg_text(
                    12.0,
                    line1_y + _CARD_LINE * (content.head + idx),
                    line,
                    "csum",
                    "start",
                    role=sum_role,
                    size=11.5,
                )
            )
    if content.badges_text:
        room = content.edge - 12.0 - (content.tag_w + 10.0 if content.tag_last else 0.0)
        out.append(
            svg_text(
                12.0,
                last_y,
                fit_text(content.badges_text, room, font_px=_META_PX),
                "cmeta",
                "start",
                role="dim",
                size=_META_PX,
            )
        )
    if content.tag_last:
        out.append(svg_text(content.edge, last_y, content.tag, "cmeta", "end", role="dim", size=_META_PX))
    return out


def _lineage_card(
    node: Mapping[str, Any], content: _CardContent, *, x: float, y: float, ring: tuple[str, float]
) -> list[str]:
    """One node as a card: what it says as data for the page, then its symbols, then its text.

    Everything after the opening tag is written in the group's own coordinates: the group is already at (x, y).
    """
    state = str(node.get("state") or "done")
    said = " · ".join(part for part in (content.tag, content.name, content.summary, content.badges_text) if part)
    return [
        _card_opening_tag(node, content, x=x, y=y, ring=ring),
        f"<title>{esc(said)}</title>",
        *_card_symbols(node, content, state, ring),
        *_card_text(content, state),
        "</g>",
    ]


def _cards_legend(
    raw_lanes: list[dict[str, Any]],
    nodes: list[dict[str, Any]],
    by_id: dict[str, dict[str, Any]],
    best_id: str | None,
    lane_tone: Mapping[str, str],
    *,
    has_insp: bool = False,
) -> list[tuple[str, str, str, str | None]]:
    """What the rings and dots of the cards mean: an entry for each thing the drawing shows."""

    def shows(key: str, value: str) -> bool:
        return any(str(n.get(key) or "") == value for n in nodes)

    items: list[tuple[str, str, str, str | None]] = [
        ("dot", lane_tone[str(lane["id"])], str(lane.get("label") or lane["id"]), None) for lane in raw_lanes
    ]
    if best_id and best_id in by_id:
        items.append(("dot", "primary", "当前最优 ★", None))
    if shows("state", "running"):
        items.append(("ring", "running", "进行中", None))
    if shows("state", "unfinished"):
        items.append(("ring", "dim", "未完成", None))
    if shows("outcome", "accepted"):
        items.append(("dot", "good", "被采纳", None))
    if shows("outcome", "rejected"):
        items.append(("dot", "dim", "被淘汰", None))
    if shows("state", "failed"):
        items.append(("dot", "bad", "失败", None))
    if has_insp:
        items.append(("dash", "dim", "跨分支参考", None))
    if any("user" in (n.get("badges") or ()) for n in nodes):
        items.append(("dot", "amber", "人工插入", None))
    return items


def _render_insp_edges(
    nodes: list[dict[str, Any]],
    by_id: dict[str, dict[str, Any]],
    card_box: Any,
) -> tuple[list[str], bool]:
    edges: list[str] = []
    has_insp = False
    for node in nodes:
        parent_id_str = str(node.get("parent") or "")
        for src_id in node.get("insp") or ():
            src = by_id.get(str(src_id))
            if src is None or str(src_id) == parent_id_str:
                continue
            has_insp = True
            sx, sy = card_box(src)
            cx, cy = card_box(node)
            start_x = sx + _CARD_W if sx <= cx else sx
            mx = (start_x + cx) / 2.0
            my = (sy + cy) / 2.0 - 18.0
            d_ref = f"M{start_x:.1f},{sy:.1f} Q{mx:.1f},{my:.1f} {cx:.1f},{cy:.1f}"
            edges.append(svg_path(d_ref, "ref", role="dim", dash="4 4", sw=1.3, op=0.55))
    return edges, has_insp


def _render_cluster_bands(
    clusters: list[_ClusterBand],
    lane_tone: Mapping[str, str],
    *,
    col_x: Any,
    row_y: Any,
    total_w: float,
) -> list[str]:
    """Draw lightweight non-boxy direction headers and hair-thin cluster dividers."""
    out: list[str] = []
    right_x = total_w - _CARD_MARGIN
    for band in clusters:
        lid = str(band.lane["id"])
        hx = col_x(band.min_gen)
        tone = lane_tone.get(lid, "dim")
        t_role = "dim" if tone in ("dim", "faint", "neutral", "baseline") else text_role(tone)
        out.append(f'<g class="lin-cluster" data-lane-id="{esc(lid)}">')
        if band.divider_row is not None:
            dy = row_y(band.divider_row)
            out.append(
                svg_path(f"M{hx:.1f},{dy:.1f} H{right_x:.1f}", "ln", role="line-2", sw=1.0, op=0.65, dash="4 4")
            )
        hy = row_y(band.first_row) - 11.0
        out.append(svg_circle(hx + 5.0, hy - 4.0, 3.8, "dot", role=tone, op=0.88))

        raw_head = str(band.lane.get("header") or band.lane.get("label") or lid).strip()
        raw_meta = str(band.lane.get("meta") or "").strip()
        count_tag = f"{band.count} 节点"
        full_suf = f" · {raw_meta} · {count_tag}" if raw_meta else f" · {count_tag}"
        short_suf = f" · {count_tag}"
        avail = max(120.0, right_x - (hx + 15.0))

        if text_px_width(raw_head + full_suf, font_px=12.0) <= avail:
            head_txt, suf_txt = raw_head, full_suf
        elif text_px_width(raw_head + short_suf, font_px=12.0) <= avail:
            head_txt, suf_txt = raw_head, short_suf
        else:
            suf_txt = short_suf
            suf_w = text_px_width(suf_txt, font_px=11.5)
            head_txt = fit_text(raw_head, max(56.0, avail - suf_w - 6.0), font_px=12.0)

        out.append(
            f'<text x="{hx + 15.0:.1f}" y="{hy:.1f}" class="smeta" text-anchor="start"'
            f' style="fill:{token_color(t_role)};font-weight:600;font-size:12px">'
            f"{esc(head_txt)}"
            f'<tspan style="fill:{token_color("dim")};font-weight:400;font-size:11px">{esc(suf_txt)}</tspan>'
            f"</text>"
        )
        out.append("</g>")
    return out


def render_lineage_cards(
    nodes: list[dict[str, Any]],
    by_id: dict[str, dict[str, Any]],
    raw_lanes: list[dict[str, Any]],
    kids: dict[str, list[dict[str, Any]]],
    lane_tone: dict[str, str],
    data: Mapping[str, Any],
) -> tuple[str, str]:
    """Draw every node as a card: its name, its summary and its badges, one column per generation.

    The canvas grows with the number of rows instead of squeezing them, and every row makes room for the tallest
    card in the drawing.
    """
    best_id = str(data.get("best")) if data.get("best") is not None else None
    if data.get("cluster_lanes"):
        rows, clusters = _assign_clustered_rows(nodes, by_id, raw_lanes, kids)
    else:
        rows, clusters = _assign_rows(nodes, by_id, raw_lanes, kids), []
    content_of = {str(node["id"]): _card_content(node, best_id) for node in nodes}
    row_pitch = max(_CARD_ROW, *(_card_height(content.lines) + 10.0 for content in content_of.values()))
    max_gen = max(int(node.get("gen") or 0) for node in nodes)

    def col_x(gen: int) -> float:
        return _CARD_MARGIN + gen * (_CARD_W + _CARD_COL_GAP)

    def row_y(row: float) -> float:
        return _CARD_TOP + row * row_pitch

    def card_box(node: Mapping[str, Any]) -> tuple[float, float]:
        return col_x(int(node.get("gen") or 0)), row_y(rows[str(node["id"])]) + row_pitch / 2.0

    w = _CARD_MARGIN + max_gen * (_CARD_W + _CARD_COL_GAP) + _CARD_W + _CARD_MARGIN
    h = _CARD_TOP + (max(rows.values()) + 1.0) * row_pitch + 30.0
    out: list[str] = [svg_open(w, h, cls="lin-cards", name=str(data.get("title") or "候选谱系"))]
    out.extend(
        svg_text(col_x(gen) + _CARD_W / 2.0, h - 10.0, column_label(data, gen), "tk") for gen in range(max_gen + 1)
    )
    if clusters:
        out.extend(_render_cluster_bands(clusters, lane_tone, col_x=col_x, row_y=row_y, total_w=w))
    insp_edges, has_insp = _render_insp_edges(nodes, by_id, card_box)
    out.extend(insp_edges)

    for node in nodes:
        parent = by_id.get(str(node.get("parent") or ""))
        if parent is None:
            continue
        px, py = card_box(parent)
        cx, cy = card_box(node)
        mx = (px + _CARD_W + cx) / 2.0
        role = "bad" if node.get("state") == "failed" else lane_tone.get(str(node.get("lane")), "dim")
        d = f"M{px + _CARD_W:.1f},{py:.1f} C{mx:.1f},{py:.1f} {mx:.1f},{cy:.1f} {cx:.1f},{cy:.1f}"
        out.append(
            svg_path(
                d,
                "ln edge",
                role=role,
                sw=1.6,
                op=0.6,
                extra=f' data-from="{esc(str(parent["id"]))}" data-to="{esc(str(node["id"]))}"',
            )
        )

    for node in nodes:
        content = content_of[str(node["id"])]
        ring = _card_ring(node, lane_tone, is_best=content.is_best)
        y = row_y(rows[str(node["id"])]) + (row_pitch - _card_height(content.lines)) / 2.0
        out.extend(_lineage_card(node, content, x=col_x(int(node.get("gen") or 0)), y=y, ring=ring))

    out.append("</svg>")
    return "".join(out), render_legend(_cards_legend(raw_lanes, nodes, by_id, best_id, lane_tone, has_insp=has_insp))


__all__ = [
    "CARD_NODE_CAP",
    "_BEST_RING",
    "_CARD_COL_GAP",
    "_CARD_DOT_X",
    "_CARD_LINE",
    "_CARD_MARGIN",
    "_CARD_NAME_X",
    "_CARD_ROW",
    "_CARD_TOP",
    "_CARD_W",
    "_META_PX",
    "_RING_BY_OUTCOME",
    "_RING_BY_STATE",
    "_CardContent",
    "_assign_rows",
    "_card_content",
    "_card_height",
    "_card_opening_tag",
    "_card_ring",
    "_card_symbols",
    "_card_text",
    "_cards_legend",
    "_join_fitting",
    "_lineage_card",
    "_name_lines_of",
    "node_text",
    "render_lineage_cards",
]
