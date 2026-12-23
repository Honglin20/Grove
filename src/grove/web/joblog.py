"""What a job printed, read from its log once per state of the file
(``docs/status/2026-12-23-node-page-work-order.md`` §4.7).

A page asks again every few seconds and a run page asks for every job at once, so a log is read and parsed only
when its size or its modification time changed since the last time it was asked for. The curves of a whole log,
which a task page shows, are read in steps: what the log printed since it was read last is all that is parsed.
"""

from __future__ import annotations

import os
from collections import OrderedDict
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Final

from grove.runtime.progress import LINE_END_RE, parse_progress
from grove.spec import convert_metric_value
from grove.web.files import TERMINAL_CODES_RE, clip, mapping, safe_json_loads

# How much of the end of a log is read to say how far along a job is and what it printed last
TAIL_BYTES: Final[int] = 64 * 1024

# A log longer than this has its curves read from its end only (about two seconds' parsing under load, once);
# more than this printed between two readings starts the curves over, from the end
WHOLE_BYTES: Final[int] = 4 * 1024 * 1024

# How many points of one curve are kept across the readings: past it, every other point of what was read before
# is let go, so that a long log stays a picture of all of it
KEEP_POINTS: Final[int] = 20000

# How many bytes before the point a log was read up to are remembered, to know a log that was written over
ANCHOR_BYTES: Final[int] = 64

# How many readings, and curves read in steps, are kept
CACHE_SIZE: Final[int] = 256
STATE_SIZE: Final[int] = 64

# How much of its last line an activity sentence carries
TAIL_CHARS: Final[int] = 160


@dataclass(frozen=True)
class JobOutput:
    """What a job's log says: its last line that says something, how far along the job is, its metric curves
    (``grove.runtime.progress.parse_progress``), and when it last wrote."""

    tail: str
    progress: dict[str, Any] | None
    series: dict[str, dict[str, Any]]
    at: float | None


@dataclass(frozen=True)
class _Curves:
    """A log's curves, progress and last line as they were up to ``offset`` bytes of the file at ``place``
    (its device and inode): what the log prints after that is all that is read next time.

    ``anchor`` is what stood right before ``offset``: a log that was cut and written over since is known by it
    no longer being there, and is read from its start.
    """

    offset: int
    place: tuple[int, int]
    anchor: bytes
    series: dict[str, dict[str, Any]]
    progress: dict[str, Any] | None
    tail: str


def _nothing() -> JobOutput:
    return JobOutput("", None, {}, None)


# ``(path, size, mtime, whole, final, patterns)``: one entry per state of a log, the least recently asked first
_read: OrderedDict[tuple[str, int, int, bool, bool, tuple[str, ...]], JobOutput] = OrderedDict()

# ``(path, patterns)``: what was read of a log so far, for the readings in steps
_curves: OrderedDict[tuple[str, tuple[str, ...]], _Curves] = OrderedDict()


def _text(raw: bytes) -> str:
    return TERMINAL_CODES_RE.sub("", raw.decode("utf-8", errors="replace"))


def _read_from(path: Path, start: int, size: int, *, aligned: bool = False) -> tuple[bytes, int]:
    """The bytes of a log from ``start`` to its end: ``(bytes, where they start)``. A ``start`` that may be in
    the middle of a line (the beginning of a log's end) is moved past the first line end; an ``aligned`` one
    is where a line of the log starts."""
    start = min(max(0, start), size)
    with path.open("rb") as handle:
        handle.seek(start)
        raw = handle.read()
    if start > 0 and not aligned:
        ends = [found for found in (raw.find(b"\n"), raw.find(b"\r")) if found >= 0]
        skip = min(ends) + 1 if ends else len(raw)
        raw, start = raw[skip:], start + skip
    return raw, start


def _ended_lines(raw: bytes) -> bytes:
    """The lines of ``raw`` that are ended: a line a job is still writing says less than it will."""
    return raw[: max(raw.rfind(b"\n"), raw.rfind(b"\r")) + 1]


def _last_line(text: str) -> str:
    lines = [line.strip() for line in LINE_END_RE.split(text) if line.strip()]
    return clip(lines[-1], TAIL_CHARS) if lines else ""


def _converted(value: float, unit: str, into: str) -> float:
    """``value`` of ``unit`` in ``into`` where the two are units of one dimension, else as it is."""
    found = convert_metric_value(value, unit, into)
    return float(found) if found is not None else value


def _merged(curves: Mapping[str, Mapping[str, Any]], printed: Mapping[str, Mapping[str, Any]]) -> dict[str, Any]:
    """The curves read before with what was printed since added on.

    A curve whose x is the number of its prints goes on counting; one printed in another unit than before is
    converted into the unit it was in. Nothing given is changed: what was read before stays as it was handed out.
    """
    out = {name: dict(entry) for name, entry in curves.items()}
    for name, entry in printed.items():
        held = out.get(name)
        points = [[float(x), float(y)] for x, y in entry["points"]]
        if held is None:
            out[name] = {**entry, "points": points}
            continue
        if entry.get("x") != "step":
            shift = float(held.get("count") or 0)
            points = [[x + shift, y] for x, y in points]
        unit, before_unit = entry.get("unit"), held.get("unit")
        if unit and before_unit and unit != before_unit:
            points = [[x, _converted(y, str(unit), str(before_unit))] for x, y in points]
        before = held["points"]
        while len(before) + len(points) > KEEP_POINTS and len(before) > 1:
            before = before[::2]
        out[name] = {
            **held,
            "points": [*before, *points],
            "count": int(held.get("count") or len(before)) + int(entry.get("count") or len(points)),
        }
    return out


def _keep(ordered: OrderedDict[Any, Any], key: Any, value: Any, limit: int) -> None:
    """Remember the reading of ``key`` as the most recent one, letting go of the least recent past ``limit``."""
    ordered[key] = value
    ordered.move_to_end(key)
    while len(ordered) > limit:
        ordered.popitem(last=False)


def _anchor_is_there(path: Path, offset: int, anchor: bytes) -> bool:
    """Whether the bytes remembered from right before ``offset`` are still there: a log that was cut and written
    over since, longer than it was, is not known by its size."""
    try:
        with path.open("rb") as handle:
            handle.seek(offset - len(anchor))
            return handle.read(len(anchor)) == anchor
    except OSError:
        return False


def _read_curves(path: Path, stat: os.stat_result, patterns: Sequence[str], *, final: bool) -> _Curves:
    """The curves of the whole log: read up to where they were read last, then what came after."""
    key = (str(path), patterns)
    held = _curves.get(key)
    size = stat.st_size
    place = (stat.st_dev, stat.st_ino)
    same = held is not None and held.place == place and size >= held.offset
    start = held.offset if same else size - WHOLE_BYTES
    # More was printed since than is read at once, or the log was cut and written over: the curves start over
    if size - start > WHOLE_BYTES or (same and not _anchor_is_there(path, held.offset, held.anchor)):
        same, start = False, size - WHOLE_BYTES
    # Where the curves were read up to is the start of a line; the end of a long log is read from its first whole line
    raw, start = _read_from(path, start, size, aligned=same)
    ended = raw if final else _ended_lines(raw)
    parsed = parse_progress(_text(ended), patterns)
    tail = _last_line(_text(raw)) or (held.tail if same else "")
    progress = parsed["progress"] or (held.progress if same else None)
    curves = _merged(held.series if same else {}, parsed["series"])
    anchor = ((held.anchor if same else b"") + ended)[-ANCHOR_BYTES:]
    state = _Curves(start + len(ended), place, anchor, curves, progress, tail)
    _keep(_curves, key, state, STATE_SIZE)
    return state


def read_job_output(
    path: Path | str | None, metrics_regex: Sequence[str] = (), *, whole: bool = False, final: bool = False
) -> JobOutput:
    """What the log at ``path`` says, with the declared ``metrics_regex`` read first.

    Without ``whole`` only the end of the log is read: enough for how far along the job is and what it printed
    last. With ``whole`` the curves are those of the whole log (its last ``WHOLE_BYTES`` at the most). The last
    line is not read until it is ended, unless ``final`` says the job is over and it will not be. A log that is
    not there says nothing.
    """
    if not path:
        return _nothing()
    try:
        found = Path(path).stat()
    except OSError:
        return _nothing()
    patterns = tuple(str(pattern) for pattern in metrics_regex or ())
    key = (str(path), found.st_size, found.st_mtime_ns, whole, final, patterns)
    known = _read.get(key)
    if known is not None:
        _read.move_to_end(key)
        return known
    try:
        if whole:
            curves = _read_curves(Path(path), found, patterns, final=final)
            out = JobOutput(curves.tail, curves.progress, curves.series, found.st_mtime)
        else:
            raw, _ = _read_from(Path(path), found.st_size - TAIL_BYTES, found.st_size)
            parsed = parse_progress(_text(raw if final else _ended_lines(raw)), patterns)
            out = JobOutput(_last_line(_text(raw)), parsed["progress"], parsed["series"], found.st_mtime)
    except OSError:
        return _nothing()
    _keep(_read, key, out, CACHE_SIZE)
    return out


def log_path_of(task_row: Mapping[str, Any], run_dir: Path) -> Path:
    """The log of a task's job: where its row says, else the usual place in the run directory."""
    named = str(task_row.get("log_path") or "").strip()
    return Path(named) if named else run_dir / "tasks" / str(task_row.get("task_id") or "") / "job.log"


def metrics_regex_of(task_row: Mapping[str, Any]) -> tuple[str, ...]:
    """The metric patterns a task's watch declared (``WatchSpec.metrics_regex``), if any."""
    raw = mapping(safe_json_loads(task_row.get("watch_json"), {})).get("metrics_regex")
    if isinstance(raw, str):
        return (raw,)
    return tuple(str(pattern) for pattern in (raw or ())) if isinstance(raw, Sequence) else ()


def task_output(task_row: Mapping[str, Any], run_dir: Path) -> JobOutput:
    """What the job of a task printed last, read with the patterns its watch declared."""
    return read_job_output(log_path_of(task_row, run_dir), metrics_regex_of(task_row))


def forget_job_outputs() -> None:
    """Empty what was read: for a test that starts over, and for nothing else."""
    _read.clear()
    _curves.clear()


__all__ = [
    "ANCHOR_BYTES",
    "CACHE_SIZE",
    "KEEP_POINTS",
    "TAIL_BYTES",
    "WHOLE_BYTES",
    "JobOutput",
    "forget_job_outputs",
    "log_path_of",
    "metrics_regex_of",
    "read_job_output",
    "task_output",
]
