"""Tests for the adaptive visualization engine, graph wiring, table enrichment, media/node-panel APIs,
script silent-JSON details, place/order routing, and archive bundling."""

from __future__ import annotations

import http.client
import json
import sqlite3
import threading
import urllib.parse
from pathlib import Path
from typing import Any

from grove.plot.charts import render_panel, render_panel_svg
from grove.plot.validator import PanelValidator
from grove.runtime.baseline import baseline_record, write_baseline
from grove.spec import MAX_MEDIA_FILE_BYTES, split_metric_key
from grove.web.adaptive import (
    DELTAS_PANEL_ID,
    DISTRIBUTION_PANEL_ID,
    FRONT_COMPARE_PANEL_ID,
    NODES_TABLE_PANEL_ID,
    RANKING_PANEL_ID,
    adaptive_panels,
    base_nodes_table,
    compute_knee_index,
    enrich_table_panel,
)
from grove.web.archive import archive_html, build_archive_bundle
from grove.web.canvas import canvas_of_run, place_panels
from grove.web.detail import build_task_detail, deliverables_of_task
from grove.web.media import MEDIA_CSP_HEADER
from grove.web.payload import base_chart_panels, build_run_payload
from grove.web.server import create_server
from grove.web.tradeoff import build_tradeoff, build_tradeoff_views, tradeoff_panel
from grove.web.trend import build_trend, trend_panel

# Minimal valid 1x1 PNG bytes
_TINY_PNG = (
    b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01"
    b"\x08\x02\x00\x00\x00\x90wS\xde\x00\x00\x00\x0cIDATx\x9cc\xf8\x0f\x00"
    b"\x00\x01\x01\x00\x05\x18\xd8N\x00\x00\x00\x00IEND\xaeB`\x82"
)


def _node(
    nid: str,
    *readings: tuple[str, float, str],
    parent: str = "",
    lane: str = "",
    at: float | None = None,
    name: str = "",
    brief: str = "",
    **extra: Any,
) -> dict[str, Any]:
    metrics = [
        {"id": m, "label": m, "value": v, "direction": d, "unit": split_metric_key(m)[1]}
        for m, v, d in readings
    ]
    node: dict[str, Any] = {
        "id": nid,
        "label": nid,
        "name": name or f"节点 {nid}",
        "state": "done",
        "metrics": metrics,
        "evaluated_at": at,
        **extra,
    }
    if parent:
        node["parent"] = parent
    if lane:
        node["lane"] = lane
    if brief:
        node["brief"] = brief
    return node


def _create_test_run(
    tmp_path: Path,
    panels: list[dict[str, Any]],
    *,
    tasks: list[dict[str, Any]] | None = None,
    baseline: dict[str, Any] | None = None,
) -> tuple[Path, Path, str]:
    grove_home = tmp_path / "grove_home"
    grove_home.mkdir(parents=True, exist_ok=True)
    proj_dir = tmp_path / "proj"
    run_id = "r-adapt-1"
    run_dir = proj_dir / ".grove" / "runs" / run_id
    run_dir.mkdir(parents=True, exist_ok=True)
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
                task_id TEXT PRIMARY KEY, run_id TEXT NOT NULL, name TEXT NOT NULL,
                title TEXT, kind TEXT NOT NULL, role TEXT, status TEXT NOT NULL,
                dispatch_count INTEGER NOT NULL DEFAULT 0, summary TEXT DEFAULT '',
                error_reason TEXT, error_message TEXT, matched_line TEXT,
                meta_json TEXT NOT NULL DEFAULT '{}',
                deliverables_json TEXT NOT NULL DEFAULT '[]',
                output_json TEXT NOT NULL DEFAULT '{}',
                head_commit TEXT, base_commit TEXT, diff_stat TEXT DEFAULT '',
                patch_path TEXT, log_path TEXT, watch_json TEXT,
                created_at REAL NOT NULL DEFAULT 0, started_at REAL, finished_at REAL
            );
            CREATE TABLE dispatches (
                run_id TEXT NOT NULL, task_id TEXT NOT NULL, dispatch INTEGER NOT NULL,
                status TEXT NOT NULL, order_path TEXT DEFAULT '', agent_session_id TEXT,
                summary TEXT DEFAULT '', error_reason TEXT, error_message TEXT,
                started_at REAL, finished_at REAL, duration_seconds REAL
            );
            CREATE TABLE jobs (
                job_id TEXT PRIMARY KEY, run_id TEXT NOT NULL, task_id TEXT NOT NULL,
                status TEXT NOT NULL, log_path TEXT, started_at REAL
            );
            CREATE TABLE events (
                seq INTEGER PRIMARY KEY, run_id TEXT NOT NULL, kind TEXT NOT NULL,
                payload_json TEXT NOT NULL DEFAULT '{}', task_id TEXT,
                delivered INTEGER NOT NULL DEFAULT 1, created_at REAL NOT NULL DEFAULT 0
            );
            """
        )
        conn.execute(
            "INSERT INTO runs (run_id, method_name, project_dir, status, created_at, updated_at) "
            "VALUES (?, 'demo', ?, 'running', 1.0, 2.0)",
            (run_id, str(proj_dir)),
        )
        for idx, t in enumerate(tasks or [], 1):
            conn.execute(
                "INSERT INTO tasks (task_id, run_id, name, kind, status, meta_json, deliverables_json, "
                "output_json, head_commit, created_at, started_at, finished_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    t["task_id"],
                    run_id,
                    t.get("name", "step"),
                    t.get("kind", "script"),
                    t.get("status", "done"),
                    json.dumps(t.get("meta", {})),
                    json.dumps(t.get("deliverables", [])),
                    json.dumps(t.get("output", {})),
                    t.get("head_commit"),
                    float(t.get("created_at", idx)),
                    float(t.get("started_at", idx)),
                    float(t.get("finished_at", idx + 0.5)),
                ),
            )
        conn.commit()
    finally:
        conn.close()
    (run_dir / "views.json").write_text(json.dumps({"panels": panels}, ensure_ascii=False), encoding="utf-8")
    if baseline is not None:
        write_baseline(run_dir, baseline)
    return grove_home, run_dir, run_id


def _http_get(port: int, path: str, headers: dict[str, str] | None = None) -> tuple[int, dict[str, str], bytes]:
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
    try:
        conn.request("GET", path, headers=headers or {})
        resp = conn.getresponse()
        body = resp.read()
        hdrs = {k.lower(): v for k, v in resp.getheaders()}
        return resp.status, hdrs, body
    finally:
        conn.close()


# ---------------------------------------------------------------------------
# 1. 1D / 2D / >=3D adaptive visualization
# ---------------------------------------------------------------------------


def test_1d_adaptive_generates_stems_bars_distribution_and_no_pareto() -> None:
    nodes = [
        _node("n0", ("score", 0.50, "max"), lane="A", at=1.0),
        _node("n1", ("score", 0.62, "max"), parent="n0", lane="A", at=2.0),
        _node("n2", ("score", 0.58, "max"), parent="n1", lane="A", at=3.0),
        _node("n3", ("score", 0.71, "max"), parent="n0", lane="B", at=4.0),
        _node("n4", ("score", 0.68, "max"), parent="n3", lane="B", at=5.0),
        _node("n5", ("score", 0.79, "max"), parent="n4", lane="B", at=6.0),
    ]
    baseline = baseline_record("基线", {"score": 0.45})
    trend, panels = base_chart_panels(nodes, best_metric="score", baseline=baseline, method_panels=[])
    assert trend is not None
    ids = [p["id"] for p in panels]
    assert "base-trend" in ids
    assert "base-tradeoff" not in ids
    assert DELTAS_PANEL_ID in ids
    assert RANKING_PANEL_ID in ids
    assert DISTRIBUTION_PANEL_ID in ids

    by_id = {p["id"]: p for p in panels}
    assert by_id[DELTAS_PANEL_ID]["type"] == "stems"
    assert all(r["node"] for r in by_id[DELTAS_PANEL_ID]["data"]["rows"])
    assert by_id[RANKING_PANEL_ID]["type"] == "bars"
    assert by_id[RANKING_PANEL_ID]["data"]["baseline"] == 0.45
    assert by_id[DISTRIBUTION_PANEL_ID]["data"]["mode"] == "box"

    # Method supplying stems/bars/distribution suppresses duplicates
    existing = [
        {"id": "m-s", "type": "stems", "data": {}},
        {"id": "m-b", "type": "bars", "data": {}},
        {"id": "m-d", "type": "distribution", "data": {}},
    ]
    assert adaptive_panels(nodes, trend=trend, tradeoff=None, baseline=baseline, method_panels=existing) == []


def test_2d_opposite_and_same_direction_plus_knee() -> None:
    # Opposite directions (max score, min cost_ms) with 4 Pareto-front points forming a clear knee
    nodes = [
        _node("p0", ("score", 0.50, "max"), ("cost_ms", 1.0, "min"), lane="A", at=1.0),
        _node("p1", ("score", 0.85, "max"), ("cost_ms", 1.5, "min"), parent="p0", lane="A", at=2.0),
        _node("p2", ("score", 0.92, "max"), ("cost_ms", 4.0, "min"), parent="p1", lane="B", at=3.0),
        _node("p3", ("score", 0.94, "max"), ("cost_ms", 9.0, "min"), parent="p2", lane="B", at=4.0),
        _node("p4", ("score", 0.60, "max"), ("cost_ms", 5.0, "min"), parent="p0", lane="A", at=5.0),
    ]
    tradeoff = build_tradeoff(nodes, primary="score")
    assert tradeoff is not None
    assert all(pt["id"] and pt["node"] == pt["id"] for pt in tradeoff["points"])
    assert {pt.get("group") for pt in tradeoff["points"]} == {"A", "B"}

    _trend, panels = base_chart_panels(nodes, best_metric="score", baseline=None, method_panels=[])
    by_id = {p["id"]: p for p in panels}
    assert "base-tradeoff" in by_id
    assert FRONT_COMPARE_PANEL_ID in by_id
    assert DELTAS_PANEL_ID in by_id
    front_panel = by_id[FRONT_COMPARE_PANEL_ID]
    assert front_panel["type"] == "tradeoff"
    assert front_panel["data"]["knee"] == 1
    assert front_panel["data"]["knee_label"] == "拐点"
    assert compute_knee_index([(1.0, 0.5), (1.5, 0.85), (4.0, 0.92), (9.0, 0.94)]) == 1
    assert compute_knee_index([(0.0, 0.0), (1.0, 1.0)]) is None

    # Same-direction 2D multi-objective also works
    same_dir = [
        _node("s0", ("throughput", 10.0, "max"), ("reliability", 0.99, "max")),
        _node("s1", ("throughput", 14.0, "max"), ("reliability", 0.95, "max")),
        _node("s2", ("throughput", 11.0, "max"), ("reliability", 0.92, "max")),
    ]
    to_same = build_tradeoff(same_dir, primary="throughput")
    assert to_same is not None
    assert [p["front"] for p in to_same["points"]] == [True, True, False]


def test_3d_tradeoff_generates_switchable_views() -> None:
    nodes = [
        _node("m0", ("score", 0.80, "max"), ("cost_ms", 5.0, "min"), ("mem_mb", 120.0, "min"), ("f1", 0.78, "max")),
        _node("m1", ("score", 0.90, "max"), ("cost_ms", 8.0, "min"), ("mem_mb", 200.0, "min"), ("f1", 0.89, "max")),
        _node("m2", ("score", 0.85, "max"), ("cost_ms", 3.0, "min"), ("mem_mb", 160.0, "min"), ("f1", 0.83, "max")),
    ]
    to = build_tradeoff(nodes, primary="score")
    assert to is not None
    views = build_tradeoff_views(nodes, primary="score")
    assert 2 <= len(views) <= 4
    panel = tradeoff_panel(to, views=views)
    assert "views" in panel and len(panel["views"]) == len(views)
    html = render_panel(panel, width=820)
    assert "data-view-panel=" in html


# ---------------------------------------------------------------------------
# 2. Trend milestones, top-5 trimming, y_tail, stalls, budget thinning
# ---------------------------------------------------------------------------


def test_trend_milestones_trimming_y_tail_stalls_and_thinning() -> None:
    # 8 strictly improving jumps -> 7 milestones -> top 5 gain + last keep labels, others blank
    jump_vals = [0.10, 0.12, 0.30, 0.31, 0.55, 0.56, 0.75, 0.80]
    nodes = [_node(f"j{i}", ("score", v, "max"), name=f"跃升{i}") for i, v in enumerate(jump_vals)]
    # Add 6 consecutive non-improving points to trigger a stall
    nodes.extend(_node(f"st{i}", ("score", 0.70, "max")) for i in range(6))

    trend = build_trend(nodes)
    assert trend is not None
    assert len(trend["nodes"]) == len(nodes)
    assert len(trend["attempt_nodes"]) == len(nodes)
    ms = trend["milestones"]
    assert len(ms) == 7
    assert all(m["node"].startswith("j") for m in ms)
    labeled = [m for m in ms if m["label"]]
    assert 5 <= len(labeled) <= 6
    assert ms[-1]["label"] != ""  # latest jump always keeps its label
    assert trend["stalls"] == [{"from": 8.0, "to": 14.0, "at": 0.80, "label": "平台期 6 次"}]
    assert trend["y_tail"] is None  # max direction does not emit upward y_tail

    # Automatic y_tail for min direction with extreme upward outlier (> 8x IQR)
    min_vals = [100.0, 1.2, 1.15, 1.10, 1.05, 1.02]
    min_nodes = [_node(f"e{i}", ("latency_ms", v, "min")) for i, v in enumerate(min_vals)]
    min_trend = build_trend(min_nodes)
    assert min_trend is not None
    assert min_trend["y_tail"] is not None
    cut, upper = min_trend["y_tail"]
    assert 1.2 < cut < upper == 100.0
    tp = trend_panel(min_trend, readings=min_vals)
    assert tp["data"]["y"]["tail"] == min_trend["y_tail"]
    assert tp["data"]["series"][0]["nodes"] == min_trend["nodes"]
    assert tp["data"]["attempt_nodes"] == min_trend["attempt_nodes"]
    svg, _legend = render_panel_svg(tp, width=820)
    assert "<svg" in svg

    # Budget thinning keeps nodes and attempt_nodes aligned
    many = [_node(f"a{i:04d}", ("score", i / 2000.0, "max")) for i in range(2000)]
    long_tr = build_trend(many)
    assert long_tr is not None
    long_data = trend_panel(long_tr, readings=[i / 2000.0 for i in range(2000)], budget=400)["data"]
    assert len(long_data["series"][0]["points"]) == len(long_data["series"][0]["nodes"])
    assert len(long_data["attempts"]) == len(long_data["attempt_nodes"])
    assert len(long_data["series"][0]["points"]) + len(long_data["attempts"]) <= 400


# ---------------------------------------------------------------------------
# 3. Table auto-enrichment & fallback nodes table
# ---------------------------------------------------------------------------


def test_enrich_table_panel_and_base_nodes_table() -> None:
    nodes = [
        _node("n1", ("score", 0.80, "max"), brief="初稿"),
        _node("n10", ("score", 0.92, "max"), brief="优化版本"),
    ]
    tbl = {
        "id": "t1",
        "type": "table",
        "title": "对比",
        "data": {
            "columns": ["编号", "说明", "得分"],
            "rows": [
                ["n1 · 基案", "说明A", 0.80],
                ["备注", "n10 方案", 0.92],
                ["unknown", "无匹配", 0.50],
            ],
        },
    }
    enriched = enrich_table_panel(tbl, nodes)
    assert enriched["data"]["row_nodes"] == ["n1", "n10", None]

    # Existing row_nodes preserved verbatim
    preset = {**tbl, "data": {**tbl["data"], "row_nodes": ["custom"]}}
    assert enrich_table_panel(preset, nodes)["data"]["row_nodes"] == ["custom"]

    # Zero matches leaves table untouched
    no_match = {**tbl, "data": {"columns": ["名称"], "rows": [["foo"], ["bar"]]}}
    assert "row_nodes" not in enrich_table_panel(no_match, nodes)["data"]

    fallback = base_nodes_table(nodes, baseline_record("基线", {"score": 0.75}))
    assert fallback is not None
    assert fallback["id"] == NODES_TABLE_PANEL_ID
    assert fallback["place"] == "tables"
    assert fallback["data"]["row_nodes"] == ["n10", "n1"]
    assert fallback["data"]["direction_col"] == 2
    assert fallback["data"]["direction"] == "max"
    valid, issues = PanelValidator().validate_panels([fallback])
    assert len(valid) == 1 and not issues


# ---------------------------------------------------------------------------
# 4. Graph wiring, place/order routing, payload overview_split & nodes
# ---------------------------------------------------------------------------


def test_graph_canvas_place_order_and_payload_integration(tmp_path: Path) -> None:
    graph_panel = {
        "id": "g-main",
        "type": "graph",
        "title": "组合图",
        "data": {
            "groups": [{"id": "g1", "label": "阶段", "kind": "phase", "layout": "flow"}],
            "nodes": [
                {
                    "id": "n1",
                    "group": "g1",
                    "kind": "candidate",
                    "name": "方案一",
                    "state": "done",
                    "metrics": [
                        {"id": "score", "value": 0.8, "direction": "max"},
                        {"id": "cost_ms", "value": 2.0, "direction": "min"},
                    ],
                },
                {
                    "id": "n2",
                    "group": "g1",
                    "kind": "candidate",
                    "name": "方案二",
                    "state": "done",
                    "metrics": [
                        {"id": "score", "value": 0.9, "direction": "max"},
                        {"id": "cost_ms", "value": 3.0, "direction": "min"},
                    ],
                },
            ],
            "edges": [{"from": "n1", "to": "n2", "kind": "parent"}],
            "best": "n2",
        },
    }
    valid, issues = PanelValidator().validate_panels([graph_panel])
    assert len(valid) == 1 and not issues
    svg, _ = render_panel_svg(graph_panel, width=820)
    assert "<svg" in svg and 'data-node-id="n2"' in svg

    # Test place & order overrides
    p_a = {"id": "a", "type": "markdown", "place": "charts", "order": 2, "title": "A", "data": {"text": "hi"}}
    p_b = {
        "id": "b",
        "type": "bars",
        "order": 1,
        "title": "B",
        "data": {"direction": "max", "rows": [{"label": "x", "value": 1}]},
    }
    p_img = {
        "id": "im",
        "type": "image",
        "title": "图",
        "data": {"src": {"task": "t1", "path": "plot.png"}},
    }
    placed = place_panels([graph_panel, p_a, p_b, p_img], 920, 452)
    assert [m["id"] for m in placed.chart_meta] == ["b", "a", "im"]
    assert placed.chart_meta[0]["place"] == "charts" and placed.chart_meta[0]["title"] == "B"
    assert placed.chart_meta[2]["place"] == "attachments"
    canvas, strip = canvas_of_run(placed, [], width=820, status="running", status_sentence="运行中")
    assert canvas["kind"] == "graph"
    assert len(canvas["groups"]) == 1
    assert len(strip) == 2

    # End-to-end payload check: overview_split + node apply_command & deliverables
    _gh, run_dir, _rid = _create_test_run(
        tmp_path,
        [graph_panel],
        tasks=[
            {
                "task_id": "t-agent-1",
                "name": "impl",
                "kind": "agent",
                "status": "done",
                "meta": {"cand": "n1"},
                "deliverables": ["out.py", "fig.png"],
                "head_commit": "abc123",
            }
        ],
    )
    tdir = run_dir / "tasks" / "t-agent-1"
    tdir.mkdir(parents=True, exist_ok=True)
    (tdir / "out.py").write_text("print(1)\n", encoding="utf-8")
    (tdir / "fig.png").write_bytes(_TINY_PNG)

    payload = build_run_payload(run_dir)
    assert payload["overview_split"] is not None
    assert payload["overview_split"]["progress_id"] == "base-trend"
    assert payload["overview_split"]["scatter_id"] == "base-tradeoff"
    n1 = next(n for n in payload["nodes"] if n["id"] == "n1")
    assert n1["lane"] == "g1"
    assert n1["apply_command"] == "grove apply r-adapt-1 t-agent-1 --in-place"
    assert any(d["path"] == "fig.png" and d["is_image"] for d in n1["deliverables"])
    assert any(d["path"] == "out.py" and d["is_code_change"] for d in n1["deliverables"])
    assert len(payload["table_panels"]) == 1  # fallback base-nodes-table


# ---------------------------------------------------------------------------
# 5. Server endpoints: /api/task-media, /api/node-panels, /api/task-preview
# ---------------------------------------------------------------------------


def test_server_media_node_panels_and_preview_endpoints(tmp_path: Path) -> None:
    grove_home, run_dir, run_id = _create_test_run(
        tmp_path,
        [],
        tasks=[
            {
                "task_id": "t1",
                "name": "eval",
                "kind": "script",
                "status": "done",
                "deliverables": ["chart.png", "v.svg", "data.csv", "big.png"],
            }
        ],
    )
    tdir = run_dir / "tasks" / "t1"
    tdir.mkdir(parents=True, exist_ok=True)
    (tdir / "chart.png").write_bytes(_TINY_PNG)
    (tdir / "v.svg").write_text('<svg xmlns="http://www.w3.org/2000/svg"></svg>', encoding="utf-8")
    (tdir / "data.csv").write_text("k,v\na,1\nb,2\n", encoding="utf-8")
    (tdir / "big.png").write_bytes(b"x" * (MAX_MEDIA_FILE_BYTES + 16))
    outside = tmp_path / "secret.png"
    outside.write_bytes(_TINY_PNG)
    (tdir / "link.png").symlink_to(outside)

    np_dir = run_dir / "views" / "nodes"
    np_dir.mkdir(parents=True, exist_ok=True)
    (np_dir / "n1.json").write_text(
        json.dumps({"panels": [{"id": "np1", "type": "markdown", "title": "笔记", "data": {"text": "ok"}}]}),
        encoding="utf-8",
    )

    srv = create_server(project_dir=tmp_path / "proj", grove_home=grove_home)
    thread = threading.Thread(target=srv.serve_forever, daemon=True)
    thread.start()
    try:
        # Valid PNG & SVG with strict CSP
        st, hdrs, body = _http_get(srv.port, f"/api/task-media?run_id={run_id}&task_id=t1&path=chart.png")
        assert st == 200 and hdrs["content-type"] == "image/png" and body == _TINY_PNG
        assert hdrs["content-security-policy"] == MEDIA_CSP_HEADER
        assert hdrs["x-content-type-options"] == "nosniff"

        st, hdrs, _ = _http_get(srv.port, f"/api/task-media?run_id={run_id}&task_id=t1&path=v.svg")
        assert st == 200 and hdrs["content-type"] == "image/svg+xml"
        assert hdrs["content-security-policy"] == MEDIA_CSP_HEADER

        # Path traversal -> 403
        st, _, _ = _http_get(
            srv.port,
            f"/api/task-media?run_id={run_id}&task_id=t1&path={urllib.parse.quote('../secret.png')}",
        )
        assert st == 403

        # Symlink -> 403
        st, _, _ = _http_get(srv.port, f"/api/task-media?run_id={run_id}&task_id=t1&path=link.png")
        assert st == 403

        # Oversize > 5MB -> 413
        st, _, _ = _http_get(srv.port, f"/api/task-media?run_id={run_id}&task_id=t1&path=big.png")
        assert st == 413

        # /api/node-panels with ETag 304
        st, hdrs, body = _http_get(srv.port, f"/api/node-panels?run_id={run_id}&node_id=n1")
        assert st == 200
        data = json.loads(body.decode("utf-8"))
        assert data["found"] is True and data["panels"][0]["id"] == "np1"
        st304, _, _ = _http_get(
            srv.port,
            f"/api/node-panels?run_id={run_id}&node_id=n1",
            headers={"If-None-Match": hdrs["etag"]},
        )
        assert st304 == 304

        # /api/task-preview CSV
        st, _, body = _http_get(srv.port, f"/api/task-preview?run_id={run_id}&task_id=t1&path=data.csv")
        assert st == 200
        prev = json.loads(body.decode("utf-8"))
        assert prev["columns"] == ["k", "v"] and prev["rows"] == [["a", "1"], ["b", "2"]]

        st, _, _ = _http_get(
            srv.port,
            f"/api/task-preview?run_id={run_id}&task_id=t1&path={urllib.parse.quote('../secret.csv')}",
        )
        assert st == 403
    finally:
        srv.shutdown()
        srv.server_close()


# ---------------------------------------------------------------------------
# 6. detail.py silent JSON & archive.py media_data / node_panels
# ---------------------------------------------------------------------------


def test_detail_silent_json_and_archive_bundle(tmp_path: Path) -> None:
    _gh, run_dir, run_id = _create_test_run(
        tmp_path,
        [],
        tasks=[
            {
                "task_id": "t-script",
                "name": "eval",
                "kind": "script",
                "status": "done",
                "output": {"score": 0.91, "meta": {"ok": True}},
            }
        ],
    )
    tdir = run_dir / "tasks" / "t-script"
    tdir.mkdir(parents=True, exist_ok=True)
    (tdir / "command.json").write_text(json.dumps({"argv": ["python3", "eval.py", "--fast"]}), encoding="utf-8")
    (tdir / "output.json").write_text(json.dumps({"score": 0.91, "meta": {"ok": True}}), encoding="utf-8")
    (tdir / "plot.png").write_bytes(_TINY_PNG)
    (tdir / "media.json").write_text(
        json.dumps({"items": [{"path": "plot.png", "label": "曲线", "caption": "摘要"}]}),
        encoding="utf-8",
    )

    np_dir = run_dir / "views" / "nodes"
    np_dir.mkdir(parents=True, exist_ok=True)
    (np_dir / "n0.json").write_text(
        json.dumps({"panels": [{"id": "np-0", "type": "markdown", "title": "T", "data": {"text": "</script>safe"}}]}),
        encoding="utf-8",
    )

    delivs = deliverables_of_task(tdir, [])
    assert any(d["path"] == "plot.png" and d["is_image"] and d["label"] == "曲线" for d in delivs)

    detail = build_task_detail(run_dir, tmp_path / "proj", run_id, "t-script")
    assert detail["is_silent_json"] is True
    assert detail["command_text"] == "python3 eval.py --fast"
    assert {"key": "score", "value": "0.91"} in detail["output_kv"]
    assert {"key": "meta.ok", "value": "true"} in detail["output_kv"]

    _run_payload, bundle = build_archive_bundle(run_dir)
    assert "t-script|plot.png" in bundle["media_data"]
    assert bundle["media_data"]["t-script|plot.png"]["data_uri"].startswith("data:image/png;base64,")
    assert "n0" in bundle["node_panels"]
    bundle["sentinel"] = "</script>safe"
    html = archive_html(bundle)
    assert "</script>safe" not in html
    assert "<\\/script>safe" in html


def test_preview_rejects_symlink_tasks_dir_and_graph_summary(tmp_path: Path) -> None:
    from grove.web.payload import build_run_summary
    from grove.web.views import TaskLookup

    # I-2: empty ref.meta does not crash TaskLookup.matching
    assert TaskLookup([{"task_id": "t1", "name": "a", "meta": {"x": 1}}]).matching({"meta": {}}) == []
    assert len(TaskLookup([{"task_id": "t1", "name": "a", "meta": {"x": 1}}]).matching({"name": "a", "meta": {}})) == 1

    # I-3: graph-only run produces progress_text and spark in build_run_summary
    graph_panel = {
        "id": "g-only",
        "type": "graph",
        "title": "图",
        "data": {
            "groups": [{"id": "g1", "label": "阶段", "kind": "phase", "layout": "flow"}],
            "nodes": [
                {
                    "id": "n1",
                    "group": "g1",
                    "kind": "candidate",
                    "name": "A",
                    "state": "done",
                    "metrics": [{"id": "score", "value": 0.7, "direction": "max"}],
                },
                {
                    "id": "n2",
                    "group": "g1",
                    "kind": "candidate",
                    "name": "B",
                    "state": "done",
                    "metrics": [{"id": "score", "value": 0.9, "direction": "max"}],
                },
            ],
            "edges": [{"from": "n1", "to": "n2", "kind": "parent"}],
        },
    }
    grove_home, run_dir, run_id = _create_test_run(tmp_path, [graph_panel], tasks=[])
    summary = build_run_summary(run_dir)
    assert summary["progress_text"] != "尚无进展"
    assert summary["spark"] and len(summary["spark"].get("points") or []) == 2

    # B-1: symlinked <run_dir>/tasks directory must return 403 on both media and preview endpoints
    outside_tasks = tmp_path / "outside_tasks"
    (outside_tasks / "t1").mkdir(parents=True, exist_ok=True)
    (outside_tasks / "t1" / "leak.json").write_text('{"leak": 1}', encoding="utf-8")
    (outside_tasks / "t1" / "leak.png").write_bytes(_TINY_PNG)
    (run_dir / "tasks").symlink_to(outside_tasks)

    srv = create_server(project_dir=tmp_path / "proj", grove_home=grove_home)
    thread = threading.Thread(target=srv.serve_forever, daemon=True)
    thread.start()
    try:
        st_m, _, _ = _http_get(srv.port, f"/api/task-media?run_id={run_id}&task_id=t1&path=leak.png")
        st_p, _, _ = _http_get(srv.port, f"/api/task-preview?run_id={run_id}&task_id=t1&path=leak.json")
        assert st_m == 403
        assert st_p == 403
    finally:
        srv.shutdown()
        srv.server_close()


def test_base_nodes_table_sort_zh_and_milestone_label_priority() -> None:
    from grove.web.adaptive import base_nodes_table
    from grove.web.trend import build_trend

    nodes = [
        {
            "id": "c01",
            "name": "BadInit",
            "brief": "组 L1 · val_loss=18.4",
            "state": "done",
            "metrics": [{"id": "val_loss", "label": "验证损失", "value": 18.4, "direction": "min"}],
        },
        {
            "id": "c02",
            "name": "MidStep",
            "brief": "组 L1 · val_loss=2.45",
            "state": "done",
            "metrics": [{"id": "val_loss", "label": "验证损失", "value": 2.45, "direction": "min"}],
        },
        {
            "id": "c03",
            "name": "BestOpt",
            "brief": "组 L1 · val_loss=0.94",
            "state": "done",
            "best": True,
            "metrics": [{"id": "val_loss", "label": "验证损失", "value": 0.94, "direction": "min"}],
        },
    ]
    tbl = base_nodes_table(nodes)
    assert tbl is not None
    assert tbl["data"]["row_nodes"] == ["c03", "c02", "c01"]
    assert tbl["data"]["rows"][0][-1] == "完成 ★"
    assert tbl["data"]["rows"][1][-1] == "完成"

    tr = build_trend(nodes)
    assert tr is not None
    milestones = tr.get("milestones") or []
    assert milestones
    assert milestones[0]["label"] in {"MidStep", "BestOpt"}


