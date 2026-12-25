"""Protocol, budgeting, verification, and selection invariants for the Genesis NAS method."""

import importlib
import json
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml

from grove.api import Attention, CommitInfo, Finish, Note, Resumed, Started, TaskDone, TaskError, TaskFailed, TaskView
from grove.plot.validator import PanelValidator
from grove.runtime.loader import load_method

ROOT = Path(__file__).resolve().parents[2]
BASE = "a" * 40


def delegate(*paths, role="executor"):
    return {"action": "delegate", "children": [{"role": role, "scope": p, "objective": "improve"} for p in paths]}


def probe(sha=BASE, **overrides):
    return {
        "commit": sha,
        "metrics": {"params": 3, "proxy_score": 0.7, **overrides},
        "contexts": {"model/CONTEXT.md": "v1"},
    }


class Simulation:
    def __init__(self, tmp, **overrides):
        method = load_method(ROOT, "genesis_nas")
        self.flow = method.method_cls()
        self.pkg = method.method_cls.__module__.rsplit(".", 1)[0]
        config = yaml.safe_load((ROOT / "examples/genesis-nas/grove.yml").read_text(encoding="utf-8"))
        self.inputs = method.validate_inputs({**config["inputs"], "max_rounds": 1, **overrides})
        self.paths = SimpleNamespace(project_dir=tmp, method_dir=ROOT / "methods/genesis_nas")
        self.state = {}
        self.logs = []
        self.log = self.logs.append
        self.i = 0

    def publish(self, panels):
        _, issues = PanelValidator().validate_panels(panels)
        assert not issues
        self.panels = {p["id"]: p["data"] for p in panels}

    def headline(self, message, notify):
        assert message and notify

    def send(self, event):
        out = self.flow.on_event(self, event)
        self.state = json.loads(json.dumps(self.state, allow_nan=False))
        return out

    def event(self, task, data, commit=None, failed=False):
        self.i += 1
        td = self.paths.project_dir / f"t-{self.i}"
        td.mkdir()
        view = TaskView(
            id=td.name,
            name=task.name,
            kind=task.kind,
            status="failed" if failed else "done",
            dir=td,
            role=task.role,
            meta=task.meta,
            dispatch=1,
        )
        if failed:
            return TaskFailed(view, TaskError("exit", "failed"), output_json=data)
        if task.role:
            (td / "decision.json").write_text(json.dumps({"dispatch": 1, **data}), encoding="utf-8")
        return TaskDone(view, output_json={} if task.role else data, commit=commit)

    def done(self, *args, **kwargs):
        return self.send(self.event(*args, **kwargs))

    def start(self):
        (baseline,) = self.send(Started())
        (following,) = self.done(baseline, probe())
        if self.inputs["train_cmd"]:
            (following,) = self.done(following, {"commit": BASE, "metrics": {"accuracy": 0.5}})
        return following


def test_recursive_limits_and_dispatch_rejection(tmp_path):
    sim = Simulation(tmp_path, max_depth=1, max_retries=2)
    plan = sim.start()
    event = sim.event(plan, {"dispatch": 0, **delegate("model/a")})
    (retry,) = sim.send(event)
    assert "obsolete dispatch" in retry.brief
    assert sim.send(event) == []
    (last,) = sim.done(retry, delegate("model/a", role="manager"))
    assert "descend" in last.brief
    (finish,) = sim.done(last, delegate("model/encoder", "model/encoder/block"))
    assert isinstance(finish, Finish) and finish.task_id is None
    assert "overlap" in sim.state["history"][-1]["outcome"]
    assert sim.state["allocated"] == 1


@pytest.mark.parametrize(
    "scope",
    [
        ".",
        "../model",
        "model/../head",
        "modelX",
        "model/.git",
        "C:/model",
        "model//encoder",
        "model\\head",
        "model/frozen/layer",
        "model/head/",
    ],
)
def test_invalid_scopes_never_get_a_worktree(tmp_path, scope):
    sim = Simulation(tmp_path, fixed_paths=["model/frozen"])
    (retry,) = sim.done(sim.start(), delegate(scope))
    assert retry.name == "plan" and retry.workdir is None and sim.state["allocated"] == 1


def test_failed_sibling_waits_and_replans_on_prior_version(tmp_path):
    sim = Simulation(tmp_path)
    a, b = sim.done(sim.start(), delegate("model/a", "model/b"))
    assert sim.done(b, {"action": "blocked", "report": "incompatible"}) == []
    assert sim.send(Note("keep the interface")) == []
    assert sim.send(Resumed(after=5)) == []
    (check,) = sim.done(a, {"action": "submit", "report": "changed"}, CommitInfo(BASE, "b" * 40))
    (retry,) = sim.done(check, {"commit": "b" * 40, "metrics": {"ok": True}})
    assert retry.name == "plan" and "incompatible" in retry.brief and "keep the interface" in retry.brief
    assert json.loads(retry.brief)["base"] == BASE
    assert sim.state["current"]["commit"] == BASE


def test_local_retry_guard_and_node_budget(tmp_path):
    sim = Simulation(tmp_path, max_nodes=2, max_retries=1)
    (ex,) = sim.done(sim.start(), delegate("model/head"))
    (check,) = sim.done(ex, {"action": "submit", "report": "one"}, CommitInfo(BASE, "b" * 40))
    (retry,) = sim.done(check, {"error": "out of bounds"}, failed=True)
    assert "out of bounds" in retry.brief and retry.workdir["from"] == BASE
    (check,) = sim.done(retry, {"action": "submit", "report": "two"}, CommitInfo(BASE, "c" * 40))
    (finish,) = sim.done(check, {"commit": "c" * 40, "metrics": {"ok": False}})
    assert isinstance(finish, Finish)
    assert "budget" in sim.state["history"][-1]["outcome"]


def _review(sim):
    (ex,) = sim.done(sim.start(), delegate("model/head"))
    (check,) = sim.done(ex, {"action": "submit", "report": "init"}, CommitInfo(BASE, "b" * 40))
    (compose,) = sim.done(check, {"commit": "b" * 40, "metrics": {"ok": True}})
    (combined,) = sim.done(compose, {"commit": "c" * 40, "files": ["model/head/linear.py"]})
    (review,) = sim.done(combined, {"commit": "c" * 40, "metrics": {"ok": True}})
    return review


def test_manager_cannot_change_code_during_acceptance(tmp_path):
    sim = Simulation(tmp_path)
    review = _review(sim)
    (retry,) = sim.done(
        review,
        {"action": "accept", "reason": "looks good"},
        CommitInfo("c" * 40, "d" * 40, changed_files=("model/head/linear.py",)),
    )
    assert retry.name == "plan" and "local contract" in retry.brief
    assert sim.state["current"]["commit"] == BASE


def test_probe_gate_suppresses_training_and_preserves_context(tmp_path):
    sim = Simulation(tmp_path, max_latency_ms=0, proxy_threshold=0.5, train_resources={"gpu": 1})
    review = _review(sim)
    (candidate,) = sim.done(review, {"action": "accept", "reason": "ready"}, CommitInfo("c" * 40, "d" * 40))
    assert candidate.name == "probe" and candidate.workdir["from"] == "d" * 40
    (finish,) = sim.done(candidate, {**probe("d" * 40, params=30), "contexts": {"model/CONTEXT.md": "bad"}})
    assert isinstance(finish, Finish) and finish.task_id is None
    assert sim.state["contexts"]["model/CONTEXT.md"] == "v1"
    assert "params" in sim.state["history"][-1]["outcome"]


def test_failure_resume_and_reject_malformed_train(tmp_path):
    sim = Simulation(tmp_path, train_resources={"gpu": 1})
    (baseline,) = sim.send(Started())
    (attention,) = sim.done(baseline, {"error": "bad environment"}, failed=True)
    assert isinstance(attention, Attention)
    (retry,) = sim.send(Resumed(12))
    (train,) = sim.done(retry, probe())
    assert train.resources["gpu"] == 1
    (attention,) = sim.done(train, {"commit": BASE, "metrics": {"accuracy": True}})
    assert isinstance(attention, Attention) and not sim.state["front"]
    (again,) = sim.send(Resumed(3))
    assert again.name == "train" and again.workdir["from"] == BASE


def test_probe_only_pareto_retains_tradeoffs(tmp_path):
    sim = Simulation(tmp_path, train_cmd=[])
    review = _review(sim)
    (candidate,) = sim.done(review, {"action": "accept", "reason": "measured"}, CommitInfo("c" * 40, "d" * 40))
    (finish,) = sim.done(candidate, probe("d" * 40, params=4, proxy_score=0.8))
    assert [p["scores"] for p in sim.state["front"]] == [[0.7, 3], [0.8, 4]]
    assert finish.task_id == sim.state["front"][1]["task"]
    contracts = importlib.import_module(sim.pkg + ".contracts")
    assert not contracts.admit(sim.inputs, sim.state, {"scores": [0.8, 4]})
    assert not contracts.admit(sim.inputs, sim.state, {"scores": [0.6, 4]})
    assert contracts.admit(sim.inputs, sim.state, {"scores": [0.9, 2]})
    assert len(sim.state["front"]) == 1


def test_real_git_rejects_rename_out_of_scope_and_frozen_file(tmp_path, monkeypatch):
    sim = Simulation(tmp_path)
    runner = importlib.import_module(sim.pkg + ".runner")
    monkeypatch.chdir(tmp_path)

    def git(*args):
        return subprocess.check_output(
            ["git", "-c", "user.name=Grove", "-c", "user.email=tests@example.invalid", *args], cwd=tmp_path, text=True
        ).strip()

    git("init", "-q")
    Path("model").mkdir()
    Path("score.py").write_text("pass")
    git("add", ".")
    git("commit", "-qm", "base")
    base = git("rev-parse", "HEAD")
    git("mv", "score.py", "model/score.py")
    git("commit", "-qm", "renamed")
    head = git("rev-parse", "HEAD")
    with pytest.raises(ValueError, match="Outside"):
        runner.verify(base, head, "model", [])
    with pytest.raises(ValueError, match="Frozen"):
        runner.verify(base, head, "model", ["model/score.py"])
    with pytest.raises(ValueError, match="Manager"):
        runner.confirm_review({"review_base": base, "commit": head, "scope": "model"})


def test_probe_only_uses_the_same_metric_across_all_rounds(tmp_path):
    sim = Simulation(tmp_path, train_cmd=[])
    review = _review(sim)
    (run,) = sim.done(review, {"action": "accept", "reason": "ready"}, CommitInfo("c" * 40, "d" * 40))
    (finish,) = sim.done(run, probe("d" * 40, accuracy=1.0, proxy_score=0.4))
    assert sim.state["score_source"] == "proxy_score"
    assert sim.state["history"][-1]["scores"] == [0.4, 3]
    assert finish.task_id is None and sim.state["current"]["commit"] == BASE


def test_invalid_configuration_stops_before_starting_jobs(tmp_path):
    sim = Simulation(tmp_path, max_nodes=1)
    (finish,) = sim.send(Started())
    assert finish.reason == "invalid_config" and not sim.state


def test_training_over_budget_rejects_without_updating_version(tmp_path):
    sim = Simulation(tmp_path)
    review = _review(sim)
    (run,) = sim.done(review, {"action": "accept", "reason": "ready"}, CommitInfo("c" * 40, "d" * 40))
    (train,) = sim.done(run, {**probe("d" * 40), "contexts": {"model/CONTEXT.md": "unaccepted"}})
    (finish,) = sim.done(train, {"commit": "d" * 40, "metrics": {"accuracy": 1.0, "params": 99}})
    assert finish.task_id is None and sim.state["current"]["commit"] == BASE
    assert sim.state["contexts"] == {"model/CONTEXT.md": "v1"}
    assert "violates" in sim.state["history"][-1]["outcome"]


def test_revise_keeps_audit_and_returns_to_original_base(tmp_path):
    sim = Simulation(tmp_path)
    review = _review(sim)
    (plan,) = sim.done(review, {"action": "revise", "reason": "align the bias"})
    assert "align the bias" in plan.brief and json.loads(plan.brief)["prior_children"]
    (child,) = sim.done(plan, delegate("model/head"))
    assert child.workdir["from"] == BASE and child.meta["node"] != "N0003"


def _propose(sim, *goals):
    order = sim.start()
    assert order.name == "propose"
    return sim.done(order, {"action": "propose", "hypotheses": list(goals)})


def _screen(sim, plan, label, score, file=None):
    sha = label * 40
    if plan.name == "plan":
        (ex,) = sim.done(plan, delegate("model/head"))
        assert ex.meta["experiment"] == plan.meta["node"]
        (check,) = sim.done(ex, {"action": "submit", "report": "done"}, CommitInfo(BASE, sha))
        (compose,) = sim.done(check, {"commit": sha, "metrics": {"ok": True}})
    else:
        compose = plan
    assert compose.name == "compose"
    (check,) = sim.done(compose, {"commit": sha, "files": [file or f"model/head/{label}.py"]})
    (review,) = sim.done(check, {"commit": sha, "metrics": {"ok": True}})
    (short,) = sim.done(review, {"action": "accept", "reason": "valid"}, CommitInfo(sha, sha))
    assert short.name == "probe" and short.workdir["from"] == sha
    return sim.done(short, {**probe(sha, proxy_score=score), "contexts": {"model/CONTEXT.md": label}})


def _pair(sim):
    a, b = _propose(sim, "A", "B")
    assert _screen(sim, b, "c", 0.8) == []
    assert sim.state["current"]["commit"] == BASE
    (select,) = _screen(sim, a, "b", 0.9)
    assert select.name == "select"
    ids = [item["id"] for item in json.loads(select.brief)["singles"]]
    return select, {"action": "combine", "sources": ids, "reason": "complementary"}


@pytest.mark.parametrize("mode", ["lower_score", "same_score", "compose_failed", "review_rejected", "skip"])
def test_research_combination_cannot_displace_better_single(tmp_path, mode):
    sim = Simulation(tmp_path, mode="research")
    select, decision = _pair(sim)
    if mode == "skip":
        (train,) = sim.done(select, {"action": "skip", "reason": "not complementary"})
    else:
        (combo,) = sim.done(select, decision)
        assert json.loads(combo.env["GENESIS_REQUEST"])["combination"]
        if mode == "compose_failed":
            (train,) = sim.done(combo, {"error": "conflict"}, failed=True)
        elif mode == "review_rejected":
            (check,) = sim.done(combo, {"commit": "d" * 40, "files": ["model/head/d.py"]})
            (review,) = sim.done(check, {"commit": "d" * 40, "metrics": {"ok": True}})
            (train,) = sim.done(review, {"action": "revise", "reason": "incompatible"})
        else:
            (train,) = _screen(sim, combo, "d", 0.9 if mode == "same_score" else 0.85)
    assert train.name == "train" and train.workdir["from"] == "b" * 40
    (finish,) = sim.done(train, {"commit": "b" * 40, "metrics": {"accuracy": 0.9}})
    assert finish.task_id == sim.state["current"]["task"]
    assert sim.state["contexts"]["model/CONTEXT.md"] == "b"
    nodes = sorted(sim.panels["tree"]["nodes"], key=lambda n: n["order"])
    assert [n["id"] for n in nodes[1:3]] == decision["sources"]
    assert nodes[1]["ref"] == {"meta": {"experiment": decision["sources"][0]}}
    assert nodes[2]["state"] == "done" and nodes[2]["outcome"] == "rejected"
    if mode != "skip":
        assert nodes[-1]["insp"] == decision["sources"]
        assert nodes[-1]["state"] == ("failed" if mode == "compose_failed" else "done")


def test_research_full_reversal_retains_main_and_archives_tradeoff(tmp_path):
    sim = Simulation(tmp_path, mode="research", max_rounds=2, try_combination=False, train_top_k=2)
    a, b = _propose(sim, "A", "B")
    assert _screen(sim, a, "b", 0.9) == []
    first, second = _screen(sim, b, "c", 0.8)
    assert sim.done(second, {"commit": "c" * 40, "metrics": {"accuracy": 0.45, "params": 2}}) == []
    assert sim.state["current"]["commit"] == BASE and len(sim.state["front"]) == 1
    (next_round,) = sim.done(first, {"commit": "b" * 40, "metrics": {"accuracy": 0.4}})
    data = json.loads(next_round.brief)
    assert data["base"] == BASE and data["contracts"]["model/CONTEXT.md"] == "v1"
    assert [h["stage"] for h in sim.state["history"]] == ["accepted", "rejected", "archived"]
    cards = sim.panels["tree"]["nodes"]
    assert [n["id"] for n in cards if n["lane"] == "main"] == [sim.state["baseline"]]
    assert {n["lane"] for n in cards} == {"above", "main", "below"}
    assert len(data["frontier"]) == 2
    (finish,) = sim.done(next_round, {"action": "stop", "reason": "done"})
    assert finish.task_id is None and sim.state["best"] == sim.state["baseline"]


def test_combination_compares_against_best_eligible_single_even_if_not_a_source(tmp_path):
    sim = Simulation(tmp_path, mode="research")
    a, b, c = _propose(sim, "A", "B", "C")
    assert _screen(sim, a, "b", 0.7) == []
    assert _screen(sim, c, "d", 0.95) == []
    (select,) = _screen(sim, b, "c", 0.8)
    pair = [a.meta["node"], b.meta["node"]]
    (combo,) = sim.done(select, {"action": "combine", "sources": pair, "reason": "A complements B"})
    (train,) = _screen(sim, combo, "e", 0.9)
    assert train.meta["node"] == c.meta["node"]
    node = next(n for n in sim.panels["tree"]["nodes"] if n["id"] == combo.meta["node"])
    assert node["insp"] == pair and "比最佳单项 -0.05" in node["summary"]
    table = sim.panels["models"]
    row = dict(zip(table["columns"], table["rows"][-1], strict=True))
    assert row["短训相对主干"] == pytest.approx(0.2)
    assert row["组合相对最佳单项"] == pytest.approx(-0.05)


def test_research_parallel_training_order_does_not_change_winner(tmp_path):
    sim = Simulation(tmp_path, mode="research", train_top_k=2, primary_direction="min")
    select, decision = _pair(sim)
    (combo,) = sim.done(select, decision)
    first, second = _screen(sim, combo, "d", 0.95)
    assert first.workdir["from"] == "d" * 40 and second.workdir["from"] == "b" * 40
    assert sim.done(second, {"commit": "b" * 40, "metrics": {"accuracy": 0.3}}) == []
    assert sim.state["current"]["commit"] == BASE
    (finish,) = sim.done(first, {"commit": "d" * 40, "metrics": {"accuracy": 0.4}})
    assert finish.task_id == sim.state["current"]["task"] and sim.state["current"]["commit"] == "b" * 40


def test_research_overlapping_alternatives_are_independent_but_cannot_combine(tmp_path):
    sim = Simulation(tmp_path, mode="research", max_retries=1)
    a, b = _propose(sim, "A", "B")
    assert _screen(sim, a, "b", 0.9) == []
    (select,) = _screen(sim, b, "c", 0.95, file="model/head/b.py")
    ids = sim.state["experiments"]
    (retry,) = sim.done(select, {"action": "combine", "sources": ids, "reason": "both"})
    assert "Conflicting files" in retry.brief
    (train,) = sim.done(retry, {"action": "combine", "sources": [ids[0], ids[0]], "reason": "bad"})
    assert train.name == "train" and train.workdir["from"] == "c" * 40
    (finish,) = sim.done(train, {"error": "training failed"}, failed=True)
    assert finish.task_id is None and sim.state["current"]["commit"] == BASE


def test_research_limits_and_sibling_isolation(tmp_path):
    sim = Simulation(tmp_path, mode="research", max_nodes=5, max_retries=1)
    (retry,) = _propose(sim, "A", "B", "C")
    assert json.loads(retry.brief)["max_branches"] == 2
    a, b = sim.done(retry, {"action": "propose", "hypotheses": ["A", "B"]})
    assert json.loads(a.brief)["remaining_nodes"] == json.loads(b.brief)["remaining_nodes"] == 1
    (again,) = sim.done(a, delegate("model/head", "model/encoder"))
    assert sim.done(again, {"action": "reject", "reason": "not viable"}) == []
    (train,) = _screen(sim, b, "c", 0.8)
    (finish,) = sim.done(train, {"commit": "c" * 40, "metrics": {"accuracy": 0.9, "params": 10}})
    assert finish.task_id is None and sim.state["allocated"] <= 5
    assert sim.state["current"]["commit"] == BASE


@pytest.mark.parametrize("bad", [{"train_cmd": []}, {"max_branches": 0}, {"train_top_k": 0}, {"max_nodes": 2}])
def test_research_rejects_missing_long_training_and_invalid_budgets(tmp_path, bad):
    sim = Simulation(tmp_path, mode="research", **bad)
    (finish,) = sim.send(Started())
    assert finish.reason == "invalid_config" and not sim.state


def test_research_shortlist_threshold_never_removes_full_control(tmp_path):
    sim = Simulation(tmp_path, mode="research", proxy_threshold=0.8)
    (a,) = _propose(sim, "change head")
    assert sim.state["current"]["scores"] == [0.5, 3]
    (finish,) = _screen(sim, a, "b", 0.75)
    assert finish.task_id is None and sim.state["current"]["commit"] == BASE
    assert "threshold" in sim.state["history"][-1]["outcome"]


def test_three_branches_wait_for_last_short_and_restart_on_promoted_base(tmp_path):
    sim = Simulation(tmp_path, mode="research", max_rounds=2, max_nodes=8)
    a, b, c = _propose(sim, "Attention", "Features", "FFN")
    assert _screen(sim, b, "c", 0.8) == []
    assert _screen(sim, a, "b", 0.9) == []
    (select,) = _screen(sim, c, "d", 0.7)
    ids = [n["id"] for n in json.loads(select.brief)["singles"]]
    assert ids == [t.meta["node"] for t in (a, b, c)]
    (combo,) = sim.done(select, {"action": "combine", "sources": ids[:2], "reason": "maybe complementary"})
    assert sim.state["allocated"] == 8
    (train,) = _screen(sim, combo, "e", 0.85)
    (next_round,) = sim.done(train, {"commit": "b" * 40, "metrics": {"accuracy": 0.9}})
    tasks = sim.done(next_round, {"action": "propose", "hypotheses": ["A2", "B2", "C2"]})
    assert len(tasks) == 3
    assert all(json.loads(t.brief)["base"] == "b" * 40 for t in tasks)
    assert all(sim.state["nodes"][t.meta["node"]]["ancestor"] == ids[0] for t in tasks)
    cards = {n["id"]: n for n in sim.panels["tree"]["nodes"]}
    assert cards[ids[0]]["lane"] == "main"
    assert cards[ids[1]]["lane"] == cards[combo.meta["node"]]["lane"] != "main"
    assert {cards[t.meta["node"]]["lane"] for t in tasks} == {"above", "below"}
    for t in tasks[:2]:
        assert sim.done(t, {"action": "reject", "reason": "no change"}) == []
    (finish,) = sim.done(tasks[2], {"action": "reject", "reason": "no change"})
    assert finish.task_id == sim.state["history"][1]["task"]


# ---------- WP10: the start point as the baseline, what each node measured, progress ----------


def _recording(sim):
    """Let the simulation record the baseline the method reports, as the engine's context does."""
    sim.baselines = []
    sim.set_baseline = lambda label, metrics, task_id=None: sim.baselines.append((label, metrics, task_id))
    return sim


def _cards(sim):
    return {node["id"]: node for node in sim.panels["tree"]["nodes"]}


def _readings(node):
    return [(metric["id"], metric["value"], metric["direction"]) for metric in node.get("metrics", [])]


def test_the_start_point_is_reported_as_the_baseline(tmp_path):
    sim = _recording(Simulation(tmp_path))
    (baseline,) = sim.send(Started())
    assert baseline.name == "probe" and sim.baselines == []
    (train,) = sim.done(baseline, probe(accuracy=0.9))
    # What the unchanged model measured is the baseline as soon as its probe is in ...
    assert sim.baselines == [("基线：未改动的代码", {"params": 3, "proxy_score": 0.7, "accuracy": 0.9}, f"t-{sim.i}")]
    sim.done(train, {"commit": BASE, "metrics": {"accuracy": 0.92}})
    # ... and its full training measurement takes the baseline's place
    assert len(sim.baselines) == 2
    assert sim.baselines[-1][1] == {"params": 3, "proxy_score": 0.7, "accuracy": 0.92}
    assert sim.baselines[-1][2] == f"t-{sim.i}"


def test_nodes_carry_what_they_measured(tmp_path):
    sim = Simulation(tmp_path)
    review = _review(sim)
    (candidate,) = sim.done(review, {"action": "accept", "reason": "ready"}, CommitInfo("c" * 40, "d" * 40))
    cards = _cards(sim)
    # Measured: the baseline, with what it is ranked by first; what it did not report is not listed
    [start] = [node for node in cards.values() if not node["parent"]]
    assert _readings(start) == [("accuracy", 0.5, "max"), ("params", 3, "min")]
    assert start["metrics"][0]["label"] == "accuracy" and "baseline" not in start["metrics"][0]
    # Not yet measured: the candidate on its way to the probe says nothing
    assert "metrics" not in cards[candidate.meta["node"]]
    probed = {**probe("d" * 40, params=4), "metrics": {"params": 4, "proxy_score": 0.8, "latency_us": 2500}}
    (train,) = sim.done(candidate, probed)
    sim.done(train, {"commit": "d" * 40, "metrics": {"accuracy": 0.6}})
    (measured,) = [node for node in _cards(sim).values() if node["id"] == candidate.meta["node"]]
    # The candidate's result: its training accuracy, its size, and a latency converted from what it printed
    assert _readings(measured) == [("accuracy", 0.6, "max"), ("params", 4, "min"), ("latency_ms", 2.5, "min")]
    assert measured["metrics"][2]["label"] == "latency_ms（由 latency_us 换算）"


def test_progress_is_counted_in_the_methods_own_units(tmp_path):
    sim = Simulation(tmp_path, max_rounds=2, max_nodes=6)
    plan = sim.start()
    items = {item["id"]: item for item in sim.panels["status"]["items"]}
    assert items["round"] == {
        "id": "round",
        "caption": "轮次进度",
        "value": 1,
        "total": 2,
        "unit": "轮",
        "progress": True,
        "compare": "第 1 轮，共 2 轮",
        "pin": True,
    }
    assert (items["nodes"]["progress"], items["nodes"]["value"], items["nodes"]["total"], items["nodes"]["unit"]) == (
        True,
        1,
        6,
        "个节点",
    )
    # The best is declared the best, and is nobody's until a model passes the baseline
    assert items["best"]["best"] is True and items["best"]["value"] == "—"
    assert items["best"]["compare"] == "尚无模型超过基线"
    assert "任务" not in json.dumps(items, ensure_ascii=False)
    sim.done(plan, delegate("model/a", "model/b"))
    after = {item["id"]: item for item in sim.panels["status"]["items"]}
    assert after["nodes"]["value"] == 3 and after["nodes"]["compare"] == "本轮已分配 3 个，共 6 个"


def test_screened_out_genesis_node_carries_measured_probe_metrics():
    loaded = load_method(ROOT, "genesis_nas")
    pkg = loaded.method_cls.__module__.rsplit(".", 1)[0]
    panels_mod = importlib.import_module(f"{pkg}.panels")

    cfg = {
        "primary_metric": "accuracy",
        "primary_direction": "max",
        "secondary_metric": "params",
        "secondary_direction": "min",
    }
    node = {
        "id": "E0002",
        "stage": "screened_out",
        "scores": None,
        "probe": {"proxy_score": 0.875, "params": 42000, "latency_ms": 0.91},
        "train": {},
    }
    metrics = panels_mod._metrics(cfg, {}, node)
    assert metrics is not None
    assert [(m["id"], m["value"], m["direction"]) for m in metrics] == [
        ("proxy_score", 0.875, "max"),
        ("params", 42000, "min"),
        ("latency_ms", 0.91, "min"),
    ]
