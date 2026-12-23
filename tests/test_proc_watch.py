"""Red-Green-Refactor TDD suite for Grove detached process supervision and byte-cursor watch engine.

Covers:
- Protocol conformance (`ProcessSupervisorProtocol`)
- POSIX `/proc/<pid>/stat` process creation-time identity, PID-reuse rejection, zombie detection, and `ps` fallback
- Windows backend creation-time identity & `taskkill /T /F` contract (zero `os.kill(pid, 0)`)
- Real detached `jobrun` lifecycle (`.hb` heartbeat -> streaming log -> `.exit.json` atomic receipt)
- Real multi-child process tree termination on `abort_regex` in < 300ms with zero orphans
- Real `idle_timeout` hang termination & wall `timeout_seconds` termination
- 4-tier output harvesting priority (`$GROVE_OUTPUT_JSON` > `output_regex` > last stdout JSON dict > `{}`)
- Zero-byte-loss cursor continuation, multi-line chunk exact `k+1` byte offset, partial multi-byte UTF-8
  boundary safety, and simulated watcher crash re-attach
- Detached survivor process outliving its parent launcher process
- `starting` 60s grace window vs `lost` reconciliation
- `wait_for_predicate` long-poll anti-drop contract (`WaitOutcome`)
"""

from __future__ import annotations

import ast
import json
import os
import subprocess
import sys
import textwrap
import threading
import time
from pathlib import Path
from typing import Any

import pytest

from grove.runtime._contracts import (
    JobExitReceipt,
    JobHeartbeat,
    JobRow,
    ProcessSupervisorProtocol,
    WatchSpec,
)
from grove.spec import MAX_WAIT_SECONDS, FailReason, JobStatus, WatchEventKind

# How long a watch waits for a job to reach the state its test asserts on. It is an upper bound and
# only matters when the job does not get there. Every job here is a Python process, and on Windows
# the start of one can take seconds when `sys.executable` is a venv's redirector.
JOB_WINDOW_SECONDS = 30.0


def _interpreter_at_once() -> tuple[str, dict[str, str]]:
    """`sys.executable` for a job, plus the environment it needs, without a venv's redirector.

    For a job whose idle budget counts from the launch: the redirector (`venv\\Scripts\\python.exe`)
    hands over to the real interpreter, and that hand-over is what can take seconds. The real
    interpreter starts at once and, with `__PYVENV_LAUNCHER__` set, still takes the venv as its home.
    """
    base = getattr(sys, "_base_executable", None)
    if os.name != "nt" or not base or os.path.normcase(base) == os.path.normcase(sys.executable):
        return sys.executable, {}
    return base, {"__PYVENV_LAUNCHER__": sys.executable}


@pytest.fixture(autouse=True)
def _hermetic_grove_home(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv("GROVE_HOME", str(tmp_path / "grove_home"))


def _job_paths(base_dir: Path, job_id: str) -> tuple[Path, Path, Path, Path]:
    jobs_dir = base_dir / "jobs"
    jobs_dir.mkdir(parents=True, exist_ok=True)
    return (
        jobs_dir / f"{job_id}.log",
        jobs_dir / f"{job_id}.hb",
        jobs_dir / f"{job_id}.exit.json",
        jobs_dir / f"{job_id}.out.json",
    )


class TestPosixAndWindowsBackends:
    def test_supervisor_implements_protocol(self) -> None:
        from grove.runtime.jobs import ProcessSupervisor

        sup = ProcessSupervisor()
        assert isinstance(sup, ProcessSupervisorProtocol)

    @pytest.mark.skipif(
        os.name == "nt",
        reason=(
            "exercises the POSIX backend (jobs_posix): Windows has neither /proc nor a BSD-format `ps`, "
            "so read_process_create_time() cannot work there"
        ),
    )
    def test_posix_proc_stat_identity_zombie_and_pid_reuse_guard(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
    ) -> None:
        from grove.runtime import jobs_posix

        my_pid = os.getpid()
        ctime = jobs_posix.read_process_create_time(my_pid)
        assert ctime is not None and ctime > 0.0
        assert jobs_posix.is_process_alive(my_pid) is True
        assert jobs_posix.is_process_alive(my_pid, expected_create_time=ctime) is True
        # Simulated PID reuse: same PID, different OS starttime -> MUST return False
        assert jobs_posix.is_process_alive(my_pid, expected_create_time=ctime + 5000.0) is False
        assert jobs_posix.is_process_alive(-1) is False
        assert jobs_posix.read_process_create_time(0) is None

        # Verify parser handles comm names containing spaces and closing parentheses + zombie state
        parsed_running = jobs_posix._parse_proc_stat_content(
            "12345 (sneaky (worker) 2) S 1 12345 12345 0 -1 4194304 "
            "10 0 0 0 5 2 0 0 20 0 1 0 9876543 10000 500 18446744073709551615"
        )
        assert parsed_running == ("S", 9876543.0)

        parsed_zombie = jobs_posix._parse_proc_stat_content(
            "12345 (defunct) Z 1 12345 12345 0 -1 4194304 "
            "10 0 0 0 5 2 0 0 20 0 1 0 9876543 0 0 18446744073709551615"
        )
        assert parsed_zombie == ("Z", 9876543.0)

        # Fallback to `ps` when `/proc` is unavailable (e.g. macOS)
        fake_proc = tmp_path / "no_proc"
        monkeypatch.setattr(jobs_posix, "_PROC_ROOT", fake_proc)
        ps_ctime = jobs_posix.read_process_create_time(my_pid)
        assert ps_ctime is not None and ps_ctime > 0.0
        assert jobs_posix.is_process_alive(my_pid, expected_create_time=ps_ctime) is True
        assert jobs_posix.is_process_alive(my_pid, expected_create_time=ps_ctime + 3600.0) is False

    def test_windows_backend_never_uses_os_kill_and_guards_pid_reuse(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from grove.runtime import jobs_windows

        src_path = Path(jobs_windows.__file__)
        tree = ast.parse(src_path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.Call):
                if isinstance(node.func, ast.Attribute) and node.func.attr == "kill":
                    pytest.fail("jobs_windows.py must NEVER call os.kill(pid, 0) on Windows")
                if isinstance(node.func, ast.Name) and node.func.id == "kill":
                    pytest.fail("jobs_windows.py must NEVER call kill() directly")

        # Verify FILETIME -> Unix seconds conversion & PID-reuse protection on taskkill
        # 1601-01-01 -> 1970-01-01 offset is 11644473600s; 1_700_000_000s Unix -> (11644473600 + 1700000000)*1e7
        ticks_100ns = (11644473600 + 1_700_000_000) * 10_000_000
        low = ticks_100ns & 0xFFFFFFFF
        high = ticks_100ns >> 32
        assert jobs_windows._filetime_to_unix_seconds(low, high) == pytest.approx(1_700_000_000.0)

        called_cmds: list[list[str]] = []

        def fake_read_ctime(pid: int) -> float | None:
            return 1_700_000_000.0 if pid == 4242 else None

        def fake_run(cmd: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
            called_cmds.append(list(cmd))
            return subprocess.CompletedProcess(cmd, 0, "", "")

        monkeypatch.setattr(jobs_windows, "read_process_create_time", fake_read_ctime)
        monkeypatch.setattr(subprocess, "run", fake_run)

        # Mismatched create_time (PID reused!) -> MUST NOT invoke taskkill
        jobs_windows.terminate_process_tree(4242, expected_create_time=1_600_000_000.0, grace_seconds=0.0)
        assert called_cmds == []

        # Matching create_time -> invokes taskkill /T /F /PID 4242
        jobs_windows.terminate_process_tree(4242, expected_create_time=1_700_000_000.0, grace_seconds=0.0)
        assert len(called_cmds) == 1
        assert called_cmds[0] == ["taskkill", "/T", "/F", "/PID", "4242"]

    @pytest.mark.skipif(os.name != "nt", reason="console windows are a Windows concern")
    def test_job_script_gets_no_console_window(self, tmp_path: Path) -> None:
        """The wrapper runs without a console; a script started plainly would get a window of its own."""
        from grove.runtime.jobs import ProcessSupervisor

        script = tmp_path / "console_probe.py"
        script.write_text(
            textwrap.dedent(
                """\
                import ctypes

                kernel32 = ctypes.windll.kernel32
                kernel32.GetConsoleWindow.restype = ctypes.c_void_p
                print(f"CONSOLE_WINDOW hwnd={kernel32.GetConsoleWindow() or 'none'}", flush=True)
                """
            ),
            encoding="utf-8",
        )
        log_path, hb_path, exit_path, out_path = _job_paths(tmp_path, "j-console")
        sup = ProcessSupervisor()
        job = sup.spawn_job(
            job_id="j-console",
            run_id="r-01",
            task_id="t-01",
            argv=[sys.executable, str(script)],
            cwd=tmp_path,
            env={},
            log_path=log_path,
            hb_path=hb_path,
            exit_path=exit_path,
            output_json_path=out_path,
        )

        outcome = sup.watch_job(job, from_offset=0, window_seconds=JOB_WINDOW_SECONDS)

        assert outcome.event == WatchEventKind.EXITED
        assert "CONSOLE_WINDOW hwnd=none" in log_path.read_text(encoding="utf-8")

    def test_every_subprocess_run_outside_the_posix_backend_passes_creationflags(self) -> None:
        """Grove runs in processes without a console; a child started plainly there opens a window on Windows."""
        import grove

        offenders: list[str] = []
        for py_file in sorted((Path(grove.__file__).parent).rglob("*.py")):
            if py_file.name == "jobs_posix.py":
                continue
            for node in ast.walk(ast.parse(py_file.read_text(encoding="utf-8"))):
                is_run = (
                    isinstance(node, ast.Call)
                    and isinstance(node.func, ast.Attribute)
                    and node.func.attr == "run"
                    and isinstance(node.func.value, ast.Name)
                    and node.func.value.id == "subprocess"
                )
                if is_run and not any(keyword.arg == "creationflags" for keyword in node.keywords):
                    offenders.append(f"{py_file.relative_to(Path(grove.__file__).parent)}:{node.lineno}")
        assert offenders == []


class TestDetachedJobrunAndProcessTreeSupervision:
    def test_abort_regex_kills_entire_multi_child_process_tree_under_300ms(self, tmp_path: Path) -> None:
        from grove.runtime import jobs_posix
        from grove.runtime.jobs import ProcessSupervisor

        sup = ProcessSupervisor()
        pids_file = tmp_path / "tree_pids.json"
        abort_seen_ts_file = tmp_path / "abort_emitted_ts.txt"
        script = tmp_path / "spawn_tree.py"
        script.write_text(
            textwrap.dedent(
                f"""\
                import json, os, signal, subprocess, sys, time

                # Ignore SIGTERM in parent and children to prove SIGKILL -pgid cleans stubborn trees <300ms
                signal.signal(signal.SIGTERM, signal.SIG_IGN)

                child_code = (
                    "import signal, time; "
                    "signal.signal(signal.SIGTERM, signal.SIG_IGN); "
                    "time.sleep(60)"
                )
                c1 = subprocess.Popen([sys.executable, "-c", child_code])
                c2 = subprocess.Popen([sys.executable, "-c", child_code])

                with open({str(pids_file)!r}, "w", encoding="utf-8") as f:
                    json.dump({{"leader": os.getpid(), "children": [c1.pid, c2.pid]}}, f)

                print("worker_boot_ok", flush=True)
                time.sleep(0.05)
                with open({str(abort_seen_ts_file)!r}, "w", encoding="utf-8") as f:
                    f.write(str(time.monotonic()))
                print("CRITICAL_ABORT_SIGNAL: divergent gradient NaN", flush=True)
                time.sleep(60)
                """
            ),
            encoding="utf-8",
        )

        log_path, hb_path, exit_path, out_path = _job_paths(tmp_path, "j-abort")
        watch = WatchSpec(abort_regex=(r"CRITICAL_ABORT_SIGNAL",))
        job = sup.spawn_job(
            job_id="j-abort",
            run_id="r-01",
            task_id="t-01",
            argv=[sys.executable, str(script)],
            cwd=tmp_path,
            env={},
            log_path=log_path,
            hb_path=hb_path,
            exit_path=exit_path,
            output_json_path=out_path,
            watch=watch,
        )
        assert job.status in (JobStatus.STARTING, JobStatus.RUNNING)

        outcome = sup.watch_job(job, from_offset=0, watch=watch, window_seconds=JOB_WINDOW_SECONDS)
        finished_mono = time.monotonic()

        emitted_mono = float(abort_seen_ts_file.read_text(encoding="utf-8").strip())
        kill_latency = finished_mono - emitted_mono
        # kill_latency runs from the script writing its timestamp (just before printing the
        # abort line) to watch_job returning, i.e. abort detection + whole-tree termination.
        # On Windows the tree is killed with `taskkill /T /F`, and one call costs 0.3-0.6 s:
        # measured 0.77-0.97 s from the start of the watch, 0.2 s of which is the script's own
        # run-up. The 300 ms budget is kept where it can be met; Windows gets 2.0 s (a recorded
        # deviation, spec section 9 item 6).
        if os.name == "nt":
            assert kill_latency < 2.0, f"Expected abort tree kill < 2000ms on Windows, got {kill_latency * 1000:.1f}ms"
        else:
            assert kill_latency < 0.30, f"Expected abort tree kill < 300ms, got {kill_latency * 1000:.1f}ms"

        assert outcome.event == WatchEventKind.FAIL_MATCHED
        assert outcome.terminal is True
        assert outcome.must_continue is False
        assert outcome.matched_line == "CRITICAL_ABORT_SIGNAL: divergent gradient NaN"

        # Wait briefly if needed for .exit.json atomic write (should already exist)
        deadline = time.monotonic() + 0.2
        while not exit_path.is_file() and time.monotonic() < deadline:
            time.sleep(0.005)
        assert exit_path.is_file()

        receipt = JobExitReceipt.from_dict(json.loads(exit_path.read_text(encoding="utf-8")))
        assert receipt.term_reason == FailReason.MATCHED_ABORT
        assert receipt.matched_line == "CRITICAL_ABORT_SIGNAL: divergent gradient NaN"
        assert receipt.exit_code != 0

        inspected = sup.inspect_job(job)
        assert inspected.status == JobStatus.FAILED
        assert inspected.term_reason == FailReason.MATCHED_ABORT
        assert inspected.matched_line == "CRITICAL_ABORT_SIGNAL: divergent gradient NaN"

        tree_info = json.loads(pids_file.read_text(encoding="utf-8"))
        assert jobs_posix.is_process_alive(tree_info["leader"]) is False
        for gpid in tree_info["children"]:
            assert jobs_posix.is_process_alive(gpid) is False, f"Orphan grandchild PID {gpid} survived!"

    def test_idle_timeout_kills_silent_hanging_process_tree(self, tmp_path: Path) -> None:
        from grove.runtime import jobs_posix
        from grove.runtime.jobs import ProcessSupervisor

        sup = ProcessSupervisor()
        grandchild_file = tmp_path / "hang_child.txt"
        script = tmp_path / "hang.py"
        script.write_text(
            textwrap.dedent(
                f"""\
                import subprocess, sys, time
                c = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
                with open({str(grandchild_file)!r}, "w", encoding="utf-8") as f:
                    f.write(str(c.pid))
                print("starting work then hanging silently...", flush=True)
                time.sleep(60)
                """
            ),
            encoding="utf-8",
        )

        log_path, hb_path, exit_path, out_path = _job_paths(tmp_path, "j-idle")
        watch = WatchSpec(idle_timeout_seconds=0.25)
        # The idle budget counts from the launch and has to last until the script has spawned its
        # grandchild and said so, so the job gets the interpreter that starts at once.
        python, python_env = _interpreter_at_once()
        job = sup.spawn_job(
            job_id="j-idle",
            run_id="r-01",
            task_id="t-02",
            argv=[python, str(script)],
            cwd=tmp_path,
            env=python_env,
            log_path=log_path,
            hb_path=hb_path,
            exit_path=exit_path,
            output_json_path=out_path,
            watch=watch,
        )

        # Time the kill from the script's own last word, which is also when it went silent.
        def grandchild_pid() -> int | None:
            try:
                text = grandchild_file.read_text(encoding="utf-8").strip()
            except OSError:
                return None
            return int(text) if text else None

        deadline = time.monotonic() + JOB_WINDOW_SECONDS
        while grandchild_pid() is None and time.monotonic() < deadline:
            time.sleep(0.005)
        assert grandchild_pid() is not None, "the script never spawned its grandchild"

        t0 = time.monotonic()
        outcome = sup.watch_job(job, from_offset=0, watch=watch, window_seconds=JOB_WINDOW_SECONDS)
        elapsed = time.monotonic() - t0

        assert elapsed < 2.0
        assert outcome.event == WatchEventKind.IDLE_TIMEOUT
        assert outcome.terminal is True

        inspected = sup.inspect_job(job)
        assert inspected.status == JobStatus.FAILED
        assert inspected.term_reason == FailReason.IDLE_TIMEOUT

        assert jobs_posix.is_process_alive(grandchild_pid()) is False

    def test_wall_timeout_kills_noisy_process(self, tmp_path: Path) -> None:
        from grove.runtime.jobs import ProcessSupervisor

        sup = ProcessSupervisor()
        script = tmp_path / "noisy.py"
        script.write_text(
            textwrap.dedent(
                """\
                import time
                for i in range(1000):
                    print(f"tick {i}", flush=True)
                    time.sleep(0.04)
                """
            ),
            encoding="utf-8",
        )

        log_path, hb_path, exit_path, out_path = _job_paths(tmp_path, "j-wall")
        job = sup.spawn_job(
            job_id="j-wall",
            run_id="r-01",
            task_id="t-03",
            argv=[sys.executable, str(script)],
            cwd=tmp_path,
            env={},
            log_path=log_path,
            hb_path=hb_path,
            exit_path=exit_path,
            output_json_path=out_path,
            watch=WatchSpec(idle_timeout_seconds=5.0),
            timeout_seconds=0.25,
        )

        outcome = sup.watch_job(job, from_offset=0, window_seconds=JOB_WINDOW_SECONDS)
        assert outcome.event == WatchEventKind.TIMEOUT
        assert outcome.terminal is True

        inspected = sup.inspect_job(job)
        assert inspected.status == JobStatus.FAILED
        assert inspected.term_reason == FailReason.TIMEOUT

    def test_output_harvesting_four_tier_priority(self, tmp_path: Path) -> None:
        from grove.runtime.jobs import ProcessSupervisor

        sup = ProcessSupervisor()

        # Tier 1: $GROVE_OUTPUT_JSON beats output_regex and stdout JSON
        s1 = tmp_path / "tier1.py"
        s1.write_text(
            textwrap.dedent(
                """\
                import json, os
                print('{"source": "stdout", "score": 0.1}', flush=True)
                print('METRIC step=4 score=0.55 label=regex_val', flush=True)
                with open(os.environ["GROVE_OUTPUT_JSON"], "w", encoding="utf-8") as f:
                    json.dump({"source": "file", "score": 0.99, "count": 7}, f)
                """
            ),
            encoding="utf-8",
        )
        log1, hb1, exit1, out1 = _job_paths(tmp_path, "j-tier1")
        watch_re = WatchSpec(
            output_regex=(r"METRIC step=(?P<step>\d+) score=(?P<score>[0-9.]+) label=(?P<label>\w+)",)
        )
        j1 = sup.spawn_job(
            job_id="j-tier1",
            run_id="r-01",
            task_id="t-1",
            argv=[sys.executable, str(s1)],
            cwd=tmp_path,
            env={},
            log_path=log1,
            hb_path=hb1,
            exit_path=exit1,
            output_json_path=out1,
            watch=watch_re,
        )
        o1 = sup.watch_job(j1, window_seconds=JOB_WINDOW_SECONDS)
        assert o1.event == WatchEventKind.EXITED and o1.exit_code == 0
        res1 = sup.inspect_job(j1)
        assert res1.status == JobStatus.EXITED
        assert json.loads(res1.output_json) == {"source": "file", "score": 0.99, "count": 7}

        # Tier 2: output_regex (tracking LATEST match + int/float coercion) beats stdout JSON when file absent/corrupt
        s2 = tmp_path / "tier2.py"
        s2.write_text(
            textwrap.dedent(
                """\
                import os
                # Write malformed JSON to GROVE_OUTPUT_JSON to verify graceful fallback to Tier 2
                with open(os.environ["GROVE_OUTPUT_JSON"], "w", encoding="utf-8") as f:
                    f.write("{broken json")
                print('{"source": "stdout", "score": 0.1}', flush=True)
                print('METRIC step=1 score=0.25 label=warmup', flush=True)
                print('METRIC step=12 score=0.875 label=final', flush=True)
                """
            ),
            encoding="utf-8",
        )
        log2, hb2, exit2, out2 = _job_paths(tmp_path, "j-tier2")
        j2 = sup.spawn_job(
            job_id="j-tier2",
            run_id="r-01",
            task_id="t-2",
            argv=[sys.executable, str(s2)],
            cwd=tmp_path,
            env={},
            log_path=log2,
            hb_path=hb2,
            exit_path=exit2,
            output_json_path=out2,
            watch=watch_re,
        )
        sup.watch_job(j2, window_seconds=JOB_WINDOW_SECONDS)
        res2 = sup.inspect_job(j2)
        parsed2 = json.loads(res2.output_json)
        assert parsed2 == {"step": 12, "score": 0.875, "label": "final"}
        assert isinstance(parsed2["step"], int)
        assert isinstance(parsed2["score"], float)

        # Tier 3: Last valid JSON object line in stdout (ignoring trailing JSON arrays or plain lines)
        s3 = tmp_path / "tier3.py"
        s3.write_text(
            textwrap.dedent(
                """\
                print('{"attempt": 1, "score": 0.3}', flush=True)
                print('some diagnostic text', flush=True)
                print('{"attempt": 2, "score": 0.72}', flush=True)
                print('[1, 2, 3]', flush=True)
                print('done!', flush=True)
                """
            ),
            encoding="utf-8",
        )
        log3, hb3, exit3, out3 = _job_paths(tmp_path, "j-tier3")
        j3 = sup.spawn_job(
            job_id="j-tier3",
            run_id="r-01",
            task_id="t-3",
            argv=[sys.executable, str(s3)],
            cwd=tmp_path,
            env={},
            log_path=log3,
            hb_path=hb3,
            exit_path=exit3,
            output_json_path=out3,
        )
        sup.watch_job(j3, window_seconds=JOB_WINDOW_SECONDS)
        res3 = sup.inspect_job(j3)
        assert json.loads(res3.output_json) == {"attempt": 2, "score": 0.72}

        # Tier 4: Plain text only -> {}
        s4 = tmp_path / "tier4.py"
        s4.write_text('print("hello plain world", flush=True)\n', encoding="utf-8")
        log4, hb4, exit4, out4 = _job_paths(tmp_path, "j-tier4")
        j4 = sup.spawn_job(
            job_id="j-tier4",
            run_id="r-01",
            task_id="t-4",
            argv=[sys.executable, str(s4)],
            cwd=tmp_path,
            env={},
            log_path=log4,
            hb_path=hb4,
            exit_path=exit4,
            output_json_path=out4,
        )
        sup.watch_job(j4, window_seconds=JOB_WINDOW_SECONDS)
        res4 = sup.inspect_job(j4)
        assert json.loads(res4.output_json) == {}

    def test_survivor_process_outlives_parent_exit(self, tmp_path: Path) -> None:
        from grove.runtime import jobs_posix
        from grove.runtime.jobs import ProcessSupervisor

        job_meta_file = tmp_path / "spawned_job.json"
        child_script = tmp_path / "long_survivor.py"
        child_script.write_text(
            textwrap.dedent(
                """\
                import json, os, time
                print("survivor_started", flush=True)
                time.sleep(0.4)
                with open(os.environ["GROVE_OUTPUT_JSON"], "w", encoding="utf-8") as f:
                    json.dump({"survived_parent_death": True, "val": 42}, f)
                print("survivor_completed", flush=True)
                """
            ),
            encoding="utf-8",
        )

        launcher_script = tmp_path / "ephemeral_parent.py"
        launcher_script.write_text(
            textwrap.dedent(
                f"""\
                import json, os, sys
                from pathlib import Path
                from grove.runtime.jobs import ProcessSupervisor

                base = Path({str(tmp_path)!r})
                sup = ProcessSupervisor()
                job = sup.spawn_job(
                    job_id="j-survivor",
                    run_id="r-surv",
                    task_id="t-surv",
                    argv=[sys.executable, str(base / "long_survivor.py")],
                    cwd=base,
                    env={{}},
                    log_path=base / "jobs" / "j-survivor.log",
                    hb_path=base / "jobs" / "j-survivor.hb",
                    exit_path=base / "jobs" / "j-survivor.exit.json",
                    output_json_path=base / "jobs" / "j-survivor.out.json",
                )
                with open({str(job_meta_file)!r}, "w", encoding="utf-8") as f:
                    json.dump({{
                        "parent_pid": os.getpid(),
                        "job_id": job.job_id,
                        "run_id": job.run_id,
                        "task_id": job.task_id,
                        "status": str(job.status),
                        "argv_json": job.argv_json,
                        "cwd": job.cwd,
                        "pid": job.pid,
                        "pgid": job.pgid,
                        "proc_create_time": job.proc_create_time,
                        "log_path": job.log_path,
                        "hb_path": job.hb_path,
                        "exit_path": job.exit_path,
                        "output_json_path": job.output_json_path,
                        "started_at": job.started_at,
                    }}, f)
                # Exit parent immediately while child is still sleeping!
                """
            ),
            encoding="utf-8",
        )

        proc = subprocess.run(
            [sys.executable, str(launcher_script)],
            capture_output=True,
            text=True,
            check=True,
            timeout=30.0,
        )
        assert proc.returncode == 0
        meta = json.loads(job_meta_file.read_text(encoding="utf-8"))
        # Ephemeral parent is already dead!
        assert jobs_posix.is_process_alive(meta["parent_pid"]) is False
        # Exit receipt should NOT exist yet right after parent exits (child sleeps 0.4s)
        exit_path = Path(meta["exit_path"])

        reattached_job = JobRow(
            job_id=meta["job_id"],
            run_id=meta["run_id"],
            task_id=meta["task_id"],
            status=JobStatus(meta["status"]),
            argv_json=meta["argv_json"],
            cwd=meta["cwd"],
            pid=meta["pid"],
            pgid=meta["pgid"],
            proc_create_time=meta["proc_create_time"],
            log_path=meta["log_path"],
            hb_path=meta["hb_path"],
            exit_path=meta["exit_path"],
            output_json_path=meta["output_json_path"],
            started_at=meta["started_at"],
        )

        sup = ProcessSupervisor()
        outcome = sup.watch_job(reattached_job, from_offset=0, window_seconds=JOB_WINDOW_SECONDS)
        assert outcome.event == WatchEventKind.EXITED
        assert outcome.exit_code == 0
        assert exit_path.is_file()

        final_job = sup.inspect_job(reattached_job)
        assert final_job.status == JobStatus.EXITED
        assert json.loads(final_job.output_json) == {"survived_parent_death": True, "val": 42}
        assert "survivor_started" in Path(meta["log_path"]).read_text(encoding="utf-8")
        assert "survivor_completed" in Path(meta["log_path"]).read_text(encoding="utf-8")


class TestByteCursorWatchContinuationAndCrashReattach:
    def test_exact_k_plus_1_byte_cursor_and_crash_reattach_zero_line_loss(self, tmp_path: Path) -> None:
        from grove.runtime.jobs import ProcessSupervisor

        sup = ProcessSupervisor()
        script = tmp_path / "staged.py"
        script.write_text(
            textwrap.dedent(
                """\
                import sys, time
                # On Windows a redirected stdout would translate \\n to \\r\\n; force LF so the
                # byte-cursor expectations below stay exact on every platform.
                sys.stdout.reconfigure(newline="\\n")
                # Emit multiple lines in a single stdout flush so buffer contains >1 lines at once!
                print("line_0_boot\\nCHECKPOINT_ALPHA\\nline_2_after_alpha\\nCHECKPOINT_BETA\\nline_4_tail", flush=True)
                time.sleep(0.25)
                print("line_5_final", flush=True)
                """
            ),
            encoding="utf-8",
        )

        log_path, hb_path, exit_path, out_path = _job_paths(tmp_path, "j-cursor")
        job = sup.spawn_job(
            job_id="j-cursor",
            run_id="r-01",
            task_id="t-cur",
            argv=[sys.executable, str(script)],
            cwd=tmp_path,
            env={},
            log_path=log_path,
            hb_path=hb_path,
            exit_path=exit_path,
            output_json_path=out_path,
        )

        # Window 1: match CHECKPOINT_ALPHA inside a multi-line burst
        w1 = sup.watch_job(
            job,
            from_offset=0,
            watch=WatchSpec(until_regex=(r"CHECKPOINT_ALPHA",)),
            window_seconds=JOB_WINDOW_SECONDS,
        )
        assert w1.event == WatchEventKind.UNTIL_MATCHED
        assert w1.terminal is False
        assert w1.must_continue is True
        assert w1.instruction is not None and str(w1.next_offset) in w1.instruction
        assert w1.matched_line == "CHECKPOINT_ALPHA"
        expected_offset_1 = len(b"line_0_boot\nCHECKPOINT_ALPHA\n")
        assert w1.next_offset == expected_offset_1

        # Simulate subagent crash & brand-new supervisor instance re-attaching from persisted SQLite last_offset!
        sup_reattached = ProcessSupervisor()
        w2 = sup_reattached.watch_job(
            job,
            from_offset=w1.next_offset,
            watch=WatchSpec(until_regex=(r"CHECKPOINT_BETA",)),
            window_seconds=JOB_WINDOW_SECONDS,
        )
        assert w2.event == WatchEventKind.UNTIL_MATCHED
        assert w2.terminal is False
        assert w2.matched_line == "CHECKPOINT_BETA"
        # line_2_after_alpha MUST NOT have been skipped!
        assert "line_2_after_alpha\n" in w2.log_tail
        expected_offset_2 = expected_offset_1 + len(b"line_2_after_alpha\nCHECKPOINT_BETA\n")
        assert w2.next_offset == expected_offset_2

        # Window 3: continue from w2.next_offset until process exits
        w3 = sup_reattached.watch_job(
            job,
            from_offset=w2.next_offset,
            window_seconds=JOB_WINDOW_SECONDS,
        )
        assert w3.event == WatchEventKind.EXITED
        assert w3.terminal is True
        assert w3.must_continue is False
        assert w3.log_tail == "line_4_tail\nline_5_final\n"

        # Verify 100% byte-for-byte reconstruction with 0 lost or duplicated bytes
        combined = w1.log_tail + w2.log_tail + w3.log_tail
        full_disk_log = log_path.read_text(encoding="utf-8")
        assert combined == full_disk_log
        assert w3.next_offset == len(full_disk_log.encode("utf-8"))

    def test_partial_multibyte_utf8_never_torn_across_window_timeout(self, tmp_path: Path) -> None:
        from grove.runtime.jobs import ProcessSupervisor

        sup = ProcessSupervisor()
        script = tmp_path / "partial_utf8.py"
        script.write_text(
            textwrap.dedent(
                """\
                import os, sys, time
                full_line = "阶段一：完成\\n阶段二：流式多字节安全验证\\n".encode("utf-8")
                # Split right in the middle of a 3-byte Chinese UTF-8 character on line 2!
                first_nl = full_line.index(b"\\n") + 1
                split_point = first_nl + 4  # 1 char (3 bytes) + 1st byte of 2nd 3-byte char!
                os.write(sys.stdout.fileno(), full_line[:split_point])
                # The second half waits for the test, not for a timer: the first watch window
                # has to expire while the partial bytes are the end of the log.
                go = os.path.join(os.path.dirname(os.path.abspath(__file__)), "second_half.go")
                deadline = time.monotonic() + 30
                while not os.path.exists(go) and time.monotonic() < deadline:
                    time.sleep(0.02)
                os.write(sys.stdout.fileno(), full_line[split_point:])
                """
            ),
            encoding="utf-8",
        )

        log_path, hb_path, exit_path, out_path = _job_paths(tmp_path, "j-utf8")
        job = sup.spawn_job(
            job_id="j-utf8",
            run_id="r-01",
            task_id="t-utf8",
            argv=[sys.executable, str(script)],
            cwd=tmp_path,
            env={},
            log_path=log_path,
            hb_path=hb_path,
            exit_path=exit_path,
            output_json_path=out_path,
        )

        # Window 1 has to find the partial bytes at the end of the log, so wait until they are on
        # disk: a job's script can take seconds to start, which is not the watcher's doing. The
        # second half cannot arrive early, because it waits for the file below.
        split_point = len("阶段一：完成\n".encode()) + 4
        deadline = time.monotonic() + JOB_WINDOW_SECONDS
        while time.monotonic() < deadline:
            if log_path.is_file() and log_path.stat().st_size >= split_point:
                break
            time.sleep(0.01)
        assert log_path.is_file() and log_path.stat().st_size == split_point, "the partial bytes never reached the log"

        w1 = sup.watch_job(job, from_offset=0, window_seconds=0.10)
        assert w1.event == WatchEventKind.WINDOW_TIMEOUT
        assert w1.terminal is False
        assert w1.must_continue is True
        # next_offset MUST stop cleanly at the end of complete line 1, NOT inside the partial UTF-8 bytes!
        assert w1.log_tail == "阶段一：完成\n"
        assert w1.next_offset == len("阶段一：完成\n".encode())

        (tmp_path / "second_half.go").write_text("", encoding="utf-8")
        w2 = sup.watch_job(job, from_offset=w1.next_offset, window_seconds=JOB_WINDOW_SECONDS)
        assert w2.event == WatchEventKind.EXITED
        assert w2.terminal is True
        assert "\ufffd" not in w2.log_tail
        assert w2.log_tail == "阶段二：流式多字节安全验证\n"

    def test_terminate_job_starting_grace_and_lost_reconciliation(self, tmp_path: Path) -> None:
        from grove.runtime import jobs_posix
        from grove.runtime.jobs import ProcessSupervisor

        sup = ProcessSupervisor()

        # 1. External terminate_job escalates SIGTERM -> SIGKILL cleanly
        stubborn = tmp_path / "stubborn.py"
        stubborn.write_text(
            "import signal, time\nsignal.signal(signal.SIGTERM, signal.SIG_IGN)\n"
            "print('up', flush=True)\ntime.sleep(60)\n",
            encoding="utf-8",
        )
        log_k, hb_k, exit_k, out_k = _job_paths(tmp_path, "j-kill")
        jk = sup.spawn_job(
            job_id="j-kill",
            run_id="r-01",
            task_id="t-kill",
            argv=[sys.executable, str(stubborn)],
            cwd=tmp_path,
            env={},
            log_path=log_k,
            hb_path=hb_k,
            exit_path=exit_k,
            output_json_path=out_k,
        )
        sup.terminate_job(jk, grace_seconds=0.12)
        inspected_k = sup.inspect_job(jk)
        assert inspected_k.status in (JobStatus.KILLED, JobStatus.LOST)
        if jk.pid is not None:
            assert jobs_posix.is_process_alive(jk.pid, jk.proc_create_time) is False

        # 2. `starting` within 60s grace vs >60s -> `lost`
        now = time.time()
        fresh_starting = JobRow(
            job_id="j-fresh",
            run_id="r-01",
            task_id="t-s1",
            status=JobStatus.STARTING,
            argv_json='["python", "x.py"]',
            cwd=str(tmp_path),
            hb_path=str(tmp_path / "missing_fresh.hb"),
            exit_path=str(tmp_path / "missing_fresh.exit.json"),
            started_at=now - 10.0,
        )
        assert sup.inspect_job(fresh_starting).status == JobStatus.STARTING

        stale_starting = JobRow(
            job_id="j-stale",
            run_id="r-01",
            task_id="t-s2",
            status=JobStatus.STARTING,
            argv_json='["python", "x.py"]',
            cwd=str(tmp_path),
            hb_path=str(tmp_path / "missing_stale.hb"),
            exit_path=str(tmp_path / "missing_stale.exit.json"),
            started_at=now - 65.0,
        )
        inspected_stale = sup.inspect_job(stale_starting)
        assert inspected_stale.status == JobStatus.LOST
        assert inspected_stale.term_reason == FailReason.LOST

        # 3. Job with `.hb` pointing to a dead/mismatched PID and no `.exit.json` -> `LOST`
        dead_hb = tmp_path / "dead.hb"
        dead_hb.write_text(
            json.dumps(
                JobHeartbeat(
                    job_id="j-dead",
                    pid=os.getpid(),
                    # pgid is only carried in this fake heartbeat; os.getpgrp() is POSIX-only
                    pgid=os.getpid() if os.name == "nt" else os.getpgrp(),
                    create_time=1.0,  # Mismatched create_time -> dead/reused PID!
                    updated_at=now - 5.0,
                ).to_dict()
            ),
            encoding="utf-8",
        )
        crashed_job = JobRow(
            job_id="j-dead",
            run_id="r-01",
            task_id="t-dead",
            status=JobStatus.RUNNING,
            argv_json='["python", "x.py"]',
            cwd=str(tmp_path),
            hb_path=str(dead_hb),
            exit_path=str(tmp_path / "no_exit.json"),
            started_at=now - 20.0,
        )
        # A job is declared lost only after a confirm window (tests/test_job_liveness.py); here the
        # decision itself is under test, so the window is nil
        inspected_crashed = ProcessSupervisor(lost_confirm_seconds=0.0).inspect_job(crashed_job)
        assert inspected_crashed.status == JobStatus.LOST
        assert inspected_crashed.term_reason == FailReason.LOST
        # With the window the same job is still running on the first look
        assert sup.inspect_job(crashed_job).status == JobStatus.RUNNING

    def test_wait_for_predicate_long_poll_and_window_cap(self) -> None:
        from grove.runtime.watch import MAX_WINDOW_SECONDS, wait_for_predicate

        assert MAX_WINDOW_SECONDS == float(MAX_WAIT_SECONDS) == 1200.0

        flag = {"ready": False}

        def trigger() -> None:
            time.sleep(0.08)
            flag["ready"] = True

        t = threading.Thread(target=trigger, daemon=True)
        t.start()

        t0 = time.monotonic()
        res_ok = wait_for_predicate(lambda: flag["ready"], window_seconds=JOB_WINDOW_SECONDS)
        elapsed = time.monotonic() - t0
        assert res_ok.changed is True
        assert res_ok.terminal is True
        assert res_ok.must_continue is False
        assert elapsed < 1.0

        res_timeout = wait_for_predicate(lambda: False, window_seconds=0.09)
        assert res_timeout.changed is False
        assert res_timeout.terminal is False
        assert res_timeout.must_continue is True
        payload = res_timeout.to_payload()
        assert list(payload.keys())[-2:] == ["must_continue", "instruction"]

    def test_direct_cli_jobrun_and_missing_executable_exit_127(self, tmp_path: Path) -> None:
        from grove.runtime.jobs import ProcessSupervisor

        # 1. Direct `python -m grove.runtime.jobrun --job-id ... -- ...` CLI invocation
        log_cli, hb_cli, exit_cli, out_cli = _job_paths(tmp_path, "j-cli")
        completed = subprocess.run(
            [
                sys.executable,
                "-m",
                "grove.runtime.jobrun",
                "--job-id",
                "j-cli",
                "--cwd",
                str(tmp_path),
                "--log-path",
                str(log_cli),
                "--hb-path",
                str(hb_cli),
                "--exit-path",
                str(exit_cli),
                "--output-json-path",
                str(out_cli),
                "--",
                sys.executable,
                "-c",
                'print(\'{"cli_direct": true, "v": 9}\')',
            ],
            capture_output=True,
            text=True,
            check=True,
            timeout=30.0,
        )
        assert completed.returncode == 0
        assert hb_cli.is_file()
        assert exit_cli.is_file()
        receipt = JobExitReceipt.from_dict(json.loads(exit_cli.read_text(encoding="utf-8")))
        assert receipt.exit_code == 0
        assert receipt.term_reason is None
        assert dict(receipt.output_json) == {"cli_direct": True, "v": 9}

        # 2. Missing executable writes authoritative `.exit.json` with exit_code=127 (not stuck as LOST)
        sup = ProcessSupervisor()
        log_m, hb_m, exit_m, out_m = _job_paths(tmp_path, "j-noexec")
        jm = sup.spawn_job(
            job_id="j-noexec",
            run_id="r-01",
            task_id="t-noexec",
            argv=["/nonexistent_binary_for_grove_test_12345"],
            cwd=tmp_path,
            env={},
            log_path=log_m,
            hb_path=hb_m,
            exit_path=exit_m,
            output_json_path=out_m,
        )
        om = sup.watch_job(jm, window_seconds=JOB_WINDOW_SECONDS)
        assert om.event == WatchEventKind.EXITED
        assert om.exit_code == 127
        inspected_m = sup.inspect_job(jm)
        assert inspected_m.status == JobStatus.FAILED
        assert inspected_m.exit_code == 127
        assert inspected_m.term_reason == FailReason.EXIT

    def test_dynamic_watch_fail_regex_idle_timeout_and_utf8_tail_slicing(self, tmp_path: Path) -> None:
        from grove.runtime import jobs_posix
        from grove.runtime.jobs import ProcessSupervisor
        from grove.runtime.watch import watch_job

        sup = ProcessSupervisor()

        # 1. Job spawned WITHOUT watch; dynamic `abort_regex` passed at watch_job time kills tree
        dyn_script = tmp_path / "dyn_fail.py"
        dyn_script.write_text(
            "import time\nprint('ok 1', flush=True)\nprint('DYNAMIC_BAD_STATE', flush=True)\ntime.sleep(60)\n",
            encoding="utf-8",
        )
        log_d, hb_d, exit_d, out_d = _job_paths(tmp_path, "j-dyn-fail")
        jd = sup.spawn_job(
            job_id="j-dyn-fail",
            run_id="r-01",
            task_id="t-dyn1",
            argv=[sys.executable, str(dyn_script)],
            cwd=tmp_path,
            env={},
            log_path=log_d,
            hb_path=hb_d,
            exit_path=exit_d,
            output_json_path=out_d,
        )
        od = sup.watch_job(jd, watch=WatchSpec(abort_regex=(r"DYNAMIC_BAD_STATE",)), window_seconds=JOB_WINDOW_SECONDS)
        assert od.event == WatchEventKind.FAIL_MATCHED
        assert od.terminal is True
        assert od.matched_line == "DYNAMIC_BAD_STATE"
        inspected_d = sup.inspect_job(jd)
        assert inspected_d.status == JobStatus.FAILED
        assert inspected_d.term_reason == FailReason.MATCHED_ABORT
        assert inspected_d.matched_line == "DYNAMIC_BAD_STATE"
        if jd.pid is not None:
            assert jobs_posix.is_process_alive(jd.pid, jd.proc_create_time) is False

        # 2. Job spawned WITHOUT watch; dynamic `idle_timeout_seconds` passed at watch_job time kills hang
        hang_script = tmp_path / "dyn_hang.py"
        hang_script.write_text("import time\nprint('boot', flush=True)\ntime.sleep(60)\n", encoding="utf-8")
        log_h, hb_h, exit_h, out_h = _job_paths(tmp_path, "j-dyn-idle")
        jh = sup.spawn_job(
            job_id="j-dyn-idle",
            run_id="r-01",
            task_id="t-dyn2",
            argv=[sys.executable, str(hang_script)],
            cwd=tmp_path,
            env={},
            log_path=log_h,
            hb_path=hb_h,
            exit_path=exit_h,
            output_json_path=out_h,
        )
        oh = sup.watch_job(jh, watch=WatchSpec(idle_timeout_seconds=0.20), window_seconds=JOB_WINDOW_SECONDS)
        assert oh.event == WatchEventKind.IDLE_TIMEOUT
        assert oh.terminal is True
        inspected_h = sup.inspect_job(jh)
        assert inspected_h.status == JobStatus.FAILED
        assert inspected_h.term_reason == FailReason.IDLE_TIMEOUT

        # 3. Unterminated trailing line at EOF + multi-byte UTF-8 tail truncation alignment
        utf8_eof = tmp_path / "utf8_eof.py"
        utf8_eof.write_text(
            'import os, sys\nos.write(sys.stdout.fileno(), ("前缀文字" * 20 + "末尾无换行").encode("utf-8"))\n',
            encoding="utf-8",
        )
        log_u, hb_u, exit_u, out_u = _job_paths(tmp_path, "j-utf8-tail")
        ju = sup.spawn_job(
            job_id="j-utf8-tail",
            run_id="r-01",
            task_id="t-dyn3",
            argv=[sys.executable, str(utf8_eof)],
            cwd=tmp_path,
            env={},
            log_path=log_u,
            hb_path=hb_u,
            exit_path=exit_u,
            output_json_path=out_u,
        )
        ou = watch_job(ju, from_offset=0, window_seconds=JOB_WINDOW_SECONDS, supervisor=sup, max_tail_bytes=23)
        assert ou.event == WatchEventKind.EXITED
        assert "\ufffd" not in ou.log_tail
        assert ou.log_tail.endswith("末尾无换行")

    def test_multi_window_watch_merges_job_watch_spec_and_drains_lost_killed_bytes(
        self, tmp_path: Path
    ) -> None:
        from grove.runtime.jobs import ProcessSupervisor
        from grove.runtime.watch import _resolve_effective_watch, watch_job

        # The lost case fakes a wrapper that is already gone, and this test's watch window is two seconds;
        # a job is declared lost only after a confirm window (tests/test_job_liveness.py)
        sup = ProcessSupervisor(lost_confirm_seconds=0.0)

        # 1. `_resolve_effective_watch` & multi-window continuation preserve job-level abort_regex/timeouts
        job_with_spec = JobRow(
            job_id="j-merge",
            run_id="r-01",
            task_id="t-merge",
            status=JobStatus.RUNNING,
            argv_json='["python", "x.py"]',
            cwd=str(tmp_path),
            watch_json=json.dumps(
                WatchSpec(
                    abort_regex=(r"JOB_ABORT_ERR",),
                    idle_timeout_seconds=120.0,
                    timeout_seconds=600.0,
                ).to_dict()
            ),
        )
        merged = _resolve_effective_watch(
            job_with_spec,
            WatchSpec(until_regex=(r"STEP_10",), abort_regex=(r"CALL_ABORT_ERR",)),
        )
        assert merged.abort_regex == (r"JOB_ABORT_ERR", r"CALL_ABORT_ERR")
        assert merged.until_regex == (r"STEP_10",)
        assert merged.idle_timeout_seconds == pytest.approx(120.0)
        assert merged.timeout_seconds == pytest.approx(600.0)

        # Verify line-level cursor stops at exact k+1 of JOB_ABORT_ERR even when per-call watch only passes until_regex!
        script_mw = tmp_path / "mw_abort.py"
        script_mw.write_text(
            # Force LF on Windows (redirected stdout would emit \r\n) so the byte offsets
            # below stay exact on every platform.
            "import sys, time\n"
            "sys.stdout.reconfigure(newline='\\n')\n"
            "print('STEP_1\\nJOB_ABORT_ERR: boom\\nAFTER_ABORT_LINE', flush=True)\ntime.sleep(60)\n",
            encoding="utf-8",
        )
        log_mw, hb_mw, exit_mw, out_mw = _job_paths(tmp_path, "j-mw")
        jmw = sup.spawn_job(
            job_id="j-mw",
            run_id="r-01",
            task_id="t-mw",
            argv=[sys.executable, str(script_mw)],
            cwd=tmp_path,
            env={},
            log_path=log_mw,
            hb_path=hb_mw,
            exit_path=exit_mw,
            output_json_path=out_mw,
            watch=WatchSpec(abort_regex=(r"JOB_ABORT_ERR",)),
        )
        w1 = sup.watch_job(
            jmw, from_offset=0, watch=WatchSpec(until_regex=(r"STEP_1",)), window_seconds=JOB_WINDOW_SECONDS
        )
        # On line 0, STEP_1 matched first!
        assert w1.event == WatchEventKind.UNTIL_MATCHED
        assert w1.next_offset == len(b"STEP_1\n")

        # Window 2 passes ONLY until_regex("NEVER_SEEN");
        # merged job abort_regex MUST stop at line 1 (`JOB_ABORT_ERR: boom\n`)!
        w2 = sup.watch_job(
            jmw,
            from_offset=w1.next_offset,
            watch=WatchSpec(until_regex=(r"NEVER_SEEN",)),
            window_seconds=JOB_WINDOW_SECONDS,
        )
        assert w2.event == WatchEventKind.FAIL_MATCHED
        assert w2.matched_line == "JOB_ABORT_ERR: boom"
        assert w2.next_offset == len(b"STEP_1\nJOB_ABORT_ERR: boom\n")

        # 2. LOST process drains remaining + unterminated trailing bytes before returning
        lost_log = tmp_path / "lost_job.log"
        raw_lost_bytes = b"before_crash_line\nunterminated_crash_tail"
        lost_log.write_bytes(raw_lost_bytes)
        lost_hb = tmp_path / "lost_job.hb"
        lost_hb.write_text(
            json.dumps(
                JobHeartbeat(
                    job_id="j-lost-drain",
                    pid=os.getpid(),
                    # pgid is only carried in this fake heartbeat; os.getpgrp() is POSIX-only
                    pgid=os.getpid() if os.name == "nt" else os.getpgrp(),
                    create_time=1.0,  # Dead/mismatched create_time -> LOST
                    updated_at=time.time(),
                ).to_dict()
            ),
            encoding="utf-8",
        )
        lost_job = JobRow(
            job_id="j-lost-drain",
            run_id="r-01",
            task_id="t-lost",
            status=JobStatus.RUNNING,
            argv_json='["python", "x.py"]',
            cwd=str(tmp_path),
            log_path=str(lost_log),
            hb_path=str(lost_hb),
            exit_path=str(tmp_path / "lost_missing.exit.json"),
            started_at=time.time() - 5.0,
        )
        # Pre-consume line 1 so unterminated tail is sitting at cursor when liveness check fires
        first_line_len = len(b"before_crash_line\n")
        lost_outcome = watch_job(
            lost_job,
            from_offset=first_line_len,
            window_seconds=2.0,
            supervisor=sup,
        )
        assert lost_outcome.event == WatchEventKind.EXITED
        assert lost_outcome.terminal is True
        assert lost_outcome.log_tail == "unterminated_crash_tail"
        assert lost_outcome.next_offset == len(raw_lost_bytes)

    def test_inspect_job_serializes_nested_output_json_dicts_and_lists(self, tmp_path: Path) -> None:
        from grove.runtime.jobs import ProcessSupervisor

        sup = ProcessSupervisor()
        nested_script = tmp_path / "nested_out.py"
        nested_script.write_text(
            "import json, os\n"
            "payload = {'score': 0.95, 'metrics': {'distance': 12, 'breakdown': {'a': 1, 'tags': ['ok', 'fast']}}}\n"
            "with open(os.environ['GROVE_OUTPUT_JSON'], 'w', encoding='utf-8') as f:\n"
            "    json.dump(payload, f)\n",
            encoding="utf-8",
        )
        log_n, hb_n, exit_n, out_n = _job_paths(tmp_path, "j-nested-json")
        job_n = sup.spawn_job(
            job_id="j-nested-json",
            run_id="r-01",
            task_id="t-nested",
            argv=[sys.executable, str(nested_script)],
            cwd=tmp_path,
            env={},
            log_path=log_n,
            hb_path=hb_n,
            exit_path=exit_n,
            output_json_path=out_n,
        )
        w = sup.watch_job(job_n, window_seconds=JOB_WINDOW_SECONDS)
        assert w.event == WatchEventKind.EXITED
        inspected = sup.inspect_job(job_n)
        assert inspected.status == JobStatus.EXITED
        assert json.loads(inspected.output_json) == {
            "score": 0.95,
            "metrics": {"distance": 12, "breakdown": {"a": 1, "tags": ["ok", "fast"]}},
        }



