"""What a job's output looks like, declared (``docs/status/2026-12-23-node-page-work-order.md`` WP15).

The base knows no field's words. Without a declaration it reads only plain syntax (``name=value``, a line that
is only a percentage, a line that is only ``done/total``; ``runtime/progress.py``). What else a job prints is
declared in templates, and the base compiles them into the regular expressions it reads with::

    output:
      progress:
        - "Round {done-1}/{total}"
        - "{percent}|{*}| {done}/{total} [{*}"
      metrics:
        - "{name}: {value}"
        - "{regex: 'score=(?P<value>[0-9.]+)', name: 'score', metric: 'score'}"

The placeholders are ``{done}``, ``{total}``, ``{percent}``, ``{value}``, ``{step}``, ``{name}``, ``{unit}`` and
``{label}``; ``{*}`` is what is not read. ``{done-1}`` reads a number that counts what is running, so one less
is done. Three layers, each replacing the lists below it as a whole: the method's ``method.yml``, the project's
``grove.yml``, and what the prepare stage declared (kept in the run's ``patterns.json``). A task's
``watch.metrics_regex`` is read after them all.
"""

from __future__ import annotations

import json
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Final

import yaml

from grove.runtime.store import write_json_atomic
from grove.spec import METRIC_UNITS

PATTERNS_FILE: Final[str] = "patterns.json"

OUTPUT_KEYS: Final[tuple[str, ...]] = ("progress", "metrics")

# What a declared item may say next to its template or regular expression
ITEM_KEYS: Final[frozenset[str]] = frozenset({"template", "regex", "name", "label", "unit", "metric"})

# What a template reads: its placeholders, and the named groups a regular expression may use for the same
PLACEHOLDERS: Final[dict[str, str]] = {
    "done": "an integer: how many are done ({done-1}: the number counts what is running)",
    "total": "an integer: how many there are",
    "percent": "a number with %: how far along",
    "value": "a number: a reading",
    "step": "an integer: where the reading was taken, the x of its curve",
    "name": "one or two words: what the reading is of",
    "unit": "a unit after a value, where there is one",
    "label": "what the job itself calls the stage it is in",
    "*": "anything, not read",
}

# What an item in a list has to read
_READS: Final[dict[str, tuple[str, ...]]] = {
    "progress": ("done", "total", "percent", "label"),
    "metrics": ("value",),
}

_PLACEHOLDER_RE: Final[re.Pattern[str]] = re.compile(r"\{(done(?:-1)?|total|percent|value|step|name|unit|label|\*)}")

_COUNT = r"(?<![\w.,])(?P<{group}>\d[\d,]*)(?![\w,.])"
_NUMBER = r"(?<![\w.])(?P<value>[+\-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+\-]?\d+)?)(?!\w)(?!\.\w)(?!(?:,\d{3})+\b)"
_UNIT_WORDS: Final[str] = "|".join(sorted(METRIC_UNITS, key=len, reverse=True))

# Each placeholder as it is matched. A number is not the tail of a longer one or of a word.
_PIECE: Final[dict[str, str]] = {
    "done": _COUNT.format(group="done"),
    "total": _COUNT.format(group="total"),
    "step": _COUNT.format(group="step"),
    "percent": r"(?<![\w.,])(?P<percent>\d{1,3}(?:\.\d+)?)\s*%",
    "value": _NUMBER,
    "name": r"(?<!\w)(?P<name>[^\W\d]\w*(?:[ \-][^\W\d]\w*)?)(?!\w)",
    "unit": r"(?P<unit>%|" + _UNIT_WORDS + r"|[^\W\d]+(?:/[^\W\d]+)+)?",
    "label": r"(?P<label>[^\r\n]*?)",
    "*": r".*?",
}

_LEAD_WORDS_RE: Final[re.Pattern[str]] = re.compile(r"[^\W\d_]+")

# What a template's words are matched with, at the start and at the end of a piece of its regex
_SPACE_AT_START_RE: Final[re.Pattern[str]] = re.compile(r"^(?:\\s\*|\\s\+)")
_SPACE_AT_END_RE: Final[re.Pattern[str]] = re.compile(r"(?:\\s\*|\\s\+)$")

# The placeholders that stand for whatever is there: they match whitespace as any other character
_WILDCARDS: Final[frozenset[str]] = frozenset({"*", "label"})

# An item written as the string of a mapping in flow style, which starts with one of its two main keys
_FLOW_ITEM_RE: Final[re.Pattern[str]] = re.compile(r"\{\s*(?:regex|template)\s*:")


@dataclass(frozen=True)
class Pattern:
    """One declared item, compiled.

    ``source`` is it as it was written. ``offset`` is what is added to a ``done`` it reads (``{done-1}``: the
    number counts what is running). ``lead`` is the words a template starts with: what the progress it reads is
    called when the item says no ``label``. ``reads`` is its placeholders, and the groups a regular expression
    names. ``percent`` says a value is followed by a literal ``%``. ``must`` is the words of a template as it
    was written: a line that lacks one of them cannot be one it reads. ``name``, ``label``, ``unit`` and
    ``metric`` are what the item fixes: the curve's name, the progress bar's words, the curve's unit, and the
    metric of the run's baseline the curve is a reading of.
    """

    source: str
    regex: re.Pattern[str]
    offset: int = 0
    lead: str = ""
    reads: frozenset[str] = frozenset()
    percent: bool = False
    must: tuple[str, ...] = ()
    name: str | None = None
    label: str | None = None
    unit: str | None = None
    metric: str | None = None


@dataclass(frozen=True)
class OutputPatterns:
    """The declarations a run's job output is read with: what its progress lines and its metric lines look like."""

    progress: tuple[Pattern, ...] = ()
    metrics: tuple[Pattern, ...] = ()

    def __bool__(self) -> bool:
        return bool(self.progress or self.metrics)

    def with_regexes(self, regexes: Sequence[str] = ()) -> OutputPatterns:
        """The same, with the regular expressions a task's watch declared (``metrics_regex``) read after the rest.
        One that does not compile, or that has no ``value`` group, is left out."""
        extra = []
        for pattern in regexes or ():
            try:
                compiled = re.compile(str(pattern))
            except re.error:
                continue
            if "value" in compiled.groupindex:
                extra.append(
                    Pattern(
                        source=str(pattern),
                        regex=compiled,
                        reads=frozenset(compiled.groupindex),
                    )
                )
        return self if not extra else _intern(OutputPatterns(self.progress, (*self.metrics, *extra)))


def _literal(text: str, *, first: bool) -> str:
    """A template's words as they are matched: its whitespace is any whitespace, and around punctuation that
    carries no word there may be none at all. The template's first word is a whole word."""
    if not text:
        return ""
    if not re.search(r"\w", text):
        core = re.escape(text.strip())
        return rf"\s*{core}\s*" if core else r"\s+"
    out = r"\s+".join(re.escape(word) for word in text.split())
    if text[0].isspace():
        out = r"\s+" + out
    if text[-1:].isspace():
        out += r"\s+"
    if first and text[0].isascii() and (text[0].isalnum() or text[0] == "_"):
        out = r"\b" + out
    return out


def _template(template: str, where: str) -> tuple[re.Pattern[str], int, frozenset[str], str, bool]:
    """``(regex, offset of done, what it reads, its lead words, whether a value is followed by a literal %, the
    words of the template as it was written)``.

    Reading a line costs no more than the line: the whitespace beside a wildcard is left to the wildcard (two
    quantifiers over the same characters make a line that does not match cost the square of its length), and a
    template that starts with ``{*}`` is compiled without it, since a match is the leftmost there is either way.
    """
    found = list(_PLACEHOLDER_RE.finditer(template))
    if not found:
        raise ValueError(f"{where}: {template!r} has no placeholder; it reads one of {sorted(PLACEHOLDERS)}")
    kinds = [match.group(1).removesuffix("-1") for match in found]
    # ``{*}`` may be written as often as a template likes; a placeholder that is read names a group of the regex
    written_twice = sorted({kind for kind in kinds if kind != "*" and kinds.count(kind) > 1})
    if written_twice:
        said = ", ".join(f"{{{kind}}}" for kind in written_twice)
        raise ValueError(
            f"{where}: {template!r} writes {said} more than once; a template is read wherever it fits in a line, "
            "so each placeholder is written once"
        )
    parts: list[str] = []
    loose: list[bool] = []
    words: list[str] = []
    at_start = True
    offset, percent = 0, False
    position = 0
    for number, match in enumerate(found):
        between = template[position : match.start()]
        parts.append(_literal(between, first=at_start))
        words.extend(between.lower().split())
        loose.append(False)
        kind = match.group(1)
        if kind == "done-1":
            kind, offset = "done", -1
        again = kind == "*" and len(parts) > 1 and parts[-2] == _PIECE["*"]
        if (number or kind != "*") and not again:
            parts.append(_PIECE[kind])
            loose.append(kind in _WILDCARDS)
            at_start = False
        if kind == "value" and template[match.end() :].startswith("%"):
            percent = True
        position = match.end()
    rest = template[position:]
    parts.append(_literal(rest, first=at_start))
    words.extend(rest.lower().split())
    loose.append(False)
    for index, is_loose in enumerate(loose):
        if is_loose:
            if index:
                parts[index - 1] = _SPACE_AT_END_RE.sub("", parts[index - 1])
            if index + 1 < len(parts):
                parts[index + 1] = _SPACE_AT_START_RE.sub("", parts[index + 1])
    lead = " ".join(word.lower() for word in _LEAD_WORDS_RE.findall(template[: found[0].start()]))
    # What is left of whitespace that stood between two wildcards is nothing
    try:
        compiled = re.compile("".join(part for part in parts if part), re.IGNORECASE)
    except re.error as exc:
        raise ValueError(f"{where}: {template!r} cannot be read: {exc}") from exc
    return compiled, offset, frozenset(kinds), lead, percent, tuple(words)


def fill_placeholders(text: str, groups: Mapping[str, Any]) -> str:
    """``text`` with what a pattern read put in place of its placeholders; one it did not read is left as it is.
    A percentage is put in with its sign."""

    def put(match: re.Match[str]) -> str:
        kind = match.group(1).removesuffix("-1")
        value = groups.get(kind)
        if value in (None, ""):
            return match.group(0)
        said = str(value)
        return said if kind != "percent" or said.endswith("%") else f"{said}%"

    return _PLACEHOLDER_RE.sub(put, text)


def compile_item(item: Any, *, kind: str, where: str) -> Pattern:
    """One declared item, compiled. ``kind`` is the list it stands in (``progress`` or ``metrics``): an item there
    has to read what the list is of. A mistake is refused with ``where`` it is."""
    place = where
    if isinstance(item, str) and _FLOW_ITEM_RE.match(item):
        # Written as one string that is a mapping in flow style (``{regex: '…', name: '…'}``), quoted as the
        # other templates are: it is read as the mapping it is
        try:
            item = yaml.safe_load(item)
        except yaml.YAMLError as exc:
            raise ValueError(f"{place}: {item!r} is neither a template nor an item: {exc}") from exc
    extra: dict[str, Any] = {}
    if isinstance(item, str):
        template, regex = item, None
    elif isinstance(item, Mapping):
        unknown = sorted(str(key) for key in item if key not in ITEM_KEYS)
        if unknown:
            raise ValueError(
                f"{place}: unknown keys {unknown}; an item says template or regex, name, label, unit, metric"
            )
        template, regex = item.get("template"), item.get("regex")
        if (template is None) == (regex is None):
            raise ValueError(f"{place}: an item is a template, or says one of 'template' and 'regex'")
        extra = {key: item.get(key) for key in ("name", "label", "unit", "metric")}
        for key, value in extra.items():
            if value is not None and (not isinstance(value, str) or not value.strip()):
                raise ValueError(f"{place}: {key!r} must be a non-empty string")
            extra[key] = value.strip() if isinstance(value, str) else None
    else:
        raise ValueError(f"{place}: an item is a template (a string) or a mapping")
    source = template if regex is None else regex
    if not isinstance(source, str) or not source.strip():
        raise ValueError(f"{place}: {'a template' if regex is None else 'regex'} must be a non-empty string")

    if regex is None:
        compiled, offset, reads, lead, percent, must = _template(source.strip(), place)
    else:
        try:
            compiled = re.compile(source)
        except re.error as exc:
            raise ValueError(f"{place}: bad regular expression {source!r}: {exc}") from exc
        offset, lead, percent, must = 0, "", False, ()
        reads = frozenset(name for name in PLACEHOLDERS if name in compiled.groupindex)
    if not reads.intersection(_READS[kind]):
        raise ValueError(f"{place}: {source!r} reads none of {list(_READS[kind])}, so it is no {kind} item")
    return Pattern(
        source=source.strip(),
        regex=compiled,
        offset=offset,
        lead=lead,
        reads=reads,
        percent=percent,
        must=must,
        **extra,
    )


def _item_key(item: Pattern) -> tuple[Any, ...]:
    return (
        item.source,
        item.regex.pattern,
        item.regex.flags,
        item.offset,
        item.lead,
        tuple(sorted(item.reads)),
        item.percent,
        item.must,
        item.name,
        item.label,
        item.unit,
        item.metric,
    )


def _key(patterns: OutputPatterns) -> tuple[tuple[Any, ...], tuple[Any, ...]]:
    return tuple(_item_key(item) for item in patterns.progress), tuple(_item_key(item) for item in patterns.metrics)


# The same declaration compiled once: what a log read is cached by the patterns it was read with, so a run is
# read with the same object every time
_COMPILED: dict[tuple[tuple[Any, ...], tuple[Any, ...]], OutputPatterns] = {}
_COMPILED_CAP: Final[int] = 1024


def _intern(patterns: OutputPatterns) -> OutputPatterns:
    key = _key(patterns)
    if len(_COMPILED) >= _COMPILED_CAP:
        _COMPILED.clear()
    return _COMPILED.setdefault(key, patterns)


def normalise_output(section: Any, *, where: str = "output") -> dict[str, list[Any]]:
    """The ``output`` section as it is kept: ``{"progress": […], "metrics": […]}``, each what was declared, an
    item written alone standing for a list of one. Every item is compiled here, so a mistake is refused where it
    is made: a key other than the two, an item that is neither a template nor a mapping, a placeholder that is
    not known, a progress template that reads no progress, a metrics template that reads no value."""
    if section is None:
        return {"progress": [], "metrics": []}
    if not isinstance(section, Mapping):
        raise ValueError(f"{where} must be a mapping with 'progress' and/or 'metrics'")
    unknown = sorted(str(key) for key in section if key not in OUTPUT_KEYS)
    if unknown:
        raise ValueError(f"{where}: unknown keys {unknown}; it has 'progress' and 'metrics'")
    out: dict[str, list[Any]] = {"progress": [], "metrics": []}
    for kind in OUTPUT_KEYS:
        raw = section.get(kind)
        if raw is None:
            continue
        items: Any = [raw] if isinstance(raw, (str, Mapping)) else raw
        if isinstance(items, (str, bytes, Mapping)) or not isinstance(items, Sequence):
            raise ValueError(f"{where}.{kind} must be a list of templates")
        out[kind] = list(items)
        for number, item in enumerate(out[kind], 1):
            compile_item(item, kind=kind, where=f"{where}.{kind}[{number}]")
    return out


def compile_output(section: Mapping[str, Any] | None, *, where: str = "output") -> OutputPatterns:
    """An ``output`` section, compiled; nothing declared reads as nothing."""
    clean = normalise_output(section, where=where)
    made = OutputPatterns(
        progress=tuple(
            compile_item(item, kind="progress", where=f"{where}.progress[{number}]")
            for number, item in enumerate(clean["progress"], 1)
        ),
        metrics=tuple(
            compile_item(item, kind="metrics", where=f"{where}.metrics[{number}]")
            for number, item in enumerate(clean["metrics"], 1)
        ),
    )
    return _intern(made)


def merge_output(*layers: Mapping[str, Any] | None) -> dict[str, list[Any]]:
    """The declaration made of ``layers``, the first the lowest: each list is the highest layer's that has one."""
    out: dict[str, list[Any]] = {"progress": [], "metrics": []}
    for layer in layers:
        for kind in OUTPUT_KEYS:
            items = (layer or {}).get(kind)
            if items:
                out[kind] = list(items)
    return out


def patterns_record(section: Any, *, task_id: Any = None, at: float | None = None) -> dict[str, Any]:
    """The content of ``patterns.json``: what the prepare stage declared, the task that declared it, and when."""
    clean = normalise_output(section)
    return {**clean, "task_id": task_id if isinstance(task_id, str) and task_id else None, "at": at}


def read_patterns(run_dir: Path) -> dict[str, Any] | None:
    """What the run's prepare stage declared, as an ``output`` section; ``None`` when there is none that reads."""
    try:
        raw = json.loads((run_dir / PATTERNS_FILE).read_text(encoding="utf-8"))
        kept = {key: raw[key] for key in OUTPUT_KEYS if key in raw} if isinstance(raw, Mapping) else None
        return normalise_output(kept, where=PATTERNS_FILE) if kept is not None else None
    except (OSError, ValueError, TypeError):
        return None


def write_patterns(run_dir: Path, record: Mapping[str, Any]) -> Path:
    """Write the declarations where the pages read them, all at once or not at all."""
    target = run_dir / PATTERNS_FILE
    write_json_atomic(target, dict(record))
    return target


__all__ = [
    "ITEM_KEYS",
    "OUTPUT_KEYS",
    "PATTERNS_FILE",
    "PLACEHOLDERS",
    "OutputPatterns",
    "Pattern",
    "compile_item",
    "compile_output",
    "fill_placeholders",
    "merge_output",
    "normalise_output",
    "patterns_record",
    "read_patterns",
    "write_patterns",
]
