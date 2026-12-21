"""Pure synchronous event-driven state machine for EvoTrias (100% 16-Point FAST-Evolve Parity)."""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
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

from . import lineage, meta, notes, plateau, selection

ROOT_ATTEMPTS = 10
EVO_ATTEMPTS = 3
BARE_EVAL_CIRCUIT_BREAKER = 5
AUX = ((notes, "notes_writer"), (meta, "meta_writer"))


def score(o: Mapping[str, Any]) -> float | None:
    """Extract objective finite numeric ``fitness`` (rejecting booleans, NaN, and Infinity)."""
    v = o.get("fitness")
    return float(v) if type(v) in (int, float) and math.isfinite(float(v)) else None


def _parse_directions(ev: Event, root_count: int) -> list[str]:
    fallback = ["自由探索"] * max(1, int(root_count))
    if not isinstance(ev, TaskDone):
        return fallback
    payload = ev.json("directions.json")
    if not isinstance(payload, Mapping):
        return fallback
    raw_dirs = payload.get("directions")
    if not isinstance(raw_dirs, list):
        return fallback
    cleaned = [d.strip() for d in raw_dirs if isinstance(d, str) and d.strip()]
    return cleaned if cleaned else fallback


class Evotrias(Method):
    """Lineage-aware evolutionary program optimization state machine (Spec v3.1)."""

    def _on_started(self, ctx: ContextProtocol) -> list[Action]:
        s = ctx.state
        root_num = int(ctx.inputs["lineage_root_number"])
        s.update(
            lineage=lineage.empty(),
            notes=notes.empty(),
            meta=meta.empty(),
            watch=plateau.empty(),
            aux={"explore": True},
            inserts=[],
            directions=[],
            minted=0,
            completed=0,
            max_total_tasks=int(ctx.inputs["max_total_tasks"]),
            lineage_root_number=root_num,
            best_fitness=None,
            bare=0,
        )
        ctx.publish(lineage.panels(s))
        init_line = (
            f"- 起始参考程序：`{ctx.inputs['initial_program']}`\n"
            if ctx.inputs.get("initial_program")
            else ""
        )
        explore_brief = (
            f"围绕以下优化目标，设计 {root_num} 个在算法路径上互相正交、彼此独立的初始探索方向，"
            f"写入本任务目录的 `directions.json`（格式：`{{\"directions\": [\"方向1\", ...]}}`）：\n\n"
            f"- 优化目标：{ctx.inputs['goal']}\n"
            f"{init_line}"
        )
        return [self.agent("explore", "explorer", explore_brief, ["directions.json"])]

    def _on_aux_task(self, ctx: ContextProtocol, event: TaskDone | TaskFailed, name: str) -> list[Action]:
        s = ctx.state
        if name == "explore":
            s["aux"].pop("explore", None)
            s["directions"] = _parse_directions(event, int(ctx.inputs["lineage_root_number"]))
            return self.refill(ctx)

        mod = notes if name == "notes" else meta
        s["aux"].pop(name, None)
        if isinstance(event, TaskDone):
            committed = mod.commit(s, event.json(f"{name}.json"))
            if name == "meta" and committed:
                ctx.headline(
                    f"Progress {s['completed']}/{ctx.inputs['max_total_tasks']} · meta-guidance updated",
                    notify=True,
                )
        else:
            mod.drop(s)
        return self.refill(ctx)

    def _on_code_task(
        self,
        ctx: ContextProtocol,
        event: TaskDone | TaskFailed,
        cand: dict[str, Any],
    ) -> list[Action]:
        if isinstance(event, TaskFailed):
            return self.failed(ctx, cand, f"代码交付失败：{event.error}")
        cand["last_code_task"] = event.task.id
        if event.summary:
            cand["last_summary"] = event.summary
        if event.commit is not None and event.commit.diff_stat:
            cand["commit_summary"] = event.commit.diff_stat
        cand["file"] = (
            f"{ctx.inputs['artifact']}"
            if ctx.inputs.get("use_worktree")
            else f"{event.task.dir}/{ctx.inputs['artifact']}"
        )
        ev_task = self.evaluate(ctx, cand)
        ctx.publish(lineage.panels(ctx.state))
        return [ev_task]

    def _on_evaluate_task(
        self,
        ctx: ContextProtocol,
        event: TaskDone | TaskFailed,
        cand: dict[str, Any],
    ) -> list[Action]:
        s = ctx.state
        o: Mapping[str, Any] = event.output_json if isinstance(event.output_json, Mapping) else {}
        v = score(o)
        if isinstance(event, TaskDone) and v is not None:
            s["bare"] = 0
            return self.succeeded(ctx, cand, v, o)

        if "fitness" not in o:
            s["bare"] = int(s.get("bare", 0)) + 1
            if s["bare"] >= BARE_EVAL_CIRCUIT_BREAKER:
                s["reevaluate"] = str(event.task.meta["cand"])
                s["bare"] = 0
                ctx.publish(lineage.panels(s))
                return [
                    Attention("评测命令连续 5 次未产出含 fitness 的结果 JSON，请检查 evaluator 后恢复运行")
                ]
        else:
            s["bare"] = 0

        err_msg = str(o.get("error") or getattr(event, "error", "") or "候选程序无效")
        return self.failed(ctx, cand, err_msg)

    def on_event(self, ctx: ContextProtocol, event: Event) -> list[Action]:
        s = ctx.state
        if isinstance(event, Started):
            return self._on_started(ctx)
        if isinstance(event, Note):
            if event.text.strip():
                s.setdefault("inserts", []).append(event.text.strip())
            if s.get("aux", {}).get("explore"):
                ctx.publish(lineage.panels(s))
                return []
            return self.refill(ctx)
        if isinstance(event, Resumed):
            cid = s.pop("reevaluate", None)
            return (
                [self.evaluate(ctx, lineage.get(s, str(cid)))]
                if cid
                else ([] if s.get("aux", {}).get("explore") else self.refill(ctx))
            )
        if not isinstance(event, (TaskDone, TaskFailed)):
            return self.refill(ctx)

        name = event.task.name
        if name in ("explore", "notes", "meta"):
            return self._on_aux_task(ctx, event, name)

        cand = lineage.get(s, str(event.task.meta["cand"]))
        if name in ("implement", "debug"):
            return self._on_code_task(ctx, event, cand)
        if name == "evaluate":
            return self._on_evaluate_task(ctx, event, cand)
        raise RuntimeError(f"未预期的任务名：{name}")

    def on_finish(self, ctx: ContextProtocol, reason: str) -> None:
        if "lineage" in ctx.state:
            ctx.publish(lineage.panels(ctx.state))

    def succeeded(
        self,
        ctx: ContextProtocol,
        cand: dict[str, Any],
        v: float,
        o: Mapping[str, Any],
    ) -> list[Action]:
        s = ctx.state
        raw_metrics = o.get("metrics")
        metrics_map = raw_metrics if isinstance(raw_metrics, Mapping) else {}
        lineage.attempt(s, cand, fitness=v, metrics=metrics_map)
        lineage.finish(s, cand, outcome="repaired" if int(cand["attempt"]) > 1 else "success")
        s["completed"] = int(s.get("completed", 0)) + 1

        new_best = s["best_fitness"] is None or v > float(s["best_fitness"])
        if new_best:
            s["best_fitness"] = v
        meta.observe_candidate(s, cand)

        if new_best or s["completed"] % 5 == 0:
            ctx.headline(
                f"Progress {s['completed']}/{ctx.inputs['max_total_tasks']} · best {float(s['best_fitness']):.6g}",
                notify=True,
            )
        self.ask_notes(ctx, cand)
        plateau.observe(s, v)
        return self.refill(ctx)

    def failed(self, ctx: ContextProtocol, cand: dict[str, Any], error: str) -> list[Action]:
        s = ctx.state
        lineage.attempt(s, cand, fitness=None, error=error)
        if int(cand["attempt"]) >= int(cand["max_attempts"]):
            lineage.finish(s, cand, outcome="all_failed")
            s["completed"] = int(s.get("completed", 0)) + 1
            meta.observe_candidate(s, cand)
            if s["completed"] % 5 == 0:
                best_str = f"{float(s['best_fitness']):.6g}" if s["best_fitness"] is not None else "—"
                ctx.headline(
                    f"Progress {s['completed']}/{ctx.inputs['max_total_tasks']} · best {best_str}",
                    notify=True,
                )
            self.ask_notes(ctx, cand)
            return self.refill(ctx)

        cand["attempt"] = int(cand["attempt"]) + 1
        if not cand.get("last_code_task"):
            retry_task = self.implement(ctx, cand, selection.brief(s, ctx.inputs, cand, rng=ctx.rng))
        else:
            retry_task = self.debug(ctx, cand, error)
        ctx.publish(lineage.panels(s))
        return [retry_task]

    def ask_notes(self, ctx: ContextProtocol, cand: dict[str, Any]) -> None:
        if ctx.inputs.get("notes_enabled", True):
            notes.enqueue(ctx.state, lineage.note_requests(ctx.state, cand))

    def refill(self, ctx: ContextProtocol) -> list[Action]:
        s, inp = ctx.state, ctx.inputs
        out: list[Action] = []

        max_conc = int(inp["max_concurrent_tasks"])
        max_total = int(inp["max_total_tasks"])
        root_num = int(inp["lineage_root_number"])

        if (
            inp.get("meta_evolve_enabled", True)
            and (int(s.get("minted", 0)) < max_total or bool(s.get("inserts")))
            and plateau.should_request(s)
        ):
            meta.request(s)

        for mod, role in AUX:
            pending_brief = mod.pending(s)
            if mod.KIND not in s["aux"] and pending_brief:
                s["aux"][mod.KIND] = True
                out.append(self.agent(mod.KIND, role, pending_brief, [f"{mod.KIND}.json"]))

        while lineage.in_flight(s) < max_conc and not meta.pending(s):
            if s["inserts"]:
                user_text = str(s["inserts"].pop(0))
                out.append(self.open(ctx, "user", text=user_text))
            elif int(s["minted"]) >= max_total or lineage.root_barrier(s, root_num):
                break
            else:
                s["minted"] = int(s["minted"]) + 1
                out.append(self.open(ctx, "planned", root=lineage.in_root_phase(s, root_num)))

        ctx.publish(lineage.panels(s))
        if not out and lineage.in_flight(s) == 0 and not s["aux"]:
            return [
                Finish(
                    "budget_spent",
                    summary=lineage.summary(s),
                    task_id=lineage.best_task_id(s),
                )
            ]
        return out

    def open(
        self,
        ctx: ContextProtocol,
        tag: str,
        *,
        root: bool = False,
        text: str | None = None,
    ) -> Task:
        s, inp = ctx.state, ctx.inputs
        if text is not None:
            parent_id = selection.mentioned(s, text)
            cand = lineage.open(
                s,
                tag,
                parent=parent_id,
                refs=selection.references(s, parent_id, ctx.rng) if parent_id else [],
                direction=text,
                attempts=EVO_ATTEMPTS,
            )
        elif root:
            dirs: list[str] = s.get("directions") or ["自由探索"]
            dir_text = dirs[lineage.roots(s) % len(dirs)]
            init_prog = str(inp.get("initial_program") or "").strip()
            cand = lineage.open(
                s,
                tag,
                root=True,
                parent=None,
                refs=[init_prog] if init_prog else [],
                direction=dir_text,
                attempts=ROOT_ATTEMPTS,
            )
        else:
            guidance = meta.assign(s)
            parent_id = selection.parent(s, ctx.rng, guidance=guidance)
            refs = selection.references(s, parent_id, ctx.rng)
            cand = lineage.open(
                s,
                tag,
                parent=parent_id,
                refs=refs,
                direction=None,
                attempts=EVO_ATTEMPTS,
                guidance=guidance,
            )
        return self.implement(ctx, cand, selection.brief(s, inp, cand, rng=ctx.rng))

    def _workdir(
        self,
        ctx: ContextProtocol,
        cand: Mapping[str, Any],
        *,
        from_last_attempt: bool = False,
    ) -> dict[str, Any] | None:
        if not ctx.inputs.get("use_worktree"):
            return None
        if from_last_attempt and cand.get("last_code_task"):
            last_tid = str(cand["last_code_task"])
            return {"from": f"task:{last_tid}", "parents": [last_tid]}

        parent_task = lineage.code_task_of(ctx.state, cand.get("parent"))
        ref_tasks: list[str] = []
        for r in cand.get("refs", []):
            rt = lineage.code_task_of(ctx.state, str(r))
            if rt and rt != parent_task and rt not in ref_tasks:
                ref_tasks.append(rt)

        base = f"task:{parent_task}" if parent_task else "HEAD"
        parents = ([parent_task] if parent_task else []) + ref_tasks
        return {"from": base, "parents": parents}

    def implement(self, ctx: ContextProtocol, cand: dict[str, Any], brief: str) -> Task:
        cand["stage"] = "implement"
        deliverables: Sequence[str] = () if ctx.inputs.get("use_worktree") else (str(ctx.inputs["artifact"]),)
        return Task(
            kind="agent",
            name="implement",
            role="executor",
            tag=str(cand["tag"]),
            brief=brief,
            deliverables=deliverables,
            workdir=self._workdir(ctx, cand, from_last_attempt=False),
            meta={"cand": cand["id"], "attempt": int(cand["attempt"])},
        )

    def debug(self, ctx: ContextProtocol, cand: dict[str, Any], error: str) -> Task:
        cand["stage"] = "debug"
        deliverables: Sequence[str] = () if ctx.inputs.get("use_worktree") else (str(ctx.inputs["artifact"]),)
        return Task(
            kind="agent",
            name="debug",
            role="executor",
            tag=str(cand["tag"]),
            brief=selection.brief(ctx.state, ctx.inputs, cand, error=error, rng=ctx.rng),
            deliverables=deliverables,
            workdir=self._workdir(ctx, cand, from_last_attempt=True),
            meta={"cand": cand["id"], "attempt": int(cand["attempt"])},
        )

    def evaluate(self, ctx: ContextProtocol, cand: dict[str, Any]) -> Task:
        cand["stage"] = "evaluate"
        cwd = f"task:{cand['last_code_task']}" if ctx.inputs.get("use_worktree") else None
        raw_res = ctx.inputs.get("eval_resources")
        resources = dict(raw_res) if isinstance(raw_res, Mapping) and len(raw_res) > 0 else None
        return Task(
            kind="script",
            name="evaluate",
            cwd=cwd,
            timeout=ctx.inputs["eval_timeout"],
            resources=resources,
            argv=selection.evaluate_argv(ctx.inputs["evaluator"], str(cand["file"])),
            meta={"cand": cand["id"], "attempt": int(cand["attempt"])},
        )

    def agent(self, name: str, role: str, brief: str, deliverables: Sequence[str]) -> Task:
        return Task(kind="agent", name=name, role=role, brief=brief, deliverables=deliverables)
