"""BlockFit run state: initial layout, derived configuration, and autonomous fidelity ladder planning."""

from __future__ import annotations

import math
import re
from collections.abc import Mapping
from typing import Any

REQUIRED_INPUTS = ("block_target",)

_DUR_RE = re.compile(r"^\s*(\d+(?:\.\d+)?)\s*([smhd]?)\s*$")


def duration_seconds(text: Any, default: float) -> float:
    """Parse '20m' / '2h' / '90' (seconds) into seconds; return default for 'auto' or empty."""
    if isinstance(text, (int, float)) and not isinstance(text, bool):
        return float(text)
    s = str(text or "").strip().lower()
    if not s or s == "auto":
        return default
    m = _DUR_RE.match(s)
    if not m:
        return default
    val = float(m.group(1))
    return val * {"": 1, "s": 1, "m": 60, "h": 3600, "d": 86400}[m.group(2)]


def missing_inputs(inputs: Mapping[str, Any]) -> list[str]:
    missing: list[str] = []
    for key in REQUIRED_INPUTS:
        val = inputs.get(key)
        if val is None or (isinstance(val, (str, list, tuple)) and len(val) == 0):
            missing.append(key)
    target = str(inputs.get("block_target") or "")
    if target and "::" not in target:
        missing.append("block_target (format must be `path.py::ClassName`)")
    return missing


def _clean_resources(raw: Any, default: Mapping[str, int]) -> dict[str, int]:
    src = default if raw is None else raw
    if not isinstance(src, Mapping):
        return dict(default)
    out: dict[str, int] = {}
    for k, v in src.items():
        name = str(k).strip()
        if not name or isinstance(v, bool):
            continue
        cnt = int(v)
        if cnt > 0:
            out[name] = cnt
    return out


def derive_config(inputs: Mapping[str, Any]) -> dict[str, Any]:
    raw_ts = int(inputs.get("train_slots") or 0)
    train_slots = max(1, raw_ts if raw_ts > 0 else int(inputs.get("gpu_slots") or 1))
    full_slots = int(inputs.get("full_train_slots") or 0)
    if full_slots <= 0:
        full_slots = max(2, train_slots // 2)
    full_slots = max(1, min(full_slots, train_slots))
    train_resources = _clean_resources(inputs.get("train_resources"), {"gpu": 1})
    latency_resources = _clean_resources(inputs.get("latency_resources"), {})
    lineages = max(1, int(inputs.get("lineages") or 4))
    camp_c = int(inputs.get("campaign_candidates") or 0) or 12 * lineages
    raw_fracs = list(inputs.get("calib_fractions") or [])
    user_fractions = sorted({float(f) for f in raw_fracs if 0 < float(f) <= 1.0})
    r1_raw = str(inputs.get("rung1_job_target") or "auto").strip()
    r1_auto = r1_raw.lower() in ("", "auto")
    lr_scales = [float(x) for x in (inputs.get("lr_scales") or [0.5, 1.0, 2.0]) if float(x) > 0]
    if 1.0 not in lr_scales:
        lr_scales.append(1.0)
    raw_metric = str(inputs.get("primary_metric") or "").strip()
    ft_raw = str(inputs.get("full_train_timeout") or "auto").strip()
    raw_nov = inputs.get("min_novelty")
    min_novelty = 3 if raw_nov is None else max(1, min(5, int(raw_nov)))
    return {
        "train_slots": train_slots,
        "gpu_slots": train_slots,
        "train_resources": train_resources,
        "latency_resources": latency_resources,
        "full_slots": full_slots,
        "lineages": lineages,
        "campaign_candidates": camp_c,
        "campaign_seconds": max(600.0, float(inputs.get("campaign_hours") or 24) * 3600.0),
        "rung1_auto": r1_auto,
        "rung1_seconds": duration_seconds(r1_raw, 1200.0),
        "user_fractions": user_fractions,
        "fractions": user_fractions or [0.1, 0.25, 0.5],
        "lr_scales": sorted(lr_scales),
        "stone_ratio": max(0.0, min(1.0, float(inputs.get("stepping_stone_ratio") or 0.15))),
        "max_repair": max(1, int(inputs.get("max_repair") or 3)),
        "max_profilers": max(1, int(inputs.get("max_profilers") or 1)),
        "min_novelty": min_novelty,
        "direction": str(inputs.get("primary_direction") or "min"),
        "metric": raw_metric or "val_loss",
        "metric_explicit": bool(raw_metric),
        "acc_gain": float(inputs.get("acc_gain") or 0.0),
        "acc_gain_mode": str(inputs.get("acc_gain_mode") or "abs"),
        "latency_reduction": max(0.0, min(0.95, float(inputs.get("latency_reduction") or 0.0))),
        "latency_target_ms": float(inputs.get("latency_target_ms") or 0.0),
        "use_latency_cmd": bool(list(inputs.get("latency_cmd") or [])),
        "full_timeout_auto": ft_raw.lower() in ("", "auto"),
        "full_timeout": "72h" if ft_raw.lower() in ("", "auto") else ft_raw,
    }


def _pick_r1_target(t_full_est: float, cfg: Mapping[str, Any]) -> float:
    if not cfg.get("rung1_auto", True):
        return max(1.0, float(cfg.get("rung1_seconds") or 1200.0))
    if t_full_est <= 120.0:
        return max(1.5, min(20.0, 0.15 * t_full_est))
    if t_full_est <= 7200.0:
        return max(15.0, min(360.0, 0.05 * t_full_est))
    return max(120.0, min(1200.0, 0.03 * t_full_est))


def _pick_fractions(t_full_est: float, steps_epoch_full: int, user_fracs: list[Any]) -> list[float]:
    if user_fracs:
        return sorted({float(f) for f in user_fracs if 0 < float(f) <= 1.0})
    min_batches_per_ep = min(8, steps_epoch_full)
    f_floor = min(0.5, max(0.05, min_batches_per_ep / max(steps_epoch_full, 1)))
    if t_full_est <= 60.0 or steps_epoch_full <= 16:
        cand_raw = [0.25, 0.5]
    elif t_full_est > 14400.0 and steps_epoch_full >= 100:
        cand_raw = [0.05, 0.15, 0.35]
    else:
        cand_raw = [0.1, 0.25, 0.5]
    fractions = sorted({round(max(f_floor, min(1.0, f)), 3) for f in cand_raw})
    if len(fractions) == 1 and fractions[0] < 0.8:
        fractions.append(round(min(1.0, fractions[0] * 2.0), 3))
    return fractions


def auto_fidelity_plan(report: Mapping[str, Any], cfg: Mapping[str, Any]) -> dict[str, Any]:
    """Autonomously design the multi-fidelity grid (fractions, epochs, timeouts) from measured baseline timing.

    Balances three engineering constraints without user intervention:
    1. Wall-clock efficiency: rung1 targets ~4-15% of estimated full training time (capped at 20m unless overridden).
    2. Optimization stability: every candidate run gets enough gradient steps for AdamW/BN/schedule warmup.
    3. Rank separation: rung2 reference budget is ~3x the candidate screening budget (ASHA eta=3).
    """
    sec_epoch = max(1e-3, float(report.get("sec_epoch_full") or 60.0))
    sec_val = max(0.0, float(report.get("sec_val") or 0.0))
    epochs_full = max(1, int(report.get("epochs_full") or 20))
    steps_epoch_full = max(1, int(report.get("steps_per_epoch_full") or 20))
    total_full_steps = epochs_full * steps_epoch_full
    t_full_est = max(0.1, epochs_full * sec_epoch + sec_val)

    t_r1_target = _pick_r1_target(t_full_est, cfg)
    user_fracs = list(cfg.get("user_fractions") or [])
    fractions = _pick_fractions(t_full_est, steps_epoch_full, user_fracs)

    # 3. Minimum gradient update floor so optimizer momentum / BN stats / LR schedule converge meaningfully
    min_steps = max(6, min(40, total_full_steps // 4))

    grid: list[dict[str, Any]] = []
    seen_pairs: set[tuple[float, int]] = set()
    for f in fractions:
        steps_ep_f = max(1.0, steps_epoch_full * f)
        e_by_time = round(max(0.5, (t_r1_target - sec_val)) / max(sec_epoch * f, 1e-6))
        e_by_steps = math.ceil(min_steps / steps_ep_f)
        e = max(1, min(epochs_full, max(e_by_time, e_by_steps)))
        if epochs_full >= 4 and e >= epochs_full and f >= 0.5:
            e = max(1, epochs_full // 2)
        pair = (f, int(e))
        if pair not in seen_pairs:
            seen_pairs.add(pair)
            cost_s = round(e * f * sec_epoch + sec_val, 2)
            grid.append({"fraction": f, "epochs": int(e), "cost_s": max(0.5, cost_s)})

    # 4. Reference / rung2 fidelity point (~3x screening cost, higher data fraction & epochs)
    f_ref = max(fractions)
    if not user_fracs and f_ref < 0.5 and t_full_est <= 7200.0:
        f_ref = 0.5
    max_screen_e = max(pt["epochs"] for pt in grid)
    e_ref = max(min(epochs_full, max_screen_e + 1), min(epochs_full, round(2.5 * grid[-1]["epochs"])))
    if (f_ref, int(e_ref)) in seen_pairs and f_ref < 1.0 and not user_fracs:
        f_ref = min(1.0, round(f_ref * 2.0, 3))
    cost_ref = round(e_ref * f_ref * sec_epoch + sec_val, 2)
    grid.append({"fraction": f_ref, "epochs": int(e_ref), "cost_s": max(1.0, cost_ref), "ref": True})

    # 5. Auto full-training timeout (4x estimated full wall time, floor 2h)
    if cfg.get("full_timeout_auto", True):
        ft_sec = int(max(7200.0, math.ceil(4.0 * t_full_est)))
        full_timeout = f"{ft_sec}s"
    else:
        full_timeout = str(cfg.get("full_timeout") or "72h")

    regime = "fast" if t_full_est <= 120.0 else ("medium" if t_full_est <= 7200.0 else "heavy")
    return {
        "regime": regime,
        "t_full_est_s": round(t_full_est, 2),
        "t_r1_target_s": round(t_r1_target, 2),
        "fractions": fractions,
        "min_steps": min_steps,
        "grid": grid,
        "full_timeout": full_timeout,
    }


def new_state(inputs: Mapping[str, Any]) -> dict[str, Any]:
    return {
        "phase": "survey",
        "seq": 0,
        "cfg": derive_config(inputs),
        "survey": {"attempts": 0, "task_id": None, "commit": None, "contract": {}, "report": {}},
        "full_train_cmd": list(inputs.get("full_train_cmd") or []),
        "baseline": {
            "latency_ms": None,
            "ops": [],
            "abl_latency": {},
            "export_dir": None,
            "lat_attempts": 0,
            "full": {},  # lr_scale(str) -> {seed(str): metric}
            "full_pending": 0,
            "r1": None,  # paired seed-0 metric at rung1
            "r2": {},  # proto_ver(str) -> {lr(str): {seed(str): metric}}
            "r2_best_lr": {},  # proto_ver(str) -> lr(str)
            "cf": {},  # counterfactual id -> metric at rung1 seed 0
        },
        "domain": {"attempts": 0, "task_id": None, "dir": None, "model": {}, "check": {}, "done": False, "version": 0},
        "hw": {"attempts": 0, "dir": None, "bottleneck": {}, "rules": [], "done": False},
        "calib": {"grid": [], "auto_plan": {}, "jobs": {}, "pending": 0, "protocol": {}, "done": False},
        "diagnosis": {"path": None, "json_path": None, "done": False, "text": ""},
        "plan": {"attempts": 0, "directions": []},
        "lineages": {},
        "lineage_order": [],
        "cands": {},
        "cand_order": [],
        "queues": {"base": [], "full": [], "r2": [], "mech": [], "r1": [], "lat": []},
        "full_backlog": [],
        "inflight": {},
        "notes": [],
        "notes_due": 6,
        "notes_inflight": False,
        "campaign": {"index": 1, "start_wall": 0.0, "start_eval": 0, "inflight": False, "merge_p": 0.3},
        "evaluated": 0,
        "history": [],
        "accepted": [],
        "merged_pairs": [],
        "drift": 0,
        "kappa_obs": [],
        "proto_ver": 1,
        "final": {"report_path": None, "emitted": False},
        "fail_log": [],
        "user_notes": [],
        "survey_note_seen": 0,
    }


def next_seq(state: dict[str, Any]) -> int:
    state["seq"] = int(state.get("seq", 0)) + 1
    return int(state["seq"])


def fmt_lr(x: float) -> str:
    return f"{float(x):g}"


def needed_gain(cfg: Mapping[str, Any], base_value: float | None) -> float:
    """Required improvement in metric units (always >= 0)."""
    g = float(cfg.get("acc_gain") or 0.0)
    if cfg.get("acc_gain_mode") == "rel" and base_value is not None and math.isfinite(base_value):
        return abs(g * base_value)
    return abs(g)


def latency_target(cfg: Mapping[str, Any], base_latency: float | None) -> float | None:
    if float(cfg.get("latency_target_ms") or 0.0) > 0:
        return float(cfg["latency_target_ms"])
    if base_latency is None:
        return None
    return float(base_latency) * (1.0 - float(cfg.get("latency_reduction") or 0.0))
