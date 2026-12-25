"""Phase 2 (Deliver): atomic per-event ACID transaction coordinator for ``RuntimeEngine``."""

from __future__ import annotations

import json
import random
import time
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

from grove.api import Action, Attention, Finish, RunPaths, Task
from grove.runtime._contracts import (
    EventRow,
    JobRow,
    PanelValidationIssue,
    ResourcePoolProtocol,
    RunRow,
    TaskRow,
    WorkdirSpec,
)
from grove.runtime._engine_context import (
    _DeliveryContext,
    _MethodExecutionFailure,
    _StoreCommitQuery,
    _StoreTaskQuery,
    append_run_logs,
    build_sdk_event,
    compute_and_apply_metrics,
    write_stall_state,
)
from grove.runtime.baseline import read_baseline, write_baseline
from grove.runtime.loader import LoadedMethod
from grove.runtime.patterns import patterns_record, write_patterns
from grove.runtime.store import SQLiteStore, write_json_atomic
from grove.spec import (
    DispatchStatus,
    EventKind,
    FailReason,
    JobStatus,
    RunStatus,
    TaskKind,
    TaskStatus,
)


@dataclass(frozen=True, slots=True)
class DeliverScope:
    """Shared context across one Phase 2 delivery pass."""

    engine: Any
    store: SQLiteStore
    resource_pool: ResourcePoolProtocol
    run_id: str
    rdir: Path
    loaded: LoadedMethod
    cfg: Mapping[str, Any]


@dataclass(frozen=True, slots=True)
class _EventFlush:
    """Side effects flushed outside the SQLite ``BEGIN IMMEDIATE`` write lock."""

    seq: int
    now: float
    export_on_commit: bool
    reset_stall: bool
    pending_views: tuple[list[dict[str, Any]], list[PanelValidationIssue]] | None
    pending_logs: list[str]
    jobs_to_terminate: list[JobRow]
    pending_collections: tuple[Any, ...] = ()
    event_task_id: str | None = None
    # The baseline the method set while delivering this event; ``None`` when it set none
    pending_baseline: dict[str, Any] | None = None
    # What the task that finished declared of the jobs' output; ``None`` when it declared nothing readable
    pending_patterns: dict[str, Any] | None = None
    # Node-scoped panels staged via ``ctx.publish_node(node_id, panels)``
    pending_node_panels: tuple[tuple[str, tuple[list[dict[str, Any]], list[PanelValidationIssue]]], ...] = ()


def _declared_patterns(ev_row: EventRow, payload: Mapping[str, Any], now: float) -> tuple[dict[str, Any] | None, str]:
    """``(what the event's task declared of the jobs' output, a line for the run's log when it could not be read)``.

    A task whose output has an ``output`` section (the prepare stage: work order WP15) declares what the run's jobs
    print as progress and as readings. The runtime keeps it as the run's ``patterns.json``, whatever the method.
    """
    if ev_row.kind is not EventKind.TASK_DONE:
        return None, ""
    output = payload.get("output_json")
    section = output.get("output") if isinstance(output, Mapping) else None
    if not isinstance(section, Mapping) or not section:
        return None, ""
    try:
        return patterns_record(section, task_id=ev_row.task_id, at=now), ""
    except ValueError as exc:
        return None, f"[patterns_error] task {ev_row.task_id}: {exc}"


def _flip_terminal_task_row(
    store: SQLiteStore,
    run_id: str,
    ev_row: EventRow,
    payload: Mapping[str, Any],
    now: float,
) -> bool:
    """Flip the event's ``TaskRow`` to its terminal state first inside ``BEGIN IMMEDIATE``."""
    if not ev_row.task_id or ev_row.kind not in (EventKind.TASK_DONE, EventKind.TASK_FAILED):
        return False
    t_row = store.get_task(run_id, ev_row.task_id)
    if t_row is None:
        return False

    fin_ts = float(payload.get("finished_at") or now)
    out_str = json.dumps(payload.get("output_json") or {}, ensure_ascii=False)
    log_path = str(payload["log_path"]) if payload.get("log_path") else t_row.log_path
    if ev_row.kind is EventKind.TASK_DONE:
        store.update_task(
            replace(
                t_row,
                status=TaskStatus.DONE,
                summary=str(payload.get("summary") or t_row.summary or ""),
                output_json=out_str,
                exit_code=int(payload.get("exit_code", 0)),
                log_path=log_path,
                finished_at=fin_ts,
            )
        )
        return True

    raw_ec = payload.get("exit_code")
    store.update_task(
        replace(
            t_row,
            status=TaskStatus.FAILED,
            output_json=out_str,
            error_reason=FailReason(str(payload.get("reason") or FailReason.EXIT)),
            error_message=str(payload.get("message") or ""),
            matched_line=payload.get("matched_line"),
            exit_code=int(raw_ec) if raw_ec is not None else None,
            log_path=log_path,
            finished_at=fin_ts,
        )
    )
    return False


def _invoke_on_event(
    scope: DeliverScope,
    ev_row: EventRow,
    payload: Mapping[str, Any],
    ctx: _DeliveryContext,
    pre_exceeded: str | None,
) -> list[Action]:
    """Call ``Method.on_event``, coercing budget-exceeded runs to ``Finish`` while preserving selected task."""
    if pre_exceeded is not None:
        selected_tid: str | None = None
        summary_override = f"Budget {pre_exceeded} exceeded"
        if ev_row.kind in (EventKind.TASK_DONE, EventKind.TASK_FAILED):
            sdk_event = build_sdk_event(scope.store, scope.run_id, scope.rdir, ev_row.kind, ev_row.task_id, payload)
            try:
                raw_actions = scope.loaded.instance.on_event(ctx, sdk_event)
                if isinstance(raw_actions, Sequence) and not isinstance(raw_actions, (str, bytes)):
                    for act in raw_actions:
                        if isinstance(act, Finish):
                            selected_tid = act.task_id
                            if act.summary:
                                summary_override = f"{act.summary} (budget {pre_exceeded} exceeded)"
                            break
            except BaseException as exc:
                raise _MethodExecutionFailure(exc) from exc
        return [
            Finish(
                reason=f"budget_exceeded:{pre_exceeded}",
                summary=summary_override,
                task_id=selected_tid,
            )
        ]

    sdk_event = build_sdk_event(scope.store, scope.run_id, scope.rdir, ev_row.kind, ev_row.task_id, payload)
    try:
        raw_actions = scope.loaded.instance.on_event(ctx, sdk_event)
        if raw_actions is None:
            return []
        if isinstance(raw_actions, Sequence) and not isinstance(raw_actions, (str, bytes)):
            actions = list(raw_actions)
        else:
            raise TypeError(
                f"Method.on_event must return a sequence of Task | Finish | Attention, "
                f"got {type(raw_actions).__name__}"
            )
        for act in actions:
            if not isinstance(act, (Task, Finish, Attention)):
                raise TypeError(f"Invalid action returned by Method.on_event: {type(act).__name__}")
        return actions
    except BaseException as exc:
        raise _MethodExecutionFailure(exc) from exc


class _ActionConfigPause(Exception):
    """Configuration gap (e.g. undeclared resource pool): pause in ATTENTION and keep the event undelivered."""


def _validate_returned_actions(actions: Sequence[Action], declared_pools: set[str]) -> None:
    """Verify declared resource pools and ensure terminal signals appear alone."""
    for act in actions:
        if isinstance(act, Task):
            for pool_name in act.to_dict().get("resources") or {}:
                if str(pool_name) not in declared_pools:
                    raise _ActionConfigPause(
                        f"Script task {act.name!r} requests undeclared resource pool {pool_name!r}; "
                        f"declare it under run.resources in grove.yml and resume the run"
                    )
    signals = [act for act in actions if isinstance(act, (Finish, Attention))]
    if len(signals) > 1 or (signals and len(actions) != 1):
        raise _MethodExecutionFailure(
            TypeError("Finish and Attention must each be returned alone, without Task items")
        )


def _insert_scheduled_task(
    store: SQLiteStore,
    run_id: str,
    rdir: Path,
    act: Task,
    seq: int,
    now: float,
) -> None:
    """Mint a ``TaskRow`` in ``READY`` state from a ``grove.api.Task`` action."""
    tid = store.next_task_id(run_id)
    (rdir / "tasks" / tid).mkdir(parents=True, exist_ok=True)
    parent_tid: str | None = None
    ref_tids: list[str] = []
    workdir_str: str | None = None
    if act.workdir is not None:
        wd_spec = WorkdirSpec.from_mapping(act.workdir)
        workdir_str = json.dumps(wd_spec.to_dict(), ensure_ascii=False)
        parent_tid = wd_spec.source_task_id or (wd_spec.parents[0] if wd_spec.parents else None)
        ref_tids = list(wd_spec.parents)

    t_dict = act.to_dict()
    store.insert_task(
        TaskRow(
            task_id=tid,
            run_id=run_id,
            name=act.name,
            kind=act.kind,
            status=TaskStatus.READY,
            role=act.role,
            title=act.title,
            tag=act.tag,
            brief=act.brief,
            deliverables_json=json.dumps(t_dict["deliverables"], ensure_ascii=False),
            argv_json=json.dumps(t_dict["argv"], ensure_ascii=False) if t_dict["argv"] is not None else None,
            cwd_spec=act.cwd,
            workdir_json=workdir_str,
            resources_json=json.dumps(t_dict["resources"] or {}, ensure_ascii=False),
            watch_json=json.dumps(t_dict["watch"], ensure_ascii=False) if t_dict["watch"] is not None else None,
            env_json=json.dumps(t_dict["env"] or {}, ensure_ascii=False),
            meta_json=json.dumps(t_dict["meta"], ensure_ascii=False),
            timeout_seconds=act.timeout_seconds,
            max_retries=act.max_retries,
            parent_task_id=parent_tid,
            ref_task_ids_json=json.dumps(ref_tids, ensure_ascii=False),
            created_event_seq=seq,
            created_at=now,
        )
    )


def _apply_finish_transition(
    scope: DeliverScope,
    run: RunRow,
    ctx: _DeliveryContext,
    finish_action: Finish,
    now: float,
) -> list[JobRow]:
    """Run ``on_finish``, cancel leftover tasks/dispatches/jobs, and mark ``run`` ``FINISHED``."""
    try:
        scope.loaded.instance.on_finish(ctx, finish_action.reason)
    except BaseException as fin_exc:
        ctx.log(f"[on_finish_error] {type(fin_exc).__name__}: {fin_exc}")

    jobs_to_terminate: list[JobRow] = []
    for active_job in scope.store.list_jobs(scope.run_id, active_only=True):
        jobs_to_terminate.append(active_job)
        scope.store.update_job(
            replace(
                active_job,
                status=JobStatus.KILLED,
                term_reason=FailReason.KILLED,
                finished_at=now,
            )
        )
        scope.resource_pool.release_for_holder(run_id=scope.run_id, holder_id=active_job.job_id)
        scope.store.release_leases_for_holder(scope.run_id, active_job.job_id, released_at=now)

    for disp in scope.store.list_dispatches(scope.run_id):
        if disp.status is DispatchStatus.RUNNING:
            scope.store.update_dispatch(
                replace(
                    disp,
                    status=DispatchStatus.CANCELLED,
                    finished_at=now,
                    duration_seconds=max(0.0, now - disp.started_at),
                )
            )

    for leftover in scope.store.list_tasks(scope.run_id, statuses=(TaskStatus.READY, TaskStatus.RUNNING)):
        scope.store.update_task(replace(leftover, status=TaskStatus.CANCELLED, finished_at=now))

    compute_and_apply_metrics(scope.engine.budget, scope.store, run, now)
    run.status = RunStatus.FINISHED
    run.finish_reason = finish_action.reason
    run.finish_summary = finish_action.summary
    run.finish_task_id = finish_action.task_id
    run.finished_at = now
    run.waiter_lease_until = None
    return jobs_to_terminate


def _build_delivery_context(scope: DeliverScope, run: RunRow, seq: int) -> _DeliveryContext:
    work_dir = scope.rdir / "work"
    state_dict: dict[str, Any] = json.loads(run.state_json or "{}")
    return _DeliveryContext(
        wall_seconds=run.wall_seconds,
        state=state_dict,
        inputs=scope.cfg.get("inputs") or {},
        env=scope.cfg.get("env") or {},
        paths=RunPaths(
            run_dir=scope.rdir,
            work_dir=work_dir,
            method_dir=scope.loaded.method_dir,
            project_dir=scope.engine.project_dir,
        ),
        tasks=_StoreTaskQuery(scope.store, scope.run_id, scope.rdir),
        commits=_StoreCommitQuery(scope.store, scope.run_id),
        rng=random.Random(f"{run.seed}:{seq}"),
        panel_validator=scope.engine.panel_validator,
        baseline=read_baseline(scope.rdir),
    )


def _deliver_event_in_tx(scope: DeliverScope, ev_row: EventRow, now: float) -> _EventFlush | None:
    """Execute one event's transaction body; returns ``None`` if run is not running or event already delivered."""
    store, run_id, rdir = scope.store, scope.run_id, scope.rdir
    run = store.get_run(run_id)
    assert run is not None
    if run.status is not RunStatus.RUNNING:
        return None

    fresh_row = store.get_event(run_id, ev_row.seq)
    if fresh_row is None or fresh_row.delivered or ev_row.seq <= int(run.event_cursor):
        return _EventFlush(ev_row.seq, now, False, False, None, [], [])

    payload: dict[str, Any] = json.loads(ev_row.payload_json or "{}")
    reset_stall = _flip_terminal_task_row(store, run_id, ev_row, payload, now)
    pending_patterns, patterns_error = _declared_patterns(ev_row, payload, now)

    budget_cfg = (scope.cfg.get("run") or {}).get("budget") or {}
    metrics = compute_and_apply_metrics(scope.engine.budget, store, run, now)
    ctx = _build_delivery_context(scope, run, ev_row.seq)
    pre_exceeded = scope.engine.budget.exceeded_reason(
        metrics=metrics,
        total_tasks=store.count_tasks(run_id),
        budget_config=budget_cfg,
    )
    actions = _invoke_on_event(scope, ev_row, payload, ctx, pre_exceeded)
    declared_pools = set((scope.cfg.get("run") or {}).get("resources") or {})
    _validate_returned_actions(actions, declared_pools)

    finish_action: Finish | None = None
    attention_action: Attention | None = None
    for act in actions:
        if isinstance(act, Task):
            reset_stall = True
            _insert_scheduled_task(store, run_id, rdir, act, ev_row.seq, now)
        elif isinstance(act, Finish):
            finish_action = act
        elif isinstance(act, Attention):
            attention_action = act

    if finish_action is None and attention_action is None and budget_cfg:
        post_exceeded = scope.engine.budget.exceeded_reason(
            metrics=metrics,
            total_tasks=store.count_tasks(run_id),
            budget_config=budget_cfg,
        )
        if post_exceeded is not None:
            finish_action = Finish(
                reason=f"budget_exceeded:{post_exceeded}",
                summary=f"Base budget {post_exceeded!r} limit reached",
            )

    jobs_to_terminate: list[JobRow] = []
    export_on_commit = False
    if finish_action is not None:
        jobs_to_terminate = _apply_finish_transition(scope, run, ctx, finish_action, now)
        export_on_commit = True
    elif attention_action is not None:
        run.status = RunStatus.ATTENTION
        run.attention_message = attention_action.message
        run.waiter_lease_until = None

    if ctx._latest_headline is not None:
        run.headline = ctx._latest_headline
    if ctx._notified_headline is not None:
        run.pending_headline = ctx._notified_headline

    serialized_state = json.dumps(ctx.state, ensure_ascii=False)
    run.state_json = serialized_state
    run.event_cursor = max(run.event_cursor, ev_row.seq)
    run.updated_at = now
    store.update_run(run)
    if not store.mark_event_delivered(run_id, ev_row.seq, state_json=serialized_state, delivered_at=now):
        raise RuntimeError(f"Event #{ev_row.seq} of run {run_id!r} was delivered concurrently")

    return _EventFlush(
        seq=ev_row.seq,
        now=now,
        export_on_commit=export_on_commit,
        reset_stall=reset_stall,
        pending_views=ctx._published_payload,
        pending_logs=[*ctx._logs, *([patterns_error] if patterns_error else [])],
        jobs_to_terminate=jobs_to_terminate,
        pending_collections=tuple(ctx._pending_collections),
        event_task_id=ev_row.task_id,
        pending_baseline=(
            {**ctx._pending_baseline, "at": ctx._pending_baseline["at"] or now} if ctx._pending_baseline else None
        ),
        pending_patterns=pending_patterns,
        pending_node_panels=tuple(ctx._pending_node_panels.items()),
    )


def _flush_dataset_collections(scope: DeliverScope, flush: _EventFlush) -> list[str]:
    if not flush.pending_collections:
        return []
    ds_raw = (scope.cfg.get("run") or {}).get("dataset")
    if not isinstance(ds_raw, Mapping) or not ds_raw.get("dir"):
        return []
    from grove.runtime.dataset import DatasetIngestor, RunIngestScope

    run_row = scope.store.get_run(scope.run_id)
    if run_row is None:
        return []
    try:
        ingestor = DatasetIngestor(scope.engine.project_dir, ds_raw)
        ing_scope = RunIngestScope(
            project_dir=scope.engine.project_dir,
            run_dir=scope.rdir,
            run_id=scope.run_id,
            method_name=run_row.method_name,
            seed=run_row.seed,
            root_commit=run_row.root_commit,
            dataset_cfg=ingestor.cfg,
        )
        issues = ingestor.ingest_records(
            ing_scope,
            scope.store,
            flush.pending_collections,
            default_task_id=flush.event_task_id,
        )
        return [f"[dataset_issue] key={i.record_key!r} slot={i.slot!r}: {i.reason}" for i in issues]
    except Exception as exc:
        return [f"[dataset_error] {type(exc).__name__}: {exc}"]


def _flush_side_effects(scope: DeliverScope, flush: _EventFlush) -> bool:
    """Flush views, dataset collections, logs, job kills, and archive export outside SQLite write transaction."""
    for job_row in flush.jobs_to_terminate:
        scope.engine.supervisor.terminate_job(job_row)
    if flush.reset_stall:
        write_stall_state(scope.rdir, retries=0, wake_at=None, delay=0.0)
    if flush.pending_views is not None:
        valid_panels, issues = flush.pending_views
        write_json_atomic(
            scope.rdir / "views.json",
            {
                "run_id": scope.run_id,
                "updated_at": flush.now,
                "panels": valid_panels,
                "issues": [iss.to_dict() for iss in issues],
            },
        )
    for node_id, (node_panels, node_issues) in flush.pending_node_panels:
        write_json_atomic(
            scope.rdir / "views" / "nodes" / f"{node_id}.json",
            {
                "node_id": node_id,
                "updated_at": flush.now,
                "panels": node_panels,
                "issues": [iss.to_dict() for iss in node_issues],
            },
        )
    if flush.pending_baseline is not None:
        # The event is committed: the baseline is now a fact of the run, and the page re-reads the panels for it
        write_baseline(scope.rdir, flush.pending_baseline)
    if flush.pending_patterns is not None:
        # The same for what the prepare stage declared of the jobs' output
        write_patterns(scope.rdir, flush.pending_patterns)
    ds_logs = _flush_dataset_collections(scope, flush)
    all_logs = [*flush.pending_logs, *ds_logs]
    if all_logs:
        append_run_logs(scope.rdir, flush.seq, all_logs)
    if flush.export_on_commit:
        scope.engine._drop_hook_bindings(run_id=scope.run_id)
        scope.engine.exporter.export_run_archive(scope.rdir)
        return True
    return False


def _contain_method_failure(
    scope: DeliverScope, ev_row: EventRow, err_msg: str, *, keep_undelivered: bool = False
) -> EventRow | None:
    """Contain an ``on_event`` exception: convert a rejected ``TASK_DONE`` into ``TASK_FAILED``; else ``ATTENTION``."""
    now = time.time()
    if not keep_undelivered and ev_row.kind is EventKind.TASK_DONE and ev_row.task_id:
        with scope.store.transaction():
            cur_run = scope.store.get_run(scope.run_id)
            if cur_run is None:
                return None
            t_row = scope.store.get_task(scope.run_id, ev_row.task_id)
            reason = (
                FailReason.AGENT_FAILED
                if (t_row is not None and t_row.kind is TaskKind.AGENT)
                else FailReason.EXIT
            )
            if t_row is not None:
                scope.store.update_task(
                    replace(
                        t_row,
                        status=TaskStatus.FAILED,
                        error_reason=reason,
                        error_message=err_msg,
                        finished_at=now,
                    )
                )
            cur_run.event_cursor = max(cur_run.event_cursor, ev_row.seq)
            cur_run.updated_at = now
            scope.store.update_run(cur_run)
            scope.store.mark_event_delivered(
                scope.run_id,
                ev_row.seq,
                state_json=cur_run.state_json,
                delivered_at=now,
            )
            orig_payload = json.loads(ev_row.payload_json or "{}")
            fail_ev = scope.store.enqueue_event(
                scope.run_id,
                EventKind.TASK_FAILED,
                task_id=ev_row.task_id,
                created_at=now,
                idempotency_key=f"task_contract_fail:{ev_row.seq}",
                payload={
                    "reason": str(reason),
                    "message": err_msg,
                    "output_json": orig_payload.get("output_json") or {},
                    "exit_code": orig_payload.get("exit_code"),
                    "duration": float(orig_payload.get("duration") or 0.0),
                    "log_path": orig_payload.get("log_path"),
                    "finished_at": now,
                },
            )
        append_run_logs(scope.rdir, ev_row.seq, [f"[on_event_contract_rejected] {err_msg}"])
        return fail_ev

    with scope.store.transaction():
        cur_run = scope.store.get_run(scope.run_id)
        if cur_run is not None:
            cur_run.status = RunStatus.ATTENTION
            cur_run.attention_message = err_msg
            cur_run.waiter_lease_until = None
            cur_run.updated_at = now
            scope.store.update_run(cur_run)
    append_run_logs(scope.rdir, ev_row.seq, [f"[on_event_rollback] {err_msg}"])
    return None


def phase2_deliver(scope: DeliverScope) -> None:
    """Process each undelivered event in ``seq`` order inside one ``BEGIN IMMEDIATE`` transaction."""
    (scope.rdir / "work").mkdir(parents=True, exist_ok=True)
    queue = list(scope.store.list_undelivered_events(scope.run_id))
    idx = 0
    while idx < len(queue):
        ev_row = queue[idx]
        idx += 1
        run_check = scope.store.get_run(scope.run_id)
        if run_check is None or run_check.status is not RunStatus.RUNNING:
            break

        now = time.time()
        try:
            with scope.store.transaction():
                flush = _deliver_event_in_tx(scope, ev_row, now)
        except _ActionConfigPause as pause:
            err_msg = f"Method.on_event raised ValueError on event #{ev_row.seq} ({ev_row.kind}): {pause}"
            _contain_method_failure(scope, ev_row, err_msg, keep_undelivered=True)
            break
        except _MethodExecutionFailure as failure:
            err_msg = (
                f"Method.on_event raised {type(failure.cause).__name__} on event #{ev_row.seq} "
                f"({ev_row.kind}): {failure.cause}"
            )
            replacement = _contain_method_failure(scope, ev_row, err_msg)
            if replacement is not None:
                queue.insert(idx, replacement)
                continue
            break

        if flush is None:
            break
        if _flush_side_effects(scope, flush):
            break
