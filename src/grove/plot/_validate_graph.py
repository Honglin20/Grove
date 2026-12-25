"""Validation for the composable ``graph`` panel payload shape.

Checks groups (with acyclic parent links), nodes (states, kinds, group references, quality range and shared
facts), and edges (endpoints in nodes or groups, closed edge kinds). Returns ``(field, reason)`` for the
first fault found, or ``None`` when the payload satisfies the contract.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

from grove.plot._validate_shapes import _facts_error, _is_finite_number, _is_seq
from grove.spec import (
    VALID_GRAPH_EDGE_KINDS,
    VALID_GRAPH_GROUP_KINDS,
    VALID_GRAPH_LAYOUTS,
    VALID_GRAPH_NODE_KINDS,
    VALID_NODE_STATES,
)


def _check_group_entry(idx: int, group: Any, seen_ids: set[str]) -> tuple[str, str] | None:
    """Validate one group entry's own fields (excluding cross-group parent resolution)."""
    spot = f"data.groups[{idx}]"
    if not isinstance(group, Mapping):
        return (spot, "Each graph group must be a mapping")
    gid = group.get("id")
    if not isinstance(gid, str) or not gid.strip():
        return (f"{spot}.id", "Each graph group requires a non-empty string 'id'")
    if gid in seen_ids:
        return (f"{spot}.id", f"Duplicate graph group id {gid!r}")
    seen_ids.add(gid)

    label = group.get("label")
    if not isinstance(label, str) or not label.strip():
        return (f"{spot}.label", "Each graph group requires a non-empty string 'label'")
    kind = group.get("kind")
    if kind not in VALID_GRAPH_GROUP_KINDS:
        return (f"{spot}.kind", f"graph group kind must be one of {VALID_GRAPH_GROUP_KINDS}, got {kind!r}")
    layout = group.get("layout")
    if layout not in VALID_GRAPH_LAYOUTS:
        return (f"{spot}.layout", f"graph group layout must be one of {VALID_GRAPH_LAYOUTS}, got {layout!r}")
    collapsed = group.get("collapsed")
    if collapsed is not None and not isinstance(collapsed, bool):
        return (f"{spot}.collapsed", "graph group 'collapsed' must be a boolean")
    return None


def _find_parent_cycle(parents: Mapping[str, str]) -> str | None:
    """Return a group id participating in a parent cycle, or ``None`` if the hierarchy is acyclic."""
    state: dict[str, int] = {}
    for start in parents:
        if state.get(start) == 2:
            continue
        cur: str | None = start
        path: set[str] = set()
        while cur is not None:
            if cur in path:
                return cur
            if state.get(cur) == 2:
                break
            path.add(cur)
            cur = parents.get(cur)
        for gid in path:
            state[gid] = 2
    return None


def _check_groups(data: Mapping[str, Any]) -> tuple[tuple[str, str] | None, set[str]]:
    """Validate optional ``groups`` array and return ``(error, group_ids)``."""
    groups = data.get("groups")
    if groups is None:
        return None, set()
    if not _is_seq(groups):
        return ("data.groups", "graph 'groups' must be an array of group mappings"), set()

    seen_ids: set[str] = set()
    for idx, group in enumerate(groups):
        err = _check_group_entry(idx, group, seen_ids)
        if err is not None:
            return err, seen_ids

    parents: dict[str, str] = {}
    for idx, group in enumerate(groups):
        parent = group.get("parent")
        if parent is None:
            continue
        if not isinstance(parent, str) or parent not in seen_ids:
            return (
                (f"data.groups[{idx}].parent", f"graph group parent {parent!r} does not exist in groups"),
                seen_ids,
            )
        gid = str(group["id"])
        if parent == gid:
            return (f"data.groups[{idx}].parent", f"graph group {gid!r} cannot be its own parent"), seen_ids
        parents[gid] = parent

    cycle_gid = _find_parent_cycle(parents)
    if cycle_gid is not None:
        return ("data.groups", f"graph group parent hierarchy contains a cycle involving {cycle_gid!r}"), seen_ids
    return None, seen_ids


def _check_node_entry(
    idx: int, node: Any, seen_ids: set[str], group_ids: set[str]
) -> tuple[str, str] | None:
    """Validate one node entry."""
    spot = f"data.nodes[{idx}]"
    if not isinstance(node, Mapping):
        return (spot, "Each graph node must be a mapping")
    nid = node.get("id")
    if not isinstance(nid, str) or not nid.strip():
        return (f"{spot}.id", "Each graph node requires a non-empty string 'id'")
    if nid in seen_ids:
        return (f"{spot}.id", f"Duplicate graph node id {nid!r}")
    seen_ids.add(nid)

    group = node.get("group")
    if group is not None and (not isinstance(group, str) or group not in group_ids):
        return (f"{spot}.group", f"graph node group {group!r} does not exist in groups")

    kind = node.get("kind")
    if kind is not None and kind not in VALID_GRAPH_NODE_KINDS:
        return (f"{spot}.kind", f"graph node kind must be one of {VALID_GRAPH_NODE_KINDS}, got {kind!r}")

    state = node.get("state")
    if state not in VALID_NODE_STATES:
        return (f"{spot}.state", f"graph node state must be one of {VALID_NODE_STATES}, got {state!r}")

    quality = node.get("quality")
    if quality is not None and (not _is_finite_number(quality) or not (0.0 <= float(quality) <= 1.0)):
        return (f"{spot}.quality", f"graph node quality must be null or within [0, 1], got {quality!r}")

    return _facts_error(node, spot)


def _check_nodes(data: Mapping[str, Any], group_ids: set[str]) -> tuple[tuple[str, str] | None, set[str]]:
    """Validate required ``nodes`` array and return ``(error, node_ids)``."""
    nodes = data.get("nodes")
    if not _is_seq(nodes):
        return ("data.nodes", "graph requires 'nodes' array"), set()
    seen_ids: set[str] = set()
    for idx, node in enumerate(nodes):
        err = _check_node_entry(idx, node, seen_ids, group_ids)
        if err is not None:
            return err, seen_ids
    return None, seen_ids


def _check_edge_entry(idx: int, edge: Any, valid_endpoints: set[str]) -> tuple[str, str] | None:
    """Validate a single edge mapping."""
    spot = f"data.edges[{idx}]"
    if not isinstance(edge, Mapping):
        return (spot, "Each graph edge must be a mapping")
    src = edge.get("from")
    if not isinstance(src, str) or src not in valid_endpoints:
        return (f"{spot}.from", f"graph edge source {src!r} does not exist in nodes or groups")
    dst = edge.get("to")
    if not isinstance(dst, str) or dst not in valid_endpoints:
        return (f"{spot}.to", f"graph edge target {dst!r} does not exist in nodes or groups")
    kind = edge.get("kind")
    if kind not in VALID_GRAPH_EDGE_KINDS:
        return (f"{spot}.kind", f"graph edge kind must be one of {VALID_GRAPH_EDGE_KINDS}, got {kind!r}")
    label = edge.get("label")
    if label is not None and not isinstance(label, str):
        return (f"{spot}.label", "graph edge 'label' must be a string when provided")
    return None


def _check_edges(edges: Any, valid_endpoints: set[str]) -> tuple[str, str] | None:
    """Validate optional ``edges`` array against declared node and group ids."""
    if edges is None:
        return None
    if not _is_seq(edges) or not isinstance(edges, Sequence):
        return ("data.edges", "graph 'edges' must be an array of edge mappings")
    for idx, edge in enumerate(edges):
        err = _check_edge_entry(idx, edge, valid_endpoints)
        if err is not None:
            return err
    return None


def check_graph(data: Mapping[str, Any]) -> tuple[str, str] | None:
    """Validate a ``graph`` panel's ``data`` mapping.

    Returns ``(field, reason)`` for the first contract violation, or ``None`` if valid.
    """
    err, group_ids = _check_groups(data)
    if err is not None:
        return err
    err, node_ids = _check_nodes(data, group_ids)
    if err is not None:
        return err
    return _check_edges(data.get("edges"), group_ids | node_ids)


__all__ = ["check_graph"]
