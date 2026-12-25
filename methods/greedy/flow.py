"""Pure synchronous First-Principles Hill-Climbing / Greedy state machine.

Supports both:
- Unified 5-Method Research Contract (``research.md`` + ``research_spec.json`` + ``baseline/`` + ``{output_dir}``)
  with trusted ``prepare`` / ``evaluate`` (double ``verify_tree``) / ``archive`` (``report.md``), rational
  in-turn ``abandon`` stop-loss, and automatic two-phase ``collect_records(ctx, ...)`` dataset archival.
- Lightweight Direct Mode (``$ARTIFACT`` / ``$OUTPUT_JSON``) in single-file or Git worktree mode.

Imports ONLY Python standard library modules and ``grove.api``. Performs zero external I/O.
"""

from __future__ import annotations

import json
import math
from collections.abc import Mapping, Sequence
from typing import Any

from grove.api import (
    Action,
    ArtifactSource,
    Attention,
    CollectRecord,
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
    collect_records,
    get_baseline,
    prepare_baseline,
    resolve_metric,
    set_baseline,
    thaw_json_value,
)

from .panels import _NODE_SAMPLE_CAP, _PANEL_SAMPLE_CAP, build_panels
from .prompts import (
    MUTATION_FOCI,
    _build_eval_argv,
    _extract_score,
    _format_score,
    _is_strict_improvement,
    _start_label,
    build_debug_brief,
    build_implement_brief,
    effective_direction,
    effective_score_key,
    effective_use_worktree,
    is_research_contract,
)
from .state import (
    assign_diversified_focus,
    best_code_task_id,
    build_finish_summary,
    effective_max_concurrent,
    effective_max_total,
    emit_round_headline,
    emit_throttled_headline,
    in_flight_candidates,
    initial_greedy_state,
    is_round_open,
    record_anchor_non_improvement,
    record_eval_point,
    resolve_anchor_parent,
)

_RUNNER_ARGV = ("$GROVE_PYTHON", "-m", "grove.runtime._experiment_runner")
# The name of what was measured of the starting code before the run, on every chart of the run
_BASELINE_LABEL = "基线：起始代码"


def _flatten_metrics(raw: Mapping[str, Any]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for k, v in raw.items():
        if v is None or isinstance(v, (bool, int, str)) or (isinstance(v, float) and math.isfinite(v)):
            out[str(k)] = v
    return out


def _compose_postmortem_report(ctx: ContextProtocol, cand: Mapping[str, Any], outcome: str) -> str:
    sk = effective_score_key(ctx)
    pre = str(cand.get("pre_report") or "").strip()
    hyp = str(cand.get("hypothesis") or cand.get("last_summary") or "N/A").strip()
    lines = [
        f"# Greedy Candidate `{cand['id']}` — Outcome: `{outcome}`",
        f"- **Parent Anchor**: `{cand.get('parent') or 'baseline'}` (`{sk}={_format_score(cand.get('anchor_score'))}`)",
        f"- **Slot**: `{cand.get('focus')}`",
        f"- **Hypothesis**: {hyp}",
        f"- **Measured `{sk}`**: `{_format_score(cand.get('score'))}`",
    ]
    if cand.get("metrics"):
        lines.append(f"- **Metrics**: `{json.dumps(cand['metrics'], ensure_ascii=False)}`")
    if cand.get("last_error"):
        lines.append(f"- **Diagnostic**: `{cand['last_error']}`")
    if pre:
        lines.extend(["", pre])
    return "\n".join(lines)


class Greedy(Method):
    """First-principles Best-of-k Hill-Climbing state machine."""

    def _make_prepare_task(self, ctx: ContextProtocol) -> Task:
        req = {
            k: thaw_json_value(ctx.inputs[k])
            for k in ("research", "spec", "baseline_dir", "evaluator", "profiles", "fixed_paths")
            if k in ctx.inputs
        }
        return Task(
            kind="script",
            name="prepare",
            title="校验研究协议与基线证据",
            workdir={"from": "HEAD"},
            argv=[*_RUNNER_ARGV, "prepare"],
            env={"GROVE_EXPERIMENT_REQUEST": json.dumps(req, ensure_ascii=False)},
        )

    def _make_archive_task(self, cand: Mapping[str, Any], report_text: str, status: str) -> Task:
        req = {"status": status, "report_text": report_text}
        return Task(
            kind="script",
            name="archive",
            title=f"归档候选方案 {cand['id']}",
            cwd=".",
            argv=[*_RUNNER_ARGV, "archive"],
            env={"GROVE_EXPERIMENT_REQUEST": json.dumps(req, ensure_ascii=False)},
            meta={"cand": cand["id"], "status": status},
        )

    def _on_started(self, ctx: ContextProtocol) -> list[Action]:
        rmode = is_research_contract(ctx.inputs)
        ctx.state.clear()
        ctx.state.update(initial_greedy_state(research_mode=rmode))
        ctx.headline(f"Greedy 0/{ctx.inputs['max_total_tasks']} · starting hill-climbing", notify=False)
        if rmode:
            ctx.state["preparing"] = True
            return [self._make_prepare_task(ctx)]
        pre = get_baseline(ctx)
        if pre is not None:
            ctx.state["baseline"] = dict(pre["values"])
            found = resolve_metric(pre["values"], effective_score_key(ctx))
            if found is not None:
                ctx.state["best_score"] = float(found.value)
                ctx.state["first_score"] = float(found.value)
        return self._refill(ctx)

    def _on_prepare_event(self, ctx: ContextProtocol, event: TaskDone | TaskFailed) -> list[Action]:
        s = ctx.state
        s["preparing"] = False
        if isinstance(event, TaskFailed):
            err = event.output_json.get("error") or str(event.error)
            return [Attention(f"Baseline prepare validation failed: {err}")]
        data = thaw_json_value(event.output_json)
        s["research_ctx"] = data
        spec = data["spec"]
        pri_keys = list(spec["metrics_schema"]["properties"]["primary"]["properties"].keys())
        sk = pri_keys[0]
        s["effective_score_key"] = sk
        s["effective_direction"] = str(spec["directions"][sk])
        base_res = data["baseline"]
        base_val = float(base_res["primary"][sk])
        s["best_score"] = base_val
        s["first_score"] = base_val
        # What was measured of the starting code before the run is what every candidate is read against
        set_baseline(ctx, _BASELINE_LABEL, prepare_baseline(data), task_id=event.task.id)
        return self._refill(ctx)

    def _on_archive_event(
        self,
        ctx: ContextProtocol,
        event: TaskDone | TaskFailed,
        cand: dict[str, Any],
    ) -> list[Action]:
        if isinstance(event, TaskDone):
            collect_records(
                ctx,
                CollectRecord(
                    key=cand["id"],
                    source_task_id=cand.get("last_code_task"),
                    eval_task_ids=[*([cand["eval_task_id"]] if cand.get("eval_task_id") else []), event.task.id],
                    parent_key=cand.get("parent") or ("baseline" if ctx.state.get("research_mode") else None),
                    outcome=str(cand.get("outcome") or "completed"),
                    artifacts={"report": ArtifactSource(path="report.md", task_id=event.task.id, optional=True)},
                    merge=True,
                ),
            )
        return self._refill(ctx)

    def _handle_abandoned_candidate(
        self,
        ctx: ContextProtocol,
        cand: dict[str, Any],
        debrief: Mapping[str, Any],
    ) -> list[Action]:
        s = ctx.state
        cand["status"] = "abandoned"
        cand["stage"] = "abandoned"
        cand["outcome"] = "abandoned"
        cand["last_error"] = "Abandoned after in-turn smoke/profile falsification"
        s["completed"] = int(s["completed"]) + 1
        record_eval_point(s, cand=cand, score=None, improved=False)
        record_anchor_non_improvement(s, cand, outcome="abandoned")
        report_txt = _compose_postmortem_report(ctx, cand, "abandoned")
        collect_records(
            ctx,
            CollectRecord(
                key=cand["id"],
                source_task_id=cand.get("last_code_task"),
                parent_key=cand.get("parent") or "baseline",
                outcome="abandoned",
                fields={
                    "hypothesis": cand.get("hypothesis") or cand.get("last_summary"),
                    "bottleneck": str(debrief.get("bottleneck") or ""),
                },
                merge=True,
            ),
        )
        arch_task = self._make_archive_task(cand, report_txt, "abandoned")
        next_acts = self._after_settlement(ctx)
        if next_acts and isinstance(next_acts[0], Finish):
            return [arch_task]
        return [arch_task, *next_acts]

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
        if event.commit is not None and event.commit.head_commit:
            cand["head_commit"] = event.commit.head_commit
        if event.summary.strip():
            cand["last_summary"] = event.summary.strip()

        if ctx.state.get("research_mode"):
            debrief = event.json("debrief.json", default={})
            if isinstance(debrief, Mapping):
                if isinstance(debrief.get("hypothesis"), str) and debrief["hypothesis"].strip():
                    cand["hypothesis"] = debrief["hypothesis"].strip()
                if isinstance(debrief.get("report"), str) and debrief["report"].strip():
                    cand["pre_report"] = debrief["report"].strip()
                if str(debrief.get("action") or "").strip() == "abandon":
                    return self._handle_abandoned_candidate(ctx, cand, debrief)

        cand["file"] = (
            str(ctx.inputs["artifact"])
            if effective_use_worktree(ctx)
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
        score_key = effective_score_key(ctx)
        score_val = _extract_score(out_json, score_key)

        if isinstance(event, TaskDone) and score_val is not None:
            s["bare"] = 0
            cand["eval_task_id"] = event.task.id
            return self._handle_valid_score(ctx, cand, score_val, out_json)

        if not s.get("research_mode") and score_key not in out_json:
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

    def _dispatch_task_event(self, ctx: ContextProtocol, event: TaskDone | TaskFailed) -> list[Action]:
        task_name = event.task.name
        if task_name == "prepare":
            return self._on_prepare_event(ctx, event)
        cand_id = str(event.task.meta.get("cand") or "")
        cand = ctx.state["candidates"].get(cand_id)
        if cand is None:
            raise RuntimeError(f"Task {event.task.id!r} ({task_name}) references unknown candidate {cand_id!r}")
        handlers = {
            "archive": self._on_archive_event,
            "implement": self._on_code_event,
            "debug": self._on_code_event,
            "evaluate": self._on_evaluate_event,
        }
        handler = handlers.get(task_name)
        if handler is None:
            raise RuntimeError(f"Unexpected task name in Greedy method: {task_name!r}")
        return handler(ctx, event, cand)

    def on_event(self, ctx: ContextProtocol, event: Event) -> list[Action]:
        s = ctx.state
        if isinstance(event, Started):
            return self._on_started(ctx)
        if isinstance(event, Note):
            note_text = event.text.strip()
            if note_text:
                s["inserts"].append(note_text)
            return [] if s.get("preparing") else self._refill(ctx)
        if isinstance(event, Resumed):
            if s.get("research_mode") and s.get("research_ctx") is None and not s.get("preparing"):
                s["preparing"] = True
                return [self._make_prepare_task(ctx)]
            return [] if s.get("preparing") else self._refill(ctx)
        if isinstance(event, (TaskDone, TaskFailed)):
            return self._dispatch_task_event(ctx, event)
        return self._refill(ctx)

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

    def _judge(
        self,
        ctx: ContextProtocol,
        scored: Sequence[dict[str, Any]],
    ) -> tuple[dict[str, Any] | None, list[Task]]:
        s = ctx.state
        direction = effective_direction(ctx)
        score_key = effective_score_key(ctx)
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

        archive_tasks: list[Task] = []
        for cand in scored:
            improved = cand is winner
            cand["status"] = "done"
            cand["stage"] = "done"
            cand["outcome"] = "accepted" if improved else "rejected"
            s["completed"] = int(s["completed"]) + 1
            record_eval_point(s, cand=cand, score=cand["score"], improved=improved, best=best_after)
            if not improved:
                record_anchor_non_improvement(s, cand, outcome="rejected")
            collect_records(
                ctx,
                CollectRecord(
                    key=cand["id"],
                    source_task_id=cand.get("last_code_task"),
                    eval_task_ids=[cand["eval_task_id"]] if cand.get("eval_task_id") else (),
                    parent_key=cand.get("parent") or ("baseline" if s.get("research_mode") else None),
                    outcome=cand["outcome"],
                    fidelity={"profile": cand.get("profile") or "default"},
                    fields={
                        "primary_metrics": cand.get("primary_metrics") or {score_key: cand["score"]},
                        "auxiliary_metrics": cand.get("auxiliary_metrics") or cand.get("metrics") or {},
                        score_key: cand["score"],
                        "hypothesis": cand.get("hypothesis") or cand.get("last_summary") or "",
                    },
                    merge=True,
                ),
            )
            if s.get("research_mode"):
                rep = _compose_postmortem_report(ctx, cand, cand["outcome"])
                archive_tasks.append(self._make_archive_task(cand, rep, "completed"))

        if winner is not None:
            if s["first_score"] is None:
                s["first_score"] = float(winner["score"])
            s["best_cand_id"] = winner["id"]
            s["best_score"] = float(winner["score"])
            s["improvements"] = int(s["improvements"]) + 1
        return winner, archive_tasks

    def _handle_valid_score(
        self,
        ctx: ContextProtocol,
        cand: dict[str, Any],
        score_val: float,
        out_json: Mapping[str, Any],
    ) -> list[Action]:
        sk = effective_score_key(ctx)
        cand["score"] = score_val
        raw_metrics = out_json.get("metrics")
        if isinstance(raw_metrics, Mapping):
            if isinstance(raw_metrics.get("primary"), Mapping):
                cand["primary_metrics"] = thaw_json_value(raw_metrics["primary"])
                cand["auxiliary_metrics"] = thaw_json_value(raw_metrics.get("auxiliary") or {})
                flat = {**_flatten_metrics(cand["primary_metrics"]), **_flatten_metrics(cand["auxiliary_metrics"])}
                cand["metrics"] = flat
            else:
                cand["metrics"] = _flatten_metrics(raw_metrics)

        # Phase 1 dataset lock immediately upon evaluation completion before worktree pruning
        collect_records(
            ctx,
            CollectRecord(
                key=cand["id"],
                source_task_id=cand.get("last_code_task"),
                eval_task_ids=[cand["eval_task_id"]] if cand.get("eval_task_id") else (),
                parent_key=cand.get("parent") or ("baseline" if ctx.state.get("research_mode") else None),
                outcome="evaluated",
                fidelity={"profile": cand.get("profile") or "default"},
                fields={
                    "primary_metrics": cand.get("primary_metrics") or {sk: score_val},
                    "auxiliary_metrics": cand.get("auxiliary_metrics") or cand.get("metrics") or {},
                    sk: score_val,
                    "hypothesis": cand.get("hypothesis") or cand.get("last_summary") or "",
                },
                merge=True,
            ),
        )

        arch_tasks: list[Task] = []
        if cand["tag"] == "user":
            winner, arch_tasks = self._judge(ctx, [cand])
            emit_throttled_headline(ctx, improved=winner is not None)
        else:
            cand["status"] = "scored"
            cand["stage"] = "wait_round"
        next_acts = self._after_settlement(ctx)
        if next_acts and isinstance(next_acts[0], Finish):
            return arch_tasks if arch_tasks else next_acts
        return [*arch_tasks, *next_acts]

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
        arch_tasks: list[Task] = []
        if s["round_members"] and not is_round_open(s):
            members = [s["candidates"][cid] for cid in s["round_members"]]
            s["round_members"] = []
            scored = [c for c in members if c["status"] == "scored"]
            winner, arch_tasks = self._judge(ctx, scored)
            for rnd in reversed(s["rounds"]):
                if rnd["winner"] is None and not rnd.get("closed"):
                    rnd["winner"] = winner["id"] if winner is not None else ""
                    rnd["closed"] = True
                    break
            emit_round_headline(ctx, winner=winner, size=len(members))
        next_acts = self._refill(ctx)
        if next_acts and isinstance(next_acts[0], Finish):
            return arch_tasks if arch_tasks else next_acts
        return [*arch_tasks, *next_acts]

    def _refill(self, ctx: ContextProtocol) -> list[Action]:
        s = ctx.state
        if s.get("preparing"):
            return []
        max_conc = effective_max_concurrent(ctx)
        max_total = effective_max_total(ctx)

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
        pending_archives = bool(ctx.tasks.list(status=("ready", "running"), name="archive"))
        if (
            not spawned
            and not in_flight_candidates(s)
            and not s["inserts"]
            and not pending_archives
            and int(s["minted"]) >= max_total
        ):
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
        max_conc = effective_max_concurrent(ctx)
        max_total = effective_max_total(ctx)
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
        anchor_score = parent_cand["score"] if parent_cand is not None else s["best_score"]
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
            "primary_metrics": {},
            "auxiliary_metrics": {},
            "hypothesis": "",
            "pre_report": "",
            "last_code_task": None,
            "eval_task_id": None,
            "head_commit": None,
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
        if not effective_use_worktree(ctx):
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

    def _deliverables_for_code_task(self, ctx: ContextProtocol) -> tuple[str, ...]:
        if ctx.state.get("research_mode"):
            return ("debrief.json",)
        if effective_use_worktree(ctx):
            return ()
        return (str(ctx.inputs["artifact"]),)

    def _make_implement_task(self, ctx: ContextProtocol, cand: dict[str, Any]) -> Task:
        cand["stage"] = "implement"
        focus_raw = str(cand.get("user_note") or cand.get("focus") or "启发式变异").strip()
        focus_short = focus_raw if len(focus_raw) <= 28 else f"{focus_raw[:27]}…"
        rnd_prefix = f"第 {cand['round']} 轮" if cand.get("round") else "插队"
        return Task(
            kind="agent",
            name="implement",
            role="mutator",
            title=f"实现{rnd_prefix}候选 {cand['id']}（{focus_short}）",
            tag=str(cand["tag"]),
            brief=build_implement_brief(ctx, cand, in_flight_candidates(ctx.state)),
            deliverables=self._deliverables_for_code_task(ctx),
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
        return Task(
            kind="agent",
            name="debug",
            role="mutator",
            title=f"修复候选 {cand['id']} 实现（第 {max(1, int(cand.get('debug_attempts') or 1))} 次重试）",
            tag=str(cand["tag"]),
            brief=build_debug_brief(ctx, cand, error_msg=error_msg),
            deliverables=self._deliverables_for_code_task(ctx),
            workdir=self._workdir_spec(ctx, cand, from_last_attempt=True),
            meta={"cand": cand["id"], "attempt": cand["attempt"]},
        )

    def _make_evaluate_task(self, ctx: ContextProtocol, cand: dict[str, Any]) -> Task:
        cand["stage"] = "evaluate"
        eval_title = f"评测候选方案 {cand['id']}"
        raw_res = ctx.inputs.get("eval_resources")
        resources = dict(raw_res) if isinstance(raw_res, Mapping) and len(raw_res) > 0 else None
        if ctx.state.get("research_mode"):
            rctx = ctx.state["research_ctx"]
            profiles = thaw_json_value(ctx.inputs.get("profiles") or {})
            prof_name = "full" if "full" in profiles else (next(iter(profiles)) if profiles else None)
            cand["profile"] = prof_name or "default"
            params = list(profiles[prof_name]) if prof_name else []
            lim_timeout = (rctx.get("limits") or {}).get("evaluation_timeout_seconds")
            timeout_val: Any = (
                float(lim_timeout) if isinstance(lim_timeout, (int, float)) else ctx.inputs["eval_timeout"]
            )
            req = {
                "number": 1,
                "argv": thaw_json_value(ctx.inputs["evaluator"]),
                "parameters": params,
                "root": rctx["root"],
                "commit": cand.get("head_commit"),
                "fixed": rctx["fixed"],
                "spec": ctx.inputs["spec"],
            }
            code_tid = str(cand["last_code_task"])
            return Task(
                kind="script",
                name="evaluate",
                title=eval_title,
                workdir={"from": f"task:{code_tid}", "parents": [code_tid]},
                timeout=timeout_val,
                resources=resources,
                argv=[*_RUNNER_ARGV, "evaluate"],
                env={"GROVE_EXPERIMENT_REQUEST": json.dumps(req, ensure_ascii=False)},
                meta={"cand": cand["id"], "attempt": cand["attempt"]},
            )

        cwd = f"task:{cand['last_code_task']}" if effective_use_worktree(ctx) else None
        return Task(
            kind="script",
            name="evaluate",
            title=eval_title,
            cwd=cwd,
            timeout=ctx.inputs["eval_timeout"],
            resources=resources,
            argv=_build_eval_argv(ctx.inputs["evaluator"], str(cand["file"])),
            meta={"cand": cand["id"], "attempt": cand["attempt"]},
        )


__all__ = ["MUTATION_FOCI", "_NODE_SAMPLE_CAP", "_PANEL_SAMPLE_CAP", "Greedy", "_start_label"]
