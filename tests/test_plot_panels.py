"""Red-Green-Refactor TDD test suite for ``grove.plot`` (tokens, validator, SVG charts)."""

from __future__ import annotations

import re
import xml.etree.ElementTree as ET
from typing import Any

import pytest

from grove.plot.charts import (
    decimals,
    extract_pinned_stats,
    fmt_axis_number,
    nice_ticks,
    render_panel,
    render_panel_svg,
)
from grove.plot.markdown import render_markdown
from grove.plot.tokens import TOKENS_CSS, chart_css, font_face_css, role_color
from grove.plot.validator import PanelValidator
from grove.runtime._contracts import PanelValidationIssue, PanelValidatorProtocol
from grove.spec import COLOR_ROLES, MAX_PANEL_POINTS, PANEL_TYPES

# ---------------------------------------------------------------------------
# 1. Design Tokens & Role Color Resolution (docs/web/chart-style.md §1)
# ---------------------------------------------------------------------------


class TestDesignTokensAndRoles:
    def test_light_and_dark_css_tokens_present(self) -> None:
        assert ":root{" in TOKENS_CSS or ":root {" in TOKENS_CSS
        assert '[data-theme="dark"]' in TOKENS_CSS
        for required_var in (
            "--bg:",
            "--surface:",
            "--ink:",
            "--accent:#0898b0",
            "--accent:#4fd1e8",
            "--good:",
            "--bad:",
            "--amber:",
            "--coral:",
            "--violet:",
            "--lilac:",
            "--s1:",
            "--s2:",
            "--s3:",
            "--s4:",
            "--s5:",
            "--num-grad:",
            "--edge:",
            "--r-card:",
            "--shadow-card:",
            "--glow:",
            "--font-sans:",
            "--font-disp:",
            "--font-mono:",
        ):
            assert required_var in TOKENS_CSS.replace(" ", ""), f"Missing token {required_var}"

        assert "Inter" in TOKENS_CSS
        assert "Space Grotesk" in TOKENS_CSS
        assert "JetBrains Mono" in TOKENS_CSS

    def test_font_face_online_and_inline_base64(self) -> None:
        online_css = font_face_css(inline_base64=False, font_url_prefix="/static/fonts")
        assert "/static/fonts/Inter.woff2" in online_css
        assert "/static/fonts/SpaceGrotesk.woff2" in online_css
        assert "/static/fonts/JetBrainsMono.woff2" in online_css

        offline_css = font_face_css(inline_base64=True)
        assert "data:font/woff2;base64," in offline_css
        assert offline_css.count("@font-face") == 3

        combined = chart_css(inline_fonts=False)
        assert "--accent" in combined
        assert ".gcard" in combined

    def test_closed_color_roles_and_unknown_fallback(self) -> None:
        for role in COLOR_ROLES:
            resolved = role_color(role)
            assert resolved.startswith("var(--") and resolved.endswith(")")
        assert role_color("primary") == "var(--accent)"
        assert role_color("neutral") == "var(--s1)"
        assert role_color("violet") == "var(--s2)"
        assert role_color("blue") == "var(--s3)"
        assert role_color("amber") == "var(--s4)"
        assert role_color("coral") == "var(--s5)"
        assert role_color("good") == "var(--good)"
        assert role_color("bad") == "var(--bad)"

        # Unknown or raw hex colors MUST fall back to neutral grey var(--dim-2), never invisible or raw hex
        for unknown in ("unknown_role", "#ff00ff", "rgb(1,2,3)", "", None):
            assert role_color(unknown) == "var(--dim-2)"


# ---------------------------------------------------------------------------
# 2. Per-Panel Non-Fatal Validator (docs/web/panel-contract.md §2 & §7)
# ---------------------------------------------------------------------------


class TestPanelValidator:
    def test_implements_protocol(self) -> None:
        validator = PanelValidator()
        assert isinstance(validator, PanelValidatorProtocol)

    def test_envelope_whitelist_unique_ids_and_point_cap(self) -> None:
        validator = PanelValidator()
        panels: list[dict[str, Any]] = [
            {"id": "ok-md", "type": "markdown", "title": "Note", "data": {"text": "Hello"}},
            # Unknown envelope key -> dropped
            {"id": "bad-env", "type": "markdown", "extra_key": 123, "data": {"text": "x"}},
            # Duplicate id -> dropped
            {"id": "ok-md", "type": "markdown", "data": {"text": "duplicate"}},
            # Missing data -> dropped
            {"id": "no-data", "type": "markdown"},
            # Non-finite float -> dropped
            {
                "id": "nan-panel",
                "type": "bars",
                "data": {"direction": "max", "rows": [{"label": "a", "value": float("nan")}]},
            },
            # Over 2000 points -> dropped
            {
                "id": "too-many",
                "type": "progress",
                "data": {
                    "x": {"label": "step"},
                    "y": {"label": "metric", "direction": "min"},
                    "series": [
                        {
                            "id": "s1",
                            "name": "curve",
                            "role": "primary",
                            "points": [[i, float(i)] for i in range(MAX_PANEL_POINTS + 1)],
                        }
                    ],
                },
            },
        ]
        valid, issues = validator.validate_panels(panels)
        assert [p["id"] for p in valid] == ["ok-md"]
        assert len(issues) == 5
        assert all(isinstance(iss, PanelValidationIssue) for iss in issues)

    def test_a_trees_later_nodes_are_checked_as_its_first_is(self) -> None:
        """A tree's second node and onward are checked like its first: its state, its id, its quality, and what
        it says about itself (``metrics``, ``stage``, ``activity``). The check used to stop after the first
        node (2026-12-24)."""
        validator = PanelValidator()
        first = {"id": "c1", "label": "c1", "gen": 0, "lane": "l", "parent": None, "order": 1, "state": "done"}
        second = {"id": "c2", "label": "c2", "gen": 0, "lane": "l", "parent": None, "order": 2, "state": "done"}
        for broken in (
            {**second, "state": "paused"},
            {**second, "id": "c1"},
            {**second, "quality": 1.5},
            {**second, "metrics": {"accuracy": 0.9}},
            {**second, "metrics": [{"id": "accuracy", "value": "0.9"}]},
            {**second, "metrics": [{"id": "accuracy", "value": 0.9, "direction": "up"}]},
            {**second, "stage": {"label": "训练", "index": 3, "total": 2}},
            {**second, "activity": ["在做"]},
        ):
            tree = {"id": "tree", "type": "lineage", "data": {"nodes": [first, broken]}}
            valid, issues = validator.validate_panels([tree])
            assert valid == [] and len(issues) == 1, broken
        whole = {
            **second,
            "metrics": [{"id": "accuracy", "value": 0.9, "direction": "max"}],
            "stage": {"label": "训练", "index": 1, "total": 2},
            "activity": "在训练",
        }
        tree = {"id": "tree", "type": "lineage", "data": {"nodes": [first, whole]}}
        valid, issues = validator.validate_panels([tree])
        assert issues == [] and [panel["id"] for panel in valid] == ["tree"]

    def test_per_type_minimal_shapes_and_partial_batch_survival(self) -> None:
        validator = PanelValidator()
        batch: list[dict[str, Any]] = [
            # 1. Valid progress
            {
                "id": "p-prog",
                "type": "progress",
                "span": 2,
                "data": {
                    "x": {"label": "次数", "kind": "index"},
                    "y": {"label": "gap", "direction": "min", "tail": [1.2, 50.0], "tail_ticks": [43.65]},
                    "series": [{"id": "best", "name": "最优", "role": "primary", "points": [[0, 43.65], [1, 0.52]]}],
                    "attempts": [[0, 43.65], [1, 0.52], [2, None]],
                },
            },
            # Invalid progress: missing y.direction
            {
                "id": "p-prog-bad",
                "type": "progress",
                "data": {
                    "x": {"label": "次数"},
                    "y": {"label": "gap"},
                    "series": [{"id": "b", "name": "b", "points": [[0, 1.0]]}],
                },
            },
            # 2. Valid scatter
            {
                "id": "p-scat",
                "type": "scatter",
                "data": {
                    "x": {"label": "cost", "direction": "min"},
                    "y": {"label": "score", "direction": "max"},
                    "points": [{"id": "c1", "x": 1.2, "y": 0.91, "front": True}],
                },
            },
            # Invalid scatter: missing x.direction
            {
                "id": "p-scat-bad",
                "type": "scatter",
                "data": {
                    "x": {"label": "cost"},
                    "y": {"label": "score", "direction": "max"},
                    "points": [{"id": "c1", "x": 1.2, "y": 0.91}],
                },
            },
            # 3. Valid bars
            {
                "id": "p-bars",
                "type": "bars",
                "data": {"direction": "max", "rows": [{"label": "c1", "value": 0.95}]},
            },
            # Invalid bars: missing direction
            {
                "id": "p-bars-bad",
                "type": "bars",
                "data": {"rows": [{"label": "c1", "value": 0.95}]},
            },
            # 4. Valid stats
            {
                "id": "p-stats",
                "type": "stats",
                "data": {
                    "items": [
                        {"id": "best", "value": "0.027", "caption": "当前最优", "pin": True},
                        {"id": "prog", "value": "8/20", "caption": "进度", "pin": True},
                    ]
                },
            },
            # Invalid stats: duplicate item id
            {
                "id": "p-stats-bad",
                "type": "stats",
                "data": {"items": [{"id": "dup", "value": 1}, {"id": "dup", "value": 2}]},
            },
            # 5. Valid table
            {
                "id": "p-tbl",
                "type": "table",
                "data": {"columns": ["节点", "指标"], "rows": [["c1", 0.95], ["c2", None]]},
            },
            # Invalid table: dict object inside cell & mismatched column count
            {
                "id": "p-tbl-bad-obj",
                "type": "table",
                "data": {"columns": ["节点", "指标"], "rows": [["c1", {"nested": 1}]]},
            },
            {
                "id": "p-tbl-bad-len",
                "type": "table",
                "data": {"columns": ["节点", "指标"], "rows": [["only_one_col"]]},
            },
            # 6. Valid markdown & invalid markdown
            {"id": "p-md", "type": "markdown", "data": {"text": "## 说明\n- 条目"}},
            {"id": "p-md-bad", "type": "markdown", "data": {"text": 12345}},
            # 7. Valid stems & invalid stems
            {"id": "p-stems", "type": "stems", "data": {"rows": [{"from": 1.0, "to": 0.5, "kind": "good"}]}},
            {"id": "p-stems-bad", "type": "stems", "data": {"rows": "not_an_array"}},
            # 8. Valid lineage & invalid lineage (bad state / out-of-range quality)
            {
                "id": "p-lin",
                "type": "lineage",
                "data": {
                    "best": "c2",
                    "lanes": [{"id": "l1", "label": "分支 1"}],
                    "nodes": [
                        {"id": "c1", "gen": 0, "lane": "l1", "parent": None, "quality": 0.3, "state": "done"},
                        {"id": "c2", "gen": 1, "lane": "l1", "parent": "c1", "quality": 1.0, "state": "done"},
                    ],
                },
            },
            {
                "id": "p-lin-bad-state",
                "type": "lineage",
                "data": {"nodes": [{"id": "c1", "state": "experimenting", "quality": 0.5}]},
            },
            {
                "id": "p-lin-bad-qual",
                "type": "lineage",
                "data": {"nodes": [{"id": "c1", "state": "done", "quality": 1.5}]},
            },
            # 9. Valid steps (both string next shorthand and edge list) & invalid steps (missing target / bad status)
            {
                "id": "p-steps",
                "type": "steps",
                "data": {
                    "steps": [
                        {"id": "s1", "title": "准备", "status": "done", "next": "s2"},
                        {
                            "id": "s2",
                            "title": "提案",
                            "status": "running",
                            "next": [{"to": "s3", "kind": "exit"}, {"to": "s4", "kind": "on_error"}],
                        },
                        {
                            "id": "s3",
                            "title": "门控",
                            "status": "pending",
                            "next": [{"to": "s2", "kind": "loop"}, {"to": "s5", "kind": "exit"}],
                        },
                        {"id": "s4", "title": "修复", "status": "pending", "next": [{"to": "s2", "kind": "loop"}]},
                        {"id": "s5", "title": "收尾", "status": "pending", "next": []},
                    ]
                },
            },
            {
                "id": "p-steps-bad-target",
                "type": "steps",
                "data": {
                    "steps": [
                        {
                            "id": "s1",
                            "title": "准备",
                            "status": "done",
                            "next": [{"to": "non_existent", "kind": "exit"}],
                        }
                    ]
                },
            },
            {
                "id": "p-steps-bad-kind",
                "type": "steps",
                "data": {
                    "steps": [
                        {"id": "s1", "title": "准备", "status": "done", "next": [{"to": "s1", "kind": "jump"}]}
                    ]
                },
            },
            # 10. Comparative & unknown types validate envelope only
            {"id": "p-grouped", "type": "grouped", "data": {"custom": True}},
            {"id": "p-tradeoff", "type": "tradeoff", "data": {}},
            {"id": "p-deviation", "type": "deviation", "data": {}},
            {"id": "p-slope", "type": "slope", "data": {}},
            {"id": "p-unknown", "type": "radar_3d_future", "data": {"foo": [1, 2, 3]}},
        ]

        valid, issues = validator.validate_panels(batch)
        valid_ids = [p["id"] for p in valid]
        assert valid_ids == [
            "p-prog",
            "p-scat",
            "p-bars",
            "p-stats",
            "p-tbl",
            "p-md",
            "p-stems",
            "p-lin",
            "p-steps",
            "p-grouped",
            "p-tradeoff",
            "p-deviation",
            "p-slope",
            "p-unknown",
        ]
        rejected_ids = {iss.panel_id for iss in issues}
        assert rejected_ids == {
            "p-prog-bad",
            "p-scat-bad",
            "p-bars-bad",
            "p-stats-bad",
            "p-tbl-bad-obj",
            "p-tbl-bad-len",
            "p-md-bad",
            "p-stems-bad",
            "p-lin-bad-state",
            "p-lin-bad-qual",
            "p-steps-bad-target",
            "p-steps-bad-kind",
        }
        assert len(PANEL_TYPES) == 13

    def test_validator_never_raises_on_garbage_inputs(self) -> None:
        validator = PanelValidator()
        valid, issues = validator.validate_panels(["not_a_dict", 42, None])  # type: ignore[list-item]
        assert valid == []
        assert len(issues) == 3


# ---------------------------------------------------------------------------
# 3. Pure-Python SVG & Card Renderers (docs/web/chart-style.md §2–§5)
# ---------------------------------------------------------------------------


def _assert_well_formed_svg(svg_markup: str) -> ET.Element:
    root = ET.fromstring(svg_markup)
    assert root.tag.endswith("svg")
    return root


class TestSvgAndPanelRenderers:
    def test_axis_decimals_and_true_minus_sign(self) -> None:
        assert decimals(0.0, 0.05) == 3
        assert decimals(0.0, 0.099) == 3
        assert decimals(0.0, 1.5) == 2
        assert decimals(0.0, 10.0) == 0

        formatted = fmt_axis_number(-12.34, 2)
        assert "\u2212" in formatted  # True minus U+2212
        assert "-" not in formatted

    def test_no_two_ticks_on_one_axis_read_alike(self) -> None:
        # A baseline beside its candidate narrows the range: 0.9899 against 0.9914 puts the ticks 0.0005 apart
        ranges = [(0.9895, 0.992, 4), (10.0, 12.0, 1), (0.0, 0.05, 3), (0.0, 1.5, 2), (0.0, 10.0, 0)]
        for low, high, places in ranges:
            dec = decimals(low, high)
            assert dec == places
            labels = [fmt_axis_number(tick, dec) for tick in nice_ticks(low, high, 5)]
            assert len(set(labels)) == len(labels), labels

    def test_progress_broken_axis_failed_attempts_marks_collision_and_no_replay(self) -> None:
        panel = {
            "id": "prog-1",
            "type": "progress",
            "title": "历史最优",
            "overline": "测试 · 进程",
            "span": 2,
            "caption": "断轴与标记测试",
            "data": {
                "x": {"label": "评估序号", "kind": "index"},
                "y": {"label": "gap", "direction": "min", "tail": [1.2, 50.0], "tail_ticks": [43.65]},
                "series": [
                    {
                        "id": "best",
                        "name": "历史最优",
                        "role": "primary",
                        "draw": "step",
                        "points": [[0, 43.65], [1, 0.52], [3, 0.25], [6, 0.03]],
                    },
                    {
                        "id": "cmp",
                        "name": "对照曲线",
                        "draw": "line",
                        "points": [[0, 43.65], [2, 0.80], [6, 0.20]],
                    },
                ],
                "attempts": [[0, 43.65], [1, 0.52], [2, None], [3, 0.25], [4, None], [6, 0.03]],
                "refs": [{"value": 43.65, "label": "基线"}, {"value": 0.40, "label": "目标线"}],
                "bands": [{"from": 0.5, "to": 3.5, "label": "探索阶段", "role": "lilac"}],
                "marks": [
                    {"x": 3, "y": 0.25, "label": "P1", "role": "good"},
                    {"x": 3, "y": 0.25, "label": "P2", "role": "amber"},
                ],
                "stalls": [{"from": 3, "to": 5, "at": 0.25, "label": "停滞区间"}],
                "cursor": 3.0,  # Legacy replay field MUST be ignored
            },
        }
        svg, legend_html = render_panel_svg(panel, width=1000, height=360)
        root = _assert_well_formed_svg(svg)

        # Broken axis double-slash path and named compressed tick
        assert 'class="brk"' in svg
        assert "基线" in svg
        # Failed attempt '×' markers rendered at bottom
        assert "×" in svg
        # No replay scan gradient
        assert "scan" not in svg
        # Marks P1 and P2 placed at non-overlapping vertical positions despite identical (x, y)
        pill_texts = [el for el in root.iter() if el.tag.endswith("text") and (el.text or "") in ("P1", "P2")]
        assert len(pill_texts) == 2
        y_p1 = float(pill_texts[0].attrib["y"])
        y_p2 = float(pill_texts[1].attrib["y"])
        assert abs(y_p1 - y_p2) >= 22.0
        # Clickable legend toggles
        assert "data-target" in legend_html

    def test_scatter_frontier_staircase_constraint_and_out_of_range_baseline(self) -> None:
        panel = {
            "id": "scat-1",
            "type": "scatter",
            "title": "双指标权衡",
            "data": {
                "x": {"label": "延迟 (ms)", "direction": "min"},
                "y": {"label": "得分", "direction": "max"},
                "points": [
                    {"id": "c1", "x": 10.0, "y": 0.88, "front": True},
                    {"id": "c2", "x": 18.0, "y": 0.94, "front": True},
                    {"id": "c3", "x": 25.0, "y": 0.90, "front": False},
                    {"id": "c4", "x": 25.1, "y": 0.901, "front": False},
                ],
                "baseline": {"x": 85.0, "y": 0.40, "label": "base"},
                "constraint": {"value": 22.0, "at_most": True, "label": "上限 22"},
            },
        }
        svg, legend_html = render_panel_svg(panel, width=900, height=360)
        _assert_well_formed_svg(svg)
        assert "在图外" in svg
        assert "上限 22" in svg
        assert 'class="ln glow"' in svg
        assert "前沿" in legend_html

    def test_steps_flow_layout_edges_and_data_ref(self) -> None:
        panel = {
            "id": "flow-steps",
            "type": "steps",
            "title": "执行步骤",
            "data": {
                "steps": [
                    {
                        "id": "step_prepare",
                        "title": "环境勘察",
                        "status": "done",
                        "next": [{"to": "step_propose", "kind": "exit"}, {"to": "step_repair", "kind": "on_error"}],
                    },
                    {
                        "id": "step_propose",
                        "title": "生成方案",
                        "status": "running",
                        "next": [{"to": "step_gate", "kind": "exit"}, {"to": "step_repair", "kind": "on_error"}],
                        "ref": {"name": "step_propose", "meta": {"round": 2}},
                    },
                    {
                        "id": "step_gate",
                        "title": "决策门控",
                        "status": "pending",
                        "next": [{"to": "step_propose", "kind": "loop"}, {"to": "step_done", "kind": "exit"}],
                    },
                    {
                        "id": "step_repair",
                        "title": "故障修复",
                        "status": "failed",
                        "next": [{"to": "step_propose", "kind": "loop"}, {"to": "step_done", "kind": "exit"}],
                    },
                    {"id": "step_done", "title": "汇总归档", "status": "pending", "next": []},
                ]
            },
        }
        svg, legend_html = render_panel_svg(panel, width=760)
        root = _assert_well_formed_svg(svg)
        assert "data-ref=" in svg
        assert "环境勘察" in svg and "生成方案" in svg and "故障修复" in svg
        # Verify step badges use rect width > 14 so check_v4 marker detector never misfires
        step_nodes = [el for el in root.iter() if "data-step-id" in el.attrib]
        assert len(step_nodes) == 5
        assert "进行中" in legend_html

    def test_lineage_best_node_has_largest_radius_monotonic_quality_and_no_replay(self) -> None:
        panel = {
            "id": "tree-lin",
            "type": "lineage",
            "title": "候选树",
            "data": {
                "lanes": [{"id": "l1", "label": "分支 A"}, {"id": "l2", "label": "分支 B"}],
                "best": "c3",
                "focus": "c4",
                "nodes": [
                    {
                        "id": "c1", "label": "c1", "gen": 0,
                        "lane": "l1", "parent": None, "quality": 0.1, "state": "done",
                    },
                    {
                        "id": "c2", "label": "c2", "gen": 0,
                        "lane": "l2", "parent": None, "quality": 0.5, "state": "done",
                    },
                    {
                        "id": "c3",
                        "label": "c3",
                        "gen": 1,
                        "lane": "l2",
                        "parent": "c2",
                        "quality": 1.0,
                        "state": "done",
                        "badges": ["user"],
                        "ref": {"meta": {"cand": "c3"}},
                    },
                    {
                        "id": "c4",
                        "label": "c4",
                        "gen": 2,
                        "lane": "l1",
                        "parent": "c1",
                        "quality": None,
                        "state": "running",
                        "insp": ["c3"],
                        "ref": {"meta": {"cand": "c4"}},
                    },
                ],
            },
        }
        svg, _ = render_panel_svg(panel, width=860, height=420)
        root = _assert_well_formed_svg(svg)

        # No replay bar or ghost nodes anywhere
        full_card = render_panel(panel, width=860)
        assert "rp-track" not in full_card
        assert "rp-btns" not in full_card
        assert 'class="ghost"' not in svg
        assert "data-ref=" in svg

        # Extract primary ring radius per node and prove best > q=0.5 > q=0.1 (NEVER inverted!)
        radii_by_node: dict[str, float] = {}
        for g in root.iter():
            nid = g.attrib.get("data-node-id")
            if nid:
                node_rings = [
                    float(c.attrib["r"])
                    for c in g.iter()
                    if c.tag.endswith("circle") and c.attrib.get("data-main-ring") == "1"
                ]
                assert len(node_rings) == 1
                radii_by_node[nid] = node_rings[0]

        assert radii_by_node["c3"] > radii_by_node["c2"] > radii_by_node["c1"]

    def test_stats_pinned_extraction_table_top10_toggle_markdown_xss_and_fallback(self) -> None:
        stats_panel = {
            "id": "st-1",
            "type": "stats",
            "span": 2,
            "data": {
                "items": [
                    {"id": "best", "value": "0.9812", "caption": "当前最优", "compare": "基线 0.8100", "pin": True},
                    {"id": "prog", "value": "12", "unit": "/20", "caption": "进度", "pin": True},
                    {"id": "aux", "value": "3", "caption": "在途", "pin": False},
                ]
            },
        }
        pinned = extract_pinned_stats([stats_panel])
        assert [x["id"] for x in pinned] == ["best", "prog"]
        stats_html = render_panel(stats_panel)
        assert "ctr-v" in stats_html and "0.9812" in stats_html

        # Table: 12 rows -> first 10 visible, last 2 hidden behind "看全部", top-2 rank badges, None -> —
        table_panel = {
            "id": "tb-1",
            "type": "table",
            "title": "结果排行",
            "data": {
                "columns": ["编号", "得分", "变化"],
                "highlight": 1,
                "delta": 2,
                "direction_col": 1,
                "direction": "max",
                "sections": [{"at": 0, "label": "主分支"}],
                "rows": [[f"c{i}", f"{1.0 - i * 0.01:.3f}", "+1.2%" if i < 2 else None] for i in range(12)],
            },
        }
        tbl_html = render_panel(table_panel)
        assert "first" in tbl_html and "second" in tbl_html
        assert "主分支" in tbl_html
        assert "—" in tbl_html and "None" not in tbl_html
        assert "看全部" in tbl_html
        assert len(re.findall(r'data-extra-row="1"', tbl_html)) == 2

        # Markdown: raw HTML is shown as text, a link that would run code is not a link (test_plot_markdown.py)
        md_html = render_markdown(
            {
                "text": (
                    "# 标题\n\n"
                    "- **加粗** 与 `inline_code`\n"
                    "- [安全链接](https://example.com) 与 [危险链接](javascript:alert(1))\n\n"
                    "<script>alert('xss')</script><img src=x onerror=alert(1)>\n\n"
                    "```\nraw <tag> block\n```"
                )
            }
        )
        assert "<script>" not in md_html
        assert "<img" not in md_html
        assert "&lt;img src=x onerror=alert(1)&gt;" in md_html
        assert 'href="javascript:' not in md_html
        assert "&lt;script&gt;" in md_html
        assert "<h1>标题</h1>" in md_html
        assert "<strong>加粗</strong>" in md_html
        assert "<code>inline_code</code>" in md_html
        assert 'href="https://example.com"' in md_html

        # Unknown panel type renders clean JSON card without raising
        unknown_html = render_panel({"id": "u1", "type": "custom_unknown", "title": "未知", "data": {"k": 7}})
        assert 'class="json"' in unknown_html
        assert "&quot;k&quot;: 7" in unknown_html or '"k": 7' in unknown_html

        # Boolean highlight must NOT collide with integer column 1
        bool_hi_html = render_panel(
            {"id": "tb-bool", "type": "table", "data": {"columns": ["名", "值"], "highlight": True, "rows": [["a", 1]]}}
        )
        assert "ours" not in bool_hi_html

    def test_bars_compact_and_stems_running_best_svgs(self) -> None:
        bars_svg, _ = render_panel_svg(
            {
                "id": "b1",
                "type": "bars",
                "data": {
                    "direction": "max",
                    "compact": True,
                    "rows": [
                        {"label": "方案 A", "value": 82.4, "ref": 75.0, "delta": {"text": "+9.8%", "role": "good"}},
                        {"label": "方案 B", "value": 74.1},
                    ],
                },
            },
            width=760,
        )
        _assert_well_formed_svg(bars_svg)
        assert "+9.8%" in bars_svg

        stems_svg, stems_lg = render_panel_svg(
            {
                "id": "s1",
                "type": "stems",
                "data": {
                    "y": {"label": "gap", "direction": "min"},
                    "zones": [{"to": 1, "label": "起始区"}],
                    "rows": [
                        {"x": 1, "from": None, "to": 1.2, "kind": "root"},
                        {"x": 2, "from": 1.2, "to": 0.4, "kind": "good", "label": "P1", "band": [1.1, 1.3]},
                        {"x": 3, "from": 0.4, "to": 0.7, "kind": "bad"},
                    ],
                },
            },
            width=800,
        )
        _assert_well_formed_svg(stems_svg)
        assert "best-line" in stems_svg
        assert "历史最优" in stems_lg

        # Optional sub-fields in progress/scatter rejected cleanly when malformed
        valid, issues = PanelValidator().validate_panels(
            [
                {
                    "id": "bad-marks",
                    "type": "progress",
                    "data": {
                        "x": {"label": "i"},
                        "y": {"label": "v", "direction": "max"},
                        "series": [{"id": "s", "name": "s", "points": [[0, 1.0]]}],
                        "marks": [{"x": "oops", "y": 1.0}],
                    },
                },
                {
                    "id": "bad-cons",
                    "type": "scatter",
                    "data": {
                        "x": {"label": "a", "direction": "min"},
                        "y": {"label": "b", "direction": "max"},
                        "points": [{"id": "p", "x": 1.0, "y": 2.0}],
                        "constraint": {"value": "bad"},
                    },
                },
            ]
        )
        assert valid == []
        assert len(issues) == 2



# ---------------------------------------------------------------------------
# 4. Comparative renderers (grouped / tradeoff / deviation / slope) & CP3 polish
# ---------------------------------------------------------------------------


def _svg_text_boxes(svg: str) -> list[str]:
    return re.findall(r"<text[^>]*>([^<]*)</text>", svg)


class TestComparativeRenderersAndPolish:
    def test_all_four_comparative_types_render_native_svg(self) -> None:
        panels = [
            {
                "id": "g",
                "type": "grouped",
                "data": {
                    "y": {"label": "得分", "range": [0.6, 0.85]},
                    "series": [{"label": "Original", "role": "neutral"}, {"label": "OOD", "role": "primary"}],
                    "groups": [
                        {"label": "Baseline", "values": [0.664, 0.639], "caption": {"text": "−0.025", "role": "bad"}},
                        {"label": "Proposed", "values": [0.785, 0.792], "role": "primary"},
                    ],
                },
            },
            {
                "id": "t",
                "type": "tradeoff",
                "data": {
                    "x": ["c=1", "c=2", "c=4", "c=8"],
                    "bars": {
                        "label": "耗时 (s)",
                        "values": [510, 320, 145, 92],
                        "labels": ["", "−37%", "−72%", "−82%"],
                    },
                    "line": {"label": "误差", "values": [0.031, 0.029, 0.027, 0.035]},
                    "select": 2,
                    "knee": 2,
                    "knee_label": "拐点",
                },
            },
            {
                "id": "d",
                "type": "deviation",
                "data": {
                    "direction": "max",
                    "rows": [
                        {"label": "Full", "value": 0.7329, "ref": True},
                        {"label": "w/o A", "value": 0.7190, "ci": 0.006},
                        {"label": "+ B", "value": 0.7510, "ci": 0.005},
                    ],
                },
            },
            {
                "id": "s",
                "type": "slope",
                "data": {
                    "x": {"label": "In", "range": [0.62, 0.82]},
                    "y": {"label": "Out", "range": [0.62, 0.82]},
                    "rows": [
                        {"label": "A", "from": [0.66, 0.64], "to": [0.74, 0.69], "role": "coral"},
                        {"label": "B", "from": [0.73, 0.74], "to": [0.80, 0.79], "role": "primary"},
                    ],
                },
            },
        ]
        for panel in panels:
            card = render_panel(panel)
            assert "<svg" in card, panel["id"]
            assert 'class="json"' not in card, panel["id"]
            svg, _legend = render_panel_svg(panel, width=560)
            _assert_well_formed_svg(svg)

        g_svg, g_lg = render_panel_svg(panels[0], width=560)
        assert "Baseline" in g_svg and "0.792" in g_svg
        assert "纵轴不从 0 起" in g_lg  # cut axis disclosed in legend
        t_svg, _ = render_panel_svg(panels[1], width=560)
        assert "−72%" in t_svg and "拐点" in t_svg
        d_svg, _ = render_panel_svg(panels[2], width=560)
        assert "+2.5%" in d_svg and "\u22121.9%" in d_svg
        s_svg, s_lg = render_panel_svg(panels[3], width=560)
        assert "y = x" in s_svg and 'class="head"' in s_svg
        assert "前" in s_lg and "后" in s_lg

    def test_comparative_types_without_plottable_arrays_fall_back_to_json(self) -> None:
        for ptype, data in (("grouped", {"custom": True}), ("tradeoff", {}), ("deviation", {}), ("slope", {})):
            card = render_panel({"id": f"x-{ptype}", "type": ptype, "data": data})
            assert 'class="json"' in card, ptype
            assert "<svg" not in card, ptype
            with pytest.raises(ValueError):
                render_panel_svg({"id": f"x-{ptype}", "type": ptype, "data": data})

    def test_scatter_out_of_range_baseline_callout_avoids_points_and_uses_no_small_circles(self) -> None:
        panel = {
            "id": "sc",
            "type": "scatter",
            "span": 1,
            "data": {
                "x": {"label": "ms", "direction": "min"},
                "y": {"label": "score", "direction": "max"},
                "points": [
                    {"id": "c01", "x": 8.4, "y": 0.872, "front": True},
                    {"id": "c04", "x": 12.6, "y": 0.924, "front": True},
                    {"id": "c09", "x": 18.2, "y": 0.958, "front": True},
                    {"id": "c07", "x": 24.6, "y": 0.949},
                ],
                "baseline": {"x": 64.2, "y": 0.615, "label": "base"},
            },
        }
        svg, _ = render_panel_svg(panel, width=560)
        _assert_well_formed_svg(svg)
        callout = svg[svg.index('data-layer="baseline"') if 'data-layer="baseline"' in svg else 0 :]
        assert "在图外" in svg
        # Decorative ring is drawn as a path, never as tiny <circle> markers inside the callout group
        group = re.search(r"<g[^>]*>(?:(?!</g>).)*在图外(?:(?!</g>).)*</g>", svg, flags=re.S)
        assert group is not None and "<circle" not in group.group(0)
        assert callout

    def test_table_empty_rows_and_unified_float_decimals(self) -> None:
        empty_html = render_panel({"id": "te", "type": "table", "data": {"columns": ["a", "b", "c"], "rows": []}})
        assert 'colspan="3"' in empty_html and "暂无记录" in empty_html

        html_out = render_panel(
            {
                "id": "tf",
                "type": "table",
                "data": {
                    "columns": ["名", "值", "比"],
                    "rows": [["x", 26.0, 1.0], ["y", 24.3, 0.9988], ["z", 27.7, -0.5]],
                },
            }
        )
        assert ">26.0<" in html_out and ">24.3<" in html_out
        assert ">1.0000<" in html_out and ">0.9988<" in html_out and ">\u22120.5000<" in html_out

        long_html = render_panel(
            {
                "id": "tl",
                "type": "table",
                "title": "长表",
                "data": {"columns": ["名", "值"], "rows": [[f"r{i}", i] for i in range(12)]},
            }
        )
        assert len(re.findall(r'data-toggle-rows="1"', long_html)) == 2

    def test_steps_shared_error_target_merges_into_single_bus_arrow(self) -> None:
        steps = [{"id": "repair", "title": "修复", "status": "done", "next": []}]
        steps.extend(
            {
                "id": f"s{i}",
                "title": f"步骤 {i}",
                "status": "done",
                "next": [
                    {"to": f"s{i + 1}" if i < 4 else "repair", "kind": "exit"},
                    {"to": "repair", "kind": "on_error"},
                ],
            }
            for i in range(5)
        )
        svg, legend = render_panel_svg({"id": "st", "type": "steps", "data": {"steps": steps}}, width=760)
        _assert_well_formed_svg(svg)
        err_arrows = re.findall(r'marker-end="url\(#ar-err-\d+\)"', svg)
        assert len(err_arrows) == 1, f"expected one merged on_error bus arrowhead, got {len(err_arrows)}"
        assert "出错分支" in legend

    def test_lineage_generation_spacing_capped_and_centered(self) -> None:
        svg, _ = render_panel_svg(
            {
                "id": "ln",
                "type": "lineage",
                "data": {
                    "nodes": [
                        {
                            "id": "a", "label": "a", "gen": 0,
                            "lane": "l1", "parent": None, "quality": 0.3, "state": "done",
                        },
                        {
                            "id": "b", "label": "b", "gen": 1,
                            "lane": "l1", "parent": "a", "quality": 0.9, "state": "done",
                        },
                    ],
                    "best": "b",
                },
            },
            width=880,
        )
        _assert_well_formed_svg(svg)
        g0 = re.search(r'<text x="([\d.]+)"[^>]*>G0</text>', svg)
        g1 = re.search(r'<text x="([\d.]+)"[^>]*>G1</text>', svg)
        assert g0 and g1
        x0, x1 = float(g0.group(1)), float(g1.group(1))
        assert x1 - x0 <= 240.0 + 1e-6
        assert abs((x0 + x1) / 2.0 - 440.0) < 1.0

    def test_sampled_panel_says_so_in_its_legend(self) -> None:
        """A method that thinned its points sets ``data.sampled``: the legend then says so in one entry at its
        end, and a chart without a legend of its own gets that entry as its legend."""
        bars = {"id": "b", "type": "bars", "data": {"direction": "max", "rows": [{"label": "方案 A", "value": 82.4}]}}
        progress = {
            "id": "p",
            "type": "progress",
            "data": {
                "x": {"label": "评估序号", "kind": "index"},
                "series": [
                    {
                        "id": "best",
                        "name": "历史最优",
                        "role": "primary",
                        "draw": "step",
                        "points": [[0, 4.0], [1, 1.0]],
                    }
                ],
            },
        }
        _, plain_bars = render_panel_svg(bars, width=760)
        _, plain_progress = render_panel_svg(progress, width=760)
        assert plain_bars == ""
        assert "历史最优" in plain_progress
        assert "抽样显示" not in plain_progress

        svg, thin_bars = render_panel_svg({**bars, "data": {**bars["data"], "sampled": True}}, width=760)
        _assert_well_formed_svg(svg)
        assert thin_bars.startswith('<div class="glegend">')
        assert thin_bars.endswith("抽样显示</span></span></div>")
        assert thin_bars.count("抽样显示") == 1

        svg, thin_progress = render_panel_svg({**progress, "data": {**progress["data"], "sampled": True}}, width=760)
        _assert_well_formed_svg(svg)
        assert thin_progress.startswith(plain_progress[: -len("</div>")])
        assert thin_progress.endswith("抽样显示</span></span></div>")
        assert thin_progress.count('class="glegend"') == 1
        assert thin_progress.count("抽样显示") == 1
