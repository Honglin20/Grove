"""The baseline of a run is first-class data: recorded once, read against everywhere, and units are the base
layer's business (``docs/status/2026-12-23-node-page-work-order.md`` WP3)."""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any, ClassVar

import pytest

from grove._api_metrics import metric_entry, node_metrics, prepare_baseline, resolve_metric
from grove.api import BaselineContextProtocol, ContextProtocol, set_baseline
from grove.plot.charts import render_panel, render_panel_svg
from grove.plot.tokens import TOKENS_CSS, role_color
from grove.plot.validator import PanelValidator
from grove.runtime.baseline import BASELINE_FILE, baseline_record, read_baseline, write_baseline
from grove.spec import (
    COLOR_ROLES,
    UNIT_SUSPECT_RATIO,
    convert_metric_value,
    split_metric_key,
    unit_mix_suspected,
)
from grove.web.baseline import compare_to_baseline, enrich_panels_with_baseline, metric_reading

BASELINE = {
    "label": "基线：未改动的代码",
    "metrics": {"accuracy": {"value": 0.9914, "unit": None}, "latency_ms": {"value": 1.351, "unit": "ms"}},
    "task_id": "t-0001",
    "at": 1797992871.3,
}

TIME_UNITS = ("ns", "us", "usec", "µs", "ms", "s", "sec")


def _group(svg: str, marker: str) -> str:
    """The ``<g …>…</g>`` whose opening tag carries ``marker``."""
    found = re.search(r"<g[^>]*" + re.escape(marker) + r"[^>]*>(?:(?!</g>).)*?</g>", svg, flags=re.S)
    assert found is not None, f"no group whose tag carries {marker!r} in the drawing"
    return found.group(0)


def _same_html(first: str, second: str) -> bool:
    """Whether two renderings are the same, the gradient's running id aside."""
    return re.sub(r"gbar-\d+", "gbar", first) == re.sub(r"gbar-\d+", "gbar", second)


# ---------- A3.1 units ----------


@pytest.mark.parametrize(
    ("key", "base", "unit"),
    [
        ("latency_us", "latency", "us"),
        ("latency_ms", "latency", "ms"),
        ("latency_ns", "latency", "ns"),
        ("latency_s", "latency", "s"),
        ("time_usec", "time", "usec"),
        ("size_mb", "size", "mb"),
        ("acc_pct", "acc", "pct"),
    ],
)
def test_a_metric_name_says_its_unit_and_its_value_converts_within_the_dimension(
    key: str, base: str, unit: str
) -> None:
    assert split_metric_key(key) == (base, unit)
    if base in ("latency", "time"):
        # The same quantity in every unit of time, each within 1e-9 of the others
        milliseconds = convert_metric_value(1351.3, unit, "ms")
        for other in TIME_UNITS:
            there = convert_metric_value(milliseconds, "ms", other)
            assert convert_metric_value(there, other, "ms") == pytest.approx(milliseconds, rel=1e-9, abs=0.0)
        assert convert_metric_value(1351.3, "us", "ms") == pytest.approx(1.3513, rel=1e-9, abs=0.0)
        assert convert_metric_value(1351.3, "ns", "s") == pytest.approx(1.3513e-6, rel=1e-9, abs=0.0)
    elif unit == "mb":
        assert convert_metric_value(1.0, "mib", "kib") == pytest.approx(1024.0)
        assert convert_metric_value(1.0, "mb", "kb") == pytest.approx(1000.0)
        assert convert_metric_value(1.5, "mib", "mb") == pytest.approx(1.5 * 1024.0 * 1024.0 / 1e6)
    else:
        assert convert_metric_value(99.14, "pct", "percent") == 99.14  # one spelling to another is no conversion


def test_a_name_that_ends_in_no_unit_has_none_and_dimensions_do_not_mix() -> None:
    assert split_metric_key("params") == ("params", None)
    assert split_metric_key("accuracy") == ("accuracy", None)
    assert split_metric_key("ms") == ("ms", None)  # a unit alone is a name
    assert convert_metric_value(1.0, "ms", "mb") is None
    assert convert_metric_value(1.0, "ms", None) is None
    assert convert_metric_value(1.0, None, "ms") is None
    assert convert_metric_value(1.0, "ms", "furlongs") is None
    # A metric without a unit is not converted: the number is the number
    assert resolve_metric({"params": 541610}, "params") == ("params", 541610.0, None, False)


# ---------- A3.2 resolve_metric ----------


def test_resolve_metric_takes_the_same_name_first_then_the_metric_in_another_unit() -> None:
    only_us = {"latency_us": 1351.3, "accuracy": 0.98}
    found = resolve_metric(only_us, "latency_ms")
    assert found == ("latency_us", pytest.approx(1.3513, rel=1e-9, abs=0.0), "ms", True)
    # Both are there: the one asked for by name is taken as it is
    both = {"latency_us": 1351.3, "latency_ms": 1.354}
    assert resolve_metric(both, "latency_ms") == ("latency_ms", 1.354, "ms", False)
    # Without a unit in the request, the unit is the one the output reports
    assert resolve_metric(only_us, "latency") == ("latency_us", 1351.3, "us", False)
    # A value that comes with its unit said
    found = resolve_metric({"latency": {"value": 1351.3, "unit": "us"}}, "latency_s")
    assert found == ("latency", pytest.approx(0.0013513, rel=1e-9, abs=0.0), "s", True)
    # Another spelling of one unit is no conversion
    assert resolve_metric({"latency_usec": 1351.3}, "latency_us") == ("latency_usec", 1351.3, "us", False)


def test_resolve_metric_says_nothing_rather_than_guess() -> None:
    assert resolve_metric({"accuracy": 0.98}, "latency_ms") is None
    assert resolve_metric({"accuracy": 0.98}, "acc") is None  # ``acc`` is another metric, not a beginning
    assert resolve_metric({"latency_pct": 99.0}, "latency_ms") is None  # another dimension
    assert resolve_metric({}, "latency_ms") is None
    # A key with no unit at all is taken as it is, its unit unknown, when that is all there is
    assert resolve_metric({"latency": 1351.3}, "latency_ms") == ("latency", 1351.3, None, False)
    # Values that are not finite numbers are not readings
    for not_a_number in (float("nan"), float("inf"), True, "1.35", None):
        assert resolve_metric({"latency_ms": not_a_number}, "latency_ms") is None
    assert resolve_metric({"latency_ms": {"value": 1.35, "unit": 3}}, "latency_ms") is None


# ---------- A10.5 the entries a node's metrics are made of ----------


def test_node_metrics_take_from_an_output_what_was_asked_for_and_say_where_a_converted_value_came_from() -> None:
    output = {"accuracy": 0.9899, "latency_us": 1354, "params": 541610, "loss": "n/a"}
    entries = node_metrics(output, [("accuracy", "max"), ("latency_ms", "min"), ("f1", "max"), ("params", "min")])
    assert [(entry["id"], entry["direction"], entry.get("unit")) for entry in entries] == [
        ("accuracy", "max", None),
        ("latency_ms", "min", "ms"),
        ("params", "min", None),
    ]
    assert [entry["value"] for entry in entries] == pytest.approx([0.9899, 1.354, 541610])
    # A value converted from what the output printed says so; one read as printed says nothing
    assert entries[1]["label"] == "latency_ms（由 latency_us 换算）" and entries[0]["label"] == "accuracy"
    assert all("baseline" not in entry and "target" not in entry for entry in entries)


def test_node_metrics_say_each_metric_once_and_take_the_direction_as_written() -> None:
    entries = node_metrics({"fitness": 0.5}, [("fitness", "MAX"), ("fitness", "min"), ("loss", "Min")])
    assert [(entry["id"], entry["direction"]) for entry in entries] == [("fitness", "max")]


def test_metric_entry_refuses_what_the_base_layer_could_not_read() -> None:
    with pytest.raises(ValueError, match="direction"):
        metric_entry("accuracy", 0.99, "up")
    with pytest.raises(ValueError, match="finite"):
        metric_entry("accuracy", float("nan"), "max")


def test_metric_entry_keeps_what_it_is_given_and_nothing_more() -> None:
    entry = metric_entry("accuracy", 0.99, "max")
    assert entry == {"id": "accuracy", "label": "accuracy", "value": 0.99, "direction": "max"}
    full = metric_entry("latency_ms", 1.354, "min", unit="ms", label="时延", baseline=1.351, target=0.6755, decimals=3)
    assert full == {
        "id": "latency_ms",
        "label": "时延",
        "value": 1.354,
        "direction": "min",
        "unit": "ms",
        "baseline": 1.351,
        "target": 0.6755,
        "decimals": 3,
    }


def test_prepare_baseline_reads_the_means_a_prepare_task_reports_and_nothing_else() -> None:
    reported = {
        "root": "a" * 40,
        "baseline": {
            "selected_runs": [1, 2],
            "primary": {"mse": 6.8, "accuracy": {"value": 0.99, "unit": None}},
            "auxiliary": {"notes": ["run 1", "run 2"], "params": 541610, "broken": "n/a"},
        },
    }
    assert prepare_baseline(reported) == {"mse": 6.8, "accuracy": 0.99, "params": 541610}
    assert prepare_baseline({"baseline": {"primary": {}}}) == {}
    assert prepare_baseline({}) == {}
    assert prepare_baseline({"baseline": None}) == {}


# ---------- A3.3 the method sets the baseline ----------


class _Ctx:
    """A context that records what a method sets, as the runtime's does before the commit."""

    def __init__(self) -> None:
        self.baseline: dict[str, Any] | None = None

    def set_baseline(self, label: Any, metrics: Any, task_id: Any = None) -> None:
        self.baseline = baseline_record(label, metrics, task_id=task_id)


class _BareCtx(ContextProtocol):
    """A context from before baselines existed."""

    state: ClassVar[dict[str, Any]] = {}

    def publish(self, panels: Any) -> list[Any]:
        return []

    def headline(self, text: str, notify: bool = False) -> None: ...

    def log(self, text: str) -> None: ...


def test_set_baseline_checks_what_the_method_hands_over() -> None:
    record = baseline_record(
        " 基线：未改动的代码 ", {"accuracy": 0.9914, "latency_ms": 1.351}, task_id=" t-0001 ", at=1797992871.3
    )
    assert record == BASELINE
    assert baseline_record(None, {"score": 3}, at=None)["label"] == "基线"
    # A number with its unit said, and an int
    said = baseline_record(None, {"t": {"value": 2, "unit": " s "}}, at=0)
    assert said["metrics"] == {"t": {"value": 2.0, "unit": "s"}}
    for bad in (None, {}, [], "latency"):
        with pytest.raises(TypeError):
            baseline_record(None, bad)
    with pytest.raises(ValueError, match="finite"):
        baseline_record(None, {"x": float("inf")})
    with pytest.raises(ValueError, match="finite"):
        baseline_record(None, {"x": {"value": True}})
    with pytest.raises(TypeError, match="unit"):
        baseline_record(None, {"x": {"value": 1, "unit": 3}})
    with pytest.raises(ValueError, match="name"):
        baseline_record(None, {"  ": 1})
    with pytest.raises(ValueError, match="label"):
        baseline_record("   ", {"x": 1})
    with pytest.raises(ValueError, match="task_id"):
        baseline_record(None, {"x": 1}, task_id="")


def test_a_baseline_is_written_and_read_and_refused_when_it_cannot_be(tmp_path: Path) -> None:
    write_baseline(tmp_path, BASELINE)
    assert json.loads((tmp_path / BASELINE_FILE).read_text(encoding="utf-8")) == BASELINE
    assert read_baseline(tmp_path) == BASELINE
    assert read_baseline(tmp_path / "no-such-run") is None
    (tmp_path / BASELINE_FILE).write_text("{not json", encoding="utf-8")
    assert read_baseline(tmp_path) is None
    (tmp_path / BASELINE_FILE).write_text(json.dumps({"label": "x", "metrics": {}}), encoding="utf-8")
    assert read_baseline(tmp_path) is None
    (tmp_path / BASELINE_FILE).write_text(json.dumps(["a", "list"]), encoding="utf-8")
    assert read_baseline(tmp_path) is None


def test_the_runtime_context_records_the_baseline_and_older_contexts_are_left_alone() -> None:
    from grove.runtime._engine_context import _DeliveryContext

    ctx = _DeliveryContext(
        wall_seconds=0.0,
        state={},
        inputs={},
        env={},
        paths=None,  # type: ignore[arg-type]
        tasks=None,  # type: ignore[arg-type]
        commits=None,  # type: ignore[arg-type]
        rng=None,  # type: ignore[arg-type]
        panel_validator=None,  # type: ignore[arg-type]
    )
    assert isinstance(ctx, BaselineContextProtocol) and ctx._pending_baseline is None
    ctx.set_baseline("基线：未改动的代码", {"accuracy": 0.9914})
    assert ctx._pending_baseline is not None and ctx._pending_baseline["metrics"]["accuracy"]["value"] == 0.9914
    # A context of the method's own that records one, and one from before: the helper tells which was which
    mine = _Ctx()
    assert set_baseline(mine, "x", {"score": 1}) is True and mine.baseline is not None
    bare = _BareCtx()
    assert isinstance(bare, ContextProtocol) and not isinstance(bare, BaselineContextProtocol)
    assert set_baseline(bare, "x", {"score": 1}) is False


# ---------- A3.4–A3.9 the baseline drawn by the base layer ----------


def _scatter(**data: Any) -> dict[str, Any]:
    return {
        "id": "sc",
        "type": "scatter",
        "data": {
            "x": {"label": "latency_ms", "direction": "min"},
            "y": {"label": "accuracy", "direction": "max"},
            "points": [{"id": "c1", "x": 1.354, "y": 0.9899, "front": True}, {"id": "c2", "x": 1.2, "y": 0.9925}],
            **data,
        },
    }


def test_a_scatter_whose_axes_name_baseline_metrics_gets_the_baseline_drawn_with_its_own_mark() -> None:
    plain_svg, plain_legend = render_panel_svg(_scatter(), width=900)
    enriched = enrich_panels_with_baseline([_scatter()], BASELINE)
    assert enriched[0]["data"]["baseline"] == {"x": 1.351, "y": 0.9914, "label": "基线：未改动的代码"}
    svg, legend = render_panel_svg(enriched[0], width=900)
    group = _group(svg, 'data-role="baseline"')
    assert "基线：未改动的代码 (1.351, 0.9914)" in group
    # A hollow diamond (a path: no candidate is a diamond, and none of them a path) with dashed guides to both
    # axes, in the baseline's own colour
    assert re.search(
        r'<path d="M[0-9.]+,[0-9.]+ L[0-9.]+,[0-9.]+ L[0-9.]+,[0-9.]+ L[0-9.]+,[0-9.]+ Z" class="ring2"', group
    )
    assert group.count("stroke-dasharray:4 3") == 2
    assert "<circle" not in group and "var(--baseline)" in group
    assert "基线：未改动的代码" in legend and 'data-target="baseline"' in legend
    # Without a baseline the drawing has none of it
    assert 'data-role="baseline"' not in plain_svg and "基线" not in plain_legend


def test_a_baseline_just_outside_the_candidates_stretches_the_axis_to_take_it_in_and_a_far_one_is_called_out() -> None:
    close = _scatter()
    close["data"]["points"] = [{"id": "c1", "x": 1.0, "y": 0.9850}, {"id": "c2", "x": 2.0, "y": 0.9900}]
    # Above every candidate by less than the air around them: the axis grows to take it in
    svg, legend = render_panel_svg(enrich_panels_with_baseline([close], BASELINE)[0], width=900)
    assert "在图外" not in _group(svg, 'data-role="baseline"') and "基线：未改动的代码" in legend
    # Far out: the axis stays with the candidates, and the baseline is called out from the edge, by name
    far_metrics = {**BASELINE["metrics"], "accuracy": {"value": 0.5, "unit": None}}
    far = enrich_panels_with_baseline([close], {**BASELINE, "metrics": far_metrics})[0]
    svg, legend = render_panel_svg(far, width=900)
    assert "基线：未改动的代码 (1.351, 0.5) ↓ 在图外" in svg and "基线：未改动的代码（在图外）" in legend


def test_the_baseline_a_method_gave_itself_is_kept() -> None:
    own = {"x": 9.9, "y": 0.5, "label": "参考实现"}
    panel = enrich_panels_with_baseline([_scatter(baseline=own)], BASELINE)[0]
    assert panel["data"]["baseline"] == own
    svg, legend = render_panel_svg(panel, width=900)
    assert "基线：参考实现 (9.9, 0.5)" in svg and "在图外" in svg
    assert "基线：参考实现（在图外）" in legend


def test_an_axis_names_a_metric_by_key_or_by_name_and_takes_the_baseline_in_its_own_unit() -> None:
    # Drawn in microseconds, while the baseline was measured in milliseconds
    us_axis = _scatter(x={"label": "时延", "metric": "latency_ms", "unit": "us", "direction": "min"})
    panel = enrich_panels_with_baseline([us_axis], BASELINE)[0]
    assert panel["data"]["baseline"]["x"] == pytest.approx(1351.0, rel=1e-9, abs=0.0)
    # The key alone carries its unit
    ns_axis = _scatter(x={"label": "latency_ns", "direction": "min"})
    assert enrich_panels_with_baseline([ns_axis], BASELINE)[0]["data"]["baseline"]["x"] == pytest.approx(1.351e6)
    # A label that says more than the metric's name names nothing
    prose = enrich_panels_with_baseline([_scatter(x={"label": "时延 (ms)", "direction": "min"})], BASELINE)[0]
    assert "baseline" not in prose["data"]


def _progress(**extra: Any) -> dict[str, Any]:
    return {
        "id": "pr",
        "type": "progress",
        "data": {
            "x": {"label": "次数", "kind": "index"},
            "y": {"label": "accuracy", "direction": "max"},
            "series": [{"id": "best", "name": "历史最优", "role": "primary", "points": [[0, 0.97], [1, 0.9899]]}],
            **extra,
        },
    }


def test_a_progress_panel_gets_one_reference_line_per_metric_its_series_name() -> None:
    enriched = enrich_panels_with_baseline([_progress()], BASELINE)[0]
    assert enriched["data"]["refs"] == [{"value": 0.9914, "label": "基线：未改动的代码", "role": "baseline"}]
    svg, legend = render_panel_svg(enriched, width=900)
    group = _group(svg, 'data-role="baseline"')
    assert "基线：未改动的代码 0.9914" in group
    assert "stroke-dasharray:6 4" in group and "var(--baseline)" in group
    assert "基线：未改动的代码" in legend
    # Series on one axis that names the metric share a line; a series naming another metric adds its own
    three = _progress(
        series=[
            {"id": "a", "name": "甲", "points": [[0, 0.9]]},
            {"id": "b", "name": "乙", "points": [[0, 0.91]]},
            {"id": "c", "name": "丙", "metric": "latency_ms", "points": [[0, 1.4]]},
        ]
    )
    assert [ref["value"] for ref in enrich_panels_with_baseline([three], BASELINE)[0]["data"]["refs"]] == [
        0.9914,
        1.351,
    ]
    # The baseline line a method gave itself is kept as it is
    own = _progress(refs=[{"value": 0.99, "label": "基线", "role": "baseline"}])
    assert enrich_panels_with_baseline([own], BASELINE)[0] == own


def test_a_bars_panel_whose_value_axis_names_a_baseline_metric_gets_a_line_across_the_bars() -> None:
    bars = {
        "id": "ba",
        "type": "bars",
        "data": {
            "x": {"label": "候选"},
            "y": {"label": "latency_ms", "direction": "min"},
            "rows": [{"label": "c1", "value": 1.354}, {"label": "c2", "value": 2.1}, {"label": "c3", "value": 0.9}],
        },
    }
    plain_svg, plain_legend = render_panel_svg(bars, width=900)
    assert "基线" not in plain_svg and plain_legend == ""
    panel = enrich_panels_with_baseline([bars], BASELINE)[0]
    assert panel["data"]["baseline"] == 1.351 and panel["data"]["baseline_label"] == "基线：未改动的代码"
    svg, legend = render_panel_svg(panel, width=900)
    group = _group(svg, 'data-role="baseline"')
    assert "基线：未改动的代码 1.351" in group and "stroke-dasharray:6 4" in group
    assert "基线：未改动的代码 1.351" in legend
    # Past the end of the axis the line stands at the edge and says so
    far = enrich_panels_with_baseline([bars], {**BASELINE, "metrics": {"latency_ms": {"value": 90.0, "unit": "ms"}}})[0]
    assert "基线：未改动的代码 90 ›" in _group(render_panel_svg(far, width=900)[0], 'data-role="baseline"')


def test_the_baseline_line_of_a_bars_panel_breaks_around_the_bars_own_texts() -> None:
    def spans(rows: list[dict[str, Any]]) -> list[tuple[float, float]]:
        """Where the baseline's line is drawn, top to bottom."""
        bars = {"id": "ba", "type": "bars", "data": {"y": {"label": "latency_ms"}, "rows": rows}}
        panel = enrich_panels_with_baseline([bars], BASELINE)[0]
        group = _group(render_panel_svg(panel, width=900)[0], 'data-role="baseline"')
        drawn = re.findall(r"<line [^>]*y1=\"([\d.]+)\"[^>]*y2=\"([\d.]+)\"", group)
        return sorted((float(start), float(end)) for start, end in drawn)

    # Nothing across it: one line from the top of the frame to the bottom
    clear = spans([{"label": "c1", "value": 1.9}, {"label": "c2", "value": 2.4}])
    assert len(clear) == 1
    top, bottom = clear[0]
    # The value of a bar that ends just short of the baseline is written across it: the baseline gives way there
    crossing = spans([{"label": "c1", "value": 1.3}, {"label": "c2", "value": 2.4}])
    assert len(crossing) == 2
    (top_start, top_end), (bottom_start, bottom_end) = crossing
    assert (top_start, bottom_end) == (top, bottom) and top < top_end < bottom_start < bottom
    assert 15.0 < bottom_start - top_end < 30.0


def test_a_stat_that_names_its_metric_gets_the_baseline_reading_under_it_unless_it_brings_its_own() -> None:
    stats = {
        "id": "st",
        "type": "stats",
        "data": {
            "items": [
                {"id": "acc", "value": "98.99%", "caption": "最优 accuracy", "metric": "accuracy", "pin": True},
                {"id": "lat", "value": "1.354", "unit": "ms", "caption": "最优时延", "metric": "latency_us"},
                {"id": "own", "value": "3", "caption": "轮数", "metric": "accuracy", "compare": "上一轮 2"},
                {"id": "none", "value": "5", "caption": "任务", "metric": "tasks"},
            ]
        },
    }
    items = enrich_panels_with_baseline([stats], BASELINE)[0]["data"]["items"]
    # The second names its metric in microseconds but is shown in milliseconds: the shown unit wins
    assert [item.get("compare") for item in items] == ["基线 0.9914", "基线 1.351 ms", "上一轮 2", None]
    # A validator refuses a ``metric`` that is not a name, and a ``baseline`` of bars that is not a number
    issues = PanelValidator().validate_panels(
        [{"id": "s", "type": "stats", "data": {"items": [{"id": "a", "value": 1, "metric": 7}]}}]
    )[1]
    assert issues and issues[0].field == "data.items[0].metric"
    issues = PanelValidator().validate_panels(
        [
            {
                "id": "b",
                "type": "bars",
                "data": {"direction": "min", "rows": [{"label": "a", "value": 1}], "baseline": "1"},
            }
        ]
    )[1]
    assert issues and issues[0].field == "data.baseline"


def test_charts_that_name_no_baseline_metric_are_left_as_they_were() -> None:
    panels = [
        _scatter(x={"label": "params", "direction": "min"}),  # only one of two axes names one: not drawn
        {
            "id": "pr",
            "type": "progress",
            "data": {
                "x": {"label": "次数"},
                "y": {"label": "得分", "direction": "max"},
                "series": [{"id": "s", "name": "最优", "points": [[0, 1]]}],
            },
        },
        {
            "id": "ba",
            "type": "bars",
            "data": {"y": {"label": "吞吐", "direction": "max"}, "rows": [{"label": "a", "value": 3}]},
        },
        {"id": "st", "type": "stats", "data": {"items": [{"id": "n", "value": 1, "metric": "score"}]}},
        {"id": "md", "type": "markdown", "data": {"text": "x"}},
    ]
    for panel, enriched in zip(panels, enrich_panels_with_baseline(panels, BASELINE), strict=True):
        assert enriched == panel, panel["id"]
        assert _same_html(render_panel(enriched, width=900), render_panel(panel, width=900)), panel["id"]
    # No baseline: nothing changes at all
    assert enrich_panels_with_baseline(panels, None) == panels


def test_the_baseline_is_a_colour_role_of_its_own() -> None:
    assert "baseline" in COLOR_ROLES and role_color("baseline") == "var(--baseline)"
    assert "--baseline:#15191b;" in TOKENS_CSS and "--baseline:#eceff0;" in TOKENS_CSS


# ---------- A3.10 a unit mix-up is flagged, never corrected ----------


def test_two_values_of_one_time_or_size_metric_five_hundred_times_apart_are_flagged() -> None:
    assert unit_mix_suspected("latency_ms", 1.354, 1351.3)
    assert unit_mix_suspected("latency_us", 1351.3, 1.354)
    assert unit_mix_suspected("size_mb", 3.0, 3000.0)
    assert unit_mix_suspected("latency_ms", 1.0, UNIT_SUSPECT_RATIO)  # the line itself
    assert not unit_mix_suspected("latency_ms", 1.354, 1.351)
    assert not unit_mix_suspected("latency_ms", 1.0, 499.0)
    # A ratio this large is a difference, not a mix-up, where units are not a thousand apart
    assert not unit_mix_suspected("accuracy", 0.002, 0.99)
    assert not unit_mix_suspected("loss", 0.0005, 0.4)
    assert not unit_mix_suspected("acc_pct", 0.2, 99.0)
    # A name that says time or size without a unit suffix is read as such; a count is not
    assert unit_mix_suspected("mean_latency", 1.354, 1351.3)
    assert unit_mix_suspected("peak_mem", 300.0, 900_000.0)
    assert not unit_mix_suspected("steps", 1, 1000)
    # The unit a value is reported in outranks its name
    assert not unit_mix_suspected("latency", 1.0, 1000.0, unit="it/s")
    # Nothing is said of zero, or of a number and itself
    assert not unit_mix_suspected("latency_ms", 0.0, 1351.3)
    assert not unit_mix_suspected("latency_ms", -1.354, 1.354)


def test_the_reading_against_the_baseline_carries_the_warning_and_the_baseline_in_the_value_s_unit() -> None:
    # Measured under one name, a thousand apart: probably not one unit
    mixed = compare_to_baseline({"metrics": {"latency_ms": {"value": 1351.3, "unit": "ms"}}}, "latency_ms", 1.354)
    assert mixed["baseline"] == 1351.3 and mixed["reading"] == "基线 1351.3 ms"
    assert len(mixed["warnings"]) == 1 and "疑似单位不一致" in mixed["warnings"][0]
    # Within five hundred times there is no warning
    assert compare_to_baseline(BASELINE, "latency_ms", 1.354) == {
        "baseline": 1.351,
        "reading": "基线 1.351 ms",
        "warnings": [],
    }
    # Measured in microseconds, read in milliseconds: converted, so nothing to warn about
    in_us = {"metrics": {"latency_us": {"value": 1351.3, "unit": "us"}}}
    converted = compare_to_baseline(in_us, "latency_ms", 1.354)
    assert converted["baseline"] == pytest.approx(1.3513) and converted["reading"] == "基线 1.3513 ms"
    assert converted["warnings"] == []
    # No baseline for the metric: nothing at all
    nothing = {"baseline": None, "reading": None, "warnings": []}
    assert compare_to_baseline(BASELINE, "score", 3) == nothing
    assert compare_to_baseline(None, "accuracy", 0.99) == nothing
    assert compare_to_baseline(BASELINE, "accuracy", "n/a") == nothing
    assert metric_reading(BASELINE, "accuracy") == ("accuracy", 0.9914, None, False)
    assert metric_reading(BASELINE, "latency", "us") == ("latency_ms", pytest.approx(1351.0), "us", True)
    assert metric_reading(BASELINE, "nope") is None


# ---------- the archive ----------


def test_the_archive_summary_quotes_the_baseline() -> None:
    from grove.web.export import _summary_json, _summary_markdown

    payload = {
        "baseline": BASELINE,
        "metrics": {"wall_seconds": 1.0, "active_seconds": 1.0, "agent_seconds": 0.0, "resource_seconds": {}},
        "task_counts": {"total": 0, "done": 0, "failed": 0, "cancelled": 0},
        "pinned_stats": [],
        "goal": "g",
        "project_name": "p",
        "project_dir": "p",
        "method_name": "m",
        "status": "finished",
        "status_sentence": "已结束",
        "headline": "",
        "created_at": 0,
        "updated_at": 0,
        "finished_at": 0,
        "finish_reason": None,
        "finish_summary": None,
        "finish_task_id": None,
        "apply_command": None,
        "dropped_panel_issues": [],
        "all_tasks": [],
    }
    assert json.loads(_summary_json(payload, "r-1"))["baseline"] == BASELINE
    summary = _summary_markdown(payload, "r-1")
    assert "## 基线：`基线：未改动的代码`" in summary
    assert "- **accuracy**：`0.9914`" in summary and "- **latency_ms**：`1.351 ms`" in summary
    assert "基线" not in _summary_markdown({**payload, "baseline": None}, "r-1")
