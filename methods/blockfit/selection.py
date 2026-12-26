"""BlockFit selection: parent choice, cross-lineage references, direction validation, dynamic fallbacks, and merges.

Zero canned domain priors: emergency fallbacks (used only if the planner agent fails repeatedly) synthesize directions
directly from the codebase-excavated ``domain_model`` derivations and ``bottleneck_map`` rather than pre-packaged
OFDM/MIMO recipes.
"""

from __future__ import annotations

import math
import random
from collections.abc import Mapping, Sequence
from typing import Any

from .scoring import is_num

BAD_OUTCOMES = {"failed", "violation", "rejected", "duplicate", "train_failed", "latency_failed", "abandoned"}

CHANGE_CATEGORIES = (
    "representation",  # intra-block basis/subspace projection or multi-axis layout derived from signal structure
    "token_mixer",  # domain-specific position/sequence/spatial coupling operator replacing generic global mixing
    "channel_mixer",  # feature-group transformation aligned to signal semantics & chip vector lanes
    "normalization",  # scaling/centering matched to preprocessing signal statistics without slow reductions
    "complex",  # algebraic coupling, symmetry, or equivariance across paired/grouped signal components
    "conditioning",  # operating-regime-adaptive modulation computed from block-input signal statistics
    "residual",  # signal-vs-impairment skip/shrinkage topology or eval-time structural fusion
    "merge",  # orthogonal combination of two proven business-grounded mechanisms
)

_NEUTRAL_AXES: tuple[tuple[str, str, str, bool], ...] = (
    (
        "Domain subspace re-representation",
        "representation",
        "Project block tokens into the compact basis/subspace implied by the codebase's data pipeline and verified "
        "signal probes, perform structured mixing in that subspace to eliminate slow full-sequence operators, and "
        "project back to the contract shape.",
        False,
    ),
    (
        "Physics-matched position coupling",
        "token_mixer",
        "Replace generic all-to-all mixing with a custom interaction operator whose coupling topology directly "
        "mirrors the signal correlation/causality discovered in the codebase while removing memory-bound ops.",
        False,
    ),
    (
        "Operating-regime adaptive modulation",
        "conditioning",
        "Estimate the sample's operating/impairment regime directly from block-input statistics uncovered in the "
        "data pipeline and dynamically gate/scale internal pathways across regimes.",
        False,
    ),
    (
        "Algebraic feature-group co-design",
        "complex",
        "Exploit paired/grouped channel symmetries and conservation structure traced through `stem` to couple feature "
        "subspaces with chip-aligned static operators.",
        False,
    ),
    (
        "Chip-aligned block restructuring",
        "residual",
        "Restructure the entire intra-block operator graph around the business problem's signal-vs-impairment "
        "decomposition and the target chip's native fused primitives, eliminating layout transposes and slow norms.",
        True,
    ),
)


def validate_directions(
    raw: Any, n_needed: int, confirmed_ids: Sequence[str] = (), existing: Sequence[Mapping[str, Any]] = ()
) -> tuple[list[dict[str, Any]], list[str]]:
    """Lightweight normalization of planner/campaign directions (no rigid enum nitpicking)."""
    del confirmed_ids
    problems: list[str] = []
    items = raw.get("directions") if isinstance(raw, Mapping) else raw
    if not isinstance(items, list) or not items:
        return [], ["directions.json must contain a non-empty list `directions`"]
    seen_titles = {str(d.get("title") or "").strip().lower() for d in existing if d.get("title")}
    out: list[dict[str, Any]] = []
    for i, d in enumerate(items):
        if not isinstance(d, Mapping):
            continue
        title = str(d.get("title") or d.get("name") or "").strip()
        hyp = str(d.get("hypothesis") or d.get("description") or title).strip()
        if not title and not hyp:
            continue
        title = (title or hyp[:60])[:80]
        if title.lower() in seen_titles and len(items) > n_needed:
            continue
        seen_titles.add(title.lower())
        cat = str(d.get("category") or "representation").strip() or "representation"
        dids = [str(x) for x in (d.get("derivation_ids") or ()) if str(x).strip()]
        out.append(
            {
                "id": str(d.get("id") or f"D{i + 1}"),
                "title": title,
                "category": cat,
                "derivation_ids": dids,
                "business_grounding": str(d.get("business_grounding") or "").strip()[:500],
                "hypothesis": hyp[:1500],
                "targets": dict(d.get("targets") or {}) if isinstance(d.get("targets"), Mapping) else {},
                "predicted_effect": dict(d.get("predicted_effect") or {})
                if isinstance(d.get("predicted_effect"), Mapping)
                else {},
                "radical": bool(d.get("radical", False)),
            }
        )
    if not out:
        problems.append("no usable direction entries found in directions.json")
    return out[:n_needed] if len(out) >= n_needed else out, problems


def _synthesize_from_domain(
    domain_model: Mapping[str, Any] | None,
    confirmed_ids: Sequence[str],
    bottleneck: Mapping[str, Any] | None,
) -> list[dict[str, Any]]:
    if not isinstance(domain_model, Mapping):
        return []
    bc = domain_model.get("business_context") if isinstance(domain_model.get("business_context"), Mapping) else {}
    ta = domain_model.get("task_anatomy") if isinstance(domain_model.get("task_anatomy"), Mapping) else {}
    biz_prob = str((bc or {}).get("business_problem") or (ta or {}).get("problem") or "").strip()
    bneck_sum = str((bottleneck or {}).get("summary") or "").strip() if isinstance(bottleneck, Mapping) else ""

    confirmed_set = {str(x) for x in (confirmed_ids or ())}
    raw_derivs = [d for d in (domain_model.get("derivations") or ()) if isinstance(d, Mapping) and d.get("id")]
    ordered = [d for d in raw_derivs if str(d["id"]) in confirmed_set] + [
        d for d in raw_derivs if str(d["id"]) not in confirmed_set
    ]

    synthesized: list[dict[str, Any]] = []
    cats = CHANGE_CATEGORIES[:-1]
    for idx, d in enumerate(ordered):
        did = str(d["id"])
        dim = str(d.get("dimension") or cats[idx % len(cats)]).strip()
        impls = [str(x) for x in (d.get("design_implications") or ()) if str(x).strip()]
        chain = [str(x) for x in (d.get("chain") or ()) if str(x).strip()]
        title = (impls[0] if impls else f"{did} {dim} co-design")[:80]
        hyp_parts = []
        if chain:
            hyp_parts.append(" -> ".join(chain))
        if impls:
            hyp_parts.append("; ".join(impls))
        if bneck_sum:
            hyp_parts.append(f"Chip bottleneck target: {bneck_sum}")
        synthesized.append(
            {
                "id": f"E{idx + 1}",
                "title": title,
                "category": dim if dim in cats else cats[idx % len(cats)],
                "derivation_ids": [did],
                "business_grounding": biz_prob[:400],
                "hypothesis": " | ".join(hyp_parts)[:1200] or title,
                "targets": {"bottleneck": bneck_sum[:160], "error": str(d.get("predicted_effect") or "")[:160]},
                "predicted_effect": {},
                "radical": idx == len(ordered) - 1 and len(ordered) >= 3,
            }
        )
    return synthesized


def fallback_directions(
    n: int,
    used_titles: Sequence[str] = (),
    radical_first: bool = False,
    domain_model: Mapping[str, Any] | None = None,
    confirmed_ids: Sequence[str] = (),
    bottleneck: Mapping[str, Any] | None = None,
) -> list[dict[str, Any]]:
    """Emergency-only direction synthesis derived from excavated domain findings (zero pre-baked wireless priors)."""
    if n <= 0:
        return []
    used_lower = {t.strip().lower() for t in used_titles if t}
    bneck_sum = str((bottleneck or {}).get("summary") or "").strip() if isinstance(bottleneck, Mapping) else ""
    bc = (domain_model or {}).get("business_context") if isinstance(domain_model, Mapping) else {}
    ta = (domain_model or {}).get("task_anatomy") if isinstance(domain_model, Mapping) else {}
    biz_prob = ""
    if isinstance(bc, Mapping) and bc.get("business_problem"):
        biz_prob = str(bc["business_problem"])
    elif isinstance(ta, Mapping) and ta.get("problem"):
        biz_prob = str(ta["problem"])

    candidates = _synthesize_from_domain(domain_model, confirmed_ids, bottleneck)
    for idx, (title, cat, hyp, rad) in enumerate(_NEUTRAL_AXES, start=1):
        candidates.append(
            {
                "id": f"S{idx}",
                "title": title,
                "category": cat,
                "derivation_ids": list(confirmed_ids[:1]),
                "business_grounding": biz_prob[:400],
                "hypothesis": (f"{hyp} Business problem: {biz_prob}." if biz_prob else hyp)[:1200],
                "targets": {"bottleneck": bneck_sum[:160], "error": ""},
                "predicted_effect": {},
                "radical": rad,
            }
        )

    pool = [dict(d) for d in candidates if str(d["title"]).strip().lower() not in used_lower] or [
        dict(d) for d in candidates
    ]
    if radical_first:
        pool.sort(key=lambda d: not d.get("radical"))
    out: list[dict[str, Any]] = []
    for i in range(n):
        d = dict(pool[i % len(pool)])
        if i >= len(pool):
            d["title"] = f"{d['title']} (variant {i // len(pool) + 1})"[:80]
        out.append(d)
    return out


def temperature(n_evaluated: int) -> float:
    return max(0.3, 1.5 / (1.0 + n_evaluated / 10.0))


def choose_parent(
    options: Sequence[tuple[str, float]],
    n_evaluated: int,
    rng: random.Random,
) -> str:
    """Softmax over -d with annealing temperature. ``options`` are (id, d_adjusted)."""
    if not options:
        return "base"
    t = temperature(n_evaluated)
    best = min(d for _, d in options)
    weights = [math.exp(-(d - best) / t) for _, d in options]
    total = sum(weights)
    r = rng.random() * total
    acc = 0.0
    for (oid, _), w in zip(options, weights, strict=True):
        acc += w
        if r <= acc:
            return oid
    return options[-1][0]


def find_merge_pair(cands: Mapping[str, Mapping[str, Any]], merged: Sequence[Sequence[str]]) -> tuple[str, str] | None:
    done = {tuple(sorted(p)) for p in merged}
    good = [
        c
        for c in cands.values()
        if is_num(c.get("gain2"))
        and float(c["gain2"]) > 0
        and c.get("step") == "forward"
        and c.get("category") != "merge"
        and c.get("outcome") not in BAD_OUTCOMES
    ]
    best: tuple[float, tuple[str, str]] | None = None
    for i, a in enumerate(good):
        for b in good[i + 1 :]:
            if a.get("lineage") == b.get("lineage") or a.get("category") == b.get("category"):
                continue
            key = tuple(sorted((str(a["id"]), str(b["id"]))))
            if key in done:
                continue
            score = float(a["gain2"]) + float(b["gain2"])
            pair = (
                (str(a["id"]), str(b["id"])) if float(a["gain2"]) >= float(b["gain2"]) else (str(b["id"]), str(a["id"]))
            )
            if best is None or score > best[0]:
                best = (score, pair)
    return best[1] if best else None
