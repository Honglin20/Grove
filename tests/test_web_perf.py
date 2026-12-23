"""How fast the dashboard reads (``docs/status/2026-12-23-node-page-work-order.md``, WP7): the drawings of a run
are made again only when what they are drawn from changed (A7.3), a transcript is looked for once (A7.4), a
task's detail is cheap once its transcript was looked for (A7.5), and an answer about a run that did not
change is not sent again (A7.7). A7.2 and A7.6 are measured by ``tools/web_perf_probe.py`` and A7.1 is
``tests/test_ui_layout_dom.py``'s ``test_a_node_opens_its_page_from_what_the_page_has_and_waits_for_nothing``.
"""

from __future__ import annotations

import http.client
import json
import sqlite3
import threading
import time
from collections.abc import Callable, Mapping
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from test_host_transcripts import _conversation, _write_lines
from test_web_agent_records import _add_agent_task
from test_web_server import _init_sqlite_run_db

from grove.host import transcripts as tx
from grove.runtime.baseline import baseline_record
from grove.runtime.plan import read_task_plan
from grove.web import canvas, nodes, payload
from grove.web.detail import build_task_detail
from grove.web.joblog import JobOutput
from grove.web.nodes import enrich_nodes, node_facts
from grove.web.payload import build_run_payload
from grove.web.server import create_server
from grove.web.views import TaskLookup, match_tasks_by_ref

RUN = "r-rec-01"  # ``_add_agent_task`` files its tasks under this run
LIMIT_MS = 150.0
OTHER_TRANSCRIPTS = 300  # of other projects and runs, around the ones this run's tasks have


def _add_running_task(db_path: Path, task_id: str, *, cand: str, created_at: float) -> None:
    """An agent task that is still going: its dispatch is under way and has no transcript yet."""
    conn = sqlite3.connect(str(db_path))
    try:
        conn.execute(
            "INSERT INTO tasks (task_id, run_id, name, kind, status, role, tag, brief, deliverables_json, meta_json,"
            " dispatch_count, created_at, started_at) VALUES (?, ?, 'implement', 'agent', 'running', 'mutator',"
            " 'planned', 'do it', '[]', ?, 1, ?, ?)",
            (task_id, RUN, json.dumps({"cand": cand}), created_at, created_at),
        )
        conn.execute(
            "INSERT INTO dispatches (run_id, task_id, dispatch, status, order_path, agent_session_id, summary,"
            " started_at) VALUES (?, ?, 1, 'started', '', NULL, '', ?)",
            (RUN, task_id, created_at),
        )
        conn.commit()
    finally:
        conn.close()


def _panels() -> list[dict[str, Any]]:
    """A lineage of two candidates, a curve and a number the method pinned."""
    return [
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
                        "gen": 0,
                        "lane": "l",
                        "parent": None,
                        "ref": {"meta": {"cand": "c0001"}},
                    },
                    {
                        "id": "c0002",
                        "label": "c0002",
                        "gen": 1,
                        "lane": "l",
                        "parent": "c0001",
                        "ref": {"meta": {"cand": "c0002"}},
                    },
                ],
            },
        },
        {
            "id": "p-curve",
            "type": "progress",
            "title": "准确率",
            "span": 2,
            "data": {
                "x": {"label": "评估序号", "kind": "index"},
                "y": {"label": "accuracy", "direction": "max"},
                "series": [
                    {"id": "best", "name": "最优", "role": "primary", "points": [[1, 0.97], [2, 0.98], [3, 0.985]]}
                ],
            },
        },
        {
            "id": "p-stats",
            "type": "stats",
            "span": 2,
            "data": {"items": [{"id": "best", "value": "0.985", "caption": "当前最优", "pin": True}]},
        },
    ]


@pytest.fixture
def seeded(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    """A project with one run: an agent task whose transcript is under the Claude home, one that is over and has
    none, one that is still going and has none yet, ``OTHER_TRANSCRIPTS`` transcripts of other work around
    them, and panels with a drawing. How often the hosts' directories are listed is counted."""
    claude_home = tmp_path / "claude-home"
    monkeypatch.setenv("GROVE_HOME", str(tmp_path / "grove_home"))
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(claude_home))
    monkeypatch.setenv("CAC_CONFIG_DIR", str(tmp_path / "cac-home"))
    proj = tmp_path / "proj"
    run_dir = proj / ".grove" / "runs" / RUN
    db_path = run_dir / "grove.db"
    _init_sqlite_run_db(db_path, run_id=RUN, project_dir=proj, status="running")
    _add_agent_task(db_path, "t-0101", cand="c0001", dispatch=1, agent_session_id="a1", created_at=1700000100.0)
    _add_agent_task(db_path, "t-0103", cand="c0002", dispatch=1, agent_session_id="a3", created_at=1700000300.0)
    _add_running_task(db_path, "t-0201", cand="c0003", created_at=1700000400.0)
    for task_id in ("t-0101", "t-0103", "t-0201"):
        (run_dir / "tasks" / task_id).mkdir(parents=True, exist_ok=True)
        (run_dir / "tasks" / task_id / "order.md").write_text(f"# 工单 {task_id}\n", encoding="utf-8")
    (run_dir / "views.json").write_text(json.dumps(_panels(), ensure_ascii=False), encoding="utf-8")

    key = tx.project_key(proj)
    _write_lines(
        claude_home / "projects" / key / "s-1" / "subagents" / "agent-a1.jsonl", _conversation("t-0101", run_id=RUN)
    )
    for index in range(OTHER_TRANSCRIPTS):
        _write_lines(
            claude_home / "projects" / f"other-{index % 7}" / "s-x" / "subagents" / f"agent-{index}.jsonl",
            _conversation("t-9999", run_id="r-other"),
        )

    listings: list[int] = []
    real = tx._collect_host_listings

    def counted(project_dir: Path | str, homes: Any) -> Any:
        listings.append(1)
        return real(project_dir, homes)

    monkeypatch.setattr(tx, "_collect_host_listings", counted)
    return {
        "proj": proj,
        "run_dir": run_dir,
        "db": db_path,
        "claude_home": claude_home,
        "key": key,
        "listings": listings,
    }


def _detail(seeded: Mapping[str, Any], task_id: str) -> dict[str, Any]:
    return build_task_detail(seeded["run_dir"], seeded["proj"], RUN, task_id)


def _transcript_of(detail: Mapping[str, Any]) -> dict[str, Any]:
    return detail["dispatches"][0]["transcript"]


def _p95(values: list[float]) -> float:
    ordered = sorted(values)
    return ordered[min(len(ordered) - 1, round(0.95 * (len(ordered) - 1)))]


# ---------- A7.3: the drawings of a run are not made again when only its database changed ----------


def test_the_drawings_of_a_run_are_not_made_again_when_only_its_database_changed(
    seeded: Mapping[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    run_dir = seeded["run_dir"]
    before = build_run_payload(run_dir, chart_width=1000, chart_half_width=492)
    assert before["chart_panels"], "the run has drawings"

    def refusing(name: str) -> Callable[..., Any]:
        def never(*_args: Any, **_kwargs: Any) -> Any:
            raise AssertionError(f"{name} was called for a run whose panels did not change")

        return never

    monkeypatch.setattr(canvas, "render_panel", refusing("render_panel"))
    monkeypatch.setattr(canvas, "render_panel_svg", refusing("render_panel_svg"))
    conn = sqlite3.connect(str(seeded["db"]))
    try:
        conn.execute("UPDATE runs SET updated_at = updated_at + 1 WHERE run_id = ?", (RUN,))
        conn.commit()
    finally:
        conn.close()
    after = build_run_payload(run_dir, chart_width=1000, chart_half_width=492)
    assert after["updated_at"] != before["updated_at"]
    same = {key: value for key, value in after.items() if key != "updated_at"}
    assert same == {key: value for key, value in before.items() if key != "updated_at"}
    # Without what was drawn before, the same reading draws again (so the check above is the memo's doing)
    canvas._DRAWINGS.clear()
    with pytest.raises(AssertionError, match="was called for a run whose panels did not change"):
        build_run_payload(run_dir, chart_width=1000, chart_half_width=492)
    # A panel that changed is drawn again, at the width it is laid out for
    monkeypatch.undo()
    panel = _panels()[1]
    first = canvas.chart_card(panel, 1000)
    assert canvas.chart_card(panel, 1000) == first
    assert canvas.chart_card(panel, 492) != first
    changed = {**panel, "title": "准确率（改）"}
    assert canvas.chart_card(changed, 1000) != first


# ---------- A7.4, A7.5: a transcript is looked for once; a task's detail is cheap then ----------


def test_a_transcript_that_was_found_is_not_looked_for_again(
    seeded: Mapping[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    first = _detail(seeded, "t-0101")
    assert _transcript_of(first)["found"] is True, _transcript_of(first)
    assert len(seeded["listings"]) == 1
    second = _detail(seeded, "t-0101")
    assert len(seeded["listings"]) == 1, "the second reading lists no directory"
    assert _transcript_of(second) == _transcript_of(first)
    # Five seconds past the listing, a transcript that was found is still not looked for
    real = time.monotonic()
    monkeypatch.setattr(tx, "time", SimpleNamespace(monotonic=lambda: real + 60.0))
    third = _detail(seeded, "t-0101")
    assert len(seeded["listings"]) == 1
    assert _transcript_of(third)["path"] == _transcript_of(first)["path"]
    # ...until its file is gone
    Path(_transcript_of(first)["path"]).unlink()
    gone = _detail(seeded, "t-0101")
    assert _transcript_of(gone)["found"] is False
    assert len(seeded["listings"]) == 2


def test_a_dispatch_without_a_transcript_is_looked_for_again_in_ten_seconds_while_the_task_goes_on(
    seeded: Mapping[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    clock = {"now": time.monotonic()}
    monkeypatch.setattr(tx, "time", SimpleNamespace(monotonic=lambda: clock["now"]))
    assert _transcript_of(_detail(seeded, "t-0201"))["found"] is False
    assert _transcript_of(_detail(seeded, "t-0201"))["found"] is False
    assert len(seeded["listings"]) == 1, "a miss is not looked for again at once"
    _write_lines(
        seeded["claude_home"] / "projects" / seeded["key"] / "s-9" / "subagents" / "agent-late.jsonl",
        _conversation("t-0201", run_id=RUN),
    )
    clock["now"] += 9.0
    assert _transcript_of(_detail(seeded, "t-0201"))["found"] is False
    assert len(seeded["listings"]) == 1
    clock["now"] += 2.0
    found = _detail(seeded, "t-0201")
    assert _transcript_of(found)["found"] is True
    assert len(seeded["listings"]) == 2
    assert _transcript_of(found)["path"].endswith("agent-late.jsonl")


def test_a_transcript_that_turns_up_after_its_task_ended_is_found_within_a_minute(
    seeded: Mapping[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    """A task that is over is not looked for again at once, and at most once a minute: a conversation can
    arrive after its task ended (the engine's archive is made again for one that did, in the DOM tests)."""
    clock = {"now": time.monotonic()}
    monkeypatch.setattr(tx, "time", SimpleNamespace(monotonic=lambda: clock["now"]))
    for _ in range(4):
        assert _transcript_of(_detail(seeded, "t-0103"))["found"] is False
    assert len(seeded["listings"]) == 1, "a task that is over is not looked for again at once"
    _write_lines(
        seeded["claude_home"] / "projects" / seeded["key"] / "s-3" / "subagents" / "agent-late-3.jsonl",
        _conversation("t-0103", run_id=RUN),
    )
    clock["now"] += 59.0
    assert _transcript_of(_detail(seeded, "t-0103"))["found"] is False
    assert len(seeded["listings"]) == 1
    clock["now"] += 2.0
    found = _detail(seeded, "t-0103")
    assert _transcript_of(found)["found"] is True
    assert _transcript_of(found)["path"].endswith("agent-late-3.jsonl")
    assert len(seeded["listings"]) == 2
    assert _transcript_of(_detail(seeded, "t-0103")) == _transcript_of(found), "found, it is not looked for again"
    assert len(seeded["listings"]) == 2


def test_a_tasks_detail_is_cheap_once_its_transcript_was_looked_for(seeded: Mapping[str, Any]) -> None:
    """A7.5: after the first reading, twenty readings of the same task's detail take at most 150 ms each at p95."""
    _detail(seeded, "t-0101")
    times: list[float] = []
    for _ in range(20):
        started = time.perf_counter()
        build_task_detail(seeded["run_dir"], seeded["proj"], RUN, "t-0101")
        times.append((time.perf_counter() - started) * 1000.0)
    assert _p95(times) <= LIMIT_MS, [round(took, 1) for took in times]


# ---------- what the index and the memos promise ----------


def _panel() -> dict[str, Any]:
    """A lineage of two candidates, fresh each time it is asked for (as the panels are read again each time)."""
    return {
        "id": "p-lineage",
        "type": "lineage",
        "data": {
            "nodes": [
                {"id": "c1", "label": "c1", "ref": {"meta": {"cand": "c1"}}},
                {"id": "c2", "label": "c2", "ref": {"meta": {"cand": "c2"}}},
            ]
        },
    }


def _three_tasks() -> list[dict[str, Any]]:
    return [
        {
            "task_id": "t-1",
            "name": "implement",
            "kind": "agent",
            "status": "done",
            "meta": {"cand": "c1"},
            "created_at": 1.0,
            "started_at": 1.0,
            "finished_at": 2.0,
            "result": [],
            "progress": None,
        },
        {
            "task_id": "t-2",
            "name": "probe",
            "kind": "script",
            "status": "done",
            "meta": {"cand": "c1"},
            "created_at": 2.0,
            "started_at": 2.0,
            "finished_at": 3.0,
            "progress": None,
            "result": [{"id": "accuracy", "label": "accuracy", "value": 0.98, "unit": None}],
        },
        {
            "task_id": "t-3",
            "name": "train",
            "kind": "script",
            "status": "running",
            "meta": {"cand": "c2"},
            "created_at": 3.0,
            "started_at": 3.0,
            "finished_at": None,
            "result": [],
            "progress": None,
        },
    ]


def test_a_nodes_facts_are_read_again_only_where_what_they_were_read_from_changed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The facts of a node are used again while its own data, its tasks, the baseline and what its running
    tasks printed are as they were; each of them changing has them read again, and only there."""
    tasks = _three_tasks()
    printed = {"t-3": JobOutput("epoch 1/2", {"label": "一半", "done": 1, "total": 2}, {}, 10.0)}
    nothing = JobOutput("", None, {}, None)

    def tail_of(task: Mapping[str, Any]) -> JobOutput:
        return printed.get(str(task["task_id"]), nothing)

    first = enrich_nodes(_panel(), tasks, None, tail_of=tail_of)
    plain = [node_facts(entry, tasks, None, tail_of=tail_of) for entry in _panel()["data"]["nodes"]]
    assert [node["metrics"] for node in first] == [facts["metrics"] for facts in plain]
    assert first[0]["metrics"][0]["value"] == 0.98
    assert "一半" in first[1]["activity"] and "epoch 1/2" in first[1]["activity"]
    assert first[1]["progress"] == {"label": "一半", "done": 1, "total": 2}

    def refusing(name: str) -> Callable[..., Any]:
        def never(*_args: Any, **_kwargs: Any) -> Any:
            raise AssertionError(f"{name} was called for a node nothing of which changed")

        return never

    monkeypatch.setattr(nodes, "node_facts", refusing("node_facts"))
    # The same tasks, read again: nothing is read again, and what one reading changed in place stays there
    first[0]["metrics"][0]["value"] = 0.0
    first[0]["task_ids"].append("t-x")
    first[1]["progress"]["done"] = 99
    drawn = _panel()
    again = enrich_nodes(drawn, [dict(task) for task in tasks], None, tail_of=tail_of)
    assert again[0]["metrics"][0]["value"] == 0.98 and again[0]["task_ids"] == ["t-1", "t-2"]
    assert again[1]["progress"] == {"label": "一半", "done": 1, "total": 2}
    assert drawn["data"]["nodes"][0]["metrics"][0]["value"] == 0.98, "the drawing has its own copy"
    assert "metrics" not in drawn["data"]["nodes"][1], "a node with no result is given none"
    monkeypatch.undo()

    # A task that reports another number
    changed = [dict(task) for task in tasks]
    changed[1] = {**changed[1], "result": [{"id": "accuracy", "label": "accuracy", "value": 0.99, "unit": None}]}
    now = enrich_nodes(_panel(), changed, None, tail_of=tail_of)
    assert now[0]["metrics"][0]["value"] == 0.99
    assert now[1] == again[1]
    # A job that printed more (and how far it is with it)
    printed["t-3"] = JobOutput("epoch 2/2", {"label": "全部", "done": 2, "total": 2}, {}, 11.0)
    now = enrich_nodes(_panel(), tasks, None, tail_of=tail_of)
    assert "epoch 2/2" in now[1]["activity"] and now[1]["progress"] == {"label": "全部", "done": 2, "total": 2}
    assert now[0]["metrics"][0]["value"] == 0.98, "the first node's facts are the ones read before"
    # The baseline the metrics are read against
    with_baseline = enrich_nodes(_panel(), tasks, baseline_record("基线", {"accuracy": 0.9}), tail_of=tail_of)
    assert with_baseline[0]["metrics"][0]["baseline"] == 0.9
    assert with_baseline[1] == now[1]
    # The node's own data (its summary is said by a node that has no readings, A4.12; this one has)
    own = _panel()
    own["data"]["nodes"][0]["activity"] = "方法自己的一句"
    said = enrich_nodes(own, tasks, None, tail_of=tail_of)
    assert said[0]["activity"] == "方法自己的一句"
    assert said[1] == now[1]
    # A node that lost a task
    fewer = enrich_nodes(_panel(), tasks[:1] + tasks[2:], None, tail_of=tail_of)
    assert fewer[0]["task_ids"] == ["t-1"] and not fewer[0]["metrics"]


def test_the_facts_of_a_runs_nodes_are_not_read_again_when_only_its_database_changed(
    seeded: Mapping[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    run_dir = seeded["run_dir"]
    before = build_run_payload(run_dir, chart_width=1000, chart_half_width=492)

    def never(*_args: Any, **_kwargs: Any) -> Any:
        raise AssertionError("node_facts was called for a run whose nodes' tasks did not change")

    monkeypatch.setattr(nodes, "node_facts", never)
    conn = sqlite3.connect(str(seeded["db"]))
    try:
        conn.execute("UPDATE runs SET updated_at = updated_at + 1 WHERE run_id = ?", (RUN,))
        conn.commit()
    finally:
        conn.close()
    after = build_run_payload(run_dir, chart_width=1000, chart_half_width=492)
    assert after["updated_at"] != before["updated_at"]
    assert after["nodes"] == before["nodes"]


def test_the_index_of_a_runs_tasks_finds_what_looking_at_every_task_finds() -> None:
    tasks = [
        {"task_id": "t-1", "name": "probe", "kind": "script", "meta": {"cand": "c1"}},
        {"task_id": "t-2", "name": "implement", "kind": "agent", "meta": {"cand": "c1", "round": 1}},
        {"task_id": "t-3", "name": "implement", "kind": "agent", "meta": {"cand": "c2", "round": 2}},
        {"task_id": "t-4", "name": "evaluate", "kind": "script", "meta": {}},
        {"task_id": "t-5", "name": None, "kind": "script", "meta": {"cand": None}},
        {"task_id": "t-6", "name": "train", "kind": "script"},
    ]
    lookup = TaskLookup(tasks)
    refs: list[Any] = [
        {"name": "implement"},
        {"name": "probe"},
        {"name": "nothing"},
        {"name": ""},
        {"name": None},
        {"meta": {"cand": "c1"}},
        {"meta": {"cand": "c2", "round": 2}},
        {"meta": {"cand": "c2", "round": 1}},
        {"meta": {"round": 2}},
        {"meta": {"cand": "none"}},
        {"meta": {"cand": None}},
        {"meta": {"missing": "x"}},
        {"name": "implement", "meta": {"cand": "c1"}},
        {"name": "train", "meta": {"cand": "c1"}},
        {},
        None,
        "probe",
    ]
    for ref in refs:
        found = lookup.matching(ref)
        assert [t["task_id"] for t in found] == [t["task_id"] for t in match_tasks_by_ref(tasks, ref)], ref
        assert all(a is b for a, b in zip(found, match_tasks_by_ref(tasks, ref), strict=True)), ref


def test_a_plan_is_read_again_when_its_file_changed(tmp_path: Path) -> None:
    plan = tmp_path / "tasks" / "t-1" / "plan.md"
    plan.parent.mkdir(parents=True)
    assert read_task_plan(tmp_path, "t-1") == ""
    plan.write_text("## 目的\n\n把通道数减半\n", encoding="utf-8")
    assert read_task_plan(tmp_path, "t-1") == "把通道数减半"
    assert read_task_plan(tmp_path, "t-1") == "把通道数减半"
    plan.write_text("## 目的\n\n把通道数减到三分之一\n", encoding="utf-8")
    assert read_task_plan(tmp_path, "t-1") == "把通道数减到三分之一"
    assert read_task_plan(tmp_path, "t-1", limit=6) == "把通道数减…"
    plan.unlink()
    assert read_task_plan(tmp_path, "t-1") == ""


def test_a_tasks_record_is_made_again_only_when_its_row_or_a_plan_changed(
    seeded: Mapping[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    run_dir = seeded["run_dir"]
    payload._task_records.clear()
    stamp = (3, 1, 1)
    plain = build_run_payload(run_dir, chart_width=1000, chart_half_width=492)
    first = build_run_payload(run_dir, chart_width=1000, chart_half_width=492, plans_stamp=stamp)
    second = build_run_payload(run_dir, chart_width=1000, chart_half_width=492, plans_stamp=stamp)
    assert second["all_tasks"] == first["all_tasks"] == plain["all_tasks"]
    made = []
    real = payload._task_record

    def counted(task: Mapping[str, Any], run_dir: Path | None = None) -> dict[str, Any]:
        made.append(str(task["task_id"]))
        return real(task, run_dir)

    monkeypatch.setattr(payload, "_task_record", counted)
    # What one reading set on a record (how far a running script is, what it is called on the way) is not what
    # the next reading starts from, be it the first reading of a run (which is also what is kept) or a later one
    for reading in (first, second):
        by_id = {task["task_id"]: task for task in reading["all_tasks"]}
        by_id["t-0101"]["display_title"] = "改过"
        by_id["t-0101"]["progress"] = {"done": 99}
    again = build_run_payload(run_dir, chart_width=1000, chart_half_width=492, plans_stamp=stamp)
    assert made == [], "nothing changed: no record is made again"
    assert again["all_tasks"] == plain["all_tasks"]
    # A reading changes nothing a record holds in lists and dicts: what is kept is what the rows make afresh
    kept = payload._task_records[str(run_dir)][1]
    conn = sqlite3.connect(str(seeded["db"]))
    conn.row_factory = sqlite3.Row
    try:
        columns = ", ".join(payload._task_columns(conn))
        rows = {
            str(row["task_id"]): dict(row)
            for row in conn.execute(f"SELECT {columns} FROM tasks WHERE run_id = ?", (RUN,))
        }
    finally:
        conn.close()
    assert {record["task_id"] for record in kept.values()} == set(rows)
    for key, record in kept.items():
        names = list(rows[str(record["task_id"])])
        assert record == real(dict(zip(names, key, strict=True)), run_dir), record["task_id"]
    # A row that changed has its record made again
    conn = sqlite3.connect(str(seeded["db"]))
    try:
        conn.execute("UPDATE tasks SET summary = '写了一句' WHERE task_id = 't-0101'")
        conn.commit()
    finally:
        conn.close()
    build_run_payload(run_dir, chart_width=1000, chart_half_width=492, plans_stamp=stamp)
    assert made == ["t-0101"]
    # A plan that changed (the stamp says so) has every record made again
    made.clear()
    build_run_payload(run_dir, chart_width=1000, chart_half_width=492, plans_stamp=(4, 2, 1))
    assert sorted(made) == sorted(str(task["task_id"]) for task in plain["all_tasks"])


# ---------- A7.7: an answer about a run that did not change is not sent again ----------


def test_an_answer_about_a_run_that_did_not_change_is_not_sent_again(seeded: Mapping[str, Any]) -> None:
    srv = create_server(project_dir=seeded["proj"], host="127.0.0.1", port=0)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    path = f"/api/run?run_id={RUN}&w=1000&hw=492"

    def asked(headers: dict[str, str]) -> tuple[int, bytes, str, str]:
        """``(status, body, ETag, Content-Encoding)`` of one reading."""
        conn = http.client.HTTPConnection(srv.host, srv.port, timeout=15.0)
        try:
            conn.request("GET", path, headers=headers)
            response = conn.getresponse()
            return (
                response.status,
                response.read(),
                response.headers.get("ETag", ""),
                response.headers.get("Content-Encoding", ""),
            )
        finally:
            conn.close()

    try:
        status, body, etag, _encoding = asked({})
        assert status == 200 and body and etag
        for _ in range(2):
            assert asked({"If-None-Match": etag})[:3] == (304, b"", etag)
        # The same answer gzipped, for a page that takes gzip, has the same ETag
        status, zipped, zipped_etag, encoding = asked({"Accept-Encoding": "gzip"})
        assert (status, zipped_etag, encoding) == (200, etag, "gzip")
        assert len(zipped) < len(body)
    finally:
        srv.shutdown()
        srv.server_close()
