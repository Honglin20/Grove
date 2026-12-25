"""Deterministic group-hashed bucketing, leak checks, view evidence, fallback splits, and Kendall-tau pruning."""

from __future__ import annotations

import ast
import hashlib
import math
import random
from collections import defaultdict
from collections.abc import Mapping, Sequence
from typing import Any

from .scoring import kendall_tau

_FORBIDDEN_AXES_IMPORTS = frozenset({"random", "secrets", "uuid", "time"})
_FORBIDDEN_AXES_ATTRS = frozenset({"random", "randint", "shuffle", "choice"})
_FORBIDDEN_AXES_NAMES = frozenset({"RAW_TEST_DATA", "raw_test"})


def check_compute_axes_ast(source: str) -> tuple[bool, list[str]]:
    """Static AST check forbidding randomness and raw-test references in ``compute_axes.py``."""
    try:
        tree = ast.parse(source)
    except SyntaxError as exc:
        return False, [f"语法错误: {exc}"]
    errors: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                top = alias.name.split(".")[0]
                if top in _FORBIDDEN_AXES_IMPORTS:
                    errors.append(f"禁止导入 {top} (line {node.lineno})")
        elif isinstance(node, ast.ImportFrom):
            top = (node.module or "").split(".")[0]
            if top in _FORBIDDEN_AXES_IMPORTS:
                errors.append(f"禁止导入 {top} (line {node.lineno})")
        elif isinstance(node, ast.Attribute) and node.attr in _FORBIDDEN_AXES_ATTRS:
            errors.append(f"禁止调用随机属性 .{node.attr} (line {node.lineno})")
        elif isinstance(node, ast.Name) and node.id in _FORBIDDEN_AXES_NAMES:
            errors.append(f"禁止引用原始测试集符号 {node.id} (line {node.lineno})")
        elif isinstance(node, ast.Constant) and isinstance(node.value, str) and node.value in _FORBIDDEN_AXES_NAMES:
            errors.append(f"禁止引用原始测试集字符串 {node.value!r} (line {node.lineno})")
    return len(errors) == 0, errors


def stable_group_hash(group_id: Any, salt: str = "atlas-v1") -> int:
    digest = hashlib.sha256(f"{salt}:{group_id}".encode()).digest()
    return int.from_bytes(digest[:8], "big")


def bucket_groups(
    group_ids: Sequence[Any],
    *,
    ratios: tuple[float, float, float] = (0.70, 0.15, 0.15),
    salt: str = "atlas-v1",
) -> dict[str, list[int]]:
    """Deterministically assign every group to exactly one of ``train`` / ``val`` / ``test``.

    Samples sharing a ``group_id`` always stay in the same bucket, eliminating cross-view leakage.
    """
    train_r, val_r, _ = ratios
    by_group: dict[str, list[int]] = defaultdict(list)
    for idx, gid in enumerate(group_ids):
        by_group[str(gid)].append(idx)

    ordered_groups = sorted(by_group.keys(), key=lambda g: (stable_group_hash(g, salt), g))
    buckets: dict[str, list[int]] = {"train": [], "val": [], "test": []}
    n_groups = len(ordered_groups)
    if n_groups == 0:
        return buckets

    # Ensure non-empty train/val/test when >= 3 groups exist; never alias val into test
    if n_groups >= 3:
        n_train = max(1, min(n_groups - 2, round(n_groups * train_r)))
        n_val = max(1, min(n_groups - n_train - 1, round(n_groups * val_r)))
        for i, gid in enumerate(ordered_groups):
            if i < n_train:
                buckets["train"].extend(by_group[gid])
            elif i < n_train + n_val:
                buckets["val"].extend(by_group[gid])
            else:
                buckets["test"].extend(by_group[gid])
    else:
        for i, gid in enumerate(ordered_groups):
            target = "train" if i == 0 else "val"
            buckets[target].extend(by_group[gid])
        buckets["test"] = []

    for k in buckets:
        buckets[k].sort()
    return buckets


def check_no_leakage(
    buckets: Mapping[str, Sequence[int]],
    group_ids: Sequence[Any],
    *,
    pool_hashes: Sequence[str] | None = None,
    raw_test_hashes: Sequence[str] | None = None,
) -> tuple[bool, list[str]]:
    """Verify E2: zero group/index overlap across train/val/test and zero hash overlap with raw test set."""
    errors: list[str] = []
    idx_train = set(buckets.get("train", ()))
    idx_val = set(buckets.get("val", ()))
    idx_test = set(buckets.get("test", ()))
    if idx_train & idx_val:
        errors.append("train 与 val 存在样本索引重叠")
    if idx_train & idx_test:
        errors.append("train 与 test 存在样本索引重叠")
    if idx_val & idx_test:
        errors.append("val 与 test 存在样本索引重叠")

    group_train = {str(group_ids[i]) for i in idx_train}
    group_val = {str(group_ids[i]) for i in idx_val}
    group_test = {str(group_ids[i]) for i in idx_test}

    unique_groups = len({str(g) for g in group_ids})
    if unique_groups < 3:
        errors.append(f"唯一 group_id 数 {unique_groups} < 3，无法隔离 train/val/test")
    if group_train & group_val:
        errors.append(f"train 与 val 共享 group_id: {len(group_train & group_val)} 个")
    if group_train & group_test:
        errors.append(f"train 与 test 共享 group_id: {len(group_train & group_test)} 个")
    if group_val & group_test:
        errors.append(f"val 与 test 共享 group_id: {len(group_val & group_test)} 个")

    if pool_hashes is not None and raw_test_hashes is not None:
        overlap = set(pool_hashes) & set(raw_test_hashes)
        if overlap:
            errors.append(f"训练池与原始测试集存在 {len(overlap)} 个相同样本哈希")
    return len(errors) == 0, errors


def jaccard_similarity(a: Sequence[int], b: Sequence[int]) -> float:
    sa, sb = set(a), set(b)
    if not sa and not sb:
        return 1.0
    union = sa | sb
    return len(sa & sb) / len(union) if union else 0.0


def _quantile(sorted_vals: Sequence[float], q: float) -> float:
    if not sorted_vals:
        return 0.0
    if len(sorted_vals) == 1:
        return sorted_vals[0]
    pos = max(0.0, min(1.0, q)) * (len(sorted_vals) - 1)
    lo = math.floor(pos)
    hi = min(len(sorted_vals) - 1, lo + 1)
    frac = pos - lo
    return sorted_vals[lo] * (1.0 - frac) + sorted_vals[hi] * frac


def axis_stats(values: Sequence[float]) -> dict[str, float]:
    clean = sorted(
        float(v)
        for v in values
        if isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(float(v))
    )
    if not clean:
        return {"min": 0.0, "p10": 0.0, "q1": 0.0, "median": 0.0, "q3": 0.0, "p90": 0.0, "max": 0.0}
    return {
        "min": round(clean[0], 6),
        "p10": round(_quantile(clean, 0.10), 6),
        "q1": round(_quantile(clean, 0.25), 6),
        "median": round(_quantile(clean, 0.50), 6),
        "q3": round(_quantile(clean, 0.75), 6),
        "p90": round(_quantile(clean, 0.90), 6),
        "max": round(clean[-1], 6),
    }


def _roc_auc(labels: Sequence[int], scores: Sequence[float]) -> float:
    pos = [(s, i) for i, (y, s) in enumerate(zip(labels, scores, strict=True)) if y == 1]
    neg = [(s, i) for i, (y, s) in enumerate(zip(labels, scores, strict=True)) if y == 0]
    if not pos or not neg:
        return 0.5
    wins = 0.0
    for ps, _ in pos:
        for ns, _ in neg:
            if ps > ns:
                wins += 1.0
            elif abs(ps - ns) <= 1e-12:
                wins += 0.5
    return wins / (len(pos) * len(neg))


def compute_view_auc(
    view_indices: Sequence[int],
    universe_indices: Sequence[int],
    axis_values: Mapping[str, Sequence[float]],
) -> float:
    """Compute simple domain-agnostic two-sample centroid AUC (E5/E8) using stdlib only."""
    view_set = set(view_indices)
    u = list(universe_indices)
    if not view_set or len(u) <= len(view_set) or not axis_values:
        return 0.5
    feat_names = sorted(axis_values.keys())
    pos_idx = [i for i in u if i in view_set]
    neg_idx = [i for i in u if i not in view_set]
    if not pos_idx or not neg_idx:
        return 0.5

    # Standardize features across universe
    means: list[float] = []
    stds: list[float] = []
    weights: list[float] = []
    for name in feat_names:
        vals = axis_values[name]
        u_vals = [float(vals[i]) for i in u]
        mu = sum(u_vals) / len(u_vals)
        var = sum((x - mu) ** 2 for x in u_vals) / max(1, len(u_vals))
        sd = math.sqrt(var) if var > 1e-12 else 1.0
        p_mu = sum((float(vals[i]) - mu) / sd for i in pos_idx) / len(pos_idx)
        n_mu = sum((float(vals[i]) - mu) / sd for i in neg_idx) / len(neg_idx)
        means.append(mu)
        stds.append(sd)
        weights.append(p_mu - n_mu)

    if all(abs(w) <= 1e-12 for w in weights):
        return 0.5
    labels = [1 if i in view_set else 0 for i in u]
    scores = [
        sum(
            w * (float(axis_values[name][i]) - mu) / sd
            for w, name, mu, sd in zip(weights, feat_names, means, stds, strict=True)
        )
        for i in u
    ]
    raw_auc = _roc_auc(labels, scores)
    return round(max(raw_auc, 1.0 - raw_auc), 4)


def _split_axis_candidates(
    axis_name: str,
    axis_def: Mapping[str, Any],
    values: Sequence[Any],
    n_bins: int = 3,
) -> list[dict[str, Any]]:
    kind = str(axis_def.get("kind") or "continuous")
    out: list[dict[str, Any]] = []
    if kind == "categorical":
        by_cat: dict[str, list[int]] = defaultdict(list)
        for idx, v in enumerate(values):
            by_cat[str(v)].append(idx)
        for cat, idxs in sorted(by_cat.items()):
            out.append({"axis": axis_name, "label": f"{cat}", "indices": idxs, "range": f"={cat}"})
        return out

    nums = sorted(float(v) for v in values)
    edges = [_quantile(nums, k / n_bins) for k in range(n_bins + 1)]
    for b in range(n_bins):
        lo, hi = edges[b], edges[b + 1]
        if b == n_bins - 1:
            idxs = [i for i, v in enumerate(values) if float(v) >= lo and float(v) <= hi]
        else:
            idxs = [i for i, v in enumerate(values) if float(v) >= lo and float(v) < hi]
        if idxs:
            out.append(
                {
                    "axis": axis_name,
                    "label": f"q{b + 1}",
                    "indices": idxs,
                    "range": f"[{lo:.3g}, {hi:.3g}]",
                }
            )
    return out


def _align_indices(indices: Sequence[int], target: int, rng: random.Random) -> list[int]:
    if len(indices) <= target:
        return sorted(indices)
    pool = list(indices)
    rng.shuffle(pool)
    return sorted(pool[:target])


def _make_view_entry(
    vid: str,
    axis: str,
    label: str,
    raw_idxs: Sequence[int],
    buckets: Mapping[str, Sequence[int]],
    group_ids: Sequence[Any],
    *,
    rng: random.Random,
    train_target: int | None = None,
    val_target: int | None = None,
) -> dict[str, Any]:
    s = set(raw_idxs)
    tr = [i for i in buckets["train"] if i in s]
    va = [i for i in buckets["val"] if i in s]
    te = [i for i in buckets["test"] if i in s]
    if train_target and len(tr) > train_target:
        tr = _align_indices(tr, train_target, rng)
    if val_target and len(va) > val_target:
        va = _align_indices(va, val_target, rng)
    return {
        "id": vid,
        "axis": axis,
        "label": label,
        "train": tr,
        "val": va,
        "test": te,
        "n_train": len(tr),
        "n_val": len(va),
        "n_test": len(te),
        "n_groups_train": len({str(group_ids[i]) for i in tr}),
    }


def _relative_gain(ref_val: float, triv_val: float, direction: str) -> float:
    denom = max(abs(triv_val), 1e-9)
    raw = (triv_val - ref_val) / denom if direction == "min" else (ref_val - triv_val) / denom
    return round(raw, 4)


def _build_r0_entry(
    buckets: Mapping[str, Sequence[int]],
    group_ids: Sequence[Any],
    num_axes: Mapping[str, Sequence[float]],
    min_tr: int,
    r0_auc_max: float,
    rng: random.Random,
) -> tuple[dict[str, Any], float, bool]:
    pool_size = len(buckets["train"])
    r0_groups = sorted({str(group_ids[i]) for i in buckets["train"]})
    r0_pick = (
        r0_groups
        if pool_size <= 2 * min_tr
        else sorted(rng.sample(r0_groups, max(1, len(r0_groups) // 2)))
    )
    r0_gset = set(r0_pick)
    r0_raw = [
        i
        for i in (*buckets["train"], *buckets["val"], *buckets["test"])
        if str(group_ids[i]) in r0_gset or pool_size <= 2 * min_tr
    ]
    r0_entry = _make_view_entry("R0", "iid", "iid参照", r0_raw, buckets, group_ids, rng=rng)
    r0_auc = compute_view_auc(r0_entry["train"], buckets["train"], num_axes) if num_axes else 0.5
    return r0_entry, r0_auc, r0_auc <= r0_auc_max


def _evaluate_candidate_seg(
    vid: str,
    aname: str,
    seg: Mapping[str, Any],
    buckets: Mapping[str, Sequence[int]],
    group_ids: Sequence[Any],
    num_axes: Mapping[str, Sequence[float]],
    *,
    ref_gain_fn: Any,
    min_tr: int,
    min_vt: int,
    min_gain: float,
    rng: random.Random,
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    entry = _make_view_entry(vid, aname, seg["label"], seg["indices"], buckets, group_ids, rng=rng)
    entry["range"] = seg["range"]
    gain = float(ref_gain_fn(vid, entry)) if callable(ref_gain_fn) else 0.25
    entry["ref_gain"] = round(gain, 4)
    entry["saturation"] = round(max(0.0, 1.0 - max(0.0, gain)), 4)
    entry["auc"] = compute_view_auc(entry["train"], buckets["train"], num_axes) if num_axes else 0.5
    entry["axis_stats"] = {k: axis_stats([vals[i] for i in entry["train"]]) for k, vals in num_axes.items()}
    reasons: list[tuple[str, Any, Any]] = []
    if entry["n_train"] < min_tr:
        reasons.append(("E1_train_size", entry["n_train"], min_tr))
    if entry["n_val"] < min_vt:
        reasons.append(("E1_val_size", entry["n_val"], min_vt))
    if entry["n_test"] < min_vt:
        reasons.append(("E1_test_size", entry["n_test"], min_vt))
    if gain < min_gain:
        reasons.append(("E3_learnability", gain, min_gain))
    rej: list[dict[str, Any]] = []
    if reasons:
        entry["status"] = "rejected"
        rej.extend(
            {"id": vid, "axis": aname, "rule": rule, "actual": actual, "threshold": line}
            for rule, actual, line in reasons
        )
    else:
        entry["status"] = "qualified"
    return entry, rej


def _order_and_preselect(
    r0_entry: dict[str, Any],
    qualified: list[dict[str, Any]],
    rejected: list[dict[str, Any]],
    *,
    auc_trusted: bool,
    probe_candidates: int,
    max_per_axis: int,
    jacc_max: float,
) -> list[dict[str, Any]]:
    if auc_trusted:
        qualified.sort(key=lambda c: (-float(c["auc"]), c["id"]))
    else:
        by_ax: dict[str, list[dict[str, Any]]] = defaultdict(list)
        for c in qualified:
            by_ax[c["axis"]].append(c)
        rr: list[dict[str, Any]] = []
        ax_keys = sorted(by_ax.keys())
        while any(by_ax.values()):
            rr.extend(by_ax[ak].pop(0) for ak in ax_keys if by_ax[ak])
        qualified = rr

    preselected: list[dict[str, Any]] = [r0_entry]
    per_axis: dict[str, int] = defaultdict(int)
    for cand in qualified:
        if len(preselected) - 1 >= max(1, probe_candidates) or per_axis[cand["axis"]] >= max_per_axis:
            cand["status"] = "unselected"
            continue
        if any(jaccard_similarity(cand["train"], sel["train"]) > jacc_max for sel in preselected[1:]):
            cand["status"] = "rejected"
            rejected.append(
                {
                    "id": cand["id"],
                    "axis": cand["axis"],
                    "rule": "E4_jaccard",
                    "actual": ">limit",
                    "threshold": jacc_max,
                }
            )
            continue
        cand["status"] = "preselected"
        preselected.append(cand)
        per_axis[cand["axis"]] += 1
    return preselected


def build_candidate_views(
    axes_defs: Sequence[Mapping[str, Any]],
    axes_values: Mapping[str, Sequence[Any]],
    buckets: Mapping[str, Sequence[int]],
    group_ids: Sequence[Any],
    *,
    ref_gain_fn: Any = None,
    thresholds: Mapping[str, float] | None = None,
    view_min_train: int = 0,
    views_cap: int = 0,
    probe_candidates: int = 12,
    seed: int = 42,
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Construct R0 + candidate views, run E1–E8 evidence checks, and preselect up to ``probe_candidates``."""
    th = dict(thresholds or {})
    min_tr = view_min_train if view_min_train > 0 else max(10, int(0.03 * len(buckets["train"])))
    vt_frac = max(2.0, float(th.get("min_val_test_frac", 0.2)) * min_tr)
    min_vt = max(2, int(min(float(th.get("min_val_test_abs", 200.0)), vt_frac)))
    rng = random.Random(seed)

    num_axes: dict[str, list[float]] = {
        str(a["name"]): [float(v) for v in axes_values[str(a["name"])]]
        for a in axes_defs
        if str(a["name"]) in axes_values and str(a.get("kind") or "continuous") == "continuous"
    }
    r0_entry, r0_auc, auc_trusted = _build_r0_entry(
        buckets, group_ids, num_axes, min_tr, float(th.get("r0_self_check_auc_max", 0.56)), rng
    )

    candidates: list[dict[str, Any]] = []
    rejected: list[dict[str, Any]] = []
    seq = 0
    for adef in axes_defs:
        aname = str(adef["name"])
        if aname not in axes_values:
            continue
        for seg in _split_axis_candidates(aname, adef, axes_values[aname]):
            seq += 1
            entry, rej = _evaluate_candidate_seg(
                f"V{seq:02d}",
                aname,
                seg,
                buckets,
                group_ids,
                num_axes,
                ref_gain_fn=ref_gain_fn,
                min_tr=min_tr,
                min_vt=min_vt,
                min_gain=float(th.get("learnability_min_gain", 0.10)),
                rng=rng,
            )
            candidates.append(entry)
            rejected.extend(rej)

    qualified = [c for c in candidates if c["status"] == "qualified"]
    preselected = _order_and_preselect(
        r0_entry,
        qualified,
        rejected,
        auc_trusted=auc_trusted,
        probe_candidates=probe_candidates,
        max_per_axis=max(1, int(th.get("max_views_per_axis", 2))),
        jacc_max=float(th.get("jaccard_max", 0.6)),
    )

    common_n = min((v["n_train"] for v in preselected), default=0)
    if common_n > 0:
        for v in preselected:
            if v["n_train"] > common_n:
                v["train"] = _align_indices(v["train"], common_n, rng)
                v["n_train"] = len(v["train"])

    overlap_matrix = [
        [round(jaccard_similarity(u["train"], v["train"]), 4) for v in preselected] for u in preselected
    ]
    v_max = min(12, views_cap if views_cap > 0 else max(2, len(preselected)))
    manifest = {
        "views": {v["id"]: v for v in preselected},
        "order": [v["id"] for v in preselected],
        "v_max": v_max,
        "common_n_train": common_n,
        "mode": "multi_view" if len(preselected) >= 3 else "limited",
    }
    evidence = {
        "r0_auc": r0_auc,
        "auc_trusted": auc_trusted,
        "candidates": [
            {k: v for k, v in c.items() if k not in ("train", "val", "test")} for c in [r0_entry, *candidates]
        ],
        "rejected": rejected,
        "preselected_ids": [v["id"] for v in preselected],
        "overlap_matrix": overlap_matrix,
        "qualified_non_r0": len(qualified),
        "r0_axis_stats": {k: axis_stats([vals[i] for i in r0_entry["train"]]) for k, vals in num_axes.items()},
    }
    return manifest, evidence


def build_fallback_views(
    residual_errors: Sequence[float],
    buckets: Mapping[str, Sequence[int]],
    group_ids: Sequence[Any],
    *,
    view_min_train: int = 0,
    seed: int = 42,
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Fallback split using quantile buckets of reference-model per-sample residual error."""
    axis_def = [
        {"name": "residual_error", "source": "difficulty", "kind": "continuous", "evidence": "兜底误差分位数切分"}
    ]
    manifest, evidence = build_candidate_views(
        axis_def,
        {"residual_error": residual_errors},
        buckets,
        group_ids,
        view_min_train=max(4, view_min_train) if view_min_train > 0 else max(4, int(0.05 * len(buckets["train"]))),
        seed=seed,
    )
    manifest["mode"] = "fallback_residual" if len(manifest["order"]) >= 2 else "single_view"
    return manifest, evidence


def build_single_view(
    buckets: Mapping[str, Sequence[int]],
    group_ids: Sequence[Any],
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Single-view mode containing only R0."""
    r0 = {
        "id": "R0",
        "axis": "iid",
        "label": "iid参照（单视图）",
        "train": list(buckets["train"]),
        "val": list(buckets["val"]),
        "test": list(buckets["test"]),
        "n_train": len(buckets["train"]),
        "n_val": len(buckets["val"]),
        "n_test": len(buckets["test"]),
        "n_groups_train": len({str(group_ids[i]) for i in buckets["train"]}),
        "status": "preselected",
        "auc": 0.5,
        "ref_gain": 0.25,
        "saturation": 0.75,
    }
    manifest = {
        "views": {"R0": r0},
        "order": ["R0"],
        "v_max": 1,
        "common_n_train": r0["n_train"],
        "mode": "single_view",
    }
    evidence = {
        "r0_auc": 0.5,
        "auc_trusted": True,
        "candidates": [{k: v for k, v in r0.items() if k not in ("train", "val", "test")}],
        "rejected": [],
        "preselected_ids": ["R0"],
        "overlap_matrix": [[1.0]],
        "qualified_non_r0": 0,
    }
    return manifest, evidence


def prune_redundant_views(
    preselected_ids: Sequence[str],
    probe_view_scores: Mapping[str, Mapping[str, Sequence[float]]],
    *,
    tau_offset: float = 0.05,
    v_max: int = 12,
    min_probes: int = 4,
) -> tuple[list[str], list[dict[str, Any]], list[list[float]], dict[str, float], str | None]:
    """Prune views whose probe ranking matches an already-kept view within ``tau_seed - offset``."""
    vids = list(preselected_ids)
    probes = sorted(probe_view_scores.keys())
    if len(vids) <= 1:
        return vids, [], [[1.0]] * len(vids), dict.fromkeys(vids, 1.0), None

    # Compute seed-0 vs seed-1 ranking consistency per view
    tau_seed: dict[str, float] = {}
    mean_scores: dict[str, dict[str, float]] = {v: {} for v in vids}
    for v in vids:
        s0, s1 = [], []
        for p in probes:
            vals = list(probe_view_scores[p].get(v) or ())
            if vals:
                mean_scores[v][p] = sum(float(x) for x in vals) / len(vals)
                s0.append(float(vals[0]))
                s1.append(float(vals[1] if len(vals) > 1 else vals[0]))
        tau_seed[v] = round(kendall_tau(s0, s1), 4) if len(s0) >= 2 else 1.0

    # Pairwise cross-view tau matrix
    tau_matrix: list[list[float]] = []
    for u in vids:
        row: list[float] = []
        for v in vids:
            if u == v:
                row.append(tau_seed[u])
            else:
                common = [p for p in probes if p in mean_scores[u] and p in mean_scores[v]]
                row.append(
                    round(kendall_tau([mean_scores[u][p] for p in common], [mean_scores[v][p] for p in common]), 4)
                    if len(common) >= 2
                    else 0.0
                )
        tau_matrix.append(row)

    if len(probes) < min_probes:
        kept = vids[:v_max]
        return kept, [], tau_matrix, tau_seed, f"存活探针 {len(probes)} < {min_probes}，跳过冗余剪枝"

    vid_idx = {v: i for i, v in enumerate(vids)}
    kept = [vids[0]]
    pruning_rows: list[dict[str, Any]] = []
    for v in vids[1:]:
        drop_by: str | None = None
        drop_tau = 0.0
        drop_thresh = 0.0
        for u in kept:
            tc = tau_matrix[vid_idx[u]][vid_idx[v]]
            thresh = min(tau_seed[u], tau_seed[v]) - float(tau_offset)
            if tc >= thresh:
                drop_by = u
                drop_tau = tc
                drop_thresh = thresh
                break
        if drop_by is not None:
            pruning_rows.append(
                {
                    "view": v,
                    "compare_to": drop_by,
                    "tau_cross": drop_tau,
                    "tau_thresh": round(drop_thresh, 4),
                    "action": "pruned",
                    "reason": f"与 {drop_by} 排名高度一致 (τ={drop_tau:.2f} ≥ {drop_thresh:.2f})",
                }
            )
        else:
            kept.append(v)
            pruning_rows.append(
                {
                    "view": v,
                    "compare_to": kept[0],
                    "tau_cross": tau_matrix[vid_idx[kept[0]]][vid_idx[v]],
                    "tau_thresh": round(min(tau_seed[kept[0]], tau_seed[v]) - float(tau_offset), 4),
                    "action": "kept",
                    "reason": "带来新的结构排名变化",
                }
            )
    return kept[:v_max], pruning_rows, tau_matrix, tau_seed, None
