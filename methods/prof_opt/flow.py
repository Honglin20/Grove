"""Pure synchronous 8-node state machine for ``prof_opt`` (``docs/spec/methods.md`` §2.3).

Imports ONLY Python standard library modules and ``grove.api``. Performs zero external I/O,
spawns zero subprocesses, and executes 100% deterministically on replay.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from typing import Any

from grove.api import (
    Action,
    Attention,
    ContextProtocol,
    Event,
    Finish,
    Method,
    Note,
    Resumed,
    Started,
    Task,
    TaskDone,
    TaskFailed,
)

from . import panels

PASSED: dict[str, Callable[[Mapping[str, Any]], bool]] = {
    "po_flatten": lambda o: o["flatten_passed"] is not False,
    "po_contract": lambda o: o["viable"] is not False,
    "po_baseline": lambda o: o["status"] == "executed",
    "po_propose": lambda o: o["status"] == "executed",
    "po_probe": lambda o: o["status"] == "executed",
}

AFTER: dict[str, str] = {
    "po_flatten": "po_contract",
    "po_contract": "po_baseline",
    "po_baseline": "po_propose",
    "po_propose": "po_probe",
    "po_probe": "po_gate",
}

DEFAULT_TRAIN_WATCH: dict[str, Any] = {
    "abort_regex": [r"CUDA out of memory", r"RuntimeError: NCCL"],
    "idle_timeout": "30m",
}


def output(ev: TaskDone | TaskFailed) -> dict[str, Any]:
    """Extract normalized dictionary output from an ``agent`` or ``script`` event."""
    if isinstance(ev, TaskDone) and str(ev.task.kind) == "agent":
        loaded = ev.json("output.json")
        return dict(loaded) if isinstance(loaded, Mapping) else {}
    return dict(ev.output_json) if isinstance(ev.output_json, Mapping) else {}


def passed(check: Callable[[Mapping[str, Any]], bool], o: Mapping[str, Any]) -> bool:
    """Evaluate a node's ``PASSED`` predicate, treating missing keys or wrong types as failure."""
    try:
        return bool(check(o))
    except (KeyError, TypeError):
        return False


class ProfOpt(Method):
    """8-node hardware-profiling optimization state machine with self-repair and async training."""

    def on_event(self, ctx: ContextProtocol, ev: Event) -> list[Action]:
        s = ctx.state

        if isinstance(ev, Started):
            s["round"] = 0
            s["closing"] = False
            s["report_dispatched"] = False
            s["repair_count"] = 0
            s["node_statuses"] = panels.initial_node_statuses()
            s["trains"] = []
            return self.enter(ctx, "po_flatten")

        if isinstance(ev, Note):
            raise ValueError("Method 'prof_opt' specifies 'notes: reject' and does not accept runtime Note events")

        if isinstance(ev, Resumed):
            if s.pop("retry", None):
                return self.enter(ctx, "po_report")
            self._publish(ctx)
            return []

        name = ev.task.name

        if name == "train":
            panels.record_train_completion(ctx, ev, output(ev))
            return self.close(ctx)

        statuses = s.setdefault("node_statuses", panels.initial_node_statuses())

        if isinstance(ev, TaskFailed):
            statuses[name] = "failed"
            s["failure"] = f"{name} 未正常完成：{ev.error}"
            if name == "po_report":
                s["retry"] = True
                self._publish(ctx)
                return [Attention(s["failure"])]
            if name in ("po_gate", "po_repair"):
                return self.close(ctx, closing=True)
            if name in PASSED:
                s["failed_node"] = name
                s["repair_count"] = int(s.get("repair_count", 0)) + 1
                return self.enter(ctx, "po_repair")
            raise RuntimeError(f"未预期的任务名：{name}")

        o = output(ev)

        if name == "po_report":
            statuses["po_report"] = "done"
            self._publish(ctx)
            return [Finish("completed", summary=f"{o.get('status')}：{o.get('reason', '')}")]

        if name == "po_gate":
            statuses["po_gate"] = "done"
            if o.get("decision") == "loop":
                s["round"] = int(s.get("round", 0)) + 1
                statuses["po_probe"] = "pending"
                statuses["po_gate"] = "pending"
                max_rounds = ctx.inputs.get("max_rounds", 20)
                ctx.headline(
                    f"Round {s['round']}/{max_rounds} · entering po_propose",
                    notify=True,
                )
                return self.enter(ctx, "po_propose")
            return self.close(ctx, closing=True)

        if name == "po_repair":
            statuses["po_repair"] = "done"
            target = o.get("target")
            if o.get("action") == "rerun" and isinstance(target, str) and target in PASSED:
                return self.enter(ctx, target)
            return self.close(ctx, closing=True)

        if name in PASSED:
            if not passed(PASSED[name], o):
                statuses[name] = "failed"
                s["failed_node"] = name
                s["repair_count"] = int(s.get("repair_count", 0)) + 1
                s["failure"] = f"{name} 自报失败：{o.get('error', '')}"
                return self.enter(ctx, "po_repair")

            try:
                train_tasks = self.jobs(o)
            except (KeyError, TypeError, ValueError) as exc:
                statuses[name] = "failed"
                s["failed_node"] = name
                s["repair_count"] = int(s.get("repair_count", 0)) + 1
                s["failure"] = f"{name} 训练作业声明无效：{exc}"
                return self.enter(ctx, "po_repair")

            statuses[name] = "done"
            raw_jobs = [j for j in (o.get("jobs") or ()) if isinstance(j, Mapping)]
            if raw_jobs:
                panels.record_spawned_trains(
                    s,
                    source_node=name,
                    round_num=int(s.get("round", 0)),
                    raw_jobs=raw_jobs,
                )
            next_tasks = self.enter(ctx, AFTER[name])
            return train_tasks + next_tasks

        raise RuntimeError(f"未预期的任务名：{name}")

    def enter(self, ctx: ContextProtocol, node: str) -> list[Task]:
        """Transition into ``node``, update ``po-flow`` status to ``running``, publish panels, and emit ``Task``."""
        s = ctx.state
        s["node"] = node
        statuses = s.setdefault("node_statuses", panels.initial_node_statuses())
        statuses[node] = "running"
        if node == "po_report":
            s["report_dispatched"] = True

        self._publish(ctx)

        if node == "po_gate":
            gate_script = f"{ctx.paths.method_dir}/scripts/gate_node.sh"
            completed_rounds = int(s.get("round", 0)) + 1
            gate_env: dict[str, str] = {
                "PROF_OPT_COMPLETED_ROUNDS": str(completed_rounds),
            }
            ws = ctx.env.get("PROF_OPT_WORKSPACE", "")
            if ws:
                gate_env["PROF_OPT_WORKSPACE"] = ws
            return [
                Task(
                    kind="script",
                    name=node,
                    timeout="2m",
                    env=gate_env,
                    argv=[
                        "bash",
                        gate_script,
                        "--max-rounds",
                        str(ctx.inputs.get("max_rounds", 20)),
                        "--idle-round-cap",
                        str(ctx.inputs.get("idle_round_cap", 5)),
                    ],
                )
            ]

        return [
            Task(
                kind="agent",
                name=node,
                role=node,
                deliverables=["output.json"],
                brief=str(s.get("failure", "")) if node == "po_repair" else "",
            )
        ]

    def jobs(self, o: Mapping[str, Any]) -> list[Task]:
        """Convert ``o.get('jobs', [])`` into detached GPU-leased, stream-guarded ``train`` script tasks."""
        raw_jobs = o.get("jobs")
        if raw_jobs is None:
            return []
        if isinstance(raw_jobs, (str, bytes)) or not isinstance(raw_jobs, (list, tuple)):
            raise TypeError("'jobs' in output.json must be a list of job mappings")

        spawned: list[Task] = []
        for item in raw_jobs:
            if not isinstance(item, Mapping):
                raise TypeError("Each entry in 'jobs' must be a mapping")
            resources = item.get("resources", {"gpu": 1})
            watch = item["watch"] if item.get("watch") is not None else DEFAULT_TRAIN_WATCH
            vid = str(item.get("vid", ""))
            spawned.append(
                Task(
                    kind="script",
                    name="train",
                    argv=item["argv"],
                    resources=resources,
                    watch=watch,
                    meta={"vid": vid},
                )
            )
        return spawned

    def close(self, ctx: ContextProtocol, closing: bool = False) -> list[Task]:
        """Drain barrier: never kill in-flight ``train`` tasks; """
        """dispatch ``po_report`` at most once after last ``train``."""
        s = ctx.state
        s["closing"] = bool(s.get("closing", False) or closing)
        if (
            not s["closing"]
            or bool(s.get("report_dispatched", False))
            or bool(ctx.tasks.list(name="po_report", status=("ready", "running")))
        ):
            self._publish(ctx)
            return []

        active_trains = ctx.tasks.list(name="train", status=("ready", "running"))
        if active_trains:
            ctx.headline(f"出环等待后台训练收尾（剩余 {len(active_trains)} 个）", notify=True)
            self._publish(ctx)
            return []

        return self.enter(ctx, "po_report")

    def _publish(self, ctx: ContextProtocol) -> None:
        ctx.publish(panels.build_panels(ctx, AFTER))


__all__ = ["AFTER", "DEFAULT_TRAIN_WATCH", "PASSED", "ProfOpt", "output", "passed"]
