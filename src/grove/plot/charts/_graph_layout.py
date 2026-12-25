"""Pure-Python constrained layout engine and adapters for the composable ``graph`` canvas.

Supports four constrained presets (``flow``, ``generations``, ``lanes``, ``grid``), group collapsing into
``summary`` nodes with edge redirection, and backward-compatible converters from ``steps`` and ``lineage``.
Zero external layout libraries are used.
"""

from __future__ import annotations

import math
from collections import deque
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any, Final

from grove.plot.charts._steps import _normalize_step_edges

# Layout spacing constants in SVG drawing units (displayed at TEXT_SCALE = 12/11 CSS px per unit)
_CANVAS_PAD: Final[float] = 20.0
_GRP_PAD_X: Final[float] = 18.0
_GRP_PAD_TOP: Final[float] = 34.0
_GRP_PAD_BOT: Final[float] = 18.0
_GRP_GAP_X: Final[float] = 32.0
_GRP_GAP_Y: Final[float] = 20.0

_FLOW_COL_GAP: Final[float] = 44.0
_FLOW_ROW_GAP: Final[float] = 24.0
_LOOP_CHANNEL: Final[float] = 28.0

_GEN_COL_GAP: Final[float] = 36.0
_GEN_ROW_GAP: Final[float] = 16.0
_GEN_COMPACT_GAP: Final[float] = 10.0
_GEN_COMPACT_THRESHOLD: Final[int] = 40

_LANE_GAP: Final[float] = 16.0
_GRID_GAP_X: Final[float] = 20.0
_GRID_GAP_Y: Final[float] = 16.0

_STEP_EDGE_KIND_MAP: Final[dict[str, str]] = {
    "exit": "flow",
    "loop": "loop",
    "on_error": "on_error",
}


@dataclass(frozen=True, slots=True)
class Box:
    """Axis-aligned rectangle in SVG drawing units."""

    x: float
    y: float
    w: float
    h: float

    @property
    def right(self) -> float:
        return self.x + self.w

    @property
    def bottom(self) -> float:
        return self.y + self.h

    @property
    def cx(self) -> float:
        return self.x + self.w / 2.0

    @property
    def cy(self) -> float:
        return self.y + self.h / 2.0

    def shifted(self, dx: float, dy: float) -> Box:
        return Box(self.x + dx, self.y + dy, self.w, self.h)


@dataclass(frozen=True, slots=True)
class GraphLayout:
    """Computed non-overlapping coordinates and metadata for a ``graph`` drawing."""

    groups: dict[str, Box]
    nodes: dict[str, Box]
    group_meta: dict[str, dict[str, Any]]
    node_meta: dict[str, dict[str, Any]]
    edges: list[dict[str, Any]]
    total_w: float
    total_h: float
    collapsed_groups: tuple[str, ...] = ()
    best_id: str | None = None
    focus_id: str | None = None
    group_order: tuple[str, ...] = ()
    gen_columns: dict[str, list[tuple[int, float, float]]] = field(default_factory=dict)
    loop_edge_indices: frozenset[int] = frozenset()


def _copy_optional_fields(src: Mapping[str, Any], dst: dict[str, Any], keys: Sequence[str]) -> None:
    for key in keys:
        if key in src and src[key] is not None:
            dst[key] = src[key]


def steps_to_graph(data: Mapping[str, Any]) -> dict[str, Any]:
    """Convert ``steps`` panel data into an equivalent single-``flow``-group ``graph`` payload."""
    raw_steps = [dict(st) for st in (data.get("steps") or ()) if isinstance(st, Mapping)]
    group_id = "steps"
    groups: list[dict[str, Any]] = [
        {
            "id": group_id,
            "label": str(data.get("title") or "流程步骤"),
            "kind": "phase",
            "layout": "flow",
        }
    ]
    nodes: list[dict[str, Any]] = []
    edges: list[dict[str, Any]] = []
    step_ids = {str(st["id"]) for st in raw_steps if st.get("id") is not None}

    for st in raw_steps:
        sid = str(st["id"])
        node: dict[str, Any] = {
            "id": sid,
            "group": group_id,
            "kind": "step",
            "name": str(st.get("title") or sid),
            "summary": str(st.get("detail") or ""),
            "state": str(st.get("status") or "pending"),
            "ref": dict(st["ref"]) if isinstance(st.get("ref"), Mapping) else {"name": sid},
        }
        _copy_optional_fields(st, node, ("metrics", "stage", "activity", "clickable"))
        nodes.append(node)

        for edge in _normalize_step_edges(st.get("next")):
            tgt = edge["to"]
            if tgt not in step_ids:
                continue
            item: dict[str, Any] = {
                "from": sid,
                "to": tgt,
                "kind": _STEP_EDGE_KIND_MAP.get(edge["kind"], "flow"),
            }
            if edge["label"]:
                item["label"] = edge["label"]
            edges.append(item)

    return {"groups": groups, "nodes": nodes, "edges": edges}


def _collect_lineage_lanes(
    raw_nodes: list[dict[str, Any]], data: Mapping[str, Any]
) -> list[dict[str, Any]]:
    raw_lanes = [dict(lane) for lane in (data.get("lanes") or ()) if isinstance(lane, Mapping)]
    seen: set[str] = {str(lane["id"]) for lane in raw_lanes if lane.get("id") is not None}
    for node in raw_nodes:
        lid = str(node.get("lane") or "default")
        node["lane"] = lid
        if lid not in seen:
            seen.add(lid)
            raw_lanes.append({"id": lid, "label": lid})
    if not raw_lanes:
        raw_lanes.append({"id": "default", "label": "默认"})
    return raw_lanes


def lineage_to_graph(data: Mapping[str, Any]) -> dict[str, Any]:
    """Convert ``lineage`` panel data into a top-level ``lanes`` group with per-lane ``generations`` children."""
    raw_nodes = [dict(n) for n in (data.get("nodes") or ()) if isinstance(n, Mapping)]
    raw_lanes = _collect_lineage_lanes(raw_nodes, data)
    lane_ids = {str(lane["id"]) for lane in raw_lanes}
    root_id = "lineage" if "lineage" not in lane_ids else "lineage_lanes"

    groups: list[dict[str, Any]] = [
        {
            "id": root_id,
            "label": str(data.get("title") or "谱系"),
            "kind": "phase",
            "layout": "lanes",
        }
    ]
    for lane in raw_lanes:
        lid = str(lane["id"])
        grp: dict[str, Any] = {
            "id": lid,
            "parent": root_id,
            "label": str(lane.get("label") or lid),
            "kind": "lane",
            "layout": "generations",
        }
        _copy_optional_fields(lane, grp, ("role", "collapsed"))
        groups.append(grp)

    node_ids = {str(n["id"]) for n in raw_nodes if n.get("id") is not None}
    nodes: list[dict[str, Any]] = []
    edges: list[dict[str, Any]] = []

    for idx, n in enumerate(raw_nodes):
        nid = str(n["id"])
        node: dict[str, Any] = {
            "id": nid,
            "group": str(n["lane"]),
            "kind": "candidate",
            "gen": int(n["gen"]) if isinstance(n.get("gen"), int) and not isinstance(n.get("gen"), bool) else 0,
            "order": n["order"] if n.get("order") is not None else idx,
            "state": str(n.get("state") or "done"),
            "ref": dict(n["ref"]) if isinstance(n.get("ref"), Mapping) else {"meta": {"cand": nid}},
        }
        _copy_optional_fields(
            n,
            node,
            ("name", "label", "summary", "outcome", "quality", "badges", "metrics", "stage", "activity", "clickable"),
        )
        nodes.append(node)

        pid = n.get("parent")
        if isinstance(pid, str) and pid in node_ids:
            edges.append({"from": pid, "to": nid, "kind": "parent"})
        for src in n.get("insp") or ():
            src_str = str(src)
            if src_str in node_ids and src_str != str(pid or ""):
                edges.append({"from": src_str, "to": nid, "kind": "ref"})

    out: dict[str, Any] = {"groups": groups, "nodes": nodes, "edges": edges}
    _copy_optional_fields(data, out, ("best", "focus", "col_label"))
    return out


def _group_children_map(groups: Sequence[Mapping[str, Any]]) -> dict[str, list[str]]:
    group_ids = {str(g["id"]) for g in groups}
    children: dict[str, list[str]] = {str(g["id"]): [] for g in groups}
    for g in groups:
        parent = g.get("parent")
        if isinstance(parent, str) and parent in group_ids and parent != str(g["id"]):
            children[parent].append(str(g["id"]))
    return children


def _collect_descendants(root_gid: str, children: Mapping[str, list[str]]) -> list[str]:
    result: list[str] = []
    queue: deque[str] = deque(children.get(root_gid, ()))
    while queue:
        cur = queue.popleft()
        result.append(cur)
        queue.extend(children.get(cur, ()))
    return result


def _count_node_states(nodes: Sequence[Mapping[str, Any]]) -> dict[str, int]:
    counts = {"done": 0, "running": 0, "failed": 0, "pending": 0}
    for n in nodes:
        state = str(n.get("state") or "pending")
        if state in counts:
            counts[state] += 1
        elif state == "unfinished":
            counts["pending"] += 1
        else:
            counts["pending"] += 1
    return counts


def _is_already_collapsed_summary(gid: str, direct_nodes: Sequence[Mapping[str, Any]]) -> bool:
    return (
        len(direct_nodes) == 1
        and direct_nodes[0].get("kind") == "summary"
        and str(direct_nodes[0].get("collapse_group") or direct_nodes[0].get("group") or "") == gid
    )


def _unique_summary_id(gid: str, used_ids: set[str]) -> str:
    candidate = f"__summary__{gid}"
    suffix = 1
    while candidate in used_ids:
        candidate = f"__summary__{gid}_{suffix}"
        suffix += 1
    used_ids.add(candidate)
    return candidate


def _redirect_edges(
    raw_edges: Sequence[Mapping[str, Any]], redirect_map: Mapping[str, str]
) -> list[dict[str, Any]]:
    dedup: dict[tuple[str, str, str], dict[str, Any]] = {}
    for edge in raw_edges:
        src = str(edge.get("from") or "")
        dst = str(edge.get("to") or "")
        kind = str(edge.get("kind") or "flow")
        new_src = redirect_map.get(src, src)
        new_dst = redirect_map.get(dst, dst)
        if not new_src or not new_dst or new_src == new_dst:
            continue
        key = (new_src, new_dst, kind)
        existing = dedup.get(key)
        if existing is None:
            copied = dict(edge)
            copied["from"] = new_src
            copied["to"] = new_dst
            copied["kind"] = kind
            dedup[key] = copied
        elif not existing.get("label") and edge.get("label"):
            existing["label"] = edge["label"]
    return list(dedup.values())


def _select_collapsed_groups(
    raw_groups: Sequence[Mapping[str, Any]],
    direct_by_group: Mapping[str, list[dict[str, Any]]],
    children: Mapping[str, list[str]],
    max_group_nodes: int,
) -> tuple[set[str], set[str]]:
    """Return ``(effective_collapse_gids, hidden_descendant_gids)`` choosing the highest collapsed ancestor."""
    want: set[str] = set()
    for g in raw_groups:
        gid = str(g["id"])
        flag = g.get("collapsed")
        if flag is True or (flag is not False and len(direct_by_group[gid]) > max_group_nodes):
            want.add(gid)

    group_parent = {str(g["id"]): str(g["parent"]) for g in raw_groups if isinstance(g.get("parent"), str)}
    effective: set[str] = set()
    hidden: set[str] = set()
    for gid in want:
        cur = group_parent.get(gid)
        while cur is not None and cur not in want:
            cur = group_parent.get(cur)
        if cur is None:
            effective.add(gid)
            hidden.update(_collect_descendants(gid, children))
    return effective, hidden


def _build_summary_node(
    gid: str, group: Mapping[str, Any], members: Sequence[Mapping[str, Any]], summary_id: str
) -> dict[str, Any]:
    counts = _count_node_states(members)
    state = (
        "running"
        if counts["running"]
        else ("failed" if counts["failed"] else ("done" if counts["done"] else "pending"))
    )
    return {
        "id": summary_id,
        "group": gid,
        "kind": "summary",
        "collapse_group": gid,
        "name": str(group.get("label") or gid),
        "summary": f"完成 {counts['done']} · 进行 {counts['running']} · 失败 {counts['failed']}",
        "state": state,
        "counts": counts,
        "total_nodes": len(members),
        "collapsed": True,
    }


def collapse_groups(data: Mapping[str, Any], *, max_group_nodes: int = 80) -> dict[str, Any]:
    """Collapse groups marked ``collapsed: true`` or exceeding ``max_group_nodes`` into ``summary`` nodes.

    Groups with explicit ``collapsed: false`` are never auto-collapsed. Edges crossing collapsed group
    boundaries are redirected to the generated ``summary`` node, and the original group ``id`` and
    ``collapsed: true`` flag are retained for click-to-expand interaction.
    """
    raw_groups = [dict(g) for g in (data.get("groups") or ()) if isinstance(g, Mapping)]
    raw_nodes = [dict(n) for n in (data.get("nodes") or ()) if isinstance(n, Mapping)]
    raw_edges = [dict(e) for e in (data.get("edges") or ()) if isinstance(e, Mapping)]

    if not raw_groups:
        return {**data, "groups": raw_groups, "nodes": raw_nodes, "edges": raw_edges}

    children = _group_children_map(raw_groups)
    direct_by_group: dict[str, list[dict[str, Any]]] = {str(g["id"]): [] for g in raw_groups}
    for n in raw_nodes:
        gid = n.get("group")
        if isinstance(gid, str) and gid in direct_by_group:
            direct_by_group[gid].append(n)

    effective_collapse, hidden_groups = _select_collapsed_groups(
        raw_groups, direct_by_group, children, max_group_nodes
    )
    used_node_ids = {str(n["id"]) for n in raw_nodes if n.get("id") is not None}
    redirect_map: dict[str, str] = {}
    summary_nodes: list[dict[str, Any]] = []
    hidden_node_ids: set[str] = set()

    for g in raw_groups:
        gid = str(g["id"])
        if gid not in effective_collapse:
            continue
        desc = _collect_descendants(gid, children)
        if not desc and _is_already_collapsed_summary(gid, direct_by_group[gid]):
            continue
        member_gids = {gid, *desc}
        members = [n for n in raw_nodes if str(n.get("group") or "") in member_gids]
        summary_id = _unique_summary_id(gid, used_node_ids)
        for m in members:
            mid = str(m["id"])
            hidden_node_ids.add(mid)
            redirect_map[mid] = summary_id
        for d_gid in desc:
            redirect_map[d_gid] = summary_id
        summary_nodes.append(_build_summary_node(gid, g, members, summary_id))

    new_groups: list[dict[str, Any]] = []
    for g in raw_groups:
        gid = str(g["id"])
        if gid in hidden_groups:
            continue
        if gid in effective_collapse:
            g["collapsed"] = True
        new_groups.append(g)

    kept_nodes = [n for n in raw_nodes if str(n["id"]) not in hidden_node_ids]
    kept_nodes.extend(summary_nodes)
    return {**data, "groups": new_groups, "nodes": kept_nodes, "edges": _redirect_edges(raw_edges, redirect_map)}


# ---------------------------------------------------------------------------
# Node sizing & four constrained layouts
# ---------------------------------------------------------------------------


def _node_size(node: Mapping[str, Any], *, compact: bool = False) -> tuple[float, float]:
    kind = str(node.get("kind") or "candidate")
    if kind == "summary":
        return (248.0, 68.0)
    if kind in ("start", "end"):
        return (128.0, 48.0)
    if kind == "gate":
        return (168.0, 56.0)
    if kind == "step":
        return (180.0, 60.0)
    if compact:
        return (122.0, 38.0)
    has_summary = bool(str(node.get("summary") or "").strip())
    return (196.0, 72.0 if has_summary else 58.0)


@dataclass(slots=True)
class _SubLayout:
    w: float
    h: float
    groups: dict[str, Box]
    nodes: dict[str, Box]
    gen_columns: dict[str, list[tuple[int, float, float]]]


def _shift_sublayout(sub: _SubLayout, dx: float, dy: float) -> _SubLayout:
    return _SubLayout(
        w=sub.w,
        h=sub.h,
        groups={k: v.shifted(dx, dy) for k, v in sub.groups.items()},
        nodes={k: v.shifted(dx, dy) for k, v in sub.nodes.items()},
        gen_columns={
            gid: [(g, gx + dx, gy + dy) for g, gx, gy in cols] for gid, cols in sub.gen_columns.items()
        },
    )


def _merge_into(target: _SubLayout, part: _SubLayout, dx: float, dy: float) -> None:
    for k, v in part.groups.items():
        target.groups[k] = v.shifted(dx, dy)
    for k, v in part.nodes.items():
        target.nodes[k] = v.shifted(dx, dy)
    for gid, cols in part.gen_columns.items():
        target.gen_columns[gid] = [(g, gx + dx, gy + dy) for g, gx, gy in cols]


def _order_dag_items(
    item_ids: Sequence[str],
    edges: Sequence[tuple[str, str, str]],
) -> tuple[list[str], list[tuple[str, str]], list[tuple[str, str]]]:
    """Topological ordering of ``item_ids`` ignoring ``loop`` edges and breaking any remaining cycle.

    Returns ``(topo_order, dag_edges, back_edges)``.
    """
    id_set = set(item_ids)
    order_idx = {iid: idx for idx, iid in enumerate(item_ids)}
    adj: dict[str, list[str]] = {iid: [] for iid in item_ids}
    indeg: dict[str, int] = dict.fromkeys(item_ids, 0)
    raw_dag: list[tuple[str, str]] = []
    back_edges: list[tuple[str, str]] = []

    for u, v, kind in edges:
        if u not in id_set or v not in id_set or u == v:
            continue
        if kind == "loop":
            back_edges.append((u, v))
            continue
        adj[u].append(v)
        indeg[v] += 1
        raw_dag.append((u, v))

    remaining = set(item_ids)
    ready: deque[str] = deque(sorted((iid for iid in item_ids if indeg[iid] == 0), key=lambda k: order_idx[k]))
    topo: list[str] = []
    placed_idx: dict[str, int] = {}

    while remaining:
        if not ready:
            pick = min(remaining, key=lambda k: (indeg[k], order_idx[k]))
            ready.append(pick)
        cur = ready.popleft()
        if cur not in remaining:
            continue
        remaining.remove(cur)
        placed_idx[cur] = len(topo)
        topo.append(cur)
        for nxt in adj[cur]:
            if nxt in remaining:
                indeg[nxt] -= 1
                if indeg[nxt] == 0:
                    ready.append(nxt)

    dag_edges: list[tuple[str, str]] = []
    for u, v in raw_dag:
        if placed_idx[u] < placed_idx[v]:
            dag_edges.append((u, v))
        else:
            back_edges.append((u, v))
    return topo, dag_edges, back_edges


def _assign_layers(
    topo: Sequence[str],
    dag_edges: Sequence[tuple[str, str]],
    order_idx: Mapping[str, int],
) -> list[list[str]]:
    preds: dict[str, list[str]] = {iid: [] for iid in topo}
    succs: dict[str, list[str]] = {iid: [] for iid in topo}
    for u, v in dag_edges:
        preds[v].append(u)
        succs[u].append(v)

    layer_of: dict[str, int] = {}
    for iid in topo:
        layer_of[iid] = max((layer_of[p] + 1 for p in preds[iid]), default=0)

    max_layer = max(layer_of.values(), default=0)
    layers: list[list[str]] = [[] for _ in range(max_layer + 1)]
    for iid in topo:
        layers[layer_of[iid]].append(iid)

    for layer in layers:
        layer.sort(key=lambda k: order_idx[k])

    # Two light barycenter sweeps to reduce crossings while preserving stability
    for _ in range(2):
        for l_idx in range(1, len(layers)):
            prev_pos = {iid: pos for pos, iid in enumerate(layers[l_idx - 1])}
            layers[l_idx].sort(
                key=lambda k: (
                    sum(prev_pos[p] for p in preds[k] if p in prev_pos) / max(1, sum(p in prev_pos for p in preds[k]))
                    if any(p in prev_pos for p in preds[k])
                    else order_idx[k],
                    order_idx[k],
                )
            )
        for l_idx in range(len(layers) - 2, -1, -1):
            next_pos = {iid: pos for pos, iid in enumerate(layers[l_idx + 1])}
            layers[l_idx].sort(
                key=lambda k: (
                    sum(next_pos[s] for s in succs[k] if s in next_pos) / max(1, sum(s in next_pos for s in succs[k]))
                    if any(s in next_pos for s in succs[k])
                    else order_idx[k],
                    order_idx[k],
                )
            )
    return layers


class _GraphLayouter:
    """Recursive group layouter supporting ``flow``, ``generations``, ``lanes``, and ``grid``."""

    def __init__(self, data: Mapping[str, Any], *, width: int) -> None:
        self.width = max(360, int(width))
        self.raw_groups = [dict(g) for g in (data.get("groups") or ()) if isinstance(g, Mapping)]
        self.raw_nodes = [dict(n) for n in (data.get("nodes") or ()) if isinstance(n, Mapping)]
        self.raw_edges = [dict(e) for e in (data.get("edges") or ()) if isinstance(e, Mapping)]

        self.group_meta = {str(g["id"]): g for g in self.raw_groups}
        self.node_meta = {str(n["id"]): n for n in self.raw_nodes}
        self.node_order = {str(n["id"]): idx for idx, n in enumerate(self.raw_nodes)}
        self.children_by_group = _group_children_map(self.raw_groups)

        self.direct_nodes: dict[str, list[str]] = {str(g["id"]): [] for g in self.raw_groups}
        self.ungrouped_nodes: list[str] = []
        for n in self.raw_nodes:
            nid = str(n["id"])
            gid = n.get("group")
            if isinstance(gid, str) and gid in self.direct_nodes:
                self.direct_nodes[gid].append(nid)
            else:
                self.ungrouped_nodes.append(nid)

        self.top_groups: list[str] = [
            str(g["id"])
            for g in self.raw_groups
            if not (isinstance(g.get("parent"), str) and g["parent"] in self.group_meta and g["parent"] != str(g["id"]))
        ]
        # Map every node/group to its owning direct item inside each ancestor group
        self.node_owner_group = {
            str(n["id"]): str(n["group"])
            for n in self.raw_nodes
            if isinstance(n.get("group"), str) and n["group"] in self.group_meta
        }

    def _item_sublayout(self, item_id: str, *, is_group: bool, avail_w: float, compact: bool = False) -> _SubLayout:
        if is_group:
            return self._layout_group(item_id, avail_w=avail_w)
        nw, nh = _node_size(self.node_meta[item_id], compact=compact)
        return _SubLayout(w=nw, h=nh, groups={}, nodes={item_id: Box(0.0, 0.0, nw, nh)}, gen_columns={})

    def _internal_edges(self, item_ids: set[str]) -> list[tuple[str, str, str]]:
        out: list[tuple[str, str, str]] = []
        for e in self.raw_edges:
            u = str(e.get("from") or "")
            v = str(e.get("to") or "")
            if u in item_ids and v in item_ids and u != v:
                out.append((u, v, str(e.get("kind") or "flow")))
        return out

    def _layout_flow(self, child_gids: list[str], direct_nids: list[str], avail_w: float) -> _SubLayout:
        items: list[tuple[str, bool]] = [(gid, True) for gid in child_gids] + [(nid, False) for nid in direct_nids]
        if not items:
            return _SubLayout(w=120.0, h=48.0, groups={}, nodes={}, gen_columns={})

        item_ids = [iid for iid, _ in items]
        is_grp_map = dict(items)
        order_idx = {iid: idx for idx, iid in enumerate(item_ids)}
        item_edges = self._internal_edges(set(item_ids))
        topo, dag_edges, back_edges = _order_dag_items(item_ids, item_edges)
        layers = _assign_layers(topo, dag_edges, order_idx)

        sub_map = {iid: self._item_sublayout(iid, is_group=is_grp_map[iid], avail_w=avail_w) for iid in item_ids}
        col_widths = [max(sub_map[iid].w for iid in layer) for layer in layers]
        col_heights = [
            sum(sub_map[iid].h for iid in layer) + _FLOW_ROW_GAP * max(0, len(layer) - 1) for layer in layers
        ]
        max_h = max(col_heights, default=0.0)
        top_pad = min(2, max(0, len(back_edges))) * _LOOP_CHANNEL
        bot_pad = max(0, len(back_edges) - 2) * 14.0

        result = _SubLayout(w=0.0, h=max_h + top_pad + bot_pad, groups={}, nodes={}, gen_columns={})
        x = 0.0
        for layer, cw, ch in zip(layers, col_widths, col_heights, strict=True):
            y = top_pad + (max_h - ch) / 2.0
            for iid in layer:
                part = sub_map[iid]
                dx = x + (cw - part.w) / 2.0
                _merge_into(result, part, dx, y)
                y += part.h + _FLOW_ROW_GAP
            x += cw + _FLOW_COL_GAP

        result.w = max(0.0, x - _FLOW_COL_GAP)
        return result

    def _layout_generations(
        self, gid: str, child_gids: list[str], direct_nids: list[str], avail_w: float
    ) -> _SubLayout:
        result = _SubLayout(w=0.0, h=0.0, groups={}, nodes={}, gen_columns={})
        has_candidates = any(str(self.node_meta[nid].get("kind") or "candidate") != "summary" for nid in direct_nids)
        compact = len(direct_nids) > _GEN_COMPACT_THRESHOLD
        row_gap = _GEN_COMPACT_GAP if compact else _GEN_ROW_GAP

        y_cursor = 0.0
        max_w = 0.0
        if direct_nids:
            by_gen: dict[int, list[str]] = {}
            for nid in direct_nids:
                raw_g = self.node_meta[nid].get("gen")
                g_val = int(raw_g) if isinstance(raw_g, int) and not isinstance(raw_g, bool) else 0
                by_gen.setdefault(g_val, []).append(nid)
            sorted_gens = sorted(by_gen)
            for g_val in sorted_gens:
                by_gen[g_val].sort(
                    key=lambda nid: (
                        float(self.node_meta[nid]["order"])
                        if isinstance(self.node_meta[nid].get("order"), (int, float))
                        and not isinstance(self.node_meta[nid].get("order"), bool)
                        else float(self.node_order[nid]),
                        self.node_order[nid],
                    )
                )

            col_widths: list[float] = []
            col_heights: list[float] = []
            sizes: dict[str, tuple[float, float]] = {}
            for g_val in sorted_gens:
                nids = by_gen[g_val]
                for nid in nids:
                    sizes[nid] = _node_size(self.node_meta[nid], compact=compact)
                col_widths.append(max(sizes[nid][0] for nid in nids))
                col_heights.append(sum(sizes[nid][1] for nid in nids) + row_gap * max(0, len(nids) - 1))

            body_h = max(col_heights, default=0.0)
            header_h = 20.0 if has_candidates else 0.0
            gen_cols: list[tuple[int, float, float]] = []
            x = 0.0
            for g_val, cw in zip(sorted_gens, col_widths, strict=True):
                y = header_h
                for nid in by_gen[g_val]:
                    nw, nh = sizes[nid]
                    result.nodes[nid] = Box(x + (cw - nw) / 2.0, y, nw, nh)
                    y += nh + row_gap
                if has_candidates:
                    gen_cols.append((g_val, x + 10.0, 12.0))
                x += cw + _GEN_COL_GAP

            max_w = max(0.0, x - _GEN_COL_GAP)
            y_cursor = header_h + body_h
            if gen_cols:
                result.gen_columns[gid] = gen_cols

        for child_gid in child_gids:
            if y_cursor > 0.0:
                y_cursor += _LANE_GAP
            part = self._layout_group(child_gid, avail_w=avail_w)
            _merge_into(result, part, 0.0, y_cursor)
            max_w = max(max_w, part.w)
            y_cursor += part.h

        result.w = max(120.0, max_w)
        result.h = max(48.0, y_cursor)
        return result

    def _layout_lanes(self, child_gids: list[str], direct_nids: list[str], avail_w: float) -> _SubLayout:
        result = _SubLayout(w=0.0, h=0.0, groups={}, nodes={}, gen_columns={})
        y = 0.0
        inner_avail = max(240.0, avail_w - 2 * _GRP_PAD_X)

        if direct_nids:
            strip = self._layout_grid([], direct_nids, inner_avail)
            _merge_into(result, strip, 0.0, y)
            y += strip.h + (_LANE_GAP if child_gids else 0.0)
            result.w = max(result.w, strip.w)

        parts = [(cgid, self._layout_group(cgid, avail_w=inner_avail)) for cgid in child_gids]
        lane_w = max((part.w for _, part in parts), default=inner_avail)
        lane_w = max(lane_w, result.w, min(inner_avail, 320.0))

        for cgid, part in parts:
            _merge_into(result, part, 0.0, y)
            # Align every lane border cleanly to the common lane width
            if cgid in result.groups:
                gb = result.groups[cgid]
                result.groups[cgid] = Box(gb.x, gb.y, lane_w, gb.h)
            y += part.h + _LANE_GAP

        if parts:
            y -= _LANE_GAP
        result.w = max(120.0, lane_w)
        result.h = max(48.0, y)
        return result

    def _layout_grid(self, child_gids: list[str], direct_nids: list[str], avail_w: float) -> _SubLayout:
        items: list[tuple[str, bool]] = [(gid, True) for gid in child_gids] + [(nid, False) for nid in direct_nids]
        if not items:
            return _SubLayout(w=120.0, h=48.0, groups={}, nodes={}, gen_columns={})

        compact = len(direct_nids) > _GEN_COMPACT_THRESHOLD
        sub_map = {
            iid: self._item_sublayout(iid, is_group=is_grp, avail_w=avail_w, compact=compact) for iid, is_grp in items
        }
        target_w = max(avail_w, *(sub_map[iid].w for iid, _ in items))

        result = _SubLayout(w=0.0, h=0.0, groups={}, nodes={}, gen_columns={})
        row_items: list[tuple[str, _SubLayout]] = []
        row_w = 0.0
        row_h = 0.0
        y = 0.0

        def flush_row() -> None:
            nonlocal y, row_w, row_h, row_items
            x = 0.0
            for _iid, part in row_items:
                _merge_into(result, part, x, y + (row_h - part.h) / 2.0)
                x += part.w + _GRID_GAP_X
            result.w = max(result.w, 0.0, x - _GRID_GAP_X)
            y += row_h + _GRID_GAP_Y
            row_items = []
            row_w = 0.0
            row_h = 0.0

        for iid, _ in items:
            part = sub_map[iid]
            needed = part.w if not row_items else (row_w + _GRID_GAP_X + part.w)
            if row_items and needed > target_w:
                flush_row()
            row_items.append((iid, part))
            row_w = part.w if len(row_items) == 1 else (row_w + _GRID_GAP_X + part.w)
            row_h = max(row_h, part.h)
        if row_items:
            flush_row()

        result.h = max(48.0, y - _GRID_GAP_Y)
        result.w = max(120.0, result.w)
        return result

    def _layout_group(self, gid: str, *, avail_w: float) -> _SubLayout:
        grp = self.group_meta[gid]
        preset = str(grp.get("layout") or "flow")
        child_gids = self.children_by_group.get(gid, [])
        direct_nids = self.direct_nodes.get(gid, [])
        inner_avail = max(160.0, avail_w - 2 * _GRP_PAD_X)

        if preset == "generations":
            inner = self._layout_generations(gid, child_gids, direct_nids, inner_avail)
        elif preset == "lanes":
            inner = self._layout_lanes(child_gids, direct_nids, inner_avail)
        elif preset == "grid":
            inner = self._layout_grid(child_gids, direct_nids, inner_avail)
        else:
            inner = self._layout_flow(child_gids, direct_nids, inner_avail)

        # Ensure group box is wide enough for its title header as well
        title_min_w = max(160.0, len(str(grp.get("label") or gid)) * 12.0 + 36.0)
        box_w = max(inner.w + 2 * _GRP_PAD_X, title_min_w)
        box_h = inner.h + _GRP_PAD_TOP + _GRP_PAD_BOT
        shifted = _shift_sublayout(inner, _GRP_PAD_X, _GRP_PAD_TOP)
        shifted.groups[gid] = Box(0.0, 0.0, box_w, box_h)
        shifted.w = box_w
        shifted.h = box_h
        return shifted

    def _place_top_level(self) -> GraphLayout:
        avail_w = max(320.0, float(self.width) - 2 * _CANVAS_PAD)
        top_parts: list[_SubLayout] = [self._layout_group(gid, avail_w=avail_w) for gid in self.top_groups]
        if self.ungrouped_nodes:
            ungrouped_set = set(self.ungrouped_nodes)
            has_edges = any(
                str(e.get("from") or "") in ungrouped_set and str(e.get("to") or "") in ungrouped_set
                for e in self.raw_edges
            )
            extra = (
                self._layout_flow([], self.ungrouped_nodes, avail_w)
                if has_edges
                else self._layout_grid([], self.ungrouped_nodes, avail_w)
            )
            top_parts.append(extra)

        if not top_parts:
            return GraphLayout(
                groups={},
                nodes={},
                group_meta=self.group_meta,
                node_meta=self.node_meta,
                edges=[],
                total_w=max(float(self.width), 320.0),
                total_h=200.0,
            )

        rows: list[list[_SubLayout]] = []
        cur_row: list[_SubLayout] = []
        cur_w = 0.0
        for part in top_parts:
            needed = part.w if not cur_row else (cur_w + _GRP_GAP_X + part.w)
            if cur_row and needed > avail_w:
                rows.append(cur_row)
                cur_row = [part]
                cur_w = part.w
            else:
                cur_row.append(part)
                cur_w = needed
        if cur_row:
            rows.append(cur_row)

        combined = _SubLayout(w=0.0, h=0.0, groups={}, nodes={}, gen_columns={})
        max_row_w = max(sum(p.w for p in row) + _GRP_GAP_X * max(0, len(row) - 1) for row in rows)
        canvas_inner_w = max_row_w
        y = _CANVAS_PAD
        for row in rows:
            row_w = sum(p.w for p in row) + _GRP_GAP_X * max(0, len(row) - 1)
            row_h = max(p.h for p in row)
            # Center rows horizontally relative to the widest row for clean visual flow
            x = _CANVAS_PAD + (canvas_inner_w - row_w) / 2.0
            for part in row:
                _merge_into(combined, part, x, y + (row_h - part.h) / 2.0)
                x += part.w + _GRP_GAP_X
            y += row_h + _GRP_GAP_Y

        max_right = max(
            [b.right for b in combined.groups.values()] + [b.right for b in combined.nodes.values()] + [0.0]
        )
        max_bottom = max(
            [b.bottom for b in combined.groups.values()] + [b.bottom for b in combined.nodes.values()] + [0.0]
        )
        total_w = max(320.0, math.ceil(max_right + _CANVAS_PAD))
        total_h = max(200.0, math.ceil(max_bottom + _CANVAS_PAD))

        valid_edges: list[dict[str, Any]] = []
        loop_indices: set[int] = set()
        for e in self.raw_edges:
            u = str(e.get("from") or "")
            v = str(e.get("to") or "")
            if (u in combined.nodes or u in combined.groups) and (v in combined.nodes or v in combined.groups):
                idx = len(valid_edges)
                valid_edges.append(dict(e))
                src_box = combined.nodes.get(u) or combined.groups[u]
                dst_box = combined.nodes.get(v) or combined.groups[v]
                if str(e.get("kind") or "") == "loop" or (
                    str(e.get("kind") or "") in ("flow", "parent")
                    and dst_box.right <= src_box.x + 1.0
                    and abs(dst_box.cy - src_box.cy) < max(src_box.h, dst_box.h) * 1.2
                ):
                    loop_indices.add(idx)

        collapsed = tuple(str(g["id"]) for g in self.raw_groups if g.get("collapsed") is True)
        ordered_gids = self._depth_first_group_order()
        return GraphLayout(
            groups=combined.groups,
            nodes=combined.nodes,
            group_meta=self.group_meta,
            node_meta=self.node_meta,
            edges=valid_edges,
            total_w=total_w,
            total_h=total_h,
            collapsed_groups=collapsed,
            best_id=str(self.best_id) if self.best_id is not None else None,
            focus_id=str(self.focus_id) if self.focus_id is not None else None,
            group_order=ordered_gids,
            gen_columns=combined.gen_columns,
            loop_edge_indices=frozenset(loop_indices),
        )

    def _depth_first_group_order(self) -> tuple[str, ...]:
        out: list[str] = []

        def visit(gid: str) -> None:
            out.append(gid)
            for child in self.children_by_group.get(gid, ()):
                visit(child)

        for gid in self.top_groups:
            visit(gid)
        return tuple(out)


def layout_graph(data: Mapping[str, Any], *, width: int = 920) -> GraphLayout:
    """Compute exact non-overlapping bounding boxes for a ``graph`` payload."""
    layouter = _GraphLayouter(data, width=width)
    layouter.best_id = data.get("best")
    layouter.focus_id = data.get("focus")
    return layouter._place_top_level()


__all__ = [
    "Box",
    "GraphLayout",
    "collapse_groups",
    "layout_graph",
    "lineage_to_graph",
    "steps_to_graph",
]
