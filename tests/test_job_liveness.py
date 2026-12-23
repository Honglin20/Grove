"""A job is declared lost only once its wrapper is confirmed gone.

``docs/status/2026-12-23-node-page-work-order.md`` WP1. On 2026-12-23 a healthy probe job was declared lost
while one read of its heartbeat file failed under load, and it finished a minute and a half later.
"""

from __future__ import annotations

import dataclasses
import io
import json
import os
import sys
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from grove.runtime import _jobrun_stream
from grove.runtime import jobs as jobs_module
from grove.runtime._contracts import JobHeartbeat, JobRow
from grove.runtime._engine_reconcile import _enqueue_reconciled_job_event, lost_job_detail
from grove.runtime.jobs import ProcessSupervisor
from grove.spec import EventKind, FailReason, JobStatus
from grove.web.status import friendly_error


def _row(tmp_path: Path, **overrides: Any) -> JobRow:
    """A job that started long ago, so the startup grace is over."""
    fields: dict[str, Any] = {
        "job_id": "j-1",
        "run_id": "r-1",
        "task_id": "t-1",
        "status": JobStatus.RUNNING,
        "argv_json": '["python", "x.py"]',
        "cwd": str(tmp_path),
        "log_path": str(tmp_path / "j-1.log"),
        "hb_path": str(tmp_path / "j-1.hb"),
        "exit_path": str(tmp_path / "j-1.exit.json"),
        "started_at": time.time() - 500.0,
    }
    fields.update(overrides)
    return JobRow(**fields)


def _alive_identity() -> tuple[int, float]:
    """This test process: a process that is certainly there."""
    pid = os.getpid()
    return pid, float(jobs_module._read_create_time_cross_platform(pid))


def _write_heartbeat(path: Path, pid: int, create_time: float) -> None:
    heartbeat = JobHeartbeat(job_id="j-1", pid=pid, pgid=pid, create_time=create_time, updated_at=time.time() - 2.0)
    path.write_text(json.dumps(heartbeat.to_dict()), encoding="utf-8")


def _write_receipt(path: Path, output: dict[str, Any]) -> None:
    path.write_text(
        json.dumps(
            {
                "job_id": "j-1",
                "exit_code": 0,
                "finished_at": time.time(),
                "term_reason": None,
                "matched_line": None,
                "output_json": output,
                "final_offset": 10,
            }
        ),
        encoding="utf-8",
    )


@pytest.fixture
def clock(monkeypatch: pytest.MonkeyPatch) -> list[float]:
    """The clock ``runtime/jobs.py`` reads, so the confirm window passes without waiting."""
    now = [1_000.0]
    monkeypatch.setattr(jobs_module, "time", SimpleNamespace(time=lambda: now[0]))
    return now


def test_a_job_whose_heartbeat_cannot_be_read_once_is_not_lost(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    pid, ctime = _alive_identity()
    _write_heartbeat(tmp_path / "j-1.hb", pid, ctime)
    sup = ProcessSupervisor()
    seen = sup.inspect_job(_row(tmp_path))
    assert seen.status is JobStatus.RUNNING
    assert seen.heartbeat_at is not None

    # The next read of the heartbeat file fails, as it did on 2026-12-23 under load
    real_read = jobs_module._read_heartbeat_raw
    reads = {"failed": 0}

    def flaky_read(path: str) -> dict[str, Any] | None:
        if reads["failed"] == 0:
            reads["failed"] += 1
            return None
        return real_read(path)

    monkeypatch.setattr(jobs_module, "_read_heartbeat_raw", flaky_read)
    again = sup.inspect_job(seen)
    assert again.status is JobStatus.RUNNING
    assert again.term_reason is None


def test_a_running_job_whose_heartbeat_file_is_gone_is_kept_while_its_process_is_there(tmp_path: Path) -> None:
    pid, ctime = _alive_identity()
    row = _row(tmp_path, pid=pid, proc_create_time=ctime, heartbeat_at=time.time() - 1.0)
    seen = ProcessSupervisor().inspect_job(row)
    assert seen.status is JobStatus.RUNNING


def test_a_dead_wrapper_is_lost_only_after_the_confirm_window(tmp_path: Path, clock: list[float]) -> None:
    _write_heartbeat(tmp_path / "j-1.hb", os.getpid(), 1.0)  # a create time of an earlier process: not this one
    sup = ProcessSupervisor(lost_confirm_seconds=10.0)
    row = _row(tmp_path)

    assert sup.inspect_job(row).status is JobStatus.RUNNING
    clock[0] += 5.0
    assert sup.inspect_job(row).status is JobStatus.RUNNING
    clock[0] += 5.1
    lost = sup.inspect_job(row)
    assert lost.status is JobStatus.LOST
    assert lost.term_reason is FailReason.LOST


def test_a_wrapper_seen_again_inside_the_window_is_not_lost(tmp_path: Path, clock: list[float]) -> None:
    pid, ctime = _alive_identity()
    _write_heartbeat(tmp_path / "j-1.hb", os.getpid(), 1.0)
    sup = ProcessSupervisor(lost_confirm_seconds=10.0)
    row = _row(tmp_path)
    assert sup.inspect_job(row).status is JobStatus.RUNNING
    clock[0] += 5.0
    _write_heartbeat(tmp_path / "j-1.hb", pid, ctime)  # the file names the living process again
    assert sup.inspect_job(row).status is JobStatus.RUNNING
    clock[0] += 20.0
    assert sup.inspect_job(row).status is JobStatus.RUNNING


def test_a_receipt_that_turns_up_inside_the_window_wins(tmp_path: Path, clock: list[float]) -> None:
    _write_heartbeat(tmp_path / "j-1.hb", os.getpid(), 1.0)
    sup = ProcessSupervisor(lost_confirm_seconds=10.0)
    row = _row(tmp_path)
    assert sup.inspect_job(row).status is JobStatus.RUNNING
    clock[0] += 6.0
    _write_receipt(tmp_path / "j-1.exit.json", {"accuracy": 0.99})
    clock[0] += 6.0
    done = sup.inspect_job(row)
    assert done.status is JobStatus.EXITED
    assert done.exit_code == 0
    assert json.loads(done.output_json) == {"accuracy": 0.99}


def test_a_wrapper_alive_past_the_grace_without_a_first_heartbeat_is_waited_for(tmp_path: Path) -> None:
    pid, ctime = _alive_identity()
    row = _row(tmp_path, status=JobStatus.STARTING, pid=pid, proc_create_time=ctime)
    seen = ProcessSupervisor().inspect_job(row)
    assert seen.status is JobStatus.STARTING
    assert seen.term_reason is None


def test_a_starting_row_without_a_process_is_lost_past_the_grace(tmp_path: Path) -> None:
    row = _row(tmp_path, status=JobStatus.STARTING)
    seen = ProcessSupervisor().inspect_job(row)
    assert seen.status is JobStatus.LOST


def _stream_context(tmp_path: Path) -> _jobrun_stream.StreamPipeContext:
    heartbeat = _jobrun_stream.HeartbeatContext(
        hb_path=tmp_path / "j-1.hb", job_id="j-1", pid=os.getpid(), pgid=os.getpid(), create_time=1.0
    )
    log = open(tmp_path / "j-1.log", "ab")  # noqa: SIM115
    return _jobrun_stream.StreamPipeContext(None, None, log, None, heartbeat, None, None, lambda: False)


def test_a_heartbeat_that_cannot_be_written_does_not_end_the_job(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def refuse(ctx: Any) -> None:
        raise PermissionError(5, "拒绝访问。", str(ctx.hb_path))

    monkeypatch.setattr(_jobrun_stream, "write_heartbeat_ctx", refuse)
    _jobrun_stream._hb_failure_noted.clear()
    ctx = _stream_context(tmp_path)
    assert _jobrun_stream._check_timers_and_heartbeat(ctx, 100.0, 0.0, 99.0, 99.0) == (None, 100.0)
    assert _jobrun_stream._check_timers_and_heartbeat(ctx, 101.0, 0.0, 99.0, 100.0) == (None, 101.0)
    ctx.log_file.close()
    said = (tmp_path / "j-1.log").read_text(encoding="utf-8")
    # Said once in a while, not on every tick
    assert said.count("heartbeat could not be written") == 1


def test_the_first_heartbeat_that_cannot_be_written_does_not_end_the_wrapper(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def refuse(ctx: Any) -> None:
        raise PermissionError(5, "拒绝访问。", str(ctx.hb_path))

    monkeypatch.setattr(_jobrun_stream, "write_heartbeat_ctx", refuse)
    heartbeat = _jobrun_stream.HeartbeatContext(
        hb_path=tmp_path / "first.hb", job_id="j-first", pid=os.getpid(), pgid=os.getpid(), create_time=1.0
    )
    log = io.BytesIO()
    _jobrun_stream.write_heartbeat_safely(heartbeat, log)
    assert b"heartbeat could not be written" in log.getvalue()


class _Store:
    """What ``_enqueue_reconciled_job_event`` needs of the store."""

    def __init__(self) -> None:
        self.events: list[dict[str, Any]] = []

    def enqueue_event(self, run_id: str, kind: EventKind, **kwargs: Any) -> None:
        self.events.append({"run_id": run_id, "kind": kind, **kwargs})


def test_the_failure_of_a_lost_job_says_what_was_known(tmp_path: Path) -> None:
    sup = ProcessSupervisor(lost_confirm_seconds=10.0)
    log = tmp_path / "j-1.log"
    log.write_text("start\n", encoding="utf-8")
    output_time = os.path.getmtime(log)
    beat = time.time() - 30.0
    lost = _row(tmp_path, heartbeat_at=beat, log_path=str(log))
    detail = lost_job_detail(sup, lost)
    assert "not seen for 10s on end" in detail
    assert time.strftime("%H:%M:%S", time.localtime(beat)) in detail
    assert time.strftime("%H:%M:%S", time.localtime(output_time)) in detail
    assert str(log) in detail

    store = _Store()
    marked = jobs_module._mark_job_lost(dataclasses.replace(lost), time.time())
    _enqueue_reconciled_job_event(store, "r-1", marked, time.time(), lost_detail=detail)
    (event,) = store.events
    assert event["kind"] is EventKind.TASK_FAILED
    message = event["payload"]["message"]
    assert message.startswith("Script job j-1 terminated with reason=lost (exit_code=None); wrapper not seen for 10s")
    said = friendly_error("lost", message)
    assert said.startswith("作业进程丢失（10 秒内持续不可见；最后心跳 ")
    assert "最后输出 " in said


def test_a_lost_job_without_evidence_still_reads_as_lost() -> None:
    said = friendly_error("lost", "Script job j-9 terminated with reason=lost (exit_code=-1)")
    assert said == "作业进程丢失（退出码 -1）"


def test_a_real_job_survives_one_failed_read_of_its_heartbeat_and_is_not_lost(tmp_path: Path) -> None:
    script = tmp_path / "job.py"
    script.write_text(
        "import time\nprint('epoch 1/2', flush=True)\ntime.sleep(2.5)\nprint('{\"accuracy\": 0.99}', flush=True)\n",
        encoding="utf-8",
    )
    paths = {name: tmp_path / f"j-live.{name}" for name in ("log", "hb", "exit.json", "out.json")}
    sup = ProcessSupervisor()
    job = sup.spawn_job(
        job_id="j-live",
        run_id="r-1",
        task_id="t-1",
        argv=[sys.executable, str(script)],
        cwd=tmp_path,
        env={},
        log_path=paths["log"],
        hb_path=paths["hb"],
        exit_path=paths["exit.json"],
        output_json_path=paths["out.json"],
    )
    try:
        # The job is starting until its first heartbeat, which on a loaded machine takes a moment
        seen = sup.inspect_job(job)
        deadline = time.monotonic() + 30.0
        while seen.status is JobStatus.STARTING and time.monotonic() < deadline:
            time.sleep(0.05)
            seen = sup.inspect_job(job)
        assert seen.status is JobStatus.RUNNING, seen.status

        real_read = jobs_module._read_heartbeat_raw
        monkey = {"on": True}

        def failing_once(path: str) -> dict[str, Any] | None:
            if monkey["on"]:
                monkey["on"] = False
                return None
            return real_read(path)

        jobs_module._read_heartbeat_raw = failing_once
        try:
            assert sup.inspect_job(seen).status is JobStatus.RUNNING
        finally:
            jobs_module._read_heartbeat_raw = real_read

        deadline = time.monotonic() + 60.0
        while time.monotonic() < deadline:
            done = sup.inspect_job(seen)
            if done.status not in (JobStatus.STARTING, JobStatus.RUNNING):
                break
            time.sleep(0.2)
        assert done.status is JobStatus.EXITED, done.status
        assert done.exit_code == 0
        assert json.loads(done.output_json) == {"accuracy": 0.99}
    finally:
        sup.terminate_job(job)
