"""JSON-pure state schema, 3-split (train/valid/test) ledgers, and anti-anchoring epistemology for XAI."""

from __future__ import annotations

import re
from collections.abc import Mapping
from typing import Any

from . import scoring

MODE_LABELS: dict[str, str] = {
    "baseline": "参考神经网络基线",
    "genesis": "开宗立派(Genesis)",
    "paradigm_leap": "跳框重构(Paradigm Leap)",
    "synthesis": "跨方向融合(Synthesis)",
    "deepen": "机理深化(Deepen)",
}

SPLIT_NAMES: tuple[str, ...] = ("train", "valid", "test")

_FLUFF_PREFIX_RE = re.compile(r"^(?:复现|基于|继承|修改|微调|优化|改进)\s*[CM0-9]+\s*[:：·\-—]*\s*", re.IGNORECASE)


def clean_tag(raw: Any, fallback: str = "白盒算子探索", max_len: int = 24) -> str:
    """Strip lineage-boilerplate prefixes and bound tag length cleanly."""
    txt = str(raw or "").strip().replace("\n", " ")
    txt = _FLUFF_PREFIX_RE.sub("", txt).strip()
    if not txt:
        txt = fallback
    return txt[:max_len]


def normalize_cfg(inputs: Mapping[str, Any]) -> dict[str, Any]:
    """Normalize method inputs into primitive JSON-safe config dict."""
    ref_pol = str(inputs.get("references_policy") or "always").strip()
    if ref_pol not in ("gated", "always", "off"):
        ref_pol = "always"
    return {
        "goal": str(inputs.get("goal") or "").strip(),
        "eval_cmd": [str(x) for x in (inputs.get("eval_cmd") or ()) if str(x).strip()],
        "eval_dir": str(inputs.get("eval_dir") or "").strip(),
        "primary_metric": str(inputs.get("primary_metric") or "nmse").strip() or "nmse",
        "primary_direction": "max" if str(inputs.get("primary_direction") or "min") == "max" else "min",
        "metric_scale": str(inputs.get("metric_scale") or "auto").strip() or "auto",
        "latency_metric": str(inputs.get("latency_metric") or "latency_ms").strip() or "latency_ms",
        "references_policy": ref_pol,
        "target_metric": float(inputs.get("target_metric") or 0.0),
        "require_beat_baseline": bool(inputs.get("require_beat_baseline", False)),
        "num_directions": max(2, int(inputs.get("num_directions") or 4)),
        "max_candidates": max(0, int(inputs.get("max_candidates") if inputs.get("max_candidates") is not None else 48)),
        "max_concurrent_explorers": max(1, int(inputs.get("max_concurrent_explorers") or 6)),
        "eval_slots": max(0, int(inputs.get("eval_slots") or 0)),
        "eval_resources": {str(k): int(v) for k, v in (inputs.get("eval_resources") or {}).items() if int(v) > 0},
        "editable_paths": [str(p) for p in (inputs.get("editable_paths") or ()) if str(p).strip()],
        "fixed_paths": [str(p) for p in (inputs.get("fixed_paths") or ()) if str(p).strip()],
        "hidden_test_paths": [str(p) for p in (inputs.get("hidden_test_paths") or ()) if str(p).strip()],
        "max_whitebox_params": max(0, int(inputs.get("max_whitebox_params") or 0)),
        "stagnation_patience": max(2, int(inputs.get("stagnation_patience") or 3)),
        "max_deepen_streak": max(1, int(inputs.get("max_deepen_streak") or 100)),
        "min_significant_gain_db": max(0.01, float(inputs.get("min_significant_gain_db") or 0.15)),
        "trial_review_every": max(1, int(inputs.get("trial_review_every") or 6)),
        "critic_every": max(2, int(inputs.get("critic_every") or 5)),
        "eval_timeout": str(inputs.get("eval_timeout") or "30m").strip() or "30m",
        "max_repair": max(0, int(inputs.get("max_repair") if inputs.get("max_repair") is not None else 2)),
        "execution_notes": str(inputs.get("execution_notes") or "").strip(),
    }


CHECKLIST = ("pure_whitebox", "not_micro_tweak", "residual_targeted", "escaped_plateau", "train_only_calibrated")


def _constant_dof(entry: Any) -> int | None:
    """Validate one constant/operator entry and return its counted white-box degrees of freedom."""
    if not isinstance(entry, dict):
        return None
    name = entry.get("name")
    meaning = entry.get("meaning")
    if not (isinstance(name, str) and name.strip() and isinstance(meaning, str) and meaning.strip()):
        return None
    explicit_cnt = entry.get("count")
    if explicit_cnt is not None and (type(explicit_cnt) is not int or explicit_cnt < 0):
        return None
    if scoring.is_num(entry.get("value")):
        return explicit_cnt if explicit_cnt is not None else 1
    vals = entry.get("values")
    if isinstance(vals, list) and vals and all(scoring.is_num(v) for v in vals):
        return explicit_cnt if explicit_cnt is not None else len(vals)
    shape = entry.get("shape")
    if isinstance(shape, list) and shape and all(type(d) is int and d > 0 for d in shape):
        return explicit_cnt if explicit_cnt is not None else 1
    return None


def _stepping_stone_status(raw: Mapping[str, Any], checks: Mapping[str, bool]) -> tuple[bool, bool, str]:
    """Distinguish a pure submission from an explicitly declared non-final intermediate."""
    raw_step = raw.get("is_stepping_stone", False)
    if type(raw_step) is not bool:
        raise ValueError("is_stepping_stone must be boolean when provided")
    if not checks["train_only_calibrated"]:
        raise ValueError("ok=true contradicts a purity or data violation")
    rem = raw.get("remaining_blackbox")
    if checks["pure_whitebox"]:
        if raw_step or (isinstance(rem, str) and rem.strip()):
            raise ValueError("A pure submission cannot declare an opaque intermediate or remaining_blackbox")
        return True, False, ""
    if not raw_step or not isinstance(rem, str) or not rem.strip():
        raise ValueError(
            "ok=true contradicts a purity or data violation "
            "(intermediate stepping stones require is_stepping_stone=true and nonempty remaining_blackbox)"
        )
    return False, True, rem.strip()


def verification_result(raw: Any) -> dict[str, Any]:
    """Validate the verifier's wire format. Only the verifier judges mathematical meaning."""
    if not isinstance(raw, dict) or type(raw.get("ok")) is not bool:
        raise ValueError("verification.json requires boolean ok")
    if not isinstance(raw.get("reason"), str) or not raw["reason"].strip():
        raise ValueError("Give evidence in reason")
    if not raw["ok"]:
        return {"ok": False, "reason": raw["reason"]}
    checks = raw.get("checklist")
    if not isinstance(checks, dict) or any(type(checks.get(k)) is not bool for k in CHECKLIST):
        raise ValueError("Supply all five boolean checklist results")
    is_pure, is_step, rem_bb = _stepping_stone_status(raw, checks)
    if type(raw.get("allow_deepen")) is not bool:
        raise ValueError("Independently assess remaining potential in boolean allow_deepen")
    if type(raw.get("is_micro_tweak")) is not bool or raw["is_micro_tweak"] == checks["not_micro_tweak"]:
        raise ValueError("is_micro_tweak must be the inverse of not_micro_tweak")
    tags = labels(raw.get("mechanisms", []))
    constants = raw.get("physical_constants")
    if not isinstance(constants, list):
        raise ValueError("Supply physical_constants as named scalar or structured white-box operator entries")
    dofs = [_constant_dof(c) for c in constants]
    if any(d is None for d in dofs):
        raise ValueError("Supply physical_constants with name, meaning, and numeric value/values or positive shape")
    if not isinstance(raw.get("equation_summary"), str) or not raw["equation_summary"].strip():
        raise ValueError("Provide the verified equation_summary")
    return {
        "ok": True,
        "reason": raw["reason"],
        "is_pure_whitebox": is_pure,
        "is_stepping_stone": is_step,
        "remaining_blackbox": rem_bb,
        "checklist": {k: checks[k] for k in CHECKLIST},
        "checklist_passed": sum(checks[k] for k in CHECKLIST),
        "is_micro_tweak": raw["is_micro_tweak"],
        "allow_deepen": raw["allow_deepen"],
        "mechanisms": tags,
        "physical_constants": constants,
        "n_white_params": sum(d for d in dofs if d is not None),
        "equation_summary": raw["equation_summary"],
    }


def empty_splits() -> dict[str, dict[str, float | None]]:
    """Return initialized 3-split metric dictionary (`train`, `valid`, `test`)."""
    return {sp: {"raw": None, "db": None, "gain_db_vs_m000": None} for sp in SPLIT_NAMES}


def new_state(inputs: Mapping[str, Any]) -> dict[str, Any]:
    """Initialize fresh JSON-serializable state for an XAI run."""
    cfg = normalize_cfg(inputs)
    return {
        "phase": "boot",
        "cfg": cfg,
        "contract": {},
        "seq": {"cand": 0, "dir": 0, "eval": 0, "critic": 0, "scout_repairs": 0},
        "directions": {},
        "direction_order": [],
        "candidates": {},
        "cand_order": [],
        "wb_baseline": {},
        "taboo_approaches": [],
        "critic_runs": [],
        "pending_branch_reviews": [],
        "recommendations": [],
        "map_elites": {},
        "mechanisms": [],
        "mechanism_aliases": {},
        "notes": [],
        "last_critic_eval_seq": 0,
        "global_stagnant_evals": 0,
        "closing": False,
        "finish_requested": False,
    }


def resolved_metric_info(state: Mapping[str, Any]) -> tuple[str, str, str]:
    """Return ``(metric_name, direction, resolved_scale)`` using Stage-0 contract + baseline sample."""
    cfg = state["cfg"]
    contract = state.get("contract") or {}
    m_name = str(contract.get("primary_metric") or cfg["primary_metric"] or "nmse")
    m_dir = str(contract.get("primary_direction") or cfg["primary_direction"] or "min")
    scale_cfg = str(contract.get("metric_scale") or cfg["metric_scale"] or "auto")
    m0 = (state.get("candidates") or {}).get("M000") or {}
    sample = float(m0["raw_metric"]) if scoring.is_num(m0.get("raw_metric")) else None
    if sample is None:
        for cid in state.get("cand_order") or ():
            cand = (state.get("candidates") or {}).get(cid) or {}
            if scoring.is_num(cand.get("raw_metric")):
                sample = float(cand["raw_metric"])
                break
    return m_name, m_dir, scoring.detect_metric_scale(m_name, scale_cfg, sample)


def cand_split_raw(cand: Mapping[str, Any], split: str) -> float | None:
    """Read raw metric for ``split`` ('train', 'valid', 'test'), falling back cleanly for 'valid'."""
    splits = cand.get("splits")
    if isinstance(splits, Mapping):
        sp = splits.get(split)
        if isinstance(sp, Mapping) and scoring.is_num(sp.get("raw")):
            return float(sp["raw"])
    flat_key = f"{split}_metric"
    if scoring.is_num(cand.get(flat_key)):
        return float(cand[flat_key])
    if split == "valid" and scoring.is_num(cand.get("raw_metric")):
        return float(cand["raw_metric"])
    return None


def cand_split_db(cand: Mapping[str, Any], split: str, scale: str = "linear_nmse") -> float | None:
    """Read dB metric for ``split`` ('train', 'valid', 'test')."""
    splits = cand.get("splits")
    if isinstance(splits, Mapping):
        sp = splits.get(split)
        if isinstance(sp, Mapping) and scoring.is_num(sp.get("db")):
            return float(sp["db"])
    raw = cand_split_raw(cand, split)
    return scoring.to_db(raw, scale) if raw is not None else None


def baseline_cand(state: Mapping[str, Any]) -> dict[str, Any] | None:
    """Return neural network reference baseline ``M000`` if registered."""
    return (state.get("candidates") or {}).get("M000")


def evaluated_whitebox_cands(state: Mapping[str, Any]) -> list[dict[str, Any]]:
    """Return completed 100% pure white-box candidates sorted by ``eval_seq``."""
    cands = state.get("candidates") or {}
    done = [
        cands[cid]
        for cid in state.get("cand_order") or ()
        if cid != "M000"
        and cid in cands
        and cands[cid].get("stage") == "done"
        and cands[cid].get("is_pure_whitebox") is True
        and scoring.is_num(cands[cid].get("raw_metric"))
    ]
    done.sort(key=lambda c: int(c.get("eval_seq") or c.get("seq") or 0))
    return done


def evaluated_parentable_cands(state: Mapping[str, Any]) -> list[dict[str, Any]]:
    """Return evaluated pure white-box or progressive stepping-stone candidates eligible as code parents."""
    cands = state.get("candidates") or {}
    done = [
        cands[cid]
        for cid in state.get("cand_order") or ()
        if cid != "M000"
        and cid in cands
        and cands[cid].get("stage") == "done"
        and (cands[cid].get("is_pure_whitebox") is True or cands[cid].get("is_stepping_stone") is True)
        and scoring.is_num(cands[cid].get("raw_metric"))
    ]
    done.sort(key=lambda c: int(c.get("eval_seq") or c.get("seq") or 0))
    return done


def best_whitebox_cand(state: Mapping[str, Any], *, by_split: str = "valid") -> dict[str, Any] | None:
    """Return best pure white-box candidate ranked on ``by_split`` ('valid' during search, 'test' for audit)."""
    done = evaluated_whitebox_cands(state)
    if not done:
        return None
    _, m_dir, m_scale = resolved_metric_info(state)
    m0 = baseline_cand(state) or {}
    base_v = cand_split_raw(m0, by_split) or (float(m0["raw_metric"]) if scoring.is_num(m0.get("raw_metric")) else None)

    eligible = [c for c in done if cand_split_raw(c, by_split) is not None]
    if not eligible:
        eligible = done

    def rank_key(c: Mapping[str, Any]) -> tuple[float, float]:
        val = cand_split_raw(c, by_split)
        rv = float(val if val is not None else c["raw_metric"])
        return (
            scoring.orient(rv, m_dir),
            scoring.mdl_score(
                rv,
                base_val=base_v,
                direction=m_dir,
                scale=m_scale,
                n_white_params=int(c.get("n_white_params") or 0),
            ),
        )

    return max(eligible, key=rank_key)


def authoritative_champion_cand(state: Mapping[str, Any]) -> dict[str, Any] | None:
    """Return champion pure white-box candidate ranked on Test when available (else Valid)."""
    done = evaluated_whitebox_cands(state)
    if any(cand_split_raw(c, "test") is not None for c in done):
        return best_whitebox_cand(state, by_split="test")
    return best_whitebox_cand(state, by_split="valid")


def target_met(state: Mapping[str, Any]) -> bool | None:
    """Use the same verified Test winner for automatic stopping and final reporting."""
    cfg = state["cfg"]
    target = float(cfg["target_metric"])
    if target == 0:
        return None
    score = cand_split_raw(authoritative_champion_cand(state) or {}, "test")
    if score is None:
        return False
    _, direction, _ = resolved_metric_info(state)
    if cfg["require_beat_baseline"]:
        baseline = cand_split_raw(baseline_cand(state) or {}, "test")
        if baseline is None or not scoring.is_better(score, baseline, direction=direction):
            return False
    return score <= target if direction == "min" else score >= target


def register_direction(
    state: dict[str, Any],
    *,
    title: str,
    family: str,
    hypothesis: str,
    short: str = "",
    epistemology: str = "",
    inspired_refs: list[str] | None = None,
) -> dict[str, Any]:
    """Record a planning label and reading suggestions. Neither constrains the actual solution."""
    state["seq"]["dir"] = int(state["seq"]["dir"]) + 1
    idx = int(state["seq"]["dir"])
    did = f"D{idx:02d}"
    clean_title = clean_tag(title, fallback=f"白盒方向 {did}", max_len=36)
    short_lbl = clean_tag(short or clean_title, fallback=did, max_len=12)
    clean_refs = [str(r).strip() for r in (inspired_refs or ()) if str(r).strip()]
    epist = epistemology if epistemology in ("first_principles", "open_literature") else "open_literature"
    entry: dict[str, Any] = {
        "id": did,
        "index": idx,
        "title": clean_title,
        "short": short_lbl,
        "family": str(family or "data_driven_whitebox").strip()[:32],
        "epistemology": epist,
        "hypothesis": str(hypothesis or "").strip(),
        "inspired_refs": clean_refs,
        "status": "active",
        "retire_reason": "",
        "created_at_eval": int(state["seq"]["eval"]),
        "stagnant_streak": 0,
        "leap_count": 0,
        "force_leap_ids": [],
        "best_cand_id": None,
        "best_metric": None,
        "best_db": None,
        "best_gain_db": None,
        "best_test_metric": None,
        "best_test_db": None,
        "best_test_gain_db": None,
    }
    state["directions"][did] = entry
    state["direction_order"].append(did)
    return entry


def labels(raw: Any) -> list[str]:
    """A missing label is unknown. A zero is never a mechanism."""
    if not isinstance(raw, list) or not all(isinstance(t, str) and t.strip() for t in raw):
        raise ValueError("mechanisms must be a list of nonempty names")
    return list(dict.fromkeys(t.strip() for t in raw))


def canonical_tags(state: Mapping[str, Any], tags: list[str]) -> list[str]:
    aliases = state.get("mechanism_aliases", {})
    return list(dict.fromkeys(aliases.get(t, t) for t in tags))


def register_tags(state: dict[str, Any], tags: list[str], aliases: Any = None) -> None:
    """Keep raw annotations for audit. Only the critic can merge names, never directions."""
    merged = dict(state.get("mechanism_aliases", {}))
    if aliases is not None:
        if not isinstance(aliases, dict):
            raise ValueError("mechanism_aliases must map names to names")
        for key, value in aliases.items():
            pair = labels([key, value])
            if len(pair) == 2:
                merged[pair[0]] = pair[1]
        for key in merged:
            seen = {key}
            target = merged[key]
            while target in merged:
                if target in seen:
                    raise ValueError("Cyclic mechanism_aliases")
                seen.add(target)
                target = merged[target]
            merged[key] = target
    state["mechanism_aliases"] = merged
    state["mechanisms"] = canonical_tags(state, [*state.get("mechanisms", []), *tags, *merged.values()])
    if aliases:
        state["map_elites"] = {}
        for cand in evaluated_whitebox_cands(state):
            update_map_elites(state, cand)


def update_map_elites(state: dict[str, Any], cand: Mapping[str, Any]) -> str:
    """Insert candidate into 2D (Parsimony Tier x Dominant Operator Signature) MAP-Elites grid (ranked on valid!)."""
    n_p = int(cand.get("n_white_params") or 0)
    p_bin = "p0_closed" if n_p == 0 else ("p1_compact" if n_p <= 8 else ("p2_medium" if n_p <= 24 else "p3_rich"))
    tags = canonical_tags(state, cand.get("mechanisms", []))
    op_sig = "+".join(sorted(tags)) or str(cand.get("paradigm_family") or "general")
    cell_key = f"{p_bin}::{op_sig}"

    _, m_dir, _ = resolved_metric_info(state)
    grid = state.setdefault("map_elites", {})
    incumbent_id = grid.get(cell_key)
    incumbent = (state.get("candidates") or {}).get(incumbent_id) if incumbent_id else None
    c_val = cand_split_raw(cand, "valid")
    i_val = cand_split_raw(incumbent, "valid") if incumbent else None
    if incumbent is None or scoring.is_better(c_val, i_val, direction=m_dir):
        grid[cell_key] = str(cand["id"])
    return cell_key
