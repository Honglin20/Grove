"""WP-B: Semantic task titles across all 6 built-in methods, live active_summary in grove_status/grove_wait,
and mandatory post-waiter progress summary rules (AC-B1 .. AC-B5)."""

from __future__ import annotations

import json
import re
import subprocess
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
import yaml

from grove.api import CommitInfo, Started, Task, TaskDone, TaskView
from grove.mcp import create_mcp_server
from grove.runtime.loader import load_method
from grove.runtime.run import RuntimeEngine

ROOT = Path(__file__).resolve().parents[1]
_CJK_RE = re.compile(r"[\u4e00-\u9fff]")
_RAW_TASK_ID_RE = re.compile(r"\bt-\d{4}\b")


def _init_git_repo(repo: Path) -> None:
    repo.mkdir(parents=True, exist_ok=True)
    subprocess.run(["git", "init", "-q"], cwd=repo, check=True)
    subprocess.run(["git", "config", "user.email", "test@grove.local"], cwd=repo, check=True)
    subprocess.run(["git", "config", "user.name", "Grove Test"], cwd=repo, check=True)
    (repo / "app.py").write_text("VALUE = 1\n", encoding="utf-8")
    subprocess.run(["git", "add", "."], cwd=repo, check=True)
    subprocess.run(["git", "commit", "-q", "-m", "init"], cwd=repo, check=True)


def _has_semantic_chinese_title(task: Task) -> bool:
    title = (task.title or "").strip()
    return bool(title) and title != task.name and bool(_CJK_RE.search(title))


def _dummy_ctx(tmp_path: Path, method_name: str, inputs: dict[str, Any]) -> Any:
    import random

    class _Tasks:
        def list(self, **_kw: Any) -> list[Any]:
            return []

    class _Commits:
        def get(self, _tid: str) -> None:
            return None

    return SimpleNamespace(
        state={},
        inputs=inputs,
        env={},
        wall_seconds=1.0,
        paths=SimpleNamespace(
            run_dir=tmp_path / "run",
            work_dir=tmp_path / "work",
            method_dir=ROOT / "methods" / method_name,
            project_dir=tmp_path,
        ),
        tasks=_Tasks(),
        commits=_Commits(),
        rng=random.Random(42),
        publish=lambda _panels: [],
        headline=lambda _msg, notify=False: None,
        log=lambda _msg: None,
        baseline=None,
    )


def test_all_six_builtin_methods_assign_semantic_chinese_task_titles(tmp_path: Path) -> None:
    # 1. greedy (implement, evaluate, debug, prepare, archive)
    m_gr = load_method(ROOT, "greedy")
    inp_gr = m_gr.validate_inputs(
        {"goal": "优化时延", "evaluator": ["python", "-c", "print('{}')"], "max_total_tasks": 2}
    )
    ctx_gr = _dummy_ctx(tmp_path / "gr", "greedy", inp_gr)
    flow_gr = m_gr.method_cls()
    started_gr = [a for a in flow_gr.on_event(ctx_gr, Started()) if isinstance(a, Task)]
    assert started_gr and all(_has_semantic_chinese_title(t) for t in started_gr)
    assert _has_semantic_chinese_title(flow_gr._make_prepare_task(ctx_gr))
    cand_gr = next(iter(ctx_gr.state["candidates"].values()))
    cand_gr["last_code_task"] = "t-0001"
    cand_gr["file"] = "solution.py"
    assert _has_semantic_chinese_title(flow_gr._make_evaluate_task(ctx_gr, cand_gr))
    assert _has_semantic_chinese_title(flow_gr._make_debug_task(ctx_gr, cand_gr, error_msg="boom"))
    assert _has_semantic_chinese_title(flow_gr._make_archive_task(cand_gr, "report", "completed"))

    # 2. mcts (implement, evaluate, debug, prepare, archive)
    m_mc = load_method(ROOT, "mcts")
    inp_mc = m_mc.validate_inputs(
        {"goal": "优化精度", "evaluator": ["python", "-c", "print('{}')"], "max_total_tasks": 2}
    )
    ctx_mc = _dummy_ctx(tmp_path / "mc", "mcts", inp_mc)
    flow_mc = m_mc.method_cls()
    started_mc = [a for a in flow_mc.on_event(ctx_mc, Started()) if isinstance(a, Task)]
    assert started_mc and all(_has_semantic_chinese_title(t) for t in started_mc)
    assert _has_semantic_chinese_title(flow_mc._make_prepare_task(ctx_mc))
    node_mc = next(v for k, v in ctx_mc.state["tree"]["nodes"].items() if k != "root")
    node_mc["code_task_id"] = "t-0001"
    assert _has_semantic_chinese_title(flow_mc._make_evaluate_task(ctx_mc, node_mc))
    assert _has_semantic_chinese_title(flow_mc._make_debug_task(ctx_mc, node_mc, "boom"))
    assert _has_semantic_chinese_title(flow_mc._make_archive_task(node_mc, "report", "completed"))

    # 3. evotrias (explore, implement, debug, evaluate, prepare, archive, notes, meta)
    m_ev = load_method(ROOT, "evotrias")
    inp_ev = m_ev.validate_inputs(
        {"goal": "优化吞吐", "evaluator": ["python", "-c", "print('{}')"], "max_total_tasks": 2}
    )
    ctx_ev = _dummy_ctx(tmp_path / "ev", "evotrias", inp_ev)
    flow_ev = m_ev.method_cls()
    started_ev = [a for a in flow_ev.on_event(ctx_ev, Started()) if isinstance(a, Task)]
    assert started_ev and all(_has_semantic_chinese_title(t) for t in started_ev)
    assert _has_semantic_chinese_title(flow_ev._make_prepare_task(ctx_ev))
    t_dir = tmp_path / "ev_t1"
    t_dir.mkdir(parents=True, exist_ok=True)
    (t_dir / "directions.json").write_text('{"directions": ["通道剪枝", "算子融合"]}', encoding="utf-8")
    ev_done = TaskDone(
        TaskView(id="t-0001", name="explore", kind="agent", status="done", dir=t_dir, role="explorer", dispatch=1),
        summary="done",
    )
    impl_ev = [a for a in flow_ev.on_event(ctx_ev, ev_done) if isinstance(a, Task)]
    assert impl_ev and all(_has_semantic_chinese_title(t) for t in impl_ev)

    # 4. genesis_nas (prepare, probe, check, compose, train, plan, execute, review, investigate)
    m_gn = load_method(ROOT, "genesis_nas")
    cfg_gn = yaml.safe_load((ROOT / "examples/genesis-nas/grove.yml").read_text(encoding="utf-8"))
    inp_gn = m_gn.validate_inputs({**cfg_gn["inputs"], "max_rounds": 1})
    ctx_gn = _dummy_ctx(tmp_path / "gn", "genesis_nas", inp_gn)
    flow_gn = m_gn.method_cls()
    started_gn = [a for a in flow_gn.on_event(ctx_gn, Started()) if isinstance(a, Task)]
    assert started_gn and all(_has_semantic_chinese_title(t) for t in started_gn)

    # 5. evoresearch (prepare, research, investigate, implement, review, decide, evaluate, archive)
    m_er = load_method(ROOT, "evoresearch")
    inp_er = m_er.validate_inputs(
        {"evaluator": ["$GROVE_PYTHON", "eval.py", "{output_dir}"], "fixed_paths": ["eval.py"]}
    )
    ctx_er = _dummy_ctx(tmp_path / "er", "evoresearch", inp_er)
    flow_er = m_er.method_cls()
    started_er = [a for a in flow_er.on_event(ctx_er, Started()) if isinstance(a, Task)]
    assert started_er and all(_has_semantic_chinese_title(t) for t in started_er)
    prep_dir = tmp_path / "er_prep"
    prep_dir.mkdir(parents=True, exist_ok=True)
    spec_er = {
        "directions": {"acc": "max"},
        "metrics_schema": {
            "type": "object",
            "required": ["primary", "auxiliary"],
            "additionalProperties": False,
            "properties": {
                "primary": {
                    "type": "object",
                    "required": ["acc"],
                    "additionalProperties": False,
                    "properties": {"acc": {"type": "number"}},
                },
                "auxiliary": {"type": "object", "required": [], "additionalProperties": False, "properties": {}},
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
                    "required": ["acc"],
                    "additionalProperties": False,
                    "properties": {"acc": {"type": "number"}},
                },
                "auxiliary": {"type": "object", "required": [], "additionalProperties": False, "properties": {}},
            },
        },
    }
    prep_out = {
        "root": "a" * 40,
        "limits": {
            "max_concurrent_workers": 2,
            "max_proposals": 2,
            "max_parallel_evaluations": 2,
            "max_walltime": None,
            "evaluation_timeout_seconds": 60.0,
        },
        "spec": spec_er,
        "baseline": {"selected_runs": [1], "primary": {"acc": 0.9}, "auxiliary": {}},
        "fixed": ["eval.py"],
    }
    res_tasks = [
        a
        for a in flow_er.on_event(
            ctx_er,
            TaskDone(
                TaskView(id="t-0001", name="prepare", kind="script", status="done", dir=prep_dir, dispatch=0),
                output_json=prep_out,
            ),
        )
        if isinstance(a, Task)
    ]
    assert res_tasks and all(_has_semantic_chinese_title(t) for t in res_tasks)
    r_dir = tmp_path / "er_r1"
    r_dir.mkdir(parents=True, exist_ok=True)
    (r_dir / "decision.json").write_text(
        json.dumps(
            {
                "dispatch": 1,
                "mode": "propose",
                "actions": [
                    {
                        "action": "launch_worker",
                        "parent_worker_id": None,
                        "description": "深度可分离卷积瘦身",
                        "assignment": "Replace conv2 with depthwise separable conv",
                        "reviewer_background": "Check shapes",
                    },
                    {"action": "explore", "question": "检查当前模型参数瓶颈"},
                ],
            }
        ),
        encoding="utf-8",
    )
    w_tasks = [
        a
        for a in flow_er.on_event(
            ctx_er,
            TaskDone(
                TaskView(
                    id="t-0002",
                    name="research",
                    kind="agent",
                    status="done",
                    dir=r_dir,
                    role="researcher",
                    meta=res_tasks[0].meta,
                    dispatch=1,
                ),
                summary="launched W0001",
            ),
        )
        if isinstance(a, Task)
    ]
    assert len(w_tasks) == 2 and all(_has_semantic_chinese_title(t) for t in w_tasks)
    imp_task = next(t for t in w_tasks if t.name == "implement")
    w_dir = tmp_path / "er_w1"
    w_dir.mkdir(parents=True, exist_ok=True)
    (w_dir / "decision.json").write_text(json.dumps({"dispatch": 1, "action": "request_review"}), encoding="utf-8")
    rev_tasks = [
        a
        for a in flow_er.on_event(
            ctx_er,
            TaskDone(
                TaskView(
                    id="t-0003",
                    name="implement",
                    kind="agent",
                    status="done",
                    dir=w_dir,
                    role="worker",
                    meta=imp_task.meta,
                    dispatch=1,
                ),
                summary="implemented depthwise conv",
                commit=CommitInfo(base_commit="a" * 40, head_commit="b" * 40),
            ),
        )
        if isinstance(a, Task)
    ]
    assert rev_tasks and all(_has_semantic_chinese_title(t) for t in rev_tasks)


def test_grove_status_and_non_terminal_wait_expose_semantic_active_summary_with_live_progress(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("GROVE_HOME", str(tmp_path / "grove_home"))
    proj = tmp_path / "proj_live"
    _init_git_repo(proj)

    (proj / "slow_train.py").write_text(
        """
import os, pathlib, sys, time
sys.stdout.write("Epoch 2/5\\nloss=0.142 accuracy=98.7%\\n")
sys.stdout.flush()
time.sleep(2.5)
pathlib.Path(os.environ["GROVE_OUTPUT_JSON"]).write_text('{"accuracy": 0.992}', encoding="utf-8")
""",
        encoding="utf-8",
    )
    mdir = proj / "methods" / "demo_prog"
    (mdir / "agents").mkdir(parents=True)
    (mdir / "agents" / "worker.md").write_text(
        "---\nname: worker\ndescription: worker\ntools: [read, write]\n---\n# Worker\n",
        encoding="utf-8",
    )
    (mdir / "method.yml").write_text(
        'name: demo_prog\nspec: "3.2"\ndescription: test\nentry: flow.py:Flow\n'
        'inputs: {}\noutput:\n  progress:\n    - "Epoch {done}/{total}"\n',
        encoding="utf-8",
    )
    (mdir / "flow.py").write_text(
        """
from grove.api import Finish, Method, Started, Task, TaskDone

class Flow(Method):
    def on_event(self, ctx, event):
        if isinstance(event, Started):
            ctx.headline("第 1 轮：正在训练深度可分离卷积方案", notify=True)
            return [
                Task(
                    kind="script",
                    name="train",
                    title="训练方案 1（深度可分离卷积）",
                    argv=["$GROVE_PYTHON", "slow_train.py"],
                )
            ]
        if isinstance(event, TaskDone):
            return [Finish("completed", "ok")]
        return []
""",
        encoding="utf-8",
    )
    (proj / "grove.yml").write_text("method: demo_prog\ninputs: {}\n", encoding="utf-8")
    eng = RuntimeEngine(proj)
    rid = eng.start_or_resume()["run_id"]

    # Wait briefly for slow_train.py to flush Epoch 2/5 + loss=0.142 to job log
    deadline = time.time() + 2.0
    st: dict[str, Any] = {}
    while time.time() < deadline:
        st = eng.get_status(rid)
        if st["active_tasks"] and st["active_tasks"][0].get("progress"):
            break
        time.sleep(0.08)

    assert st["active_tasks"], "Expected active training task"
    active_item = st["active_tasks"][0]
    assert active_item["display_title"] == "训练方案 1（深度可分离卷积）"
    assert active_item.get("elapsed_seconds") is not None and active_item["elapsed_seconds"] >= 0.0
    assert active_item.get("progress") is not None
    assert active_item["progress"]["percent"] == 40

    summary_lines = st.get("active_summary")
    assert isinstance(summary_lines, list) and len(summary_lines) >= 1
    joined = "\n".join(summary_lines)
    assert "训练方案 1（深度可分离卷积）" in joined
    assert "40%" in joined
    assert not _RAW_TASK_ID_RE.search(joined), f"Raw task_id leaked into active_summary: {joined}"

    # Non-terminal grove_wait MUST also carry active_summary + headline + post-waiter summary instruction
    wait_mid = eng.wait_for_change(rid, seconds=0.1)
    assert wait_mid["terminal"] is False
    assert wait_mid["must_continue"] is True
    assert list(wait_mid.keys())[-2:] == ["must_continue", "instruction"]
    assert wait_mid.get("active_summary")
    assert "训练方案 1（深度可分离卷积）" in "\n".join(wait_mid["active_summary"])
    assert not _RAW_TASK_ID_RE.search("\n".join(wait_mid["active_summary"]))
    assert "active_summary" in wait_mid["instruction"] or "progress" in wait_mid["instruction"].lower()

    # Once script finishes, terminal grove_wait keeps the exact CP0 3-key wire payload
    wait_end = eng.wait_for_change(rid, seconds=5.0)
    assert wait_end == {"changed": True, "terminal": True, "must_continue": False}


def test_host_templates_and_mcp_enforce_semantic_titles_and_post_waiter_progress_summary(tmp_path: Path) -> None:
    skill_md = (ROOT / "src" / "grove" / "host" / "templates" / "SKILL.md").read_text(encoding="utf-8")
    waiter_md = (ROOT / "src" / "grove" / "host" / "templates" / "grove-waiter.md").read_text(encoding="utf-8")

    # 1. SKILL.md forbids raw t-xxxx subjects and requires post-waiter progress summary (no silent wait loops)
    assert "active_summary" in skill_md
    assert "display_title" in skill_md
    assert "t-000" in skill_md  # explicitly named as forbidden example
    assert "Otherwise print **nothing**" not in skill_md

    # 2. grove-waiter.md summarizes current progress using active_summary / grove_status rather than silent bare text
    assert "active_summary" in waiter_md
    assert "grove_status" in waiter_md

    # 3. MCP server tool description for grove_wait instructs post-waiter progress summary before re-invoking
    server = create_mcp_server(tmp_path)
    tools = {t.name: (t.description or "") for t in server._tool_manager.list_tools()}
    assert "active_summary" in tools["grove_wait"]
