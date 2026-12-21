"""Pure synchronous Hill-Climbing / Greedy mutation state machine (``master-plan.md`` §5.2).

One round mutates the single current global best candidate in ``max_concurrent_tasks`` different
directions at once, waits until every one of them has been evaluated, and takes the best of them as
the root of the next round. Nothing is dispatched from an anchor while that anchor's round is open.

Imports ONLY Python standard library modules and ``grove.api``. Performs zero external I/O.
"""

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

from .panels import _NODE_SAMPLE_CAP, _PANEL_SAMPLE_CAP, build_panels
from .prompts import (
    MUTATION_FOCI,
    _build_eval_argv,
    _extract_score,
    _is_strict_improvement,
    _start_label,
    build_debug_brief,
    build_implement_brief,
)
from .state import (
    assign_diversified_focus,
    best_code_task_id,
    build_finish_summary,
    emit_round_headline,
    emit_throttled_headline,
    in_flight_candidates,
    initial_greedy_state,
    is_round_open,
    record_anchor_non_improvement,
    record_eval_point,
    resolve_anchor_parent,
)


class Greedy(Method):
    """Hill-Climbing / Greedy mutation baseline: each round proposes ``max_concurrent_tasks`` mutations of the
    current global best and the best of them, if strictly better, becomes the next round's anchor."""

    def _on_started(self, ctx: ContextProtocol) -> list[Action]:
        ctx.state.clear()
        ctx.state.update(initial_greedy_state())
        ctx.headline(f"Greedy 0/{ctx.inputs['max_total_tasks']} · starting hill-climbing", notify=False)
        return self._refill(ctx)

    def _on_code_event(
        self,
        ctx: ContextProtocol,
        event: TaskDone | TaskFailed,
        cand: dict[str, Any],
    ) -> list[Action]:
        if isinstance(event, TaskFailed):
            return self._handle_attempt_failure(
                ctx,
                cand,
                error_msg=f"Code delivery failed ({event.error.reason}): {event.error}",
            )
        cand["last_code_task"] = event.task.id
        if event.summary.strip():
            cand["last_summary"] = event.summary.strip()
        cand["file"] = (
            str(ctx.inputs["artifact"])
            if ctx.inputs.get("use_worktree")
            else f"{event.task.dir}/{ctx.inputs['artifact']}"
        )
        reeval_tasks = self._pop_reevaluate_tasks(ctx)
        eval_task = self._make_evaluate_task(ctx, cand)
        ctx.publish(self._build_panels(ctx))
        return [*reeval_tasks, eval_task]

    def _on_evaluate_event(
        self,
        ctx: ContextProtocol,
        event: TaskDone | TaskFailed,
        cand: dict[str, Any],
    ) -> list[Action]:
        s = ctx.state
        out_json = event.output_json if isinstance(event.output_json, Mapping) else {}
        score_key = str(ctx.inputs["score_key"])
        score_val = _extract_score(out_json, score_key)

        if isinstance(event, TaskDone) and score_val is not None:
            s["bare"] = 0
            return self._handle_valid_score(ctx, cand, score_val, out_json)

        if score_key not in out_json:
            s["bare"] = int(s.get("bare", 0)) + 1
            if s["bare"] >= 5:
                s["reevaluate"] = cand["id"]
                s["bare"] = 0
                ctx.publish(self._build_panels(ctx))
                return [
                    Attention(
                        f"Evaluator output missed {score_key!r} for 5 consecutive evaluations; "
                        f"verify evaluator command and resume to re-evaluate {cand['id']}."
                    )
                ]
        else:
            s["bare"] = 0

        raw_err = out_json.get("error")
        if isinstance(raw_err, str) and raw_err.strip():
            err_text = raw_err.strip()
        elif isinstance(event, TaskFailed):
            err_text = str(event.error)
        else:
            err_text = f"Evaluator exited 0 without finite numeric {score_key!r} in output JSON"
        return self._handle_attempt_failure(ctx, cand, error_msg=err_text)

    def on_event(self, ctx: ContextProtocol, event: Event) -> list[Action]:
        s = ctx.state
        if isinstance(event, Started):
            return self._on_started(ctx)
        if isinstance(event, Note):
            note_text = event.text.strip()
            if note_text:
                s["inserts"].append(note_text)
            return self._refill(ctx)
        if isinstance(event, Resumed) or not isinstance(event, (TaskDone, TaskFailed)):
            return self._refill(ctx)

        task_name = event.task.name
        cand_id = str(event.task.meta.get("cand") or "")
        cand = s["candidates"].get(cand_id)
        if cand is None:
            raise RuntimeError(f"Task {event.task.id!r} ({task_name}) references unknown candidate {cand_id!r}")

        if task_name in ("implement", "debug"):
            return self._on_code_event(ctx, event, cand)
        if task_name == "evaluate":
            return self._on_evaluate_event(ctx, event, cand)
        raise RuntimeError(f"Unexpected task name in Greedy method: {task_name!r}")

    def on_finish(self, ctx: ContextProtocol, reason: str) -> None:
        if "candidates" in ctx.state:
            ctx.publish(self._build_panels(ctx))

    def _build_panels(self, ctx: ContextProtocol) -> list[dict[str, Any]]:
        s = ctx.state
        return build_panels(
            ctx,
            in_flight=len(in_flight_candidates(s)),
            round_open=is_round_open(s),
        )

    def _pop_reevaluate_tasks(self, ctx: ContextProtocol) -> list[Task]:
        s = ctx.state
        cid = s.get("reevaluate")
        if not cid:
            return []
        s["reevaluate"] = None
        cand = s["candidates"].get(cid)
        if cand is not None and cand.get("status") == "running" and cand.get("last_code_task"):
            return [self._make_evaluate_task(ctx, cand)]
        return []

    def _judge(self, ctx: ContextProtocol, scored: Sequence[dict[str, Any]]) -> dict[str, Any] | None:
        s = ctx.state
        direction = str(ctx.inputs["direction"])
        winner: dict[str, Any] | None = None
        for cand in scored:
            sc = cand["score"]
            if sc is None:
                continue
            if _is_strict_improvement(float(sc), s["best_score"], direction) and (
                winner is None or _is_strict_improvement(float(sc), float(winner["score"]), direction)
            ):
                winner = cand
        best_after = float(winner["score"]) if winner is not None else s["best_score"]

        for cand in scored:
            improved = cand is winner
            cand["status"] = "done"
            cand["stage"] = "done"
            cand["outcome"] = "accepted" if improved else "rejected"
            s["completed"] = int(s["completed"]) + 1
            record_eval_point(s, cand=cand, score=cand["score"], improved=improved, best=best_after)
            if not improved:
                record_anchor_non_improvement(s, cand, outcome="rejected")

        if winner is not None:
            if s["first_score"] is None:
                s["first_score"] = float(winner["score"])
            s["best_cand_id"] = winner["id"]
            s["best_score"] = float(winner["score"])
            s["improvements"] = int(s["improvements"]) + 1
        return winner

    def _handle_valid_score(
        self,
        ctx: ContextProtocol,
        cand: dict[str, Any],
        score_val: float,
        out_json: Mapping[str, Any],
    ) -> list[Action]:
        cand["score"] = score_val
        raw_metrics = out_json.get("metrics")
        if isinstance(raw_metrics, Mapping):
            cand["metrics"] = {
                str(k): v
                for k, v in raw_metrics.items()
                if v is None or isinstance(v, (bool, int, str)) or (isinstance(v, float) and math.isfinite(v))
            }

        if cand["tag"] == "user":
            winner = self._judge(ctx, [cand])
            emit_throttled_headline(ctx, improved=winner is not None)
        else:
            cand["status"] = "scored"
            cand["stage"] = "wait_round"
        return self._after_settlement(ctx)

    def _handle_attempt_failure(
        self,
        ctx: ContextProtocol,
        cand: dict[str, Any],
        *,
        error_msg: str,
    ) -> list[Action]:
        s = ctx.state
        cand["last_error"] = error_msg
        record_eval_point(s, cand=cand, score=None, improved=False)

        max_debug = max(0, int(ctx.inputs["max_debug_attempts"]))
        if int(cand["debug_attempts"]) < max_debug:
            cand["debug_attempts"] = int(cand["debug_attempts"]) + 1
            cand["attempt"] = int(cand["attempt"]) + 1
            reeval_tasks = self._pop_reevaluate_tasks(ctx)
            dbg_task = self._make_debug_task(ctx, cand, error_msg=error_msg)
            ctx.publish(self._build_panels(ctx))
            return [*reeval_tasks, dbg_task]

        cand["status"] = "failed"
        cand["stage"] = "failed"
        cand["outcome"] = "failed"
        s["completed"] = int(s["completed"]) + 1
        record_anchor_non_improvement(s, cand, outcome="failed")
        if cand["tag"] == "user":
            emit_throttled_headline(ctx, improved=False)
        return self._after_settlement(ctx)

    def _after_settlement(self, ctx: ContextProtocol) -> list[Action]:
        s = ctx.state
        if s["round_members"] and not is_round_open(s):
            members = [s["candidates"][cid] for cid in s["round_members"]]
            s["round_members"] = []
            scored = [c for c in members if c["status"] == "scored"]
            winner = self._judge(ctx, scored)
            for rnd in reversed(s["rounds"]):
                if rnd["winner"] is None and not rnd.get("closed"):
                    rnd["winner"] = winner["id"] if winner is not None else ""
                    rnd["closed"] = True
                    break
            emit_round_headline(ctx, winner=winner, size=len(members))
        return self._refill(ctx)

    def _refill(self, ctx: ContextProtocol) -> list[Action]:
        s = ctx.state
        inp = ctx.inputs
        max_conc = max(1, int(inp["max_concurrent_tasks"]))
        max_total = max(1, int(inp["max_total_tasks"]))

        spawned: list[Action] = [*self._pop_reevaluate_tasks(ctx)]
        while s["inserts"] and len(in_flight_candidates(s)) < max_conc:
            user_note = str(s["inserts"].pop(0))
            spawned.append(self._mint_candidate(ctx, tag="user", user_note=user_note))

        if (
            not is_round_open(s)
            and not in_flight_candidates(s)
            and not s["inserts"]
            and int(s["minted"]) < max_total
        ):
            spawned.extend(self._open_round(ctx))

        ctx.publish(self._build_panels(ctx))
        if not spawned and not in_flight_candidates(s) and not s["inserts"] and int(s["minted"]) >= max_total:
            return [
                Finish(
                    "budget_spent",
                    summary=build_finish_summary(ctx),
                    task_id=best_code_task_id(s),
                )
            ]
        return spawned

    def _open_round(self, ctx: ContextProtocol) -> list[Task]:
        s = ctx.state
        max_conc = max(1, int(ctx.inputs["max_concurrent_tasks"]))
        max_total = max(1, int(ctx.inputs["max_total_tasks"]))
        size = max(0, min(max_conc, max_total - int(s["minted"])))
        round_no = int(s["round_no"]) + 1
        anchor = s.get("best_cand_id")
        s["round_no"] = round_no

        tasks: list[Task] = []
        for _ in range(size):
            s["minted"] = int(s["minted"]) + 1
            tasks.append(
                self._mint_candidate(
                    ctx, tag="planned", user_note=None, round_no=round_no, anchor=anchor, round_size=size
                )
            )
        s["round_members"] = [str(task.meta["cand"]) for task in tasks]
        s["rounds"].append({"no": round_no, "anchor": anchor, "members": list(s["round_members"]), "winner": None})
        return tasks

    def _mint_candidate(
        self,
        ctx: ContextProtocol,
        *,
        tag: str,
        user_note: str | None,
        round_no: int | None = None,
        anchor: str | None = None,
        round_size: int | None = None,
    ) -> Task:
        s = ctx.state
        s["next_cand_seq"] = int(s["next_cand_seq"]) + 1
        cid = f"c{int(s['next_cand_seq']):04d}"

        parent_id = resolve_anchor_parent(s, user_note) if tag == "user" else anchor
        parent_cand = s["candidates"].get(parent_id) if parent_id else None
        anchor_score = parent_cand["score"] if parent_cand is not None else None
        gen = (int(parent_cand["gen"]) + 1) if parent_cand is not None else 0
        focus_name = assign_diversified_focus(ctx, parent_id=parent_id, tag=tag)
        min_col = (int(parent_cand["col"]) + 1) if parent_cand is not None else 0
        col = max(int(round_no) - 1, min_col) if tag == "planned" else min_col
        sibling_count = sum(1 for eid in s["cand_order"] if s["candidates"][eid]["parent"] == parent_id)

        cand: dict[str, Any] = {
            "id": cid,
            "parent": parent_id,
            "anchor_score": anchor_score,
            "gen": gen,
            "col": col,
            "round": int(round_no) if tag == "planned" else None,
            "round_size": int(round_size) if round_size else None,
            "order": sibling_count + 1,
            "tag": tag,
            "focus": focus_name,
            "user_note": user_note,
            "attempt": 1,
            "debug_attempts": 0,
            "status": "running",
            "stage": "implement",
            "outcome": "running",
            "score": None,
            "metrics": {},
            "last_code_task": None,
            "file": None,
            "last_summary": "",
            "last_error": "",
        }
        s["candidates"][cid] = cand
        s["cand_order"].append(cid)
        return self._make_implement_task(ctx, cand)

    def _workdir_spec(
        self,
        ctx: ContextProtocol,
        cand: Mapping[str, Any],
        *,
        from_last_attempt: bool,
    ) -> dict[str, Any] | None:
        if not ctx.inputs.get("use_worktree"):
            return None
        if from_last_attempt and cand.get("last_code_task"):
            prev_tid = str(cand["last_code_task"])
            return {"from": f"task:{prev_tid}", "parents": [prev_tid]}

        parent_id = cand.get("parent")
        parent_cand = ctx.state["candidates"].get(parent_id) if parent_id else None
        parent_tid = parent_cand.get("last_code_task") if parent_cand else None
        if parent_tid:
            return {"from": f"task:{parent_tid}", "parents": [str(parent_tid)]}
        return {"from": "HEAD", "parents": []}

    def _make_implement_task(self, ctx: ContextProtocol, cand: dict[str, Any]) -> Task:
        cand["stage"] = "implement"
        deliverables = () if ctx.inputs.get("use_worktree") else (str(ctx.inputs["artifact"]),)
        return Task(
            kind="agent",
            name="implement",
            role="mutator",
            tag=str(cand["tag"]),
            brief=build_implement_brief(ctx, cand, in_flight_candidates(ctx.state)),
            deliverables=deliverables,
            workdir=self._workdir_spec(ctx, cand, from_last_attempt=False),
            meta={"cand": cand["id"], "attempt": cand["attempt"]},
        )

    def _make_debug_task(
        self,
        ctx: ContextProtocol,
        cand: dict[str, Any],
        *,
        error_msg: str,
    ) -> Task:
        cand["stage"] = "debug"
        deliverables = () if ctx.inputs.get("use_worktree") else (str(ctx.inputs["artifact"]),)
        return Task(
            kind="agent",
            name="debug",
            role="mutator",
            tag=str(cand["tag"]),
            brief=build_debug_brief(ctx, cand, error_msg=error_msg),
            deliverables=deliverables,
            workdir=self._workdir_spec(ctx, cand, from_last_attempt=True),
            meta={"cand": cand["id"], "attempt": cand["attempt"]},
        )

    def _make_evaluate_task(self, ctx: ContextProtocol, cand: dict[str, Any]) -> Task:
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
            argv=_build_eval_argv(ctx.inputs["evaluator"], str(cand["file"])),
            meta={"cand": cand["id"], "attempt": cand["attempt"]},
        )


__all__ = ["MUTATION_FOCI", "_NODE_SAMPLE_CAP", "_PANEL_SAMPLE_CAP", "Greedy", "_start_label"]
