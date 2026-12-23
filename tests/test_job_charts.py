"""WP5 of the 2026-12-23 node-page work order: what a job printed becomes its progress and its curves, with no
script changed for it (A5.5-A5.11).

The task page reads ``/api/task``: how far a running job is, and a chart for each unit its metrics are printed
in, with the run's baseline where it measures one of them. A whole log is read in steps, so that asking again
costs what the job printed since.
"""

from __future__ import annotations

import json
import re
import threading
import urllib.error
import urllib.request
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

import pytest

from grove.runtime._contracts import RunRow, TaskRow
from grove.runtime.progress import parse_progress
from grove.runtime.store import SQLiteStore
from grove.web import joblog
from grove.web.baseline import enrich_panels_with_baseline
from grove.web.detail import build_task_detail
from grove.web.jobcharts import MAX_CHARTS, chart_panels, metrics_charts
from grove.web.joblog import forget_job_outputs, read_job_output
from grove.web.server import create_server

BASELINE = {
    "label": "基线：未改动的代码",
    "metrics": {"accuracy": {"value": 0.9914, "unit": None}, "latency_ms": {"value": 1.351, "unit": "ms"}},
    "task_id": "t-0001",
    "at": 1.0,
}

CONFIG = {"method": "nas_agent", "inputs": {"goal": "目标：时延减半，准确率不降。"}}

# What a training script prints on its own: two curves with no unit, one in microseconds, one value in percent
TRAINING = (
    "Epoch 1/2\n"
    "step 10/500 loss: 0.3123 - val_acc: 0.9801\n"
    "step 20/500 loss: 0.2901 - val_acc: 0.9833\n"
    "latency_us=675.2\n"
    "latency_us=671.0\n"
    "epoch 1/2 test acc=98.72%\n"
)


def _write(log: Path, text: bytes) -> None:
    log.parent.mkdir(parents=True, exist_ok=True)
    log.write_bytes(text)


def _append(log: Path, text: bytes) -> None:
    with log.open("ab") as handle:
        handle.write(text)


def _run(
    tmp_path: Path,
    log: bytes | None,
    *,
    status: str = "running",
    kind: str = "script",
    watch: list[str] | None = None,
    baseline: bool = True,
) -> tuple[Path, Path, Path]:
    """``(grove home, project dir, run dir)`` of a run that measures accuracy and latency and has one job,
    which printed ``log`` as a job writes it."""
    home, project = tmp_path / "grove_home", tmp_path / "proj"
    run_dir = project / ".grove" / "runs" / "r-1"
    (home / "projects").mkdir(parents=True)
    (home / "projects" / "proj.json").write_text(
        json.dumps({"project_name": "proj", "project_dir": str(project), "updated_at": 1.0, "latest_run_id": "r-1"}),
        encoding="utf-8",
    )
    log_file = run_dir / "tasks" / "t-0001" / "job.log"
    if log is not None:
        _write(log_file, log)
    with SQLiteStore(run_dir / "grove.db") as store:
        store.insert_run(
            RunRow(
                run_id="r-1",
                method_name="nas_agent",
                method_dir="methods/nas_agent",
                project_dir=str(project),
                status="running",
                seed=0,
                config_json=json.dumps(CONFIG),
                created_at=1.0,
            )
        )
        store.insert_task(
            TaskRow(
                task_id="t-0001",
                run_id="r-1",
                name="train",
                title="训练方案 1",
                kind=kind,
                status=status,
                log_path=str(log_file) if log is not None else None,
                watch_json=json.dumps({"metrics_regex": watch}) if watch is not None else None,
                created_at=10.0,
                started_at=11.0,
            )
        )
    if baseline:
        (run_dir / "baseline.json").write_text(json.dumps(BASELINE), encoding="utf-8")
    return home, project, run_dir


@contextmanager
def _serving(home: Path, project: Path) -> Iterator[str]:
    srv = create_server(project_dir=project, host="127.0.0.1", port=0, grove_home=home)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        yield f"http://127.0.0.1:{srv.port}"
    finally:
        srv.shutdown()
        srv.server_close()


def _ask(url: str, etag: str | None = None) -> tuple[int, dict[str, Any]]:
    """``(status, body)`` of a request; a 304 has no body."""
    headers = {"If-None-Match": etag} if etag else {}
    try:
        with urllib.request.urlopen(urllib.request.Request(url, headers=headers), timeout=5.0) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        return exc.code, {}


def _etag_of(url: str) -> str:
    with urllib.request.urlopen(url, timeout=5.0) as resp:
        return str(resp.headers["ETag"])


def _points(svg_html: str) -> dict[str, int]:
    """How many points each curve of a chart drew: its path's steps, and the one it starts at."""
    drawn = re.findall(r'<g data-layer="(series-\d+)">\s*<path d="([^"]+)"', svg_html)
    return {layer: path.count("H") + 1 for layer, path in drawn}


@pytest.fixture(autouse=True)
def _fresh_readings() -> Iterator[None]:
    forget_job_outputs()
    yield
    forget_job_outputs()


# ---- What the task page reads


def test_the_task_page_says_how_far_a_running_job_is_and_draws_what_it_printed(tmp_path: Path) -> None:
    home, project, _ = _run(tmp_path, TRAINING.encode())
    with _serving(home, project) as base:
        status, detail = _ask(f"{base}/api/task?run_id=r-1&task_id=t-0001&w=700")
    assert status == 200
    assert detail["progress"] == {"done": 0, "total": 2, "percent": 0, "label": "epoch 1/2"}
    assert detail["activity"]["text"] == "训练方案 1 · epoch 1/2 test acc=98.72%" and detail["result"] == []
    # One chart for the curves with no unit, one for those in microseconds; a value printed once is no curve
    charts = detail["metrics_charts"]
    assert [(chart["title"], chart["unit"], chart["series"]) for chart in charts] == [
        ("loss、val acc", None, ["loss", "val acc"]),
        ("latency（us）", "us", ["latency"]),
    ]
    for chart in charts:
        assert chart["svg_html"].startswith("<svg") and chart["size"][0] == 700
        assert all(name in chart["legend_html"] for name in chart["series"])


def test_charts_are_one_per_unit_and_at_most_three() -> None:
    text = "loss=0.5\nloss=0.4\nacc=90%\nacc=91%\nlatency_us=10\nlatency_us=9\nrmse=3s\nrmse=4s\n"
    charts = metrics_charts(parse_progress(text)["series"])
    assert len(charts) == MAX_CHARTS == 3
    assert [(chart["unit"], chart["series"]) for chart in charts] == [
        (None, ["loss"]),
        ("pct", ["acc"]),
        ("us", ["latency"]),
    ]


def test_a_curve_of_a_metric_the_run_measures_carries_the_baseline(tmp_path: Path) -> None:
    # The baseline is written in milliseconds and as ``accuracy``; the curves in microseconds and as ``val_acc``
    log = b"val_acc: 0.9801\nval_acc: 0.9855\nlatency_us=675.2\nlatency_us=671.0\n"
    _, project, run_dir = _run(tmp_path, log)
    charts = build_task_detail(run_dir, project, "r-1", "t-0001")["metrics_charts"]
    assert [chart["title"] for chart in charts] == ["val acc", "latency（us）"]
    for chart in charts:
        assert re.search(r'<g data-layer="ref-\d+" data-role="baseline">', chart["svg_html"])
        assert "基线：未改动的代码" in chart["legend_html"]
    # The baseline is converted into the unit of each chart: 1.351 ms is 1351 us
    panels = chart_panels(parse_progress(log.decode())["series"], BASELINE)
    drawn = enrich_panels_with_baseline(panels, BASELINE)
    assert [[ref["value"] for ref in panel["data"]["refs"]] for panel in drawn] == [[0.9914], [1351.0]]
    # A run without a baseline draws none
    _, project, run_dir = _run(tmp_path / "b", b"val_acc: 0.9801\nval_acc: 0.9855\n", baseline=False)
    (chart,) = build_task_detail(run_dir, project, "r-1", "t-0001")["metrics_charts"]
    assert 'data-role="baseline"' not in chart["svg_html"]


def test_a_job_that_printed_no_curve_has_no_chart_and_no_error(tmp_path: Path) -> None:
    _, project, run_dir = _run(tmp_path, b"Starting...\nLoaded data\n")
    detail = build_task_detail(run_dir, project, "r-1", "t-0001")
    assert detail["progress"] is None and detail["metrics_charts"] == [] and detail["result"] == []
    # A job that left no log, and a task that has no job
    (run_dir / "tasks" / "t-0001" / "job.log").unlink()
    assert build_task_detail(run_dir, project, "r-1", "t-0001")["metrics_charts"] == []
    _, project, run_dir = _run(tmp_path / "b", None, kind="agent")
    detail = build_task_detail(run_dir, project, "r-1", "t-0001")
    assert detail["metrics_charts"] == [] and detail["progress"] is None and detail["activity"] is None


def test_the_patterns_a_task_declared_are_the_ones_its_charts_are_read_with(tmp_path: Path) -> None:
    log = b"iter 10 | train_loss 0.5 | tok/s 1200\niter 20 | train_loss 0.4 | tok/s 1350\nloss=9.9\nloss=9.8\n"
    watch = [r"iter (?P<step>\d+) \| train_loss (?P<value>[\d.]+)", r"tok/s (?P<value>\d+)"]
    _, project, run_dir = _run(tmp_path, log, watch=watch)
    (chart,) = build_task_detail(run_dir, project, "r-1", "t-0001")["metrics_charts"]
    assert chart["series"] == ["指标 1", "指标 2", "loss"] and chart["title"] == "指标 1、指标 2、loss"
    assert "步" in chart["svg_html"]
    # One pattern, written as the string a method writes in its task
    _, project, run_dir = _run(tmp_path / "b", log, watch=r"tok/s (?P<value>\d+)")
    (chart,) = build_task_detail(run_dir, project, "r-1", "t-0001")["metrics_charts"]
    assert chart["series"] == ["指标 1", "loss"]


def test_the_task_page_is_sent_again_when_its_job_prints(tmp_path: Path) -> None:
    home, project, run_dir = _run(tmp_path, TRAINING.encode())
    with _serving(home, project) as base:
        url = f"{base}/api/task?run_id=r-1&task_id=t-0001"
        etag = _etag_of(url)
        assert _ask(url, etag)[0] == 304
        _append(run_dir / "tasks" / "t-0001" / "job.log", b"step 500/500 loss: 0.2100 - val_acc: 0.9902\nEpoch 2/2\n")
        status, again = _ask(url, etag)
        assert _ask(url, _etag_of(url))[0] == 304
    assert status == 200 and again["progress"] == {"done": 1, "total": 2, "percent": 50, "label": "epoch 2/2"}
    assert again["metrics_charts"][0]["series"] == ["loss", "val acc"]


# ---- How a whole log is read


def test_curves_are_read_in_steps_and_match_the_whole_log(tmp_path: Path) -> None:
    log = tmp_path / "job.log"
    lines = [
        f"step {number}/50 loss: {1 - number / 60:.4f} - val_acc: {0.9 + number / 600:.4f}" for number in range(1, 51)
    ]
    readings = []
    for count in (10, 20, 30, 40, 50):
        _write(log, ("\n".join(lines[:count]) + "\n").encode())
        readings.append(read_job_output(log, whole=True))
    at_once = parse_progress("\n".join(lines) + "\n")["series"]
    read_in_steps = readings[-1].series
    assert {name: entry["points"] for name, entry in read_in_steps.items()} == {
        name: entry["points"] for name, entry in at_once.items()
    }
    assert {name: entry["count"] for name, entry in read_in_steps.items()} == {"loss": 50, "val acc": 50}
    # Each reading said what the log said then; the curves kept their own unit and numbering
    assert [reading.progress["label"] for reading in readings] == [f"step {count}/50" for count in (10, 20, 30, 40, 50)]
    assert read_in_steps["loss"]["x"] == "index" and read_in_steps["loss"]["points"][-1][0] == 50.0


def test_a_curve_that_changes_unit_is_read_in_the_unit_it_started_in(tmp_path: Path) -> None:
    log = tmp_path / "job.log"
    _write(log, b"latency_us=1000\n")
    _append(log, b"latency_ms=1.5\n")
    _append(log, b"latency_us=2000\n")
    entry = read_job_output(log, whole=True).series["latency"]
    assert entry["unit"] == "us" and entry["points"] == [[1.0, 1000.0], [2.0, 1500.0], [3.0, 2000.0]]


def test_a_log_that_was_replaced_is_read_from_its_start(tmp_path: Path) -> None:
    log = tmp_path / "job.log"
    _write(log, b"loss=0.9\nloss=0.8\n")
    assert read_job_output(log, whole=True).series["loss"]["count"] == 2
    # The job started over and the log was cut
    _write(log, b"loss=0.5\n")
    assert read_job_output(log, whole=True).series["loss"] == {
        "unit": None,
        "points": [[1.0, 0.5]],
        "x": "index",
        "count": 1,
    }
    # Another file with the same name, longer than what was read of the one before
    log.unlink()
    _write(log, b"loss=0.7\nloss=0.6\nloss=0.5\n")
    fresh = read_job_output(log, whole=True).series["loss"]
    assert fresh["count"] == 3 and fresh["points"] == [[1.0, 0.7], [2.0, 0.6], [3.0, 0.5]]
    # Cut and written over between two readings, longer than it was: its size says nothing, so what stood right
    # before the point it was read up to is what tells (found by the WP5 acceptance, round 1)
    _write(log, b"loss=0.5\nloss=0.4\nloss=0.3\nloss=0.2\n")
    over = read_job_output(log, whole=True).series["loss"]
    assert over["count"] == 4 and over["points"] == [[1.0, 0.5], [2.0, 0.4], [3.0, 0.3], [4.0, 0.2]]
    assert read_job_output(log, whole=True).series["loss"]["count"] == 4


def test_a_half_written_line_is_neither_read_twice_nor_lost(tmp_path: Path) -> None:
    log = tmp_path / "job.log"
    _write(log, b"step 10/100 loss=0.5\n")
    _append(log, b"step 20/100 loss=0.4")
    # The job has not ended the line: what it says so far is shown, and nothing is made of it yet
    half = read_job_output(log, whole=True)
    assert half.tail == "step 20/100 loss=0.4" and half.progress["label"] == "step 10/100"
    assert half.series["loss"]["points"] == [[1.0, 0.5]] and read_job_output(log).progress["label"] == "step 10/100"
    _append(log, b"5\n")
    whole = read_job_output(log, whole=True)
    assert whole.series["loss"]["points"] == [[1.0, 0.5], [2.0, 0.45]] and whole.progress["label"] == "step 20/100"
    # A job that is over prints no more: its last line counts as it is
    over = tmp_path / "over.log"
    _write(over, b"loss=0.5\nloss=0.4")
    assert read_job_output(over, whole=True, final=True).series["loss"]["count"] == 2


def test_a_long_log_costs_little_to_read_again(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    line = b"Epoch 02/05 step 450/1000 loss: 0.3123 - val_acc: 0.9801 - latency_us=675.2\n"
    log = tmp_path / "job.log"
    _write(log, line * 4000)
    reads: list[int] = []
    read_from = joblog._read_from

    def counted(path: Path, start: int, size: int, *, aligned: bool = False) -> tuple[bytes, int]:
        raw, where = read_from(path, start, size, aligned=aligned)
        reads.append(len(raw))
        return raw, where

    monkeypatch.setattr(joblog, "_read_from", counted)
    first = read_job_output(log, whole=True)
    _append(log, b"loss: 0.1\n")
    second = read_job_output(log, whole=True)
    assert reads == [len(line) * 4000, len(b"loss: 0.1\n")]
    assert second.series["loss"]["count"] == first.series["loss"]["count"] + 1
    # No more of a log is read at once than WHOLE_BYTES: the rest is left out, read from its first whole line
    monkeypatch.setattr(joblog, "WHOLE_BYTES", len(line) * 10)
    long_log = tmp_path / "long.log"
    _write(long_log, line * 100)
    reads.clear()
    from_end = read_job_output(long_log, whole=True)
    assert reads == [len(line) * 9] and from_end.series["loss"]["count"] == 9


def test_a_chart_carries_no_more_points_than_it_has_pixels() -> None:
    text = "".join(f"loss={1 - number / 5000:.4f} val_acc={0.9 + number / 9000:.4f}\n" for number in range(1, 3001))
    series = parse_progress(text)["series"]
    for width in (600, 1000):
        (chart,) = metrics_charts(series, width=width)
        # Each curve keeps the latest 2000 points; the chart draws no more than it is wide, the last point kept
        assert sum(_points(chart["svg_html"]).values()) <= width + len(chart["series"])
        assert set(_points(chart["svg_html"])) == {"series-0", "series-1"}
    assert len(series["loss"]["points"]) == 2000
