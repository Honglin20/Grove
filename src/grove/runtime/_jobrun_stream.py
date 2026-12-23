"""Shared pipe streaming, output harvesting, and heartbeat helpers for ``grove.runtime.jobrun``."""

from __future__ import annotations

import contextlib
import json
import math
import os
import queue
import re
import selectors
import subprocess
import tempfile
import threading
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any, BinaryIO

from grove.runtime import jobs_posix, jobs_windows
from grove.runtime._atomic import replace_file
from grove.runtime._contracts import JobHeartbeat, WatchSpec
from grove.spec import FailReason

_INT_RE: re.Pattern[str] = re.compile(r"^[+-]?[0-9]+$")
_HEARTBEAT_INTERVAL_SECONDS: float = 0.5
_HB_FAILURE_NOTE_SECONDS: float = 30.0
_LOOP_TICK_SECONDS: float = 0.02
# job id -> when a failed heartbeat write was last said in the log (one wrapper process per job)
_hb_failure_noted: dict[str, float] = {}


@dataclass(frozen=True, slots=True)
class HeartbeatContext:
    """Wrapper and child OS identities written into ``.hb``."""

    hb_path: Path
    job_id: str
    pid: int
    pgid: int
    create_time: float
    child_pid: int | None = None
    child_pgid: int | None = None
    child_create_time: float | None = None


@dataclass(frozen=True, slots=True)
class StreamPipeContext:
    """Bundled handles and watch thresholds for streaming a child stdout/stderr pipe."""

    proc: subprocess.Popen[bytes]
    pipe: BinaryIO
    log_file: BinaryIO
    evaluator: _LineStreamEvaluator
    hb: HeartbeatContext
    idle_limit: float | None
    wall_limit: float | None
    is_stopped: Callable[[], bool]


def atomic_write_json(target: Path, payload: Mapping[str, Any], *, fsync: bool = False) -> None:
    """Atomically write JSON ``payload`` to ``target`` via same-directory temp file + ``os.replace``."""
    target.parent.mkdir(parents=True, exist_ok=True)
    serialized = json.dumps(dict(payload), ensure_ascii=False)
    fd, tmp_name = tempfile.mkstemp(dir=str(target.parent), prefix=f".{target.name}.", suffix=".tmp")
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(serialized)
            handle.flush()
            if fsync:
                os.fsync(handle.fileno())
        replace_file(tmp_path, target)
    except BaseException:
        with contextlib.suppress(OSError):
            tmp_path.unlink(missing_ok=True)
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
    if not isinstance(parsed, dict) or not _is_valid_finite_json_value(parsed):
        return None
    return parsed


def _coerce_captured_scalar(raw: str) -> int | float | str:
    stripped = raw.strip()
    if not stripped:
        return raw
    if _INT_RE.match(stripped):
        digits = stripped.lstrip("+-")
        if len(digits) == 1 or not digits.startswith("0"):
            with contextlib.suppress(ValueError):
                return int(stripped)
    try:
        as_float = float(stripped)
    except ValueError:
        return raw
    return as_float if math.isfinite(as_float) else raw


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


def write_heartbeat_ctx(ctx: HeartbeatContext) -> None:
    """Write ``JobHeartbeat`` (with optional child process metadata) atomically."""
    hb = JobHeartbeat(
        job_id=ctx.job_id,
        pid=ctx.pid,
        pgid=ctx.pgid,
        create_time=ctx.create_time,
        updated_at=time.time(),
    )
    payload = hb.to_dict()
    if ctx.child_pid is not None:
        payload["child_pid"] = ctx.child_pid
    if ctx.child_pgid is not None:
        payload["child_pgid"] = ctx.child_pgid
    if ctx.child_create_time is not None:
        payload["child_create_time"] = ctx.child_create_time
    atomic_write_json(ctx.hb_path, payload, fsync=False)


def _harvest_output_json(
    output_json_path: Path,
    captured_regex_dict: Mapping[str, Any],
    last_stdout_json_dict: Mapping[str, Any] | None,
) -> dict[str, Any]:
    """Harvest structured output strictly per Spec 3.2 §3.3 four-tier priority."""
    if output_json_path.is_file():
        with contextlib.suppress(OSError, UnicodeDecodeError):
            parsed_file = _parse_json_dict_safe(output_json_path.read_text(encoding="utf-8"))
            if parsed_file is not None:
                return parsed_file
    if captured_regex_dict:
        return dict(captured_regex_dict)
    if last_stdout_json_dict is not None:
        return dict(last_stdout_json_dict)
    return {}


class _LineStreamEvaluator:
    """Incremental line parser enforcing ``abort_regex``, ``output_regex``, and JSON-line tracking."""

    def __init__(self, watch: WatchSpec) -> None:
        self._abort_patterns = tuple(re.compile(p) for p in watch.abort_regex)
        self._output_patterns = tuple(re.compile(p) for p in watch.output_regex)
        self._pending = bytearray()
        self.captured_regex: dict[str, Any] = {}
        self.last_stdout_json: dict[str, Any] | None = None
        self.abort_matched_line: str | None = None

    def feed_bytes(self, chunk: bytes) -> bool:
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


def _record_chunk(ctx: StreamPipeContext, chunk: bytes) -> bool:
    """Write ``chunk`` to ``log_file`` and return True if ``abort_regex`` matched."""
    ctx.log_file.write(chunk)
    ctx.log_file.flush()
    return ctx.evaluator.feed_bytes(chunk)


def _note_heartbeat_failure(job_id: str, log_file: BinaryIO | None, exc: OSError) -> None:
    """Say once in a while in the job's log that the heartbeat is not being written; not on every tick."""
    now = time.monotonic()
    if now - _hb_failure_noted.get(job_id, 0.0) < _HB_FAILURE_NOTE_SECONDS:
        return
    _hb_failure_noted[job_id] = now
    with contextlib.suppress(OSError, ValueError):
        log_file.write(f"\n[grove] heartbeat could not be written ({exc.strerror or exc}); retrying\n".encode())
        log_file.flush()


def write_heartbeat_safely(hb: HeartbeatContext, log_file: BinaryIO | None = None) -> None:
    """Write the heartbeat; a write that fails is noted in the log and tried again at the next tick.

    It is not fatal. The engine declares a job lost only once it has confirmed the wrapper is gone, so a
    wrapper that cannot write its heartbeat for a while must go on streaming the child's output
    (2026-12-23: one died on ``os.replace`` raising ``WinError 5`` under load, and its job was lost).
    """
    try:
        write_heartbeat_ctx(hb)
    except OSError as exc:
        _note_heartbeat_failure(hb.job_id, log_file, exc)


def _check_timers_and_heartbeat(
    ctx: StreamPipeContext,
    now_mono: float,
    start_mono: float,
    last_byte_mono: float,
    last_hb_mono: float,
) -> tuple[FailReason | None, float]:
    """Check wall/idle timeouts and refresh heartbeat when due."""
    if ctx.wall_limit is not None and (now_mono - start_mono) >= ctx.wall_limit:
        return FailReason.TIMEOUT, last_hb_mono
    if ctx.idle_limit is not None and (now_mono - last_byte_mono) >= ctx.idle_limit:
        return FailReason.IDLE_TIMEOUT, last_hb_mono
    if (now_mono - last_hb_mono) >= _HEARTBEAT_INTERVAL_SECONDS:
        try:
            write_heartbeat_ctx(ctx.hb)
        except OSError as exc:
            _note_heartbeat_failure(ctx.hb.job_id, ctx.log_file, exc)
        return None, now_mono
    return None, last_hb_mono


def _drain_posix_fd(ctx: StreamPipeContext, fd: int) -> tuple[bool, bool, bool]:
    """Drain ready non-blocking bytes from ``fd``; return ``(had_bytes, eof_seen, abort_matched)``."""
    had_bytes = False
    while True:
        try:
            chunk = os.read(fd, 16384)
        except BlockingIOError:
            return had_bytes, False, False
        except OSError:
            return had_bytes, True, False
        if not chunk:
            return had_bytes, True, False
        had_bytes = True
        if _record_chunk(ctx, chunk):
            return True, False, True


def stream_posix_pipe(ctx: StreamPipeContext) -> tuple[FailReason | None, str | None]:
    """Stream child output on POSIX using non-blocking ``selectors``."""
    fd = ctx.pipe.fileno()
    os.set_blocking(fd, False)
    sel = selectors.DefaultSelector()
    sel.register(fd, selectors.EVENT_READ)

    start_mono = time.monotonic()
    last_byte_mono = start_mono
    last_hb_mono = start_mono
    child_exited_mono: float | None = None

    try:
        while True:
            if ctx.is_stopped():
                return (FailReason.KILLED, None)
            events = sel.select(timeout=_LOOP_TICK_SECONDS)
            now_mono = time.monotonic()
            eof_seen = False
            if events:
                had_bytes, eof_seen, aborted = _drain_posix_fd(ctx, fd)
                if had_bytes:
                    last_byte_mono = now_mono
                if aborted:
                    return (FailReason.MATCHED_ABORT, ctx.evaluator.abort_matched_line)
            if ctx.is_stopped():
                return (FailReason.KILLED, None)
            if eof_seen:
                return (None, None)

            if ctx.proc.poll() is not None:
                if child_exited_mono is None:
                    child_exited_mono = now_mono
                elif (now_mono - child_exited_mono) >= 0.05:
                    return (None, None)

            timed_out, last_hb_mono = _check_timers_and_heartbeat(
                ctx, now_mono, start_mono, last_byte_mono, last_hb_mono
            )
            if timed_out is not None:
                return (timed_out, None)
    finally:
        sel.close()


def _drain_windows_queue(
    ctx: StreamPipeContext,
    chunk_queue: queue.Queue[bytes | None],
    first_item: bytes | None,
) -> tuple[bool, bool]:
    """Process ``first_item`` plus queued items; return ``(eof_seen, abort_matched)``."""
    item = first_item
    while True:
        if item is None:
            return True, False
        if _record_chunk(ctx, item):
            return False, True
        try:
            item = chunk_queue.get_nowait()
        except queue.Empty:
            return False, False


def stream_windows_pipe(ctx: StreamPipeContext) -> tuple[FailReason | None, str | None]:
    """Stream child output on Windows using a background reader thread."""
    chunk_queue: queue.Queue[bytes | None] = queue.Queue()
    fd = ctx.pipe.fileno()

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

    threading.Thread(target=_reader, daemon=True).start()
    start_mono = time.monotonic()
    last_byte_mono = start_mono
    last_hb_mono = start_mono
    child_exited_mono: float | None = None

    while True:
        if ctx.is_stopped():
            return (FailReason.KILLED, None)
        try:
            item = chunk_queue.get(timeout=_LOOP_TICK_SECONDS)
            got_item = True
        except queue.Empty:
            item = None
            got_item = False

        now_mono = time.monotonic()
        if got_item:
            eof_seen, aborted = _drain_windows_queue(ctx, chunk_queue, item)
            if aborted:
                return (FailReason.MATCHED_ABORT, ctx.evaluator.abort_matched_line)
            if eof_seen:
                return (FailReason.KILLED, None) if ctx.is_stopped() else (None, None)
            last_byte_mono = now_mono

        if ctx.proc.poll() is not None:
            if child_exited_mono is None:
                child_exited_mono = now_mono
            elif (now_mono - child_exited_mono) >= 0.05 and chunk_queue.empty():
                return (None, None)

        timed_out, last_hb_mono = _check_timers_and_heartbeat(
            ctx, now_mono, start_mono, last_byte_mono, last_hb_mono
        )
        if timed_out is not None:
            return (timed_out, None)
