"""What a method pinned and what its agents planned: ``views.json`` validated, the statistics the home table
quotes from it, each task's ``plan.md``, and the limits a person set (the budget card)."""


from __future__ import annotations

import json
import re
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from grove.plot.validator import PanelValidator
from grove.spec import PanelType, parse_duration_seconds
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


def summarize_pinned_for_home(
    pinned: Sequence[Mapping[str, Any]],
    *,
    done_tasks: int,
    total_tasks: int,
) -> tuple[str, str]:
    """Derive ``(progress_text, best_text)`` for Home table (`docs/web/pages.md` §2.1).

    Purely structural and domain-agnostic: ``best_text`` is only filled from an item that declares
    itself the best (id/caption cue such as ``best`` / ``最优``) or, failing that, from a plain scalar
    that is neither a ratio (``"3/3"``, ``unit="/20"``) nor a counter/progress item. When no best is
    pinned it stays empty ("没钉时留空"); ratio and counter items may only feed ``progress_text``.
    """
    prog_text = ""
    best_text = ""
    scalar_candidates: list[str] = []
    extra_progress: list[str] = []

    for item in pinned:
        toks = _pin_id_tokens(str(item.get("id") or ""))
        cap = str(item.get("caption") or "")
        raw_val = item.get("value")
        val = str(raw_val if raw_val is not None else "")
        unit = str(item.get("unit") or "")
        disp = f"{val}{unit}".strip()
        if not disp:
            continue

        is_ratio = "/" in val or unit.strip().startswith("/")
        is_count = bool(toks & _PIN_COUNT_ID_TOKENS) or any(k in cap for k in _PIN_COUNT_CAPTION_CUES)
        is_best = (
            item.get("best") is True
            or str(item.get("role") or "") == "best"
            or bool(toks & _PIN_BEST_ID_TOKENS)
            or any(k in cap for k in _PIN_BEST_CAPTION_CUES)
        )
        labelled = f"{cap} {disp}".strip() if cap else disp

        if is_best and not is_ratio:
            if not best_text:
                best_text = disp
        elif is_count or is_ratio:
            if not prog_text:
                prog_text = labelled
            else:
                extra_progress.append(labelled)
        else:
            scalar_candidates.append(disp)

    if not best_text:
        for cand in scalar_candidates:
            best_text = cand
            break

    if not prog_text:
        prog_text = f"已完成 {done_tasks} / {total_tasks} 个任务" if total_tasks > 0 else "已完成 0 个任务"
    return prog_text, best_text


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


_PLAN_MARKUP_RE: re.Pattern[str] = re.compile(r"[`*_]{1,3}")


def _clip_plan(text: str, limit: int) -> str:
    return text if len(text) <= limit else f"{text[: limit - 1]}…"


def read_task_plan(run_dir: Path, task_id: str, *, limit: int = 80) -> str:
    """The sentence an agent wrote to ``tasks/<task_id>/plan.md`` before starting, or ``""``.

    Agents write Markdown: a heading such as ``## 目的`` on the first line and the sentence under it. The first
    line that is not a heading is the plan; a file of headings only gives its first heading.
    """
    path = run_dir / "tasks" / task_id / "plan.md"
    try:
        if not path.is_file():
            return ""
        headings: list[str] = []
        for raw_line in path.read_text(encoding="utf-8", errors="replace").splitlines():
            stripped = raw_line.strip()
            text = _PLAN_MARKUP_RE.sub("", stripped.lstrip("#>*+- ").strip())
            text = " ".join(text.split())
            if not text:
                continue
            if stripped.startswith("#"):
                headings.append(text)
                continue
            return _clip_plan(text, limit)
        return _clip_plan(headings[0], limit) if headings else ""
    except OSError:
        return ""
    return ""


def name_nodes_after_their_plans(
    process_panel: dict[str, Any], run_dir: Path, tasks: Sequence[Mapping[str, Any]]
) -> int:
    """Rename tree nodes whose agent stated a purpose in ``plan.md``: the agent's own words outrank the method's label.

    A node's ``ref`` names its tasks. Primary code/artifact tasks are tried before JSON-only auxiliary tasks, and an
    existing explicit node name is never overwritten by a JSON-only auxiliary task's ``plan.md``.
    """
    if process_panel.get("type") != PanelType.LINEAGE:
        return 0
    data = process_panel.get("data")
    if not isinstance(data, dict):
        return 0
    nodes = data.get("nodes")
    if not isinstance(nodes, list):
        return 0
    agent_tasks = [t for t in tasks if t.get("kind") == "agent"]
    agent_tasks.sort(key=lambda t: float(t.get("created_at") or 0.0))
    renamed = 0
    for node in nodes:
        if not isinstance(node, dict):
            continue
        matched = match_tasks_by_ref(agent_tasks, node.get("ref"))
        primary = [t for t in matched if t.get("has_artifact", True)]
        auxiliary = [t for t in matched if not t.get("has_artifact", True)]
        existing_name = str(node.get("name") or "").strip()
        search_order = primary if existing_name else [*primary, *auxiliary]
        for task in search_order:
            plan = read_task_plan(run_dir, str(task.get("task_id") or ""))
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
    "budget_bars",
    "load_views_and_validate",
    "match_tasks_by_ref",
    "name_nodes_after_their_plans",
    "pinned_cards",
    "read_task_plan",
    "summarize_pinned_for_home",
]
