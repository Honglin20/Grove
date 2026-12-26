"""Tests for typed deliverables, safe task media resolution, structured previews, and node-scoped panels."""

from __future__ import annotations

import json
import random
from pathlib import Path
from typing import Any

import pytest

from grove._api_checks import validate_deliverable_entry
from grove.api import ContextProtocol, RunPaths, Task, TaskKind
from grove.plot import PanelValidator
from grove.runtime._contracts import PanelValidationIssue, RunRow, TaskRow
from grove.runtime._engine_apply import _collect_deliverable_pairs
from grove.runtime._engine_context import (
    _DeliveryContext,
    _StoreCommitQuery,
    _StoreTaskQuery,
    validate_node_id,
)
from grove.runtime._engine_deliver import DeliverScope, _EventFlush, _flush_side_effects
from grove.runtime._schedule_done import GroveDoneValidationError, _verify_deliverables_present
from grove.runtime.dataset import _extract_fallback_task_code
from grove.runtime.orders import render_work_order_markdown
from grove.runtime.store import SQLiteStore
from grove.spec import RunStatus, TaskStatus
from grove.web.media import (
    MEDIA_CSP_HEADER,
    MediaForbiddenError,
    MediaTooLargeError,
    collect_archive_media,
    infer_deliverable_kind,
    list_task_media_manifest,
    merge_task_deliverables,
    read_structured_preview,
    resolve_run_media_bytes,
)
from grove.web.node_panels import load_all_node_panels, load_node_panels, safe_node_panel_file

# ---------------------------------------------------------------------------
# 1. Typed Task.deliverables validation & runtime compatibility
# ---------------------------------------------------------------------------


def test_validate_deliverable_entry_plain_and_typed() -> None:
    assert validate_deliverable_entry("metrics.json") == "metrics.json"
    assert validate_deliverable_entry("charts/curve.png") == "charts/curve.png"

    typed = validate_deliverable_entry(
        {
            "path": "charts/curve.png",
            "kind": "image",
            "label": "Loss Curve",
            "caption": "Validation curve over iterations",
        }
    )
    assert dict(typed) == {
        "path": "charts/curve.png",
        "kind": "image",
        "label": "Loss Curve",
        "caption": "Validation curve over iterations",
    }

    minimal = validate_deliverable_entry({"path": "table.csv"})
    assert dict(minimal) == {"path": "table.csv"}


@pytest.mark.parametrize(
    ("raw", "exc_type"),
    [
        ({"kind": "image"}, ValueError),
        ({"path": "../escape.png"}, ValueError),
        ({"path": "/abs/file.png"}, ValueError),
        ({"path": "report_final.md"}, ValueError),
        ({"path": "SUMMARY.txt"}, ValueError),
        ({"path": "out.png", "kind": "video"}, ValueError),
        ({"path": "out.png", "extra": "nope"}, ValueError),
        ({"path": "out.png", "label": 123}, TypeError),
        ({"path": "out.png", "caption": ["x"]}, TypeError),
        ({"path": "out.png", "kind": 42}, TypeError),
        (123, TypeError),
    ],
)
def test_validate_deliverable_entry_rejections(raw: Any, exc_type: type[Exception]) -> None:
    with pytest.raises(exc_type):
        validate_deliverable_entry(raw)


def test_task_deliverables_mixed_and_to_dict_json_roundtrip() -> None:
    task = Task(
        kind=TaskKind.AGENT,
        name="plot_step",
        role="analyst",
        brief="Produce metrics and chart",
        deliverables=(
            "metrics.json",
            {"path": "plots/curve.png", "kind": "image", "label": "Curve", "caption": "Main trend"},
        ),
    )
    payload = task.to_dict()
    assert isinstance(payload["deliverables"][0], str)
    assert payload["deliverables"][0] == "metrics.json"
    assert isinstance(payload["deliverables"][1], dict)
    assert payload["deliverables"][1] == {
        "path": "plots/curve.png",
        "kind": "image",
        "label": "Curve",
        "caption": "Main trend",
    }
    encoded = json.dumps(payload)
    decoded = json.loads(encoded)
    assert decoded["deliverables"] == payload["deliverables"]


def test_orders_schedule_done_apply_and_dataset_accept_typed_deliverables(tmp_path: Path) -> None:
    project_dir = tmp_path / "proj"
    run_dir = project_dir / ".grove" / "runs" / "r1"
    work_dir = run_dir / "work"
    task_dir = run_dir / "tasks" / "t-0001"
    (task_dir / "plots").mkdir(parents=True)
    work_dir.mkdir(parents=True)

    run = RunRow(
        run_id="r1",
        method_name="demo",
        method_dir=str(tmp_path / "m"),
        project_dir=str(project_dir),
        status=RunStatus.RUNNING,
        seed=7,
    )
    delivs = [
        "metrics.json",
        {"path": "plots/trend.png", "kind": "image", "label": "Trend", "caption": "Step trend"},
    ]
    task_row = TaskRow(
        task_id="t-0001",
        run_id="r1",
        name="step_a",
        kind=TaskKind.AGENT,
        status=TaskStatus.RUNNING,
        role="worker",
        brief="Create outputs",
        deliverables_json=json.dumps(delivs),
    )

    order_md = render_work_order_markdown(
        run=run,
        task=task_row,
        dispatch=1,
        project_dir=project_dir,
        run_dir=run_dir,
        work_dir=work_dir,
        task_dir=task_dir,
        inputs={},
        env={},
    )
    assert "- metrics.json" in order_md
    assert "plots/trend.png" in order_md
    assert "Trend" in order_md
    assert "Step trend" in order_md

    with pytest.raises(GroveDoneValidationError) as exc_info:
        _verify_deliverables_present(task_row, task_dir)
    assert exc_info.value.code == "deliverable_missing"

    (task_dir / "metrics.json").write_text('{"score": 1.0}', encoding="utf-8")
    (task_dir / "plots" / "trend.png").write_bytes(b"\x89PNG\r\n\x1a\n1234")
    _verify_deliverables_present(task_row, task_dir)

    pairs = _collect_deliverable_pairs(project_dir, task_dir, task_row)
    assert [p[0] for p in pairs] == ["metrics.json", "plots/trend.png"]

    staged = _extract_fallback_task_code(run_dir, "t-0001", delivs)
    assert set(staged.files.keys()) == {"metrics.json", "plots/trend.png"}


# ---------------------------------------------------------------------------
# 2. Task media manifest, merging, security, CSP, archive budgets, previews
# ---------------------------------------------------------------------------


def test_infer_deliverable_kind() -> None:
    assert infer_deliverable_kind("a.png") == "image"
    assert infer_deliverable_kind("a.JPG") == "image"
    assert infer_deliverable_kind("a.svg") == "image"
    assert infer_deliverable_kind("a.csv") == "table"
    assert infer_deliverable_kind("a.tsv") == "table"
    assert infer_deliverable_kind("a.jsonl") == "table"
    assert infer_deliverable_kind("a.json") == "json"
    assert infer_deliverable_kind("notes.md") == "markdown"
    assert infer_deliverable_kind("main.py") == "code"
    assert infer_deliverable_kind("readme.txt") == "doc"
    assert infer_deliverable_kind("blob.bin", explicit_kind="data") == "data"
    assert infer_deliverable_kind("blob.bin", explicit_kind="unknown") == "doc"


def test_media_manifest_and_merge_deliverables(tmp_path: Path) -> None:
    task_dir = tmp_path / "t-0001"
    (task_dir / "figs").mkdir(parents=True)
    (task_dir / "figs" / "a.png").write_bytes(b"\x89PNGfake")
    (task_dir / "figs" / "b.svg").write_text("<svg></svg>", encoding="utf-8")
    (task_dir / "extra.csv").write_text("x,y\n1,2\n", encoding="utf-8")
    (task_dir / "order.md").write_text("# internal", encoding="utf-8")
    outside = tmp_path / "secret.png"
    outside.write_bytes(b"secret")
    (task_dir / "evil_link.png").symlink_to(outside)

    manifest = {
        "items": [
            {"path": "figs/a.png", "label": "Fig A", "caption": "Manifest caption"},
            {"path": "figs/b.svg", "kind": "image", "label": "Fig B"},
            {"path": "../secret.png", "label": "Bad"},
            {"path": "https://example.com/x.png", "label": "URL"},
            {"path": "evil_link.png", "label": "Symlink"},
        ]
    }
    (task_dir / "media.json").write_text(json.dumps(manifest), encoding="utf-8")

    parsed = list_task_media_manifest(task_dir)
    assert [item["path"] for item in parsed] == ["figs/a.png", "figs/b.svg"]

    merged = merge_task_deliverables(task_dir, ["figs/a.png", {"path": "missing.json", "kind": "json"}])
    by_path = {item["path"]: item for item in merged}
    assert "media.json" not in by_path
    assert "order.md" not in by_path
    assert "evil_link.png" not in by_path
    assert by_path["figs/a.png"]["source"] == "declared"
    assert by_path["figs/a.png"]["label"] == "Fig A"
    assert by_path["figs/a.png"]["is_image"] is True
    assert by_path["figs/a.png"]["exists"] is True
    assert by_path["missing.json"]["exists"] is False
    assert by_path["figs/b.svg"]["source"] == "manifest"
    assert by_path["extra.csv"]["source"] == "discovered"
    assert by_path["extra.csv"]["kind"] == "table"


def test_resolve_run_media_bytes_security_csp_and_size(tmp_path: Path) -> None:
    run_dir = tmp_path / "run"
    task_dir = run_dir / "tasks" / "t-0001"
    (task_dir / "figs").mkdir(parents=True)
    svg_bytes = b"<svg xmlns='http://www.w3.org/2000/svg'></svg>"
    (task_dir / "figs" / "chart.svg").write_bytes(svg_bytes)
    (task_dir / "big.png").write_bytes(b"x" * (5 * 1024 * 1024 + 1))
    (task_dir / "notes.txt").write_text("not an image", encoding="utf-8")

    outside = tmp_path / "outside.png"
    outside.write_bytes(b"\x89PNGsecret")
    (task_dir / "link.png").symlink_to(outside)

    outside_dir = tmp_path / "outside_dir"
    outside_dir.mkdir()
    (outside_dir / "escape.png").write_bytes(b"\x89PNGsecret")
    (task_dir / "dir_link").symlink_to(outside_dir)

    data, mime, headers = resolve_run_media_bytes(run_dir, "t-0001", "figs/chart.svg")
    assert data == svg_bytes
    assert mime == "image/svg+xml"
    assert headers["Content-Security-Policy"] == MEDIA_CSP_HEADER
    assert headers["X-Content-Type-Options"] == "nosniff"

    with pytest.raises(FileNotFoundError):
        resolve_run_media_bytes(run_dir, "t-0001", "figs/missing.png")

    with pytest.raises(MediaTooLargeError):
        resolve_run_media_bytes(run_dir, "t-0001", "big.png")

    for bad_path in (
        "",
        "../outside.png",
        "figs/../../outside.png",
        "/etc/passwd.png",
        "figs\\chart.svg",
        "https://example.com/a.png",
        "data:image/png;base64,AAAA",
        "notes.txt",
        "link.png",
        "dir_link/escape.png",
    ):
        with pytest.raises(MediaForbiddenError):
            resolve_run_media_bytes(run_dir, "t-0001", bad_path)

    for bad_tid in ("", "..", "../x", "t/1", "t\\1", "http:x"):
        with pytest.raises(MediaForbiddenError):
            resolve_run_media_bytes(run_dir, bad_tid, "figs/chart.svg")


def test_collect_archive_media_budget_degradation(tmp_path: Path) -> None:
    run_dir = tmp_path / "run"
    task_dir = run_dir / "tasks" / "t-0001"
    task_dir.mkdir(parents=True)
    (task_dir / "a.png").write_bytes(b"a" * 100)
    (task_dir / "b.png").write_bytes(b"b" * 150)

    tasks = [{"task_id": "t-0001", "deliverables": ["a.png", "b.png"]}]
    bundled = collect_archive_media(run_dir, tasks, max_file_bytes=200, max_total_bytes=200)
    assert bundled["t-0001|a.png"]["size_bytes"] == 100
    assert bundled["t-0001|a.png"]["data_uri"].startswith("data:image/png;base64,")
    assert bundled["t-0001|b.png"] == {"omitted": "budget_exceeded", "size_bytes": 150}


def test_read_structured_preview_csv_tsv_jsonl_json(tmp_path: Path) -> None:
    task_dir = tmp_path / "t-0001"
    task_dir.mkdir()

    csv_lines = ["step,val", *[f"{i},{i * 2}" for i in range(205)]]
    (task_dir / "m.csv").write_text("\n".join(csv_lines), encoding="utf-8")
    csv_prev = read_structured_preview(task_dir, "m.csv", max_rows=200)
    assert csv_prev["kind"] == "table"
    assert csv_prev["columns"] == ["step", "val"]
    assert len(csv_prev["rows"]) == 200
    assert csv_prev["total_rows"] == 205
    assert csv_prev["truncated"] is True

    (task_dir / "m.tsv").write_text("k\tv\nx\t1\n", encoding="utf-8")
    tsv_prev = read_structured_preview(task_dir, "m.tsv")
    assert tsv_prev["columns"] == ["k", "v"]
    assert tsv_prev["rows"] == [["x", "1"]]

    (task_dir / "log.jsonl").write_text(
        '{"a": 1}\n{"a": 2, "b": "hi"}\n{"a": 3, "b": "ok"}\n',
        encoding="utf-8",
    )
    jl_prev = read_structured_preview(task_dir, "log.jsonl", max_rows=2)
    assert jl_prev["kind"] == "table"
    assert jl_prev["columns"] == ["a", "b"]
    assert jl_prev["rows"] == [[1, None], [2, "hi"]]
    assert jl_prev["total_rows"] == 3
    assert jl_prev["truncated"] is True

    (task_dir / "data.json").write_text('{"ok": true, "n": 3}', encoding="utf-8")
    j_prev = read_structured_preview(task_dir, "data.json")
    assert j_prev == {"kind": "json", "path": "data.json", "content": {"ok": True, "n": 3}}

    with pytest.raises(MediaForbiddenError):
        read_structured_preview(task_dir, "../outside.json")


# ---------------------------------------------------------------------------
# 3. Node-scoped panels: ctx.publish_node, atomic flush, load_node_panels
# ---------------------------------------------------------------------------


class _FakeEngine:
    def __init__(self, project_dir: Path) -> None:
        self.project_dir = project_dir
        self.supervisor: Any = None
        self.exporter: Any = None


def test_validate_node_id_and_safe_path(tmp_path: Path) -> None:
    assert validate_node_id("node-1.a_b") == "node-1.a_b"
    assert safe_node_panel_file(tmp_path, "node-1.a_b") == tmp_path / "views" / "nodes" / "node-1.a_b.json"

    for bad_id in ("", "..", "a/../b", "a/b", "a\\b", ".hidden", "node\x00id", "has space"):
        with pytest.raises(ValueError):
            validate_node_id(bad_id)
        assert safe_node_panel_file(tmp_path, bad_id) is None

    views_nodes = tmp_path / "views" / "nodes"
    views_nodes.mkdir(parents=True)
    outside = tmp_path / "outside.json"
    outside.write_text("{}", encoding="utf-8")
    (views_nodes / "sym.json").symlink_to(outside)
    assert safe_node_panel_file(tmp_path, "sym") is None


def test_ctx_publish_node_flush_and_load_node_panels(tmp_path: Path) -> None:
    run_dir = tmp_path / "run"
    run_dir.mkdir(parents=True)
    db_path = run_dir / "grove.db"
    store = SQLiteStore(db_path)
    try:
        ctx = _DeliveryContext(
            wall_seconds=1.0,
            state={},
            inputs={},
            env={},
            paths=RunPaths(
                run_dir=run_dir,
                work_dir=run_dir / "work",
                method_dir=tmp_path / "method",
                project_dir=tmp_path,
            ),
            tasks=_StoreTaskQuery(store, "r1", run_dir),
            commits=_StoreCommitQuery(store, "r1"),
            rng=random.Random(0),
            panel_validator=PanelValidator(),
        )
        assert isinstance(ctx, ContextProtocol)

        issues = ctx.publish_node(
            "n1",
            [
                {
                    "id": "p_stats",
                    "type": "stats",
                    "title": "Summary",
                    "data": {"items": [{"id": "s1", "caption": "Latency", "value": 12.5, "unit": "ms"}]},
                },
                {
                    "id": "p_bad",
                    "type": "stats",
                    "span": 9,
                    "data": {"items": []},
                },
            ],
        )
        assert len(issues) == 1
        assert isinstance(issues[0], PanelValidationIssue)
        assert any("[node_panel_dropped]" in ln for ln in ctx._logs)

        with pytest.raises(ValueError):
            ctx.publish_node("../escape", [])

        flush = _EventFlush(
            seq=1,
            now=123.0,
            export_on_commit=False,
            reset_stall=False,
            pending_views=None,
            pending_logs=list(ctx._logs),
            jobs_to_terminate=[],
            pending_node_panels=tuple(ctx._pending_node_panels.items()),
        )
        scope = DeliverScope(
            engine=_FakeEngine(tmp_path),
            store=store,
            resource_pool=None,  # type: ignore[arg-type]
            run_id="r1",
            rdir=run_dir,
            loaded=None,  # type: ignore[arg-type]
            cfg={},
        )
        _flush_side_effects(scope, flush)

        persisted = run_dir / "views" / "nodes" / "n1.json"
        assert persisted.is_file()
        raw = json.loads(persisted.read_text(encoding="utf-8"))
        assert raw["node_id"] == "n1"
        assert raw["updated_at"] == 123.0
        assert len(raw["panels"]) == 1
        assert len(raw["issues"]) == 1

        loaded = load_node_panels(run_dir, "n1")
        assert loaded["found"] is True
        assert loaded["node_id"] == "n1"
        assert len(loaded["panels"]) == 1
        assert loaded["panels"][0]["id"] == "p_stats"
        assert loaded["panels"][0]["type"] == "stats"
        assert "<" in loaded["panels"][0]["html"]

        all_loaded = load_all_node_panels(run_dir)
        assert list(all_loaded.keys()) == ["n1"]

        missing = load_node_panels(run_dir, "does-not-exist")
        assert missing == {"node_id": "does-not-exist", "found": False, "panels": [], "issues": []}

        unsafe = load_node_panels(run_dir, "../escape")
        assert unsafe["found"] is False
    finally:
        store.close()
