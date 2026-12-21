"""What the receipt says after the watcher itself ended a job.

A job can be ended by its wrapper (abort regex, idle or wall timeout given at spawn time) or by the
watcher that passed one of those at watch time. The wrapper cannot know why its child died when the
watcher terminated it: on Windows it is terminated last and used to record the child's death as a
plain exit. These tests pin that the receipt keeps the watcher's reason on every platform.
"""

from __future__ import annotations

import json
import subprocess
import sys
import textwrap
from pathlib import Path
from typing import Any

import pytest

from grove.runtime._contracts import JobExitReceipt, WatchSpec
from grove.spec import FailReason, WatchEventKind

# How long a watch waits for a job to reach the state its test asserts on: an upper bound that only
# matters when the job does not get there (a job is a Python process, and starting one can take
# seconds on Windows when `sys.executable` is a venv's redirector).
JOB_WINDOW_SECONDS = 30.0


def _read_receipt(path: Path) -> JobExitReceipt:
    return JobExitReceipt.from_dict(json.loads(path.read_text(encoding="utf-8")))


@pytest.fixture
def jobs_dir(tmp_path: Path) -> Path:
    directory = tmp_path / "jobs"
    directory.mkdir()
    return directory


def _spawn(sup: Any, jobs_dir: Path, job_id: str, script: Path) -> Any:
    return sup.spawn_job(
        job_id=job_id,
        run_id="r-01",
        task_id="t-01",
        argv=[sys.executable, str(script)],
        cwd=jobs_dir,
        env={},
        log_path=jobs_dir / f"{job_id}.log",
        hb_path=jobs_dir / f"{job_id}.hb",
        exit_path=jobs_dir / f"{job_id}.exit.json",
        output_json_path=jobs_dir / f"{job_id}.out.json",
    )


class TestWatcherTerminatedJobs:
    def test_abort_regex_given_at_watch_time_is_the_recorded_reason(self, tmp_path: Path, jobs_dir: Path) -> None:
        from grove.runtime.jobs import ProcessSupervisor

        script = tmp_path / "prints_bad_state.py"
        script.write_text(
            "import time\nprint('epoch 1 ok', flush=True)\nprint('DIVERGED loss=nan', flush=True)\ntime.sleep(60)\n",
            encoding="utf-8",
        )
        sup = ProcessSupervisor()
        job = _spawn(sup, jobs_dir, "j-dyn-abort", script)

        outcome = sup.watch_job(job, watch=WatchSpec(abort_regex=(r"DIVERGED",)), window_seconds=JOB_WINDOW_SECONDS)

        assert outcome.event == WatchEventKind.FAIL_MATCHED
        receipt = _read_receipt(jobs_dir / "j-dyn-abort.exit.json")
        assert receipt.term_reason == FailReason.MATCHED_ABORT
        assert receipt.matched_line == "DIVERGED loss=nan"
        assert sup.inspect_job(job).term_reason == FailReason.MATCHED_ABORT

    def test_abort_regex_owned_by_the_wrapper_stays_the_recorded_reason(self, tmp_path: Path, jobs_dir: Path) -> None:
        from grove.runtime.jobs import ProcessSupervisor

        script = tmp_path / "prints_bad_state.py"
        script.write_text("print('DIVERGED loss=nan', flush=True)\nimport time\ntime.sleep(60)\n", encoding="utf-8")
        sup = ProcessSupervisor()
        job = sup.spawn_job(
            job_id="j-owned-abort",
            run_id="r-01",
            task_id="t-01",
            argv=[sys.executable, str(script)],
            cwd=jobs_dir,
            env={},
            log_path=jobs_dir / "j-owned-abort.log",
            hb_path=jobs_dir / "j-owned-abort.hb",
            exit_path=jobs_dir / "j-owned-abort.exit.json",
            output_json_path=jobs_dir / "j-owned-abort.out.json",
            watch=WatchSpec(abort_regex=(r"DIVERGED",)),
        )

        outcome = sup.watch_job(job, from_offset=0, window_seconds=JOB_WINDOW_SECONDS)

        assert outcome.event == WatchEventKind.FAIL_MATCHED
        receipt = _read_receipt(jobs_dir / "j-owned-abort.exit.json")
        assert receipt.term_reason == FailReason.MATCHED_ABORT
        assert receipt.matched_line == "DIVERGED loss=nan"

    def test_idle_timeout_given_at_watch_time_is_the_recorded_reason(self, tmp_path: Path, jobs_dir: Path) -> None:
        from grove.runtime.jobs import ProcessSupervisor

        script = tmp_path / "hangs.py"
        script.write_text("print('boot', flush=True)\nimport time\ntime.sleep(60)\n", encoding="utf-8")
        sup = ProcessSupervisor()
        job = _spawn(sup, jobs_dir, "j-dyn-idle", script)

        outcome = sup.watch_job(job, watch=WatchSpec(idle_timeout_seconds=0.5), window_seconds=JOB_WINDOW_SECONDS)

        assert outcome.event == WatchEventKind.IDLE_TIMEOUT
        assert _read_receipt(jobs_dir / "j-dyn-idle.exit.json").term_reason == FailReason.IDLE_TIMEOUT
        assert sup.inspect_job(job).term_reason == FailReason.IDLE_TIMEOUT

    def test_wall_timeout_given_at_watch_time_is_the_recorded_reason(self, tmp_path: Path, jobs_dir: Path) -> None:
        from grove.runtime.jobs import ProcessSupervisor

        script = tmp_path / "talks_forever.py"
        script.write_text(
            textwrap.dedent(
                """\
                import time
                while True:
                    print('still working', flush=True)
                    time.sleep(0.05)
                """
            ),
            encoding="utf-8",
        )
        sup = ProcessSupervisor()
        job = _spawn(sup, jobs_dir, "j-dyn-wall", script)

        outcome = sup.watch_job(job, watch=WatchSpec(timeout_seconds=0.6), window_seconds=JOB_WINDOW_SECONDS)

        assert outcome.event == WatchEventKind.TIMEOUT
        assert _read_receipt(jobs_dir / "j-dyn-wall.exit.json").term_reason == FailReason.TIMEOUT
        assert sup.inspect_job(job).term_reason == FailReason.TIMEOUT

    def test_a_job_that_exits_on_its_own_keeps_its_own_receipt(self, tmp_path: Path, jobs_dir: Path) -> None:
        from grove.runtime.jobs import ProcessSupervisor

        script = tmp_path / "exits.py"
        script.write_text("print('all done', flush=True)\n", encoding="utf-8")
        sup = ProcessSupervisor()
        job = _spawn(sup, jobs_dir, "j-plain-exit", script)

        # The idle clock starts when the child is launched, so the budget has to cover the
        # interpreter's start (up to several seconds on Windows with a venv launcher); a budget the
        # script cannot meet would make the job idle by the rules, which is not this case.
        outcome = sup.watch_job(job, watch=WatchSpec(idle_timeout_seconds=30.0), window_seconds=JOB_WINDOW_SECONDS)

        assert outcome.event == WatchEventKind.EXITED
        assert _read_receipt(jobs_dir / "j-plain-exit.exit.json").term_reason != FailReason.IDLE_TIMEOUT


class TestPoliteRequestOnWindows:
    """The polite `taskkill /T` costs a call of its own and only reaches processes that own a window."""

    @pytest.fixture
    def fake_backend(self, monkeypatch: pytest.MonkeyPatch) -> list[list[str]]:
        from grove.runtime import jobs_windows

        calls: list[list[str]] = []

        def fake_run(cmd: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
            calls.append(list(cmd))
            return subprocess.CompletedProcess(cmd, 0, "", "")

        monkeypatch.setattr(
            jobs_windows, "read_process_create_time", lambda pid: 1_700_000_000.0 if pid == 4242 else None
        )
        monkeypatch.setattr(subprocess, "run", fake_run)
        return calls

    def test_a_short_grace_period_goes_straight_to_the_forced_kill(self, fake_backend: list[list[str]]) -> None:
        from grove.runtime import jobs_windows

        jobs_windows.terminate_process_tree(4242, grace_seconds=0.05)

        assert fake_backend == [["taskkill", "/T", "/F", "/PID", "4242"]]

    def test_a_long_grace_period_asks_politely_first(
        self, monkeypatch: pytest.MonkeyPatch, fake_backend: list[list[str]]
    ) -> None:
        from grove.runtime import jobs_windows

        def exits_on_the_polite_request(pid: int) -> float | None:
            # The process is there until the polite request has been made, then it is gone.
            return 1_700_000_000.0 if pid == 4242 and not fake_backend else None

        monkeypatch.setattr(jobs_windows, "read_process_create_time", exits_on_the_polite_request)

        jobs_windows.terminate_process_tree(4242, grace_seconds=3.0)

        assert fake_backend == [["taskkill", "/T", "/PID", "4242"]]

    def test_no_grace_period_is_a_forced_kill_only(self, fake_backend: list[list[str]]) -> None:
        from grove.runtime import jobs_windows

        jobs_windows.terminate_process_tree(4242, grace_seconds=0.0)

        assert fake_backend == [["taskkill", "/T", "/F", "/PID", "4242"]]
