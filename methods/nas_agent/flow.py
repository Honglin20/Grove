"""First-Principles Reflective Multi-Agent Git-Worktree Architecture Search (``NasAgent``).

Supports both:
- Unified 5-Method Research Contract (``research.md`` + ``research_spec.json`` + ``baseline/`` + ``{output_dir}``
  with optional two-speed ``profiles: {quick, full}``), trusted ``prepare`` / ``evaluate`` / ``archive``,
  Stepping-Stone retention, rational ``abandon`` stop-loss, and two-phase ``collect_records(ctx, ...)`` archival.
- Explicit ``probe_cmd`` / ``train_cmd`` multi-agent NAS pipelines.
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from typing import Any

from grove.api import (
    Action,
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
    set_baseline,
    thaw_json_value,
)

from . import memory, pareto
from .decisions import (
    _extract_runner_or_direct_payload,
    handle_archive_event,
    handle_probe_event,
    handle_reflector_event,
    handle_train_event,
)
from .lineage import _TERMINAL_ARCH_STAGES
from .metrics import read_metrics
from .panels import publish_panels
from .prompts import (
    _ARCH_ID_MENTION_RE,
    _RUNNER_ARGV,
    BASELINE_LABELS,
    PROBE_ABORT_REGEX,
    _arch_map,
    _build_architect_brief,
    _build_coder_task,
    _build_probe_task,
    _build_reflector_task,
    _clean_str_list,
    _normalize_proposal,
    _resolve_commit_dict,
    _watch_of,
    effective_max_architectures,
    effective_metrics,
    has_two_stage_train,
    is_research_contract,
)

_PIPELINE_ACTIVE_STAGES: frozenset[str] = frozenset({"architect", "coder", "probing", "reflecting"})


def _ensure_state(ctx: ContextProtocol) -> dict[str, Any]:
    s = ctx.state
    if not s.get("initialized"):
        rmode = is_research_contract(ctx.inputs)
        s["initialized"] = True
        s["research_mode"] = rmode
        s["preparing"] = False
        s["research_ctx"] = None
        s["calibrating"] = False
        s["baseline"] = None
        s["baseline_failed"] = False
        s["effective_primary_metric"] = None
        s["effective_primary_direction"] = None
        s["effective_secondary_metric"] = None
        s["effective_secondary_direction"] = None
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
        # Nameless until the architect proposes one: a node without a name is named by what its agent set out to do
        "arch_name": "",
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
        "probe_task_id": None,
        "train_task_id": None,
        "commit": None,
        "params": None,
        "latency_ms": None,
        "proxy_score": None,
        "primary_val": None,
        "secondary_val": None,
        "primary_metrics": {},
        "auxiliary_metrics": {},
        "primary_delta": None,
        "secondary_delta": None,
        "probe_passed": None,
        "feasible": None,
        "gate_passed": None,
        "on_pareto_front": False,
        "is_stepping_stone": False,
        "rejection_reasons": [],
        "failure_detail": "",
        "coder_report": "",
        "terminal_outcome": None,
        "eval_index": None,
    }
    state["architectures"].append(arch_record)

    brief = _build_architect_brief(ctx, state, arch_record)
    return Task(
        kind="agent",
        name="architect",
        role="architect",
        title=f"提出方案 {idx}",
        brief=brief,
        deliverables=["proposal.json"],
        meta={"arch": arch_id, "stage": "architect"},
        tag=tag,
    )


def _make_baseline_task(ctx: ContextProtocol) -> Task:
    """Measure the code the run starts from with the evaluation command, so that candidates are judged against
    it rather than against nothing."""
    inp = ctx.inputs
    watch = _watch_of(ctx, "probe_metrics_regex")
    resources = dict(inp["probe_resources"]) if inp.get("probe_resources") else None
    return Task(
        kind="script",
        name="baseline",
        title="基线评测：未改动的代码",
        argv=[str(x) for x in inp["probe_cmd"]],
        workdir={"from": "HEAD"},
        resources=resources,
        timeout=str(inp["probe_timeout"]),
        watch=watch,
        meta={"arch": "baseline", "stage": "baseline"},
    )


def _calibrates(ctx: ContextProtocol, state: Mapping[str, Any]) -> bool:
    """Whether the run measures its baseline before it proposes anything: explicit commands, asked for, not yet."""
    if state.get("research_mode") or state.get("baseline") is not None:
        return False
    return bool(ctx.inputs.get("calibrate_baseline", True))


def _baseline_from(
    ctx: ContextProtocol,
    state: dict[str, Any],
    flat: Mapping[str, Any],
    *,
    source: str,
    task_id: str | None,
    record: bool = True,
) -> dict[str, Any] | None:
    """The baseline as one evaluation of the unmodified code read it: its primary and secondary metrics, in the
    units the run measures them in; ``None`` when the output says neither.

    Where an evaluation prints no primary metric, the proxy score stands in for it as it does for a candidate's,
    unless a candidate's result comes from a second stage. The primary becomes the floor nothing is the best
    below.
    """
    p_metric, _, s_metric, _ = effective_metrics(ctx, state)
    scratch: dict[str, Any] = {}
    read = read_metrics(scratch, flat, p_metric, s_metric)
    primary = read["primary"]
    if primary is None and "proxy_score" in flat and not has_two_stage_train(ctx, state):
        primary = read["proxy"]
    secondary = None if read["secondary"] is None or s_metric == p_metric else float(read["secondary"])
    if primary is None and secondary is None:
        return None
    baseline: dict[str, Any] = {
        "primary": None if primary is None else float(primary),
        "secondary": secondary,
        "task_id": task_id,
        "source": source,
        "converted_from": dict(scratch["converted_from"]),
    }
    state["baseline"] = baseline
    if primary is not None:
        state["best_primary"] = float(primary)
    state["best_arch_id"] = None
    if record:
        metrics: dict[str, float] = {}
        if primary is not None:
            metrics[p_metric] = float(primary)
        if secondary is not None:
            metrics[s_metric] = secondary
        set_baseline(ctx, BASELINE_LABELS[source], metrics, task_id=task_id)
    return baseline


def _refill(ctx: ContextProtocol, state: dict[str, Any]) -> list[Task]:
    """Maintain up to ``max_concurrent`` synthesis pipelines with ``max_train_inflight`` backpressure. Nothing
    is proposed before the run knows its baseline."""
    if state.get("preparing") or state.get("calibrating") or state.get("baseline_failed"):
        return []
    max_arch = effective_max_architectures(ctx, state)
    max_conc = max(1, int(ctx.inputs["max_concurrent"]))
    max_train_q = max(1, int(ctx.inputs.get("max_train_inflight", 4)))

    archs = [a for a in state.get("architectures", []) if isinstance(a, Mapping)]
    active_count = sum(1 for a in archs if a.get("stage") in _PIPELINE_ACTIVE_STAGES)
    training_count = sum(1 for a in archs if a.get("stage") == "training")

    spawned: list[Task] = []
    pending_notes: list[str] = state.setdefault("pending_notes", [])

    while active_count < max_conc and training_count < max_train_q:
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
    if state.get("preparing") or state.get("calibrating") or state.get("baseline_failed"):
        return False
    max_arch = effective_max_architectures(ctx, state)
    if int(state.get("planned_minted", 0)) < max_arch:
        return False
    if state.get("pending_notes"):
        return False
    archs = state.get("architectures", [])
    if any(isinstance(a, Mapping) and a.get("stage") not in _TERMINAL_ARCH_STAGES for a in archs):
        return False
    return not ctx.tasks.list(status=("ready", "running"))


def _best_coder_task_id(ctx: ContextProtocol, state: Mapping[str, Any]) -> str | None:
    _, p_dir, _, s_dir = effective_metrics(ctx, state)
    archs = [a for a in state.get("architectures", []) if isinstance(a, dict)]
    ranked = pareto.rank_pareto_front(
        archs,
        x_direction=s_dir,
        y_direction=p_dir,
        require_feasible=True,
    )
    if not ranked:
        best_1d = pareto.select_best_primary(archs, x_direction=s_dir, y_direction=p_dir, require_feasible=True)
        tid_1d = best_1d.get("coder_task_id") if best_1d else None
        return str(tid_1d) if isinstance(tid_1d, str) and tid_1d.strip() else None
    tid = ranked[0].get("coder_task_id")
    return str(tid) if isinstance(tid, str) and tid.strip() else None


def _format_finish_summary(ctx: ContextProtocol, state: Mapping[str, Any]) -> str:
    p_metric, p_dir, s_metric, s_dir = effective_metrics(ctx, state)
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

    def _make_prepare_task(self, ctx: ContextProtocol) -> Task:
        req = {
            k: thaw_json_value(ctx.inputs[k])
            for k in ("research", "spec", "baseline_dir", "evaluator", "profiles", "fixed_paths")
            if k in ctx.inputs
        }
        return Task(
            kind="script",
            name="prepare",
            title="读取研究说明和基线证据",
            workdir={"from": "HEAD"},
            argv=[*_RUNNER_ARGV, "prepare"],
            env={"GROVE_EXPERIMENT_REQUEST": json.dumps(req, ensure_ascii=False)},
        )

    def _handle_prepare_event(
        self,
        ctx: ContextProtocol,
        state: dict[str, Any],
        event: TaskDone | TaskFailed,
    ) -> list[Action]:
        state["preparing"] = False
        if isinstance(event, TaskFailed):
            err = event.output_json.get("error") or str(event.error)
            return [Attention(f"nas_agent baseline prepare failed: {err}")]
        data = thaw_json_value(event.output_json)
        state["research_ctx"] = data
        spec = data["spec"]
        directions = spec["directions"]
        pri_keys = list(spec["metrics_schema"]["properties"]["primary"]["properties"].keys())
        aux_num_keys = [
            k for k in spec["metrics_schema"]["properties"]["auxiliary"]["properties"] if k in directions
        ]
        p_m = pri_keys[0]
        p_d = str(directions[p_m])
        if len(pri_keys) >= 2:
            s_m = pri_keys[1]
            s_d = str(directions[s_m])
        elif aux_num_keys:
            s_m = aux_num_keys[0]
            s_d = str(directions[s_m])
        else:
            s_m = p_m
            s_d = p_d
        state["effective_primary_metric"] = p_m
        state["effective_primary_direction"] = p_d
        state["effective_secondary_metric"] = s_m
        state["effective_secondary_direction"] = s_d
        state["best_arch_id"] = None
        # What the unmodified code measured is the baseline of the run, as in explicit mode
        measured = data.get("baseline") if isinstance(data.get("baseline"), Mapping) else {}
        flat, _, _ = _extract_runner_or_direct_payload({"metrics": measured})
        _baseline_from(ctx, state, flat, source="prepare", task_id=event.task.id)
        return []

    def _baseline_failed(self, ctx: ContextProtocol, state: dict[str, Any], detail: str) -> list[Action]:
        """The baseline could not be measured: stop and ask, since nothing can be judged against it."""
        state["calibrating"] = False
        state["baseline_failed"] = True
        publish_panels(ctx, state)
        return [
            Attention(
                f"nas_agent 标定基线失败：{detail}。没有基线就没法判断方案是否超过了起点。"
                "修好评估命令后继续运行会重新标定；不想标定，就把 calibrate_baseline 设为 false 重新开始。"
            )
        ]

    def _handle_baseline_event(
        self,
        ctx: ContextProtocol,
        state: dict[str, Any],
        event: TaskDone | TaskFailed,
    ) -> list[Action]:
        state["calibrating"] = False
        detail = ""
        if isinstance(event, TaskFailed):
            out_err = event.output_json.get("error") if isinstance(event.output_json, Mapping) else None
            detail = f"reason={event.error.reason}"
            if event.error.message:
                detail += f"; message={event.error.message}"
            if out_err:
                detail += f"; detail={out_err}"
        else:
            flat, _, _ = _extract_runner_or_direct_payload(event.output_json)
            baseline = _baseline_from(ctx, state, flat, source="probe", task_id=event.task.id)
            if baseline is None:
                p_metric, _, s_metric, _ = effective_metrics(ctx, state)
                detail = f"输出里既没有 {p_metric!r} 也没有 {s_metric!r}: got {dict(flat)!r}"
            else:
                p_metric, _, s_metric, _ = effective_metrics(ctx, state)
                measured = ((p_metric, baseline["primary"]), (s_metric, baseline["secondary"]))
                said = "、".join(f"{name}={value:.4g}" for name, value in measured if value is not None)
                ctx.headline(f"[nas_agent] 基线已标定（未改动的代码）：{said}", notify=True)
        if detail:
            return self._baseline_failed(ctx, state, detail)
        return self._finish_or_actions(ctx, state, _refill(ctx, state))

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

    def _dispatch_task_event(
        self,
        ctx: ContextProtocol,
        state: dict[str, Any],
        event: TaskDone | TaskFailed,
    ) -> list[Action]:
        if event.task.name == "baseline":
            return self._handle_baseline_event(ctx, state, event)

        if event.task.name == "prepare":
            prep_acts = self._handle_prepare_event(ctx, state, event)
            if prep_acts and isinstance(prep_acts[0], Attention):
                publish_panels(ctx, state)
                return prep_acts
            return self._finish_or_actions(ctx, state, _refill(ctx, state))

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
            "archive": self._handle_archive_event,
        }
        actions: list[Action] = []
        handler = handlers.get(event.task.name)
        if handler is not None:
            actions.extend(handler(ctx, state, arch, event))
        actions.extend(_refill(ctx, state))
        return self._finish_or_actions(ctx, state, actions)

    def _handle_started(self, ctx: ContextProtocol, state: dict[str, Any]) -> list[Action]:
        if state.get("research_mode"):
            state["preparing"] = True
            publish_panels(ctx, state)
            return [self._make_prepare_task(ctx)]
        pre = get_baseline(ctx)
        if pre is not None:
            _baseline_from(ctx, state, pre["values"], source="configured", task_id=pre["task_id"], record=False)
        if _calibrates(ctx, state):
            # The code the run starts from is measured first: nothing is proposed before it
            state["calibrating"] = True
            publish_panels(ctx, state)
            return [_make_baseline_task(ctx)]
        actions = _refill(ctx, state)
        if actions:
            p_m, p_d, s_m, s_d = effective_metrics(ctx, state)
            ctx.headline(
                f"[nas_agent] Started search across up to {effective_max_architectures(ctx, state)} architectures "
                f"({p_m} {p_d} vs {s_m} {s_d})",
                notify=True,
            )
        publish_panels(ctx, state)
        return actions

    def on_event(self, ctx: ContextProtocol, event: Event) -> list[Action]:
        state = _ensure_state(ctx)

        if isinstance(event, Started):
            return self._handle_started(ctx, state)

        if isinstance(event, Note):
            txt = event.text.strip()
            if txt:
                state.setdefault("pending_notes", []).append(txt)
                ctx.log(f"[nas_agent] Queued user note: {txt}")
            actions = _refill(ctx, state)
            publish_panels(ctx, state)
            return actions

        if isinstance(event, Resumed):
            if state.get("baseline_failed"):
                # The person who was asked says to go on: the baseline is measured again
                state["baseline_failed"] = False
                state["calibrating"] = True
                publish_panels(ctx, state)
                return [_make_baseline_task(ctx)]
            if state.get("research_mode") and state.get("research_ctx") is None and not state.get("preparing"):
                state["preparing"] = True
                return [self._make_prepare_task(ctx)]
            return self._finish_or_actions(ctx, state, _refill(ctx, state))

        if isinstance(event, (TaskDone, TaskFailed)):
            return self._dispatch_task_event(ctx, state, event)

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
                        title=f"重新提出方案 {arch['order']}（第 {int(arch['architect_retries']) + 1} 次）",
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
            if isinstance(impl_raw.get("report"), str) and impl_raw["report"].strip():
                arch["coder_report"] = impl_raw["report"].strip()
            if str(impl_raw.get("action") or "").strip() == "abandon":
                arch["probe_passed"] = False
                arch["feasible"] = False
                arch["terminal_outcome"] = "abandoned"
                arch["failure_detail"] = "Abandoned by coder after in-turn smoke/profile check"
                collect_records(
                    ctx,
                    CollectRecord(
                        key=str(arch["id"]),
                        source_task_id=arch["coder_task_id"],
                        parent_key=arch.get("base_arch_id") or ("baseline" if state.get("research_mode") else None),
                        outcome="abandoned",
                        fields={"arch_name": arch.get("arch_name"), "hypothesis": arch.get("hypothesis")},
                        merge=True,
                    ),
                )
                arch["stage"] = "reflecting"
                return [_build_reflector_task(ctx, state, arch, commit_dict)]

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

    def _handle_archive_event(
        self,
        ctx: ContextProtocol,
        state: dict[str, Any],
        arch: dict[str, Any],
        event: TaskDone | TaskFailed,
    ) -> list[Action]:
        return handle_archive_event(ctx, state, arch, event)


__all__ = ["PROBE_ABORT_REGEX", "NasAgent"]
