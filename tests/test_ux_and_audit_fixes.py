"""Regression suite for Spec v3.2 UX enhancements and cross-evaluation bug fixes.

Covers:
1. Decision 1: Zero new MCP tools (9 total) + no-arg `grove prepare` method catalog discovery,
   corrupted `grove.yml` tolerance (`existing_config_error`), and `concurrency_hint`.
2. Decision 2: `control_run` default `jobs="kill"` + `jobs="wait"` live-job guard blocking new
   runs until leftover OS jobs exit or `control_run(..., jobs="kill")` cleans them up.
3. Decision 3: `prof_opt` removal (only 4 built-in methods remain) while generic `steps` SVG
   chart rendering remains healthy.
4. Decision 4: Domain-neutral `Finish.task_id` persistence + polymorphic `grove apply` (0-arg
   defaults, candidate metadata alias lookup, single-file deliverable mode, Git worktree
   `--in-place`, post-run edit overwrite protection, `--force`, and `--branch --checkout`).
5. Cross-evaluation bug fixes: `$GROVE_PYTHON` expansion & `until_regex` non-latching in
   `grove_watch`, OpenCode camelCase `filePath` guard/binding, MCTS dead-child recovery & Note
   slot preservation, ChartKit card `tidy()` & `insp` dashed edges, archive deliverables +
   `apply_command`, and sibling transcript `exclude_agent_ids`.
"""

from __future__ import annotations

import io
import json
import os
import signal
import subprocess
import sys
import time
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any

import pytest

from grove import cli
from grove.host.transcripts import find_transcript, forget_transcripts
from grove.plot.charts import render_panel_svg
from grove.runtime.run import ActiveRunExistsError, RuntimeEngine
from grove.spec import MCP_TOOL_NAMES


@pytest.fixture(autouse=True)
def _isolated_grove_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Any:
    isolated = tmp_path / "grove_home"
    monkeypatch.setenv("GROVE_HOME", str(isolated))
    yield isolated

    web_meta = isolated / "web.json"
    if web_meta.is_file():
        try:
            pid = int(json.loads(web_meta.read_text(encoding="utf-8")).get("pid") or 0)
            if pid > 0:
                os.kill(pid, signal.SIGTERM)
        except Exception:
            pass


def _init_git_repo(root: Path) -> Path:
    root.mkdir(parents=True, exist_ok=True)
    subprocess.run(["git", "init", "-q"], cwd=root, check=True)
    subprocess.run(["git", "config", "user.email", "test@example.com"], cwd=root, check=True)
    subprocess.run(["git", "config", "user.name", "Test User"], cwd=root, check=True)
    return root


# ---------------------------------------------------------------------------
# Decision 1 & 3: 9 MCP Tools, Method Catalog Discovery, prof_opt Removed
# ---------------------------------------------------------------------------


def test_method_discovery_catalog_builtins_and_cli_prepare_no_args(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert len(MCP_TOOL_NAMES) == 9

    proj = tmp_path / "proj"
    proj.mkdir(parents=True)

    # Add a local custom method to verify project-local discovery alongside built-ins
    local_m = proj / "methods" / "custom_local"
    local_m.mkdir(parents=True)
    (local_m / "method.yml").write_text(
        "name: custom_local\n"
        'spec: "3.2"\n'
        "description: Custom project-local search flow\n"
        "when_to_use:\n"
        '  - "Project-specific custom benchmark"\n'
        "constraints:\n"
        '  - "Requires local dataset"\n'
        'recommended_max_parallel: "4"\n'
        "entry: flow.py:CustomFlow\n"
        "inputs: {}\n",
        encoding="utf-8",
    )
    (local_m / "flow.py").write_text(
        "from grove.api import Finish, Method\n"
        "class CustomFlow(Method):\n"
        "    def on_event(self, ctx, event):\n"
        "        return [Finish('completed', summary='ok')]\n",
        encoding="utf-8",
    )

    eng = RuntimeEngine(proj)
    cat = eng.prepare()
    assert "methods" in cat
    assert cat["active_run"] is None
    by_name = {m["name"]: m for m in cat["methods"]}

    assert "prof_opt" not in by_name
    for builtin_name in ("evoresearch", "evotrias", "genesis_nas", "greedy", "mcts", "nas_agent"):
        assert builtin_name in by_name
        entry = by_name[builtin_name]
        assert entry["source"] == "builtin"
        assert entry["description"]
        assert len(entry["when_to_use"]) >= 1
        assert len(entry["constraints"]) >= 1
        assert entry["recommended_max_parallel"]

    assert by_name["custom_local"]["source"] == "project"
    assert by_name["custom_local"]["recommended_max_parallel"] == "4"

    # Verify CLI `grove prepare --json` works without a positional method argument
    buf = io.StringIO()
    monkeypatch.setattr(sys, "stdout", buf)
    rc = cli.main(["prepare", "--project-dir", str(proj), "--json"])
    assert rc == 0
    cli_payload = json.loads(buf.getvalue())
    assert {m["name"] for m in cli_payload["methods"]} >= {
        "evotrias",
        "greedy",
        "mcts",
        "nas_agent",
        "evoresearch",
        "genesis_nas",
        "custom_local",
    }


def test_prepare_tolerates_corrupt_grove_yml_and_emits_concurrency_hint(tmp_path: Path) -> None:
    proj = tmp_path / "bad_cfg_proj"
    proj.mkdir(parents=True)
    (proj / "grove.yml").write_text("method: greedy\ninputs: [unterminated\n", encoding="utf-8")

    eng = RuntimeEngine(proj)
    prep = eng.prepare("greedy")
    assert prep["method"] == "greedy"
    assert prep.get("existing_config_error")

    # Now write valid grove.yml where max_concurrent_tasks > run.max_parallel
    (proj / "grove.yml").write_text(
        "method: greedy\n"
        "run:\n"
        "  max_parallel: 1\n"
        "inputs:\n"
        "  goal: opt\n"
        "  evaluator: ['$GROVE_PYTHON', 'eval.py']\n"
        "  max_concurrent_tasks: 4\n",
        encoding="utf-8",
    )
    prep2 = eng.prepare("greedy")
    assert "existing_config_error" not in prep2
    assert "concurrency_hint" in prep2
    assert "4" in prep2["concurrency_hint"] and "1" in prep2["concurrency_hint"]


# ---------------------------------------------------------------------------
# Decision 2: Stop Default jobs="kill" & jobs="wait" Live-Job Guard
# ---------------------------------------------------------------------------


def _write_long_script_method(proj: Path) -> None:
    mdir = proj / "methods" / "sleeper"
    mdir.mkdir(parents=True, exist_ok=True)
    (mdir / "method.yml").write_text(
        "name: sleeper\n"
        'spec: "3.2"\n'
        "description: Spawns a long script job holding a token\n"
        "entry: flow.py:Sleeper\n"
        "inputs: {}\n",
        encoding="utf-8",
    )
    (mdir / "flow.py").write_text(
        "from grove.api import Method, Started, Task\n"
        "class Sleeper(Method):\n"
        "    def on_event(self, ctx, event):\n"
        "        if isinstance(event, Started):\n"
        "            return [Task(kind='script', name='hold', argv=['$GROVE_PYTHON', '-c',"
        " 'import time; time.sleep(30)'], resources={'slot': 1})]\n"
        "        return []\n",
        encoding="utf-8",
    )
    (proj / "grove.yml").write_text(
        "method: sleeper\n"
        "run:\n"
        "  max_parallel: 1\n"
        "  resources:\n"
        "    slot:\n"
        "      tokens: ['A']\n"
        "inputs: {}\n",
        encoding="utf-8",
    )


def test_control_stop_defaults_to_kill_and_wait_blocks_new_run_until_killed(tmp_path: Path) -> None:
    proj = tmp_path / "stop_proj"
    _write_long_script_method(proj)
    eng = RuntimeEngine(proj)

    # 1. Default stop (`jobs` omitted -> "kill") immediately terminates child job & frees project
    r1 = eng.start_or_resume()["run_id"]
    eng.next_step(r1)
    ctrl_default = eng.control_run(r1)
    assert ctrl_default["jobs_policy"] == "kill"
    with eng._open_store(r1) as st1:
        assert len(st1.list_jobs(r1, active_only=True)) == 0

    # No-arg catalog prepare works even while a run is active, and Run 2 starts immediately after default kill
    r2 = eng.start_or_resume()["run_id"]
    eng.next_step(r2)
    cat_active = eng.prepare()
    assert cat_active["active_run"] is not None
    assert cat_active["active_run"]["run_id"] == r2

    # 2. Explicit `jobs="wait"` leaves OS job running and blocks Run 3 until cleaned up
    ctrl_wait = eng.control_run(r2, jobs="wait")
    assert ctrl_wait["jobs_policy"] == "wait"
    with eng._open_store(r2) as st2:
        assert len(st2.list_jobs(r2, active_only=True)) == 1

    with pytest.raises(ActiveRunExistsError) as exc_info:
        eng.start_or_resume()
    assert exc_info.value.run_id == r2
    assert "stopping" in exc_info.value.status

    # Calling control_run(..., jobs="kill") on the STOPPED run cleans up the lingering job
    eng.control_run(r2, jobs="kill")
    with eng._open_store(r2) as st2_after:
        assert len(st2_after.list_jobs(r2, active_only=True)) == 0

    r3 = eng.start_or_resume()["run_id"]
    assert r3 != r2
    eng.control_run(r3)


# ---------------------------------------------------------------------------
# Decision 4: Finish.task_id & Polymorphic `grove apply` (Single-File + Git)
# ---------------------------------------------------------------------------


def test_polymorphic_apply_single_file_mode_alias_and_overwrite_protection(tmp_path: Path) -> None:
    proj = tmp_path / "single_file_proj"
    proj.mkdir(parents=True)
    (proj / "solver.py").write_text("VALUE = 1\n", encoding="utf-8")
    (proj / "eval.py").write_text(
        "import argparse, importlib.util, json\n"
        "p = argparse.ArgumentParser()\n"
        "p.add_argument('--artifact'); p.add_argument('--out')\n"
        "a = p.parse_args()\n"
        "spec = importlib.util.spec_from_file_location('sol', a.artifact)\n"
        "mod = importlib.util.module_from_spec(spec); spec.loader.exec_module(mod)\n"
        "with open(a.out, 'w', encoding='utf-8') as f:\n"
        "    json.dump({'score': float(mod.VALUE)}, f)\n",
        encoding="utf-8",
    )
    (proj / "grove.yml").write_text(
        "method: greedy\n"
        "run:\n"
        "  max_parallel: 1\n"
        "inputs:\n"
        "  goal: maximize VALUE\n"
        "  evaluator: ['$GROVE_PYTHON', 'eval.py', '--artifact', '$ARTIFACT', '--out', '$OUTPUT_JSON']\n"
        "  artifact: solver.py\n"
        "  initial_program: solver.py\n"
        "  use_worktree: false\n"
        "  max_total_tasks: 2\n"
        "  max_concurrent_tasks: 1\n"
        "  score_key: score\n",
        encoding="utf-8",
    )

    eng = RuntimeEngine(proj)
    rid = eng.start_or_resume()["run_id"]

    # Candidate 1 (c0001): VALUE = 42
    step1 = eng.next_step(rid)
    d1 = step1["dispatch"][0]
    t1_dir = proj / ".grove" / "runs" / rid / "tasks" / d1["task_id"]
    (t1_dir / "solver.py").write_text("VALUE = 42\n", encoding="utf-8")
    (t1_dir / "plan.json").write_text(json.dumps({"hypothesis": "set 42"}), encoding="utf-8")
    eng.complete_task(rid, d1["task_id"], d1["dispatch"], summary="set 42")

    # Poll until script eval for c0001 completes and c0002 is dispatched
    deadline = time.time() + 10.0
    step2: dict[str, Any] = {}
    while time.time() < deadline:
        step2 = eng.next_step(rid)
        if step2["dispatch"]:
            break
        time.sleep(0.05)
    assert step2["dispatch"], "Expected c0002 dispatch"

    # Candidate 2 (c0002): VALUE = 7 (worse than 42, so c0001 remains best!)
    d2 = step2["dispatch"][0]
    t2_dir = proj / ".grove" / "runs" / rid / "tasks" / d2["task_id"]
    (t2_dir / "solver.py").write_text("VALUE = 7\n", encoding="utf-8")
    (t2_dir / "plan.json").write_text(json.dumps({"hypothesis": "set 7"}), encoding="utf-8")
    eng.complete_task(rid, d2["task_id"], d2["dispatch"], summary="set 7")

    final_step: dict[str, Any] = {}
    while time.time() < deadline:
        final_step = eng.next_step(rid)
        if final_step.get("finished") is not None:
            break
        time.sleep(0.05)

    assert final_step.get("finished") is not None
    assert final_step["finished"]["task_id"] == d1["task_id"]
    assert "grove apply" in final_step["finished"]["apply_command"]

    st = eng.get_status(rid)
    assert st["finish_task_id"] == d1["task_id"]
    assert "grove apply" in st["apply_command"]

    # Zero-arg preview returns diff without touching project_dir/solver.py
    preview = eng.apply_task_snapshot()
    assert preview["mode"] == "deliverables"
    assert preview["task_id"] == d1["task_id"]
    assert preview["in_place"] is False
    assert "+VALUE = 42" in preview["result"]
    assert (proj / "solver.py").read_text(encoding="utf-8") == "VALUE = 1\n"

    # Candidate alias lookup ("c0002") resolves to d2["task_id"]
    alias_preview = eng.apply_task_snapshot("c0002")
    assert alias_preview["task_id"] == d2["task_id"]
    assert "+VALUE = 7" in alias_preview["result"]

    # Overwrite protection if user edited solver.py after run completed
    (proj / "solver.py").write_text("VALUE = 999  # manual user edit\n", encoding="utf-8")
    future_ts = time.time() + 5.0
    os.utime(proj / "solver.py", (future_ts, future_ts))
    with pytest.raises(RuntimeError, match="--force"):
        eng.apply_task_snapshot(in_place=True)

    # With force=True, writes winning artifact cleanly without dumping scratch plan.json
    applied = eng.apply_task_snapshot(in_place=True, force=True)
    assert applied["in_place"] is True
    assert "solver.py" in applied["result"]
    assert (proj / "solver.py").read_text(encoding="utf-8") == "VALUE = 42\n"
    assert not (proj / "plan.json").exists()


def test_polymorphic_apply_git_worktree_in_place_and_branch_checkout(tmp_path: Path) -> None:
    proj = _init_git_repo(tmp_path / "git_apply_proj")
    (proj / ".gitattributes").write_text("*.py text eol=crlf\n", encoding="utf-8")
    (proj / "app.py").write_text("X = 1\n", encoding="utf-8")
    (proj / "obsolete.py").write_text("OLD = True\n", encoding="utf-8")
    mdir = proj / "methods" / "wt_flow"
    (mdir / "agents").mkdir(parents=True)
    (mdir / "method.yml").write_text(
        "name: wt_flow\n"
        'spec: "3.2"\n'
        "description: Worktree winning snapshot test\n"
        "entry: flow.py:WtFlow\n"
        "inputs: {}\n",
        encoding="utf-8",
    )
    (mdir / "flow.py").write_text(
        "from grove.api import Finish, Method, Started, Task, TaskDone\n"
        "class WtFlow(Method):\n"
        "    def on_event(self, ctx, event):\n"
        "        if isinstance(event, Started):\n"
        "            return [Task(kind='agent', name='code', role='dev', workdir={'from': 'HEAD'},"
        " brief='edit', meta={'candidate_id': 'c0001'})]\n"
        "        if isinstance(event, TaskDone):\n"
        "            return [Finish('completed', summary='done', task_id=event.task.id)]\n"
        "        return []\n",
        encoding="utf-8",
    )
    (mdir / "agents" / "dev.md").write_text(
        "---\nname: dev\ndescription: dev\ntools: [read, write, edit]\n---\nEdit files.\n",
        encoding="utf-8",
    )
    subprocess.run(["git", "add", "."], cwd=proj, check=True)
    subprocess.run(["git", "commit", "-q", "-m", "base"], cwd=proj, check=True)

    (proj / "grove.yml").write_text("method: wt_flow\nrun:\n  max_parallel: 1\ninputs: {}\n", encoding="utf-8")

    eng = RuntimeEngine(proj)
    rid = eng.start_or_resume()["run_id"]
    d = eng.next_step(rid)["dispatch"][0]
    wt_dir = proj / ".grove" / "wt" / rid / d["task_id"]
    (wt_dir / "app.py").write_text("X = 100\n", encoding="utf-8")
    (wt_dir / "added.py").write_text("NEW = 1\n", encoding="utf-8")
    (wt_dir / "obsolete.py").unlink()

    eng.complete_task(rid, d["task_id"], d["dispatch"], summary="ship changes")
    fin = eng.next_step(rid)
    assert fin["finished"]["task_id"] == d["task_id"]

    # Dirty local edit blocks --in-place without --force
    (proj / "app.py").write_text("X = -5\n", encoding="utf-8")
    with pytest.raises(RuntimeError, match="--force"):
        eng.apply_task_snapshot(in_place=True)

    # Restore the clean CRLF checkout (the committed blob uses LF).
    (proj / "app.py").write_bytes(b"X = 1\r\n")
    res = eng.apply_task_snapshot(in_place=True)
    assert res["in_place"] is True
    assert (proj / "app.py").read_text(encoding="utf-8") == "X = 100\n"
    assert (proj / "added.py").read_text(encoding="utf-8") == "NEW = 1\n"
    assert not (proj / "obsolete.py").exists()

    # Restore working tree to HEAD and test --branch with --checkout
    subprocess.run(["git", "checkout", "HEAD", "--", "app.py", "obsolete.py"], cwd=proj, check=True)
    (proj / "added.py").unlink()
    res_branch = eng.apply_task_snapshot(branch="feat/winner", checkout=True)
    assert res_branch["branch"] == "feat/winner"
    assert res_branch["checkout"] is True
    cur_branch = subprocess.run(
        ["git", "rev-parse", "--abbrev-ref", "HEAD"], cwd=proj, check=True, capture_output=True, text=True
    ).stdout.strip()
    assert cur_branch == "feat/winner"
    assert (proj / "app.py").read_text(encoding="utf-8") == "X = 100\n"


# ---------------------------------------------------------------------------
# Audit Bug Fixes: grove_watch, OpenCode Hook, MCTS, ChartKit, Archive, Transcripts
# ---------------------------------------------------------------------------


def test_watch_job_expands_grove_python_and_does_not_latch_until_regex(tmp_path: Path) -> None:
    proj = tmp_path / "watch_proj"
    mdir = proj / "methods" / "wflow"
    (mdir / "agents").mkdir(parents=True)
    (mdir / "method.yml").write_text(
        'name: wflow\nspec: "3.2"\ndescription: watch test\nentry: flow.py:WFlow\ninputs: {}\n',
        encoding="utf-8",
    )
    (mdir / "flow.py").write_text(
        "from grove.api import Finish, Method, Started, Task, TaskDone\n"
        "class WFlow(Method):\n"
        "    def on_event(self, ctx, event):\n"
        "        if isinstance(event, Started):\n"
        "            return [Task(kind='agent', name='work', role='runner', brief='run watch')]\n"
        "        if isinstance(event, TaskDone):\n"
        "            return [Finish('completed', summary='done')]\n"
        "        return []\n",
        encoding="utf-8",
    )
    (mdir / "agents" / "runner.md").write_text(
        "---\nname: runner\ndescription: runner\ntools: [bash]\n---\nRun.\n",
        encoding="utf-8",
    )
    (proj / "grove.yml").write_text("method: wflow\nrun:\n  max_parallel: 1\ninputs: {}\n", encoding="utf-8")

    eng = RuntimeEngine(proj)
    rid = eng.start_or_resume()["run_id"]
    d = eng.next_step(rid)["dispatch"][0]

    code = (
        "import sys, time\n"
        "print('READY_WARMUP', flush=True)\n"
        "time.sleep(0.35)\n"
        "print('READY_FINAL_DONE', flush=True)\n"
    )
    w1 = eng.watch_subprocess(
        rid,
        d["task_id"],
        argv=["$GROVE_PYTHON", "-c", code],
        until_regex="READY_",
        timeout=10.0,
    )
    assert w1["event"] == "until_matched"
    assert "READY_WARMUP" in (w1["matched_line"] or "")

    # Continuation call WITHOUT until_regex must wait for process exit, NOT re-match READY_FINAL_DONE early!
    w2 = eng.watch_subprocess(
        rid,
        d["task_id"],
        job_id=w1["job_id"],
        from_offset=w1["next_offset"],
        timeout=10.0,
    )
    assert w2["event"] == "exited"
    assert w2["exit_code"] == 0


def test_opencode_camelcase_filepath_binds_order_and_blocks_hidden_paths(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    proj = _init_git_repo(tmp_path / "oc_proj")
    (proj / "secret.txt").write_text("TOP_SECRET\n", encoding="utf-8")
    mdir = proj / "methods" / "oc_m"
    (mdir / "agents").mkdir(parents=True)
    (mdir / "method.yml").write_text(
        'name: oc_m\nspec: "3.2"\ndescription: oc\nentry: flow.py:OcM\ninputs: {}\n',
        encoding="utf-8",
    )
    (mdir / "flow.py").write_text(
        "from grove.api import Method, Started, Task\n"
        "class OcM(Method):\n"
        "    def on_event(self, ctx, event):\n"
        "        if isinstance(event, Started):\n"
        "            return [Task(kind='agent', name='t', role='r', workdir={'from': 'HEAD'}, brief='go')]\n"
        "        return []\n",
        encoding="utf-8",
    )
    (mdir / "agents" / "r.md").write_text("---\nname: r\ndescription: r\ntools: [read]\n---\ngo\n", encoding="utf-8")
    subprocess.run(["git", "add", "."], cwd=proj, check=True)
    subprocess.run(["git", "commit", "-q", "-m", "init"], cwd=proj, check=True)

    (proj / "grove.yml").write_text(
        "method: oc_m\nrun:\n  workspace:\n    hidden_paths: ['secret.txt']\ninputs: {}\n",
        encoding="utf-8",
    )

    eng = RuntimeEngine(proj)
    rid = eng.start_or_resume()["run_id"]
    d = eng.next_step(rid)["dispatch"][0]

    # 1. OpenCode Read with camelCase `filePath` on order.md binds agent_id
    payload_bind = json.dumps(
        {
            "agent_id": "oc-agent-77",
            "tool_name": "read",
            "tool_input": {"filePath": d["order_path"]},
        }
    )
    monkeypatch.setattr(sys, "stdin", io.StringIO(payload_bind))
    rc_bind = cli.main(["hook", "opencode", "PreToolUse", "--project-dir", str(proj)])
    assert rc_bind == 0

    # 2. Bound agent attempting to read hidden `secret.txt` via camelCase `filePath` is blocked (rc == 2)
    payload_secret = json.dumps(
        {
            "agent_id": "oc-agent-77",
            "tool_name": "read",
            "tool_input": {"filePath": str(proj / "secret.txt")},
        }
    )
    monkeypatch.setattr(sys, "stdin", io.StringIO(payload_secret))
    monkeypatch.setattr(sys, "stderr", io.StringIO())
    rc_block = cli.main(["hook", "opencode", "PreToolUse", "--project-dir", str(proj)])
    assert rc_block == 2

    eng.control_run(rid)


def test_mcts_recovers_from_dead_children_and_notes_do_not_consume_planned_root_slots(tmp_path: Path) -> None:
    proj = tmp_path / "mcts_proj"
    proj.mkdir(parents=True)
    (proj / "sol.py").write_text("X = 0\n", encoding="utf-8")
    (proj / "eval_mcts.py").write_text(
        "import importlib.util, json, sys\n"
        "spec = importlib.util.spec_from_file_location('sol', sys.argv[1])\n"
        "mod = importlib.util.module_from_spec(spec); spec.loader.exec_module(mod)\n"
        "if getattr(mod, 'X', 0) <= 0:\n"
        "    sys.exit(1)\n"
        "with open(sys.argv[2], 'w', encoding='utf-8') as f:\n"
        "    json.dump({'fitness': float(mod.X)}, f)\n",
        encoding="utf-8",
    )
    (proj / "grove.yml").write_text(
        "method: mcts\n"
        "run:\n"
        "  max_parallel: 2\n"
        "inputs:\n"
        "  goal: maximize score\n"
        "  evaluator: ['$GROVE_PYTHON', 'eval_mcts.py', '$ARTIFACT', '$OUTPUT_JSON']\n"
        "  artifact: sol.py\n"
        "  max_total_tasks: 6\n"
        "  max_concurrent_tasks: 1\n"
        "  max_children_per_node: 2\n"
        "  max_debug_attempts: 0\n",
        encoding="utf-8",
    )

    eng = RuntimeEngine(proj)
    rid = eng.start_or_resume()["run_id"]

    # Inject 2 user notes right at start: they attach to root, but must NOT consume root's 2 planned slots
    eng.add_note(rid, "Try idea A")
    eng.add_note(rid, "Try idea B")

    seen_implement_tasks = 0
    deadline = time.time() + 20.0
    while time.time() < deadline:
        step = eng.next_step(rid)
        if step.get("finished") is not None:
            break
        if not step["dispatch"]:
            time.sleep(0.05)
            continue
        for disp in step["dispatch"]:
            seen_implement_tasks += 1
            tdir = proj / ".grove" / "runs" / rid / "tasks" / disp["task_id"]
            # Candidates 1 and 4 succeed (avoiding CONSECUTIVE_FAIL_ATTENTION=5); other children fail evaluation
            val = 1 if seen_implement_tasks in (1, 4) else 0
            (tdir / "sol.py").write_text(f"X = {val}\n", encoding="utf-8")
            (tdir / "plan.json").write_text(json.dumps({"approach": f"try {val}"}), encoding="utf-8")
            eng.complete_task(rid, disp["task_id"], disp["dispatch"], summary=f"X={val}")

    st = eng.get_status(rid)
    assert st["status"] == "finished"
    with eng._open_store(rid) as store:
        agent_tasks = [t for t in store.list_tasks(rid) if str(t.kind) == "agent"]
    # 6 planned MCTS expansions + 2 user-note expansions = 8 agent tasks
    # (neither notes nor dead children starved planned slots)
    assert len(agent_tasks) == 8


def test_chartkit_lineage_cards_tidy_and_insp_dashed_edges_plus_steps_svg() -> None:
    lineage_panel = {
        "id": "lin",
        "type": "lineage",
        "title": "谱系",
        "data": {
            "lanes": [{"id": "l0", "label": "Lane 0"}, {"id": "l1", "label": "Lane 1"}],
            "best": "c2",
            "nodes": [
                {
                    "id": "r0",
                    "lane": "l0",
                    "gen": 0,
                    "order": 1,
                    "state": "done",
                    "score": 1.0,
                    "name": "Root 0",
                    "summary": "base",
                },
                {
                    "id": "r1",
                    "lane": "l1",
                    "gen": 0,
                    "order": 2,
                    "state": "done",
                    "score": 1.2,
                    "name": "Root 1",
                    "summary": "alt",
                },
                {
                    "id": "c1",
                    "parent": "r0",
                    "lane": "l0",
                    "gen": 1,
                    "order": 3,
                    "state": "done",
                    "score": 1.5,
                    "name": "Child 1",
                    "summary": "branch a",
                },
                {
                    "id": "c2",
                    "parent": "r0",
                    "insp": ["r1"],
                    "lane": "l0",
                    "gen": 1,
                    "order": 4,
                    "state": "best",
                    "score": 2.0,
                    "name": "Child 2",
                    "summary": "cross-pollinated",
                },
            ],
        },
    }
    svg, legend = render_panel_svg(lineage_panel)
    assert "跨分支参考" in legend
    assert 'class="ref"' in svg
    assert "stroke-dasharray:4 4" in svg

    # Verify cards have zero vertical overlap
    ns = "{http://www.w3.org/2000/svg}"
    root = ET.fromstring(svg)
    boxes: list[tuple[float, float, float, float]] = []
    for g in root.iter(f"{ns}g"):
        if g.attrib.get("class") != "lineage-node":
            continue
        tx, ty = (float(v) for v in g.attrib["transform"][len("translate(") : -1].split(","))
        rect = next(r for r in g.iter(f"{ns}rect") if r.attrib.get("class") == "card")
        boxes.append((tx, ty, float(rect.attrib["width"]), float(rect.attrib["height"])))
    assert len(boxes) == 4
    for i, (ax, ay, aw, ah) in enumerate(boxes):
        for bx, by, bw, bh in boxes[i + 1 :]:
            ox = min(ax + aw, bx + bw) - max(ax, bx)
            oy = min(ay + ah, by + bh) - max(ay, by)
            assert not (ox > 0.5 and oy > 0.5)

    # Generic `steps` chart renderer still works cleanly without prof_opt
    steps_panel = {
        "id": "pipeline",
        "type": "steps",
        "title": "Pipeline Steps",
        "data": {
            "steps": [
                {"id": "s1", "title": "Draft", "status": "done", "next": "s2"},
                {"id": "s2", "title": "Verify", "status": "running"},
            ],
        },
    }
    steps_svg, _ = render_panel_svg(steps_panel)
    assert "<svg" in steps_svg and "Draft" in steps_svg and "Verify" in steps_svg


def test_archive_bundles_deliverables_and_apply_command_and_transcript_excludes_bound_siblings(
    tmp_path: Path,
) -> None:
    # 1. Transcript exclusion test: retry dispatch on SAME task_id must not steal bound dispatch 1's transcript
    fake_home = tmp_path / "claude_home"
    proj_path = tmp_path / "proj"
    subagents_dir = fake_home / "projects" / "-other-key" / "sess" / "subagents"
    subagents_dir.mkdir(parents=True)

    order_d1 = f"{proj_path}/.grove/runs/r1/tasks/t-0001/order.md"
    (subagents_dir / "agent-boundA.jsonl").write_text(
        json.dumps({"type": "user", "message": {"role": "user", "content": f"grove-work-order: {order_d1}"}}) + "\n",
        encoding="utf-8",
    )

    # Unbound dispatch 2 searching for t-0001 while excluding sibling boundA must return None (not steal boundA!)
    miss = find_transcript(
        proj_path,
        "r1",
        "t-0001",
        agent_id=None,
        exclude_agent_ids=("boundA",),
        homes=[("claude", fake_home)],
    )
    assert miss is None

    # Once dispatch 2's own transcript arrives, unbound lookup finds unboundB (and Cross-Project fallback works!).
    # A miss is remembered for ten seconds while the task is going (WP7): this looks again from the start
    forget_transcripts()
    time.sleep(0.02)
    (subagents_dir / "agent-unboundB.jsonl").write_text(
        json.dumps({"type": "user", "message": {"role": "user", "content": f"grove-work-order: {order_d1}"}}) + "\n",
        encoding="utf-8",
    )
    hit = find_transcript(
        proj_path,
        "r1",
        "t-0001",
        agent_id=None,
        exclude_agent_ids=("boundA",),
        homes=[("claude", fake_home)],
    )
    assert hit is not None
    assert hit.path.name == "agent-unboundB.jsonl"

    # 2. Archive export bundles single-file deliverables + apply_command
    proj = tmp_path / "arch_proj"
    proj.mkdir(parents=True)
    (proj / "sol.py").write_text("V = 1\n", encoding="utf-8")
    (proj / "grove.yml").write_text(
        "method: greedy\n"
        "inputs:\n"
        "  goal: test archive\n"
        "  evaluator: ['$GROVE_PYTHON', '-c',"
        " 'import json, sys; json.dump({\"fitness\": 5.0}, open(sys.argv[1], \"w\"))', '$OUTPUT_JSON']\n"
        "  artifact: sol.py\n"
        "  use_worktree: false\n"
        "  max_total_tasks: 1\n"
        "  max_concurrent_tasks: 1\n",
        encoding="utf-8",
    )
    eng = RuntimeEngine(proj)
    rid = eng.start_or_resume()["run_id"]
    d = eng.next_step(rid)["dispatch"][0]
    tdir = proj / ".grove" / "runs" / rid / "tasks" / d["task_id"]
    (tdir / "sol.py").write_text("V = 555\n", encoding="utf-8")
    (tdir / "plan.json").write_text(json.dumps({"hypothesis": "bump V"}), encoding="utf-8")
    eng.complete_task(rid, d["task_id"], d["dispatch"], summary="V=555")
    eng.next_step(rid)
    deadline = time.time() + 10.0
    while time.time() < deadline:
        if eng.next_step(rid).get("finished") is not None:
            break
        time.sleep(0.05)

    run_dir = proj / ".grove" / "runs" / rid
    summary_json = json.loads((run_dir / "summary.json").read_text(encoding="utf-8"))
    summary_md = (run_dir / "summary.md").read_text(encoding="utf-8")
    run_html = (run_dir / "run-page.html").read_text(encoding="utf-8")

    assert summary_json["finish_task_id"] == d["task_id"]
    assert "grove apply" in summary_json["apply_command"]
    assert "grove apply" in summary_md
    assert "V = 555" in run_html
