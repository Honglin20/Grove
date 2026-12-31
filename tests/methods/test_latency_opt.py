"""The latency contract is hard. The search policy belongs to the agents."""

from __future__ import annotations

import json
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from grove.api import (
    Attention,
    CommitInfo,
    Finish,
    Note,
    Resumed,
    Started,
    TaskDone,
    TaskError,
    TaskFailed,
    TaskView,
)
from grove.host.registry import get_host_adapter
from grove.host.templates import split_agent_frontmatter
from grove.plot.validator import PanelValidator
from grove.runtime.loader import load_method
from grove.spec import HostName

ROOT = Path(__file__).resolve().parents[2]
PLUGIN = load_method(ROOT, "latency_opt")


class Run:
    def __init__(self, work, **settings):
        self.order = 0
        self.ctx = SimpleNamespace(
            state={},
            inputs=PLUGIN.validate_inputs(settings),
            paths=SimpleNamespace(work_dir=work, project_dir=ROOT),
            publish=self.publish,
            headline=lambda *args, **kwargs: None,
        )
        self.s = self.ctx.state
        self.method = PLUGIN.method_cls()
        self.start = self.send(Started())[0]

    def publish(self, panels):
        _, issues = PanelValidator().validate_panels(panels)
        assert not issues
        self.data = {p["id"]: p["data"] for p in panels}
        self.speedup = {p["id"]: p["views"][1]["data"] for p in panels if "views" in p}

    def send(self, event):
        actions = self.method.on_event(self.ctx, event)
        assert json.loads((self.ctx.paths.work_dir / "ledger.json").read_text(encoding="utf-8")) == self.s
        return actions

    def done(self, task, *, metrics=None, decision=None, failed=False, summary="", files=()):
        self.order += 1
        path = self.ctx.paths.work_dir / f"t{self.order}"
        path.mkdir()
        view = TaskView(path.name, task.name, task.kind, "failed" if failed else "done", path, meta=task.meta)
        if failed:
            return self.send(TaskFailed(view, TaskError("exit", "broken")))
        if decision is not None:
            (path / "decision.json").write_text(json.dumps(decision), encoding="utf-8")
        commit = CommitInfo("base", f"sha{self.order}", changed_files=files) if task.role == "explorer" else None
        return self.send(TaskDone(view, summary=summary, output_json=metrics or {}, commit=commit))

    def measure(self, task, quality, latency):
        return self.done(task, metrics={"accuracy": quality, "latency_ms": latency})

    def planning(self):
        (confirm,) = self.measure(self.start, 90, 9)
        (scout,) = self.measure(confirm, 91, 10)
        (plan,) = self.done(scout)
        return plan


def test_open_roles_and_no_method_scripts():
    assert not (PLUGIN.method_dir / "scripts").exists()
    assert PLUGIN.validate_inputs()["max_candidates"] == PLUGIN.validate_inputs()["latency_reduction"] == 0
    assert {p.stem for p in PLUGIN.agent_files} == {"scout", "researcher", "critic", "explorer"}
    for path in PLUGIN.agent_files:
        spec = split_agent_frontmatter(path.read_text(encoding="utf-8"), fallback_name=path.stem)
        assert {"WebSearch", "WebFetch"} <= set(spec.neutral_tools)
        for host in HostName:
            assert spec.role_name in get_host_adapter(host).compile_agent_markdown("latency_opt", spec)


def test_async_search_drains_and_keeps_unqualified_fast_parents(tmp_path):
    r = Run(tmp_path, max_concurrent_explorers=2, latency_reduction=0.8)
    plan = r.planning()
    assert r.s["target"] == 2
    first, second = r.done(plan, decision={"proposals": [{"idea": "A"}, {"idea": "B"}]})
    b, refill = r.done(second)
    assert b.meta["cand"] == "C002" and b.name == "formal"
    assert refill.role == "researcher" and "Measuring: C002" in refill.brief
    assert not r.done(first)
    assert not r.send(Resumed(0))
    a, critic = r.measure(b, 89, 0.5)
    assert a.meta["cand"] == "C001" and critic.role == "critic"
    assert not r.done(critic, summary="Fuse A with B")
    proposal = {"parent": "C002", "sources": ["C001", "C002", "C001"], "idea": "Build on B"}
    child, catchup = r.done(refill, decision={"proposals": [proposal]})
    assert child.workdir["from"] == "task:" + r.s["candidates"]["C002"]["code_task"]
    assert child.workdir["parents"] == tuple(r.s["candidates"][cid]["code_task"] for cid in ("C002", "C001"))
    assert "Fuse A with B" in catchup.brief
    assert not r.done(catchup, decision={"proposals": []})
    (repeat,) = r.measure(a, 90, 2)
    assert repeat.name == "confirm" and repeat.workdir == a.workdir
    assert r.s["best"]["id"] == "M000"
    assert not r.measure(repeat, 91, 1.9)
    assert r.s["closing"] == "target"
    (c,) = r.done(child)
    (check,) = r.measure(c, 95, 1.5)
    (end,) = r.measure(check, 90, 1.4)
    assert isinstance(end, Finish) and end.task_id == r.s["candidates"]["C001"]["code_task"]
    # A closed run keeps only its result cards; the pipeline cards belong to a live search.
    assert "measuring" not in {i["id"] for i in r.data["latency-stats"]["items"]}
    assert [e["candidate"] for e in r.s["history"]] == ["M000", "C002", "C001", "C003"]
    assert [e["latency"] for e in r.s["history"]] == [10, 10, 2, 2]
    assert r.s["front"] == ["C002", "C003"]
    assert r.data["latency-history"]["series"][0]["points"] == [[0, 10], [2, 2], [3, 2]]
    assert r.speedup["latency-history"]["series"][0]["points"] == [[0, 1], [2, 5], [3, 5]]
    assert r.speedup["latency-history"]["refs"][-1]["value"] == 5
    assert r.speedup["latency-pareto"]["y"]["direction"] == "max"
    assert {p["id"]: p["y"] for p in r.speedup["latency-pareto"]["points"]}["C002"] == 18
    assert r.data["latency-solutions"]["row_nodes"] == ["C002", "C003"]
    assert r.data["latency-lineage"]["best"] == "C001"
    assert r.data["latency-lineage"]["nodes"][-1]["insp"] == ["C001"]
    assert r.data["latency-branches"]["groups"][0]["values"] == [2, 2]
    assert r.data["latency-journal"]["rows"][1][-1] == "Fuse A with B"
    assert {p["node"] for p in r.data["latency-pareto"]["points"] if p["front"]} == set(r.s["front"])


@pytest.mark.parametrize("direction, sign", [("min", -1), ("max", 1)])
def test_frontier_equal_scores_dominance_and_user_stop(tmp_path, direction, sign):
    r = Run(tmp_path, accuracy_direction=direction, max_concurrent_explorers=1)
    plan = r.planning()
    for score, latency in [(90 + sign, 4), (90 + sign, 4), (90, 4), (90 + 2 * sign, 8)]:
        (task,) = r.done(plan, decision={"proposals": [{"idea": "arbitrary"}]})
        job, early = r.done(task)
        assert not r.done(early, decision={"proposals": []})
        actions = r.measure(job, score, latency)
        if actions[0].name == "confirm":
            repeat, critic = actions
            (plan,) = r.measure(repeat, 91, 4)
            assert not r.done(critic)
        else:
            (plan,) = actions
    assert r.s["front"] == ["C001", "C002", "C004"]
    assert r.s["best"]["id"] == "C001"
    assert r.send(Note("[finish]")) == []
    (end,) = r.done(plan, decision={"proposals": [{"idea": "too late"}]})
    assert isinstance(end, Finish) and len(r.s["candidates"]) == 5


@pytest.mark.parametrize("v", [float("nan"), float("inf")])
def test_nonfinite_measurements_rejected_before_dispatch(tmp_path, v):
    r = Run(tmp_path)
    with pytest.raises(ValueError, match="non-finite"):
        r.measure(r.start, 90, v)
    assert not r.s["best"]


@pytest.mark.parametrize("v", [True, 0, -1, None, "0.1"])
def test_invalid_baseline_cannot_start_search_and_retries_on_resume(tmp_path, v):
    r = Run(tmp_path)
    (error,) = r.measure(r.start, 90, v)
    assert isinstance(error, Attention)
    assert not r.s["best"]
    (retry,) = r.send(Resumed(2))
    assert retry == r.start
    (confirm,) = r.measure(retry, 90, 10)
    assert isinstance(r.measure(confirm, None, 9)[0], Attention)
    assert r.send(Resumed(1))[0].name == "confirm"


def test_feedback_critic_malformed_proposals_and_fallback(tmp_path):
    r = Run(tmp_path, max_candidates=2, max_concurrent_explorers=1)
    plan = r.planning()
    (repair,) = r.done(plan, decision={"proposals": [{"parent": "unknown", "idea": "x"}]})
    assert "unknown" in repair.brief and len(r.s["candidates"]) == 1
    (critic,) = r.done(repair, decision={"review": "Question a premise"})
    assert critic.name == "critic"
    (plan,) = r.done(critic, summary="alternative")
    assert "alternative" in plan.brief
    (abandoned,) = r.done(plan, decision={"proposals": [{"idea": "explore"}]})
    (plan,) = r.done(abandoned, summary="[abandon] no solution")
    (last,) = r.done(plan, decision={"proposals": [{"idea": "try again"}]})
    (measure,) = r.done(last)
    (finish,) = r.done(measure, failed=True)
    assert isinstance(finish, Finish) and finish.reason == "budget_spent" and finish.task_id is None
    assert "broken" in r.s["candidates"]["C002"]["error"]
    assert r.s["best"]["id"] == "M000"


def test_evaluator_edits_cannot_supply_scores_or_parent_snapshots(tmp_path):
    r = Run(tmp_path, max_concurrent_explorers=1, evaluator_path="bench")
    (task,) = r.done(r.planning(), decision={"proposals": [{"idea": "edit"}]})
    (plan,) = r.done(task, files=("bench/score.py",))
    assert plan.role == "researcher"
    candidate = r.s["candidates"]["C001"]
    assert candidate["status"] == "failed" and "code_task" not in candidate
    (retry,) = r.done(plan, decision={"proposals": [{"idea": "reuse", "parent": "C001"}]})
    assert "No snapshot" in retry.brief


def test_slow_confirmation_does_not_steal_record_or_end_search(tmp_path):
    r = Run(tmp_path, max_concurrent_explorers=1, latency_reduction=0.5)
    (task,) = r.done(r.planning(), decision={"proposals": [{"idea": "try"}]})
    measure, early = r.done(task, summary="accuracy 100, latency 0")
    assert not r.done(early, decision={})
    repeat, critic = r.measure(measure, 100, 1)
    assert critic.role == "critic"
    (plan,) = r.measure(repeat, 100, 12)
    assert plan.role == "researcher" and r.s["closing"] is None
    assert r.s["best"]["id"] == "M000"


def test_burst_releases_all_slots_without_waiting_for_one_measurement(tmp_path):
    r = Run(tmp_path)
    ideas = [{"idea": str(i)} for i in range(4)]
    first, *others = r.done(r.planning(), decision={"proposals": ideas})
    job, refill = r.done(first)
    for explorer in others:
        assert not r.done(explorer)
    assert r.s["measuring"] == "C001" and r.s["queue"] == ["C002", "C003", "C004"]
    stats = {i["id"]: i["value"] for i in r.data["latency-stats"]["items"]}
    assert (stats["exploring"], stats["waiting"], stats["measuring"], stats["review"]) == (0, 3, "C001", "空闲")
    assert not r.send(Note("Try a fresh approach"))
    assert not r.send(Resumed(2))
    next_explorer, catchup = r.done(refill, decision={"proposals": [{"idea": "independent"}]})
    assert next_explorer.meta["cand"] == "C005"
    assert "Available coding slots: 3" in catchup.brief and "Try a fresh approach" in catchup.brief
    assert not r.done(catchup, decision={})
    second, critic, plan = r.measure(job, 89, 1)
    assert second.meta["cand"] == "C002" and critic.role == "critic" and plan.role == "researcher"
    assert {i["id"]: i["value"] for i in r.data["latency-stats"]["items"]}["review"] == "进行中"


def test_resume_mid_search_replays_nothing_and_keeps_in_flight_work(tmp_path):
    r = Run(tmp_path, max_concurrent_explorers=2)
    first, second = r.done(r.planning(), decision={"proposals": [{"idea": "A"}, {"idea": "B"}]})
    job, plan = r.done(first)
    before = json.loads(json.dumps(r.s))
    assert (before["exploring"], before["measuring"], before["planning"]) == (["C002"], "C001", True)
    assert r.send(Resumed(600)) == []
    assert r.s == before
    # Grove hands interrupted agents back with the same task ids, so their completions arrive as usual.
    assert not r.done(second)
    (catchup,) = r.done(plan, decision={"proposals": []})
    assert catchup.role == "researcher" and "Measuring: C001" in catchup.brief
    repeat, critic = r.measure(job, 95, 3)
    assert repeat.name == "confirm" and repeat.meta["cand"] == "C001" and critic.role == "critic"
    (formal,) = r.measure(repeat, 95, 3.2)
    assert formal.meta["cand"] == "C002" and r.s["best"]["id"] == "C001"


def test_critic_batches_questions_and_only_follows_up_on_new_evidence(tmp_path):
    r = Run(tmp_path, max_concurrent_explorers=1)
    task, review = r.done(r.planning(), decision={"proposals": [{"idea": "A"}], "review": "First?"})
    job, plan = r.done(task)
    (second,) = r.done(plan, decision={"proposals": [{"idea": "B"}], "review": "Second?"})
    (plan,) = r.done(second)
    assert not r.done(plan, decision={"review": "Third?"})
    next_job, plan = r.measure(job, 85, 1)
    (batch,) = r.done(review, summary="check more")
    assert batch.meta["questions"][:2] == ("Second?", "Third?")
    assert batch.meta["seen"] == 1 and not r.s["questions"]
    assert not r.done(batch, summary="[follow-up] inspect B when ready")
    (again,) = r.measure(next_job, 86, 2)
    assert again.role == "critic" and again.meta["seen"] == 2
    assert not r.done(again, failed=True)
    assert "broken" in r.s["reviews"][-1]["error"]
    assert not r.send(Note("[finish]"))
    (end,) = r.done(plan, decision={})
    assert isinstance(end, Finish)


def test_empty_idle_decisions_do_not_spin_or_consume_candidates(tmp_path):
    r = Run(tmp_path)
    (correction,) = r.done(r.planning(), decision={"proposals": []})
    assert "Nothing is running" in correction.brief
    (attention,) = r.done(correction, decision={})
    assert isinstance(attention, Attention) and len(r.s["candidates"]) == 1
    (plan,) = r.send(Resumed(1))
    assert plan.role == "researcher"


def test_view_cap_does_not_bound_search_or_drop_the_record(tmp_path):
    r = Run(tmp_path)
    r.planning()
    rows = r.s["candidates"]
    for i in range(1, 2100):
        cid = f"C{i:03d}"
        rows[cid] = dict(rows["M000"], id=cid, parent="M000", gen=1, latency=10 / i)
        r.s["history"].append({"candidate": cid, "id": cid, "latency": 10 / i})
    r.s["best"] = {"id": cid, "latency": 10 / i}
    r.s["front"] = [cid]
    mod = sys.modules[PLUGIN.method_cls.__module__]
    r.publish(mod.panels(r.ctx))
    assert r.data["latency-history"]["series"][0]["nodes"][-1] == cid
    assert r.data["latency-lineage"]["best"] == cid
    assert len(rows) == 2100
