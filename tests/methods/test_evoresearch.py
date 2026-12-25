"""Behavioral checks on Grove public events. No model requests and no timers."""

import importlib
import json
import runpy
from pathlib import Path
from types import SimpleNamespace

import pytest

from grove.api import CommitInfo, Finish, Note, Resumed, Started, TaskDone, TaskError, TaskFailed, TaskView
from grove.plot.validator import PanelValidator
from grove.runtime.loader import load_method

ROOT = Path(__file__).resolve().parents[2]
METHOD = ROOT / "methods" / "evoresearch"
EXAMPLE = ROOT / "examples" / "evoresearch"
BASE = "a" * 40


def read_json(path):
    return json.loads(path.read_text(encoding="utf-8"))


def proposal(name, parent=None):
    return {"action": "launch_worker", "parent_worker_id": parent, "description": name, "assignment": f"Try {name}"}


class Loop:
    def __init__(self, project, max_proposals=8):
        loaded = load_method(ROOT, "evoresearch")
        self.method = loaded.method_cls()
        self.inputs = loaded.validate_inputs({})
        self.paths = SimpleNamespace(method_dir=METHOD, project_dir=project)
        self.state = {}
        self.wall_seconds = 0
        self.seq = 0
        self.logs = []
        self.log = self.logs.append
        self.module = loaded.method_cls.__module__.rsplit(".", 1)[0]
        self.runner = importlib.import_module(self.module + ".experiment")
        self.scoring = importlib.import_module(self.module + ".measurements")
        self.limits = self.runner.limits((EXAMPLE / "research.md").read_text(encoding="utf-8"))
        self.limits.update(max_proposals=max_proposals, max_concurrent_workers=3)
        self.baselines = []
        self.set_baseline = lambda label, metrics, task_id=None: self.baselines.append((label, metrics, task_id))
        (prep,) = self.send(Started())
        (self.research,) = self.done(
            prep,
            {
                "root": BASE,
                "spec": read_json(EXAMPLE / "research_spec.json"),
                "baseline": read_json(EXAMPLE / "baseline" / "result.json"),
                "limits": self.limits,
                "fixed": ["evaluator.py"],
            },
        )

    def publish(self, panels):
        _, issues = PanelValidator().validate_panels(panels)
        assert not issues, issues
        self.panels = {panel["id"]: panel["data"] for panel in panels}

    def headline(self, text, notify=False):
        self.logs.append(text)

    def send(self, event):
        actions = self.method.on_event(self, event)
        self.state = json.loads(json.dumps(self.state, allow_nan=False))
        return actions

    def event(self, task, value, *, summary="handoff", commit=None, dispatch=1, failed=False):
        self.seq += 1
        directory = self.paths.project_dir / f"task-{self.seq}"
        directory.mkdir()
        view = TaskView(
            id=directory.name,
            name=task.name,
            kind=task.kind,
            status="failed" if failed else "done",
            dir=directory,
            role=task.role,
            meta=task.meta,
            dispatch=dispatch,
        )
        if failed:
            return TaskFailed(view, TaskError("exit", "failure"), output_json=value)
        if task.role:
            (directory / task.deliverables[0]).write_text(json.dumps({"dispatch": dispatch, **value}), encoding="utf-8")
        return TaskDone(view, summary=summary, output_json={} if task.role else value, commit=commit)

    def done(self, *args, **kwargs):
        return self.send(self.event(*args, **kwargs))

    def review(self, task, sha, summary="handoff", base=BASE, **extra):
        (review,) = self.done(
            task, {"action": "request_review", **extra}, commit=CommitInfo(base, sha), summary=summary
        )
        return review

    def approve(self, review):
        (task,) = self.done(
            review, {"commit": review.meta["commit"], "decision": "approved", "findings": "verified"}
        )
        return task

    def approve_actions(self, review):
        return self.done(
            review, {"commit": review.meta["commit"], "decision": "approved", "findings": "verified"}
        )

    def measured(self, task, value):
        return self.done(
            task,
            {
                "number": task.meta["number"],
                "commit": task.meta["commit"],
                "measurement": json.dumps({"primary": {"mse": value}, "auxiliary": {}}),
            },
        )


@pytest.fixture
def loop(tmp_path):
    return Loop(tmp_path)


def test_archived_prompt_adaptations():
    adapter = runpy.run_path(str(ROOT / "tools" / "adapt_evoresearch.py"))
    for name in adapter["ROLES"]:
        prompt = (METHOD / "agents" / f"{name}.md").read_text(encoding="utf-8")
        assert prompt == adapter["render"](name)
        assert "grove_done" in prompt and "dispatch" in prompt
        for pi_tool in (
            "stop_worker",
            "request_review()",
            "complete_worker(",
            "get_worker",
            "list_workers",
            "git reset",
        ):
            assert pi_tool not in prompt
    assert "Preserve hypotheses, uncertainty" in adapter["render"]("researcher")


def test_capacity_replay_concurrent_messages_and_abandonment(loop):
    loop.state["limits"]["max_concurrent_workers"] = 2
    event = loop.event(loop.research, {"actions": [proposal("one"), proposal("two"), proposal("three")]})
    one, two, refresh = loop.send(event)
    assert loop.send(event) == []
    assert "capacity full" in refresh.brief
    assert len(loop.state["workers"]) == 2
    assert loop.send(Note("watch variability")) == []
    assert loop.send(Resumed(after=10)) == []
    for task in (two, one):
        (archive,) = loop.done(task, {"action": "complete_worker", "status": "abandoned", "report": "costly"})
        assert loop.done(archive, {"status": "abandoned"}) == []
    (again,) = loop.done(refresh, {"mode": "wait"})
    assert "watch variability" in again.brief and again.brief.count("costly") == 2
    (retry,) = loop.done(again, {"actions": [proposal("invalid", "W0001")]})
    assert "Parent must be completed" in retry.brief
    (finish,) = loop.done(retry, {"mode": "finish", "recommend": "baseline", "summary": "No useful changes"})
    assert isinstance(finish, Finish) and finish.task_id is None


def test_three_interleaved_memories_stale_dispatch_and_evaluation_queue(loop):
    one, two, three = loop.done(loop.research, {"actions": [proposal(k) for k in "ABC"]})
    old = loop.event(two, {"dispatch": 1, "action": "request_review"}, dispatch=2, summary="obsolete")
    (retry,) = loop.send(old)
    assert "stale dispatch" in retry.brief and "obsolete" not in retry.brief
    review_b = loop.review(retry, "b" * 40, "B-only", follow_up=True)
    assert loop.send(old) == []
    review_c = loop.review(three, "c" * 40, "C-only")
    review_a = loop.review(one, "d" * 40, "A-only")
    for review in (review_b, review_c, review_a):
        assert "-only" not in review.brief
    (bad,) = loop.done(review_b, {"commit": "c" * 40, "decision": "approved", "findings": "wrong"})
    assert loop.state["workers"]["W0002"]["approved"] is None
    first = loop.approve(bad)
    assert first.kind == "script" and first.name == "evaluate"
    assert loop.approve_actions(review_a) == []
    assert loop.approve_actions(review_c) == []
    b2, second = loop.measured(first, 88.1)
    assert b2.meta["worker"] == "W0002" and second.meta["worker"] == "W0001"
    assert "B-only" in b2.brief and b2.brief.count("-only") == 1
    a2, third = loop.done(second, {"error": "timeout"}, failed=True)
    assert "timeout" in a2.brief and third.meta["worker"] == "W0003"
    assert "A-only" in a2.brief and a2.brief.count("-only") == 1
    (c2,) = loop.measured(third, "not a number")
    assert "expected" in c2.brief and not loop.state["workers"]["W0003"]["retained"]
    assert "C-only" in c2.brief and c2.brief.count("-only") == 1


def test_worse_parent_immediate_refill_before_other_worker_and_explorer(loop):
    one, two = loop.done(loop.research, {"actions": [proposal("A"), proposal("B")]})
    evaluation = loop.approve(loop.review(one, "d" * 40, summary="hold threads fixed", report="worse than baseline"))
    assert evaluation.kind == "script" and evaluation.name == "evaluate"
    (archive,) = loop.measured(evaluation, 12)
    assert archive.kind == "script" and archive.name == "archive"
    (research,) = loop.done(archive, {"status": "completed"})
    assert loop.state["workers"]["W0001"]["stage"] == "completed"
    assert loop.state["workers"][two.meta["worker"]]["stage"] == "implement"
    child, explorer = loop.done(
        research, {"actions": [proposal("C", "W0001"), {"action": "explore", "question": "why?"}]}
    )
    assert "hold threads fixed" in child.brief and "worse than baseline" in child.brief
    assert child.workdir["from"] == "task:" + loop.state["workers"]["W0001"]["code_task"]
    assert str(evaluation.meta["commit"]) in explorer.brief
    (next_turn,) = loop.done(explorer, {"findings": "noise dominated"})
    assert "noise dominated" in next_turn.brief


def test_proposal_deadline_rejects_late_actions_but_allows_review_and_repetition(loop):
    loop.state["limits"]["max_walltime"] = 5
    loop.wall_seconds = 4.99
    (one,) = loop.done(loop.research, {"actions": [proposal("A")]})
    (new,) = loop.send(Note("follow-up"))
    loop.wall_seconds = 5
    (late,) = loop.done(new, {"actions": [proposal("B")]})
    assert "budget exhausted" in late.brief
    assert loop.done(late, {"mode": "wait"}) == []
    run = loop.approve(loop.review(one, "b" * 40, follow_up=True))
    assert run.kind == "script" and run.name == "evaluate"
    (a,) = loop.measured(run, 88.1)
    for value in (None, 88.3):
        (run,) = loop.done(a, {"action": "evaluate"})
        (a,) = loop.measured(run, value) if value else loop.done(run, {"error": "exit 3"}, failed=True)
    (archive,) = loop.done(a, {"action": "complete_worker", "status": "completed", "report": "unstable"})
    (again,) = loop.done(archive, {"status": "completed"})
    result = loop.state["workers"]["W0001"]["result"]
    assert result["primary"]["mse"] == pytest.approx(88.2) and result["selected_runs"] == [1, 3]
    (finish,) = loop.done(again, {"mode": "finish", "recommend": "W0001", "summary": "uncertain"})
    assert finish.task_id == loop.state["workers"]["W0001"]["code_task"]


def test_review_required_per_commit_and_restored_checkpoint(loop):
    (one,) = loop.done(loop.research, {"actions": [proposal("A")]})
    first = loop.review(one, "b" * 40)
    (change,) = loop.done(
        first, {"commit": "b" * 40, "decision": "changes_requested", "findings": "restore evaluation"}
    )
    assert change.kind == "agent" and change.name == "implement" and "restore evaluation" in change.brief
    (revise,) = loop.done(change, {"action": "evaluate"})
    assert "request_review" in revise.brief
    run = loop.approve(loop.review(revise, "c" * 40, base="b" * 40, follow_up=True))
    assert run.kind == "script" and run.name == "evaluate"
    (decide,) = loop.measured(run, 90)
    (c,) = loop.done(decide, {"action": "revise"})
    review = loop.review(c, "d" * 40, base="c" * 40)
    assert loop.state["workers"]["W0001"]["approved"] is None
    (retry,) = loop.done(review, {}, failed=True)
    (error,) = loop.done(retry, {}, failed=True)
    assert "Review failed" in error.brief
    (denied,) = loop.done(error, {"action": "evaluate"})
    assert "before measuring" in denied.brief
    (restored,) = loop.done(denied, {"action": "rollback", "run": 1})
    (restored_run,) = loop.done(restored, {"action": "evaluate"})
    assert restored_run.meta["commit"] == "c" * 40 and restored_run.meta["number"] == 2


def test_upstream_schema_optional_observations_and_frontier(loop):
    spec = read_json(METHOD / "upstream" / "research_spec_example.json")
    scoring = loop.scoring
    scoring.check_spec(spec)
    header = (METHOD / "upstream" / "research_template.md").read_text(encoding="utf-8")
    assert loop.runner.limits(header)["max_parallel_evaluations"] == 8
    assert loop.runner.limits(header.replace("max_walltime: null", "max_walltime: 1h30min"))["max_walltime"] == 5400
    runs = [
        {
            "number": i,
            "metrics": {
                "primary": {"accuracy": 0.8, "fid": 5},
                "auxiliary": {
                    "latency_ms": i,
                    "weakest_class": "car",
                    "per_class_accuracy": {"car": 0.75},
                    "sampling_warnings": {},
                },
            },
        }
        for i in (1, 2)
    ]
    runs[1]["metrics"]["auxiliary"]["evaluation_note"] = "noisy"
    result = scoring.aggregate(spec, runs)
    aux = result["auxiliary"]
    assert aux["sampling_warnings"] == [{}, {}] and aux["evaluation_note"] == [None, "noisy"]
    assert aux["latency_ms"] == 1.5
    workers = {
        name: {"stage": "completed", "result": {"primary": {"accuracy": acc, "fid": fid}}}
        for name, acc, fid in [("A", 0.9, 5), ("B", 0.75, 4), ("C", 0.75, 6)]
    }
    assert scoring.frontier({"baseline": result, "spec": spec, "workers": workers}) == ["A", "B"]
    with pytest.raises(ValueError):
        scoring.aggregate(spec, runs[::-1])
    spec["metrics_schema"]["unsupported"] = True
    with pytest.raises(ValueError):
        scoring.check_spec(spec)


def test_proposal_quota_and_evaluation_profiles(loop):
    loop.state["limits"]["max_proposals"] = 1
    loop.inputs = {
        **loop.inputs,
        "profiles": {"repeat": ["--seeds", "5"]},
        "evaluator": ["python", "evaluator.py", "{profile}", "--output-dir", "{output_dir}"],
        "eval_resources": {"gpu": 1},
    }
    one, next_turn = loop.done(loop.research, {"actions": [proposal("first"), proposal("late")]})
    assert "budget exhausted" in next_turn.brief
    decision = loop.approve(loop.review(one, "b" * 40))
    (denied,) = loop.done(decision, {"action": "evaluate", "profile": "custom"})
    assert "allowed profiles" in denied.brief
    (run,) = loop.done(denied, {"action": "evaluate", "profile": "repeat"})
    assert json.loads(run.env["EVORESEARCH_REQUEST"])["parameters"] == ["--seeds", "5"]
    assert run.resources["gpu"] == 1


def test_no_completion_without_current_measurement(loop):
    (one,) = loop.done(loop.research, {"actions": [proposal("A")]})
    run = loop.approve(loop.review(one, "b" * 40, follow_up=True))
    (again,) = loop.measured(run, 88.1)
    (revise,) = loop.done(again, {"action": "revise"})
    loop.inputs = {**loop.inputs, "profiles": {"quick": []}}
    second = loop.approve(loop.review(revise, "c" * 40, base="b" * 40, follow_up=True))
    (denied,) = loop.done(second, {"action": "complete_worker", "status": "completed", "report": "previous score"})
    assert "No retained successful run" in denied.brief
    (run,) = loop.done(denied, {"action": "evaluate", "profile": "quick"})
    (another,) = loop.measured(run, 90)
    loop.done(another, {"action": "complete_worker", "status": "completed", "report": "current version"})
    w = loop.state["workers"]["W0001"]
    assert w["pending"]["result"]["selected_runs"] == [2]
    assert len(w["runs"]) == 2


def test_ac_e1_e2_e3_zero_redundant_decide_subagents(loop):
    """AC-E1..AC-E3: approved -> evaluate directly (0 decide); changes_requested -> implement directly (0 decide);
    single-pass successful evaluate auto-completes via archive script with <= 2 Worker/Reviewer agent dispatches."""
    (impl1,) = loop.done(loop.research, {"actions": [proposal("FastGate")]})
    assert impl1.kind == "agent" and impl1.name == "implement"

    # AC-E2: changes_requested returns Worker(implement) directly with 0 intermediate decide turn
    rev1 = loop.review(impl1, "b" * 40, summary="drafted gate")
    (impl2,) = loop.done(rev1, {"commit": "b" * 40, "decision": "changes_requested", "findings": "fix shape"})
    assert impl2.kind == "agent" and impl2.name == "implement" and "fix shape" in impl2.brief

    # AC-E1: approved returns script Task(name="evaluate") directly with 0 intermediate decide turn
    rev2 = loop.review(impl2, "c" * 40, base="b" * 40, summary="fixed gate shape", report="Halved gate parameters")
    eval_task = loop.approve(rev2)
    assert eval_task.kind == "script" and eval_task.name == "evaluate"

    # AC-E3: successful single-pass evaluation emits archive script (0 decide LLM turns) and writes report.md
    (archive_task,) = loop.measured(eval_task, 4.2)
    assert archive_task.kind == "script" and archive_task.name == "archive"
    req = json.loads(archive_task.env["EVORESEARCH_REQUEST"])
    assert "Halved gate parameters" in req["report_text"] and "mse=4.2" in req["report_text"]
    (next_researcher,) = loop.done(archive_task, {"status": "completed"})
    w = loop.state["workers"]["W0001"]
    assert w["stage"] == "completed"
    assert w["result"]["primary"]["mse"] == pytest.approx(4.2)
    assert "Halved gate parameters" in w["report"] and "mse=4.2" in w["report"]
    assert next_researcher.kind == "agent" and next_researcher.role == "researcher"


# ---------- WP10: the start point as the baseline, what each node measured, progress ----------


def _cards(loop):
    return {node["id"]: node for node in loop.panels["population"]["nodes"]}


def _items(loop):
    return {item["id"]: item for item in loop.panels["research"]["items"]}


def _readings(node):
    return [(metric["id"], metric["value"], metric["direction"]) for metric in node.get("metrics", [])]


def _work_on(loop, name):
    """Take one proposal from the researcher's word to its running evaluation."""
    (one,) = loop.done(loop.research, {"actions": [proposal(name)]})
    run = loop.approve(loop.review(one, "d" * 40))
    return one, run


def test_the_start_point_is_reported_as_the_baseline(loop):
    # What the prepare task brought: what was measured of the starting code before the run, once
    assert loop.baselines == [("基线：起始代码", {"mse": 6.8}, "task-1")]


def test_nodes_carry_what_they_measured(loop):
    (one, two) = loop.done(loop.research, {"actions": [proposal("A"), proposal("B")]})
    run = loop.approve(loop.review(one, "d" * 40))
    cards = _cards(loop)
    # The starting code carries what was measured of it; a proposal still being worked on says nothing
    assert _readings(cards["baseline"]) == [("mse", 6.8, "min")]
    assert "metrics" not in cards[one.meta["worker"]] and "metrics" not in cards[two.meta["worker"]]
    (archive,) = loop.measured(run, 5.5)
    loop.done(archive, {"status": "completed"})
    cards = _cards(loop)
    assert _readings(cards[one.meta["worker"]]) == [("mse", 5.5, "min")]
    assert "metrics" not in cards[two.meta["worker"]]


def test_what_a_node_says_of_itself_is_text_not_its_readings(loop):
    """A10.7 (2026-12-24). A node's ``summary`` used to be its readings as Python writes a dict
    (``{'mse': 5.5}``); what it says of itself is text now, and its readings are its ``metrics``."""
    (one, _two) = loop.done(loop.research, {"actions": [proposal("A"), proposal("B")]})
    run = loop.approve(loop.review(one, "d" * 40))
    (archive,) = loop.measured(run, 5.5)
    loop.done(archive, {"status": "completed"})
    for card in _cards(loop).values():
        assert not card["summary"].startswith("{"), card["summary"]
    assert _readings(_cards(loop)[one.meta["worker"]]) == [("mse", 5.5, "min")]


def test_progress_is_counted_in_the_methods_own_units(loop):
    items = _items(loop)
    assert items["proposals"] == {
        "id": "proposals",
        "caption": "提案进度",
        "value": 0,
        "total": 8,
        "unit": "个提案",
        "progress": True,
        "compare": "已完成 0 个 · 在研 0 个",
        "pin": True,
    }
    assert "任务" not in json.dumps(items, ensure_ascii=False)
    # The best is declared the best, and is nobody's while no proposal has passed the baseline
    assert items["best"]["best"] is True and items["best"]["value"] == "—"
    assert items["best"]["compare"] == "尚无提案超过基线"
    assert items["frontier"]["value"] == "baseline"
    _, run = _work_on(loop, "A")
    assert _items(loop)["proposals"]["compare"] == "已完成 0 个 · 在研 1 个"
    (archive,) = loop.measured(run, 5.5)
    loop.done(archive, {"status": "completed"})
    after = _items(loop)
    assert (after["proposals"]["value"], after["proposals"]["compare"]) == (1, "已完成 1 个 · 在研 0 个")
    assert (after["best"]["value"], after["best"]["compare"]) == (5.5, "W0001 · 比基线低 1.3")


def test_without_a_quota_the_progress_says_how_many_not_out_of_how_many(tmp_path):
    loop = Loop(tmp_path, max_proposals=None)
    assert "total" not in _items(loop)["proposals"]


def test_multi_primary_spec_pins_lead_best_with_companion_metrics():
    loaded = load_method(ROOT, "evoresearch")
    pkg = loaded.method_cls.__module__.rsplit(".", 1)[0]
    panels_mod = importlib.import_module(f"{pkg}.panels")

    state = {
        "baseline": {"primary": {"throughput": 3.0, "reliability": 0.90}, "auxiliary": {}},
        "spec": {"directions": {"throughput": "max", "reliability": "max"}},
        "workers": {
            "W0001": {
                "stage": "completed",
                "result": {"primary": {"throughput": 3.45, "reliability": 0.92}, "auxiliary": {}},
            }
        },
    }
    best = panels_mod._best(state, front=["W0001"])
    assert best is not None
    assert best["best"] is True and best["metric"] == "throughput" and best["value"] == 3.45
    assert "W0001" in best["compare"] and "reliability=0.92" in best["compare"]
