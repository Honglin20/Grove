"""Compute academic 3-split (Train/Valid/Test) summary ledger, Pareto front, and operator attributions for XAI."""

from __future__ import annotations

import argparse
import json
import math
import os
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

OPERATOR_AXES: tuple[str, ...] = (
    "spectral_basis",
    "subspace_svd",
    "cov_shrinkage",
    "bayesian_mixture",
    "iterative_loop",
    "robust_stat",
    "analytic_nonlinear",
)
SPLIT_NAMES: tuple[str, ...] = ("train", "valid", "test")
_LINEAR_FLOOR: float = 1e-15


def _is_num(val: Any) -> bool:
    return not isinstance(val, bool) and isinstance(val, (int, float)) and math.isfinite(float(val))


def _orient(val: float, direction: str) -> float:
    return -float(val) if direction == "min" else float(val)


def _detect_metric_scale(metric_name: str, scale_cfg: str, sample_val: float | None = None) -> str:
    if scale_cfg in ("linear_nmse", "db", "generic"):
        return scale_cfg
    lower = (metric_name or "").strip().lower()
    if lower.endswith("_db") or "db" in lower.split("_"):
        return "db"
    if sample_val is not None and _is_num(sample_val) and float(sample_val) < 0.0:
        return "db"
    if any(tok in lower for tok in ("nmse", "mse", "err", "ber", "bler", "loss")) and (
        sample_val is None or (_is_num(sample_val) and float(sample_val) >= 0.0)
    ):
        return "linear_nmse"
    return "generic"


def _to_db(val: Any, scale: str) -> float | None:
    if not _is_num(val):
        return None
    fv = float(val)
    if scale == "db":
        return round(fv, 4)
    if scale == "linear_nmse":
        return round(fv if fv < 0.0 else 10.0 * math.log10(max(fv, _LINEAR_FLOOR)), 4)
    return None


def _gain_db(cand_val: Any, ref_val: Any, *, direction: str, scale: str) -> float | None:
    if not (_is_num(cand_val) and _is_num(ref_val)):
        return None
    cv, rv = float(cand_val), float(ref_val)
    if scale == "db":
        return round((rv - cv) if direction == "min" else (cv - rv), 4)
    if scale == "linear_nmse":
        if cv >= 0.0 and rv >= 0.0:
            ratio = max(rv, _LINEAR_FLOOR) / max(cv, _LINEAR_FLOOR)
            raw_db = 10.0 * math.log10(ratio)
            return round(raw_db if direction == "min" else -raw_db, 4)
        return round((rv - cv) if direction == "min" else (cv - rv), 4)
    if cv > 0.0 and rv > 0.0:
        ratio = (rv / cv) if direction == "min" else (cv / rv)
        return round(10.0 * math.log10(max(ratio, _LINEAR_FLOOR)), 4)
    return round(_orient(cv, direction) - _orient(rv, direction), 4)


def _is_better(cand_val: Any, ref_val: Any, *, direction: str, eps: float = 1e-12) -> bool:
    if not _is_num(cand_val):
        return False
    if not _is_num(ref_val):
        return True
    return _orient(float(cand_val), direction) > _orient(float(ref_val), direction) + eps


def _complexity_index(n_white_params: int, ast_nodes: int) -> float:
    p_term = float(max(0, int(n_white_params)))
    ast_term = math.log2(float(max(1, int(ast_nodes))) + 1.0)
    return round(p_term + 0.75 * ast_term, 4)


def _mdl_score(
    raw_val: float,
    *,
    base_val: float | None,
    direction: str,
    scale: str,
    n_white_params: int = 0,
    ast_nodes: int = 40,
) -> float:
    if base_val is not None and _is_num(base_val):
        g_db = _gain_db(raw_val, base_val, direction=direction, scale=scale)
        primary = float(g_db) if g_db is not None else _orient(raw_val, direction)
    else:
        db_v = _to_db(raw_val, scale)
        primary = (-db_v if direction == "min" else db_v) if db_v is not None else _orient(raw_val, direction)
    return round(primary - 0.006 * _complexity_index(n_white_params, ast_nodes), 6)


def _emit_output(payload: Mapping[str, Any], out_arg: str) -> None:
    text = json.dumps(dict(payload), ensure_ascii=False, indent=2)
    targets: list[Path] = []
    seen: set[str] = set()
    for raw_target in (out_arg, os.environ.get("OUTPUT_JSON", ""), os.environ.get("GROVE_OUTPUT_JSON", "")):
        cleaned = (raw_target or "").strip()
        if not cleaned:
            continue
        resolved = str(Path(cleaned).resolve())
        if resolved not in seen:
            seen.add(resolved)
            targets.append(Path(cleaned))
    for path in targets:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")


def _resolved_metric_info(state: Mapping[str, Any]) -> tuple[str, str, str]:
    cfg = state.get("cfg") if isinstance(state.get("cfg"), Mapping) else {}
    contract = state.get("contract") if isinstance(state.get("contract"), Mapping) else {}
    m_name = str(contract.get("primary_metric") or cfg.get("primary_metric") or "nmse")
    m_dir = "max" if str(contract.get("primary_direction") or cfg.get("primary_direction") or "min") == "max" else "min"
    scale_cfg = str(contract.get("metric_scale") or cfg.get("metric_scale") or "auto")
    cands = state.get("candidates") if isinstance(state.get("candidates"), Mapping) else {}
    m0 = cands.get("M000") if isinstance(cands.get("M000"), Mapping) else {}
    sample = float(m0["raw_metric"]) if _is_num(m0.get("raw_metric")) else None
    if sample is None:
        for cid in state.get("cand_order") or ():
            cand = cands.get(cid) if isinstance(cands.get(cid), Mapping) else {}
            if _is_num(cand.get("raw_metric")):
                sample = float(cand["raw_metric"])
                break
    return m_name, m_dir, _detect_metric_scale(m_name, scale_cfg, sample)


def _cand_split_raw(cand: Mapping[str, Any], split: str) -> float | None:
    splits = cand.get("splits")
    if isinstance(splits, Mapping):
        sp = splits.get(split)
        if isinstance(sp, Mapping) and _is_num(sp.get("raw")):
            return float(sp["raw"])
    flat_key = f"{split}_metric"
    if _is_num(cand.get(flat_key)):
        return float(cand[flat_key])
    if split == "valid" and _is_num(cand.get("raw_metric")):
        return float(cand["raw_metric"])
    return None


def _build_split_ledger(
    cand: Mapping[str, Any],
    m0: Mapping[str, Any],
    *,
    m_dir: str,
    m_scale: str,
    is_m000: bool = False,
) -> dict[str, dict[str, float | None]]:
    out: dict[str, dict[str, float | None]] = {}
    for sp in SPLIT_NAMES:
        raw_v = _cand_split_raw(cand, sp)
        db_v = _to_db(raw_v, m_scale) if raw_v is not None else None
        m0_sp = _cand_split_raw(m0, sp)
        if m0_sp is None and sp == "valid" and _is_num(m0.get("raw_metric")):
            m0_sp = float(m0["raw_metric"])
        if is_m000 and raw_v is not None:
            gain_v: float | None = 0.0
        elif raw_v is not None and m0_sp is not None:
            gain_v = _gain_db(raw_v, m0_sp, direction=m_dir, scale=m_scale)
        else:
            gain_v = None
        out[sp] = {"raw": raw_v, "db": db_v, "gain_db_vs_m000": gain_v}
    return out


def _gen_gap_metrics(
    splits: Mapping[str, Mapping[str, float | None]],
    *,
    m_dir: str,
    m_scale: str,
) -> tuple[float | None, float | None]:
    v_raw = splits["valid"]["raw"]
    t_raw = splits["test"]["raw"]
    v_db = splits["valid"]["db"]
    t_db = splits["test"]["db"]
    gen_gap_db = round(float(t_db) - float(v_db), 4) if (_is_num(v_db) and _is_num(t_db)) else None
    drop_db = _gain_db(v_raw, t_raw, direction=m_dir, scale=m_scale) if (_is_num(v_raw) and _is_num(t_raw)) else None
    return gen_gap_db, drop_db


def _trace_lineage(cid: str, cands: Mapping[str, Any]) -> list[str]:
    chain: list[str] = []
    cur = cid
    seen: set[str] = set()
    while cur and cur not in seen and len(chain) < 24:
        seen.add(cur)
        chain.append(cur)
        node = cands.get(cur)
        if not isinstance(node, Mapping):
            break
        parent = str(node.get("parent") or "").strip()
        if not parent:
            break
        cur = parent
    return list(reversed(chain))


def _summarize_candidate(
    cand: Mapping[str, Any],
    m0: Mapping[str, Any],
    wb_base: Mapping[str, Any],
    cands: Mapping[str, Any],
    *,
    m_dir: str,
    m_scale: str,
) -> dict[str, Any]:
    cid = str(cand.get("id") or "")
    splits = _build_split_ledger(cand, m0, m_dir=m_dir, m_scale=m_scale)
    valid_raw = splits["valid"]["raw"] if splits["valid"]["raw"] is not None else float(cand["raw_metric"])
    valid_db = _to_db(valid_raw, m_scale)
    test_raw = splits["test"]["raw"]
    test_db = splits["test"]["db"]
    m0_valid = _cand_split_raw(m0, "valid")
    m0_test = _cand_split_raw(m0, "test")
    wb_raw = float(wb_base["raw_metric"]) if _is_num(wb_base.get("raw_metric")) else None

    delta_valid_db = splits["valid"]["gain_db_vs_m000"]
    delta_test_db = splits["test"]["gain_db_vs_m000"]
    gen_gap_db, valid_to_test_drop_db = _gen_gap_metrics(splits, m_dir=m_dir, m_scale=m_scale)

    n_params = int(cand.get("n_white_params") or 0)
    ast_nodes = int(cand.get("ast_nodes") or 40)
    comp_idx = _complexity_index(n_params, ast_nodes)
    mdl = _mdl_score(
        valid_raw,
        base_val=m0_valid,
        direction=m_dir,
        scale=m_scale,
        n_white_params=n_params,
        ast_nodes=ast_nodes,
    )

    return {
        "id": cid,
        "direction_id": cand.get("direction_id"),
        "mode": cand.get("mode"),
        "parent": cand.get("parent"),
        "inspired_by": list(cand.get("inspired_by") or ()),
        "lineage": _trace_lineage(cid, cands),
        "change_tag": cand.get("change_tag"),
        "paradigm_family": cand.get("paradigm_family"),
        "equation_summary": cand.get("equation_summary"),
        "physical_constants": list(cand.get("physical_constants") or ()),
        "n_white_params": n_params,
        "ast_nodes": ast_nodes,
        "complexity_index": comp_idx,
        "mdl_score": mdl,
        "ast_novelty": cand.get("ast_novelty"),
        "raw_metric": valid_raw,
        "nmse_db": valid_db,
        "train_metric": splits["train"]["raw"],
        "valid_metric": valid_raw,
        "test_metric": test_raw,
        "train_db": splits["train"]["db"],
        "valid_db": valid_db,
        "test_db": test_db,
        "splits": splits,
        "gain_db_vs_m000": delta_valid_db,
        "delta_valid_vs_m000_db": delta_valid_db,
        "delta_test_vs_m000_db": delta_test_db,
        "gain_db_vs_wb_baseline": (
            _gain_db(valid_raw, wb_raw, direction=m_dir, scale=m_scale) if wb_raw is not None else None
        ),
        "valid_to_test_gen_gap_db": gen_gap_db,
        "valid_to_test_drop_db": valid_to_test_drop_db,
        "surpassed_m000_on_valid": bool(m0_valid is not None and _is_better(valid_raw, m0_valid, direction=m_dir)),
        "surpassed_m000_on_test": bool(
            test_raw is not None and m0_test is not None and _is_better(test_raw, m0_test, direction=m_dir)
        ),
        "operator_profile": dict(cand.get("operator_profile") or {}),
        "aux_metrics": dict(cand.get("aux_metrics") or {}),
        "eval_seconds": cand.get("eval_seconds"),
    }


def _evaluated_whitebox_cands(state: Mapping[str, Any]) -> list[Mapping[str, Any]]:
    cands = state.get("candidates") if isinstance(state.get("candidates"), Mapping) else {}
    done = [
        cands[cid]
        for cid in (state.get("cand_order") or ())
        if cid != "M000"
        and isinstance(cands.get(cid), Mapping)
        and cands[cid].get("stage") == "done"
        and cands[cid].get("is_pure_whitebox", True)
        and _is_num(cands[cid].get("raw_metric"))
    ]
    done.sort(key=lambda c: int(c.get("eval_seq") or c.get("seq") or 0))
    return done


def _pick_best_by_split(
    summaries: Sequence[dict[str, Any]],
    *,
    split: str,
    m0_split_raw: float | None,
    m_dir: str,
    m_scale: str,
) -> dict[str, Any] | None:
    pool = [s for s in summaries if _is_num(s["splits"][split]["raw"])]
    if not pool:
        pool = list(summaries) if split == "valid" else []
    if not pool:
        return None
    return max(
        pool,
        key=lambda s: (
            _orient(float(s["splits"][split]["raw"] if _is_num(s["splits"][split]["raw"]) else s["raw_metric"]), m_dir),
            _mdl_score(
                float(s["splits"][split]["raw"] if _is_num(s["splits"][split]["raw"]) else s["raw_metric"]),
                base_val=m0_split_raw,
                direction=m_dir,
                scale=m_scale,
                n_white_params=int(s["n_white_params"]),
                ast_nodes=int(s["ast_nodes"]),
            ),
        ),
    )


def _compute_pareto_front(summaries: Sequence[dict[str, Any]], m_dir: str) -> list[dict[str, Any]]:
    front: list[dict[str, Any]] = []
    for a in summaries:
        ax = _orient(float(a["raw_metric"]), m_dir)
        ay = -float(a["complexity_index"])
        dominated = False
        for b in summaries:
            if b["id"] == a["id"]:
                continue
            bx = _orient(float(b["raw_metric"]), m_dir)
            by = -float(b["complexity_index"])
            if bx >= ax - 1e-12 and by >= ay - 1e-12 and (bx > ax + 1e-12 or by > ay + 1e-12):
                dominated = True
                break
        if not dominated:
            front.append(
                {
                    "id": a["id"],
                    "direction_id": a["direction_id"],
                    "mode": a["mode"],
                    "change_tag": a["change_tag"],
                    "paradigm_family": a["paradigm_family"],
                    "equation_summary": a["equation_summary"],
                    "n_white_params": a["n_white_params"],
                    "ast_nodes": a["ast_nodes"],
                    "complexity_index": a["complexity_index"],
                    "train_metric": a["train_metric"],
                    "valid_metric": a["valid_metric"],
                    "test_metric": a["test_metric"],
                    "train_db": a["train_db"],
                    "valid_db": a["valid_db"],
                    "test_db": a["test_db"],
                    "delta_valid_vs_m000_db": a["delta_valid_vs_m000_db"],
                    "delta_test_vs_m000_db": a["delta_test_vs_m000_db"],
                    "valid_to_test_gen_gap_db": a["valid_to_test_gen_gap_db"],
                }
            )
    front.sort(key=lambda item: (-_orient(float(item["valid_metric"]), m_dir), float(item["complexity_index"])))
    return front


def _pearson_corr(xs: Sequence[float], ys: Sequence[float]) -> float | None:
    n = len(xs)
    if n < 2 or len(ys) != n:
        return None
    mx = sum(xs) / n
    my = sum(ys) / n
    num = sum((x - mx) * (y - my) for x, y in zip(xs, ys, strict=True))
    dx = sum((x - mx) ** 2 for x in xs)
    dy = sum((y - my) ** 2 for y in ys)
    if dx <= 1e-12 or dy <= 1e-12:
        return None
    return round(max(-1.0, min(1.0, num / math.sqrt(dx * dy))), 4)


def _compute_operator_correlations(
    summaries: Sequence[dict[str, Any]],
    *,
    m_dir: str,
    m_scale: str,
) -> list[dict[str, Any]]:
    if not summaries:
        return []
    raws = [float(s["raw_metric"]) for s in summaries]
    sorted_raws = sorted(raws)
    median_raw = sorted_raws[len(sorted_raws) // 2]

    valid_gains: list[float] = []
    for s in summaries:
        g = s["delta_valid_vs_m000_db"]
        if _is_num(g):
            valid_gains.append(float(g))
        else:
            fb = _gain_db(s["raw_metric"], median_raw, direction=m_dir, scale=m_scale)
            valid_gains.append(float(fb) if fb is not None else _orient(float(s["raw_metric"]), m_dir))

    test_pairs = [
        (idx, float(s["delta_test_vs_m000_db"]))
        for idx, s in enumerate(summaries)
        if _is_num(s["delta_test_vs_m000_db"])
    ]

    rows: list[dict[str, Any]] = []
    for axis in OPERATOR_AXES:
        weights = [
            float(s["operator_profile"].get(axis, 0.0)) if _is_num(s["operator_profile"].get(axis)) else 0.0
            for s in summaries
        ]
        active_indices = [i for i, w in enumerate(weights) if w > 0.15]
        r_valid = _pearson_corr(weights, valid_gains)
        r_test = (
            _pearson_corr([weights[i] for i, _ in test_pairs], [tg for _, tg in test_pairs])
            if len(test_pairs) >= 2
            else None
        )
        mean_gain_active = (
            round(sum(valid_gains[i] for i in active_indices) / len(active_indices), 4) if active_indices else None
        )
        top_active = (
            max((summaries[i] for i in active_indices), key=lambda s: _orient(float(s["raw_metric"]), m_dir))
            if active_indices
            else None
        )
        rows.append(
            {
                "operator_axis": axis,
                "active_count": len(active_indices),
                "mean_weight": round(sum(weights) / len(weights), 4),
                "pearson_r_valid_gain_db": r_valid,
                "pearson_r_test_gain_db": r_test,
                "mean_valid_gain_db_when_active": mean_gain_active,
                "top_cand_id": top_active["id"] if top_active else None,
            }
        )

    rows.sort(
        key=lambda r: (
            r["pearson_r_valid_gain_db"] if r["pearson_r_valid_gain_db"] is not None else -2.0,
            r["mean_valid_gain_db_when_active"] if r["mean_valid_gain_db_when_active"] is not None else -1e9,
            r["active_count"],
        ),
        reverse=True,
    )
    return rows


def _summarize_directions(
    state: Mapping[str, Any],
    summaries_by_id: Mapping[str, dict[str, Any]],
    m_dir: str,
) -> list[dict[str, Any]]:
    dirs = state.get("directions") if isinstance(state.get("directions"), Mapping) else {}
    cands = state.get("candidates") if isinstance(state.get("candidates"), Mapping) else {}
    out: list[dict[str, Any]] = []
    for did in state.get("direction_order") or ():
        d_obj = dirs.get(did)
        if not isinstance(d_obj, Mapping):
            continue
        dir_cids = [
            cid
            for cid in (state.get("cand_order") or ())
            if cid in cands and isinstance(cands[cid], Mapping) and cands[cid].get("direction_id") == did
        ]
        dir_eval = [summaries_by_id[cid] for cid in dir_cids if cid in summaries_by_id]
        best_s = max(dir_eval, key=lambda s: _orient(float(s["raw_metric"]), m_dir)) if dir_eval else None
        out.append(
            {
                "id": did,
                "title": d_obj.get("title"),
                "short": d_obj.get("short"),
                "family": d_obj.get("family"),
                "epistemology": d_obj.get("epistemology", ""),
                "hypothesis": d_obj.get("hypothesis"),
                "status": d_obj.get("status"),
                "retire_reason": d_obj.get("retire_reason", ""),
                "proposed_n": len(dir_cids),
                "evaluated_n": len(dir_eval),
                "stagnant_streak": int(d_obj.get("stagnant_streak") or 0),
                "leap_count": int(d_obj.get("leap_count") or 0),
                "best_cand_id": best_s["id"] if best_s else None,
                "best_valid_raw": best_s["valid_metric"] if best_s else None,
                "best_valid_db": best_s["valid_db"] if best_s else None,
                "gain_db_vs_m000": best_s["delta_valid_vs_m000_db"] if best_s else None,
                "best_test_raw": best_s["test_metric"] if best_s else None,
                "best_test_db": best_s["test_db"] if best_s else None,
                "delta_test_vs_m000_db": best_s["delta_test_vs_m000_db"] if best_s else None,
                "valid_to_test_gen_gap_db": best_s["valid_to_test_gen_gap_db"] if best_s else None,
                "beats_m000_on_valid": bool(best_s and best_s["surpassed_m000_on_valid"]),
                "beats_m000_on_test": bool(best_s and best_s["surpassed_m000_on_test"]),
                "best_equation_summary": best_s["equation_summary"] if best_s else "",
            }
        )
    return out


def _collect_retired_local_optima(
    state: Mapping[str, Any],
    directions_summary: Sequence[Mapping[str, Any]],
) -> list[dict[str, Any]]:
    retired: list[dict[str, Any]] = [
        {
            "source": "retired_direction",
            "direction_id": d["id"],
            "cand_id": d["best_cand_id"],
            "family": d["family"],
            "ceiling_metric": d["best_valid_raw"],
            "ceiling_db": d["best_valid_db"],
            "test_db": d["best_test_db"],
            "reason": d["retire_reason"] or "Asymptotic local-optimum ceiling reached",
        }
        for d in directions_summary
        if d.get("status") == "retired"
    ]
    seen_keys = {(str(r["direction_id"]), str(r["cand_id"])) for r in retired}
    for tb in state.get("taboo_approaches") or ():
        if not isinstance(tb, Mapping):
            continue
        key = (str(tb.get("direction_id") or ""), str(tb.get("cand_id") or ""))
        if key in seen_keys:
            continue
        seen_keys.add(key)
        retired.append(
            {
                "source": "taboo_basin",
                "direction_id": tb.get("direction_id"),
                "cand_id": tb.get("cand_id"),
                "family": tb.get("family"),
                "ceiling_metric": tb.get("ceiling_metric"),
                "ceiling_db": tb.get("ceiling_db"),
                "reason": tb.get("reason", ""),
            }
        )
    return retired


def _build_three_split_comparison_rows(
    m0_summary: Mapping[str, Any],
    wb_base: Mapping[str, Any],
    valid_champ: Mapping[str, Any] | None,
    test_best: Mapping[str, Any] | None,
) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    if m0_summary.get("ready"):
        m0_sp = m0_summary["splits"]
        rows.append(
            {
                "role": "M000 (Reference Neural Baseline)",
                "id": "M000",
                "is_authoritative_delivery": False,
                "train_raw": m0_sp["train"]["raw"],
                "train_db": m0_sp["train"]["db"],
                "valid_raw": m0_sp["valid"]["raw"],
                "valid_db": m0_sp["valid"]["db"],
                "test_raw": m0_sp["test"]["raw"],
                "test_db": m0_sp["test"]["db"],
                "delta_valid_vs_m000_db": 0.0,
                "delta_test_vs_m000_db": 0.0,
                "valid_to_test_gen_gap_db": m0_summary.get("valid_to_test_gen_gap_db"),
            }
        )
    if wb_base.get("ready"):
        rows.append(
            {
                "role": f"Classical White-Box Baseline ({wb_base.get('name')})",
                "id": str(wb_base.get("name") or "WB0"),
                "is_authoritative_delivery": False,
                "train_raw": None,
                "train_db": None,
                "valid_raw": wb_base.get("raw_metric"),
                "valid_db": wb_base.get("nmse_db"),
                "test_raw": None,
                "test_db": None,
                "delta_valid_vs_m000_db": wb_base.get("gain_db_vs_m000"),
                "delta_test_vs_m000_db": None,
                "valid_to_test_gen_gap_db": None,
            }
        )
    if valid_champ is not None:
        rows.append(
            {
                "role": "Valid-Selected Pure White-Box Champion (Authoritative Final Benchmark Verdict on Test)",
                "id": valid_champ["id"],
                "is_authoritative_delivery": True,
                "train_raw": valid_champ["train_metric"],
                "train_db": valid_champ["train_db"],
                "valid_raw": valid_champ["valid_metric"],
                "valid_db": valid_champ["valid_db"],
                "test_raw": valid_champ["test_metric"],
                "test_db": valid_champ["test_db"],
                "delta_valid_vs_m000_db": valid_champ["delta_valid_vs_m000_db"],
                "delta_test_vs_m000_db": valid_champ["delta_test_vs_m000_db"],
                "valid_to_test_gen_gap_db": valid_champ["valid_to_test_gen_gap_db"],
            }
        )
    if test_best is not None and (valid_champ is None or test_best["id"] != valid_champ["id"]):
        rows.append(
            {
                "role": "Best-on-Test Pure White-Box (Ex-Post Oracle Audit Only)",
                "id": test_best["id"],
                "is_authoritative_delivery": False,
                "train_raw": test_best["train_metric"],
                "train_db": test_best["train_db"],
                "valid_raw": test_best["valid_metric"],
                "valid_db": test_best["valid_db"],
                "test_raw": test_best["test_metric"],
                "test_db": test_best["test_db"],
                "delta_valid_vs_m000_db": test_best["delta_valid_vs_m000_db"],
                "delta_test_vs_m000_db": test_best["delta_test_vs_m000_db"],
                "valid_to_test_gen_gap_db": test_best["valid_to_test_gen_gap_db"],
            }
        )
    return rows


def build_milestone_digest(state: Mapping[str, Any]) -> dict[str, Any]:
    """Compute academic 3-split summary ledger from XAI state snapshot."""
    m_name, m_dir, m_scale = _resolved_metric_info(state)
    cands = state.get("candidates") if isinstance(state.get("candidates"), Mapping) else {}
    m0 = cands.get("M000") if isinstance(cands.get("M000"), Mapping) else {}
    wb_raw_cfg = state.get("wb_baseline") if isinstance(state.get("wb_baseline"), Mapping) else {}

    m0_ready = _is_num(m0.get("raw_metric"))
    m0_splits = _build_split_ledger(m0, m0, m_dir=m_dir, m_scale=m_scale, is_m000=True)
    m0_gen_gap, m0_drop_db = _gen_gap_metrics(m0_splits, m_dir=m_dir, m_scale=m_scale)
    m0_summary = {
        "ready": m0_ready,
        "id": "M000",
        "raw_metric": float(m0["raw_metric"]) if m0_ready else None,
        "nmse_db": _to_db(m0.get("raw_metric"), m_scale) if m0_ready else None,
        "n_neural_params": m0.get("n_neural_params"),
        "splits": m0_splits,
        "valid_to_test_gen_gap_db": m0_gen_gap,
        "valid_to_test_drop_db": m0_drop_db,
    }

    wb_ready = _is_num(wb_raw_cfg.get("raw_metric"))
    wb_summary = {
        "ready": wb_ready,
        "name": str(wb_raw_cfg.get("name") or "Classical WB"),
        "raw_metric": float(wb_raw_cfg["raw_metric"]) if wb_ready else None,
        "nmse_db": _to_db(wb_raw_cfg.get("raw_metric"), m_scale) if wb_ready else None,
        "gain_db_vs_m000": (
            _gain_db(wb_raw_cfg.get("raw_metric"), m0.get("raw_metric"), direction=m_dir, scale=m_scale)
            if (wb_ready and m0_ready)
            else None
        ),
    }

    done_cands = _evaluated_whitebox_cands(state)
    summaries = [
        _summarize_candidate(c, m0, wb_raw_cfg, cands, m_dir=m_dir, m_scale=m_scale)
        for c in done_cands
    ]
    summaries_by_id = {s["id"]: s for s in summaries}

    valid_champ = _pick_best_by_split(
        summaries, split="valid", m0_split_raw=m0_splits["valid"]["raw"], m_dir=m_dir, m_scale=m_scale
    )
    test_best = _pick_best_by_split(
        summaries, split="test", m0_split_raw=m0_splits["test"]["raw"], m_dir=m_dir, m_scale=m_scale
    )

    test_regret_db: float | None = None
    if (
        valid_champ is not None
        and test_best is not None
        and _is_num(valid_champ["test_metric"])
        and _is_num(test_best["test_metric"])
    ):
        test_regret_db = _gain_db(
            test_best["test_metric"], valid_champ["test_metric"], direction=m_dir, scale=m_scale
        )

    ranked_top = sorted(
        summaries,
        key=lambda s: (_orient(float(s["raw_metric"]), m_dir), float(s["mdl_score"])),
        reverse=True,
    )[:10]

    pareto = _compute_pareto_front(summaries, m_dir)
    dir_summary = _summarize_directions(state, summaries_by_id, m_dir)
    retired_optima = _collect_retired_local_optima(state, dir_summary)
    op_corrs = _compute_operator_correlations(summaries, m_dir=m_dir, m_scale=m_scale)

    all_non_m0 = [
        cands[cid]
        for cid in (state.get("cand_order") or ())
        if cid != "M000" and isinstance(cands.get(cid), Mapping)
    ]
    mode_counts: dict[str, dict[str, int]] = {}
    for c in all_non_m0:
        md = str(c.get("mode") or "genesis")
        slot = mode_counts.setdefault(md, {"proposed": 0, "evaluated": 0})
        slot["proposed"] += 1
        if c.get("stage") == "done" and _is_num(c.get("raw_metric")):
            slot["evaluated"] += 1

    map_elites_raw = state.get("map_elites") if isinstance(state.get("map_elites"), Mapping) else {}
    map_elites_cells = [
        {
            "cell": str(cell),
            "cand_id": str(cid),
            "valid_db": summaries_by_id[str(cid)]["valid_db"] if str(cid) in summaries_by_id else None,
            "test_db": summaries_by_id[str(cid)]["test_db"] if str(cid) in summaries_by_id else None,
            "delta_test_vs_m000_db": (
                summaries_by_id[str(cid)]["delta_test_vs_m000_db"] if str(cid) in summaries_by_id else None
            ),
            "n_white_params": summaries_by_id[str(cid)]["n_white_params"] if str(cid) in summaries_by_id else None,
        }
        for cell, cid in sorted(map_elites_raw.items())
    ]

    return {
        "ok": True,
        "metric_info": {
            "primary_metric": m_name,
            "primary_direction": m_dir,
            "resolved_scale": m_scale,
            "search_selection_split": "valid",
            "authoritative_final_benchmark_split": "test",
        },
        "counts": {
            "total_proposed": len(all_non_m0),
            "evaluated_pure_whitebox": len(summaries),
            "rejected_gate": sum(1 for c in all_non_m0 if c.get("stage") == "rejected"),
            "failed_eval": sum(1 for c in all_non_m0 if c.get("stage") == "failed"),
            "surpassed_m000_on_valid_count": sum(1 for s in summaries if s["surpassed_m000_on_valid"]),
            "surpassed_m000_on_test_count": sum(1 for s in summaries if s["surpassed_m000_on_test"]),
            "mode_breakdown": mode_counts,
        },
        "baseline_m000": m0_summary,
        "classical_wb_baseline": wb_summary,
        "global_best_whitebox": valid_champ,
        "best_on_test_whitebox": test_best,
        "three_split_benchmark_verdict": {
            "authoritative_benchmark_split": "test",
            "selection_protocol": (
                "All evolutionary search, direction leaderboard updates, and champion selection strictly used 'valid' "
                "(with 'train' for in-turn diagnosis/calibration). 'test' was kept sealed during search and serves as "
                "the authoritative final experimental benchmark."
            ),
            "valid_selected_champion_id": valid_champ["id"] if valid_champ else None,
            "best_on_test_id": test_best["id"] if test_best else None,
            "valid_champion_matches_best_on_test": bool(
                valid_champ and test_best and valid_champ["id"] == test_best["id"]
            ),
            "champion_delta_valid_vs_m000_db": valid_champ["delta_valid_vs_m000_db"] if valid_champ else None,
            "champion_delta_test_vs_m000_db": valid_champ["delta_test_vs_m000_db"] if valid_champ else None,
            "champion_valid_to_test_gen_gap_db": valid_champ["valid_to_test_gen_gap_db"] if valid_champ else None,
            "champion_surpassed_m000_on_authoritative_test": bool(
                valid_champ and valid_champ["surpassed_m000_on_test"]
            ),
            "test_selection_regret_db": test_regret_db,
            "comparison_table": _build_three_split_comparison_rows(m0_summary, wb_summary, valid_champ, test_best),
        },
        "pareto_front": pareto,
        "top_candidates": ranked_top,
        "directions_summary": dir_summary,
        "retired_local_optima": retired_optima,
        "operator_correlations": op_corrs,
        "map_elites_cells": map_elites_cells,
    }


def main() -> int:
    ap = argparse.ArgumentParser(description="Compute academic 3-split XAI milestone digest ledger.")
    ap.add_argument("--state-json", "--state", dest="state_json", required=True, help="Path to state_snapshot.json")
    ap.add_argument("--out", default="", help="Path to write digest output JSON")
    args = ap.parse_args()

    spath = Path(args.state_json)
    if not spath.is_file():
        _emit_output({"ok": False, "error": f"Missing state snapshot JSON at '{spath}'."}, args.out)
        return 0

    try:
        loaded = json.loads(spath.read_text(encoding="utf-8"))
    except ValueError as exc:
        _emit_output({"ok": False, "error": f"Malformed state snapshot JSON: {exc}"}, args.out)
        return 0

    if not isinstance(loaded, Mapping):
        _emit_output({"ok": False, "error": "State snapshot root must be a JSON object."}, args.out)
        return 0

    digest = build_milestone_digest(loaded)
    _emit_output(digest, args.out)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
