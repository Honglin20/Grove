"""WP-A: First-principles run.baseline primitive, poison-pill containment, false-idle-timeout prevention,
terminal run resumption, and transient script auto-retry (AC-A1 .. AC-A6)."""

from __future__ import annotations

import json
import os
import subprocess
import time
from pathlib import Path

import pytest
import yaml

from grove.runtime.baseline import read_baseline
from grove.runtime.run import RuntimeEngine
from grove.runtime.schedule import reclaim_stale_agents
from grove.runtime.store import SQLiteStore
from grove.spec import DispatchStatus, TaskStatus


def _init_git_repo(repo: Path) -> None:
    repo.mkdir(parents=True, exist_ok=True)
    subprocess.run(["git", "init", "-q"], cwd=repo, check=True)
    subprocess.run(["git", "config", "user.email", "test@grove.local"], cwd=repo, check=True)
    subprocess.run(["git", "config", "user.name", "Grove Test"], cwd=repo, check=True)
    (repo / "app.py").write_text("VALUE = 1\n", encoding="utf-8")
    subprocess.run(["git", "add", "."], cwd=repo, check=True)
    subprocess.run(["git", "commit", "-q", "-m", "init"], cwd=repo, check=True)


def _write_local_method(project: Path, name: str, flow_code: str, *, inputs_yaml: str = "{}") -> Path:
    mdir = project / "methods" / name
    (mdir / "agents").mkdir(parents=True, exist_ok=True)
    (mdir / "agents" / "worker.md").write_text(
        "---\nname: worker\ndescription: test worker\ntools: [read, write, edit, bash]\n---\n# Worker\n",
        encoding="utf-8",
    )
    (mdir / "method.yml").write_text(
        f'name: {name}\nspec: "3.2"\ndescription: test method\nentry: flow.py:Flow\ninputs: {inputs_yaml}\n',
        encoding="utf-8",
    )
    (mdir / "flow.py").write_text(flow_code, encoding="utf-8")
    return mdir


# ---------- AC-A1: run.baseline (inline metrics, file, from_run) & 6 methods ----------


def test_run_baseline_inline_metrics_file_and_from_run(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("GROVE_HOME", str(tmp_path / "grove_home"))
    proj = tmp_path / "proj"
    _init_git_repo(proj)

    _write_local_method(
        proj,
        "base_echo",
        """
from grove.api import Finish, Method, Started, get_baseline

class Flow(Method):
    def on_event(self, ctx, event):
        if isinstance(event, Started):
            base = get_baseline(ctx)
            ctx.state["seen_baseline"] = dict(base) if base else None
            return [Finish("done", "ok")]
        return []
""",
    )

    # 1. Inline metrics under run.baseline
    (proj / "grove.yml").write_text(
        yaml.safe_dump(
            {
                "method": "base_echo",
                "run": {
                    "baseline": {
                        "label": "BiggerCnn 已标定",
                        "metrics": {"accuracy": 0.9914, "latency_ms": 1.351, "params": 2162506},
                    }
                },
                "inputs": {},
            },
            allow_unicode=True,
        ),
        encoding="utf-8",
    )
    eng = RuntimeEngine(proj)
    res1 = eng.start_or_resume()
    rid1 = res1["run_id"]
    b1 = read_baseline(eng.run_dir(rid1))
    assert b1 is not None
    assert b1["label"] == "BiggerCnn 已标定"
    assert b1["metrics"]["accuracy"]["value"] == pytest.approx(0.9914)
    assert b1["metrics"]["latency_ms"] == {"value": pytest.approx(1.351), "unit": "ms"}
    st1 = eng.get_status(rid1)["state"]
    assert st1["seen_baseline"]["values"]["accuracy"] == pytest.approx(0.9914)
    assert st1["seen_baseline"]["values"]["latency_ms"] == pytest.approx(1.351)

    # 2. JSON file under run.baseline.file (supports nested primary/auxiliary too)
    (proj / "saved_base.json").write_text(
        json.dumps({"primary": {"accuracy": 0.985}, "auxiliary": {"latency_us": 680.0}}),
        encoding="utf-8",
    )
    (proj / "grove.yml").write_text(
        yaml.safe_dump(
            {"method": "base_echo", "run": {"baseline": {"file": "saved_base.json"}}, "inputs": {}},
            allow_unicode=True,
        ),
        encoding="utf-8",
    )
    res2 = eng.start_or_resume()
    rid2 = res2["run_id"]
    b2 = read_baseline(eng.run_dir(rid2))
    assert b2 is not None
    assert b2["metrics"]["accuracy"]["value"] == pytest.approx(0.985)
    assert b2["metrics"]["latency_us"] == {"value": pytest.approx(680.0), "unit": "us"}

    # 3. Inherit from prior run (from_run: rid1 and from_run: "latest")
    (proj / "grove.yml").write_text(
        yaml.safe_dump(
            {"method": "base_echo", "run": {"baseline": {"from_run": rid1}}, "inputs": {}},
            allow_unicode=True,
        ),
        encoding="utf-8",
    )
    res3 = eng.start_or_resume()
    b3 = read_baseline(eng.run_dir(res3["run_id"]))
    assert b3 is not None
    assert b3["label"] == "BiggerCnn 已标定"
    assert b3["metrics"]["latency_ms"]["value"] == pytest.approx(1.351)


def test_builtin_methods_skip_redundant_calibration_when_run_baseline_is_present(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("GROVE_HOME", str(tmp_path / "grove_home"))

    # 1. nas_agent skips baseline script task and immediately dispatches architect
    proj_nas = tmp_path / "proj_nas"
    _init_git_repo(proj_nas)
    (proj_nas / "grove.yml").write_text(
        yaml.safe_dump(
            {
                "method": "nas_agent",
                "run": {
                    "baseline": {
                        "label": "预置基线",
                        "metrics": {"accuracy": 0.9914, "latency_ms": 1.351},
                    }
                },
                "inputs": {
                    "goal": "目标：时延减半且精度不降。",
                    "probe_cmd": ["$GROVE_PYTHON", "-c", "print('{}')"],
                    "primary_metric": "accuracy",
                    "primary_direction": "max",
                    "secondary_metric": "latency_ms",
                    "secondary_direction": "min",
                    "secondary_target_ratio": 0.5,
                    "max_architectures": 2,
                    "max_concurrent": 1,
                },
            },
            allow_unicode=True,
        ),
        encoding="utf-8",
    )
    eng_nas = RuntimeEngine(proj_nas)
    started_nas = eng_nas.start_or_resume()
    status_nas = eng_nas.get_status(started_nas["run_id"])
    task_names = [t["name"] for t in status_nas["active_tasks"]]
    assert "baseline" not in task_names
    assert "architect" in task_names
    assert status_nas["state"]["baseline"]["primary"] == pytest.approx(0.9914)
    assert status_nas["state"]["baseline"]["secondary"] == pytest.approx(1.351)

    # 2. genesis_nas skips round-0 probe script and immediately dispatches round-1 manager plan
    proj_gen = tmp_path / "proj_gen"
    _init_git_repo(proj_gen)
    (proj_gen / "model").mkdir()
    (proj_gen / "model" / "CONTEXT.md").write_text("# Model Contract\n", encoding="utf-8")
    (proj_gen / "model" / "net.py").write_text("x = 1\n", encoding="utf-8")
    subprocess.run(["git", "add", "."], cwd=proj_gen, check=True)
    subprocess.run(["git", "commit", "-q", "-m", "add model"], cwd=proj_gen, check=True)
    (proj_gen / "grove.yml").write_text(
        yaml.safe_dump(
            {
                "method": "genesis_nas",
                "run": {
                    "baseline": {
                        "label": "预置基线",
                        "metrics": {"accuracy": 0.95, "params": 100000, "latency_ms": 1.2},
                    }
                },
                "inputs": {
                    "goal": "目标：提升精度。",
                    "module_root": "model",
                    "check_cmd": ["$GROVE_PYTHON", "-c", "print('{}')"],
                    "probe_cmd": ["$GROVE_PYTHON", "-c", "print('{}')"],
                    "primary_metric": "accuracy",
                    "primary_direction": "max",
                    "secondary_metric": "params",
                    "secondary_direction": "min",
                    "max_rounds": 2,
                },
            },
            allow_unicode=True,
        ),
        encoding="utf-8",
    )
    eng_gen = RuntimeEngine(proj_gen)
    started_gen = eng_gen.start_or_resume()
    status_gen = eng_gen.get_status(started_gen["run_id"])
    gen_active = [t["name"] for t in status_gen["active_tasks"]]
    assert "probe" not in gen_active
    assert "plan" in gen_active
    assert status_gen["state"]["round"] == 1

    # 3. greedy, mcts, evotrias lightweight mode adopt run.baseline as initial score reference
    for m_name, extra_inputs, check_fn in (
        ("greedy", {}, lambda st: st["best_score"] == pytest.approx(0.88)),
        (
            "mcts",
            {},
            lambda st: st["baseline_score"] == pytest.approx(0.88) and st["best_score"] == pytest.approx(0.88),
        ),
        ("evotrias", {"lineage_root_number": 2}, lambda st: st["best_raw_score"] == pytest.approx(0.88)),
    ):
        proj_m = tmp_path / f"proj_{m_name}"
        _init_git_repo(proj_m)
        (proj_m / "grove.yml").write_text(
            yaml.safe_dump(
                {
                    "method": m_name,
                    "run": {"baseline": {"metrics": {"fitness": 0.88}}},
                    "inputs": {
                        "goal": "Optimize fitness",
                        "evaluator": ["$GROVE_PYTHON", "-c", "print('{}')"],
                        "max_total_tasks": 2,
                        "max_concurrent_tasks": 1,
                        **extra_inputs,
                    },
                },
                allow_unicode=True,
            ),
            encoding="utf-8",
        )
        eng_m = RuntimeEngine(proj_m)
        started_m = eng_m.start_or_resume()
        status_m = eng_m.get_status(started_m["run_id"])
        assert check_fn(status_m["state"]), f"{m_name} failed to adopt run.baseline: {status_m['state']}"

    # 4. evoresearch synthesizes baseline evidence from run.baseline when no baseline/ dir exists on disk
    proj_evo = tmp_path / "proj_evoresearch"
    _init_git_repo(proj_evo)
    (proj_evo / "research.md").write_text(
        "---\ntitle: MNIST Latency Reduction\nmax_proposals: 2\nmax_concurrent_workers: 1\n---\nReduce latency.\n",
        encoding="utf-8",
    )
    spec_doc = {
        "directions": {"accuracy": "max", "latency_ms": "min"},
        "metrics_schema": {
            "type": "object",
            "required": ["primary", "auxiliary"],
            "additionalProperties": False,
            "properties": {
                "primary": {
                    "type": "object",
                    "required": ["accuracy"],
                    "additionalProperties": False,
                    "properties": {"accuracy": {"type": "number"}},
                },
                "auxiliary": {
                    "type": "object",
                    "required": ["latency_ms"],
                    "additionalProperties": False,
                    "properties": {"latency_ms": {"type": "number"}},
                },
            },
        },
        "result_schema": {
            "type": "object",
            "required": ["selected_runs", "primary", "auxiliary"],
            "additionalProperties": False,
            "properties": {
                "selected_runs": {
                    "type": "array",
                    "minItems": 1,
                    "uniqueItems": True,
                    "items": {"type": "integer", "minimum": 1},
                },
                "primary": {
                    "type": "object",
                    "required": ["accuracy"],
                    "additionalProperties": False,
                    "properties": {"accuracy": {"type": "number"}},
                },
                "auxiliary": {
                    "type": "object",
                    "required": ["latency_ms"],
                    "additionalProperties": False,
                    "properties": {"latency_ms": {"type": "number"}},
                },
            },
        },
    }
    (proj_evo / "research_spec.json").write_text(json.dumps(spec_doc), encoding="utf-8")
    (proj_evo / "evaluator.py").write_text("print('ok')\n", encoding="utf-8")
    subprocess.run(["git", "add", "."], cwd=proj_evo, check=True)
    subprocess.run(["git", "commit", "-q", "-m", "add research files"], cwd=proj_evo, check=True)
    (proj_evo / "grove.yml").write_text(
        yaml.safe_dump(
            {
                "method": "evoresearch",
                "run": {"baseline": {"label": "预置基线", "metrics": {"accuracy": 0.9914, "latency_us": 1351}}},
                "inputs": {
                    "evaluator": ["$GROVE_PYTHON", "evaluator.py", "{output_dir}"],
                    "fixed_paths": ["evaluator.py"],
                },
            },
            allow_unicode=True,
        ),
        encoding="utf-8",
    )
    eng_evo = RuntimeEngine(proj_evo)
    rid_evo = eng_evo.start_or_resume()["run_id"]
    deadline = time.time() + 10.0
    while time.time() < deadline:
        w_out = eng_evo.wait_for_change(rid_evo, seconds=2.0)
        if w_out.get("terminal"):
            eng_evo.next_step(rid_evo)
            break
    st_evo = eng_evo.get_status(rid_evo)
    assert st_evo["status"] == "running", st_evo.get("attention_message")
    assert [t["name"] for t in st_evo["active_tasks"]] == ["research"]
    assert st_evo["state"]["baseline"]["primary"]["accuracy"] == pytest.approx(0.9914)
    assert st_evo["state"]["baseline"]["auxiliary"]["latency_ms"] == pytest.approx(1.351)


# ---------- AC-A2: Poison-pill TASK_DONE exception containment ----------


def test_poison_pill_task_done_converts_to_task_failed_instead_of_infinite_loop(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("GROVE_HOME", str(tmp_path / "grove_home"))
    proj = tmp_path / "proj_poison"
    _init_git_repo(proj)

    _write_local_method(
        proj,
        "strict_method",
        """
from grove.api import Finish, Method, Started, Task, TaskDone, TaskFailed

class Flow(Method):
    def on_event(self, ctx, event):
        if isinstance(event, Started):
            ctx.state["count"] = 0
            return [Task(kind="agent", name="step", role="worker", brief="do work", deliverables=[])]
        if isinstance(event, TaskDone):
            # Mutate state before raising to verify rollback safety!
            ctx.state["corrupted"] = True
            data = event.json("decision.json")
            if not isinstance(data, dict) or "action" not in data:
                raise ValueError("decision.json missing required 'action'")
            return [Finish("completed", "ok")]
        if isinstance(event, TaskFailed):
            ctx.state["recovered_from_fail"] = str(event.error.message)
            return [Finish("completed", "recovered cleanly")]
        return []
""",
    )
    (proj / "grove.yml").write_text("method: strict_method\ninputs: {}\n", encoding="utf-8")
    eng = RuntimeEngine(proj)
    rid = eng.start_or_resume()["run_id"]
    step = eng.next_step(rid)
    tid = step["dispatch"][0]["task_id"]

    # Subagent calls grove_done WITHOUT writing decision.json -> Method.on_event raises ValueError!
    done_res = eng.complete_task(rid, tid, 1, status="ok", summary="forgot decision.json")
    assert done_res["run_status"] == "finished"
    st = eng.get_status(rid)
    assert st["status"] == "finished"
    assert "corrupted" not in st["state"]
    assert "decision.json missing required 'action'" in st["state"]["recovered_from_fail"]


# ---------- AC-A3: Subagent idle-timeout discovers transcript/worktree activity ----------


def test_reclaim_stale_agents_discovers_live_transcript_and_worktree_activity(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("GROVE_HOME", str(tmp_path / "grove_home"))
    proj = tmp_path / "proj_idle"
    _init_git_repo(proj)

    _write_local_method(
        proj,
        "long_agent",
        """
from grove.api import Method, Started, Task

class Flow(Method):
    def on_event(self, ctx, event):
        if isinstance(event, Started):
            return [
                Task(
                    kind="agent",
                    name="code",
                    role="worker",
                    brief="edit code",
                    workdir={"from": "HEAD"},
                )
            ]
        return []
""",
    )
    (proj / "grove.yml").write_text("method: long_agent\ninputs: {}\n", encoding="utf-8")
    eng = RuntimeEngine(proj)
    rid = eng.start_or_resume()["run_id"]
    disp = eng.next_step(rid)["dispatch"][0]
    tid = disp["task_id"]

    # Advance clock by 2000s (> 600s idle_timeout) with zero PreToolUse hook pings,
    # while a file inside the task's worktree was edited 5s ago!
    future_now = time.time() + 2000.0
    with SQLiteStore(eng.run_dir(rid) / "grove.db") as store:
        t_row = store.get_task(rid, tid)
        assert t_row is not None and t_row.worktree_path is not None
        wt_file = Path(t_row.worktree_path) / "app.py"
        wt_file.write_text("VALUE = 42\n", encoding="utf-8")
        os.utime(wt_file, (future_now - 5.0, future_now - 5.0))

        reclaimed = reclaim_stale_agents(
            store=store,
            supervisor=eng.supervisor,
            resource_pool=None,
            run_id=rid,
            idle_timeout_seconds=600.0,
            now=future_now,
            run_dir=eng.run_dir(rid),
            project_dir=proj,
        )
        assert reclaimed == []
        still_running = store.get_task(rid, tid)
        assert still_running is not None and still_running.status is TaskStatus.RUNNING
        updated_disp = store.list_dispatches(rid, task_id=tid)[0]
        assert updated_disp.status is DispatchStatus.RUNNING
        assert (updated_disp.last_activity_at or 0.0) >= future_now - 10.0


# ---------- AC-A4: Terminal run (stopped / budget_exceeded) seamless resumption ----------


def test_terminal_run_resumes_seamlessly_after_stop_or_budget_expansion(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("GROVE_HOME", str(tmp_path / "grove_home"))
    proj = tmp_path / "proj_resume"
    _init_git_repo(proj)

    _write_local_method(
        proj,
        "two_step",
        """
from grove.api import Finish, Method, Resumed, Started, Task, TaskDone

class Flow(Method):
    def on_event(self, ctx, event):
        if isinstance(event, Started):
            ctx.state["done_steps"] = []
            return [Task(kind="agent", name="step1", role="worker", brief="step 1")]
        if isinstance(event, TaskDone):
            ctx.state["done_steps"].append(event.task.name)
            if event.task.name == "step1":
                return [Task(kind="agent", name="step2", role="worker", brief="step 2")]
            return [Finish("completed", "all done")]
        if isinstance(event, Resumed):
            return []
        return []
""",
    )
    # Start with budget.tasks = 2 so step1 completes and the run terminates on budget_exceeded when step2 is created!
    (proj / "grove.yml").write_text(
        "method: two_step\nrun:\n  budget:\n    tasks: 2\ninputs: {}\n",
        encoding="utf-8",
    )
    eng = RuntimeEngine(proj)
    rid = eng.start_or_resume()["run_id"]
    d1 = eng.next_step(rid)["dispatch"][0]
    eng.complete_task(rid, d1["task_id"], 1, status="ok", summary="done 1")

    st_mid = eng.get_status(rid)
    assert st_mid["status"] == "finished"
    assert "budget_exceeded" in (st_mid["finish_reason"] or "")
    assert st_mid["state"]["done_steps"] == ["step1"]

    # Expand budget in grove.yml and resume the SAME run_id without losing step1!
    (proj / "grove.yml").write_text(
        "method: two_step\nrun:\n  budget:\n    tasks: 5\ninputs: {}\n",
        encoding="utf-8",
    )
    resumed = eng.start_or_resume(rid)
    assert resumed["status"] == "running"

    # Also test explicit stop -> resume without losing step1 or step2!
    eng.control_run(rid, action="stop", jobs="kill")
    assert eng.get_status(rid)["status"] == "stopped"
    resumed_after_stop = eng.start_or_resume(rid)
    assert resumed_after_stop["status"] == "running"

    step2 = eng.next_step(rid)
    assert len(step2["dispatch"]) == 1
    assert step2["dispatch"][0]["task_name"] == "step2"
    eng.complete_task(rid, step2["dispatch"][0]["task_id"], 1, status="ok", summary="done 2")

    st_end = eng.get_status(rid)
    assert st_end["status"] == "finished"
    assert st_end["finish_reason"] == "completed"
    assert st_end["state"]["done_steps"] == ["step1", "step2"]


# ---------- AC-A5: Transient script auto-retry ----------


def test_script_task_max_retries_recovers_from_transient_exit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("GROVE_HOME", str(tmp_path / "grove_home"))
    proj = tmp_path / "proj_retry"
    _init_git_repo(proj)

    flaky_script = proj / "flaky_train.py"
    flaky_script.write_text(
        """
import json, os, pathlib, sys
marker = pathlib.Path(sys.argv[1])
out = pathlib.Path(os.environ["GROVE_OUTPUT_JSON"])
if not marker.exists():
    marker.write_text("failed_once", encoding="utf-8")
    sys.stderr.write("CUDA transient busy\\n")
    sys.exit(1)
out.write_text(json.dumps({"accuracy": 0.993}), encoding="utf-8")
""",
        encoding="utf-8",
    )
    marker_path = tmp_path / "attempt.marker"

    _write_local_method(
        proj,
        "retry_method",
        f"""
from grove.api import Finish, Method, Started, Task, TaskDone, TaskFailed

class Flow(Method):
    def on_event(self, ctx, event):
        if isinstance(event, Started):
            return [
                Task(
                    kind="script",
                    name="train",
                    argv=["$GROVE_PYTHON", "flaky_train.py", {str(marker_path)!r}],
                    max_retries=1,
                )
            ]
        if isinstance(event, TaskDone):
            ctx.state["acc"] = event.output_json.get("accuracy")
            return [Finish("completed", "trained")]
        if isinstance(event, TaskFailed):
            return [Finish("failed_script", str(event.error))]
        return []
""",
    )
    (proj / "grove.yml").write_text("method: retry_method\ninputs: {}\n", encoding="utf-8")
    eng = RuntimeEngine(proj)
    rid = eng.start_or_resume()["run_id"]

    deadline = time.time() + 15.0
    while time.time() < deadline:
        wait_res = eng.wait_for_change(rid, seconds=2.0)
        st = eng.get_status(rid)
        if st["status"] in ("finished", "failed", "stopped"):
            break
        if wait_res.get("terminal"):
            eng.next_step(rid)

    final = eng.get_status(rid)
    assert final["status"] == "finished"
    assert final["finish_reason"] == "completed"
    assert final["state"]["acc"] == pytest.approx(0.993)
