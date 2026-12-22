"""Hardware/proxy gate verification, Stepping-Stone accounting, and two-phase dataset archival for ``nas_agent``."""

from __future__ import annotations

import json
from collections.abc import Mapping
from typing import Any

from grove.api import (
    Action,
    ArtifactSource,
    CollectRecord,
    ContextProtocol,
    Task,
    TaskDone,
    TaskFailed,
    collect_records,
    thaw_json_value,
)

from . import memory, pareto
from .prompts import (
    _RUNNER_ARGV,
    _arch_map,
    _build_coder_task,
    _build_reflector_task,
    _build_train_task,
    _resolve_commit_dict,
    effective_metrics,
    has_two_stage_train,
)


def _extract_runner_or_direct_payload(out: Mapping[str, Any]) -> tuple[dict[str, Any], dict[str, Any], dict[str, Any]]:
    """Unpack either unified ``{metrics: {primary, auxiliary}}`` or direct flat JSON output."""
    raw_m = out.get("metrics")
    if isinstance(raw_m, Mapping) and isinstance(raw_m.get("primary"), Mapping):
        pri = dict(thaw_json_value(raw_m["primary"]))
        aux = dict(thaw_json_value(raw_m.get("auxiliary") or {}))
        flat = {**aux, **pri}
        return flat, pri, aux
    flat_direct = dict(thaw_json_value(out))
    return flat_direct, {}, {}


def _refresh_stepping_stones(state: dict[str, Any], s_dir: str, p_dir: str) -> None:
    archs: list[dict[str, Any]] = state["architectures"]
    stones = pareto.stepping_stone_ids(archs, secondary_direction=s_dir, primary_direction=p_dir)
    for item in archs:
        item["is_stepping_stone"] = item["id"] in stones


def _collect_arch_phase1(
    ctx: ContextProtocol,
    state: Mapping[str, Any],
    arch: Mapping[str, Any],
    *,
    stage_fidelity: str,
    outcome: str,
) -> None:
    p_metric, _, s_metric, _ = effective_metrics(ctx, state)
    eval_ids = [tid for tid in (arch.get("probe_task_id"), arch.get("train_task_id")) if isinstance(tid, str) and tid]
    tags: list[str] = []
    if arch.get("on_pareto_front"):
        tags.append("pareto_front")
    if arch.get("is_stepping_stone"):
        tags.append("stepping_stone")
    fields: dict[str, Any] = {
        "arch_name": arch.get("arch_name"),
        "hypothesis": arch.get("hypothesis"),
        "structural_changes": list(arch.get("structural_changes") or ()),
        "primary_metrics": arch.get("primary_metrics") or (
            {p_metric: arch["primary_val"]} if arch.get("primary_val") is not None else {}
        ),
        "auxiliary_metrics": arch.get("auxiliary_metrics") or {},
    }
    if arch.get("primary_val") is not None:
        fields[p_metric] = arch["primary_val"]
    if arch.get("secondary_val") is not None:
        fields[s_metric] = arch["secondary_val"]
    if arch.get("latency_ms") is not None:
        fields["latency_ms"] = arch["latency_ms"]
    if arch.get("params") is not None:
        fields["params"] = arch["params"]
    if arch.get("rejection_reasons"):
        fields["rejection_reasons"] = list(arch["rejection_reasons"])

    parent_key = arch.get("base_arch_id") or ("baseline" if state.get("research_mode") else None)
    collect_records(
        ctx,
        CollectRecord(
            key=str(arch["id"]),
            source_task_id=arch.get("coder_task_id"),
            eval_task_ids=eval_ids,
            parent_key=parent_key,
            outcome=outcome,
            tags=tags,
            fidelity={"stage": stage_fidelity},
            fields=fields,
            merge=True,
        ),
    )


def _compose_reflection_report(
    ctx: ContextProtocol,
    state: Mapping[str, Any],
    arch: Mapping[str, Any],
    lesson: Mapping[str, Any],
    raw_refl: Any,
) -> str:
    if isinstance(raw_refl, Mapping) and isinstance(raw_refl.get("report"), str) and raw_refl["report"].strip():
        return raw_refl["report"].strip()
    p_metric, _, s_metric, _ = effective_metrics(ctx, state)
    lines = [
        f"# Architecture `{arch['id']}` (`{arch.get('arch_name')}`) — `{arch.get('terminal_outcome')}`",
        f"- **Parent**: `{arch.get('base_arch_id') or 'HEAD'}`",
        f"- **Hypothesis**: {arch.get('hypothesis')}",
        f"- **`{p_metric}`**: `{arch.get('primary_val')}` | **`{s_metric}`**: `{arch.get('secondary_val')}`",
        "",
        "## Structural Credit Assignment",
        str(lesson.get("structural_attribution") or ""),
        "",
        "## Actionable Falsification Rule",
        str(lesson.get("actionable_rule") or ""),
    ]
    if arch.get("coder_report"):
        lines.extend(["", "## In-Turn Smoke / Profiling Notes", str(arch["coder_report"])])
    return "\n".join(lines)


def make_nas_archive_task(arch_id: str, report_text: str, status: str) -> Task:
    req = {"status": status, "report_text": report_text}
    return Task(
        kind="script",
        name="archive",
        cwd=".",
        argv=[*_RUNNER_ARGV, "archive"],
        env={"GROVE_EXPERIMENT_REQUEST": json.dumps(req, ensure_ascii=False)},
        meta={"arch": arch_id, "stage": "archive"},
    )


def record_final_evaluation(
    ctx: ContextProtocol,
    state: dict[str, Any],
    arch: dict[str, Any],
    *,
    primary_val: float | None,
) -> None:
    """Update evaluation history, 2D Pareto frontier, Stepping-Stone pool, parent deltas, and headline."""
    p_metric, p_dir, _, s_dir = effective_metrics(ctx, state)

    state["eval_seq"] = int(state.get("eval_seq", 0)) + 1
    eval_idx = int(state["eval_seq"])
    arch["eval_index"] = eval_idx
    _refresh_stepping_stones(state, s_dir, p_dir)

    if primary_val is None or not arch.get("feasible", False):
        state["progress_attempts"].append([eval_idx, None])
        return

    arch["primary_val"] = primary_val
    state["progress_attempts"].append([eval_idx, primary_val])

    by_id = _arch_map(state)
    base_id = arch.get("base_arch_id")
    base_arch = by_id.get(str(base_id)) if isinstance(base_id, str) else None
    if base_arch is not None:
        bpv = pareto.finite_float(base_arch.get("primary_val"))
        bsv = pareto.finite_float(base_arch.get("secondary_val"))
        sv = pareto.finite_float(arch.get("secondary_val"))
        if bpv is not None:
            arch["primary_delta"] = primary_val - bpv
        if bsv is not None and sv is not None:
            arch["secondary_delta"] = sv - bsv

    archs: list[dict[str, Any]] = state["architectures"]
    front_ids = pareto.pareto_front_ids(archs, x_direction=s_dir, y_direction=p_dir, require_feasible=True)
    for item in archs:
        item["on_pareto_front"] = item["id"] in front_ids
    _refresh_stepping_stones(state, s_dir, p_dir)

    prev_best = pareto.finite_float(state.get("best_primary"))
    is_new_best = prev_best is None or pareto.is_better(primary_val, prev_best, p_dir)
    if is_new_best:
        state["best_primary"] = primary_val
        state["best_arch_id"] = arch["id"]

    cur_best = float(state["best_primary"])
    state["best_curve"].append([eval_idx, cur_best])

    if arch["id"] in front_ids:
        arch["terminal_outcome"] = "pareto_advance"
        if is_new_best:
            state["progress_marks"].append(
                {"x": eval_idx, "y": primary_val, "label": str(arch["id"]), "role": "good"}
            )
    elif base_arch is not None and pareto.finite_float(base_arch.get("primary_val")) is not None:
        bpv_val = float(base_arch["primary_val"])
        arch["terminal_outcome"] = "improved" if pareto.is_better(primary_val, bpv_val, p_dir) else "regressed"
    else:
        arch["terminal_outcome"] = "improved" if is_new_best else "regressed"

    notify = is_new_best or (arch["id"] in front_ids) or (eval_idx % 4 == 0)
    ctx.headline(
        f"[nas_agent] {arch['id']} ({arch.get('arch_name')}) {p_metric}={primary_val:.4g} | "
        f"best={cur_best:.4g} ({state.get('best_arch_id')}) | Pareto front={len(front_ids)}",
        notify=notify,
    )


def _probe_failure_diagnostics(
    event: TaskDone | TaskFailed,
    *,
    research_mode: bool,
    p_metric: str,
) -> str | None:
    if isinstance(event, TaskFailed):
        out_err = event.output_json.get("error") if isinstance(event.output_json, Mapping) else None
        parts = [f"reason={event.error.reason}"]
        if out_err:
            parts.append(f"detail={out_err}")
        if event.error.matched_line:
            parts.append(f"matched_line={event.error.matched_line!r}")
        if event.error.message:
            parts.append(f"message={event.error.message}")
        if event.exit_code is not None:
            parts.append(f"exit_code={event.exit_code}")
        return "; ".join(parts)

    out = event.output_json
    if event.exit_code != 0:
        return f"probe exited with non-zero code {event.exit_code}"
    if out.get("valid") is False:
        return f"probe reported valid=false: {out.get('error') or out}"
    flat, _, _ = _extract_runner_or_direct_payload(out)
    if research_mode:
        if pareto.finite_float(flat.get(p_metric)) is None and pareto.finite_float(flat.get("proxy_score")) is None:
            return f"probe output missing finite {p_metric!r}: got {flat!r}"
        return None
    if pareto.finite_float(flat.get("proxy_score")) is None:
        return f"probe output missing finite 'proxy_score': got {dict(out)!r}"
    return None


def _check_probe_gates(
    inp: Mapping[str, Any],
    params_v: float | None,
    lat_v: float | None,
    proxy_v: float,
    *,
    check_proxy: bool = True,
) -> tuple[list[str], list[str]]:
    max_params = float(inp["max_params"])
    max_lat = float(inp["max_latency_ms"])
    proxy_thr = float(inp["proxy_threshold"])

    constraint_violations: list[str] = []
    proxy_violations: list[str] = []

    if max_params > 0:
        if params_v is None:
            constraint_violations.append(f"missing 'params' required by max_params={max_params:g}")
        elif params_v > max_params:
            constraint_violations.append(f"params {params_v:g} > max_params {max_params:g}")

    if max_lat > 0:
        if lat_v is None:
            constraint_violations.append(f"missing 'latency_ms' required by max_latency_ms={max_lat:g}")
        elif lat_v > max_lat:
            constraint_violations.append(f"latency_ms {lat_v:g} > max_latency_ms {max_lat:g}")

    if check_proxy and proxy_v < proxy_thr:
        proxy_violations.append(f"proxy_score {proxy_v:g} < proxy_threshold {proxy_thr:g}")
    return constraint_violations, proxy_violations


def _apply_probe_metrics(
    arch: dict[str, Any],
    flat: Mapping[str, Any],
    pri_map: Mapping[str, Any],
    aux_map: Mapping[str, Any],
    p_metric: str,
    s_metric: str,
) -> tuple[float | None, float | None, float]:
    if pri_map:
        arch["primary_metrics"] = dict(pri_map)
    if aux_map:
        arch["auxiliary_metrics"] = dict(aux_map)
    params_v = pareto.finite_float(flat.get("params"))
    lat_v = pareto.finite_float(flat.get("latency_ms"))
    if lat_v is None and pareto.finite_float(flat.get("latency_us")) is not None:
        lat_v = float(pareto.finite_float(flat.get("latency_us")) or 0.0) / 1000.0
    raw_prx = pareto.finite_float(flat.get("proxy_score"))
    if raw_prx is None:
        raw_prx = pareto.finite_float(flat.get(p_metric))
    proxy_v = float(raw_prx if raw_prx is not None else 0.0)
    sec_v = pareto.finite_float(flat.get(s_metric))
    if sec_v is None and s_metric == "params":
        sec_v = params_v
    elif sec_v is None and s_metric in ("latency_ms", "latency"):
        sec_v = lat_v
    elif sec_v is None and state_has_single_objective(s_metric, p_metric):
        sec_v = float(arch.get("order") or 0)

    arch["params"] = int(params_v) if (params_v is not None and params_v.is_integer()) else params_v
    arch["latency_ms"] = lat_v
    arch["proxy_score"] = proxy_v
    if sec_v is not None:
        arch["secondary_val"] = sec_v
    return params_v, lat_v, proxy_v


def state_has_single_objective(s_metric: str, p_metric: str) -> bool:
    return s_metric == p_metric


def handle_probe_event(
    ctx: ContextProtocol,
    state: dict[str, Any],
    arch: dict[str, Any],
    event: TaskDone | TaskFailed,
) -> list[Action]:
    inp = ctx.inputs
    rmode = bool(state.get("research_mode"))
    max_retries = max(0, int(inp["max_coder_retries"]))
    p_metric, _, s_metric, _ = effective_metrics(ctx, state)
    two_stage = has_two_stage_train(ctx, state)

    state["probes_total"] = int(state.get("probes_total", 0)) + 1

    fail_diag = _probe_failure_diagnostics(event, research_mode=rmode, p_metric=p_metric)
    if fail_diag is not None:
        if int(arch.get("retry", 0)) < max_retries:
            arch["retry"] = int(arch.get("retry", 0)) + 1
            arch["stage"] = "coder"
            return [_build_coder_task(ctx, state, arch, mode="debug", debug_diagnostics=fail_diag)]

        arch["probe_passed"] = False
        arch["feasible"] = False
        arch["terminal_outcome"] = "probe_failed"
        arch["failure_detail"] = fail_diag
        record_final_evaluation(ctx, state, arch, primary_val=None)
        arch["stage"] = "reflecting"
        return [_build_reflector_task(ctx, state, arch, _resolve_commit_dict(ctx, arch))]

    assert isinstance(event, TaskDone)
    arch["probe_task_id"] = event.task.id
    flat, pri_map, aux_map = _extract_runner_or_direct_payload(event.output_json)
    state["probes_passed"] = int(state.get("probes_passed", 0)) + 1
    arch["probe_passed"] = True

    params_v, lat_v, proxy_v = _apply_probe_metrics(arch, flat, pri_map, aux_map, p_metric, s_metric)
    # In legacy mode proxy_score < proxy_threshold always checks; in research mode only if proxy_threshold > 0
    constraint_violations, proxy_violations = (
        _check_probe_gates(inp, params_v, lat_v, proxy_v, check_proxy=(not rmode or float(inp["proxy_threshold"]) > 0))
    )
    if not rmode and proxy_v < float(inp["proxy_threshold"]) and not proxy_violations:
        proxy_violations.append(f"proxy_score {proxy_v:g} < proxy_threshold {float(inp['proxy_threshold']):g}")

    all_violations = constraint_violations + proxy_violations
    if all_violations:
        arch["feasible"] = False
        arch["gate_passed"] = False
        arch["rejection_reasons"] = all_violations
        arch["terminal_outcome"] = "constraint_rejected" if constraint_violations else "proxy_rejected"
        if not two_stage:
            maybe_pri = pareto.finite_float(flat.get(p_metric))
            if maybe_pri is not None:
                arch["primary_val"] = maybe_pri
        record_final_evaluation(ctx, state, arch, primary_val=None)
        # Zero survivor bias: archive rejected hardware/latency sample with measured latency & ONNX!
        _collect_arch_phase1(ctx, state, arch, stage_fidelity="quick", outcome=str(arch["terminal_outcome"]))
        arch["stage"] = "reflecting"
        return [_build_reflector_task(ctx, state, arch, _resolve_commit_dict(ctx, arch))]

    arch["feasible"] = True
    arch["gate_passed"] = True
    if two_stage:
        arch["stage"] = "training"
        return [_build_train_task(ctx, arch)]

    pri_v = pareto.finite_float(flat.get(p_metric))
    if rmode and arch.get("secondary_val") is None:
        arch["secondary_val"] = float(arch.get("order") or 0)
    record_final_evaluation(ctx, state, arch, primary_val=pri_v if pri_v is not None else proxy_v)
    out_lbl = str(arch.get("terminal_outcome") or "evaluated")
    _collect_arch_phase1(ctx, state, arch, stage_fidelity="default", outcome=out_lbl)
    arch["stage"] = "reflecting"
    return [_build_reflector_task(ctx, state, arch, _resolve_commit_dict(ctx, arch))]


def handle_train_event(
    ctx: ContextProtocol,
    state: dict[str, Any],
    arch: dict[str, Any],
    event: TaskDone | TaskFailed,
) -> list[Action]:
    p_metric, _, s_metric, _ = effective_metrics(ctx, state)

    if isinstance(event, TaskFailed):
        out_err = event.output_json.get("error") if isinstance(event.output_json, Mapping) else None
        parts = [f"reason={event.error.reason}"]
        if out_err:
            parts.append(f"detail={out_err}")
        if event.error.matched_line:
            parts.append(f"matched_line={event.error.matched_line!r}")
        if event.error.message:
            parts.append(f"message={event.error.message}")
        arch["feasible"] = False
        arch["terminal_outcome"] = "train_failed"
        arch["failure_detail"] = "; ".join(parts)
        record_final_evaluation(ctx, state, arch, primary_val=None)
        arch["stage"] = "reflecting"
        return [_build_reflector_task(ctx, state, arch, _resolve_commit_dict(ctx, arch))]

    arch["train_task_id"] = event.task.id
    flat, pri_map, aux_map = _extract_runner_or_direct_payload(event.output_json)
    if pri_map:
        arch["primary_metrics"] = dict(pri_map)
    if aux_map:
        arch["auxiliary_metrics"] = dict(aux_map)
    t_params = pareto.finite_float(flat.get("params"))
    if t_params is not None:
        arch["params"] = int(t_params) if t_params.is_integer() else t_params
    t_lat = pareto.finite_float(flat.get("latency_ms"))
    if t_lat is None and pareto.finite_float(flat.get("latency_us")) is not None:
        t_lat = float(pareto.finite_float(flat.get("latency_us")) or 0.0) / 1000.0
    if t_lat is not None:
        arch["latency_ms"] = t_lat
    t_sec = pareto.finite_float(flat.get(s_metric))
    if t_sec is not None:
        arch["secondary_val"] = t_sec

    pri_v = pareto.finite_float(flat.get(p_metric))
    if pri_v is None:
        arch["feasible"] = False
        arch["terminal_outcome"] = "train_failed"
        arch["failure_detail"] = f"train output missing finite primary_metric {p_metric!r}: got {flat!r}"
        record_final_evaluation(ctx, state, arch, primary_val=None)
    else:
        state["trains_completed"] = int(state.get("trains_completed", 0)) + 1
        if state.get("research_mode") and arch.get("secondary_val") is None:
            arch["secondary_val"] = float(arch.get("order") or 0)
        record_final_evaluation(ctx, state, arch, primary_val=pri_v)
        t_out_lbl = str(arch.get("terminal_outcome") or "evaluated")
        _collect_arch_phase1(ctx, state, arch, stage_fidelity="full", outcome=t_out_lbl)

    arch["stage"] = "reflecting"
    return [_build_reflector_task(ctx, state, arch, _resolve_commit_dict(ctx, arch))]


def handle_reflector_event(
    ctx: ContextProtocol,
    state: dict[str, Any],
    arch: dict[str, Any],
    event: TaskDone | TaskFailed,
) -> list[Action]:
    raw_refl = event.json("reflection.json", default=None) if isinstance(event, TaskDone) else None
    commit_dict = _resolve_commit_dict(ctx, arch)
    lesson = memory.record_reflection(
        state["memory"],
        arch=arch,
        raw_reflection=raw_refl,
        commit_info=commit_dict,
    )

    outcome = str(arch.get("terminal_outcome") or "")
    if arch.get("feasible") is True and pareto.finite_float(arch.get("primary_val")) is not None:
        arch["stage"] = "completed"
    elif outcome in ("constraint_rejected", "proxy_rejected", "abandoned"):
        arch["stage"] = "rejected"
    else:
        arch["stage"] = "failed"

    if state.get("research_mode") and arch.get("coder_task_id"):
        rep = _compose_reflection_report(ctx, state, arch, lesson, raw_refl)
        arch_status = "abandoned" if outcome == "abandoned" else "completed"
        return [make_nas_archive_task(str(arch["id"]), rep, arch_status)]
    return []


def handle_archive_event(
    ctx: ContextProtocol,
    state: Mapping[str, Any],
    arch: Mapping[str, Any],
    event: TaskDone | TaskFailed,
) -> list[Action]:
    if isinstance(event, TaskDone):
        eval_ids = [
            *(tid for tid in (arch.get("probe_task_id"), arch.get("train_task_id")) if isinstance(tid, str) and tid),
            event.task.id,
        ]
        parent_key = arch.get("base_arch_id") or ("baseline" if state.get("research_mode") else None)
        collect_records(
            ctx,
            CollectRecord(
                key=str(arch["id"]),
                source_task_id=arch.get("coder_task_id"),
                eval_task_ids=eval_ids,
                parent_key=parent_key,
                outcome=str(arch.get("terminal_outcome") or "completed"),
                artifacts={"report": ArtifactSource(path="report.md", task_id=event.task.id, optional=True)},
                merge=True,
            ),
        )
    return []
