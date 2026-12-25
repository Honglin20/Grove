"""Dashboard side of the agent record and of node names: what the read-only server derives for a run."""

from __future__ import annotations

import json
import sqlite3
import threading
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

import pytest
from test_host_transcripts import _conversation, _write_lines
from test_web_server import _init_sqlite_run_db

from grove.host.transcripts import project_key
from grove.web.detail import (
    build_task_detail,
    read_agent_transcript,
    read_full_task_log,
    transcript_summary,
)
from grove.web.diffs import read_task_file
from grove.web.export import WebExporter
from grove.web.payload import build_run_payload
from grove.web.server import create_server
from grove.web.views import match_tasks_by_ref, name_nodes_after_their_plans

RUN = "r-rec-01"


def _add_agent_task(
    db_path: Path,
    task_id: str,
    *,
    cand: str,
    dispatch: int,
    agent_session_id: str | None,
    created_at: float,
) -> None:
    conn = sqlite3.connect(str(db_path))
    try:
        conn.execute(
            "INSERT INTO tasks (task_id, run_id, name, kind, status, role, tag, brief, deliverables_json, meta_json,"
            " dispatch_count, summary, created_at, started_at, finished_at)"
            " VALUES (?, ?, 'implement', 'agent', 'done', 'mutator', 'planned', 'do it', ?, ?, 1, ?, ?, ?, ?)",
            (
                task_id,
                RUN,
                json.dumps(["guess.py"]),
                json.dumps({"cand": cand}),
                f"{task_id} 把猜测从 50000 改成 46000",
                created_at,
                created_at,
                created_at + 5.0,
            ),
        )
        conn.execute(
            "INSERT INTO dispatches (run_id, task_id, dispatch, status, order_path, agent_session_id, summary,"
            " started_at, finished_at, duration_seconds) VALUES (?, ?, ?, 'ok', '', ?, ?, ?, ?, 5.0)",
            (
                RUN,
                task_id,
                dispatch,
                agent_session_id,
                f"{task_id} 把猜测从 50000 改成 46000",
                created_at,
                created_at + 5.0,
            ),
        )
        conn.commit()
    finally:
        conn.close()


@pytest.fixture
def run(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    """A project with one run: two agent tasks whose transcripts sit in the two hosts' directories, one without."""
    grove_home = tmp_path / "grove_home"
    monkeypatch.setenv("GROVE_HOME", str(grove_home))
    claude_home = tmp_path / "claude-home"
    cac_home = tmp_path / "cac-home"
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(claude_home))
    monkeypatch.setenv("CAC_CONFIG_DIR", str(cac_home))

    proj = tmp_path / "proj"
    run_dir = proj / ".grove" / "runs" / RUN
    db_path = run_dir / "grove.db"
    _init_sqlite_run_db(db_path, run_id=RUN, project_dir=proj, status="finished")
    _add_agent_task(db_path, "t-0101", cand="c0001", dispatch=1, agent_session_id="a1", created_at=1700000100.0)
    _add_agent_task(db_path, "t-0102", cand="c0002", dispatch=1, agent_session_id=None, created_at=1700000200.0)
    _add_agent_task(db_path, "t-0103", cand="c0003", dispatch=1, agent_session_id="a3", created_at=1700000300.0)
    for task_id in ("t-0101", "t-0102", "t-0103"):
        task_dir = run_dir / "tasks" / task_id
        task_dir.mkdir(parents=True, exist_ok=True)
        (task_dir / "guess.py").write_text("def guess():\n    return 46000\n", encoding="utf-8")
        (task_dir / "order.md").write_text(f"# 工单 {task_id}\n", encoding="utf-8")
    (run_dir / "tasks" / "t-0101" / "plan.md").write_text("# 计划\n把猜测从 50000 改成 46000\n", encoding="utf-8")

    key = project_key(proj)
    _write_lines(
        claude_home / "projects" / key / "s-1" / "subagents" / "agent-a1.jsonl", _conversation("t-0101", run_id=RUN)
    )
    # t-0102 has no agent id on its dispatch;
    # its transcript is found by the work order in its prompt, in the CAC directory
    _write_lines(
        cac_home / "projects" / key / "s-2" / "subagents" / "agent-cac2.jsonl", _conversation("t-0102", run_id=RUN)
    )
    # t-0103 names an agent id that has no transcript anywhere

    (run_dir / "views.json").write_text(
        json.dumps(
            {
                "issues": [],
                "panels": [
                    {
                        "id": "p-lineage",
                        "type": "lineage",
                        "title": "候选树",
                        "data": {
                            "lanes": [{"id": "l", "label": "主干"}],
                            "best": "c0001",
                            "nodes": [
                                {
                                    "id": "c0001",
                                    "label": "c0001",
                                    "name": "参数校准",
                                    "summary": "旧摘要",
                                    "gen": 0,
                                    "lane": "l",
                                    "parent": None,
                                    "quality": 1.0,
                                    "state": "done",
                                    "badges": ["第1轮", "选中"],
                                    "ref": {"meta": {"cand": "c0001"}},
                                },
                                {
                                    "id": "c0002",
                                    "label": "c0002",
                                    "name": "启发式打分",
                                    "summary": "落选",
                                    "gen": 1,
                                    "lane": "l",
                                    "parent": "c0001",
                                    "quality": 0.4,
                                    "state": "done",
                                    "ref": {"meta": {"cand": "c0002"}},
                                },
                            ],
                        },
                    }
                ],
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    return {"proj": proj, "run_dir": run_dir, "db": db_path, "grove_home": grove_home}


def _get(url: str) -> tuple[int, dict[str, Any]]:
    try:
        with urllib.request.urlopen(url, timeout=10) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        return exc.code, json.loads(exc.read().decode("utf-8"))


def test_match_tasks_by_ref_filters_by_name_and_meta() -> None:
    tasks = [
        {"task_id": "t-1", "name": "implement", "kind": "agent", "meta": {"cand": "c1"}},
        {"task_id": "t-2", "name": "evaluate", "kind": "script", "meta": {"cand": "c1"}},
        {"task_id": "t-3", "name": "implement", "kind": "agent", "meta": {"cand": "c2"}},
        {"task_id": "t-4", "name": "implement", "kind": "agent", "meta": {}},
    ]
    assert [t["task_id"] for t in match_tasks_by_ref(tasks, {"meta": {"cand": "c1"}})] == ["t-1", "t-2"]
    assert [t["task_id"] for t in match_tasks_by_ref(tasks, {"name": "implement"})] == ["t-1", "t-3", "t-4"]
    assert [t["task_id"] for t in match_tasks_by_ref(tasks, {"name": "implement", "meta": {"cand": "c2"}})] == ["t-3"]
    # A ref that names nothing is not a filter for everything
    assert match_tasks_by_ref(tasks, {}) == []
    assert match_tasks_by_ref(tasks, None) == []
    assert match_tasks_by_ref(tasks, {"meta": {"cand": "c1", "attempt": 2}}) == []


def test_nodes_are_named_after_the_plan_their_agent_wrote(run: dict[str, Any]) -> None:
    payload = build_run_payload(run["run_dir"])

    canvas = payload["process_canvas"]
    assert canvas["kind"] == "lineage"
    # The agent's own sentence replaces the method's label; a node without a plan keeps the label
    assert 'data-node-name="把猜测从 50000 改成 46000"' in canvas["svg_html"]
    assert 'data-node-name="启发式打分"' in canvas["svg_html"]
    assert 'data-node-summary="旧摘要"' in canvas["svg_html"]
    assert canvas["svg_html"].count('data-card="1"') == 2
    # The strip on the overview carries the same name
    strip_labels = [item["label"] for item in payload["process_strip"]]
    assert "把猜测从 50000 改成 46000" in strip_labels
    assert all("c000" not in label for label in strip_labels)


def test_plan_naming_only_touches_lineage_panels_and_ignores_unreadable_plans(run: dict[str, Any]) -> None:
    nodes = [
        {"id": "x", "name": "方向", "ref": {"meta": {"cand": "c0003"}}},  # t-0103 wrote no plan
        {"id": "y", "name": "方向", "ref": {"meta": {"cand": "c0001"}}},
        {"id": "z", "name": "方向", "ref": {"meta": {"cand": "nope"}}},
        {"id": "w", "name": "方向", "ref": "not a mapping"},
    ]
    steps = {"type": "steps", "data": {"steps": []}}
    tasks = build_run_payload(run["run_dir"])["all_tasks"]
    assert name_nodes_after_their_plans(steps, run["run_dir"], tasks) == 0
    panel = {"type": "lineage", "data": {"nodes": nodes}}
    assert name_nodes_after_their_plans(panel, run["run_dir"], tasks) == 1
    assert [n["name"] for n in nodes] == ["方向", "把猜测从 50000 改成 46000", "方向", "方向"]
    assert name_nodes_after_their_plans({"type": "lineage", "data": {}}, run["run_dir"], tasks) == 0


def test_a_repair_does_not_rename_the_candidate(run: dict[str, Any]) -> None:
    """Every order asks for a purpose, a repair's included; the first one stated is what the node is called."""
    repair_dir = run["run_dir"] / "tasks" / "t-0104"
    repair_dir.mkdir(parents=True)
    (repair_dir / "plan.md").write_text("## 目的\n修好上一版把猜测写成字符串的问题\n", encoding="utf-8")
    implement = {
        "task_id": "t-0101", "name": "implement", "kind": "agent",
        "meta": {"cand": "c0001"}, "created_at": 1700000100.0,
    }
    repair = {
        "task_id": "t-0104", "name": "debug", "kind": "agent",
        "meta": {"cand": "c0001"}, "created_at": 1700000400.0,
    }
    panel = {
        "type": "lineage",
        "data": {"nodes": [{"id": "c0001", "name": "参数校准", "ref": {"meta": {"cand": "c0001"}}}]},
    }
    for tasks in ([implement, repair], [repair, implement]):
        assert name_nodes_after_their_plans(panel, run["run_dir"], tasks) == 1
        assert panel["data"]["nodes"][0]["name"] == "把猜测从 50000 改成 46000"

    # When only the repair said something, that is better than the method's label
    panel = {
        "type": "lineage",
        "data": {"nodes": [{"id": "c0001", "name": "参数校准", "ref": {"meta": {"cand": "c0001"}}}]},
    }
    assert name_nodes_after_their_plans(panel, run["run_dir"], [repair]) == 1
    assert panel["data"]["nodes"][0]["name"] == "修好上一版把猜测写成字符串的问题"


def test_read_task_plan_takes_the_sentence_under_a_heading(tmp_path: Path) -> None:
    from grove.web.views import read_task_plan

    def plan(body: str) -> str:
        task_dir = tmp_path / "tasks" / "t-1"
        task_dir.mkdir(parents=True, exist_ok=True)
        (task_dir / "plan.md").write_text(body, encoding="utf-8")
        return read_task_plan(tmp_path, "t-1")

    assert plan("# 计划\n\n把猜测从 50000 改成 46000\n") == "把猜测从 50000 改成 46000"
    assert plan("## 目的\n- **收窄**到 `46000` 附近\n") == "收窄到 46000 附近"
    assert plan("   \n\n") == ""
    assert plan("# 只有标题\n") == "只有标题"
    assert plan("很" * 200) == "很" * 79 + "…"
    assert read_task_plan(tmp_path, "t-missing") == ""


def test_task_detail_reports_where_each_dispatch_conversation_is(run: dict[str, Any]) -> None:
    proj, run_dir = run["proj"], run["run_dir"]

    claude = build_task_detail(run_dir, proj, RUN, "t-0101")
    assert claude["kind"] == "agent"
    disp = claude["dispatches"][0]
    assert disp["agent_session_id"] == "a1"
    assert disp["transcript"]["found"] is True
    assert (disp["transcript"]["host"], disp["transcript"]["matched_by"]) == ("claude", "agent_id")
    assert disp["transcript"]["path"].endswith("agent-a1.jsonl")
    guess_file = run_dir / "tasks" / "t-0101" / "guess.py"
    assert len(claude["deliverables"]) == 1
    d0 = claude["deliverables"][0]
    assert (d0["path"], d0["exists"], d0["size_bytes"], d0["kind"], d0["is_image"]) == (
        "guess.py",
        True,
        guess_file.stat().st_size,
        "code",
        False,
    )
    assert claude["changed_files"] == []

    cac = build_task_detail(run_dir, proj, RUN, "t-0102")
    info = cac["dispatches"][0]["transcript"]
    assert (info["found"], info["host"], info["matched_by"]) == (True, "cac", "order_path")

    none = build_task_detail(run_dir, proj, RUN, "t-0103")
    assert none["dispatches"][0]["transcript"] == {"found": False}
    # Script tasks have no dispatch and no transcript lookup
    script_task = next(t["task_id"] for t in build_run_payload(run_dir)["all_tasks"] if t["kind"] == "script")
    assert build_task_detail(run_dir, proj, RUN, script_task)["dispatches"] == []


def test_transcript_is_read_for_its_own_dispatch_only(run: dict[str, Any]) -> None:
    proj, run_dir = run["proj"], run["run_dir"]

    payload = read_agent_transcript(run_dir, proj, RUN, "t-0101", 1)
    assert payload["found"] is True and payload["host"] == "claude" and payload["dispatch"] == 1
    assert payload["model"] == "deepseek-flash"
    assert "tasks/t-0101/order.md" in payload["messages"][0]["text"]
    assert [m["kind"] for m in payload["messages"]] == ["text", "text", "tool_use", "tool_result", "thinking"]

    assert read_agent_transcript(run_dir, proj, RUN, "t-0103", 1)["found"] is False
    with pytest.raises(KeyError):
        read_agent_transcript(run_dir, proj, RUN, "t-0101", 9)
    assert transcript_summary(proj, RUN, "t-0103", agent_id="a3") == {"found": False}
    assert transcript_summary(proj, RUN, "t-0102")["host"] == "cac"


def test_delivered_file_is_read_from_the_task_directory(run: dict[str, Any]) -> None:
    proj, run_dir = run["proj"], run["run_dir"]
    snap = read_task_file(run_dir, proj, RUN, "t-0102", "guess.py")
    assert (snap["source"], snap["content"]) == ("task_dir", "def guess():\n    return 46000\n")
    with pytest.raises(ValueError):
        read_task_file(run_dir, proj, RUN, "t-0102", "../grove.db")


def test_http_endpoints_for_the_agent_record(run: dict[str, Any]) -> None:
    srv = create_server(project_dir=run["proj"], host="127.0.0.1", port=0)
    thread = threading.Thread(target=srv.serve_forever, daemon=True)
    thread.start()
    try:
        base = srv.url
        status, detail = _get(f"{base}/api/task?run_id={RUN}&task_id=t-0102")
        assert status == 200 and detail["dispatches"][0]["transcript"]["host"] == "cac"

        status, transcript = _get(f"{base}/api/agent-transcript?run_id={RUN}&task_id=t-0101&dispatch=1")
        assert status == 200 and transcript["found"] is True and transcript["host"] == "claude"
        status, transcript = _get(f"{base}/api/agent-transcript?run_id={RUN}&task_id=t-0102&dispatch=1")
        assert status == 200 and transcript["host"] == "cac"

        assert _get(f"{base}/api/agent-transcript?run_id={RUN}&task_id=t-0103&dispatch=1") == (
            200,
            {"task_id": "t-0103", "dispatch": 1, "found": False, "messages": []},
        )
        assert _get(f"{base}/api/agent-transcript?run_id={RUN}&task_id=t-0101&dispatch=abc")[0] == 400
        assert _get(f"{base}/api/agent-transcript?run_id={RUN}&task_id=t-0101")[0] == 400
        assert _get(f"{base}/api/agent-transcript?run_id={RUN}&task_id=t-0101&dispatch=7")[0] == 404

        status, snapshot = _get(f"{base}/api/file?run_id={RUN}&task_id=t-0103&path=guess.py")
        assert status == 200 and "return 46000" in snapshot["content"]
    finally:
        srv.shutdown()
        srv.server_close()
        thread.join(timeout=5)


def test_offline_archive_carries_the_conversations_and_the_delivered_files(run: dict[str, Any]) -> None:
    archive = WebExporter().export_run_archive(run["run_dir"])
    assert archive.is_file()
    html = archive.read_text(encoding="utf-8")
    start = html.index('id="grove-archive-data"')
    blob_start = html.index(">", start) + 1
    blob_end = html.index("</script>", blob_start)
    bundle = json.loads(html[blob_start:blob_end].replace("<\\/", "</"))

    transcripts = bundle["transcripts"]
    assert set(transcripts) == {"t-0101", "t-0102"}
    assert transcripts["t-0101"]["1"]["host"] == "claude" and transcripts["t-0102"]["1"]["host"] == "cac"
    assert transcripts["t-0101"]["1"]["messages"][1]["text"].startswith("先读工单")
    # A task without a Git diff still has its delivered file offline
    assert bundle["files"]["t-0103"]["guess.py"] == "def guess():\n    return 46000\n"
    assert 'data-node-name="把猜测从 50000 改成 46000"' in bundle["run"]["process_canvas"]["svg_html"]


def test_a_log_is_shown_without_the_codes_a_terminal_understands(run: dict[str, Any]) -> None:
    """A tool that wrote colours or a window title for a terminal: the page gets the words, not the codes."""
    log = run["run_dir"] / "tasks" / "t-0101" / "job.log"
    log.write_bytes(
        b"\x1b[32mPASS\x1b[0m step 1\n\x1b]0;window title\x07plain\nliteral [32m stays\n"
    )
    result = read_full_task_log(run["run_dir"], "t-0101")
    assert result["log"] == "PASS step 1\nplain\nliteral [32m stays"
    assert result["total_lines"] == 3 and result["start_line"] == 1 and result["truncated"] is False
