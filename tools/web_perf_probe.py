"""How long the run page's data takes for a big run, cold and hot, and how big it is on the wire.

A work order of 2026-12-23 (``docs/status/2026-12-23-node-page-work-order.md``, WP7) asked that opening a
node's page should not wait on a run's size. This tool builds a run of the size named on the command line under
a Grove home of its own (never the person's), serves it with the read-only server on a port of its own, and asks
for ``/api/run``:

* cold — the first answer of a server that has just started: everything is read and every drawing is made;
* hot — the answer after only the database changed (the run moved on): what is drawn from the panels, the
  baseline and the plans is kept from the answer before; the median and the p95 of ``--samples`` answers;
* size — the bytes of the answer as the page receives them (gzipped) and before.

The tool says whether each number is within the work order's line (A7.2, A7.6) and, with ``--json``, writes
them to a file. Nothing is written outside ``--work`` (a temporary directory unless given).

usage: python tools/web_perf_probe.py [--nodes 240] [--tasks 600] [--jobs 8] [--samples 20] [--work DIR]
                                       [--json FILE]
"""

from __future__ import annotations

import argparse
import gzip
import json
import shutil
import sqlite3
import statistics
import sys
import tempfile
import threading
import time
import urllib.request
from pathlib import Path
from typing import Any

from grove.runtime._contracts import RunRow, TaskRow
from grove.runtime.store import SQLiteStore
from grove.web.server import create_server

RUN_ID = "r-perf"
LANES = 12  # the nodes are spread over this many lineages, 20 nodes deep each at ``--nodes 240``
HOT_LIMIT_MS = 150.0  # A7.2
HOT_SHARE = 0.35  # A7.2: of the cold answer
GZIP_LIMIT = 1_500_000  # A7.6


def _node_id(index: int) -> str:
    return f"n{index:04d}"


def _task_id(number: int) -> str:
    return f"t-{number:04d}"


def _lineage(nodes: int) -> dict[str, Any]:
    """A tree of ``nodes`` candidates: ``LANES`` roots, every other node under one of its lineage's."""
    per_lane = -(-nodes // LANES)
    lanes = [{"id": f"L{lane}", "label": f"谱系 {lane + 1}"} for lane in range(LANES)]
    out = []
    for index in range(nodes):
        lane, depth = divmod(index, per_lane)
        parent = _node_id(lane * per_lane + (depth - 1) // 2) if depth else None
        out.append(
            {
                "id": _node_id(index),
                "label": _node_id(index),
                "gen": depth,
                "lane": f"L{lane}",
                "parent": parent,
                "order": depth,
                "quality": None,
                "state": "done",
                "badges": [],
                "insp": [],
                "ref": {"meta": {"cand": _node_id(index)}},
            }
        )
    return {"id": "perf-tree", "type": "lineage", "title": "候选树", "data": {"lanes": lanes, "nodes": out}}


def _write_job_log(path: Path, seed: int) -> None:
    lines: list[str] = []
    for epoch in range(1, 6):
        lines += [f"epoch {epoch}/10"]
        lines += [f"step {step}/500 train_loss={0.9 - 0.05 * epoch - seed / 1000:.4f}" for step in range(0, 500, 100)]
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def _probe(number: int, index: int, nodes: int, now: float) -> TaskRow:
    """A candidate measured once: the numbers it measured are its output."""
    return TaskRow(
        task_id=_task_id(number),
        run_id=RUN_ID,
        name="probe",
        kind="script",
        status="done",
        output_json=json.dumps({"fitness": round(0.9 + index / (nodes * 2), 6), "params": 1000 + index}),
        meta_json=json.dumps({"cand": _node_id(index)}),
        created_at=now + index,
        started_at=now + index,
        finished_at=now + index + 1,
    )


def _implement(number: int, index: int, nodes: int, now: float) -> TaskRow:
    """A candidate's code written by an agent, with its plan on file."""
    return TaskRow(
        task_id=_task_id(number),
        run_id=RUN_ID,
        name="implement",
        kind="agent",
        role="executor",
        status="done",
        head_commit=f"{index:040x}",
        dispatch_count=1,
        meta_json=json.dumps({"cand": _node_id(index % nodes)}),
        created_at=now + index,
        started_at=now + index,
        finished_at=now + index + 5,
    )


def _train(number: int, index: int, nodes: int, run_dir: Path) -> TaskRow:
    """A candidate being trained: its job is running and has printed how far it is."""
    log = run_dir / "tasks" / _task_id(number) / "job.log"
    _write_job_log(log, index)
    return TaskRow(
        task_id=_task_id(number),
        run_id=RUN_ID,
        name="train",
        title=f"训练方案 {index + 1}",
        kind="script",
        status="running",
        log_path=str(log),
        meta_json=json.dumps({"cand": _node_id(index % nodes)}),
        created_at=time.time() - 120.0 - index,
        started_at=time.time() - 60.0 - index,
    )


def build_fixture(work: Path, *, nodes: int, tasks: int, jobs: int) -> tuple[Path, Path]:
    """``(grove home, project dir)`` of a run with ``nodes`` candidates, ``tasks`` tasks of which ``jobs`` are
    running, each candidate measured once, and a plan on file for every task given to an agent."""
    home, project = work / "grove_home", work / "proj"
    run_dir = project / ".grove" / "runs" / RUN_ID
    run_dir.mkdir(parents=True)
    (run_dir / "views.json").write_text(json.dumps([_lineage(nodes)], ensure_ascii=False), encoding="utf-8")
    (run_dir / "baseline.json").write_text(
        json.dumps(
            {"label": "基线：未改动的代码", "metrics": {"fitness": {"value": 0.9}}, "task_id": "t-0001", "at": 1.0}
        ),
        encoding="utf-8",
    )
    now = time.time() - 3600.0
    agents = max(0, tasks - nodes - jobs)
    rows = [_probe(number, number - 1, nodes, now) for number in range(1, nodes + 1)]
    rows += [_implement(nodes + number, number - 1, nodes, now) for number in range(1, agents + 1)]
    rows += [_train(nodes + agents + number, number - 1, nodes, run_dir) for number in range(1, jobs + 1)]
    for index in range(agents):
        plan = run_dir / "tasks" / _task_id(nodes + index + 1) / "plan.md"
        plan.parent.mkdir(parents=True, exist_ok=True)
        plan.write_text(
            f"## 目的\n\n把第 {index % 16 + 1} 层的通道数减半并加上残差连接\n\n## 步骤\n\n先改结构，再评测。\n",
            encoding="utf-8",
        )
    with SQLiteStore(run_dir / "grove.db") as store:
        store.insert_run(
            RunRow(
                run_id=RUN_ID,
                method_name="nas_agent",
                method_dir="methods/nas_agent",
                project_dir=str(project),
                status="running",
                seed=0,
                config_json=json.dumps({"method": "nas_agent", "inputs": {"goal": "目标：时延减半。"}}),
                created_at=now,
                updated_at=now,
            )
        )
        for row in rows:
            store.insert_task(row)
    return home, project


def _answer(url: str) -> tuple[float, int, int]:
    """``(milliseconds, bytes as sent, bytes before gzip)`` of one answer."""
    request = urllib.request.Request(url, headers={"Accept-Encoding": "gzip"})
    started = time.perf_counter()
    with urllib.request.urlopen(request, timeout=120) as answer:
        body = answer.read()
    took = (time.perf_counter() - started) * 1000.0
    if answer.headers.get("Content-Encoding") == "gzip":
        return took, len(body), len(gzip.decompress(body))
    return took, len(gzip.compress(body, 3)), len(body)


def _touch_database(run_dir: Path) -> None:
    """Change nothing but the database's stamp: the run moved on."""
    conn = sqlite3.connect(run_dir / "grove.db")
    try:
        conn.execute("UPDATE runs SET updated_at = ? WHERE run_id = ?", (time.time(), RUN_ID))
        conn.commit()
    finally:
        conn.close()


def _percentile(values: list[float], share: float) -> float:
    ordered = sorted(values)
    return ordered[min(len(ordered) - 1, round(share * (len(ordered) - 1)))]


def measure(work: Path, *, nodes: int, tasks: int, jobs: int, samples: int) -> dict[str, Any]:
    """The numbers of one fixture, built under ``work`` and served from there."""
    home, project = build_fixture(work, nodes=nodes, tasks=tasks, jobs=jobs)
    run_dir = project / ".grove" / "runs" / RUN_ID
    srv = create_server(project_dir=project, host="127.0.0.1", port=0, grove_home=home)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        url = f"http://127.0.0.1:{srv.port}/api/run?run_id={RUN_ID}&w=1000&hw=492"
        cold_ms, cold_gzip, cold_raw = _answer(url)
        hot: list[tuple[float, int, int]] = []
        for _ in range(samples):
            _touch_database(run_dir)
            hot.append(_answer(url))
    finally:
        srv.shutdown()
        srv.server_close()
    times = [took for took, _gzip, _raw in hot]
    p95 = _percentile(times, 0.95)
    return {
        "nodes": nodes,
        "tasks": tasks,
        "jobs": jobs,
        "cold_ms": round(cold_ms, 1),
        "hot_median_ms": round(statistics.median(times), 1),
        "hot_p95_ms": round(p95, 1),
        "hot_share": round(p95 / cold_ms, 3) if cold_ms else 0.0,
        "gzip_bytes": hot[-1][1] if hot else cold_gzip,
        "raw_bytes": hot[-1][2] if hot else cold_raw,
    }


def _verdict(ok: bool, line: str) -> str:
    return f"{'PASS' if ok else 'FAIL'} (at most {line})"


def _say(found: dict[str, Any]) -> list[str]:
    hot_ok = found["hot_p95_ms"] <= HOT_LIMIT_MS and found["hot_share"] <= HOT_SHARE
    return [
        f"fixture: {found['nodes']} nodes, {found['tasks']} tasks, {found['jobs']} running jobs",
        f"/api/run cold: {found['cold_ms']:.0f} ms",
        f"/api/run hot:  median {found['hot_median_ms']:.0f} ms, p95 {found['hot_p95_ms']:.0f} ms "
        f"({found['hot_share']:.0%} of cold)",
        f"size: {found['gzip_bytes']:,} bytes gzipped, {found['raw_bytes']:,} before",
        f"A7.2 hot path: {_verdict(hot_ok, f'{HOT_LIMIT_MS:.0f} ms and {HOT_SHARE:.0%} of cold')}",
        f"A7.6 size:      {_verdict(found['gzip_bytes'] <= GZIP_LIMIT, f'{GZIP_LIMIT:,} bytes gzipped')}",
    ]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--nodes", type=int, default=240)
    parser.add_argument("--tasks", type=int, default=600)
    parser.add_argument("--jobs", type=int, default=8)
    parser.add_argument("--samples", type=int, default=20)
    parser.add_argument("--work", type=Path, help="where the fixture is built (a temporary directory unless given)")
    parser.add_argument("--json", type=Path, help="also write the numbers to this file")
    args = parser.parse_args(argv)
    sizes = {"nodes": args.nodes, "tasks": args.tasks, "jobs": args.jobs, "samples": args.samples}
    if args.work is not None:
        args.work.mkdir(parents=True, exist_ok=True)
        found = measure(args.work, **sizes)
    else:
        work = Path(tempfile.mkdtemp(prefix="grove_perf_probe_"))
        try:
            found = measure(work, **sizes)
        finally:
            shutil.rmtree(work, ignore_errors=True)
    for line in _say(found):
        print(line)
    if args.json is not None:
        args.json.write_text(json.dumps(found, indent=2), encoding="utf-8")
    hot_ok = found["hot_p95_ms"] <= HOT_LIMIT_MS and found["hot_share"] <= HOT_SHARE
    return 0 if hot_ok and found["gzip_bytes"] <= GZIP_LIMIT else 1


if __name__ == "__main__":
    sys.exit(main())
