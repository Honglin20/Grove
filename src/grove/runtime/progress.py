"""Progress and metric curves read from what a job prints
(``docs/status/2026-12-23-node-page-work-order.md`` §4.7).

    parse_progress(text, metrics_regex=()) -> {"progress": {...} | None, "series": {name: {"unit", "points", ...}}}

Nothing here knows a method. The patterns built in are the ones training and evaluation scripts write on their
own (a tqdm bar, Keras-style epochs, ``step 450/1000``, a line that is only a percentage, ``name=value``); a
method or a person declares the rest with regular expressions. A declared pattern is read first, and what it
read is not read again by the built-in ones; a metric it names is theirs alone. A carriage return counts as a
line end, so a bar that redraws one line leaves only its last state.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from typing import Any, Final

from grove.spec import METRIC_UNITS, convert_metric_value

# How many points of one curve are kept: the latest ones (a panel takes 2000 points at the most)
SERIES_POINT_CAP: Final[int] = 2000

# Metric names read without a declaration, as they are written before ``=`` or ``:``
BUILTIN_METRICS: Final[frozenset[str]] = frozenset(
    {
        "loss",
        "acc",
        "accuracy",
        "top1",
        "top5",
        "precision",
        "recall",
        "f1",
        "miou",
        "iou",
        "dice",
        "psnr",
        "ssim",
        "mae",
        "mse",
        "rmse",
        "bleu",
        "rouge",
        "wer",
        "cer",
        "reward",
        "lr",
        "grad_norm",
        "perplexity",
        "auc",
        "latency",
        "throughput",
        "fps",
    }
)

# What may stand before a metric's name and is part of which series it is: ``train acc`` and ``test acc``
SPLITS: Final[tuple[str, ...]] = ("train", "val", "test", "eval", "dev")

LINE_END_RE: Final[re.Pattern[str]] = re.compile(r"\r\n|\r|\n")

# `` 37%|███▏    | 1850/5000 [00:12<00:20, 150it/s]``: the bar tqdm redraws on one line
_TQDM_RE: Final[re.Pattern[str]] = re.compile(r"(?<!\d)(\d{1,3})%\s*\|[^|\r\n]*\|\s*(\d[\d,]*)/(\d[\d,]*)\s*\[")

# ``Epoch 2/5``, ``epoch 1/2``: the epoch that is running, so the one before it is what is done
_EPOCH_RE: Final[re.Pattern[str]] = re.compile(r"\bepoch\s+(\d+)\s*/\s*(\d+)", re.IGNORECASE)

# ``step 450/1000``, and a progress bar that starts its line: `` 450/1000 [====>...]``
_STEP_RE: Final[re.Pattern[str]] = re.compile(
    r"(?:\bstep\s+(\d[\d,]*)\s*/\s*(\d[\d,]*)(?![\d/]))|(?:^\s*(\d[\d,]*)\s*/\s*(\d[\d,]*)\s*\[)", re.IGNORECASE
)

# A line that says only how far along things are
_BARE_PERCENT_RE: Final[re.Pattern[str]] = re.compile(r"^\s*(\d{1,3})\s*%\s*$")

# The units a name may end with (``latency_us=675.2``) or a value may carry (``acc=98.7%``)
_UNIT_SUFFIXES: str = "|".join(sorted(METRIC_UNITS, key=len, reverse=True))

_METRIC_RE: Final[re.Pattern[str]] = re.compile(
    r"(?<![\w./])"
    r"(?:(?P<prefix>" + "|".join(SPLITS) + r")[\s_\-]+)?"
    r"(?P<name>" + "|".join(sorted(BUILTIN_METRICS, key=len, reverse=True)) + r")"
    r"(?:_(?P<keyunit>" + _UNIT_SUFFIXES + r"))?"
    r"[\s_\-]*(?:=|:)\s*"
    r"(?P<value>[+\-]?\d+(?:\.\d+)?(?:[eE][+\-]?\d+)?)"
    r"(?P<unit>%|" + _UNIT_SUFFIXES + r")?(?![\w%])(?!\.\w)"
    r"(?!(?:,\d{3})+\b)",
    re.IGNORECASE,
)

_UNIT_ALIASES: Final[dict[str, str]] = {"%": "pct", "usec": "us", "µs": "us", "sec": "s", "percent": "pct"}


def output_lines(text: str) -> list[str]:
    """The lines of what a job printed, a carriage return counting as a line end, without the empty ones."""
    return [line for line in LINE_END_RE.split(text or "") if line.strip()]


def _count(raw: str) -> int:
    return int(raw.replace(",", ""))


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


def _builtin_progress(lines: Sequence[str]) -> dict[str, Any] | None:
    """What the last progress statement in the text says."""
    for line in reversed(lines):
        tqdm = _TQDM_RE.search(line)
        if tqdm:
            done, total = _count(tqdm.group(2)), _count(tqdm.group(3))
            return _progress(done, total, int(tqdm.group(1)), f"{done}/{total}")
        epoch = _EPOCH_RE.search(line)
        if epoch:
            running, total = int(epoch.group(1)), int(epoch.group(2))
            return _progress(max(0, running - 1), total, None, f"epoch {running}/{total}")
        step = _STEP_RE.search(line)
        if step:
            done, total = _count(step.group(1) or step.group(3)), _count(step.group(2) or step.group(4))
            return _progress(done, total, None, f"step {done}/{total}")
        bare = _BARE_PERCENT_RE.match(line)
        if bare:
            return _progress(None, None, int(bare.group(1)), f"{bare.group(1)}%")
    return None


def _compiled(metrics_regex: Sequence[str]) -> list[tuple[re.Pattern[str], int]]:
    """The declared patterns that can be used, in the order declared; one without a ``value`` group is left out."""
    out: list[tuple[re.Pattern[str], int]] = []
    for index, pattern in enumerate(metrics_regex or ()):
        try:
            regex = re.compile(pattern)
        except re.error:
            continue
        if "value" in regex.groupindex:
            out.append((regex, index))
    return out


def _declared_name(groups: dict[str, str], index: int) -> str:
    name = (groups.get("name") or f"指标 {index + 1}").strip().lower()
    split = (groups.get("split") or "").strip().lower()
    return f"{split} {name}" if split and groups.get("name") else name


def _declared(
    lines: Sequence[str], metrics_regex: Sequence[str]
) -> tuple[dict[str, Any] | None, dict[str, dict[str, Any]], list[tuple[int, int, int]]]:
    """``(progress, series, what was read)`` from the declared patterns: each thing read is ``(line, start, end)``
    of the text it took, so the built-in patterns leave it alone."""
    progress: dict[str, Any] | None = None
    found: dict[str, dict[str, Any]] = {}
    taken: list[tuple[int, int, int]] = []
    for regex, index in _compiled(metrics_regex):
        kind = "step" if "step" in regex.groupindex else "index"
        for line_no, line in enumerate(lines):
            for match in regex.finditer(line):
                groups = match.groupdict()
                try:
                    value = float(groups["value"])
                except (TypeError, ValueError):
                    continue
                entry = found.setdefault(
                    _declared_name(groups, index), {"unit": None, "points": [], "x": kind, "count": 0}
                )
                entry["count"] += 1
                # The step a pattern names, else the number of the time this metric was printed
                step = groups.get("step")
                try:
                    x = float(step) if step not in (None, "") else float(entry["count"])
                except ValueError:
                    x = float(entry["count"])
                _add_point(entry, x, value, _unit(groups.get("unit")))
                taken.append((line_no, match.start(), match.end()))
                if groups.get("done") and groups.get("total"):
                    try:
                        done, total = _count(groups["done"]), _count(groups["total"])
                    except ValueError:
                        continue
                    progress = _progress(done, total, None, f"{done}/{total}")
    for entry in found.values():
        entry["points"] = entry["points"][-SERIES_POINT_CAP:]
    return progress, found, taken


def _builtin_series(
    lines: Sequence[str], taken: Sequence[tuple[int, int, int]], named: frozenset[str]
) -> dict[str, Any]:
    """A curve for every metric the built-in names find, outside what a declared pattern read."""
    by_line: dict[int, list[tuple[int, int]]] = {}
    for line_no, start, end in taken:
        by_line.setdefault(line_no, []).append((start, end))
    found: dict[str, dict[str, Any]] = {}
    for line_no, line in enumerate(lines):
        spans = by_line.get(line_no, ())
        for match in _METRIC_RE.finditer(line):
            if any(match.start() < end and start < match.end() for start, end in spans):
                continue
            name = match.group("name").lower()
            prefix = (match.group("prefix") or "").lower()
            key = f"{prefix} {name}" if prefix else name
            if key in named:
                continue
            entry = found.setdefault(key, {"unit": None, "points": [], "x": "index", "count": 0})
            entry["count"] += 1
            _add_point(
                entry,
                float(entry["count"]),
                float(match.group("value")),
                _unit(match.group("unit") or match.group("keyunit")),
            )
    for entry in found.values():
        entry["points"] = entry["points"][-SERIES_POINT_CAP:]
    return found


def parse_progress(text: str, metrics_regex: Sequence[str] = ()) -> dict[str, Any]:
    """The progress and the metric curves a job's output states.

    ``progress`` is ``{"done", "total", "percent", "label"}``, each ``None`` where the output does not say, or
    ``None`` as a whole when it states none. ``series`` maps a metric's name to ``{"unit", "points", "x",
    "count"}``: its unit (``None`` when none was printed), its points ``[[x, y], …]`` of which the last
    ``SERIES_POINT_CAP`` are kept, whether ``x`` is the step a declared pattern names (``"step"``) or the number
    of the time the metric was printed (``"index"``), and how many times it was printed. A series a declared
    pattern names is not read by the built-in patterns.
    """
    lines = output_lines(text)
    progress, declared, taken = _declared(lines, metrics_regex)
    # A curve a method declared comes before the ones read by the built-in patterns
    series = {**declared, **_builtin_series(lines, taken, frozenset(declared))}
    return {"progress": progress if progress is not None else _builtin_progress(lines), "series": series}


__all__ = ["BUILTIN_METRICS", "LINE_END_RE", "SERIES_POINT_CAP", "output_lines", "parse_progress"]
