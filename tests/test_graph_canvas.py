"""Tests for the composable ``graph`` canvas: validator, layouts, collapsing, adapters, SVG, and 500-node perf."""

from __future__ import annotations

import re
import time
import xml.etree.ElementTree as ET
from typing import Any

import pytest

from grove.plot._validate_graph import check_graph
from grove.plot.charts._graph import render_graph
from grove.plot.charts._graph_layout import (
    Box,
    collapse_groups,
    layout_graph,
    lineage_to_graph,
    steps_to_graph,
)


def _boxes_overlap(a: Box, b: Box, *, eps: float = 1e-6) -> bool:
    return (a.x < b.right - eps) and (b.x < a.right - eps) and (a.y < b.bottom - eps) and (b.y < a.bottom - eps)


def _assert_no_node_overlaps(layout_boxes: dict[str, Box]) -> None:
    items = list(layout_boxes.items())
    for i in range(len(items)):
        id_a, box_a = items[i]
        for j in range(i + 1, len(items)):
            id_b, box_b = items[j]
            assert not _boxes_overlap(box_a, box_b), f"Nodes {id_a!r} ({box_a}) and {id_b!r} ({box_b}) overlap"


def _assert_nodes_inside_groups(layout: Any) -> None:
    for nid, nbox in layout.nodes.items():
        gid = layout.node_meta[nid].get("group")
        if gid is None or gid not in layout.groups:
            continue
        gbox = layout.groups[gid]
        assert nbox.x >= gbox.x - 1e-6, f"{nid} left {nbox.x} < group {gid} left {gbox.x}"
        assert nbox.y >= gbox.y - 1e-6, f"{nid} top {nbox.y} < group {gid} top {gbox.y}"
        assert nbox.right <= gbox.right + 1e-6, f"{nid} right {nbox.right} > group {gid} right {gbox.right}"
        assert nbox.bottom <= gbox.bottom + 1e-6, f"{nid} bottom {nbox.bottom} > group {gid} bottom {gbox.bottom}"


def _assert_valid_svg_and_min_font(svg: str) -> ET.Element:
    root = ET.fromstring(svg)
    assert root.tag.endswith("svg")
    # Every explicit font-size in SVG drawing units must be >= 11 (12 px CSS at TEXT_SCALE = 12/11)
    for elem in root.iter():
        style = elem.attrib.get("style", "")
        for match in re.finditer(r"font-size\s*:\s*([0-9.]+)px", style):
            assert float(match.group(1)) >= 11.0, f"Font size below 11 SVG units: {match.group(0)}"
        fs_attr = elem.attrib.get("font-size")
        if fs_attr is not None:
            num = float(re.sub(r"[^0-9.]", "", fs_attr))
            assert num >= 11.0, f"font-size attribute below 11 SVG units: {fs_attr}"
    return root


def _build_mixed_canvas() -> dict[str, Any]:
    return {
        "title": "混合流程与多泳道画布",
        "groups": [
            {"id": "prep", "label": "准备阶段", "kind": "phase", "layout": "flow"},
            {"id": "search", "label": "探索阶段", "kind": "phase", "layout": "lanes"},
            {"id": "lane_a", "parent": "search", "label": "泳道 A", "kind": "lane", "layout": "generations"},
            {"id": "lane_b", "parent": "search", "label": "泳道 B", "kind": "lane", "layout": "generations"},
            {
                "id": "lane_c",
                "parent": "search",
                "label": "泳道 C（折叠）",
                "kind": "lane",
                "layout": "generations",
                "collapsed": True,
            },
            {"id": "lane_d", "parent": "search", "label": "泳道 D", "kind": "lane", "layout": "generations"},
            {"id": "final", "label": "收尾阶段", "kind": "phase", "layout": "flow"},
        ],
        "nodes": [
            {"id": "p_start", "group": "prep", "kind": "start", "name": "启动", "state": "done"},
            {
                "id": "p_calib",
                "group": "prep",
                "kind": "step",
                "name": "校准数据",
                "summary": "已校验",
                "state": "done",
            },
            {"id": "p_gate", "group": "prep", "kind": "gate", "name": "准入判定", "state": "done"},
            {
                "id": "a0",
                "group": "lane_a",
                "kind": "candidate",
                "gen": 0,
                "name": "A 基案",
                "state": "done",
                "outcome": "accepted",
                "quality": 0.45,
            },
            {
                "id": "a1",
                "group": "lane_a",
                "kind": "candidate",
                "gen": 1,
                "name": "A 变体1",
                "summary": "稳定提升",
                "state": "done",
                "outcome": "accepted",
                "quality": 0.88,
            },
            {
                "id": "a2",
                "group": "lane_a",
                "kind": "candidate",
                "gen": 2,
                "name": "A 变体2",
                "state": "running",
                "quality": 0.65,
            },
            {
                "id": "b0",
                "group": "lane_b",
                "kind": "candidate",
                "gen": 0,
                "name": "B 基案",
                "state": "done",
                "outcome": "rejected",
                "quality": 0.30,
            },
            {"id": "b1", "group": "lane_b", "kind": "candidate", "gen": 1, "name": "B 变体1", "state": "failed"},
            {"id": "c0", "group": "lane_c", "kind": "candidate", "gen": 0, "name": "C-0", "state": "done"},
            {"id": "c1", "group": "lane_c", "kind": "candidate", "gen": 1, "name": "C-1", "state": "done"},
            {"id": "c2", "group": "lane_c", "kind": "candidate", "gen": 1, "name": "C-2", "state": "running"},
            {"id": "c3", "group": "lane_c", "kind": "candidate", "gen": 2, "name": "C-3", "state": "failed"},
            {"id": "d0", "group": "lane_d", "kind": "candidate", "gen": 0, "name": "D 基案", "state": "pending"},
            {"id": "f_merge", "group": "final", "kind": "step", "name": "汇总对比", "state": "pending"},
            {"id": "f_end", "group": "final", "kind": "end", "name": "结束", "state": "pending"},
        ],
        "edges": [
            {"from": "p_start", "to": "p_calib", "kind": "flow"},
            {"from": "p_calib", "to": "p_gate", "kind": "flow"},
            {"from": "p_gate", "to": "p_calib", "kind": "loop", "label": "重试校准"},
            {"from": "p_gate", "to": "a0", "kind": "spawn"},
            {"from": "p_gate", "to": "c0", "kind": "spawn"},
            {"from": "a0", "to": "a1", "kind": "parent"},
            {"from": "a1", "to": "a2", "kind": "parent"},
            {"from": "b0", "to": "b1", "kind": "parent"},
            {"from": "b0", "to": "a1", "kind": "ref"},
            {"from": "c0", "to": "c1", "kind": "parent"},
            {"from": "c1", "to": "c2", "kind": "parent"},
            {"from": "c1", "to": "c3", "kind": "parent"},
            {"from": "b1", "to": "f_merge", "kind": "on_error", "label": "异常回退"},
            {"from": "a1", "to": "f_merge", "kind": "merge"},
            {"from": "c2", "to": "f_merge", "kind": "merge"},
            {"from": "f_merge", "to": "f_end", "kind": "flow"},
        ],
        "best": "a1",
        "focus": "a2",
    }


# ---------------------------------------------------------------------------
# 1. check_graph validation tests
# ---------------------------------------------------------------------------


class TestCheckGraph:
    def test_valid_mixed_canvas_and_minimal(self) -> None:
        assert check_graph(_build_mixed_canvas()) is None
        assert check_graph({"nodes": []}) is None
        assert (
            check_graph(
                {
                    "groups": [{"id": "g1", "label": "G1", "kind": "cluster", "layout": "grid"}],
                    "nodes": [
                        {
                            "id": "n1",
                            "group": "g1",
                            "kind": "candidate",
                            "state": "done",
                            "quality": 0.75,
                            "metrics": [{"id": "score", "value": 0.9, "direction": "max"}],
                            "stage": {"label": "评估", "index": 1, "total": 3},
                            "activity": "处理中",
                        }
                    ],
                    "edges": [{"from": "n1", "to": "g1", "kind": "ref", "label": "归属"}],
                }
            )
            is None
        )

    @pytest.mark.parametrize(
        ("bad_data", "expected_field"),
        [
            (
                {
                    "groups": [{"id": "g1", "label": "G1", "kind": "phase", "layout": "radial"}],
                    "nodes": [],
                },
                "data.groups[0].layout",
            ),
            (
                {
                    "groups": [{"id": "g1", "label": "G1", "kind": "unknown_kind", "layout": "flow"}],
                    "nodes": [],
                },
                "data.groups[0].kind",
            ),
            (
                {
                    "groups": [
                        {"id": "g1", "label": "G1", "kind": "phase", "layout": "flow"},
                        {"id": "g1", "label": "G1 dup", "kind": "phase", "layout": "flow"},
                    ],
                    "nodes": [],
                },
                "data.groups[1].id",
            ),
            (
                {
                    "groups": [{"id": "g1", "label": "G1", "kind": "phase", "layout": "flow", "collapsed": "yes"}],
                    "nodes": [],
                },
                "data.groups[0].collapsed",
            ),
            (
                {
                    "groups": [{"id": "g1", "label": "G1", "kind": "phase", "layout": "flow", "parent": "missing"}],
                    "nodes": [],
                },
                "data.groups[0].parent",
            ),
            (
                {
                    "groups": [{"id": "g1", "label": "G1", "kind": "phase", "layout": "flow", "parent": "g1"}],
                    "nodes": [],
                },
                "data.groups[0].parent",
            ),
            (
                {
                    "groups": [
                        {"id": "a", "label": "A", "kind": "phase", "layout": "flow", "parent": "c"},
                        {"id": "b", "label": "B", "kind": "phase", "layout": "flow", "parent": "a"},
                        {"id": "c", "label": "C", "kind": "phase", "layout": "flow", "parent": "b"},
                    ],
                    "nodes": [],
                },
                "data.groups",
            ),
            (
                {
                    "nodes": [
                        {"id": "n1", "state": "done"},
                        {"id": "n1", "state": "pending"},
                    ]
                },
                "data.nodes[1].id",
            ),
            (
                {"nodes": [{"id": "n1", "group": "ghost", "state": "done"}]},
                "data.nodes[0].group",
            ),
            (
                {"nodes": [{"id": "n1", "kind": "widget", "state": "done"}]},
                "data.nodes[0].kind",
            ),
            (
                {"nodes": [{"id": "n1", "state": "sleeping"}]},
                "data.nodes[0].state",
            ),
            (
                {"nodes": [{"id": "n1", "state": "done", "quality": 1.2}]},
                "data.nodes[0].quality",
            ),
            (
                {"nodes": [{"id": "n1", "state": "done", "quality": True}]},
                "data.nodes[0].quality",
            ),
            (
                {
                    "nodes": [{"id": "n1", "state": "done"}],
                    "edges": [{"from": "n1", "to": "nowhere", "kind": "flow"}],
                },
                "data.edges[0].to",
            ),
            (
                {
                    "nodes": [{"id": "n1", "state": "done"}],
                    "edges": [{"from": "nowhere", "to": "n1", "kind": "flow"}],
                },
                "data.edges[0].from",
            ),
            (
                {
                    "nodes": [{"id": "n1", "state": "done"}],
                    "edges": [{"from": "n1", "to": "n1", "kind": "teleport"}],
                },
                "data.edges[0].kind",
            ),
            (
                {
                    "nodes": [{"id": "n1", "state": "done"}],
                    "edges": [{"from": "n1", "to": "n1", "kind": "flow", "label": 42}],
                },
                "data.edges[0].label",
            ),
            (
                {"nodes": [{"id": "n1", "state": "done", "stage": {"label": "s", "index": 3, "total": 2}}]},
                "data.nodes[0].stage",
            ),
        ],
    )
    def test_rejects_invalid_graph_payloads(self, bad_data: dict[str, Any], expected_field: str) -> None:
        err = check_graph(bad_data)
        assert err is not None, f"Expected error at {expected_field}"
        assert err[0] == expected_field


# ---------------------------------------------------------------------------
# 2. Mixed canvas rendering, collapsing, overlap & SVG contract checks
# ---------------------------------------------------------------------------


def test_mixed_canvas_renders_valid_svg_without_overlaps() -> None:
    raw = _build_mixed_canvas()
    collapsed = collapse_groups(raw)
    layout = layout_graph(collapsed, width=920)

    _assert_no_node_overlaps(layout.nodes)
    _assert_nodes_inside_groups(layout)

    # Sibling groups must not overlap each other
    top_gids = ["prep", "search", "final"]
    for i in range(len(top_gids)):
        for j in range(i + 1, len(top_gids)):
            assert not _boxes_overlap(layout.groups[top_gids[i]], layout.groups[top_gids[j]])
    lane_gids = ["lane_a", "lane_b", "lane_c", "lane_d"]
    for i in range(len(lane_gids)):
        for j in range(i + 1, len(lane_gids)):
            assert not _boxes_overlap(layout.groups[lane_gids[i]], layout.groups[lane_gids[j]])

    svg, legend = render_graph(raw, width=920)
    _assert_valid_svg_and_min_font(svg)

    # Ordinary clickable node attributes
    assert 'class="graph-node lineage-node"' in svg
    assert 'data-node-id="a1"' in svg
    assert 'data-inspect-node="a1"' in svg
    assert "data-ref=" in svg
    assert 'tabindex="0" role="button"' in svg
    assert 'data-best="1"' in svg
    assert "★ A 变体1" in svg
    assert 'data-node-outcome="accepted"' in svg
    assert 'data-node-outcome="rejected"' in svg

    # Collapsed summary node attributes and exact state counts (lane_c: 2 done, 1 running, 1 failed)
    assert 'class="graph-node summary-node"' in svg
    assert 'data-toggle-group="lane_c"' in svg
    assert "完成 2 · 进行 1 · 失败 1" in svg
    # Collapsed member nodes should not be rendered individually
    assert 'data-node-id="c0"' not in svg
    assert 'data-node-id="c3"' not in svg

    # Redirected boundary edges must point to the summary node
    summary_id = next(n["id"] for n in collapsed["nodes"] if n.get("kind") == "summary")
    assert f'data-from="p_gate" data-to="{summary_id}"' in svg
    assert f'data-from="{summary_id}" data-to="f_merge"' in svg

    # Edge kinds and distinct styling
    assert 'data-edge-kind="loop"' in svg
    assert 'data-edge-kind="ref"' in svg
    assert 'data-edge-kind="spawn"' in svg
    assert 'data-edge-kind="on_error"' in svg
    assert 'data-edge-kind="merge"' in svg
    assert "stroke-dasharray:6 4" in svg  # loop
    assert "stroke-dasharray:5 4" in svg  # on_error
    assert "stroke-dasharray:4 4" in svg  # ref
    assert "var(--s4)" in svg  # on_error warning color (token_color('amber') -> var(--s4))

    # Legend covers key elements
    assert "当前最优" in legend
    assert "循环回边" in legend
    assert "出错分支" in legend
    assert "分支派生" in legend


def test_auto_collapse_respects_threshold_and_explicit_false() -> None:
    nodes = [{"id": f"n{i}", "group": "big", "kind": "candidate", "gen": i % 4, "state": "done"} for i in range(85)]
    nodes += [{"id": f"k{i}", "group": "keep", "kind": "candidate", "gen": i % 4, "state": "done"} for i in range(85)]
    data: dict[str, Any] = {
        "groups": [
            {"id": "big", "label": "自动折叠组", "kind": "cluster", "layout": "generations"},
            {"id": "keep", "label": "保持展开组", "kind": "cluster", "layout": "generations", "collapsed": False},
        ],
        "nodes": nodes,
        "edges": [],
    }
    collapsed = collapse_groups(data, max_group_nodes=80)
    by_gid = {g["id"]: g for g in collapsed["groups"]}
    assert by_gid["big"]["collapsed"] is True
    assert by_gid["keep"]["collapsed"] is False
    assert sum(1 for n in collapsed["nodes"] if n["group"] == "big" and n["kind"] == "summary") == 1
    assert sum(1 for n in collapsed["nodes"] if n["group"] == "keep" and n["kind"] == "candidate") == 85

    # Idempotency check
    collapsed_twice = collapse_groups(collapsed, max_group_nodes=80)
    assert len(collapsed_twice["nodes"]) == len(collapsed["nodes"])


def test_grid_layout_wraps_without_overlap() -> None:
    data: dict[str, Any] = {
        "groups": [{"id": "cards", "label": "候选网格", "kind": "cluster", "layout": "grid"}],
        "nodes": [
            {"id": f"g{i}", "group": "cards", "kind": "candidate", "name": f"条目 {i}", "state": "done"}
            for i in range(10)
        ],
        "edges": [],
    }
    assert check_graph(data) is None
    layout = layout_graph(data, width=760)
    _assert_no_node_overlaps(layout.nodes)
    _assert_nodes_inside_groups(layout)
    distinct_ys = {round(b.y, 1) for b in layout.nodes.values()}
    assert len(distinct_ys) >= 2
    svg, _ = render_graph(data, width=760)
    _assert_valid_svg_and_min_font(svg)


def test_empty_graph_renders_placeholder() -> None:
    svg, legend = render_graph({"groups": [], "nodes": [], "edges": []})
    assert "empty" in svg
    assert legend == ""


# ---------------------------------------------------------------------------
# 3. Equivalence converters: steps_to_graph & lineage_to_graph
# ---------------------------------------------------------------------------


def test_steps_to_graph_equivalence() -> None:
    steps_data: dict[str, Any] = {
        "title": "实验步骤",
        "steps": [
            {"id": "prep", "title": "准备", "status": "done", "detail": "完成检查", "next": "run"},
            {
                "id": "run",
                "title": "执行",
                "status": "running",
                "next": [
                    {"to": "eval", "kind": "exit"},
                    {"to": "prep", "kind": "loop", "label": "重跑"},
                    {"to": "recover", "kind": "on_error"},
                ],
            },
            {"id": "eval", "title": "评估", "status": "pending"},
            {"id": "recover", "title": "恢复", "status": "failed"},
        ],
    }
    graph = steps_to_graph(steps_data)
    assert check_graph(graph) is None
    assert len(graph["groups"]) == 1
    assert graph["groups"][0]["layout"] == "flow"
    assert len(graph["nodes"]) == 4
    kinds = {(e["from"], e["to"]): e["kind"] for e in graph["edges"]}
    assert kinds[("prep", "run")] == "flow"
    assert kinds[("run", "eval")] == "flow"
    assert kinds[("run", "prep")] == "loop"
    assert kinds[("run", "recover")] == "on_error"

    svg, _ = render_graph(graph, width=920)
    _assert_valid_svg_and_min_font(svg)
    for sid in ("prep", "run", "eval", "recover"):
        assert f'data-node-id="{sid}"' in svg


def test_lineage_to_graph_equivalence_and_lane_id_collision() -> None:
    lineage_data: dict[str, Any] = {
        "title": "候选谱系",
        "lanes": [
            {"id": "lineage", "label": "主分支", "role": "primary"},
            {"id": "aux", "label": "辅助分支", "role": "teal"},
        ],
        "nodes": [
            {"id": "n0", "lane": "lineage", "gen": 0, "name": "起点", "state": "done", "quality": 0.4},
            {
                "id": "n1",
                "lane": "lineage",
                "gen": 1,
                "parent": "n0",
                "name": "子案",
                "summary": "最优结果",
                "state": "done",
                "outcome": "accepted",
                "quality": 0.9,
            },
            {
                "id": "n2",
                "lane": "aux",
                "gen": 1,
                "parent": "n0",
                "insp": ["n1"],
                "name": "交叉参考",
                "state": "running",
                "quality": 0.6,
            },
        ],
        "best": "n1",
    }
    graph = lineage_to_graph(lineage_data)
    assert check_graph(graph) is None
    top_groups = [g for g in graph["groups"] if "parent" not in g]
    assert len(top_groups) == 1
    assert top_groups[0]["layout"] == "lanes"
    child_groups = [g for g in graph["groups"] if g.get("parent") == top_groups[0]["id"]]
    assert {g["id"] for g in child_groups} == {"lineage", "aux"}
    assert all(g["layout"] == "generations" for g in child_groups)

    edge_triples = {(e["from"], e["to"], e["kind"]) for e in graph["edges"]}
    assert ("n0", "n1", "parent") in edge_triples
    assert ("n0", "n2", "parent") in edge_triples
    assert ("n1", "n2", "ref") in edge_triples

    svg, _ = render_graph(graph, width=920)
    _assert_valid_svg_and_min_font(svg)
    assert 'data-best="1"' in svg
    assert 'data-edge-kind="ref"' in svg


# ---------------------------------------------------------------------------
# 4. 500-node stress & performance benchmark
# ---------------------------------------------------------------------------


def test_500_node_graph_renders_under_two_seconds() -> None:
    groups: list[dict[str, Any]] = [
        {"id": "prep", "label": "准备", "kind": "phase", "layout": "flow"},
        {"id": "lanes_root", "label": "多泳道", "kind": "phase", "layout": "lanes"},
    ]
    nodes: list[dict[str, Any]] = [
        {"id": "s0", "group": "prep", "kind": "start", "name": "开始", "state": "done"},
        {"id": "s1", "group": "prep", "kind": "step", "name": "初始化", "state": "done"},
        {"id": "s2", "group": "prep", "kind": "step", "name": "分发", "state": "done"},
    ]
    edges: list[dict[str, Any]] = [
        {"from": "s0", "to": "s1", "kind": "flow"},
        {"from": "s1", "to": "s2", "kind": "flow"},
    ]

    remaining = 497
    lane_count = 5
    per_lane = remaining // lane_count
    states = ("done", "done", "done", "running", "failed", "pending")
    idx_global = 0
    for l_idx in range(lane_count):
        lid = f"L{l_idx}"
        groups.append(
            {
                "id": lid,
                "parent": "lanes_root",
                "label": f"泳道 {l_idx + 1}",
                "kind": "lane",
                "layout": "generations",
                "collapsed": False,
            }
        )
        count = per_lane + (remaining % lane_count if l_idx == lane_count - 1 else 0)
        prev_in_gen: str | None = None
        for j in range(count):
            nid = f"c{idx_global:04d}"
            gen = j % 10
            nodes.append(
                {
                    "id": nid,
                    "group": lid,
                    "kind": "candidate",
                    "gen": gen,
                    "name": f"节点 {idx_global}",
                    "state": states[idx_global % len(states)],
                    "quality": (idx_global % 100) / 100.0,
                }
            )
            if j == 0:
                edges.append({"from": "s2", "to": nid, "kind": "spawn"})
            elif prev_in_gen is not None:
                edges.append({"from": prev_in_gen, "to": nid, "kind": "parent"})
            if j % 11 == 0 and j > 0:
                edges.append({"from": f"c{idx_global - 1:04d}", "to": nid, "kind": "ref"})
            prev_in_gen = nid
            idx_global += 1

    assert len(nodes) == 500
    data: dict[str, Any] = {"groups": groups, "nodes": nodes, "edges": edges, "best": "c0005"}
    assert check_graph(data) is None

    t0 = time.perf_counter()
    svg, legend = render_graph(data, width=1100)
    elapsed = time.perf_counter() - t0

    assert elapsed < 2.0, f"500-node render took {elapsed:.3f}s (>= 2.0s budget)"
    _assert_valid_svg_and_min_font(svg)
    assert legend
    assert svg.count('class="graph-node lineage-node"') == 500
    print(f"[bench] 500-node uncollapsed graph rendered in {elapsed:.4f}s (svg={len(svg)} bytes)")


def test_explicit_summary_node_and_cross_group_routing() -> None:
    data: dict[str, Any] = {
        "groups": [
            {"id": "g1", "label": "阶段 1", "kind": "phase", "layout": "flow"},
            {"id": "g2", "label": "阶段 2", "kind": "phase", "layout": "generations"},
            {"id": "g3", "label": "阶段 3", "kind": "phase", "layout": "flow"},
        ],
        "nodes": [
            {"id": "n1", "group": "g1", "kind": "step", "name": "准备", "state": "done"},
            {"id": "c1", "group": "g2", "kind": "candidate", "name": "候选1", "gen": 0, "state": "done"},
            {"id": "c2", "group": "g2", "kind": "candidate", "name": "候选2", "gen": 1, "state": "done"},
            {
                "id": "sum1",
                "group": "g3",
                "kind": "summary",
                "name": "最终推荐",
                "summary": "推荐部署 c12",
                "state": "done",
            },
        ],
        "edges": [
            {"from": "n1", "to": "c1", "kind": "flow"},
            {"from": "c1", "to": "c2", "kind": "parent"},
            {"from": "n1", "to": "sum1", "kind": "ref"},
        ],
    }
    svg, _ = render_graph(data, width=640)
    _assert_valid_svg_and_min_font(svg)
    assert "推荐部署 c12" in svg
    assert "完成 0 · 进行 0 · 失败 0" not in svg
    assert "data-toggle-group=" not in svg
    layout = layout_graph(data, width=640)
    # Generation column label sits strictly ABOVE candidate cards (header band)
    assert layout.gen_columns["g2"][0][2] < layout.nodes["c1"].y


def test_graph_canvas_multi_lane_views() -> None:
    """Multi-lane graphs expose focused solo SVG views per lane (including uncollapsed view of folded lanes)."""
    from grove.web.canvas import _graph_canvas

    panel = {"id": "mixed-graph", "type": "graph", "title": "多泳道画布", "data": _build_mixed_canvas()}
    canvas, _ = _graph_canvas(panel, width=900)
    lane_views = canvas["lane_views"]
    assert [lv["id"] for lv in lane_views] == ["lane_a", "lane_b", "lane_c", "lane_d"]

    by_id = {lv["id"]: lv for lv in lane_views}
    assert by_id["lane_a"]["count"] == 3
    assert by_id["lane_c"]["count"] == 4
    # Solo view of a collapsed lane expands its cards so the user can inspect every node inside it
    _assert_valid_svg_and_min_font(by_id["lane_c"]["svg_html"])
    assert 'data-node-id="c0"' in by_id["lane_c"]["svg_html"]
    assert 'data-node-id="c3"' in by_id["lane_c"]["svg_html"]
    assert 'data-node-id="a0"' not in by_id["lane_c"]["svg_html"]

    # Single-lane graph should not emit a redundant lane switcher
    single_panel = {
        "id": "single-lane",
        "type": "graph",
        "title": "单泳道",
        "data": {
            "groups": [{"id": "only", "label": "仅一泳道", "kind": "lane", "layout": "flow"}],
            "nodes": [{"id": "n1", "group": "only", "kind": "step", "name": "步骤1", "state": "done"}],
            "edges": [],
        },
    }
    single_canvas, _ = _graph_canvas(single_panel, width=900)
    assert single_canvas["lane_views"] == []

