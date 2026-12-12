"""Web panel builders (``po-flow``, ``po-stats``, ``po-trains``) for ``prof_opt``.

Strictly conforms to ``docs/web/panel-contract.md`` §2–§8 and imports ONLY Python
standard library modules and ``grove.api``.
"""

from __future__ import annotations

import math
from typing import Any, Mapping

from grove.api import ContextProtocol, TaskDone, TaskFailed

STEP_ORDER: tuple[tuple[str, str], ...] = (
    ("po_flatten", "勘察与展平"),
    ("po_contract", "契约探测"),
    ("po_baseline", "基线评测"),
    ("po_propose", "结构提案"),
    ("po_probe", "时延实测"),
    ("po_gate", "循环决策"),
    ("po_repair", "故障修复"),
    ("po_report", "总结报告"),
)

EXECUTION_STEP_IDS: frozenset[str] = frozenset(
    {"po_flatten", "po_contract", "po_baseline", "po_propose", "po_probe"}
)
VALID_STATUSES: frozenset[str] = frozenset({"pending", "running", "done", "failed"})

_METRIC_KEYS: tuple[str, ...] = (
    "val_acc",
    "accuracy",
    "acc",
    "metric",
    "score",
    "latency_reduction",
    "makespan",
    "val_loss",
    "loss",
)
_MIN_METRIC_KEYS: frozenset[str] = frozenset({"makespan", "val_loss", "loss"})
_MAX_TABLE_ROWS: int = 1800


def initial_node_statuses() -> dict[str, str]:
    """Return initial ``pending`` status map for all 8 canonical ``prof_opt`` steps."""
    return {step_id: "pending" for step_id, _ in STEP_ORDER}


def _finite_number(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    as_float = float(value)
    return as_float if math.isfinite(as_float) else None


def extract_primary_metric_with_direction(payload: Mapping[str, Any]) -> tuple[float | None, str]:
    """Extract ``(metric_value, direction)`` from a ``train`` ``output_json`` mapping."""
    for key in _METRIC_KEYS:
        if key in payload:
            num = _finite_number(payload[key])
            if num is not None:
                direction = "min" if key in _MIN_METRIC_KEYS else "max"
                return round(num, 6), direction
    for key, val in payload.items():
        if key in ("exit_code", "seed", "epoch", "epochs", "round"):
            continue
        num = _finite_number(val)
        if num is not None:
            lowered = key.lower()
            direction = "min" if ("loss" in lowered or "latency" in lowered or "makespan" in lowered) else "max"
            return round(num, 6), direction
    return None, "max"


def extract_primary_metric(payload: Mapping[str, Any]) -> float | None:
    """Extract a representative finite scalar metric from a ``train`` ``output_json`` mapping."""
    metric, _ = extract_primary_metric_with_direction(payload)
    return metric


def record_spawned_trains(
    state: dict[str, Any],
    *,
    source_node: str,
    round_num: int,
    raw_jobs: list[Mapping[str, Any]],
) -> None:
    """Register newly scheduled background ``train`` tasks into ``state['trains']``."""
    records: list[dict[str, Any]] = state.setdefault("trains", [])
    for job in raw_jobs:
        seq_num = len(records) + 1
        vid_raw = str(job.get("vid") or "").strip()
        vid = vid_raw if vid_raw else f"train-{seq_num:02d}"
        records.append(
            {
                "seq": seq_num,
                "task_id": None,
                "vid": vid,
                "source": source_node,
                "round": int(round_num),
                "status": "running",
                "metric": None,
                "duration": None,
                "outcome": "后台训练中",
            }
        )


def sync_train_task_ids(ctx: ContextProtocol) -> list[dict[str, Any]]:
    """Bind persisted ``TaskView.id`` values to ``state['trains']`` records in creation order."""
    records: list[dict[str, Any]] = ctx.state.setdefault("trains", [])
    known_views = ctx.tasks.list(name="train")

    bound_ids = {r["task_id"] for r in records if isinstance(r.get("task_id"), str) and r["task_id"]}
    unbound_records = [r for r in records if not r.get("task_id")]
    unmatched_views = [v for v in known_views if v.id not in bound_ids]

    for rec, view in zip(unbound_records, unmatched_views):
        rec["task_id"] = view.id
        v_vid = str(view.meta.get("vid") or "").strip()
        if v_vid:
            rec["vid"] = v_vid
        v_st = str(view.status)
        if v_st in ("done", "failed") and rec["status"] == "running":
            rec["status"] = v_st
        elif v_st == "cancelled":
            rec["status"] = "failed"

    # Also include any ad-hoc train tasks registered directly in unit tests
    all_bound_after = {r["task_id"] for r in records if isinstance(r.get("task_id"), str) and r["task_id"]}
    for extra_view in known_views:
        if extra_view.id not in all_bound_after:
            v_st = str(extra_view.status)
            norm_st = "done" if v_st == "done" else ("failed" if v_st in ("failed", "cancelled") else "running")
            seq_num = len(records) + 1
            vid = str(extra_view.meta.get("vid") or "").strip() or extra_view.id
            records.append(
                {
                    "seq": seq_num,
                    "task_id": extra_view.id,
                    "vid": vid,
                    "source": "external",
                    "round": int(ctx.state.get("round", 0)),
                    "status": norm_st,
                    "metric": None,
                    "duration": _finite_number(extra_view.duration),
                    "outcome": "已完成" if norm_st == "done" else ("失败" if norm_st == "failed" else "后台训练中"),
                }
            )
    return records


def record_train_completion(
    ctx: ContextProtocol,
    ev: TaskDone | TaskFailed,
    payload: Mapping[str, Any],
) -> None:
    """Update the matching ``train`` record in ``ctx.state['trains']`` upon terminal event."""
    records = sync_train_task_ids(ctx)
    target: dict[str, Any] | None = None
    for rec in records:
        if rec.get("task_id") == ev.task.id:
            target = rec
            break

    if target is None:
        ev_vid = str(ev.task.meta.get("vid") or "").strip()
        for rec in records:
            if rec.get("status") == "running" and (not ev_vid or rec.get("vid") == ev_vid):
                rec["task_id"] = ev.task.id
                target = rec
                break

    if target is None:
        seq_num = len(records) + 1
        target = {
            "seq": seq_num,
            "task_id": ev.task.id,
            "vid": str(ev.task.meta.get("vid") or "").strip() or ev.task.id,
            "source": "train",
            "round": int(ctx.state.get("round", 0)),
            "status": "running",
            "metric": None,
            "duration": None,
            "outcome": "",
        }
        records.append(target)

    dur = _finite_number(ev.duration)
    target["duration"] = round(dur, 2) if dur is not None else None
    metric, metric_dir = extract_primary_metric_with_direction(payload)
    if metric is not None:
        target["metric"] = metric
        target["metric_dir"] = metric_dir

    if isinstance(ev, TaskDone):
        target["status"] = "done"
        note = str(payload.get("summary") or payload.get("reason") or payload.get("status") or "完成").strip()
        target["outcome"] = note or "完成"
    else:
        target["status"] = "failed"
        target["outcome"] = str(ev.error).strip() or "训练异常终止"


def _downsample_records(ordered: list[dict[str, Any]], limit: int = _MAX_TABLE_ROWS) -> tuple[list[dict[str, Any]], bool]:
    """Deterministically downsample ``ordered`` train records to ``<= limit`` preserving top & latest entries."""
    total = len(ordered)
    if total <= limit:
        return ordered, False
    head_keep = min(64, limit // 4)
    tail_keep = min(64, limit // 4)
    mid_budget = max(1, limit - head_keep - tail_keep)
    mid_pool = ordered[head_keep : total - tail_keep]
    if len(mid_pool) <= mid_budget:
        sampled_mid = mid_pool
    else:
        step = (len(mid_pool) - 1) / max(1, mid_budget - 1)
        idxs = sorted({min(len(mid_pool) - 1, int(round(i * step))) for i in range(mid_budget)})
        sampled_mid = [mid_pool[i] for i in idxs]
    combined = ordered[:head_keep] + sampled_mid + ordered[total - tail_keep :]
    return combined[:limit], True


def _step_edges(step_id: str, after_map: Mapping[str, str], repair_target: str) -> list[dict[str, str]]:
    if step_id in after_map:
        return [
            {"to": after_map[step_id], "kind": "exit"},
            {"to": "po_repair", "kind": "on_error"},
        ]
    if step_id == "po_gate":
        return [
            {"to": "po_propose", "kind": "loop"},
            {"to": "po_report", "kind": "exit"},
        ]
    if step_id == "po_repair":
        loop_to = repair_target if repair_target in EXECUTION_STEP_IDS else "po_propose"
        return [
            {"to": loop_to, "kind": "loop"},
            {"to": "po_report", "kind": "exit"},
        ]
    # po_report is the sole terminal node
    return []


def build_panels(ctx: ContextProtocol, after_map: Mapping[str, str]) -> list[dict[str, Any]]:
    """Construct the complete validated 3-panel snapshot (``po-flow``, ``po-stats``, ``po-trains``)."""
    state = ctx.state
    raw_statuses = state.get("node_statuses")
    statuses: dict[str, str] = (
        {str(k): (str(v) if str(v) in VALID_STATUSES else "pending") for k, v in raw_statuses.items()}
        if isinstance(raw_statuses, Mapping)
        else initial_node_statuses()
    )

    repair_target = str(state.get("failed_node") or "po_propose")
    steps_payload: list[dict[str, Any]] = []
    for step_id, title in STEP_ORDER:
        st_val = statuses.get(step_id, "pending")
        if st_val not in VALID_STATUSES:
            st_val = "pending"
        steps_payload.append(
            {
                "id": step_id,
                "title": title,
                "status": st_val,
                "next": _step_edges(step_id, after_map, repair_target),
                "ref": {"name": step_id},
            }
        )

    po_flow_panel: dict[str, Any] = {
        "id": "po-flow",
        "type": "steps",
        "title": "优化流程",
        "overline": "prof_opt · 8 节点闭环",
        "span": 2,
        "caption": "顺序推进、故障自愈回边与收尾汇总；点击任一节点可在右侧检查器查阅历次派发工单与日志。",
        "data": {"steps": steps_payload},
    }

    records = sync_train_task_ids(ctx)
    total_trains = len(records)
    done_trains = sum(1 for r in records if r.get("status") == "done")
    failed_trains = sum(1 for r in records if r.get("status") == "failed")
    active_trains = sum(1 for r in records if r.get("status") == "running")

    cur_round = int(state.get("round", 0))
    max_rounds = int(ctx.inputs.get("max_rounds", 1))
    idle_cap = int(ctx.inputs.get("idle_round_cap", 5))
    cur_node = str(state.get("node") or "po_flatten")
    repair_count = int(state.get("repair_count", 0))

    if statuses.get("po_report") == "done":
        phase_label = "已完成"
    elif state.get("retry"):
        phase_label = "待人工恢复"
    elif state.get("closing"):
        phase_label = "等待训练收尾" if active_trains > 0 else "汇总判定"
    elif cur_node == "po_repair":
        phase_label = "故障自愈"
    elif cur_node in ("po_flatten", "po_contract", "po_baseline"):
        phase_label = "基线准备"
    else:
        phase_label = "变体迭代"

    po_stats_panel: dict[str, Any] = {
        "id": "po-stats",
        "type": "stats",
        "title": "关键指标",
        "overline": "prof_opt · 概览",
        "span": 2,
        "data": {
            "items": [
                {
                    "id": "round",
                    "value": f"{cur_round}/{max_rounds}",
                    "caption": "当前轮次",
                    "compare": f"节点 {cur_node}",
                    "pin": True,
                },
                {
                    "id": "trains",
                    "value": f"{done_trains}/{total_trains}",
                    "caption": "后台训练",
                    "compare": f"在飞 {active_trains} · 失败 {failed_trains}",
                    "pin": True,
                },
                {
                    "id": "repairs",
                    "value": repair_count,
                    "caption": "自愈修复",
                    "compare": "累计触发次数",
                    "pin": False,
                },
                {
                    "id": "phase",
                    "value": phase_label,
                    "caption": "闭环阶段",
                    "compare": f"空轮上限 {idle_cap}",
                    "pin": False,
                },
            ]
        },
    }

    scored_dirs = [
        str(r.get("metric_dir") or "max")
        for r in records
        if _finite_number(r.get("metric")) is not None
    ]
    table_direction = "min" if (scored_dirs and all(d == "min" for d in scored_dirs)) else "max"

    def _row_sort_key(rec: Mapping[str, Any]) -> tuple[int, float, int]:
        m_val = _finite_number(rec.get("metric"))
        seq_val = int(rec.get("seq", 0))
        if m_val is None:
            return (1, 0.0, seq_val)
        ranked = m_val if table_direction == "min" else -m_val
        return (0, ranked, seq_val)

    ordered_records = sorted(records, key=_row_sort_key)
    shown_records, was_sampled = _downsample_records(ordered_records)

    table_rows: list[list[str | int | float | None]] = []
    for rec in shown_records:
        metric_val = _finite_number(rec.get("metric"))
        dur_val = _finite_number(rec.get("duration"))
        table_rows.append(
            [
                str(rec.get("vid") or "—"),
                str(rec.get("source") or "—"),
                int(rec.get("round", 0)),
                str(rec.get("status") or "running"),
                metric_val,
                dur_val,
                str(rec.get("outcome") or "—"),
            ]
        )

    trains_caption = "达标变体与基线异步占卡执行完整训练，不阻塞下一轮结构提案。"
    if was_sampled:
        trains_caption += "（已抽样）"

    po_trains_panel: dict[str, Any] = {
        "id": "po-trains",
        "type": "table",
        "title": "后台训练队列与结果",
        "overline": "prof_opt · 异步训练",
        "span": 2,
        "caption": trains_caption,
        "data": {
            "columns": ["变体", "来源", "轮次", "状态", "主要指标", "耗时(s)", "结果说明"],
            "rows": table_rows,
            "highlight": 4,
            "direction_col": 4,
            "direction": table_direction,
        },
    }

    return [po_flow_panel, po_stats_panel, po_trains_panel]


__all__ = [
    "EXECUTION_STEP_IDS",
    "STEP_ORDER",
    "build_panels",
    "extract_primary_metric",
    "extract_primary_metric_with_direction",
    "initial_node_statuses",
    "record_spawned_trains",
    "record_train_completion",
    "sync_train_task_ids",
]
