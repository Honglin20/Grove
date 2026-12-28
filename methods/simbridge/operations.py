"""Run-local receipts, one-shot reconciliation and adaptive simulation admission."""

from __future__ import annotations

import json
from collections.abc import Mapping
from pathlib import Path

from grove.api import ContextProtocol, Task, parse_duration_seconds

from . import scoring

SIM_STAGES = ("fast_simulating", "monitoring", "simulating")
ACTIVE = {"submitted", "running", "queued", "cancel_pending", "unknown"}
DEFERRED = {"deferred", "deferred_no_resource", "resource_busy", "rate_limited"}


def resources(s: dict, report: Mapping, now: float) -> None:
    cluster = s["cluster"]
    free = report.get("observed_free_devices")
    if scoring.is_num(free) and free >= 0:
        cluster.update(observed_free_slots=int(free), observed_at=now)
        if free > 0:
            cluster.update(saturated=False, defer_count=0)
    pools = report.get("cluster_pools")
    if isinstance(pools, Mapping):
        cluster.update(pools={str(k): str(v)[:240] for k, v in pools.items()}, observed_at=now)


def receipt(ctx: ContextProtocol, mid: str, name: str, report: Mapping, source: str) -> None:
    s = ctx.state
    m = s["models"].get(mid, {})
    backend = str(report.get("backend") or "unspecified")
    handle = str(report.get("job_id") or "")
    status = str(report.get("status") or "unknown")
    key = str(m.get("submission_key") or f"{ctx.paths.run_dir.name}/{mid}/{name}")
    if not handle or backend == "unspecified":
        status = "unknown"
    s["jobs"][mid] = {
        "name": name,
        "job_id": handle,
        "backend": backend,
        "source": source,
        "submission_key": key,
        "status": status,
        "started": ctx.wall_seconds,
        "island": m.get("island", "baseline"),
        "device": str(report.get("device") or ""),
        "progress": str(report.get("progress") or "")[:180],
        "tier": "fast" if name == "sim_fast" else "full",
        "cases": m.get("expected_cases", []),
        "change": m.get("change_tag"),
        "details": str(report.get("notes") or report.get("reason") or "")[:300],
    }


def local_job(ctx: ContextProtocol, m: dict, attempt: str) -> None:
    path = Path(ctx.paths.run_dir) / "simbridge" / "models" / m["id"] / attempt
    ctx.state["jobs"][m["id"]] = {
        "name": "model_train",
        "job_id": attempt,
        "backend": "Grove",
        "local": str(path),
        "status": "running",
        "started": ctx.wall_seconds,
        "island": m["island"],
        "change": m["change_tag"],
    }


def arm(ctx: ContextProtocol) -> list[Task]:
    s = ctx.state
    jobs = s["jobs"]
    c = s["cluster"]
    retry = c.get("saturated") and any(m["stage"] == "ready_train" for m in s["models"].values())
    if s.get("watch_pending") or not (jobs or retry or s.get("sim_paused")):
        return []
    local_only = [v["local"] for v in jobs.values() if v.get("local")]
    if len(local_only) != len(jobs) or c.get("saturated") or s.get("sim_paused"):
        local_only = []
    delay = s["cfg"]["poll_seconds"]
    if not jobs and c.get("saturated"):
        delay *= 2 ** min(3, max(0, c["defer_count"] - 1))
    s["watch_pending"] = True
    return [
        Task(
            kind="script",
            name="watch_tick",
            title="等待下一次作业巡检",
            argv=[
                "$GROVE_PYTHON",
                str(Path(ctx.paths.method_dir) / "scripts" / "watch_tick.py"),
                "--wait",
                str(delay),
                "--out",
                "$OUTPUT_JSON",
            ],
            env={"SIMBRIDGE_LOCAL_ONLY": json.dumps(local_only)},
            timeout=delay + 60,
            meta={"node_id": "director", "local_only": bool(local_only)},
        )
    ]


def inspect_jobs(ctx: ContextProtocol, live: list[str] | None) -> list[Task]:
    s = ctx.state
    s["watch_pending"] = False
    s["sim_paused"] = False
    cluster = s["cluster"]
    if cluster["saturated"]:
        # Allow exactly one fresh placement probe until a backend reports capacity.
        cluster["probe"] = True
    pending = {}
    for mid, row in s["jobs"].items():
        if live is not None and row.get("local") and row["local"] not in live:
            continue
        timeout = s["cfg"]["train_timeout" if row["name"] in ("model_train", "train_runner") else "sim_timeout"]
        pending[mid] = {**row, "overdue": ctx.wall_seconds - row["started"] > parse_duration_seconds(timeout)}
    if not pending:
        return []
    s["watch_pending"] = True
    work = Path(ctx.paths.work_dir)
    base = s["models"].get("M000", {})
    brief = (
        "BATCH INSPECTION ONLY. Read all listed jobs once, then return immediately. Never launch new jobs.\n"
        f"Execution notes: {s['plumb'].get('execution_notes') or s['cfg']['execution_notes']}\n"
        f"Run work: {work}; vault: {ctx.paths.run_dir}/simbridge/models; baseline: {base.get('train_val')} "
        f"({s['plumb'].get('train_metric')}, {s['plumb'].get('train_direction')}). "
        f"Device register: {work}/commons/cluster_status.json; "
        f"claim tool: {ctx.paths.method_dir}/scripts/cluster_claim.py.\n"
        f"Jobs by model: {json.dumps(pending, ensure_ascii=False)}\n"
        "Read the original submission order for artifact destinations. Compare like-for-like curves, training phases, "
        "loss changes, proxy and simulation history. Decide whether to stop individually. No fixed accuracy threshold. "
        "For local jobs read local/train.log. To request early stop write the reason in local/stop.request only. "
        "For remote jobs check the exact backend and handle. "
        "Find lost jobs by submission_key and echo this key in the receipt. "
        "Cancel only a verified matching training job; never power off hardware. Keep cancel_pending until termination "
        "is confirmed. Only then release its claim. Preserve traceback, log path, diagnosis and suggested repair. "
        "Check overdue jobs for stalls. Explain the decision to keep or stop each overdue training. "
        "Fetch completed artifacts and all case scores. Never edit cases or run additional simulations.\n"
        "Deliver observations.json with jobs keyed by model ID, echo job_id and backend. Each value uses status "
        "running, queued, unknown, cancel_pending, early_stopped, failed or completed. Include progress and reason. "
        "For completed training include full_trained=true, train_val, artifact_dir, anon_artifact_dir. "
        "For completed simulation include ok=true, sim_gain, cases. Also report current cluster_pools and "
        "observed_free_devices at top level. No waiting. Call grove_done."
    )
    return [
        Task(
            kind="agent",
            name="inspect_jobs",
            role="train_runner",
            title=f"批量检查 {len(pending)} 个作业与资源",
            brief=brief,
            deliverables=["observations.json"],
            timeout="10m",
            meta={
                "node_id": "director",
                "dispatch_priority": 100,
                "handles": {k: v.get("source", v["job_id"]) for k, v in pending.items()},
            },
        )
    ]


def sim_count(s: dict) -> int:
    return int(s["wb_sim_busy"]) + sum(m["stage"] in SIM_STAGES for m in s["models"].values())


def observe_capacity(s: dict, *, congested: bool = False, completed: bool = False) -> None:
    """Learn only from actual running jobs. An accepted queue ticket does not establish capacity."""
    cap = s["capacity"]
    if s["cfg"]["sim_slots"]:
        return
    sims = [j for j in s["jobs"].values() if j["name"] not in ("train_runner", "model_train")]
    running = sum(j["status"] == "running" for j in sims)
    queued = sum(j["status"] == "queued" for j in sims)
    cap["peak"] = max(cap["peak"], running)
    if congested or queued:
        cap["window"] = max(1, min(cap["window"] - 1, running or 1))
        cap["stable"] = cap["window"]
        cap["congestion"] = cap.get("congestion", 0) + 1
        s["sim_paused"] = True
    elif not s.get("sim_paused") and (running >= cap["window"] or (completed and not sims and cap["window"] == 1)):
        cap["stable"] = cap["window"]
        cap["window"] += 1
    else:
        return
    cap["seq"] = cap.get("seq", 0) + 1
    cap["dirty"] = True


def cases_valid(s: dict, report: Mapping, expected: list[str], *, full: bool) -> bool:
    cases = report.get("cases")
    if report.get("sim_tier", "full" if full else "fast") != ("full" if full else "fast"):
        return False
    if report.get("ok") is not True or not scoring.is_num(report.get("sim_gain")):
        return False
    if (
        not isinstance(cases, Mapping)
        or not cases
        or any(not isinstance(k, str) or not k.strip() or not scoring.is_num(v) for k, v in cases.items())
    ):
        return False
    required = s["case_ids"] if full else expected
    if required and set(cases) != set(required):
        return False
    if full and not required:
        s["case_ids"] = sorted(cases)
    return True
