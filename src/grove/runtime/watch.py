"""Byte-cursor streaming long-polling monitor (`grove_watch` & `grove_wait` shared engine).

Invariants (grove-v3.md §4.1–§4.2):
- Reads `log_path` strictly from `from_offset` in raw bytes.
- Never advances `next_offset` across an incomplete line lacking `\\n` while the job is running,
  preventing torn multi-byte UTF-8 sequences or half-flushed lines across window boundaries.
- When a buffer chunk contains multiple complete lines and line `k` matches `until_regex` or
  `abort_regex`, `next_offset` points to the exact first byte of line `k + 1` so zero subsequent
  lines are ever skipped.
- Polls locally every 25–50ms (0 LLM tokens), capping single-call windows at `<= 1200s`.
"""

from __future__ import annotations

import json
import re
import time
from collections.abc import Callable
from pathlib import Path
from typing import Final

from grove.runtime._contracts import (
    JobExitReceipt,
    JobRow,
    ProcessSupervisorProtocol,
    WaitOutcome,
    WatchOutcome,
    WatchSpec,
)
from grove.spec import (
    DEFAULT_WAIT_SECONDS,
    DEFAULT_WATCH_TIMEOUT_SECONDS,
    MAX_WAIT_SECONDS,
    FailReason,
    JobStatus,
    WatchEventKind,
)

MAX_WINDOW_SECONDS: Final[float] = float(MAX_WAIT_SECONDS)
DEFAULT_POLL_INTERVAL_SECONDS: Final[float] = 0.03
_DEFAULT_MAX_TAIL_BYTES: Final[int] = 16384


def _clamp_window_seconds(window_seconds: float) -> float:
    val = float(window_seconds)
    if val <= 0.0:
        return 0.0
    return min(val, MAX_WINDOW_SECONDS)


def _clamp_poll_interval(poll_interval_seconds: float) -> float:
    val = float(poll_interval_seconds)
    if val <= 0.0:
        return 0.01
    return min(val, 0.25)


def _load_exit_receipt(exit_path_str: str) -> JobExitReceipt | None:
    if not exit_path_str:
        return None
    exit_file = Path(exit_path_str)
    if not exit_file.is_file():
        return None
    try:
        raw = json.loads(exit_file.read_text(encoding="utf-8"))
        return JobExitReceipt.from_dict(raw)
    except (OSError, ValueError, KeyError, TypeError):
        return None


def _rewrite_receipt(
    exit_path_str: str,
    receipt: JobExitReceipt,
    reason: FailReason,
    matched_line: str | None,
) -> JobExitReceipt:
    """Store ``receipt`` with another termination reason; the original comes back when that fails."""
    from grove.runtime.jobrun import atomic_write_json

    updated = JobExitReceipt(
        job_id=receipt.job_id,
        exit_code=receipt.exit_code,
        finished_at=receipt.finished_at,
        term_reason=reason,
        matched_line=matched_line if matched_line is not None else receipt.matched_line,
        output_json=receipt.output_json,
        final_offset=receipt.final_offset,
    )
    try:
        atomic_write_json(Path(exit_path_str), updated.to_dict(), fsync=False)
        return updated
    except OSError:
        return receipt


def _override_killed_receipt_reason(
    exit_path_str: str,
    reason: FailReason,
    *,
    matched_line: str | None = None,
) -> JobExitReceipt | None:
    """Record ``reason`` on a receipt that says the wrapper was killed; leave any other verdict alone."""
    receipt = _load_exit_receipt(exit_path_str)
    if receipt is None or receipt.term_reason != FailReason.KILLED:
        return receipt
    return _rewrite_receipt(exit_path_str, receipt, reason, matched_line)


def _await_receipt(
    exit_path_str: str,
    reason: FailReason,
    *,
    matched_line: str | None = None,
) -> JobExitReceipt | None:
    """Wait briefly for the receipt of a job that has just been terminated, then record ``reason`` on it.

    The wrapper cannot know why its child died. On Windows it is terminated last and may record the
    child's death as a plain exit just before it goes; on POSIX it is signalled and writes ``killed``.
    Either way the watcher ended the job and knows the reason, so its record stands.
    """
    deadline = time.monotonic() + 1.0
    while True:
        receipt = _load_exit_receipt(exit_path_str)
        if receipt is not None:
            if receipt.term_reason == reason and (matched_line is None or receipt.matched_line == matched_line):
                return receipt
            return _rewrite_receipt(exit_path_str, receipt, reason, matched_line)
        if time.monotonic() >= deadline:
            return None
        time.sleep(0.01)


def _parse_job_watch_spec(job: JobRow) -> WatchSpec:
    if job.watch_json:
        try:
            parsed = json.loads(job.watch_json)
            if isinstance(parsed, dict):
                return WatchSpec.from_mapping(parsed)
        except (ValueError, TypeError):
            pass
    return WatchSpec()


def _resolve_effective_watch(job: JobRow, watch: WatchSpec | None) -> WatchSpec:
    job_spec = _parse_job_watch_spec(job)
    if watch is None:
        return job_spec

    merged_abort = tuple(dict.fromkeys((*job_spec.abort_regex, *watch.abort_regex)))
    merged_until = watch.until_regex if watch.until_regex else job_spec.until_regex
    merged_output = tuple(dict.fromkeys((*job_spec.output_regex, *watch.output_regex)))
    merged_idle = (
        watch.idle_timeout_seconds
        if watch.idle_timeout_seconds is not None
        else job_spec.idle_timeout_seconds
    )
    merged_timeout = (
        watch.timeout_seconds
        if watch.timeout_seconds is not None
        else job_spec.timeout_seconds
    )
    return WatchSpec(
        abort_regex=merged_abort,
        until_regex=merged_until,
        output_regex=merged_output,
        idle_timeout_seconds=merged_idle,
        timeout_seconds=merged_timeout,
    )


def _format_tail_bytes(buf: bytearray, max_tail_bytes: int) -> str:
    if not buf:
        return ""
    if len(buf) <= max_tail_bytes:
        return bytes(buf).decode("utf-8", errors="replace")
    sliced = bytes(buf[-max_tail_bytes:])
    # Align to valid UTF-8 continuation boundary so slicing never introduces a leading '\ufffd'
    drop = 0
    while drop < min(4, len(sliced)) and (sliced[drop] & 0xC0) == 0x80:
        drop += 1
    return sliced[drop:].decode("utf-8", errors="replace")


def _await_or_terminate_on_fail_match(
    job: JobRow,
    supervisor: ProcessSupervisorProtocol | None,
    *,
    matched_line: str,
    jobrun_owns_abort: bool,
) -> JobExitReceipt | None:
    """Settle `.exit.json` and ensure `term_reason=MATCHED_ABORT` + `matched_line` are persisted."""
    if jobrun_owns_abort:
        wait_deadline = time.monotonic() + 0.15
        while time.monotonic() < wait_deadline:
            receipt = _load_exit_receipt(job.exit_path)
            if receipt is not None:
                return _override_killed_receipt_reason(
                    job.exit_path,
                    FailReason.MATCHED_ABORT,
                    matched_line=matched_line,
                )
            time.sleep(0.005)

    if supervisor is None:
        return _override_killed_receipt_reason(job.exit_path, FailReason.MATCHED_ABORT, matched_line=matched_line)

    supervisor.terminate_job(job, grace_seconds=0.05)
    return _await_receipt(job.exit_path, FailReason.MATCHED_ABORT, matched_line=matched_line)


def watch_job(
    job: JobRow,
    *,
    from_offset: int = 0,
    watch: WatchSpec | None = None,
    window_seconds: float = float(DEFAULT_WATCH_TIMEOUT_SECONDS),
    poll_interval_seconds: float = DEFAULT_POLL_INTERVAL_SECONDS,
    supervisor: ProcessSupervisorProtocol | None = None,
    max_tail_bytes: int = _DEFAULT_MAX_TAIL_BYTES,
) -> WatchOutcome:
    """Block locally watching `job.log_path` from byte cursor `from_offset` until match, exit, or window."""
    if isinstance(from_offset, bool) or not isinstance(from_offset, int) or from_offset < 0:
        raise ValueError(f"from_offset must be an integer >= 0, got {from_offset!r}")

    effective_window = _clamp_window_seconds(window_seconds)
    poll_step = _clamp_poll_interval(poll_interval_seconds)
    job_spec = _parse_job_watch_spec(job)
    spec = _resolve_effective_watch(job, watch)

    job_abort_patterns = tuple(re.compile(p) for p in job_spec.abort_regex)
    abort_patterns = tuple(re.compile(p) for p in spec.abort_regex)
    until_patterns = tuple(re.compile(p) for p in spec.until_regex)

    log_file = Path(job.log_path) if job.log_path else None
    cursor = from_offset
    consumed_bytes = bytearray()

    start_mono = time.monotonic()
    window_deadline = start_mono + effective_window
    last_growth_mono = start_mono
    last_seen_size = cursor
    last_liveness_check_mono = start_mono
    terminal_dead_job: JobRow | None = None

    if log_file is not None and log_file.is_file():
        try:
            last_seen_size = log_file.stat().st_size
        except OSError:
            last_seen_size = cursor

    while True:
        # Check exit receipt BEFORE reading log_path so happens-before ordering guarantees
        # we read 100% of flushed log bytes written prior to atomic `.exit.json` creation.
        receipt = _load_exit_receipt(job.exit_path)
        job_is_eof = receipt is not None or terminal_dead_job is not None

        raw_chunk = b""
        if log_file is not None and log_file.is_file():
            try:
                current_size = log_file.stat().st_size
                if current_size > last_seen_size:
                    last_seen_size = current_size
                    last_growth_mono = time.monotonic()
                if current_size > cursor:
                    with open(log_file, "rb") as handle:
                        handle.seek(cursor)
                        raw_chunk = handle.read()
            except OSError:
                raw_chunk = b""

        if raw_chunk:
            pos = 0
            chunk_len = len(raw_chunk)
            while True:
                nl_idx = raw_chunk.find(b"\n", pos)
                if nl_idx == -1:
                    break
                line_bytes = raw_chunk[pos : nl_idx + 1]
                next_line_offset = cursor + (nl_idx - pos) + 1
                pos = nl_idx + 1

                consumed_bytes.extend(line_bytes)
                cursor = next_line_offset
                line_text = line_bytes.rstrip(b"\r\n").decode("utf-8", errors="replace")

                for abort_pat in abort_patterns:
                    if abort_pat.search(line_text) is not None:
                        owns_abort = any(jp.search(line_text) is not None for jp in job_abort_patterns)
                        settled = receipt or _await_or_terminate_on_fail_match(
                            job,
                            supervisor,
                            matched_line=line_text,
                            jobrun_owns_abort=owns_abort,
                        )
                        return WatchOutcome(
                            job_id=job.job_id,
                            event=WatchEventKind.FAIL_MATCHED,
                            terminal=True,
                            next_offset=cursor,
                            log_tail=_format_tail_bytes(consumed_bytes, max_tail_bytes),
                            matched_line=line_text,
                            exit_code=settled.exit_code if settled is not None else None,
                        )

                for until_pat in until_patterns:
                    if until_pat.search(line_text) is not None:
                        return WatchOutcome(
                            job_id=job.job_id,
                            event=WatchEventKind.UNTIL_MATCHED,
                            terminal=False,
                            next_offset=cursor,
                            log_tail=_format_tail_bytes(consumed_bytes, max_tail_bytes),
                            matched_line=line_text,
                        )

            # Consume unterminated trailing bytes ONLY when the job has already reached terminal EOF
            if job_is_eof and pos < chunk_len:
                trailing_bytes = raw_chunk[pos:chunk_len]
                consumed_bytes.extend(trailing_bytes)
                cursor += len(trailing_bytes)
                trailing_text = trailing_bytes.rstrip(b"\r\n").decode("utf-8", errors="replace")

                for abort_pat in abort_patterns:
                    if abort_pat.search(trailing_text) is not None:
                        settled_eof = _override_killed_receipt_reason(
                            job.exit_path,
                            FailReason.MATCHED_ABORT,
                            matched_line=trailing_text,
                        ) or receipt
                        return WatchOutcome(
                            job_id=job.job_id,
                            event=WatchEventKind.FAIL_MATCHED,
                            terminal=True,
                            next_offset=cursor,
                            log_tail=_format_tail_bytes(consumed_bytes, max_tail_bytes),
                            matched_line=trailing_text,
                            exit_code=settled_eof.exit_code if settled_eof is not None else None,
                        )

                for until_pat in until_patterns:
                    if until_pat.search(trailing_text) is not None:
                        return WatchOutcome(
                            job_id=job.job_id,
                            event=WatchEventKind.UNTIL_MATCHED,
                            terminal=False,
                            next_offset=cursor,
                            log_tail=_format_tail_bytes(consumed_bytes, max_tail_bytes),
                            matched_line=trailing_text,
                        )

        if receipt is not None:
            tail_str = _format_tail_bytes(consumed_bytes, max_tail_bytes)
            if receipt.term_reason == FailReason.MATCHED_ABORT:
                return WatchOutcome(
                    job_id=job.job_id,
                    event=WatchEventKind.FAIL_MATCHED,
                    terminal=True,
                    next_offset=cursor,
                    log_tail=tail_str,
                    matched_line=receipt.matched_line,
                    exit_code=receipt.exit_code,
                )
            if receipt.term_reason == FailReason.IDLE_TIMEOUT:
                return WatchOutcome(
                    job_id=job.job_id,
                    event=WatchEventKind.IDLE_TIMEOUT,
                    terminal=True,
                    next_offset=cursor,
                    log_tail=tail_str,
                    exit_code=receipt.exit_code,
                )
            if receipt.term_reason == FailReason.TIMEOUT:
                return WatchOutcome(
                    job_id=job.job_id,
                    event=WatchEventKind.TIMEOUT,
                    terminal=True,
                    next_offset=cursor,
                    log_tail=tail_str,
                    exit_code=receipt.exit_code,
                )
            if receipt.term_reason == FailReason.KILLED:
                return WatchOutcome(
                    job_id=job.job_id,
                    event=WatchEventKind.KILLED,
                    terminal=True,
                    next_offset=cursor,
                    log_tail=tail_str,
                    exit_code=receipt.exit_code,
                )
            return WatchOutcome(
                job_id=job.job_id,
                event=WatchEventKind.EXITED,
                terminal=True,
                next_offset=cursor,
                log_tail=tail_str,
                exit_code=receipt.exit_code,
            )

        if terminal_dead_job is not None:
            tail_str = _format_tail_bytes(consumed_bytes, max_tail_bytes)
            if terminal_dead_job.status == JobStatus.KILLED:
                return WatchOutcome(
                    job_id=job.job_id,
                    event=WatchEventKind.KILLED,
                    terminal=True,
                    next_offset=cursor,
                    log_tail=tail_str,
                    exit_code=terminal_dead_job.exit_code,
                )
            return WatchOutcome(
                job_id=job.job_id,
                event=WatchEventKind.EXITED,
                terminal=True,
                next_offset=cursor,
                log_tail=tail_str,
                exit_code=-1,
            )

        now_mono = time.monotonic()

        # Dynamic watch-side idle_timeout / wall timeout enforcement
        if spec.idle_timeout_seconds is not None:
            # Give jobrun 0.25s headroom when jobrun itself owns the same idle_timeout_seconds
            idle_grace = (
                0.25
                if (
                    job_spec.idle_timeout_seconds is not None
                    and job_spec.idle_timeout_seconds <= spec.idle_timeout_seconds
                )
                else 0.0
            )
            if (now_mono - last_growth_mono) >= (spec.idle_timeout_seconds + idle_grace):
                settled_idle = _load_exit_receipt(job.exit_path)
                if settled_idle is None and supervisor is not None:
                    supervisor.terminate_job(job, grace_seconds=0.1)
                    settled_idle = _await_receipt(job.exit_path, FailReason.IDLE_TIMEOUT)
                return WatchOutcome(
                    job_id=job.job_id,
                    event=WatchEventKind.IDLE_TIMEOUT,
                    terminal=True,
                    next_offset=cursor,
                    log_tail=_format_tail_bytes(consumed_bytes, max_tail_bytes),
                    exit_code=settled_idle.exit_code if settled_idle is not None else None,
                )

        wall_limit = spec.timeout_seconds if spec.timeout_seconds is not None else job.timeout_seconds
        if wall_limit is not None:
            jobrun_wall = (
                job_spec.timeout_seconds if job_spec.timeout_seconds is not None else job.timeout_seconds
            )
            wall_grace = 0.25 if (jobrun_wall is not None and jobrun_wall <= wall_limit) else 0.0
            elapsed_wall = (time.time() - job.started_at) if job.started_at > 0 else (now_mono - start_mono)
            if elapsed_wall >= (wall_limit + wall_grace):
                settled_to = _load_exit_receipt(job.exit_path)
                if settled_to is None and supervisor is not None:
                    supervisor.terminate_job(job, grace_seconds=0.1)
                    settled_to = _await_receipt(job.exit_path, FailReason.TIMEOUT)
                return WatchOutcome(
                    job_id=job.job_id,
                    event=WatchEventKind.TIMEOUT,
                    terminal=True,
                    next_offset=cursor,
                    log_tail=_format_tail_bytes(consumed_bytes, max_tail_bytes),
                    exit_code=settled_to.exit_code if settled_to is not None else None,
                )

        # Periodically verify wrapper process liveness so an abrupt crash (`LOST`) never stalls the window.
        # On terminal detection (`LOST`, `KILLED`, or late `.exit.json`), loop back once so the top-of-loop
        # reader drains 100% of remaining + unterminated trailing log bytes before returning!
        if supervisor is not None and (now_mono - last_liveness_check_mono) >= 0.20:
            last_liveness_check_mono = now_mono
            inspected = supervisor.inspect_job(job)
            if _load_exit_receipt(job.exit_path) is not None:
                continue
            if inspected.status in (JobStatus.LOST, JobStatus.KILLED):
                terminal_dead_job = inspected
                continue

        if now_mono >= window_deadline:
            return WatchOutcome(
                job_id=job.job_id,
                event=WatchEventKind.WINDOW_TIMEOUT,
                terminal=False,
                next_offset=cursor,
                log_tail=_format_tail_bytes(consumed_bytes, max_tail_bytes),
            )

        sleep_for = min(poll_step, max(0.001, window_deadline - now_mono))
        time.sleep(sleep_for)


def wait_for_predicate(
    predicate: Callable[[], bool],
    *,
    window_seconds: float = float(DEFAULT_WAIT_SECONDS),
    poll_interval_seconds: float = DEFAULT_POLL_INTERVAL_SECONDS,
    instruction: str | None = None,
) -> WaitOutcome:
    """Block locally until `predicate()` returns True or `window_seconds` (`<= 1200s`) elapses."""
    effective_window = _clamp_window_seconds(window_seconds)
    poll_step = _clamp_poll_interval(poll_interval_seconds)
    deadline = time.monotonic() + effective_window

    while True:
        if predicate():
            return WaitOutcome(changed=True, terminal=True)

        now_mono = time.monotonic()
        if now_mono >= deadline:
            return WaitOutcome(changed=False, terminal=False, instruction=instruction)

        sleep_for = min(poll_step, max(0.001, deadline - now_mono))
        time.sleep(sleep_for)


__all__ = [
    "DEFAULT_POLL_INTERVAL_SECONDS",
    "MAX_WINDOW_SECONDS",
    "wait_for_predicate",
    "watch_job",
]
