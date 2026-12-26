"""Atlas state schema, threshold defaults, dual/single objective mode detection, and degradations."""

from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping
from typing import Any

from . import lineage, meta, notes, plateau

DEFAULT_THRESHOLDS: dict[str, float] = {
    "min_val_test_abs": 200.0,
    "min_val_test_frac": 0.2,
    "jaccard_max": 0.6,
    "max_views_per_axis": 2.0,
    "learnability_min_gain": 0.10,
    "r0_self_check_auc_max": 0.56,
    "lowfi_gain_fraction": 0.85,
    "lowfi_tau_min": 0.60,
    "prune_tau_offset": 0.05,
    "screen_a_min": -2.0,
    "parity_rel_diff_max": 0.15,
    "repro_rel_diff_max": 0.02,
    "storage_cap_gb": 200.0,
}


def effective_thresholds(inputs: Mapping[str, Any]) -> dict[str, float]:
    out = dict(DEFAULT_THRESHOLDS)
    raw = inputs.get("thresholds")
    if isinstance(raw, Mapping):
        for k, v in raw.items():
            if isinstance(v, (int, float)) and not isinstance(v, bool):
                out[str(k)] = float(v)
    return out


def is_dual_objective(inputs: Mapping[str, Any]) -> bool:
    """True only when ``enable_latency`` is not False AND ``latency_cmd`` is non-empty."""
    if inputs.get("enable_latency") is False:
        return False
    raw_cmd = inputs.get("latency_cmd")
    if isinstance(raw_cmd, (list, tuple)):
        return any(str(part).strip() for part in raw_cmd)
    if isinstance(raw_cmd, str):
        return bool(raw_cmd.strip())
    return False


def record_degradation(
    state: dict[str, Any],
    stage: str,
    code: str,
    message: str,
    detail: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Append a structured degradation record to ``state['degradations']``."""
    entry: dict[str, Any] = {
        "stage": str(stage),
        "code": str(code),
        "message": str(message),
    }
    if detail:
        entry["detail"] = dict(detail)
    degs = state.setdefault("degradations", [])
    degs.append(entry)
    return entry


def compute_protocol_fingerprint(lock_hash: str, manifest_hash: str, fidelity_hash: str) -> str:
    payload = f"{lock_hash}|{manifest_hash}|{fidelity_hash}".encode()
    return hashlib.sha256(payload).hexdigest()[:16]


def hash_json(data: Any) -> str:
    blob = json.dumps(data, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(blob).hexdigest()


def effective_lineages(state: Mapping[str, Any], inputs: Mapping[str, Any]) -> int:
    override = state.get("effective_lineages")
    if isinstance(override, int) and override >= 1:
        return override
    return max(1, int(inputs.get("lineages", 4)))


def effective_rounds(state: Mapping[str, Any], inputs: Mapping[str, Any]) -> int:
    override = state.get("effective_rounds")
    if isinstance(override, int) and override >= 1:
        return override
    return max(1, int(inputs.get("rounds", 2)))


def effective_seeds(state: Mapping[str, Any], inputs: Mapping[str, Any]) -> int:
    override = state.get("effective_seeds")
    if isinstance(override, int) and override >= 1:
        return override
    return max(1, int(inputs.get("seeds", 2)))


def effective_max_inflight(state: Mapping[str, Any], inputs: Mapping[str, Any]) -> int:
    raw = int(inputs.get("max_inflight", 0))
    m = effective_lineages(state, inputs)
    return max(1, min(m, raw)) if raw > 0 else m


def candidate_budget(state: Mapping[str, Any], inputs: Mapping[str, Any]) -> int:
    return effective_rounds(state, inputs) * effective_lineages(state, inputs)


def attempt_budget(state: Mapping[str, Any], inputs: Mapping[str, Any]) -> int:
    return 2 * candidate_budget(state, inputs)


def new_state(inputs: Mapping[str, Any]) -> dict[str, Any]:
    dual = is_dual_objective(inputs)
    patience = max(1, int(inputs.get("plateau_patience", 4)))
    return {
        "phase": "A",
        "dual_objective": dual,
        "degradations": [],
        "survey_attempts": 0,
        "survey_feedback": None,
        "survey_task_id": None,
        "contract": {},
        "contract_report": {},
        "views_attempts": 0,
        "views_feedback": None,
        "views_task_id": None,
        "axes": [],
        "axes_table_path": None,
        "view_manifest": {},
        "split_evidence": {},
        "single_view_mode": False,
        "views": ["R0"],
        "calib_task_id": None,
        "calib": {},
        "fidelity": {},
        "harness_lock": {},
        "protocol_fingerprint": None,
        "lowfi_unreliable": False,
        "lowfi_doubled": False,
        "budget_steps": max(1, int(inputs.get("max_steps", 0)) or 40),
        "baseline_metrics": {},
        "baseline_latency": None,
        "sigma_by_view": {},
        "plan_attempts": 0,
        "plan_feedback": None,
        "directions": [],
        "lineage": lineage.empty(),
        "notes": notes.empty(),
        "meta": meta.empty(),
        "watch": plateau.empty(patience=patience),
        "evaluated_count": 0,
        "attempt_count": 0,
        "eval_cache": {},
        "eval_jobs": {},
        "graph_hashes": {},
        "pending_tasks": {},
        "last_notes_at": 0,
        "final_selection": [],
        "final_results": {},
        "final_report": {},
        "gpu_hours_used": 0.0,
        "effective_seeds": max(1, int(inputs.get("seeds", 2))),
        "effective_lineages": max(1, int(inputs.get("lineages", 4))),
        "effective_rounds": max(1, int(inputs.get("rounds", 2))),
        "task_seq": 0,
        "prep_done": {"survey": False, "views": False, "calib": False},
        "final_done": {"select": False, "full_train": False, "report": False},
        "prep_nodes": {"survey": "prep_survey", "views": "prep_views", "calib": "prep_calib"},
        "final_nodes": {"select": "final_select", "full_train": "final_train", "report": "final_report"},
        "active_eval_keys": {},
        "next_view_cursor": 0,
        "meta_trigger_cand": None,
        "stalled_lane": None,
    }


def next_task_seq(state: dict[str, Any]) -> int:
    val = int(state.get("task_seq", 0)) + 1
    state["task_seq"] = val
    return val
