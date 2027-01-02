"""Surrogate search: hard scoring and leakage guards, agent-owned research, background training with reviews."""

from __future__ import annotations

import itertools
import json
import math
import os
import random
import shutil
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from grove.api import Attention, CommitInfo, Finish, Note, Started, Task, TaskDone, TaskError, TaskFailed, TaskView
from grove.host.registry import get_host_adapter
from grove.host.templates import split_agent_frontmatter
from grove.plot.validator import PanelValidator
from grove.runtime.loader import load_method
from grove.spec import HostName

ROOT = Path(__file__).resolve().parents[2]
PLUGIN = load_method(ROOT, "surrogate")
EXAMPLE = ROOT / "examples" / "surrogate-synthetic"
SCORE = PLUGIN.method_dir / "scripts" / "score.py"
sys.path.insert(0, str(PLUGIN.method_dir))
import metrics  # noqa: E402

sys.path.pop(0)


class Run:
    def __init__(self, work, *, approve=True, **settings):
        self.approve = approve
        self.order = 0
        self.ctx = SimpleNamespace(
            state={},
            wall_seconds=0.0,
            inputs=PLUGIN.validate_inputs(settings),
            paths=SimpleNamespace(work_dir=work, project_dir=ROOT, method_dir=PLUGIN.method_dir),
            publish=self.publish,
            headline=lambda *args, **kwargs: None,
        )
        self.s = self.ctx.state
        self.method = PLUGIN.method_cls()
        self.start = self.send(Started())

    def publish(self, panels):
        _, issues = PanelValidator().validate_panels(panels)
        assert not issues, issues
        self.panels = panels
        self.data = {p["id"]: p["data"] for p in panels}

    def send(self, event):
        actions = self.method.on_event(self.ctx, event)
        self.ledger = json.loads((self.ctx.paths.work_dir / "ledger.json").read_text(encoding="utf-8"))
        # Agents read everything except the report split and evaluation task directories.
        raw_ledger = json.dumps(self.ledger)
        assert set(self.ledger) == set(self.s) and "report_score" not in raw_ledger and "eval_task" not in raw_ledger
        assert all("test" not in (row.get("metrics") or {}) for row in self.ledger["candidates"].values())
        return actions

    def done(self, task, *, output=None, files=None, failed=False, summary="", changed=("surrogate.py",)):
        self.order += 1
        path = self.ctx.paths.work_dir / f"t{self.order}"
        path.mkdir()
        for name, content in (files or {}).items():
            (path / name).write_text(json.dumps(content), encoding="utf-8")
        view = TaskView(path.name, task.name, task.kind, "failed" if failed else "done", path, meta=task.meta)
        if failed:
            return self.send(TaskFailed(view, TaskError("exit", "broken")))
        commit = CommitInfo("base", f"sha{self.order}", changed_files=changed) if task.role == "explorer" else None
        actions = self.send(TaskDone(view, summary=summary, output_json=output or {}, commit=commit, duration=7200.0))
        if self.approve:
            for review in _by(actions, "verify_direction"):
                actions.remove(review)
                row = self.s["candidates"][review.meta["cand"]]
                parent = self.s["candidates"][row["parent"]]
                verdict = {
                    "decision": "deepen" if parent.get("mechanism") else "new",
                    "mechanism": parent.get("mechanism", row["id"]),
                    "evidence": "surrogate.py changed the predictive mechanism",
                }
                actions.extend(self.done(review, files={"direction.json": verdict}))
        return actions

    def score(self, task, value, cases=None):
        splits = _splits(value)
        if cases:
            splits["valid"]["case_kendall"] = cases
            splits["test"]["case_kendall"] = cases
        output = {"score": value, "select_split": "valid", "report_score": value - 0.01, "splits": splits}
        return self.done(task, output=output)


def _splits(value):
    targets = {"y": dict.fromkeys(metrics.METRICS, value)}
    return {"valid": {"score": value, "targets": targets}, "test": {"score": value - 0.01, "targets": targets}}


def _by(actions, name):
    return [a for a in actions if isinstance(a, Task) and a.name == name]


def _plan(r, proposals, **extra):
    """Files of a researcher hand-off."""
    return {"decision.json": {"proposals": proposals, **extra}}


# ---------------------------------------------------------------- roles and files


def test_roles_single_script_and_hosts():
    assert sorted(p.name for p in (PLUGIN.method_dir / "scripts").iterdir() if p.suffix == ".py") == ["score.py"]
    assert {p.stem for p in PLUGIN.agent_files} == {
        "scout",
        "sim_analyst",
        "surveyor",
        "researcher",
        "explorer",
        "critic",
        "monitor",
        "verifier",
        "reporter",
    }
    for path in PLUGIN.agent_files:
        spec = split_agent_frontmatter(path.read_text(encoding="utf-8"), fallback_name=path.stem)
        if path.stem not in ("reporter", "monitor", "verifier"):
            assert {"WebSearch", "WebFetch"} <= set(spec.neutral_tools)
        for host in HostName:
            assert spec.role_name in get_host_adapter(host).compile_agent_markdown("surrogate", spec)


# ---------------------------------------------------------------- metrics


def _brute_tau(x, y):
    c = d = tx = ty = 0
    for i, j in itertools.combinations(range(len(x)), 2):
        a, b = x[i] - x[j], y[i] - y[j]
        if a == 0 and b == 0:
            continue
        if a == 0:
            tx += 1
        elif b == 0:
            ty += 1
        elif a * b > 0:
            c += 1
        else:
            d += 1
    den = math.sqrt((c + d + tx) * (c + d + ty))
    return (c - d) / den if den else None


def test_kendall_matches_brute_force_with_ties():
    rng = random.Random(0)
    for _ in range(200):
        n = rng.randint(2, 30)
        x = [rng.randint(0, 4) for _ in range(n)]
        y = [rng.randint(0, 4) for _ in range(n)]
        got, want = metrics.kendall(x, y), _brute_tau(x, y)
        assert (got is None and want is None) or abs(got - want) < 1e-12


def _rows(pred):
    out = []
    for c in range(4):
        for a, algo in enumerate(("rr", "pf", "maxci")):
            for seed in (0, 1):
                true = c * 2 + a + 0.1 * seed
                out.append(
                    {
                        "split": "valid",
                        "case": f"c{c}",
                        "algorithm": algo,
                        "seed": seed,
                        "true_y": true,
                        "pred_y": pred(c, a, seed, true),
                    }
                )
    return out


def test_perfect_constant_and_aggregated_scores():
    perfect = metrics.score_rows(_rows(lambda c, a, s, t: 3 * t + 1), targets=["y"])["valid"]
    assert perfect["score"] == pytest.approx(1.0)
    assert perfect["targets"]["y"]["top1_hit"] == 1 and perfect["targets"]["y"]["regret"] == 0
    flat = metrics.score_rows(_rows(lambda c, a, s, t: 1.0), targets=["y"])["valid"]["targets"]["y"]
    assert flat["global_spearman"] is None and flat["case_kendall_mean"] == 0 and flat["score"] < 0.2
    # Without unit keys the two seeds average into one unit per (case, algorithm); as a key they stay apart.
    assert metrics.score_rows(_rows(lambda c, a, s, t: t), targets=["y"])["valid"]["units"] == 12
    assert metrics.score_rows(_rows(lambda c, a, s, t: t), targets=["y"], unit_keys=["seed"])["valid"]["units"] == 24
    # Per-case agreement feeds the case-by-case comparison with the champion.
    mixed = metrics.score_rows(_rows(lambda c, a, s, t: t if c < 2 else -t), targets=["y"])["valid"]["case_kendall"]
    assert mixed == {"c0": 1.0, "c1": 1.0, "c2": -1.0, "c3": -1.0}
    inverted = metrics.score_rows(_rows(lambda c, a, s, t: -a + c), targets=["y"])["valid"]["targets"]["y"]
    assert inverted["case_kendall_mean"] < 0 and inverted["top1_hit"] == 0 and inverted["regret"] > 0
    # Tie-breaking on top1_hit and regret is invariant to CSV row permutation.
    fwd = metrics.score_rows(_rows(lambda c, a, s, t: 1.0), targets=["y"])["valid"]["targets"]["y"]
    rev = metrics.score_rows(list(reversed(_rows(lambda c, a, s, t: 1.0))), targets=["y"])["valid"]["targets"]["y"]
    assert fwd["top1_hit"] == pytest.approx(rev["top1_hit"]) and fwd["regret"] == pytest.approx(rev["regret"])
    # Single-algorithm datasets rescale applicable weights so an oracle scores 1.0 and constant scores 0.0.
    single = [{"case": f"c{i}", "algorithm": "only", "true_y": float(i), "pred_y": float(i)} for i in range(6)]
    assert metrics.score_rows(single, targets=["y"])["all"]["score"] == pytest.approx(1.0)
    single_flat = [{**r, "pred_y": 1.0} for r in single]
    assert metrics.score_rows(single_flat, targets=["y"])["all"]["score"] == pytest.approx(0.0)
    with pytest.raises(ValueError, match="lack columns"):
        metrics.score_rows([{"case": "c", "algorithm": "a", "true_y": 1}], targets=["y"])
    with pytest.raises(ValueError, match="non-finite"):
        metrics.score_rows([{"case": "c", "algorithm": "a", "true_y": 1, "pred_y": "nan"}], targets=["y"])


def test_score_script_on_the_example(tmp_path):
    project = tmp_path / "project"
    shutil.copytree(EXAMPLE, project, ignore=shutil.ignore_patterns("__pycache__"))
    task = tmp_path / "task"
    task.mkdir()
    cfg = {"targets": ["tput", "jain"], "unit_keys": ["alpha", "seed"], "select_split": "valid", "report_split": "test"}
    env = {**os.environ, "GROVE_TASK_DIR": str(task), "GROVE_OUTPUT_JSON": str(task / "output.json")}
    argv = [
        sys.executable,
        str(SCORE),
        "--config",
        json.dumps(cfg),
        "--",
        sys.executable,
        "evaluate.py",
        "--predictions",
        "{predictions}",
    ]
    res = subprocess.run(argv, cwd=project, env=env, check=True, capture_output=True, text=True)
    # Holdout predictions CSV is auto-deleted after scoring and report_split score is never printed to stdout.
    assert not list(task.glob("*.csv")) and "test_score=" not in res.stdout
    out = json.loads((task / "output.json").read_text(encoding="utf-8"))
    assert 0 < out["score"] < 0.9 and out["report_split"] == "test" and out["report_score"] is not None
    assert out["splits"]["valid"]["cases"] == 6 and out["splits"]["test"]["cases"] == 6
    assert len(out["splits"]["valid"]["case_kendall"]) == 6 and len(out["splits"]["valid"]["algo_spearman"]) == 3
    # Private trials use the same definitions: a perfect prediction file scores 1.
    raw_csv = tmp_path / "raw.csv"
    subprocess.run([sys.executable, "evaluate.py", "--predictions", str(raw_csv)], cwd=project, check=True)
    rows = metrics.read_rows(str(raw_csv))
    perfect = tmp_path / "perfect.csv"
    header = list(rows[0])
    lines = [",".join(header)] + [
        ",".join(r["true_" + k[5:]] if k.startswith("pred_") else r[k] for k in header) for r in rows
    ]
    perfect.write_text("\n".join(lines), encoding="utf-8")
    trial = subprocess.run(
        [
            sys.executable,
            str(SCORE),
            "--predictions",
            str(perfect),
            "--targets",
            "tput,jain",
            "--unit-keys",
            "alpha,seed",
        ],
        check=True,
        capture_output=True,
        text=True,
    )
    assert json.loads(trial.stdout)["valid"]["score"] == pytest.approx(1.0)
    # A broken evaluator is a failed measurement, never a score.
    (project / "surrogate.py").write_text("def predict(rows):\n    return []\n", encoding="utf-8")
    failed = subprocess.run(argv, check=False, cwd=project, env=env, capture_output=True)
    assert failed.returncode == 1 and "error" in json.loads((task / "output.json").read_text(encoding="utf-8"))


# ---------------------------------------------------------------- flow


def _intel(r):
    return {a.name: a for a in r.start if a.kind == "agent"}


def test_open_search_cycle_with_sims_reviews_and_report(tmp_path):
    r = Run(tmp_path, measure_baseline=True, max_concurrent_explorers=3, holdout_cases=["h1"], targets=["y"])
    (base,) = _by(r.start, "evaluate")
    assert str(SCORE) in base.argv and base.argv[-4:] == (
        "$GROVE_PYTHON",
        "evaluate.py",
        "--predictions",
        "{predictions}",
    )
    assert base.workdir["from"] == "HEAD"
    intel = _intel(r)
    assert set(intel) == {"scout", "sim_analyst", "surveyor"}
    assert not r.score(base, 0.3)
    assert r.s["best"]["id"] == "M000"
    # The analyst can start slow runs right away; reserved cases are refused.
    jobs = {"jobs": [{"argv": ["sim", "{out_dir}"], "cases": ["c1"], "purpose": "fidelity pair"}]}
    (sim,) = r.done(intel["sim_analyst"], files={"sim_jobs.json": jobs})
    assert sim.name == "sim" and sim.argv == ("sim", "$GROVE_ARTIFACTS_DIR") and sim.workdir["from"] == "HEAD"
    peek = {"jobs": [{"argv": ["sim"], "cases": ["h1"], "purpose": "x"}]}
    assert not r.done(intel["surveyor"], files={"sim_jobs.json": peek})
    assert "reserved" in r.s["journal"][-2][-1]
    (plan,) = r.done(intel["scout"])
    assert plan.role == "researcher" and "score.py --predictions" in plan.brief and "sim_jobs.json" in plan.brief
    assert "never shown during research" in plan.brief
    # Divergence is the researcher's call: a batch from a single family is accepted as is.
    same = [{"idea": "lambdarank", "family": "GBDT"}, {"idea": "xgb pairwise", "family": "gbdt"}, {"idea": "rule"}]
    explorers = r.done(plan, files=_plan(r, same))
    assert [e.meta["cand"] for e in explorers] == ["C001", "C002", "C003"]
    assert r.s["candidates"]["C002"]["family"] == "gbdt" and r.s["candidates"]["C003"]["family"] == "unlabeled"
    # Hand-off queues scoring and frees a slot; the explorer's own sim request runs on its snapshot.
    jobs = {"jobs": [{"argv": ["run", "{out_dir}"], "cases": ["c2"], "purpose": "labels for new actions"}]}
    actions = r.done(explorers[0], files={"sim_jobs.json": jobs}, summary="rank loss helps")
    (first,) = _by(actions, "evaluate")
    (sim2,) = _by(actions, "sim")
    (research,) = _by(actions, "researcher")
    assert "Pending verification: ['C001']" in research.brief
    assert r.s["sim_running"] == ["S001", "S002"]
    assert sim2.workdir["from"] == "task:" + r.s["candidates"]["C001"]["code_task"]
    assert first.workdir["from"] == sim2.workdir["from"] and first.env is None
    assert not _by(r.done(explorers[1]), "evaluate")  # one official evaluation at a time
    assert r.s["queue"] == ["C002"]
    # An explorer that touches the evaluator is never scored.
    r.done(explorers[2], changed=("evaluate.py",))
    assert r.s["candidates"]["C003"]["status"] == "failed"
    # No automatic review: the critic runs only when the researcher asks.
    actions = r.score(first, 0.6)
    assert r.s["best"]["id"] == "C001" and not _by(actions, "critic")
    (second,) = _by(actions, "evaluate")
    assert second.meta["cand"] == "C002"
    r.done(sim, summary="ok")
    assert r.s["sims"]["S001"]["status"] == "done" and r.s["sims"]["S001"]["hours"] == 2.0
    # Deepening the champion on every slot is allowed; a review question brings in the critic.
    deepen = [{"idea": f"tune {i}", "family": "gbdt", "parent": "C001"} for i in range(3)]
    more = r.done(research, files=_plan(r, deepen, review="Is the split fair?"))
    new = _by(more, "explorer")
    (critic,) = _by(more, "critic")
    assert len(new) == 3 and list(critic.meta["questions"]) == ["Is the split fair?"]
    assert all(r.s["candidates"][f"C00{i}"]["parent"] == "C001" for i in (4, 5, 6))
    assert r.data["surrogate-families"]["rows"][0]["label"] == "gbdt"
    # Finish: drain work, write the report, then deliver the champion's snapshot. Sim S002 is not awaited.
    assert not r.send(Note("[finish]"))
    for task in new:
        assert not r.done(task, summary="[abandon] nothing new")
    assert not r.done(critic)
    (report,) = _by(r.score(second, 0.5), "reporter")
    assert "disclosed only now" in report.brief and "'C001': 0.59" in report.brief
    (end,) = r.done(report)
    assert isinstance(end, Finish) and end.task_id == r.s["candidates"]["C001"]["code_task"]
    assert [h["id"] for h in r.s["history"]] == ["M000", "C001", "C001"]
    assert r.s["sims"]["S002"]["status"] == "running"


def test_background_training_is_reviewed_stopped_and_scored(tmp_path):
    r = Run(tmp_path, max_concurrent_explorers=2, train_resources={"gpu": 1}, review_interval="1h")
    (plan,) = r.done(_intel(r)["scout"])
    a, b = r.done(plan, files=_plan(r, [{"idea": "world model", "family": "dl"}, {"idea": "rules"}]))
    assert "train_job.json" in a.brief
    # A training hand-off frees the explorer slot at once and runs detached with a review timer.
    job = {"argv": ["python", "train.py", "--out", "{run_dir}"], "review_every": "30m", "signals": "progress.json"}
    actions = r.done(a, files={"train_job.json": job}, summary="learns")
    (train,) = _by(actions, "train")
    (tick,) = _by(actions, "tick")
    (research,) = _by(actions, "researcher")
    assert not _by(actions, "evaluate")
    run_dir = str(tmp_path / "training" / "T001")
    row = r.s["candidates"]["C001"]
    assert row["status"] == "training" and row["training"] == "T001" and r.s["exploring"] == ["C002"]
    assert train.argv == ("python", "train.py", "--out", run_dir)
    assert train.env["SURROGATE_RUN_DIR"] == run_dir and train.env["SURROGATE_STOP_FILE"] == str(Path(run_dir) / "STOP")
    assert train.workdir["from"] == "task:" + row["code_task"] and dict(train.resources) == {"gpu": 1}
    assert tick.argv[-1] == "import time; time.sleep(1800)" and "C001" in research.brief
    assert r.data["surrogate-trainings"]["rows"][0][:2] == ["T001", "C001"]
    # The timer brings the training to the monitor, which sets the next review itself.
    (monitor,) = r.done(tick)
    assert monitor.role == "monitor" and list(monitor.meta["trainings"]) == ["T001"]
    assert json.dumps(run_dir, ensure_ascii=False) in monitor.brief
    review = {"decisions": [{"training": "T001", "action": "continue", "next_review": "2h", "reason": "improving"}]}
    (tick2,) = r.done(monitor, files={"training_review.json": review})
    assert tick2.argv[-1].endswith("sleep(7200)")
    assert not r.done(tick)  # a superseded timer is ignored
    # The researcher can stop a training too; stop_and_evaluate scores the saved weights.
    stop = [{"training": "T001", "action": "stop_and_evaluate", "reason": "plateau"}]
    actions = r.done(research, files=_plan(r, [], training=stop))
    assert (Path(run_dir) / "STOP").read_text(encoding="utf-8") == "plateau"
    assert r.s["trainings"]["T001"]["status"] == "stopping"
    (research,) = _by(actions, "researcher")
    assert not r.done(tick2)
    (ev,) = _by(r.done(train), "evaluate")
    assert ev.env["SURROGATE_WEIGHTS"] == run_dir and r.s["candidates"]["C001"]["weights"] == run_dir
    r.score(ev, 0.7)
    # A monitor stop discards the run: no evaluation.
    actions = r.done(b, files={"train_job.json": {"argv": ["train", "{run_dir}"]}})
    (train_b,) = _by(actions, "train")
    (tick_b,) = _by(actions, "tick")
    assert tick_b.argv[-1].endswith("sleep(3600)")
    (monitor,) = _by(r.done(tick_b), "monitor")
    review = {"decisions": [{"training": "T002", "action": "stop", "reason": "diverged"}]}
    assert not r.done(monitor, files={"training_review.json": review})
    assert (tmp_path / "training" / "T002" / "STOP").is_file()
    assert not _by(r.done(train_b), "evaluate")
    assert r.s["candidates"]["C002"]["status"] == "stopped" and r.s["trainings"]["T002"]["status"] == "stopped"
    # Closing asks running trainings to save and exit, waits a grace period, then reports without them.
    actions = r.done(research, files=_plan(r, [{"idea": "bigger model", "parent": "C001"}]))
    (c,) = _by(actions, "explorer")
    (research,) = _by(actions, "researcher")
    _by(r.done(c, files={"train_job.json": {"argv": ["train", "{run_dir}"]}}), "train")
    (grace,) = _by(r.send(Note("[finish]")), "tick")
    assert grace.meta == {"grace": True} and grace.argv[-1].endswith("sleep(900)")
    assert (tmp_path / "training" / "T003" / "STOP").is_file()
    assert not r.done(research)  # the training still has its grace period
    intel = _intel(r)
    assert not r.done(intel["surveyor"]) and not r.done(intel["sim_analyst"])
    (report,) = _by(r.done(grace), "reporter")
    assert run_dir in report.brief
    (end,) = r.done(report)
    assert isinstance(end, Finish) and "权重" in end.summary and end.task_id == row["code_task"]


def test_training_leaks_and_failures(tmp_path):
    r = Run(tmp_path, max_concurrent_explorers=2, holdout_cases=["h7"])
    (plan,) = r.done(_intel(r)["scout"])
    a, b = r.done(plan, files=_plan(r, [{"idea": "a"}, {"idea": "b"}]))
    actions = r.done(a, files={"train_job.json": {"argv": ["train", "--case", "h7"]}})
    assert not _by(actions, "train") and "reserved" in r.s["candidates"]["C001"]["error"]
    assert r.s["candidates"]["C001"]["status"] == "failed"
    (train,) = _by(r.done(b, files={"train_job.json": {"argv": ["train"], "timeout": "3h"}}), "train")
    assert train.timeout_seconds == 3 * 3600
    r.done(train, failed=True)
    assert r.s["candidates"]["C002"]["status"] == "failed" and "训练失败" in r.s["candidates"]["C002"]["error"]
    assert r.s["replan"] and r.s["trainings"]["T001"]["status"] == "failed"


def test_independent_exploration_is_blind_and_starts_from_scratch(tmp_path):
    r = Run(tmp_path, max_concurrent_explorers=2)
    (plan,) = r.done(_intel(r)["scout"])
    (fix,) = r.done(plan, files=_plan(r, [{"idea": "x", "independent": True, "parent": "C001"}]))
    assert fix.meta["correction"] and "starts from M000" in fix.brief
    blind, seen = r.done(fix, files=_plan(r, [{"idea": "from scratch"}, {"idea": "follow", "independent": False}]))
    assert "Independent exploration" in blind.brief and "Current champion" not in blind.brief
    assert "Current champion" in seen.brief and r.s["candidates"]["C001"]["independent"]
    assert "独立开题" in json.dumps(r.data["surrogate-lineage"], ensure_ascii=False)


def test_per_case_contrast_with_the_champion(tmp_path):
    r = Run(tmp_path, max_concurrent_explorers=2)
    (plan,) = r.done(_intel(r)["scout"])
    a, b = r.done(plan, files=_plan(r, [{"idea": "a"}, {"idea": "b"}]))
    actions = r.done(a)
    (ev_a,) = _by(actions, "evaluate")
    (research,) = _by(actions, "researcher")
    r.done(b)
    champion = {f"c{i}": 0.9 - 0.05 * i for i in range(10)}
    (ev_b,) = _by(r.score(ev_a, 0.6, cases=champion), "evaluate")
    other = {**{k: v - 0.1 for k, v in champion.items()}, "c9": 0.8}
    r.score(ev_b, 0.5, cases=other)
    assert r.ledger["contrast"]["C002"] == {"cases": 10, "wins": 1, "losses": 9, "worst_cases": 1, "worst_wins": 1}
    assert "case_kendall" not in r.ledger["candidates"]["C001"]["metrics"]["valid"]
    assert r.ledger["candidates"]["C001"]["cases"] == champion
    (research,) = _by(r.done(research, files=_plan(r, [])), "researcher")
    assert "'C002': {'cases': 10, 'wins': 1" in research.brief


def test_idle_empty_plan_gets_one_correction_then_attention(tmp_path):
    r = Run(tmp_path)
    (plan,) = r.done(_intel(r)["scout"])
    (fix,) = r.done(plan, files=_plan(r, []))
    assert "Nothing is running" in fix.brief
    (attention,) = r.done(fix, files=_plan(r, []))
    assert isinstance(attention, Attention)


def test_bad_sim_jobs_from_researcher_are_corrected(tmp_path):
    r = Run(tmp_path, holdout_cases=["c039"])
    (plan,) = r.done(_intel(r)["scout"])
    bad = {"jobs": [{"argv": ["sim", "--case", "c039"], "purpose": "peek"}]}
    (fix,) = r.done(plan, files={**_plan(r, []), "sim_jobs.json": bad})
    assert "reserved cases" in fix.brief
    good = {"jobs": [{"argv": ["sim", "--case", "c001"], "cases": ["c001"], "purpose": "coverage"}]}
    (sim,) = r.done(fix, files={**_plan(r, []), "sim_jobs.json": good})
    assert sim.name == "sim" and r.s["sims"]["S001"]["requester"] == "Researcher"
    assert r.data["surrogate-sims"]["rows"][0][0] == "S001"


def test_breadth_depth_map_frontier_and_periodic_critic_pulse(tmp_path):
    r = Run(tmp_path, max_concurrent_explorers=3, review_cadence=2)
    (plan,) = r.done(_intel(r)["scout"])
    opening = [
        {"idea": "whitebox sinr", "family": "whitebox"},
        {"idea": "gnn world model", "family": "gnn"},
        {"idea": "broken probe", "family": "hybrid"},
    ]
    a, b, c = r.done(
        plan,
        files=_plan(r, opening, strategy="open 3 distinct mechanisms", frontier=["20-TTI reduced sim"]),
    )
    assert r.s["strategy"] == "open 3 distinct mechanisms" and r.s["frontier"] == ["20-TTI reduced sim"]
    actions = r.done(a)
    (ev_a,) = _by(actions, "evaluate")
    (research,) = _by(actions, "researcher")
    r.done(b)
    r.done(c, summary="[abandon] bug in loader")
    (ev_b,) = _by(r.score(ev_a, 0.65), "evaluate")
    assert not _by(actions, "critic")  # only 1 measured so far
    # At 2 measured candidates, review_cadence=2 dispatches a non-blocking Critic pulse with the search map.
    pulse = r.score(ev_b, 0.50)
    (critic,) = _by(pulse, "critic")
    assert "周期性广度与深度复盘" in critic.brief and "'shallow_branches': ['C001', 'C002']" in critic.brief
    assert "'unmeasured_branches': []" in critic.brief  # an abandoned draft was never admitted
    # Next batch deepens champion (C001), nurtures challenger (C002) via cross-branch fusion, and opens a fresh root.
    mix = [
        {"idea": "calibrate C001", "family": "whitebox", "parent": "C001"},
        {"idea": "gnn v2 + C001 residual", "family": "gnn", "parent": "C002", "sources": ["C001"]},
        {"idea": "20-TTI reduced sim", "family": "reduced-sim", "independent": True},
    ]
    launched = r.done(research, files=_plan(r, mix))
    assert len(_by(launched, "explorer")) == 3
    smap = r.s["search_map"]
    assert smap["root_branches"] == 2 and smap["champion_branch"] == "C001"
    assert smap["live_on_champion_branch"] == 1 and smap["live_on_challenger_branches"] == 1
    assert smap["live_new_roots"] == 1 and smap["live_cross_branch"] == 1
    assert r.s["candidates"]["C004"]["branch"] == "C001" and r.s["candidates"]["C005"]["branch"] == "C002"
    assert r.s["candidates"]["C006"]["branch"] == "C006"
    r.done(critic, summary="fuse C001 and C002, keep reduced-sim")


def test_m000_baseline_presence_and_absence_auto_adaptation(tmp_path):
    # Case 1: measure_baseline=True on a repo WITHOUT an existing baseline stays cleanly idle instead of failed.
    r_empty = Run(tmp_path / "empty", measure_baseline=True)
    (m0_probe,) = _by(r_empty.start, "evaluate")
    r_empty.done(m0_probe, failed=True)
    assert r_empty.s["candidates"]["M000"]["status"] == "idle"
    assert "error" not in r_empty.s["candidates"]["M000"] and r_empty.s["best"] is None

    # Case 2: measure_baseline=False (default) on a repo WITH a baseline detected by Scout auto-queues M000.
    r_has = Run(tmp_path / "has")
    actions = r_has.done(
        _intel(r_has)["scout"],
        files={"baseline.json": {"runnable": True, "summary": "existing heuristic formula"}},
    )
    (m0_eval,) = _by(actions, "evaluate")
    assert m0_eval.meta["cand"] == "M000"
    r_has.score(m0_eval, 0.55)
    assert r_has.s["best"]["id"] == "M000" and r_has.s["candidates"]["M000"]["score"] == 0.55


def test_weight_inheritance_token_holdout_and_final_batch_budget_training(tmp_path):
    r = Run(tmp_path, max_concurrent_explorers=2, max_candidates=2, holdout_cases=["c1"])
    (plan,) = r.done(_intel(r)["scout"])
    # Token-boundary holdout check: 'c10' and hex paths containing 'c1' are accepted, while exact 'c1' is rejected.
    ok_sim = {"jobs": [{"argv": ["python", "/runs/9fc1a2/sim.py", "--case", "c10"], "purpose": "valid"}]}
    actions = r.done(plan, files={**_plan(r, [{"idea": "trained parent", "family": "world"}]), "sim_jobs.json": ok_sim})
    assert len(_by(actions, "sim")) == 1
    (c1,) = _by(actions, "explorer")
    c1_done = r.done(c1, files={"train_job.json": {"argv": ["train", "{run_dir}"]}})
    (train1,) = _by(c1_done, "train")
    (research,) = _by(c1_done, "researcher")
    (ev1,) = _by(r.done(train1), "evaluate")
    r.score(ev1, 0.62)

    # C002 hits max_candidates=2 and still starts its own background training, or inherits C001's trained weights.
    (c2,) = _by(r.done(research, files=_plan(r, [{"idea": "calibrate C001", "parent": "C001"}])), "explorer")
    assert "Inherited trained weights directory" in c2.brief and "Ancestor lineage" in c2.brief
    assert not r.s["closing"]  # budget does not close prematurely while C002 is exploring
    (ev2,) = _by(r.done(c2, summary="post-calibration only"), "evaluate")
    assert ev2.env == {"SURROGATE_WEIGHTS": str(tmp_path / "training" / "T001")}
    assert r.s["closing"] == "budget"


def test_academic_web_panels_svg_render_and_node_anchors(tmp_path):
    from grove.plot import render_panel
    from grove.web.canvas import chart_widths, place_panels

    r = Run(tmp_path, measure_baseline=True, max_concurrent_explorers=3, targets=["tput", "jain"], target_score=0.85)
    (base,) = _by(r.start, "evaluate")
    r.score(base, 0.35, cases={"c1": 0.2, "c2": 0.5})
    (plan,) = r.done(_intel(r)["scout"], summary="contract verified")
    a, b, c = r.done(
        plan,
        files=_plan(
            r,
            [
                {"idea": "analytic fixed-point", "family": "analytic"},
                {"idea": "latent world model", "family": "world", "independent": True},
                {"idea": "pairwise ranker", "family": "ranker"},
            ],
            strategy="fan out from first principles",
            frontier=["coarsened fast sim"],
        ),
    )
    (ev_a,) = _by(r.done(a, summary="fast closed form"), "evaluate")
    r.done(b, files={"train_job.json": {"argv": ["train", "{run_dir}"]}})
    r.done(c, files={"sim_jobs.json": {"jobs": [{"argv": ["sim"], "cases": ["c1"], "purpose": "sweep"}]}})
    (ev_c,) = _by(r.score(ev_a, 0.68, cases={"c1": 0.4, "c2": 0.9}), "evaluate")
    r.score(ev_c, 0.61, cases={"c1": 0.8, "c2": 0.4})

    panel_ids = {p["id"] for p in r.panels}
    assert {
        "surrogate-stats",
        "surrogate-lineage",
        "surrogate-brief",
        "surrogate-history",
        "surrogate-tradeoff",
        "surrogate-families",
        "surrogate-breadth-depth",
        "surrogate-diagnostics",
        "surrogate-archive",
        "surrogate-trainings",
        "surrogate-sims",
        "surrogate-journal",
    } <= panel_ids

    # Evolution curve keeps clickable scatter anchors for every measured candidate plus M000 and target reference lines.
    hist = r.data["surrogate-history"]
    assert hist["attempt_nodes"] == ["M000", "C001", "C003"]
    assert len(hist["refs"]) == 2 and len(hist["milestones"]) == 2
    # Leaderboard sorts highest-scoring candidate C001 above C003 and M000.
    assert [row[0] for row in r.data["surrogate-archive"]["rows"][:3]] == ["C001", "C003", "M000"]

    # Every panel and every view tab renders cleanly to HTML/SVG with clickable node anchors.
    placed = place_panels(r.panels, *chart_widths(None, None))
    assert placed.process and placed.prose and placed.charts and placed.tables
    rendered_html = []
    for p in r.panels:
        rendered_html.append(render_panel(p))
        for view in p.get("views", []):
            sub = {**p, "type": view.get("type", p["type"]), "data": view["data"]}
            sub.pop("views", None)
            rendered_html.append(render_panel(sub))
    joined = "\n".join(rendered_html)
    assert 'data-inspect-node="C001"' in joined and 'data-inspect-node="C003"' in joined


def _admission(r, task, decision="new", mechanism="coarse sim"):
    return r.done(
        task,
        files={
            "direction.json": {
                "decision": decision,
                "mechanism": mechanism,
                "evidence": "surrogate.py:25 changes the ranking mechanism",
            }
        },
    )


@pytest.mark.parametrize("verdict", ["reject", "deepen", "malformed", "failed"])
def test_gate_blocks_unapproved_roots_and_all_requested_jobs(tmp_path, verdict):
    r = Run(tmp_path, approve=False, max_concurrent_explorers=1)
    (plan,) = r.done(_intel(r)["scout"])
    (exp,) = r.done(plan, files=_plan(r, [{"idea": "baseline threshold only"}]))
    actions = r.done(
        exp,
        files={
            "train_job.json": {"argv": ["train"]},
            "sim_jobs.json": {"jobs": [{"argv": ["sim"], "purpose": "data"}]},
        },
    )
    assert {a.name for a in actions} == {"verify_direction", "researcher"}
    assert r.s["search_map"]["root_branches"] == 0
    (verify,) = _by(actions, "verify_direction")
    (new_plan,) = _by(actions, "researcher")
    if verdict == "failed":
        r.done(verify, failed=True)
    elif verdict == "malformed":
        r.done(verify, files={"direction.json": {"decision": "new", "mechanism": "guess"}})
    else:
        _admission(r, verify, verdict)
    row = r.s["candidates"]["C001"]
    assert row["status"] == "rejected" and "code_task" not in row
    assert not r.s["trainings"] and not r.s["sims"] and not r.s["evaluating"]
    (fix,) = r.done(new_plan, files=_plan(r, [{"idea": "reuse", "parent": "C001"}]))
    assert "No snapshot" in fix.brief


def test_queue_refills_during_admission_without_counting_duplicate_mechanisms(tmp_path):
    r = Run(tmp_path, approve=False, max_concurrent_explorers=1)
    (plan,) = r.done(_intel(r)["scout"])
    (exp,) = r.done(plan, files=_plan(r, [{"idea": "A"}], backlog=[{"idea": "orthogonal B"}]))
    r.ctx.wall_seconds = 8
    check, other = r.done(exp)
    assert other.name == "explorer" and other.meta["cand"] == "C002"
    assert not r.s["branches"] and r.s["verifying"]
    verify2, next_plan = r.done(other)
    assert next_plan.role == "researcher"
    (job,) = _admission(r, check)
    assert not _admission(r, verify2, mechanism="COARSE   sim")
    assert r.s["candidates"]["C002"]["status"] == "rejected"
    assert len(r.s["branches"]) == 1
    r.ctx.wall_seconds = 13
    r.score(job, 0.5)
    assert r.s["load"]["idle_slot_s"] == 5
    assert r.s["load"]["assigned_slot_s"] == 8
    (fix,) = r.done(next_plan, files=_plan(r, [{"idea": "blind", "independent": True, "sources": ["C001"]}]))
    assert "without peer sources" in fix.brief
    (child,) = _by(r.done(fix, files=_plan(r, [{"idea": "calibrate", "parent": "C001"}])), "explorer")
    (check3,) = _by(r.done(child), "verify_direction")
    (ev,) = _by(_admission(r, check3, "deepen"), "evaluate")
    r.score(ev, 0.8)
    assert r.s["branches"]["C001"]["depth"] == 2 and r.s["best"]["id"] == "C003"


def test_empty_plan_during_long_training_needs_live_dependency(tmp_path):
    r = Run(tmp_path, approve=False, max_concurrent_explorers=1)
    (plan,) = r.done(_intel(r)["scout"])
    (exp,) = r.done(plan, files=_plan(r, [{"idea": "A"}]))
    verify, early = r.done(exp, files={"train_job.json": {"argv": ["train"]}})
    (train,) = _by(_admission(r, verify), "train")
    (plan,) = r.done(early, files=_plan(r, []))
    (fix,) = r.done(plan, files=_plan(r, [], wait_for="unknown"))
    assert "wait_for" in fix.brief
    assert not r.done(fix, files=_plan(r, [], wait_for="T001"))
    assert {a.name for a in r.done(train)} == {"evaluate", "researcher"}


def test_stronger_baseline_does_not_mask_candidate_target(tmp_path):
    r = Run(tmp_path, target_score=0.8, measure_baseline=True)
    (baseline,) = _by(r.start, "evaluate")
    r.score(baseline, 0.95)
    assert not r.s["closing"]
    (plan,) = r.done(_intel(r)["scout"])
    (exp,) = _by(r.done(plan, files=_plan(r, [{"idea": "new solver"}])), "explorer")
    (ev,) = _by(r.done(exp), "evaluate")
    r.score(ev, 0.9)
    assert r.s["closing"] == "target" and r.s["best"]["id"] == "M000"


def test_sim_only_keeps_coding_slots_useful(tmp_path):
    r = Run(tmp_path, max_concurrent_explorers=1)
    (plan,) = r.done(_intel(r)["scout"])
    files = _plan(r, [])
    files["sim_jobs.json"] = {"jobs": [{"argv": ["sim"], "purpose": "extra training cases"}]}
    actions = r.done(plan, files=files)
    assert {a.name for a in actions} == {"sim", "researcher"}
    (plan,) = _by(actions, "researcher")
    (exp,) = r.done(plan, files=_plan(r, [{"idea": "independent"}]))
    assert r.s["sim_running"] and exp.name == "explorer"


def test_planning_retry_does_not_pause_verification(tmp_path):
    r = Run(tmp_path, approve=False, max_concurrent_explorers=1)
    (plan,) = r.done(_intel(r)["scout"])
    (exp,) = r.done(plan, files=_plan(r, [{"idea": "A"}]))
    verify, early = r.done(exp)
    (retry,) = r.done(early, failed=True)
    assert not r.done(retry, failed=True)
    assert {a.name for a in _admission(r, verify)} == {"evaluate", "researcher"}


@pytest.mark.parametrize("verdict", ["new", "deepen"])
def test_training_only_child_stays_on_parent_branch(tmp_path, verdict):
    r = Run(tmp_path, approve=False, max_concurrent_explorers=1)
    (plan,) = r.done(_intel(r)["scout"])
    (exp,) = r.done(plan, files=_plan(r, [{"idea": "A"}]))
    verify, plan = r.done(exp)
    (ev,) = _admission(r, verify)
    r.score(ev, 0.4)
    (child,) = r.done(plan, files=_plan(r, [{"idea": "curriculum", "parent": "C001"}]))
    verify, _ = r.done(child, files={"train_job.json": {"argv": ["train", "--curriculum"]}}, changed=())
    assert verify.name == "verify_direction"
    jobs = _admission(r, verify, verdict, "renamed" if verdict == "new" else "coarse sim")
    if verdict == "new":
        assert not _by(jobs, "train") and r.s["candidates"]["C002"]["status"] == "rejected"
    else:
        (train,) = _by(jobs, "train")
        r.done(train, failed=True)
        assert r.s["branches"]["C001"]["depth"] == 2
        assert r.s["search_map"]["shallow_branches"] == ["C001"]


@pytest.mark.parametrize("explicit", [False, True])
def test_work_deadlines_are_opt_in_and_independent_of_monitoring(tmp_path, explicit):
    limits = {"eval_timeout": "2h", "train_timeout": "3h", "sim_timeout": "4h"} if explicit else {}
    r = Run(tmp_path, max_concurrent_explorers=1, measure_baseline=True, **limits)
    (ev,) = _by(r.start, "evaluate")
    jobs = {"jobs": [{"argv": ["sim"], "purpose": "settle hypothesis"}]}
    (sim,) = r.done(_intel(r)["sim_analyst"], files={"sim_jobs.json": jobs})
    (plan,) = r.done(_intel(r)["scout"])
    (exp,) = r.done(plan, files=_plan(r, [{"idea": "rebuild"}]))
    actions = r.done(exp, files={"train_job.json": {"argv": ["solve"], "review_every": "1h"}})
    (train,) = _by(actions, "train")
    (tick,) = _by(actions, "tick")
    assert [t.timeout_seconds for t in (ev, train, sim)] == ([7200, 10800, 14400] if explicit else [None] * 3)
    r.ctx.wall_seconds += 3600 if explicit else 100 * 3600
    (monitor,) = r.done(tick)
    (again,) = r.done(monitor, files={"training_review.json": {"decisions": []}})
    assert again.name == "tick" and r.s["train_running"] == ["T001"]
    assert r.s["sim_running"] and r.s["evaluating"] and not r.s["closing"]
