"""WP4 of the 2026-12-23 node-page work order: what each node of a run's process carries (A4.1-A4.11).

A node is named by what its agent set out to do, carries the numbers its evaluation reported, says its result in
a sentence and, while it has no result, what it is doing now. The pages read the same from ``/api/run``,
``/api/task`` and ``/api/run-doc``.
"""

from __future__ import annotations

import json
import os
import threading
import urllib.error
import urllib.request
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from grove.plot.validator import PanelValidator
from grove.runtime._contracts import RunRow, TaskRow
from grove.runtime.patterns import compile_output
from grove.runtime.store import SQLiteStore
from grove.web.canvas import _lineage_canvas
from grove.web.documents import goal_short, read_run_document, run_documents
from grove.web.joblog import forget_job_outputs, read_job_output
from grove.web.nodes import enrich_nodes, node_facts, numeric_items, result_sentence, tasks_of_node
from grove.web.payload import build_run_payload
from grove.web.server import create_server
from grove.web.views import name_nodes_after_their_plans

# What the built-in methods declare of what their jobs print (``methods/*/method.yml``): a log read directly is
# read with it, as the pages of a run of such a method are
DECLARED = compile_output(
    {
        "progress": [
            "Epoch {done-1}/{total}",
            "step {done}/{total}",
            "{percent}|{*}| {done}/{total} [{*}",
            "{done}/{total} [{*}",
        ]
    }
)

BASELINE = {
    "label": "基线：未改动的代码",
    "metrics": {"accuracy": {"value": 0.9914, "unit": None}, "latency_ms": {"value": 1.351, "unit": "ms"}},
    "task_id": "t-0001",
    "at": 1.0,
}

PROBE_OUTPUT = {"accuracy": 0.9899, "latency_us": 1354.0, "arch": "cand-1"}
PROBE_RESULT = [
    {"id": "accuracy", "label": "accuracy", "value": 0.9899, "unit": None},
    {"id": "latency_us", "label": "latency_us", "value": 1354.0, "unit": "us"},
]


def _task(task_id: str, name: str, *, kind: str = "script", status: str = "done", **extra: Any) -> dict[str, Any]:
    """A task record as ``payload`` prints it; it belongs to the node ``a0001`` unless ``extra`` says else."""
    return {
        "task_id": task_id,
        "name": name,
        "kind": kind,
        "status": status,
        "meta": {"cand": "a0001"},
        "display_title": name,
        **extra,
    }


def _node(node_id: str, **extra: Any) -> dict[str, Any]:
    return {"id": node_id, "label": node_id, "state": "done", "ref": {"meta": {"cand": node_id}}, **extra}


def _lineage(*nodes: dict[str, Any]) -> dict[str, Any]:
    return {"id": "tree", "type": "lineage", "title": "候选树", "data": {"nodes": list(nodes)}}


def _plan(run_dir: Path, task_id: str, text: str) -> None:
    task_dir = run_dir / "tasks" / task_id
    task_dir.mkdir(parents=True, exist_ok=True)
    (task_dir / "plan.md").write_text(text, encoding="utf-8")


# ---- What a node is called


def test_a_placeholder_name_no_longer_keeps_the_agents_purpose_off_the_node(tmp_path: Path) -> None:
    _plan(tmp_path, "t-0002", "## 目的\n\n把第一层卷积的通道数减半\n")
    panel = _lineage(_node("a0002", name="pending_a0002", state="running"))
    architect = _task("t-0002", "architect", kind="agent", role="architect", has_artifact=False, meta={"cand": "a0002"})
    assert name_nodes_after_their_plans(panel, tmp_path, [architect]) == 1
    assert panel["data"]["nodes"][0]["name"] == "把第一层卷积的通道数减半"


def test_a_node_the_method_left_unnamed_is_called_by_what_its_agent_set_out_to_do(tmp_path: Path) -> None:
    _plan(tmp_path, "t-0002", "## 目的\n\n提出第 2 个方案：深度可分离卷积\n")
    panel = _lineage(_node("a0002", name="a0002"))
    architect = _task("t-0002", "architect", kind="agent", role="architect", has_artifact=False, meta={"cand": "a0002"})
    assert name_nodes_after_their_plans(panel, tmp_path, [architect]) == 1
    assert panel["data"]["nodes"][0]["name"] == "提出第 2 个方案：深度可分离卷积"


def test_a_named_node_is_renamed_by_the_first_task_that_delivered(tmp_path: Path) -> None:
    _plan(tmp_path, "t-0003", "实现方案 3：把全连接层换成全局平均池化\n")
    panel = _lineage(_node("a0003", name="cand-17"))
    coder = _task("t-0003", "coder", kind="agent", role="coder", has_artifact=True, meta={"cand": "a0003"})
    assert name_nodes_after_their_plans(panel, tmp_path, [coder]) == 1
    assert panel["data"]["nodes"][0]["name"] == "实现方案 3：把全连接层换成全局平均池化"


def test_an_auxiliary_task_does_not_rename_a_node_the_method_named(tmp_path: Path) -> None:
    _plan(tmp_path, "t-0004", "复盘方案 4\n")
    panel = _lineage(_node("a0004", name="方案四"))
    reflector = _task("t-0004", "reflector", kind="agent", role="reflector", has_artifact=False, meta={"cand": "a0004"})
    assert name_nodes_after_their_plans(panel, tmp_path, [reflector]) == 0
    assert panel["data"]["nodes"][0]["name"] == "方案四"


# ---- What a node measured


def test_a_node_whose_evaluation_reported_numbers_carries_them_and_says_its_result() -> None:
    probe = _task(
        "t-0005",
        "probe",
        output_json=json.dumps(PROBE_OUTPUT),
        result=numeric_items(PROBE_OUTPUT),
        finished_at=200.0,
        meta={"cand": "a0001"},
    )
    panel = _lineage(_node("a0001", name="通道减半"))
    (node,) = enrich_nodes(panel, [probe], None)
    assert [(m["id"], m["value"], m["unit"]) for m in node["metrics"]] == [
        ("accuracy", 0.9899, None),
        ("latency_us", 1354.0, "us"),
    ]
    assert node["summary"] == "accuracy 0.9899 · latency_us 1354 us"
    assert node["title"] == "通道减半" and node["task_ids"] == ["t-0005"]
    assert node["activity"] == "" and node["progress"] is None and node["warnings"] == []
    # When its evaluation finished: the order the results of a run came out in
    assert node["evaluated_at"] == 200.0


def test_the_evaluation_is_the_task_that_reports_what_the_run_measures() -> None:
    # The training job finished later and printed numbers too; the run measures accuracy and latency, which the
    # probe reports and the training does not
    train = _task(
        "t-0006", "train", result=[{"id": "loss", "label": "loss", "value": 0.3, "unit": None}], finished_at=300.0
    )
    probe = _task("t-0005", "probe", result=PROBE_RESULT, finished_at=200.0)
    panel = _lineage(_node("a0001", name="通道减半"))
    (node,) = enrich_nodes(panel, [train, probe], BASELINE)
    assert [m["id"] for m in node["metrics"]] == ["accuracy", "latency_us"]
    # Without a baseline to say what the run measures, the latest numbers are the node's
    (later,) = enrich_nodes(_lineage(_node("a0001", name="通道减半")), [train, probe], None)
    assert [m["id"] for m in later["metrics"]] == ["loss"]


def test_a_metric_with_more_digits_than_matter_is_written_with_the_digits_that_matter() -> None:
    output = {"accuracy": 0.9899123456, "latency_ns": 1354000.0, "tiny": 0.00001234, "count": 541610}
    probe = _task("t-0001", "probe", result=numeric_items(output), meta={"cand": "a0001"})
    (node,) = enrich_nodes(_lineage(_node("a0001", name="通道减半")), [probe], None)
    assert node["summary"] == "accuracy 0.989912 · latency_ns 1,354,000 ns · tiny 1.23e-05 · count 541,610"


def test_metrics_the_method_gave_are_kept_and_said_with_their_verdict() -> None:
    metrics = [
        {
            "id": "accuracy",
            "label": "accuracy",
            "value": 0.9899,
            "direction": "max",
            "baseline": 0.9914,
            "target": 0.9914,
        },
        {"id": "latency_ms", "label": "latency", "value": 1.354, "unit": "ms", "direction": "min", "target": 0.6755},
    ]
    said = "accuracy 0.9899（基线 0.9914，目标 0.9914）未达标 · latency 1.354 ms（目标 0.6755 ms）未达标"
    assert result_sentence(metrics) == said
    panel = _lineage(_node("a0001", name="通道减半", metrics=metrics))
    (node,) = enrich_nodes(panel, [], BASELINE)
    # The latency the method measured had no baseline of its own: the run's is read next to it, in its unit
    assert node["metrics"][1]["baseline"] == pytest.approx(1.351)
    assert node["summary"] == said.replace("（目标", "（基线 1.351 ms，目标")
    met = [{"id": "latency_ms", "label": "latency", "value": 0.6, "unit": "ms", "direction": "min", "target": 0.6755}]
    assert result_sentence(met) == "latency 0.6 ms（目标 0.6755 ms）达标"


def test_what_the_method_said_of_itself_counts_until_the_node_measured_something() -> None:
    """A4.12 (2026-12-24). Once a node has readings, what it says is the readings read against the baseline and
    the target (the owner, 2026-12-23: the node shows the result of its evaluation); a node that has measured
    nothing goes on saying what the method wrote of it."""
    measured = _node(
        "a0001",
        name="通道减半",
        summary="方法自己写的结论",
        activity="方法自己写的当前活动",
        metrics=[{"id": "x", "value": 1.0}],
    )
    plain = _node("a0002", summary="方法自己写的另一句", activity="方法自己写的当前活动", state="running")
    probe = _task("t-0009", "probe", result=[{"id": "y", "value": 2.0}], meta={"cand": "a0003"})
    done, running = enrich_nodes(_lineage(measured, plain), [probe], None)
    assert done["summary"] == "x 1" and done["activity"] == "方法自己写的当前活动"
    assert [m["id"] for m in done["metrics"]] == ["x"]
    assert running["summary"] == "方法自己写的另一句" and running["activity"] == "方法自己写的当前活动"


def test_a_number_that_only_says_which_one_it_was_is_not_a_reading() -> None:
    """A4.12 (2026-12-24). An evaluation that wrote its own number (``{"number": 1, "measurement": "..."}``) and
    no other number measured nothing the base layer can read; that number is not shown as its result."""
    assert numeric_items({"number": 1, "attempt": 2, "accuracy": 0.99, "Run": 3}) == [
        {"id": "accuracy", "label": "accuracy", "value": 0.99, "unit": None}
    ]
    panel = _lineage(_node("a0001", name="早池化", summary="方法自己写的结论"))
    only_number = _task("t-0009", "evaluate", result=numeric_items({"number": 1, "commit": "c0682f"}))
    (node,) = enrich_nodes(panel, [only_number], None)
    assert node["metrics"] == [] and node["summary"] == "方法自己写的结论"


def test_readings_an_older_method_wrote_as_its_summary_are_read() -> None:
    """A12.7 (2026-12-24). An older ``evoresearch`` wrote the text of its metrics dict as the node's summary;
    the numbers in it are the node's readings and the rest of that text is not a sentence to show."""
    kept = _node("a0001", name="前向映射", summary="{'spectral_efficiency': 3.352110325520834}")
    bare = _node("a0002", name="早池化", summary="{'commit': 'c0682f', 'number': 1, 'measurement': 'ok'}")
    said = _node("a0003", name="换激活", summary="方法自己写的结论")
    readings, nothing, sentence = enrich_nodes(_lineage(kept, bare, said), [], None)
    assert [m["id"] for m in readings["metrics"]] == ["spectral_efficiency"]
    assert readings["metrics"][0]["value"] == pytest.approx(3.352110325520834)
    assert readings["summary"] == "spectral_efficiency 3.35211"
    assert nothing["metrics"] == [] and nothing["summary"] == "" and nothing["name"] == "早池化"
    assert sentence["summary"] == "方法自己写的结论"


def test_a_run_that_is_over_has_nothing_at_work() -> None:
    """A8.6 (2026-12-24). A run that is over has nothing at work: a node the method last drew as running (the
    panels are written on the method's events, and a stopped run has no more of them) is unfinished, in the
    data the pages list and in the drawing; while the run goes on it is running as the method drew it."""
    panel = _lineage(_node("a0001", name="通道减半", state="running"), _node("a0002", name="换激活", state="done"))
    live = enrich_nodes(panel, [], None)
    assert [n["state"] for n in live] == ["running", "done"]
    assert [n["state"] for n in panel["data"]["nodes"]] == ["running", "done"]
    assert "进行中" in _lineage_canvas(panel, 1000)[0]["now_label"]
    left, done = enrich_nodes(panel, [], None, over=True)
    assert left["state"] == "unfinished" and done["state"] == "done"
    assert [n["state"] for n in panel["data"]["nodes"]] == ["unfinished", "done"]
    # What the canvas says of now counts it as unfinished, not as at work
    now_label = _lineage_canvas(panel, 1000)[0]["now_label"]
    assert "1 个未完成" in now_label and "进行中" not in now_label, now_label
    steps = {
        "id": "flow",
        "type": "steps",
        "data": {
            "steps": [
                {"id": "s1", "title": "提案", "status": "running"},
                {"id": "s2", "title": "决策", "status": "pending"},
            ]
        },
    }
    (left, waiting) = enrich_nodes(steps, [], None, over=True)
    assert left["state"] == "unfinished" and waiting["state"] == "pending"
    assert steps["data"]["steps"][0]["status"] == "unfinished"


# ---- What a node is doing


def test_a_running_node_says_what_it_is_doing_and_how_far_it_is(tmp_path: Path) -> None:
    forget_job_outputs()
    log = tmp_path / "tasks" / "t-0007" / "job.log"
    log.parent.mkdir(parents=True)
    log.write_bytes(b"Epoch 1/2\n" + b"step 100/500 loss=0.3123\r" * 3 + b"\repoch 1/2 test acc=98.72%\n")
    train = _task(
        "t-0007", "train", status="running", started_at=300.0, meta={"cand": "a0001"}, display_title="训练方案 1"
    )
    panel = _lineage(_node("a0001", name="通道减半", state="running"))
    (node,) = enrich_nodes(panel, [train], None, tail_of=lambda t: read_job_output(log, DECLARED))
    assert node["activity"] == "训练方案 1 · epoch 1/2 test acc=98.72%"
    assert node["progress"] == {"done": 0, "total": 2, "percent": 0, "label": "epoch 1/2"}
    assert node["summary"] == node["activity"]


def test_a_node_whose_tasks_are_over_says_nothing_about_doing() -> None:
    facts = node_facts(_node("a0001"), [_task("t-0001", "probe", status="failed")], None)
    assert facts == {
        "metrics": [],
        "summary": "",
        "activity": "",
        "progress": None,
        "warnings": [],
        "task_ids": ["t-0001"],
        "evaluated_at": None,
    }


def test_the_job_log_is_read_once_per_state_of_the_file(tmp_path: Path) -> None:
    forget_job_outputs()
    log = tmp_path / "job.log"
    log.write_bytes(b"epoch 1/4 loss=0.5\n")
    first = read_job_output(log, DECLARED)
    assert (
        first.progress == {"done": 0, "total": 4, "percent": 0, "label": "epoch 1/4"}
        and first.at == log.stat().st_mtime
    )
    assert read_job_output(log, DECLARED) is first
    log.write_bytes(b"epoch 3/4 loss=0.3\n")
    # A reading is kept by the file's size and time: two writes within one tick of this machine's clock get the
    # same time, so a same-size rewrite made that fast looks unwritten. The time is moved on by hand
    later = log.stat().st_mtime + 2
    os.utime(log, (later, later))
    second = read_job_output(log, DECLARED)
    assert second is not first and second.progress is not None and second.progress["done"] == 2
    assert read_job_output(tmp_path / "nope.log").tail == ""


def test_every_step_of_a_procedure_gets_the_same_facts() -> None:
    panel = {
        "id": "proc",
        "type": "steps",
        "data": {
            "steps": [
                {"id": "s1", "title": "评估", "status": "done", "ref": {"name": "probe"}},
                {"id": "s2", "title": "训练", "status": "running", "ref": {"name": "train"}},
            ]
        },
    }
    probe = _task("t-0001", "probe", result=[{"id": "accuracy", "label": "accuracy", "value": 0.99, "unit": None}])
    train = _task("t-0002", "train", status="running", started_at=10.0, display_title="训练")
    steps = enrich_nodes(panel, [probe, train], None)
    assert [step["title"] for step in steps] == ["评估", "训练"]
    assert steps[0]["summary"] == "accuracy 0.99" and steps[1]["state"] == "running"
    assert steps[1]["activity"] == "训练"


def test_a_step_that_names_no_filter_is_read_by_its_name_as_its_drawing_draws_it() -> None:
    """A step without a ``ref`` points at the tasks called by its id, the way ``grove.plot.charts`` draws it; a
    candidate without one points at the tasks that carry its id. (Found with WP6 of the 2026-12-23 work order:
    a step's page listed no tasks, although the side panel there was before, reading the drawing, had shown
    them.)"""
    tasks = [_task("t-0001", "implement", meta={"cand": "c1"}), _task("t-0003", "evaluate", meta={})]
    step = {"id": "implement", "title": "生成改动", "status": "done"}
    assert [t["task_id"] for t in tasks_of_node(step, tasks, step=True)] == ["t-0001"]
    assert tasks_of_node(step, tasks) == []
    assert [t["task_id"] for t in tasks_of_node({"id": "c1"}, tasks)] == ["t-0001"]
    panel = {"id": "proc", "type": "steps", "data": {"steps": [step]}}
    (shown,) = enrich_nodes(panel, tasks, None)
    assert shown["task_ids"] == ["t-0001"] and shown["title"] == "生成改动"


def test_the_goal_of_a_page_heading_is_the_sentence_that_says_what_the_run_is_for() -> None:
    goal = (
        "CNN(D:/Projects/playground/mnist-cnn)。基线 BiggerCnn(已标定)：模型在 src/mnist_cnn。"
        "目标：时延减半，准确率不降。其余略。"
    )
    assert goal_short(goal) == "目标：时延减半，准确率不降。"
    assert goal_short("Reduce latency by half. Keep accuracy.") == "Reduce latency by half. Keep accuracy."
    assert goal_short("We want a smaller model; accuracy must hold.") == "We want a smaller model; accuracy must hold."
    assert goal_short("") == "" and goal_short(None) == ""
    assert len(goal_short("很" * 400)) == 121


# ---- What the pages read: ``/api/run``, ``/api/task`` and ``/api/run-doc`` over a real run directory

GOAL = "CNN(D:/play/proj)。目标：时延减半，准确率不降。"
CONFIG = {
    "method": "nas_agent",
    "inputs": {
        "goal": GOAL,
        "research": "research.md",
        "spec": "research_spec.json",
        "probe_cmd": ["$GROVE_PYTHON", "scripts/probe.py", "--out", "$OUTPUT_JSON"],
    },
}


def _run(tmp_path: Path) -> tuple[Path, Path, Path]:
    """``(grove home, project dir, run dir)`` of a run with an evaluated candidate, one being implemented and
    one training; its project has a research note, a spec, an evaluator and a configuration."""
    home, project = tmp_path / "grove_home", tmp_path / "proj"
    run_dir = project / ".grove" / "runs" / "r-1"
    run_dir.mkdir(parents=True)
    (project / "research.md").write_text("# 研究\n\n在 TinyNet 上找更小更准的结构。\n", encoding="utf-8")
    (project / "research_spec.json").write_text('{"directions": {"accuracy": "max"}}', encoding="utf-8")
    (project / "scripts").mkdir()
    (project / "scripts" / "probe.py").write_text("print('accuracy', 0.99)\n", encoding="utf-8")
    (project / "grove.yml").write_text("method: nas_agent\ninputs:\n  goal: 目标：时延减半。\n", encoding="utf-8")
    (project / "big.txt").write_bytes(b"x" * (300 * 1024))
    (home / "projects").mkdir(parents=True)
    (home / "projects" / "proj.json").write_text(
        json.dumps({"project_name": "proj", "project_dir": str(project), "updated_at": 1.0, "latest_run_id": "r-1"}),
        encoding="utf-8",
    )
    log = run_dir / "tasks" / "t-0003" / "job.log"
    log.parent.mkdir(parents=True)
    log.write_bytes(b"Epoch 1/2\nepoch 1/2 test acc=98.72%\n")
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
        common = {"run_id": "r-1", "kind": "script", "meta_json": json.dumps({"cand": "a0001"})}
        store.insert_task(
            TaskRow(
                task_id="t-0001",
                name="probe",
                status="done",
                output_json=json.dumps(PROBE_OUTPUT),
                created_at=10.0,
                started_at=11.0,
                finished_at=12.0,
                **common,
            )
        )
        store.insert_task(
            TaskRow(
                task_id="t-0003",
                name="train",
                title="训练方案 1",
                status="running",
                log_path=str(log),
                created_at=30.0,
                started_at=31.0,
                **common,
            )
        )
        store.insert_task(
            TaskRow(
                task_id="t-0002",
                run_id="r-1",
                name="coder",
                kind="agent",
                role="coder",
                status="running",
                meta_json=json.dumps({"cand": "a0002"}),
                created_at=20.0,
                started_at=21.0,
            )
        )
    _plan(run_dir, "t-0002", "## 目的\n\n把第一层卷积的通道数减半\n")
    (run_dir / "views.json").write_text(
        json.dumps([_lineage(_node("a0001", name="通道减半"), _node("a0002", name="pending_a0002", state="running"))]),
        encoding="utf-8",
    )
    (run_dir / "baseline.json").write_text(json.dumps(BASELINE), encoding="utf-8")
    return home, project, run_dir


def test_the_run_payload_lists_its_nodes_with_what_they_did(tmp_path: Path) -> None:
    forget_job_outputs()
    _, _, run_dir = _run(tmp_path)
    watched: list[str] = []
    payload = build_run_payload(run_dir, project_name="proj", project_id="p-1", job_logs=watched)
    by_id = {node["id"]: node for node in payload["nodes"]}
    assert set(by_id) == {"a0001", "a0002"}
    done, running = by_id["a0001"], by_id["a0002"]
    assert done["title"] == "通道减半" and done["state"] == "done"
    assert [m["id"] for m in done["metrics"]] == ["accuracy", "latency_us"]
    assert done["metrics"][0]["baseline"] == pytest.approx(0.9914)
    assert done["metrics"][1]["baseline"] == pytest.approx(1351.0)
    # A node whose evaluation is over and whose training runs says what the training is doing
    assert done["activity"] == "训练方案 1 · epoch 1/2 test acc=98.72%" and done["progress"]["label"] == "epoch 1/2"
    assert done["task_ids"] == ["t-0001", "t-0003"]
    # The placeholder name gave way to what the agent wrote down before starting
    assert running["title"] == "把第一层卷积的通道数减半" and running["state"] == "running"
    assert running["task_ids"] == ["t-0002"] and running["metrics"] == []
    assert payload["goal_short"] == "目标：时延减半，准确率不降。"
    assert [(doc["id"], doc["name"], doc["lang"]) for doc in payload["docs"]] == [
        ("goal", "inputs.goal", "markdown"),
        ("research", "research.md", "markdown"),
        ("spec", "research_spec.json", "json"),
        ("evaluator", "probe.py", "python"),
        ("config", "grove.yml", "yaml"),
    ]
    probe = next(t for t in payload["all_tasks"] if t["task_id"] == "t-0001")
    assert probe["result"] == PROBE_RESULT and probe["progress"] is None
    train = next(t for t in payload["all_tasks"] if t["task_id"] == "t-0003")
    assert train["result"] == [] and train["progress"]["label"] == "epoch 1/2"
    coder = next(t for t in payload["all_tasks"] if t["task_id"] == "t-0002")
    assert "result" not in coder and "progress" not in coder
    # The log of the running job is what the caller watches to know when to read the run again
    assert watched == [str(run_dir / "tasks" / "t-0003" / "job.log")]


def test_a_run_without_a_process_panel_has_no_nodes_and_still_its_documents(tmp_path: Path) -> None:
    forget_job_outputs()
    _, _, run_dir = _run(tmp_path)
    (run_dir / "views.json").unlink()
    payload = build_run_payload(run_dir)
    assert payload["nodes"] == [] and payload["process_canvas"]["kind"] == "task_strip"
    assert [doc["id"] for doc in payload["docs"]] == ["goal", "research", "spec", "evaluator", "config"]


def test_run_documents_are_read_from_inside_the_project_only(tmp_path: Path) -> None:
    _, project, _ = _run(tmp_path)
    config = {
        "inputs": {"research": "research.md", "spec": "../outside.json", "evaluator": ["python", "C:/Windows/win.ini"]}
    }
    assert [doc["id"] for doc in run_documents(config, project)] == ["research", "config"]
    research = read_run_document(config, project, "research")
    assert research is not None and "在 TinyNet 上找更小更准的结构" in research["content"]
    assert research["lang"] == "markdown" and research["truncated"] is False
    assert research["size"] == (project / "research.md").stat().st_size
    assert read_run_document(config, project, "spec") is None and read_run_document(config, project, "goal") is None
    # A named file that is too long is cut and says so
    long = {"inputs": {"research": "big.txt"}}
    assert [doc["id"] for doc in run_documents(long, project)] == ["research", "spec", "config"]
    big = read_run_document(long, project, "research")
    assert big is not None and big["truncated"] is True and big["size"] == 300 * 1024
    assert len(big["content"].encode("utf-8")) <= 256 * 1024
    # The names methods give their note and spec are tried when a run does not name them
    assert [doc["id"] for doc in run_documents({"inputs": {}}, project)] == ["research", "spec", "config"]
    assert read_run_document({"inputs": {}}, project, "nope") is None


@pytest.fixture
def server(tmp_path: Path) -> Iterator[tuple[str, Path]]:
    forget_job_outputs()
    home, project, _ = _run(tmp_path)
    srv = create_server(project_dir=project, host="127.0.0.1", port=0, grove_home=home)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        yield f"http://127.0.0.1:{srv.port}", project
    finally:
        srv.shutdown()
        srv.server_close()


def _get(url: str) -> tuple[int, Any]:
    try:
        with urllib.request.urlopen(url, timeout=5.0) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        return exc.code, json.loads(exc.read().decode("utf-8"))


def test_the_task_page_and_the_run_documents_over_http(server: tuple[str, Path]) -> None:
    base, project = server
    status, done = _get(f"{base}/api/task?run_id=r-1&task_id=t-0001")
    assert status == 200 and done["result"] == PROBE_RESULT
    assert done["display_title"] == "probe" and done["progress"] is None and done["activity"] is None
    status, running = _get(f"{base}/api/task?run_id=r-1&task_id=t-0003")
    assert status == 200 and running["result"] == [] and running["progress"]["label"] == "epoch 1/2"
    assert running["activity"]["text"] == "训练方案 1 · epoch 1/2 test acc=98.72%"
    assert (
        running["activity"]["at"]
        == (project / ".grove" / "runs" / "r-1" / "tasks" / "t-0003" / "job.log").stat().st_mtime
    )
    status, agent = _get(f"{base}/api/task?run_id=r-1&task_id=t-0002")
    assert status == 200 and agent["result"] == [] and agent["activity"] is None
    status, doc = _get(f"{base}/api/run-doc?run_id=r-1&doc=config")
    assert (
        status == 200 and doc["name"] == "grove.yml" and doc["lang"] == "yaml" and "method: nas_agent" in doc["content"]
    )
    status, doc = _get(f"{base}/api/run-doc?run_id=r-1&doc=evaluator")
    assert status == 200 and doc["content"] == (project / "scripts" / "probe.py").read_bytes().decode("utf-8")
    status, body = _get(f"{base}/api/run-doc?run_id=r-1&doc=nope")
    assert status == 404 and "nope" in body["error"]


def test_a_reading_that_is_not_in_the_units_of_the_baseline_is_flagged_on_the_task_and_its_node(
    server: tuple[str, Path],
) -> None:
    """WP6 A6.17, the second half of WP3's way 5. A reading that lies five hundred times further from the run's
    baseline than the units of its dimension explain is flagged on the task that reported it and on its node,
    so that the page can say so; a reading in the baseline's unit is not."""
    base, project = server
    run_dir = project / ".grove" / "runs" / "r-1"
    status, plain = _get(f"{base}/api/task?run_id=r-1&task_id=t-0001")
    assert status == 200 and plain["warnings"] == []
    # The baseline says 1351.3 ms where the probe reported 1354 us: no unit of time is that wide
    mixed = {**BASELINE, "metrics": {**BASELINE["metrics"], "latency_ms": {"value": 1351.3, "unit": "ms"}}}
    (run_dir / "baseline.json").write_text(json.dumps(mixed), encoding="utf-8")
    status, flagged = _get(f"{base}/api/task?run_id=r-1&task_id=t-0001")
    assert status == 200 and len(flagged["warnings"]) == 1, flagged["warnings"]
    assert "疑似单位不一致" in flagged["warnings"][0] and "latency_us" in flagged["warnings"][0]
    status, running = _get(f"{base}/api/task?run_id=r-1&task_id=t-0003")
    assert status == 200 and running["warnings"] == []
    status, payload = _get(f"{base}/api/run?run_id=r-1")
    assert status == 200
    node = next(n for n in payload["nodes"] if n["id"] == "a0001")
    assert node["warnings"] == flagged["warnings"]


def test_the_offline_page_carries_the_documents_the_run_was_started_from(tmp_path: Path) -> None:
    """The goal view reads the same offline: the archive bundle carries each document under its id, as
    ``/api/run-doc`` reads it (WP6 of the 2026-12-23 node-page work order)."""
    from grove.web.archive import build_archive_bundle

    forget_job_outputs()
    _home, project, run_dir = _run(tmp_path)
    payload, bundle = build_archive_bundle(run_dir, project_name="proj", project_id="p-1")
    docs = bundle["run_docs"]
    assert sorted(docs) == ["config", "evaluator", "goal", "research", "spec"]
    assert {str(doc["id"]) for doc in payload["docs"]} == set(docs)
    # Each document is carried as it is on file, line ends included
    for doc_id, path in (
        ("evaluator", project / "scripts" / "probe.py"),
        ("research", project / "research.md"),
        ("spec", project / "research_spec.json"),
        ("config", project / "grove.yml"),
    ):
        assert docs[doc_id]["content"] == path.read_bytes().decode("utf-8"), doc_id
    assert docs["config"]["name"] == "grove.yml" and "method: nas_agent" in docs["config"]["content"]
    assert "时延减半" in docs["goal"]["content"]


def _ask(url: str, etag: str | None = None) -> tuple[int, dict[str, Any]]:
    """``(status, body)`` of a request, a 304 being an answer like any other."""
    headers = {"If-None-Match": etag} if etag else {}
    try:
        with urllib.request.urlopen(urllib.request.Request(url, headers=headers), timeout=5.0) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        return exc.code, {}


def test_the_run_is_sent_again_when_a_running_job_prints(server: tuple[str, Path]) -> None:
    base, project = server
    url = f"{base}/api/run?run_id=r-1"
    status, first = _ask(url)
    assert status == 200 and first["nodes"]
    status, _ = _ask(url, first_etag := _etag_of(url))
    assert status == 304
    log = project / ".grove" / "runs" / "r-1" / "tasks" / "t-0003" / "job.log"
    log.write_bytes(b"Epoch 2/2\nepoch 2/2 test acc=99.01%\n")
    status, again = _ask(url, first_etag)
    assert status == 200
    node = next(n for n in again["nodes"] if n["id"] == "a0001")
    assert node["activity"].endswith("epoch 2/2 test acc=99.01%") and node["progress"]["done"] == 1


def test_live_trials_invalidate_both_overview_and_node_without_a_task_event(server: tuple[str, Path]) -> None:
    base, project = server
    run = project / ".grove/runs/r-1"
    trials = run / "work/trials"
    trials.mkdir(parents=True)
    panels = run / "views/nodes"
    panels.mkdir(parents=True, exist_ok=True)
    (panels / "a0001.json").write_text("[]", encoding="utf-8")
    overview = f"{base}/api/run?run_id=r-1"
    detail = f"{base}/api/node-panels?run_id=r-1&node_id=a0001"
    rows = []
    for n, score in enumerate((1.25, 1.75), 1):
        before, panel_before = _etag_of(overview), _etag_of(detail)
        assert _ask(overview, before)[0] == _ask(detail, panel_before)[0] == 304
        rows.append({"score": score, "best": 1.25, "change": f"step {n}"})
        data = {"direction": "min", "metric": "loss", "split": "valid", "rows": rows, "best": 1.25}
        tmp = trials / "a0001.tmp"
        tmp.write_text(json.dumps(data), encoding="utf-8")
        tmp.replace(trials / "a0001.json")
        status, payload = _ask(overview, before)
        assert status == 200
        summary = next(node for node in payload["nodes"] if node["id"] == "a0001")["trials"]
        assert (summary["count"], summary["latest"], summary["best"]) == (n, score, 1.25)
        status, node = _ask(detail, panel_before)
        assert status == 200 and not node["issues"]
        assert [p["id"] for p in node["panels"]] == ["trial-curve", "trial-history"]
        assert f"step {n}" in json.dumps(node)


def _etag_of(url: str) -> str:
    with urllib.request.urlopen(url, timeout=5.0) as resp:
        return str(resp.headers["ETag"])


# ---- The shape of the new keys


def _issues(panel: dict[str, Any]) -> list[tuple[str, str]]:
    valid, issues = PanelValidator().validate_panels([panel])
    assert not valid
    return [(str(issue.to_dict().get("field")), str(issue.to_dict().get("reason"))) for issue in issues]


def test_shapes_of_the_new_node_keys_are_checked_and_unknown_keys_pass() -> None:
    good = _node(
        "a1",
        whatever={"x": 1},
        metrics=[
            {
                "id": "accuracy",
                "value": 0.99,
                "direction": "max",
                "baseline": 0.98,
                "target": 0.995,
                "decimals": 4,
                "unit": "pct",
            }
        ],
        stage={"label": "评估", "index": 2, "total": 4},
        activity="在评估",
    )
    valid, issues = PanelValidator().validate_panels([_lineage(good)])
    assert len(valid) == 1 and issues == []
    assert (
        _issues(_lineage(_node("a1", metrics=[{"id": "accuracy", "value": "high"}])))[0][0]
        == "data.nodes[0].metrics[0].value"
    )
    assert _issues(_lineage(_node("a1", metrics=[{"id": "accuracy", "value": 0.99, "direction": "up"}])))[0][0] == (
        "data.nodes[0].metrics[0].direction"
    )
    assert _issues(_lineage(_node("a1", metrics=[{"id": "accuracy", "value": 0.99, "target": "0.9"}])))[0][0] == (
        "data.nodes[0].metrics[0].target"
    )
    assert _issues(_lineage(_node("a1", metrics=[{"id": "accuracy", "value": 0.99, "decimals": -1}])))[0][0] == (
        "data.nodes[0].metrics[0].decimals"
    )
    assert (
        _issues(_lineage(_node("a1", stage={"label": "评估", "index": 5, "total": 4})))[0][0] == "data.nodes[0].stage"
    )
    assert _issues(_lineage(_node("a1", activity={"text": "在评估"})))[0][0] == "data.nodes[0].activity"
    steps = {
        "id": "p",
        "type": "steps",
        "data": {"steps": [{"id": "s1", "title": "评估", "status": "done", "activity": 3}]},
    }
    assert _issues(steps)[0][0] == "data.steps[0].activity"


def test_node_facts_computes_percentage_delta_prioritizes_primary_metrics_and_keeps_brief() -> None:
    coder = _task(
        "t-0010",
        "coder",
        kind="agent",
        role="coder",
        summary="将标准卷积替换为深度可分离卷积并精简分类头",
        meta={"cand": "a0010"},
    )
    probe_out = {"steps": 2, "latency_ms": 0.65, "accuracy": 0.9924}
    probe = _task(
        "t-0011",
        "probe",
        result=numeric_items(probe_out),
        finished_at=250.0,
        meta={"cand": "a0010"},
    )
    panel = _lineage(_node("a0010", name="深度可分离卷积"))
    (node,) = enrich_nodes(panel, [coder, probe], BASELINE)
    # Primary baseline-backed metrics precede directionless auxiliary counts ("steps")
    assert [m["id"] for m in node["metrics"]] == ["latency_ms", "accuracy", "steps"]
    assert node["metrics"][0]["delta_text"] == "-51.89%"
    assert node["metrics"][1]["delta_text"] == "+0.10%"
    assert node["metrics"][2]["delta_text"] == ""
    assert "steps" not in node["summary"]
    assert "latency_ms 0.65 ms（基线 1.351 ms）" in node["summary"]
    assert node["brief"] == "将标准卷积替换为深度可分离卷积并精简分类头"
    # Second enrichment pass over the mutated panel preserves node.brief
    (node_again,) = enrich_nodes(panel, [coder, probe], BASELINE)
    assert node_again["brief"] == "将标准卷积替换为深度可分离卷积并精简分类头"


def test_research_goal_extraction_english_sentence_split_nested_numeric_items_and_canvas_dedup(
    server: tuple[str, Path], tmp_path: Path
) -> None:
    from grove.web.documents import research_goal_text

    assert goal_short("Project TinyNet. Goal: halve latency without losing accuracy. Extra notes.") == (
        "Goal: halve latency without losing accuracy."
    )
    proj = tmp_path / "evoproj"
    proj.mkdir()
    (proj / "research.md").write_text(
        "---\nbase_branch: main\n---\n"
        "# 链路自适应谱效率优化\n\n目标：在保持误块率不超过 10% 的前提下提升平均谱效率。\n",
        encoding="utf-8",
    )
    extracted = research_goal_text({"inputs": {"research": "research.md", "spec": "research_spec.json"}}, proj)
    assert "链路自适应谱效率优化" in extracted and "目标：" in extracted
    assert goal_short(extracted).startswith("目标：")
    assert research_goal_text({"inputs": {"research": "missing.md", "spec": "research_spec.json"}}, proj) == ""

    # Nested unified runner & evoresearch JSON measurement outputs unwrap cleanly
    unified = numeric_items({"metrics": {"primary": {"accuracy": 0.992}, "auxiliary": {"latency_ms": 0.64}}})
    assert [(m["id"], m["value"]) for m in unified] == [("accuracy", 0.992), ("latency_ms", 0.64)]
    raw_meas = json.dumps({"primary": {"se": 3.45}, "auxiliary": {"bler": 0.08}})
    evo_meas = numeric_items({"commit": "abc", "number": 1, "measurement": raw_meas})
    assert [(m["id"], m["value"]) for m in evo_meas] == [("se", 3.45), ("bler", 0.08)]

    # have_canvas omits unchanged process_canvas SVG on polling ticks
    base, _ = server
    status, first = _get(f"{base}/api/run?run_id=r-1")
    assert status == 200 and first["process_canvas"]["svg_html"].startswith("<svg")
    sig = first["process_canvas"]["canvas_sig"]
    assert sig
    status2, second = _get(f"{base}/api/run?run_id=r-1&have_canvas={sig}")
    assert status2 == 200
    assert second["process_canvas"]["unchanged"] is True and second["process_canvas"]["svg_html"] is None
