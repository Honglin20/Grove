"""What a method pinned and what its agents planned: ``views.json`` validated, the statistics the home table
quotes from it, each task's ``plan.md``, and the limits a person set (the budget card)."""


from __future__ import annotations

import json
import math
import re
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any, Final

from grove.plot.validator import PanelValidator
from grove.runtime.plan import is_placeholder_name, read_task_plan
from grove.spec import PanelType, parse_duration_seconds
from grove.web.baseline import compare_to_baseline
from grove.web.files import mapping
from grove.web.status import short_duration


def load_views_and_validate(run_dir: Path) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    views_path = run_dir / "views.json"
    if not views_path.is_file():
        return [], []
    try:
        raw_payload = json.loads(views_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return [], [
            {
                "panel_index": 0,
                "panel_id": None,
                "panel_type": None,
                "field": "views.json",
                "reason": "views.json is not valid JSON",
            }
        ]

    pre_issues: list[dict[str, Any]] = []
    if isinstance(raw_payload, Mapping):
        raw_panels = raw_payload.get("panels")
        if raw_panels is None:
            raw_panels = raw_payload.get("views", [])
        pre_issues.extend(
            dict(iss)
            for iss in (raw_payload.get("issues") or raw_payload.get("dropped") or ())
            if isinstance(iss, Mapping)
        )
    elif isinstance(raw_payload, list):
        raw_panels = raw_payload
    else:
        return [], [
            {
                "panel_index": 0,
                "panel_id": None,
                "panel_type": None,
                "field": "views.json",
                "reason": "views.json root must be list or mapping",
            }
        ]

    valid, issues = PanelValidator().validate_panels(raw_panels)
    combined_issues = pre_issues + [iss.to_dict() for iss in issues]
    return valid, combined_issues


_PIN_BEST_ID_TOKENS: frozenset[str] = frozenset({"best", "top", "opt", "optimum", "optimal", "leader", "champion"})

_PIN_BEST_CAPTION_CUES: tuple[str, ...] = ("最优", "最佳", "最好")

_PIN_COUNT_ID_TOKENS: frozenset[str] = frozenset(
    {
        "prog", "progress", "round", "rounds", "step", "steps", "count", "counts", "task", "tasks",
        "job", "jobs", "worker", "workers", "num", "total", "done", "queue", "queued", "flight",
        "inflight", "retry", "retries", "repair", "repairs", "attempt", "attempts", "phase", "stage",
        "budget", "iter", "iters", "iteration", "iterations", "minted",
    }
)

_PIN_COUNT_CAPTION_CUES: tuple[str, ...] = (
    "进度", "进展", "轮", "步", "任务", "次数", "在飞", "在途", "后台", "阶段", "累计",
)


def _pin_id_tokens(raw_id: str) -> set[str]:
    return {tok for tok in re.split(r"[^a-z0-9]+", raw_id.lower()) if tok}


def _number(value: Any) -> float | None:
    """The number ``value`` is, as a number or as text that is one; ``None`` when it is none (``True`` is not)."""
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return float(value) if math.isfinite(float(value)) else None
    if isinstance(value, str):
        try:
            return float(value.strip()) if value.strip() else None
        except ValueError:
            return None
    return None


def _count(number: float) -> str:
    return str(int(number)) if float(number).is_integer() else f"{number:g}"


def _number_text(number: float) -> str:
    """A reading as a person reads it: up to six digits that matter."""
    return f"{number:.6g}"


# What a progress item counts, by the word its caption uses
_PROGRESS_UNITS: tuple[tuple[str, str], ...] = (
    ("方案", "个方案"),
    ("架构", "个方案"),
    ("候选", "个候选"),
    ("提案", "个提案"),
    ("模拟", "次模拟"),
    ("节点", "个节点"),
    ("轮", "轮"),
)

# An item with one of these in its id counts tasks, which say nothing about how far the method's own work is
_TASK_ID_TOKENS: frozenset[str] = frozenset({"task", "tasks", "job", "jobs", "worker", "workers", "queue", "queued"})

NO_PROGRESS: Final = "尚无进展"


def _pin_is_progress(item: Mapping[str, Any]) -> bool:
    """Whether a pinned item counts how far the run is, by what it is called; a count of tasks never does."""
    caption = str(item.get("caption") or "")
    tokens = _pin_id_tokens(str(item.get("id") or ""))
    if "任务" in caption or tokens & _TASK_ID_TOKENS:
        return False
    return bool(tokens & _PIN_COUNT_ID_TOKENS) or any(cue in caption for cue in _PIN_COUNT_CAPTION_CUES)


def _ratio(item: Mapping[str, Any]) -> tuple[float | None, float | None]:
    """``(done, total)`` of a progress item that says both in one string (``"10/10"``, or ``10`` with unit
    ``"/10"``); ``(None, None)`` when it does not."""
    found = re.fullmatch(r"\s*(\d+(?:\.\d+)?)\s*/\s*(\d+(?:\.\d+)?)\s*", str(item.get("value") or ""))
    if found:
        return float(found[1]), float(found[2])
    done = _number(item.get("value"))
    found = re.fullmatch(r"/\s*(\d+(?:\.\d+)?)", str(item.get("unit") or "").strip())
    if done is not None and found:
        return done, float(found[1])
    return None, None


def _progress_item(done: float, total: float | None, unit: str, caption: str, source: str) -> dict[str, Any]:
    """One reading of how far a run is: out of what is planned where that is known, else how much is done."""
    said = f" {_count(done)} {unit}".rstrip() if unit else f" {_count(done)}"
    if total is not None:
        text = f"{_count(done)} / {_count(total)}" + (f" {unit}" if unit else "")
    else:
        text = ("已出结果" if source == "nodes" else "已完成") + said
    return {"done": done, "total": total, "unit": unit or None, "caption": caption, "text": text, "source": source}


def home_progress(pinned: Sequence[Mapping[str, Any]], *, nodes_with_result: int = 0) -> dict[str, Any] | None:
    """How far a run is in its method's own units, for the home table (§4.9).

    From the item the method pinned as its progress (``progress: true``) first; else from an older item that
    says it as a ratio under a caption that counts progress; else from how many nodes carry a result. Never
    from task counts, which change as tasks are queued and say nothing about the method's own work. ``None``
    when nothing says.
    """
    for item in pinned:
        if item.get("progress") is True:
            done = _number(item.get("value"))
            if done is None:
                continue
            caption = str(item.get("caption") or "")
            return _progress_item(
                done, _number(item.get("total")), str(item.get("unit") or "").strip(), caption, "pinned"
            )
    for item in pinned:
        if not _pin_is_progress(item):
            continue
        done, total = _ratio(item)
        if done is None:
            continue
        caption = str(item.get("caption") or "")
        unit = next((named for word, named in _PROGRESS_UNITS if word in caption), "")
        return _progress_item(done, total, unit, caption, "pinned")
    if nodes_with_result > 0:
        return _progress_item(float(nodes_with_result), None, "个候选", "已出结果", "nodes")
    return None


def _declared_best(item: Mapping[str, Any]) -> bool:
    """Whether a pinned item says of itself that it is the best."""
    tokens = _pin_id_tokens(str(item.get("id") or ""))
    caption = str(item.get("caption") or "")
    return (
        item.get("best") is True
        or str(item.get("role") or "") == "best"
        or bool(tokens & _PIN_BEST_ID_TOKENS)
        or any(cue in caption for cue in _PIN_BEST_CAPTION_CUES)
    )


def _metric_of(item: Mapping[str, Any]) -> str | None:
    """The metric a pinned item reads: the one it names, else the one its caption says."""
    named = str(item.get("metric") or "").strip()
    if named:
        return named
    caption = str(item.get("caption") or "").strip()
    in_brackets = re.search(r"[（(]([^()（）]+)[)）]", caption)
    if in_brackets:
        return in_brackets[1].strip()
    stripped = re.sub(r"^(当前)?(最优|最佳|最好)\s*", "", caption).strip()
    return stripped or None


def home_best(pinned: Sequence[Mapping[str, Any]], baseline: Mapping[str, Any] | None = None) -> dict[str, Any] | None:
    """The best a run reached, for the home table (§4.9): only from an item the method declared the best.

    An item whose value is not a number says nobody holds the best yet (``"—"``, 「尚无方案超过基线」): its
    ``value`` is ``None`` and its ``text`` is what the item says of that. With the run's baseline for the
    metric, the reading says how far above or below it the best is.
    """
    for item in pinned:
        if not _declared_best(item):
            continue
        raw = item.get("value")
        value = _number(raw)
        metric = _metric_of(item)
        said = str(item.get("compare") or "").strip()
        out: dict[str, Any] = {
            "value": value,
            "metric": metric,
            "number": "",
            "text": said,
            "compare": said,
            "delta": None,
        }
        if value is None:
            # Nobody holds the best yet: what the item says of that is the reading
            out["text"] = said or str(raw or "").strip()
            return out
        # The number the way the method wrote it
        written = raw.strip() if isinstance(raw, str) else _number_text(value)
        out["number"] = written
        out["text"] = " ".join(part for part in (metric, written) if part)
        read = compare_to_baseline(baseline, metric, value, unit=item.get("unit")) if metric else {}
        base = _number(read.get("baseline"))
        if base is not None:
            delta = value - base
            gap = "持平" if delta == 0 else ("高 " if delta > 0 else "低 ") + _number_text(abs(delta))
            out["delta"] = delta
            out["text"] += f" · 比基线{gap}"
        return out
    return None


def home_budget(config: Mapping[str, Any], metrics: Mapping[str, Any], task_total: int) -> dict[str, Any] | None:
    """What a run with limits has used of them, for a line under its progress on the home table: the same
    bars as the run page's budget card. ``None`` for a run without limits."""
    bars = budget_bars(config, metrics, task_total)
    if not bars:
        return None
    items = []
    for bar in bars:
        used, _, total = str(bar["display"]).partition(" / ")
        items.append({"caption": str(bar["label"]), "used": used, "total": total})
    return {"items": items, "text": " · ".join(f"{item['caption']} {item['used']} / {item['total']}" for item in items)}


def summarize_pinned_for_home(
    pinned: Sequence[Mapping[str, Any]],
    *,
    done_tasks: int = 0,
    total_tasks: int = 0,
) -> tuple[str, str]:
    """``(progress_text, best_text)`` for the home table, from ``home_progress`` and ``home_best``: the
    progress as it is read there (「尚无进展」 when nothing says), the best as a number alone. The task
    counts are not read: they are taken so that older callers still work."""
    del done_tasks, total_tasks
    progress = home_progress(pinned)
    best = home_best(pinned)
    return (
        progress["text"] if progress else NO_PROGRESS,
        best["number"] if best and best["value"] is not None else "",
    )


def pinned_cards(pinned: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    """The statistics the method pinned, as plain data for the home table."""
    return [
        {
            "id": str(item.get("id") or ""),
            "caption": str(item.get("caption") or ""),
            "value": item.get("value"),
            "unit": str(item.get("unit") or ""),
        }
        for item in pinned
    ]


def by_when(task: Mapping[str, Any]) -> float:
    """When a task began, for putting tasks in time order."""
    return float(task.get("created_at") or 0.0)


def name_nodes_after_their_plans(
    process_panel: dict[str, Any],
    run_dir: Path,
    tasks: Sequence[Mapping[str, Any]],
    *,
    lookup: TaskLookup | None = None,
) -> int:
    """Rename tree nodes whose agent stated a purpose in ``plan.md``: the agent's own words outrank the method's label.

    A node's ``ref`` names its tasks. Primary code/artifact tasks are tried before JSON-only auxiliary tasks, and an
    existing explicit node name is never overwritten by a JSON-only auxiliary task's ``plan.md``. A name the method
    put only so that there is one (``pending_…``, the node's own id) is not a name: the first task that wrote a
    purpose names the node, auxiliary or not. ``lookup`` has the tasks of ``tasks`` already indexed by ``ref``.
    """
    if process_panel.get("type") not in (PanelType.LINEAGE, PanelType.GRAPH):
        return 0
    data = process_panel.get("data")
    if not isinstance(data, dict):
        return 0
    nodes = data.get("nodes")
    if not isinstance(nodes, list):
        return 0
    agent_tasks = [t for t in tasks if t.get("kind") == "agent"]
    agent_tasks.sort(key=by_when)
    find = (lookup or TaskLookup(agent_tasks)).matching
    renamed = 0
    for node in nodes:
        if not isinstance(node, dict):
            continue
        matched = find(node.get("ref"))
        if lookup is not None:
            matched = sorted((t for t in matched if t.get("kind") == "agent"), key=by_when)
        primary = [t for t in matched if t.get("has_artifact", True)]
        auxiliary = [t for t in matched if not t.get("has_artifact", True)]
        existing_name = str(node.get("name") or "").strip()
        if is_placeholder_name(existing_name, node.get("id")):
            existing_name = ""
        search_order = primary if existing_name else [*primary, *auxiliary]
        for task in search_order:
            # What the task's plan said when the run was read, where it was read then; else the file
            plan = task["plan"] if "plan" in task else read_task_plan(run_dir, str(task.get("task_id") or ""))
            if plan:
                node["name"] = plan
                renamed += 1
                break
    return renamed


def match_tasks_by_ref(tasks: Sequence[Mapping[str, Any]], ref_obj: Any) -> list[Mapping[str, Any]]:
    """Tasks a ``ref`` filter points at (``docs/web/panel-contract.md`` §6): by task ``name`` and by ``meta`` keys."""
    if not isinstance(ref_obj, Mapping):
        return []
    name = ref_obj.get("name")
    meta = ref_obj.get("meta")
    if not (isinstance(name, str) and name) and not isinstance(meta, Mapping):
        return []
    matched: list[Mapping[str, Any]] = []
    for task in tasks:
        if isinstance(name, str) and name and task.get("name") != name:
            continue
        if isinstance(meta, Mapping):
            task_meta = task.get("meta") if isinstance(task.get("meta"), Mapping) else {}
            if any(str(task_meta.get(key)) != str(value) for key, value in meta.items()):
                continue
        matched.append(task)
    return matched


class TaskLookup:
    """The tasks of one run by what a ``ref`` names (``match_tasks_by_ref``): the task's ``name`` and its ``meta`` keys.

    Finding the tasks of one node then looks at a few tasks instead of at every task of the run: with 240
    nodes and 600 tasks that is 144,000 looks each time the run is read
    (``docs/status/2026-12-23-node-page-work-order.md``, WP7). ``matching`` gives what ``match_tasks_by_ref``
    gives for the same tasks, in the same order.
    """

    def __init__(self, tasks: Sequence[Mapping[str, Any]]) -> None:
        self._tasks = list(tasks)
        self._by_name: dict[str, list[int]] = {}
        self._by_meta: dict[tuple[str, str], list[int]] = {}
        for at, task in enumerate(self._tasks):
            self._by_name.setdefault(str(task.get("name") or ""), []).append(at)
            meta = task.get("meta") if isinstance(task.get("meta"), Mapping) else {}
            for key, value in meta.items():
                self._by_meta.setdefault((str(key), str(value)), []).append(at)

    def matching(self, ref_obj: Any) -> list[Mapping[str, Any]]:
        """The tasks ``ref_obj`` points at, oldest first as given."""
        if not isinstance(ref_obj, Mapping):
            return []
        name, meta = ref_obj.get("name"), ref_obj.get("meta")
        if not (isinstance(name, str) and name) and not isinstance(meta, Mapping):
            return []
        # A ``ref`` value that reads as nothing matches a task that has nothing under that key, and a task
        # that lacks the key is not in the index: every task is looked at
        if isinstance(meta, Mapping) and any(str(value) == "None" for value in meta.values()):
            return match_tasks_by_ref(self._tasks, ref_obj)
        named = self._by_name.get(name, ()) if isinstance(name, str) and name else None
        if not isinstance(meta, Mapping):
            indexes: Sequence[int] = named or ()
        else:
            # Every task the ``ref`` points at is in each of these lists, so it is in the shortest: that is
            # the one gone through
            listed = [self._by_meta.get((str(key), str(value))) or () for key, value in meta.items()]
            if not all(listed):
                return []
            candidates = [*listed, named] if named is not None else listed
            if not candidates:
                return []
            indexes = min(candidates, key=len)
        return match_tasks_by_ref([self._tasks[at] for at in indexes], ref_obj)


def _budget_item(label: str, used: float, limit: float, display: str, said: str) -> dict[str, Any]:
    """One bar of the budget card: ``display`` is what it shows, ``said`` the sentence that explains it."""
    return {
        "label": label,
        "percent": (used / limit) * 100.0,
        "exceeded": used > limit,
        "used": used,
        "limit": limit,
        "display": display,
        "said": said,
    }


def budget_bars(config: Mapping[str, Any], metrics: Mapping[str, Any], task_total: int) -> list[dict[str, Any]]:
    """One bar per limit the person set (``run.budget``, else ``budget``); none means 「不限」."""
    run_config = mapping(config.get("run"))
    run_budget = run_config.get("budget")
    limits = run_budget if isinstance(run_budget, Mapping) else mapping(config.get("budget"))
    out: list[dict[str, Any]] = []
    for key, label, used in (
        ("walltime", "总时长", metrics["wall_seconds"]), ("active_time", "活跃时长", metrics["active_seconds"])
    ):
        if not limits.get(key):
            continue
        try:
            limit = parse_duration_seconds(limits[key])
        except (ValueError, TypeError):
            continue
        if limit > 0:
            out.append(
                _budget_item(
                    label,
                    used,
                    limit,
                    f"{short_duration(used)} / {short_duration(limit)}",
                    f"已用 {short_duration(used)}，上限 {short_duration(limit)}",
                )
            )
    task_limit = limits.get("tasks")
    if isinstance(task_limit, int) and task_limit > 0:
        out.append(
            _budget_item(
                "任务数",
                task_total,
                task_limit,
                f"{task_total} / {task_limit}",
                f"已用 {task_total} 个，上限 {task_limit} 个",
            )
        )
    return out


__all__ = [
    "NO_PROGRESS",
    "TaskLookup",
    "budget_bars",
    "by_when",
    "home_best",
    "home_budget",
    "home_progress",
    "load_views_and_validate",
    "match_tasks_by_ref",
    "name_nodes_after_their_plans",
    "pinned_cards",
    "read_task_plan",
    "summarize_pinned_for_home",
]
