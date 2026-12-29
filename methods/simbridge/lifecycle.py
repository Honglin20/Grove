"""Route backend receipts into normal method transitions without retaining an agent slot."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from grove.api import Action, Attention, ContextProtocol, TaskDone, TaskFailed

from . import operations as ops
from . import state as st


class JobLifecycle:
    """Shared by short submissions and later batch observations."""

    def _on_operation_failed(self, ctx: ContextProtocol, ev: TaskFailed) -> list[Action] | None:
        s = ctx.state
        name = ev.task.name
        err_str = str(ev.error)
        if (
            name in ("train_runner", "sim_fast", "sim_monitor", "wb_sim")
            and ev.task.kind == "agent"
            and str(ev.error.reason) in ("timeout", "idle_timeout", "lost", "agent_aborted", "deliverable_missing")
        ):
            mid = str(ev.task.meta.get("model_id", "WB_BASE"))
            ops.receipt(ctx, mid, name, {"status": "unknown", "reason": err_str}, ev.task.id)
            st.push_notice(s, "receipt_lost", f"Reconcile {mid} by submission key before any retry")
            return []
        if name in ("watch_tick", "inspect_jobs"):
            return self._inspection_error(ctx, err_str)
        if name == "wb_sim":
            s["wb_sim_busy"] = False
            st.push_notice(s, "wb_failed", err_str)
            return []
        if name == "cache_sync":
            return [Attention(f"Archive write failed for {ev.task.meta.get('node_id')}: {err_str}")]
        return None

    def _submission(self, ctx: ContextProtocol, ev: TaskDone) -> list[Action]:
        name = ev.task.name
        mid = str(ev.task.meta.get("model_id", "WB_BASE"))
        path = "train_result.json" if name == "train_runner" else "sim_monitor.json"
        raw = ev.json(path, default={}) if ev.task.kind == "agent" else ev.output_json
        report = raw if isinstance(raw, Mapping) else {}
        status = str(report.get("status", ""))
        ops.resources(ctx.state, report, ctx.wall_seconds)
        if status in ops.ACTIVE or (ev.task.kind == "agent" and not report):
            ops.receipt(ctx, mid, name, report, ev.task.id)
            if name != "train_runner":
                ops.observe_capacity(ctx.state)
            elif status in ("submitted", "running", "queued") and report.get("job_id"):
                ctx.state["cluster"].update(saturated=False, defer_count=0)
            return []
        return self._terminal(ctx, ev, name, mid, report)

    def _terminal(self, ctx: ContextProtocol, ev: TaskDone, name: str, mid: str, report: Mapping) -> list[Action]:
        s = ctx.state
        status = str(report.get("status", ""))
        if name == "train_runner":
            return self._done_train_runner(ctx, ev, mid, report)
        if status in ops.DEFERRED:
            if name == "wb_sim":
                s.update(wb_sim_busy=False, wb_pending=True)
            else:
                s["models"][mid]["stage"] = "ready_fast_sim" if name == "sim_fast" else "ready_sim"
            ops.observe_capacity(s, congested=True)
            s["sim_paused"] = True
            return []
        expected = s["models"].get(mid, {}).get("expected_cases", [])
        if status not in ("", "completed") or not ops.cases_valid(s, report, expected, full=name != "sim_fast"):
            msg = str(report.get("reason") or "Missing or invalid result, tier or case coverage")
            if name == "wb_sim":
                s["wb_sim_busy"] = False
            else:
                s["models"][mid].update(stage="failed", analysis_summary=msg)
            st.push_notice(s, "simulation_rejected", f"{mid}: {msg}")
            if mid == "M000":
                return [Attention(f"M000 simulation rejected: {msg}")]
            return []
        # A synchronous backend confirms one completion. Probe one more slot only under real demand.
        if ops.sim_count(s) >= s["capacity"]["window"]:
            ops.observe_capacity(s, completed=True)
        if name == "wb_sim":
            return self._done_wb_sim(ctx, report)
        if name == "sim_fast":
            return self._done_sim_fast(ctx, mid, report)
        return self._done_sim_execution(ctx, ev, mid, report)

    def _done_inspection(self, ctx: ContextProtocol, ev: TaskDone) -> list[Action]:
        s = ctx.state
        s["watch_pending"] = False
        payload = ev.json("observations.json", default={})
        if not isinstance(payload, Mapping) or not isinstance(payload.get("jobs"), Mapping):
            return self._inspection_error(ctx, "invalid observations.json")
        ops.resources(s, payload, ctx.wall_seconds)
        actions: list[Action] = []
        missing = []
        sim_changed = False
        for mid, generation in ev.task.meta["handles"].items():
            job = s["jobs"].get(mid)
            if not job or job.get("source", job["job_id"]) != generation:
                continue
            obs = payload["jobs"].get(mid)
            if job.get("local"):
                # Only the process wrapper can confirm a local exit.
                if self._valid_observation(job, obs):
                    job.update(progress=str(obs.get("progress", ""))[:180], observed=ctx.wall_seconds)
                continue
            if not self._valid_observation(job, obs):
                missing.append(mid)
                continue
            status = obs["status"]
            if job["name"] != "train_runner":
                sim_changed = True
            job.update(
                status=status,
                progress=str(obs.get("progress", ""))[:180],
                details=str(obs.get("reason", ""))[:400],
                observed=ctx.wall_seconds,
                job_id=str(obs.get("job_id") or job["job_id"]),
                backend=str(obs.get("backend") or job["backend"]),
            )
            if status == "unknown":
                missing.append(mid)
            if status in ops.ACTIVE:
                continue
            del s["jobs"][mid]
            if mid in s["models"]:
                s["models"][mid]["last_job"] = job
            actions.extend(self._terminal(ctx, ev, job["name"], mid, obs))
        if sim_changed:
            ops.observe_capacity(s)
        if missing:
            actions.extend(self._inspection_error(ctx, f"Missing or mismatched receipts: {missing}"))
        else:
            s["watch_errors"] = 0
        return actions

    @staticmethod
    def _valid_observation(job: dict, obs: Any) -> bool:
        if not isinstance(obs, Mapping) or str(obs.get("status")) not in (
            ops.ACTIVE | {"completed", "early_stopped", "failed", "cancelled"}
        ):
            return False
        if not job["job_id"] or job["backend"] == "unspecified":
            return (
                obs.get("submission_key") == job["submission_key"]
                and bool(obs.get("job_id") and obs.get("backend"))
                and (not job["job_id"] or str(obs["job_id"]) == job["job_id"])
                and job["backend"] in ("unspecified", obs["backend"])
            )
        return str(obs.get("job_id")) == job["job_id"] and obs.get("backend") == job["backend"]

    @staticmethod
    def _inspection_error(ctx: ContextProtocol, reason: str) -> list[Action]:
        s = ctx.state
        s["watch_pending"] = False
        s["watch_errors"] = s.get("watch_errors", 0) + 1
        st.push_notice(s, "inspection_failed", reason)
        if s["watch_errors"] >= s["cfg"]["max_repair"]:
            return [Attention(f"Check tracked jobs before resuming. No automatic resubmission. {reason}")]
        return []

    def _reflection(self, ctx: ContextProtocol, m: dict, record: str, task_dir: str = "") -> list[Action]:
        fields = (
            "id",
            "island",
            "parent",
            "stage",
            "analysis_summary",
            "island_next_hint",
            "verdict_tag",
            "proxy_feedback",
            "early_stop_reason",
            "fast_sim_cases",
            "fast_sim_gain",
            "last_job",
            "repair_of",
        )
        payload = {k: m[k] for k in fields if k in m}
        payload["record"] = record
        return [self._make_cache_sync_task(ctx, mode="reflection", payload=payload, task_dir=task_dir, node_id=m["id"])]

    def _training_failure(self, ctx: ContextProtocol, m: dict, reason: str) -> list[Action]:
        s = ctx.state
        mid = m["id"]
        m.update(stage="failed", analysis_summary=reason[:600], full_trained=False)
        st.push_notice(s, "training_failed", f"{mid}: {reason}")
        actions = self._reflection(ctx, m, "training_failure")
        if mid == "M000":
            return [*actions, Attention(f"Baseline training failed. Check the training entry: {reason}")]
        count = int(m.get("training_repairs", 0)) + 1
        if count > s["cfg"]["max_repair"] or s.get("closing"):
            return actions
        child, _ = self._enqueue_model_proposal(
            ctx,
            {
                "island": m["island"],
                "parent": mid,
                "intent": m["intent"],
                "seed": m["seed"],
                "novelty_tier": m.get("novelty_tier"),
                "novelty_axis": m.get("novelty_axis"),
                "change_tag": f"训练返修 {m['change_tag']}",
                "brief": m["brief"],
            },
        )
        repair = s["models"][child]
        repair.update(training_repairs=count, repair_of=mid, hypothesis=m.get("hypothesis", ""))
        actions.append(self._make_propose_task(ctx, repair, error_hint=f"Training failure on {mid}: {reason}"))
        return actions
