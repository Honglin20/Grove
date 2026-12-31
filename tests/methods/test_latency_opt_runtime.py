"""Drive the real Grove runtime with scripted agent replies and a live NumPy evaluator."""

import json
import shutil
import subprocess
import time
from pathlib import Path

import pytest
import yaml

from grove.runtime.orders import parse_order_header
from grove.runtime.run import RuntimeEngine
from grove.web.export import WebExporter
from grove.web.payload import build_run_payload

EXAMPLE = Path(__file__).resolve().parents[2] / "examples" / "latency-opt"


def test_numpy_search_and_dashboard(tmp_path):
    pytest.importorskip("numpy")
    project = tmp_path / "denoiser"
    shutil.copytree(EXAMPLE, project)
    config = project / "grove.yml"
    doc = yaml.safe_load(config.read_text(encoding="utf-8"))
    doc["inputs"]["max_candidates"] = 3
    doc["inputs"]["max_concurrent_explorers"] = 1
    config.write_text(yaml.safe_dump(doc, allow_unicode=True), encoding="utf-8")
    # Deliberately hold C001's evaluator until the next Explorer has its worktree.
    hold = tmp_path / "hold"
    started = tmp_path / "started"
    evaluator = project / "evaluate.py"
    gate = f"""
import time
hold = Path({str(hold)!r})
if hold.exists():
    Path({str(started)!r}).touch()
    deadline = time.monotonic() + 30
    while hold.exists():
        if time.monotonic() >= deadline:
            raise RuntimeError("Explorer refill blocked on scoring")
        time.sleep(0.05)
"""
    evaluator.write_text(
        evaluator.read_text(encoding="utf-8").replace("def measure", gate + "\ndef measure"), encoding="utf-8"
    )
    for args in (
        ["init"],
        ["config", "user.name", "Test"],
        ["config", "user.email", "test@example.com"],
        ["add", "."],
        ["commit", "-m", "denoiser"],
    ):
        subprocess.run(["git", *args], cwd=project, check=True, capture_output=True)
    engine = RuntimeEngine(project)
    run_id = engine.start_or_resume()["run_id"]
    folder = project / ".grove" / "runs" / run_id
    work_dir = folder / "work"
    experiments = [
        ("M000", "去掉计算以定位误差来源", "return np.zeros_like(x)"),
        ("C001", "保留阈值，用两个分段线性单元计算", "return np.maximum(x - 0.4, 0) - np.maximum(-x - 0.4, 0)"),
        ("C002", "合并向量运算", "return np.sign(x) * np.maximum(np.abs(x) - 0.4, 0)"),
    ]
    index = 0
    reconnects = 0
    deadline = time.monotonic() + 120
    while time.monotonic() < deadline:
        result = engine.next_step(run_id)
        if result.get("finished") or result.get("status") == "finished":
            break
        assert result["status"] not in ("attention", "failed", "stalled"), result
        if not result.get("dispatch"):
            engine.wait_for_change(run_id, seconds=0.3)
            continue
        for dispatch in result["dispatch"]:
            order = project / dispatch["order_path"]
            header = parse_order_header(order.read_text(encoding="utf-8"))
            task = dispatch["task_id"]
            role = header["role"]
            if role == "scout":
                (order.parent / "scout.md").write_text("Denoise float64 arrays.", encoding="utf-8")
            elif role == "critic":
                (order.parent / "review.md").write_text("Check residuals.", encoding="utf-8")
            elif role == "researcher" and index == 0 and header["dispatch"] == 1:
                # Simulate a host reconnect while the first plan is being written.
                reconnects += 1
                engine = RuntimeEngine(project)
                assert engine.start_or_resume(run_id)["run_id"] == run_id
                continue
            elif role == "researcher":
                if index == 0:
                    assert header["dispatch"] == 2
                parent, idea, _ = experiments[index]
                decision = {"proposals": [{"parent": parent, "idea": idea}]}
                if index == 2:
                    decision["proposals"][0]["sources"] = ["C001"]
                (order.parent / "decision.json").write_text(json.dumps(decision), encoding="utf-8")
            else:
                assert role == "explorer"
                work = project / ".grove" / "wt" / run_id / task
                code = work / "algorithm.py"
                if index:
                    assert experiments[index - 1][2] in code.read_text(encoding="utf-8")
                if index == 0:
                    hold.touch()
                    (work_dir / "findings/C001.md").write_text("Zero predictor", encoding="utf-8")
                elif index == 1:
                    deadline_start = time.monotonic() + 15
                    while not started.exists() and time.monotonic() < deadline_start:
                        time.sleep(0.05)
                    assert started.exists() and hold.exists()
                    assert (work_dir / "findings/C001.md").read_text(encoding="utf-8") == "Zero predictor"
                    live = json.loads((work_dir / "ledger.json").read_text(encoding="utf-8"))
                    assert live["measuring"] == "C001" and live["exploring"] == ["C002"]
                    assert "formal" not in live["candidates"]["C001"]
                    hold.unlink()
                _, idea, body = experiments[index]
                code.write_text(f"import numpy as np\n\ndef predict(x):\n    {body}\n", encoding="utf-8")
                (order.parent / "research.md").write_text(idea, encoding="utf-8")
                index += 1
                if index == 1:
                    # A host reconnect must neither duplicate the first plan nor lose the baseline.
                    assert reconnects == 1
            done = engine.complete_task(run_id, task, int(header["dispatch"]), status="ok", summary=role)
            assert done["ok"], done
    else:
        pytest.fail(str(engine.get_status(run_id)))
    ledger = json.loads((folder / "work/ledger.json").read_text(encoding="utf-8"))
    rows = ledger["candidates"]
    assert index == 3 and ledger["closing"] == "budget"
    assert rows["C001"]["status"] == "below"
    assert rows["C002"]["parent"] == "C001"
    assert rows["C003"]["sources"] == ["C001"]
    assert rows["C002"]["formal"]["accuracy"] == rows["M000"]["formal"]["accuracy"]
    assert ledger["best"]["id"] in {"C002", "C003"}
    winner = rows[ledger["best"]["id"]]
    assert result["finished"]["task_id"] == winner["code_task"]
    applied = engine.apply_task_snapshot(run_id, branch="verified-winner")
    assert applied["task_id"] == winner["code_task"]
    sha = subprocess.check_output(["git", "rev-parse", "verified-winner"], cwd=project, text=True)
    assert sha.strip() == winner["sha"]
    assert winner["confirm"]["accuracy"] <= rows["M000"]["confirm"]["accuracy"]
    assert winner["latency"] < rows["M000"]["latency"]
    assert (project / "algorithm.py").read_bytes() == (EXAMPLE / "algorithm.py").read_bytes()
    views = json.loads((folder / "views.json").read_text(encoding="utf-8"))
    assert not views["issues"]
    assert {p["type"] for p in views["panels"]} >= {"lineage", "table", "stats", "progress", "scatter", "grouped"}
    assert "latency-journal" in {p["id"] for p in views["panels"]}
    payload = build_run_payload(folder)
    assert "latency-pareto" in {p["id"] for p in payload["chart_meta"]}
    archive = WebExporter().export_run_archive(folder)
    assert archive.stat().st_size > 0
