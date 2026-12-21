"""Reflective Multi-Agent Git-Worktree Neural Architecture Search (``NasAgent``).

Implements ``docs/architecture/master-plan.md`` §5.4 using ONLY Python stdlib and ``grove.api``:
- Stage 1 ``architect`` (``agent`` -> ``proposal.json``)
- Stage 2 ``coder`` (``agent`` in isolated Git worktree -> ``impl.json``)
- Stage 3 ``probe`` (``script`` in coder worktree with mandatory OOM/NaN/NCCL ``watch`` guard
  & targeted ``coder`` ``debug`` repair loop up to ``max_coder_retries``)
- Stage 4 Hardware Constraint & Proxy Gate -> non-blocking detached async ``train`` (``script``)
  + ``reflector`` (``agent`` -> ``reflection.json``) performing commit-diff structural attribution
- Exact 2D non-dominated Pareto frontier, clean drain barrier, and 5 validated Web panels.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from grove.api import (
    Action,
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

from . import memory, pareto
from .decisions import (
    handle_probe_event,
    handle_reflector_event,
    handle_train_event,
)
from .panels import _TERMINAL_ARCH_STAGES, publish_panels
from .prompts import (
    _ARCH_ID_MENTION_RE,
    PROBE_ABORT_REGEX,
    _arch_map,
    _build_architect_brief,
    _build_coder_task,
    _build_probe_task,
    _build_reflector_task,
    _clean_str_list,
    _normalize_proposal,
    _resolve_commit_dict,
)

# Async `"training"` is intentionally excluded from active synthesis pipeline slots so detached
# GPU/CPU training jobs NEVER block the next `architect` round!
_PIPELINE_ACTIVE_STAGES: frozenset[str] = frozenset({"architect", "coder", "probing", "reflecting"})


def _ensure_state(ctx: ContextProtocol) -> dict[str, Any]:
    s = ctx.state
    if not s.get("initialized"):
        s["initialized"] = True
        s["planned_minted"] = 0
        s["total_minted"] = 0
        s["eval_seq"] = 0
        s["probes_total"] = 0
        s["probes_passed"] = 0
        s["trains_completed"] = 0
        s["best_arch_id"] = None
        s["best_primary"] = None
        s["architectures"] = []
        s["pending_notes"] = []
        s["progress_attempts"] = []
        s["best_curve"] = []
        s["progress_marks"] = []
        s["memory"] = memory.init_memory()
    return s


def _mint_architecture(
    ctx: ContextProtocol,
    state: dict[str, Any],
    *,
    user_note: str | None = None,
) -> Task:
    state["total_minted"] = int(state.get("total_minted", 0)) + 1
    idx = int(state["total_minted"])
    arch_id = f"a{idx:04d}"

    note_hint: str | None = None
    badges: list[str] = []
    tag: str | None = "planned"
    if user_note:
        tag = "user"
        badges.append("user")
        m = _ARCH_ID_MENTION_RE.search(user_note)
        if m:
            note_hint = m.group(1).lower()

    arch_record: dict[str, Any] = {
        "id": arch_id,
        "order": idx,
        "arch_name": f"pending_{arch_id}",
        "base_arch_id": note_hint,
        "lane": arch_id,
        "gen": 0,
        "insp": [],
        "badges": badges,
        "tag": tag,
        "user_note": user_note,
        "note_base_hint": note_hint,
        "stage": "architect",
        "retry": 0,
        "architect_retries": 0,
        "structural_changes": [],
        "hypothesis": "",
        "expected_tradeoff": "",
        "motif_tags": [],
        "coder_task_id": None,
        "coder_task_ids": [],
        "commit": None,
        "params": None,
        "latency_ms": None,
        "proxy_score": None,
        "primary_val": None,
        "secondary_val": None,
        "primary_delta": None,
        "secondary_delta": None,
        "probe_passed": None,
        "feasible": None,
        "gate_passed": None,
        "on_pareto_front": False,
        "rejection_reasons": [],
        "failure_detail": "",
        "terminal_outcome": None,
        "eval_index": None,
    }
    state["architectures"].append(arch_record)

    brief = _build_architect_brief(ctx, state, arch_record)
    return Task(
        kind="agent",
        name="architect",
        role="architect",
        brief=brief,
        deliverables=["proposal.json"],
        meta={"arch": arch_id, "stage": "architect"},
        tag=tag,
    )


def _refill(ctx: ContextProtocol, state: dict[str, Any]) -> list[Task]:
    """Maintain up to ``max_concurrent`` synthesis/probe pipelines while async ``train`` runs non-blockingly."""
    max_arch = max(1, int(ctx.inputs["max_architectures"]))
    max_conc = max(1, int(ctx.inputs["max_concurrent"]))

    active_count = sum(
        1
        for a in state.get("architectures", [])
        if isinstance(a, Mapping) and a.get("stage") in _PIPELINE_ACTIVE_STAGES
    )

    spawned: list[Task] = []
    pending_notes: list[str] = state.setdefault("pending_notes", [])

    while active_count < max_conc:
        if pending_notes:
            note_txt = pending_notes.pop(0)
            if int(state["planned_minted"]) < max_arch:
                state["planned_minted"] = int(state["planned_minted"]) + 1
            spawned.append(_mint_architecture(ctx, state, user_note=note_txt))
            active_count += 1
        elif int(state["planned_minted"]) < max_arch:
            state["planned_minted"] = int(state["planned_minted"]) + 1
            spawned.append(_mint_architecture(ctx, state, user_note=None))
            active_count += 1
        else:
            break

    return spawned


def _is_fully_drained(ctx: ContextProtocol, state: Mapping[str, Any]) -> bool:
    """Return ``True`` strictly when budget is minted, notes queue is empty, and ALL pipelines finished."""
    max_arch = max(1, int(ctx.inputs["max_architectures"]))
    if int(state.get("planned_minted", 0)) < max_arch:
        return False
    if state.get("pending_notes"):
        return False
    archs = state.get("architectures", [])
    if any(isinstance(a, Mapping) and a.get("stage") not in _TERMINAL_ARCH_STAGES for a in archs):
        return False
    return not ctx.tasks.list(status=("ready", "running"))


def _best_coder_task_id(ctx: ContextProtocol, state: Mapping[str, Any]) -> str | None:
    inp = ctx.inputs
    archs = [a for a in state.get("architectures", []) if isinstance(a, dict)]
    ranked = pareto.rank_pareto_front(
        archs,
        x_direction=str(inp["secondary_direction"]),
        y_direction=str(inp["primary_direction"]),
        require_feasible=True,
    )
    if not ranked:
        return None
    tid = ranked[0].get("coder_task_id")
    return str(tid) if isinstance(tid, str) and tid.strip() else None


def _format_finish_summary(ctx: ContextProtocol, state: Mapping[str, Any]) -> str:
    inp = ctx.inputs
    p_metric = str(inp["primary_metric"])
    p_dir = str(inp["primary_direction"])
    s_metric = str(inp["secondary_metric"])
    s_dir = str(inp["secondary_direction"])
    archs = [a for a in state.get("architectures", []) if isinstance(a, dict)]

    ranked = pareto.rank_pareto_front(
        archs,
        x_direction=s_dir,
        y_direction=p_dir,
        require_feasible=True,
    )
    if not ranked:
        return f"nas_agent finished exploring {len(archs)} architectures (0 feasible evaluations completed)."

    best = ranked[0]
    coder_tid = best.get("coder_task_id")
    tid_note = f", task={coder_tid}" if coder_tid else ""
    front_summary = ", ".join(
        f"{r['id']}({p_metric}={float(r['primary_val']):.4g}, {s_metric}={float(r['secondary_val']):.4g})"
        for r in ranked[:4]
    )
    return (
        f"nas_agent completed {len(archs)} architectures: best {best['id']} ({best.get('arch_name')}{tid_note}) "
        f"{p_metric}={float(best['primary_val']):.4g}, {s_metric}={float(best['secondary_val']):.4g}; "
        f"2D Pareto frontier ({len(ranked)}): [{front_summary}]"
    )


class NasAgent(Method):
    """Reflective Multi-Agent Git-Worktree Neural Architecture Search state machine."""

    def _finish_or_actions(
        self,
        ctx: ContextProtocol,
        state: dict[str, Any],
        actions: list[Action],
    ) -> list[Action]:
        publish_panels(ctx, state)
        if not actions and _is_fully_drained(ctx, state):
            summary = _format_finish_summary(ctx, state)
            ctx.headline(f"[nas_agent] {summary}", notify=True)
            return [Finish("completed", summary=summary, task_id=_best_coder_task_id(ctx, state))]
        return actions

    def on_event(self, ctx: ContextProtocol, event: Event) -> list[Action]:
        state = _ensure_state(ctx)
        actions: list[Action] = []

        if isinstance(event, Started):
            actions.extend(_refill(ctx, state))
            if actions:
                ctx.headline(
                    f"[nas_agent] Started search across up to {ctx.inputs['max_architectures']} architectures "
                    f"({ctx.inputs['primary_metric']} {ctx.inputs['primary_direction']} vs "
                    f"{ctx.inputs['secondary_metric']} {ctx.inputs['secondary_direction']})",
                    notify=True,
                )
            publish_panels(ctx, state)
            return actions

        if isinstance(event, Note):
            txt = event.text.strip()
            if txt:
                state.setdefault("pending_notes", []).append(txt)
                ctx.log(f"[nas_agent] Queued user note: {txt}")
            actions.extend(_refill(ctx, state))
            publish_panels(ctx, state)
            return actions

        if isinstance(event, Resumed):
            actions.extend(_refill(ctx, state))
            return self._finish_or_actions(ctx, state, actions)

        if isinstance(event, (TaskDone, TaskFailed)):
            arch_id = str(event.task.meta.get("arch") or "")
            arch = _arch_map(state).get(arch_id)
            if arch is None:
                ctx.log(f"[nas_agent] Ignoring event for unknown architecture {arch_id!r}")
                publish_panels(ctx, state)
                return []

            handlers = {
                "architect": self._handle_architect_event,
                "coder": self._handle_coder_event,
                "probe": self._handle_probe_event,
                "train": self._handle_train_event,
                "reflector": self._handle_reflector_event,
            }
            handler = handlers.get(event.task.name)
            if handler is not None:
                actions.extend(handler(ctx, state, arch, event))
            actions.extend(_refill(ctx, state))
            return self._finish_or_actions(ctx, state, actions)

        publish_panels(ctx, state)
        return []

    def on_finish(self, ctx: ContextProtocol, reason: str) -> None:
        publish_panels(ctx, _ensure_state(ctx))

    def _handle_architect_event(
        self,
        ctx: ContextProtocol,
        state: dict[str, Any],
        arch: dict[str, Any],
        event: TaskDone | TaskFailed,
    ) -> list[Action]:
        if isinstance(event, TaskFailed):
            if int(arch.get("architect_retries", 0)) < 1:
                arch["architect_retries"] = int(arch.get("architect_retries", 0)) + 1
                arch["last_architect_error"] = str(event.error)
                return [
                    Task(
                        kind="agent",
                        name="architect",
                        role="architect",
                        brief=_build_architect_brief(ctx, state, arch),
                        deliverables=["proposal.json"],
                        meta={"arch": arch["id"], "stage": "architect", "retry": arch["architect_retries"]},
                        tag=arch.get("tag"),
                    )
                ]
            arch["stage"] = "failed"
            arch["terminal_outcome"] = "architect_failed"
            arch["failure_detail"] = str(event.error)
            return []

        raw_prop = event.json("proposal.json", default=None)
        norm = _normalize_proposal(ctx, state, arch, raw_prop, summary=event.summary)
        by_id = _arch_map(state)

        arch["arch_name"] = norm["arch_name"]
        arch["base_arch_id"] = norm["base_arch_id"]
        arch["structural_changes"] = norm["structural_changes"]
        arch["hypothesis"] = norm["hypothesis"]
        arch["expected_tradeoff"] = norm["expected_tradeoff"]
        arch["insp"] = norm["insp_ids"]

        if norm["base_arch_id"] and norm["base_arch_id"] in by_id:
            parent_arch = by_id[norm["base_arch_id"]]
            arch["gen"] = int(parent_arch.get("gen", 0)) + 1
            arch["lane"] = str(parent_arch.get("lane") or parent_arch["id"])
        else:
            arch["gen"] = 0
            arch["lane"] = arch["id"]

        arch["stage"] = "coder"
        return [_build_coder_task(ctx, state, arch, mode="implement")]

    def _handle_coder_event(
        self,
        ctx: ContextProtocol,
        state: dict[str, Any],
        arch: dict[str, Any],
        event: TaskDone | TaskFailed,
    ) -> list[Action]:
        max_retries = max(0, int(ctx.inputs["max_coder_retries"]))
        if isinstance(event, TaskFailed):
            err_txt = str(event.error)
            if int(arch.get("retry", 0)) < max_retries:
                arch["retry"] = int(arch.get("retry", 0)) + 1
                arch["stage"] = "coder"
                return [_build_coder_task(ctx, state, arch, mode="debug", debug_diagnostics=err_txt)]

            arch["failure_detail"] = f"coder failed after {arch.get('retry', 0)} retries: {err_txt}"
            arch["terminal_outcome"] = "coder_failed"
            commit_dict = _resolve_commit_dict(ctx, arch, event.commit)
            if arch.get("coder_task_id"):
                arch["stage"] = "reflecting"
                return [_build_reflector_task(ctx, state, arch, commit_dict)]
            memory.record_reflection(state["memory"], arch=arch, raw_reflection=None, commit_info=commit_dict)
            arch["stage"] = "failed"
            return []

        arch["coder_task_id"] = event.task.id
        arch.setdefault("coder_task_ids", []).append(event.task.id)
        commit_dict = _resolve_commit_dict(ctx, arch, event.commit)
        if commit_dict is not None:
            arch["commit"] = commit_dict

        impl_raw = event.json("impl.json", default=None)
        if isinstance(impl_raw, Mapping):
            tags = _clean_str_list(impl_raw.get("motif_tags"), limit=6)
            if tags:
                arch["motif_tags"] = tags
            if isinstance(impl_raw.get("summary"), str) and impl_raw["summary"].strip():
                arch["impl_summary"] = impl_raw["summary"].strip()

        arch["stage"] = "probing"
        return [_build_probe_task(ctx, arch)]

    def _handle_probe_event(
        self,
        ctx: ContextProtocol,
        state: dict[str, Any],
        arch: dict[str, Any],
        event: TaskDone | TaskFailed,
    ) -> list[Action]:
        return handle_probe_event(ctx, state, arch, event)

    def _handle_train_event(
        self,
        ctx: ContextProtocol,
        state: dict[str, Any],
        arch: dict[str, Any],
        event: TaskDone | TaskFailed,
    ) -> list[Action]:
        return handle_train_event(ctx, state, arch, event)

    def _handle_reflector_event(
        self,
        ctx: ContextProtocol,
        state: dict[str, Any],
        arch: dict[str, Any],
        event: TaskDone | TaskFailed,
    ) -> list[Action]:
        return handle_reflector_event(ctx, state, arch, event)


__all__ = ["PROBE_ABORT_REGEX", "NasAgent"]
