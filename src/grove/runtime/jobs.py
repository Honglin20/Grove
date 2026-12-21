"""Cross-platform detached process supervisor (`ProcessSupervisor`).

Implements `ProcessSupervisorProtocol` over `jobs_posix`, `jobs_windows`, `jobrun`, and `watch`.
Contains zero domain-specific or method-specific vocabulary.
"""

from __future__ import annotations

import contextlib
import dataclasses
import json
import os
import time
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from grove.runtime import jobs_posix, jobs_windows
from grove.runtime import watch as watch_engine
from grove.runtime._contracts import (
    JobExitReceipt,
    JobHeartbeat,
    JobRow,
    WatchOutcome,
    WatchSpec,
)
from grove.runtime._proc import interpreter_launch
from grove.runtime.jobrun import JobRunConfig, atomic_write_json
from grove.spec import ACTIVE_JOB_STATUSES, DEFAULT_WATCH_TIMEOUT_SECONDS, FailReason, JobStatus

_DEFAULT_STARTUP_GRACE_SECONDS: float = 60.0
_DEFAULT_INITIAL_HEARTBEAT_WAIT_SECONDS: float = 0.5


def _is_alive_cross_platform(pid: int, expected_create_time: float | None = None) -> bool:
    if os.name == "nt":
        return jobs_windows.is_process_alive(pid, expected_create_time)
    return jobs_posix.is_process_alive(pid, expected_create_time)


def _read_create_time_cross_platform(pid: int) -> float | None:
    if os.name == "nt":
        return jobs_windows.read_process_create_time(pid)
    return jobs_posix.read_process_create_time(pid)


def _read_heartbeat_raw(hb_path: str) -> dict[str, Any] | None:
    if not hb_path:
        return None
    p = Path(hb_path)
    if not p.is_file():
        return None
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else None
    except (OSError, ValueError):
        return None


def _read_exit_receipt(exit_path: str) -> JobExitReceipt | None:
    if not exit_path:
        return None
    p = Path(exit_path)
    if not p.is_file():
        return None
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
        return JobExitReceipt.from_dict(data)
    except (OSError, ValueError, KeyError, TypeError):
        return None


class ProcessSupervisor:
    """Detached background job launcher, liveness reconciler, and streaming watcher."""

    def __init__(
        self,
        *,
        startup_grace_seconds: float = _DEFAULT_STARTUP_GRACE_SECONDS,
        initial_heartbeat_wait_seconds: float = _DEFAULT_INITIAL_HEARTBEAT_WAIT_SECONDS,
    ) -> None:
        self._startup_grace_seconds = max(1.0, float(startup_grace_seconds))
        self._initial_hb_wait_seconds = max(0.0, float(initial_heartbeat_wait_seconds))

    def spawn_job(
        self,
        *,
        job_id: str,
        run_id: str,
        task_id: str,
        argv: Sequence[str],
        cwd: Path,
        env: Mapping[str, str],
        log_path: Path,
        hb_path: Path,
        exit_path: Path,
        output_json_path: Path,
        watch: WatchSpec | None = None,
        timeout_seconds: float | None = None,
    ) -> JobRow:
        if not job_id or not job_id.strip():
            raise ValueError("job_id must be a non-empty string")
        if isinstance(argv, (str, bytes)) or not argv:
            raise ValueError("argv must be a non-empty sequence of strings")

        cwd_path = Path(cwd)
        cwd_path.mkdir(parents=True, exist_ok=True)
        log_p = Path(log_path)
        hb_p = Path(hb_path)
        exit_p = Path(exit_path)
        out_p = Path(output_json_path)

        for p in (log_p, hb_p, exit_p, out_p):
            p.parent.mkdir(parents=True, exist_ok=True)

        # Clear any stale artifacts if re-spawning with same path
        for stale in (hb_p, exit_p):
            with contextlib.suppress(OSError):
                stale.unlink(missing_ok=True)

        effective_watch = watch or WatchSpec()
        if timeout_seconds is not None and effective_watch.timeout_seconds is None:
            effective_watch = WatchSpec(
                abort_regex=effective_watch.abort_regex,
                until_regex=effective_watch.until_regex,
                output_regex=effective_watch.output_regex,
                idle_timeout_seconds=effective_watch.idle_timeout_seconds,
                timeout_seconds=float(timeout_seconds),
            )

        clean_env = {str(k): str(v) for k, v in env.items()}
        run_cfg = JobRunConfig(
            job_id=job_id,
            argv=tuple(str(a) for a in argv),
            cwd=cwd_path,
            env=clean_env,
            log_path=log_p,
            hb_path=hb_p,
            exit_path=exit_p,
            output_json_path=out_p,
            watch=effective_watch,
        )

        spec_path = hb_p.parent / f".{job_id}.jobrun.json"
        atomic_write_json(spec_path, run_cfg.to_dict(), fsync=False)

        # Without a venv's launcher, which would give the wrapper a console of its own
        # (grove.runtime._proc).
        launch = interpreter_launch()
        wrapper_argv = [launch.executable, "-m", "grove.runtime.jobrun", "--spec", str(spec_path)]
        wrapper_env = dict(os.environ)
        wrapper_env.update(clean_env)
        wrapper_env.setdefault("PYTHONUNBUFFERED", "1")
        # The wrapper runs the Grove that spawned it. A job environment may name its own PYTHONPATH (an
        # editable install redirected to a worktree); put this package's root first so that the wrapper
        # does not end up importing a different Grove that happens to be installed.
        wrapper_env["PYTHONPATH"] = os.pathsep.join(
            part for part in (str(Path(__file__).resolve().parents[2]), wrapper_env.get("PYTHONPATH", "")) if part
        )
        wrapper_env.update(launch.env)

        started_at = time.time()
        if os.name == "nt":
            proc = jobs_windows.spawn_detached_wrapper(wrapper_argv, cwd=cwd_path, env=wrapper_env)
            wrapper_pid = proc.pid
            wrapper_pgid = proc.pid
        else:
            proc = jobs_posix.spawn_detached_wrapper(wrapper_argv, cwd=cwd_path, env=wrapper_env)
            wrapper_pid = proc.pid
            wrapper_pgid = proc.pid

        wrapper_ctime = _read_create_time_cross_platform(wrapper_pid)
        status = JobStatus.STARTING
        heartbeat_at: float | None = None

        # Confirm initial `.hb` so active jobs transition immediately to `RUNNING` (grove-v3.md §5.2)
        hb_deadline = time.monotonic() + self._initial_hb_wait_seconds
        while time.monotonic() < hb_deadline:
            hb_raw = _read_heartbeat_raw(str(hb_p))
            if hb_raw is not None:
                try:
                    hb = JobHeartbeat.from_dict(hb_raw)
                    wrapper_pid = hb.pid
                    wrapper_pgid = hb.pgid
                    wrapper_ctime = hb.create_time
                    heartbeat_at = hb.updated_at
                    status = JobStatus.RUNNING
                    break
                except (KeyError, ValueError, TypeError):
                    pass
            if exit_p.is_file():
                status = JobStatus.RUNNING
                break
            time.sleep(0.005)

        return JobRow(
            job_id=job_id,
            run_id=run_id,
            task_id=task_id,
            status=status,
            argv_json=json.dumps([str(a) for a in argv], ensure_ascii=False),
            cwd=str(cwd_path),
            env_json=json.dumps(clean_env, ensure_ascii=False),
            watch_json=json.dumps(effective_watch.to_dict(), ensure_ascii=False) if watch or timeout_seconds else None,
            pid=wrapper_pid,
            pgid=wrapper_pgid,
            proc_create_time=wrapper_ctime,
            log_path=str(log_p),
            hb_path=str(hb_p),
            exit_path=str(exit_p),
            output_json_path=str(out_p),
            timeout_seconds=effective_watch.timeout_seconds,
            started_at=started_at,
            heartbeat_at=heartbeat_at,
        )

    def _apply_exit_receipt(self, updated: JobRow, receipt: JobExitReceipt) -> JobRow:
        if receipt.term_reason == FailReason.KILLED:
            updated.status = JobStatus.KILLED
            updated.term_reason = FailReason.KILLED
        elif receipt.term_reason is not None:
            updated.status = JobStatus.FAILED
            updated.term_reason = receipt.term_reason
        elif receipt.exit_code == 0:
            updated.status = JobStatus.EXITED
            updated.term_reason = None
        else:
            updated.status = JobStatus.FAILED
            updated.term_reason = FailReason.EXIT

        updated.exit_code = receipt.exit_code
        updated.matched_line = receipt.matched_line
        updated.output_json = json.dumps(receipt.to_dict()["output_json"], ensure_ascii=False)
        updated.last_offset = max(updated.last_offset, receipt.final_offset)
        updated.finished_at = receipt.finished_at
        return updated

    def inspect_job(self, job: JobRow) -> JobRow:
        """Reconcile `JobRow` against `.exit.json`, `.hb` OS identity liveness, and 60s startup grace."""
        updated = dataclasses.replace(job)

        # Populate heartbeat metadata if available
        hb_raw = _read_heartbeat_raw(updated.hb_path)
        hb: JobHeartbeat | None = None
        if hb_raw is not None:
            try:
                hb = JobHeartbeat.from_dict(hb_raw)
                updated.pid = hb.pid
                updated.pgid = hb.pgid
                updated.proc_create_time = hb.create_time
                updated.heartbeat_at = hb.updated_at
            except (KeyError, ValueError, TypeError):
                hb = None

        # 1. Authoritative `.exit.json` receipt always wins
        receipt = _read_exit_receipt(updated.exit_path)
        if receipt is not None:
            return self._apply_exit_receipt(updated, receipt)

        if updated.status not in ACTIVE_JOB_STATUSES:
            return updated

        now = time.time()

        # 2. Heartbeat exists: verify `(pid, create_time)` is still alive in the OS
        if hb is not None:
            if _is_alive_cross_platform(hb.pid, hb.create_time):
                updated.status = JobStatus.RUNNING
                return updated

            # Double-check `.exit.json` to close the microsecond race between process exit and check
            receipt_after = _read_exit_receipt(updated.exit_path)
            if receipt_after is not None:
                return self._apply_exit_receipt(updated, receipt_after)

            updated.status = JobStatus.LOST
            updated.term_reason = FailReason.LOST
            updated.finished_at = now
            return updated

        # 3. No `.hb` and no `.exit.json` yet (`STARTING` phase)
        if updated.pid is not None:
            if _is_alive_cross_platform(updated.pid, updated.proc_create_time):
                if updated.started_at > 0 and (now - updated.started_at) > self._startup_grace_seconds:
                    updated.status = JobStatus.LOST
                    updated.term_reason = FailReason.LOST
                    updated.finished_at = now
                else:
                    updated.status = JobStatus.STARTING
                return updated

            # Re-check `.hb` and `.exit.json` after observing wrapper PID exit
            receipt_race = _read_exit_receipt(updated.exit_path)
            if receipt_race is not None:
                return self._apply_exit_receipt(updated, receipt_race)
            hb_race_raw = _read_heartbeat_raw(updated.hb_path)
            if hb_race_raw is not None:
                try:
                    hb_race = JobHeartbeat.from_dict(hb_race_raw)
                    if _is_alive_cross_platform(hb_race.pid, hb_race.create_time):
                        updated.pid = hb_race.pid
                        updated.pgid = hb_race.pgid
                        updated.proc_create_time = hb_race.create_time
                        updated.heartbeat_at = hb_race.updated_at
                        updated.status = JobStatus.RUNNING
                        return updated
                except (KeyError, ValueError, TypeError):
                    pass

            updated.status = JobStatus.LOST
            updated.term_reason = FailReason.LOST
            updated.finished_at = now
            return updated

        # `pid is None` (pre-heartbeat DB row): allow 60s startup grace before declaring `LOST`
        if updated.started_at > 0 and (now - updated.started_at) <= self._startup_grace_seconds:
            updated.status = JobStatus.STARTING
            return updated

        updated.status = JobStatus.LOST
        updated.term_reason = FailReason.LOST
        updated.finished_at = now
        return updated

    def terminate_job(self, job: JobRow, *, grace_seconds: float = 3.0) -> None:
        """Terminate `job` and its entire descendant process tree cleanly."""
        if _read_exit_receipt(job.exit_path) is not None:
            return

        pid = job.pid
        pgid = job.pgid
        ctime = job.proc_create_time
        child_pgid: int | None = None
        child_pid: int | None = None
        child_ctime: float | None = None

        hb_raw = _read_heartbeat_raw(job.hb_path)
        if hb_raw is not None:
            try:
                hb = JobHeartbeat.from_dict(hb_raw)
                pid = hb.pid
                pgid = hb.pgid
                ctime = hb.create_time
                if hb_raw.get("child_pgid") is not None:
                    child_pgid = int(hb_raw["child_pgid"])
                if hb_raw.get("child_pid") is not None:
                    child_pid = int(hb_raw["child_pid"])
                if hb_raw.get("child_create_time") is not None:
                    child_ctime = float(hb_raw["child_create_time"])
            except (KeyError, ValueError, TypeError):
                pass

        if os.name == "nt":
            if child_pid is not None:
                jobs_windows.terminate_process_tree(
                    child_pid,
                    expected_create_time=child_ctime,
                    grace_seconds=grace_seconds,
                )
            if pid is not None:
                jobs_windows.terminate_process_tree(
                    pid,
                    expected_create_time=ctime,
                    grace_seconds=grace_seconds,
                )
        else:
            extra_groups: list[int] = []
            if child_pgid is not None and child_pgid > 1:
                keep_group = (
                    child_pid is None
                    or child_ctime is None
                    or jobs_posix.is_process_alive(child_pid, child_ctime)
                    or jobs_posix.is_process_group_alive(child_pgid)
                )
                if keep_group:
                    extra_groups.append(child_pgid)

            effective_pgid = pgid if (pgid is not None and pgid > 1) else (pid or 0)
            jobs_posix.terminate_process_group(
                effective_pgid,
                root_pid=pid,
                expected_create_time=ctime,
                extra_pgids=extra_groups,
                grace_seconds=grace_seconds,
            )

        # If wrapper was force-killed by SIGKILL before writing `.exit.json`, write an authoritative KILLED receipt
        if job.exit_path and not Path(job.exit_path).is_file():
            final_offset = 0
            if job.log_path and Path(job.log_path).is_file():
                try:
                    final_offset = Path(job.log_path).stat().st_size
                except OSError:
                    final_offset = 0
            receipt = JobExitReceipt(
                job_id=job.job_id,
                exit_code=-9,
                finished_at=time.time(),
                term_reason=FailReason.KILLED,
                output_json={},
                final_offset=final_offset,
            )
            with contextlib.suppress(OSError):
                atomic_write_json(Path(job.exit_path), receipt.to_dict(), fsync=False)

    def watch_job(
        self,
        job: JobRow,
        *,
        from_offset: int = 0,
        watch: WatchSpec | None = None,
        window_seconds: float = float(DEFAULT_WATCH_TIMEOUT_SECONDS),
    ) -> WatchOutcome:
        return watch_engine.watch_job(
            job,
            from_offset=from_offset,
            watch=watch,
            window_seconds=window_seconds,
            supervisor=self,
        )


__all__ = ["ProcessSupervisor"]
