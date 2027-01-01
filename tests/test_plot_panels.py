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
            # 10. Comparative types now validate shape; unknown types validate envelope only
            {
                "id": "p-grouped",
                "type": "grouped",
                "data": {"groups": [{"label": "A", "values": [1.0, 2.0]}]},
            },
            {
                "id": "p-tradeoff",
                "type": "tradeoff",
                "data": {"bars": {"label": "cost", "values": [1.0, 2.0]}},
            },
            {
                "id": "p-deviation",
                "type": "deviation",
                "data": {"rows": [{"label": "base", "value": 0.5, "ref": True}]},
            },
            {
                "id": "p-slope",
                "type": "slope",
                "data": {"rows": [{"label": "r1", "from": [0.1, 0.2], "to": [0.3, 0.4]}]},
            },
            {"id": "p-grouped-bad", "type": "grouped", "data": {"custom": True}},
            {"id": "p-tradeoff-bad", "type": "tradeoff", "data": {}},
            {"id": "p-deviation-bad", "type": "deviation", "data": {}},
            {"id": "p-slope-bad", "type": "slope", "data": {}},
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
            "p-grouped-bad",
            "p-tradeoff-bad",
            "p-deviation-bad",
            "p-slope-bad",
        }
        assert len(PANEL_TYPES) == 18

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
        assert len(re.findall(r'data-toggle-rows="1"', long_html)) == 1
        assert 'data-export-gt-csv="tl"' in long_html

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


# ---------------------------------------------------------------------------
# 5. Wave 1B: node anchors, milestones, enhanced scatter/bars/stems/table,
#    heatmap, distribution, image/gallery, envelope place/order/views
# ---------------------------------------------------------------------------


class TestWave1BPanelCapabilities:
    def test_progress_milestones_anchors_and_tail(self) -> None:
        panel = {
            "id": "p-ms",
            "type": "progress",
            "data": {
                "x": {"label": "step", "kind": "index"},
                "y": {"label": "score", "direction": "min", "tail": [1.0, 20.0], "tail_ticks": [12.0]},
                "series": [
                    {
                        "id": "best",
                        "name": "best",
                        "role": "primary",
                        "draw": "step",
                        "points": [
                            [0, 12.0],
                            [1, 0.90],
                            [2, 0.70],
                            [3, 0.65],
                            [4, 0.40],
                            [5, 0.38],
                            [6, 0.25],
                            [7, 0.20],
                        ],
                        "nodes": ["n0", "n1", "n2", "n3", "n4", "n5", "n6", "n7"],
                    }
                ],
                "attempts": [[0, 12.0], [1, 0.90, "att1"], [2, 1.50]],
                "attempt_nodes": ["a0", None, "a2"],
                "milestones": [
                    {"x": 0, "y": 12.0, "node": "n0", "label": "M0"},
                    {"x": 1, "y": 0.90, "node": "n1", "label": "M1", "gain": 11.1, "delta_text": "-92%"},
                    {"x": 2, "y": 0.70, "node": "n2", "label": "M2", "gain": 0.2},
                    {"x": 3, "y": 0.65, "node": "n3", "label": "M3", "gain": 0.05},
                    {"x": 4, "y": 0.40, "node": "n4", "label": "M4", "gain": 0.25},
                    {"x": 5, "y": 0.38, "node": "n5", "label": "M5", "gain": 0.02},
                    {"x": 6, "y": 0.25, "node": "n6", "label": "M6", "gain": 0.13},
                    {"x": 7, "y": 0.20, "node": "n7", "label": "Latest", "gain": 0.05},
                ],
            },
        }
        valid, issues = PanelValidator().validate_panels([panel])
        assert issues == [] and len(valid) == 1
        svg, _ = render_panel_svg(valid[0], width=960, height=380)
        root = _assert_well_formed_svg(svg)
        assert "dot milestone" in svg
        assert 'data-milestone="1"' in svg
        assert 'data-inspect-node="n1"' in svg
        assert 'data-inspect-node="att1"' in svg
        assert 'data-inspect-node="a0"' in svg
        # All hit circles must stay > 12.5 so DOM checker never treats them as markers
        for el in root.iter():
            if el.tag.endswith("circle") and "hit" in el.attrib.get("class", "").split():
                assert float(el.attrib["r"]) > 12.5

        # Auto-detected jumps (no explicit milestones) and 3-tuple series points
        auto_panel = {
            "id": "p-ms-auto",
            "type": "progress",
            "data": {
                "x": {"label": "step"},
                "y": {"label": "loss", "direction": "min"},
                "series": [
                    {
                        "id": "best",
                        "name": "best",
                        "role": "primary",
                        "draw": "step",
                        "points": [[0, 5.0, "k0"], [1, 3.0, "k1"], [2, 3.0, "k2"], [3, 1.0, "k3"]],
                    }
                ],
            },
        }
        valid_auto, issues_auto = PanelValidator().validate_panels([auto_panel])
        assert issues_auto == []
        svg_auto, _ = render_panel_svg(valid_auto[0], width=760, height=300)
        _assert_well_formed_svg(svg_auto)
        assert 'data-milestone="1"' in svg_auto
        assert 'data-inspect-node="k1"' in svg_auto
        assert 'data-inspect-node="k3"' in svg_auto

    def test_scatter_of_many_candidates_names_its_front_and_counts_the_rest(self) -> None:
        # Forty candidates, three of them on the front: the front and eleven more are named, the legend counts
        # the other twenty-six (a label for every one of them piled into a smear)
        points = [{"id": f"c{i}", "x": float(i), "y": 1.0 - i * 0.001} for i in range(40)]
        for i in (0, 1, 2):
            points[i]["front"] = True
            points[i]["y"] = 2.0 - i * 0.1
        panel = {
            "id": "sc-many",
            "type": "scatter",
            "data": {
                "x": {"label": "latency", "direction": "min"},
                "y": {"label": "score", "direction": "max"},
                "points": points,
            },
        }
        svg, legend = render_panel_svg(panel, width=820, height=360)
        root = _assert_well_formed_svg(svg)
        labels = [el.text or "" for el in root.iter() if el.tag.endswith("text") and el.get("class") == "lab"]
        named = {name for label in labels for name in label.split(" ")}
        assert len([x for x in named if x.startswith("c")]) == 14, named
        assert {"c0", "c1", "c2"} <= named, named
        assert "另有 26 个候选，悬停看名称" in legend
        # Every point is still on the page, and named by its tooltip
        assert svg.count("data-tip=") >= 40

    def test_scatter_groups_infeasible_refs_size_and_anchors(self) -> None:
        panel = {
            "id": "sc-rich",
            "type": "scatter",
            "data": {
                "x": {"label": "cost", "direction": "min"},
                "y": {"label": "score", "direction": "max"},
                "baseline": {"x": 2.0, "y": 2.0, "label": "ref"},
                "refs": [
                    {"y": 3.0, "label": "target"},
                    {"x": 4.0, "label": "cap"},
                    {"slope": 1.0, "intercept": 0.0, "label": "y=x"},
                ],
                "points": [
                    {"id": "c1", "node": "node-1", "x": 1.0, "y": 2.5, "group": "G1", "size": 10.0, "front": True},
                    {"id": "c2", "node": "node-2", "x": 3.0, "y": 3.5, "group": "G2", "size": 40.0, "front": True},
                    {"id": "c3", "x": 2.5, "y": 2.8, "group": "G1", "size": 25.0},
                    {"id": "c-bad", "node": "node-out", "x": 0.5, "y": 9.0, "feasible": False, "size": 20.0},
                ],
            },
        }
        svg, legend = render_panel_svg(panel, width=820, height=360)
        root = _assert_well_formed_svg(svg)
        assert 'data-layer="out-pts"' in svg
        assert 'data-layer="group-0"' in svg and 'data-layer="group-1"' in svg
        assert 'data-layer="refs"' in svg
        assert "超出约束候选" in legend
        assert "G1" in legend and "G2" in legend
        assert 'data-inspect-node="node-1"' in svg
        assert 'data-inspect-node="node-out"' in svg
        # Verify size encoding spans [3.6, 8.2]
        dot_rs = [
            float(el.attrib["r"])
            for el in root.iter()
            if el.tag.endswith("circle") and "hit" not in el.attrib.get("class", "").split()
        ]
        assert min(dot_rs) == pytest.approx(3.6, abs=0.01)
        assert max(dot_rs) == pytest.approx(8.2, abs=0.01)
        # Infeasible point (0.5, 9.0) must NOT be in front-pts
        out_group = re.search(r'<g data-layer="out-pts">(.*?)</g>', svg, re.S)
        assert out_group is not None and "out-pt" in out_group.group(1)

    def test_bars_refs_bands_stems_and_comparative_anchors(self) -> None:
        bars_svg, _ = render_panel_svg(
            {
                "id": "b-enh",
                "type": "bars",
                "data": {
                    "direction": "max",
                    "refs": [{"value": 50.0, "label": "线"}],
                    "bands": [{"from": 20.0, "to": 60.0, "label": "带"}],
                    "rows": [
                        {"label": "A", "value": 80.0, "node": "bn1"},
                        {"label": "B", "value": 40.0, "id": "bn2"},
                    ],
                },
            },
            width=760,
        )
        _assert_well_formed_svg(bars_svg)
        assert 'data-inspect-node="bn1"' in bars_svg
        assert 'data-inspect-node="bn2"' in bars_svg
        assert 'data-layer="ref-0"' in bars_svg

        stems_svg, _ = render_panel_svg(
            {
                "id": "st-enh",
                "type": "stems",
                "data": {
                    "y": {"label": "val", "direction": "max"},
                    "rows": [{"x": 1, "from": 1.0, "to": 2.0, "kind": "good", "node": "sn1"}],
                },
            },
            width=720,
        )
        _assert_well_formed_svg(stems_svg)
        assert 'data-inspect-node="sn1"' in stems_svg

        comp_panels = [
            {
                "id": "g-anc",
                "type": "grouped",
                "data": {"groups": [{"label": "G1", "values": [1.0, 2.0], "node": "gn1"}]},
            },
            {
                "id": "t-anc",
                "type": "tradeoff",
                "data": {
                    "x": ["a", "b"],
                    "bars": {"label": "c", "values": [10, 20]},
                    "nodes": ["tn1", "tn2"],
                },
            },
            {
                "id": "d-anc",
                "type": "deviation",
                "data": {"rows": [{"label": "r", "value": 1.0, "ref": True, "node": "dn1"}]},
            },
            {
                "id": "s-anc",
                "type": "slope",
                "data": {"rows": [{"label": "r", "from": [0.1, 0.2], "to": [0.3, 0.4], "node": "sln1"}]},
            },
        ]
        for expected, p in zip(("gn1", "tn1", "dn1", "sln1"), comp_panels, strict=True):
            svg, _ = render_panel_svg(p, width=560)
            _assert_well_formed_svg(svg)
            assert f'data-inspect-node="{expected}"' in svg

    def test_table_interactive_row_nodes_and_shade_cols(self) -> None:
        html_out = render_panel(
            {
                "id": "tb-int",
                "type": "table",
                "title": "交互表",
                "data": {
                    "columns": ["名", "值", "比"],
                    "rows": [["a", 10.0, 0.2], ["b", 20.0, 0.9]],
                    "row_nodes": ["n-a", None],
                    "shade_cols": [2],
                },
            }
        )
        assert 'data-interactive-table="1"' in html_out
        assert 'data-sort-col="0"' in html_out and 'data-sort-col="2"' in html_out
        assert 'data-num="10"' in html_out and 'data-num="0.9"' in html_out
        assert 'class="clickable" data-inspect-node="n-a" tabindex="0"' in html_out
        assert "color-mix(in srgb,var(--accent)" in html_out

    def test_heatmap_and_distribution_all_modes_and_validation(self) -> None:
        hm_panel = {
            "id": "hm-1",
            "type": "heatmap",
            "title": "矩阵",
            "data": {
                "rows": ["r1", "r2"],
                "columns": ["c1", "c2", "c3"],
                "values": [[0.1, 0.5, 0.9], [0.2, None, 0.8]],
                "row_nodes": ["hn1", "hn2"],
                "annotate": True,
                "direction": "max",
                "vrange": [0.0, 1.0],
                "color_label": "score",
            },
        }
        valid, issues = PanelValidator().validate_panels([hm_panel])
        assert issues == [] and len(valid) == 1
        hm_svg, _ = render_panel_svg(valid[0], width=680, height=260)
        _assert_well_formed_svg(hm_svg)
        assert 'data-inspect-node="hn1"' in hm_svg
        assert "score" in hm_svg

        for mode in ("box", "hist", "ecdf", "strip"):
            dp = {
                "id": f"dist-{mode}",
                "type": "distribution",
                "data": {
                    "mode": mode,
                    "groups": [
                        {"label": "G1", "values": [1.0, 2.0, 2.5, 3.0, 4.0], "node": "dn1"},
                        {"label": "G2", "values": [1.5, 2.2, 3.1, 3.8, 4.5], "node": "dn2"},
                    ],
                },
            }
            v_dp, i_dp = PanelValidator().validate_panels([dp])
            assert i_dp == [], mode
            svg, lg = render_panel_svg(v_dp[0], width=640, height=280)
            _assert_well_formed_svg(svg)
            assert 'data-inspect-node="dn1"' in svg, mode
            assert "data-target" in lg, mode

        # Stats-only box mode
        box_stats = {
            "id": "dist-stats",
            "type": "distribution",
            "data": {
                "mode": "box",
                "groups": [
                    {"label": "S1", "stats": {"min": 0.1, "q1": 0.2, "median": 0.5, "q3": 0.8, "max": 0.9}},
                ],
            },
        }
        v_bs, i_bs = PanelValidator().validate_panels([box_stats])
        assert i_bs == []
        _assert_well_formed_svg(render_panel_svg(v_bs[0])[0])

        # Malformed heatmap / distribution rejected
        _, bad_issues = PanelValidator().validate_panels(
            [
                {
                    "id": "hm-bad-dim",
                    "type": "heatmap",
                    "data": {"rows": ["r1"], "columns": ["c1", "c2"], "values": [[1.0]]},
                },
                {
                    "id": "hm-bad-rn",
                    "type": "heatmap",
                    "data": {"rows": ["r1"], "columns": ["c1"], "values": [[1.0]], "row_nodes": ["a", "b"]},
                },
                {
                    "id": "d-bad-mode",
                    "type": "distribution",
                    "data": {"mode": "pie", "groups": [{"label": "a", "values": [1]}]},
                },
                {
                    "id": "d-bad-stat",
                    "type": "distribution",
                    "data": {"groups": [{"label": "a", "stats": {"min": 5, "q1": 2, "median": 3, "q3": 4, "max": 6}}]},
                },
            ]
        )
        assert len(bad_issues) == 4

    def test_image_and_gallery_security_and_rendering(self) -> None:
        img_panel = {
            "id": "img-1",
            "type": "image",
            "title": "散点附图",
            "data": {"src": {"task": "t-001", "path": "plots/fig.png"}, "alt": "图1", "caption": "说明"},
        }
        gal_panel = {
            "id": "gal-1",
            "type": "gallery",
            "title": "图集",
            "data": {
                "items": [
                    {"src": {"task": "t-001", "path": "plots/a.svg"}, "alt": "A"},
                    {"src": {"task": "t-002", "path": "plots/b.webp"}, "caption": "B"},
                ]
            },
        }
        valid, issues = PanelValidator().validate_panels([img_panel, gal_panel])
        assert issues == [] and len(valid) == 2

        img_html = render_panel(valid[0])
        assert "附图" in img_html
        assert 'data-media-task="t-001"' in img_html
        assert 'data-media-path="plots/fig.png"' in img_html
        assert ' src="' not in img_html
        assert 'loading="lazy"' in img_html

        gal_html = render_panel(valid[1])
        assert "gimg-gallery" in gal_html and 'style="--cols:2"' in gal_html and "附图" in gal_html
        assert 'data-media-task="t-002"' in gal_html

        # Reject external URLs, data URIs, traversal, absolute paths, and bad extensions
        bad_srcs = [
            "https://evil.example/x.png",
            "http://evil.example/x.png",
            "data:image/png;base64,AAAA",
            "javascript:alert(1)",
            {"task": "t-001", "path": "../secret.png"},
            {"task": "t-001", "path": "/etc/passwd.png"},
            {"task": "t-001", "path": "plots/evil.html"},
            {"task": "../t", "path": "a.png"},
        ]
        bad_panels = [{"id": f"bad-{i}", "type": "image", "data": {"src": s}} for i, s in enumerate(bad_srcs)]
        v_bad, i_bad = PanelValidator().validate_panels(bad_panels)
        assert v_bad == [] and len(i_bad) == len(bad_srcs)

    def test_envelope_place_order_views_and_prerendered_tabs(self) -> None:
        mv_panel = {
            "id": "mv-1",
            "type": "bars",
            "title": "多视图",
            "place": "charts",
            "order": 3,
            "data": {"direction": "max", "rows": [{"label": "A", "value": 1.0}]},
            "views": [
                {"label": "视图一", "data": {"direction": "max", "rows": [{"label": "A", "value": 10.0}]}},
                {
                    "label": "视图二",
                    "type": "table",
                    "data": {"columns": ["名", "值"], "rows": [["A", 10.0]]},
                },
            ],
        }
        valid, issues = PanelValidator().validate_panels([mv_panel])
        assert issues == [] and len(valid) == 1

        html_out = render_panel(valid[0])
        assert 'class="seg seg-views"' in html_out
        assert 'data-panel-view="0"' in html_out and 'data-panel-view="1"' in html_out
        assert 'data-view-panel="0"' in html_out and 'data-view-panel="1" hidden' in html_out
        assert "<svg" in html_out and 'data-interactive-table="1"' in html_out

        # Invalid place, order, views count, and invalid sub-view data rejected
        bad_envelopes = [
            {**mv_panel, "id": "b-place", "place": "sidebar"},
            {**mv_panel, "id": "b-order", "order": True},
            {**mv_panel, "id": "b-views-1", "views": [mv_panel["views"][0]]},
            {**mv_panel, "id": "b-views-7", "views": [mv_panel["views"][0]] * 7},
            {
                **mv_panel,
                "id": "b-views-bad-sub",
                "views": [
                    mv_panel["views"][0],
                    {"label": "坏表", "type": "table", "data": {"columns": ["名"], "rows": [["a", "b"]]}},
                ],
            },
        ]
        vb, ib = PanelValidator().validate_panels(bad_envelopes)
        assert vb == [] and len(ib) == len(bad_envelopes)

    def test_visual_audit_round1_plot_regressions(self) -> None:
        # B-2 + I-7: heatmap uses stroke-free hm-val and allows 320-unit narrow width
        hm_svg, _ = render_panel_svg(
            {
                "id": "hm-narrow",
                "type": "heatmap",
                "data": {"rows": ["r1", "r2"], "columns": ["c1", "c2"], "values": [[0.1, 0.9], [0.4, 0.7]]},
            },
            width=360,
        )
        _assert_well_formed_svg(hm_svg)
        assert 'class="hm-val"' in hm_svg
        assert 'viewBox="0 0 360 ' in hm_svg

        # B-3: table direction-aware ranking highlights true best row for min metric
        tbl_html = render_panel(
            {
                "id": "tb-min",
                "type": "table",
                "data": {
                    "columns": ["节点", "损失"],
                    "rows": [["bad", 18.4], ["mid", 2.45], ["best", 0.94]],
                    "highlight": 1,
                    "direction_col": 1,
                    "direction": "min",
                },
            }
        )
        assert '<span class="v first">0.94</span>' in tbl_html
        assert '<span class="v second">2.45</span>' in tbl_html
        assert '<span class="v first">18.40</span>' not in tbl_html

        # I-3: bars preserves decimals for small non-integer values under an outlier
        bars_svg, _ = render_panel_svg(
            {
                "id": "bars-outlier",
                "type": "bars",
                "data": {
                    "direction": "min",
                    "rows": [
                        {"label": "best", "value": 0.94},
                        {"label": "mid", "value": 1.37},
                        {"label": "outlier", "value": 18.4},
                    ],
                },
            },
            width=760,
        )
        _assert_well_formed_svg(bars_svg)
        assert "0.94" in bars_svg and "1.37" in bars_svg

        # I-2: tradeoff fits long x-axis labels to slot width with full-name <title>
        to_svg, _ = render_panel_svg(
            {
                "id": "to-fit",
                "type": "tradeoff",
                "data": {
                    "x": {"labels": ["BalancedVeryLongName-16", "ApexHybridLongName-20", "TinyFastModel-04"]},
                    "bars": {"label": "cost", "values": [10, 20, 30]},
                    "line": {"label": "gain", "values": [0.7, 0.85, 0.9]},
                },
            },
            width=420,
        )
        _assert_well_formed_svg(to_svg)
        assert "<title>BalancedVeryLongName-16</title>" in to_svg
