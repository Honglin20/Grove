"""The home table's progress, best and budget in a method's own units, never in task counts (WP13 of the
``docs/status/2026-12-23-node-page-work-order.md``, A13.1–A13.5)."""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from typing import Any

from grove.runtime.baseline import baseline_record
from grove.web.payload import build_run_summary
from grove.web.views import NO_PROGRESS, home_best, home_budget, home_progress, summarize_pinned_for_home

# What nas_agent pins once the baseline is measured and one candidate is in the air
NAS_AGENT = [
    {
        "id": "best_primary",
        "caption": "最优 accuracy",
        "metric": "accuracy",
        "best": True,
        "value": "—",
        "compare": "尚无方案超过基线",
        "pin": True,
    },
    {
        "id": "arch_progress",
        "caption": "架构探索进度",
        "value": 3,
        "total": 16,
        "unit": "个方案",
        "progress": True,
        "compare": "已完成 2 / 16 · 已开始 1 · 进行中 1",
        "pin": True,
    },
]
# What greedy pinned before its progress item said ``progress``
GREEDY_BEFORE = [
    {"id": "candidate_progress", "caption": "候选进度", "value": "10/10", "compare": "已完成 5 轮", "pin": True}
]
# What evoresearch pinned in the run of 2026-12-23 08:19: a count of proposals and the front
EVORESEARCH_BEFORE = [
    {"id": "proposals", "caption": "已接收提案", "value": 4, "pin": True},
    {"id": "frontier", "caption": "主指标前沿", "value": "baseline", "pin": True},
]
BASELINE = baseline_record("基线：未改动的代码", {"accuracy": 0.9914})


def _stats(items: list[dict[str, Any]]) -> dict[str, Any]:
    return {"id": "nas-stats", "type": "stats", "title": "关键数字", "data": {"items": items}}


def _lineage(results: list[float | None]) -> dict[str, Any]:
    nodes = [
        {
            "id": f"a{index:04d}",
            "label": f"方案 {index}",
            "name": f"方案 {index}",
            "state": "done" if value else "running",
        }
        for index, value in enumerate(results, start=1)
    ]
    for node, value in zip(nodes, results, strict=True):
        if value is not None:
            node["metrics"] = [{"id": "accuracy", "label": "accuracy", "value": value, "direction": "max"}]
    return {"id": "nas-lineage", "type": "lineage", "title": "谱系", "data": {"nodes": nodes}}


def _run_dir(
    base: Path,
    *,
    tasks: list[str],
    panels: list[dict[str, Any]],
    budget: dict[str, Any] | None = None,
    wall_seconds: float = 0.0,
) -> Path:
    """A finished run's directory as the home table reads it: its database with one run and its tasks, its panels."""
    project = base / "proj"
    run_dir = project / ".grove" / "runs" / "r-1"
    run_dir.mkdir(parents=True)
    config: dict[str, Any] = {"inputs": {"goal": "aite_link_adaptation。目标：链路时延减半，准确率不降。"}}
    if budget is not None:
        config["run"] = {"budget": budget}
    conn = sqlite3.connect(str(run_dir / "grove.db"))
    try:
        conn.executescript(
            """
            CREATE TABLE runs (
                run_id TEXT PRIMARY KEY, method_name TEXT NOT NULL, method_dir TEXT NOT NULL,
                project_dir TEXT NOT NULL, status TEXT NOT NULL, config_json TEXT NOT NULL,
                headline TEXT NOT NULL DEFAULT '', wall_seconds REAL NOT NULL DEFAULT 0.0,
                active_seconds REAL NOT NULL DEFAULT 0.0, created_at REAL NOT NULL DEFAULT 0.0,
                updated_at REAL NOT NULL DEFAULT 0.0, finished_at REAL, finish_reason TEXT
            );
            CREATE TABLE tasks (task_id TEXT PRIMARY KEY, run_id TEXT NOT NULL, status TEXT NOT NULL);
            """
        )
        conn.execute(
            "INSERT INTO runs VALUES "
            "('r-1', 'nas_agent', 'methods/nas_agent', ?, 'running', ?, '', ?, ?, 1.0, 2.0, NULL, NULL)",
            (str(project), json.dumps(config), wall_seconds, wall_seconds / 2),
        )
        conn.executemany(
            "INSERT INTO tasks VALUES (?, 'r-1', ?)",
            [(f"t-{index:04d}", status) for index, status in enumerate(tasks, start=1)],
        )
        conn.commit()
    finally:
        conn.close()
    (run_dir / "views.json").write_text(json.dumps({"panels": panels}, ensure_ascii=False), encoding="utf-8")
    return run_dir


# ---------- A13.1 progress in the method's own units ----------


def test_progress_is_read_in_the_methods_own_units() -> None:
    progress = home_progress(NAS_AGENT)
    assert (progress["done"], progress["total"], progress["unit"], progress["text"]) == (
        3,
        16,
        "个方案",
        "3 / 16 个方案",
    )
    # An older run's ratio under a caption that counts candidates is read the same way
    older = home_progress(GREEDY_BEFORE)
    assert older["text"] == "10 / 10 个候选"
    # An older nas_agent run says 「1/16」 under 「架构探索进度」: architectures, then
    older_nas = home_progress([{"id": "arch_progress", "caption": "架构探索进度", "value": "1/16", "pin": True}])
    assert older_nas["text"] == "1 / 16 个方案"
    assert "任务" not in progress["text"] + older["text"]


# ---------- A13.2 no total: how much is done; nothing: said so; never a task count ----------


def test_without_a_total_the_progress_says_how_much_is_done_and_never_a_task_count(tmp_path: Path) -> None:
    no_total = [{"id": "proposals", "caption": "提案进度", "value": 5, "unit": "个提案", "progress": True, "pin": True}]
    progress = home_progress(no_total)
    assert progress["text"] == "已完成 5 个提案" and progress["total"] is None
    # A method that pinned no progress: the base layer counts the nodes that carry a result
    from_nodes = home_progress(EVORESEARCH_BEFORE, nodes_with_result=4)
    assert (from_nodes["source"], from_nodes["text"]) == ("nodes", "已出结果 4 个候选")
    # Nothing at all says so
    assert home_progress(EVORESEARCH_BEFORE) is None
    assert summarize_pinned_for_home(EVORESEARCH_BEFORE) == (NO_PROGRESS, "")
    # The whole row: the task counts change, the reading does not
    panels = [_stats(EVORESEARCH_BEFORE), _lineage([0.98, 0.97, 0.99, 0.965])]
    few = build_run_summary(_run_dir(tmp_path / "few", tasks=["done", "running"], panels=panels))
    many = build_run_summary(_run_dir(tmp_path / "many", tasks=["done"] * 7 + ["running"] * 2, panels=panels))
    assert (few["task_counts"]["total"], many["task_counts"]["total"]) == (2, 9)
    assert few["progress_text"] == many["progress_text"] == "已出结果 4 个候选"
    bare = build_run_summary(_run_dir(tmp_path / "bare", tasks=["done"], panels=[_stats(EVORESEARCH_BEFORE)]))
    assert bare["progress"] is None and bare["progress_text"] == NO_PROGRESS


# ---------- A13.3 the best is what the method declared the best ----------


def test_the_best_is_only_what_the_method_declared_to_be_the_best() -> None:
    # A count of proposals and the front are not a best, whatever number they show
    assert home_best(EVORESEARCH_BEFORE) is None
    assert summarize_pinned_for_home(EVORESEARCH_BEFORE)[1] == ""
    # Declared the best with nobody holding it yet: said in words, and it is no number
    waiting = home_best(NAS_AGENT, BASELINE)
    assert waiting["value"] is None and waiting["text"] == "尚无方案超过基线"
    assert summarize_pinned_for_home(NAS_AGENT)[1] == ""
    # Held: the metric, its reading and how far it is from the baseline
    held = [{**NAS_AGENT[0], "value": 0.9925, "compare": "a0003 · 比基线高 0.0011"}]
    best = home_best(held, BASELINE)
    assert (best["value"], best["metric"], best["delta"]) == (0.9925, "accuracy", 0.9925 - 0.9914)
    assert best["text"] == "accuracy 0.9925 · 比基线高 0.0011"
    assert summarize_pinned_for_home(held)[1] == "0.9925"
    # Below the baseline reads as below, to a method that counts down
    lower = home_best(
        [
            {
                "id": "best_fitness",
                "caption": "最优 mse",
                "metric": "mse",
                "best": True,
                "value": "5.50",
                "pin": True,
            }
        ],
        baseline_record("基线：起始代码", {"mse": 6.8}),
    )
    assert lower["text"] == "mse 5.50 · 比基线低 1.3" and lower["delta"] == 5.5 - 6.8


# ---------- A13.5 what a run with limits has used of them ----------


def test_a_run_with_limits_shows_what_it_used_of_them_and_one_without_has_no_such_line(tmp_path: Path) -> None:
    limited = build_run_summary(
        _run_dir(
            tmp_path / "limited",
            tasks=["done"] * 3 + ["running"] * 3,
            panels=[_stats(NAS_AGENT)],
            budget={"walltime": "2h", "tasks": 50},
            wall_seconds=754.0,
        )
    )
    assert limited["budget"]["text"] == "总时长 12m34s / 2h00m · 任务数 6 / 50"
    assert limited["budget"]["items"] == [
        {"caption": "总时长", "used": "12m34s", "total": "2h00m"},
        {"caption": "任务数", "used": "6", "total": "50"},
    ]
    free = build_run_summary(_run_dir(tmp_path / "free", tasks=["done"], panels=[_stats(NAS_AGENT)]))
    assert free["budget"] is None
    assert home_budget({"run": {"budget": {}}}, {"wall_seconds": 1.0, "active_seconds": 0.0}, 3) is None


def test_a_rows_goal_is_the_sentence_that_says_what_the_run_is_for(tmp_path: Path) -> None:
    row = build_run_summary(_run_dir(tmp_path, tasks=["done"], panels=[_stats(NAS_AGENT)]))
    assert row["goal_short"] == "目标：链路时延减半，准确率不降。"
    assert json.dumps([row["progress"], row["best"], row["budget"]], ensure_ascii=False)
