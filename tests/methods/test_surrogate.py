"""Surrogate search: hard scoring and leakage guards, divergent routing, agent-owned research."""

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
    def __init__(self, work, **settings):
        self.order = 0
        self.ctx = SimpleNamespace(
            state={},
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
        self.data = {p["id"]: p["data"] for p in panels}

    def send(self, event):
        actions = self.method.on_event(self.ctx, event)
        assert json.loads((self.ctx.paths.work_dir / "ledger.json").read_text(encoding="utf-8")) == self.s
        return actions

    def done(self, task, *, output=None, files=None, failed=False, summary="", changed=()):
        self.order += 1
        path = self.ctx.paths.work_dir / f"t{self.order}"
        path.mkdir()
        for name, content in (files or {}).items():
            (path / name).write_text(json.dumps(content), encoding="utf-8")
        view = TaskView(path.name, task.name, task.kind, "failed" if failed else "done", path, meta=task.meta)
        if failed:
            return self.send(TaskFailed(view, TaskError("exit", "broken")))
        commit = CommitInfo("base", f"sha{self.order}", changed_files=changed) if task.role == "explorer" else None
        return self.send(TaskDone(view, summary=summary, output_json=output or {}, commit=commit, duration=7200.0))

    def score(self, task, value):
        return self.done(task, output={"score": value, "report_score": value - 0.01, "splits": _splits(value)})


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
        "reporter",
    }
    for path in PLUGIN.agent_files:
        spec = split_agent_frontmatter(path.read_text(encoding="utf-8"), fallback_name=path.stem)
        if path.stem != "reporter":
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
    inverted = metrics.score_rows(_rows(lambda c, a, s, t: -a + c), targets=["y"])["valid"]["targets"]["y"]
    assert inverted["case_kendall_mean"] < 0 and inverted["top1_hit"] == 0 and inverted["regret"] > 0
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
    subprocess.run(argv, cwd=project, env=env, check=True, capture_output=True)
    out = json.loads((task / "output.json").read_text(encoding="utf-8"))
    assert 0 < out["score"] < 0.9 and out["report_split"] == "test" and out["report_score"] is not None
    assert out["splits"]["valid"]["cases"] == 6 and out["splits"]["test"]["cases"] == 6
    # Private trials use the same definitions: a perfect prediction file scores 1.
    rows = metrics.read_rows(str(task / "predictions.csv"))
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


def test_open_search_cycle_with_sims_reviews_and_report(tmp_path):
    r = Run(
        tmp_path, measure_baseline=True, max_concurrent_explorers=3, min_families=3, holdout_cases=["h1"], targets=["y"]
    )
    (base,) = _by(r.start, "evaluate")
    assert str(SCORE) in base.argv and base.argv[-4:] == (
        "$GROVE_PYTHON",
        "evaluate.py",
        "--predictions",
        "{predictions}",
    )
    assert base.workdir["from"] == "HEAD"
    intel = {a.name: a for a in r.start if a.kind == "agent"}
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
    # The opening batch must be broad.
    same = [{"idea": f"gbdt {i}", "family": "GBDT"} for i in range(3)]
    (fix,) = r.done(plan, files=_plan(r, same))
    assert fix.meta["correction"] and "distinct families" in fix.brief
    opening = [
        {"idea": "lambdarank", "family": "GBDT-ltr"},
        {"idea": "vectorized short sim", "family": "reduced fidelity sim"},
        {"idea": "closed form sinr rule", "family": "whitebox"},
    ]
    explorers = r.done(fix, files=_plan(r, opening))
    assert [e.meta["cand"] for e in explorers] == ["C001", "C002", "C003"]
    assert r.s["candidates"]["C002"]["family"] == "reduced fidelity sim"
    # Hand-off queues scoring and frees a slot; the explorer's own sim request runs on its snapshot.
    jobs = {"jobs": [{"argv": ["run", "{out_dir}"], "cases": ["c2"], "purpose": "labels for new actions"}]}
    actions = r.done(explorers[0], files={"sim_jobs.json": jobs}, summary="rank loss helps")
    (first,) = _by(actions, "evaluate")
    (sim2,) = _by(actions, "sim")
    (research,) = _by(actions, "researcher")
    assert "Simulator jobs running: ['S001', 'S002']" in research.brief
    assert sim2.workdir["from"] == "task:" + r.s["candidates"]["C001"]["code_task"]
    assert first.workdir["from"] == sim2.workdir["from"]
    assert not _by(r.done(explorers[1]), "evaluate")  # one official evaluation at a time
    assert r.s["queue"] == ["C002"]
    # An explorer that touches the evaluator is never scored.
    r.done(explorers[2], changed=("evaluate.py",))
    assert r.s["candidates"]["C003"]["status"] == "failed"
    actions = r.score(first, 0.6)
    assert r.s["best"]["id"] == "C001"
    (second,) = _by(actions, "evaluate")
    (critic,) = _by(actions, "critic")
    assert second.meta["cand"] == "C002"
    r.done(sim, summary="ok")
    assert r.s["sims"]["S001"]["status"] == "done" and r.s["sims"]["S001"]["hours"] == 2.0
    r.done(critic, summary="try graph model")
    # With three free slots at least one proposal must leave the champion branch.
    deepen = [{"idea": f"tune {i}", "family": "gbdt-ltr", "parent": "C001"} for i in range(3)]
    (fix,) = r.done(research, files=_plan(r, deepen))
    assert "off the champion branch" in fix.brief
    mixed = [*deepen[:2], {"idea": "gnn over UEs", "family": "graph", "parent": "M000", "sources": ["C001"]}]
    more = r.done(fix, files=_plan(r, mixed, review="Is the split fair?"))
    new = _by(more, "explorer")
    (critic,) = _by(more, "critic")
    assert len(new) == 3 and list(critic.meta["questions"]) == ["Is the split fair?"]
    assert r.s["candidates"]["C006"]["branch"] == "C006" and r.s["candidates"]["C004"]["branch"] == "C001"
    assert r.data["surrogate-families"]["rows"][0]["label"] == "gbdt-ltr"
    # Finish: drain work, write the report, then deliver the champion's snapshot. Sim S002 is not awaited.
    assert not r.send(Note("[finish]"))
    for task in new:
        assert not r.done(task, summary="[abandon] nothing new")
    assert not r.done(critic)
    (report,) = _by(r.score(second, 0.5), "reporter")
    (end,) = r.done(report)
    assert isinstance(end, Finish) and end.task_id == r.s["candidates"]["C001"]["code_task"]
    assert [h["id"] for h in r.s["history"]] == ["M000", "C001", "C001"]
    assert r.s["sims"]["S002"]["status"] == "running"


def test_stall_raises_share_and_requests_review(tmp_path):
    r = Run(tmp_path, max_concurrent_explorers=2, stagnation_window=2, min_families=1)
    intel = {a.name: a for a in r.start}
    (plan,) = r.done(intel["scout"])
    a, b = r.done(plan, files=_plan(r, [{"idea": "a", "family": "x"}, {"idea": "b", "family": "y"}]))
    actions = r.done(a)
    (ev_a,) = _by(actions, "evaluate")
    (research,) = _by(actions, "researcher")
    r.done(b)
    actions = r.score(ev_a, 0.5)
    (ev_b,) = _by(actions, "evaluate")
    (critic,) = _by(actions, "critic")
    r.score(ev_b, 0.4)
    assert r.s["since_best"] == 1 and not r.s["stalled"]
    r.done(critic)
    # Results that arrived while planning trigger a fresh plan for the remaining slot.
    actions = r.done(research, files=_plan(r, [{"idea": "c", "family": "x", "parent": "C001"}]))
    (c,) = _by(actions, "explorer")
    (research,) = _by(actions, "researcher")
    assert "must start off the champion branch: 0.34" in research.brief
    (ev_c,) = _by(r.done(c), "evaluate")
    actions = r.score(ev_c, 0.45)
    assert r.s["stalled"]
    (critic,) = _by(actions, "critic")
    assert any("冠军 C001" in q for q in critic.meta["questions"])
    # Under a stall a single deepening proposal is refused.
    (fix,) = r.done(research, files=_plan(r, [{"idea": "d", "family": "x", "parent": "C001"}]))
    assert "The champion has stalled" in fix.brief and "0.50" in fix.brief


def test_idle_empty_plan_gets_one_correction_then_attention(tmp_path):
    r = Run(tmp_path)
    intel = {a.name: a for a in r.start}
    (plan,) = r.done(intel["scout"])
    (fix,) = r.done(plan, files=_plan(r, []))
    assert "Nothing is running" in fix.brief
    (attention,) = r.done(fix, files=_plan(r, []))
    assert isinstance(attention, Attention)


def test_bad_sim_jobs_from_researcher_are_corrected(tmp_path):
    r = Run(tmp_path, holdout_cases=["c039"])
    intel = {a.name: a for a in r.start}
    (plan,) = r.done(intel["scout"])
    bad = {"jobs": [{"argv": ["sim", "--case", "c039"], "purpose": "peek"}]}
    (fix,) = r.done(plan, files={**_plan(r, []), "sim_jobs.json": bad})
    assert "reserved cases" in fix.brief
    good = {"jobs": [{"argv": ["sim", "--case", "c001"], "cases": ["c001"], "purpose": "coverage"}]}
    (sim,) = r.done(fix, files={**_plan(r, []), "sim_jobs.json": good})
    assert sim.name == "sim" and r.s["sims"]["S001"]["requester"] == "Researcher"
    assert r.data["surrogate-sims"]["rows"][0][0] == "S001"
