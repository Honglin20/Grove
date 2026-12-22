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
