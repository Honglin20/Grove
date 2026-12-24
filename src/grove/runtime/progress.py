"""Progress and metric curves read from what a job prints
(``docs/status/2026-12-23-node-page-work-order.md`` §4.7).

    parse_progress(text, patterns=None) -> {"progress": {...} | None, "series": {name: {"unit", "points", ...}}}

Nothing here knows a field. What is read without a declaration is plain syntax only: ``name=value`` or
``name: value`` for any name, a line that is only a percentage, a line that is only ``done/total``. Everything
else a job prints is declared (``grove.runtime.patterns``) and read first; what a declaration read is not read
again by the plain syntax. A carriage return counts as a line end, so a bar that redraws one line leaves only
its last state.
"""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from typing import Any, Final

from grove.runtime.patterns import OutputPatterns, Pattern, fill_placeholders
from grove.spec import METRIC_UNITS, convert_metric_value, split_metric_key

# How many points of one curve are kept: the latest ones (a panel takes 2000 points at the most)
SERIES_POINT_CAP: Final[int] = 2000

# How much of a line a declaration is read in. A progress statement or a reading is short; a line that is neither
# (a table row, a JSON document on one line) is walked by each of its wildcards, at a cost that grows with the
# square of the line's length. The plain syntax is read in the whole line
DECLARED_LINE_CHARS: Final[int] = 2048

# What an item reads that says how far along a job is
_STATED: Final[frozenset[str]] = frozenset({"done", "total", "percent", "label"})

LINE_END_RE: Final[re.Pattern[str]] = re.compile(r"\r\n|\r|\n")

# Lines that say only how far along things are
_BARE_PERCENT_RE: Final[re.Pattern[str]] = re.compile(r"\s*(?P<percent>\d{1,3})\s*%\s*")
_BARE_RATIO_RE: Final[re.Pattern[str]] = re.compile(r"\s*(?P<done>\d[\d,]*)\s*/\s*(?P<total>\d[\d,]*)\s*")

_NUMBER: Final[str] = r"[+\-]?\d+(?:\.\d+)?(?:[eE][+\-]?\d+)?"

# The units a name may end with (``latency_us=675.2``) or a value may carry (``score=98.7%``)
_UNIT_SUFFIXES: Final[str] = "|".join(sorted(METRIC_UNITS, key=len, reverse=True))

# ``name=value`` or ``name: value``: the name is one or two words; the value may carry a unit. What stands after
# the reading is the end of the line, a sign, or another reading (``INFO: 7 files`` says how many files, not a
# reading of ``info``)
_AFTER_VALUE: Final[str] = r"(?=\s*$|\s*[^\w\s]|\s+[\w\-]+(?:[ \-][\w\-]+)?[\s_\-]*[=:])"

_PLAIN_METRIC_RE: Final[re.Pattern[str]] = re.compile(
    r"(?<![\w./])"
    r"(?P<name>[^\W\d]\w*(?:[ \-][^\W\d]\w*)?)"
    r"[\s_\-]*(?:=|:)\s*"
    r"(?P<value>" + _NUMBER + r")"
    r"(?P<unit>%|" + _UNIT_SUFFIXES + r")?(?![\w%])(?!\.\w)"
    r"(?!(?:,\d{3})+\b)" + _AFTER_VALUE,
    re.IGNORECASE,
)

_UNIT_ALIASES: Final[dict[str, str]] = {"%": "pct", "usec": "us", "µs": "us", "sec": "s", "percent": "pct"}

_EMPTY: Final[OutputPatterns] = OutputPatterns()


def output_lines(text: str) -> list[str]:
    """The lines of what a job printed, a carriage return counting as a line end, without the empty ones."""
    return [line for line in LINE_END_RE.split(text or "") if line.strip()]


def _count(raw: Any) -> int | None:
    try:
        return int(str(raw).replace(",", ""))
    except (TypeError, ValueError):
        return None


def _number(raw: Any) -> float | None:
    try:
        return float(raw)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return None


def _unit(raw: str | None) -> str | None:
    text = (raw or "").strip().lower()
    return _UNIT_ALIASES.get(text, text) or None


def _add_point(entry: dict[str, Any], x: float, value: float, unit: str | None) -> None:
    """One point of a series, in the unit the series is in where the two units are of one dimension."""
    if unit and not entry["unit"]:
        entry["unit"] = unit
    elif unit and entry["unit"] and unit != entry["unit"]:
        converted = convert_metric_value(value, unit, entry["unit"])
        if converted is not None:
            value = converted
    entry["points"].append([x, value])


def _progress(done: int | None, total: int | None, percent: float | None, label: str) -> dict[str, Any]:
    if total and done is not None:
        percent = round(done / total * 100.0) if percent is None else percent
    return {"done": done, "total": total, "percent": percent, "label": label}


def _as_patterns(patterns: OutputPatterns | Sequence[str] | None) -> OutputPatterns:
    """The declarations read with: a sequence of regular expressions is what a task's watch declared."""
    if isinstance(patterns, OutputPatterns):
        return patterns
    return _EMPTY.with_regexes(patterns or ())


def _plain_progress(lines: Sequence[str], stated: set[int]) -> dict[str, Any] | None:
    """What the last line says that is only a percentage or only ``done/total``, among the lines no declaration
    stated progress in."""
    for line_no in range(len(lines) - 1, -1, -1):
        if line_no in stated:
            continue
        line = lines[line_no]
        bare = _BARE_PERCENT_RE.fullmatch(line)
        if bare:
            return _progress(None, None, int(bare.group("percent")), f"{bare.group('percent')}%")
        ratio = _BARE_RATIO_RE.fullmatch(line)
        if ratio:
            done, total = _count(ratio.group("done")), _count(ratio.group("total"))
            return _progress(done, total, None, f"{ratio.group('done')}/{ratio.group('total')}")
    return None


def _said(item: Pattern, groups: Mapping[str, Any]) -> str:
    """What the progress bar says for one declared item: the item's own ``label`` with what was read put in it;
    else the template's lead words, what the job calls its stage (``{label}``), and the numbers as printed."""
    if item.label:
        return fill_placeholders(item.label, groups).strip()
    done, total, percent = groups.get("done"), groups.get("total"), groups.get("percent")
    if done not in (None, "") and total not in (None, ""):
        body = f"{done}/{total}"
    elif percent not in (None, ""):
        body = f"{percent}%"
    else:
        body = str(done if done not in (None, "") else total or "").replace(",", "")
    words = [item.lead, str(groups.get("label") or "").strip(), body]
    return " ".join(word for word in words if word)


def _states(groups: Mapping[str, Any]) -> bool:
    """Whether a match says anything of how far along a job is: what ``_stated`` returns ``None`` without."""
    done, total, percent = groups.get("done"), groups.get("total"), groups.get("percent")
    return (
        (done is not None and _count(done) is not None)
        or (total is not None and _count(total) is not None)
        or (percent is not None and _number(percent) is not None)
        or bool(str(groups.get("label") or "").strip())
    )


def _stated(item: Pattern, groups: Mapping[str, Any]) -> dict[str, Any] | None:
    """What one declared item read of how far along a job is in the line it matched; ``None`` where it read none."""
    done, total = _count(groups.get("done")), _count(groups.get("total"))
    percent = _number(groups.get("percent"))
    # A percentage printed as a whole number is kept as one
    if percent is not None and percent.is_integer():
        percent = int(percent)
    if done is None and total is None and percent is None and not str(groups.get("label") or "").strip():
        return None
    if done is not None:
        done = max(0, done + item.offset)
    progress = _progress(done, total, percent, "")
    progress["label"] = _said(item, groups)
    return progress


def _series_name(item: Pattern, groups: Mapping[str, Any], number: int) -> str:
    """The curve a declared reading belongs to: the name the item fixes, else the one it read (with the part of
    the run it was read in, where a regular expression names one), else the item's number."""
    if item.name:
        return item.name.lower()
    named = str(groups.get("name") or "").strip().lower()
    split = str(groups.get("split") or "").strip().lower()
    if named and split:
        return f"{split} {named}"
    return named or f"指标 {number}"


def _declared(
    lines: Sequence[str], patterns: OutputPatterns
) -> tuple[dict[str, Any] | None, dict[str, dict[str, Any]], dict[int, list[tuple[int, int]]], set[int]]:
    """``(progress, series, what was read where, the lines progress was stated in)`` from the declared items, in
    the order declared. What an item read is ``(start, end)`` in its line, so the plain syntax leaves it alone.
    The progress is the last one stated, and in one line the first item's."""
    progress: dict[str, Any] | None = None
    last: tuple[Pattern, Mapping[str, Any]] | None = None
    progress_line = -1
    found: dict[str, dict[str, Any]] = {}
    taken: dict[int, list[tuple[int, int]]] = {}
    stated: set[int] = set()
    # A curve no name was given is called by its item's number: the metric items count from one, then the
    # progress items that read values too
    numbers = {id(item): number for number, item in enumerate((*patterns.metrics, *patterns.progress), 1)}
    items = (*patterns.progress, *patterns.metrics)
    for line_no, line in enumerate(lines):
        head = line[:DECLARED_LINE_CHARS]
        lowered = head.lower()
        for item in items:
            # A template's own words are in every line it reads: a line that lacks one is not searched
            for word in item.must:
                if word not in lowered:
                    break
            else:
                for match in item.regex.finditer(head):
                    groups = match.groupdict()
                    spans = None
                    raw = groups.get("value")
                    value = _number(raw) if raw is not None else None
                    if value is not None:
                        by_step = "step" in groups
                        name = _series_name(item, groups, numbers[id(item)])
                        entry = found.get(name)
                        if entry is None:
                            entry = {"unit": None, "points": [], "x": "step" if by_step else "index", "count": 0}
                            found[name] = entry
                        entry["count"] += 1
                        # The step a pattern names, else the number of the time this metric was printed
                        step = _number(groups.get("step")) if by_step else None
                        x = step if step is not None else float(entry["count"])
                        unit = item.unit or _unit(groups.get("unit")) or ("pct" if item.percent else None)
                        _add_point(entry, x, value, unit)
                        if item.metric:
                            entry["metric"] = item.metric
                        spans = taken.setdefault(line_no, [])
                        spans.append((match.start(), match.end()))
                    if not item.reads.isdisjoint(_STATED) and _states(groups):
                        if spans is None:
                            spans = taken.setdefault(line_no, [])
                        spans.append((match.start(), match.end()))
                        stated.add(line_no)
                        if line_no > progress_line:
                            last, progress_line = (item, groups), line_no
    for entry in found.values():
        entry["points"] = entry["points"][-SERIES_POINT_CAP:]
    # The progress is the last one stated, so it is said once, after the last line
    progress = _stated(*last) if last is not None else None
    return progress, found, taken, stated


def _plain_series(
    lines: Sequence[str], taken: Mapping[int, Sequence[tuple[int, int]]], named: frozenset[str]
) -> dict[str, dict[str, Any]]:
    """A curve for every ``name=value`` the plain syntax finds, outside what a declaration read; a metric a
    declaration named is its own."""
    found: dict[str, dict[str, Any]] = {}
    for line_no, line in enumerate(lines):
        spans = taken.get(line_no, ())
        for match in _PLAIN_METRIC_RE.finditer(line):
            if any(match.start() < end and start < match.end() for start, end in spans):
                continue
            raw = match.group("name").lower()
            # A name of one word may end in a unit (``latency_us``): the unit is the curve's
            stem, suffix = split_metric_key(raw) if " " not in raw and "-" not in raw else (raw, None)
            key = stem or raw
            if key in named:
                continue
            entry = found.setdefault(key, {"unit": None, "points": [], "x": "index", "count": 0})
            entry["count"] += 1
            _add_point(
                entry,
                float(entry["count"]),
                float(match.group("value")),
                _unit(match.group("unit") or suffix),
            )
    for entry in found.values():
        entry["points"] = entry["points"][-SERIES_POINT_CAP:]
    return found


def parse_progress(text: str, patterns: OutputPatterns | Sequence[str] | None = None) -> dict[str, Any]:
    """The progress and the metric curves a job's output states, read with what was declared (``patterns``).

    ``progress`` is ``{"done", "total", "percent", "label"}``, each ``None`` where the output does not say, or
    ``None`` as a whole when it states none. ``series`` maps a metric's name to ``{"unit", "points", "x",
    "count"}``: its unit (``None`` when none was printed), its points ``[[x, y], …]`` of which the last
    ``SERIES_POINT_CAP`` are kept, whether ``x`` is the step a pattern names (``"step"``) or the number of the
    time the metric was printed (``"index"``), and how many times it was printed. ``patterns`` is what a run
    declared (``grove.runtime.patterns.OutputPatterns``), or the regular expressions a task's watch declared.
    """
    lines = output_lines(text)
    progress, declared, taken, stated = _declared(lines, _as_patterns(patterns))
    # A curve a declaration names comes before the ones the plain syntax reads
    series = {**declared, **_plain_series(lines, taken, frozenset(declared))}
    return {"progress": progress if progress is not None else _plain_progress(lines, stated), "series": series}


__all__ = [
    "DECLARED_LINE_CHARS",
    "LINE_END_RE",
    "SERIES_POINT_CAP",
    "output_lines",
    "parse_progress",
]
