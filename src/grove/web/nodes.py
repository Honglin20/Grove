"""What each node of a run's process is, beyond what the method said about it
(``docs/status/2026-12-23-node-page-work-order.md`` §4.3, WP4).

Read when the panels are read, never stored: a node carries the numbers its evaluation reported, read against
the run's baseline; it says its result in one sentence; and while it has no result it says what it is doing
now. What the method gave is kept: its own ``summary``, its own ``metrics`` and ``activity``.
"""

from __future__ import annotations

import ast
import json
import math
from collections.abc import Callable, Mapping, Sequence
from typing import Any, Final

from grove.spec import PanelType, split_metric_key
from grove.web.baseline import compare_to_baseline
from grove.web.files import clip, one_line
from grove.web.joblog import JobOutput
from grove.web.views import TaskLookup, by_when

# How long a node's result sentence may be: a card shows two lines of it
SUMMARY_LIMIT: Final[int] = 120

# How many of one evaluation's numbers a node shows
NODE_METRIC_CAP: Final[int] = 8

# How a unit is written after a number
_UNIT_TEXT: Final[dict[str, str]] = {"pct": "%", "percent": "%", "usec": "µs", "µs": "µs"}

# What a node is called that the method last drew as running where the run is over (``_state_of``): nothing
# is at work any more, and it never got to say how it ended
UNFINISHED: Final[str] = "unfinished"


def _is_number(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(float(value))


def fmt_metric(value: float, decimals: int | None = None) -> str:
    """A metric's value as a person reads it: the decimals the method asked for, else up to six digits that
    matter (a tiny number in scientific notation, a whole number of six digits or more with its separators)."""
    number = float(value)
    if decimals is not None:
        return f"{number:.{decimals}f}"
    size = abs(number)
    if size != 0.0 and size < 1e-4:
        return f"{number:.3g}"
    if size >= 1e5 and number == int(number):
        return f"{number:,.0f}"
    return f"{number:.6g}"


def with_unit(number: str, unit: Any) -> str:
    """A number with its unit after it: ``1.354 ms``, ``98.99%``."""
    text = str(unit or "").strip()
    if not text:
        return number
    text = _UNIT_TEXT.get(text.lower(), text)
    return f"{number}{text}" if text in ("%",) else f"{number} {text}"


# Numbers that say which one this was, not what it measured: a measurement's or a run's own number is not a
# reading (an older research method wrote ``{"commit", "number": 1, "measurement"}`` and nothing else that is a
# number)
_NOT_READINGS: Final[frozenset[str]] = frozenset({"number", "index", "id", "attempt", "run", "seed", "pid", "port"})


def _collect_numeric_pairs(source: Mapping[str, Any], out: list[tuple[str, float]], seen: set[str], limit: int) -> None:
    for raw_key, raw in source.items():
        if len(out) >= limit:
            return
        key = str(raw_key)
        if not _is_number(raw) or key.strip().lower() in _NOT_READINGS or key in seen:
            continue
        seen.add(key)
        out.append((key, float(raw)))


def numeric_items(output: Any, *, limit: int = 16) -> list[dict[str, Any]]:
    """``[{id, label, value, unit}]`` of the plain numbers an evaluation wrote to its output JSON, in its order.

    Reads top-level numbers as well as structured ``metrics`` mappings (``{primary, auxiliary}`` or flat) and
    JSON-encoded ``measurement`` payloads, ignoring index/identifier fields (``_NOT_READINGS``).
    """
    if not isinstance(output, Mapping):
        return []
    pairs: list[tuple[str, float]] = []
    seen: set[str] = set()
    _collect_numeric_pairs(output, pairs, seen, limit)
    nested = output.get("metrics")
    if isinstance(nested, Mapping):
        if isinstance(nested.get("primary"), Mapping) or isinstance(nested.get("auxiliary"), Mapping):
            for group in ("primary", "auxiliary"):
                sub = nested.get(group)
                if isinstance(sub, Mapping):
                    _collect_numeric_pairs(sub, pairs, seen, limit)
        else:
            _collect_numeric_pairs(nested, pairs, seen, limit)
    meas = output.get("measurement")
    if isinstance(meas, str) and len(meas) <= 65536 and meas.strip().startswith("{"):
        try:
            parsed = json.loads(meas)
        except ValueError:
            parsed = None
        if isinstance(parsed, Mapping):
            if isinstance(parsed.get("primary"), Mapping) or isinstance(parsed.get("auxiliary"), Mapping):
                for group in ("primary", "auxiliary"):
                    sub = parsed.get(group)
                    if isinstance(sub, Mapping):
                        _collect_numeric_pairs(sub, pairs, seen, limit)
            else:
                _collect_numeric_pairs(parsed, pairs, seen, limit)
    return [{"id": k, "label": k, "value": v, "unit": split_metric_key(k)[1]} for k, v in pairs[:limit]]


def _verdict(metric: Mapping[str, Any]) -> str:
    """``达标`` or ``未达标`` where there is a target to meet, else a baseline to hold; nothing where there is
    neither, nor a direction in which better lies."""
    way, value = metric.get("direction"), metric.get("value")
    if way not in ("min", "max") or not _is_number(value):
        return ""
    for key in ("target", "baseline"):
        mark = metric.get(key)
        if _is_number(mark):
            met = value <= mark if way == "min" else value >= mark
            return "达标" if met else "未达标"
    return ""


def _is_primary_reading(metric: Mapping[str, Any]) -> bool:
    """Whether a reading carries a direction, baseline, or target rather than an unreferenced auxiliary count."""
    return (
        metric.get("direction") in ("min", "max")
        or _is_number(metric.get("baseline"))
        or _is_number(metric.get("target"))
    )


def _delta_against_baseline(entry: Mapping[str, Any], *, warned: bool = False) -> tuple[float | None, str, str]:
    """``(delta_pct, delta_text, delta_tone)`` comparing ``value`` to ``baseline`` when both are finite."""
    val, base = entry.get("value"), entry.get("baseline")
    if warned or not (_is_number(val) and _is_number(base)):
        return None, "", ""
    diff = float(val) - float(base)
    way = entry.get("direction")
    tone = (
        ("good" if diff < 0 else "bad")
        if way == "min"
        else (("good" if diff > 0 else "bad") if way == "max" else "")
    )
    denom = abs(float(base))
    if denom <= 1e-12:
        if abs(diff) <= 1e-12:
            return 0.0, "持平", "neutral"
        sign = "+" if diff > 0 else ""
        return None, f"{sign}{fmt_metric(diff, entry.get('decimals'))}", tone
    pct = (diff / denom) * 100.0
    if abs(pct) < 0.005:
        return 0.0, "持平", "neutral"
    sign = "+" if pct > 0 else ""
    return round(pct, 4), f"{sign}{pct:.2f}%", tone


def read_against_baseline(
    metrics: Sequence[Mapping[str, Any]], baseline: Mapping[str, Any] | None
) -> tuple[list[dict[str, Any]], list[str]]:
    """``(metrics, warnings)``: the metrics in the unit their name carries where they say none, with the run's
    baseline, percentage delta and verdicts added, plus any suspected unit mix-up between a value and baseline."""
    out: list[dict[str, Any]] = []
    warnings: list[str] = []
    for metric in metrics:
        entry = dict(metric)
        metric_warnings: list[str] = []
        if entry.get("unit") is None:
            entry["unit"] = split_metric_key(str(entry.get("id") or ""))[1]
        if baseline is not None and not _is_number(entry.get("baseline")) and _is_number(entry.get("value")):
            read = compare_to_baseline(baseline, str(entry.get("id") or ""), entry["value"], unit=entry.get("unit"))
            if read["baseline"] is not None:
                entry["baseline"] = read["baseline"]
                entry["baseline_reading"] = read["reading"]
            metric_warnings = list(read["warnings"])
            warnings.extend(metric_warnings)
        entry["verdict"] = _verdict(entry)
        delta_pct, delta_text, delta_tone = _delta_against_baseline(entry, warned=bool(metric_warnings))
        entry["delta_pct"] = delta_pct
        entry["delta_text"] = delta_text
        entry["delta_tone"] = delta_tone
        out.append(entry)
    if any(_is_primary_reading(m) for m in out) and not all(_is_primary_reading(m) for m in out):
        out.sort(key=lambda m: 0 if _is_primary_reading(m) else 1)
    return out, warnings


def result_sentence(metrics: Sequence[Mapping[str, Any]]) -> str:
    """``accuracy 98.99%（基线 99.14%）未达标 · latency 1.354 ms（目标 0.675 ms）达标``: what a node measured."""
    chosen = [m for m in metrics if _is_primary_reading(m)] or list(metrics)
    parts: list[str] = []
    for metric in chosen:
        if not _is_number(metric.get("value")):
            continue
        unit, decimals = metric.get("unit"), metric.get("decimals")
        said = f"{metric.get('label') or metric.get('id')} {with_unit(fmt_metric(metric['value'], decimals), unit)}"
        marks = [
            f"{word} {with_unit(fmt_metric(metric[key], decimals), unit)}"
            for key, word in (("baseline", "基线"), ("target", "目标"))
            if _is_number(metric.get(key))
        ]
        if marks:
            said += f"（{'，'.join(marks)}）"
        verdict = str(metric.get("verdict") or _verdict(metric))
        parts.append(f"{said}{verdict}" if verdict else said)
    return clip(" · ".join(parts), SUMMARY_LIMIT)


def activity_sentence(
    tasks: Sequence[Mapping[str, Any]], tail_of: Callable[[Mapping[str, Any]], JobOutput] | None = None
) -> tuple[str, dict[str, Any] | None]:
    """``(text, progress)``: what a node is doing now, and how far along it is.

    The running task that started last says it: its title, how far it is, and the last line it printed. Nothing
    runs, nothing is said.
    """
    running = [t for t in tasks if t.get("status") == "running"]
    if not running:
        return "", None
    task = max(running, key=lambda t: float(t.get("started_at") or t.get("created_at") or 0.0))
    progress = task.get("progress") if isinstance(task.get("progress"), Mapping) else None
    last = ""
    if tail_of is not None:
        found = tail_of(task)
        progress = progress or (found.progress if found is not None else None)
        last = found.tail if found is not None else ""
    label = str((progress or {}).get("label") or "")
    parts = [str(task.get("display_title") or task.get("name") or task.get("task_id") or "")]
    if label and label.lower() not in last.lower():
        parts.append(label)
    if last:
        parts.append(last)
    return " · ".join(part for part in parts if part), dict(progress) if progress else None


def tasks_of_node(
    node: Mapping[str, Any],
    tasks: Sequence[Mapping[str, Any]],
    *,
    step: bool = False,
    lookup: TaskLookup | None = None,
) -> list[Mapping[str, Any]]:
    """The tasks a node points at, oldest first. One without a ``ref`` is read the way its drawing is drawn
    (``grove.plot.charts``): a candidate as ``{"meta": {"cand": id}}``, a step of a procedure as ``{"name": id}``.
    ``lookup`` has ``tasks`` indexed by what a ``ref`` names, so that each node's tasks are found without
    looking at every task of the run."""
    node_id = str(node.get("id") or "")
    default = {"name": node_id} if step else {"meta": {"cand": node_id}}
    ref = node.get("ref") if isinstance(node.get("ref"), Mapping) else default
    matched = list((lookup or TaskLookup(tasks)).matching(ref))
    matched.sort(key=by_when)
    return matched


def evaluation_of(tasks: Sequence[Mapping[str, Any]], baseline: Mapping[str, Any] | None) -> Mapping[str, Any] | None:
    """The task whose output is a node's evaluation: of its finished script tasks that reported numbers, the one
    that reports the most of what the run measures (the metrics of its baseline), the latest where alike."""
    done = [
        t
        for t in tasks
        if t.get("kind") == "script" and t.get("status") == "done" and isinstance(t.get("result"), list) and t["result"]
    ]
    if not done:
        return None
    measured = {split_metric_key(str(name))[0].lower() for name in (baseline or {}).get("metrics") or ()}

    def rank(task: Mapping[str, Any]) -> tuple[int, float]:
        names = {split_metric_key(str(item.get("id") or ""))[0].lower() for item in task["result"]}
        return len(names & measured), float(task.get("finished_at") or task.get("created_at") or 0.0)

    return max(done, key=rank)


def _derived_metrics(evaluation: Mapping[str, Any] | None) -> list[dict[str, Any]]:
    """The numbers of the node's evaluation, for a method that gave none."""
    if evaluation is None:
        return []
    return [
        {"id": item["id"], "label": item.get("label") or item["id"], "value": item["value"], "unit": item.get("unit")}
        for item in evaluation["result"][:NODE_METRIC_CAP]
        if _is_number(item.get("value"))
    ]


def _written_dict(summary: Any) -> dict[str, Any] | None:
    """The dict an older method wrote as a node's summary (the text of ``{"metric": number}``), else ``None``."""
    if not isinstance(summary, str) or len(summary) > 2000 or not summary.strip().startswith("{"):
        return None
    try:
        read = ast.literal_eval(summary)
    except (ValueError, SyntaxError, TypeError, MemoryError, RecursionError):
        return None
    return read if isinstance(read, dict) else None


BRIEF_LIMIT: Final[int] = 240


def _node_brief(node: Mapping[str, Any], of_node: Sequence[Mapping[str, Any]], said: str, result_txt: str) -> str:
    """A concise semantic prose summary of what this node changed or set out to verify."""
    explicit = one_line(node.get("brief"))
    if explicit:
        return clip(explicit, BRIEF_LIMIT)
    if said and said != result_txt:
        return clip(said, BRIEF_LIMIT)
    agent_notes: list[str] = []
    for task in of_node:
        if task.get("kind") != "agent":
            continue
        text = one_line(task.get("summary"))
        if text and text not in agent_notes:
            agent_notes.append(text)
    if agent_notes:
        return clip(agent_notes[-1], BRIEF_LIMIT)
    return ""


def node_facts(
    node: Mapping[str, Any],
    tasks: Sequence[Mapping[str, Any]],
    baseline: Mapping[str, Any] | None,
    *,
    tail_of: Callable[[Mapping[str, Any]], JobOutput] | None = None,
    step: bool = False,
    lookup: TaskLookup | None = None,
) -> dict[str, Any]:
    """``{metrics, summary, brief, activity, progress, warnings, task_ids, evaluated_at}`` of one node (or one step).

    The method's own ``metrics`` are kept, with the baseline added where they carry none; its own ``summary``
    and ``activity`` too while it has measured nothing. What it measured is what it says once it has
    (``summary``), while ``brief`` keeps the prose description of what the node changed, and the rest is read
    from the node's tasks and what they printed. ``evaluated_at`` is when its evaluation finished, where a task
    of the node is one: the order the results came out in.
    """
    of_node = tasks_of_node(node, tasks, step=step, lookup=lookup)
    evaluation = evaluation_of(of_node, baseline)
    given = [dict(m) for m in (node.get("metrics") or ()) if isinstance(m, Mapping)]
    written = numeric_items(_written_dict(node.get("summary")))
    metrics, warnings = read_against_baseline(given or _derived_metrics(evaluation) or written, baseline)
    running, progress = activity_sentence(of_node, tail_of)
    activity = one_line(node.get("activity")) or running
    # What an older method wrote as a dict is not a sentence: its numbers are the readings, the rest is not shown
    own = node.get("summary")
    said = "" if _written_dict(own) is not None else one_line(own)
    measured_txt = result_sentence(metrics) if metrics else ""
    summary = measured_txt or said or activity
    brief = _node_brief(node, of_node, said, measured_txt)
    finished = evaluation.get("finished_at") if evaluation is not None else None
    return {
        "metrics": metrics,
        "summary": summary,
        **({"brief": brief} if brief else {}),
        "activity": activity,
        "progress": progress,
        "warnings": warnings,
        "task_ids": [str(t.get("task_id") or "") for t in of_node],
        "evaluated_at": float(finished) if _is_number(finished) else None,
    }


# What was read of each node before, by what it was read from (``docs/status/2026-12-23-node-page-work-order.md``,
# WP7). A node's facts are read through its tasks, the run's baseline and what its running tasks printed;
# between two answers about a run that moved on nearly every node's tasks are as they were, and reading them
# again was most of what such an answer cost. So what was read is kept with what it was read from, and used
# again only when all of that is the same now: the node's own ``ref``, ``metrics``, ``activity`` and
# ``summary``; each of its tasks as far as its facts read it (``_task_key``); the baseline; and what its
# running tasks printed last. What is used again is a copy: the page may change what it was given.
_FACTS: dict[tuple[Any, ...], dict[str, Any]] = {}
_FACTS_KEPT: int = 4096


def forget_node_facts() -> None:
    """Forget what was read of each node: for a test that starts over, and for nothing else."""
    _FACTS.clear()


def _task_key(task: Mapping[str, Any]) -> tuple[Any, ...]:
    """A task as far as a node's facts read it: what matching a ``ref`` looks at (``views.TaskLookup``), when
    it ran, how it ended, what it reported, how far it is and what it is called."""
    return (
        str(task.get("task_id") or ""),
        task.get("name"),
        repr(task.get("meta")),
        task.get("kind"),
        task.get("status"),
        task.get("created_at"),
        task.get("started_at"),
        task.get("finished_at"),
        task.get("display_title"),
        task.get("summary"),
        repr(task.get("result")),
        repr(task.get("progress")),
    )


def _tails_key(
    tasks: Sequence[Mapping[str, Any]], tail_of: Callable[[Mapping[str, Any]], JobOutput] | None
) -> tuple[Any, ...]:
    """What these tasks' jobs printed last, and how far along they are."""
    if tail_of is None:
        return ()
    printed = []
    for task in tasks:
        found = tail_of(task)
        printed.append(None if found is None else (found.tail, repr(found.progress)))
    return tuple(printed)


def _own_copy(facts: Mapping[str, Any]) -> dict[str, Any]:
    """A node's facts as the reading's own: what it holds in lists and dicts is not what is kept."""
    progress = facts.get("progress")
    return {
        **facts,
        "metrics": [dict(metric) for metric in facts["metrics"]],
        "warnings": list(facts["warnings"]),
        "task_ids": list(facts["task_ids"]),
        "progress": dict(progress) if isinstance(progress, Mapping) else progress,
    }


def _kept_facts(
    kept: Mapping[str, Any] | None,
    now: Mapping[str, tuple[Any, ...]],
    by_id: Mapping[str, Mapping[str, Any]],
    tail_of: Callable[[Mapping[str, Any]], JobOutput] | None,
    baseline_key: str | None,
) -> dict[str, Any] | None:
    """The facts kept for a node, as a copy, when all they were read from is the same now; else ``None``."""
    if kept is None or kept["baseline"] != baseline_key:
        return None
    if not all(now.get(task_id) == task_key for task_id, task_key in kept["tasks"].items()):
        return None
    running = [by_id[task_id] for task_id in kept["running"] if task_id in by_id]
    if _tails_key(running, tail_of) != kept["tails"]:
        return None
    return _own_copy(kept["facts"])


def _facts_of(
    node: Mapping[str, Any],
    tasks: Sequence[Mapping[str, Any]],
    baseline: Mapping[str, Any] | None,
    *,
    tail_of: Callable[[Mapping[str, Any]], JobOutput] | None,
    step: bool,
    lookup: TaskLookup,
    now: Mapping[str, tuple[Any, ...]],
    by_id: Mapping[str, Mapping[str, Any]],
    baseline_key: str | None,
) -> dict[str, Any]:
    """``node_facts`` of ``node``, read again only where something it was read from changed since."""
    key = (
        str(node.get("id") or ""),
        step,
        repr(node.get("ref")),
        repr(node.get("metrics")),
        node.get("activity"),
        node.get("summary"),
        node.get("brief"),
    )
    kept = _kept_facts(_FACTS.get(key), now, by_id, tail_of, baseline_key)
    if kept is not None:
        return kept
    facts = node_facts(node, tasks, baseline, tail_of=tail_of, step=step, lookup=lookup)
    running = [by_id[task_id] for task_id in facts["task_ids"] if by_id.get(task_id, {}).get("status") == "running"]
    if len(_FACTS) >= _FACTS_KEPT:
        _FACTS.clear()
    _FACTS[key] = {
        "tasks": {task_id: now.get(task_id) for task_id in facts["task_ids"]},
        "running": [str(task.get("task_id") or "") for task in running],
        "tails": _tails_key(running, tail_of),
        "baseline": baseline_key,
        "facts": facts,
    }
    return _own_copy(facts)  # what is kept is never the reading's own


def _state_of(entry: dict[str, Any], over: bool) -> str:
    """The state a node is shown in. A run that is over has nothing at work: the panels are written on the
    method's events, and a run that was stopped has no more of them, so a node the method last drew as running
    never said how it ended. It is ``UNFINISHED`` then, on the page and in the drawing."""
    state = str(entry.get("state") or entry.get("status") or "done")
    if over and state == "running":
        for key in ("state", "status"):
            if key in entry:
                entry[key] = UNFINISHED
        return UNFINISHED
    return state


_NODE_DELIVERABLES_CAP: Final[int] = 12


def _node_apply_command(
    task_ids: Sequence[str], by_id: Mapping[str, Mapping[str, Any]], run_id: str
) -> str | None:
    """Return ``grove apply`` for the newest completed agent task of a node that produced changes/deliverables."""
    if not run_id:
        return None
    for tid in reversed(task_ids):
        task = by_id.get(tid)
        if not task or task.get("kind") != "agent" or task.get("status") != "done":
            continue
        has_commit = bool(task.get("head_commit"))
        has_non_json = any(
            isinstance(d, Mapping)
            and d.get("exists", True)
            and not str(d.get("path") or "").lower().endswith(".json")
            for d in (task.get("deliverables") or ())
        )
        if has_commit or has_non_json:
            return f"grove apply {run_id} {tid} --in-place"
    return None


def _node_deliverables(task_ids: Sequence[str], by_id: Mapping[str, Mapping[str, Any]]) -> list[dict[str, Any]]:
    """Aggregate up to 12 concise deliverable entries across a node's tasks (images & existing files first)."""
    items: list[dict[str, Any]] = []
    seen: set[tuple[str, str]] = set()
    for tid in task_ids:
        task = by_id.get(tid)
        if not task:
            continue
        for raw in task.get("deliverables") or ():
            if not isinstance(raw, Mapping):
                continue
            path = str(raw.get("path") or "").strip()
            if not path or (tid, path) in seen:
                continue
            seen.add((tid, path))
            kind = str(raw.get("kind") or "")
            items.append(
                {
                    "task_id": tid,
                    "path": path,
                    "kind": kind,
                    "label": str(raw.get("label") or ""),
                    "caption": str(raw.get("caption") or ""),
                    "is_image": bool(raw.get("is_image")),
                    "too_large": bool(raw.get("too_large")),
                    "size_bytes": int(raw.get("size_bytes") or 0),
                    "is_code_change": kind == "code" or path.lower().endswith((".diff", ".patch")),
                    "_exists": bool(raw.get("exists", True)),
                }
            )
    items.sort(key=lambda it: (0 if it["_exists"] else 1, 0 if it["is_image"] else 1))
    trimmed = items[:_NODE_DELIVERABLES_CAP]
    for it in trimmed:
        it.pop("_exists", None)
    return trimmed


def enrich_nodes(
    panel: Mapping[str, Any],
    tasks: Sequence[Mapping[str, Any]],
    baseline: Mapping[str, Any] | None,
    *,
    tail_of: Callable[[Mapping[str, Any]], JobOutput] | None = None,
    lookup: TaskLookup | None = None,
    over: bool = False,
    run_id: str = "",
) -> list[dict[str, Any]]:
    """Give every node of a lineage, graph, or every step of a procedure its facts (in place, for the drawing)
    and come back as the plain data the pages list (``/api/run`` ``nodes``). ``lookup`` has ``tasks`` indexed by
    what a node's ``ref`` names; one is made where none is given. ``over`` says the run is over, so that
    nothing in it is at work (``_state_of``). What was read of a node before is used again while nothing it
    was read from changed (the module's note above)."""
    data = panel.get("data") if isinstance(panel.get("data"), dict) else {}
    is_step = panel.get("type") == PanelType.STEPS
    entries = data.get("steps") if is_step else data.get("nodes")
    best = str(data.get("best") or "")
    index = lookup if lookup is not None else TaskLookup(tasks)
    now = {str(t.get("task_id") or ""): _task_key(t) for t in tasks}
    by_id = {str(t.get("task_id") or ""): t for t in tasks}
    baseline_key = json.dumps(baseline, sort_keys=True, default=str) if baseline is not None else None
    out: list[dict[str, Any]] = []
    for entry in entries or ():
        if not isinstance(entry, dict):
            continue
        if entry.get("kind") == "summary":
            continue
        entry_is_step = is_step or entry.get("kind") in ("step", "gate", "start", "end")
        facts = _facts_of(
            entry,
            tasks,
            baseline,
            tail_of=tail_of,
            step=entry_is_step,
            lookup=index,
            now=now,
            by_id=by_id,
            baseline_key=baseline_key,
        )
        if facts.get("brief") and not entry.get("brief"):
            entry["brief"] = facts["brief"]
        for key in ("summary", "activity"):
            if facts[key]:
                entry[key] = facts[key]
        if facts["metrics"]:
            entry["metrics"] = facts["metrics"]
        title = str(entry.get("title") or "")
        named = one_line(entry.get("name")) or title
        tids = facts["task_ids"]
        out.append(
            {
                "id": str(entry.get("id") or ""),
                "label": str(entry.get("label") or title or entry.get("id") or ""),
                "name": named,
                # What the node did, as its page's heading: what its agent set out to do, else what it is called
                "title": named or str(entry.get("label") or entry.get("id") or ""),
                "parent": str(entry.get("parent") or ""),
                "lane": str(entry.get("lane") or entry.get("group") or ""),
                "state": _state_of(entry, over),
                "stage": dict(entry["stage"]) if isinstance(entry.get("stage"), Mapping) else None,
                "brief": str(facts.get("brief") or entry.get("brief") or ""),
                **facts,
                "apply_command": _node_apply_command(tids, by_id, run_id),
                "deliverables": _node_deliverables(tids, by_id),
                "best": bool(best) and str(entry.get("id")) == best,
                "outcome": str(entry.get("outcome") or ""),
                "badges": [str(b) for b in (entry.get("badges") or ()) if str(b).strip()],
                "clickable": entry.get("clickable") is not False,
            }
        )
    return out


__all__ = [
    "NODE_METRIC_CAP",
    "SUMMARY_LIMIT",
    "UNFINISHED",
    "activity_sentence",
    "enrich_nodes",
    "evaluation_of",
    "fmt_metric",
    "forget_node_facts",
    "node_facts",
    "numeric_items",
    "read_against_baseline",
    "result_sentence",
    "tasks_of_node",
    "with_unit",
]
