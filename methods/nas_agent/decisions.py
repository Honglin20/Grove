"""Hardware/proxy gate verification, Pareto evaluation accounting, and probe/train/reflector transitions."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from grove.api import Action, ContextProtocol, TaskDone, TaskFailed

from . import memory, pareto
from .prompts import (
    _arch_map,
    _build_coder_task,
    _build_reflector_task,
    _build_train_task,
    _resolve_commit_dict,
)


def record_final_evaluation(
    ctx: ContextProtocol,
    state: dict[str, Any],
    arch: dict[str, Any],
    *,
    primary_val: float | None,
) -> None:
    """Update evaluation history, 2D Pareto frontier membership, parent deltas, and throttled headline."""
    inp = ctx.inputs
    p_metric = str(inp["primary_metric"])
    p_dir = str(inp["primary_direction"])
    s_dir = str(inp["secondary_direction"])

    state["eval_seq"] = int(state.get("eval_seq", 0)) + 1
    eval_idx = int(state["eval_seq"])
    arch["eval_index"] = eval_idx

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


def _probe_failure_diagnostics(event: TaskDone | TaskFailed) -> str | None:
    if isinstance(event, TaskFailed):
        parts = [f"reason={event.error.reason}"]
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
    if pareto.finite_float(out.get("proxy_score")) is None:
        return f"probe output missing finite 'proxy_score': got {dict(out)!r}"
    return None


def _check_probe_gates(
    inp: Mapping[str, Any],
    params_v: float | None,
    lat_v: float | None,
    proxy_v: float,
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

    if proxy_v < proxy_thr:
        proxy_violations.append(f"proxy_score {proxy_v:g} < proxy_threshold {proxy_thr:g}")
    return constraint_violations, proxy_violations


def _apply_probe_metrics(
    arch: dict[str, Any],
    out: Mapping[str, Any],
    s_metric: str,
) -> tuple[float | None, float | None, float]:
    params_v = pareto.finite_float(out.get("params"))
    lat_v = pareto.finite_float(out.get("latency_ms"))
    proxy_v = float(pareto.finite_float(out.get("proxy_score")) or 0.0)
    sec_v = pareto.finite_float(out.get(s_metric))
    if sec_v is None and s_metric == "params":
        sec_v = params_v
    elif sec_v is None and s_metric in ("latency_ms", "latency"):
        sec_v = lat_v

    arch["params"] = int(params_v) if (params_v is not None and params_v.is_integer()) else params_v
    arch["latency_ms"] = lat_v
    arch["proxy_score"] = proxy_v
    if sec_v is not None:
        arch["secondary_val"] = sec_v
    return params_v, lat_v, proxy_v


def handle_probe_event(
    ctx: ContextProtocol,
    state: dict[str, Any],
    arch: dict[str, Any],
    event: TaskDone | TaskFailed,
) -> list[Action]:
    inp = ctx.inputs
    max_retries = max(0, int(inp["max_coder_retries"]))
    p_metric = str(inp["primary_metric"])
    s_metric = str(inp["secondary_metric"])
    train_cmd = list(inp.get("train_cmd") or [])

    state["probes_total"] = int(state.get("probes_total", 0)) + 1

    fail_diag = _probe_failure_diagnostics(event)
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
    out = event.output_json
    state["probes_passed"] = int(state.get("probes_passed", 0)) + 1
    arch["probe_passed"] = True

    params_v, lat_v, proxy_v = _apply_probe_metrics(arch, out, s_metric)
    constraint_violations, proxy_violations = _check_probe_gates(inp, params_v, lat_v, proxy_v)
    all_violations = constraint_violations + proxy_violations
    if all_violations:
        arch["feasible"] = False
        arch["gate_passed"] = False
        arch["rejection_reasons"] = all_violations
        arch["terminal_outcome"] = "constraint_rejected" if constraint_violations else "proxy_rejected"
        if not train_cmd:
            maybe_pri = pareto.finite_float(out.get(p_metric))
            if maybe_pri is not None:
                arch["primary_val"] = maybe_pri
        record_final_evaluation(ctx, state, arch, primary_val=None)
        arch["stage"] = "reflecting"
        return [_build_reflector_task(ctx, state, arch, _resolve_commit_dict(ctx, arch))]

    arch["feasible"] = True
    arch["gate_passed"] = True
    if train_cmd:
        arch["stage"] = "training"
        return [_build_train_task(ctx, arch)]

    pri_v = pareto.finite_float(out.get(p_metric))
    record_final_evaluation(ctx, state, arch, primary_val=pri_v if pri_v is not None else proxy_v)
    arch["stage"] = "reflecting"
    return [_build_reflector_task(ctx, state, arch, _resolve_commit_dict(ctx, arch))]


def handle_train_event(
    ctx: ContextProtocol,
    state: dict[str, Any],
    arch: dict[str, Any],
    event: TaskDone | TaskFailed,
) -> list[Action]:
    inp = ctx.inputs
    p_metric = str(inp["primary_metric"])
    s_metric = str(inp["secondary_metric"])

    if isinstance(event, TaskFailed):
        parts = [f"reason={event.error.reason}"]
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

    out = event.output_json
    t_params = pareto.finite_float(out.get("params"))
    if t_params is not None:
        arch["params"] = int(t_params) if t_params.is_integer() else t_params
    t_lat = pareto.finite_float(out.get("latency_ms"))
    if t_lat is not None:
        arch["latency_ms"] = t_lat
    t_sec = pareto.finite_float(out.get(s_metric))
    if t_sec is not None:
        arch["secondary_val"] = t_sec

    pri_v = pareto.finite_float(out.get(p_metric))
    if pri_v is None:
        arch["feasible"] = False
        arch["terminal_outcome"] = "train_failed"
        arch["failure_detail"] = f"train output missing finite primary_metric {p_metric!r}: got {dict(out)!r}"
        record_final_evaluation(ctx, state, arch, primary_val=None)
    else:
        state["trains_completed"] = int(state.get("trains_completed", 0)) + 1
        record_final_evaluation(ctx, state, arch, primary_val=pri_v)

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
    memory.record_reflection(
        state["memory"],
        arch=arch,
        raw_reflection=raw_refl,
        commit_info=commit_dict,
    )

    outcome = str(arch.get("terminal_outcome") or "")
    if arch.get("feasible") is True and pareto.finite_float(arch.get("primary_val")) is not None:
        arch["stage"] = "completed"
    elif outcome in ("constraint_rejected", "proxy_rejected"):
        arch["stage"] = "rejected"
    else:
        arch["stage"] = "failed"
    return []
