"""Standalone detached job wrapper (`python -m grove.runtime.jobrun ...`).

Lifecycle invariants (grove-v3.md §3.3, §5.3):
1. First action: atomically write `.hb` (`JobHeartbeat`) via temp file + `os.replace`,
   and keep refreshing `.hb` periodically while the child process runs.
2. Spawn target `argv` (no shell) in `cwd` with merged `env` (`GROVE_OUTPUT_JSON`, etc.),
   streaming stdout/stderr unbuffered into `log_path` (`jobs/<job_id>.log`).
3. Enforce real-time streaming `WatchSpec` triggers:
   - `abort_regex`: immediately terminate entire child process group and record
     `term_reason = FailReason.MATCHED_ABORT` and `matched_line`. The 300 ms target is
     POSIX-only: on Windows one `taskkill` call costs 0.3-0.6 s and the whole stop 0.6-0.8 s.
   - `idle_timeout_seconds`: terminate process group when no stdout/stderr bytes arrive
     for `idle_timeout_seconds`, recording `term_reason = FailReason.IDLE_TIMEOUT`.
   - `timeout_seconds`: terminate process group on wall-clock timeout, recording
     `term_reason = FailReason.TIMEOUT`.
   - `output_regex`: extract latest named capture groups across lines, coercing finite
     integer/float strings automatically.
4. Output harvesting priority on exit:
   `$GROVE_OUTPUT_JSON` file (valid JSON dict) > `output_regex` captured dict >
   last valid JSON object line in stdout > `{}`.
5. Final action: atomically write `.exit.json` (`JobExitReceipt`) via temp file + `os.replace`.
"""

from __future__ import annotations

import argparse
import json
import math
import os
import queue
import re
import selectors
import signal
import subprocess
import sys
import tempfile
import threading
import time
import traceback
from dataclasses import dataclass
from pathlib import Path
from typing import Any, BinaryIO, Mapping, Sequence

from grove.runtime import jobs_posix, jobs_windows
from grove.runtime._atomic import replace_file
from grove.runtime._contracts import JobExitReceipt, JobHeartbeat, WatchSpec
from grove.runtime._proc import interpreter_for
from grove.spec import FailReason

_INT_RE: re.Pattern[str] = re.compile(r"^[+-]?[0-9]+$")
_HEARTBEAT_INTERVAL_SECONDS: float = 0.5
_LOOP_TICK_SECONDS: float = 0.02
_ABORT_KILL_GRACE_SECONDS: float = 0.04


@dataclass(frozen=True, slots=True)
class JobRunConfig:
    """Configuration payload consumed by `grove.runtime.jobrun`."""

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


def atomic_write_json(target: Path, payload: Mapping[str, Any], *, fsync: bool = False) -> None:
    """Atomically write JSON `payload` to `target` via same-directory temp file + `os.replace`."""
    target.parent.mkdir(parents=True, exist_ok=True)
    serialized = json.dumps(dict(payload), ensure_ascii=False)
    fd, tmp_name = tempfile.mkstemp(
        dir=str(target.parent),
        prefix=f".{target.name}.",
        suffix=".tmp",
    )
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(serialized)
            handle.flush()
            if fsync:
                os.fsync(handle.fileno())
        replace_file(tmp_path, target)
    except BaseException:
        try:
            tmp_path.unlink(missing_ok=True)
        except OSError:
            pass
        raise


def _is_valid_finite_json_value(value: Any) -> bool:
    if value is None or isinstance(value, (bool, int, str)):
        return True
    if isinstance(value, float):
        return math.isfinite(value)
    if isinstance(value, dict):
        return all(isinstance(k, str) and _is_valid_finite_json_value(v) for k, v in value.items())
    if isinstance(value, (list, tuple)):
        return all(_is_valid_finite_json_value(item) for item in value)
    return False


def _parse_json_dict_safe(raw_text: str) -> dict[str, Any] | None:
    stripped = raw_text.strip()
    if not (stripped.startswith("{") and stripped.endswith("}")):
        return None
    try:
        parsed = json.loads(stripped)
    except (json.JSONDecodeError, ValueError):
        return None
    if not isinstance(parsed, dict):
        return None
    if not _is_valid_finite_json_value(parsed):
        return None
    return parsed


def _coerce_captured_scalar(raw: str) -> int | float | str:
    stripped = raw.strip()
    if not stripped:
        return raw
    if _INT_RE.match(stripped):
        # Avoid turning multi-digit leading-zero identifiers like "007" into int 7, except "0"/"-0"/"+0"
        digits = stripped.lstrip("+-")
        if len(digits) == 1 or not digits.startswith("0"):
            try:
                return int(stripped)
            except ValueError:
                pass
    try:
        as_float = float(stripped)
    except ValueError:
        return raw
    if math.isfinite(as_float):
        return as_float
    return raw


def _current_process_identity() -> tuple[int, int, float]:
    pid = os.getpid()
    if os.name == "nt":
        pgid = pid
        ctime = jobs_windows.read_process_create_time(pid)
    else:
        try:
            pgid = os.getpgrp()
        except OSError:
            pgid = pid
        ctime = jobs_posix.read_process_create_time(pid)
    if ctime is None:
        ctime = time.time()
    return (pid, max(1, pgid), max(0.0, float(ctime)))


def _write_heartbeat(
    hb_path: Path,
    *,
    job_id: str,
    pid: int,
    pgid: int,
    create_time: float,
    child_pid: int | None = None,
    child_pgid: int | None = None,
    child_create_time: float | None = None,
) -> None:
    hb = JobHeartbeat(
        job_id=job_id,
        pid=pid,
        pgid=pgid,
        create_time=create_time,
        updated_at=time.time(),
    )
    payload = hb.to_dict()
    if child_pid is not None:
        payload["child_pid"] = child_pid
    if child_pgid is not None:
        payload["child_pgid"] = child_pgid
    if child_create_time is not None:
        payload["child_create_time"] = child_create_time
    atomic_write_json(hb_path, payload, fsync=False)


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
        try:
            proc.kill()
            proc.wait(timeout=0.5)
        except Exception:
            pass


def _harvest_output_json(
    output_json_path: Path,
    captured_regex_dict: Mapping[str, Any],
    last_stdout_json_dict: Mapping[str, Any] | None,
) -> dict[str, Any]:
    """Harvest structured output strictly per Spec 3.2 §3.3 four-tier priority."""
    # Priority 1: $GROVE_OUTPUT_JSON file (if valid JSON dict with finite values)
    if output_json_path.is_file():
        try:
            file_text = output_json_path.read_text(encoding="utf-8")
            parsed_file = _parse_json_dict_safe(file_text)
            if parsed_file is not None:
                return parsed_file
        except (OSError, UnicodeDecodeError):
            pass

    # Priority 2: output_regex captured dictionary (if any named group matched)
    if captured_regex_dict:
        return dict(captured_regex_dict)

    # Priority 3: last valid JSON object line in stdout
    if last_stdout_json_dict is not None:
        return dict(last_stdout_json_dict)

    # Priority 4: empty dict fallback
    return {}


class _LineStreamEvaluator:
    """Incremental line parser enforcing `abort_regex`, `output_regex`, and JSON-line tracking."""

    def __init__(self, watch: WatchSpec) -> None:
        self._abort_patterns = tuple(re.compile(p) for p in watch.abort_regex)
        self._output_patterns = tuple(re.compile(p) for p in watch.output_regex)
        self._pending = bytearray()
        self.captured_regex: dict[str, Any] = {}
        self.last_stdout_json: dict[str, Any] | None = None
        self.abort_matched_line: str | None = None

    def feed_bytes(self, chunk: bytes) -> bool:
        """Process incoming raw bytes; return True immediately if `abort_regex` fired."""
        if not chunk:
            return self.abort_matched_line is not None
        self._pending.extend(chunk)
        while True:
            nl_idx = self._pending.find(b"\n")
            if nl_idx == -1:
                break
            raw_line = bytes(self._pending[:nl_idx])
            del self._pending[: nl_idx + 1]
            if self._inspect_line(raw_line):
                return True
        return False

    def flush_trailing(self) -> bool:
        """Inspect any trailing unterminated line at EOF; return True if `abort_regex` fired."""
        if not self._pending:
            return self.abort_matched_line is not None
        raw_line = bytes(self._pending)
        self._pending.clear()
        return self._inspect_line(raw_line)

    def _inspect_line(self, raw_line: bytes) -> bool:
        text = raw_line.rstrip(b"\r").decode("utf-8", errors="replace")

        parsed_json = _parse_json_dict_safe(text)
        if parsed_json is not None:
            self.last_stdout_json = parsed_json

        for out_pat in self._output_patterns:
            out_match = out_pat.search(text)
            if out_match is not None:
                for key, val in out_match.groupdict().items():
                    if val is not None:
                        self.captured_regex[key] = _coerce_captured_scalar(val)

        if self.abort_matched_line is None:
            for abort_pat in self._abort_patterns:
                if abort_pat.search(text) is not None:
                    self.abort_matched_line = text
                    return True
        return False


def execute_jobrun(config: JobRunConfig) -> JobExitReceipt:
    """Execute a managed job wrapper lifecycle from initial `.hb` through atomic `.exit.json`."""
    pid, pgid, create_time = _current_process_identity()

    # 1. FIRST ACTION: Atomically write `.hb` before spawning target child
    _write_heartbeat(
        config.hb_path,
        job_id=config.job_id,
        pid=pid,
        pgid=pgid,
        create_time=create_time,
    )

    stop_signal_received = False

    def _handle_stop_signal(signum: int, frame: Any) -> None:
        nonlocal stop_signal_received
        stop_signal_received = True

    prev_sigterm = signal.getsignal(signal.SIGTERM)
    prev_sigint = signal.getsignal(signal.SIGINT)
    try:
        signal.signal(signal.SIGTERM, _handle_stop_signal)
        signal.signal(signal.SIGINT, _handle_stop_signal)
    except (ValueError, OSError):
        pass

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

    # A task that names this venv's launcher for its interpreter gets the interpreter behind it
    # (grove.runtime._proc), so that the flags this wrapper starts it with are the ones that apply.
    child_argv = list(config.argv)
    if child_argv:
        child_argv[0], handover_env = interpreter_for(child_argv[0], merged_env, str(config.cwd))
        merged_env.update(handover_env)

    term_reason: FailReason | None = None
    matched_line: str | None = None
    raw_returncode: int | None = None
    evaluator = _LineStreamEvaluator(config.watch)

    try:
        with open(config.log_path, "wb") as log_file:
            try:
                if os.name == "nt":
                    proc = subprocess.Popen(
                        child_argv,
                        cwd=str(config.cwd),
                        env=merged_env,
                        stdin=subprocess.DEVNULL,
                        stdout=subprocess.PIPE,
                        stderr=subprocess.STDOUT,
                        creationflags=jobs_windows.CREATE_NEW_PROCESS_GROUP | jobs_windows.CREATE_NO_WINDOW,
                        close_fds=True,
                    )
                    child_pgid = proc.pid
                    child_ctime = jobs_windows.read_process_create_time(proc.pid)
                else:
                    proc = subprocess.Popen(
                        child_argv,
                        cwd=str(config.cwd),
                        env=merged_env,
                        stdin=subprocess.DEVNULL,
                        stdout=subprocess.PIPE,
                        stderr=subprocess.STDOUT,
                        start_new_session=True,
                        close_fds=True,
                    )
                    child_pgid = proc.pid
                    child_ctime = jobs_posix.read_process_create_time(proc.pid)
            except FileNotFoundError as exc:
                msg = f"grove.jobrun: executable not found: {config.argv[0]!r} ({exc})\n".encode("utf-8")
                log_file.write(msg)
                log_file.flush()
                raw_returncode = 127
                term_reason = FailReason.EXIT
                proc = None
                child_pgid = None
                child_ctime = None
            except OSError as exc:
                msg = f"grove.jobrun: failed to launch {config.argv[0]!r}: {exc}\n".encode("utf-8")
                log_file.write(msg)
                log_file.flush()
                raw_returncode = 126
                term_reason = FailReason.EXIT
                proc = None
                child_pgid = None
                child_ctime = None

            if proc is not None and proc.stdout is not None:
                _write_heartbeat(
                    config.hb_path,
                    job_id=config.job_id,
                    pid=pid,
                    pgid=pgid,
                    create_time=create_time,
                    child_pid=proc.pid,
                    child_pgid=child_pgid,
                    child_create_time=child_ctime,
                )

                if os.name == "nt":
                    term_reason, matched_line = _stream_windows_pipe(
                        proc=proc,
                        pipe=proc.stdout,
                        log_file=log_file,
                        evaluator=evaluator,
                        config=config,
                        pid=pid,
                        pgid=pgid,
                        create_time=create_time,
                        child_pgid=child_pgid,
                        child_ctime=child_ctime,
                        is_stopped=lambda: stop_signal_received,
                    )
                else:
                    term_reason, matched_line = _stream_posix_pipe(
                        proc=proc,
                        pipe=proc.stdout,
                        log_file=log_file,
                        evaluator=evaluator,
                        config=config,
                        pid=pid,
                        pgid=pgid,
                        create_time=create_time,
                        child_pgid=child_pgid,
                        child_ctime=child_ctime,
                        is_stopped=lambda: stop_signal_received,
                    )

                if term_reason is not None:
                    _terminate_child_tree(
                        proc,
                        child_pgid=child_pgid,
                        child_create_time=child_ctime,
                        grace_seconds=_ABORT_KILL_GRACE_SECONDS,
                    )
                else:
                    # Ensure any lingering background grandchildren in child_pgid are cleaned up
                    _terminate_child_tree(
                        proc,
                        child_pgid=child_pgid,
                        child_create_time=child_ctime,
                        grace_seconds=0.05,
                    )

                    # Inspect any trailing line without newline at EOF
                    if evaluator.flush_trailing():
                        term_reason = FailReason.MATCHED_ABORT
                        matched_line = evaluator.abort_matched_line

                raw_returncode = proc.poll()
                if raw_returncode is None:
                    raw_returncode = proc.wait(timeout=1.0)
                try:
                    proc.stdout.close()
                except OSError:
                    pass

            log_file.flush()
    finally:
        try:
            signal.signal(signal.SIGTERM, prev_sigterm)
            signal.signal(signal.SIGINT, prev_sigint)
        except (ValueError, OSError):
            pass

    try:
        final_offset = config.log_path.stat().st_size if config.log_path.is_file() else 0
    except OSError:
        final_offset = 0

    if stop_signal_received and term_reason is None:
        term_reason = FailReason.KILLED

    if term_reason is not None:
        if raw_returncode is not None and raw_returncode != 0:
            final_exit_code = int(raw_returncode)
        else:
            final_exit_code = -9 if term_reason == FailReason.KILLED else -15
    else:
        final_exit_code = int(raw_returncode if raw_returncode is not None else 1)
        if final_exit_code != 0:
            term_reason = FailReason.EXIT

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
    # 5. FINAL ACTION: Atomically write `.exit.json`
    atomic_write_json(config.exit_path, receipt.to_dict(), fsync=True)
    return receipt


def _stream_posix_pipe(
    *,
    proc: subprocess.Popen[bytes],
    pipe: BinaryIO,
    log_file: BinaryIO,
    evaluator: _LineStreamEvaluator,
    config: JobRunConfig,
    pid: int,
    pgid: int,
    create_time: float,
    child_pgid: int | None,
    child_ctime: float | None,
    is_stopped: Any,
) -> tuple[FailReason | None, str | None]:
    fd = pipe.fileno()
    os.set_blocking(fd, False)
    sel = selectors.DefaultSelector()
    sel.register(fd, selectors.EVENT_READ)

    start_mono = time.monotonic()
    last_byte_mono = start_mono
    last_hb_mono = start_mono
    child_exited_mono: float | None = None

    idle_limit = config.watch.idle_timeout_seconds
    wall_limit = config.watch.timeout_seconds

    try:
        while True:
            if is_stopped():
                return (FailReason.KILLED, None)

            events = sel.select(timeout=_LOOP_TICK_SECONDS)
            now_mono = time.monotonic()
            eof_seen = False

            if events:
                while True:
                    try:
                        chunk = os.read(fd, 16384)
                    except BlockingIOError:
                        break
                    except OSError:
                        eof_seen = True
                        break
                    if not chunk:
                        eof_seen = True
                        break
                    log_file.write(chunk)
                    log_file.flush()
                    last_byte_mono = now_mono
                    if evaluator.feed_bytes(chunk):
                        return (FailReason.MATCHED_ABORT, evaluator.abort_matched_line)

            if is_stopped():
                return (FailReason.KILLED, None)

            if eof_seen:
                return (None, None)

            if proc.poll() is not None:
                if child_exited_mono is None:
                    child_exited_mono = now_mono
                elif (now_mono - child_exited_mono) >= 0.05:
                    # Root child exited and pipe stayed open only due to a background descendant
                    return (None, None)

            if wall_limit is not None and (now_mono - start_mono) >= wall_limit:
                return (FailReason.TIMEOUT, None)

            if idle_limit is not None and (now_mono - last_byte_mono) >= idle_limit:
                return (FailReason.IDLE_TIMEOUT, None)

            if (now_mono - last_hb_mono) >= _HEARTBEAT_INTERVAL_SECONDS:
                _write_heartbeat(
                    config.hb_path,
                    job_id=config.job_id,
                    pid=pid,
                    pgid=pgid,
                    create_time=create_time,
                    child_pid=proc.pid,
                    child_pgid=child_pgid,
                    child_create_time=child_ctime,
                )
                last_hb_mono = now_mono
    finally:
        sel.close()


def _stream_windows_pipe(
    *,
    proc: subprocess.Popen[bytes],
    pipe: BinaryIO,
    log_file: BinaryIO,
    evaluator: _LineStreamEvaluator,
    config: JobRunConfig,
    pid: int,
    pgid: int,
    create_time: float,
    child_pgid: int | None,
    child_ctime: float | None,
    is_stopped: Any,
) -> tuple[FailReason | None, str | None]:
    chunk_queue: queue.Queue[bytes | None] = queue.Queue()
    fd = pipe.fileno()

    def _reader() -> None:
        while True:
            try:
                data = os.read(fd, 8192)
            except OSError:
                chunk_queue.put(None)
                return
            if not data:
                chunk_queue.put(None)
                return
            chunk_queue.put(data)

    reader_thread = threading.Thread(target=_reader, daemon=True)
    reader_thread.start()

    start_mono = time.monotonic()
    last_byte_mono = start_mono
    last_hb_mono = start_mono
    child_exited_mono: float | None = None

    idle_limit = config.watch.idle_timeout_seconds
    wall_limit = config.watch.timeout_seconds

    while True:
        if is_stopped():
            return (FailReason.KILLED, None)

        try:
            item = chunk_queue.get(timeout=_LOOP_TICK_SECONDS)
            got_item = True
        except queue.Empty:
            item = None
            got_item = False

        now_mono = time.monotonic()
        if got_item:
            if item is None:
                return (FailReason.KILLED, None) if is_stopped() else (None, None)
            log_file.write(item)
            log_file.flush()
            last_byte_mono = now_mono
            if evaluator.feed_bytes(item):
                return (FailReason.MATCHED_ABORT, evaluator.abort_matched_line)

            # Drain any immediately queued chunks without sleeping
            while True:
                try:
                    extra = chunk_queue.get_nowait()
                except queue.Empty:
                    break
                if extra is None:
                    return (FailReason.KILLED, None) if is_stopped() else (None, None)
                log_file.write(extra)
                log_file.flush()
                last_byte_mono = now_mono
                if evaluator.feed_bytes(extra):
                    return (FailReason.MATCHED_ABORT, evaluator.abort_matched_line)

        if proc.poll() is not None:
            if child_exited_mono is None:
                child_exited_mono = now_mono
            elif (now_mono - child_exited_mono) >= 0.05 and chunk_queue.empty():
                return (None, None)

        if wall_limit is not None and (now_mono - start_mono) >= wall_limit:
            return (FailReason.TIMEOUT, None)

        if idle_limit is not None and (now_mono - last_byte_mono) >= idle_limit:
            return (FailReason.IDLE_TIMEOUT, None)

        if (now_mono - last_hb_mono) >= _HEARTBEAT_INTERVAL_SECONDS:
            _write_heartbeat(
                config.hb_path,
                job_id=config.job_id,
                pid=pid,
                pgid=pgid,
                create_time=create_time,
                child_pid=proc.pid,
                child_pgid=child_pgid,
                child_create_time=child_ctime,
            )
            last_hb_mono = now_mono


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
        spec_payload = json.loads(Path(ns.spec).read_text(encoding="utf-8"))
        config = JobRunConfig.from_dict(spec_payload)
    else:
        rem = list(ns.argv or ())
        if rem and rem[0] == "--":
            rem = rem[1:]
        if not ns.job_id or not rem:
            parser.error("Either --spec <path> or (--job-id <id> ... -- <argv...>) is required")
        watch_dict = json.loads(ns.watch_json) if ns.watch_json else {}
        env_dict = json.loads(ns.env_json) if ns.env_json else {}
        cwd_path = Path(ns.cwd) if ns.cwd else Path.cwd()
        base_jobs = cwd_path
        config = JobRunConfig.from_dict(
            {
                "job_id": ns.job_id,
                "argv": rem,
                "cwd": str(cwd_path),
                "env": env_dict,
                "log_path": ns.log_path or str(base_jobs / f"{ns.job_id}.log"),
                "hb_path": ns.hb_path or str(base_jobs / f"{ns.job_id}.hb"),
                "exit_path": ns.exit_path or str(base_jobs / f"{ns.job_id}.exit.json"),
                "output_json_path": ns.output_json_path or str(base_jobs / f"{ns.job_id}.out.json"),
                "watch": watch_dict,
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
    try:
        config.log_path.parent.mkdir(parents=True, exist_ok=True)
        with open(config.log_path, "ab") as log_file:
            log_file.write(f"\n{detail}\n{traceback.format_exc()}\n".encode("utf-8"))
    except OSError:
        pass

    final_offset = config.log_path.stat().st_size if config.log_path.is_file() else 0
    receipt = JobExitReceipt(
        job_id=config.job_id,
        exit_code=-1,
        finished_at=time.time(),
        term_reason=FailReason.LOST,
        matched_line=detail,
        output_json={},
        final_offset=final_offset,
    )
    try:
        atomic_write_json(config.exit_path, receipt.to_dict(), fsync=True)
    except OSError:
        pass
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
