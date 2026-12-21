"""Four-dimensional academic runtime telemetry and budget guardrails (`BudgetTracker`).

Implements `BudgetTrackerProtocol` (grove-v3.md §3.5, §5.6; master-plan.md §4.1):
- `wall_seconds`: `max(0.0, now - created_at)`.
- `active_seconds`: exact 1D interval union (`merge_intervals`) across business `dispatches`
  and `jobs` — offline gaps contribute `0.0` and concurrent tasks do not double-count.
- `agent_seconds`: sum of business subagent dispatch execution durations.
- `resource_seconds`: per `pool_name`, `sum(token_count * overlap_duration)` across resource
  `leases` and `jobs` (intersecting job-bound leases with actual job execution windows so
  delayed offline reconciliation never inflates hardware accounting).
- `exceeded_reason`: checks `walltime`, `active_time`, and `tasks` against `budget_config`.
Contains zero domain-specific or method-specific vocabulary.
"""

from __future__ import annotations

import json
import math
from collections.abc import Iterable, Mapping, Sequence
from typing import Any

from grove.runtime._contracts import (
    DispatchRow,
    FourDimMetrics,
    JobRow,
    LeaseRow,
)
from grove.spec import ACTIVE_JOB_STATUSES, DispatchStatus, parse_duration_seconds

_NON_BUSINESS_TASK_IDS: frozenset[str] = frozenset({"grove-waiter"})
_NON_RESOURCE_HOLDER_KINDS: frozenset[str] = frozenset({"waiter"})


def merge_intervals(intervals: Iterable[tuple[float, float]]) -> list[tuple[float, float]]:
    """Compute the exact 1D union of closed/half-open time intervals `[start, end]`."""
    valid: list[tuple[float, float]] = []
    for start, end in intervals:
        s = float(start)
        e = float(end)
        if math.isfinite(s) and math.isfinite(e) and e > s:
            valid.append((s, e))

    if not valid:
        return []

    valid.sort(key=lambda pair: (pair[0], pair[1]))
    merged: list[tuple[float, float]] = [valid[0]]
    for start, end in valid[1:]:
        prev_start, prev_end = merged[-1]
        if start <= prev_end:
            if end > prev_end:
                merged[-1] = (prev_start, end)
        else:
            merged.append((start, end))
    return merged


def _dispatch_interval(disp: DispatchRow, *, created_at: float, now: float) -> tuple[float, float] | None:
    if disp.task_id in _NON_BUSINESS_TASK_IDS:
        return None
    start = max(created_at, float(disp.started_at))
    if disp.finished_at is not None:
        end = min(now, float(disp.finished_at))
    elif disp.duration_seconds is not None and disp.status != DispatchStatus.RUNNING:
        end = min(now, float(disp.started_at) + float(disp.duration_seconds))
    elif disp.status == DispatchStatus.RUNNING:
        end = now
    else:
        return None
    return (start, end) if end > start else None


def _dispatch_duration(disp: DispatchRow, *, now: float) -> float:
    if disp.task_id in _NON_BUSINESS_TASK_IDS:
        return 0.0
    if disp.duration_seconds is not None:
        val = float(disp.duration_seconds)
        return val if (math.isfinite(val) and val > 0.0) else 0.0
    if disp.finished_at is not None:
        return max(0.0, float(disp.finished_at) - float(disp.started_at))
    if disp.status == DispatchStatus.RUNNING:
        return max(0.0, now - float(disp.started_at))
    return 0.0


def _job_interval(job: JobRow, *, created_at: float, now: float) -> tuple[float, float] | None:
    start = max(created_at, float(job.started_at))
    if job.finished_at is not None:
        end = min(now, float(job.finished_at))
    elif job.status in ACTIVE_JOB_STATUSES:
        end = now
    elif job.heartbeat_at is not None:
        end = min(now, float(job.heartbeat_at))
    else:
        return None
    return (start, end) if end > start else None


def _overlap_duration(a: tuple[float, float], b: tuple[float, float]) -> float:
    lo = max(a[0], b[0])
    hi = min(a[1], b[1])
    return (hi - lo) if hi > lo else 0.0


def _accumulate_lease_seconds(
    leases: Sequence[LeaseRow],
    jobs: Sequence[JobRow],
    job_intervals_by_id: Mapping[str, tuple[float, float]],
    base_created: float,
    eval_now: float,
) -> tuple[dict[str, float], set[str]]:
    resource_totals: dict[str, float] = {}
    jobs_covered: set[str] = set()
    known_job_ids = {j.job_id for j in jobs}

    for lease in leases:
        if lease.holder_kind in _NON_RESOURCE_HOLDER_KINDS or lease.pool_name.startswith("__"):
            continue
        l_start = max(base_created, float(lease.acquired_at))
        l_end = min(eval_now, float(lease.released_at)) if lease.released_at is not None else eval_now
        if l_end <= l_start:
            if lease.holder_kind == "job":
                jobs_covered.add(lease.holder_id)
            continue

        if lease.holder_kind == "job" and lease.holder_id in job_intervals_by_id:
            jobs_covered.add(lease.holder_id)
            dur = _overlap_duration((l_start, l_end), job_intervals_by_id[lease.holder_id])
        elif lease.holder_kind == "job" and lease.holder_id in known_job_ids:
            jobs_covered.add(lease.holder_id)
            dur = 0.0
        else:
            dur = l_end - l_start

        if dur > 0.0:
            resource_totals[lease.pool_name] = resource_totals.get(lease.pool_name, 0.0) + dur
    return resource_totals, jobs_covered


def _accumulate_unleased_job_seconds(
    jobs: Sequence[JobRow],
    job_intervals_by_id: Mapping[str, tuple[float, float]],
    jobs_covered: set[str],
    resource_totals: dict[str, float],
) -> None:
    """Fallback for jobs carrying `resources_json` without explicit LeaseRow entries."""
    for job in jobs:
        if job.job_id in jobs_covered or not job.resources_json:
            continue
        j_iv = job_intervals_by_id.get(job.job_id)
        if j_iv is None or (j_iv[1] - j_iv[0]) <= 0.0:
            continue
        try:
            parsed_res = json.loads(job.resources_json)
        except (ValueError, TypeError):
            continue
        if not isinstance(parsed_res, Mapping):
            continue
        job_dur = j_iv[1] - j_iv[0]
        for pool_name, count in parsed_res.items():
            p_str = str(pool_name).strip()
            if p_str and not isinstance(count, bool) and isinstance(count, (int, float)) and count > 0:
                resource_totals[p_str] = resource_totals.get(p_str, 0.0) + (float(count) * job_dur)


class BudgetTracker:
    """Domain-neutral 4D runtime accounting and base guardrail evaluator."""

    def compute_metrics(
        self,
        *,
        created_at: float,
        now: float,
        dispatches: Sequence[DispatchRow],
        jobs: Sequence[JobRow],
        leases: Sequence[LeaseRow],
    ) -> FourDimMetrics:
        base_created = float(created_at)
        eval_now = max(base_created, float(now))
        wall_seconds = max(0.0, eval_now - base_created)

        active_raw_intervals: list[tuple[float, float]] = []
        agent_seconds = 0.0

        for disp in dispatches:
            d_iv = _dispatch_interval(disp, created_at=base_created, now=eval_now)
            if d_iv is not None:
                active_raw_intervals.append(d_iv)
            agent_seconds += _dispatch_duration(disp, now=eval_now)

        job_intervals_by_id: dict[str, tuple[float, float]] = {}
        for job in jobs:
            j_iv = _job_interval(job, created_at=base_created, now=eval_now)
            if j_iv is not None:
                active_raw_intervals.append(j_iv)
                job_intervals_by_id[job.job_id] = j_iv

        merged_active = merge_intervals(active_raw_intervals)
        active_seconds = min(wall_seconds, sum(end - start for start, end in merged_active))

        resource_totals, jobs_covered = _accumulate_lease_seconds(
            leases, jobs, job_intervals_by_id, base_created, eval_now
        )
        _accumulate_unleased_job_seconds(jobs, job_intervals_by_id, jobs_covered, resource_totals)

        return FourDimMetrics(
            wall_seconds=wall_seconds,
            active_seconds=active_seconds,
            agent_seconds=agent_seconds,
            resource_seconds=resource_totals,
        )

    def exceeded_reason(
        self,
        *,
        metrics: FourDimMetrics,
        total_tasks: int,
        budget_config: Mapping[str, Any],
    ) -> str | None:
        if not budget_config:
            return None

        raw_wall = budget_config.get("walltime")
        if raw_wall is None:
            raw_wall = budget_config.get("wall_seconds")
        if raw_wall is not None and raw_wall != "":
            wall_limit = parse_duration_seconds(raw_wall)
            if metrics.wall_seconds >= wall_limit:
                return f"walltime_exceeded ({metrics.wall_seconds:.1f}s >= {wall_limit:.1f}s)"

        raw_active = budget_config.get("active_time")
        if raw_active is None:
            raw_active = budget_config.get("active_seconds")
        if raw_active is not None and raw_active != "":
            active_limit = parse_duration_seconds(raw_active)
            if metrics.active_seconds >= active_limit:
                return f"active_time_exceeded ({metrics.active_seconds:.1f}s >= {active_limit:.1f}s)"

        raw_tasks = budget_config.get("tasks")
        if raw_tasks is None:
            raw_tasks = budget_config.get("max_tasks")
        if raw_tasks is not None and raw_tasks != "":
            if isinstance(raw_tasks, bool):
                raise TypeError("budget.tasks cannot be a boolean")
            if isinstance(total_tasks, bool):
                raise TypeError("total_tasks cannot be a boolean")
            max_tasks = int(raw_tasks)
            if max_tasks <= 0:
                raise ValueError(f"budget.tasks must be > 0, got {raw_tasks!r}")
            if int(total_tasks) >= max_tasks:
                return f"tasks_exceeded ({int(total_tasks)} >= {max_tasks})"

        return None


__all__ = ["BudgetTracker", "merge_intervals"]
