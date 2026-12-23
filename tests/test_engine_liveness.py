"""Whether the engine that advances a run is still there, and what the page says
(``docs/status/2026-12-23-node-page-work-order.md``, WP8): the engine states its process in
``<run directory>/engine.json`` (A8.1); the page says of a process that is gone that it is gone (A8.2), of
the engine that is there that it is there (A8.3), and of a run that states nothing that it cannot tell
(A8.4); 「更新于」 is when a job last printed; and the page is told when the engine goes although nothing in
the run changed. A8.5 is ``tests/test_ui_layout_dom.py``'s
``test_a_page_says_when_the_engine_is_gone_and_its_clock_stands``.
"""

from __future__ import annotations

import http.client
import json
import os
import sqlite3
import threading
import time
from collections.abc import Mapping
from pathlib import Path
from typing import Any

import pytest
from test_core_engine import _make_engine, _write_test_method
from test_web_perf import RUN

from grove.runtime.engine_mark import ENGINE_FILE, engine_of, note_engine, this_process
from grove.runtime.jobs import _is_alive_cross_platform
from grove.web import payload, registry
from grove.web.payload import build_run_payload, build_run_summary
from grove.web.server import create_server
from grove.web.status import INTERRUPTED

pytest_plugins = ["test_web_perf"]  # its ``seeded`` fixture: a run with tasks and transcripts around them

RUN_UPDATED_AT = 1700000180.0  # the run ``seeded`` makes (``test_web_server._init_sqlite_run_db``)
LAST_ENDED = 1700000305.0  # when its newest task ended, later than the run's row


@pytest.fixture
def driven(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    """A run this process started and advanced once by ``grove_next``: one agent task is under way."""
    monkeypatch.setenv("GROVE_HOME", str(tmp_path / "grove_home"))
    proj = tmp_path / "project"
    proj.mkdir()
    (proj / "app.py").write_text("VALUE = 1\n", encoding="utf-8")
    _write_test_method(
        proj / "methods",
        "liveness_flow",
        inputs_yaml="goal:\n  type: string\n  ask: Goal text\n",
        flow_code=(
            "from grove.api import Method, Started, Task\n"
            "class SampleFlow(Method):\n"
            "    def on_event(self, ctx, event):\n"
            "        if isinstance(event, Started):\n"
            "            return [Task(kind='agent', name='synthesize', role='worker', brief='Produce candidate.json',"
            " deliverables=['candidate.json'], workdir={'from': 'HEAD'})]\n"
            "        return []\n"
        ),
    )
    (proj / "grove.yml").write_text(
        "method: liveness_flow\nrun:\n  max_parallel: 2\n  seed: 12345\ninputs:\n  goal: Optimize latency\n",
        encoding="utf-8",
    )
    engine = _make_engine(proj)[0]
    started = engine.start_or_resume()
    run_id = str(started["run_id"])
    engine.next_step(run_id)
    return {"engine": engine, "proj": proj, "run_id": run_id, "run_dir": proj / ".grove" / "runs" / run_id}


def _dead_pid() -> int:
    """A process number nothing runs under just now."""
    for pid in (2147483000, 1999999999, 4194300, 999999):
        if not _is_alive_cross_platform(pid):
            return pid
    raise AssertionError("no process number found that nothing runs under")


def _state(run_dir: Path, mark: Mapping[str, Any]) -> None:
    """Write the run's ``engine.json`` as given (the engine itself writes it; a test says what it says)."""
    (run_dir / ENGINE_FILE).write_text(json.dumps(mark), encoding="utf-8")


def _gone(run_dir: Path) -> int:
    pid = _dead_pid()
    _state(run_dir, {"pid": pid, "create_time": 1700000000.0, "since": 1700000100.0})
    return pid


# ---------- A8.1: the engine states its process ----------


def test_the_engine_states_its_process_when_it_advances_the_run(driven: Mapping[str, Any]) -> None:
    """A8.1: after ``grove_next`` the run's directory says which process advances it, when it was created and
    when it took the run. It is not written again while it names this process."""
    run_dir = driven["run_dir"]
    mark = json.loads((run_dir / ENGINE_FILE).read_text(encoding="utf-8"))
    pid, created = this_process()
    assert mark["pid"] == pid == os.getpid()
    assert created is not None and mark["create_time"] == pytest.approx(created, abs=1.5)
    assert mark["since"] <= time.time()
    written = (run_dir / ENGINE_FILE).stat().st_mtime_ns
    driven["engine"].next_step(driven["run_id"])
    assert (run_dir / ENGINE_FILE).stat().st_mtime_ns == written, "a file that names this process is left alone"
    assert json.loads((run_dir / ENGINE_FILE).read_text(encoding="utf-8")) == mark


def test_whatever_drove_the_run_last_is_what_its_directory_names(driven: Mapping[str, Any]) -> None:
    """Another process's statement is replaced by the next driving call; a reading or a note does not replace
    it (a person's ``grove status`` in a terminal is gone a second after it ran)."""
    run_dir, run_id, engine = driven["run_dir"], driven["run_id"], driven["engine"]
    pid = _gone(run_dir)
    assert engine_of(run_dir)["pid"] == pid
    engine.get_status(run_id)
    engine.add_note(run_id, "看一眼")
    assert engine_of(run_dir)["pid"] == pid, "reading the run, or noting on it, is not driving it"
    engine.next_step(run_id)
    assert engine_of(run_dir)["pid"] == os.getpid(), "the next driving call states its own process"
    _gone(run_dir)
    engine.wait_for_change(run_id, seconds=0.1)
    assert engine_of(run_dir)["pid"] == os.getpid(), "grove_wait is a driving call"


# ---------- A8.2-A8.4: what the page says ----------


def test_the_page_says_a_run_is_interrupted_whose_engine_is_gone(driven: Mapping[str, Any]) -> None:
    """A8.2: a mark naming a process that is not there: ``engine.alive`` is false, and the status sentence
    says 运行已中断 with when the run last changed, on the run's page and in the row of the home table."""
    run_dir = driven["run_dir"]
    pid = _gone(run_dir)
    page = build_run_payload(run_dir)
    assert page["engine"] == {"alive": False, "pid": pid, "since": 1700000100.0}
    assert page["status"] == "running", "the run itself is not touched"
    assert page["status_sentence"].startswith(f"{INTERRUPTED}：推进它的引擎进程已不在（最后活动 ")
    assert page["status_sentence"].endswith("）") and "None" not in page["status_sentence"]
    assert page["last_activity"] == page["updated_at"], "nothing printed since the row moved"
    home = build_run_summary(run_dir)
    assert home["status_sentence"] == page["status_sentence"]
    assert home["engine"] == page["engine"]
    # A process with that number that was created at another time is another process
    created = this_process()[1]
    assert created is not None
    _state(run_dir, {"pid": os.getpid(), "create_time": created + 30.0, "since": 1700000100.0})
    assert build_run_payload(run_dir)["engine"]["alive"] is False


def test_the_page_does_not_mistake_the_engine_that_is_there(driven: Mapping[str, Any]) -> None:
    """A8.3: the mark names this process: ``alive`` is true, and the status sentence is the run's own."""
    stated = json.loads((driven["run_dir"] / ENGINE_FILE).read_text(encoding="utf-8"))
    page = build_run_payload(driven["run_dir"])
    assert page["engine"] == {"alive": True, "pid": os.getpid(), "since": stated["since"]}
    assert page["status_sentence"].startswith("运行中：")
    assert INTERRUPTED not in page["status_sentence"]
    assert "运行中" in build_run_summary(driven["run_dir"])["status_sentence"]


def test_a_run_that_states_nothing_is_shown_as_it_was(driven: Mapping[str, Any]) -> None:
    """A8.4: a run from before (no ``engine.json``): ``alive`` is ``None`` and the page says 运行中 as before.
    A file that says nothing usable is as good as none."""
    run_dir = driven["run_dir"]
    (run_dir / ENGINE_FILE).unlink()
    page = build_run_payload(run_dir)
    assert page["engine"] == {"alive": None, "pid": None, "since": None}
    assert page["status_sentence"].startswith("运行中：")
    for said in ("{not json", "[]", '{"pid": 0, "create_time": 1.0}', '{"pid": "4242"}', ""):
        (run_dir / ENGINE_FILE).write_text(said, encoding="utf-8")
        assert build_run_payload(run_dir)["engine"]["alive"] is None, said
    (run_dir / ENGINE_FILE).unlink()


def test_a_run_that_is_over_is_not_called_interrupted(seeded: Mapping[str, Any]) -> None:
    """Whatever became of its engine, a run that ended says how it ended."""
    conn = sqlite3.connect(str(seeded["db"]))
    try:
        conn.execute("UPDATE runs SET status = 'finished' WHERE run_id = ?", (RUN,))
        conn.commit()
    finally:
        conn.close()
    _gone(seeded["run_dir"])
    page = build_run_payload(seeded["run_dir"])
    assert page["engine"]["alive"] is False
    assert page["status_sentence"].startswith("已结束：")
    assert build_run_summary(seeded["run_dir"])["status_sentence"].startswith("已结束：")


# ---------- 「更新于」: when a job last printed ----------


def _printing_job(seeded: Mapping[str, Any], task_id: str = "t-0301") -> Path:
    """A script task that is running and has a log, as a job that is printing leaves it."""
    log = seeded["run_dir"] / "tasks" / task_id / "job.log"
    log.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(seeded["db"]))
    try:
        conn.execute(
            "INSERT INTO tasks (task_id, run_id, name, kind, status, log_path, created_at, started_at)"
            " VALUES (?, ?, 'probe', 'script', 'running', ?, 1700000500.0, 1700000500.0)",
            (task_id, RUN, str(log)),
        )
        conn.commit()
    finally:
        conn.close()
    return log


def test_when_a_run_last_changed_is_when_its_job_last_printed(seeded: Mapping[str, Any]) -> None:
    """WP8 做法 3: 「更新于」 is when a running job last printed where that is later than the run's row, on
    the run's page and in the row of the home table; with nothing printing it is when the run last changed
    by its row or by a task that ended."""
    run_dir = seeded["run_dir"]
    assert build_run_payload(run_dir)["last_activity"] == LAST_ENDED
    log = _printing_job(seeded)
    log.write_text("epoch 1/2\n", encoding="utf-8")
    printed = LAST_ENDED + 100.0
    os.utime(log, (printed, printed))
    page = build_run_payload(run_dir)
    assert page["updated_at"] == RUN_UPDATED_AT, "the row itself is not changed"
    assert page["last_activity"] == pytest.approx(printed, abs=1.0)
    assert build_run_summary(run_dir)["last_activity"] == pytest.approx(printed, abs=1.0)
    log.unlink()
    assert build_run_payload(run_dir)["last_activity"] == LAST_ENDED
    assert build_run_summary(run_dir)["last_activity"] == LAST_ENDED


def test_a_task_that_ended_later_than_the_others_is_when_the_run_last_changed(seeded: Mapping[str, Any]) -> None:
    conn = sqlite3.connect(str(seeded["db"]))
    try:
        conn.execute("UPDATE tasks SET finished_at = ? WHERE task_id = 't-0101'", (LAST_ENDED + 5.0,))
        conn.commit()
    finally:
        conn.close()
    assert build_run_payload(seeded["run_dir"])["last_activity"] == LAST_ENDED + 5.0
    assert build_run_summary(seeded["run_dir"])["last_activity"] == LAST_ENDED + 5.0


# ---------- the page is told when the engine goes ----------


def test_the_page_is_told_when_the_engine_goes_though_nothing_in_the_run_changed(
    seeded: Mapping[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    """The engine's going is written in no file of the run: the stamp of what the page reads changes with it,
    so an answer about the run is not sent as "not modified" after the engine is gone."""
    note_engine(seeded["run_dir"])
    srv = create_server(project_dir=seeded["proj"], host="127.0.0.1", port=0)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    path = f"/api/run?run_id={RUN}&w=1000&hw=492"

    def asked(headers: dict[str, str]) -> tuple[int, bytes, str]:
        conn = http.client.HTTPConnection(srv.host, srv.port, timeout=15.0)
        try:
            conn.request("GET", path, headers=headers)
            response = conn.getresponse()
            return response.status, response.read(), response.headers.get("ETag", "")
        finally:
            conn.close()

    try:
        status, body, etag = asked({})
        assert status == 200 and json.loads(body)["engine"]["alive"] is True
        assert asked({"If-None-Match": etag})[:3] == (304, b"", etag)

        def gone(_run_dir: Path) -> dict[str, Any]:
            return {"alive": False, "pid": 1, "since": 1.0}

        monkeypatch.setattr(registry, "engine_of", gone)
        monkeypatch.setattr(payload, "engine_of", gone)
        status, body, _again = asked({"If-None-Match": etag})
        assert status == 200, "the engine going is a change the page is told of"
        said = json.loads(body)["status_sentence"]
        assert said.startswith(INTERRUPTED), said
    finally:
        srv.shutdown()
        srv.server_close()


def test_where_there_is_no_run_nothing_is_stated(tmp_path: Path) -> None:
    note_engine(tmp_path / "no-run")
    assert not (tmp_path / "no-run").exists()
