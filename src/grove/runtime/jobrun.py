"""Standalone detached job wrapper (``python -m grove.runtime.jobrun ...``)."""

from __future__ import annotations

import argparse
import contextlib
import json
import os
import signal
import subprocess
import time
import traceback
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any, BinaryIO

from grove.runtime import jobs_posix, jobs_windows
from grove.runtime._contracts import JobExitReceipt, WatchSpec
from grove.runtime._jobrun_stream import (
    _HEARTBEAT_INTERVAL_SECONDS,
    _INT_RE,
    _LOOP_TICK_SECONDS,
    HeartbeatContext,
    StreamPipeContext,
    _coerce_captured_scalar,
    _current_process_identity,
    _harvest_output_json,
    _is_valid_finite_json_value,
    _LineStreamEvaluator,
    _parse_json_dict_safe,
    atomic_write_json,
    stream_posix_pipe,
    stream_windows_pipe,
    write_heartbeat_ctx,
    write_heartbeat_safely,
)
from grove.runtime._proc import interpreter_for
from grove.spec import FailReason

_ABORT_KILL_GRACE_SECONDS: float = 0.04


@dataclass(frozen=True, slots=True)
class JobRunConfig:
    """Configuration payload consumed by ``grove.runtime.jobrun``."""

    job_id: str
    argv: tuple[str, ...]
    cwd: Path
    env: Mapping[str, str]
    log_path: Path
    hb_path: Path
    exit_path: Path
    output_json_path: Path
    watch: WatchSpec

    @classmethod
    def from_dict(cls, payload: Mapping[str, Any]) -> JobRunConfig:
        raw_argv = payload.get("argv") or ()
        if isinstance(raw_argv, (str, bytes)) or not isinstance(raw_argv, Sequence) or not raw_argv:
            raise ValueError("JobRunConfig requires a non-empty 'argv' list")
        raw_env = payload.get("env") or {}
        watch_obj = WatchSpec.from_mapping(payload.get("watch"))
        timeout_override = payload.get("timeout_seconds")
        if timeout_override is not None and watch_obj.timeout_seconds is None:
            watch_obj = WatchSpec(
                abort_regex=watch_obj.abort_regex,
                until_regex=watch_obj.until_regex,
                output_regex=watch_obj.output_regex,
                idle_timeout_seconds=watch_obj.idle_timeout_seconds,
                timeout_seconds=float(timeout_override),
                metrics_regex=watch_obj.metrics_regex,
            )
        return cls(
            job_id=str(payload["job_id"]),
            argv=tuple(str(x) for x in raw_argv),
            cwd=Path(str(payload["cwd"])),
            env={str(k): str(v) for k, v in dict(raw_env).items()},
            log_path=Path(str(payload["log_path"])),
            hb_path=Path(str(payload["hb_path"])),
            exit_path=Path(str(payload["exit_path"])),
            output_json_path=Path(str(payload["output_json_path"])),
            watch=watch_obj,
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "job_id": self.job_id,
            "argv": list(self.argv),
            "cwd": str(self.cwd),
            "env": dict(self.env),
            "log_path": str(self.log_path),
            "hb_path": str(self.hb_path),
            "exit_path": str(self.exit_path),
            "output_json_path": str(self.output_json_path),
            "watch": self.watch.to_dict(),
        }


def _write_heartbeat(hb_path: Path, **kwargs: Any) -> None:
    write_heartbeat_ctx(HeartbeatContext(hb_path=hb_path, **kwargs))


def _terminate_child_tree(
    proc: subprocess.Popen[bytes],
    *,
    child_pgid: int | None,
    child_create_time: float | None,
    grace_seconds: float,
) -> None:
    if os.name == "nt":
        jobs_windows.terminate_process_tree(
            proc.pid,
            expected_create_time=child_create_time,
            grace_seconds=grace_seconds,
        )
    else:
        pg = child_pgid if child_pgid is not None else proc.pid
        jobs_posix.terminate_process_group(
            pg,
            root_pid=proc.pid,
            expected_create_time=child_create_time,
            grace_seconds=grace_seconds,
            reap_fn=proc.poll,
        )
    try:
        proc.wait(timeout=0.5)
    except subprocess.TimeoutExpired:
        with contextlib.suppress(Exception):
            proc.kill()
            proc.wait(timeout=0.5)


def _prepare_child_launch(config: JobRunConfig) -> tuple[list[str], dict[str, str]]:
    """Build merged child environment and resolve Python launcher handover."""
    config.log_path.parent.mkdir(parents=True, exist_ok=True)
    config.output_json_path.parent.mkdir(parents=True, exist_ok=True)

    merged_env = dict(os.environ)
    orig_py = merged_env.pop("_GROVE_ORIG_PYTHONPATH", None)
    if orig_py is not None and "PYTHONPATH" not in config.env:
        if orig_py:
            merged_env["PYTHONPATH"] = orig_py
        else:
            merged_env.pop("PYTHONPATH", None)
    merged_env.update(config.env)
    merged_env["GROVE_OUTPUT_JSON"] = str(config.output_json_path)
    merged_env.setdefault("PYTHONUNBUFFERED", "1")

    child_argv = list(config.argv)
    if child_argv:
        child_argv[0], handover_env = interpreter_for(child_argv[0], merged_env, str(config.cwd))
        merged_env.update(handover_env)
    return child_argv, merged_env


def _spawn_target_process(
    config: JobRunConfig,
    child_argv: Sequence[str],
    merged_env: Mapping[str, str],
    log_file: BinaryIO,
) -> tuple[subprocess.Popen[bytes] | None, int | None, float | None, int | None, FailReason | None]:
    """Spawn target child process, recording 127/126 errors into ``log_file`` on launch failure."""
    try:
        if os.name == "nt":
            proc = subprocess.Popen(
                list(child_argv),
                cwd=str(config.cwd),
                env=dict(merged_env),
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                creationflags=jobs_windows.CREATE_NEW_PROCESS_GROUP | jobs_windows.CREATE_NO_WINDOW,
                close_fds=True,
            )
            return proc, proc.pid, jobs_windows.read_process_create_time(proc.pid), None, None

        proc = subprocess.Popen(
            list(child_argv),
            cwd=str(config.cwd),
            env=dict(merged_env),
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            start_new_session=True,
            close_fds=True,
        )
        return proc, proc.pid, jobs_posix.read_process_create_time(proc.pid), None, None
    except FileNotFoundError as exc:
        log_file.write(f"grove.jobrun: executable not found: {config.argv[0]!r} ({exc})\n".encode())
        log_file.flush()
        return None, None, None, 127, FailReason.EXIT
    except OSError as exc:
        log_file.write(f"grove.jobrun: failed to launch {config.argv[0]!r}: {exc}\n".encode())
        log_file.flush()
        return None, None, None, 126, FailReason.EXIT


def _run_streamed_child(
    proc: subprocess.Popen[bytes],
    log_file: BinaryIO,
    evaluator: _LineStreamEvaluator,
    config: JobRunConfig,
    hb: HeartbeatContext,
    is_stopped: Any,
) -> tuple[int | None, FailReason | None, str | None]:
    """Stream child output until termination and reap the child process group."""
    assert proc.stdout is not None
    write_heartbeat_ctx(hb)
    streamer = _stream_windows_pipe if os.name == "nt" else _stream_posix_pipe
    term_reason, matched_line = streamer(
        proc=proc,
        pipe=proc.stdout,
        log_file=log_file,
        evaluator=evaluator,
        config=config,
        pid=hb.pid,
        pgid=hb.pgid,
        create_time=hb.create_time,
        child_pgid=hb.child_pgid,
        child_ctime=hb.child_create_time,
        is_stopped=is_stopped,
    )

    grace = _ABORT_KILL_GRACE_SECONDS if term_reason is not None else 0.05
    _terminate_child_tree(
        proc,
        child_pgid=hb.child_pgid,
        child_create_time=hb.child_create_time,
        grace_seconds=grace,
    )
    if term_reason is None and evaluator.flush_trailing():
        term_reason = FailReason.MATCHED_ABORT
        matched_line = evaluator.abort_matched_line

    raw_rc = proc.poll()
    if raw_rc is None:
        raw_rc = proc.wait(timeout=1.0)
    with contextlib.suppress(OSError):
        proc.stdout.close()
    return raw_rc, term_reason, matched_line


def _resolve_exit_code_and_reason(
    raw_returncode: int | None,
    term_reason: FailReason | None,
    stop_signal_received: bool,
) -> tuple[int, FailReason | None]:
    if stop_signal_received and term_reason is None:
        term_reason = FailReason.KILLED
    if term_reason is not None:
        if raw_returncode is not None and raw_returncode != 0:
            return int(raw_returncode), term_reason
        return (-9 if term_reason == FailReason.KILLED else -15), term_reason
    final_code = int(raw_returncode if raw_returncode is not None else 1)
    return final_code, (FailReason.EXIT if final_code != 0 else None)


def execute_jobrun(config: JobRunConfig) -> JobExitReceipt:
    """Execute a managed job wrapper lifecycle from initial ``.hb`` through atomic ``.exit.json``."""
    pid, pgid, create_time = _current_process_identity()
    base_hb = HeartbeatContext(
        hb_path=config.hb_path,
        job_id=config.job_id,
        pid=pid,
        pgid=pgid,
        create_time=create_time,
    )
    # The first heartbeat is not fatal either: a wrapper that cannot write it yet is waited for while alive
    write_heartbeat_safely(base_hb)

    stop_signal_received = False

    def _handle_stop_signal(signum: int, frame: Any) -> None:
        del signum, frame
        nonlocal stop_signal_received
        stop_signal_received = True

    prev_sigterm = signal.getsignal(signal.SIGTERM)
    prev_sigint = signal.getsignal(signal.SIGINT)
    with contextlib.suppress(ValueError, OSError):
        signal.signal(signal.SIGTERM, _handle_stop_signal)
        signal.signal(signal.SIGINT, _handle_stop_signal)

    child_argv, merged_env = _prepare_child_launch(config)
    evaluator = _LineStreamEvaluator(config.watch)
    matched_line: str | None = None

    try:
        with open(config.log_path, "wb") as log_file:
            proc, child_pgid, child_ctime, raw_rc, term_reason = _spawn_target_process(
                config, child_argv, merged_env, log_file
            )
            if proc is not None and proc.stdout is not None:
                child_hb = replace(
                    base_hb,
                    child_pid=proc.pid,
                    child_pgid=child_pgid,
                    child_create_time=child_ctime,
                )
                raw_rc, term_reason, matched_line = _run_streamed_child(
                    proc,
                    log_file,
                    evaluator,
                    config,
                    child_hb,
                    lambda: stop_signal_received,
                )
            log_file.flush()
    finally:
        with contextlib.suppress(ValueError, OSError):
            signal.signal(signal.SIGTERM, prev_sigterm)
            signal.signal(signal.SIGINT, prev_sigint)

    try:
        final_offset = config.log_path.stat().st_size if config.log_path.is_file() else 0
    except OSError:
        final_offset = 0

    final_exit_code, term_reason = _resolve_exit_code_and_reason(raw_rc, term_reason, stop_signal_received)
    harvested = _harvest_output_json(
        config.output_json_path,
        evaluator.captured_regex,
        evaluator.last_stdout_json,
    )
    receipt = JobExitReceipt(
        job_id=config.job_id,
        exit_code=final_exit_code,
        finished_at=time.time(),
        term_reason=term_reason,
        matched_line=matched_line,
        output_json=harvested,
        final_offset=final_offset,
    )
    atomic_write_json(config.exit_path, receipt.to_dict(), fsync=True)
    return receipt


def _stream_posix_pipe(**kwargs: Any) -> tuple[FailReason | None, str | None]:
    cfg: JobRunConfig = kwargs["config"]
    hb = HeartbeatContext(
        hb_path=cfg.hb_path,
        job_id=cfg.job_id,
        pid=kwargs["pid"],
        pgid=kwargs["pgid"],
        create_time=kwargs["create_time"],
        child_pid=kwargs["proc"].pid,
        child_pgid=kwargs["child_pgid"],
        child_create_time=kwargs["child_ctime"],
    )
    return stream_posix_pipe(
        StreamPipeContext(
            proc=kwargs["proc"],
            pipe=kwargs["pipe"],
            log_file=kwargs["log_file"],
            evaluator=kwargs["evaluator"],
            hb=hb,
            idle_limit=cfg.watch.idle_timeout_seconds,
            wall_limit=cfg.watch.timeout_seconds,
            is_stopped=kwargs["is_stopped"],
        )
    )


def _stream_windows_pipe(**kwargs: Any) -> tuple[FailReason | None, str | None]:
    cfg: JobRunConfig = kwargs["config"]
    hb = HeartbeatContext(
        hb_path=cfg.hb_path,
        job_id=cfg.job_id,
        pid=kwargs["pid"],
        pgid=kwargs["pgid"],
        create_time=kwargs["create_time"],
        child_pid=kwargs["proc"].pid,
        child_pgid=kwargs["child_pgid"],
        child_create_time=kwargs["child_ctime"],
    )
    return stream_windows_pipe(
        StreamPipeContext(
            proc=kwargs["proc"],
            pipe=kwargs["pipe"],
            log_file=kwargs["log_file"],
            evaluator=kwargs["evaluator"],
            hb=hb,
            idle_limit=cfg.watch.idle_timeout_seconds,
            wall_limit=cfg.watch.timeout_seconds,
            is_stopped=kwargs["is_stopped"],
        )
    )


def _build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="grove.runtime.jobrun", add_help=True)
    parser.add_argument("--spec", type=str, default=None, help="Path to JSON JobRunConfig spec file")
    parser.add_argument("--job-id", type=str, default=None)
    parser.add_argument("--cwd", type=str, default=None)
    parser.add_argument("--log-path", type=str, default=None)
    parser.add_argument("--hb-path", type=str, default=None)
    parser.add_argument("--exit-path", type=str, default=None)
    parser.add_argument("--output-json-path", type=str, default=None)
    parser.add_argument("--watch-json", type=str, default=None)
    parser.add_argument("--env-json", type=str, default=None)
    parser.add_argument("--timeout-seconds", type=float, default=None)
    parser.add_argument("argv", nargs=argparse.REMAINDER)
    return parser


def main(cli_args: Sequence[str] | None = None) -> int:
    parser = _build_arg_parser()
    ns = parser.parse_args(list(cli_args) if cli_args is not None else None)

    if ns.spec:
        config = JobRunConfig.from_dict(json.loads(Path(ns.spec).read_text(encoding="utf-8")))
    else:
        rem = list(ns.argv or ())
        if rem and rem[0] == "--":
            rem = rem[1:]
        if not ns.job_id or not rem:
            parser.error("Either --spec <path> or (--job-id <id> ... -- <argv...>) is required")
        cwd_path = Path(ns.cwd) if ns.cwd else Path.cwd()
        config = JobRunConfig.from_dict(
            {
                "job_id": ns.job_id,
                "argv": rem,
                "cwd": str(cwd_path),
                "env": json.loads(ns.env_json) if ns.env_json else {},
                "log_path": ns.log_path or str(cwd_path / f"{ns.job_id}.log"),
                "hb_path": ns.hb_path or str(cwd_path / f"{ns.job_id}.hb"),
                "exit_path": ns.exit_path or str(cwd_path / f"{ns.job_id}.exit.json"),
                "output_json_path": ns.output_json_path or str(cwd_path / f"{ns.job_id}.out.json"),
                "watch": json.loads(ns.watch_json) if ns.watch_json else {},
                "timeout_seconds": ns.timeout_seconds,
            }
        )

    try:
        execute_jobrun(config)
    except Exception as exc:
        # stderr is DEVNULL out here: without a receipt the engine would only learn of this from the
        # process disappearing, and the cause would be lost with it.
        return _record_wrapper_crash(config, exc)
    return 0


def _record_wrapper_crash(config: JobRunConfig, exc: BaseException) -> int:
    """Append the traceback to the job log and write a ``lost`` receipt for a wrapper that died itself."""
    detail = f"grove.jobrun wrapper crashed: {type(exc).__name__}: {exc}"
    with contextlib.suppress(OSError):
        config.log_path.parent.mkdir(parents=True, exist_ok=True)
        with open(config.log_path, "ab") as log_file:
            log_file.write(f"\n{detail}\n{traceback.format_exc()}\n".encode())

    try:
        final_offset = config.log_path.stat().st_size if config.log_path.is_file() else 0
    except OSError:
        final_offset = 0
    receipt = JobExitReceipt(
        job_id=config.job_id,
        exit_code=-1,
        finished_at=time.time(),
        term_reason=FailReason.LOST,
        matched_line=detail,
        output_json={},
        final_offset=final_offset,
    )
    with contextlib.suppress(OSError):
        atomic_write_json(config.exit_path, receipt.to_dict(), fsync=True)
    return 1


__all__ = [
    "_ABORT_KILL_GRACE_SECONDS",
    "_HEARTBEAT_INTERVAL_SECONDS",
    "_INT_RE",
    "_LOOP_TICK_SECONDS",
    "JobRunConfig",
    "_LineStreamEvaluator",
    "_coerce_captured_scalar",
    "_current_process_identity",
    "_harvest_output_json",
    "_is_valid_finite_json_value",
    "_parse_json_dict_safe",
    "atomic_write_json",
    "execute_jobrun",
    "main",
]


if __name__ == "__main__":
    raise SystemExit(main())
