"""The base layer's own charts of a run (WP14 of ``docs/status/2026-12-23-node-page-work-order.md``, A14.1–A14.7):
the trend of the best so far, and the trade-off between two metrics, drawn from what the nodes measured."""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from typing import Any

from grove.plot.charts import render_panel_svg
from grove.runtime.baseline import baseline_record, write_baseline
from grove.spec import split_metric_key
from grove.web.baseline import enrich_panels_with_baseline
from grove.web.payload import base_chart_panels, build_run_payload, build_run_summary
from grove.web.tradeoff import build_tradeoff, tradeoff_panel
from grove.web.trend import build_trend, trend_panel, trend_title

BASELINE = baseline_record("基线：未改动的代码", {"accuracy": {"value": 0.97, "unit": None}, "latency_us": 1200.0})


def _node(
    node_id: str, *readings: tuple[str, float, str], name: str = "", at: float | None = None, **extra: Any
) -> dict[str, Any]:
    """A node that measured ``readings``, each ``(metric, value, direction)``, in the unit its name ends in."""
    metrics = [
        {"id": metric, "label": metric, "value": value, "direction": way, "unit": split_metric_key(metric)[1]}
        for metric, value, way in readings
    ]
    return {
        "id": node_id,
        "label": node_id,
        "name": name or f"方案 {node_id}",
        "state": "done",
        "metrics": metrics,
        "evaluated_at": at,
        **extra,
    }


def _lineage(*nodes: dict[str, Any]) -> dict[str, Any]:
    return {"id": "tree", "type": "lineage", "title": "谱系", "data": {"nodes": list(nodes)}}


def _progress_of_the_method() -> dict[str, Any]:
    """A progress panel a method pushed itself, as recorded before its nodes carried metrics."""
    return {
        "id": "m-progress",
        "type": "progress",
        "title": "历史最优演进曲线",
        "span": 2,
        "data": {
            "x": {"label": "评测次数"},
            "y": {"label": "fitness", "direction": "max"},
            "series": [
                {"name": "历史最优", "role": "primary", "draw": "step", "points": [[1, 0.4], [2, 0.7], [3, 0.7]]}
            ],
        },
    }


def _run_dir(
    base: Path,
    panels: list[dict[str, Any]],
    *,
    evaluations: list[dict[str, Any]] | None = None,
    baseline: dict[str, Any] | None = None,
) -> Path:
    """A run's directory as the pages read it: its database with one run, its panels, and where given the
    script tasks that evaluated its nodes (``cand``, ``accuracy``, ``finished_at``) and its baseline."""
    run_dir = base / "proj" / ".grove" / "runs" / "r-1"
    run_dir.mkdir(parents=True)
    conn = sqlite3.connect(str(run_dir / "grove.db"))
    try:
        conn.executescript(
            """
            CREATE TABLE runs (
                run_id TEXT PRIMARY KEY, method_name TEXT NOT NULL, project_dir TEXT NOT NULL,
                status TEXT NOT NULL, config_json TEXT NOT NULL DEFAULT '{}',
                headline TEXT NOT NULL DEFAULT '', wall_seconds REAL NOT NULL DEFAULT 0,
                active_seconds REAL NOT NULL DEFAULT 0, agent_seconds REAL NOT NULL DEFAULT 0,
                resource_seconds_json TEXT NOT NULL DEFAULT '{}',
                created_at REAL NOT NULL DEFAULT 0, updated_at REAL NOT NULL DEFAULT 0
            );
            CREATE TABLE tasks (
                task_id TEXT PRIMARY KEY, run_id TEXT NOT NULL, name TEXT NOT NULL, kind TEXT NOT NULL,
                status TEXT NOT NULL, meta_json TEXT NOT NULL DEFAULT '{}',
                output_json TEXT NOT NULL DEFAULT '{}',
                created_at REAL NOT NULL DEFAULT 0, started_at REAL, finished_at REAL
            );
            CREATE TABLE events (
                seq INTEGER PRIMARY KEY, run_id TEXT NOT NULL, kind TEXT NOT NULL,
                payload_json TEXT NOT NULL DEFAULT '{}', task_id TEXT,
                delivered INTEGER NOT NULL DEFAULT 1, created_at REAL NOT NULL DEFAULT 0
            );
            """
        )
        conn.execute(
            "INSERT INTO runs VALUES ('r-1', 'demo', ?, 'running', '{}', '', 0, 0, 0, '{}', 1.0, 2.0)",
            (str(base / "proj"),),
        )
        for number, evaluation in enumerate(evaluations or [], 1):
            conn.execute(
                "INSERT INTO tasks VALUES (?, 'r-1', 'evaluate', 'script', 'done', ?, ?, ?, ?, ?)",
                (
                    f"t-{number:04d}",
                    json.dumps({"cand": evaluation["cand"]}),
                    json.dumps({"accuracy": evaluation["accuracy"]}),
                    float(evaluation["finished_at"]) - 1.0,
                    float(evaluation["finished_at"]) - 1.0,
                    float(evaluation["finished_at"]),
                ),
            )
        conn.commit()
    finally:
        conn.close()
    (run_dir / "views.json").write_text(json.dumps({"panels": panels}, ensure_ascii=False), encoding="utf-8")
    if baseline is not None:
        write_baseline(run_dir, baseline)
    return run_dir


# ---------- A14.1 the trend is the best so far ----------


def test_the_trend_is_the_best_so_far_of_a_metric_to_raise() -> None:
    nodes = [
        _node("a0001", ("accuracy", 0.97, "max")),
        _node("a0002", ("accuracy", 0.975, "max")),
        _node("a0003", ("accuracy", 0.98, "max")),
        _node("a0004", ("accuracy", 0.99, "max")),
    ]
    trend = build_trend(nodes)
    assert trend["points"] == [[1, 0.97], [2, 0.975], [3, 0.98], [4, 0.99]]
    assert (trend["metric"], trend["direction"], trend["source"]) == ("accuracy", "max", "metrics")
    # A step back does not bring the best down
    assert build_trend([*nodes, _node("a0005", ("accuracy", 0.971, "max"))])["points"][-1] == [5, 0.99]


def test_the_trend_of_a_metric_to_lower_only_goes_down() -> None:
    nodes = [
        _node("a0001", ("mse", 3.2, "min")),
        _node("a0002", ("mse", 2.9, "min")),
        _node("a0003", ("mse", 3.0, "min")),
        _node("a0004", ("mse", 2.5, "min")),
    ]
    trend = build_trend(nodes)
    assert trend["points"] == [[1, 3.2], [2, 2.9], [3, 2.9], [4, 2.5]]
    assert trend["direction"] == "min"


def test_results_are_taken_in_the_order_they_came_out_not_in_the_order_of_the_panel() -> None:
    nodes = [
        _node("a0001", ("accuracy", 0.9, "max"), at=30.0),
        _node("a0002", ("accuracy", 0.95, "max"), at=10.0),
        _node("a0003", ("accuracy", 0.92, "max"), at=20.0),
    ]
    assert build_trend(nodes)["points"] == [[1, 0.95], [2, 0.95], [3, 0.95]]
    # A node whose result time is not known comes first: a node that reads without an evaluation task of its
    # own is a starting point, measured before the candidates were
    start = build_trend([*nodes, _node("a0000", ("accuracy", 0.9, "max"))])
    assert start["points"] == [[1, 0.9], [2, 0.95], [3, 0.95], [4, 0.95]]
    # On a home row, read off the panel alone, the panel's order is all there is
    panel_order = [_node("a0001", ("accuracy", 0.9, "max")), _node("a0002", ("accuracy", 0.95, "max"))]
    assert build_trend(panel_order)["points"] == [[1, 0.9], [2, 0.95]]


def test_the_metric_is_the_one_the_method_called_its_best_else_the_first_one_a_node_reads() -> None:
    nodes = [_node("a0001", ("latency_ms", 2.0, "min"), ("accuracy", 0.98, "max"))]
    assert build_trend(nodes)["metric"] == "latency"
    pinned = build_trend(nodes, best_metric="accuracy")
    assert (pinned["metric"], pinned["source"]) == ("accuracy", "best")
    # A best of a metric nothing reads with a direction is passed over
    passed = build_trend(nodes, best_metric="f1")
    assert (passed["metric"], passed["source"]) == ("latency", "metrics")
    # A metric read in another unit than the first node's is converted into it
    mixed = [
        _node("a0001", ("latency_ms", 2.0, "min")),
        {
            "id": "a0002",
            "name": "二",
            "metrics": [{"id": "latency_us", "label": "latency_us", "value": 1500.0, "direction": "min", "unit": "us"}],
        },
    ]
    assert build_trend(mixed)["points"] == [[1, 2.0], [2, 1.5]]


# ---------- A14.2 nothing measured, nothing drawn ----------


def test_nothing_read_with_a_direction_is_no_trend_and_no_panel(tmp_path: Path) -> None:
    run_dir = _run_dir(tmp_path / "bare", [_lineage(_node("a0001"), _node("a0002"))])
    payload = build_run_payload(run_dir)
    assert payload["trend"] is None and payload["spark"] == {}
    assert [meta["id"] for meta in payload["chart_meta"]] == []
    # A reading that is not a finite number is not one
    for bad in (float("nan"), float("inf"), True, "0.9", None):
        node = {"id": "a0001", "metrics": [{"id": "accuracy", "label": "accuracy", "value": bad, "direction": "max"}]}
        assert build_trend([node]) is None
    # One result is a one-point line, drawn like any other
    trend, panels = base_chart_panels(
        [_node("a0001", ("accuracy", 0.97, "max"))], best_metric=None, baseline=None, method_panels=[]
    )
    assert trend["points"] == [[1, 0.97]]
    assert [panel["id"] for panel in panels] == ["base-trend"]


# ---------- A14.3 the baseline ----------


def test_a_baseline_for_the_metric_is_a_reference_line_of_the_chart_in_the_charts_unit() -> None:
    nodes = [
        _node("a0001", ("accuracy", 0.975, "max"), ("latency_ms", 1.5, "min")),
        _node("a0002", ("accuracy", 0.98, "max"), ("latency_ms", 1.3, "min")),
    ]
    trend, panels = base_chart_panels(nodes, best_metric=None, baseline=BASELINE, method_panels=[])
    assert trend["baseline"] == 0.97
    # The run page puts the baseline on the chart before drawing it
    svg, legend = render_panel_svg(enrich_panels_with_baseline(panels, BASELINE)[0], width=1000)
    assert 'data-role="baseline"' in svg and "基线：未改动的代码" in legend
    # In the unit the trend is in, where that is not the unit the baseline was written in
    latency = build_trend(nodes, best_metric="latency", baseline=BASELINE)
    assert (latency["unit"], latency["baseline"]) == ("ms", 1.2)
    panel = trend_panel(latency)
    assert panel["title"] == "历史最优 latency_ms" and (panel["data"]["y"]["unit"]) == "ms"
    # A baseline without the metric leaves the reference line out
    other = build_trend(nodes, best_metric="accuracy", baseline=baseline_record("基线：起始代码", {"f1": 0.9}))
    assert other["baseline"] is None


def test_without_a_baseline_the_chart_has_no_reference_line() -> None:
    nodes = [_node("a0001", ("accuracy", 0.97, "max")), _node("a0002", ("accuracy", 0.98, "max"))]
    trend, panels = base_chart_panels(nodes, best_metric=None, baseline=None, method_panels=[])
    assert trend["baseline"] is None
    svg, _legend = render_panel_svg(panels[0], width=1000)
    assert 'data-role="baseline"' not in svg


def test_the_trend_panel_says_which_metric_it_plots_which_way_is_better_and_what_each_point_is() -> None:
    nodes = [
        _node("a0001", ("mse", 3.2, "min")),
        _node("a0002", ("mse", 2.9, "min")),
        _node("a0003", ("mse", 3.0, "min")),
    ]
    _trend, panels = base_chart_panels(nodes, best_metric=None, baseline=None, method_panels=[])
    panel = panels[0]
    assert (panel["type"], panel["span"], panel["title"]) == ("progress", 2, "历史最优 mse")
    data = panel["data"]
    assert (data["y"]["label"], data["y"]["direction"], data["x"]["label"]) == ("mse", "min", "第几个结果")
    assert data["series"][0]["points"] == [[1, 3.2], [2, 2.9], [3, 2.9]]
    assert data["attempts"] == [[1, 3.2], [2, 2.9], [3, 3.0]]
    assert trend_title({"metric": "loss", "label": "loss", "unit": "%"}) == "历史最优 loss（%）"
    # A long run is thinned to what the chart may carry, its last point kept
    many = [_node(f"a{i:04d}", ("accuracy", i / 3000, "max")) for i in range(3000)]
    long = trend_panel(build_trend(many), readings=[i / 3000 for i in range(3000)], budget=1000)["data"]
    assert len(long["series"][0]["points"]) + len(long["attempts"]) == 1000
    assert long["series"][0]["points"][-1] == [3000, 2999 / 3000]


# ---------- the trade-off ----------


def test_a_trade_off_is_drawn_where_two_metrics_are_better_in_opposite_directions() -> None:
    nodes = [
        _node("a0001", ("accuracy", 0.98, "max"), ("latency_ms", 2.0, "min"), name="小模型"),
        _node("a0002", ("accuracy", 0.99, "max"), ("latency_ms", 1.5, "min"), name="又快又准"),
        _node("a0003", ("accuracy", 0.985, "max"), ("latency_ms", 1.8, "min"), name="被支配"),
        _node("a0004", ("accuracy", 0.97, "max"), ("latency_ms", 1.2, "min"), name="快但不准"),
    ]
    tradeoff = build_tradeoff(nodes, primary="accuracy")
    assert (tradeoff["y"]["metric"], tradeoff["x"]["metric"]) == ("accuracy", "latency")
    assert [(point["id"], point["front"]) for point in tradeoff["points"]] == [
        ("a0001", False),
        ("a0002", True),
        ("a0003", False),
        ("a0004", True),
    ]
    panel = tradeoff_panel(tradeoff)
    assert (panel["type"], panel["title"]) == ("scatter", "取舍：accuracy 与 latency_ms")
    assert (panel["data"]["x"]["direction"], panel["data"]["y"]["direction"]) == ("min", "max")
    # Two metrics better the same way are no trade-off, nor is a single node
    assert build_tradeoff([_node("a0001", ("accuracy", 0.98, "max"), ("f1", 0.9, "max"))], primary="accuracy") is None
    assert build_tradeoff(nodes[:1], primary="accuracy") is None


def test_the_trade_off_carries_the_baseline_and_the_target_of_the_axis_to_lower() -> None:
    baseline = baseline_record(
        "基线：未改动的代码", {"accuracy": {"value": 0.97, "unit": None}, "latency_ms": {"value": 1.6, "unit": "ms"}}
    )
    nodes = [
        # The starting point, standing where the baseline is
        _node("baseline", ("accuracy", 0.97, "max"), ("latency_ms", 1.6, "min")),
        _node("a0001", ("accuracy", 0.98, "max"), ("latency_ms", 1.4, "min")),
        _node("a0002", ("accuracy", 0.99, "max"), ("latency_ms", 1.5, "min")),
    ]
    nodes[1]["metrics"][1]["target"] = 0.8
    tradeoff = build_tradeoff(nodes, primary="accuracy", baseline=baseline)
    assert tradeoff["baseline"] == {"x": 1.6, "y": 0.97, "label": "基线：未改动的代码"}
    assert tradeoff["constraint"] == {"value": 0.8, "at_most": True, "label": "目标：latency_ms 不超过 0.8"}
    # The baseline's mark stands for the starting point: it is not a point of its own on top of it
    assert [point["id"] for point in tradeoff["points"]] == ["a0001", "a0002"]
    # Without a baseline there is no mark, and the node is a point like any other
    assert len(build_tradeoff(nodes, primary="accuracy")["points"]) == 3


def test_a_method_that_pushed_a_scatter_of_its_own_has_none_drawn_over_it() -> None:
    nodes = [
        _node("a0001", ("accuracy", 0.98, "max"), ("latency_ms", 2.0, "min")),
        _node("a0002", ("accuracy", 0.99, "max"), ("latency_ms", 1.5, "min")),
    ]
    own = [{"id": "nas-pareto", "type": "scatter", "title": "前沿", "data": {}}]
    drawn = base_chart_panels(nodes, best_metric=None, baseline=None, method_panels=own)[1]
    assert [panel["id"] for panel in drawn] == ["base-trend"]
    drawn = base_chart_panels(nodes, best_metric=None, baseline=None, method_panels=[])[1]
    assert [panel["id"] for panel in drawn] == ["base-trend", "base-tradeoff"]
    # With the run's baseline on both axes, the scatter takes it as its mark
    svg, legend = render_panel_svg(enrich_panels_with_baseline(drawn, BASELINE)[1], width=1000)
    assert 'data-role="baseline"' in svg and "基线：未改动的代码" in legend


# ---------- A14.6 the home table's sparkline is the trend ----------


def test_the_home_rows_sparkline_is_the_trend_and_so_is_the_run_pages(tmp_path: Path) -> None:
    # The panel lists a0001, a0002, a0003; a0002's result came out first, a0003's last
    nodes = [
        _node("a0001", ("accuracy", 0.97, "max")),
        _node("a0002", ("accuracy", 0.99, "max")),
        _node("a0003", ("accuracy", 0.98, "max")),
    ]
    evaluations = [
        {"cand": "a0003", "accuracy": 0.98, "finished_at": 30.0},
        {"cand": "a0001", "accuracy": 0.97, "finished_at": 20.0},
        {"cand": "a0002", "accuracy": 0.99, "finished_at": 10.0},
    ]
    run_dir = _run_dir(tmp_path / "run", [_lineage(*nodes)], evaluations=evaluations, baseline=BASELINE)
    # A home row is read off the panel alone: the panel's order
    row = build_run_summary(run_dir)
    assert row["trend"]["points"] == [[1, 0.97], [2, 0.99], [3, 0.99]]
    assert row["spark"] == {"points": [[1, 0.97], [2, 0.99], [3, 0.99]], "label": "accuracy", "last": 0.99}
    # The run page knows when each result came out, from the evaluation tasks
    payload = build_run_payload(run_dir)
    assert payload["trend"]["points"] == [[1, 0.99], [2, 0.99], [3, 0.99]]
    assert payload["spark"]["points"] == payload["trend"]["points"]
    assert [meta["id"] for meta in payload["chart_meta"]] == ["base-trend"]
    assert [node["evaluated_at"] for node in payload["nodes"]] == [20.0, 10.0, 30.0]


def test_a_run_recorded_before_its_nodes_carried_metrics_keeps_the_methods_own_curve(tmp_path: Path) -> None:
    run_dir = _run_dir(tmp_path / "old", [_lineage(_node("a0001"), _node("a0002")), _progress_of_the_method()])
    row = build_run_summary(run_dir)
    assert row["trend"] is None
    assert row["spark"] == {"points": [[1, 0.4], [2, 0.7], [3, 0.7]], "label": "fitness", "last": 0.7}
    payload = build_run_payload(run_dir)
    assert payload["trend"] is None and [meta["id"] for meta in payload["chart_meta"]] == ["m-progress"]


# ---------- A14.7 the six methods ----------

# What the nodes of each built-in method carry, as its panels write them
NAS_AGENT = [
    _node("a0001", ("accuracy", 0.9899, "max"), ("latency_ms", 1.354, "min")),
    _node("a0002", ("accuracy", 0.9912, "max"), ("latency_ms", 1.1, "min")),
]
NAS_AGENT[0]["metrics"][1]["target"] = 0.6758
SIX_METHODS: dict[str, list[dict[str, Any]]] = {
    "nas_agent": NAS_AGENT,
    "genesis_nas": [
        _node("a0001", ("accuracy", 0.9, "max"), ("params", 3, "min"), ("latency_ms", 2.5, "min")),
        _node("a0002", ("accuracy", 0.92, "max"), ("params", 4, "min"), ("latency_ms", 2.2, "min")),
    ],
    "evoresearch": [
        _node("w0001", ("accuracy", 0.97, "max"), ("latency_ms", 1.4, "min")),
        _node("w0002", ("accuracy", 0.975, "max"), ("latency_ms", 1.2, "min")),
    ],
    "evotrias": [
        _node("c0001", ("fitness", 0.4, "max"), ("latency_ms", 2.0, "min")),
        _node("c0002", ("fitness", 0.7, "max"), ("latency_ms", 1.8, "min")),
    ],
    "greedy": [
        _node("c0001", ("fitness", 0.6, "max"), ("latency_ms", 2.0, "min")),
        _node("c0002", ("fitness", 0.65, "max"), ("latency_ms", 1.9, "min")),
    ],
    "mcts": [
        _node("n0001", ("fitness", 0.5, "max"), ("latency_ms", 2.2, "min")),
        _node("n0002", ("fitness", 0.6, "max"), ("latency_ms", 2.0, "min")),
    ],
}


def test_every_built_in_method_gets_the_trend_and_the_trade_off_where_there_is_one() -> None:
    own_scatter = {"nas_agent": [{"id": "nas-pareto", "type": "scatter", "title": "前沿", "data": {}}]}
    for method, nodes in SIX_METHODS.items():
        trend, panels = base_chart_panels(
            nodes, best_metric=None, baseline=None, method_panels=own_scatter.get(method, [])
        )
        assert trend is not None and trend["points"][-1][1] == max(
            metric["value"] for node in nodes for metric in node["metrics"] if metric["id"] == trend["metric"]
        ), method
        drawn = [panel["id"] for panel in panels]
        # nas_agent pushes a Pareto scatter of its own; the others take the base's
        assert drawn == (["base-trend"] if method == "nas_agent" else ["base-trend", "base-tradeoff"]), (method, drawn)
    # Light-mode greedy, mcts and evotrias measure one metric: the trend, and no trade-off
    single = [_node("c0001", ("fitness", 0.4, "max")), _node("c0002", ("fitness", 0.7, "max"))]
    assert [
        panel["id"] for panel in base_chart_panels(single, best_metric=None, baseline=None, method_panels=[])[1]
    ] == ["base-trend"]


def test_same_direction_multi_objective_gets_pareto_scatter_and_method_progress_avoids_duplicate_trend() -> None:
    dual_max = [
        _node("w0001", ("throughput", 3.1, "max"), ("reliability", 0.99, "max")),
        _node("w0002", ("throughput", 3.6, "max"), ("reliability", 0.94, "max")),
        _node("w0003", ("throughput", 3.2, "max"), ("reliability", 0.93, "max")),
    ]
    tradeoff = build_tradeoff(dual_max, primary="throughput")
    assert tradeoff is not None
    assert (tradeoff["y"]["metric"], tradeoff["x"]["metric"]) == ("throughput", "reliability")
    assert [(p["id"], p["front"]) for p in tradeoff["points"]] == [
        ("w0001", True),
        ("w0002", True),
        ("w0003", False),
    ]

    own_progress = [
        {
            "id": "m-progress",
            "type": "progress",
            "title": "历史最优",
            "data": {"series": [{"id": "best", "points": [[1, 3.1], [2, 3.6]]}]},
        }
    ]
    trend, panels = base_chart_panels(dual_max, best_metric="throughput", baseline=None, method_panels=own_progress)
    assert trend is not None and trend["points"][-1][1] == 3.6
    # Method already published a progress chart -> only base-tradeoff is added, zero duplicate progress chart
    assert [p["id"] for p in panels] == ["base-tradeoff"]
