"""Concurrency-safety regression suite for the Grove runtime (thread and process level).

Pins the fixes for the races reproduced during the 2026-12-14 review:
- a blocked ``grove_wait`` polling ``advance()`` while subagents call ``grove_done`` handed the same
  event to the method twice (duplicate follow-up tasks);
- a ``grove_done`` racing another ``advance()`` caller launched 2–3 processes for one script task;
- two concurrent ``grove_next`` calls both selected the same READY tasks and raised ``IntegrityError``.

Also covers the rules that came with the fix: one active run per project, the job row being reserved
before the process is spawned, resume re-queuing in-flight agent tasks, undeclared resource pools
pausing the run, and the host-hook sentinel; and the job wrapper staying alive while the engine reads
its heartbeat (``os.replace`` fails on Windows while a reader holds the destination).
"""

from __future__ import annotations

import json
import os
import signal
import subprocess
import sys
import threading
import time
from dataclasses import replace
from pathlib import Path
from typing import Any, Iterator

import pytest

from grove.runtime.locks import LockTimeout, file_lock, named_lock, run_lock
from grove.runtime.run import ActiveRunExistsError, GUARD_SENTINEL_NAME, RuntimeEngine
from grove.runtime.store import SQLiteStore, project_registry_id
from grove.spec import (
    ACTIVE_JOB_STATUSES,
    DispatchStatus,
    JobStatus,
    RunStatus,
    TaskKind,
    TaskStatus,
    resolve_grove_home,
)

_MARKER_CODE = (
    "import os,time,sys;"
    "open(os.path.join(sys.argv[1],'pids'),'a').write(str(os.getpid())+'\\n');"
    "time.sleep(90)"
)

_FLOW = '''import time

from grove.api import Finish, Method, Task

MARKER_ARGV = __MARKER__
AGENT_KW = dict(kind="agent", role="worker", brief="work", deliverables=[])


def _long(project_dir):
    return Task(kind="script", name="long", argv=[*MARKER_ARGV, str(project_dir)])


class Repro(Method):
    def on_event(self, ctx, event):
        kind = type(event).__name__
        mode = ctx.inputs.get("mode", "A")
        seen = ctx.state.setdefault("seen", [])
        task = getattr(event, "task", None)
        is_agent = task is not None and str(getattr(task.kind, "value", task.kind)) == "agent"
        if is_agent and kind in ("TaskDone", "TaskFailed"):
            seen.append(f"{kind}:{task.id}")
            time.sleep(float(ctx.inputs.get("delay_ms", 0)) / 1000.0)
            if mode == "C":
                return [_long(ctx.paths.project_dir)]
            if mode == "P":
                return [Task(kind="script", name="needs", argv=[MARKER_ARGV[0], "-c", "pass"], resources={"dev": 1})]
            if mode == "M":
                return [Task(name="x", **AGENT_KW), Finish("completed", summary="mixed")]
            if mode == "F":
                return [Finish("completed", summary="done")]
            return [Task(name="followup-" + task.id, **AGENT_KW)]
        if kind == "Started":
            if mode in ("A", "B"):
                return [Task(name="a", **AGENT_KW), Task(name="b", **AGENT_KW)] + (
                    [_long(ctx.paths.project_dir)] if mode == "A" else []
                )
            return [Task(name="a", **AGENT_KW)]
        return []
'''


class _StubExporter:
    """Keeps the detached web dashboard out of these tests."""

    def ensure_server(
        self,
        *,
        project_dir: Path,
        host: str = "127.0.0.1",
        port: int = 0,
        run_id: str | None = None,
    ) -> None:
        return None

    def export_run_archive(self, run_dir: Path) -> Path:
        return Path(run_dir) / "run-page.html"


@pytest.fixture(autouse=True)
def _hermetic_grove_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Path]:
    isolated = tmp_path / "grove_home"
    monkeypatch.setenv("GROVE_HOME", str(isolated))
    yield isolated
    for pids_file in tmp_path.rglob("pids"):
        for raw in pids_file.read_text().split():
            if raw.isdigit():
                try:
                    os.kill(int(raw), signal.SIGTERM)
                except OSError:
                    pass


def _make_project(root: Path, mode: str, delay_ms: int = 0, run_yaml: str = "") -> Path:
    root.mkdir(parents=True)
    mdir = root / "methods" / "repro"
    (mdir / "agents").mkdir(parents=True)
    marker = [sys.executable, "-c", _MARKER_CODE]
    (mdir / "flow.py").write_text(_FLOW.replace("__MARKER__", repr(marker)), encoding="utf-8")
    (mdir / "method.yml").write_text(
        'name: repro\nspec: "3.1"\ndescription: repro\nentry: flow.py:Repro\ninputs:\n'
        "  mode:\n    type: string\n    default: A\n  delay_ms:\n    type: integer\n    default: 0\n",
        encoding="utf-8",
    )
    (mdir / "agents" / "worker.md").write_text(
        "---\nname: worker\ndescription: repro worker\ntools: [read, write]\n---\nrepro\n", encoding="utf-8"
    )
    (root / "grove.yml").write_text(
        f"method: methods/repro\nrun:\n  max_parallel: 2\n{run_yaml}inputs:\n  mode: {mode}\n  delay_ms: {delay_ms}\n",
        encoding="utf-8",
    )
    return root


def _engine(proj: Path) -> RuntimeEngine:
    return RuntimeEngine(proj, exporter=_StubExporter())


def _read(proj: Path, run_id: str):
    with SQLiteStore(proj / ".grove" / "runs" / run_id / "grove.db") as st:
        return (
            st.get_run(run_id),
            st.list_tasks(run_id),
            st.list_jobs(run_id),
            st.list_dispatches(run_id),
            st.list_events(run_id),
        )


def _launched_pids(proj: Path) -> list[int]:
    pids_file = proj / "pids"
    if not pids_file.is_file():
        return []
    return [int(x) for x in pids_file.read_text().split() if x.isdigit()]


def _wait_until(predicate: Any, timeout: float = 10.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(0.1)
    return bool(predicate())


# ---------------------------------------------------------------------------
# Locks
# ---------------------------------------------------------------------------


def test_named_lock_serializes_threads_and_is_reentrant(tmp_path: Path) -> None:
    lock_path = tmp_path / "x.lock"
    order: list[str] = []
    held = threading.Event()

    def first() -> None:
        with named_lock(lock_path):
            order.append("first-in")
            held.set()
            time.sleep(0.25)
            order.append("first-out")

    def second() -> None:
        held.wait(2.0)
        with named_lock(lock_path):
            order.append("second-in")

    threads = [threading.Thread(target=first), threading.Thread(target=second)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(5)

    assert order == ["first-in", "first-out", "second-in"]
    with run_lock(tmp_path):
        with run_lock(tmp_path):
            pass


def test_file_lock_spans_processes_and_times_out(tmp_path: Path) -> None:
    lock_path = tmp_path / "x.lock"
    holder = subprocess.Popen(
        [
            sys.executable,
            "-c",
            "import sys,time\n"
            "from grove.runtime.locks import file_lock\n"
            "with file_lock(sys.argv[1]):\n"
            "    print('held', flush=True)\n"
            "    time.sleep(1.2)\n",
            str(lock_path),
        ],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    try:
        assert holder.stdout is not None and holder.stdout.readline().strip() == "held"
        with pytest.raises(LockTimeout):
            with file_lock(lock_path, timeout=0.2):
                pass
        started = time.monotonic()
        with file_lock(lock_path, timeout=10.0):
            waited = time.monotonic() - started
        assert waited >= 0.5
    finally:
        holder.wait(10)
    assert holder.returncode == 0


# ---------------------------------------------------------------------------
# The three reproduced races
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("delay_ms", [0, 150])
def test_waiter_and_grove_done_deliver_each_event_exactly_once(tmp_path: Path, delay_ms: int) -> None:
    for trial in range(3):
        proj = _make_project(tmp_path / f"a{delay_ms}_{trial}", "A", delay_ms)
        engine = _engine(proj)
        run_id = engine.start_or_resume()["run_id"]
        claimed = [d["task_id"] for d in engine.next_step(run_id)["dispatch"]][:2]
        assert len(claimed) == 2

        stop = threading.Event()
        errors: list[BaseException] = []

        def waiter() -> None:
            while not stop.is_set():
                try:
                    _engine(proj).wait_for_change(run_id, seconds=1.0)
                except BaseException as exc:  # noqa: BLE001 - surfaced by the assertion below
                    errors.append(exc)
                    return

        thread = threading.Thread(target=waiter)
        thread.start()
        try:
            time.sleep(0.3)
            for task_id in claimed:
                engine.complete_task(run_id, task_id, 1)
                time.sleep(0.05)
        finally:
            stop.set()
            thread.join(10)
        assert not thread.is_alive()
        assert not errors

        run, tasks, _, _, events = _read(proj, run_id)
        seen = json.loads(run.state_json)["seen"]
        assert sorted(seen) == ["TaskDone:t-0001", "TaskDone:t-0002"]
        followups = [t for t in tasks if t.name.startswith("followup-")]
        assert len(followups) == 2
        agent_events = [ev for ev in events if ev.task_id in claimed]
        assert len(agent_events) == 2 and all(ev.delivered for ev in agent_events)
        engine.control_run(run_id, jobs="kill")


def test_concurrent_grove_next_claims_are_disjoint_and_error_free(tmp_path: Path) -> None:
    proj = _make_project(tmp_path / "b", "B")
    engine = _engine(proj)
    run_id = engine.start_or_resume()["run_id"]

    got: dict[str, list[str]] = {}
    errors: list[BaseException] = []
    barrier = threading.Barrier(3)

    def claim(name: str) -> None:
        try:
            barrier.wait(5)
            got[name] = sorted(d["task_id"] for d in _engine(proj).next_step(run_id)["dispatch"])
        except BaseException as exc:  # noqa: BLE001 - surfaced by the assertion below
            errors.append(exc)

    threads = [threading.Thread(target=claim, args=(name,)) for name in ("n1", "n2", "n3")]
    for t in threads:
        t.start()
    for t in threads:
        t.join(15)

    assert not errors
    flat = [task_id for ids in got.values() for task_id in ids]
    assert len(flat) == len(set(flat)) == 2
    _, tasks, _, dispatches, _ = _read(proj, run_id)
    assert all(t.dispatch_count == 1 for t in tasks if t.kind is TaskKind.AGENT)
    running = [d for d in dispatches if d.status is DispatchStatus.RUNNING]
    assert sorted(d.task_id for d in running) == sorted(flat)
    engine.control_run(run_id)


def test_grove_done_racing_another_advance_caller_launches_one_process(tmp_path: Path) -> None:
    for trial in range(3):
        proj = _make_project(tmp_path / f"c{trial}", "C")
        engine = _engine(proj)
        run_id = engine.start_or_resume()["run_id"]
        task_id = engine.next_step(run_id)["dispatch"][0]["task_id"]
        errors: list[BaseException] = []

        def done() -> None:
            try:
                _engine(proj).complete_task(run_id, task_id, 1)
            except BaseException as exc:  # noqa: BLE001 - surfaced by the assertion below
                errors.append(exc)

        def poller() -> None:
            end = time.monotonic() + 1.0
            while time.monotonic() < end:
                try:
                    _engine(proj).advance(run_id)
                except BaseException as exc:  # noqa: BLE001 - surfaced by the assertion below
                    errors.append(exc)
                    return

        threads = [threading.Thread(target=done), threading.Thread(target=poller)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(15)
        # Grace for a second, wrongly launched process to show up.
        time.sleep(0.5)
        # Then the script's own signal, not an assumption: starting the wrapper can take seconds,
        # and the job row leaves `starting` only once an advance sees the wrapper's first heartbeat.
        deadline = time.monotonic() + 30.0
        while not _launched_pids(proj) and time.monotonic() < deadline:
            time.sleep(0.02)
        engine.advance(run_id)

        assert not errors
        assert len(_launched_pids(proj)) == 1
        _, _, jobs, _, events = _read(proj, run_id)
        assert len(jobs) == 1
        assert jobs[0].status is not JobStatus.STARTING  # the authoritative post-spawn row is in place
        assert [ev.kind for ev in events].count("task_done") == 1
        engine.control_run(run_id, jobs="kill")


# ---------------------------------------------------------------------------
# Job reservation before spawn
# ---------------------------------------------------------------------------


def test_pid_less_starting_row_left_by_a_crash_is_reconciled_as_lost(tmp_path: Path) -> None:
    proj = _make_project(tmp_path / "d", "A")
    engine = _engine(proj)
    run_id = engine.start_or_resume()["run_id"]
    _, tasks, jobs, _, _ = _read(proj, run_id)
    script_task = next(t for t in tasks if t.kind is TaskKind.SCRIPT)
    job = jobs[0]
    assert job.task_id == script_task.task_id
    assert script_task.status is TaskStatus.RUNNING

    # Simulate a launcher that died right after committing the reservation: no process, no heartbeat,
    # and the row still says `starting` with no pid well past the startup grace.
    engine.supervisor.terminate_job(job)
    Path(job.hb_path).unlink(missing_ok=True)
    Path(job.exit_path).unlink(missing_ok=True)
    with engine._open_store(run_id) as st:
        st.replace_job(
            replace(
                job,
                status=JobStatus.STARTING,
                pid=None,
                pgid=None,
                proc_create_time=None,
                heartbeat_at=None,
                started_at=time.time() - 120.0,
            )
        )

    engine.advance(run_id)

    _, tasks, jobs, _, events = _read(proj, run_id)
    failed = next(t for t in tasks if t.task_id == script_task.task_id)
    assert failed.status is TaskStatus.FAILED
    assert str(failed.error_reason) == "lost"
    assert jobs[0].status is JobStatus.LOST
    assert any(ev.kind == "task_failed" and ev.task_id == script_task.task_id for ev in events)


# ---------------------------------------------------------------------------
# Rules that came with the fix
# ---------------------------------------------------------------------------


def test_second_run_is_refused_until_the_first_is_stopped(tmp_path: Path) -> None:
    proj = _make_project(tmp_path / "e", "B")
    engine = _engine(proj)
    first = engine.start_or_resume()["run_id"]

    with pytest.raises(ActiveRunExistsError) as exc_info:
        engine.start_or_resume()
    assert exc_info.value.run_id == first
    assert exc_info.value.status == str(RunStatus.RUNNING)

    engine.control_run(first)
    time.sleep(1.1)  # run ids carry a per-second stamp
    second = engine.start_or_resume()["run_id"]
    assert second != first
    engine.control_run(second)


def test_resume_requeues_in_flight_agent_tasks(tmp_path: Path) -> None:
    proj = _make_project(tmp_path / "f", "B")
    engine = _engine(proj)
    run_id = engine.start_or_resume()["run_id"]
    claimed = sorted(d["task_id"] for d in engine.next_step(run_id)["dispatch"])
    assert len(claimed) == 2

    resumed = engine.start_or_resume(run_id)
    assert resumed["run_id"] == run_id
    _, tasks, _, dispatches, events = _read(proj, run_id)
    assert all(t.status is TaskStatus.READY for t in tasks if t.kind is TaskKind.AGENT)
    assert all(d.status is DispatchStatus.ABORTED for d in dispatches)
    assert any(ev.kind == "resumed" for ev in events)

    step = engine.next_step(run_id)
    assert sorted(d["task_id"] for d in step["dispatch"]) == claimed
    assert all(d["dispatch"] == 2 for d in step["dispatch"])
    engine.control_run(run_id)


def test_undeclared_resource_pool_pauses_the_run_and_resume_picks_up_the_declaration(
    tmp_path: Path,
) -> None:
    proj = _make_project(tmp_path / "g", "P")
    engine = _engine(proj)
    run_id = engine.start_or_resume()["run_id"]
    task_id = engine.next_step(run_id)["dispatch"][0]["task_id"]

    # The offending event stays undelivered instead of poisoning every later advance().
    engine.complete_task(run_id, task_id, 1)
    run, tasks, _, _, events = _read(proj, run_id)
    assert run.status is RunStatus.ATTENTION
    assert "'dev'" in (run.attention_message or "")
    assert "run.resources" in (run.attention_message or "")
    assert not any(t.name == "needs" for t in tasks)
    assert sum(1 for ev in events if ev.delivered) == 1
    status = engine.get_status(run_id)
    assert status["status"] == str(RunStatus.ATTENTION)

    cfg_path = proj / "grove.yml"
    cfg_path.write_text(
        cfg_path.read_text(encoding="utf-8").replace(
            "run:\n", 'run:\n  resources:\n    dev:\n      tokens: ["0"]\n      env: {DEV_ID: "{token}"}\n'
        ),
        encoding="utf-8",
    )
    engine.start_or_resume(run_id)

    run, tasks, _, _, _ = _read(proj, run_id)
    assert run.status is RunStatus.RUNNING
    assert any(t.name == "needs" for t in tasks)

    def script_finished() -> bool:
        engine.advance(run_id)  # the detached script's exit is only reconciled when the engine advances
        _, current_tasks, _, _, current_events = _read(proj, run_id)
        needs = [t for t in current_tasks if t.name == "needs"]
        return bool(needs) and any(
            ev.kind == "task_done" and ev.task_id == needs[0].task_id for ev in current_events
        )

    assert _wait_until(script_finished)
    engine.control_run(run_id, jobs="kill")


def test_finish_returned_alongside_a_task_is_a_method_error(tmp_path: Path) -> None:
    proj = _make_project(tmp_path / "h", "M")
    engine = _engine(proj)
    run_id = engine.start_or_resume()["run_id"]
    task_id = engine.next_step(run_id)["dispatch"][0]["task_id"]

    engine.complete_task(run_id, task_id, 1)
    run, tasks, _, _, _ = _read(proj, run_id)
    assert run.status is RunStatus.ATTENTION
    assert "alone" in (run.attention_message or "")
    assert not any(t.name == "x" for t in tasks)
    engine.control_run(run_id)


def test_guard_sentinel_tracks_the_active_run(tmp_path: Path) -> None:
    proj = _make_project(tmp_path / "i", "B")
    marker = proj / ".grove" / GUARD_SENTINEL_NAME
    engine = _engine(proj)
    run_id = engine.start_or_resume()["run_id"]
    assert marker.is_file()

    engine.control_run(run_id)
    assert not marker.exists()

    time.sleep(1.1)
    finishing = engine.start_or_resume()["run_id"]
    assert marker.is_file()
    task_id = engine.next_step(finishing)["dispatch"][0]["task_id"]
    engine.start_or_resume(finishing)  # requeue keeps the run active: the marker must stay
    assert marker.is_file()
    engine.control_run(finishing)
    assert not marker.exists()


def test_guard_sentinel_is_removed_when_the_run_finishes(tmp_path: Path) -> None:
    proj = _make_project(tmp_path / "j", "F")
    marker = proj / ".grove" / GUARD_SENTINEL_NAME
    engine = _engine(proj)
    run_id = engine.start_or_resume()["run_id"]
    assert marker.is_file()
    task_id = engine.next_step(run_id)["dispatch"][0]["task_id"]

    engine.complete_task(run_id, task_id, 1)
    run, _, _, _, _ = _read(proj, run_id)
    assert run.status is RunStatus.FINISHED
    assert not marker.exists()


def test_advancing_a_finished_run_keeps_the_guard_of_its_successor(tmp_path: Path) -> None:
    proj = _make_project(tmp_path / "j2", "F")
    marker = proj / ".grove" / GUARD_SENTINEL_NAME
    engine = _engine(proj)
    first = engine.start_or_resume()["run_id"]
    engine.complete_task(first, engine.next_step(first)["dispatch"][0]["task_id"], 1)
    assert not marker.exists()

    second = engine.start_or_resume()["run_id"]
    task_id = engine.next_step(second)["dispatch"][0]["task_id"]
    engine.next_step(first)  # a late wakeup for the finished run must not switch the guard off
    assert marker.is_file()

    marker.unlink()
    engine.advance(second)  # ... and a marker removed by hand comes back on the next advance
    assert marker.is_file()
    engine.complete_task(second, task_id, 1)
    assert not marker.exists()


def test_idle_status_calls_do_not_rewrite_the_project_registry(tmp_path: Path) -> None:
    proj = _make_project(tmp_path / "k", "B")
    engine = _engine(proj)
    run_id = engine.start_or_resume()["run_id"]
    registry = resolve_grove_home() / "projects" / f"{project_registry_id(proj)}.json"
    assert registry.is_file()
    before = registry.stat().st_mtime_ns

    for _ in range(5):
        engine.get_status(run_id)

    assert registry.stat().st_mtime_ns == before
    engine.control_run(run_id)


def test_status_of_a_run_never_blocks_a_long_watch_of_a_sibling_task(tmp_path: Path) -> None:
    """The long poll inside grove_watch must not keep the run lock."""
    proj = _make_project(tmp_path / "l", "A")
    engine = _engine(proj)
    run_id = engine.start_or_resume()["run_id"]
    claimed = [d["task_id"] for d in engine.next_step(run_id)["dispatch"]][:2]
    outcome: dict[str, Any] = {}

    def watcher() -> None:
        outcome.update(
            _engine(proj).watch_subprocess(
                run_id,
                claimed[0],
                argv=[sys.executable, "-c", "import time; time.sleep(3)"],
                timeout=8,
            )
        )

    thread = threading.Thread(target=watcher)
    thread.start()
    time.sleep(0.8)
    try:
        started = time.monotonic()
        _engine(proj).get_status(run_id)  # would wait behind the lock (and time out) if it were held
        assert time.monotonic() - started < 2.0
    finally:
        thread.join(20)
    assert not thread.is_alive()
    assert outcome  # the watch window completed normally alongside the concurrent status call
    engine.control_run(run_id, jobs="kill")


# ---------------------------------------------------------------------------
# Job receipts written while the engine reads them
# ---------------------------------------------------------------------------


def _spawn_polled_job(tmp_path: Path, job_id: str, script: str):
    from grove.runtime.jobs import ProcessSupervisor

    supervisor = ProcessSupervisor()
    jobs_dir = tmp_path / "jobs"
    job = supervisor.spawn_job(
        job_id=job_id,
        run_id="r-poll",
        task_id="t-poll",
        argv=[sys.executable, "-c", script],
        cwd=tmp_path,
        env={},
        log_path=jobs_dir / f"{job_id}.log",
        hb_path=jobs_dir / f"{job_id}.hb",
        exit_path=jobs_dir / f"{job_id}.exit.json",
        output_json_path=jobs_dir / f"{job_id}.out.json",
    )
    return supervisor, job


def test_job_wrapper_survives_the_engine_polling_its_heartbeat(tmp_path: Path) -> None:
    """Every heartbeat and the exit receipt are replaced while other processes read them."""
    script = "import time; print('tick', flush=True); time.sleep(1.6); print('tock', flush=True)"
    supervisor, job = _spawn_polled_job(tmp_path, "j-poll", script)
    stop = threading.Event()
    polls = [0]

    def poll() -> None:
        while not stop.is_set():
            supervisor.inspect_job(job)
            polls[0] += 1

    pollers = [threading.Thread(target=poll, daemon=True) for _ in range(2)]
    try:
        for thread in pollers:
            thread.start()
        deadline = time.monotonic() + 30.0
        while job.status in ACTIVE_JOB_STATUSES and time.monotonic() < deadline:
            job = supervisor.inspect_job(job)
            time.sleep(0.01)
        stop.set()
        for thread in pollers:
            thread.join(5)
    finally:
        stop.set()
        if job.status in ACTIVE_JOB_STATUSES:
            supervisor.terminate_job(job)

    assert polls[0] > 100  # the receipts were really under fire the whole time
    assert job.status is JobStatus.EXITED, (job.status, job.term_reason)
    assert job.exit_code == 0
    assert Path(job.log_path).read_text(encoding="utf-8").split() == ["tick", "tock"]
    assert not [p for p in (tmp_path / "jobs").iterdir() if p.suffix == ".tmp"]


def test_a_crashed_job_wrapper_leaves_a_receipt_instead_of_disappearing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from grove.runtime import jobrun

    jobs_dir = tmp_path / "jobs"
    jobs_dir.mkdir()
    config = jobrun.JobRunConfig(
        job_id="j-crash",
        argv=(sys.executable, "-c", "pass"),
        cwd=tmp_path,
        env={},
        log_path=jobs_dir / "j-crash.log",
        hb_path=jobs_dir / "j-crash.hb",
        exit_path=jobs_dir / "j-crash.exit.json",
        output_json_path=jobs_dir / "j-crash.out.json",
        watch=jobrun.WatchSpec(),
    )
    (jobs_dir / "spec.json").write_text(json.dumps(config.to_dict()), encoding="utf-8")
    boom = [False]

    def explode(*_args: Any, **_kwargs: Any) -> None:
        boom[0] = True
        raise RuntimeError("simulated wrapper failure")

    monkeypatch.setattr(jobrun, "_stream_windows_pipe", explode)
    monkeypatch.setattr(jobrun, "_stream_posix_pipe", explode)

    rc = jobrun.main(["--spec", str(jobs_dir / "spec.json")])
    assert rc == 1 and boom[0]
    receipt = json.loads((jobs_dir / "j-crash.exit.json").read_text(encoding="utf-8"))
    assert receipt["term_reason"] == "lost"
    assert "simulated wrapper failure" in receipt["matched_line"]
    assert "RuntimeError: simulated wrapper failure" in (jobs_dir / "j-crash.log").read_text(encoding="utf-8")


def test_replace_file_retries_only_transient_sharing_violations(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from grove.runtime import _atomic

    target = tmp_path / "hb.json"
    target.write_text("{}", encoding="utf-8")
    incoming = tmp_path / "new.json"
    incoming.write_text('{"n": 1}', encoding="utf-8")
    real_replace = os.replace
    busy = PermissionError(13, "denied", None, 5)  # ERROR_ACCESS_DENIED as raised by os.replace on Windows
    if getattr(busy, "winerror", None) != 5:
        busy.winerror = 5  # type: ignore[attr-defined]
    calls: list[BaseException | None] = []

    def replace(src: Any, dst: Any) -> None:
        calls.append(None)
        if len(calls) <= 2:
            raise busy
        real_replace(src, dst)

    monkeypatch.setattr(_atomic.os, "replace", replace)
    _atomic.replace_file(incoming, target)
    assert len(calls) == 3 and target.read_text(encoding="utf-8") == '{"n": 1}'

    def always_busy(src: Any, dst: Any) -> None:
        calls.append(busy)
        raise busy

    monkeypatch.setattr(_atomic.os, "replace", always_busy)
    with pytest.raises(PermissionError):
        _atomic.replace_file(incoming, target, timeout=0.05)
    assert len(calls) > 3  # it did retry before giving up

    def missing(src: Any, dst: Any) -> None:
        calls.append(busy)
        raise FileNotFoundError(2, "no such file")

    calls.clear()
    monkeypatch.setattr(_atomic.os, "replace", missing)
    with pytest.raises(FileNotFoundError):
        _atomic.replace_file(incoming, target, timeout=5.0)
    assert len(calls) == 1  # unrelated errors are never retried
